"""Préférences de l'utilisateur codex (langue, thème) : KV store de l'app, une entrée par compte Splunk.

Collection « codex_user_prefs » (collections.conf), clé = nom d'utilisateur, champs lang (auto|fr|en) et
theme (auto|light|dark). Lecture et écriture par le handler REST avec le jeton système, toujours pour
l'utilisateur de la session (jamais un autre compte) : aucun droit KV store n'est requis côté utilisateur.
Renvoie aussi les valeurs par défaut de l'app (codex_settings.conf : default_lang, default_theme), le thème
du compte Splunk (user-prefs.conf [general] theme) et le statut administrateur (admin / sc_admin / codex_admin),
utilisé pour réserver l'édition des tableaux de bord et la page Configuration.
"""
import json
from urllib.parse import quote

APP = "codex"
COLLECTION = "codex_user_prefs"
LANGS = ("auto", "fr", "en")
THEMES = ("auto", "light", "dark")


def _req(path, key, method="GET", jsonbody=None):
    import splunk.rest as R
    url = path + ("&" if "?" in path else "?") + "output_mode=json"
    kw = {"sessionKey": key, "method": method, "raiseAllErrors": False}
    if jsonbody is not None:
        kw["jsonargs"] = json.dumps(jsonbody)
    try:
        resp, content = R.simpleRequest(url, **kw)
    except Exception as e:  # noqa: BLE001
        # splunk.rest lève ResourceNotFound (404) même avec raiseAllErrors=False : une entrée absente
        # (préférences jamais enregistrées) est un cas normal, pas une erreur du handler.
        from codex_publish import rest_error_status
        status = rest_error_status(e)
        if not status:
            raise
        return status, {}
    status = int(getattr(resp, "status", 0) or resp.get("status", 0))
    try:
        return status, json.loads(content) if content else {}
    except (TypeError, ValueError):
        return status, {}


def context(user_key, user=None, system_key=None):
    """(utilisateur, rôles, capacités) de la session.

    1) authentication/current-context avec le jeton de l'utilisateur ;
    2) repli, si cet appel échoue (jeton utilisateur absent ou refusé) : fiche du compte de la session
       (authentication/users/<utilisateur>) lue avec le jeton système. Le nom vient de la session transmise
       par splunkd, jamais du client.
    """
    if user_key:
        try:
            st, obj = _req("/services/authentication/current-context", user_key)
        except Exception:  # noqa: BLE001  (repli ci-dessous)
            st, obj = 0, {}
        if st == 200 and obj.get("entry"):
            c = obj["entry"][0].get("content") or {}
            return c.get("username"), list(c.get("roles") or []), list(c.get("capabilities") or [])
    if user and system_key:
        st, obj = _req("/services/authentication/users/%s" % quote(user, safe=""), system_key)
        if st == 200 and obj.get("entry"):
            c = obj["entry"][0].get("content") or {}
            return user, list(c.get("roles") or []), list(c.get("capabilities") or [])
    return None, [], []


def is_admin(roles, caps):
    """Administrateur de l'app : rôles admin / sc_admin, capacité codex_admin (rôle codex_admin) ou
    admin_all_objects. Commande l'entrée Configuration du menu et l'édition des tableaux de bord."""
    return "admin" in roles or "sc_admin" in roles or "codex_admin" in caps or "admin_all_objects" in caps


# ---------------------------------------------------------------------------------- Profils et menu latéral
# Entrées du menu latéral (noms des vues) dans l'ordre d'affichage. « search » = recherche Splunk dans l'app.
MENU_VIEWS = ("codex_dashboard", "codex_sourcetype", "codex_metrics", "codex_health", "codex_alerts",
              "codex_overlay", "codex_governance", "codex_config", "search")
ADMIN_VIEWS = ("codex_config", "search")
# Menu par défaut de chaque profil (remplacé par menu_datamgmt / menu_user de codex_settings.conf).
DEFAULT_MENU = {"datamgmt": MENU_VIEWS, "user": tuple(v for v in MENU_VIEWS if v not in ADMIN_VIEWS)}
# Paramètres que le profil Data management peut modifier (capacité codex_curate) : lookup des relais,
# regroupement des TA par technologie, nom affiché dans les exports.
CURATE_KEYS = ("relay_lookup", "mapping_list", "source_label")


def profile(roles, caps):
    """Profil de l'app : « admin » (Administrateur), « datamgmt » (Data management, capacité codex_curate)
    ou « user » (Utilisateur). Établi sur les capacités effectives (rôles hérités compris)."""
    if is_admin(roles, caps):
        return "admin"
    return "datamgmt" if "codex_curate" in caps else "user"


def rights(roles, caps):
    """Actions permises : admin (Configuration complète, menu par rôle), curate (configuration partielle),
    export (exports manuels), gitlab / confluence (configuration des cibles et exports)."""
    adm = is_admin(roles, caps)
    return {"admin": adm,
            "curate": adm or "codex_curate" in caps,
            "export": adm or "codex_export" in caps,
            "gitlab": adm or "codex_gitlab" in caps,
            "confluence": adm or "codex_confluence" in caps}


def _views(text, default):
    if text is None:
        return list(default)
    return [v for v in (x.strip() for x in str(text).split(",")) if v in MENU_VIEWS]


