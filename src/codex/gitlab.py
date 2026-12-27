"""Publication d'une arborescence de fichiers dans un projet GitLab (API REST v4, bibliothèque standard).

Aucun binaire git ni bibliothèque tierce : urllib + ssl. Fonctionne avec GitLab self-managed ≥ 17.

Algorithme de synchronisation (sync) :
1. lecture de l'arbre de la branche de référence (GET /repository/tree?recursive=true, paginé) : pour chaque
   fichier, l'identifiant de blob Git (SHA-1 de « blob <taille>\\0<contenu> ») ;
2. calcul local du même SHA pour chaque fichier produit : create (absent), update (SHA différent) ;
   delete : fichiers présents dans le dépôt, gérés par l'export précédent (liste managed_files de
   _codex/manifest.json) mais plus produits ; jamais un fichier ajouté à la main ;
3. aucune différence : rien n'est envoyé (pas de commit vide, pas de pipeline) ;
4. sinon un seul commit atomique (POST /repository/commits, contenu en base64) :
   - mode « commit » : directement sur la branche cible ;
   - mode « mr » : sur la branche d'export, reconstruite depuis la branche cible (start_branch + force),
     puis merge request ouverte vers la cible : mise à jour si elle existe, création sinon.

Authentification : Project Access Token (rôle Developer, scope api) dans l'en-tête PRIVATE-TOKEN.
Réseau : proxy HTTPS facultatif (avec identifiants), autorité de certification personnalisée facultative.
"""
import base64
import hashlib
import json
import posixpath
import ssl
import time

import urllib.request as urlreq
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from .i18n import _

USER_AGENT = "codex-gitlab-export"
MANIFEST = "_codex/manifest.json"


class GitLabError(Exception):
    """Erreur GitLab ou réseau, avec code HTTP (0 = réseau) et message lisible."""

    def __init__(self, message, status=0, body=None):
        Exception.__init__(self, message)
        self.status = status
        self.body = body


