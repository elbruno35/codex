"""Source de configuration « instantanés » (TA-codex) : synchronisation et reconstruction.

Paramètres (codex_settings.conf, page Configuration > Source de la configuration) :
  config_source = auto | local | snapshot
                                     auto (défaut, 2.0) : instantanés dès qu'au moins un hôte en a envoyé
                                     (synchronisation faite), sinon apps de cette instance ;
                                     local : etc/apps de cette instance ;
                                     snapshot : derniers instantanés envoyés par les collecteurs.
  snapshot_index = codex             index des instantanés (même nom que l'index de l'entrée du TA-codex).
  snapshot_hosts = *                 hôtes retenus (liste séparée par des virgules, * = tous).
  snapshot_roles = hf,idx            rôles retenus (hf, idx, cm, deployer, ds…, * = tous).
  snapshot_merge_local = 1           ajoute les apps de cette instance absentes des instantanés
                                     (TA de search-time installés seulement sur le search head).
  snapshot_window_h = 26             fenêtre relue dans l'index (> full_every_hours du collecteur).
  snapshot_priority = local          app présente à la fois sur cette instance et dans un instantané :
                                     local = copie de cette instance (TA déployés aussi sur les SH),
                                     snapshot = copie de l'instantané du HF.

Synchronisation (recherche planifiée codex_snapshot_sync, route REST /snapshot_sync, bouton de la page
Configuration) : relit l'index avec le jeton système, reconstitue le dernier état de chaque hôte et l'écrit
dans la collection KV store codex_snapshot (répliquée entre membres du cluster de search heads). Chaque
processus (handler REST, commande | codex) reconstruit ensuite un arbre local
$SPLUNK_HOME/var/run/codex/snapshot/<génération>/<hôte>/apps/… à partir de la collection, quand la
génération change ; le moteur l'analyse comme une racine de configuration ordinaire.
"""
import hashlib
import json
import os
import re
import shutil
import time
from urllib.parse import quote

import codex_common as TC
from codex import snapshot as SN

COLLECTION = "codex_snapshot"
META_KEY = "__meta__"
SNAP_DIR = os.path.join(TC.SPLUNK_HOME, "var", "run", "codex", "snapshot")
INDEX_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,79}$")
META_TTL = 30.0
_MEM = {"meta": None, "at": 0.0, "dir": None, "gen": None}


def params(s=None):
    s = s or TC.settings()
    try:
        window = max(1.0, min(24.0 * 30, float(s.get("snapshot_window_h") or 26)))
    except ValueError:
        window = 26.0
    configured = (s.get("config_source") or "auto").strip()
    if configured not in ("auto", "local", "snapshot"):
        configured = "auto"
    return {"source": effective_source(configured), "configured": configured,
            "index": (s.get("snapshot_index") or "codex").strip(),
            "hosts": [h.strip() for h in (s.get("snapshot_hosts") or "*").split(",") if h.strip()] or ["*"],
            "roles": [h.strip() for h in (s.get("snapshot_roles") or "hf,idx").split(",") if h.strip()] or ["*"],
            "merge_local": (s.get("snapshot_merge_local") or "1") in ("1", "true"),
            "priority": "snapshot" if (s.get("snapshot_priority") or "local") == "snapshot" else "local",
            "window_h": window}


def effective_source(configured):
    """Source réellement utilisée : en « auto », instantanés dès qu'une synchronisation a trouvé au moins un
    hôte (méta du KV store, cache META_TTL s, ou génération déjà reconstruite sur disque), sinon local."""
    if configured in ("local", "snapshot"):
        return configured
    try:
        m = meta()
    except Exception:  # KV store indisponible : on se fie au disque
        m = None
    if m is not None:
        # Hôtes utiles : non périmés et autres que cette instance (un all-in-one qui se serait envoyé son propre
        # instantané ne bascule pas en source « instantanés »).
        try:
            me = (TC.profile().get("server_name") or "").lower()
        except Exception:
            me = ""
        live = [h for h, i in (m.get("hosts") or {}).items() if not i.get("stale") and h.lower() != me]
        return "snapshot" if live else "local"
    return "local"


# --- KV store ------------------------------------------------------------------------------------------

