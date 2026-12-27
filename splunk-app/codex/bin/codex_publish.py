"""Export de la documentation vers GitLab : cibles, jeton, construction de l'arborescence, tâches, historique.

Utilisé par le handler REST (routes /services/codex/gitlab_*) et par la commande | codex mode=gitlab_export.

Configuration
- codex_gitlab.conf : une stanza par cible nommée (URL, projet, branche, mode, proxy, AC, langue,
  planification). Écrit par REST (configs/conf-codex_gitlab) ; répliqué en SH cluster grâce à
  conf_replication_include.codex_gitlab = true (default/server.conf).
- Secrets dans storage/passwords de l'app (chiffrés par splunkd, répliqués en SHC) :
  realm « codex_gitlab », nom = cible -> Project Access Token ;
  realm « codex_gitlab_proxy », nom = cible -> mot de passe du proxy (facultatif).
  Seul le handler REST les lit, avec le jeton système (passSystemAuth = true dans restmap.conf), après
  contrôle de la capacité codex_gitlab de l'utilisateur : aucun utilisateur n'a besoin de
  list_storage_passwords et le jeton n'est jamais renvoyé au navigateur.

Export automatique (déclaré, à valider) : une recherche planifiée par cible,
« codex_gitlab_export_<cible> » = | codex mode=gitlab_export target=<cible>, exécutée par le compte de
service run_as (dispatchAs = owner). En SH cluster, le captain la confie à un seul membre.

Suivi : chaque export est une tâche (fichier JSON dans $SPLUNK_HOME/var/run/codex/gitlab_jobs, lisible par
tous les processus du membre) ; l'historique est écrit en JSON dans
$SPLUNK_HOME/var/log/splunk/codex_gitlab.log (indexé dans _internal).
"""
import json
import os
import re
import threading
import time
import uuid

from urllib.parse import quote

import codex_common as TC
from codex import gitlab as GL
from codex import publish as PUB

APP = "codex"
CONF = "codex_gitlab"
REALM_TOKEN = "codex_gitlab"
REALM_PROXY = "codex_gitlab_proxy"
CAPABILITY = "codex_gitlab"
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
SAVED_PREFIX = "codex_gitlab_export_"
# Clés d'une cible et valeurs par défaut (documentées dans README/codex_gitlab.conf.spec).
DEFAULTS = {
    "url": "", "project": "", "folder": "", "branch": "main", "mode": "mr", "allowed_modes": "mr,commit",
    "export_branch": "codex/export", "lang": "fr", "pages_url": "", "site_build": "ci", "proxy_url": "", "proxy_user": "",
    "ca_file": "", "verify_ssl": "1", "timeout": "60",
    "schedule_enabled": "0", "cron_schedule": "17 2 * * *", "run_as": "svc_codex", "schedule_mode": "mr",
    "description": "",
}
JOB_TTL = 7 * 24 * 3600  # durée de conservation des fichiers de tâche (secondes)
_LOCK = threading.Lock()


def _(text, lang=None):
    return TC._(text, lang)


# --- Accès à splunkd -----------------------------------------------------------------------------------

def rest_error_status(e):
    """Statut HTTP d'une exception de splunk.rest (ResourceNotFound, AuthorizationFailed…), 0 sinon.

    simpleRequest lève ces exceptions même avec raiseAllErrors=False (404 notamment) : les appelants
    traitent le statut (entrée absente, création à la place d'une mise à jour…).
    """
    st = getattr(e, "statusCode", 0) or 0
    if not st:
        st = {"ResourceNotFound": 404, "AuthorizationFailed": 403, "AuthenticationFailed": 401,
              "BadRequest": 400}.get(type(e).__name__, 0)
    try:
        return int(st)
    except (TypeError, ValueError):
        return 0


def _rest(path, key, method="GET", args=None, ok=(200, 201)):
    """Appel REST de splunkd (splunk.rest.simpleRequest) en JSON. Retour : (statut, objet)."""
    import splunk.rest as R
    q = "output_mode=json&count=0"
    url = path + ("&" if "?" in path else "?") + q
    try:
        if method == "GET":
            resp, content = R.simpleRequest(url, sessionKey=key, method="GET", raiseAllErrors=False)
        else:
            resp, content = R.simpleRequest(url, sessionKey=key, method=method, postargs=args or {}, raiseAllErrors=False)
    except Exception as e:  # noqa: BLE001
        st = rest_error_status(e)
        if not st:
            raise
        return st, {}
    status = int(getattr(resp, "status", 0) or resp.get("status", 0))
    try:
        obj = json.loads(content) if content else {}
    except (TypeError, ValueError):
        obj = {"raw": content}
    return status, obj


