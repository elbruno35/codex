"""Endpoint REST persistant /services/codex/<action>

GET  /services/codex/technologies                      liste des technologies
GET  /services/codex/technology?key=<k>                analyse complète (JSON)
GET  /services/codex/figures?key=<k>                   schémas SVG {id: {svg, w, h}}
POST /services/codex/export   {"key", "format": "docx"|"html", "images": {id: dataURL PNG}}
GET  /services/codex/export?key=<k>&format=html
Réponses JSON ; les fichiers sont renvoyés en base64 (champ content_b64).

Langue : toutes les routes acceptent le paramètre lang=fr|en (query string ou corps JSON ; « fr-FR »,
« en-US »... sont acceptés ; défaut « fr »). Il fixe la langue des textes produits par le moteur
(analyse, schémas, documents) et des messages d'erreur ; chaque réponse JSON indique la langue retenue
(champ « lang »). Les analyses sont mises en cache séparément par langue (voir codex_common).

Déclaration dans default/restmap.conf, stanza [script:codex_api] :
- match = /codex : toutes les URL /services/codex/* arrivent dans ce handler ;
- scripttype = persist : splunkd garde le processus Python vivant entre les requêtes (le cache
  d'analyse de codex_common est donc réutilisé) et lui transmet chaque requête sous forme JSON ;
- requireAuthentication = true et capability = codex_read : seul un utilisateur authentifié dont un rôle
  possède la capacité codex_read (authorize.conf : rôles codex_user, codex_admin, codex_service, admin, sc_admin) est autorisé ;
- passPayload = true : le corps des POST est fourni dans le champ « payload » de la requête.
Autres routes : /settings (paramètres + état des sources externes), /overlay?app=<TA>.
Exploration d'un sourcetype (vue « Explorer un sourcetype ») :
GET  /services/codex/sourcetypes[?native=1]           sourcetypes connus et leur origine (sélecteur)
GET  /services/codex/explain?sourcetype=<st>[&field=<f>][&source=<s>] traitement du log et déclarations des champs,
                                                       dans l'ordre d'exécution, avec la déclaration retenue
POST /services/codex/test {"sourcetype", "raw", "host", "source"}   rejoue un log d'exemple
TA de type métrique (menu « TA métriques ») :
GET  /services/codex/metrics[?app=<TA>]               fonctionnement des métriques, TA métriques déclarés et
                                                       suggérés, documentation du TA demandé
GET|POST /services/codex/metrics_export?app=<TA>&format=docx|html   document à télécharger (base64)
Export vers GitLab (capacité codex_gitlab ; jeton GitLab lu avec le jeton système, jamais renvoyé) :
GET  /services/codex/gitlab_targets                   cibles (sans secrets), état des jetons, historique
POST /services/codex/gitlab_target_save {name, ..., token?, proxy_password?}   crée / modifie une cible
POST /services/codex/gitlab_target_delete {name}      supprime une cible (stanza, secrets, recherche planifiée)
POST /services/codex/gitlab_test {name}               teste l'accès (projet, droits, branche, jeton)
POST /services/codex/gitlab_export {target, mode, dry_run, with_site, wait}   lance un export (tâche)
GET  /services/codex/gitlab_job?id=<id>               état d'une tâche d'export
GET|POST /services/codex/gitlab_zip {target?, with_site} arborescence complète en zip (contrôle, dépôt manuel)
"""
import base64     # encodage des fichiers exportés (binaire docx) pour les transporter dans du JSON
import json       # décodage de la requête persistante et encodage des réponses
import os         # calcul du dossier du script
import sys        # sys.path
import traceback  # pile d'appel renvoyée en cas d'erreur 500 (aide au diagnostic)

# Ajoute bin/ au chemin d'import pour trouver codex_common et le paquet codex/ (Splunk ne le fait pas
# systématiquement pour les handlers persistants).
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# Classe de base fournie par Splunk (SDK interne de $SPLUNK_HOME/lib/python3.x) pour les handlers REST
# « persist » : splunkd appelle handle() pour chaque requête.
from splunk.persistconn.application import PersistentServerConnectionApplication  # noqa: E402

import codex_common as TC  # noqa: E402  accès partagé au moteur (cache, paramètres de l'app)
from codex import export as E  # noqa: E402  sérialisation JSON, HTML, DOCX et schémas SVG
from codex import simulate as SIM  # noqa: E402  exploration d'un sourcetype et testeur de log
from codex import metrics as MET  # noqa: E402  TA de type métrique (détection, documentation)
import codex_publish as PUBG  # noqa: E402  export vers GitLab (cibles, secrets, tâches)
import codex_confluence as CFG  # noqa: E402  export vers Confluence (cibles, secrets, tâches)
import codex_userprefs as UP  # noqa: E402  préférences de l'utilisateur (langue, thème) dans le KV store
from codex import governance as GOV  # noqa: E402  gouvernance des knowledge objects

# Taille maximale d'un log d'exemple (caractères) : protège le processus persistant d'un envoi démesuré.
MAX_SAMPLE = 100000


def _err(lang, text, *args):
    """Message d'erreur traduit : text est le modèle français (clé du catalogue locales/en_app.json),
    traduit dans la langue demandée AVANT formatage avec args."""
    msg = TC._(text, lang)
    return msg % args if args else msg


def _resp(obj, status=200):
    """Construit la réponse attendue par splunkd pour un handler persistant.

    obj : objet sérialisable renvoyé en JSON (ensure_ascii=False pour garder les accents lisibles).
    status : code HTTP. Retour : {"payload": texte, "status": code, "headers": {...}}.
    """
    return {"payload": json.dumps(obj, ensure_ascii=False), "status": status,
            "headers": {"Content-Type": "application/json; charset=utf-8"}}



