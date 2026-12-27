"""Analyse du traitement des logs : technologies, chaînes d'indexation, champs, CIM, alertes.

Ce module est le moteur d'analyse de CODEX. À partir des TA Splunk chargés par `conf.load_apps`,
il reconstitue pour chaque sourcetype ce que Splunk fait réellement des événements :

1. Inventaire des stanzas props.conf (sourcetype, source::, host::, stanzas à motif).
2. Chaîne d'indexation (contexte de précédence « global ») : parsing (découpage, horodatage),
   SEDCMD-, TRANSFORMS-, RULESET-, avec les réécritures de sourcetype / index / source / host
   et les envois vers la nullQueue. Le calcul tient compte du tier qui parse réellement le flux :
   indexeurs pour les flux syslog reçus via HEC /event, heavy forwarders pour les inputs API.
3. Redirections de sourcetype : quel sourcetype d'entrée produit quel sourcetype final. Point clé
   Splunk : après une réécriture de sourcetype à l'indexation, les directives d'indexation de la
   cible ne sont PAS rejouées (seules celles de l'entrée s'appliquent).
4. Champs créés à la recherche (contexte « app/user »), dans l'ordre d'exécution Splunk :
   champs indexés -> EXTRACT -> REPORT -> KV_MODE -> FIELDALIAS -> EVAL -> LOOKUP.
5. Rattachement CIM : eventtypes -> tags -> datasets des data models.
6. Contrôles et alertes (conflits de précédence, transforms introuvables, regex invalides…).
7. Restitution par « technologie » (regroupement des TA et sourcetypes d'un même produit).

Compatible Python 3.9 (Python embarqué dans Splunk 9.4), bibliothèque standard uniquement.
"""
import os  # chemins de fichiers (dossiers lookups/, README/inputs.conf.spec, noms de fichiers)
import re  # expressions régulières : analyse des noms de clés, des regex Splunk, des modèles FORMAT

from . import knowledge as K  # connaissances Splunk : phases des directives, mots-clés techno, table CIM
from . import parsers as P  # analyseurs de valeurs : regex PCRE, FORMAT, FIELDALIAS, LOOKUP, INGEST_EVAL
from . import spl_eval as SE  # valeurs que peut renvoyer une expression INGEST_EVAL (sourcetypes possibles)
from . import metrics as M  # TA de type métrique : détection des sourcetypes de métriques
from . import sources as S  # sources externes : lookup des relais syslog, inputs des heavy forwarders
from .conf import load_apps  # lecture des TA et calcul de précédence (contextes global / app-user)
from . import conf as C  # fichiers analysés (réglage « fichiers analysés »), lookups
from . import confsyntax as CS  # règle commune de lecture des .conf (commentaires en fin de ligne)
from .i18n import _  # traduction des textes affichés (français / anglais)

# Ordre d'application des extractions à la recherche (documentation Splunk « search-time operations
# sequence ») : les champs indexés existent déjà, puis EXTRACT (regex inline), REPORT (transforms),
# KV_MODE (extraction automatique), FIELDALIAS, EVAL (champs calculés), et enfin LOOKUP automatiques.
# L'index (+1) dans cette liste sert de numéro d'ordre (colonne « order ») dans l'inventaire des champs.
SEARCH_ORDER = ["INDEXED", "EXTRACT", "REPORT", "KV_MODE", "FIELDALIAS", "EVAL", "LOOKUP"]
# Libellé affiché pour chaque méthode de création de champ (clé interne -> texte du document).
# Textes sources français : traduits par _() au moment de l'utilisation (pas à l'import).
METHOD_LABEL = {
    "META": "Métadonnée (indexation)",  # sourcetype / index / source / host fixés par un transform d'indexation
    "INDEXED": "Champ indexé",  # champ écrit dans l'index (WRITE_META, INGEST_EVAL, INDEXED_EXTRACTIONS)
    "EXTRACT": "EXTRACT (regex inline)",  # props.conf EXTRACT-<classe> = regex à groupes nommés
    "REPORT": "REPORT (transforms)",  # props.conf REPORT-<classe> -> stanza(s) transforms.conf
    "KV_MODE": "KV_MODE (automatique)",  # extraction automatique clé=valeur / json / xml
    "FIELDALIAS": "FIELDALIAS",  # alias d'un champ existant (AS / ASNEW)
    "EVAL": "EVAL (champ calculé)",  # EVAL-<champ> = expression eval
    "LOOKUP": "LOOKUP (automatique)",  # LOOKUP-<classe> = table entrée OUTPUT sortie
    "DYN": "Dynamique (attendu)",  # champ utilisé ailleurs, supposé produit par une extraction dynamique
}
# Ordre de tri des sévérités d'alerte (les plus graves d'abord).
SEV_ORDER = {"bloquant": 0, "attention": 1, "info": 2}
# Clés de technologies (cf. K.TECH_KEYWORDS) collectées par API cloud sur les HF, jamais par syslog.
CLOUD_TECHS = ("aws", "o365", "defender", "gcp", "azure")


class _Tagged(str):
    """Texte affichable (déjà traduit) portant une étiquette technique non traduite.

    Les tests de logique s'appuient sur l'étiquette (attribut `tag`) et non sur le texte, qui dépend de la
    langue (ex. raison « non utilisé », fichier de lookup introuvable). Sérialisé comme une chaîne ordinaire."""

    def __new__(cls, text, tag):
        obj = str.__new__(cls, text)
        obj.tag = tag  # étiquette stable, indépendante de la langue
        return obj


def _tag(v):
    """Étiquette technique d'un texte produit par _Tagged (None pour une chaîne ordinaire)."""
    return getattr(v, "tag", None)


def _class_sort(keys, prefix):
    """Clés d'une famille de classes (ex. « TRANSFORMS- ») triées par nom de classe.

    Splunk applique les classes d'une même famille dans l'ordre lexicographique ASCII de leur nom
    (partie après le préfixe), quel que soit le fichier ou la ligne où elles sont déclarées.
    keys : itérable de noms de clés ; prefix : préfixe de famille, tiret compris.
    Retour : liste des clés concernées, dans l'ordre d'exécution Splunk."""
    return sorted((k for k in keys if k.startswith(prefix)), key=lambda k: k[len(prefix):])


def where(res):
    """Provenance structurée d'une valeur effective (Resolution de conf.py).

    Retour : dict {app, dir (default/local), conf (props, transforms…), stanza, key, line},
    utilisé partout dans les documents pour indiquer d'où vient une directive."""
    e = res.entry  # Entry gagnante : porte la couche (app + default/local) et la ligne
    return {"app": e.layer.app, "dir": e.layer.kind, "conf": res._conf, "stanza": res.stanza,
            "key": res.key, "line": e.line}


def where_str(w):
    """Forme texte d'une provenance `where()` : « app/local/props.conf [stanza] clé (l.12) »."""
    return "%s/%s/%s.conf [%s] %s (l.%s)" % (w["app"], w["dir"], w["conf"], w["stanza"], w["key"], w["line"])


def overridden_list(res):
    """Valeurs écrasées par la précédence pour une Resolution : [{app, dir, value, line}],
    de la plus prioritaire à la moins prioritaire (utile pour documenter les surcharges)."""
    return [{"app": e.layer.app, "dir": e.layer.kind, "value": e.value, "line": e.line} for e in res.overridden]


