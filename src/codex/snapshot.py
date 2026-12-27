"""Instantanés de configuration des TA (collecte sur les nœuds de collecte, reconstruction sur le search head).

- Le collecteur du TA-codex (entrée modulaire bin/codex_collector.py, sur les HF, indexeurs, instances de
  gestion) lit les racines de configuration de l'instance (etc/apps, etc/system/local, peer-apps…), masque les
  secrets et émet une ligne JSON par fichier nouveau ou modifié, un manifeste (liste complète des fichiers,
  empreintes et bloc instance) et la sortie « btool inputs list --debug » ; ces événements partent dans
  l'index configuré (codex par défaut) par le forwarding normal.
- Sur le search head, codex relit le dernier manifeste de chaque hôte dans cet index, reconstitue les fichiers
  (collection KV store codex_snapshot) puis un arbre local que le moteur analyse comme une racine de
  configuration ordinaire.

Ce module ne dépend que de la bibliothèque standard.
"""
import hashlib
import json
import os
import re
import socket
import time

from . import confsyntax as CS  # règle commune de lecture des .conf

SOURCETYPE = "codex:snapshot"
FORMAT = 2  # racine (apps, peer-apps, manager-apps…), bloc instance, empreinte sémantique
MASK = "********"
# Fichiers jamais envoyés (secrets, clés, certificats) : chemin relatif à l'app, ex. « local/passwords.conf ».
DEFAULT_EXCLUDE_FILES = (r"(^|/)(passwords\.conf|identities\.conf|secret\.conf|splunk\.secret|"
                         r"[^/]*\.(pem|key|crt|cer|der|p12|pfx|jks|kdb|keystore))$")
# Clés dont la valeur est masquée dans tous les .conf (TA UCC : *_account.conf, *_settings.conf, inputs.conf…).
DEFAULT_MASK_KEYS = (r"(?i)(pass(word|wd)?|secret|token|api[_-]?key|private[_-]?key|credential|"
                     r"access[_-]?key|auth[_-]?key|session[_-]?key|bearer|cookie)")
ENCRYPTED_RE = re.compile(r"^\s*\$\d+\$")      # valeur chiffrée par Splunk ($7$…) : masquée elle aussi
KV_RE = re.compile(r"^(\s*)([^#;\[\s=][^=]*?)(\s*=\s*)(.*)$")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def mask_conf(text, key_re):
    """Masque les valeurs des clés sensibles (et toute valeur chiffrée $n$…) ; lignes de continuation
    (« \\ » final) masquées avec la ligne qui les précède. Retour : (texte, nombre de valeurs masquées)."""
    out, n, cont = [], 0, False
    for line in text.split("\n"):
        if cont:
            cont = line.rstrip("\r").endswith("\\")
            out.append(MASK + ("\\" if cont else ""))
            continue
        m = KV_RE.match(line)
        if m and (key_re.search(m.group(2)) or ENCRYPTED_RE.match(m.group(4))) and m.group(4).strip():
            cont = m.group(4).rstrip("\r").endswith("\\")
            out.append(m.group(1) + m.group(2) + m.group(3) + MASK + ("\\" if cont else ""))
            n += 1
        else:
            out.append(line)
    return "\n".join(out), n


ALWAYS_CONF = ("app.conf", "codex.conf")  # identité de l'app et technologie : toujours envoyés
LOOKUP_HEADER_MAX = 64 * 1024                 # taille maximale lue d'un en-tête de lookup


def lookup_header(full):
    """Première ligne d'un fichier CSV (colonnes), sans le reste du contenu."""
    with open(full, "rb") as fh:
        head = fh.readline(LOOKUP_HEADER_MAX)
    return head.decode("utf-8-sig", "replace").rstrip("\r\n")