def blob_sha(data):
    """Identifiant de blob Git d'un contenu (identique au champ « id » de l'API tree de GitLab)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def proxy_url_with_auth(proxy, user="", password=""):
    """Ajoute les identifiants à l'URL du proxy (http://user:pass@hôte:port) s'ils sont fournis."""
    if not proxy or not user:
        return proxy
    p = urlsplit(proxy)
    host = p.netloc.split("@")[-1]
    return urlunsplit((p.scheme, "%s:%s@%s" % (quote(user, safe=""), quote(password or "", safe=""), host),
                       p.path, p.query, p.fragment))


class Client(object):
    """Client minimal de l'API GitLab v4 pour un projet.

    url : URL de l'instance (https://gitlab.exemple.fr) ; project : chemin (groupe/projet) ou identifiant ;
    token : Project Access Token ; proxy : URL du proxy HTTPS ou « » ; ca_file : fichier PEM d'AC ou « » ;
    verify : vérifier le certificat (True recommandé) ; timeout : secondes par requête.
    """

    def __init__(self, url, project, token, proxy="", ca_file="", verify=True, timeout=60, opener=None):
        self.base = url.rstrip("/") + "/api/v4"
        self.project = str(project).strip().strip("/")
        self.pid = quote(self.project, safe="")
        self.token = token
        self.timeout = timeout
        self.calls = 0
        if opener is not None:  # tests
            self.opener = opener
            return
        if verify:
            ctx = ssl.create_default_context(cafile=ca_file or None)
        else:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        handlers = [urlreq.HTTPSHandler(context=ctx)]
        # Proxy explicite, ou aucun proxy (on ignore volontairement les variables d'environnement du
        # processus Splunk, pour que le comportement ne dépende que de la configuration de la cible).
        handlers.append(urlreq.ProxyHandler({"http": proxy, "https": proxy} if proxy else {}))
        self.opener = urlreq.build_opener(*handlers)

    # -- transport --------------------------------------------------------------------------------------
    def request(self, method, path, params=None, body=None, raw=False, retries=3):
        """Appel de l'API. path : relatif à /api/v4 (« /projects/:id/... »). Retour : (objet JSON | octets,
        en-têtes). Reprises : 429 (Retry-After) et erreurs 5xx/réseau sur les lectures (GET) seulement ;
        une écriture n'est jamais rejouée automatiquement (risque de double commit)."""
        url = self.base + path
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        attempt = 0
        while True:
            attempt += 1
            req = urlreq.Request(url, data=data, method=method)
            req.add_header("PRIVATE-TOKEN", self.token)
            req.add_header("User-Agent", USER_AGENT)
            req.add_header("Accept", "application/json")
            if data is not None:
                req.add_header("Content-Type", "application/json")
            self.calls += 1
            try:
                resp = self.opener.open(req, timeout=self.timeout)
                content = resp.read()
                headers = dict((k.lower(), v) for k, v in resp.headers.items())
                if raw:
                    return content, headers
                return (json.loads(content.decode("utf-8")) if content else None), headers
            except HTTPError as e:
                content = e.read() if hasattr(e, "read") else b""
                status = e.code
                if status == 429 and attempt <= retries:
                    try:
                        wait = min(int(e.headers.get("Retry-After") or 5), 60)
                    except (TypeError, ValueError):
                        wait = 5
                    time.sleep(wait)
                    continue
                if status >= 500 and method == "GET" and attempt <= retries:
                    time.sleep(2 * attempt)
                    continue
                raise GitLabError(self._message(status, content), status, content)
            except (URLError, OSError, ssl.SSLError) as e:
                if method == "GET" and attempt <= retries:
                    time.sleep(2 * attempt)
                    continue
                reason = getattr(e, "reason", e)
                raise GitLabError(_("GitLab injoignable : %s") % reason, 0)

    @staticmethod
    def _message(status, content):
        """Message d'erreur lisible à partir de la réponse GitLab (« message » ou « error »)."""
        detail = ""
        try:
            j = json.loads(content.decode("utf-8"))
            detail = j.get("message") or j.get("error") or ""
            if isinstance(detail, (dict, list)):
                detail = json.dumps(detail, ensure_ascii=False)
        except Exception:
            detail = (content or b"")[:300].decode("utf-8", "replace")
        hint = {401: _("jeton invalide, expiré ou révoqué"),
                403: _("droits insuffisants (rôle du jeton, scope api, branche protégée ?)"),
                404: _("projet, branche ou fichier introuvable (ou jeton sans accès au projet)")}.get(status, "")
        return "HTTP %d%s%s" % (status, " — " + hint if hint else "", " : " + str(detail) if detail else "")

    # -- lectures ---------------------------------------------------------------------------------------
    def project_info(self):
        p, _h = self.request("GET", "/projects/%s" % self.pid)
        return p

    def token_info(self):
        """Informations du jeton (nom, scopes, expiration) ; None si l'instance ne les fournit pas."""
        try:
            t, _h = self.request("GET", "/personal_access_tokens/self", retries=0)
            return t
        except GitLabError:
            return None

    def branch(self, name):
        """Branche (dict) ou None si elle n'existe pas."""
        try:
            b, _h = self.request("GET", "/projects/%s/repository/branches/%s" % (self.pid, quote(name, safe="")))
            return b
        except GitLabError as e:
            if e.status == 404:
                return None
            raise

    def tree(self, ref, path=""):
        """{chemin complet: sha du blob} des fichiers de la branche, sous path (« » = tout le dépôt),
        récursif, toutes pages. Dossier absent : {}."""
        out, page = {}, "1"
        while page:
            params = {"ref": ref, "recursive": "true", "per_page": 100, "page": page}
            if path:
                params["path"] = path
            try:
                items, h = self.request("GET", "/projects/%s/repository/tree" % self.pid, params)
            except GitLabError as e:
                if e.status == 404:  # dépôt vide (aucun commit) ou branche absente
                    return {}
                raise
            for it in items or []:
                if it.get("type") == "blob":
                    out[it["path"]] = it["id"]
            page = h.get("x-next-page") or ""
        return out

    def file_raw(self, path, ref):
        """Contenu brut d'un fichier (octets) ou None s'il n'existe pas."""
        try:
            data, _h = self.request("GET", "/projects/%s/repository/files/%s/raw" % (self.pid, quote(path, safe="")),
                                    {"ref": ref}, raw=True)
            return data
        except GitLabError as e:
            if e.status == 404:
                return None
            raise

    def open_mr(self, source, target):
        mrs, _h = self.request("GET", "/projects/%s/merge_requests" % self.pid,
                               {"state": "opened", "source_branch": source, "target_branch": target})
        return mrs[0] if mrs else None

    # -- écritures --------------------------------------------------------------------------------------
    def commit(self, branch, message, actions, start_branch=None, force=False):
        body = {"branch": branch, "commit_message": message, "actions": actions}
        if start_branch:
            body["start_branch"] = start_branch
        if force:
            body["force"] = True
        c, _h = self.request("POST", "/projects/%s/repository/commits" % self.pid, body=body)
        return c

    def create_mr(self, source, target, title, description):
        mr, _h = self.request("POST", "/projects/%s/merge_requests" % self.pid, body={
            "source_branch": source, "target_branch": target, "title": title, "description": description,
            "remove_source_branch": True})
        return mr

    def update_mr(self, iid, title, description):
        mr, _h = self.request("PUT", "/projects/%s/merge_requests/%s" % (self.pid, iid),
                              body={"title": title, "description": description})
        return mr