def api_client(req, params):
    """Client reconnu de l'API interne : « ui » (écrans de l'app via Splunk Web), « command » (| codex), sinon "".

    Marqueurs des écrans : en-tête X-Codex-Client (ajouté par codex_prefs.js à chaque appel de l'app),
    X-Requested-With: XMLHttpRequest ou X-Splunk-Form-Key (posés par Splunk Web), cookie de session web
    (splunkweb_csrf_token_*). La commande ajoute codex_client=command. Ces marqueurs ne sont pas un secret :
    un client authentifié peut les imiter. Ils séparent l'usage prévu (écrans, commande) des appels d'autres
    outils ; la protection reste l'authentification et les capacités, et le réseau pour le port de gestion.
    """
    h = {}
    for kv in req.get("headers") or []:
        if isinstance(kv, (list, tuple)) and len(kv) == 2:
            h[str(kv[0]).lower()] = str(kv[1])
    if (params.get("codex_client") or "") == "command":
        return "command"
    if h.get("x-codex-client") == "ui" or h.get("x-requested-with", "").lower() == "xmlhttprequest" \
            or h.get("x-splunk-form-key"):
        return "ui"
    for kv in req.get("cookies") or []:
        if isinstance(kv, (list, tuple)) and kv and str(kv[0]).startswith("splunkweb_csrf_token_"):
            return "ui"
    return ""

# Paramètres de la page Configuration enregistrables par un administrateur (route /settings_save) et leur contrôle.
_CHOICES = {"default_lang": ("auto", "fr", "en"), "default_theme": ("auto", "light", "dark"),
            "config_source": ("auto", "local", "snapshot"), "snapshot_priority": ("local", "snapshot"),
            "analyze_lookups": ("0", "1"), "api_exposure": ("0", "1"), "snapshot_merge_local": ("0", "1")}
_INTS = {"log_max_size_mb": (1, 1024), "log_backup_count": (1, 100), "snapshot_window_h": (1, 720)}
SETTINGS_KEYS = tuple(sorted(set(_CHOICES) | set(_INTS) | set(UP.CURATE_KEYS) | {
    "exclude_list", "hf_only_list", "metric_list", "source_split_list", "snapshot_index", "snapshot_hosts", "snapshot_roles", "analyzed_files",
    "menu_datamgmt", "menu_user", "menu_roles", "tabs_datamgmt", "tabs_roles"}))


def check_setting(key, value):
    """(valide, valeur normalisée) d'un paramètre de la page Configuration. Une valeur sur une seule ligne (le
    fichier .conf ne doit pas recevoir de stanza ou de clé supplémentaire), de longueur raisonnable."""
    v = "" if value is None else str(value).strip()
    if "\n" in v or "\r" in v or len(v) > 65000:
        return False, v
    if key in _CHOICES:
        return v in _CHOICES[key], v
    if key in _INTS:
        try:
            n = int(v)
        except ValueError:
            return False, v
        return _INTS[key][0] <= n <= _INTS[key][1], str(n)
    if key == "snapshot_index":
        return TC.CC.valid_index(v), v
    if key in ("menu_datamgmt", "menu_user"):
        views = [x.strip() for x in v.split(",") if x.strip()]
        return all(x in UP.MENU_VIEWS for x in views), ",".join(x for x in UP.MENU_VIEWS if x in views)
    if key == "tabs_datamgmt":
        tabs = [x.strip() for x in v.split(",") if x.strip()]
        return all(x in UP.CONFIG_TABS for x in tabs), ",".join(x for x in UP.CONFIG_TABS if x in tabs)
    if key == "tabs_roles":
        parts = []
        for part in [x for x in v.split(";") if x.strip()]:
            if "=" not in part:
                return False, v
            role, tabs = part.split("=", 1)
            role = role.strip()
            ts = [x.strip() for x in tabs.split("|") if x.strip()]
            if not UP.valid_role(role) or not all(x in UP.CONFIG_TABS for x in ts):
                return False, v
            parts.append(role + "=" + "|".join(x for x in UP.CONFIG_TABS if x in ts))
        return True, ";".join(parts)
    if key == "menu_roles":
        parts = []
        for part in [x for x in v.split(";") if x.strip()]:
            if "=" not in part:
                return False, v
            role, views = part.split("=", 1)
            role = role.strip()
            vs = [x.strip() for x in views.split("|") if x.strip()]
            if not UP.valid_role(role) or not all(x in UP.MENU_VIEWS for x in vs):
                return False, v
            parts.append(role + "=" + "|".join(x for x in UP.MENU_VIEWS if x in vs))
        return True, ";".join(parts)
    return True, v


