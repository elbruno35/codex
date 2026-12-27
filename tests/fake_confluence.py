"""Faux Confluence en mémoire pour les tests (Data Center : /rest/api ; Cloud : /wiki/api/v2 + /wiki/rest/api).

Couvre ce qu'utilise codex.confluence : espaces, utilisateur courant, pages (création, lecture, recherche par
titre, enfants, mise à jour avec contrôle de version, suppression), étiquettes, pièces jointes (multipart)."""
import base64
import email
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

TOKEN = "pat-secret"
EMAIL = "bot@exemple.fr"


class Store(object):
    def __init__(self):
        self.spaces = {"SOC": {"id": "98765", "key": "SOC", "name": "SOC détection"}}
        self.pages = {}       # id -> {id, title, space, parent, body, version, message, labels, attachments}
        self.seq = 1000
        self.writes = 0

    def nid(self):
        self.seq += 1
        return str(self.seq)

    def by_title(self, space, title):
        for p in self.pages.values():
            if p["space"] == space and p["title"] == title:
                return p
        return None


S = Store()


def reset():
    S.__init__()
    # Page parente existante, créée à la main.
    S.pages["500"] = {"id": "500", "title": "Accueil SOC", "space": "SOC", "parent": None, "body": "<p>x</p>",
                      "version": 1, "message": "", "labels": set(), "attachments": {}}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj=None):
        b = json.dumps(obj).encode() if obj is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _auth(self):
        a = self.headers.get("Authorization") or ""
        if a == "Bearer " + TOKEN:
            return True
        if a.startswith("Basic ") and base64.b64decode(a[6:]).decode() == "%s:%s" % (EMAIL, TOKEN):
            return True
        return False

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _v1(self, p, expand=True):
        return {"id": p["id"], "type": "page", "title": p["title"], "space": {"key": p["space"]},
                "version": {"number": p["version"], "message": p["message"]},
                "ancestors": [{"id": p["parent"]}] if p["parent"] else []}

    def _v2(self, p):
        return {"id": p["id"], "title": p["title"], "spaceId": S.spaces[p["space"]]["id"], "parentId": p["parent"],
                "status": "current", "version": {"number": p["version"], "message": p["message"]}}

    def handle_any(self, method):
        if not self._auth():
            return self._send(401, {"message": "unauthorized"})
        u = urlsplit(self.path)
        q = dict((k, v[0]) for k, v in parse_qs(u.query).items())
        path = u.path
        cloud = path.startswith("/wiki/")
        if cloud:
            path = path[len("/wiki"):]
        raw = self._body() if method in ("POST", "PUT") else b""
        if path == "/rest/api/user/current":
            return self._send(200, {"displayName": "Bot codex", "username": "bot"})
        m = re.match(r"^/rest/api/space/([^/]+)$", path)
        if m:
            sp = S.spaces.get(m.group(1))
            return self._send(200, sp) if sp else self._send(404, {"message": "no space"})
        if path == "/api/v2/spaces":
            return self._send(200, {"results": [S.spaces[k] for k in q.get("keys", "").split(",") if k in S.spaces]})
        sid2key = dict((v["id"], k) for k, v in S.spaces.items())
        # ---- pages v2 (Cloud)
        if path == "/api/v2/pages" and method == "GET":
            key = sid2key.get(q.get("space-id"))
            p = S.by_title(key, q.get("title"))
            return self._send(200, {"results": [self._v2(p)] if p else [], "_links": {}})
        if path == "/api/v2/pages" and method == "POST":
            b = json.loads(raw)
            key = sid2key[b["spaceId"]]
            if S.by_title(key, b["title"]):
                return self._send(400, {"errors": [{"title": "A page with this title already exists"}]})
            pid = S.nid()
            S.pages[pid] = {"id": pid, "title": b["title"], "space": key, "parent": b.get("parentId"), "body": b["body"]["value"],
                            "version": 1, "message": "", "labels": set(), "attachments": {}}
            S.writes += 1
            return self._send(200, self._v2(S.pages[pid]))
        m = re.match(r"^/api/v2/pages/(\d+)(/children)?$", path)
        if m:
            p = S.pages.get(m.group(1))
            if not p:
                return self._send(404, {"errors": [{"title": "not found"}]})
            if m.group(2):
                kids = [self._v2(c) for c in S.pages.values() if c["parent"] == p["id"]]
                for k in kids:
                    k.pop("version")  # comme Cloud : liste sans version
                return self._send(200, {"results": kids, "_links": {}})
            if method == "GET":
                return self._send(200, self._v2(p))
            if method == "PUT":
                b = json.loads(raw)
                if b["version"]["number"] != p["version"] + 1:
                    return self._send(409, {"errors": [{"title": "version conflict"}]})
                p.update(title=b["title"], body=b["body"]["value"], version=b["version"]["number"],
                         message=b["version"].get("message", ""), parent=b.get("parentId", p["parent"]))
                S.writes += 1
                return self._send(200, self._v2(p))
            if method == "DELETE":
                del S.pages[p["id"]]
                S.writes += 1
                return self._send(204)
        # ---- pages v1 (Data Center)
        if path == "/rest/api/content" and method == "GET":
            p = S.by_title(q.get("spaceKey"), q.get("title"))
            return self._send(200, {"results": [self._v1(p)] if p else [], "_links": {}})
        if path == "/rest/api/content" and method == "POST":
            b = json.loads(raw)
            key = b["space"]["key"]
            if S.by_title(key, b["title"]):
                return self._send(400, {"message": "A page with this title already exists"})
            pid = S.nid()
            S.pages[pid] = {"id": pid, "title": b["title"], "space": key,
                            "parent": (b.get("ancestors") or [{}])[-1].get("id"), "body": b["body"]["storage"]["value"],
                            "version": 1, "message": (b.get("version") or {}).get("message", ""), "labels": set(),
                            "attachments": {}}
            S.writes += 1
            return self._send(200, self._v1(S.pages[pid]))
        m = re.match(r"^/rest/api/content/(\d+)(/child/page|/label|/child/attachment(?:/(\d+)/data)?)?$", path)
        if m:
            p = S.pages.get(m.group(1))
            if not p:
                # pièce jointe supprimée par son identifiant
                for pg in S.pages.values():
                    for n, a in list(pg["attachments"].items()):
                        if a["id"] == m.group(1) and method == "DELETE":
                            del pg["attachments"][n]
                            return self._send(204)
                return self._send(404, {"message": "not found"})
            sub = m.group(2) or ""
            if sub == "/child/page":
                kids = [self._v1(c) for c in S.pages.values() if c["parent"] == p["id"]]
                return self._send(200, {"results": kids, "_links": {}})
            if sub == "/label":
                if method == "POST":
                    for lb in json.loads(raw):
                        p["labels"].add(lb["name"])
                    return self._send(200, {"results": []})
                return self._send(200, {"results": [{"name": x, "prefix": "global"} for x in sorted(p["labels"])], "_links": {}})
            if sub.startswith("/child/attachment"):
                if method == "GET":
                    return self._send(200, {"results": [{"id": a["id"], "title": n, "metadata": {"comment": a["comment"]}}
                                                        for n, a in sorted(p["attachments"].items())], "_links": {}})
                if self.headers.get("X-Atlassian-Token") != "no-check":
                    return self._send(403, {"message": "XSRF check failed"})
                msg = email.message_from_bytes(b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + raw)
                fname, data, comment = None, None, ""
                for part in msg.walk():
                    if part.get_content_maintype() == "multipart":
                        continue
                    name = part.get_param("name", header="content-disposition")
                    if name == "file":
                        fname, data = part.get_filename(), part.get_payload(decode=True)
                    elif name == "comment":
                        comment = part.get_payload(decode=True).decode()
                if m.group(3):
                    for n, a in p["attachments"].items():
                        if a["id"] == m.group(3):
                            a.update(data=data, comment=comment)
                else:
                    if fname in p["attachments"]:
                        return self._send(400, {"message": "attachment exists"})
                    p["attachments"][fname] = {"id": S.nid(), "data": data, "comment": comment}
                S.writes += 1
                return self._send(200, {"results": []})
            if method == "GET":
                return self._send(200, self._v1(p))
            if method == "PUT":
                b = json.loads(raw)
                if b["version"]["number"] != p["version"] + 1:
                    return self._send(409, {"message": "version conflict"})
                p.update(title=b["title"], body=b["body"]["storage"]["value"], version=b["version"]["number"],
                         message=b["version"].get("message", ""),
                         parent=(b.get("ancestors") or [{"id": p["parent"]}])[-1].get("id"))
                S.writes += 1
                return self._send(200, self._v1(p))
            if method == "DELETE":
                del S.pages[p["id"]]
                S.writes += 1
                return self._send(204)
        return self._send(404, {"message": "no route %s %s" % (method, path)})

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")

    def do_PUT(self):
        self.handle_any("PUT")

    def do_DELETE(self):
        self.handle_any("DELETE")


def start(port=0):
    reset()
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
