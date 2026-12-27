"""TA de type métrique : détection, documentation et blocs de document.

Un TA déclaré « métrique » (paramètre metric_list de l'app, option --metric-ta du script) n'est plus documenté
dans la documentation des TA pour ses sourcetypes de MÉTRIQUES : ceux-ci sont présentés dans un menu dédié.
Ses sourcetypes d'événements (logs) restent documentés normalement (séparation par sourcetype).

Un sourcetype est reconnu comme métrique si sa configuration d'indexation (contexte global) :
- convertit des logs en métriques (props.conf METRIC-SCHEMA-TRANSFORMS = metric-schema:<nom>) ;
- écrit les champs indexés metric_name ou _value (TRANSFORMS avec WRITE_META, INGEST_EVAL : méthode historique,
  ex. Perfmon du TA Windows) ;
- est envoyé par un input vers un index de type metric (indexes.conf datatype = metric) ;
- ou porte un nom de sourcetype de métriques (statsd, collectd_http, metrics_csv, suffixe _metric / :metric) :
  indice plus faible, signalé comme tel.

Règles Splunk rappelées dans la documentation (Splunk Metrics Manual : « Set up ingest-time log-to-metrics
conversion with configuration files », licence : 150 octets par événement métrique).
"""
import os  # lecture des vues (data/ui/views) pour l'usage à la recherche
import re  # motifs de noms de métriques, recherche des commandes mstats/mcatalog

from . import parsers as P
from . import spl_eval as SE
from .i18n import _

# Sourcetypes natifs de métriques fournis par Splunk.
NATIVE_METRIC_ST = ("statsd", "collectd_http", "metrics_csv")
# Commandes de recherche propres aux métriques.
METRIC_COMMANDS_RE = re.compile(r"\|\s*(mstats|mcatalog|mpreview|msearch|mcollect|meventcollect)\b", re.I)


def overview():
    """Fonctionnement des métriques dans Splunk : une règle par élément (texte traduit)."""
    return [
        _("Une métrique est un point de mesure : un nom (metric_name), un horodatage, une valeur numérique (_value) "
          "et des dimensions (champs descriptifs : host, instance, interface…)."),
        _("Les métriques sont stockées dans un index de type metric (indexes.conf : datatype = metric). Un "
          "événement sans nom de métrique ni valeur numérique n'y est pas indexé."),
        _("Trois façons d'obtenir des métriques : un format natif (HEC /services/collector au format metric, "
          "statsd, collectd, metrics_csv) ; la conversion de logs à l'indexation (log-to-metrics, "
          "METRIC-SCHEMA-TRANSFORMS) ; des champs indexés metric_name et _value écrits par des TRANSFORMS "
          "(méthode historique, ex. Perfmon du TA Windows)."),
        _("Log-to-metrics : props.conf METRIC-SCHEMA-TRANSFORMS = metric-schema:<nom> ; transforms.conf "
          "[metric-schema:<nom>] METRIC-SCHEMA-MEASURES = liste de champs, _ALLNUMS_ (tous les champs numériques) "
          "ou _NUMS_EXCEPT_ <champs> (tous les champs numériques sauf ceux-là)."),
        _("Dimensions : tous les champs qui ne sont pas des mesures, sauf ceux de METRIC-SCHEMA-BLACKLIST-DIMS ; "
          "avec METRIC-SCHEMA-WHITELIST-DIMS, seuls les champs listés."),
        _("Les champs utilisés doivent être indexés : INDEXED_EXTRACTIONS (CSV, JSON…), ou TRANSFORMS avec "
          "WRITE_META = true, ou INGEST_EVAL."),
        _("Nom des métriques : <metric_name>.<champ mesuré> si l'événement porte un champ metric_name (préfixe), "
          "sinon le nom du champ mesuré."),
        _("Tout se passe à l'indexation, sur le tier qui parse le flux (heavy forwarders pour les collectes API, "
          "indexeurs pour le syslog HEC) : la configuration doit y être déployée ; précédence globale "
          "(000_ gagne, zzz_ perd)."),
        _("À la recherche : mstats (agrégations), mcatalog (liste des métriques et dimensions), mpreview / msearch "
          "(points bruts). Les extractions de recherche de props.conf (EXTRACT, REPORT, EVAL…) ne s'appliquent pas "
          "aux données d'un index de métriques."),
        _("Licence : chaque événement métrique compte pour 150 octets, quelle que soit sa taille réelle."),
        _("Un même sourcetype envoyé dans un index d'événements reste un log : extractions de recherche "
          "habituelles, pas de mstats."),
    ]