def _req(path, key, method="GET", jsonbody=None, postargs=None, timeout=120):
    import splunk.rest as R
    url = path + ("&" if "?" in path else "?") + "output_mode=json"
    kw = {"sessionKey": key, "method": method, "raiseAllErrors": False, "timeout": timeout}
    if jsonbody is not None:
        kw["jsonargs"] = json.dumps(jsonbody)
    if postargs is not None:
        kw["postargs"] = postargs
    try:
        resp, content = R.simpleRequest(url, **kw)
    except Exception as e:  # noqa: BLE001  (404 levé même avec raiseAllErrors=False)
        from codex_publish import rest_error_status
        st = rest_error_status(e)
        if not st:
            raise
        return st, ""
    status = int(getattr(resp, "status", 0) or resp.get("status", 0))
    return status, content


def _kv(key_=None):
    base = "/servicesNS/nobody/%s/storage/collections/data/%s" % (TC.APP_NAME, COLLECTION)
    return base + ("/" + quote(key_, safe="") if key_ else "")


def kv_get(key, doc_key):
    st, content = _req(_kv(doc_key), key)
    if st != 200:
        return None
    try:
        return json.loads(content)
    except (TypeError, ValueError):
        return None


def kv_all(key):
    """Tous les documents (hors méta) : {clé: doc}."""
    st, content = _req(_kv() + "?limit=0", key, timeout=300)
    if st != 200:
        raise RuntimeError("KV store %s : HTTP %s" % (COLLECTION, st))
    out = {}
    for d in json.loads(content) or []:
        if d.get("_key") and d["_key"] != META_KEY:
            out[d["_key"]] = d
    return out


def kv_save(key, docs):
    """Enregistre des documents par lots (batch_save : création ou remplacement)."""
    batch, size = [], 0
    for d in docs:
        batch.append(d)
        size += len(d.get("content") or "")
        if len(batch) >= 200 or size > 8 * 1024 * 1024:
            _save_batch(key, batch)
            batch, size = [], 0
    if batch:
        _save_batch(key, batch)


def _save_batch(key, batch):
    st, content = _req(_kv() + "/batch_save", key, "POST", jsonbody=batch, timeout=300)
    if st not in (200, 201):
        raise RuntimeError("KV store %s batch_save : HTTP %s %s" % (COLLECTION, st, (content or b"")[:200]))


def kv_delete(key, doc_key):
    _req(_kv(doc_key), key, "DELETE")


# --- Synchronisation -----------------------------------------------------------------------------------

def search_events(key, index, window_h):
    """Événements du collecteur relus dans l'index (recherche export, jeton système)."""
    if not INDEX_RE.match(index):
        raise ValueError("nom d'index invalide : %s" % index)
    st, content = _req("/services/search/jobs/export", key, "POST", timeout=600, postargs={
        "search": 'search index="%s" sourcetype="%s" | fields _raw' % (index, SN.SOURCETYPE),
        "earliest_time": "-%dm" % int(window_h * 60), "latest_time": "now", "output_mode": "json"})
    if st != 200:
        raise RuntimeError("recherche dans l'index %s : HTTP %s %s" % (index, st, (content or b"")[:300]))
    text = content.decode("utf-8", "replace") if isinstance(content, bytes) else (content or "")
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        raw = (row.get("result") or {}).get("_raw")
        if not raw:
            continue
        try:
            out.append(json.loads(raw))
        except ValueError:
            continue
    return out


