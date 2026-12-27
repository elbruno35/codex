"""Détection du profil (rôles) de l'instance Splunk qui exécute codex : un seul paquet pour tous les tiers.

Le profil est un ENSEMBLE de rôles (une instance peut en cumuler : HF + deployment server, SH + DS…) :
  universal_forwarder, cloud_sh, cluster_manager, indexer_peer, cluster_search_head, shc_member, shc_captain,
  shc_deployer, deployment_server, heavy_forwarder, indexer, search_head, standalone.

Signaux, du plus fiable au moins fiable (REST si une clé de session est disponible, sinon fichiers) :
  0 produit (etc/splunk.version : PRODUCT=splunkforwarder -> UF, non pris en charge) ;
  1 Splunk Cloud (server/info instance_type = cloud) ;
  2 cluster d'indexeurs (cluster/config mode, sinon server.conf [clustering] mode) ;
  3 SHC (shcluster/member/info répond ; captain/info) ;
  4 deployer (server_roles shc_deployer, sinon etc/shcluster/apps non vide hors SHC) ;
  5 deployment server (server_roles deployment_server, sinon serverclass.conf avec une classe) ;
  6 HF = forwarding tcpout actif ET pas d'indexation locale ET aucun rôle de recherche ET pas pair :
    server_roles « heavyweight_forwarder » n'est pas fiable (souvent absent) et outputs.conf seul ne prouve
    rien (SH, DS, MC transmettent aussi leurs journaux internes) ;
  7 indexeur non clusterisé (réception splunktcp, pas de forwarding) ;
  8 search head (server_roles search_head, ou pairs de recherche déclarés).
Les replis « fichiers » lisent etc/system/local puis default/ et local/ des apps (sans précédence btool
complète) : ils ne servent que sans clé de session.
Module autonome (bibliothèque standard), testable avec un faux appel REST.
"""
import os
import re

from . import confsyntax as CS  # règle commune de lecture des .conf

SEARCH_ROLES = {"search_head", "cluster_search_head", "shc_member", "shc_captain"}
COLLECTOR_ROLES = {"heavy_forwarder", "indexer_peer", "indexer", "cluster_manager", "shc_deployer", "deployment_server"}
# Rôle court annoncé dans les instantanés (filtre snapshot_roles côté search head), par ordre de priorité.
SHORT = (("heavy_forwarder", "hf"), ("indexer_peer", "idx"), ("indexer", "idx"), ("cluster_manager", "cm"),
         ("shc_deployer", "deployer"), ("deployment_server", "ds"), ("cloud_sh", "cloud"), ("shc_member", "sh"),
         ("search_head", "sh"), ("standalone", "aio"))


FORCED = {"aio": {"standalone"}, "standalone": {"standalone"}, "hf": {"heavy_forwarder"},
          "idx": {"indexer_peer"}, "indexer": {"indexer"}, "cm": {"cluster_manager"}, "deployer": {"shc_deployer"},
          "ds": {"deployment_server"}, "sh": {"search_head"}, "shc": {"shc_member"}}


def apply_forced(prof, role):
    """role de codex_collector.conf (TA) (aio, hf, idx, cm, deployer, ds, sh, shc) : remplace les rôles détectés ;
    auto / force / vide : inchangé. Les rôles détectés restent dans detected_roles."""
    r = (role or "").strip().lower()
    if r not in FORCED:
        return prof
    roles = set(FORCED[r])
    return dict(prof, detected_roles=prof.get("roles"), roles=sorted(roles), role=short_role(roles),
                collector_node=is_collector_node(roles), forced_role=r)


DETECTOR = 2  # version des règles de détection : un cache role.json d'une version antérieure est ignoré


def short_role(roles):
    if "standalone" in roles:
        return "aio"
    for r, s in SHORT:
        if r in roles:
            return s
    return "aio"


def is_collector_node(roles):
    """Instance de collecte pure (aucun rôle de recherche) : interface et analyse inutiles par défaut."""
    roles = set(roles)
    return bool(roles & COLLECTOR_ROLES) and not (roles & (SEARCH_ROLES | {"standalone", "cloud_sh"}))


# --- lecture minimale de fichiers .conf ------------------------------------------------------------------