def test_connection(client, branch):
    """Vérifie l'accès : projet, droits, branche cible, jeton. Retour : dict de diagnostic (lève GitLabError)."""
    p = client.project_info()
    perms = p.get("permissions") or {}
    level = max([(perms.get("project_access") or {}).get("access_level") or 0,
                 (perms.get("group_access") or {}).get("access_level") or 0])
    b = client.branch(branch) if branch else None
    tok = client.token_info()
    return {"project": p.get("path_with_namespace"), "web_url": p.get("web_url"),
            "default_branch": p.get("default_branch"), "access_level": level,
            "branch": branch, "branch_exists": b is not None,
            "branch_protected": bool(b and b.get("protected")),
            "can_push": bool(b and b.get("can_push")) if b else None,
            "token": {"name": tok.get("name"), "scopes": tok.get("scopes"), "expires_at": tok.get("expires_at")}
            if tok else None}


def _managed_set(client, ref, remote, prefix=""):
    """Fichiers (relatifs au dossier de base) que l'export a le droit de supprimer : managed_files du
    manifeste présent sur la branche (ou repli prudent si le manifeste est absent ou illisible)."""
    from .publish import is_managed_fallback
    if MANIFEST in remote:
        try:
            m = json.loads(client.file_raw(prefix + MANIFEST, ref).decode("utf-8"))
            if m.get("generator") == "codex" and isinstance(m.get("managed_files"), list):
                return set(m["managed_files"]), "manifest"
        except Exception:
            pass
    return set(p for p in remote if is_managed_fallback(p)), "fallback"


def plan(files, remote, managed, protect=()):
    """Actions nécessaires pour que la branche reflète files.

    files : {chemin: octets} produits ; remote : {chemin: sha} du dépôt ; managed : chemins supprimables ;
    protect : préfixes jamais supprimés (site, CI). Retour : (actions API, résumé {create, update, delete, same})."""
    actions, summary = [], {"create": [], "update": [], "delete": [], "same": 0}
    for p in sorted(files):
        data = files[p]
        if p not in remote:
            kind = "create"
        elif remote[p] != blob_sha(data):
            kind = "update"
        else:
            summary["same"] += 1
            continue
        summary[kind].append(p)
        actions.append({"action": kind, "file_path": p, "encoding": "base64",
                        "content": base64.b64encode(data).decode("ascii")})
    for p in sorted(set(remote) - set(files)):
        if p in managed and not any(p == x or p.startswith(x.rstrip("/") + "/") for x in protect):
            summary["delete"].append(p)
            actions.append({"action": "delete", "file_path": p})
    return actions, summary


def norm_base(base):
    """Dossier de base normalisé (« documentation », « a/b ») ou « » pour la racine."""
    b = (base or "").replace("\\", "/").strip().strip("/")
    return "/".join(x for x in b.split("/") if x and x != ".")