class CodexHandler(PersistentServerConnectionApplication):
    """Handler REST de l'app (référencé par handler = codex_rest.CodexHandler dans restmap.conf)."""

    def __init__(self, command_line=None, command_arg=None):
        """Appelé une fois par splunkd au démarrage du processus persistant ; arguments non utilisés."""
        PersistentServerConnectionApplication.__init__(self)

    def handle(self, in_string):
        """Traite une requête : décode le JSON transmis par splunkd puis délègue à route().

        in_string : requête sérialisée en JSON par splunkd, avec notamment « method » (GET/POST...),
        « path_info » ou « rest_path » (chemin demandé), « query » (liste de paires [nom, valeur] de la
        query string) et « payload » (corps brut, présent grâce à passPayload = true).
        Retour : dictionnaire de réponse (voir _resp). Toute exception devient une réponse 500 JSON.
        """
        try:
            req = json.loads(in_string)
            method = (req.get("method") or "GET").upper()
            # Action = dernier segment du chemin (ex. « .../codex/export » -> « export »).
            path = (req.get("path_info") or req.get("rest_path") or "").strip("/").split("/")[-1]
            # Paires [nom, valeur] -> dictionnaire (paramètre répété : la dernière valeur l'emporte).
            query = dict((k, v) for k, v in req.get("query", []))
            body = {}
            if req.get("payload"):
                try:
                    body = json.loads(req["payload"])  # corps JSON des POST (ex. export avec images)
                except ValueError:
                    # Corps de formulaire (appel interne de la commande via splunk.rest) : a=1&b=2.
                    from urllib.parse import parse_qsl
                    body = dict(parse_qsl(req["payload"], keep_blank_values=True))
            # Jetons de session : utilisateur (contrôle de ses capacités) et système (passSystemAuth = true :
            # lecture des secrets de l'app). Jamais renvoyés au client.
            sess = req.get("session") or {}
            self.ctx = {"user_key": sess.get("authtoken") or "", "user": sess.get("user") or "",
                        "system_key": req.get("system_authtoken") or ""}
            # Lecture des instantanés de configuration (collection KV) par le moteur : jeton système.
            TC.SESSION["key"] = self.ctx["system_key"] or self.ctx["user_key"] or None
            # Paramètres finaux : query string, complétée/écrasée par le corps s'il est un objet JSON.
            params = dict(query)
            params.update(body if isinstance(body, dict) else {})
            # Langue demandée (paramètre lang), normalisée en « fr » ou « en » ; défaut « fr ».
            params["lang"] = TC.norm_lang(params.get("lang"))
            # Exposition de l'API désactivée : seuls les écrans de l'app et la commande | codex sont servis.
            client = api_client(req, params)
            if not client and not TC.CC.truthy(TC.settings().get("api_exposure", "0")):
                conn = req.get("connection") or {}
                TC.logger("codex_api").info(json.dumps({
                    "action": "refused", "reason": "api_exposure=0", "user": self.ctx.get("user"),
                    "route": path, "method": method, "src": conn.get("src_ip") or ""}, sort_keys=True))
                return _resp({"error": _err(params["lang"], "API de l'app non exposée : seuls ses écrans et la commande | codex peuvent l'appeler. Un administrateur de l'app peut l'activer dans Configuration > Exposition de l'API (api_exposure = 1)."),
                              "lang": params["lang"], "api_exposure": False}, 403)
            # Suivi d'une tâche d'export : sans verrou (lecture d'un fichier) pour rester réactif pendant un
            # export ; toutes les autres routes réservent la langue et les caches du moteur (TC.LOCK).
            if path.rstrip("/").endswith(("gitlab_job", "confluence_job")):
                return self.route(method, path, params)
            with TC.LOCK:
                return self.route(method, path, params)
        except Exception as e:
            # Erreur renvoyée au client avec la fin de la pile (2000 car. max) pour le diagnostic ;
            # préfixe traduit si la langue a pu être lue (sinon langue par défaut).
            lang = TC.norm_lang(locals().get("params", {}).get("lang"))
            return _resp({"error": "%s : %s" % (_err(lang, "Erreur interne"), e), "lang": lang,
                          "trace": traceback.format_exc()[-2000:]}, 500)

    def whoami(self):
        """(utilisateur, rôles, capacités) de la session, calculé une fois par requête (voir UP.context)."""
        ctx = getattr(self, "ctx", {}) or {}
        if "who" not in ctx:
            ctx["who"] = UP.context(ctx.get("user_key"), ctx.get("user"), ctx.get("system_key"))
        return ctx["who"]

    def route(self, method, action, p):
        """Aiguille la requête selon l'action (dernier segment de l'URL).

        method : méthode HTTP (non discriminante : GET et POST sont traités de la même façon).
        action : nom de la route. p : paramètres fusionnés (query string + corps JSON).
        La langue p["lang"] (déjà normalisée par handle) est transmise à chaque accès au moteur, qui la fixe
        avant de produire du texte.
        Retour : dictionnaire de réponse pour splunkd.
        """
        lang = p.get("lang") or TC.DEFAULT_LANG  # « fr » ou « en »
        if action.startswith("gitlab_"):
            return self.gitlab(action, p, lang)
        if action.startswith("confluence_"):
            return self.confluence(action, p, lang)
        if action == "role":
            # Profil de l'instance (détection du rôle) : page Configuration.
            prof = TC.profile()
            return _resp(dict({k: v for k, v in prof.items() if k not in ("signals",)},
                              signals=prof.get("signals") or {}, lang=lang))
        if action in ("snapshot_status", "snapshot_sync"):
            return self.snapshots(action, p, lang)
        # Route /prefs : préférences de l'utilisateur de la session (GET : lecture, POST : enregistrement de
        # lang / theme), valeurs par défaut de l'app, thème du compte Splunk, profil (Administrateur, Data management,
        # Utilisateur), actions permises et entrées du menu latéral.
        if action == "prefs":
            ctx = getattr(self, "ctx", {}) or {}
            user, roles, caps = self.whoami()
            sk = ctx.get("system_key")
            s = TC.settings()
            out = {"user": user, "admin": UP.is_admin(roles, caps), "profile": UP.profile(roles, caps),
                   "rights": UP.rights(roles, caps), "menu": UP.menu_for(TC.settings(), roles, caps),
                   "tabs": UP.tabs_for(TC.settings(), roles, caps),
                   "default_lang": s.get("default_lang") or "auto", "default_theme": s.get("default_theme") or "auto",
                   "splunk_theme": UP.splunk_theme(user, ctx.get("user_key")) if user else "default_system_theme",
                   "lang": "auto", "theme": "auto", "stored": False}
            if user and sk:
                if method == "POST":
                    ok, saved = UP.write(sk, user, {"lang": p.get("pref_lang"), "theme": p.get("pref_theme")})
                    out.update(saved)
                    out["stored"] = ok
                else:
                    cur = UP.read(sk, user)
                    out.update(cur)
                    out["stored"] = bool(cur)
            return _resp(out)
        # Route /governance : rapport de gouvernance des knowledge objects (inventaire, partage, propriétaires,
        # constats). Les propriétaires sont comparés aux comptes existants quand la liste est lisible.
        if action == "governance":
            an = TC.get_analyzer(lang=lang)
            rep = GOV.report(an)
            users = TC.splunk_users(getattr(self, "ctx", {}).get("user_key"))
            if users is not None:
                for o in rep["owners"]:
                    o["exists"] = o["owner"] in users or o["owner"] in ("nobody", "admin")
                for o in rep["owners"]:
                    if not o["exists"]:
                        rep["findings"].insert(0, {"severity": "attention", "code": "PROPRIETAIRE_ORPHELIN", "app": "",
                                                   "type": "owner", "name": o["owner"],
                                                   "message": _err(lang, "propriétaire inexistant : %d objet(s) orphelin(s) (à réattribuer)", o["objects"])})
            rep["users_checked"] = users is not None
            rep["lang"] = lang
            return _resp(rep)
        # Route /technologies (aussi /services/codex seul) : liste des technologies.
        # refresh=1|true force la reconstruction de l'analyse (ignore le cache).
        if action in ("", "codex", "technologies"):
            an = TC.get_analyzer(force=p.get("refresh") in ("1", "true"), lang=lang)
            return _resp({"technologies": an.technology_list(), "cim_source": an.cim_source,
                          "apps": len(an.cfg.apps), "lang": lang})
        if action == "settings_save":
            return self.settings_save(method, p, lang)
        # Route /settings : paramètres de l'app et diagnostic des sources (analyse toujours reconstruite
        # pour refléter immédiatement un paramètre qui vient d'être modifié).
        if action == "settings":
            an = TC.get_analyzer(force=True, lang=lang)
            st = TC.settings()
            return _resp({
                # seuls les paramètres texte (on écarte les clés calculées : mapping, listes)
                "settings": dict((k, v) for k, v in st.items() if isinstance(v, str)),
                "apps": an.apps_overview(),  # inventaire des apps et de leur rôle
                # lookup des relais : nom déclaré, chemin trouvé, nb de lignes, sourcetypes, anomalies
                "relay": {"declared": st.get("relay_lookup"), "path": an.relay_path, "rows": an.relay_rows,
                          "sourcetypes": len(an.relay), "anomalies": len(an.relay_anomalies)},
                # inputs HF : nombre d'inputs chargés et fichiers sources lus
                "hf_inputs": {"count": len(an.hf_inputs), "sources": an.hf_inputs_sources},
                "technologies": [{"key": t["key"], "name": t["name"]} for t in an.technology_list()],
                # Associations TA -> technologie effectives (stanza [mapping] + mapping_list), pour pré-remplir
                # la colonne « Renommer la technologie » du tableau de bord de configuration.
                "mapping": st.get("mapping") or {},
                # TA qui ressemblent à des TA métriques ({TA: [raisons]}) : case « TA métrique » suggérée.
                "metric_suggest": MET.suggestions(an),
                # TA qui distinguent leurs logs par source ({TA: {sourcetype: [sources]}}) : case « Par source ».
                "split_suggest": an.split_suggestions(),
                # Menu latéral par profil (Configuration > Menu latéral par rôle) et droits de l'utilisateur.
                "menu": UP.menu_config(st), "menu_views": list(UP.MENU_VIEWS), "curate_keys": list(UP.CURATE_KEYS),
                "tabs_config": UP.tabs_config(st), "tabs": UP.tabs_for(st, *self.whoami()[1:]),
                "rights": UP.rights(*self.whoami()[1:]), "profile": UP.profile(*self.whoami()[1:]),
                "lang": lang})
        # Route /overlay?app=<TA> : pour chaque directive props.conf du TA, appliquée ou écrasée (par qui).
        if action == "overlay":
            an = TC.get_analyzer(lang=lang)
            return _resp({"rows": an.overlay_report(p.get("app") or ""), "lang": lang})
        # Route /metrics[?app=<TA>] : fonctionnement des métriques, TA métriques (déclarés + suggérés), doc d'un TA.
        if action == "metrics":
            an = TC.get_analyzer(lang=lang)
            sugg = MET.suggestions(an)
            tas = []
            for n in sorted(set(an.metric_apps) | set(sugg), key=lambda x: x.lower()):
                tas.append({"name": n, "label": an.cfg.apps[n].label, "declared": n in an.metric_apps,
                            "reasons": sugg.get(n, [])})
            out = {"overview": MET.overview(), "tas": tas, "lang": lang}
            app = (p.get("app") or "").strip()
            if app:
                if app not in an.cfg.apps:
                    return _resp({"error": _err(lang, "TA inconnu : %s", app), "lang": lang}, 404)
                out["doc"] = MET.doc_for_app(an, app)
            return _resp(out)
        # Route /metrics_export?app=<TA>&format=docx|html : documentation d'un TA métrique à télécharger.
        if action in ("metrics_export", "export") and not UP.rights(*self.whoami()[1:])["export"]:
            return _resp({"error": _err(lang, "accès refusé : capacité %s requise", "codex_export"), "lang": lang}, 403)
        if action == "metrics_export":
            an = TC.get_analyzer(lang=lang)
            app = (p.get("app") or "").strip()
            if app not in an.cfg.apps:
                return _resp({"error": _err(lang, "TA inconnu : %s", app), "lang": lang}, 404)
            doc = MET.doc_for_app(an, app)
            fmt = (p.get("format") or "docx").lower()
            name = E.safe_name(app + ("_metrics" if lang == "en" else "_metriques"))
            if fmt == "html":
                data = E.metrics_html(doc, source_label=TC.source_label(lang)).encode("utf-8")
                mime, ext = "text/html", "html"
            else:
                data = E.metrics_docx(doc, source_label=TC.source_label(lang))
                mime, ext = "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"
            return _resp({"filename": "%s.%s" % (name, ext), "mime": mime, "lang": lang,
                          "content_b64": base64.b64encode(data).decode("ascii")})
        # Route /sourcetypes : tous les sourcetypes connus, avec technologie et rôle (entrée, réécriture…).
        if action == "sourcetypes":
            an = TC.get_analyzer(lang=lang)
            # native=1|true : inclut aussi les sourcetypes natifs Splunk non utilisés (masqués par défaut).
            sts, hidden = SIM.sourcetype_list(an, include_native=p.get("native") in ("1", "true"))
            return _resp({"sourcetypes": sts, "native_hidden": hidden, "lang": lang})
        # Route /explain?sourcetype=<st>[&field=<f>] : traitement du log et déclarations de chaque champ
        # dans l'ordre d'exécution, avec leur effet et la déclaration retenue.
        if action == "explain":
            an = TC.get_analyzer(lang=lang)
            st = (p.get("sourcetype") or "").strip()
            if not st:
                return _resp({"error": _err(lang, "paramètre sourcetype manquant"), "lang": lang}, 400)
            # st : sourcetype, ou unité « sourcetype [source::valeur] » ; source=<valeur> : source documentée à part.
            out = SIM.explain(an, st, (p.get("field") or "").strip() or None, (p.get("source") or "").strip() or None)
            out["lang"] = lang
            return _resp(out)
        # Route /test (POST) : rejoue un log d'exemple (indexation puis recherche) sur un sourcetype.
        if action == "test":
            an = TC.get_analyzer(lang=lang)
            st = (p.get("sourcetype") or "").strip()
            raw = p.get("raw") or ""
            if not st or not raw.strip():
                return _resp({"error": _err(lang, "sourcetype et log d'exemple obligatoires"), "lang": lang}, 400)
            if len(raw) > MAX_SAMPLE:
                return _resp({"error": _err(lang, "log d'exemple trop long (%d caractères au plus)", MAX_SAMPLE),
                              "lang": lang}, 400)
            # Unité « sourcetype [source::valeur] » : test sur le sourcetype, avec cette source par défaut.
            st, usrc = an.parse_unit(st)
            out = SIM.test_event(an, st, raw, (p.get("host") or "").strip(), (p.get("source") or "").strip() or usrc or "")
            out["lang"] = lang
            return _resp(out)
        # Routes suivantes : elles portent sur une technologie (paramètre key, ou alias technology).
        key = p.get("key") or p.get("technology")
        an = TC.get_analyzer(lang=lang)
        if not key or key not in an.techs:
            return _resp({"error": _err(lang, "technologie inconnue : %s", key), "lang": lang}, 404)
        tech = TC.get_technology(key, lang)  # analyse complète, en cache (par langue)
        # Route /technology : analyse complète ; E.to_json produit déjà le texte JSON, d'où une réponse
        # construite directement (sans _resp, qui le ré-encoderait en chaîne).
        if action == "technology":
            return {"payload": E.to_json(tech), "status": 200,
                    "headers": {"Content-Type": "application/json; charset=utf-8"}}
        # Route /figures : schémas SVG de la technologie ; sliced=1|true les découpe en pages pour
        # l'export Word (le navigateur les convertit ensuite en PNG).
        if action == "figures":
            return _resp({"key": key, "lang": lang,
                          "figures": E.figures_svg(tech, sliced=p.get("sliced") in ("1", "true"))})
        # Route /export : document à télécharger (format html, json, ou docx par défaut).
        if action == "export":
            fmt = (p.get("format") or "docx").lower()
            name = E.safe_name(tech["name"])  # nom de fichier sans caractères problématiques
            if fmt == "html":
                data = E.to_html(tech, source_label=TC.source_label(lang)).encode("utf-8")
                mime, ext = "text/html", "html"
            elif fmt == "json":
                data = E.to_json(tech).encode("utf-8")
                mime, ext = "application/json", "json"
            else:
                # DOCX : le navigateur a rendu les schémas SVG en PNG et les envoie en data URL (POST,
                # champ images) ; ils sont décodés puis intégrés au document (pas de Pillow dans Splunk).
                images = E.decode_images(p.get("images") or {})
                data = E.to_docx(tech, images=images, source_label=TC.source_label(lang))
                mime, ext = "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"
            # Fichier en base64 dans le JSON : le client le décode et déclenche le téléchargement.
            return _resp({"filename": "%s.%s" % (name, ext), "mime": mime, "lang": lang,
                          "content_b64": base64.b64encode(data).decode("ascii")})
        # Aucune route ne correspond.
        return _resp({"error": _err(lang, "action inconnue : %s", action), "lang": lang}, 404)

    # ----------------------------------------------------------------------------- Enregistrement des paramètres
    def settings_save(self, method, p, lang):
        """POST /settings_save : enregistre des paramètres de l'app (stanza [settings] de codex_settings.conf, écrite
        par l'API conf de splunkd avec le jeton système, répliquée en SHC).

        Administrateur : tous les paramètres de la page Configuration, menu par rôle compris. Data management
        (capacité codex_curate) : lookup des relais, regroupement des TA (mapping_list) et nom affiché dans les
        exports (source_label) seulement ; toute autre clé est refusée (403). Valeurs contrôlées avant écriture."""
        if method != "POST":
            return _resp({"error": _err(lang, "méthode POST attendue"), "lang": lang}, 405)
        user, roles, caps = self.whoami()
        rg = UP.rights(roles, caps)
        if not user or not rg["curate"]:
            return _resp({"error": _err(lang, "accès refusé : capacité %s requise", "codex_curate"), "lang": lang}, 403)
        vals = p.get("settings")
        if not isinstance(vals, dict) or not vals:
            return _resp({"error": _err(lang, "aucun paramètre à enregistrer"), "lang": lang}, 400)
        # Data management : enregistrement possible seulement si l'onglet « Documentation » lui est ouvert.
        if not rg["admin"] and "doc" not in UP.tabs_for(TC.settings(), roles, caps):
            return _resp({"error": _err(lang, "onglet Documentation de la Configuration non ouvert à votre rôle"), "lang": lang}, 403)
        allowed = SETTINGS_KEYS if rg["admin"] else UP.CURATE_KEYS
        denied = sorted(k for k in vals if k not in allowed)
        if denied:
            return _resp({"error": _err(lang, "paramètre(s) non modifiable(s) avec votre rôle : %s", ", ".join(denied)),
                          "denied": denied, "lang": lang}, 403)
        out, errs = {}, []
        for k, v in vals.items():
            ok, norm = check_setting(k, v)
            if ok:
                out[k] = norm
            else:
                errs.append(k)
        if errs:
            return _resp({"error": _err(lang, "valeur invalide : %s", ", ".join(sorted(errs))), "errors": sorted(errs), "lang": lang}, 400)
        sk = (getattr(self, "ctx", {}) or {}).get("system_key")
        if not sk:
            return _resp({"error": _err(lang, "jeton système indisponible (passSystemAuth = true attendu dans restmap.conf)"),
                          "lang": lang}, 500)
        import splunk.rest as R
        try:
            resp, _c = R.simpleRequest("/servicesNS/nobody/%s/configs/conf-codex_settings/settings?output_mode=json" % TC.APP_NAME,
                                       sessionKey=sk, postargs=out, method="POST", raiseAllErrors=False)
            st = int(getattr(resp, "status", 0) or resp.get("status", 0))
        except Exception as e:  # noqa: BLE001
            st = PUBG.rest_error_status(e) or 500
        TC.logger("codex_api").info(json.dumps({"action": "settings_saved" if st in (200, 201) else "settings_error",
                                                    "user": user, "profile": UP.profile(roles, caps), "keys": sorted(out),
                                                    "status": st}, sort_keys=True))
        if st not in (200, 201):
            return _resp({"error": _err(lang, "enregistrement refusé par splunkd (HTTP %d)", st), "lang": lang}, 502)
        return _resp({"saved": sorted(out), "lang": lang})

    # ------------------------------------------------------------------------- Instantanés de configuration
    def snapshots(self, action, p, lang):
        """snapshot_status : état de la source « instantanés » (lecture, capacité codex_read) ;
        snapshot_sync : synchronisation index -> KV store (capacité codex_admin ou admin_all_objects ;
        recherche planifiée codex_snapshot_sync)."""
        import codex_snapshots as SNP
        ctx = getattr(self, "ctx", {}) or {}
        if action == "snapshot_status":
            node = {}
            try:
                pr = TC.profile()
                node = {"role": pr.get("role"), "roles": pr.get("roles") or []}
            except Exception:  # détection indisponible : l'écran s'en passe
                node = {}
            return _resp(dict(SNP.status(ctx.get("system_key")), node=node, lang=lang))
        user, _roles, caps = self.whoami()
        caps = set(caps)
        if not user or not ("codex_admin" in caps or "admin_all_objects" in caps):
            return _resp({"error": _err(lang, "accès refusé : capacité %s requise", "codex_admin"), "lang": lang}, 403)
        sk = ctx.get("system_key")
        if not sk:
            return _resp({"error": _err(lang, "jeton système indisponible (passSystemAuth = true attendu dans restmap.conf)"),
                          "lang": lang}, 500)
        if SNP.params()["configured"] == "local" and p.get("force") not in (True, "1", "true", 1):
            return _resp({"skipped": True, "reason": _err(lang, "source de configuration locale : synchronisation inutile"),
                          "lang": lang})
        try:
            m = SNP.sync(sk)
        except (RuntimeError, ValueError) as e:
            PUBG.log_event({"event": "snapshot_sync", "user": user, "error": str(e)}, "snapshot")
            return _resp({"error": str(e), "lang": lang}, 502)
        PUBG.log_event({"event": "snapshot_sync", "user": user, "generation": m["generation"], "events": m["events"],
                        "hosts": dict((h, {"files": i.get("files"), "missing": i.get("missing"), "stale": i.get("stale")})
                                      for h, i in m["hosts"].items()), "duration": m["duration"]}, "snapshot")
        TC._CACHE["fp_at"] = 0  # nouvelle génération prise en compte à la prochaine analyse
        return _resp({"meta": m, "status": SNP.status(sk), "lang": lang})

    # -------------------------------------------------------------------------------------- Confluence
    def confluence(self, action, p, lang):
        """Routes /confluence_* : capacité codex_confluence, puis cibles, secrets (jeton système), test,
        aperçu (zip des pages) et tâches d'export. Voir codex_confluence."""
        ctx = getattr(self, "ctx", {}) or {}
        user, roles, caps = self.whoami()
        caps = set(caps)
        manual = action in ("confluence_targets", "confluence_job", "confluence_zip") or \
            (action == "confluence_export" and p.get("trigger") != "scheduled")
        if not user or not (CFG.can_confluence(caps) or (manual and UP.rights(roles, caps)["export"])):
            return _resp({"error": _err(lang, "accès refusé : capacité %s requise", CFG.CAPABILITY), "lang": lang}, 403)
        sk = ctx.get("system_key")
        if not sk:
            return _resp({"error": _err(lang, "jeton système indisponible (passSystemAuth = true attendu dans restmap.conf)"),
                          "lang": lang}, 500)
        targets = CFG.list_targets(sk)
        if action == "confluence_targets":
            return _resp({"targets": targets, "secrets": CFG.secret_status(sk, list(targets)), "defaults": CFG.DEFAULTS,
                          "history": PUBG.history(n=30, kind=CFG.KIND), "user": user, "saved_prefix": CFG.SAVED_PREFIX,
                          "lang": lang})
        if action == "confluence_job":
            try:
                job = PUBG.job_read(p.get("id") or "")
            except ValueError:
                job = None
            if not job or job.get("kind") != CFG.KIND:
                return _resp({"error": _err(lang, "tâche inconnue : %s", p.get("id")), "lang": lang}, 404)
            return _resp({"job": job, "lang": lang})
        if action == "confluence_target_save":
            name = (p.get("name") or "").strip()
            vals = dict(CFG.DEFAULTS)
            if name in targets:
                vals.update(targets[name])
            for k in CFG.DEFAULTS:
                if k not in ("lang", "user") and k in p and p[k] is not None:
                    vals[k] = str(p[k]).strip() if k not in ("title_prefix",) else str(p[k])
            # « lang » et « user » sont réservés (langue de l'interface, utilisateur de la session).
            if p.get("target_lang"):
                vals["lang"] = str(p["target_lang"]).strip()
            if "cf_user" in p and p["cf_user"] is not None:
                vals["user"] = str(p["cf_user"]).strip()
            errs = CFG.validate_target(name, vals, lang)
            if errs:
                return _resp({"error": "; ".join(errs), "errors": errs, "lang": lang}, 400)
            CFG.save_target(sk, name, vals)
            if p.get("token"):
                PUBG.set_secret(sk, CFG.REALM_TOKEN, name, p["token"])
            if p.get("proxy_password"):
                PUBG.set_secret(sk, CFG.REALM_PROXY, name, p["proxy_password"])
            if p.get("clear_proxy_password") in (True, "1", "true", 1):
                PUBG.delete_secret(sk, CFG.REALM_PROXY, name)
            sched = CFG.sync_schedule(sk, name, vals)
            PUBG.log_event({"event": "target_saved", "target": name, "user": user, "token_changed": bool(p.get("token")),
                            "schedule": sched}, CFG.KIND)
            return _resp({"saved": name, "schedule": sched, "lang": lang})
        name = (p.get("name") or p.get("target") or "").strip()
        if name not in targets:
            return _resp({"error": _err(lang, "cible Confluence inconnue : %s", name), "lang": lang}, 404)
        conf = targets[name]
        if action == "confluence_target_delete":
            CFG.delete_target(sk, name)
            PUBG.log_event({"event": "target_deleted", "target": name, "user": user}, CFG.KIND)
            return _resp({"deleted": name, "lang": lang})
        if action == "confluence_zip":
            data, n = CFG.preview_zip(conf)
            PUBG.log_event({"event": "zip", "target": name, "user": user, "pages": n}, CFG.KIND)
            return _resp({"filename": "codex-confluence-%s.zip" % name, "mime": "application/zip", "files": n,
                          "content_b64": base64.b64encode(data).decode("ascii"), "lang": lang})
        token = PUBG.get_secret(sk, CFG.REALM_TOKEN, name)
        if not token:
            return _resp({"error": _err(lang, "aucun jeton Confluence enregistré pour la cible %s", name), "lang": lang}, 400)
        proxy_pwd = PUBG.get_secret(sk, CFG.REALM_PROXY, name)
        if action == "confluence_test":
            try:
                diag = CFG.CF.test_connection(CFG.make_client(conf, token, proxy_pwd), conf.get("parent_id") or "")
            except CFG.CF.ConfluenceError as e:
                return _resp({"ok": False, "error": str(e), "status": e.status, "lang": lang})
            return _resp({"ok": True, "diag": diag, "lang": lang})
        if action == "confluence_export":
            trigger = "scheduled" if p.get("trigger") == "scheduled" else "manual"
            busy = PUBG.running_job(name, CFG.KIND)
            if busy:
                return _resp({"error": _err(lang, "un export est déjà en cours pour la cible %s", name), "job": busy,
                              "lang": lang}, 409)
            job = CFG.start_export(name, conf, token, proxy_pwd, p.get("dry_run") in (True, "1", "true", 1), user, trigger,
                                   wait=p.get("wait") in (True, "1", "true"))
            return _resp({"job": job, "lang": lang})
        return _resp({"error": _err(lang, "action inconnue : %s", action), "lang": lang}, 404)

    # ------------------------------------------------------------------------------------------ GitLab
    def gitlab(self, action, p, lang):
        """Routes /gitlab_* : contrôle de la capacité codex_gitlab de l'utilisateur, puis accès aux cibles,
        aux secrets (jeton système) et aux tâches d'export. Voir codex_publish."""
        ctx = getattr(self, "ctx", {}) or {}
        user, roles, caps = self.whoami()
        caps = set(caps)
        # Exports manuels vers une cible existante (et suivi, zip) : capacité codex_export suffit ; configuration
        # des cibles, test de connexion et déclenchement « planifié » : codex_gitlab.
        manual = action in ("gitlab_targets", "gitlab_job", "gitlab_zip") or \
            (action == "gitlab_export" and p.get("trigger") != "scheduled")
        if not user or not (PUBG.can_gitlab(caps) or (manual and UP.rights(roles, caps)["export"])):
            return _resp({"error": _err(lang, "accès refusé : capacité %s requise", PUBG.CAPABILITY), "lang": lang}, 403)
        sk = ctx.get("system_key")
        if not sk:
            return _resp({"error": _err(lang, "jeton système indisponible (passSystemAuth = true attendu dans restmap.conf)"),
                          "lang": lang}, 500)
        targets = PUBG.list_targets(sk)
        if action == "gitlab_targets":
            hist = PUBG.history(n=30)
            return _resp({"targets": targets, "secrets": PUBG.secret_status(sk, list(targets)), "defaults": PUBG.DEFAULTS,
                          "history": hist, "user": user, "saved_prefix": PUBG.SAVED_PREFIX, "lang": lang})
        if action == "gitlab_job":
            try:
                job = PUBG.job_read(p.get("id") or "")
            except ValueError:
                job = None
            if not job:
                return _resp({"error": _err(lang, "tâche inconnue : %s", p.get("id")), "lang": lang}, 404)
            return _resp({"job": job, "lang": lang})
        if action == "gitlab_target_save":
            name = (p.get("name") or "").strip()
            vals = dict(PUBG.DEFAULTS)
            if name in targets:
                vals.update(targets[name])
            for k in PUBG.DEFAULTS:
                # « lang » est la langue de l'interface (ajoutée à tout appel) : la langue de la documentation
                # de la cible arrive dans « target_lang ».
                if k != "lang" and k in p and p[k] is not None:
                    vals[k] = str(p[k]).strip()
            if p.get("target_lang"):
                vals["lang"] = str(p["target_lang"]).strip()
            vals["allowed_modes"] = ",".join(m for m in ("mr", "commit") if m in vals["allowed_modes"].split(","))
            errs = PUBG.validate_target(name, vals, lang)
            if errs:
                return _resp({"error": "; ".join(errs), "errors": errs, "lang": lang}, 400)
            PUBG.save_target(sk, name, vals)
            if p.get("token"):
                PUBG.set_secret(sk, PUBG.REALM_TOKEN, name, p["token"])
            if p.get("proxy_password"):
                PUBG.set_secret(sk, PUBG.REALM_PROXY, name, p["proxy_password"])
            if p.get("clear_proxy_password") in (True, "1", "true"):
                PUBG.delete_secret(sk, PUBG.REALM_PROXY, name)
            sched = PUBG.sync_schedule(sk, name, vals)
            PUBG.log_event({"event": "target_saved", "target": name, "user": user,
                            "token_changed": bool(p.get("token")), "schedule": sched})
            return _resp({"saved": name, "schedule": sched, "lang": lang})
        name = (p.get("name") or p.get("target") or "").strip()
        if action == "gitlab_zip":
            # Arborescence complète sans GitLab (contrôle avant un premier export, ou dépôt manuel par git) :
            # langue et URL Pages de la cible si elle est donnée, sinon langue de l'utilisateur.
            conf = targets.get(name) or {}
            # Sans cible (dépôt manuel du zip) : dossier de l'export et construction du site choisis dans le panneau.
            sb = conf.get("site_build") if conf else p.get("site_build")
            folder = (conf.get("folder") if conf else (p.get("folder") or "").strip()) or ""
            if folder and not PUBG.valid_folder(folder):
                return _resp({"error": _err(lang, "dossier invalide : chemin relatif à la racine du projet, sans « .. » (ex. documentation)"), "lang": lang}, 400)
            with_site = p.get("with_site") in (True, "1", "true")
            files = PUBG.build_files(conf.get("lang") or lang, conf.get("pages_url") or "",
                                     with_site=with_site, base=folder,
                                     site_build=sb if sb in ("ci", "splunk") else "ci", project_url=PUBG.project_web_url(conf))
            # Archive à décompresser à la racine du dépôt : avec un dossier, le .gitlab-ci.yml racine (include du
            # kit) est joint, sauf si la demande l'exclut (projet qui a déjà ses propres jobs).
            root = {}
            image = "" if conf else (p.get("image") or "").strip()
            from codex import publish_site as SITE
            if image and not SITE.valid_image(image):
                return _resp({"error": _err(lang, "image Docker invalide (ex. registre.interne:5000/alpine:3.20, sans guillemet ni espace) : %s", image),
                              "lang": lang}, 400)
            if with_site and p.get("root_ci", "1") in (True, "1", "true"):
                if PUBG.GL.norm_base(folder):
                    root[".gitlab-ci.yml"] = SITE.root_include(PUBG.GL.norm_base(folder), image)
                elif image and ".gitlab-ci.yml" in files:  # kit à la racine : son .gitlab-ci.yml reçoit l'image
                    files[".gitlab-ci.yml"] = files[".gitlab-ci.yml"] + SITE.image_block(image)
            data = PUBG.zip_files(files, folder, root)
            PUBG.log_event({"event": "zip", "target": name, "user": user, "files": len(files)})
            return _resp({"filename": "codex-gitlab%s.zip" % ("-" + name if name else ""), "mime": "application/zip",
                          "files": len(files), "content_b64": base64.b64encode(data).decode("ascii"), "lang": lang})
        if name not in targets:
            return _resp({"error": _err(lang, "cible GitLab inconnue : %s", name), "lang": lang}, 404)
        conf = targets[name]
        if action == "gitlab_target_delete":
            PUBG.delete_target(sk, name)
            PUBG.log_event({"event": "target_deleted", "target": name, "user": user})
            return _resp({"deleted": name, "lang": lang})
        token = PUBG.get_secret(sk, PUBG.REALM_TOKEN, name)
        if not token:
            return _resp({"error": _err(lang, "aucun jeton GitLab enregistré pour la cible %s", name), "lang": lang}, 400)
        proxy_pwd = PUBG.get_secret(sk, PUBG.REALM_PROXY, name)
        if action == "gitlab_test":
            try:
                diag = PUBG.GL.test_connection(PUBG.make_client(conf, token, proxy_pwd), conf["branch"])
            except PUBG.GL.GitLabError as e:
                return _resp({"ok": False, "error": str(e), "status": e.status, "lang": lang})
            return _resp({"ok": True, "diag": diag, "lang": lang})
        if action == "gitlab_export":
            allowed = [m for m in conf.get("allowed_modes", "").split(",") if m]
            trigger = "scheduled" if p.get("trigger") == "scheduled" else "manual"
            mode = p.get("mode") or (conf.get("schedule_mode") if trigger == "scheduled" else conf.get("mode"))
            if mode not in allowed:
                return _resp({"error": _err(lang, "mode %s non autorisé pour la cible %s (autorisés : %s)",
                                            mode, name, ", ".join(allowed)), "lang": lang}, 400)
            busy = PUBG.running_job(name)
            if busy:
                return _resp({"error": _err(lang, "un export est déjà en cours pour la cible %s", name), "job": busy,
                              "lang": lang}, 409)
            job = PUBG.start_export(name, conf, token, proxy_pwd, mode, p.get("dry_run") in (True, "1", "true"),
                                    p.get("with_site") in (True, "1", "true"), user, trigger,
                                    wait=p.get("wait") in (True, "1", "true"))
            return _resp({"job": job, "lang": lang})
        return _resp({"error": _err(lang, "action inconnue : %s", action), "lang": lang}, 404)
