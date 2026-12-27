"""Publication de la documentation des TA dans Confluence (Data Center / Server et Cloud), bibliothèque standard.

Organisation dans l'espace cible :
  [page parente facultative]
    └─ page racine (titre configurable, ex. « Documentation des TA Splunk ») : index des technologies
         ├─ une page par technologie (titre : préfixe + nom, ex. « TA · linux ») : même contenu que l'export
         │  Word (cartouche, synthèse, schémas en pièces jointes, TA, sourcetypes, champs, alertes…)
         └─ page « Contrôles et gouvernance » : toutes les alertes, synthèse et constats de gouvernance

Pages gérées : étiquette (label) « codex-managed ». CODEX ne modifie et ne supprime QUE des pages portant cette
étiquette : une page de même titre créée à la main est signalée en conflit et laissée intacte. Les pages
gérées sous la racine qui ne sont plus produites (technologie renommée ou fusionnée) vont à la corbeille
(option delete_obsolete).

Ce qui est envoyé : l'empreinte SHA-1 du contenu (corps + pièces jointes) est écrite dans le message de
version de la page (« codex:<sha1> ») ; une page dont l'empreinte n'a pas changé n'est pas réécrite (aucune
nouvelle version, aucune notification). Les pièces jointes portent leur empreinte en commentaire et ne sont
renvoyées que si elles ont changé.

API :
- Data Center / Server (kind = dc) : /rest/api/content (v1), jeton d'accès personnel (PAT) en Bearer ;
- Cloud (kind = cloud) : pages en API v2 (/wiki/api/v2/pages), étiquettes et pièces jointes en API v1
  (/wiki/rest/api/content/…, seules disponibles pour l'écriture), e-mail + jeton API en Basic.
Réseau : proxy HTTPS facultatif (avec identifiants), autorité de certification personnalisée facultative.
"""
import base64
import hashlib
import json
import ssl
import time
import uuid
from xml.sax.saxutils import escape as _xesc

import urllib.request as urlreq
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode

from .i18n import _

USER_AGENT = "codex-confluence-export"
LABEL = "codex-managed"
HASH_PREFIX = "codex:"


class ConfluenceError(Exception):
    """Erreur Confluence ou réseau, avec code HTTP (0 = réseau) et message lisible."""

    def __init__(self, message, status=0, body=None):
        Exception.__init__(self, message)
        self.status = status
        self.body = body


