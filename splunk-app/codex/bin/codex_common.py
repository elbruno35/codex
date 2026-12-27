"""Accès partagé au moteur pour l'endpoint REST et la commande de recherche.

L'analyse lit directement $SPLUNK_HOME/etc/apps et etc/system sur le search head : elle reflète la
configuration installée au moment de l'appel. Un cache est invalidé dès qu'un fichier .conf/.meta change.

Le cache vit dans le processus Python : il est réutilisé d'un appel à l'autre par le handler REST
persistant (processus conservé par splunkd), mais repart de zéro à chaque exécution de la commande
de recherche « | codex » (un processus par recherche).

Langue : les textes produits par le moteur (alertes, statuts, documents, schémas) sont figés au moment
de la construction de l'Analyzer et des documents, dans la langue globale du module codex.i18n. Le cache
est donc tenu PAR LANGUE (« fr », « en ») et chaque fonction d'accès refixe la langue (i18n.set_lang)
avant de construire ou de renvoyer quoi que ce soit, car un autre appel a pu la changer entre-temps.
"""
import os   # chemins, variables d'environnement, parcours des dossiers et stat des fichiers
import sys  # sys.path, pour rendre importable le paquet codex/ embarqué dans bin/

# Dossier de ce script ($SPLUNK_HOME/etc/apps/codex/bin). Splunk lance les scripts avec un sys.path qui
# ne contient pas forcément bin/ : on l'ajoute pour importer le paquet codex/ (moteur) qui s'y trouve.
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:  # évite les doublons lors de ré-imports dans le processus persistant
    sys.path.insert(0, HERE)

from codex.analyze import Analyzer  # noqa: E402  moteur d'analyse (précédence, technologies, alertes)
from codex.conf import ConfFile  # noqa: E402  lecteur de fichier .conf (stanzas -> {clé: Entry})
from codex import conf as CONF  # noqa: E402  fichiers analysés
from codex import collector_conf as CC  # noqa: E402  validation (index, liste de fichiers)
from codex import logs as LOGS  # noqa: E402  journaux avec rotation

# Module de traduction du moteur : set_lang() (langue globale) et _() (texte français -> langue courante).
from codex import i18n  # noqa: E402

# Jeton Splunk du processus courant (handler REST : jeton système ; commande : jeton de la recherche) :
# lecture de la collection KV des instantanés de configuration (config_source = snapshot).
SESSION = {"key": None}
APP_NAME = "codex"  # nom du dossier de l'app sous etc/apps (pour lire ses propres paramètres)
# Racine de l'installation Splunk : fournie par splunkd dans l'environnement des scripts ; valeur
# par défaut pour une installation Linux standard (et pour les tests hors Splunk).
SPLUNK_HOME = os.environ.get("SPLUNK_HOME", "/opt/splunk")
APPS_DIR = os.path.join(SPLUNK_HOME, "etc", "apps")      # apps installées sur le search head
SYSTEM_DIR = os.path.join(SPLUNK_HOME, "etc", "system")  # system/default et system/local

# Apps internes Splunk exclues du regroupement par technologie (restent dans le calcul de précédence)
# Expression régulière ancrée (^...$) appliquée au nom de dossier de chaque app ; remplaçable par le
# paramètre exclude_apps de codex_settings.conf.
DEFAULT_EXCLUDE = (r"^(codex|TA-codex|alert_logevent|alert_webhook|appsbrowser|introspection_generator_addon|journald_input|"
                   r"launcher|legacy|python_upgrade_readiness_app|sample_app|splunk_archiver|splunk_assist|splunk_gdi|"
                   r"splunk_httpinput|splunk_instrumentation|splunk_internal_metrics|splunk_metrics_workspace|"
                   r"splunk_monitoring_console|splunk_rapid_diag|splunk_secure_gateway|splunk-dashboard-studio|"
                   r"splunk_essentials_\w+|SplunkForwarder|SplunkLightForwarder|framework|gettingstarted|user-prefs|"
                   r"search|learned|SplunkDeploymentServerConfig|splunk_ingest_actions|dmc|splunk_dashboard_studio)$")

DEFAULT_LANG = "fr"  # langue par défaut (rétro-compatibilité : appels sans paramètre lang)
DEFAULT_SOURCE_LABEL = "Search head — configuration installée"  # libellé source par défaut (texte source FR)