# ------------------------------------------------------------------------------------------------ détection
def metric_indexes(cfg):
    """Index déclarés dans les indexes.conf lus : {index: (datatype, app)}. datatype « metric » ou « event »."""
    out = {}
    for name in cfg.all_stanzas("indexes"):
        if name in ("default", "volume") or name.startswith("volume:") or name.startswith("provider"):
            continue
        r = cfg.resolve("indexes", name, "global")
        if not r:
            continue
        dt = r["datatype"].value.strip().lower() if "datatype" in r else "event"
        out[name] = (dt, r[list(r)[0]].entry.layer.app)
    return out


def _metric_field_writers(ch):
    """Transforms d'indexation d'une chaîne qui écrivent metric_name ou _value -> [(transform, champ)]."""
    out = []
    for t in (ch or {}).get("transforms", []):
        for a in t["actions"]:
            if a.get("missing"):
                continue
            for f in a.get("fields") or []:
                if f in ("metric_name", "_value") or f.startswith("metric_name:"):
                    out.append((a["name"], f))
    return out


def detect(an):
    """Raisons métriques de chaque sourcetype : {sourcetype: [(force, raison)]}, force « forte » ou « indice »."""
    idx = metric_indexes(an.cfg)
    reasons = {}
    for st in an.st_stanzas:
        rs = []
        r = an.cfg.resolve("props", st, "global")
        if "METRIC-SCHEMA-TRANSFORMS" in r:
            rs.append(("strong", _("conversion log-to-metrics (METRIC-SCHEMA-TRANSFORMS = %s)") %
                       r["METRIC-SCHEMA-TRANSFORMS"].value.strip()))
        writers = _metric_field_writers(an._index_chains.get(st))
        if writers:
            rs.append(("strong", _("champs indexés de métrique écrits à l'indexation : %s") % ", ".join(
                sorted(set("%s (%s)" % (f, tn) for tn, f in writers)))))
        rows, _how = an._inputs_for(st, active_only=False)
        mi = sorted(set(x["index"] for x in rows if idx.get(x.get("index"), ("", ""))[0] == "metric"))
        if mi:
            rs.append(("strong", _("input vers un index de métriques : %s") % ", ".join(mi)))
        low = st.lower()
        if low in NATIVE_METRIC_ST or low.endswith(("_metric", ":metric", "_metrics", ":metrics")) or \
                low.startswith("perfmonmetrics"):
            rs.append(("hint", _("nom de sourcetype de métriques (%s)") % st))
        if rs:
            reasons[st] = rs
    return reasons


def suggestions(an):
    """TA qui ressemblent à des TA métriques : {app: [raisons]} (au moins un sourcetype métrique « fort »,
    ou un indice de nom), pour pré-cocher la case dans l'administration."""
    out = {}
    for st, rs in an.metric_reasons.items():
        for app in an.st_apps.get(st) or []:
            if app == "system" or app not in an.cfg.apps:
                continue
            kinds = set(k for k, _t in rs)
            label = "%s : %s" % (st, rs[0][1])
            if "strong" in kinds or "hint" in kinds:
                lst = out.setdefault(app, [])
                if label not in lst:
                    lst.append(label)
    return out