def _ns(path):
    return "/servicesNS/nobody/%s/%s" % (APP, path)


def user_context(user_key):
    """(nom d'utilisateur, ensemble des capacités) de la session courante."""
    st, obj = _rest("/services/authentication/current-context", user_key)
    if st != 200 or not obj.get("entry"):
        return None, set()
    c = obj["entry"][0].get("content") or {}
    return c.get("username"), set(c.get("capabilities") or [])


def can_gitlab(caps):
    return CAPABILITY in caps or "admin_all_objects" in caps


# --- Cibles --------------------------------------------------------------------------------------------

def list_targets(key):
    """{nom: {clé: valeur}} des cibles (valeurs par défaut complétées)."""
    st, obj = _rest(_ns("configs/conf-%s" % CONF), key)
    out = {}
    if st == 200:
        for e in obj.get("entry") or []:
            if e["name"] == "default":
                continue
            c = dict(DEFAULTS)
            c.update(dict((k, "" if v is None else str(v)) for k, v in (e.get("content") or {}).items() if k in DEFAULTS))
            out[e["name"]] = c
    return out


def validate_target(name, values, lang):
    """Liste des erreurs de saisie (vide si la cible est valide)."""
    errs = []
    if not NAME_RE.match(name or ""):
        errs.append(_("nom de cible invalide (lettres, chiffres, _ et -, 40 caractères au plus)", lang))
    url = values.get("url") or ""
    if not re.match(r"^https?://[^\s/]+", url):
        errs.append(_("URL GitLab invalide (https://gitlab.exemple.fr)", lang))
    if not values.get("project"):
        errs.append(_("projet GitLab obligatoire (groupe/projet ou identifiant numérique)", lang))
    folder = values.get("folder") or ""
    if folder and not valid_folder(folder):
        errs.append(_("dossier invalide : chemin relatif à la racine du projet, sans « .. » (ex. documentation)", lang))
    if not values.get("branch"):
        errs.append(_("branche cible obligatoire", lang))
    allowed = [m for m in (values.get("allowed_modes") or "").replace(" ", "").split(",") if m]
    if not allowed or set(allowed) - {"mr", "commit"}:
        errs.append(_("modes autorisés : mr et/ou commit", lang))
    for k in ("mode", "schedule_mode"):
        if values.get(k) not in allowed:
            errs.append(_("le mode %s doit faire partie des modes autorisés", lang) % k)
    if (values.get("site_build") or "ci") not in ("ci", "splunk"):
        errs.append(_("construction du site : ci ou splunk", lang))
    if values.get("lang") not in ("fr", "en"):
        errs.append(_("langue : fr ou en", lang))
    if values.get("mode") == "mr" or values.get("schedule_mode") == "mr" or "mr" in allowed:
        if not values.get("export_branch") or values.get("export_branch") == values.get("branch"):
            errs.append(_("la branche d'export doit être différente de la branche cible", lang))
    if values.get("proxy_url") and not re.match(r"^https?://[^\s]+$", values["proxy_url"]):
        errs.append(_("URL de proxy invalide (http://proxy:3128)", lang))
    if values.get("cron_schedule") and len(values["cron_schedule"].split()) != 5:
        errs.append(_("planification : expression cron à 5 champs", lang))
    try:
        if not 5 <= int(values.get("timeout") or 60) <= 600:
            raise ValueError
    except ValueError:
        errs.append(_("délai d'attente : 5 à 600 secondes", lang))
    return errs


def zip_files(files, base, root_files=None):
    """Zip de l'arborescence avec le dossier de l'export en tête des chemins : se décompresse à la racine
    du projet. root_files : fichiers placés à la racine du projet (ex. .gitlab-ci.yml d'include)."""
    b = GL.norm_base(base)
    out = dict(((b + "/" if b else "") + p, v) for p, v in files.items())
    out.update(root_files or {})
    return PUB.zip_bytes(out)