def sha1(data):
    return hashlib.sha1(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


def page_hash(page):
    """Empreinte d'une page : titre, corps et pièces jointes (nom + empreinte), triés."""
    h = hashlib.sha1()
    h.update(page["title"].encode("utf-8") + b"\0" + page["body"].encode("utf-8"))
    for name in sorted(page.get("attachments") or {}):
        h.update(b"\0" + name.encode("utf-8") + b"\0" + sha1(page["attachments"][name]).encode("ascii"))
    return h.hexdigest()


# ===================================================================================================== client

class Client(object):
    """Client minimal Confluence pour un espace.

    kind : « dc » (Data Center / Server) ou « cloud » ; url : URL de base (https://confluence.exemple.fr,
    éventuellement avec un contexte /confluence ; Cloud : https://site.atlassian.net) ; space : clé d'espace ;
    token : PAT (dc) ou jeton API (cloud) ; user : e-mail du compte (cloud seulement) ; proxy, ca_file,
    verify, timeout : comme pour GitLab."""

    def __init__(self, kind, url, space, token, user="", proxy="", ca_file="", verify=True, timeout=60, opener=None):
        self.kind = "cloud" if kind == "cloud" else "dc"
        base = url.rstrip("/")
        if self.kind == "cloud" and not base.endswith("/wiki"):
            base += "/wiki"
        self.base = base
        self.space = space.strip()
        self.calls = 0
        self.timeout = timeout
        if self.kind == "cloud":
            self.auth = "Basic " + base64.b64encode(("%s:%s" % (user, token)).encode("utf-8")).decode("ascii")
        else:
            self.auth = "Bearer " + token
        self._space_id = None
        if opener is not None:  # tests
            self.opener = opener
            return
        if verify:
            ctx = ssl.create_default_context(cafile=ca_file or None)
        else:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        handlers = [urlreq.HTTPSHandler(context=ctx),
                    urlreq.ProxyHandler({"http": proxy, "https": proxy} if proxy else {})]
        self.opener = urlreq.build_opener(*handlers)

    # -- transport --------------------------------------------------------------------------------------
    def request(self, method, path, params=None, body=None, files=None, retries=3):
        """Appel REST ; path relatif à l'URL de base (« /rest/api/… », « /api/v2/… »). files : {nom: (octets,
        commentaire)} pour un envoi multipart (pièces jointes). Reprises : 429 et 5xx/réseau sur GET seulement."""
        url = self.base + path
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params)
        headers = {"Authorization": self.auth, "User-Agent": USER_AGENT, "Accept": "application/json"}
        data = None
        if files is not None:
            boundary = "codex" + uuid.uuid4().hex
            parts = []
            for name, (content, comment) in files.items():
                parts.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
                              "Content-Type: %s\r\n\r\n" % (boundary, name.replace('"', ""), _mime(name))).encode("utf-8")
                             + content + b"\r\n")
                parts.append(("--%s\r\nContent-Disposition: form-data; name=\"comment\"\r\n\r\n%s\r\n"
                              % (boundary, comment)).encode("utf-8"))
                parts.append(("--%s\r\nContent-Disposition: form-data; name=\"minorEdit\"\r\n\r\ntrue\r\n"
                              % boundary).encode("utf-8"))
            parts.append(("--%s--\r\n" % boundary).encode("utf-8"))
            data = b"".join(parts)
            headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
            headers["X-Atlassian-Token"] = "no-check"
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        attempt = 0
        while True:
            attempt += 1
            req = urlreq.Request(url, data=data, method=method)
            for k, v in headers.items():
                req.add_header(k, v)
            self.calls += 1
            try:
                resp = self.opener.open(req, timeout=self.timeout)
                content = resp.read()
                return json.loads(content.decode("utf-8")) if content else None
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
                raise ConfluenceError(self._message(status, content), status, content)
            except (URLError, OSError, ssl.SSLError) as e:
                if method == "GET" and attempt <= retries:
                    time.sleep(2 * attempt)
                    continue
                raise ConfluenceError(_("Confluence injoignable : %s") % getattr(e, "reason", e), 0)

    @staticmethod
    def _message(status, content):
        msg = ""
        try:
            obj = json.loads(content.decode("utf-8"))
            if isinstance(obj, dict):
                msg = obj.get("message") or ""
                if not msg and obj.get("errors"):
                    e0 = obj["errors"][0]
                    msg = e0.get("title") or e0.get("detail") or e0.get("message") or json.dumps(e0)[:200]
        except (ValueError, AttributeError, UnicodeDecodeError):
            msg = (content or b"")[:200].decode("utf-8", "replace")
        hints = {401: _("authentification refusée : jeton invalide ou expiré (Cloud : e-mail + jeton API)"),
                 403: _("droits insuffisants dans l'espace (ajout / modification / suppression de pages)"),
                 404: _("introuvable : URL, clé d'espace ou page parente incorrecte, ou droits insuffisants")}
        base = hints.get(status, "HTTP %s" % status)
        return "%s%s" % (base, (" — " + msg) if msg else "")

    def _v1(self, path):
        return "/rest/api" + path

    def _paged(self, path, params):
        """Toutes les entrées d'une liste paginée (v1 : start/limit ; v2 : curseur _links.next)."""
        out, params = [], dict(params)
        if self.kind == "cloud" and path.startswith("/api/v2"):
            nxt = path
            while nxt:
                r = self.request("GET", nxt, params)
                out += r.get("results") or []
                link = (r.get("_links") or {}).get("next")
                nxt, params = (link[len("/wiki"):] if link and link.startswith("/wiki") else link), None
            return out
        start = 0
        while True:
            params.update(start=start, limit=params.get("limit", 100))
            r = self.request("GET", path, params)
            res = r.get("results") or []
            out += res
            if len(res) < params["limit"] or not (r.get("_links") or {}).get("next"):
                return out
            start += len(res)

    # -- espace, pages ----------------------------------------------------------------------------------
    def space_info(self):
        """{key, name, id} de l'espace ; ConfluenceError 404 s'il n'existe pas ou n'est pas visible."""
        if self.kind == "cloud":
            r = self.request("GET", "/api/v2/spaces", {"keys": self.space})
            res = r.get("results") or []
            if not res:
                raise ConfluenceError(_("espace %s introuvable ou non visible avec ce compte") % self.space, 404)
            self._space_id = res[0]["id"]
            return {"key": res[0].get("key"), "name": res[0].get("name"), "id": res[0]["id"]}
        r = self.request("GET", self._v1("/space/%s" % quote(self.space, safe="")))
        return {"key": r.get("key"), "name": r.get("name"), "id": r.get("id")}

    def space_id(self):
        if self._space_id is None:
            self.space_info()
        return self._space_id

    def current_user(self):
        r = self.request("GET", self._v1("/user/current"))
        return r.get("displayName") or r.get("username") or r.get("publicName") or r.get("email") or "?"

    def _norm(self, p):
        """Page -> {id, title, version, message, parent}."""
        v = p.get("version") or {}
        parent = p.get("parentId")
        if parent is None and p.get("ancestors"):
            parent = p["ancestors"][-1].get("id")
        return {"id": str(p["id"]), "title": p.get("title"), "version": int(v.get("number") or 1),
                "message": v.get("message") or "", "parent": str(parent) if parent else None}

    def get_page(self, pid):
        if self.kind == "cloud":
            return self._norm(self.request("GET", "/api/v2/pages/%s" % pid))
        return self._norm(self.request("GET", self._v1("/content/%s" % pid), {"expand": "version,ancestors"}))

    def find_page(self, title):
        """Page de ce titre dans l'espace (titres uniques par espace), ou None."""
        if self.kind == "cloud":
            r = self.request("GET", "/api/v2/pages", {"space-id": self.space_id(), "title": title, "status": "current"})
            res = r.get("results") or []
        else:
            r = self.request("GET", self._v1("/content"), {"spaceKey": self.space, "title": title, "type": "page",
                                                            "expand": "version,ancestors"})
            res = r.get("results") or []
        return self._norm(res[0]) if res else None

    def children(self, pid):
        if self.kind == "cloud":
            res = self._paged("/api/v2/pages/%s/children" % pid, {"limit": 250})
            # La liste des enfants ne donne pas toujours la version : relue page par page au besoin.
            return [self.get_page(c["id"]) if not c.get("version") else self._norm(dict(c, parentId=pid)) for c in res]
        return [self._norm(c) for c in self._paged(self._v1("/content/%s/child/page" % pid), {"expand": "version,ancestors"})]

    def labels(self, pid):
        r = self._paged(self._v1("/content/%s/label" % pid), {"limit": 200})
        return set(x.get("name") for x in r)

    def add_label(self, pid, name=LABEL):
        self.request("POST", self._v1("/content/%s/label" % pid), body=[{"prefix": "global", "name": name}])

    def create_page(self, title, body, parent_id, message=""):
        if self.kind == "cloud":
            payload = {"spaceId": self.space_id(), "status": "current", "title": title,
                       "body": {"representation": "storage", "value": body}}
            if parent_id:
                payload["parentId"] = str(parent_id)
            r = self.request("POST", "/api/v2/pages", body=payload)
        else:
            payload = {"type": "page", "title": title, "space": {"key": self.space},
                       "body": {"storage": {"value": body, "representation": "storage"}}}
            if parent_id:
                payload["ancestors"] = [{"id": str(parent_id)}]
            if message:
                payload["version"] = {"number": 1, "message": message}
            r = self.request("POST", self._v1("/content"), body=payload)
        return str(r["id"])

    def update_page(self, page, title, body, parent_id, message):
        n = page["version"] + 1
        if self.kind == "cloud":
            payload = {"id": page["id"], "status": "current", "title": title,
                       "body": {"representation": "storage", "value": body},
                       "version": {"number": n, "message": message}}
            if parent_id:
                payload["parentId"] = str(parent_id)
            self.request("PUT", "/api/v2/pages/%s" % page["id"], body=payload)
        else:
            payload = {"id": page["id"], "type": "page", "title": title, "space": {"key": self.space},
                       "body": {"storage": {"value": body, "representation": "storage"}},
                       "version": {"number": n, "message": message}}
            if parent_id:
                payload["ancestors"] = [{"id": str(parent_id)}]
            self.request("PUT", self._v1("/content/%s" % page["id"]), body=payload)

    def delete_page(self, pid):
        """Mise à la corbeille de l'espace (récupérable par un administrateur de l'espace)."""
        if self.kind == "cloud":
            self.request("DELETE", "/api/v2/pages/%s" % pid)
        else:
            self.request("DELETE", self._v1("/content/%s" % pid))

    # -- pièces jointes ---------------------------------------------------------------------------------
    def attachments(self, pid):
        """{nom: {id, comment}} des pièces jointes de la page."""
        res = self._paged(self._v1("/content/%s/child/attachment" % pid), {"limit": 200, "expand": "version,metadata"})
        return dict((a.get("title"), {"id": str(a["id"]), "comment": ((a.get("metadata") or {}).get("comment") or "")})
                    for a in res)

    def put_attachment(self, pid, name, data, comment, existing_id=None):
        path = "/content/%s/child/attachment" % pid + ("/%s/data" % existing_id if existing_id else "")
        self.request("POST", self._v1(path), files={name: (data, comment)})

    def delete_attachment(self, att_id):
        self.request("DELETE", self._v1("/content/%s" % att_id))