# ------------------------------------------------------------------------------------------------ documentation
def _schema(an, name):
    """Stanza transforms [metric-schema:<nom>] -> dict (mesures, dimensions, provenance) ou None si introuvable."""
    stanza = name if name.startswith("metric-schema:") else "metric-schema:" + name
    r = an.cfg.resolve("transforms", stanza, "global")
    if not r:
        return None
    where = {"app": r[list(r)[0]].entry.layer.app, "dir": r[list(r)[0]].entry.layer.kind, "conf": "transforms",
             "stanza": stanza, "line": min(v.entry.line for v in r.values()) - 1}
    measures = {}  # nom de clé (METRIC-SCHEMA-MEASURES[-<préfixe>]) -> (mode, champs)
    for k, v in r.items():
        if k.upper().startswith("METRIC-SCHEMA-MEASURES"):
            val = v.value.strip()
            prefix = k[len("METRIC-SCHEMA-MEASURES"):].lstrip("-")
            if val.upper().startswith("_ALLNUMS_"):
                measures[prefix] = ("all", [])
            elif val.upper().startswith("_NUMS_EXCEPT_"):
                measures[prefix] = ("except", [x.strip() for x in val[len("_NUMS_EXCEPT_"):].split(",") if x.strip()])
            else:
                measures[prefix] = ("list", [x.strip() for x in val.split(",") if x.strip()])
    def lst(key):
        """Liste de champs d'une clé de dimensions (vide si absente)."""
        for k, v in r.items():
            if k.upper() == key:
                return [x.strip() for x in v.value.split(",") if x.strip()]
        return []
    return {"name": stanza, "where": where, "measures": measures,
            "blacklist": lst("METRIC-SCHEMA-BLACKLIST-DIMS"), "whitelist": lst("METRIC-SCHEMA-WHITELIST-DIMS"),
            "raw": dict((k, v.value) for k, v in r.items())}


def _metric_name_sources(ch, st=""):
    """Origine du champ metric_name à l'indexation : [{via, valeur, exact}] (INGEST_EVAL ou FORMAT metric_name::…).

    Une expression qui ne dépend que du sourcetype (ex. TA Nix : metric_name = sourcetype) est évaluée : le préfixe
    est alors connu (cpu_metric -> métriques « cpu_metric.<mesure> »)."""
    out = []
    for t in (ch or {}).get("transforms", []):
        for a in t["actions"]:
            if a.get("missing"):
                continue
            if a.get("kind") == "ingest_eval":
                for f, op, expr in a.get("assign") or []:
                    if f == "metric_name":
                        try:
                            lits, exact = SE.result_literals(expr)
                        except SE.Unsupported:
                            lits, exact = [], False
                        if not exact and st:
                            try:
                                refs = set(P.eval_references(expr))
                                if refs <= {"sourcetype"}:
                                    v = SE.eval_expr(expr, {"sourcetype": st})
                                    if isinstance(v, str) and v:
                                        lits, exact = [v], True
                            except SE.Unsupported:
                                pass
                        out.append({"via": a["name"], "value": expr, "literals": lits, "exact": exact})
            elif a.get("kind") == "indexed_field":
                for n, v in P.parse_format(a.get("format") or ""):
                    if n == "metric_name":
                        out.append({"via": a["name"], "value": v + (_(" (REGEX %s)") % a["regex"] if "$" in v else ""),
                                    "literals": [] if "$" in v else [v], "exact": "$" not in v})
    return out


def _indexed_fields(ch, r):
    """Champs indexés disponibles à l'indexation pour un sourcetype : INDEXED_EXTRACTIONS + champs écrits."""
    out = []
    if "INDEXED_EXTRACTIONS" in r:
        out.append(_("(champs de la structure %s)") % r["INDEXED_EXTRACTIONS"].value.strip())
    for t in (ch or {}).get("transforms", []):
        for a in t["actions"]:
            for f in (a.get("fields") or []):
                if f not in out:
                    out.append(f)
    return out


def _escape_re(s):
    """Échappe une chaîne pour un motif regex simple (pour la comparaison déclaré / observé en SPL)."""
    return re.sub(r"([.^$|()\[\]{}*+?\\])", r"\\\1", s)


