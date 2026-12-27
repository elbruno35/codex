"""TA-codex — entrée modulaire « codex_collector » : instantané de la configuration des TA.

Installé sur les heavy forwarders et les indexeurs (et, au besoin, sur un tout-en-un ou les instances de
gestion), ce script est lancé par splunkd selon le paramètre « interval » de l'entrée
(inputs.conf : [codex_collector://main]). À chaque passage :
  1. lit la configuration du collecteur (codex_collector.conf : fichiers analysés, lookups, filtres,
     masquage, journalisation) avec la précédence de Splunk ;
  2. détermine le profil de l'instance (codex.role : REST local avec la clé de session fournie par splunkd,
     sinon fichiers) et en déduit les racines à lire (etc/apps, etc/system/local, peer-apps…) ;
  3. lit les seuls fichiers analysés (par défaut inputs.conf, props.conf, transforms.conf, et l'en-tête des
     lookups), masque les secrets et écrit sur la sortie standard une ligne JSON par fichier nouveau ou
     modifié, le manifeste et, si inputs.conf est analysé, la sortie de « btool inputs list --debug ».
Splunk indexe ces lignes dans l'index de l'entrée (codex par défaut, interne à l'app : lisible seulement
par ses rôles). Aucun point d'accès REST n'est déclaré : l'écran du TA utilise les API natives de Splunk.
État (hors du dossier du TA, conservé lors des redéploiements) : $SPLUNK_HOME/var/lib/codex/.
Journal (rotation réglable dans l'écran du TA) : $SPLUNK_HOME/var/log/splunk/codex_collector.log.
"""
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from codex import collector_conf as CC  # noqa: E402
from codex import logs as LOGS  # noqa: E402
from codex import role as ROLE  # noqa: E402
from codex import snapshot as SN  # noqa: E402

TA_DIR = os.path.dirname(HERE)
SPLUNK_HOME = os.environ.get("SPLUNK_HOME") or os.path.abspath(os.path.join(TA_DIR, "..", "..", ".."))
STATE_DIR = os.path.join(SPLUNK_HOME, "var", "lib", "codex")
STATE = os.path.join(STATE_DIR, "snapshot_state.json")
PROFILE = os.path.join(STATE_DIR, "profile.json")

SCHEME = """<scheme>
  <title>CODEX — Collecteur (TA)</title>
  <description>Instantané de la configuration des TA de cette instance (fichiers analysés réglés dans l'écran du TA).</description>
  <use_external_validation>false</use_external_validation>
  <use_single_instance>false</use_single_instance>
  <streaming_mode>simple</streaming_mode>
  <endpoint><args/></endpoint>
</scheme>
"""


def read_input_config(text):
    """Clé de session et nom de l'entrée depuis la configuration XML envoyée par splunkd sur stdin."""
    if not text.strip():
        return "", ""
    root = ET.fromstring(text)
    key = (root.findtext("session_key") or "").strip()
    st = root.find("configuration/stanza")
    return key, (st.get("name") if st is not None else "")


def rest_fn(key):
    """Appel REST local (bibliothèque Splunk) avec la clé de session ; None si indisponible."""
    if not key:
        return None
    try:
        import splunk.rest as R
    except ImportError:
        return None

    def call(path):
        try:
            resp, content = R.simpleRequest(path + ("&" if "?" in path else "?") + "output_mode=json",
                                            sessionKey=key, raiseAllErrors=False, timeout=15)
            st = int(getattr(resp, "status", 0) or resp.get("status", 0))
            return json.loads(content) if st == 200 and content else None
        except Exception:  # endpoint absent, droits, délai : signal ignoré
            return None
    return call


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    os.replace(tmp, path)


def btool_inputs(timeout=120):
    exe = os.path.join(SPLUNK_HOME, "bin", "splunk.exe" if os.name == "nt" else "splunk")
    try:
        r = subprocess.run([exe, "btool", "inputs", "list", "--debug"], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=timeout, check=False)
        return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def ta_version():
    for layer in ("local", "default"):
        v = (ROLE.read_conf(os.path.join(TA_DIR, layer, "app.conf")).get("launcher") or {}).get("version")
        if v:
            return v
    return "?"