def sync(client, files, target_branch, mode="mr", export_branch="codex/export", message="",
         mr_title="", mr_description="", dry_run=False, protect=(".codex-site", ".gitlab-ci.yml"), progress=None,
         base=""):
    """Publie files dans le projet. Voir le docstring du module.

    files : chemins RELATIFS au dossier de base ; base : dossier du dépôt qui reçoit l'export (« » = racine).
    Rien n'est lu, écrit ni supprimé hors de ce dossier (le .gitlab-ci.yml racine du projet n'est pas touché).
    mode : « commit » (direct sur target_branch) ou « mr » (export_branch + merge request vers target_branch).
    dry_run : calcule le plan sans rien écrire. progress : fonction(texte) appelée aux étapes.
    Retour : dict {status: unchanged|planned|committed, summary, commit, mr, managed_source, ...}.
    """
    say = progress or (lambda m: None)
    if mode not in ("mr", "commit"):
        raise GitLabError(_("mode de publication inconnu : %s") % mode)
    say(_("Lecture de la branche %s") % target_branch)
    base = norm_base(base)
    prefix = base + "/" if base else ""
    tb = client.branch(target_branch)
    full = client.tree(target_branch, base) if tb else {}
    remote = dict((p[len(prefix):], h) for p, h in full.items() if p.startswith(prefix))
    managed, msrc = _managed_set(client, target_branch, remote, prefix) if remote else (set(), "empty")
    actions, summary = plan(files, remote, managed, protect)
    if prefix:  # chemins complets dans le dépôt
        for a in actions:
            a["file_path"] = prefix + a["file_path"]
        for k in ("create", "update", "delete"):
            summary[k] = [prefix + p for p in summary[k]]
    res = {"status": "unchanged", "mode": mode, "target_branch": target_branch, "summary": summary,
           "managed_source": msrc, "files": len(files), "commit": None, "mr": None,
           "branch_exists": tb is not None, "base": base}
    if not actions:
        if mode == "mr":
            mr = client.open_mr(export_branch, target_branch)
            if mr:
                res["mr"] = {"iid": mr.get("iid"), "web_url": mr.get("web_url"), "state": "unchanged"}
        return res
    if dry_run:
        res["status"] = "planned"
        return res
    if tb is None and mode == "mr":
        # Dépôt vide ou branche cible absente : une MR n'a pas de base ; premier export en commit direct.
        raise GitLabError(_("la branche cible %s n'existe pas : créez-la (ou faites un premier export en mode commit)")
                          % target_branch, 404)
    if mode == "commit":
        say(_("Commit de %d fichier(s) sur %s") % (len(actions), target_branch))
        c = client.commit(target_branch, message, actions)
        res.update(status="committed", commit={"id": c.get("id"), "short_id": c.get("short_id"),
                                               "web_url": c.get("web_url"), "branch": target_branch})
        return res
    say(_("Commit de %d fichier(s) sur %s (depuis %s)") % (len(actions), export_branch, target_branch))
    c = client.commit(export_branch, message, actions, start_branch=target_branch, force=True)
    res.update(status="committed", commit={"id": c.get("id"), "short_id": c.get("short_id"),
                                           "web_url": c.get("web_url"), "branch": export_branch})
    say(_("Merge request vers %s") % target_branch)
    mr = client.open_mr(export_branch, target_branch)
    if mr:
        mr = client.update_mr(mr["iid"], mr_title, mr_description)
        state = "updated"
    else:
        try:
            mr = client.create_mr(export_branch, target_branch, mr_title, mr_description)
            state = "created"
        except GitLabError as e:
            if e.status != 409:
                raise
            mr = client.open_mr(export_branch, target_branch) or {}
            state = "updated"
    res["mr"] = {"iid": mr.get("iid"), "web_url": mr.get("web_url"), "state": state}
    return res


def site_paths(files):
    """Chemins du kit de site (.codex-site/, .gitlab-ci.yml) présents dans files."""
    return [p for p in files if p == ".gitlab-ci.yml" or p.startswith(".codex-site/")]


def normpath(p):
    return posixpath.normpath(p).lstrip("/")