def doc_for_app(an, app):
    """Documentation d'un TA métrique : {app, label, version, root, hf_only, declared, sourcetypes, names,
    indexes, usage, alerts, overview}. Seuls les sourcetypes métriques du TA sont documentés."""
    a = an.cfg.apps[app]
    idx_types = metric_indexes(an.cfg)
    sts = sorted(st for st in an.metric_reasons if app in (an.st_apps.get(st) or []))
    alerts = []
    st_docs = []
    names = []      # [{metric_name, kind, source, sourcetype}]
    regexes = []    # motifs de comparaison déclaré / observé
    all_indexes = []
    for st in sts:
        r = an.cfg.resolve("props", st, "global", an.tier_exclude(st))
        ch = an._index_chains.get(st) or {}
        mode, mode_label = an.collection_mode(st)
        inputs, how = an._inputs_for(st, active_only=False)
        inp_rows = []
        for x in inputs:
            dt = idx_types.get(x.get("index"))
            inp_rows.append({"stanza": x.get("stanza", ""), "source": x.get("hf", ""), "app": x.get("app", ""),
                             "index": x.get("index", ""), "index_type": dt[0] if dt else "",
                             "interval": x.get("interval", ""), "disabled": an._is_disabled(x),
                             "where": x.get("where", "")})
            if dt and dt[0] != "metric" and not an._is_disabled(x):
                alerts.append(("attention", "METRIC_INDEX_EVENEMENTS",
                               _("[%s] l'input %s envoie dans l'index %s, de type événements : les données y restent "
                                 "des logs, pas des métriques.") % (st, x.get("stanza", ""), x.get("index", ""))))
        default_idx = [d["index"] for d in ch.get("default_indexes", [])]
        rewrites = [{"index": it["index"], "condition": it["condition"] or "", "via": it["via"]}
                    for it in ch.get("indexes", [])]
        st_indexes = sorted(set([x["index"] for x in inp_rows if x["index"] and not x["disabled"]] + default_idx +
                                [x["index"] for x in rewrites if "$" not in x["index"]]))
        for i in st_indexes:
            if i not in all_indexes:
                all_indexes.append(i)
        # Conversion : clés d'indexation utiles, transforms, schémas.
        keys = []
        for k in ("INDEXED_EXTRACTIONS", "FIELD_DELIMITER", "HEADER_FIELD_LINE_NUMBER", "FIELD_NAMES",
                  "METRIC-SCHEMA-TRANSFORMS"):
            if k in r:
                keys.append({"key": k, "value": r[k].value, "where": _where(r[k])})
        steps = []
        for t in ch.get("transforms", []):
            for act in t["actions"]:
                eff = ""
                if act.get("missing"):
                    eff = _("transform introuvable")
                elif act.get("kind") == "ingest_eval":
                    eff = "; ".join("%s %s %s" % (f, op, e) for f, op, e in act.get("assign") or [])
                elif act.get("kind") == "indexed_field":
                    eff = _("champs indexés : %s (FORMAT %s)") % (", ".join(act.get("fields") or []), act.get("format", ""))
                else:
                    eff = ", ".join("%s → %s" % (k_, v_) for k_, v_ in act.get("targets") or []) or act.get("kind", "")
                steps.append({"key": t["key"], "transform": act["name"], "effect": eff, "where": t["where"],
                              "regex": act.get("regex", "") if act.get("conditional") else ""})
        schemas = []
        if "METRIC-SCHEMA-TRANSFORMS" in r:
            for sn in [x.strip() for x in r["METRIC-SCHEMA-TRANSFORMS"].value.split(",") if x.strip()]:
                sc = _schema(an, sn)
                if sc is None:
                    alerts.append(("bloquant", "METRIC_SCHEMA_INTROUVABLE",
                                   _("[%s] METRIC-SCHEMA-TRANSFORMS référence [%s], introuvable dans transforms.conf : "
                                     "aucune métrique n'est produite.") % (st, sn)))
                    continue
                schemas.append(sc)
        indexed = _indexed_fields(ch, r)
        if schemas and not indexed:
            alerts.append(("attention", "METRIC_CHAMPS_NON_INDEXES",
                           _("[%s] conversion log-to-metrics sans champ indexé (ni INDEXED_EXTRACTIONS, ni WRITE_META, "
                             "ni INGEST_EVAL) : les mesures ne seront pas trouvées.") % st))
        mn = _metric_name_sources(ch, st)
        prefix_label = " | ".join(x["value"] for x in mn) if mn else ""
        literal_prefixes = [lit for x in mn for lit in x["literals"]]
        # Noms de métriques déclarés.
        for sc in schemas:
            for pfx_key, (kind, fields) in sorted(sc["measures"].items()):
                if kind == "list":
                    for f in fields:
                        if literal_prefixes:
                            for lp in literal_prefixes:
                                rx = "^%s$" % _escape_re("%s.%s" % (lp, f))
                                names.append({"metric_name": "%s.%s" % (lp, f), "kind": _("nom"), "exact": True, "source": sc["name"],
                                              "sourcetype": st, "match": rx})
                                regexes.append(rx)
                        elif mn:
                            rx = "\\.%s$" % _escape_re(f)
                            names.append({"metric_name": "<%s>.%s" % (prefix_label, f), "kind": _("motif"), "exact": False,
                                          "source": sc["name"], "sourcetype": st, "match": rx})
                            regexes.append(rx)
                        else:
                            rx = "^%s$" % _escape_re(f).replace("\\*", ".*")
                            names.append({"metric_name": f, "kind": _("nom"), "exact": True, "source": sc["name"], "sourcetype": st,
                                          "match": rx})
                            regexes.append(rx)
                else:
                    pat = (_("tous les champs numériques") if kind == "all" else
                           _("tous les champs numériques sauf %s") % ", ".join(fields))
                    pre = ("%s." % literal_prefixes[0]) if len(literal_prefixes) == 1 else (
                        "<%s>." % prefix_label if mn else "")
                    # Regex de comparaison avec les métriques observées : seulement si le préfixe est un littéral unique.
                    rx = ("^%s\\." % _escape_re(literal_prefixes[0])) if len(literal_prefixes) == 1 else ""
                    names.append({"metric_name": pre + "*", "kind": _("motif"), "exact": False, "source": "%s (%s)" % (sc["name"], pat),
                                  "sourcetype": st, "match": rx})
                    if len(literal_prefixes) == 1:
                        regexes.append(rx)
        if not schemas and mn:
            # Méthode historique : metric_name écrit par un transform (ex. Perfmon), _value associé.
            for x in mn:
                ok = bool(x["exact"] and x["literals"])
                rx = "^%s$" % _escape_re(x["literals"][0]) if ok else ""
                names.append({"metric_name": x["literals"][0] if ok else _("valeur extraite : %s") % x["value"],
                              "kind": _("nom") if ok else _("motif"), "exact": ok, "source": x["via"], "sourcetype": st,
                              "match": rx})
                if rx:
                    regexes.append(rx)
        # Clés de recherche déclarées pour ce sourcetype : sans effet sur un index de métriques.
        sr = an.cfg.resolve("props", st, "search")
        ignored = sorted(k for k in sr if k.startswith(("EXTRACT-", "REPORT-", "FIELDALIAS-", "EVAL-", "LOOKUP-")))
        if ignored:
            alerts.append(("info", "METRIC_RECHERCHE_IGNOREE",
                           _("[%s] %d directive(s) de recherche (%s) : sans effet sur les données d'un index de "
                             "métriques interrogé par mstats ; elles ne s'appliquent que si ce sourcetype est envoyé "
                             "dans un index d'événements.") % (st, len(ignored), ", ".join(ignored[:6]) +
                                                              ("…" if len(ignored) > 6 else ""))))
        st_docs.append({"sourcetype": st, "reasons": [t_ for k_, t_ in an.metric_reasons[st]],
                        "strong": any(k_ == "strong" for k_, t_ in an.metric_reasons[st]),
                        "collection": mode_label, "mode": mode, "tier": ch.get("tier", ""),
                        "inputs": inp_rows, "inputs_note": how, "default_indexes": default_idx,
                        "index_rewrites": rewrites, "indexes": st_indexes,
                        "keys": keys, "steps": steps, "schemas": schemas, "indexed_fields": indexed,
                        "metric_name_sources": mn,
                        "where": an._precedence_layers(st, "global", "index", an.tier_exclude(st)),
                        "search_keys_ignored": ignored})
    merged = []  # même métrique (ou motif) produite par plusieurs sourcetypes : une ligne, sourcetypes listés
    for n in names:
        for m in merged:
            if m["metric_name"] == n["metric_name"] and m["source"] == n["source"]:
                if n["sourcetype"] not in m["sourcetype"].split(", "):
                    m["sourcetype"] += ", " + n["sourcetype"]
                break
        else:
            merged.append(dict(n))
    names = merged
    usage = _usage(an, names, all_indexes)
    idx_info = [{"index": i, "type": idx_types[i][0] if i in idx_types else "",
                 "defined_in": idx_types[i][1] if i in idx_types else ""} for i in all_indexes]
    return {"app": app, "label": a.label, "version": a.version, "root": a.root_label, "hf_only": app in an.hf_only,
            "declared": app in an.metric_apps, "sourcetypes": st_docs, "names": names,
            "observe_regex": "|".join(sorted(set(regexes))), "indexes": idx_info, "usage": usage,
            "alerts": [{"severity": s, "code": c, "message": m} for s, c, m in alerts],
            "overview": overview()}