# Cache du module : fp = empreinte des fichiers lors de la dernière construction (commune à toutes les
# langues : une modification de configuration invalide toutes les langues à la fois) ;
# langs = {langue: {"an": Analyzer construit dans cette langue, "techs": {clé: analyse de technologie}}}.
_CACHE = {"fp": None, "langs": {}}
FP_TTL = 3.0  # secondes : durée de validité de l'empreinte des fichiers (voir get_analyzer)
# Cache d'analyse persistant : l'analyse complète d'une langue est sauvegardée sur disque (pickle) et relue
# au démarrage du processus si la configuration (empreinte) et la version de l'app n'ont pas changé.
# Premier affichage après un redémarrage de Splunk : ~0,1 s au lieu de plusieurs secondes. Fichiers locaux
# au membre (non répliqués), écrits par l'app seule, dans $SPLUNK_HOME/var/run/codex/cache.
CACHE_DIR = os.path.join(SPLUNK_HOME, "var", "run", "codex", "cache")

# Verrou global du moteur : la langue (codex.i18n) et les caches sont des états du processus. Le handler
# REST persistant et le thread d'un export GitLab l'acquièrent pour qu'une requête dans une langue ne
# change pas la langue d'un calcul en cours dans l'autre (textes mélangés). Réentrant : un même thread
# peut le reprendre (get_analyzer -> get_technology…).
import hashlib  # noqa: E402
import json  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
LOCK = threading.RLock()


def norm_lang(lang):
    """Normalise une langue demandée : « fr », « fr-FR », « fr_fr »... -> « fr » ; toute autre valeur
    non vide -> « en » ; valeur absente -> langue par défaut (« fr »)."""
    lang = (lang or "").strip().lower()
    if not lang:
        return DEFAULT_LANG
    return "fr" if lang.startswith("fr") else "en"


def use_lang(lang):
    """Fixe la langue globale du moteur (codex.i18n) et renvoie la langue normalisée.

    À appeler avant toute construction ou production de texte : la langue est un réglage global du
    processus, partagé par tous les appels (le handler REST persistant traite des utilisateurs de
    langues différentes l'un après l'autre)."""
    lang = norm_lang(lang)
    i18n.set_lang(lang)
    return lang


def _(text, lang=None):
    """Traduit un texte source français de l'app (catalogue locales/en_app.json du moteur).

    lang : langue à utiliser (fixée au passage) ; None = langue courante du moteur."""
    if lang is not None:
        use_lang(lang)
    return i18n._(text)


def analyzed_files(s=None):
    """Liste des fichiers .conf analysés (réglage analyzed_files) ; vide = tous."""
    s = s if s is not None else settings()
    return CC.analyzed_files(s.get("analyzed_files", "")) or None


def logger(name):
    """Journal de l'app (var/log/splunk/<name>.log), rotation selon [settings] log_max_size_mb / log_backup_count."""
    s = settings()
    return LOGS.get(name, SPLUNK_HOME, s.get("log_max_size_mb") or 10, s.get("log_backup_count") or 5,
                    fmt="%(message)s")