def valid_folder(folder):
    """Dossier de l'export : chemin relatif à la racine du projet, sans « .. » ni dossier caché."""
    return not (folder.startswith("/") or ".." in folder.split("/") or "\\" in folder
                or folder.strip("/").split("/")[0].startswith(".") or len(folder) > 200)


def save_target(sys_key, name, values):
    """Crée ou met à jour la stanza [name] de codex_gitlab.conf (clés connues seulement)."""
    vals = dict((k, str(values.get(k, DEFAULTS[k]))) for k in DEFAULTS)
    st, _o = _rest(_ns("configs/conf-%s/%s" % (CONF, quote(name, safe=""))), sys_key, "POST", vals)
    if st == 404:
        args = dict(vals, name=name)
        st, _o = _rest(_ns("configs/conf-%s" % CONF), sys_key, "POST", args)
    if st not in (200, 201):
        raise RuntimeError("configs/conf-%s : HTTP %s %s" % (CONF, st, _o))


def delete_target(sys_key, name):
    _rest(_ns("configs/conf-%s/%s" % (CONF, quote(name, safe=""))), sys_key, "DELETE")
    for realm in (REALM_TOKEN, REALM_PROXY):
        delete_secret(sys_key, realm, name)
    _rest(_ns("saved/searches/%s" % quote(SAVED_PREFIX + name, safe="")), sys_key, "DELETE")


# --- Secrets (storage/passwords) -----------------------------------------------------------------------

def _pid(realm, name):
    return quote("%s:%s:" % (realm, name), safe="")


def get_secret(sys_key, realm, name):
    st, obj = _rest(_ns("storage/passwords/%s" % _pid(realm, name)), sys_key)
    if st != 200 or not obj.get("entry"):
        return ""
    return (obj["entry"][0].get("content") or {}).get("clear_password") or ""


def set_secret(sys_key, realm, name, value):
    st, _o = _rest(_ns("storage/passwords/%s" % _pid(realm, name)), sys_key, "POST", {"password": value})
    if st == 404:
        st, _o = _rest(_ns("storage/passwords"), sys_key, "POST", {"name": name, "realm": realm, "password": value})
    if st not in (200, 201):
        raise RuntimeError("storage/passwords : HTTP %s" % st)


def delete_secret(sys_key, realm, name):
    _rest(_ns("storage/passwords/%s" % _pid(realm, name)), sys_key, "DELETE")


def secret_status(sys_key, names):
    """{cible: {token: bool, proxy_password: bool}} sans jamais renvoyer les valeurs."""
    return dict((n, {"token": bool(get_secret(sys_key, REALM_TOKEN, n)),
                     "proxy_password": bool(get_secret(sys_key, REALM_PROXY, n))}) for n in names)


# --- Planification (export automatique) ----------------------------------------------------------------

def schedule_search(name):
    return "| codex mode=gitlab_export target=%s" % name


def sync_schedule(sys_key, name, conf):
    """Crée ou met à jour la recherche planifiée de la cible ; désactivée tant que schedule_enabled = 0.

    Propriétaire = compte de service run_as (dispatchAs = owner) : la recherche s'exécute avec ses droits
    (capacité codex_gitlab requise). Retour : dict d'état (à afficher dans la configuration)."""
    ss = SAVED_PREFIX + name
    enabled = conf.get("schedule_enabled") == "1"
    args = {"search": schedule_search(name), "cron_schedule": conf.get("cron_schedule") or DEFAULTS["cron_schedule"],
            "is_scheduled": "1" if enabled else "0", "disabled": "0" if enabled else "1",
            "dispatchAs": "owner", "description": "codex : export automatique vers GitLab (cible %s)" % name,
            "dispatch.earliest_time": "-1m", "dispatch.latest_time": "now", "schedule_window": "auto"}
    st, _o = _rest(_ns("saved/searches/%s" % quote(ss, safe="")), sys_key, "POST", args)
    if st == 404:
        st, _o = _rest(_ns("saved/searches"), sys_key, "POST", dict(args, name=ss))
    if st not in (200, 201):
        return {"saved_search": ss, "ok": False, "error": "HTTP %s" % st}
    acl = {"sharing": "app", "owner": conf.get("run_as") or "nobody",
           "perms.read": "admin,sc_admin,codex_admin,codex_service", "perms.write": "admin,sc_admin,codex_admin"}
    st2, _o2 = _rest(_ns("saved/searches/%s/acl" % quote(ss, safe="")), sys_key, "POST", acl)
    return {"saved_search": ss, "ok": st2 in (200, 201), "enabled": enabled,
            "error": "" if st2 in (200, 201) else "acl HTTP %s" % st2}


