"""Faux GitLab (API v4 minimale) pour les tests : projets, branches, arbre paginé, fichiers bruts,
commits multi-actions (create/update/delete, start_branch, force), merge requests, jeton."""
import base64, hashlib, json, threading, re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, unquote

TOKEN = "glpat-test"
class Repo:
    def __init__(self):
        self.branches = {"main": {"README.md": b"hello\n", "notes/perso.md": b"perso\n"}}
        self.protected = {"main"}
        self.can_push_protected = False
        self.mrs = []
        self.commits = []
        self.requests = []
REPO = Repo()

def sha(b): return hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj, headers=None, raw=None):
        body = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json" if raw is None else "text/plain")
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def handle_req(self, method):
        u = urlsplit(self.path); q = dict((k, v[0]) for k, v in parse_qs(u.query).items())
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"null") if n else None
        REPO.requests.append((method, u.path, q, body))
        if self.headers.get("PRIVATE-TOKEN") != TOKEN:
            return self._send(401, {"message": "401 Unauthorized"})
        m = re.match(r"^/api/v4/projects/([^/]+)(/.*)?$", u.path)
        if u.path == "/api/v4/personal_access_tokens/self":
            return self._send(200, {"name": "codex-export", "scopes": ["api"], "expires_at": "2027-06-30"})
        if not m: return self._send(404, {"message": "404 Not Found"})
        pid = unquote(m.group(1)); rest = m.group(2) or ""
        if pid != "soc/codex-docs": return self._send(404, {"message": "404 Project Not Found"})
        if rest == "":
            return self._send(200, {"path_with_namespace": pid, "web_url": "https://gl.test/soc/codex-docs", "default_branch": "main",
                                    "permissions": {"project_access": {"access_level": 30}, "group_access": None}})
        mb = re.match(r"^/repository/branches/(.+)$", rest)
        if mb:
            b = unquote(mb.group(1))
            if b not in REPO.branches: return self._send(404, {"message": "404 Branch Not Found"})
            prot = b in REPO.protected
            return self._send(200, {"name": b, "protected": prot, "can_push": (not prot) or REPO.can_push_protected})
        if rest == "/repository/tree":
            b = REPO.branches.get(q.get("ref"))
            if b is None: return self._send(404, {"message": "404 Tree Not Found"})
            items = [{"id": sha(v), "name": p.split("/")[-1], "type": "blob", "path": p, "mode": "100644"} for p, v in sorted(b.items())]
            per = int(q.get("per_page", 20)); page = int(q.get("page", 1))
            chunk = items[(page - 1) * per: page * per]
            nxt = str(page + 1) if page * per < len(items) else ""
            return self._send(200, chunk, {"X-Next-Page": nxt})
        mf = re.match(r"^/repository/files/(.+)/raw$", rest)
        if mf:
            b = REPO.branches.get(q.get("ref")) or {}
            p = unquote(mf.group(1))
            if p not in b: return self._send(404, {"message": "404 File Not Found"})
            return self._send(200, None, raw=b[p])
        if rest == "/repository/commits" and method == "POST":
            br = body["branch"]
            if br in REPO.protected and not REPO.can_push_protected:
                return self._send(403, {"message": "You are not allowed to push into this branch"})
            if body.get("start_branch") and (body.get("force") or br not in REPO.branches):
                tree = dict(REPO.branches[body["start_branch"]])
            elif br in REPO.branches:
                tree = dict(REPO.branches[br])
            else:
                return self._send(400, {"message": "You can only create or edit files when you are on a branch"})
            if not body["actions"]: return self._send(400, {"message": "actions is empty"})
            for a in body["actions"]:
                p = a["file_path"]
                if a["action"] == "create":
                    if p in tree: return self._send(400, {"message": "A file with this name already exists"})
                    tree[p] = base64.b64decode(a["content"])
                elif a["action"] == "update":
                    if p not in tree: return self._send(400, {"message": "A file with this name doesn't exist"})
                    tree[p] = base64.b64decode(a["content"])
                elif a["action"] == "delete":
                    if p not in tree: return self._send(400, {"message": "A file with this name doesn't exist"})
                    del tree[p]
            REPO.branches[br] = tree
            cid = hashlib.sha1(json.dumps(sorted(tree)).encode() + str(len(REPO.commits)).encode()).hexdigest()
            REPO.commits.append((br, body["commit_message"], len(body["actions"])))
            return self._send(201, {"id": cid, "short_id": cid[:8], "web_url": "https://gl.test/soc/codex-docs/-/commit/" + cid})
        if rest == "/merge_requests" and method == "GET":
            res = [m for m in REPO.mrs if m["state"] == q.get("state", m["state"]) and m["source_branch"] == q.get("source_branch") and m["target_branch"] == q.get("target_branch")]
            return self._send(200, res)
        if rest == "/merge_requests" and method == "POST":
            if any(m["state"] == "opened" and m["source_branch"] == body["source_branch"] for m in REPO.mrs):
                return self._send(409, {"message": ["Another open merge request already exists"]})
            mr = dict(body, iid=len(REPO.mrs) + 1, state="opened", web_url="https://gl.test/soc/codex-docs/-/merge_requests/%d" % (len(REPO.mrs) + 1))
            REPO.mrs.append(mr); return self._send(201, mr)
        mm = re.match(r"^/merge_requests/(\d+)$", rest)
        if mm and method == "PUT":
            mr = REPO.mrs[int(mm.group(1)) - 1]; mr.update(body); return self._send(200, mr)
        return self._send(404, {"message": "404 not handled " + rest})
    def do_GET(self): self.handle_req("GET")
    def do_POST(self): self.handle_req("POST")
    def do_PUT(self): self.handle_req("PUT")

def start(port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