def collect(roots, exclude_apps="", exclude_files=DEFAULT_EXCLUDE_FILES, mask_keys=DEFAULT_MASK_KEYS,
            max_bytes=2 * 1024 * 1024, sh_apps=(), sh_apps_regex="", conf_files=None, lookups=False):
    """Fichiers de configuration à envoyer.

    conf_files : noms des .conf analysés (ex. ["inputs.conf", "props.conf"]) ; None = tous. app.conf et
    codex.conf sont toujours envoyés, ainsi que metadata/*.meta (export des objets).
    lookups : True = pour chaque lookups/*.csv, envoi du nom, de la taille et de la ligne d'en-tête seulement
    (le contenu n'est jamais lu au-delà de la première ligne).

    roots : liste de (chemin, type[, nom de racine]) ; type « apps » = dossier contenant une app par
    sous-dossier (etc/apps, etc/peer-apps, etc/manager-apps, etc/shcluster/apps, etc/deployment-apps),
    « system » = etc/system (seul local/ est lu, app « _system ») ; nom de racine (apps par défaut, system,
    peer-apps, manager-apps, shcluster, deployment-apps) : précédence et usage côté search head.
    Retour : (liste triée de {root, app, path, content (texte masqué), sha256, sem, size, masked},
    liste des fichiers ignorés [{app, path, reason}]).

    sh_apps / sh_apps_regex : TA également installés sur les search heads (liste de noms, regex) : non envoyés,
    l'app CODEX du search head les documente à partir de sa propre copie ; ils figurent dans le manifeste
    (entrée {app, path: "*", reason: "sh"}) pour être affichés."""
    ex_app = re.compile(exclude_apps) if exclude_apps else None
    ex_file = re.compile(exclude_files) if exclude_files else None
    sh_set = set(a.strip() for a in (sh_apps or ()) if a and a.strip())
    sh_re = re.compile(sh_apps_regex) if sh_apps_regex else None
    key_re = re.compile(mask_keys) if mask_keys else re.compile(r"(?!x)x")
    files, skipped = [], []
    wanted = None if conf_files is None else set(conf_files) | set(ALWAYS_CONF)

    def add_lookup(app, rel, full, rname):
        if ex_file and ex_file.search(rel):
            skipped.append({"app": app, "path": rel, "reason": "exclu"})
            return
        try:
            size = os.stat(full).st_size
            head = lookup_header(full)
        except OSError as e:
            skipped.append({"app": app, "path": rel, "reason": "illisible : %s" % e})
            return
        text = head + "\n"
        digest = sha256(("%s|%d" % (head, size)).encode("utf-8"))
        files.append({"root": rname, "app": app, "path": rel, "content": text, "sha256": digest, "sem": digest,
                      "size": size, "masked": 0, "partial": "header"})

    def add(app, rel, full, rname):
        if ex_file and ex_file.search(rel):
            skipped.append({"app": app, "path": rel, "reason": "exclu"})
            return
        try:
            st = os.stat(full)
            if st.st_size > max_bytes:
                skipped.append({"app": app, "path": rel, "reason": "taille %d > %d" % (st.st_size, max_bytes)})
                return
            with open(full, "rb") as fh:
                raw = fh.read()
        except OSError as e:
            skipped.append({"app": app, "path": rel, "reason": "illisible : %s" % e})
            return
        text = raw.decode("utf-8", "replace")
        text, n = mask_conf(text, key_re)
        data = text.encode("utf-8")
        files.append({"root": rname, "app": app, "path": rel, "content": text, "sha256": sha256(data),
                      "sem": semantic_hash(text) if rel.endswith((".conf", ".meta")) else sha256(data),
                      "size": len(data), "masked": n})

    for spec in roots:
        root, kind = spec[0], spec[1]
        rname = spec[2] if len(spec) > 2 else ("system" if kind == "system" else "apps")
        if not os.path.isdir(root):
            continue
        if kind == "system":
            d = os.path.join(root, "local")
            if os.path.isdir(d):
                for f in sorted(os.listdir(d)):
                    if f.endswith(".conf") and (wanted is None or f in wanted):
                        add("_system", "local/" + f, os.path.join(d, f), rname)
            continue
        for app in sorted(os.listdir(root)):
            p = os.path.join(root, app)
            if not os.path.isdir(p) or app.startswith(".") or (ex_app and ex_app.search(app)):
                continue
            if app in sh_set or (sh_re and sh_re.search(app)):
                skipped.append({"app": app, "path": "*", "reason": "sh"})
                continue
            for layer, ext in (("default", ".conf"), ("local", ".conf"), ("metadata", ".meta")):
                d = os.path.join(p, layer)
                if not os.path.isdir(d):
                    continue
                for f in sorted(os.listdir(d)):
                    if f.endswith(ext) and os.path.isfile(os.path.join(d, f)) and \
                            (ext == ".meta" or wanted is None or f in wanted):
                        add(app, layer + "/" + f, os.path.join(d, f), rname)
            ld = os.path.join(p, "lookups")
            if lookups and os.path.isdir(ld):
                for f in sorted(os.listdir(ld)):
                    if f.lower().endswith(".csv") and os.path.isfile(os.path.join(ld, f)):
                        add_lookup(app, "lookups/" + f, os.path.join(ld, f), rname)
    files.sort(key=lambda x: (x["root"], x["app"], x["path"]))
    return files, skipped