# --- Fournisseur de données (mêmes lignes que le tableau de bord) --------------------------------------

class Provider(object):
    """Données d'une langue pour publish.build_tree : lignes de | codex, schémas, explorateur, métriques."""

    def __init__(self, lang):
        import codex_command as CMD
        from codex import export as E, metrics as MET, simulate as SIM
        self.lang, self.CMD, self.E, self.MET, self.SIM = lang, CMD, E, MET, SIM
        self.an = TC.get_analyzer(lang=lang)
        # Analyse complète AVANT de lire une alerte (voir TC.ensure_complete) : sortie complète et identique
        # d'un export à l'autre.
        self._explain = TC.ensure_complete(lang)
        self._sts = TC.cached_sourcetypes(lang)

    def technologies(self):
        out = []
        for t in self.an.technology_list():
            tech = TC.get_technology(t["key"], self.lang)
            out.append({"key": t["key"], "name": t["name"], "description": tech.get("description") or "",
                        "apps": list(t["apps"]), "sourcetypes": list(t["sourcetypes"])})
        return out

    def tables(self, key):
        rows = dict((m, self.CMD.rows_for(m, key, None, lang=self.lang)) for m in PUB.TABLE_MODES)
        # Index : configuration déclarée seulement (pas de données observées), sourcetypes finaux.
        finals = set(r["sourcetype"] for r in rows["sourcetypes"] if r.get("role") == _("final", self.lang))
        rows["indexes"] = [r for r in rows["indexes"] if r.get("sourcetype") in finals]
        return rows

    def figures(self, key):
        return self.E.figures_svg(TC.get_technology(key, self.lang))

    def sourcetypes(self):
        return self._sts

    def explain(self, st):
        return self._explain[st] if st in self._explain else self.SIM.explain(self.an, st, None)

    def alerts(self):
        return self.CMD.rows_for("alerts", None, None, lang=self.lang)

    def overlay_apps(self):
        return [{"name": a["name"], "label": a["label"], "role": a["role"]}
                for a in sorted(self.an.apps_overview(), key=lambda x: x["name"].lower()) if a.get("n_sourcetypes")]

    def overlay(self, app):
        return self.CMD.rows_for("overlay", None, None, app, lang=self.lang)

    def metrics_index(self):
        sugg = self.MET.suggestions(self.an)
        tas = [{"name": n, "label": self.an.cfg.apps[n].label, "declared": n in self.an.metric_apps,
                "reasons": sugg.get(n, [])} for n in sorted(set(self.an.metric_apps) | set(sugg), key=lambda x: x.lower())]
        return {"overview": self.MET.overview(), "tas": tas}

    def metrics_doc(self, app):
        return self.MET.doc_for_app(self.an, app)

    def governance(self):
        from codex import governance as GOV
        return GOV.report(self.an)


def app_version():
    from codex_common import HERE  # noqa
    conf = os.path.join(os.path.dirname(HERE), "default", "app.conf")
    try:
        with open(conf, encoding="utf-8") as fh:
            m = re.search(r"^version\s*=\s*(\S+)", fh.read(), re.M)
            return m.group(1) if m else "?"
    except OSError:
        return "?"


def project_web_url(conf):
    """URL web du projet GitLab (liens du site construit dans Splunk) ; vide si le projet est un identifiant."""
    proj = (conf.get("project") or "").strip("/")
    if not proj or proj.isdigit():
        return ""
    return (conf.get("url") or "").rstrip("/") + "/" + proj


def build_files(lang, pages_url="", with_site=False, base="", site_build="ci", project_url=""):
    """Arborescence complète {chemin relatif au dossier de l'export: octets} dans la langue de la cible
    (+ kit du site si demandé, adapté au dossier base : voir publish_site.kit_files).
    site_build = splunk : le site est aussi construit ici, dans _site/ (à chaque export, planifié compris),
    pour les runners qui ne peuvent ni télécharger d'image ni exécuter Python."""
    with TC.LOCK:  # langue et caches du moteur réservés pendant toute la construction
        TC.use_lang(lang)
        files = PUB.build_tree(Provider(lang), app_version(), TC.source_label(lang), pages_url)
    from codex import publish_site as SITE
    from codex_common import HERE  # noqa
    static = os.path.join(os.path.dirname(HERE), "appserver", "static")
    if site_build == "splunk":
        files = SITE.prebuilt_files(files, static, app_version(), GL.norm_base(base), project_url)
    if with_site:
        files.update(SITE.kit_files(static, app_version(), GL.norm_base(base), site_build))
    return files