def _mime(name):
    n = name.lower()
    return "image/png" if n.endswith(".png") else "image/svg+xml" if n.endswith(".svg") else "application/octet-stream"


# ================================================================================================ diagnostic

def test_connection(client, parent_id=""):
    """Diagnostic : compte, espace, page parente. Retour : dict (lève ConfluenceError en cas d'échec)."""
    out = {"kind": client.kind, "base": client.base, "user": client.current_user()}
    sp = client.space_info()
    out["space"] = sp
    if parent_id:
        p = client.get_page(parent_id)
        out["parent"] = {"id": p["id"], "title": p["title"]}
    return out


# ============================================================================================= synchronisation

def plan_pages(root, pages):
    """Contrôle des titres (vides, doublons). Lève ValueError."""
    seen = set()
    for p in [root] + list(pages):
        t = (p.get("title") or "").strip()
        if not t:
            raise ValueError(_("titre de page vide"))
        if t.lower() in seen:
            raise ValueError(_("titre de page en double : %s") % t)
        seen.add(t.lower())


def sync(client, root, pages, parent_id="", dry_run=False, delete_obsolete=True, progress=None):
    """Publie la page racine et ses pages filles.

    root / pages : {title, body (format de stockage XHTML), attachments: {nom: octets}}.
    Retour : {status (planned|unchanged|published), root, summary {create, update, delete, same, conflict},
    pages: [{title, action, id, url}]}."""
    plan_pages(root, pages)
    say = progress or (lambda m: None)
    summary = {"create": [], "update": [], "delete": [], "same": 0, "conflict": []}
    report = []

    def upsert(page, parent, existing):
        h = page_hash(page)
        msg = HASH_PREFIX + h
        if existing is not None:
            if existing["message"].startswith(HASH_PREFIX) and existing["message"][len(HASH_PREFIX):] == h \
                    and (not parent or existing["parent"] == str(parent)):
                summary["same"] += 1
                report.append({"title": page["title"], "action": "same", "id": existing["id"]})
                return existing["id"]
            summary["update"].append(page["title"])
            report.append({"title": page["title"], "action": "update", "id": existing["id"]})
            if dry_run:
                return existing["id"]
            say(_("Mise à jour : %s") % page["title"])
            sync_attachments(client, existing["id"], page.get("attachments") or {})
            client.update_page(existing, page["title"], page["body"], parent, msg)
            return existing["id"]
        summary["create"].append(page["title"])
        report.append({"title": page["title"], "action": "create", "id": None})
        if dry_run:
            return None
        say(_("Création : %s") % page["title"])
        pid = client.create_page(page["title"], page["body"], parent, msg)
        client.add_label(pid)
        sync_attachments(client, pid, page.get("attachments") or {})
        if page.get("attachments") or client.kind == "cloud":
            # Corps relu avec les pièces jointes en place et empreinte posée dans le message de version.
            client.update_page(client.get_page(pid), page["title"], page["body"], parent, msg)
        report[-1]["id"] = pid
        return pid

    def managed(page):
        return LABEL in client.labels(page["id"])

    # 1. Page racine.
    say(_("Lecture de l'espace %s") % client.space)
    client.space_info()
    ex = client.find_page(root["title"])
    if ex is not None and not managed(ex):
        raise ConfluenceError(_("la page « %s » existe déjà dans l'espace sans l'étiquette %s : choisir un autre "
                                "titre de page racine (rien n'a été modifié)") % (root["title"], LABEL), 409)
    root_id = upsert(root, parent_id or None, ex)
    # 2. Pages filles.
    kids = {}
    if root_id:
        for c in client.children(root_id):
            kids[c["title"]] = c
    wanted = set(p["title"] for p in pages)
    for p in pages:
        cur = kids.get(p["title"])
        if cur is not None and not managed(cur):
            summary["conflict"].append(p["title"])
            report.append({"title": p["title"], "action": "conflict", "id": cur["id"]})
            continue
        if cur is None:
            other = client.find_page(p["title"])
            if other is not None:
                if not managed(other):
                    summary["conflict"].append(p["title"])
                    report.append({"title": p["title"], "action": "conflict", "id": other["id"]})
                    continue
                cur = other  # page gérée déplacée ailleurs : remise sous la racine
        upsert(p, root_id, cur)
    # 3. Pages gérées obsolètes sous la racine.
    if delete_obsolete and root_id:
        for title, c in sorted(kids.items()):
            if title not in wanted and managed(c):
                summary["delete"].append(title)
                report.append({"title": title, "action": "delete", "id": c["id"]})
                if not dry_run:
                    say(_("Corbeille : %s") % title)
                    client.delete_page(c["id"])
    changed = summary["create"] or summary["update"] or summary["delete"]
    status = "planned" if dry_run else ("published" if changed else "unchanged")
    for r in report:
        if r.get("id"):
            r["url"] = page_url(client, r["id"])
    return {"status": status, "root": {"title": root["title"], "id": root_id, "url": page_url(client, root_id) if root_id else ""},
            "summary": summary, "pages": report}