def semantic_hash(text):
    """Empreinte de la configuration analysée (stanzas et clés triées, commentaires et blancs ignorés) :
    compare des copies que les canaux transforment (deployer : local/ fusionné dans default/)."""
    conf = CS.read_text(text)
    return sha256(json.dumps(conf, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def file_key(f):
    """Clé d'un fichier dans l'état et le manifeste : racine|app|chemin (racine « apps » omise)."""
    r = f.get("root") or "apps"
    return (r + "|" if r != "apps" else "") + f["app"] + "|" + f["path"]


def server_name(splunk_home):
    """serverName de l'instance (etc/system/local/server.conf), sinon nom de la machine."""
    p = os.path.join(splunk_home, "etc", "system", "local", "server.conf")
    try:
        sect = None
        with open(p, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if s.startswith("["):
                    sect = s.strip("[]").strip()
                elif sect == "general" and s.startswith("serverName"):
                    v = s.split("=", 1)[1].strip()
                    if v and "$" not in v:
                        return v
    except OSError:
        pass
    return socket.gethostname()


def build_events(host, role, files, state, now=None, full_every_hours=24, btool_text=None, version="",
                 skipped=None, instance=None, content_on_full=True):
    """Événements à émettre et nouvel état.

    state : {"last_full": epoch, "sent": {"app|path": sha256}, "btool": sha256} (état précédent ou {}).
    Envoi complet si le dernier date de plus de full_every_hours (ou premier passage) : le dernier état
    complet reste ainsi dans la fenêtre relue par le search head ; sinon seuls les fichiers nouveaux ou
    modifiés sont émis. Le manifeste (liste complète) est émis à chaque passage.

    instance : {guid, server_name, profile, group, cluster_label, shcluster_label, site, splunk_version}.
    content_on_full=False (pairs d'indexeurs non émetteurs, peer_content_hosts) : l'envoi complet périodique
    se limite au manifeste ; le contenu ne part qu'au premier passage ou quand un fichier change."""
    now = time.time() if now is None else now
    first = not state.get("last_full") or state.get("format") != FORMAT
    full = first or (now - float(state["last_full"])) >= full_every_hours * 3600
    sent = {} if (first or (full and content_on_full)) else dict(state.get("sent") or {})
    snap = "%s-%d" % (re.sub(r"[^A-Za-z0-9_.-]", "_", host), int(now))
    ts = round(now, 3)
    base = {"v": FORMAT, "snapshot": snap, "host": host, "role": role}
    if instance:
        base["instance"] = instance
    events = []
    for f in files:
        k = file_key(f)
        if sent.get(k) == f["sha256"]:
            continue
        sent[k] = f["sha256"]
        ev = dict(base, ts=ts, kind="file", root=f.get("root") or "apps", app=f["app"], path=f["path"],
                  sha256=f["sha256"], sem=f.get("sem"), size=f["size"], masked=f["masked"], content=f["content"])
        ev.pop("instance", None)  # bloc instance porté par le manifeste seulement (volume)
        events.append(ev)
    keys = set(file_key(f) for f in files)
    for k in list(sent):
        if k not in keys:
            del sent[k]
    new_state = {"last_full": now if full else state.get("last_full"), "sent": sent, "btool": state.get("btool"),
                 "format": FORMAT}
    if btool_text is not None:
        bsha = sha256(btool_text.encode("utf-8"))
        if full or bsha != state.get("btool"):
            ev = dict(base, ts=ts, kind="btool_inputs", sha256=bsha, content=btool_text)
            ev.pop("instance", None)
            events.append(ev)
        new_state["btool"] = bsha
    events.append(dict(base, ts=ts, kind="manifest", full=full, version=version, count=len(files),
                       files=[[f.get("root") or "apps", f["app"], f["path"], f["sha256"], f.get("sem")] for f in files],
                       skipped=[x for x in (skipped or []) if x.get("reason") != "sh"][:200],
                       shared=sorted(set(x["app"] for x in (skipped or []) if x.get("reason") == "sh")),
                       btool=new_state.get("btool")))
    return events, new_state


def to_lines(events):
    """Une ligne JSON par événement (contenu échappé : aucun retour à la ligne dans une ligne)."""
    return "".join(json.dumps(e, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" for e in events)


# ============================================================================== côté search head (synchronisation)

def safe_name(s):
    """Nom utilisable comme dossier (hôte) : caractères sûrs seulement, jamais « . » ni « .. »."""
    s = re.sub(r"[^A-Za-z0-9_.-]", "_", s or "")
    return "" if s in ("", ".", "..") else s


def doc_key(host, app, path, root="apps"):
    """Clé KV d'un fichier (racine « apps » omise dans la clé)."""
    a = app if (root or "apps") == "apps" else "%s:%s" % (root, app)
    return hashlib.sha1(("%s|%s|%s" % (host, a, path)).encode("utf-8")).hexdigest()


def resolve(events, previous=None, hosts_filter=None):
    """Reconstitue le dernier état de chaque hôte à partir des événements relus.

    events : dicts décodés (lignes JSON du collecteur) ; previous : {clé: doc KV} de la dernière
    synchronisation (fichiers non renvoyés dans la fenêtre mais d'empreinte identique) ; hosts_filter :
    fonction(hôte) -> bool. Retour : {hôte: {manifest, docs: {clé: doc}, missing: [chemins], btool, entries,
    instance}} ; entries : [(racine, app, chemin, sha256, empreinte sémantique)] du manifeste."""
    previous = previous or {}
    manifests, contents, btool = {}, {}, {}
    for e in events:
        if not isinstance(e, dict) or e.get("v") != FORMAT:
            continue
        h = e.get("host")
        if not h or (hosts_filter and not hosts_filter(h)):
            continue
        k = e.get("kind")
        if k == "manifest":
            if h not in manifests or (e.get("ts") or 0) > (manifests[h].get("ts") or 0):
                manifests[h] = e
        elif k == "file":
            contents[(h, e.get("root") or "apps", e.get("app"), e.get("path"), e.get("sha256"))] = e
        elif k == "btool_inputs":
            btool[(h, e.get("sha256"))] = e.get("content")
    out = {}
    for h, m in manifests.items():
        docs, missing, entries = {}, [], []
        for item in m.get("files") or []:
            root, app, path, sha, sem = (list(item) + [None])[:5]
            entries.append((root, app, path, sha, sem or sha))
            key = doc_key(h, app, path, root)
            ev = contents.get((h, root, app, path, sha))
            if ev is not None:
                docs[key] = {"_key": key, "host": h, "role": m.get("role"), "root": root, "app": app, "path": path,
                             "sha256": sha, "content": ev.get("content") or "", "ts": ev.get("ts")}
            elif previous.get(key, {}).get("sha256") == sha:
                docs[key] = previous[key]
            else:
                missing.append("%s%s/%s" % ("" if root == "apps" else root + ":", app, path))
        b = m.get("btool")
        out[h] = {"manifest": {k: m.get(k) for k in ("snapshot", "ts", "role", "count", "full", "version")},
                  "docs": docs, "missing": missing,
                  "btool": btool.get((h, b)) if b else None, "btool_sha": b,
                  "skipped": m.get("skipped") or [], "shared": m.get("shared") or [],
                  "entries": entries, "instance": m.get("instance") or {}, "format": m.get("v")}
    return out


def group_of(host, r):
    """Groupe d'instances jumelles : libellé explicite (codex_collector.conf (TA) group), sinon libellé de cluster
    d'indexeurs ou de SHC, sinon rôle (les membres d'un même rôle sans libellé sont comparés ensemble)."""
    inst = r.get("instance") or {}
    role = (r.get("manifest") or {}).get("role") or "?"
    g = inst.get("group") or inst.get("cluster_label") or inst.get("shcluster_label") or ""
    return "%s:%s" % (role, g or "*")


def drift(res, limit=500):
    """Dérives de configuration dans un groupe : même (racine, app, fichier) avec des empreintes sémantiques
    différentes selon les instances, ou présent sur certaines instances seulement. Retour : liste triée de
    {group, root, app, path, variants: [{sem, hosts}], missing_on: [hôtes]}."""
    groups = {}
    for h, r in res.items():
        groups.setdefault(group_of(h, r), []).append(h)
    out = []
    for g, hosts in sorted(groups.items()):
        if len(hosts) < 2:
            continue
        files = {}
        for h in hosts:
            for root, app, path, sha, sem in res[h].get("entries") or []:
                if app in ("codex", "TA-codex", "_system"):
                    continue  # paquet codex lui-même, etc/system/local (propre à chaque hôte) : hors dérives
                files.setdefault((root, app, path), {}).setdefault(sem, []).append(h)
        for (root, app, path), variants in sorted(files.items()):
            present = set(x for hs in variants.values() for x in hs)
            if len(variants) > 1 or len(present) < len(hosts):
                out.append({"group": g, "root": root, "app": app, "path": path,
                            "variants": [{"sem": k[:12], "hosts": sorted(v)} for k, v in sorted(variants.items())],
                            "missing_on": sorted(set(hosts) - present)})
                if len(out) >= limit:
                    return out
    return out


def materialize(target, docs, btools):
    """Écrit l'arbre <target>/<hôte>/apps/<app>/<couche>/<fichier> (+ system/local) et
    <target>/_inputs/<hôte>.txt (btool). docs : itérable de docs KV ; btools : {hôte: texte}."""
    for d in docs:
        app, path = d.get("app") or "", d.get("path") or ""
        if not app or not path or ".." in path.split("/") or "/" in app or app.startswith("."):
            continue  # chemin suspect : ignoré
        host = safe_name(d.get("host") or "")
        if not host:
            continue
        root = d.get("root") or "apps"
        if root not in ("apps", "system", "peer-apps", "manager-apps", "shcluster", "deployment-apps"):
            continue
        if app == "_system":
            full = os.path.join(target, host, "system", path)
        elif root == "apps":
            full = os.path.join(target, host, "apps", app, path)
        else:
            full = os.path.join(target, host, root, app, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(d.get("content") or "")
    for h, text in (btools or {}).items():
        if text:
            p = os.path.join(target, "_inputs", safe_name(h) + ".txt")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(text)