def settings():
    """Paramètres de l'app : default/codex_settings.conf, surchargés par local/.

    Stanza [settings] : paramètres simples (exclude_apps, source_label, relay_lookup, mapping_list,
    exclude_list, hf_only_list, hf_only_apps...). Stanza [mapping] : lignes « app = Technologie ».
    Retour : dictionnaire des paramètres (valeurs texte), complété par les clés calculées
    « mapping » ({app: technologie}), « exclude_list_set », « hf_only_list_set », « metric_list_set » et
    « source_split_set » (listes de noms d'apps).
    """
    # Valeurs par défaut si le fichier ou la clé est absent.
    out = {"exclude_apps": DEFAULT_EXCLUDE, "source_label": DEFAULT_SOURCE_LABEL,
           "relay_lookup": "syslog_relays.csv"}
    mapping = {}
    # Lecture default puis local : local écrase default, comme la précédence Splunk au sein d'une app.
    # Lecture directe du fichier (pas via l'API REST de configuration) : pas besoin de session Splunk.
    for d in ("default", "local"):
        # fichier absent = aucune stanza ; layer None car ces entrées ne participent pas à la précédence
        cf = ConfFile(os.path.join(APPS_DIR, APP_NAME, d, "codex_settings.conf"), None)
        for k, e in cf.stanzas.get("settings", {}).items():
            out[k] = e.value  # e est un Entry : on ne garde que la valeur
        for k, e in cf.stanzas.get("mapping", {}).items():
            mapping[k] = e.value
    # forme éditable depuis le tableau de bord : mapping_list = app=Technologie;app2=Technologie
    # (complète ou remplace les entrées de la stanza [mapping] ; les paires incomplètes sont ignorées)
    for part in (out.get("mapping_list") or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() and v.strip():
                mapping[k.strip()] = v.strip()
    out["mapping"] = mapping
    # Listes « a,b,c » converties en listes de noms nettoyés (entrées vides ignorées) :
    # exclude_list = apps à exclure des technologies ; hf_only_list = apps déployées seulement sur les HF.
    out["exclude_list_set"] = [x.strip() for x in (out.get("exclude_list") or "").split(",") if x.strip()]
    out["hf_only_list_set"] = [x.strip() for x in (out.get("hf_only_list") or "").split(",") if x.strip()]
    # metric_list = TA déclarés « métrique » (menu TA métriques) ; leurs sourcetypes de métriques sortent de la
    # documentation des TA.
    out["metric_list_set"] = [x.strip() for x in (out.get("metric_list") or "").split(",") if x.strip()]
    # source_split_list = TA qui distinguent leurs logs par source (ex. Splunk_TA_windows) : chaque source d'un même
    # sourcetype est documentée à part.
    out["source_split_set"] = [x.strip() for x in (out.get("source_split_list") or "").split(",") if x.strip()]
    return out


def fingerprint():
    """Empreinte des fichiers de configuration (chemins + mtime + taille).

    Parcourt default/, local/, metadata/ et lookups/ de chaque app et de etc/system, en ne retenant que
    les .conf, .meta et les deux lookups utilisées par l'analyse. Toute création, suppression ou
    modification d'un de ces fichiers change l'empreinte, ce qui invalide le cache (voir get_analyzer).
    Retour : (combinaison XOR des hachages, nombre de fichiers) ; le compteur détecte aussi les cas
    où le XOR seul ne changerait pas. Coût : quelques stat(), bien moins qu'une ré-analyse complète.
    """
    h = 0
    n = 0
    for base in (APPS_DIR, SYSTEM_DIR):
        if not os.path.isdir(base):
            continue
        # etc/system est lui-même structuré comme une app ; etc/apps contient un dossier par app.
        dirs = [base] if base == SYSTEM_DIR else [os.path.join(base, a) for a in os.listdir(base)]
        for app in dirs:
            for sub in ("default", "local", "metadata", "lookups"):
                d = os.path.join(app, sub)
                if not os.path.isdir(d):
                    continue
                try:
                    for f in os.listdir(d):
                        if f.endswith((".conf", ".meta")) or f in ("syslog_relays.csv", "codex_hf_inputs.csv"):
                            st = os.stat(os.path.join(d, f))
                            # XOR : résultat indépendant de l'ordre de parcours de listdir.
                            # Hachage stable entre processus (hash() de Python est aléatoire par processus) :
                            # nécessaire pour retrouver le cache d'analyse sur disque après un redémarrage.
                            h ^= int(hashlib.sha1(repr((d, f, st.st_mtime_ns, st.st_size)).encode("utf-8")).hexdigest()[:16], 16)
                            n += 1
                except OSError:
                    # dossier/fichier illisible ou supprimé pendant le parcours : on l'ignore
                    continue
    return (h, n)


_PROFILE = {"at": 0.0, "value": None}


def profile():
    """Profil de l'instance (codex.role : REST avec le jeton du processus, sinon fichiers), mémorisé une
    minute : affiché dans la page Configuration (rôle détecté de cette instance)."""
    now = time.time()
    if _PROFILE["value"] is not None and now - _PROFILE["at"] < 60:
        return _PROFILE["value"]
    from codex import role as ROLE
    key = SESSION.get("key")

    def rest(path):
        try:
            import splunk.rest as R
            resp, content = R.simpleRequest(path + "?output_mode=json", sessionKey=key, raiseAllErrors=False,
                                            timeout=15)
            st = int(getattr(resp, "status", 0) or resp.get("status", 0))
            return json.loads(content) if st == 200 and content else None
        except Exception:
            return None
    prof = ROLE.detect(SPLUNK_HOME, rest if key else None)
    _PROFILE.update(at=now, value=prof)
    return prof


def _source(s):
    """Source de configuration effective (auto résolu) : local | snapshot."""
    import codex_snapshots as SNP
    return SNP.params(s)["source"]


def _hf_labels(s):
    """Étiquettes de racines dont les apps sont propres aux HF : en source « instantanés » avec priorité à la
    copie locale (TA partagés documentés depuis le search head), une app qui vient d'un instantané de HF
    n'est pas installée sur le search head : c'est un TA propre aux HF (collecte API, cloud, JDBC)."""
    if (s.get("snapshot_priority") or "local") == "local" and (s.get("snapshot_merge_local") or "1") in ("1", "true") \
            and _source(s) == "snapshot":
        return ("HF",)
    return ()


def get_analyzer(force=False, lang=None):
    """Retourne l'Analyzer de la configuration installée dans la langue demandée, reconstruit seulement si
    nécessaire.

    force : True pour reconstruire même si l'empreinte n'a pas changé (bouton « rafraîchir »,
    écran des paramètres) ; toutes les langues sont alors invalidées, seule la langue demandée est
    reconstruite (les autres le seront à leur prochain usage).
    lang : « fr » ou « en » (toute valeur est normalisée par norm_lang) ; None = « fr » (rétro-compatibilité).
    La langue globale du moteur est fixée AVANT la construction (les textes sont produits à ce moment-là)
    et reste fixée au retour, pour les traitements que l'appelant enchaîne (documents, schémas).
    """
    lang = use_lang(lang)  # langue fixée avant tout calcul
    # Empreinte recalculée au plus toutes les FP_TTL secondes (des centaines d'appels par requête lourde) :
    # une modification de configuration est vue au plus tard après ce délai (ou par force=True).
    now = time.time()
    if force or now - _CACHE.get("fp_at", 0) > FP_TTL:
        # Source « instantanés » : la génération synchronisée fait partie de l'empreinte (nouvel instantané
        # d'un HF = ré-analyse), comme les racines retenues.
        import codex_snapshots as SNP
        _CACHE["sources"] = SNP.analyzer_sources()
        _s = settings()
        _CACHE["fp_now"] = (fingerprint(), _CACHE["sources"][2], tuple(_CACHE["sources"][0]),
                            _s.get("analyzed_files", ""), _s.get("analyze_lookups", "1"))
        _CACHE["fp_at"] = now
    fp = _CACHE["fp_now"]
    if force or _CACHE["fp"] != fp:
        # Configuration modifiée (ou reconstruction forcée) : toutes les langues sont périmées.
        _CACHE["langs"] = {}
        _CACHE["fp"] = fp
    entry = _CACHE["langs"].get(lang)  # cache de cette langue : {"an": ..., "techs": {...}}
    if entry is None and not force:
        entry = _disk_load(lang, fp)
        if entry is not None:
            _CACHE["langs"][lang] = entry
    if entry is None:
        s = settings()
        # Racines : apps de cette instance (« SH »), ou instantanés des HF (« HF ») complétés au besoin des
        # apps locales absentes des instantanés (codex_snapshots.analyzer_sources). TA présents seulement sur
        # les HF : hf_only_apps (regex), hf_only_list (noms) et, en source « instantanés » avec priorité locale,
        # toute app venue d'un instantané de HF (_hf_labels). Les paramètres vides deviennent None.
        roots, hf_inputs, _gen = _CACHE.get("sources") or ([(APPS_DIR, "SH")], [], None)
        # Fichiers analysés (page Configuration) : seuls ces .conf sont lus, et les lookups si demandés.
        CONF.set_analyzed(analyzed_files(s), CC.truthy(s.get("analyze_lookups", "1")))
        an = Analyzer(roots, system_dir=SYSTEM_DIR, overrides=s["mapping"], hf_inputs=hf_inputs or None,
                      exclude_apps=s.get("exclude_apps") or None, hf_only_labels=_hf_labels(s),
                      hf_only_apps=s.get("hf_only_apps") or None,
                      relay_lookup=s.get("relay_lookup") or "syslog_relays.csv",
                      exclude_list=s["exclude_list_set"], hf_only_list=s["hf_only_list_set"],
                      metric_list=s["metric_list_set"], source_split=s["source_split_set"])
        # Nouvelle entrée de cache : les analyses de technologies sont calculées à la demande.
        entry = _CACHE["langs"][lang] = {"an": an, "techs": {}}
        _disk_save(lang)
    return entry["an"]


def _app_build():
    """Version et build de l'app (app.conf) : un changement de code invalide le cache disque."""
    try:
        with open(os.path.join(os.path.dirname(HERE), "default", "app.conf"), encoding="utf-8") as fh:
            txt = fh.read()
        import re
        return "/".join(re.findall(r"^(?:version|build)\s*=\s*(\S+)", txt, re.M))
    except OSError:
        return "?"


def _disk_path(lang, fp):
    import hashlib
    h = hashlib.sha1(repr((fp, _app_build(), sys.version_info[:2])).encode("utf-8")).hexdigest()[:16]
    return os.path.join(CACHE_DIR, "analysis-%s-%s.pickle" % (lang, h))


def _disk_load(lang, fp):
    """Entrée de cache relue sur disque, ou None (absente, périmée ou illisible)."""
    import pickle
    p = _disk_path(lang, fp)
    try:
        with open(p, "rb") as fh:
            entry = pickle.load(fh)
        if isinstance(entry, dict) and "an" in entry:
            return entry
    except Exception:
        pass
    return None


def _disk_save(lang):
    """Sauvegarde atomique de l'entrée de cache de la langue ; supprime les anciennes versions. Best effort :
    une erreur (disque, droits) n'empêche jamais l'affichage."""
    import pickle
    entry = _CACHE["langs"].get(lang)
    if entry is None or _CACHE.get("fp") is None:
        return
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        p = _disk_path(lang, _CACHE["fp"])
        tmp = "%s.%d.tmp" % (p, os.getpid())
        with open(tmp, "wb") as fh:
            pickle.dump(entry, fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, p)
        for f in os.listdir(CACHE_DIR):
            full = os.path.join(CACHE_DIR, f)
            if f.startswith("analysis-%s-" % lang) and full != p:
                try:
                    os.remove(full)
                except OSError:
                    pass
    except Exception:
        pass


def get_technology(key, lang=None):
    """Analyse complète d'une technologie (dictionnaire), mise en cache par langue et par clé.

    key : clé de technologie (ex. « fortinet »), supposée valide (vérifiée par l'appelant).
    lang : « fr » ou « en » ; None = « fr » (rétro-compatibilité).
    L'appel à get_analyzer() en premier fixe la langue et garantit que le cache est vidé si la
    configuration a changé.
    """
    an = get_analyzer(lang=lang)
    cache = _CACHE["langs"][norm_lang(lang)]["techs"]  # analyses déjà faites dans cette langue
    if key not in cache:
        cache[key] = an.technology(key)  # calcul coûteux, fait une seule fois par version et par langue
    return cache[key]


def ensure_complete(lang=None):
    """Analyse toutes les technologies et tous les sourcetypes connus (une fois par version et par langue).

    Certaines alertes (ex. KV_MODE_SOURCE) ne sont émises qu'à l'analyse des champs d'un sourcetype : sans
    ce passage, la liste des contrôles dépendrait des vues déjà consultées et un export ne serait pas
    reproductible. Retour : {sourcetype: explication} des sourcetypes listés (réutilisé par l'export)."""
    from codex import simulate as SIM
    an = get_analyzer(lang=lang)
    entry = _CACHE["langs"][norm_lang(lang)]
    if "explain" not in entry:
        for t in an.technology_list():
            get_technology(t["key"], lang)
        sts, _h = SIM.sourcetype_list(an, include_native=False)
        entry["sts"] = sts
        entry["explain"] = dict((x["sourcetype"], SIM.explain(an, x["sourcetype"], None)) for x in sts)
        _disk_save(norm_lang(lang))  # analyse complète : sauvegardée pour le prochain démarrage
    return entry["explain"]


def cached_sourcetypes(lang=None):
    """Sourcetypes listés par ensure_complete (même ordre)."""
    ensure_complete(lang)
    return _CACHE["langs"][norm_lang(lang)]["sts"]


def splunk_users(user_key):
    """Noms des comptes Splunk (pour détecter les propriétaires orphelins), ou None si la liste n'est pas
    lisible avec les droits de l'utilisateur (capacité list_users absente)."""
    import json as _json
    try:
        import splunk.rest as R
        resp, content = R.simpleRequest("/services/authentication/users?output_mode=json&count=0",
                                        sessionKey=user_key, method="GET", raiseAllErrors=False)
        if int(getattr(resp, "status", 0) or resp.get("status", 0)) != 200:
            return None
        return set(e["name"] for e in _json.loads(content).get("entry") or [])
    except Exception:
        return None


def cached_langs():
    """Langues actuellement en cache (diagnostic et tests)."""
    return sorted(_CACHE["langs"].keys())


def source_label(lang=None):
    """Libellé « source » affiché dans les documents exportés (paramètre source_label de l'app).

    Le libellé par défaut (non personnalisé) est traduit dans la langue demandée ; un libellé saisi
    par l'administrateur est repris tel quel. lang : None = langue courante du moteur."""
    s = settings()
    v = s.get("source_label") or DEFAULT_SOURCE_LABEL
    if v == DEFAULT_SOURCE_LABEL and _source(s) == "snapshot":
        import codex_snapshots as SNP
        return SNP.label(lang)
    return _(v, lang) if v == DEFAULT_SOURCE_LABEL else v