def read_conf(path):
    """{stanza: {clé: valeur}} d'un fichier .conf (règle commune : module confsyntax)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return CS.read_text(fh.read())
    except OSError:
        return {}


def conf_layers(splunk_home, name):
    """Couches d'un fichier .conf, de la plus faible à la plus forte (approximation sans btool) :
    system/default, apps/*/default, apps/*/local, system/local."""
    etc = os.path.join(splunk_home, "etc")
    paths = [os.path.join(etc, "system", "default", name)]
    apps = os.path.join(etc, "apps")
    try:
        names = sorted(os.listdir(apps))
    except OSError:
        names = []
    paths += [os.path.join(apps, a, "default", name) for a in names]
    paths += [os.path.join(apps, a, "local", name) for a in names]
    paths.append(os.path.join(etc, "system", "local", name))
    return [p for p in paths if os.path.isfile(p)]


def merged_conf(splunk_home, name):
    out = {}
    for p in conf_layers(splunk_home, name):
        for st, kv in read_conf(p).items():
            out.setdefault(st, {}).update(kv)
    return out


def _true(v):
    return str(v).strip().lower() in ("1", "true", "yes", "t", "y")


def _read_kv(path):
    out = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def _content(obj):
    try:
        return obj["entry"][0]["content"] or {}
    except (KeyError, IndexError, TypeError):
        return {}


# --- détection --------------------------------------------------------------------------------------------

def detect(splunk_home, rest=None):
    """Profil de l'instance : {roles (liste triée), role (court), method, signals, guid, server_name,
    cluster_label, shcluster_label, site, splunk_version}.

    rest : fonction(chemin) -> dict JSON ou None (None = endpoint absent / non autorisé). Sans rest, seuls
    les fichiers sont lus."""
    etc = os.path.join(splunk_home, "etc")
    roles, sig = set(), {}
    prof = {"method": "rest" if rest else "disk", "signals": sig, "detector": DETECTOR}
    ver = _read_kv(os.path.join(etc, "splunk.version"))
    inst = _read_kv(os.path.join(etc, "instance.cfg"))
    server = merged_conf(splunk_home, "server.conf")
    prof["guid"] = inst.get("guid") or ""
    prof["server_name"] = (server.get("general") or {}).get("serverName") or ""
    prof["splunk_version"] = ver.get("VERSION") or ""
    if ver.get("PRODUCT") == "splunkforwarder":
        roles.add("universal_forwarder")
        return _finish(prof, roles)
    info = _content(rest("/services/server/info")) if rest else {}
    sroles = set(info.get("server_roles") or [])
    sig["server_roles"] = sorted(sroles)
    if info.get("guid"):
        prof["guid"] = info["guid"]
    if info.get("serverName"):
        prof["server_name"] = info["serverName"]
    if info.get("version"):
        prof["splunk_version"] = info["version"]
    if str(info.get("instance_type") or "").lower() == "cloud" or \
            str((server.get("general") or {}).get("instanceType") or "").lower() == "cloud":
        roles.add("cloud_sh")
        return _finish(prof, roles)
    # 2. Cluster d'indexeurs.
    mode = ""
    if rest:
        mode = str(_content(rest("/services/cluster/config")).get("mode") or "")
    if not mode or mode == "disabled":
        mode = str((server.get("clustering") or {}).get("mode") or mode)
    sig["cluster_mode"] = mode
    if mode in ("manager", "master"):
        roles.add("cluster_manager")
    elif mode in ("peer", "slave"):
        roles.add("indexer_peer")
    elif mode == "searchhead":
        roles.add("cluster_search_head")
    if "cluster_master" in sroles or "cluster_manager" in sroles:
        roles.add("cluster_manager")
    if "cluster_slave" in sroles or "cluster_peer" in sroles:
        roles.add("indexer_peer")
    prof["cluster_label"] = (server.get("clustering") or {}).get("cluster_label") or ""
    prof["site"] = (server.get("general") or {}).get("site") or ""
    # 3. SHC.
    shc = (server.get("shclustering") or {})
    member = None
    if rest:
        member = rest("/services/shcluster/member/info")
    if (member and _content(member)) or "shc_member" in sroles or \
            (shc and not _true(shc.get("disabled", "0")) and (shc.get("conf_deploy_fetch_url") or shc.get("mgmt_uri"))):
        roles.add("shc_member")
        if "shc_captain" in sroles:
            roles.add("shc_captain")
    prof["shcluster_label"] = shc.get("shcluster_label") or ""
    # 4. Deployer.
    sh_apps = os.path.join(etc, "shcluster", "apps")
    if "shc_deployer" in sroles or ("shc_member" not in roles and os.path.isdir(sh_apps) and
                                    any(not n.startswith(".") for n in os.listdir(sh_apps))):
        roles.add("shc_deployer")
    # 5. Deployment server.
    sc = merged_conf(splunk_home, "serverclass.conf")
    if "deployment_server" in sroles or any(k.startswith("serverClass:") for k in sc):
        roles.add("deployment_server")
    # 6-8. Recherche / forwarding / indexation.
    dist = merged_conf(splunk_home, "distsearch.conf")
    peers = (dist.get("distributedSearch") or {}).get("servers") or ""
    search_like = bool(sroles & {"search_head", "cluster_search_head", "shc_member", "shc_captain"}) or \
        bool(roles & SEARCH_ROLES) or bool(peers.strip())
    outputs = merged_conf(splunk_home, "outputs.conf")
    tcpout = outputs.get("tcpout") or {}
    groups = [k for k in outputs if k.startswith("tcpout:") and not _true((outputs[k] or {}).get("disabled", "0"))]
    fwd = bool(groups) and not _true(tcpout.get("disabled", "0"))
    idx_local = _true((outputs.get("indexAndForward") or {}).get("index", "0")) or _true(tcpout.get("indexAndForward", "0"))
    sig.update(forwarding=fwd, index_and_forward=idx_local, search_peers=bool(peers.strip()))
    inputs = merged_conf(splunk_home, "inputs.conf")
    receives = any(k.startswith("splunktcp") and not _true((inputs[k] or {}).get("disabled", "0")) for k in inputs)
    sig["receives_s2s"] = receives
    if "heavyweight_forwarder" in sroles and not search_like:
        roles.add("heavy_forwarder")
    elif fwd and not idx_local and not search_like and "indexer_peer" not in roles and "cluster_manager" not in roles \
            and "shc_deployer" not in roles:
        roles.add("heavy_forwarder")
    elif receives and not fwd and "indexer_peer" not in roles:
        roles.add("indexer")
    if search_like:
        roles.add("search_head")
    # Indexeur hors cluster et/ou deployment server sans autre rôle : en pratique un all-in-one (il reçoit des
    # forwarders sur splunktcp, sert parfois de deployment server, et on y cherche ses propres données).
    # « standalone » en plus : interface active, collecteur inactif (collector = on pour le forcer).
    if roles and roles <= {"indexer", "deployment_server"}:
        roles.add("standalone")
    return _finish(prof, roles)


def _finish(prof, roles):
    if not roles:
        roles.add("standalone")
    prof["roles"] = sorted(roles)
    prof["role"] = short_role(roles)
    prof["collector_node"] = is_collector_node(roles)
    return prof


def roots_for(splunk_home, roles):
    """Racines lues par le collecteur selon le profil : [(chemin, type, nom de racine)]."""
    etc = os.path.join(splunk_home, "etc")
    out = [(os.path.join(etc, "apps"), "apps", "apps"), (os.path.join(etc, "system"), "system", "system")]
    roles = set(roles)
    if "indexer_peer" in roles:
        for d in ("peer-apps", "slave-apps"):
            if os.path.isdir(os.path.join(etc, d)):
                out.append((os.path.join(etc, d), "apps", "peer-apps"))
                break
    if "cluster_manager" in roles:
        for d in ("manager-apps", "master-apps"):
            if os.path.isdir(os.path.join(etc, d)):
                out.append((os.path.join(etc, d), "apps", "manager-apps"))
                break
    if "shc_deployer" in roles and os.path.isdir(os.path.join(etc, "shcluster", "apps")):
        out.append((os.path.join(etc, "shcluster", "apps"), "apps", "shcluster"))
    if "deployment_server" in roles and os.path.isdir(os.path.join(etc, "deployment-apps")):
        out.append((os.path.join(etc, "deployment-apps"), "apps", "deployment-apps"))
    return out


def parse_roots(splunk_home, spec):
    """Racines explicites (codex_collector.conf (TA) roots = apps,peer-apps,…) -> [(chemin, type, nom)]."""
    etc = os.path.join(splunk_home, "etc")
    table = {"apps": ("apps", "apps"), "system": ("system", "system"), "peer-apps": ("peer-apps", "apps"),
             "manager-apps": ("manager-apps", "apps"), "shcluster": (os.path.join("shcluster", "apps"), "apps"),
             "deployment-apps": ("deployment-apps", "apps")}
    out = []
    for name in re.split(r"[,\s]+", spec or ""):
        if name in table:
            rel, kind = table[name]
            out.append((os.path.join(etc, rel), kind, name))
    return out