# --- Tâches et historique ------------------------------------------------------------------------------

def _run_dir():
    d = os.path.join(TC.SPLUNK_HOME, "var", "run", "codex", "gitlab_jobs")
    if not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    return d


def _job_path(jid):
    if not re.match(r"^[0-9a-f]{32}$", jid or ""):
        raise ValueError("job id")
    return os.path.join(_run_dir(), jid + ".json")


def job_write(job):
    p = _job_path(job["id"])
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(job, fh, ensure_ascii=False)
    os.replace(tmp, p)


def job_read(jid):
    try:
        with open(_job_path(jid), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _purge_jobs():
    now = time.time()
    for f in os.listdir(_run_dir()):
        p = os.path.join(_run_dir(), f)
        try:
            if now - os.path.getmtime(p) > JOB_TTL:
                os.remove(p)
        except OSError:
            pass


def running_job(target, kind="gitlab"):
    """Tâche en cours (non terminée, récente) pour la cible, ou None : un seul export à la fois par cible
    (kind : gitlab ou confluence, les cibles des deux familles peuvent porter le même nom)."""
    for f in os.listdir(_run_dir()):
        if not f.endswith(".json"):
            continue
        j = job_read(f[:-5])
        if j and j.get("target") == target and j.get("kind", "gitlab") == kind and j.get("state") in ("queued", "running") \
                and time.time() - j.get("updated", 0) < 1800:
            return j
    return None


def log_path(kind="gitlab"):
    """Journal des exports : codex_gitlab.log ou codex_confluence.log (var/log/splunk, indexé dans _internal)."""
    return os.path.join(TC.SPLUNK_HOME, "var", "log", "splunk", "codex_%s.log" % kind)


def log_event(ev, kind="gitlab"):
    """Ajoute un événement JSON au journal de la famille d'export (une ligne, horodatée) ; rotation selon les
    réglages « Journaux de l'app » (taille maximale, nombre de fichiers conservés)."""
    ev = dict(ev, time=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    try:
        with _LOCK:
            TC.logger("codex_%s" % kind).info(json.dumps(ev, ensure_ascii=False, sort_keys=True))
    except (OSError, ValueError):
        pass


def history(target=None, n=20, kind="gitlab"):
    """Derniers exports (les plus récents d'abord), d'après le journal de la famille d'export."""
    out = []
    try:
        with open(log_path(kind), encoding="utf-8") as fh:
            lines = fh.readlines()[-2000:]
    except OSError:
        return out
    for line in reversed(lines):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("event") == "export_end" and (not target or ev.get("target") == target):
            out.append(ev)
            if len(out) >= n:
                break
    return out


# --- Export --------------------------------------------------------------------------------------------

def make_client(conf, token, proxy_password=""):
    proxy = GL.proxy_url_with_auth(conf.get("proxy_url") or "", conf.get("proxy_user") or "", proxy_password)
    return GL.Client(conf["url"], conf["project"], token, proxy=proxy, ca_file=conf.get("ca_file") or "",
                     verify=conf.get("verify_ssl", "1") != "0", timeout=int(conf.get("timeout") or 60))


def export_size(files):
    """Taille de l'export : {files, bytes, parts: [[partie, octets, fichiers]]} (6 plus grosses parties :
    dossier de technologie, sous-dossier de _codex/, kit du site), pour suivre le poids du dépôt."""
    parts = {}
    for path, data in files.items():
        seg = path.split("/")
        key = "/".join(seg[:2]) if seg[0] in ("_codex", ".codex-site") and len(seg) > 2 else seg[0]
        p = parts.setdefault(key, [key, 0, 0])
        p[1] += len(data)
        p[2] += 1
    top = sorted(parts.values(), key=lambda x: (-x[1], x[0]))[:6]
    return {"files": len(files), "bytes": sum(len(v) for v in files.values()), "parts": top}


def run_export(job, conf, token, proxy_password=""):
    """Exécute un export (dans le thread de la tâche ou en direct) ; met à jour le fichier de tâche.

    job : {id, target, mode, dry_run, with_site, user, trigger}. Retour : job final."""
    lang = conf.get("lang") or "fr"

    def progress(msg):
        job.update(state="running", message=msg, updated=time.time())
        job_write(job)

    started = time.time()
    trig = _("planifié", lang) if job.get("trigger") == "scheduled" else _("manuel", lang)
    try:
        progress(_("Construction de la documentation (toutes les technologies)", lang))
        files = build_files(lang, conf.get("pages_url") or "", with_site=job.get("with_site"), base=conf.get("folder") or "",
                            site_build=conf.get("site_build") or "ci", project_url=project_web_url(conf))
        client = make_client(conf, token, proxy_password)
        stamp = time.strftime("%Y-%m-%d %H:%M")
        n_tech = len([p for p in files if p.endswith("/technology.json")])
        msg = _("codex %s : documentation des TA (%d technologies) — export %s du %s par %s", lang) % (
            app_version(), n_tech, trig, stamp, job.get("user"))
        desc = _("Export automatique de la documentation des TA par l'app Splunk codex.\n\n"
                 "- Source : %s\n- Déclencheur : %s (%s)\n- Technologies : %d\n\n"
                 "Les dossiers de technologies et _codex/ sont remplacés à chaque export ; ne pas les modifier "
                 "à la main.", lang) % (TC.source_label(lang), trig, job.get("user"), n_tech)
        res = GL.sync(client, files, conf["branch"], mode=job["mode"], export_branch=conf.get("export_branch") or "codex/export",
                      message=msg, mr_title=_("Documentation des TA — export codex du %s", lang) % stamp,
                      mr_description=desc, dry_run=job.get("dry_run"), progress=progress, base=conf.get("folder") or "")
        s = res["summary"]
        res["counts"] = {"create": len(s["create"]), "update": len(s["update"]), "delete": len(s["delete"]),
                         "same": s["same"]}
        res["size"] = export_size(files)
        # Listes limitées (l'interface en affiche un extrait) : évite des fichiers de tâche démesurés.
        for k in ("create", "update", "delete"):
            s[k] = s[k][:200]
        job.update(state="done", result=res, message="", updated=time.time(), duration=round(time.time() - started, 1),
                   api_calls=client.calls)
    except GL.GitLabError as e:
        job.update(state="error", error=str(e), http_status=e.status, updated=time.time(),
                   duration=round(time.time() - started, 1))
    except Exception as e:  # erreur interne : message + fin de pile pour le diagnostic
        import traceback
        job.update(state="error", error="%s: %s" % (type(e).__name__, e), trace=traceback.format_exc()[-1500:],
                   updated=time.time(), duration=round(time.time() - started, 1))
    job_write(job)
    r = job.get("result") or {}
    log_event({"event": "export_end", "job": job["id"], "target": job["target"], "user": job.get("user"),
               "trigger": job.get("trigger"), "mode": job.get("mode"), "dry_run": bool(job.get("dry_run")),
               "state": job["state"], "status": r.get("status"), "counts": r.get("counts"),
               "commit": (r.get("commit") or {}).get("web_url"), "mr": (r.get("mr") or {}).get("web_url"),
               "error": job.get("error"), "duration": job.get("duration")})
    return job


def start_export(target, conf, token, proxy_password, mode, dry_run, with_site, user, trigger, wait=False):
    """Crée la tâche et lance l'export (thread) ; wait=True : exécution directe (commande planifiée)."""
    _purge_jobs()
    job = {"id": uuid.uuid4().hex, "target": target, "mode": mode, "dry_run": bool(dry_run),
           "with_site": bool(with_site), "user": user, "trigger": trigger, "state": "queued",
           "created": time.time(), "updated": time.time(), "message": ""}
    job_write(job)
    log_event({"event": "export_start", "job": job["id"], "target": target, "user": user, "trigger": trigger,
               "mode": mode, "dry_run": bool(dry_run), "with_site": bool(with_site)})
    if wait:
        return run_export(job, conf, token, proxy_password)
    th = threading.Thread(target=run_export, args=(job, conf, token, proxy_password), name="codex-gitlab-" + job["id"])
    th.daemon = True
    th.start()
    return job