class Analyzer(object):
    """Analyse complète d'un ensemble de TA Splunk.

    L'analyse est faite une fois à la construction (méthode `_scan`) ; les méthodes publiques
    (`technology_list`, `technology`, `indexes_for`, `overlay_report`, `apps_overview`…) restituent
    ensuite les résultats. Les alertes sont accumulées dans `self.alerts` au fil de l'analyse.
    """

    def __init__(self, roots, system_dir=None, overrides=None, exclude_apps=None,
                 hf_only_labels=("HF_SH",), hf_only_apps=None, relay_lookup=S.RELAY_LOOKUP_DEFAULT,
                 hf_inputs=None, exclude_list=None, hf_only_list=None, metric_list=None, source_split=None):
        """roots : [(chemin, étiquette)], ex. [("/opt/splunk/etc/apps", "SH")].
        system_dir : chemin de etc/system, pour inclure system/local et system/default dans la précédence.
        overrides : {nom d'app: nom de technologie} imposé (prioritaire sur la détection par mots-clés).
        exclude_apps : regex des apps exclues du regroupement par technologie (elles restent prises en compte
        dans le calcul de précédence).
        hf_only_labels : étiquettes de racines dont les apps ne sont déployées que sur les heavy forwarders.
        hf_only_apps : regex de noms d'apps déployées uniquement sur les HF.
        relay_lookup : nom (ou chemin) de la lookup des relais syslog (sourcetype, index, host).
        hf_inputs : fichiers d'inputs des HF (sortie btool ou CSV) à prendre en compte.
        exclude_list : liste explicite de noms d'apps exclues du regroupement par technologie.
        hf_only_list : liste explicite de noms d'apps déployées uniquement sur les HF.
        metric_list : noms d'apps déclarées « TA métrique » : leurs sourcetypes de métriques sont retirés de la
        documentation des TA (technologies) et documentés dans le menu « TA métriques » (voir metrics.py).
        source_split : noms d'apps dont les stanzas [source::<valeur fixe>] distinguent les logs d'un même
        sourcetype (ex. Splunk_TA_windows : sourcetype WinEventLog, source WinEventLog:Security) : chaque source
        est documentée à part (voir split_sources)."""
        # Chargement des TA et de la précédence (Config : apps, couches, resolve()).
        self.cfg = load_apps(roots, include_system=system_dir)
        self.overrides = overrides or {}  # technologie forcée par app
        self.exclude_re = re.compile(exclude_apps) if exclude_apps else None  # regex d'exclusion (ou None)
        self.exclude_set = set(exclude_list or [])  # exclusions nominatives
        # TA déployés uniquement sur les HF (absents des indexeurs, qui portent les collecteurs HEC)
        hf_re = re.compile(hf_only_apps) if hf_only_apps else None
        # Une app est « HF seulement » si sa racine porte une étiquette HF, si son nom correspond à la regex,
        # ou si elle est listée explicitement. frozenset : sert directement de paramètre `exclude` de resolve().
        self.hf_only = frozenset(n for n, a in self.cfg.apps.items()
                                 if (a.root_label in (hf_only_labels or ())) or (hf_re and hf_re.search(n))
                                 or n in set(hf_only_list or []))
        # TA déclarés « métrique » (présents dans l'analyse uniquement).
        self.metric_apps = frozenset(n for n in (metric_list or []) if n in self.cfg.apps)
        # TA dont les sources sont documentées à part (présents dans l'analyse uniquement).
        self.split_apps = frozenset(n for n in (source_split or []) if n in self.cfg.apps)
        self.alerts = []  # alertes : dicts {severity, code, message, where, sourcetype, techs}
        self._alert_keys = set()  # (code, message) déjà émis : évite les doublons d'alerte
        # sources externes : lookup des relais syslog et inputs des HF
        # Dossiers lookups/ de toutes les apps (ordre alphabétique) où chercher ces fichiers CSV.
        lookup_dirs = [os.path.join(a.path, "lookups") for n, a in sorted(self.cfg.apps.items())]
        if system_dir:
            lookup_dirs.append(os.path.join(system_dir, "lookups"))  # etc/system/lookups en dernier recours
        self.relay_path = S.find_lookup(relay_lookup, lookup_dirs)  # chemin trouvé, ou None
        # relay : {sourcetype: {index: [hôtes]}} ; relay_anomalies : [(ligne, msg)] ; relay_rows : nb lignes.
        self.relay, self.relay_anomalies, self.relay_rows = ({}, [], 0)
        if self.relay_path:
            self.relay, self.relay_anomalies, self.relay_rows = S.load_relay_lookup(self.relay_path)
        # Inputs des HF : fichiers fournis explicitement + lookup codex_hf_inputs.csv si présente dans une app.
        inputs_paths = list(hf_inputs or [])
        found = S.find_lookup(S.HF_INPUTS_LOOKUP, lookup_dirs)
        if found:
            inputs_paths.append(found)
        self.hf_inputs = S.load_hf_inputs(inputs_paths)  # lignes {hf, app, stanza, type, index, sourcetype…}
        self.hf_inputs_sources = inputs_paths  # fichiers effectivement utilisés (pour la traçabilité)
        # Inputs déclarés dans les inputs.conf des TA analysés (default/ et local/), précédence globale
        # appliquée. Un input déjà présent dans un export btool d'un HF n'est pas répété (le HF fait foi).
        self.conf_inputs = self._conf_inputs()
        known_stanzas = set(r["stanza"] for r in self.hf_inputs)
        self.hf_inputs = self.hf_inputs + [r for r in self.conf_inputs if r["stanza"] not in known_stanzas]
        # Table CIM (modèle, dataset, tags requis, champs) : lue depuis Splunk_SA_CIM si présent,
        # sinon table de repli intégrée ; cim_source indique l'origine retenue.
        self.cim, self.cim_source = K.cim_table([a.path for a in self.cfg.apps.values()
                                                 if a.name.lower().startswith("splunk_sa_cim")])
        self._scan()  # toute l'analyse est faite ici, une fois pour toutes
        self._input_checks()  # contrôles sur les inputs (index hérité d'une autre app)

    # ------------------------------------------------------------------ inputs des TA
    def _conf_inputs(self):
        """Inputs déclarés dans les inputs.conf des apps lues (collectes API / modulaires des HF).

        Chaque stanza « type://nom » est fusionnée selon la précédence globale (comme btool sur un HF) ;
        l'index vient de la stanza, sinon de la stanza du type (« [type] »), sinon de [default], sinon
        « main ». Retour : lignes au format HF_INPUT_COLUMNS, avec la colonne hf = origine de la
        déclaration et « where » = fichier et ligne de la valeur d'index retenue."""
        rows = []
        stanzas = self.cfg.all_stanzas("inputs")  # {stanza: [couches]} sur toutes les apps
        # Valeurs globales : [default] de inputs.conf (toutes apps + system, précédence globale).
        dflt = self.cfg.resolve("inputs", "default", "global")
        for st in sorted(stanzas):
            if "://" not in st:
                continue  # [default], [type] seuls : valeurs par défaut, pas des inputs
            typ = st.split("://", 1)[0]
            if typ in S.NON_API_INPUT_TYPES:
                continue  # récepteurs réseau / techniques : ne fixent pas l'index d'une collecte
            r = self.cfg.resolve("inputs", st, "global")
            per_type = self.cfg.resolve("inputs", typ, "global")  # valeurs par défaut du type d'input
            src = r.get("index") or per_type.get("index") or dflt.get("index")
            index = src.value if src else ""
            if not index or index == "default":
                index = _("main (défaut Splunk)")  # index=default : index par défaut du serveur, main
            # App qui déclare l'input : celle de la couche la plus prioritaire qui contient la stanza.
            decl = self.cfg.stanza_entries("inputs", st, "global")
            app = decl[0][0].app if decl else ""
            g = lambda k: r[k].value if k in r else ""
            dis = r.get("disabled") or per_type.get("disabled")
            rows.append({"hf": "inputs.conf (%s)" % (self.cfg.apps[app].root_label or "TA") if app in self.cfg.apps
                         else "inputs.conf", "app": app, "stanza": st, "type": typ, "index": index,
                         "sourcetype": g("sourcetype") or (per_type["sourcetype"].value
                                                           if "sourcetype" in per_type else ""),
                         "disabled": dis.value if dis else "0", "interval": g("interval"),
                         "where": "%s/%s/inputs.conf [%s] l.%d" % (src.entry.layer.app, src.entry.layer.kind,
                                                                  src.stanza, src.entry.line) if src else "",
                         # D'où vient l'index : la stanza de l'input, la stanza du type, [default] (fusionné entre
                         # toutes les apps, donc éventuellement porté par une autre app), ou le défaut Splunk.
                         "index_from": ("stanza" if "index" in r else "type" if "index" in per_type
                                        else "default" if "index" in dflt else "splunk"),
                         "index_app": src.entry.layer.app if src else ""})
        return rows

    # ------------------------------------------------------------------ alertes
    def alert(self, sev, code, msg, techs=None, where=None, sourcetype=None):
        """Enregistre une alerte (sans doublon sur le couple code + message).

        sev : « bloquant », « attention » ou « info » ; code : identifiant stable (ex. CONFLIT_PRECEDENCE) ;
        msg : texte explicatif ; techs : clés de technologies concernées (pour filtrer par document) ;
        where : provenance lisible ; sourcetype : sourcetype concerné (autre critère de rattachement)."""
        k = (code, msg)
        if k in self._alert_keys:
            return  # même alerte déjà émise (ex. via plusieurs chemins d'analyse)
        self._alert_keys.add(k)
        self.alerts.append({"severity": sev, "code": code, "message": msg, "where": where or "",
                            "sourcetype": sourcetype or "", "techs": set(techs or [])})

    # ------------------------------------------------------------------ inventaire
    def _scan(self):
        """Analyse globale, exécutée une fois par le constructeur.

        Ordre imposé par les dépendances : classement des stanzas props -> rôles des apps -> chaînes
        d'indexation -> cibles de redirection -> producteurs -> technologies -> contrôles globaux."""
        cfg = self.cfg
        self.props_stanzas = cfg.all_stanzas("props")  # {stanza: [couches]} toutes apps confondues
        self.st_stanzas = {}  # stanzas de sourcetype (nom simple)
        self.source_stanzas = {}  # stanzas [source::<motif>]
        self.host_stanzas = {}  # stanzas [host::<motif>]
        self.pattern_stanzas = {}  # stanzas à motif « (?::){0}xxx* » (s'appliquent à plusieurs sourcetypes)
        for st, layers in self.props_stanzas.items():
            if st == "default":
                continue  # [default] : valeurs par défaut de toutes les stanzas, pas un sourcetype
            if st.startswith("source::"):
                self.source_stanzas[st] = layers
            elif st.startswith("host::"):
                self.host_stanzas[st] = layers
            elif st.startswith(("rule::", "delayedrule::")):
                continue  # règles de classification automatique de sourcetype : hors périmètre
            elif st.startswith("(?::){0}"):
                # Astuce Splunk : préfixe regex qui ne correspond à rien, permettant un motif « * » sur le nom
                # de sourcetype (ex. « (?::){0}WinEventLog:* »).
                self.pattern_stanzas[st] = layers
            else:
                self.st_stanzas[st] = layers  # stanza de sourcetype classique
        self._apps_with_inputs = self._modular_input_apps()  # {app: [types d'inputs modulaires]}
        self._classify_apps()  # rôle de chaque TA (principal / surcharge) + st_apps
        # Chaîne d'indexation de chaque sourcetype déclaré (tri : résultat déterministe).
        self._index_chains = {}
        for st in sorted(self.st_stanzas):
            self._index_chains[st] = self._index_chain(st)
        # stanzas source:: / host:: / à motif portant des directives d'indexation : autres points d'entrée
        self._meta_chains = {}
        for st in sorted(list(self.source_stanzas) + list(self.host_stanzas) + list(self.pattern_stanzas)):
            r = cfg.resolve("props", st, "global")
            # Seules celles qui modifient le flux (transforms, ingest actions, sed) constituent une chaîne utile.
            if any(k.startswith(("TRANSFORMS-", "RULESET-", "SEDCMD-")) for k in r):
                self._meta_chains[st] = self._index_chain(st)
        self._expand_dynamic_finals()  # rapproche les cibles « sourcetype::xxx_$1 » des sourcetypes connus
        # entrées et cibles
        self.targets = {}  # cible -> [entrées]
        for st, ch in list(self._index_chains.items()) + list(self._meta_chains.items()):
            for f in ch["finals"]:
                # On ne retient que les vraies redirections : sourcetype différent de l'entrée et non dynamique.
                if f["sourcetype"] != st and "$" not in f["sourcetype"]:
                    if st not in self.targets.setdefault(f["sourcetype"], []):
                        self.targets[f["sourcetype"]].append(st)
        self._build_producers()  # index inverse : sourcetype -> transforms qui le produisent
        # Stanzas [source::…] qui fixent directement « sourcetype = X » : X est alors un sourcetype d'entrée.
        for st, layers in self.source_stanzas.items():
            r = cfg.resolve("props", st, "global")
            if "sourcetype" in r:
                # Création paresseuse du dictionnaire {sourcetype: [stanzas source:: qui l'attribuent]}.
                self._assigned_by_source = getattr(self, "_assigned_by_source", {})
                self._assigned_by_source.setdefault(r["sourcetype"].value, []).append(st)
        if not hasattr(self, "_assigned_by_source"):
            self._assigned_by_source = {}  # aucune attribution par source : dictionnaire vide
        # Sourcetypes de métriques (raisons de détection), puis ceux des TA déclarés métriques : ces derniers
        # sortent de la documentation des TA (technologies) et sont documentés dans le menu « TA métriques ».
        self.metric_reasons = M.detect(self)
        self.metric_sts = frozenset(st for st in self.metric_reasons
                                    if set(self.st_apps.get(st) or []) & self.metric_apps)
        self._assign_technologies()  # regroupement sourcetypes / apps par technologie
        self._global_checks()  # contrôles transverses -> alertes

    def _chain(self, name):
        """Chaîne d'indexation d'un point d'entrée : stanza de sourcetype, ou à défaut source::/host::/motif.
        Retour : dict produit par `_index_chain`, ou None."""
        return self._index_chains.get(name) or self._meta_chains.get(name)

    def _declared(self):
        """Ensemble des sourcetypes « connus » : définis dans un props.conf ou envoyés par les relais syslog."""
        return set(self.st_stanzas) | set(self.relay)

    def _template_regex(self, template, regex):
        """'WMI:$1' + REGEX -> regex Python des valeurs possibles (groupe capturant si exploitable).

        Chaque $n du modèle FORMAT est remplacé par le contenu du n-ième groupe capturant de la REGEX
        du transform (s'il compile en Python), sinon par « .+ ». Les parties littérales sont échappées.
        Retour : regex compilée ancrée (^…$), à tester contre les noms de sourcetypes déclarés."""
        groups = P.capture_groups(regex or "")  # contenu textuel de chaque groupe capturant, dans l'ordre
        out, pos = [], 0  # morceaux de la regex résultat ; position courante dans le modèle
        for m in re.finditer(r"\$(\d+)", template):  # chaque référence $n du modèle
            out.append(re.escape(template[pos:m.start()]))  # partie littérale qui précède
            n = int(m.group(1))
            g = groups[n - 1] if 0 < n <= len(groups) else None  # groupe référencé (base 1), s'il existe
            sub = ".+"  # par défaut : n'importe quelle valeur non vide
            if g:
                try:
                    re.compile(P.pcre_to_python(g))  # le groupe doit être une regex Python valide
                    sub = "(?:%s)" % P.pcre_to_python(g)  # groupe non capturant pour l'isoler
                except Exception:
                    sub = ".+"  # syntaxe PCRE non transposable : repli générique
            out.append(sub)
            pos = m.end()
        out.append(re.escape(template[pos:]))  # partie littérale finale
        try:
            return re.compile("^" + "".join(out) + "$")
        except Exception:
            # Combinaison invalide : repli sur le modèle littéral où $1 = « .+ ».
            return re.compile("^" + re.escape(template).replace(r"\$1", ".+") + "$")

    @staticmethod
    def _caller_literal(caller):
        """Partie littérale du nom d'un appelant (« (?::){0}WinEventLog:*\\S+ » -> « WinEventLog: »).

        Retire le préfixe source::/host:: et l'astuce « (?::){0} », puis coupe au premier caractère
        générique (*, ?, \\, [, (, |, ...). Sert à simuler la valeur du sourcetype courant."""
        name = caller.split("::", 1)[1] if caller.startswith(("source::", "host::")) else caller
        name = name.replace("(?::){0}", "")
        return re.split(r"[*?\\\[(|]|\.\.\.", name)[0]  # préfixe avant le premier joker

    def _dynamic_values(self, tname, template, caller, declared):
        """Valeurs possibles d'une cible dynamique, rapprochées des sourcetypes déclarés.

        tname : stanza transforms.conf qui réécrit le sourcetype ; template : FORMAT sans « sourcetype:: »
        (ex. « WinEventLog:$1 ») ; caller : stanza props.conf qui appelle le transform ; declared : ensemble
        des sourcetypes connus. Retour : liste des sourcetypes déclarés que le modèle peut produire."""
        tr = self.cfg.resolve("transforms", tname or "", "global")  # transform vu à l'indexation
        regex = tr["REGEX"].value if "REGEX" in tr else ""
        # SOURCE_KEY : champ sur lequel la REGEX est appliquée (_raw par défaut).
        sk = (tr["SOURCE_KEY"].value if "SOURCE_KEY" in tr else "_raw").strip().lower()
        literal_tpl = re.sub(r"\$\d+", "", template)  # partie fixe du modèle (sans les $n)
        if sk in ("metadata:sourcetype", "_metadata:sourcetype"):
            # valeur calculée à partir du sourcetype courant : on rejoue la regex sur le nom de l'appelant
            # (la valeur de MetaData:Sourcetype a la forme « sourcetype::<nom> »).
            sample = "sourcetype::" + self._caller_literal(caller)
            try:
                m = re.search(P.pcre_to_python(regex), sample)
            except Exception:
                m = None  # regex non transposable en Python
            if not m:
                return []
            # Substitution de chaque $n par le groupe capturé correspondant (vide si absent).
            val = re.sub(r"\$(\d+)", lambda g: (m.group(int(g.group(1))) or "") if int(g.group(1)) <= len(m.groups()) else "",
                         template)
            return [val] if val in declared else []
        groups = [g for g in P.capture_groups(regex) if g]  # groupes capturants non vides
        # Le rapprochement n'a de sens que si le modèle ou un groupe contient du texte littéral
        # (une fois ôtés les échappements et classes de caractères) : sinon tout sourcetype correspondrait.
        informative = literal_tpl or any(re.search(r"[A-Za-z0-9]", re.sub(r"\\.|\[[^\]]*\]", "", g)) for g in groups)
        if not informative:
            return []  # cible entièrement dynamique, non rapprochable sans données
        rx = self._template_regex(template, regex)
        return [d for d in sorted(declared) if rx.match(d)]  # sourcetypes connus compatibles avec le modèle

    def _expand_dynamic_finals(self):
        """Cibles dynamiques (FORMAT sourcetype::$1…) rapprochées des sourcetypes déclarés.

        Pour chaque chaîne, ajoute aux sourcetypes finaux les sourcetypes connus compatibles avec un
        modèle dynamique (champ « pattern » = modèle d'origine). Les cibles « $expr: » (INGEST_EVAL
        non littéral) ne sont pas rapprochables et sont ignorées."""
        declared = self._declared()
        for st, ch in list(self._index_chains.items()) + list(self._meta_chains.items()):
            extra = []  # finaux ajoutés pour cette chaîne
            for f in ch["finals"]:
                tpl = f["sourcetype"]
                if "$" not in tpl or tpl.startswith("$expr:"):
                    continue  # cible littérale (déjà connue) ou expression non analysable
                for d in self._dynamic_values(f.get("via"), tpl, st, declared):
                    # Pas de doublon, et pas de « redirection » vers l'entrée elle-même.
                    if d != st and d not in [x["sourcetype"] for x in ch["finals"] + extra]:
                        extra.append({"sourcetype": d, "condition": f.get("condition"), "via": f.get("via"),
                                      "pattern": tpl, "label": f.get("condition")})
            ch["finals"].extend(extra)

    def _build_producers(self):
        """Index inverse : pour chaque sourcetype, tous les transforms qui produisent ce nom, et leurs appelants.

        Remplit :
        - self.producers : {sourcetype produit: [info transform (+ « pattern » si cible dynamique)]} ;
        - self.orphan_producers : transforms qui réécrivent/clonent un sourcetype mais qu'aucun
          props.conf n'appelle (donc sans effet)."""
        cfg = self.cfg
        callers = {}  # nom de transform -> [{stanza props appelante, clé, provenance}]
        for pst in cfg.all_stanzas("props"):
            r = cfg.resolve("props", pst, "global")
            for k, res in r.items():
                if k.startswith(("TRANSFORMS-", "RULESET-")):
                    # Liste de transforms séparés par virgules et/ou espaces.
                    for n in [x for x in re.split(r"[\s,]+", res.value) if x]:
                        callers.setdefault(n, []).append({"stanza": pst, "key": k, "where": where(res)})
        declared = self._declared()
        self.producers = {}
        self.orphan_producers = []
        for tname in sorted(cfg.all_stanzas("transforms")):
            a = self._transform_action(tname)  # nature du transform (réécriture, index, clone…)
            if a.get("missing"):
                continue
            # Sourcetypes produits : réécriture (DEST_KEY = MetaData:Sourcetype / INGEST_EVAL) ou clonage.
            outs = [v for kind, v in a["targets"] if kind in ("sourcetype", "clone")]
            if not outs:
                continue  # transform sans effet sur le sourcetype : hors de cet index
            apps = sorted(set(w["app"] for w in a["provenance"].values()))  # apps qui définissent ses attributs
            matched = []  # couples (sourcetype produit, modèle dynamique ou None)
            for v in outs:
                if v.startswith("$expr:"):
                    continue  # expression INGEST_EVAL non littérale : valeur inconnue
                if "$" in v:
                    # Cible dynamique : rapprochement pour chaque appelant (ou sans appelant connu).
                    vals = set()
                    for c in callers.get(tname, []) or [{"stanza": ""}]:
                        vals.update(self._dynamic_values(tname, v, c["stanza"], declared))
                    matched += [(d, v) for d in sorted(vals)]
                else:
                    matched.append((v, None))
            info = {"transform": tname, "apps": apps, "regex": a.get("regex"), "format": a.get("format"),
                    "kind": a.get("kind"), "outputs": outs, "callers": callers.get(tname, []),
                    "where": a["where"], "conditional": a.get("conditional")}
            if not info["callers"]:
                self.orphan_producers.append(info)  # défini mais jamais appelé
            for d, tpl in matched:
                self.producers.setdefault(d, []).append(dict(info, pattern=tpl))

    def overlay_report(self, app):
        """Pour chaque directive props.conf d'un TA : appliquée, ou écrasée (par qui, dans quel contexte).

        Le contexte de précédence dépend de la phase de la directive : « global » pour l'indexation
        (et l'UI/autres), « app/user » pour la recherche. Pour une stanza de sourcetype en contexte global,
        les TA absents du tier qui parse le flux (HF seulement pour les flux HEC) sont exclus.
        Retour : liste de lignes (une par directive) pour le rapport de surcharge."""
        rows = []
        if app not in self.cfg.apps:
            return rows  # app inconnue : rapport vide
        a = self.cfg.apps[app]
        for layer in (a.local, a.default):  # local d'abord (prioritaire sur default dans la même app)
            cf = layer.conf("props")
            if not cf:
                continue
            for st, kv in sorted(cf.stanzas.items()):
                for k, e in sorted(kv.items()):
                    ph = K.phase_of(k)  # index / search / ui / other
                    ctx = "global" if ph in ("index", "ui", "other") else "search"
                    excl = self.tier_exclude(st) if ctx == "global" and st in self.st_stanzas else frozenset()
                    res = self.cfg.resolve("props", st, ctx, excl).get(k)  # valeur effective de la clé
                    others = [x for x in self.st_apps.get(st, []) if x != app]  # autres TA sur la même stanza
                    if res is None:
                        # Clé absente de la fusion : app non exportée (recherche) ou exclue du tier (indexation).
                        status = _("non appliqué sur les indexeurs (TA HF seulement)") if excl else _("non appliqué")
                    elif res.entry is e:
                        # Notre valeur gagne ; on signale les autres apps dont elle écrase la valeur.
                        status = _("appliqué") + (_(" (surcharge %s)") % ", ".join(
                            sorted(set(o.layer.app for o in res.overridden if o.layer.app != app))) if any(
                            o.layer.app != app for o in res.overridden) else "")
                    elif res.entry.layer.app == app:
                        # Gagnée par une autre couche du même TA (ex. local masque default).
                        status = _("masqué par %s du même TA") % res.entry.layer.label
                    else:
                        status = _("ÉCRASÉ par %s") % res.entry.layer.label
                    rows.append({"TA": app, "dossier": layer.kind, "stanza": st, "directive": k, "phase": ph,
                                 "contexte": _("indexation (global)") if ctx == "global" else _("recherche (app/user)"),
                                 "statut": status, "valeur": e.value[:300], "ligne": e.line,
                                 "technologie": self.techs.get(self.st_tech.get(st), {}).get("name", ""),
                                 "autres_TA": others})
        return rows

    def apps_overview(self):
        """Vue d'ensemble des apps analysées : libellé, version, racine, rôle, technologies,
        exclusion, déploiement HF seulement et nombre de sourcetypes définis."""
        out = []
        for n in self.cfg.app_names:  # ordre ASCII des noms d'apps
            app = self.cfg.apps[n]
            techs = sorted(set(self.techs[k]["name"] for k in self.techs if n in self.techs[k]["apps"]))
            out.append({"name": n, "label": app.label, "version": app.version, "root": app.root_label,
                        "role": self.app_role.get(n, ""), "techs": techs, "excluded": self.is_excluded(n),
                        "hf_only": n in self.hf_only, "metric": n in self.metric_apps,
                        "metric_sts": sorted(st for st in self.metric_reasons if n in (self.st_apps.get(st) or [])),
                        "n_sourcetypes": len([st for st, apps in self.st_apps.items() if n in apps])})
        return out

    def is_direct(self, s):
        """Le sourcetype arrive-t-il directement (sans réécriture) ? -> (bool, statut).

        Ordre des preuves : présence dans la lookup des relais (certain), attribution par une stanza
        source::, absence de toute redirection vers lui, puis heuristique sur sa configuration propre."""
        if s in self.relay:
            return True, _("confirmé : présent dans la lookup des relais")
        if s in self._assigned_by_source:
            return True, _("attribué par %s") % ", ".join(self._assigned_by_source[s])
        if self.relay_path:
            # Avec la lookup : les seules entrées hors syslog sont les sourcetypes des TA « HF ».
            hf_apps = self._hf_apps_of(s)
            explicit = any(r["sourcetype"] == s for r in self.hf_inputs)  # input qui déclare ce sourcetype
            if hf_apps and (s not in self.targets or explicit):
                if self.hf_inputs and not self._inputs_for(s)[0] and s not in self.targets:
                    # Règle : un sourcetype collecté sur HF sans aucun input actif n'est pas utilisé.
                    return False, self._unused_reason(s)
                return True, _("entrée : collecte sur HF (TA HF : %s)") % ", ".join(hf_apps[:3])
            if s in self.targets:
                return False, _("absent de la lookup des relais : arrive uniquement par réécriture")
            return False, _("absent de la lookup des relais et TA non déclaré HF : arrive forcément par réécriture, "
                            "mais aucune redirection vers lui n'a été trouvée dans les TA analysés")
        if s not in self.targets:
            if self.hf_inputs and self.collection_mode(s)[0] == "api" and not self._inputs_for(s)[0]:
                # Collecte sur HF déduite, inputs connus, mais aucun input actif pour ce sourcetype.
                return False, self._unused_reason(s)
            return True, _("entrée")  # personne ne redirige vers lui : il ne peut arriver que directement
        ch = self._index_chains.get(s)
        # Sans lookup : une configuration d'indexation propre suggère qu'il est aussi reçu directement
        # (elle serait inutile sinon, puisqu'elle n'est pas rejouée après réécriture).
        if ch and (ch["parsing"] or ch["sedcmd"] or ch["transforms"] or ch["rulesets"]):
            return True, _("possible : configuration d'indexation propre (à confirmer par la lookup des relais)")
        return False, _("arrive uniquement par réécriture")

    def _input_checks(self):
        """Alerte INDEX_HERITE_AUTRE_APP : input actif sans index propre, qui hérite de l'index du [default]
        d'une AUTRE app (inputs.conf [default] est fusionné entre toutes les apps). Splunk écrit bien dans cet
        index, mais c'est rarement voulu : le [default] d'une app s'applique à tous les inputs du serveur."""
        by_app = {}
        for r in self.conf_inputs:
            if self._is_disabled(r) or r.get("index_from") != "default" or r.get("index_app") == r["app"]:
                continue
            by_app.setdefault((r["index_app"], r["index"]), []).append(r)
        for (src_app, idx), rows in sorted(by_app.items()):
            apps = sorted(set(r["app"] for r in rows))
            techs = set(self.st_tech.get(st) for st, sa in self.st_apps.items() if set(sa) & set(apps))
            self.alert("attention", "INDEX_HERITE_AUTRE_APP",
                       _("Input(s) sans index propre : %s. Ils héritent de index=%s du [default] de inputs.conf de "
                         "l'app %s (fusionné pour tous les inputs du serveur). À corriger : déclarer index= dans "
                         "l'input, ou retirer ce [default].") % (", ".join("%s (%s)" % (r["stanza"], r["app"])
                                                                   for r in rows), idx, src_app),
                       techs - {None}, rows[0].get("where"))

    def _unused_reason(self, s):
        """Libellé « non utilisé » d'un sourcetype collecté sur HF sans input actif (avec les inputs désactivés)."""
        off, _unused = self._inputs_for(s, active_only=False)
        # Texte marqué « unused » : is_used / technology testent l'étiquette, pas le texte traduit.
        if off:
            return _Tagged(_("non utilisé : seuls des inputs désactivés (%s)") % ", ".join(r["stanza"] for r in off),
                           "unused")
        return _Tagged(_("non utilisé : aucun input actif ne le collecte"), "unused")

    def is_used(self, s, _seen=None):
        """Le sourcetype reçoit-il des événements ? True (entrée directe ou réécriture depuis un flux utilisé),
        False (non utilisé : collecte HF sans input actif, ou atteint seulement depuis des flux non utilisés),
        None (inconnu : aucune source trouvée, cas signalé par ailleurs)."""
        seen = _seen or set()
        if s in seen:
            return None  # boucle de réécritures : pas de conclusion
        seen.add(s)
        direct, why = self.is_direct(s)
        if direct:
            return True
        producers = sorted(set(self.targets.get(s, [])))
        if producers:
            # Utilisé si au moins un flux qui le produit est utilisé (attention aux redirections faites ailleurs).
            res = [self.is_used(e, seen) for e in producers]
            if any(x is True for x in res):
                return True
            return False if all(x is False for x in res) else None
        return False if _tag(why) == "unused" else None  # étiquette indépendante de la langue

    def arrival_paths(self, s):
        """Tous les chemins d'arrivée d'un sourcetype final.

        Retour : lignes {entry, type (direct / réécriture / transform non appelé), status, via, condition,
        indexes}, une par façon dont des événements peuvent porter ce sourcetype."""
        rows = []
        direct, status = self.is_direct(s)
        if direct:
            ch = self._index_chains.get(s) or {}
            rows.append({"entry": s, "type": _("direct"), "status": status, "via": "", "condition": "",
                         "indexes": [d["index"] for d in ch.get("default_indexes", [])]})
        for e in sorted(set(self.targets.get(s, []))):  # chaque entrée qui redirige vers s
            ch = self._chain(e)
            for f in ch["finals"]:
                if f["sourcetype"] != s:
                    continue
                # Index possibles : index par défaut de l'entrée + réécritures d'index de sa chaîne.
                idx = [_("%s (défaut)") % d["index"] for d in ch.get("default_indexes", [])] + \
                      [_("%s (si REGEX %s)") % (it["index"], it["condition"]) if it["condition"] else it["index"]
                       for it in ch["indexes"]]
                rows.append({"entry": e, "type": _("réécriture"), "status": _("appelée par %s") % e,
                             "via": f.get("via") or "",
                             "condition": (_("si REGEX %s") % f["condition"] if f.get("condition") else _("toujours"))
                             + (_(" — capture « %s »") % f["capture"] if f.get("capture") else "")
                             + (_(" — motif %s") % f["pattern"] if f.get("pattern") else ""),
                             "indexes": idx})
        if not direct and not self.targets.get(s):
            # Réécriture obligatoire (règle de la lookup) mais aucun producteur trouvé : on l'affiche quand même.
            rows.append({"entry": "?", "type": _("réécriture (source inconnue)"), "status": status, "via": "",
                         "condition": "", "indexes": []})
        # Transforms qui produiraient s mais qu'aucun props.conf n'appelle : signalés pour information.
        for pinfo in self.producers.get(s, []):
            if not pinfo["callers"]:
                rows.append({"entry": "—", "type": _("transform non appelé"),
                             "status": _("défini dans %s, appelé par aucun props.conf") % ", ".join(pinfo["apps"]),
                             "via": pinfo["transform"],
                             "condition": _("si REGEX %s") % pinfo["regex"] if pinfo["regex"] else "", "indexes": []})
        return rows

    def _modular_input_apps(self):
        """Apps qui fournissent des inputs modulaires (collecte API) : {app: [types d'input]}.

        Sources : README/inputs.conf.spec (déclaration des schémes « [type://…] ») et stanzas
        inputs.conf de default/local, hors types natifs monitor / batch / script."""
        out = {}
        for a in self.cfg.apps.values():
            spec = a.file("README", "inputs.conf.spec")
            kinds = []  # types d'inputs modulaires de l'app, sans doublon, dans l'ordre de découverte
            if os.path.isfile(spec):
                with open(spec, "rb") as fh:
                    for line in fh.read().decode("utf-8", "replace").splitlines():
                        m = re.match(r"^\[([\w\-]+)://", line.strip())  # en-tête « [scheme://… »
                        if m and m.group(1) not in kinds:
                            kinds.append(m.group(1))
            for layer in (a.default, a.local):
                cf = layer.conf("inputs")
                if cf:
                    for st in cf.stanzas:
                        m = re.match(r"^([\w\-]+)://", st)
                        # monitor:// batch:// script:// sont des inputs natifs (fichiers, scripts), pas des API.
                        if m and m.group(1) not in kinds and m.group(1) not in ("monitor", "batch", "script"):
                            kinds.append(m.group(1))
            if kinds:
                out[a.name] = kinds
        return out

    # ------------------------------------------------------------------ apps / technologies
    def _classify_apps(self):
        """Rôle de chaque TA : principal, ou surcharge d'un autre TA (stanzas partagées où il
        apporte moins d'attributs que l'autre TA).

        Remplit self.st_apps ({sourcetype: [apps]}), self.app_role ({app: libellé de rôle}) et
        self.app_overrides ({app: {app surchargée: [sourcetypes]}})."""
        cfg = self.cfg
        st_apps = {}
        for st, layers in self.st_stanzas.items():
            # etc/system (sourcetypes natifs Splunk) participe à la précédence mais n'est pas un TA
            st_apps[st] = sorted(set(l.app for l in layers if l.app in cfg.apps))
        self.st_apps = st_apps
        self.app_role = {}
        self.app_kind = {}  # {app: « principal » / « overlay » / « none »} : rôle non traduit, pour la logique
        self.app_overrides = {}

        def nkeys(app, st):
            """Nombre d'attributs que `app` déclare dans la stanza props [st] (default + local)."""
            n = 0
            for layer in (cfg.apps[app].default, cfg.apps[app].local):
                cf = layer.conf("props")
                if cf and st in cf.stanzas:
                    n += len(cf.stanzas[st])
            return n

        # Stanzas à ignorer pour le rôle : celles où l'app ne fait que détourner des événements vers ses propres
        # sourcetypes (TA détourneur, voir _diverts) ; elle n'y surcharge pas le TA qui définit la stanza.
        ignore = getattr(self, "_ignore_overlay", {})
        for name in cfg.apps:
            mine = [st for st, apps in st_apps.items() if name in apps]  # sourcetypes touchés par l'app
            mine = [st for st in mine if st not in ignore.get(name, ())] or mine
            lighter = {}  # app « plus lourde » -> sourcetypes où `name` n'est qu'une surcharge
            for st in mine:
                others = [o for o in st_apps[st] if o != name]
                if not others:
                    continue  # stanza propre à l'app : pas de comparaison
                best = max(others, key=lambda o: nkeys(o, st))  # autre app la plus fournie sur cette stanza
                # `name` est la surcharge si elle déclare moins d'attributs (égalité : départage par nom).
                if nkeys(best, st) > nkeys(name, st) or (nkeys(best, st) == nkeys(name, st) and best < name):
                    lighter.setdefault(best, []).append(st)
            self.app_overrides[name] = dict((k, sorted(v)) for k, v in lighter.items())
            n_light = sum(len(v) for v in lighter.values())
            if not mine:
                kind = "none"
            elif n_light and n_light * 2 >= len(mine):
                kind = "overlay"  # surcharge sur au moins la moitié de ses sourcetypes
            else:
                kind = "principal"
            self.app_kind[name] = kind
            # Libellé affiché (traduit) ; les tests de logique utilisent app_kind.
            self.app_role[name] = {"none": _("Sans sourcetype"), "overlay": _("TA de surcharge"),
                                   "principal": _("TA principal")}[kind]
        # deuxième passe : « surcouche de X » seulement si X est lui-même un TA principal
        for name in cfg.apps:
            tgt = [(o, v) for o, v in sorted(self.app_overrides.get(name, {}).items())
                   if self.app_kind.get(o) == "principal"]
            if tgt:
                self.app_role[name] += _(" ; surcouche de %s") % ", ".join("%s (%d)" % (o, len(v)) for o, v in tgt)

    def is_principal(self, app):
        """Vrai si l'app a le rôle « TA principal » (éventuellement complété d'une mention de surcouche)."""
        return self.app_kind.get(app) == "principal"  # rôle non traduit (indépendant de la langue)

    def is_excluded(self, app):
        """Vrai si l'app est exclue du regroupement par technologie (regex ou liste explicite)."""
        return bool(self.exclude_re and self.exclude_re.search(app)) or app in self.exclude_set

    def _app_weight(self, name):
        """Poids d'une app : nombre total d'attributs props.conf (default + local), toutes stanzas."""
        n = 0
        for layer in (self.cfg.apps[name].default, self.cfg.apps[name].local):
            cf = layer.conf("props")
            if cf:
                n += sum(len(v) for v in cf.stanzas.values())
        return n

    @staticmethod
    def _split_techs(value):
        """Découpe une déclaration de technologie(s) : « Apache, Isilon » -> [(clé, nom), …] (sans doublon).
        Une app peut ainsi déclarer plusieurs technologies : chacun de ses sourcetypes est rangé dans celle de
        son préfixe, sinon dans celle dont le nom est un mot du sourcetype (voir _named_techs), sinon dans la
        première ; les technologies de même nom sont fusionnées."""
        out = []
        for t in re.split(r"[,|]", value or ""):
            t = t.strip()
            k = re.sub(r"\W+", "_", t.lower()).strip("_")
            if k and k not in [x[0] for x in out]:
                out.append((k, t))
        return out

    @staticmethod
    def _st_prefix(st):
        """Préfixe d'un nom de sourcetype : premier mot avant « : », « _ », « - » ou « . » (en minuscules)."""
        return (re.split(r"[:_\-.]", st.lower()) or [""])[0]

    # Mots ignorés pour tirer un nom court de technologie du nom de dossier d'un TA (Splunk_TA_aws -> aws).
    TA_NAME_NOISE = {"splunk", "ta", "sa", "zzz", "000", "private", "addon", "add", "on", "app", "custom", "for"}

    @classmethod
    def _ta_short_name(cls, name):
        """Nom court tiré du nom de dossier d'un TA : dernier mot significatif (Splunk_TA_aws -> aws,
        TA-EDF-OCD-Apache -> apache, zzz_ta_custom_cloud -> cloud)."""
        words = [w for w in re.split(r"[-_. ]+", name.lower()) if w and w not in cls.TA_NAME_NOISE and not w.isdigit()]
        return words[-1] if words else name.lower()

    def _app_techs(self, name):
        """Technologie(s) d'une app -> [(clé, nom court), …] ; remplit self.app_declared[name].

        Règle (validée avec le SOC) :
        1. technologie(s) déclarée(s) : [codex] technology = … (codex.conf), sinon configuration de l'app CODEX ;
           plusieurs noms séparés par des virgules = TA associé à plusieurs technologies (ex. TA de surcharges
           cloud : « aws, gcp, azure, o365 ») ;
        2. sinon, si le TA définit plusieurs sourcetypes qui commencent tous par le même préfixe, ce préfixe
           (isilon:log, isilon:httpd… -> isilon) ;
        3. sinon, le nom court du TA (dernier mot significatif du nom de dossier : Splunk_TA_windows -> windows).
        Le nom affiché est toujours ce nom court (ou le nom déclaré tel que saisi)."""
        app = self.cfg.apps[name]
        td = app.codex_conf().get("codex", {})
        for decl in (td.get("technology"), self.overrides.get(name)):
            techs = self._split_techs(decl)
            if techs:
                self.app_declared[name] = True
                return techs
        self.app_declared[name] = False
        sts = sorted(st for st in self.st_stanzas if name in (self.st_apps.get(st) or []))
        prefixes = set(self._st_prefix(st) for st in sts)
        if len(sts) >= 2 and len(prefixes) == 1:  # plusieurs sourcetypes, tous avec le même préfixe
            p = prefixes.pop()
            if len(p) >= 3:
                return [(re.sub(r"\W+", "_", p), p)]
        short = self._ta_short_name(name)
        return [(re.sub(r"\W+", "_", short).strip("_") or name.lower(), short)]

    @staticmethod
    def _named_techs(st, techs):
        """Parmi les technologies d'UN TA, celles (clés) dont un mot du nom (3 lettres ou plus) ou la clé est un MOT
        du nom du sourcetype. N'est utilisé que pour départager les technologies déclarées d'un même TA.

        Les mots du sourcetype sont séparés par « : », « _ », « - », « . » ou un espace : « scx:apache:error »
        contient le mot « apache », mais « scx:checksum:nis » ne contient pas le mot « check »."""
        tokens = set(t for t in re.split(r"[:_\-.\s]+", st.lower()) if t)
        out = []
        for k, n in techs:
            words = set(w for w in re.split(r"\W+", (n or k).lower()) if len(w) >= 3) | {k}
            if tokens & words:
                out.append(k)
        return out

    def _techs_label(self, app):
        """Noms lisibles des technologies d'une app (« — » si aucune) : nom déclaré, sinon nom final de la
        technologie (self.techs), sinon la clé."""
        names = []
        for k, n in self.app_techs.get(app, []):
            names.append(n or (getattr(self, "techs", {}).get(k) or {}).get("name") or k)
        return ", ".join(names) or "—"

    def _app_tech(self, name):
        """Technologie d'une app -> (clé interne, nom affiché).

        Première des technologies renvoyées par _app_techs (technologie principale). La clé est le nom
        en minuscules avec les non-alphanumériques remplacés par « _ »."""
        techs = self._app_techs(name)
        return techs[0] if techs else (None, None)  # première technologie déclarée (technologie principale)

    def _assign_technologies(self):
        """Rattache chaque sourcetype à une technologie et construit self.techs.

        self.st_tech : {sourcetype: clé de technologie} ; self.app_tech : {app: (clé, nom)} ;
        self.techs : {clé: {key, name, description, sourcetypes, apps, reference_app}}."""
        cfg = self.cfg
        self.st_tech = {}
        self.app_declared = {}  # app -> technologie déclarée explicitement (codex.conf / configuration) ?
        # Toutes les technologies par app (plusieurs possibles si déclarées : « aws, gcp, azure »).
        self.app_techs = dict((n, self._app_techs(n)) for n in cfg.apps)
        app_tech = dict((n, (self.app_techs[n][0] if self.app_techs[n] else (None, None))) for n in cfg.apps)
        self.app_tech = app_tech
        for st, apps in self.st_apps.items():
            if not apps:
                continue  # sourcetype défini uniquement dans etc/system
            # Propriétaires : TA principaux qui ne sont pas eux-mêmes une surcharge sur ce sourcetype
            # (sum(…, []) aplatit les listes de sourcetypes surchargés) ; à défaut, toutes les apps.
            principals = [a for a in apps if self.is_principal(a) and st not in sum(self.app_overrides.get(a, {}).values(), [])]
            owners = principals or apps
            key = None
            # Technologie du premier propriétaire (TA principal qui ne fait pas que surcharger ce sourcetype) :
            # une surcharge ne déplace jamais un sourcetype. Si ce TA est associé à plusieurs technologies, le
            # sourcetype va dans celle qui porte le nom de son préfixe (aws:edison -> aws), sinon la première.
            for a in owners:
                techs = self.app_techs.get(a) or []
                if not techs:
                    continue
                pref = re.sub(r"\W+", "_", self._st_prefix(st))
                same = [k for k, n in techs if k == pref or (n or "").lower() == self._st_prefix(st)]
                if not same and len(techs) > 1:
                    # Préfixe absent : on cherche, parmi les seules technologies de CE TA, celle dont le nom
                    # est un mot du sourcetype (google:gcp:x -> gcp, ms:defender:x -> defender).
                    same = self._named_techs(st, techs)
                key = same[0] if same else techs[0][0]
                break
            if key is None:
                # Repli : préfixe du sourcetype.
                key = re.sub(r"\W+", "_", self._st_prefix(st)) or st.lower()
            self.st_tech[st] = key
        # les cibles de réécriture héritent de la technologie de leur entrée si non définies ailleurs
        # (boucle jusqu'à stabilité pour propager le long des chaînes de redirection)
        changed = True
        while changed:
            changed = False
            for tgt, entries in self.targets.items():
                if tgt not in self.st_tech:
                    # Sourcetype sans configuration propre, produit par une réécriture : sa technologie est son
                    # préfixe (scx:apache:error -> scx ; apache_json -> apache, fusionné si cette technologie existe).
                    pref = re.sub(r"\W+", "_", self._st_prefix(tgt))
                    self.st_tech[tgt] = pref if len(pref) >= 2 else self.st_tech.get(entries[0])
                    changed = True
        # noms et descriptions
        self.techs = {}
        for st in self.metric_sts:
            self.st_tech.pop(st, None)  # sourcetype de métriques d'un TA métrique : documenté à part
        if self.exclude_re or self.exclude_set:
            # Sourcetypes dont toutes les apps sont exclues : retirés du regroupement.
            for st in list(self.st_tech):
                apps = self.st_apps.get(st)
                if apps and all(self.is_excluded(a) for a in apps):
                    del self.st_tech[st]
        for st, key in self.st_tech.items():
            if key is None:
                continue  # cible héritée d'une entrée sans technologie
            t = self.techs.setdefault(key, {"key": key, "sourcetypes": set(), "apps": set()})
            t["sourcetypes"].add(st)
            for a in self.st_apps.get(st, []):
                if not self.is_excluded(a):
                    t["apps"].add(a)
        for key, t in self.techs.items():
            apps = sorted(t["apps"])
            principals = [a for a in apps if self.is_principal(a) and key in [k for k, _n in self.app_techs[a]]]
            ref = None
            if principals:
                # App de référence : de préférence pas une app de surcharge maison (préfixes zzz/000,
                # utilisés pour jouer sur l'ordre ASCII), puis la plus fournie en attributs props.conf.
                ref = max(principals, key=lambda a: (not a.lower().startswith(("zzz", "000")), self._app_weight(a)))
            t["reference_app"] = ref
            name = None
            desc = ""
            # Nom : 1) [codex] technology d'une app de la technologie (dernière trouvée l'emporte)
            for a in apps:
                td = cfg.apps[a].codex_conf().get("codex", {})
                for k, n in self._split_techs(td.get("technology")):
                    if k == key:
                        name = n
                        desc = td.get("description", desc)
            # 2) override passé à l'Analyzer (une des technologies déclarées pour l'app)
            if not name:
                for a in apps:
                    for k, n in self._split_techs(self.overrides.get(a)):
                        if k == key:
                            name = n
                            break
                    if name:
                        break
            # 3) nom court : celui de la technologie d'une app (préfixe ou nom court du TA), sinon la clé.
            if not name:
                for a in apps:
                    for k, n in self.app_techs.get(a, []):
                        if k == key and n:
                            name = n
                            break
                    if name:
                        break
            if not name:
                name = key
            if ref:
                desc = desc or cfg.apps[ref].description
            t["name"] = name
            t["description"] = desc
            t["apps"] = apps  # ensemble -> liste triée pour la restitution
        # TA « détourneurs » : TA d'une autre technologie qui ne font, sur les sourcetypes de celle-ci, que
        # réécrire le sourcetype vers leur propre technologie (ex. Splunk_TA_cisco-asa : [syslog]
        # TRANSFORMS-force_sourcetype_for_cisco_asa). Ils sortent de la liste des TA de la technologie et sont
        # présentés à part (t["diverters"] : {app: {sourcetype source: [cibles]}}).
        for key, t in self.techs.items():
            t["diverters"] = {}
            for a in t["apps"]:
                d = self._diverts(a, key, t)
                if d:
                    t["diverters"][a] = d
            t["apps"] = [a for a in t["apps"] if a not in t["diverters"]]
            for a, d in t["diverters"].items():
                self._ignore_overlay = getattr(self, "_ignore_overlay", {})
                self._ignore_overlay.setdefault(a, set()).update(d)
            for a, d in sorted(t["diverters"].items()):
                self.alert("info", "TA_AUTRE_TECHNOLOGIE",
                           _("Le TA %s (technologies du TA : %s) peut détourner des événements de la technologie %s "
                             "vers d'autres sourcetypes : %s. Toute modification de ses transforms peut changer ce "
                             "que reçoit cette technologie.")
                           % (a, self._techs_label(a), t["name"],
                              "; ".join("%s → %s" % (src, ", ".join(tg)) for src, tg in sorted(d.items()))), [key], a)
        if getattr(self, "_ignore_overlay", None):
            # Rôles recalculés sans les stanzas détournées (ex. Splunk_TA_cisco-asa n'est pas une « surcouche »
            # de Splunk_TA_nix parce qu'il ajoute un TRANSFORMS dans [syslog]).
            self._classify_apps()
        # Alerte : TA d'une autre technologie qui configure des sourcetypes de celle-ci (ex. un TA « Isilon »
        # qui porte aussi des sourcetypes Apache). Une modification de ce TA impacte cette technologie.
        for key, t in self.techs.items():
            for a in t["apps"]:
                # Seul un TA dédié à cette seule technologie n'est pas signalé ; un TA qui en déclare d'autres
                # (« Isilon, Apache ») ou aucune est un TA partagé/externe : ses modifications impactent aussi celle-ci.
                if [k for k, _n in self.app_techs.get(a, [])] == [key]:
                    continue
                sts = sorted(s for s in t["sourcetypes"] if a in self.st_apps.get(s, []))
                self.alert("info", "TA_AUTRE_TECHNOLOGIE",
                           _("Le TA %s (technologies du TA : %s) configure aussi des sourcetypes de la technologie "
                             "%s : %s. Toute modification de ce TA peut changer le comportement de cette technologie.")
                           % (a, self._techs_label(a), t["name"], ", ".join(sts)), [key], a)

    def _diverts(self, app, key, t):
        """Si `app` est un TA « détourneur » pour la technologie `key`, renvoie {sourcetype source: [cibles]},
        sinon None.

        Détourneur : TA qui n'est pas associé à cette technologie et dont les stanzas props.conf sur les
        sourcetypes de la technologie ne contiennent que des TRANSFORMS-* réécrivant le sourcetype vers des
        sourcetypes d'une autre technologie (cas des TA Cisco officiels qui reconnaissent leurs logs dans
        [syslog]). Un TA qui ajoute autre chose (extractions, index, parsing…) reste un TA de la technologie."""
        if key in [k for k, _n in self.app_techs.get(app, [])]:
            return None
        out = {}
        for st in sorted(t["sourcetypes"]):
            if app not in (self.st_apps.get(st) or []):
                continue
            keys = set()
            for layer in (self.cfg.apps[app].default, self.cfg.apps[app].local):
                cf = layer.conf("props")
                if cf and st in cf.stanzas:
                    keys |= set(cf.stanzas[st])
            if not keys or not all(k.upper().startswith("TRANSFORMS-") for k in keys):
                return None
            ch = self._index_chains.get(st) or {}
            mine = [tt for tt in ch.get("transforms", []) if tt["where"]["app"] == app]
            targets = []
            for tt in mine:
                for a in tt["actions"]:
                    tg = [v for kind, v in (a.get("targets") or []) if kind == "sourcetype"]
                    if a.get("kind") != "sourcetype" or not tg:
                        return None  # autre action (index, champ, suppression…) : pas un simple détournement
                    for v in tg:
                        if "$" in v or self.st_tech.get(v) == key:
                            return None  # cible dynamique ou dans la technologie : pas un détournement
                        if v not in targets:
                            targets.append(v)
            if not targets:
                return None
            out[st] = sorted(targets)
        return out or None

    # ------------------------------------------------------------------ indexation
    def _hf_apps_of(self, st):
        """TA « HF seulement » qui définissent ce sourcetype (TA principaux en priorité, sinon toutes ses apps)."""
        apps = self.st_apps.get(st) or []
        principal = [a for a in apps if self.is_principal(a)] or apps
        return [a for a in principal if a in self.hf_only]

    def collection_mode(self, st):
        """Mode de collecte d'un sourcetype -> (« hec », « api » ou « redirect », libellé).

        « redirect » : avec la lookup des relais, sourcetype absent de la lookup et TA non « HF » : il n'arrive
        que par réécriture d'un autre sourcetype (ses directives d'indexation propres ne sont pas rejouées).
        « hec » : syslog reçu par les relais puis envoyé en HEC /event aux indexeurs, qui le parsent.
        « api » : input modulaire / API cloud exécuté sur un heavy forwarder, qui parse le flux.
        Le mode détermine le tier dont la configuration s'applique à l'indexation."""
        if st in self.relay:
            return "hec", _("Syslog → relais → HEC /event (indexeurs)")
        # TA déclaré « HF seulement » : seuls les HF l'ont ; ses sourcetypes sont collectés et parsés sur les HF.
        hf_apps = self._hf_apps_of(st)
        if hf_apps:
            return "api", _("Collecte sur HF (TA déployé uniquement sur les HF : %s)") % ", ".join(hf_apps[:3])
        if self.relay_path:
            # Règle d'architecture : tous les TA sont sur les HF et les indexeurs, seuls les TA « HF » sont limités
            # aux HF. Un sourcetype absent de la lookup syslog dont le TA n'est pas « HF » n'est donc reçu ni par
            # syslog ni par une collecte HF : il ne peut exister que par réécriture d'un autre sourcetype.
            return "redirect", _("Réécriture : absent de la lookup syslog, TA non déclaré HF")
        # --- Sans lookup des relais : déductions de repli ---
        # Un input (inputs.conf d'un TA ou export HF) qui fixe explicitement ce sourcetype : collecte sur HF.
        declared = sorted(set(r["type"] for r in self.hf_inputs if r["sourcetype"] == st))
        if declared:
            return "api", _("API — input sur HF (%s)") % ", ".join(declared[:4])
        apps = self.st_apps.get(st) or []
        for a in apps:
            if a in self._apps_with_inputs and self.is_principal(a):
                return "api", _("API — input modulaire sur HF (%s)") % ", ".join(self._apps_with_inputs[a][:4])
        k, _name = K.tech_from_text(st)  # _name : ne pas masquer la fonction _()
        if k in CLOUD_TECHS:
            return "api", _("API cloud sur HF (déduit : sourcetype %s)") % dict(
                (kk, n) for kk, _rx, n in K.TECH_KEYWORDS).get(k, k)
        return "hec", _("Syslog → relais → HEC /event (indexeurs)")  # hypothèse par défaut

    def default_indexes(self, st):
        """Index par défaut d'un sourcetype d'entrée : lookup des relais (syslog) ou inputs des HF (API).

        Retour : [{index, count, hosts, origin}], trié par nombre décroissant d'hôtes / d'inputs."""
        out = []
        if st in self.relay:
            for idx, hosts in sorted(self.relay[st].items(), key=lambda kv: -len(kv[1])):
                out.append({"index": idx, "count": len(hosts), "hosts": sorted(set(hosts)),
                            "origin": _("lookup relais %s") % os.path.basename(self.relay_path)})
            return out
        if not self.hf_inputs:
            return out  # aucun input connu (ni inputs.conf dans les TA, ni export HF)
        rows, how = self._inputs_for(st)  # inputs actifs uniquement
        agg = {}  # index -> ["source:stanza", …]
        for r in rows:
            agg.setdefault(r["index"], []).append("%s:%s" % (r["hf"], r["stanza"]))
        for idx, ins in sorted(agg.items(), key=lambda kv: -len(kv[1])):
            here = [r for r in rows if r["index"] == idx]
            # Origine : inputs.conf des TA lus, et/ou export btool / CSV des HF fourni à l'outil.
            srcs = sorted(set(_("inputs.conf des TA") if r["hf"].startswith("inputs.conf") else _("inputs HF")
                              for r in here))
            # Index hérité du [default] d'une AUTRE app : c'est bien l'index où Splunk écrit, mais il faut le savoir.
            inh = sorted(set(r["index_app"] for r in here if r.get("index_from") == "default"
                             and r.get("index_app") and r["index_app"] != r["app"]))
            out.append({"index": idx, "count": len(ins), "hosts": ins,
                        "origin": "%s%s%s" % (" + ".join(srcs), how,
                                              _(" — index hérité de [default] de %s") % ", ".join(inh) if inh else "")})
        return out

    @staticmethod
    def _is_disabled(r):
        """Vrai si l'input est désactivé (disabled = 1/true/yes) : il ne collecte rien."""
        return str(r.get("disabled", "0")).strip().lower() in ("1", "true", "yes", "t")

    def _inputs_for(self, st, active_only=True):
        """Inputs (inputs.conf des TA + export HF) qui alimentent un sourcetype d'entrée, par ordre de fiabilité.

        1. inputs qui déclarent explicitement ce sourcetype ;
        2. inputs sans sourcetype des TA de ce sourcetype, ou d'un type d'input modulaire de ces TA
           (le sourcetype est alors fixé par le code de l'input modulaire) ;
        3. inputs de ces TA qui déclarent un sourcetype sans configuration props.conf propre : le sourcetype
           final est alors fixé par le code ou par une réécriture (ex. input « cybereason » -> « cybereason:malop »).
        Retour : (lignes retenues, précision à afficher sur l'origine)."""
        # Par défaut seuls les inputs actifs comptent : un input désactivé (souvent une stanza modèle livrée
        # par l'éditeur dans default/) ne collecte rien et ne peut pas fixer l'index d'un flux.
        pool = [r for r in self.hf_inputs if not (active_only and self._is_disabled(r))]
        rows = [r for r in pool if r["sourcetype"] == st]
        if rows:
            return rows, ""
        apps = set(self.st_apps.get(st) or [])
        # Types d'inputs modulaires des TA du sourcetype : un input de ce type déclaré dans une autre
        # app (app d'inputs séparée) alimente aussi ce sourcetype.
        kinds = set(k for a in apps for k in self._apps_with_inputs.get(a, []))
        mine = [r for r in pool if r["app"] in apps or r["type"] in kinds]
        rows = [r for r in mine if not r["sourcetype"]]
        if rows:
            # Supposition : l'input ne déclare pas de sourcetype, c'est son code qui le fixe ; il est rattaché
            # à tous les sourcetypes du TA faute de pouvoir lire ce code.
            return rows, _(" (supposé : input du TA sans sourcetype déclaré)")
        rows = [r for r in mine if r["sourcetype"] not in self.st_stanzas]
        if rows:
            return rows, _(" (input du TA, sourcetype déclaré : %s)") % ", ".join(sorted(set(r["sourcetype"] for r in rows)))
        return [], ""

    def _chain_tas(self, e, ch):
        """TA qui portent la chaîne d'indexation de l'entrée e : ceux qui déclarent ses directives (props) et
        ceux qui définissent les transforms appelés. Pour une chaîne amont (TA pivot d'une autre technologie),
        seuls les transforms utiles à la technologie documentée comptent. Retour : liste triée de noms d'app."""
        tas = set()
        relevant = ch.get("relevant_transforms") if ch.get("upstream") else None
        for p in ch.get("parsing", []) + ch.get("sedcmd", []):
            if relevant is None:
                tas.add(p["where"]["app"])
        for tt in ch.get("transforms", []) + ch.get("rulesets", []):
            acts = [a for a in tt["actions"] if relevant is None or a.get("name") in relevant]
            if acts:
                tas.add(tt["where"]["app"])  # TA qui appelle le transform (props.conf)
            for a in acts:
                tas |= set(w["app"] for w in a.get("provenance", {}).values())  # TA qui le définit
        if not tas:
            # Aucune directive : TA qui déclarent la stanza de l'entrée.
            tas = set(self.st_apps.get(e, [])) or set(l.app for l in self.props_stanzas.get(e, []))
        return sorted(a for a in tas if a in self.cfg.apps)

    def _precedence_layers(self, stanza, context, phase, exclude=frozenset()):
        """Couches (app/dossier) qui déclarent des directives de la phase donnée pour une stanza props.conf,
        dans l'ordre de LECTURE du schéma « Où modifier ? » : de la moins prioritaire (à gauche) à la plus
        prioritaire (à droite, celle dont la configuration s'applique en cas de conflit).

        context : « global » (indexation : 000_ gagne) ou « search » (recherche : zzz_ gagne) ;
        phase : « index » ou « search ». Retour : [{app, dir, keys, wins, loses}] où wins = clés que cette
        couche impose à des couches moins prioritaires (surcharge) et loses = clés écrasées par une couche
        plus prioritaire (configuration ignorée). system/default (valeurs Splunk) est omis."""
        entries = [(l, kv) for l, kv in self.cfg.stanza_entries("props", stanza, context, exclude)
                   if not (l.app == "system" and l.kind == "default")]
        # Couches qui portent des directives de la phase, par priorité décroissante.
        lay = [(l, sorted(k for k in kv if K.phase_of(k) == phase)) for l, kv in entries]
        lay = [(l, keys) for l, keys in lay if keys]
        # Regroupement des couches consécutives d'une même app (ex. local puis default) : un seul TA affiché.
        merged = []
        for l, keys in lay:
            if merged and merged[-1]["app"] == l.app:
                merged[-1]["dirs"].append(l.kind)
                merged[-1]["keys"] = sorted(set(merged[-1]["keys"]) | set(keys))
            else:
                merged.append({"app": l.app, "dirs": [l.kind], "keys": keys})
        out = []
        for i, m in enumerate(merged):
            # Surcharges entre TA différents uniquement : clés imposées à un TA moins prioritaire (wins) ou
            # écrasées par un TA plus prioritaire (loses : configuration ignorée).
            higher = set(k for x in merged[:i] if x["app"] != m["app"] for k in x["keys"])
            lower = set(k for x in merged[i + 1:] if x["app"] != m["app"] for k in x["keys"])
            out.append({"app": m["app"], "dir": "/".join(m["dirs"]), "keys": m["keys"],
                        "wins": [k for k in m["keys"] if k in lower and k not in higher],
                        "loses": [k for k in m["keys"] if k in higher]})
        out.reverse()  # lecture de gauche (moins prioritaire) à droite (configuration appliquée)
        return out

    def _where_blocks(self, chains, finals, hide=frozenset()):
        """Données du schéma « Où modifier ? » : pour chaque flux, la ligne Indexation (TA qui portent les
        directives d'indexation du sourcetype d'entrée, par précédence globale, sur le tier qui parse le flux)
        et la ligne Recherche (TA qui portent les directives de recherche de chaque sourcetype final, par
        précédence app/user). Les flux identiques (mêmes TA, mêmes surcharges) sont regroupés en un bloc."""
        def sig(layers):
            return tuple((x["app"], x["dir"], tuple(x["wins"]), tuple(x["loses"])) for x in layers)
        blocks = {}
        order = []
        for ch in chains:
            e = ch["sourcetype"]
            # hide : TA détourneurs, présentés à part (ils ne portent pas la configuration de la technologie).
            idx = self._precedence_layers(e, "global", "index", frozenset(self.tier_exclude(e)) | hide)
            groups = {}  # signature recherche -> {finals, layers}
            gorder = []
            for f in ch["finals"]:
                fs = f["sourcetype"]
                if fs not in finals:
                    continue  # sourcetype final hors de cette technologie (documenté avec la sienne)
                lay = self._precedence_layers(fs, "search", "search")
                # Champs que chaque couche impose à une couche moins prioritaire (surcharge de champ).
                rows, _dyn = self.fields_for(fs)
                for x in lay:
                    # Champs dont la valeur appliquée vient de ce TA alors qu'un autre TA les définit aussi.
                    x["fields"] = sorted(set(r["field"] for r in rows if r["where"].get("app") == x["app"]
                                             and any(o.get("app") != x["app"] for o in r["overridden"])
                                             and not r["field"].startswith("(")))
                k = sig(lay) + tuple(tuple(x["fields"]) for x in lay)
                if k not in groups:
                    groups[k] = {"finals": [], "layers": lay}
                    gorder.append(k)
                if fs not in groups[k]["finals"]:
                    groups[k]["finals"].append(fs)
            search = [groups[k] for k in gorder]
            redirects = sorted(set(f["sourcetype"] for f in ch["finals"] if f["sourcetype"] != e))
            key = (ch["collection"], sig(idx), tuple(redirects),
                   tuple((tuple(g["finals"]) if redirects else (), sig(g["layers"]),
                          tuple(tuple(x["fields"]) for x in g["layers"])) for g in search))
            if key not in blocks:
                blocks[key] = {"entries": [], "collection": ch["collection"], "mode": ch.get("collection_mode"),
                               "tier": ch.get("tier", ""), "index": idx, "redirects": redirects, "search": search,
                               "upstream": bool(ch.get("upstream")), "status": ch.get("direct_status") or ""}
                order.append(key)
            else:
                # Flux identique (même collecte, mêmes TA) : on ajoute l'entrée et ses sourcetypes finaux.
                for g_new, g_old in zip(search, blocks[key]["search"]):
                    for fs in g_new["finals"]:
                        if fs not in g_old["finals"]:
                            g_old["finals"].append(fs)
            blocks[key]["entries"].append(e)
        return [blocks[k] for k in order]

    def missing_index_reason(self, st):
        """Explication lisible quand aucun index par défaut n'est trouvé pour un sourcetype d'entrée (sinon « »).

        Indique ce qui a été cherché : lookup des relais pour le syslog, inputs.conf des TA et export des HF
        pour les collectes API, afin de savoir quoi corriger."""
        if self.default_indexes(st):
            return ""
        lk = os.path.basename(self.relay_path) if self.relay_path else S.RELAY_LOOKUP_DEFAULT
        mode = self.collection_mode(st)[0]
        if mode == "redirect":
            src = sorted(set(self.targets.get(st, [])))
            return (_("arrive par réécriture : index du flux d'origine (%s)") % ", ".join(src) if src else
                    _("absent de la lookup syslog, TA non déclaré HF, et aucune redirection trouvée vers ce sourcetype"))
        if mode == "hec":
            if not self.relay_path:
                return _("lookup des relais %s introuvable dans les lookups/ des apps") % lk
            return _("sourcetype absent de la lookup des relais %s") % lk
        off, _how = self._inputs_for(st, active_only=False)
        if off:
            # Seuls des inputs désactivés correspondent : rien n'est collecté pour ce sourcetype.
            return _("non utilisé : seuls des inputs désactivés (%s)") % ", ".join(
                "%s, index %s" % (r["stanza"], r["index"]) for r in off)
        apps = sorted(self.st_apps.get(st) or [])
        mine = [r for r in self.hf_inputs if r["app"] in apps]
        if mine:
            sts = sorted(set(r["sourcetype"] or _("(non déclaré)") for r in mine))
            return _("inputs de %s trouvés, mais aucun ne correspond à ce sourcetype (sourcetypes déclarés : %s)") % (
                ", ".join(apps), ", ".join(sts))
        return _("aucun input trouvé : ni stanza type://nom dans les inputs.conf de %s, ni export des HF") % (
            ", ".join(apps) or _("ce TA"))

    def tier_exclude(self, st):
        """Apps à exclure pour calculer l'indexation réelle d'un sourcetype d'entrée.

        Flux HEC : parsés par les indexeurs, où les TA « HF seulement » ne sont pas déployés -> exclus.
        Flux API : parsés sur les HF, toutes les apps comptent."""
        # « redirect » : traité comme un flux des indexeurs (les flux d'origine sont reçus en HEC).
        return self.hf_only if self.collection_mode(st)[0] in ("hec", "redirect") else frozenset()

    def _transform_action(self, tname, context="global", exclude=frozenset()):
        """Décrit l'effet d'une stanza transforms.conf à l'indexation.

        tname : nom de la stanza ; context : contexte de précédence ; exclude : apps absentes du tier.
        Retour : dict {name, missing, regex, format, dest_key, source_key, conditional, where, kind,
        targets [(type, valeur)], fields, raw, provenance, …}. `kind` vaut ingest_eval, clone, sourcetype,
        index, source, host, queue, raw, routing, indexed_field ou autre. Si la stanza est introuvable
        dans le tier : {missing: True, hf_only: [apps HF qui la définissent]}."""
        r = self.cfg.resolve("transforms", tname, context, exclude)
        if not r:
            # Introuvable : on regarde si elle existe hors exclusion (donc uniquement dans un TA HF).
            hf = self.cfg.resolve("transforms", tname, context) if exclude else {}
            return {"name": tname, "missing": True,
                    "hf_only": sorted(set(v.entry.layer.app for v in hf.values())) if hf else []}
        g = lambda k: r[k].value if k in r else None  # valeur effective d'un attribut, ou None
        dest = (g("DEST_KEY") or "").strip()  # clé de destination : détermine l'effet du transform
        regex = g("REGEX") or ""
        fmt = g("FORMAT") or ""
        # « conditional » : REGEX filtrante (pas un attrape-tout) -> l'effet dépend de l'événement.
        # « where » : provenance de la stanza (ligne de l'en-tête = première clé - 1, approximation).
        act = {"name": tname, "missing": False, "regex": regex, "format": fmt, "dest_key": dest,
               "source_key": g("SOURCE_KEY") or "_raw", "conditional": not P.is_catch_all(regex),
               "where": dict(where(r[list(r)[0]]), key="", line=min(v.entry.line for v in r.values()) - 1), "kind": "autre", "targets": [], "fields": [],
               "raw": dict((k, v.value) for k, v in r.items()),
               "provenance": dict((k, where(v)) for k, v in r.items())}
        if g("INGEST_EVAL"):
            # INGEST_EVAL : affectations eval à l'indexation, classées selon le champ visé.
            act["kind"] = "ingest_eval"
            act["assign"] = P.parse_ingest_eval(g("INGEST_EVAL"))  # [(champ, opérateur, expression)]
            act["conditional"] = False  # INGEST_EVAL n'utilise pas REGEX ; la condition est dans l'expression
            for f, op, expr in act["assign"]:
                if f in ("index", "_MetaData:Index"):
                    act["targets"].append(("index", expr))
                elif f == "queue":
                    act["targets"].append(("queue", expr))  # ex. queue="nullQueue" : filtrage
                elif f in ("sourcetype", "MetaData:Sourcetype"):
                    # Sourcetypes possibles = valeurs que l'expression peut RENVOYER (branches de if/case/
                    # coalesce), pas les chaînes passées en argument à une fonction : dans
                    # replace(source, "^secureaccess\.events\.", "") le motif n'est pas un sourcetype.
                    try:
                        lits, exact = SE.result_literals(expr)
                    except SE.Unsupported:
                        lits, exact = [], False
                    for lit in lits:
                        act["targets"].append(("sourcetype", lit))
                    if not exact:
                        # Valeur calculée à l'exécution (replace, concaténation, champ…) : non déterminable ici.
                        act["targets"].append(("sourcetype", "$expr:%s" % expr))
                    # Conditionnel si plusieurs valeurs possibles (if/case) ou valeur calculée.
                    act["conditional"] = len(lits) > 1 or not exact or not expr.strip().startswith('"')
                elif f not in ("_raw", "_time", "host", "source", "_meta") and not f.startswith("_MetaData"):
                    act["fields"].append(f)  # autre champ : champ indexé créé
            return act
        if g("CLONE_SOURCETYPE"):
            # Clonage : l'événement est dupliqué avec un autre sourcetype ; l'original continue sa route.
            act["kind"] = "clone"
            act["targets"].append(("clone", g("CLONE_SOURCETYPE")))
            return act
        if dest == "MetaData:Sourcetype":
            # Réécriture du sourcetype : FORMAT = sourcetype::<nom>, éventuellement avec $n.
            act["kind"] = "sourcetype"
            tpl = re.sub(r"^sourcetype::", "", fmt.strip())
            vals, exact = P.expand_template(tpl, regex)  # énumère $1 si la REGEX est une alternative (a|b|c)
            act["targets"] = [("sourcetype", v) for v in vals]
            act["dynamic"] = not exact  # modèle non énumérable : valeur connue seulement à l'exécution
            refs = sorted(set(int(x) for x in re.findall(r"\$(\d+)", tpl)))
            act["labels"] = {}  # sourcetype produit -> alternative de la regex qui le produit
            if exact and len(refs) == 1 and len(vals) > 1:
                alts = P.expand_alternation(regex, refs[0]) or []
                for v, alt in zip(vals, alts):
                    act["labels"][v] = alt
        elif dest == "_MetaData:Index":
            # Réécriture de l'index de destination.
            act["kind"] = "index"
            vals, exact = P.expand_template(fmt.strip(), regex)
            act["targets"] = [("index", v) for v in vals]
        elif dest == "MetaData:Source":
            act["kind"] = "source"
            act["targets"] = [("source", re.sub(r"^source::", "", fmt.strip()))]
        elif dest == "MetaData:Host":
            act["kind"] = "host"
            act["targets"] = [("host", re.sub(r"^host::", "", fmt.strip()))]
        elif dest == "queue":
            # Routage vers une file : FORMAT = nullQueue supprime l'événement, indexQueue le conserve.
            act["kind"] = "queue"
            act["targets"] = [("queue", fmt.strip())]
        elif dest == "_raw":
            act["kind"] = "raw"  # réécriture du contenu brut de l'événement (masquage, normalisation…)
        elif dest in ("_TCP_ROUTING", "_SYSLOG_ROUTING", "_INDEX_AND_FORWARD_ROUTING"):
            # Routage vers des groupes de sortie (outputs.conf) : transfert vers d'autres destinations.
            act["kind"] = "routing"
            act["targets"] = [("routing", fmt.strip())]
        elif (g("WRITE_META") or "").lower() in ("true", "1") or (not dest and "::" in fmt):
            # Champ indexé : WRITE_META = true, ou FORMAT nom::valeur sans DEST_KEY.
            act["kind"] = "indexed_field"
            act["fields"] = [n for n, v in P.parse_format(fmt) if not n.startswith("$")]
            if any(n.startswith("$") for n, v in P.parse_format(fmt)):
                act["fields"].append(_("(dynamique)"))  # nom de champ issu d'un groupe ($1::$2)
        return act

    def _index_chain(self, st):
        """Pipeline d'indexation pour un sourcetype d'entrée (contexte global), vu depuis le tier
        qui parse réellement le flux : indexeurs pour HEC, HF pour les inputs API.

        Retour : dict {sourcetype, tier, default_indexes, in_relay, hf_diff, parsing, sedcmd, transforms,
        rulesets, other, finals, indexes, drops, meta, resolution}. `finals` liste les sourcetypes de
        sortie (l'entrée elle-même tant qu'aucune réécriture inconditionnelle ne la remplace).
        Rappel Splunk : en HEC /event, le découpage en événements et l'horodatage par props.conf ne
        s'appliquent pas (l'événement arrive déjà constitué) ; les TRANSFORMS-/SEDCMD-/RULESET-, eux,
        s'exécutent. Après une réécriture de sourcetype, les directives d'indexation de la cible ne
        sont pas rejouées : seule la chaîne de l'entrée compte."""
        excl = self.tier_exclude(st)  # apps absentes du tier qui parse
        r = self.cfg.resolve("props", st, "global", excl)  # props effectif sur ce tier
        # écarts avec la vue HF (import manuel)
        # Directives d'indexation dont la valeur diffère entre la vue « toutes apps » (HF) et la vue indexeurs.
        hf_diff = []
        if excl:
            rf = self.cfg.resolve("props", st, "global")  # vue sans exclusion
            for k in sorted(rf):
                if K.phase_of(k) != "index":
                    continue
                if k not in r or r[k].value != rf[k].value:
                    hf_diff.append({"key": k, "hf_value": rf[k].value, "where": where(rf[k]),
                                    "idx_value": r[k].value if k in r else None})
        parsing = []  # directives de découpage / horodatage
        # D'abord les directives de parsing principales, dans un ordre de lecture fixe…
        for k in K.PARSING_SHOWN:
            if k in r:
                parsing.append({"key": k, "value": r[k].value, "where": where(r[k]),
                                "overridden": overridden_list(r[k]), "default": False})
        # … puis les autres directives de parsing, par ordre alphabétique.
        for k in sorted(r):
            if k in K.PARSING_KEYS and k not in K.PARSING_SHOWN:
                parsing.append({"key": k, "value": r[k].value, "where": where(r[k]),
                                "overridden": overridden_list(r[k]), "default": False})
        # SEDCMD- : substitutions sed sur _raw, dans l'ordre des noms de classe.
        sed = [{"key": k, "value": r[k].value, "where": where(r[k]), "overridden": overridden_list(r[k])}
               for k in _class_sort(r, "SEDCMD-")]
        # TRANSFORMS- : chaque classe liste des transforms séparés par virgules, exécutés dans l'ordre.
        trans = []
        for k in _class_sort(r, "TRANSFORMS-"):
            names = [n.strip() for n in r[k].value.split(",") if n.strip()]
            trans.append({"key": k, "value": r[k].value, "where": where(r[k]), "overridden": overridden_list(r[k]),
                          "actions": [self._transform_action(n, exclude=excl) for n in names]})
        # RULESET- : règles Ingest Actions (séparateurs virgules ou espaces).
        rules = []
        for k in _class_sort(r, "RULESET-"):
            names = [n for n in re.split(r"[\s,]+", r[k].value) if n]
            rules.append({"key": k, "value": r[k].value, "where": where(r[k]), "overridden": overridden_list(r[k]),
                          "actions": [self._transform_action(n, exclude=excl) for n in names]})
        # Résultat : sourcetypes finaux, index, filtres
        finals = []  # sourcetypes de sortie
        stays = True  # l'entrée garde-t-elle son sourcetype pour au moins une partie des événements ?
        index_targets = []  # réécritures d'index
        drops = []  # routages vers une file (nullQueue = suppression)
        meta = []  # réécritures de source / host / routage de sortie
        for t in trans:
            for a in t["actions"]:
                if a.get("missing"):
                    continue  # transform introuvable : ignoré par Splunk
                for kind, val in a["targets"]:
                    cond = a["regex"] if a["conditional"] else None  # condition d'application, ou None si toujours
                    if kind == "sourcetype":
                        finals.append({"sourcetype": val, "condition": cond, "via": a["name"],
                                       "dynamic": a.get("dynamic", False),
                                       "capture": (a.get("labels") or {}).get(val), "label": cond})
                        if not a["conditional"]:
                            stays = False  # réécriture inconditionnelle : l'entrée disparaît en sortie
                    elif kind == "clone":
                        finals.append({"sourcetype": val, "condition": cond, "via": a["name"], "clone": True})
                    elif kind == "index":
                        index_targets.append({"index": val, "condition": cond, "via": a["name"]})
                    elif kind == "queue":
                        drops.append({"queue": val, "condition": cond, "via": a["name"]})
                    elif kind in ("source", "host", "routing"):
                        meta.append({"field": kind, "value": val, "condition": cond, "via": a["name"]})
        if stays:
            # L'entrée reste un sourcetype final (en tête de liste) ; si des réécritures conditionnelles
            # existent, elle correspond aux événements qui ne matchent aucune d'elles.
            finals.insert(0, {"sourcetype": st, "condition": _("aucune réécriture") if finals else None,
                              "via": None, "self": True})
        # dédoublonnage
        # (on garde la première occurrence de chaque sourcetype final)
        seen, uf = set(), []
        for f in finals:
            if f["sourcetype"] in seen:
                continue
            seen.add(f["sourcetype"])
            uf.append(f)
        # Autres directives d'indexation (ex. ANNOTATE_PUNCT, SEGMENTATION-…) hors parsing/sed/transforms.
        other = []
        for k in sorted(r):
            ph = K.phase_of(k)
            if ph == "index" and k not in K.PARSING_KEYS and not k.startswith(("SEDCMD-", "TRANSFORMS-", "RULESET-")):
                other.append({"key": k, "value": r[k].value, "where": where(r[k]), "overridden": overridden_list(r[k])})
        return {"sourcetype": st, "tier": {"hec": _("indexeurs"), "api": _("heavy forwarders")}.get(
                    self.collection_mode(st)[0], _("tier du flux d'origine (réécriture)")),
                "default_indexes": self.default_indexes(st), "in_relay": st in self.relay,

                "hf_diff": hf_diff, "parsing": parsing, "sedcmd": sed, "transforms": trans, "rulesets": rules,
                "other": other, "finals": uf, "indexes": index_targets, "drops": drops, "meta": meta,
                "resolution": r}  # résolution brute, réutilisée par fields_for (INDEXED_EXTRACTIONS)

    # ------------------------------------------------------------------ recherche
    def _lookup_columns(self, table, context="search"):
        """Colonnes d'une définition de lookup (stanza transforms.conf) -> (colonnes, description, résolution).

        Gère les lookups fichier (en-tête CSV lu dans lookups/), KV store (fields_list ou
        collections.conf field.*), externes (fields_list) et génériques. Retour (None, None, None)
        si la définition est introuvable dans le contexte demandé (absente ou non exportée)."""
        r = self.cfg.resolve("transforms", table, context)
        if not r:
            return None, None, None
        if "filename" in r:
            fn = r["filename"].value.strip()
            win = r["filename"].entry.layer  # couche qui définit le filename gagnant
            # Ordre de recherche du fichier : lookups/ de l'app qui le définit, puis de toutes les apps,
            # puis etc/system/lookups.
            cands = [(win.app, os.path.join(os.path.dirname(win.path), "lookups", fn))]
            cands += [(n, os.path.join(self.cfg.apps[n].path, "lookups", fn)) for n in self.cfg.app_names]
            for sysl in (self.cfg.system_local, self.cfg.system_default):
                if sysl is not None:
                    cands.append(("system", os.path.join(os.path.dirname(sysl.path), "lookups", fn)))
            if not C.LOOKUPS:  # lookups exclus des fichiers analysés : colonnes inconnues, sans alerte
                return [], _Tagged(_("lookups non analysés (réglage « fichiers analysés »)"), "disabled"), r
            for name, p in cands:
                if os.path.isfile(p):
                    try:
                        with open(p, "rb") as fh:
                            head = fh.readline().decode("utf-8-sig", "replace")  # en-tête (BOM retiré)
                    except OSError:
                        head = ""
                    cols = [P.unquote(c.strip()) for c in head.strip().split(",") if c.strip()]
                    return cols, _("fichier %s (app %s)") % (fn, name), r
            # Liste vide + étiquette « missing » -> alerte en aval (test sur l'étiquette, pas sur le texte traduit).
            return [], _Tagged(_("fichier %s introuvable") % fn, "missing"), r
        if "collection" in r:
            # Lookup KV store : colonnes déclarées dans fields_list, sinon dans collections.conf (field.<nom>).
            coll = r["collection"].value.strip()
            cols = []
            if "fields_list" in r:
                cols = [c.strip() for c in r["fields_list"].value.split(",") if c.strip()]
            else:
                cr = self.cfg.resolve("collections", coll, "search")
                cols = [k[6:] for k in cr if k.startswith("field.")]  # « field.xxx » -> « xxx »
            return cols, "KV store %s" % coll, r
        if "external_cmd" in r:
            # Lookup scriptée : colonnes dans fields_list ; description = nom du script.
            cols = [c.strip() for c in r.get("fields_list").value.split(",")] if "fields_list" in r else []
            return cols, _("script externe %s") % r["external_cmd"].value.split()[0], r
        if "fields_list" in r:
            return [c.strip() for c in r["fields_list"].value.split(",") if c.strip()], "lookup", r
        return [], _("définition sans fichier"), r

    @staticmethod
    def is_literal_pattern(pat):
        """Vrai si un motif de stanza source:: désigne une seule valeur (ni *, ?, |, parenthèses ni « ... »)."""
        return bool(pat) and not re.search(r"[*?|()\[\]]|\.\.\.", pat)

    @staticmethod
    def unit_name(st, source=None):
        """Nom d'une unité documentée : le sourcetype, ou « sourcetype [source::valeur] » pour une source
        documentée à part. Sert d'identifiant dans les tableaux, les listes de choix et les liens."""
        return "%s [source::%s]" % (st, source) if source else st

    @staticmethod
    def parse_unit(name):
        """Inverse de unit_name : (sourcetype, source ou None)."""
        m = re.match(r"^(.*\S) \[source::(.+)\]$", name or "")
        return (m.group(1), m.group(2)) if m else (name, None)

    def split_candidates(self, st):
        """Stanzas [source::<valeur fixe>] retenues pour st (voir search_stanzas_for) : {valeur: [apps]}."""
        memo = self.__dict__.setdefault("_split_cand", {})
        if st not in memo:
            out = {}
            for stanza, _cond in self._search_stanzas_raw(st):
                if stanza.startswith("source::") and self.is_literal_pattern(stanza[8:]):
                    out[stanza[8:]] = sorted(set(l.app for l in self.source_stanzas.get(stanza, [])))
            memo[st] = out
        return memo[st]

    def split_sources(self, st):
        """Sources documentées à part pour st : valeurs des stanzas [source::<valeur fixe>] retenues pour st et
        définies par un TA déclaré « distinction par source » (paramètre source_split) qui configure aussi st.
        Liste triée."""
        if not self.split_apps:
            return []
        mine = self.split_apps & set(self.st_apps.get(st) or [])  # TA déclarés qui configurent aussi ce sourcetype
        return sorted(p for p, apps in self.split_candidates(st).items() if set(apps) & mine)

    def split_suggestions(self):
        """TA qui peuvent être déclarés « distinction par source » : {app: {sourcetype: [sources]}} (sourcetypes
        configurés par le TA, avec au moins deux sources distinctes définies par lui)."""
        out = {}
        for st in sorted(self.st_stanzas):
            if "$" in st:
                continue
            by_app = {}
            own = set(self.st_apps.get(st) or [])  # seul un TA qui configure le sourcetype peut le distinguer par source
            for pat, apps in self.split_candidates(st).items():
                for a in apps:
                    if a in self.cfg.apps and a in own:
                        by_app.setdefault(a, []).append(pat)
            for a, pats in by_app.items():
                if len(pats) >= 2:
                    out.setdefault(a, {})[st] = sorted(pats)
        return out

    def search_stanzas_for(self, st, source=None):
        """Stanzas de recherche applicables à une unité documentée : [(stanza, condition)].

        Sans distinction par source (voir split_sources), toutes les stanzas de _search_stanzas_raw. Sinon :
        source=None (champs communs à toutes les sources) retire les stanzas des sources documentées à part ;
        source=<valeur> garde la stanza de cette source et les stanzas source:: à motif qui la couvrent (sans
        condition : elles s'appliquent toujours à cette source), et retire celles des autres sources."""
        out = self._search_stanzas_raw(st)
        units = self.split_sources(st)
        if not units:
            return out
        res = []
        for stanza, cond in out:
            if stanza.startswith("source::"):
                pat = stanza[8:]
                if pat in units:
                    if pat == source:
                        res.append((stanza, None))
                    continue
                if source is not None and not self.is_literal_pattern(pat):
                    if re.match(P.glob_to_regex(pat), source):
                        res.append((stanza, None))
                    continue
                if source is not None:
                    continue  # autre source à valeur fixe, non documentée à part : ne s'applique pas à cette source
            res.append((stanza, cond))
        return res

    def _search_stanzas_raw(self, st):
        """Stanzas de recherche applicables : [(stanza, condition)].

        À la recherche, un événement reçoit les extractions de sa stanza de sourcetype, mais aussi
        celles du sourcetype renommé (rename), des stanzas à motif compatibles, et des stanzas
        source:: / host:: qui correspondent à sa source ou son hôte. condition = None pour la
        stanza du sourcetype lui-même, sinon texte expliquant quand la stanza s'applique."""
        out = [(st, None)]
        sr = self.cfg.resolve("props", st, "search")
        if "rename" in sr:
            # rename = autre nom : les extractions de la stanza du nouveau nom s'appliquent aussi.
            out.append((sr["rename"].value.strip(), _("rename de %s") % st))
        for pst in self.pattern_stanzas:
            pat = pst[len("(?::){0}"):]  # motif sans le préfixe technique
            if re.match(P.glob_to_regex(pat), st):
                out.append((pst, _("stanza à motif")))
        st_apps = set(self.st_apps.get(st, []))
        # Sources fixées à l'indexation (MetaData:Source) par les chaînes qui produisent st.
        src_templates = []
        for entry in self.targets.get(st, []) + [st]:
            ch = self._chain(entry)
            if ch:
                for m in ch["meta"]:
                    if m["field"] == "source":
                        src_templates.append(m["value"])
        for sst, layers in self.source_stanzas.items():
            pat = sst[len("source::"):]
            apps = set(l.app for l in layers)
            sr2 = self.cfg.resolve("props", sst, "global")
            assigned = "sourcetype" in sr2 and sr2["sourcetype"].value == st  # la stanza source:: attribue st
            match_tpl = False  # le motif source:: est-il compatible avec une source réécrite ?
            for tpl in src_templates:
                prefix = tpl.split("$")[0]  # partie fixe de la source réécrite
                literal = re.split(r"[*?(|]|\.\.\.", pat)[0]  # partie fixe du motif source::
                if prefix and (literal.startswith(prefix) or prefix.startswith(literal)) and literal:
                    match_tpl = True
            # Retenue si : elle attribue st, ou correspond à une source réécrite, ou (même TA, pas de
            # réécriture de source et nom de sourcetype présent dans le motif).
            if assigned or match_tpl or (apps & st_apps and not src_templates and self._source_hint(pat, st)):
                out.append((sst, _("si source correspond à %s") % pat))
        for hst, layers in self.host_stanzas.items():
            # Stanzas host:: : retenues si définies par un TA du sourcetype (pas de données pour mieux filtrer).
            if set(l.app for l in layers) & st_apps:
                out.append((hst, _("si host correspond à %s") % hst[6:]))
        return out

    def _source_hint(self, pat, st):
        """Vrai si le nom du sourcetype (alphanumérique, minuscules) apparaît dans le motif de source."""
        base = re.sub(r"[^a-z0-9]", "", st.lower())
        p = re.sub(r"[^a-z0-9]", "", pat.lower())
        return bool(base) and base in p

    def fields_for(self, st, source=None):
        """Inventaire ordonné des champs créés pour un sourcetype final (ou pour une de ses sources documentées
        à part : source=<valeur>, voir split_sources).

        Parcourt d'abord l'indexation (métadonnées, champs indexés), puis chaque stanza de recherche
        applicable dans l'ordre Splunk EXTRACT -> REPORT -> KV_MODE -> FIELDALIAS -> EVAL -> LOOKUP.
        Retour : (lignes de champs, liste triée des sources de champs dynamiques). Émet au passage
        des alertes (EXTRACT sans groupe, transforms / lookups introuvables, colonnes absentes)."""
        rows = []  # une ligne par (champ, méthode, stanza)
        dynamic = []  # sources de noms de champs inconnus à l'avance (KV_MODE, DELIMS, _KEY_/_VAL_…)
        produced = {}  # champ -> [lignes qui le produisent]

        def add(field, method, phase, w, config, sources=None, overridden=None, condition=None, note="", order=None,
                stanza=None):
            """Ajoute une ligne d'inventaire et l'indexe par nom de champ ; retourne la ligne créée.

            field : nom du champ ; method : clé de METHOD_LABEL ; phase : index/search ; w : provenance ;
            config : texte de configuration affiché ; sources : champs lus ; overridden : valeurs écrasées ;
            condition : condition d'application ; note : remarque ; order : rang d'exécution (par défaut
            déduit de SEARCH_ORDER) ; stanza : stanza d'origine (par défaut le sourcetype)."""
            row = {"field": field, "method": method, "method_label": _(METHOD_LABEL.get(method, method)),  # traduit à l'usage
                   "phase": phase, "where": w, "config": config, "sources": sources or [],
                   "overridden": overridden or [], "condition": condition or "", "note": note,
                   "order": order if order is not None else (SEARCH_ORDER.index(method) + 1 if method in SEARCH_ORDER else 0),
                   "stanza": stanza or st, "cim": []}  # « cim » rempli plus tard par technology()
            rows.append(row)
            produced.setdefault(field, []).append(row)
            return row

        # 0. Indexation : métadonnées et champs indexés produits en amont
        # Entrées à considérer : celles qui redirigent vers st, plus st lui-même s'il arrive directement.
        entries = sorted(set(self.targets.get(st, [])))
        if st in self._index_chains and self.is_direct(st)[0]:
            entries.append(st)
        meta_seen = {}  # (type, valeur, transform) -> ligne déjà créée (fusion des entrées multiples)
        for entry in entries:
            ch = self._chain(entry)
            if not ch:
                continue
            cond = None if entry == st else "via %s" % entry
            for t in ch["transforms"] + ch["rulesets"]:
                for a in t["actions"]:
                    if a.get("missing"):
                        continue
                    for kind, val in a["targets"]:
                        # Métadonnées retenues : index/source/host, et réécriture de sourcetype vers st.
                        if kind in ("sourcetype", "index", "source", "host") and (kind != "sourcetype" or val == st):
                            mk = (kind, val, a["name"])
                            if mk in meta_seen:
                                # Même effet via une autre entrée : condition complétée.
                                if cond and cond not in meta_seen[mk]["condition"]:
                                    meta_seen[mk]["condition"] += ", " + entry
                                continue
                            cfgtxt = _("%s : %s = %s") % (a["name"], kind, val)
                            if a["conditional"]:
                                cfgtxt += _(" si REGEX %s") % a["regex"]
                            meta_seen[mk] = add(kind, "META", "index", a["where"], cfgtxt, [a["source_key"]],
                                                condition=cond, order=0, stanza=entry,
                                                note=_("Conditionnel") if a["conditional"] else "")
                    # Champs indexés (WRITE_META / INGEST_EVAL) créés par le transform.
                    for f in a["fields"]:
                        add(f, "INDEXED", "index", a["where"],
                            _("%s : %s") % (a["name"], a.get("format") or a["raw"].get("INGEST_EVAL", "")),
                            [a["source_key"]], condition=cond, order=1, stanza=entry)
            # INDEXED_EXTRACTIONS (csv, json…) : champs indexés dont les noms viennent des données.
            ie = ch["resolution"].get("INDEXED_EXTRACTIONS")
            if ie:
                add(_("(champs de l'en-tête / structure %s)") % ie.value, "INDEXED", "index", where(ie),
                    "INDEXED_EXTRACTIONS = %s" % ie.value, ["_raw"], condition=cond, order=1, stanza=entry,
                    note=_("Champs dynamiques indexés"))
                dynamic.append("INDEXED_EXTRACTIONS=%s" % ie.value)

        # 1..6 recherche
        for stanza, cond in self.search_stanzas_for(st, source):
            r = self.cfg.resolve("props", stanza, "search")  # précédence app/user (objets exportés)
            if not r:
                continue
            # 1. EXTRACT-<classe> = regex [in <champ>] : un champ par groupe nommé.
            for k in _class_sort(r, "EXTRACT-"):
                regex, src = P.split_extract(r[k].value)  # regex + champ source optionnel (« in champ »)
                groups = P.named_groups(regex)
                for g in groups:
                    if g.startswith(("_KEY_", "_VAL_")):
                        continue  # paires dynamiques nom/valeur, traitées ci-dessous
                    add(g, "EXTRACT", "search", where(r[k]), regex, [src or "_raw"], overridden_list(r[k]), cond, stanza=stanza)
                if P.has_dynamic_kv_groups(regex):
                    add(_("(paires _KEY_/_VAL_)"), "EXTRACT", "search", where(r[k]), regex, [src or "_raw"],
                        overridden_list(r[k]), cond, _("Noms de champs dynamiques"), stanza=stanza)
                    dynamic.append(k)
                if not groups:
                    self.alert("attention", "EXTRACT_SANS_GROUPE",
                               _("%s ne contient aucun groupe nommé : aucun champ n'est créé.") % k,
                               [self.st_tech.get(st)], where_str(where(r[k])), st)
            # 2. REPORT-<classe> = transforms séparés par virgules (REGEX/FORMAT ou DELIMS/FIELDS).
            for k in _class_sort(r, "REPORT-"):
                for tname in [n.strip() for n in r[k].value.split(",") if n.strip()]:
                    tr = self.cfg.resolve("transforms", tname, "search")
                    if not tr:
                        msg = _("%s référence la stanza transforms [%s] introuvable (ou non exportée).") % (k, tname)
                        if CS.inline_comment(" " + tname) >= 0:
                            msg += " " + _("Le « # » fait partie de la valeur : un commentaire n'est reconnu qu'en début de ligne.")
                        self.alert("bloquant", "TRANSFORM_INTROUVABLE", msg, [self.st_tech.get(st)],
                                   where_str(where(r[k])), st)
                        continue
                    # Provenance de la stanza transforms (ligne de l'en-tête ≈ première clé - 1).
                    tw = dict(where(tr[list(tr)[0]]), key="", line=min(v.entry.line for v in tr.values()) - 1)
                    # Résumé lisible des attributs utiles du transform.
                    tw_cfg = "[%s] " % tname + " ; ".join("%s = %s" % (kk, tr[kk].value) for kk in
                                                          ("SOURCE_KEY", "REGEX", "FORMAT", "DELIMS", "FIELDS", "MV_ADD")
                                                          if kk in tr)
                    src = tr["SOURCE_KEY"].value if "SOURCE_KEY" in tr else "_raw"
                    w = where(r[k])
                    w["transform"] = tname
                    w["transform_where"] = tw
                    if "DELIMS" in tr:
                        # Extraction par délimiteurs : noms donnés par FIELDS, sinon paires clé/valeur du log.
                        if "FIELDS" in tr:
                            for f in [P.unquote(x) for x in re.split(r"\s*,\s*", tr["FIELDS"].value) if x.strip()]:
                                add(f, "REPORT", "search", w, tw_cfg, [src], overridden_list(r[k]), cond, stanza=stanza)
                        else:
                            add(_("(paires clé/valeur DELIMS)"), "REPORT", "search", w, tw_cfg, [src], overridden_list(r[k]),
                                cond, _("Noms de champs issus du log"), stanza=stanza)
                            dynamic.append("%s → %s (DELIMS)" % (k, tname))
                        continue
                    regex = tr["REGEX"].value if "REGEX" in tr else ""
                    fmt = tr["FORMAT"].value if "FORMAT" in tr else ""
                    created = []  # noms de champs explicites créés
                    if fmt:
                        # FORMAT nom::$1 … : les noms de champs sont ceux de FORMAT (sauf $n::$m dynamiques).
                        for n, v in P.parse_format(fmt):
                            if n.startswith("$"):
                                add("(%s::%s)" % (n, v), "REPORT", "search", w, tw_cfg, [src], overridden_list(r[k]),
                                    cond, _("Noms de champs dynamiques"), stanza=stanza)
                                dynamic.append(_("%s → %s (FORMAT dynamique)") % (k, tname))
                            else:
                                created.append(n)
                    else:
                        # Sans FORMAT : les groupes nommés de la REGEX deviennent des champs.
                        created = [g for g in P.named_groups(regex) if not g.startswith(("_KEY_", "_VAL_"))]
                        if P.has_dynamic_kv_groups(regex):
                            add(_("(paires _KEY_/_VAL_)"), "REPORT", "search", w, tw_cfg, [src], overridden_list(r[k]),
                                cond, _("Noms de champs dynamiques"), stanza=stanza)
                            dynamic.append("%s → %s (_KEY_/_VAL_)" % (k, tname))
                    for f in created:
                        add(f, "REPORT", "search", w, tw_cfg, [src], overridden_list(r[k]), cond, stanza=stanza)
            # 3. KV_MODE : extraction automatique ; « auto » par défaut dans Splunk si non défini.
            kv = r.get("KV_MODE")
            kvval = kv.value.strip().lower() if kv else None
            if stanza == st:  # KV_MODE ne compte que sur la stanza du sourcetype lui-même
                eff = kvval or "auto"
                kv_eff = eff  # mémorisé pour le contrôle des sources issues de KV_MODE (fin de méthode)
                if eff not in ("none",):
                    add(_("(champs automatiques KV_MODE=%s)") % eff, "KV_MODE", "search",
                        where(kv) if kv else {"app": _("(défaut Splunk)"), "dir": "", "conf": "props", "stanza": "default",
                                              "key": "KV_MODE", "line": "-"},
                        "KV_MODE = %s%s" % (eff, "" if kv else _(" (valeur par défaut)")), ["_raw"],
                        overridden_list(kv) if kv else [], cond, _("Champs dynamiques"), stanza=stanza)
                    dynamic.append("KV_MODE=%s" % eff)
            # 4. FIELDALIAS-<classe> = source AS cible [source2 AS cible2 …] (ASNEW n'écrase pas).
            for k in _class_sort(r, "FIELDALIAS-"):
                for a, b, mode in P.parse_fieldalias(r[k].value):
                    add(b, "FIELDALIAS", "search", where(r[k]), "%s %s %s" % (a, mode, b), [a], overridden_list(r[k]),
                        cond, _("ASNEW : n'écrase pas une valeur existante") if mode == "ASNEW" else "", stanza=stanza)
            # 5. EVAL-<champ> = expression ; sources = champs référencés par l'expression.
            for k in _class_sort(r, "EVAL-"):
                f = k[len("EVAL-"):]
                val = r[k].value
                pos = CS.inline_comment(val)  # « # » en fin de ligne : fait partie de l'expression pour Splunk
                expr = val[:pos].rstrip() if pos >= 0 else val
                note = _("Probablement non créé : « # » en fin de ligne rend l'expression invalide") if pos >= 0 else ""
                add(f, "EVAL", "search", where(r[k]), val, P.eval_references(expr), overridden_list(r[k]),
                    cond, note, stanza=stanza)
            # 6. LOOKUP-<classe> = table champ_lookup [AS champ_evt] … OUTPUT|OUTPUTNEW sorties.
            for k in _class_sort(r, "LOOKUP-"):
                table, ins, mode, outs = P.parse_lookup(r[k].value)  # ins/outs : [(col. lookup, champ)]
                cols, desc, lr = self._lookup_columns(table)
                w = where(r[k])
                w["lookup"] = table
                if lr is None:
                    self.alert("bloquant", "LOOKUP_INTROUVABLE",
                               _("%s : définition de lookup [%s] introuvable (ou non exportée).") % (k, table),
                               [self.st_tech.get(st)], where_str(w), st)
                    cols = []
                    desc = _("définition introuvable")
                elif cols == [] and _tag(desc) == "missing":  # fichier introuvable (étiquette non traduite)
                    self.alert("bloquant", "LOOKUP_FICHIER_ABSENT", _("%s : %s.") % (k, desc),
                               [self.st_tech.get(st)], where_str(w), st)
                in_names = [a for a, b in ins]
                if not outs and cols:
                    # Sans OUTPUT explicite, Splunk renvoie toutes les colonnes hors champs d'entrée.
                    outs = [(c, c) for c in cols if c not in in_names]
                    implicit = True
                else:
                    implicit = False
                for lf, ef in outs:
                    if cols and lf not in cols:
                        self.alert("attention", "LOOKUP_COLONNE_ABSENTE",
                                   _("%s : la colonne « %s » n'existe pas dans %s (colonnes : %s).") % (
                                       k, lf, desc, ", ".join(cols[:12])), [self.st_tech.get(st)], where_str(w), st)
                    add(ef, "LOOKUP", "search", w, "%s (%s) — %s" % (r[k].value, desc, mode or "OUTPUT"),
                        [b for a, b in ins], overridden_list(r[k]), cond,
                        (_("Colonne %s, toutes colonnes en sortie") % lf if implicit else
                         (_("colonne %s") % lf if lf != ef else "")) +
                        (_(" — OUTPUTNEW : n'écrase pas") if mode == "OUTPUTNEW" else ""),
                        stanza=stanza)

        # EXTRACT … in <champ> / REPORT avec SOURCE_KEY = <champ> dont le champ source n'est produit que par
        # l'extraction automatique KV_MODE (documentée APRÈS REPORT) : fonctionne en pratique (les TA Splunk O365,
        # AWS, Windows en dépendent) mais repose sur un comportement non documenté -> alerte d'information.
        self._kv_source_checks(st, rows, dynamic, locals().get("kv_eff", "auto"))
        # champs référencés mais non produits explicitement -> attendus d'une extraction dynamique
        if dynamic:
            explicit = set(produced)
            refs = []
            for row in rows:
                if row["method"] in ("FIELDALIAS", "EVAL", "LOOKUP"):
                    for s in row["sources"]:
                        # On exclut les champs internes (_xxx) et les champs par défaut Splunk.
                        if s not in explicit and s not in refs and not s.startswith("_") and s not in (
                                "host", "source", "sourcetype", "index", "eventtype", "tag", "linecount", "splunk_server"):
                            refs.append(s)
            for s in refs:
                users = sorted(set(r2["field"] for r2 in rows if s in r2["sources"]))  # champs qui l'utilisent
                add(s, "DYN", "search", {"app": "", "dir": "", "conf": "", "stanza": "", "key": "", "line": ""},
                    _("Attendu de : %s") % "; ".join(sorted(set(dynamic)))[:300], [],
                    note=_("Référencé par %s") % ", ".join(users[:8]), order=2)
        if not dynamic:
            # Contrôles d'ordre seulement si l'inventaire est complet (aucun champ dynamique inconnu).
            self._field_checks(st, rows, produced)
        return rows, sorted(set(dynamic))

    def _kv_source_checks(self, st, rows, dynamic, kv_eff):
        """Alerte KV_MODE_SOURCE : extractions qui lisent un champ que seul KV_MODE produit (voir fields_for)."""
        if kv_eff in ("none", ""):
            return
        # Autres sources dynamiques (DELIMS sans FIELDS, FORMAT $1::$2…) : le champ peut venir d'elles, on ne conclut pas.
        if any(not d.startswith("KV_MODE=") for d in dynamic):
            return
        explicit = set(r["field"] for r in rows if r["method"] in ("EXTRACT", "REPORT", "INDEXED", "META"))
        uses = {}  # (méthode, clé, transform) -> [champs sources]
        for r in rows:
            if r["method"] not in ("EXTRACT", "REPORT") or not r["sources"]:
                continue
            src = r["sources"][0]
            if src in explicit or src.startswith(("_", "MetaData", "field:")) or src in (
                    "host", "source", "sourcetype", "index"):
                continue
            k = (r["method"], r["where"].get("key", ""))  # une alerte par clé EXTRACT-/REPORT- (transforms regroupés)
            if src not in uses.setdefault(k, []):
                uses[k].append(src)
        for (method, key), srcs in sorted(uses.items()):
            tname = ""
            self.alert("info", "KV_MODE_SOURCE",
                       _("[%s] %s%s lit %s, produit uniquement par l'extraction automatique KV_MODE=%s. Splunk documente "
                         "KV_MODE après EXTRACT/REPORT ; en pratique le champ est disponible (les TA Splunk en dépendent), "
                         "mais le comportement n'est pas documenté. Alternative documentée : EVAL (exécuté après "
                         "KV_MODE). En cas d'extraction vide : tester avec | kv reload=t.")
                       % (st, key, " → [%s]" % tname if tname else "", ", ".join(srcs), kv_eff),
                       [self.st_tech.get(st)], key, st)

    def _field_checks(self, st, rows, produced):
        """Contrôles liés à l'ordre d'exécution à la recherche.

        - EVAL qui lit un champ produit uniquement par un autre EVAL : les EVAL- d'une même stanza
          sont évalués en parallèle (indépendamment), la valeur lue est donc nulle.
        - FIELDALIAS qui lit un champ produit uniquement par EVAL/LOOKUP : les alias passent avant."""
        tech = self.st_tech.get(st)
        eval_only = set(f for f, rs in produced.items() if all(r["method"] == "EVAL" for r in rs))
        lookup_or_eval = set(f for f, rs in produced.items() if all(r["method"] in ("EVAL", "LOOKUP") for r in rs))
        for r in rows:
            if r["method"] == "EVAL":
                bad = [s for s in r["sources"] if s in eval_only and s != r["field"]]  # auto-référence tolérée
                if bad:
                    self.alert("attention", "EVAL_DEPENDANT",
                               _("[%s] EVAL-%s utilise %s, produit uniquement par un autre EVAL : les EVAL- sont "
                                 "évalués indépendamment, la valeur sera nulle.") % (st, r["field"], ", ".join(bad)),
                               [tech], where_str(r["where"]), st)
            if r["method"] == "FIELDALIAS":
                bad = [s for s in r["sources"] if s in lookup_or_eval]
                if bad:
                    self.alert("attention", "ALIAS_APRES_EVAL",
                               _("[%s] FIELDALIAS vers %s depuis %s, produit par EVAL/LOOKUP : les alias sont "
                                 "appliqués avant les EVAL et LOOKUP.") % (st, r["field"], ", ".join(bad)),
                               [tech], where_str(r["where"]), st)

    def _expand_macros(self, q, depth=0):
        """Développe les macros `nom` / `nom(args)` d'une recherche (macros.conf, contexte recherche), pour
        retrouver un sourcetype caché dans une macro d'eventtype. Arguments ignorés ; 5 niveaux au plus."""
        if depth > 5 or "`" not in q:
            return q

        def repl(m):
            name, args = m.group(1), m.group(2)
            stanza = name if args is None else "%s(%d)" % (name, len([x for x in args.split(",")]))
            r = self.cfg.resolve("macros", stanza, "search") or self.cfg.resolve("macros", name, "search")
            return "(%s)" % r["definition"].value if "definition" in r else m.group(0)
        return self._expand_macros(re.sub(r"`([\w:.-]+)(?:\(([^`]*)\))?`", repl, q), depth + 1)

    def cim_for(self, st, source=None):
        """eventtypes -> tags -> datasets CIM (mémorisé par unité : calcul pur, appelé par plusieurs
        vues et tableaux pour un même sourcetype ; voir _cim_for). Retour : copie, modifiable par l'appelant."""
        import copy
        memo = self.__dict__.setdefault("_cim_memo", {})
        if (st, source) not in memo:
            memo[(st, source)] = self._cim_for(st, source)
        return copy.deepcopy(memo[(st, source)])

    # Champs CIM fournis par l'enrichissement Asset & Identity (Enterprise Security), pas par les TA : exclus
    # du calcul de couverture (sinon aucun sourcetype n'atteindrait 100 %).
    CIM_ENRICH_SUFFIXES = ("_bunit", "_category", "_priority", "_requires_av", "_should_timesync", "_should_update")
    CIM_EXCLUDED = ("tag",)

    def cim_coverage(self, st, rows=None, dynamic=None, source=None):
        """Couverture des champs CIM : pour chaque dataset atteint par les tags du sourcetype, champs attendus
        (hors enrichissement ES et « tag »), champs produits par la configuration (EXTRACT, REPORT, KV_MODE
        déclaré, FIELDALIAS, EVAL, LOOKUP, champs indexés) et champs manquants.

        rows / dynamic : résultat de fields_for (recalculé si absent). Les champs produits dynamiquement
        (KV_MODE=auto/json, DELIMS sans FIELDS, FORMAT $1::$2) ne sont pas énumérables : la couverture est
        alors une borne basse, signalée par « dynamic ». Retour : [{model, dataset, expected, present, missing,
        ratio, dynamic}] trié par modèle puis dataset."""
        if rows is None:
            rows, dynamic = self.fields_for(st, source)
        produced = set(r["field"] for r in rows if not r["field"].startswith("("))
        reached = set((d["model"], d["dataset"]) for c in self.cim_for(st, source) for d in c["datasets"])
        out = []
        for model, dsn, req, fields in self.cim:
            if (model, dsn) not in reached:
                continue
            exp = sorted(f for f in fields if f not in self.CIM_EXCLUDED and not f.endswith(self.CIM_ENRICH_SUFFIXES))
            if not exp:
                continue
            present = [f for f in exp if f in produced]
            out.append({"model": model, "dataset": dsn, "expected": exp, "present": present,
                        "missing": [f for f in exp if f not in produced],
                        "ratio": round(100.0 * len(present) / len(exp)), "dynamic": bool(dynamic)})
        return sorted(out, key=lambda x: (x["model"], x["dataset"]))

    def _eventtype_searches(self):
        """{eventtype actif: (recherche avec macros développées, recherche brute, provenance)} — calculé une
        fois par analyse (les eventtypes ne dépendent pas du sourcetype)."""
        if "_et_searches" not in self.__dict__:
            searches = {}
            for et in sorted(self.cfg.all_stanzas("eventtypes")):
                r = self.cfg.resolve("eventtypes", et, "search")
                if "search" not in r:
                    continue
                if "disabled" in r and r["disabled"].value.strip().lower() in ("1", "true"):
                    continue  # eventtype désactivé
                searches[et] = (self._expand_macros(r["search"].value), r["search"].value, where(r["search"]))
            self._et_searches = searches
        return self._et_searches

    def _cim_for(self, st, source=None):
        """eventtypes -> tags -> datasets CIM.

        Recherche les eventtypes dont la recherche cible le sourcetype (ou son rename), lit leurs tags
        activés (tags.conf [eventtype=…]) puis en déduit les datasets CIM dont tous les tags requis
        sont présents. Ajoute aussi les tags posés directement sur [sourcetype=…].
        source : source documentée à part (voir split_sources) ; sont alors retenus aussi les eventtypes qui
        ciblent cette source (sans contrainte de sourcetype, ou avec celle du sourcetype), et retirés ceux qui
        ciblent seulement d'autres sources.
        Retour : [{eventtype, search, where, tags, datasets}]."""
        ets = []  # eventtypes retenus : (nom, recherche, provenance)
        # Noms visés : le sourcetype et son éventuel rename (lu directement : la condition affichée est traduite).
        sr0 = self.cfg.resolve("props", st, "search")
        names = [st] + ([sr0["rename"].value.strip()] if "rename" in sr0 else [])
        searches = self._eventtype_searches()  # eventtype actif -> (recherche développée, brute, provenance)

        def targets_st(q):
            """Vrai si la recherche q vise le sourcetype : sourcetype=x, sourcetype::x, sourcetype IN (…),
            avec motifs * acceptés des deux côtés."""
            vals = [m.group(1) for m in re.finditer(r"sourcetype\s*(?:=|::)\s*\"?([^\s\")]+)\"?", q, re.I)]
            for m in re.finditer(r"sourcetype\s+IN\s*\(([^)]*)\)", q, re.I):
                vals += [v.strip().strip('"') for v in m.group(1).split(",") if v.strip()]
            for v in vals:
                for n in names:
                    if re.fullmatch(re.escape(v).replace("\\*", ".*"), n, re.I) or \
                       re.fullmatch(re.escape(n).replace("\\*", ".*"), v, re.I):
                        return True
            return False
        def source_vals(q):
            """Valeurs de source visées par la recherche q : source=x, source::x, source IN (…)."""
            vals = [m.group(1) for m in re.finditer(r"\bsource\s*(?:=|::)\s*\"?([^\s\")]+)\"?", q, re.I)]
            for m in re.finditer(r"\bsource\s+IN\s*\(([^)]*)\)", q, re.I):
                vals += [v.strip().strip('"') for v in m.group(1).split(",") if v.strip()]
            return vals

        def targets_src(vals):
            return any(re.fullmatch(re.escape(v).replace("\\*", ".*"), source, re.I) for v in vals)

        hits = set(et for et, (q, _raw, _w) in searches.items() if targets_st(q))
        if source is not None:
            for et, (q, _raw, _w) in searches.items():
                vals = source_vals(q)
                if et in hits and vals and not targets_src(vals):
                    hits.discard(et)  # eventtype limité à d'autres sources
                elif et not in hits and vals and targets_src(vals) and \
                        not re.search(r"sourcetype\s*(=|::|\s+IN\b)", q, re.I):
                    hits.add(et)  # eventtype de cette source, sans contrainte de sourcetype
        # Eventtypes imbriqués : « eventtype=X » où X vise déjà le sourcetype (point fixe).
        changed = True
        while changed:
            changed = False
            for et, (q, _raw, _w) in searches.items():  # _raw/_w : ne masquent pas _()
                if et in hits:
                    continue
                if re.search(r"sourcetype\s*(=|::|\s+IN\b)", q, re.I):
                    continue  # contrainte de sourcetype propre, non satisfaite : l'imbrication ne suffit pas
                if source is not None and source_vals(q) and not targets_src(source_vals(q)):
                    continue  # limité à d'autres sources
                refs = re.findall(r"eventtype\s*=\s*\"?([^\s\")]+)\"?", q, re.I)
                if any(any(re.fullmatch(re.escape(x).replace("\\*", ".*"), h) for h in hits) for x in refs):
                    hits.add(et)
                    changed = True
        for et in sorted(hits):
            ets.append((et, searches[et][1], searches[et][2]))
        out = []
        for et, s, w in ets:
            tags = []
            tr = self.cfg.resolve("tags", "eventtype=%s" % et, "search")
            for t, res in tr.items():
                if res.value.strip().lower() == "enabled":
                    tags.append(t)
            datasets = []
            for model, ds, req, fields in self.cim:
                if set(req) <= set(tags):  # tous les tags requis par le dataset sont présents
                    datasets.append({"model": model, "dataset": ds, "tags": req})
            out.append({"eventtype": et, "search": s, "where": w, "tags": sorted(tags), "datasets": datasets})
        # Tags posés directement sur le sourcetype.
        st_tags = []
        tr = self.cfg.resolve("tags", "sourcetype=%s" % st, "search")
        for t, res in tr.items():
            if res.value.strip().lower() == "enabled":
                st_tags.append(t)
        if st_tags:
            datasets = [{"model": m, "dataset": d, "tags": rq} for m, d, rq, f in self.cim if set(rq) <= set(st_tags)]
            out.append({"eventtype": "(sourcetype=%s)" % st, "search": "", "where": {}, "tags": sorted(st_tags),
                        "datasets": datasets})
        # Source documentée à part : tags posés directement sur [source=…].
        if source is not None:
            src_tags = [t for t, res in self.cfg.resolve("tags", "source=%s" % source, "search").items()
                        if res.value.strip().lower() == "enabled"]
            if src_tags:
                datasets = [{"model": m, "dataset": d, "tags": rq} for m, d, rq, f in self.cim if set(rq) <= set(src_tags)]
                out.append({"eventtype": "(source=%s)" % source, "search": "", "where": {}, "tags": sorted(src_tags),
                            "datasets": datasets})
        return out

    # ------------------------------------------------------------------ contrôles globaux
    def _global_checks(self):
        """Contrôles transverses exécutés à la fin de `_scan` ; chaque anomalie devient une alerte.

        Couvre : dossiers ignorés par Splunk, objets non exportés, clés dupliquées ou mal formées,
        regex invalides, transforms introuvables (ou présents seulement sur les HF), directives
        d'indexation ignorées par les indexeurs, RULESET multiples ; puis délègue aux contrôles
        de conflits, d'indexation non rejouée, des relais et des producteurs."""
        cfg = self.cfg
        for name, app in cfg.apps.items():
            if self.is_excluded(name):
                continue
            # Dossiers de configuration autres que default/ et local/ (ex. « local.old ») : non lus.
            for d in app.extra_dirs:
                self.alert("info", "DOSSIER_IGNORE", _("%s/%s n'est pas lu par Splunk (seuls default/ et local/ le sont).")
                           % (name, d), [self.app_tech.get(name, (None,))[0]], "%s/%s" % (name, d))
            # Sans export=system dans metadata/*.meta, les objets ne sont visibles que dans l'app :
            # les extractions de recherche ne s'appliquent pas depuis les autres apps (ex. Search).
            for conf in ("props", "transforms", "eventtypes", "tags"):
                has = any(l.conf(conf) for l in (app.default, app.local))
                if has and not app.exported(conf) and conf in ("props", "transforms", "eventtypes", "tags"):
                    self.alert("attention", "NON_EXPORTE",
                               _("%s : les objets %s ne sont pas exportés (export=system absent). Les extractions de "
                                 "recherche ne s'appliquent que dans l'app elle-même.") % (name, conf),
                               [self.app_tech.get(name, (None,))[0]], "%s/metadata" % name)
            for layer in (app.default, app.local):
                for conf in layer.conf_names():
                    cf = layer.conf(conf)
                    if not cf:
                        continue
                    # Clé déclarée deux fois dans la même stanza du même fichier : la dernière gagne.
                    for st, key, l1, l2 in cf.duplicates:
                        self.alert("attention", "CLE_DUPLIQUEE",
                                   _("Clé %s définie deux fois dans [%s] : la ligne %d écrase la ligne %d.") % (key, st, l2, l1),
                                   self._techs_of_stanza(st, name), "%s/%s.conf" % (layer.label, conf), st)
                    # En-tête de stanza commenté suivi de clés actives : elles restent dans la stanza précédente.
                    for cline, cname, into, kline in cf.commented_stanzas:
                        self.alert("info", "STANZA_COMMENTEE",
                                   _("En-tête [%s] commenté ligne %d : les clés suivantes (dès la ligne %d) restent "
                                     "dans la stanza [%s].") % (cname, cline, kline, into),
                                   self._techs_of_stanza(into, name), "%s/%s.conf l.%d" % (layer.label, conf, cline), into)
                    if conf != "props":
                        continue
                    for st, kv in cf.stanzas.items():
                        for key, e in kv.items():
                            # « # » après la valeur : Splunk ne reconnaît les commentaires qu'en début de ligne.
                            if CS.has_inline_comment(key, e.value):
                                msg = _("[%s] %s : « %s » fait partie de la valeur (un commentaire n'est reconnu "
                                        "qu'en début de ligne).") % (st, key, e.value[CS.inline_comment(e.value):][:60])
                                if key.startswith("EVAL-"):
                                    msg += " " + _("Le champ n'est probablement pas créé (expression invalide).")
                                self.alert("attention", "COMMENTAIRE_EN_LIGNE", msg, self._techs_of_stanza(st, name),
                                           "%s/props.conf [%s] l.%d" % (layer.label, st, e.line), st)
                            # Classe mal formée : « EXTRACT_x » au lieu de « EXTRACT-x », ou préfixe minuscule
                            # (Splunk est sensible à la casse et ignore silencieusement ces clés).
                            m = K.MALFORMED_CLASS_RE.match(key)
                            low = re.match(r"^(extract|report|fieldalias|eval|lookup|transforms|sedcmd)-", key)
                            if (m and m.group(2) != "-" and not key.startswith(("RULESET_DESC",))) or low:
                                self.alert("attention", "CLE_MAL_FORMEE",
                                           _("Clé « %s » ignorée par Splunk (attendu : %s-<classe>).") % (
                                               key, (m.group(1) if m else key.split("-")[0].upper())),
                                           self._techs_of_stanza(st, name),
                                           "%s/props.conf [%s] l.%d" % (layer.label, st, e.line), st)
        # regex invalides
        for cf in cfg.conf_files("transforms"):
            for st, kv in cf.stanzas.items():
                if "REGEX" in kv:
                    err = P.check_regex(kv["REGEX"].value)  # None si valide (ou non testable en Python)
                    if err:
                        self.alert("attention", "REGEX_INVALIDE", _("Regex de [%s] non compilable : %s") % (st, err),
                                   [], "%s/transforms.conf l.%d" % (cf.layer.label, kv["REGEX"].line))
        # références transforms manquantes à l'indexation, conflits de surcharge
        for st, ch in self._index_chains.items():
            tech = [self.st_tech.get(st)] if hasattr(self, "st_tech") else []
            # Transforms absents partout (pas seulement des indexeurs) : Splunk les ignore.
            for t in ch["transforms"] + ch["rulesets"]:
                miss = [a["name"] for a in t["actions"] if a.get("missing") and not a.get("hf_only")]
                if miss:
                    msg = _("[%s] %s référence %d stanza(s) absente(s) de transforms.conf : %s. Splunk les ignore "
                            "(erreur dans splunkd.log).") % (st, t["key"], len(miss), ", ".join(miss))
                    if any(CS.inline_comment(" " + m) >= 0 for m in miss):
                        msg += " " + _("Le « # » fait partie de la valeur : un commentaire n'est reconnu qu'en début de ligne.")
                    self.alert("bloquant", "TRANSFORM_INTROUVABLE", msg, tech, where_str(t["where"]), st)
            # Point d'entrée réel (pas uniquement cible de réécriture) : seule sa chaîne est exécutée.
            is_entry = st not in self.targets or st in self._assigned_by_source or st in self.relay
            if is_entry and ch.get("hf_diff"):
                # Directives d'indexation apportées par un TA HF seulement, donc absentes des indexeurs.
                by_app = {}  # (app, directive fonctionnelle ?) -> [clés]
                for d in ch["hf_diff"]:
                    if d["key"].startswith("RULESET_DESC-") or K.phase_of(d["key"]) != "index":
                        continue
                    # « fonctionnelle » : modifie contenu/métadonnées (vs parsing, sans effet en /event).
                    func = d["key"].startswith(("TRANSFORMS-", "SEDCMD-", "RULESET-"))
                    by_app.setdefault((d["where"]["app"], func), []).append(d["key"])
                for (app, func), keys in sorted(by_app.items()):
                    self.alert("bloquant" if func else "info", "IGNORE_INDEXEURS",
                               _("[%s] %d directive(s) d'indexation viennent de %s, TA déployé uniquement sur les HF : %s. "
                                 "Les flux HEC étant parsés par les indexeurs, %s ; seul un import manuel sur HF les applique.")
                               % (st, len(keys), app, ", ".join(keys[:8]) + (" …" if len(keys) > 8 else ""),
                                  _("elles ne sont pas exécutées") if func
                                  else _("elles ne s'appliquent pas (sans effet en /event)")),
                               tech, "%s (props.conf [%s])" % (app, st), st)
            # Transforms appelés mais définis uniquement dans un TA HF : absents sur les indexeurs.
            for t in ch["transforms"] + ch["rulesets"]:
                miss = [a["name"] for a in t["actions"] if a.get("missing") and a.get("hf_only")]
                if is_entry and miss:
                    apps = sorted(set(x for a in t["actions"] if a.get("hf_only") for x in a["hf_only"]))
                    self.alert("bloquant", "TRANSFORM_ABSENT_INDEXEURS",
                               _("[%s] %s appelle %s, défini(s) uniquement dans %s (HF seulement) : absent(s) des indexeurs "
                                 "qui parsent les flux HEC.") % (st, t["key"], ", ".join(miss), ", ".join(apps)),
                               tech, where_str(t["where"]), st)
            if len(ch["rulesets"]) > 1:
                self.alert("attention", "RULESET_MULTIPLES",
                           _("[%s] porte %d classes RULESET- (%s). La documentation Splunk (Ingest Actions) prévoit "
                             "une seule configuration RULESET par sourcetype.") % (
                               st, len(ch["rulesets"]), ", ".join(r["key"] for r in ch["rulesets"])),
                           tech, where_str(ch["rulesets"][0]["where"]), st)
        self._conflict_checks()  # conflits de précédence entre apps
        self._unreached_index_time_checks()  # directives d'indexation des cibles non rejouées
        self._relay_checks()  # cohérence avec la lookup des relais syslog
        self._producer_checks()  # transforms orphelins, redirections sans TA

    def _producer_checks(self):
        """Alertes sur les producteurs de sourcetype : transforms jamais appelés, et redirections
        vers des sourcetypes qu'aucun TA analysé ne définit (pas d'extractions pour eux)."""
        for info in self.orphan_producers:
            outs = [o for o in info["outputs"] if not o.startswith("$expr:")]
            # Technologie : celle des sourcetypes produits, sinon celle de la 1re app du transform.
            techs = [self.st_tech.get(o) for o in outs if self.st_tech.get(o)] or \
                    [self.app_tech.get(info["apps"][0], (None,))[0]]
            self.alert("info", "TRANSFORM_NON_APPELE",
                       _("[%s] (%s) produit sourcetype=%s mais n'est appelé par aucun props.conf (TRANSFORMS-/RULESET-) : "
                         "sans effet.") % (info["transform"], ", ".join(info["apps"]), ", ".join(outs)),
                       techs, where_str(info["where"]))
        declared = self._declared()
        for st, ch in list(self._index_chains.items()) + list(self._meta_chains.items()):
            # Cibles littérales non déclarées (ni props.conf, ni lookup des relais).
            missing = sorted(set(f["sourcetype"] for f in ch["finals"]
                                 if f["sourcetype"] != st and "$" not in f["sourcetype"] and f["sourcetype"] not in declared))
            if missing:
                self.alert("info", "REDIRECTION_SANS_TA",
                           _("[%s] redirige vers %d sourcetype(s) qu'aucun TA analysé ne définit : %s. Pas de parsing ni "
                             "d'extraction spécifiques, sauf TA présent ailleurs (HF_SH, autre dossier).")
                           % (st, len(missing), ", ".join(missing)),
                           [self.st_tech.get(st)] if self.st_tech.get(st) else [], "", st)

    def _relay_checks(self):
        """Contrôles de cohérence avec la lookup des relais syslog (si elle a été trouvée)."""
        if not self.relay_path:
            return
        name = os.path.basename(self.relay_path)
        # Lignes de la lookup incomplètes (sans sourcetype ou sans index).
        for line, msg in self.relay_anomalies:
            self.alert("attention", "LOOKUP_RELAIS_LIGNE", _("%s ligne %d : %s.") % (name, line, msg), [], name)
        aliases = set()  # sourcetypes renommés à la recherche (calculé mais non utilisé ensuite)
        for st in self.st_stanzas:
            if "rename" in self.cfg.resolve("props", st, "search"):
                aliases.add(st)
        # Sourcetypes envoyés par les relais mais définis par aucun TA (ni stanza exacte, ni stanza à motif).
        for st, idxs in sorted(self.relay.items()):
            # p[8:] retire le préfixe « (?::){0} » (8 caractères) des stanzas à motif.
            if st not in self.st_stanzas and not any(re.match(P.glob_to_regex(p[8:]), st) for p in self.pattern_stanzas):
                n = sum(len(h) for h in idxs.values())  # nombre total d'hôtes
                k, _name = K.tech_from_text(st)  # _name : ne pas masquer la fonction _()
                self.alert("attention", "RELAIS_SANS_TA",
                           _("Le relais envoie sourcetype=%s (%d hôte(s), index %s) mais aucun TA ne le définit : "
                             "pas de parsing ni d'extraction spécifiques.") % (st, n, ", ".join(sorted(idxs))),
                           [k] if k else [], name, st)
        # Règle d'architecture (lookup présente) : sourcetype absent de la lookup syslog et TA non déclaré HF
        # -> il n'arrive que par réécriture. S'il n'est la cible d'aucune redirection connue, il manque soit une
        # ligne dans la lookup, soit la déclaration du TA comme TA HF, soit la redirection (TA non analysé).
        by_tech = {}
        for st in self._index_chains:
            if self.collection_mode(st)[0] != "redirect" or st in self.targets or st in self._assigned_by_source:
                continue
            by_tech.setdefault(self.st_tech.get(st), []).append(st)
        for tech, sts in by_tech.items():
            self.alert("attention", "REECRITURE_SANS_SOURCE",
                       _("Sourcetype(s) absent(s) de %s, dont le TA n'est pas déclaré HF, et vers lesquels aucune "
                         "redirection n'a été trouvée : %s. À vérifier : ligne manquante dans la lookup, TA à déclarer "
                         "« HF seulement », ou redirection portée par un TA non analysé.") % (name, ", ".join(sorted(sts))),
                       [tech], name)

    def indexes_for(self, key):
        """Index attendus par sourcetype final : index par défaut des entrées + réécritures d'index.

        key : clé de technologie, ou document déjà calculé par `technology()`.
        Retour : lignes {sourcetype, index, entree, origine, condition}."""
        t = self.technology(key) if not isinstance(key, dict) else key
        rows = []
        for ch in t["chains"]:
            for f in ch["finals"]:
                for d in ch.get("default_indexes", []):
                    rows.append({"sourcetype": f["sourcetype"], "index": d["index"], "entree": ch["sourcetype"],
                                 "origine": "%s (%d)" % (d["origin"], d["count"]), "condition": _("par défaut")})
                if not ch.get("default_indexes"):
                    rows.append({"sourcetype": f["sourcetype"], "index": _("(inconnu)"), "entree": ch["sourcetype"],
                                 "origine": ch.get("missing_index_reason") or _("lookup relais / inputs HF non fournis"),
                                 "condition": _("par défaut")})
                for it in ch["indexes"]:
                    rows.append({"sourcetype": f["sourcetype"], "index": it["index"], "entree": ch["sourcetype"],
                                 "origine": "TRANSFORMS %s" % it["via"],
                                 "condition": (_("si REGEX %s") % it["condition"]) if it["condition"] else _("toujours")})
        return rows

    def _techs_of_stanza(self, st, app):
        """Technologie(s) à associer à une alerte sur une stanza : celle du sourcetype si connue,
        sinon celle de l'app. Les hasattr protègent les appels faits avant `_assign_technologies`."""
        if hasattr(self, "st_tech") and st in self.st_tech:
            return [self.st_tech[st]]
        return [self.app_tech.get(app, (None,))[0]] if hasattr(self, "app_tech") else []

    def _conflict_checks(self):
        """Attributs définis dans plusieurs apps avec des valeurs différentes.

        Chaque directive est évaluée dans le contexte où Splunk l'utilise : « global » pour l'indexation
        (system/local, tous les local A->Z, tous les default A->Z, system/default), « app/user » pour la
        recherche (apps Z->A, local puis default). Sévérité « attention » si la valeur perdante vient
        d'un TA de surcharge (la surcharge voulue ne s'applique donc pas), sinon « info »."""
        for st in self.st_stanzas:
            for ctx in ("global", "search"):
                r = self.cfg.resolve("props", st, ctx)
                for k, res in r.items():
                    ph = K.phase_of(k)
                    if (ctx == "global" and ph != "index") or (ctx == "search" and ph != "search"):
                        continue  # directive sans effet dans ce contexte
                    # Perdants : autres apps, avec une valeur réellement différente.
                    losers = [e for e in res.overridden if e.layer.app != res.entry.layer.app and e.value != res.value]
                    if not losers:
                        continue
                    win = res.entry.layer
                    loser_custom = [e for e in losers if win.app in self.app_overrides.get(e.layer.app, {})
                                    or self.app_kind.get(e.layer.app) == "overlay"]  # rôle non traduit
                    sev = "attention" if loser_custom else "info"
                    msg = (_("[%s] %s : %s/%s gagne (%s) sur %s. Contexte %s.") % (
                        st, k, win.app, win.kind, _short(res.value),
                        ", ".join("%s/%s (%s)" % (e.layer.app, e.layer.kind, _short(e.value)) for e in losers),
                        _("global (indexation : ordre ASCII croissant, local avant default)") if ctx == "global"
                        else _("app/user (recherche : ordre ASCII décroissant)")))
                    if loser_custom:
                        msg += _(" La surcharge de %s ne s'applique PAS.") % ", ".join(sorted(set(e.layer.app for e in loser_custom)))
                    self.alert(sev, "CONFLIT_PRECEDENCE", msg, [self.st_tech.get(st)], where_str(where(res)), st)

    def _unreached_index_time_checks(self):
        """Cibles de réécriture portant leur propre configuration d'indexation.

        Splunk ne rejoue pas le pipeline d'indexation après une réécriture de sourcetype : le parsing,
        les SEDCMD- et TRANSFORMS- de la cible ne s'appliquent que si des événements arrivent
        directement avec ce sourcetype (relais, attribution par source::)."""
        for tgt, entries in self.targets.items():
            ch = self._index_chains.get(tgt)
            if not ch:
                continue  # cible sans stanza props.conf
            if tgt in self._assigned_by_source or tgt in self.relay:
                continue  # aussi reçue directement : sa configuration sert
            keys = [p["key"] for p in ch["parsing"]] + [s["key"] for s in ch["sedcmd"]] + \
                   [t["key"] for t in ch["transforms"]] + [x["key"] for x in ch["rulesets"]]
            if keys:
                self.alert("attention", "INDEXATION_NON_REJOUEE",
                           _("[%s] est obtenu par réécriture depuis %s. Ses directives d'indexation (%s) ne sont pas "
                             "rejouées après la réécriture : elles ne s'appliquent que si le relais ou un import "
                             "envoie directement sourcetype=%s.") % (tgt, ", ".join(sorted(set(entries))),
                                                                  ", ".join(keys[:8]) + ("…" if len(keys) > 8 else ""), tgt),
                           [self.st_tech.get(tgt)], "", tgt)

    # ------------------------------------------------------------------ restitution
    def technology_list(self):
        """Liste des technologies (triée par nom, sans tenir compte de la casse) :
        [{key, name, apps, sourcetypes}]."""
        out = []
        for key, t in sorted(self.techs.items(), key=lambda kv: kv[1]["name"].lower()):
            out.append({"key": key, "name": t["name"], "apps": t["apps"], "sourcetypes": sorted(t["sourcetypes"])})
        return out

    def technology(self, key):
        """Document complet d'une technologie : apps, entrées, chaînes d'indexation, sourcetypes finaux
        (champs, CIM, chemins d'arrivée), index, inputs HF et alertes associées.

        key : clé de technologie (cf. technology_list). Retour : dict sérialisable (export JSON / Word)."""
        t = self.techs[key]
        sts = sorted(t["sourcetypes"])
        entries = [s for s in sts if self.is_direct(s)[0]]  # sourcetypes reçus directement
        # TA détourneurs (voir _diverts) : leurs transforms et les sourcetypes qu'ils produisent sont retirés
        # des chaînes de cette technologie ; ils sont présentés à part (« diverters »).
        div = t.get("diverters", {})
        div_tf = set()  # (sourcetype source, nom du transform) appelés par un TA détourneur
        for e in entries:
            for tt in (self._index_chains.get(e) or {}).get("transforms", []):
                if tt["where"]["app"] in div and e in div[tt["where"]["app"]]:
                    div_tf |= set((e, a.get("name")) for a in tt["actions"])
        # les cibles atteintes depuis les entrées, même d'une autre technologie
        finals = []
        for e in entries:
            # Entrée sans chaîne (ex. relais sans TA) : elle est son propre final.
            for f in self._index_chains.get(e, {"finals": [{"sourcetype": e}]})["finals"]:
                if (e, f.get("via")) in div_tf:
                    continue  # produit par un TA détourneur : documenté avec sa propre technologie
                if f["sourcetype"] not in finals:
                    finals.append(f["sourcetype"])
        # Sourcetypes de la technologie atteints uniquement par réécriture depuis une autre technologie ;
        # ceux qui ne reçoivent rien (collecte HF sans input actif, ou produits seulement par de tels flux)
        # sont seulement listés comme existants mais non utilisés.
        unused = []
        for s in sts:
            if s not in finals and s not in entries:
                if self.is_used(s) is False:
                    d_, why = self.is_direct(s)
                    unused.append({"sourcetype": s, "apps": sorted(self.st_apps.get(s, [])),
                                   "reason": why if _tag(why) == "unused" else  # étiquette non traduite
                                   _("non utilisé : produit uniquement par des flux non utilisés (%s)") %
                                   ", ".join(sorted(set(self.targets.get(s, []))))})
                    continue
                finals.append(s)
        # sourcetypes « alias » : uniquement un rename à la recherche, sans configuration d'indexation
        aliases = []
        for s in list(finals):
            sr = self.cfg.resolve("props", s, "search")
            ch = self._index_chains.get(s)
            idx_cfg = ch and (ch["parsing"] or ch["sedcmd"] or ch["transforms"] or ch["rulesets"])
            own = [k for k in sr if K.phase_of(k) == "search" and k != "rename"]  # extractions propres
            if "rename" in sr and not idx_cfg and not own:
                aliases.append({"sourcetype": s, "rename": sr["rename"].value.strip(), "where": where(sr["rename"])})
                finals.remove(s)
                if s in entries:
                    entries.remove(s)
        # exclure les entrées « techniques » qui ne servent qu'à rediriger
        # (repérées ici ; elles restent dans entries mais sont marquées redirect_only dans leur chaîne)
        redirect_only = [e for e in entries if all(f["sourcetype"] != e for f in self._index_chains[e]["finals"])]
        apps = []
        for a in t["apps"]:
            app = self.cfg.apps[a]
            declared = self._techs_label(a)
            # TA « externe » : il ne déclare pas cette technologie mais configure certains de ses sourcetypes.
            # Toute modification de ce TA peut changer le comportement de la technologie : on le signale.
            external = [k for k, _n in self.app_techs.get(a, [])] != [key]
            role = self.app_role[a]
            if external:
                role += _(" ; autre TA (technologies du TA : %s) qui configure aussi : %s") % (
                    declared, ", ".join(sorted(s for s in sts if a in self.st_apps.get(s, []))))
            apps.append({"name": a, "label": app.label, "version": app.version, "role": role,
                         "root": app.root_label, "modular_inputs": self._apps_with_inputs.get(a, []),
                         "declared_techs": declared, "external": external})
        # Cibles dynamiques non résolues (contiennent « $ ») : listées à part, sans inventaire de champs.
        dynamic_targets = [s for s in finals if "$" in s]
        finals = [s for s in finals if "$" not in s]
        st_docs = []

        def unit_fields(s, src):
            """Champs, champs dynamiques et correspondance CIM d'une unité (sourcetype ou une de ses sources)."""
            rows, dyn = self.fields_for(s, src)
            cim = self.cim_for(s, src)
            ds = [(d["model"], d["dataset"]) for c in cim for d in c["datasets"]]  # datasets CIM atteints
            # Champ -> datasets CIM (parmi ceux atteints) qui attendent ce champ.
            dsfields = {}
            for model, dsn, req, fields in self.cim:
                if (model, dsn) in ds:
                    for f in fields:
                        dsfields.setdefault(f, []).append("%s.%s" % (model, dsn))
            for r in rows:
                r["cim"] = sorted(set(dsfields.get(r["field"], [])))
            return rows, dyn, cim

        for s in finals:
            rows, dyn, cim = unit_fields(s, None)
            # Sources documentées à part (TA déclarés « distinction par source ») : champs communs + propres.
            sources = []
            for src in self.split_sources(s):
                r2, d2, c2 = unit_fields(s, src)
                sources.append({"source": src, "unit": self.unit_name(s, src), "fields": r2, "dynamic": d2,
                                "cim": c2, "cim_coverage": self.cim_coverage(s, r2, d2, src),
                                "search_stanzas": self.search_stanzas_for(s, src)})
            kv = self.cfg.resolve("props", s, "search").get("KV_MODE")
            st_docs.append({"sourcetype": s, "tech": self.st_tech.get(s), "foreign": self.st_tech.get(s) != key,
                            "from": sorted(set(self.targets.get(s, []))),
                            "kv_mode": kv.value if kv else _("auto (défaut)"), "kv_where": where(kv) if kv else None,
                            "fields": rows, "dynamic": dyn, "cim": cim,
                            "cim_coverage": self.cim_coverage(s, rows, dyn),
                            "collection": self.collection_mode(s)[1],
                            "direct": self.is_direct(s), "paths": self.arrival_paths(s),
                            "search_stanzas": self.search_stanzas_for(s), "sources": sources})
        # entrées situées dans une autre technologie mais qui alimentent nos sourcetypes finaux
        upstream = []
        for f in finals:
            # Seulement pour les sourcetypes finaux de CETTE technologie : un sourcetype d'une autre technologie
            # atteint par réécriture (ex. aws:edison -> linux_secure) n'entraîne pas ses autres sources (ex. le
            # pivot private_linux de zzz_ta_custom_linux), qui ne transportent aucune donnée de cette technologie.
            if f not in t["sourcetypes"] and self.st_tech.get(f) != key:
                continue
            for e in sorted(set(self.targets.get(f, []))):
                if self.is_used(e) is False:
                    continue  # entrée amont non utilisée : n'apporte aucun événement
                if e not in entries and e not in upstream:
                    upstream.append(e)
        # Sourcetypes finaux d'une autre technologie (atteints par réécriture depuis nos entrées) : seuls les
        # chemins issus de cette technologie sont gardés ; les autres sont documentés avec leur technologie.
        mine = set(entries + upstream)
        for d in st_docs:
            if d["foreign"]:
                others = [p for p in d["paths"] if p["entry"] not in mine and p["entry"] != "—"]
                d["paths"] = [p for p in d["paths"] if p["entry"] in mine]
                d["other_paths"] = len(others)  # chemins propres à l'autre technologie, non détaillés ici
        chains = []
        for e in entries + upstream:
            ch = dict(self._chain(e) or {})  # copie superficielle : on ne modifie pas la chaîne partagée
            ch.pop("resolution", None)  # objets Resolution non sérialisables, inutiles au document
            if div and ch:
                # Retrait des transforms des TA détourneurs et des sourcetypes qu'ils produisent.
                ch["transforms"] = [tt for tt in ch["transforms"]
                                    if not (tt["where"]["app"] in div and e in div[tt["where"]["app"]])]
                ch["finals"] = [f for f in ch["finals"] if (e, f.get("via")) not in div_tf]
            mode, mode_label = self.collection_mode(e)
            ch["collection"] = mode_label
            ch["collection_mode"] = mode
            ch["redirect_only"] = e in redirect_only
            ch["assigned_by_source"] = self._assigned_by_source.get(e, [])
            ch["upstream"] = e in upstream
            # Nom de la technologie amont (ou « stanza source/host » pour une stanza source::/host::).
            ch["upstream_tech"] = (self.techs.get(self.st_tech.get(e), {}).get("name") or
                                   ("stanza %s" % e.split("::")[0] if "::" in e else None)) if e in upstream else None
            ch["direct_status"] = self.is_direct(e)[1] if e in entries else ""
            ch["tas"] = self._chain_tas(e, ch)  # TA qui portent réellement cette chaîne (affichés dans le schéma)
            # Raison affichée quand l'index par défaut n'a pas pu être déterminé (vide sinon). Calculée ici,
            # une fois les redirections connues (self.targets n'existe pas encore pendant le calcul des chaînes).
            ch["missing_index_reason"] = self.missing_index_reason(e)
            if e in upstream:
                # entrée pivot d'une autre technologie : ne garder que ce qui concerne nos sourcetypes finaux
                ch["finals_all"] = ch["finals"]
                ch["finals"] = [f for f in ch["finals"] if f["sourcetype"] in finals]
                vias = set(f.get("via") for f in ch["finals"])  # transforms qui produisent nos finaux
                # Réécritures d'index retenues : inconditionnelles, ou dont la regex partage un fragment
                # littéral avec la condition d'une de nos redirections (heuristique de rapprochement).
                toks = set()
                for f in ch["finals"]:
                    toks |= _literal_tokens(f.get("condition"))
                keep = [it for it in ch["indexes"] if not it["condition"] or (toks & _literal_tokens(it["condition"]))]
                ch["indexes_hidden"] = len(ch["indexes"]) - len(keep)
                ch["indexes"] = keep
                keep_idx = set(it["via"] for it in keep)
                ch["relevant_transforms"] = sorted(v for v in vias | keep_idx if v)
            chains.append(ch)
        # TA pivots en amont : définissent l'entrée ou les transforms qui alimentent nos sourcetypes
        known = set(x["name"] for x in apps)
        for ch in chains:
            if not ch.get("upstream"):
                continue
            e = ch["sourcetype"]
            # TA qui appellent (props.conf) ou définissent (transforms.conf) un transform utile à cette technologie,
            # avec les sourcetypes qu'ils produisent. Un TA qui déclare seulement la stanza d'entrée sans participer
            # à la redirection (ex. Splunk_TA_nix pour [syslog] quand un TA Cisco y détecte ses logs) n'est pas pivot.
            by_app = {}
            for tt in ch["transforms"] + ch["rulesets"]:
                for a in tt["actions"]:
                    if a.get("name") in (ch.get("relevant_transforms") or []) and not a.get("missing"):
                        outs_a = [f["sourcetype"] for f in ch["finals"] if f.get("via") == a.get("name")]
                        for an in set([tt["where"]["app"]]) | set(w["app"] for w in a["provenance"].values()):
                            if an in self.cfg.apps:
                                by_app.setdefault(an, set()).update(outs_a)
            if not by_app:
                # Aucun transform identifié : TA qui déclarent la stanza d'entrée (props ou source::/host::).
                pivot_apps = set(self.st_apps.get(e, []))
                if e in self._meta_chains:
                    pivot_apps |= set(l.app for l in self.props_stanzas.get(e, []) if l.app in self.cfg.apps)
                by_app = dict((an, set()) for an in pivot_apps)
            all_outs = set(f["sourcetype"] for f in ch["finals"])
            for an in sorted(by_app):
                outs = ", ".join(sorted(by_app[an] or all_outs))
                if an in known:
                    # App déjà listée : on complète son rôle (une seule mention « pivot »).
                    for x in apps:
                        # « pivot » figure aussi dans les traductions anglaises (test valable dans les deux langues).
                        if x["name"] == an and "pivot" not in x["role"]:
                            x["role"] += _(" ; pivot amont (%s → %s)") % (e, outs)
                    continue
                app = self.cfg.apps[an]
                apps.append({"name": an, "label": app.label, "version": app.version,
                             "role": _("TA pivot amont : redirige %s vers %s") % (e, outs),
                             "root": app.root_label, "modular_inputs": self._apps_with_inputs.get(an, [])})
                known.add(an)
        # Alertes de la technologie : rattachées par clé de techno ou par sourcetype concerné.
        alerts = [a for a in self.alerts if key in a["techs"] or (a["sourcetype"] and a["sourcetype"] in finals + entries)]
        alerts.sort(key=lambda a: (SEV_ORDER[a["severity"]], a["code"], a["message"]))
        # Inputs HF des apps de la technologie, ou qui fixent un de ses sourcetypes.
        kinds = set(k for a in t["apps"] for k in self._apps_with_inputs.get(a, []))
        hf_inputs = [r for r in self.hf_inputs if r["app"] in t["apps"]
                     or (r["sourcetype"] and r["sourcetype"] in sts)
                     or (not r["sourcetype"] and r["type"] in kinds)]
        return {"key": key, "name": t["name"], "description": t["description"], "apps": apps,
                "hf_inputs": hf_inputs, "unused": unused, "relay_lookup": os.path.basename(self.relay_path) if self.relay_path else None,
                # Schéma « Où modifier ? » : TA impliqués par précédence, ligne indexation et ligne recherche.
                "where": self._where_blocks(chains, finals, frozenset(div)),
                # TA d'autres technologies qui peuvent détourner des événements de celle-ci (voir _diverts).
                "diverters": [{"name": a, "label": self.cfg.apps[a].label, "version": self.cfg.apps[a].version,
                               "root": self.cfg.apps[a].root_label, "declared_techs": self._techs_label(a),
                               "redirects": [{"source": src, "targets": tg,
                                              "techs": sorted(set((self.techs.get(self.st_tech.get(x)) or {}).get("name") or x
                                                                  for x in tg))}
                                             for src, tg in sorted(d.items())]}
                              for a, d in sorted(div.items())],
                "aliases": aliases, "entries": entries, "upstream": upstream, "dynamic_targets": dynamic_targets, "finals": finals, "chains": chains, "sourcetypes": st_docs,
                # techs : ensemble -> liste triée sans None (sérialisable)
                "alerts": [dict(a, techs=sorted(x for x in a["techs"] if x)) for a in alerts],
                "cim_source": self.cim_source}


def _literal_tokens(regex):
    """Fragments littéraux (>= 3 caractères) d'une regex, pour rapprocher deux conditions.

    Les métacaractères, classes (\\d, [..]), échappements et ouvertures de groupes spéciaux sont
    remplacés par des espaces, puis on garde les mots d'au moins 3 caractères, en minuscules."""
    if not regex:
        return set()
    r = re.sub(r"\\[dDsSwWbB]|\\.|\[[^\]]*\]|\(\?[:=!<>]+|[*+?{}()^$|.]", " ", regex)
    return set(t.lower() for t in re.findall(r"[A-Za-z0-9_/:-]{3,}", r))


def _short(v, n=60):
    """Valeur abrégée sur une ligne (retours à la ligne -> espaces), tronquée à n caractères avec « … »."""
    v = (v or "").replace("\n", " ")
    return v if len(v) <= n else v[:n - 1] + "…"