def sync_attachments(client, pid, files):
    """Envoie les pièces jointes nouvelles ou modifiées (empreinte en commentaire), retire celles que codex a
    posées et qui ne sont plus produites."""
    cur = client.attachments(pid)
    for name in sorted(files):
        data = files[name]
        comment = HASH_PREFIX + sha1(data)
        ex = cur.get(name)
        if ex and ex["comment"] == comment:
            continue
        client.put_attachment(pid, name, data, comment, ex["id"] if ex else None)
    for name, a in cur.items():
        if name not in files and a["comment"].startswith(HASH_PREFIX):
            client.delete_attachment(a["id"])


def page_url(client, pid):
    if not pid:
        return ""
    if client.kind == "cloud":
        return "%s/spaces/%s/pages/%s" % (client.base, quote(client.space, safe=""), pid)
    return "%s/pages/viewpage.action?pageId=%s" % (client.base, pid)


# ========================================================================================= format de stockage

def esc(s):
    return _xesc("" if s is None else str(s), {'"': "&quot;"})


def info_macro(text, kind="info"):
    return ('<ac:structured-macro ac:name="%s" ac:schema-version="1"><ac:rich-text-body><p>%s</p>'
            '</ac:rich-text-body></ac:structured-macro>' % (kind, esc(text)))