def sync(sys_key):
    """Synchronise la collection codex_snapshot avec l'index. Retour : méta (état par hôte)."""
    p = params()
    if not TC.CC.valid_index(p["index"]):
        raise ValueError("nom d'index invalide : %s (minuscules, chiffres, « _ » et « - », sans « - » en tête, "
                         "ni index interne de Splunk)" % p["index"])
    started = time.time()
    events = search_events(sys_key, p["index"], p["window_h"])
    prev = kv_all(sys_key)
    prev_meta = kv_get(sys_key, META_KEY) or {}
    res = SN.resolve(events, previous=prev)
    keep, hosts = {}, {}
    for h, r in sorted(res.items()):
        keep.update(r["docs"])
        if r.get("btool"):
            bk = "btool|" + hashlib.sha1(h.encode("utf-8")).hexdigest()
            keep[bk] = {"_key": bk, "kind": "btool", "host": h, "role": r["manifest"].get("role"), "content": r["btool"],
                        "sha256": r.get("btool_sha")}
        m = r["manifest"]
        hosts[h] = {"role": m.get("role"), "ts": m.get("ts"), "snapshot": m.get("snapshot"), "files": len(r["docs"]),
                    "missing": len(r["missing"]), "missing_sample": r["missing"][:20], "full": m.get("full"),
                    "collector": m.get("version"), "skipped": len(r.get("skipped") or []), "btool": bool(r.get("btool")),
                    "shared": r.get("shared") or [], "stale": False, "format": r.get("format") or 1,
                    "group": SN.group_of(h, r), "instance": r.get("instance") or {},
                    "roots": sorted(set(e[0] for e in r.get("entries") or [])),
                    # apps analysables : racine apps (et peer-apps sur un pair d'indexeurs)
                    "apps": sorted(set(d["app"] for d in r["docs"].values()
                                       if d.get("app") and d["app"] != "_system"
                                       and (d.get("root") or "apps") in ("apps", "peer-apps")))}
    # Hôtes absents de la fenêtre (collecteur arrêté, HF éteint) : dernier état conservé, signalé périmé.
    for h, info in (prev_meta.get("hosts") or {}).items():
        if h not in hosts:
            hosts[h] = dict(info, stale=True)
            for k, d in prev.items():
                if d.get("host") == h:
                    keep[k] = d
    changed = [d for k, d in keep.items() if (prev.get(k) or {}).get("sha256") != d.get("sha256") or k not in prev]
    removed = [k for k in prev if k not in keep]
    if changed:
        kv_save(sys_key, changed)
    for k in removed:
        kv_delete(sys_key, k)
    gen = hashlib.sha1(json.dumps(sorted((k, d.get("sha256")) for k, d in keep.items())).encode("utf-8")).hexdigest()[:16]
    meta = {"_key": META_KEY, "generation": gen, "synced_at": time.time(), "index": p["index"], "window_h": p["window_h"],
            "events": len(events), "hosts": hosts, "written": len(changed), "removed": len(removed),
            "duration": round(time.time() - started, 1), "formats": sorted(set(i.get("format") or 1 for i in hosts.values())),
            # Dérives entre instances jumelles (pool de HF, pairs, membres) : mêmes fichiers, empreintes différentes.
            "drift": SN.drift({h: r for h, r in res.items()}, limit=300)}
    kv_save(sys_key, [meta])
    _MEM.update(meta=meta, at=time.time())
    return meta


# --- Reconstruction locale -----------------------------------------------------------------------------

def meta(key=None):
    """Méta de la dernière synchronisation (cache mémoire META_TTL s), ou None."""
    now = time.time()
    if _MEM["meta"] is not None and now - _MEM["at"] < META_TTL:
        return _MEM["meta"]
    key = key or TC.SESSION.get("key")
    m = kv_get(key, META_KEY) if key else None
    if m is None and _MEM["meta"] is not None and not key:
        return _MEM["meta"]
    _MEM.update(meta=m, at=now)
    return m


def local_dir(key=None):
    """Arbre local de la génération courante (reconstruit depuis la collection au besoin), ou None."""
    m = meta(key)
    gen = (m or {}).get("generation")
    if not gen:
        return _existing()
    target = os.path.join(SNAP_DIR, gen)
    if os.path.isfile(os.path.join(target, ".complete")):
        return target
    key = key or TC.SESSION.get("key")
    if not key:
        return _existing()
    docs = kv_all(key)
    tmp = target + ".tmp%d" % os.getpid()
    shutil.rmtree(tmp, ignore_errors=True)
    SN.materialize(tmp, [d for d in docs.values() if d.get("kind") != "btool"],
                   dict((d["host"], d.get("content")) for d in docs.values() if d.get("kind") == "btool"))
    with open(os.path.join(tmp, ".meta.json"), "w", encoding="utf-8") as fh:
        json.dump(m, fh)
    open(os.path.join(tmp, ".complete"), "w").close()
    try:
        os.rename(tmp, target)
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)  # autre processus plus rapide : sa copie est identique
    # Ménage : on garde les deux dernières générations (un autre processus peut encore lire l'avant-dernière).
    gens = sorted((d for d in os.listdir(SNAP_DIR) if os.path.isfile(os.path.join(SNAP_DIR, d, ".complete"))),
                  key=lambda d: os.path.getmtime(os.path.join(SNAP_DIR, d)))
    for old in gens[:-2]:
        shutil.rmtree(os.path.join(SNAP_DIR, old), ignore_errors=True)
    return target