def menu_config(settings):
    """Menu configuré : {"datamgmt": [vues], "user": [vues], "roles": {rôle Splunk: [vues]}}.

    menu_datamgmt / menu_user : vues séparées par des virgules (absent = menu par défaut du profil, vide = aucune
    entrée) ; menu_roles : rôles Splunk supplémentaires, « role=vue|vue;role2=vue ». Les noms inconnus sont ignorés."""
    out = {"datamgmt": _views(settings.get("menu_datamgmt"), DEFAULT_MENU["datamgmt"]),
           "user": _views(settings.get("menu_user"), DEFAULT_MENU["user"]), "roles": {}}
    for part in (settings.get("menu_roles") or "").split(";"):
        if "=" not in part:
            continue
        role, views = part.split("=", 1)
        role = role.strip()
        if valid_role(role):
            out["roles"][role] = _views(views.replace("|", ","), ())
    return out


def valid_role(role):
    import re
    return bool(re.match(r"^[a-z0-9][a-z0-9_.-]{0,99}$", role or ""))


def menu_for(settings, roles, caps):
    """Entrées du menu latéral de l'utilisateur : toutes pour un administrateur ; sinon menu de son profil, complété
    par celui des rôles Splunk supplémentaires qu'il possède. Les entrées d'administration ne sont proposées
    qu'aux profils qui peuvent les ouvrir (Configuration : Administrateur et Data management)."""
    prof = profile(roles, caps)
    if prof == "admin":
        return list(MENU_VIEWS)
    conf = menu_config(settings)
    allowed = set(conf[prof])
    for r in roles:
        allowed.update(conf["roles"].get(r, ()))
    if prof != "datamgmt":
        allowed.discard("codex_config")
    return [v for v in MENU_VIEWS if v in allowed]


# ------------------------------------------------------------------------- Onglets de la page Configuration
# doc : lookup des relais, TA et regroupement, nom affiché dans les exports ; collect : source de la configuration,
# synchronisation, fichiers analysés, génération de la configuration du TA ; exports : cibles GitLab et Confluence ;
# access : menu et onglets par rôle, droits, exposition de l'API ; general : langue et thème, journaux.
CONFIG_TABS = ("doc", "collect", "exports", "access", "general")


def _tabs(text, default):
    if text is None:
        return list(default)
    return [x for x in (y.strip() for y in str(text).split(",")) if x in CONFIG_TABS]


def tabs_config(settings):
    """Onglets configurés : {"datamgmt": [onglets], "roles": {rôle Splunk: [onglets]}}. tabs_datamgmt absent = tous,
    vide = aucun ; tabs_roles : « role=onglet|onglet;role2=onglet » (rôles supplémentaires, comme menu_roles)."""
    out = {"datamgmt": _tabs(settings.get("tabs_datamgmt"), CONFIG_TABS), "roles": {}}
    for part in (settings.get("tabs_roles") or "").split(";"):
        if "=" not in part:
            continue
        role, tabs = part.split("=", 1)
        role = role.strip()
        if valid_role(role):
            out["roles"][role] = _tabs(tabs.replace("|", ","), ())
    return out


def tabs_for(settings, roles, caps):
    """Onglets de la page Configuration ouverts à l'utilisateur : tous pour un administrateur ; pour Data management,
    ceux de son profil complétés par ceux de ses rôles Splunk supplémentaires ; aucun pour un Utilisateur (la page
    Configuration ne lui est pas ouverte). Le serveur s'en sert aussi : sans l'onglet « doc », Data management ne
    peut plus enregistrer ses trois paramètres."""
    prof = profile(roles, caps)
    if prof == "admin":
        return list(CONFIG_TABS)
    if prof != "datamgmt":
        return []
    conf = tabs_config(settings)
    allowed = set(conf["datamgmt"])
    for r in roles:
        allowed.update(conf["roles"].get(r, ()))
    return [x for x in CONFIG_TABS if x in allowed]


def splunk_theme(user, user_key):
    """Thème du compte Splunk : default_system_theme (défaut), light ou dark."""
    st, obj = _req("/servicesNS/%s/user-prefs/data/user-prefs/general" % quote(user, safe=""), user_key)
    if st == 200 and obj.get("entry"):
        return (obj["entry"][0].get("content") or {}).get("theme") or "default_system_theme"
    return "default_system_theme"


def _kv(sys_key, user=None):
    base = "/servicesNS/nobody/%s/storage/collections/data/%s" % (APP, COLLECTION)
    return base + ("/" + quote(user, safe="") if user else "")


def read(sys_key, user):
    """Préférences enregistrées de l'utilisateur ({} si aucune ou KV store indisponible)."""
    st, obj = _req(_kv(sys_key, user), sys_key)
    if st == 200 and isinstance(obj, dict):
        return {"lang": obj.get("lang") or "auto", "theme": obj.get("theme") or "auto"}
    return {}


def write(sys_key, user, changes):
    """Met à jour les préférences de l'utilisateur. Retour : (ok, préférences complètes)."""
    cur = read(sys_key, user)
    new = {"lang": cur.get("lang", "auto"), "theme": cur.get("theme", "auto")}
    if changes.get("lang") in LANGS:
        new["lang"] = changes["lang"]
    if changes.get("theme") in THEMES:
        new["theme"] = changes["theme"]
    body = dict(new, _key=user)
    st, _o = _req(_kv(sys_key, user), sys_key, "POST", body)   # mise à jour de l'entrée existante
    if st == 404:
        st, _o = _req(_kv(sys_key), sys_key, "POST", body)       # création
    return st in (200, 201), new