def _where(res):
    """Provenance structurée d'une Resolution."""
    e = res.entry
    return {"app": e.layer.app, "dir": e.layer.kind, "conf": res._conf, "stanza": res.stanza, "key": res.key,
            "line": e.line}


def _usage(an, names, indexes):
    """Recherches, macros et vues qui utilisent les commandes de métriques (mstats, mcatalog…) et citent un
    nom de métrique ou un index de ce TA. Retour : [{type, app, name, commands, matches}]."""
    tokens = set()
    for n in names:
        base = n["metric_name"].split("<")[0].rstrip(".*")
        if base and len(base) >= 3:
            tokens.add(base)
        tail = n["metric_name"].rsplit(".", 1)[-1]
        if tail and tail != "*" and len(tail) >= 4:
            tokens.add(tail)
    tokens |= set(i for i in indexes if i)
    out = []

    def check(kind, app, name, text):
        cmds = sorted(set(m.lower() for m in METRIC_COMMANDS_RE.findall(text or "")))
        if not cmds:
            return
        hits = sorted(t for t in tokens if re.search(r"(?<![\w.])%s(?![\w])" % re.escape(t), text))
        if hits:
            out.append({"type": kind, "app": app, "name": name, "commands": cmds, "matches": hits[:10]})

    for name, layers in an.cfg.all_stanzas("savedsearches").items():
        r = an.cfg.resolve("savedsearches", name, "search")
        if "search" in r:
            check(_("recherche planifiée"), r["search"].entry.layer.app, name, r["search"].value)
    for name in an.cfg.all_stanzas("macros"):
        r = an.cfg.resolve("macros", name, "search")
        if "definition" in r:
            check(_("macro"), r["definition"].entry.layer.app, name, r["definition"].value)
    for n, app in an.cfg.apps.items():
        for d in ("default", "local"):
            vdir = os.path.join(app.path, d, "data", "ui", "views")
            if not os.path.isdir(vdir):
                continue
            for f in sorted(os.listdir(vdir)):
                if f.endswith((".xml", ".json")):
                    try:
                        with open(os.path.join(vdir, f), "rb") as fh:
                            check(_("tableau de bord"), n, "%s (%s)" % (f.rsplit(".", 1)[0], d),
                                  fh.read().decode("utf-8", "replace"))
                    except OSError:
                        pass
    return out