def run(key, log):
    m = CC.load(SPLUNK_HOME, TA_DIR)
    c = m["collector"]
    prof = ROLE.detect(SPLUNK_HOME, rest_fn(key))
    prof = ROLE.apply_forced(prof, c.get("role"))
    if c.get("role") and c.get("role") not in ("auto", "force") and not prof.get("forced_role"):
        prof["forced_role"] = c["role"]  # libellé libre : annoncé dans les instantanés
    roles = set(prof["roles"])
    spec = c.get("roots") or "auto"
    roots = ROLE.roots_for(SPLUNK_HOME, roles) if spec == "auto" else ROLE.parse_roots(SPLUNK_HOME, spec)
    files_wanted = CC.analyzed_files(c.get("analyzed_files"))
    lookups = CC.truthy(c.get("lookups"))
    key_re = c.get("mask_keys") or SN.DEFAULT_MASK_KEYS
    try:
        max_b = int(c.get("max_file_kb") or 2048) * 1024
    except ValueError:
        max_b = 2048 * 1024
    files, skipped = SN.collect(roots, exclude_apps=c.get("exclude_apps") or "",
                                exclude_files=c.get("exclude_files") or SN.DEFAULT_EXCLUDE_FILES, mask_keys=key_re,
                                max_bytes=max_b, sh_apps=(c.get("sh_apps") or "").split(","),
                                sh_apps_regex=c.get("sh_apps_regex") or "",
                                conf_files=files_wanted or None, lookups=lookups)
    try:
        with open(STATE, encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        state = {}
    bt = None
    if (not files_wanted or "inputs.conf" in files_wanted) and roles & {"heavy_forwarder", "indexer", "indexer_peer",
                                                                         "standalone"}:
        bt = btool_inputs()
        if bt is not None:
            bt, _n = SN.mask_conf(bt, re.compile(key_re))
    host = prof.get("forced_name") or prof.get("server_name") or SN.server_name(SPLUNK_HOME)
    role = prof.get("forced_role") or prof["role"]
    content_hosts = [h.strip() for h in (c.get("peer_content_hosts") or "").split(",") if h.strip()]
    instance = {"guid": prof.get("guid"), "server_name": host, "profile": prof["roles"], "detection": prof["method"],
                "group": c.get("group") or "", "cluster_label": prof.get("cluster_label") or "",
                "shcluster_label": prof.get("shcluster_label") or "", "site": prof.get("site") or "",
                "splunk_version": prof.get("splunk_version") or "", "codex_version": ta_version(),
                "analyzed_files": files_wanted or ["*"], "lookups": lookups}
    try:
        full_h = float(c.get("full_every_hours") or 24)
    except ValueError:
        full_h = 24.0
    events, new_state = SN.build_events(host, role, files, state, full_every_hours=full_h, btool_text=bt,
                                        version=ta_version(), skipped=skipped, instance=instance,
                                        content_on_full=not content_hosts or host in content_hosts)
    sys.stdout.write(SN.to_lines(events))
    sys.stdout.flush()
    write_json(STATE, new_state)
    prof.update(checked=time.time(), analyzed_files=files_wanted, lookups=lookups)
    try:
        write_json(PROFILE, prof)
    except OSError:
        pass
    sent = sum(1 for e in events if e.get("kind") == "file")
    log.info("instantané %s (%s) : %d fichier(s) lus, %d envoyé(s), %d ignoré(s), fichiers analysés : %s%s",
             host, role, len(files), sent, len(skipped), ", ".join(files_wanted) or "tous",
             " + lookups (en-têtes)" if lookups else "")


def main(argv):
    if len(argv) > 1 and argv[1] == "--scheme":
        sys.stdout.write(SCHEME)
        return 0
    if len(argv) > 1 and argv[1] == "--validate-arguments":
        return 0
    lg = CC.load(SPLUNK_HOME, TA_DIR)["logging"]
    log = LOGS.get("codex_collector", SPLUNK_HOME, lg.get("max_size_mb"), lg.get("backup_count"), lg.get("level"))
    try:
        key, _name = read_input_config(sys.stdin.read() if sys.stdin and not sys.stdin.isatty() else "")
        run(key, log)
        return 0
    except Exception as e:  # une ligne dans le journal, jamais de trace bruyante à chaque passage
        log.error("échec : %s: %s", type(e).__name__, e)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