def status_macro(text, colour):
    return ('<ac:structured-macro ac:name="status" ac:schema-version="1"><ac:parameter ac:name="colour">%s'
            '</ac:parameter><ac:parameter ac:name="title">%s</ac:parameter></ac:structured-macro>' % (colour, esc(text)))


def page_link(title, text=None):
    return ('<ac:link><ri:page ri:content-title="%s"/><ac:plain-text-link-body><![CDATA[%s]]>'
            '</ac:plain-text-link-body></ac:link>' % (esc(title), (text or title).replace("]]>", "]] >")))


def table(headers, rows, cell=None):
    """Tableau XHTML ; cell(j, v) -> HTML de la cellule (défaut : texte échappé, retours à la ligne en <br/>)."""
    def dflt(j, v):
        if isinstance(v, (list, tuple)):
            v = ", ".join(str(x) for x in v)
        return esc(v).replace("\n", "<br/>")
    cell = cell or dflt
    return ('<table data-layout="full-width"><tbody><tr>%s</tr>%s</tbody></table>' % (
        "".join("<th>%s</th>" % esc(h) for h in headers),
        "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % cell(j, v) for j, v in enumerate(r)) for r in rows)))


SEV_COLOURS = {"bloquant": "Red", "blocking": "Red", "attention": "Yellow", "warning": "Yellow", "info": "Blue"}


def blocks_to_storage(blocks, figures, images=None, mono=None):
    """Blocs de document (document.build : mêmes blocs que l'export Word) -> format de stockage Confluence.

    figures : {id: Canvas} ; images : {id: (nom de fichier, octets)} des schémas joints (absent : schéma omis,
    légende conservée). Retour : texte XHTML."""
    from .document import sev_key
    images = images or {}
    mono = mono or {}
    out = []
    for b in blocks:
        k = b[0]
        if k == "title":
            continue  # titre de la page Confluence
        if k == "subtitle":
            out.append("<p><em>%s</em></p>" % esc(b[1]))
        elif k in ("h1", "h2", "h3", "h4"):
            out.append("<%s>%s</%s>" % (k, esc(b[1]), k))
        elif k == "p":
            out.append("<p>%s</p>" % esc(b[1]))
        elif k == "bullets":
            out.append("<ul>%s</ul>" % "".join("<li>%s</li>" % esc(i) for i in b[1]))
        elif k in ("meta", "kpis"):
            out.append(table([_("Élément"), _("Valeur")], [[a, v] for a, v in b[1]]))
        elif k == "table":
            headers, rows = b[1], b[2]
            kind = b[4] if len(b) > 4 else None
            mcols = mono.get(kind, set())

            def cell(j, v, kind=kind, mcols=mcols):
                s = "" if v is None else str(v)
                if kind == "alerts" and j == 0:
                    return status_macro(s, SEV_COLOURS.get(sev_key(s).lower(), SEV_COLOURS.get(s.lower(), "Grey")))
                if j in mcols and s:
                    return "<code>%s</code>" % esc(s).replace("\n", "<br/>")
                return esc(s).replace("\n", "<br/>")
            out.append(table(headers, rows, cell))
        elif k == "figure":
            _k, fid, caption, w, h = b
            img = images.get(fid)
            if img:
                out.append('<p><ac:image ac:width="%d" ac:align="center"><ri:attachment ri:filename="%s"/></ac:image></p>'
                           % (min(int(w or 1200), 1600), esc(img[0])))
            out.append("<p><em>%s</em></p>" % esc(caption))
    return "\n".join(out)