def _existing():
    """Génération la plus récente déjà reconstruite sur disque (sans accès au KV store)."""
    try:
        gens = [d for d in os.listdir(SNAP_DIR) if os.path.isfile(os.path.join(SNAP_DIR, d, ".complete"))]
    except OSError:
        return None
    if not gens:
        return None
    return os.path.join(SNAP_DIR, max(gens, key=lambda d: os.path.getmtime(os.path.join(SNAP_DIR, d))))


def _wanted(name, patterns):
    return "*" in patterns or name in patterns


def analyzer_sources(s=None):
    """(racines [(chemin, étiquette)], fichiers d'inputs des HF, génération) selon config_source."""
    p = params(s)
    if p["source"] != "snapshot":
        return [(TC.APPS_DIR, "SH")], [], None
    d = local_dir()
    local = [(TC.APPS_DIR, "SH")] if p["merge_local"] else []
    if not d:
        return local, [], "none"
    roots = []
    try:
        with open(os.path.join(d, ".meta.json"), encoding="utf-8") as fh:
            m = json.load(fh) or {}
    except (OSError, ValueError):
        m = {}
    hosts = m.get("hosts") or {}
    chosen = [h for h in hosts if _wanted(h, p["hosts"]) and _wanted(hosts[h].get("role") or "", p["roles"])]
    # Le plus récent en dernier : pour une app présente sur plusieurs hôtes, son instantané l'emporte.
    chosen.sort(key=lambda h: hosts[h].get("ts") or 0)
    inputs = []
    for h in chosen:
        sh = SN.safe_name(h)
        label = (hosts[h].get("role") or "hf").upper()
        roots.append((os.path.join(d, sh, "apps"), label))
        # Pair d'indexeurs : apps du bundle (etc/peer-apps), prioritaires sur ses etc/apps.
        if os.path.isdir(os.path.join(d, sh, "peer-apps")):
            roots.append((os.path.join(d, sh, "peer-apps"), label))
        f = os.path.join(d, "_inputs", sh + ".txt")
        if os.path.isfile(f):
            inputs.append(f)
    # Pour une app présente dans plusieurs racines, la dernière l'emporte (codex.conf.load_apps) :
    # priorité « local » = apps de cette instance en dernier ; « snapshot » = instantanés en dernier.
    roots = roots + local if p["priority"] == "local" else local + roots
    return roots, inputs, "%s:%s:%s" % (os.path.basename(d), ",".join(chosen), p["priority"])


def status(key=None):
    """État pour la page Configuration et les documents : paramètres, méta, hôtes retenus, âge."""
    p = params()
    m = None
    try:
        m = meta(key)
    except Exception:  # KV store indisponible
        m = None
    hosts = (m or {}).get("hosts") or {}
    now = time.time()
    rows = []
    for h, i in sorted(hosts.items()):
        apps = i.get("apps") or []
        # TA propres aux HF : présents dans l'instantané mais pas installés sur cette instance (avec la
        # priorité « local », les TA présents des deux côtés sont documentés depuis la copie locale).
        hf_only = [a for a in apps if not os.path.isdir(os.path.join(TC.APPS_DIR, a))
                   and a not in ("codex", "TA-codex")]
        rows.append(dict(i, host=h, age_h=round((now - (i.get("ts") or 0)) / 3600.0, 1) if i.get("ts") else None,
                         used=p["source"] == "snapshot" and _wanted(h, p["hosts"]) and _wanted(i.get("role") or "", p["roles"]),
                         hf_only=hf_only, also_local=sum(1 for a in apps if os.path.isdir(os.path.join(TC.APPS_DIR, a))),
                         apps=None))
    return {"params": p, "meta": {k: v for k, v in (m or {}).items() if k not in ("hosts", "drift")} if m else None,
            "hosts": rows, "drift": (m or {}).get("drift") or []}


def label(lang=None):
    """Libellé de source pour les documents : « Instantanés des HF : h1, h2 »."""
    st = status()
    used = [r for r in st["hosts"] if r.get("used")]
    if not used:
        return TC._("Instantanés des HF : aucun instantané synchronisé", lang)
    # Sans date : le libellé figure dans les documents exportés (GitLab, Confluence), qui ne doivent changer que
    # si la configuration change (l'âge de chaque instantané est affiché dans la page Configuration).
    return TC._("Instantanés des HF : %s", lang) % ", ".join(r["host"] for r in used)