# ------------------------------------------------------------------------------------------------ document
SEV_FR = {"bloquant": "Bloquant", "attention": "Attention", "info": "Info"}


def _wl(w):
    """Provenance courte « app/dir/conf.conf [stanza] l.N »."""
    if not w:
        return ""
    return "%s/%s/%s.conf [%s] l.%s" % (w.get("app", ""), w.get("dir", ""), w.get("conf", ""), w.get("stanza", ""),
                                       w.get("line", ""))


def build_blocks(doc, source_label="", generated=None, with_overview=True):
    """Blocs du document d'un TA métrique (mêmes types que document.build : title, h1, p, bullets, table…)."""
    import datetime
    generated = generated or datetime.datetime.now().strftime(_("%d/%m/%Y %H:%M"))
    b = []
    add = b.append
    add(("title", _("%s — métriques") % doc["app"]))
    add(("subtitle", _("TA de type métrique — documentation générée automatiquement")))
    add(("meta", [(_("Généré le"), generated), (_("Source de configuration"), source_label or "—"),
                  (_("TA"), "%s (%s)" % (doc["app"], doc["label"] or "—")), (_("Version"), doc["version"] or "—"),
                  (_("Déployé"), _("heavy forwarders seulement") if doc["hf_only"] else _("HF et indexeurs")),
                  (_("Sourcetypes de métriques"), str(len(doc["sourcetypes"])))]))
    if with_overview:
        add(("h1", _("Fonctionnement des métriques dans Splunk")))
        add(("bullets", doc["overview"]))
    add(("h1", _("1. Collecte et index de métriques")))
    if not doc["sourcetypes"]:
        add(("p", _("Aucun sourcetype de métriques détecté dans ce TA.")))
    rows = []
    for s in doc["sourcetypes"]:
        if not s["inputs"]:
            rows.append([s["sourcetype"], s["collection"], "—", ", ".join(s["indexes"]) or "—", "—", "—"])
        for x in s["inputs"]:
            rows.append([s["sourcetype"], s["collection"], x["stanza"] + (_(" (désactivé)") if x["disabled"] else ""),
                         x["index"] or "—", x["index_type"] or _("inconnu"), x["interval"] or "—"])
    if rows:
        add(("table", [_("Sourcetype"), _("Collecte"), _("Input"), _("Index"), _("Type d'index"), _("Intervalle")],
             rows, [2600, 3000, 3600, 2200, 1700, 1300]))
    if doc["indexes"]:
        add(("h2", _("Index")))
        add(("table", [_("Index"), _("Type (indexes.conf)"), _("Défini dans")],
             [[i["index"], i["type"] or _("inconnu (indexes.conf non lu)"), i["defined_in"] or "—"] for i in doc["indexes"]],
             [4000, 4000, 6398]))
    add(("h1", _("2. Conversion en métriques (indexation)")))
    for s in doc["sourcetypes"]:
        add(("h2", s["sourcetype"]))
        add(("p", _("Détecté comme métrique : %s") % " ; ".join(s["reasons"])))
        add(("p", _("Traité sur : %s") % (s["tier"] or "—")))
        if s["where"]:
            add(("p", _("Où modifier ? (de gauche à droite, du moins au plus prioritaire ; le dernier s'applique) : %s")
                 % " → ".join("%s (%s)%s" % (x["app"], x["dir"], " ★" if i == len(s["where"]) - 1 else "")
                              for i, x in enumerate(s["where"]))))
        if s["keys"]:
            add(("table", [_("Directive"), _("Valeur"), _("Défini dans")],
                 [[k["key"], k["value"], _wl(k["where"])] for k in s["keys"]], [3600, 5400, 5398]))
        if s["steps"]:
            add(("h3", _("Transforms d'indexation, dans l'ordre")))
            add(("table", [_("Clé"), _("Transform"), _("Effet"), _("Condition")],
                 [[x["key"], x["transform"], x["effect"], x["regex"] and _("si REGEX %s") % x["regex"] or _("toujours")]
                  for x in s["steps"]], [3200, 3000, 5400, 2798]))
        for sc in s["schemas"]:
            add(("h3", _("Schéma %s (%s)") % (sc["name"], _wl(sc["where"]))))
            rows = []
            for pk, (kind, fields) in sorted(sc["measures"].items()):
                lbl = "METRIC-SCHEMA-MEASURES" + ("-" + pk if pk else "")
                val = {"all": _("tous les champs numériques (_ALLNUMS_)"),
                       "except": _("tous les champs numériques sauf : %s") % ", ".join(fields),
                       "list": ", ".join(fields)}[kind]
                rows.append([lbl, val])
            if sc["blacklist"]:
                rows.append(["METRIC-SCHEMA-BLACKLIST-DIMS", ", ".join(sc["blacklist"])])
            if sc["whitelist"]:
                rows.append(["METRIC-SCHEMA-WHITELIST-DIMS", ", ".join(sc["whitelist"])])
            add(("table", [_("Paramètre"), _("Valeur")], rows, [4200, 10198]))
        if s["metric_name_sources"]:
            add(("p", _("Préfixe metric_name : %s") % " | ".join(
                ("%s (= %s, %s)" % (x["literals"][0], x["value"], x["via"]) if x["exact"] and x["literals"] and
                 x["literals"][0] != x["value"].strip('"') else "%s (%s)" % (x["value"], x["via"]))
                for x in s["metric_name_sources"])))
        if s["indexed_fields"]:
            add(("p", _("Champs indexés disponibles pour les mesures et dimensions : %s") % ", ".join(s["indexed_fields"])))
    add(("h1", _("3. Métriques et dimensions")))
    if doc["names"]:
        add(("table", [_("Métrique (metric_name)"), _("Type"), _("Origine"), _("Sourcetype")],
             [[n["metric_name"], n["kind"], n["source"], n["sourcetype"]] for n in doc["names"]],
             [4600, 1300, 5000, 3498]))
    else:
        add(("p", _("Noms de métriques non déterminables depuis la configuration (format natif ou valeur calculée).")))
    dims = []
    for s in doc["sourcetypes"]:
        for sc in s["schemas"]:
            if sc["whitelist"]:
                dims.append([s["sourcetype"], _("uniquement : %s") % ", ".join(sc["whitelist"])])
            else:
                dims.append([s["sourcetype"], _("tous les champs non mesurés") +
                             (_(" sauf %s") % ", ".join(sc["blacklist"]) if sc["blacklist"] else "")])
    if dims:
        add(("h2", _("Dimensions")))
        add(("table", [_("Sourcetype"), _("Dimensions")], dims, [4000, 10398]))
    add(("h1", _("4. Usage à la recherche")))
    if doc["usage"]:
        add(("table", [_("Type"), _("App"), _("Nom"), _("Commandes"), _("Références")],
             [[u["type"], u["app"], u["name"], ", ".join(u["commands"]), ", ".join(u["matches"])] for u in doc["usage"]],
             [1800, 2600, 4000, 2000, 3998]))
    else:
        add(("p", _("Aucune recherche planifiée, macro ou vue n'utilise mstats / mcatalog sur ces métriques.")))
    ign = [[s["sourcetype"], ", ".join(s["search_keys_ignored"])] for s in doc["sourcetypes"] if s["search_keys_ignored"]]
    if ign:
        add(("h2", _("Directives de recherche sans effet sur un index de métriques")))
        add(("table", [_("Sourcetype"), _("Directives")], ign, [4000, 10398]))
    add(("h1", _("5. Alertes")))
    if doc["alerts"]:
        add(("table", [_("Sévérité"), _("Contrôle"), _("Constat")],
             [[_(SEV_FR[a["severity"]]), a["code"], a["message"]] for a in doc["alerts"]], [1300, 3200, 9898], "alerts"))
    else:
        add(("p", _("Aucune anomalie détectée.")))
    return b
