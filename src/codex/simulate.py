"""Exploration d'un sourcetype et testeur de log d'exemple.

Deux services, construits sur l'analyse déjà faite par l'Analyzer (analyze.py) :

- explain(an, st, field) : comment un log de ce sourcetype est traité (entrées, indexation, stanzas de
  recherche) et, pour chaque champ, toutes ses déclarations dans l'ORDRE D'EXÉCUTION de Splunk, avec ce
  que devient chacune (appliquée, ignorée car le champ existe déjà, écrasée ensuite, perdante à la
  précédence…) et la déclaration finalement retenue.

- test_event(an, st, raw, host, source) : rejoue un log d'exemple dans la configuration lue : indexation
  (SEDCMD, TRANSFORMS : sourcetype, index, filtrage, réécriture de _raw, champs indexés, INGEST_EVAL), puis
  recherche (EXTRACT, REPORT, KV_MODE, FIELDALIAS, EVAL, LOOKUP) sur le sourcetype obtenu. Chaque étape est
  tracée : valeur trouvée, ignorée, écrasée, et déclaration qui a produit la valeur finale de chaque champ.

Règles Splunk appliquées (documentation Splunk « The sequence of search-time operations », props.conf,
transforms.conf) :
- recherche : EXTRACT -> REPORT -> KV_MODE -> FIELDALIAS -> EVAL -> LOOKUP ; dans chaque famille, les classes
  (EXTRACT-<classe>…) sont traitées dans l'ordre lexicographique ASCII de leur nom ;
- une même clé (ex. EXTRACT-user) définie par plusieurs TA : un seul gagne (précédence), les autres sont ignorés ;
- deux extractions regex différentes qui produisent le même champ : la valeur déjà extraite est gardée et la
  nouvelle est ignorée, sauf MV_ADD = true (transforms) qui ajoute une valeur (champ multivalué) ;
- FIELDALIAS « AS » écrase le champ cible, « ASNEW » ne le remplit que s'il est vide ;
- EVAL- : expressions calculées en parallèle, qui écrasent le champ (un résultat nul le supprime) ;
- LOOKUP OUTPUT écrase les champs de sortie si une ligne correspond, OUTPUTNEW ne remplit que les champs vides ;
- même clé dans plusieurs stanzas : source:: l'emporte sur host::, qui l'emporte sur le sourcetype.

Limites (indiquées dans les résultats) : regex PCRE convertie pour Python (approximation pour quelques
constructions), fonctions eval non prises en charge signalées « non évaluée », lookups KV store / scripts /
temporelles non simulées, KV_MODE=xml/multi non simulés.
"""
import csv       # lecture des lookups fichier
import fnmatch   # match_type WILDCARD des lookups
import ipaddress  # match_type CIDR des lookups
import json      # KV_MODE=json
import os        # chemins des fichiers de lookup
import re        # moteur de regex (après conversion PCRE -> Python)
import warnings  # avertissements de compilation regex masqués

from . import parsers as P
from . import spl_eval as E
from .i18n import _

# Ordre des familles de directives à la recherche (rang affiché dans l'exploration).
SEARCH_FAMILIES = ["EXTRACT-", "REPORT-", "KV_MODE", "FIELDALIAS-", "EVAL-", "LOOKUP-"]
# Champs par défaut toujours présents sur un événement.
DEFAULT_FIELDS = ("host", "source", "sourcetype", "index")


# ---------------------------------------------------------------------------------------------- regex
def pyregex(regex):
    """Convertit une regex PCRE (Splunk) en regex Python compilée.

    Retour : (motif compilé ou None, message d'erreur ou « », {nom Python: nom du champ}). Les groupes
    nommés en double (autorisés par Splunk) sont renommés nom__2, nom__3 … et ramenés à leur nom d'origine
    par la table de correspondance."""
    r = P.pcre_to_python(regex or "")
    r = r.replace("\\h", "[ \\t]").replace("\\H", "[^ \\t]").replace("\\R", "(?:\\r\\n|\\n|\\r)")
    r = re.sub(r"\(\?>", "(?:", r)                       # groupe atomique -> groupe simple (approximation)
    r = re.sub(r"(?<!\\)([*+?}])\+", r"\1", r)           # quantificateur possessif -> gourmand (approximation)
    flags = ""
    m = re.match(r"^\(\?([imsx]+)\)", r)
    if m:
        flags, r = m.group(1), r[m.end():]
    # Options au milieu du motif ((?i) …) : remontées en tête (Python l'exige).
    for f in re.findall(r"\(\?([imsx]+)\)", r):
        flags += f
    r = re.sub(r"\(\?[imsx]+\)", "", r)
    names = {}
    counter = {}

    def rename(mo):
        n = mo.group(1)
        counter[n] = counter.get(n, 0) + 1
        py = n if counter[n] == 1 else "%s__%d" % (n, counter[n])
        names[py] = n
        return "(?P<%s>" % py
    r = re.sub(r"\(\?P<([A-Za-z_]\w*)>", rename, r)
    if flags:
        r = "(?%s)" % "".join(sorted(set(flags))) + r
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return re.compile(r), "", names
    except re.error as e:
        return None, str(e), names


def _groups(m, names):
    """Valeurs des groupes nommés d'une correspondance, ramenés à leur nom de champ (premier non vide)."""
    out = {}
    for py, val in m.groupdict().items():
        n = names.get(py, py)
        if val is not None and n not in out:
            out[n] = val
    return out


def _subst(template, m):
    """Remplace $0..$9 d'un FORMAT par les groupes de la correspondance (groupe absent -> chaîne vide)."""
    def rep(mo):
        i = int(mo.group(1))
        try:
            return m.group(i) or ""
        except (IndexError, re.error):
            return ""
    return re.sub(r"\$(\d)", rep, template or "")


def clean_key(k):
    """CLEAN_KEYS (défaut Splunk) : caractères non alphanumériques -> « _ », retrait des « _ » et chiffres de tête."""
    k = re.sub(r"[^A-Za-z0-9_]", "_", k or "")
    return re.sub(r"^[_0-9]+", "", k)


def _val_str(v):
    """Valeur d'un champ en texte (multivalué : valeurs séparées par « | »)."""
    if v is None:
        return ""
    if isinstance(v, list):
        return " | ".join(E._str(x) or "" for x in v)
    return E._str(v)


def _w(where):
    """Provenance courte « app/dir/conf.conf l.N »."""
    if not where:
        return ""
    return "%s/%s/%s.conf [%s] l.%s" % (where.get("app", ""), where.get("dir", ""), where.get("conf", ""),
                                       where.get("stanza", ""), where.get("line", ""))


def _where_of(res):
    """Provenance structurée d'une Resolution (mêmes clés que analyze.where)."""
    e = res.entry
    return {"app": e.layer.app, "dir": e.layer.kind, "conf": res._conf, "stanza": res.stanza, "key": res.key,
            "line": e.line}


def _losers(res):
    """Valeurs perdantes à la précédence pour une Resolution : [{app, dir, line, value}]."""
    return [{"app": e.layer.app, "dir": e.layer.kind, "line": e.line, "value": e.value} for e in res.overridden]


# ------------------------------------------------------------------------------------ liste et stanzas
def sourcetype_list(an, include_native=False):
    """Sourcetypes proposés dans le sélecteur de l'explorateur.

    Sources (réunion) :
    - stanzas [nom] des props.conf (toutes apps et etc/system ; hors [default], source::, host::, rule::,
      delayedrule:: et stanzas à motif) ;
    - sourcetypes de la lookup des relais syslog ;
    - sourcetypes fixés par un input ACTIF (inputs.conf des TA, export des inputs des HF) ;
    - cibles de redirection (FORMAT = sourcetype::xxx, valeurs renvoyées par INGEST_EVAL), hors cibles dynamiques.
    Un sourcetype « natif » (stanza seulement dans etc/system ou dans une app exclue de l'analyse, ex. learned)
    qu'aucune entrée n'utilise (ni relais, ni input, ni redirection) est masqué, sauf include_native=True.
    Retour : (liste [{sourcetype, tech, tech_key, roles, apps, origins, native, sources}], nombre de sourcetypes
    natifs masqués) ; sources : sources documentées à part (voir Analyzer.split_sources)."""
    inputs = {}  # sourcetype -> ["app [stanza]" ou "HF [stanza]"] des inputs actifs
    for r in an.hf_inputs:
        st = (r.get("sourcetype") or "").strip()
        if st and not an._is_disabled(r):
            src = r["app"] if (r.get("hf") or "").startswith("inputs.conf") else r.get("hf") or r.get("app")
            inputs.setdefault(st, []).append("%s [%s]" % (src, r.get("stanza", "")))
    names = set(an.st_stanzas) | set(an.relay) | set(an.targets) | set(inputs)
    out = []
    hidden = 0
    for st in sorted(names, key=lambda s: s.lower()):
        if "$" in st:
            continue  # cible dynamique non résolue (valeur calculée à l'exécution)
        layer_apps = sorted(set(l.app for l in an.st_stanzas.get(st, [])))
        ta_apps = [x for x in layer_apps if x != "system" and x in an.cfg.apps and not an.is_excluded(x)]
        native_apps = [x for x in layer_apps if x not in ta_apps]
        sources = sorted(set(an.targets.get(st, [])))
        origins = []
        if ta_apps:
            origins.append(_("props.conf : %s") % ", ".join(ta_apps))
        if st in an.relay:
            origins.append(_("lookup des relais"))
        if st in inputs:
            origins.append(_("input : %s") % ", ".join(sorted(set(inputs[st]))[:3]))
        if sources:
            origins.append(_("réécriture depuis %s") % ", ".join(sources[:3]))
        native = not origins
        if native_apps:
            origins.append(_("props.conf natif Splunk : %s") % ", ".join(
                "etc/system" if x == "system" else x for x in native_apps))
        if native and not include_native:
            hidden += 1
            continue
        roles = []
        if an.is_direct(st)[0] or st in inputs:
            roles.append(_("entrée"))
        if sources:
            roles.append(_("produit par réécriture"))
        ch = an._index_chains.get(st)
        if ch and any(f["sourcetype"] != st for f in ch["finals"]):
            roles.append(_("redirige"))
        tkey = an.st_tech.get(st) or ""
        tech = an.techs.get(tkey, {}).get("name") or ""
        out.append({"sourcetype": st, "tech": tech, "tech_key": tkey if tech else "", "roles": roles,
                    "apps": sorted(an.st_apps.get(st) or []), "origins": origins, "native": native,
                    "sources": an.split_sources(st)})
    return out, hidden


def _merged_search_props(an, st, host=None, source=None, static=False, unit_source=None):
    """Directives de recherche applicables à un événement de sourcetype `st`, fusionnées entre stanzas.

    Stanzas : sourcetype, rename, stanzas à motif, host:: et source:: (celles qui correspondent à host /
    source s'ils sont fournis ; en mode static, celles retenues par l'analyse, marquées conditionnelles).
    Même clé dans plusieurs stanzas : source:: > host:: > sourcetype (la plus prioritaire gagne).
    unit_source : en mode static, source documentée à part (voir Analyzer.split_sources).
    Retour : (clés {clé: {res, stanza, condition, losers_stanza}}, [stanzas retenues], [notes])."""
    stanzas = []  # (stanza, condition, rang de priorité)
    notes = []
    sr = an.cfg.resolve("props", st, "search")
    stanzas.append((st, "", 0))
    if "rename" in sr:
        stanzas.append((sr["rename"].value.strip(), _("rename de %s") % st, 0))
    for pst in an.pattern_stanzas:
        pat = pst[len("(?::){0}"):]
        if re.match(P.glob_to_regex(pat), st):
            stanzas.append((pst, _("stanza à motif"), 0))
    if static:
        for s, cond in an.search_stanzas_for(st, unit_source):
            if s.startswith("host::"):
                stanzas.append((s, cond, 1))
            elif s.startswith("source::"):
                stanzas.append((s, cond, 2))
    else:
        for hst in sorted(an.host_stanzas):
            if host and re.match(P.glob_to_regex(hst[6:]), host, re.I):
                stanzas.append((hst, _("host correspond à %s") % hst[6:], 1))
        for sst in sorted(an.source_stanzas):
            if source and re.match(P.glob_to_regex(sst[8:]), source):
                stanzas.append((sst, _("source correspond à %s") % sst[8:], 2))
        if not host:
            notes.append(_("host non fourni : les stanzas [host::…] ne sont pas appliquées."))
        if not source:
            notes.append(_("source non fournie : les stanzas [source::…] ne sont pas appliquées."))
    keys = {}
    for s, cond, prio in stanzas:
        r = an.cfg.resolve("props", s, "search")
        for k, res in r.items():
            if not (k.startswith(("EXTRACT-", "REPORT-", "FIELDALIAS-", "EVAL-", "LOOKUP-")) or k in (
                    "KV_MODE", "AUTO_KV_JSON")):
                continue
            if k == "KV_MODE" and s != st:
                continue  # KV_MODE ne compte que sur la stanza du sourcetype
            cur = keys.get(k)
            item = {"res": res, "stanza": s, "condition": cond, "prio": prio, "lost_to": []}
            if cur is None:
                keys[k] = item
            elif prio > cur["prio"]:
                item["lost_to"] = cur["lost_to"] + [cur]
                keys[k] = item
            else:
                cur["lost_to"].append(item)
    return keys, [(s, c) for s, c, p in stanzas], notes


def _ordered_keys(keys):
    """Clés de recherche dans l'ordre d'exécution Splunk : famille, puis nom de classe (ASCII)."""
    out = []
    for fam in SEARCH_FAMILIES:
        if fam == "KV_MODE":
            out.append("KV_MODE")
            continue
        out += sorted((k for k in keys if k.startswith(fam)), key=lambda k: k[len(fam):])
    return out


# ------------------------------------------------------------------------------------------- explain
def explain(an, st, field=None, source=None):
    """Traitement d'un sourcetype et déclarations de chaque champ dans l'ordre d'exécution.

    st peut aussi être une unité « sourcetype [source::valeur] » (voir Analyzer.unit_name), ou la source être
    passée dans source : seules s'appliquent alors les stanzas communes et celles de cette source.

    Retour : {sourcetype, tech, known, processing {roles, paths, entries, search_stanzas, outputs},
    steps [{step, phase, method, key, stanza, condition, where, config, fields, losers}],
    fields [{field, decls [{step, method, key, where, config, status, retained, lost}], retained_step}],
    field (filtre demandé), rules [textes]}."""
    st, src2 = an.parse_unit(st)
    source = source or src2
    if source and source not in an.split_sources(st):
        source = None  # source non documentée à part : explication du sourcetype complet
    in_inputs = [r for r in an.hf_inputs if (r.get("sourcetype") or "").strip() == st and not an._is_disabled(r)]
    known = st in an.st_stanzas or st in an.relay or st in an.targets or bool(in_inputs)
    tech = an.techs.get(an.st_tech.get(st), {}).get("name") or ""
    proc = _processing(an, st)
    for r in in_inputs:
        proc["roles"].append(_("fixé par l'input %s [%s] (index %s)") % (
            r["app"] if (r.get("hf") or "").startswith("inputs.conf") else r.get("hf"), r.get("stanza", ""), r.get("index", "")))
    steps = []
    decl = {}  # champ -> [déclarations]

    def add_decl(f, step, status, retained_kind, lost=False, transform=None):
        """retained_kind : « set » (impose sa valeur), « first » (si le champ est vide), « new »
        (seulement si vide), « add » (ajoute une valeur). Plusieurs transforms d'un même REPORT qui produisent
        le même champ sont regroupés dans une seule déclaration (ils s'exécutent dans l'ordre de la liste)."""
        lst = decl.setdefault(f, [])
        if transform and lst and lst[-1]["step"] == step["step"]:
            lst[-1]["transforms"].append(transform)
            return
        lst.append({"step": step["step"], "method": step["method"], "key": step["key"],
                    "stanza": step["stanza"], "condition": step["condition"],
                    "where": step["where"], "config": step["config"], "status": status,
                    "kind": retained_kind, "lost": lost, "retained": False,
                    "transforms": [transform] if transform else []})

    n = 0
    # 1) Indexation : champs indexés / métadonnées produits par les chaînes qui mènent à st.
    rows, _dyn = an.fields_for(st, source)
    for r in rows:
        if r["phase"] != "index":
            continue
        n += 1
        step = {"step": n, "phase": "index", "method": r["method"], "key": r["where"].get("key") or r["config"].split(" :")[0],
                "stanza": r["stanza"], "condition": r["condition"] or r["note"], "where": r["where"],
                "config": r["config"], "fields": [r["field"]], "losers": []}
        steps.append(step)
        add_decl(r["field"], step, _("fixé à l'indexation") + (" (%s)" % r["condition"] if r["condition"] else ""),
                 "set")
    # 2) Recherche : directives fusionnées, dans l'ordre d'exécution.
    keys, stanzas, _notes = _merged_search_props(an, st, static=True, unit_source=source)
    for k in _ordered_keys(keys):
        if k not in keys and k != "KV_MODE":
            continue
        item = keys.get(k)
        res = item["res"] if item else None
        losers = []
        if res is not None:
            losers = [dict(x, stanza=item["stanza"]) for x in _losers(res)]
            for it in item["lost_to"]:
                losers.append({"app": it["res"].entry.layer.app, "dir": it["res"].entry.layer.kind,
                               "line": it["res"].entry.line, "value": it["res"].value, "stanza": it["stanza"]})
        n += 1
        base = {"step": n, "phase": "search", "key": k, "stanza": item["stanza"] if item else st,
                "condition": item["condition"] if item else "", "where": _where_of(res) if res else
                {"app": _("(défaut Splunk)"), "dir": "", "conf": "props", "stanza": "default", "key": "KV_MODE", "line": "-"},
                "config": res.value if res else "auto", "fields": [], "losers": losers}
        if k == "KV_MODE":
            mode = (res.value.strip().lower() if res else "auto")
            base["method"] = "KV_MODE"
            base["config"] = "KV_MODE = %s%s" % (mode, "" if res else _(" (valeur par défaut)"))
            if mode == "none":
                base["fields"] = []
            steps.append(base)
            continue
        fam = k.split("-")[0]
        base["method"] = fam
        steps.append(base)
        if fam == "EXTRACT":
            regex, src = P.split_extract(res.value)
            for g in P.named_groups(regex):
                if g.startswith(("_KEY_", "_VAL_")):
                    continue
                base["fields"].append(g)
                add_decl(g, base, "", "first")
        elif fam == "REPORT":
            for tname in [x.strip() for x in res.value.split(",") if x.strip()]:
                tr = an.cfg.resolve("transforms", tname, "search")
                if not tr:
                    continue
                mv = (tr["MV_ADD"].value.strip().lower() in ("true", "1", "t", "yes")) if "MV_ADD" in tr else False
                created = []
                if "DELIMS" in tr and "FIELDS" in tr:
                    created = [P.unquote(x) for x in re.split(r"\s*,\s*", tr["FIELDS"].value) if x.strip()]
                elif "FORMAT" in tr:
                    created = [nm for nm, v in P.parse_format(tr["FORMAT"].value) if not nm.startswith("$")]
                elif "REGEX" in tr:
                    created = [g for g in P.named_groups(tr["REGEX"].value) if not g.startswith(("_KEY_", "_VAL_"))]
                for g in created:
                    if g not in base["fields"]:
                        base["fields"].append(g)
                    add_decl(g, base, "", "add" if mv else "first", transform="[%s] %s" % (tname, " ; ".join(
                        "%s = %s" % (kk, tr[kk].value) for kk in ("SOURCE_KEY", "REGEX", "FORMAT", "DELIMS", "FIELDS", "MV_ADD")
                        if kk in tr)))
        elif fam == "FIELDALIAS":
            for a, b, mode in P.parse_fieldalias(res.value):
                base["fields"].append(b)
                add_decl(b, dict(base, config="%s %s %s" % (a, mode, b)), "", "new" if mode == "ASNEW" else "set")
        elif fam == "EVAL":
            f = k[len("EVAL-"):]
            base["fields"].append(f)
            add_decl(f, base, "", "set")
        elif fam == "LOOKUP":
            table, ins, mode, outs = P.parse_lookup(res.value)
            if not outs:
                cols, _desc, _lr = an._lookup_columns(table)
                outs = [(c, c) for c in (cols or []) if c not in [a for a, b in ins]]
            for lf, ef in outs:
                base["fields"].append(ef)
                add_decl(ef, base, "", "new" if mode == "OUTPUTNEW" else "set")
    # 3) Statut de chaque déclaration et déclaration retenue, champ par champ.
    fields_out = []
    for f, ds in decl.items():
        has_value = False  # une déclaration précédente a pu donner une valeur
        retained = None    # déclaration retenue parmi les déclarations sans condition de stanza
        cond_any = None    # repli : déclaration retenue si toutes sont conditionnelles

        def is_cond(d):
            return bool(d["condition"]) and d["method"] not in ("META", "INDEXED")

        for d in ds:
            k = d["kind"]
            cond = " (%s)" % d["condition"] if is_cond(d) else ""
            wins = False  # cette déclaration donne la valeur finale si elle s'applique
            if len(d["transforms"]) > 1:
                d["status_prefix"] = _("%d transforms dans l'ordre de la liste, le premier qui trouve une "
                                       "valeur l'emporte — ") % len(d["transforms"])
            if k == "set":
                if d["method"] in ("META", "INDEXED"):
                    d["status"] = d["status"] or _("fixé à l'indexation")
                elif d["method"] == "EVAL":
                    d["status"] = _("calculé : écrase toute valeur précédente (un résultat nul supprime le champ)")
                elif d["method"] == "FIELDALIAS":
                    d["status"] = _("alias AS : écrase la valeur si le champ source existe")
                else:
                    d["status"] = _("OUTPUT : écrase la valeur si la lookup trouve une correspondance")
                wins = True
            elif k == "first":
                if not has_value:
                    d["status"] = _("appliquée si la regex trouve une valeur")
                    wins = True
                else:
                    d["status"] = _("ignorée si le champ a déjà une valeur (extraction précédente) : ne joue que si "
                                    "les étapes précédentes n'ont rien trouvé")
            elif k == "add":
                d["status"] = (_("MV_ADD = true : ajoute sa valeur (champ multivalué)") if has_value else
                               _("appliquée si la regex trouve une valeur (MV_ADD = true)"))
                wins = not has_value
            elif k == "new":
                if not has_value:
                    d["status"] = (_("ASNEW : appliqué si le champ source existe") if d["method"] == "FIELDALIAS" else
                                   _("OUTPUTNEW : appliqué si la lookup trouve une correspondance"))
                    wins = True
                else:
                    d["status"] = (_("ASNEW : ignoré si le champ a déjà une valeur") if d["method"] == "FIELDALIAS" else
                                   _("OUTPUTNEW : ignoré si le champ a déjà une valeur"))
            d["status"] = d.pop("status_prefix", "") + d["status"] + cond
            if not is_cond(d):
                has_value = True
                if wins:
                    retained = d
            elif wins:
                cond_any = d
        retained = retained or cond_any
        if retained is not None:
            retained["retained"] = True
            if not is_cond(retained):
                for d in ds:
                    if d["step"] < retained["step"] and retained["kind"] == "set" and not is_cond(d):
                        d["status"] += _(" — puis remplacée par l'étape %d si celle-ci s'applique") % retained["step"]
        # Clés perdantes à la précédence : rappel sur chaque déclaration.
        for d in ds:
            st_step = next((x for x in steps if x["step"] == d["step"]), None)
            d["losers"] = st_step["losers"] if st_step else []
        fields_out.append({"field": f, "decls": ds, "retained_step": retained["step"] if retained else None})
    fields_out.sort(key=lambda x: x["field"].lower())
    if field:
        fl = field.lower()
        sel = [x for x in fields_out if x["field"].lower() == fl]
        if not sel:
            sel = [x for x in fields_out if fl in x["field"].lower()]
    else:
        sel = fields_out
    return {"sourcetype": st, "source": source or "", "unit": an.unit_name(st, source), "sources": an.split_sources(st),
            "tech": tech, "known": known, "processing": proc, "steps": steps,
            "fields": sel, "all_fields": [x["field"] for x in fields_out], "field": field or "",
            "search_stanzas": [{"stanza": s, "condition": c} for s, c in stanzas],
            "rules": [_("Ordre Splunk à la recherche : EXTRACT → REPORT → KV_MODE → FIELDALIAS → EVAL → LOOKUP ; "
                        "dans chaque famille, classes dans l'ordre ASCII de leur nom."),
                      _("Même clé définie par plusieurs TA : seule la valeur gagnante à la précédence s'applique "
                        "(la plus à droite dans « Où modifier ? »)."),
                      _("Deux extractions regex différentes pour le même champ : la première valeur trouvée est "
                        "gardée, les suivantes sont ignorées (sauf MV_ADD = true). Une extraction ne remplace donc "
                        "pas la précédente : pour imposer une valeur, utiliser EVAL ou FIELDALIAS AS."),
                      _("FIELDALIAS AS, EVAL et LOOKUP OUTPUT écrasent la valeur précédente : la dernière de ces "
                        "étapes l'emporte.")]}


def _processing(an, st):
    """Traitement du log : rôles, chemins d'arrivée, chaînes d'indexation des entrées et sorties de st."""
    paths = an.arrival_paths(st) if (st in an.st_stanzas or st in an.relay or st in an.targets) else []
    entries = []
    for e in ([st] if an._chain(st) and an.is_direct(st)[0] else []) + sorted(set(an.targets.get(st, []))):
        ch = an._chain(e)
        if not ch:
            continue
        steps = []
        for s in ch["sedcmd"]:
            steps.append({"kind": "SEDCMD", "key": s["key"], "value": s["value"], "where": s["where"], "effect": _("modifie _raw")})
        for t in ch["transforms"]:
            for a in t["actions"]:
                if a.get("missing"):
                    eff = _("transform introuvable")
                else:
                    eff = ", ".join("%s → %s" % (k, v) for k, v in a["targets"]) or a.get("kind", "")
                    if a.get("conditional") and a.get("regex"):
                        eff += _(" (si REGEX %s)") % a["regex"]
                steps.append({"kind": "TRANSFORMS", "key": t["key"], "value": a["name"], "where": t["where"],
                              "effect": eff})
        for t in ch["rulesets"]:
            steps.append({"kind": "RULESET", "key": t["key"], "value": t["value"], "where": t["where"],
                          "effect": _("Ingest Actions")})
        mode, label = an.collection_mode(e)
        entries.append({"entry": e, "collection": label, "tier": ch.get("tier", ""),
                        "indexes": [d["index"] for d in ch.get("default_indexes", [])],
                        "steps": steps,
                        "outputs": [{"sourcetype": f["sourcetype"], "condition": f.get("condition") or "",
                                     "via": f.get("via") or ""} for f in ch["finals"]]})
    roles = []
    if an.is_direct(st)[0]:
        roles.append(_("reçu directement (%s)") % an.collection_mode(st)[1])
    if an.targets.get(st):
        roles.append(_("produit par réécriture depuis %s") % ", ".join(sorted(set(an.targets[st]))))
    return {"roles": roles, "paths": paths, "entries": entries}


# ---------------------------------------------------------------------------------------- test_event
class _Trace(object):
    """Journal des étapes du test et état des champs."""

    def __init__(self):
        self.kv_pool = {}  # champs que KV_MODE trouverait, lisibles comme source avant l'étape KV_MODE
        self.steps = []
        self.fields = {}  # nom -> {value, step, method, key, where}

    def step(self, phase, method, key, where, config, status, results=None, stanza="", noop=False):
        """Ajoute une étape ; noop = True si elle n'a eu aucun effet (masquée par défaut dans l'interface)."""
        s = {"step": len(self.steps) + 1, "phase": phase, "method": method, "key": key, "where": where or {},
             "config": config, "status": status, "results": results or [], "stanza": stanza, "noop": noop}
        self.steps.append(s)
        return s

    def set(self, step, f, v, mode, method="", key="", where=None):
        """Applique une valeur selon le mode : « first » (garde l'existant), « add » (multivalué),
        « set » (écrase), « new » (seulement si vide). Retour : action effectuée (texte traduit)."""
        cur = self.fields.get(f)
        has = cur is not None and cur["value"] not in (None, "", [])
        if mode == "set":
            if v is None:
                if has:
                    self.fields.pop(f, None)
                    act = _("supprimé (résultat nul)")
                else:
                    act = _("résultat nul : non créé")
            else:
                if not has:
                    act = _("créé")
                elif cur["value"] != v:
                    act = _("écrasé (avant : %s)") % _val_str(cur["value"])
                else:
                    act = _("recalculé (valeur identique)")
                self.fields[f] = {"value": v, "step": step["step"], "method": method, "key": key, "where": where}
        elif mode in ("first", "new"):
            if has:
                act = _("ignoré : déjà « %s » (étape %s)") % (_val_str(cur["value"]), cur["step"])
            else:
                act = _("créé")
                self.fields[f] = {"value": v, "step": step["step"], "method": method, "key": key, "where": where}
        else:  # add
            if has:
                old = cur["value"] if isinstance(cur["value"], list) else [cur["value"]]
                self.fields[f] = dict(cur, value=old + [v])
                act = _("valeur ajoutée (multivalué)")
            else:
                act = _("créé")
                self.fields[f] = {"value": v, "step": step["step"], "method": method, "key": key, "where": where}
        step["results"].append({"field": f, "value": _val_str(v) if v is not None else "", "action": act})
        return act

    def get(self, f):
        cur = self.fields.get(f)
        return cur["value"] if cur else None

    def source(self, f):
        """Valeur d'un champ SOURCE (EXTRACT … in champ, REPORT SOURCE_KEY) -> (valeur, issue_de_kv).

        En pratique, Splunk rend disponibles comme source d'un EXTRACT/REPORT les champs de l'extraction
        automatique KV_MODE (json, auto), bien qu'elle soit documentée APRÈS REPORT : les TA Splunk (O365, AWS,
        Windows…) en dépendent. On les lit dans kv_pool, calculé avant les extractions, sans qu'ils comptent
        comme « déjà remplis »."""
        v = self.get(f)
        if v is not None:
            return v, False
        if f in self.kv_pool:
            return self.kv_pool[f], True
        return None, False

    def values(self):
        return dict((k, v["value"]) for k, v in self.fields.items())


def _sed(value, raw):
    """Applique une commande SEDCMD (s/regex/remplacement/[g|N] ou y/abc/xyz/) à _raw. Retour : (raw, erreur)."""
    v = (value or "").strip()
    if len(v) < 2 or v[0] not in "sy":
        return raw, _("syntaxe SEDCMD non reconnue")
    cmd, d = v[0], v[1]
    parts, cur, i = [], [], 2
    while i < len(v):
        c = v[i]
        if c == "\\" and i + 1 < len(v) and v[i + 1] == d:
            cur.append(d)
            i += 2
            continue
        if c == d:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur))
    if cmd == "y":
        if len(parts) < 2 or len(parts[0]) != len(parts[1]):
            return raw, _("syntaxe SEDCMD y/// non reconnue")
        return raw.translate(str.maketrans(parts[0], parts[1])), ""
    if len(parts) < 2:
        return raw, _("syntaxe SEDCMD non reconnue")
    rx, rep = parts[0], parts[1]
    flags = parts[2] if len(parts) > 2 else ""
    comp, err, _n = pyregex(rx)
    if comp is None:
        return raw, _("regex non évaluable : %s") % err
    rep = re.sub(r"\\(\d)", r"\\g<\1>", rep).replace("&", "\\g<0>")
    count = 0 if "g" in flags else (int(re.sub(r"\D", "", flags)) if re.search(r"\d", flags) else 1)
    try:
        return comp.sub(rep, raw, count=count), ""
    except (re.error, IndexError) as e:
        return raw, str(e)


def _meta_source(key, ctx):
    """Valeur lue par SOURCE_KEY à l'indexation."""
    key = (key or "_raw").strip()
    if key == "_raw":
        return ctx["_raw"]
    if key == "MetaData:Host":
        return "host::" + ctx["host"]
    if key == "MetaData:Source":
        return "source::" + ctx["source"]
    if key == "MetaData:Sourcetype":
        return "sourcetype::" + ctx["sourcetype"]
    if key == "_MetaData:Index":
        return ctx["index"]
    return E._str(ctx["indexed"].get(key.replace("field:", ""))) or ""


def _index_time(an, st, raw, host, source, tr):
    """Rejoue les directives d'indexation de l'entrée `st` sur le log. Retour : contexte final."""
    ctx = {"_raw": raw, "host": host or "", "source": source or "", "sourcetype": st, "index": None,
           "queue": None, "indexed": {}, "clones": [], "routing": []}
    ch = an._chain(st)
    if not ch:
        tr.step("index", "—", "", None, "", _("aucune stanza props.conf d'indexation pour %s") % st)
        return ctx
    if not an.is_direct(st)[0] and an.targets.get(st):
        tr.step("index", "—", "", None, "", _("%s n'arrive que par réécriture depuis %s : ses directives d'indexation "
                                            "ne sont pas appliquées par Splunk. Pour un test complet, choisir le "
                                            "sourcetype d'entrée.") % (st, ", ".join(sorted(set(an.targets[st])))))
        return ctx
    for s in ch["sedcmd"]:
        before = ctx["_raw"]
        ctx["_raw"], err = _sed(s["value"], ctx["_raw"])
        status = err or (_("_raw modifié") if ctx["_raw"] != before else _("aucune modification"))
        tr.step("index", "SEDCMD", s["key"], s["where"], s["value"], status, noop=ctx["_raw"] == before and not err)
    for t in ch["transforms"]:
        for a in t["actions"]:
            cfg = "[%s]" % a["name"]  # transform exécuté (la clé TRANSFORMS- est dans la colonne « clé »)
            if a.get("missing"):
                tr.step("index", "TRANSFORMS", t["key"], t["where"], cfg, _("transform introuvable : ignoré par Splunk"))
                continue
            raw_attrs = a.get("raw") or {}
            if a["kind"] == "ingest_eval":
                _ingest_eval(a, ctx, tr, t, cfg)
                continue
            src = _meta_source(a.get("source_key"), ctx)
            look = int(E._num(raw_attrs.get("LOOKAHEAD")) or 4096)
            if a.get("source_key", "_raw") == "_raw":
                src = src[:look]
            regex = a.get("regex") or ""
            if not regex and a["kind"] != "clone":
                tr.step("index", "TRANSFORMS", t["key"], t["where"], cfg, _("REGEX absente : transform sans effet"), noop=True)
                continue
            comp, err, names = pyregex(regex or ".")
            if comp is None:
                tr.step("index", "TRANSFORMS", t["key"], t["where"], cfg, _("regex non évaluable : %s") % err)
                continue
            m = comp.search(src)
            if not m:
                tr.step("index", "TRANSFORMS", t["key"], t["where"], cfg + " ; REGEX = %s" % regex,
                        _("REGEX ne correspond pas : aucun effet"), noop=True)
                continue
            fmt = a.get("format") or ""
            st_ = tr.step("index", "TRANSFORMS", t["key"], t["where"], cfg + " ; REGEX = %s ; FORMAT = %s" % (regex, fmt), "")
            kind = a["kind"]
            if kind == "sourcetype":
                new = re.sub(r"^sourcetype::", "", _subst(fmt, m).strip())
                st_["status"] = _("sourcetype : %s → %s") % (ctx["sourcetype"], new)
                ctx["sourcetype"] = new
            elif kind == "index":
                new = _subst(fmt, m).strip()
                st_["status"] = _("index → %s") % new
                ctx["index"] = new
            elif kind == "queue":
                q = _subst(fmt, m).strip()
                ctx["queue"] = q
                st_["status"] = _("file %s : événement supprimé") % q if q == "nullQueue" else _("file %s") % q
            elif kind == "raw":
                ctx["_raw"] = _subst(fmt, m)
                st_["status"] = _("_raw réécrit")
            elif kind == "host":
                ctx["host"] = re.sub(r"^host::", "", _subst(fmt, m).strip())
                st_["status"] = _("host → %s") % ctx["host"]
            elif kind == "source":
                ctx["source"] = re.sub(r"^source::", "", _subst(fmt, m).strip())
                st_["status"] = _("source → %s") % ctx["source"]
            elif kind == "indexed_field":
                made = []
                for nm, v in P.parse_format(_subst(fmt, m)):
                    ctx["indexed"][nm] = v
                    made.append("%s=%s" % (nm, v))
                st_["status"] = _("champs indexés : %s") % ", ".join(made)
            elif kind == "clone":
                ctx["clones"].append(raw_attrs.get("CLONE_SOURCETYPE", ""))
                st_["status"] = _("copie de l'événement avec le sourcetype %s") % raw_attrs.get("CLONE_SOURCETYPE", "")
            elif kind == "routing":
                ctx["routing"].append(_subst(fmt, m))
                st_["status"] = _("routage vers %s") % _subst(fmt, m)
            else:
                st_["status"] = _("correspond (effet %s non simulé)") % (a.get("dest_key") or kind)
    for t in ch["rulesets"]:
        tr.step("index", "RULESET", t["key"], t["where"], t["value"], _("Ingest Actions : non simulé"))
    return ctx


def _ingest_eval(a, ctx, tr, t, cfg):
    """INGEST_EVAL : affectations évaluées dans l'ordre (index, sourcetype, queue, _raw, champs indexés)."""
    fields = dict(ctx["indexed"])
    fields.update({"_raw": ctx["_raw"], "host": ctx["host"], "source": ctx["source"],
                   "sourcetype": ctx["sourcetype"], "index": ctx["index"], "queue": ctx["queue"]})
    done = []
    for f, op, expr in a.get("assign", []):
        try:
            v = E.eval_expr(expr, fields, lambda r: pyregex(r)[0].pattern if pyregex(r)[0] else r)
        except E.Unsupported as e:
            done.append(_("%s : non évalué (%s)") % (f, e))
            continue
        except Exception as e:  # expression mal formée : on n'arrête pas le test
            done.append(_("%s : non évalué (%s)") % (f, e))
            continue
        name = {"_MetaData:Index": "index", "MetaData:Sourcetype": "sourcetype"}.get(f, f)
        fields[name] = v
        if name in ("index", "sourcetype", "queue", "_raw", "host", "source"):
            if v is not None:
                ctx[name] = E._str(v) if name != "_raw" else E._str(v)
        else:
            if op == "=" and name in ctx["indexed"] and v is not None:
                old = ctx["indexed"][name]
                ctx["indexed"][name] = (old if isinstance(old, list) else [old]) + [v]
            elif v is not None:
                ctx["indexed"][name] = v
        done.append("%s %s %s" % (name, op, _val_str(v)))
    tr.step("index", "INGEST_EVAL", t["key"], t["where"], cfg, "; ".join(done) or _("aucun effet"))


_LOOKUP_CACHE = {}


def _lookup_rows(an, table):
    """Lignes d'une lookup fichier CSV (cache) -> (lignes, réglages transforms, message)."""
    cols, desc, r = an._lookup_columns(table)
    if r is None:
        return None, None, _("définition de lookup [%s] introuvable") % table
    if "filename" not in r:
        return None, r, _("lookup %s non simulée (%s)") % (table, desc)
    if "time_field" in r:
        return None, r, _("lookup temporelle %s non simulée") % table
    fn = r["filename"].value.strip()
    win = r["filename"].entry.layer
    cands = [os.path.join(os.path.dirname(win.path), "lookups", fn)]
    cands += [os.path.join(an.cfg.apps[n].path, "lookups", fn) for n in an.cfg.app_names]
    path = next((p for p in cands if os.path.isfile(p)), None)
    if not path:
        return None, r, _("fichier %s introuvable") % fn
    if path not in _LOOKUP_CACHE:
        try:
            with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as fh:
                _LOOKUP_CACHE[path] = list(csv.DictReader(fh))
        except OSError as e:
            return None, r, str(e)
    return _LOOKUP_CACHE[path], r, ""


def _lookup_match(rows, r, ins, values):
    """Lignes de la lookup qui correspondent aux valeurs d'entrée (exact, WILDCARD, CIDR, casse)."""
    case = True
    if "case_sensitive_match" in r:
        case = r["case_sensitive_match"].value.strip().lower() not in ("false", "0", "f", "no")
    mtypes = {}
    if "match_type" in r:
        for kind, col in re.findall(r"(WILDCARD|CIDR|EXACT)\s*\(\s*([^)]+?)\s*\)", r["match_type"].value, re.I):
            mtypes[col] = kind.upper()
    out = []
    for row in rows:
        ok = True
        for (lc, ef), v in zip(ins, values):
            cell = row.get(lc)
            if cell is None:
                ok = False
                break
            v = E._str(v) or ""
            kind = mtypes.get(lc, "EXACT")
            if kind == "WILDCARD":
                ok = fnmatch.fnmatchcase(v if case else v.lower(), cell if case else cell.lower())
            elif kind == "CIDR":
                try:
                    ok = ipaddress.ip_address(v.strip()) in ipaddress.ip_network(cell.strip(), strict=False)
                except ValueError:
                    ok = False
            else:
                ok = (cell == v) if case else (cell.lower() == v.lower())
            if not ok:
                break
        if ok:
            out.append(row)
    return out


def test_event(an, st, raw, host="", source=""):
    """Rejoue un log d'exemple : indexation sur `st` puis recherche sur le sourcetype obtenu.

    Retour : {input, final_sourcetype, index, dropped, raw, steps [...], fields [{field, value, step, method,
    key, where}], notes [...], stanzas [...]}."""
    tr = _Trace()
    notes = []
    raw = (raw or "").replace("\r\n", "\n").strip("\n")
    ctx = _index_time(an, st, raw, host, source, tr)
    fst = ctx["sourcetype"]
    index = ctx["index"]
    if not index:
        d = (an._chain(st) or {}).get("default_indexes") or []
        index = d[0]["index"] + _(" (index par défaut)") if d else _("(non déterminé)")
    dropped = ctx["queue"] == "nullQueue"
    if fst != st:
        notes.append(_("Sourcetype réécrit en %s à l'indexation : la recherche utilise la configuration de %s.") % (fst, fst))
    if dropped:
        notes.append(_("L'événement est envoyé en nullQueue : il n'est pas indexé (étapes de recherche montrées à titre "
                       "indicatif)."))
    # Champs initiaux de la recherche.
    base = {"_raw": ctx["_raw"], "host": ctx["host"], "source": ctx["source"], "sourcetype": fst,
            "index": (ctx["index"] or index)}
    init = tr.step("search", _("champs par défaut"), "", None, "", _("champs présents avant la recherche"))
    for f, v in base.items():
        if f == "_raw" or not v or (f == "index" and not ctx["index"] and "(" in v):
            continue  # index inconnu ou champ vide : non créé
        tr.set(init, f, v, "set", _("défaut"))
    for f, v in ctx["indexed"].items():
        tr.set(init, f, v, "set", _("champ indexé"))
    tr.fields["_raw"] = {"value": ctx["_raw"], "step": init["step"], "method": "", "key": "", "where": None}
    keys, stanzas, snotes = _merged_search_props(an, fst, host=ctx["host"], source=ctx["source"])
    notes += snotes
    kv_mode_, kv_json_ = _kv_settings(keys)
    for f_, v_ in (_kv_pairs(kv_mode_, ctx["_raw"], kv_json_)[0] or []):
        tr.kv_pool.setdefault(f_, v_)
    for k in _ordered_keys(keys):
        item = keys.get(k)
        res = item["res"] if item else None
        where = _where_of(res) if res else None
        stanza = item["stanza"] if item else fst
        for lost in (item["lost_to"] if item else []):
            tr.step("search", k.split("-")[0], k, _where_of(lost["res"]), lost["res"].value,
                    _("ignorée : même clé dans [%s], prioritaire") % stanza, stanza=lost["stanza"])
        if k == "KV_MODE":
            _kv_mode(an, tr, res, keys, fst)
            continue
        fam = k.split("-")[0]
        if fam == "EXTRACT":
            regex, src = P.split_extract(res.value)
            st_ = tr.step("search", "EXTRACT", k, where, res.value, "", stanza=stanza)
            text, from_kv = tr.source(src or "_raw")
            if text is None:
                st_["status"] = _("champ source %s absent : aucun effet") % src
                st_["noop"] = True
                continue
            comp, err, names = pyregex(regex)
            if comp is None:
                st_["status"] = _("regex non évaluable en Python : %s") % err
                continue
            m = comp.search(E._str(text) or "")
            if not m:
                st_["status"] = _("pas de correspondance")
                st_["noop"] = True
                continue
            st_["status"] = _("correspondance") + (_(" (champ source %s issu de KV_MODE)") % src if from_kv else "")
            g = _groups(m, names)
            pairs = _kv_groups(g)
            for f, v in g.items():
                if f.startswith(("_KEY_", "_VAL_")):
                    continue
                tr.set(st_, f, v, "first", "EXTRACT", k, where)
            for f, v in pairs:
                tr.set(st_, f, v, "first", "EXTRACT", k, where)
        elif fam == "REPORT":
            for tname in [x.strip() for x in res.value.split(",") if x.strip()]:
                _report(an, tr, k, res, where, tname, stanza)
        elif fam == "FIELDALIAS":
            st_ = tr.step("search", "FIELDALIAS", k, where, res.value, "", stanza=stanza)
            for a, b, mode in P.parse_fieldalias(res.value):
                v = tr.get(a)
                if v is None:
                    st_["results"].append({"field": b, "value": "", "action": _("champ source %s absent : aucun effet") % a})
                    continue
                tr.set(st_, b, v, "new" if mode == "ASNEW" else "set", "FIELDALIAS", k, where)
            applied = [x for x in st_["results"] if x["value"] != "" or not x["action"].startswith(_("champ source %s absent : aucun effet").split("%")[0])]
            if applied:
                st_["status"] = _("appliqué")
            else:
                st_["status"] = _("aucun champ source présent : aucun effet")
                st_["noop"] = True
    # EVAL : toutes les expressions sont calculées sur les mêmes valeurs (en parallèle), puis affectées.
    evals = [k for k in _ordered_keys(keys) if k.startswith("EVAL-")]
    snap = tr.values()
    computed = []
    for k in evals:
        res = keys[k]["res"]
        try:
            v = E.eval_expr(res.value, snap, lambda r: (pyregex(r)[0].pattern if pyregex(r)[0] else r))
            computed.append((k, res, v, ""))
        except E.Unsupported as e:
            computed.append((k, res, None, _("non évaluée : %s non pris en charge par le testeur") % e))
        except Exception as e:
            computed.append((k, res, None, _("non évaluée : %s") % e))
    for k, res, v, err in computed:
        st_ = tr.step("search", "EVAL", k, _where_of(res), res.value, err or _("calculée"), stanza=keys[k]["stanza"])
        if not err:
            tr.set(st_, k[len("EVAL-"):], v, "set", "EVAL", k, _where_of(res))
    # LOOKUP
    for k in [x for x in _ordered_keys(keys) if x.startswith("LOOKUP-")]:
        res = keys[k]["res"]
        _lookup(an, tr, k, res, keys[k]["stanza"])
    for s_ in tr.steps:
        if s_["phase"] == "search" and s_["key"] in keys and not s_["status"].startswith(
                _("ignorée : même clé dans [%s], prioritaire").split("[")[0]):
            s_["losers"] = _losers(keys[s_["key"]]["res"])
    field_trace = _field_trace(an, tr)
    fields = []
    for f, info in sorted(tr.fields.items(), key=lambda kv: (kv[1]["step"], kv[0].lower())):
        if f == "_raw":
            continue
        fields.append({"field": f, "value": _val_str(info["value"]), "step": info["step"],
                       "method": info["method"], "key": info["key"], "where": info["where"] or {}})
    notes.append(_("Simulation : regex PCRE converties pour Python, fonctions eval courantes uniquement ; "
                   "vérifier dans Splunk en cas de doute (| makeresults | eval _raw=\"…\" ne rejoue pas l'indexation)."))
    return {"field_trace": field_trace,
            "input": st, "final_sourcetype": fst, "index": index, "dropped": dropped, "raw": ctx["_raw"],
            "host": ctx["host"], "source": ctx["source"], "steps": tr.steps, "fields": fields, "notes": notes,
            "stanzas": [{"stanza": s, "condition": c} for s, c in stanzas], "clones": ctx["clones"]}


def _candidates(an, s):
    """Champs qu'une étape de recherche PEUT produire, d'après sa déclaration (même si elle n'a rien trouvé)."""
    m, cfg = s["method"], s["config"] or ""
    if m == "EXTRACT":
        regex, _src = P.split_extract(cfg)
        return [g for g in P.named_groups(regex) if not g.startswith(("_KEY_", "_VAL_"))]
    if m == "FIELDALIAS":
        return [b for a, b, mode in P.parse_fieldalias(cfg)]
    if m == "EVAL":
        return [s["key"][len("EVAL-"):]] if s["key"].startswith("EVAL-") else []
    if m == "LOOKUP":
        table, ins, mode, outs = P.parse_lookup(cfg)
        return [ef for lf, ef in outs]
    if m == "REPORT":
        names = [(s.get("where") or {}).get("transform")] if (s.get("where") or {}).get("transform") else \
            [x.strip() for x in cfg.split(",") if x.strip() and not x.strip().startswith("[")]
        out = []
        for tname in names:
            tr_ = an.cfg.resolve("transforms", tname, "search")
            if not tr_:
                continue
            if "DELIMS" in tr_ and "FIELDS" in tr_:
                out += [P.unquote(x) for x in re.split(r"\s*,\s*", tr_["FIELDS"].value) if x.strip()]
            elif "FORMAT" in tr_:
                out += [nm for nm, v in P.parse_format(tr_["FORMAT"].value) if not nm.startswith("$")]
            elif "REGEX" in tr_:
                out += [g for g in P.named_groups(tr_["REGEX"].value) if not g.startswith(("_KEY_", "_VAL_"))]
        return out
    return []


def _field_trace(an, tr):
    """Pour chaque champ déclaré par au moins une étape de recherche : toutes les déclarations candidates, dans
    l'ordre d'exécution, avec ce que chacune a donné sur CE log (valeur retenue, pas de correspondance, ignorée
    car le champ avait déjà une valeur, écrasée…) et la déclaration gagnante. Répond à « avec ce log, lequel de
    mes EXTRACT / REPORT / FIELDALIAS s'applique ? »."""
    per = {}
    for s in tr.steps:
        if s["phase"] != "search" or not s["key"]:
            continue
        got = dict((x["field"], x) for x in s["results"])
        cands = list(_candidates(an, s) or [])
        cands += [f for f in got if f not in cands and s["method"] != _("champs par défaut")]  # KV_MODE, paires dynamiques
        label = s["key"]
        if (s.get("where") or {}).get("transform"):
            label += " → [%s]" % s["where"]["transform"]
        # Valeurs perdantes à la précédence pour cette clé (même clé définie dans un TA moins prioritaire) :
        # elles ne s'exécutent pas du tout ; on les montre pour savoir pourquoi « ma regex » n'est pas utilisée.
        for lo in s.get("losers") or []:
            for f in _candidates(an, dict(s, config=lo["value"], where={})) or []:
                per.setdefault(f, []).append({"step": s["step"], "method": s["method"], "key": s["key"],
                                              "where": {"app": lo["app"], "dir": lo["dir"], "conf": "props",
                                                        "stanza": (s.get("where") or {}).get("stanza", ""), "line": lo["line"]},
                                              "config": lo["value"], "value": "", "lost": True,
                                              "outcome": _("non exécutée : même clé %s redéfinie par %s (prioritaire)") % (
                                                  s["key"], (s.get("where") or {}).get("app", ""))})
        for f in cands:
            if f in got:
                outcome, value = got[f]["action"], got[f]["value"]
            elif s.get("noop") or s["status"].startswith(_("ignorée : même clé dans [%s], prioritaire").split("[")[0]):
                outcome, value = s["status"], ""
            elif s["method"] in ("EXTRACT", "REPORT") and s["results"]:
                outcome, value = _("la regex correspond mais ne capture pas ce champ"), ""
            else:
                outcome, value = s["status"] or _("aucun effet"), ""
            per.setdefault(f, []).append({"step": s["step"], "method": s["method"], "key": label,
                                          "where": s["where"], "config": s["config"], "outcome": outcome,
                                          "value": value, "lost": False})
    out = []
    for f, entries in per.items():
        info = tr.fields.get(f)
        win = info["step"] if info else None
        ign = _("ignoré : déjà « %s » (étape %s)").split("«")[0]
        for e in entries:
            # Gagnante : l'étape qui a donné la valeur finale (ni perdante à la précédence, ni ignorée).
            e["winner"] = e["step"] == win and not e.get("lost") and not e["outcome"].startswith(ign)
        out.append({"field": f, "entries": entries, "winner_step": win,
                    "value": _val_str(info["value"]) if info else ""})
    out.sort(key=lambda x: (-len(x["entries"]), x["field"].lower()))
    return out


def _kv_groups(g):
    """Paires _KEY_n / _VAL_n d'une correspondance -> [(nom nettoyé, valeur)]."""
    out = []
    for kname, kval in g.items():
        m = re.match(r"_KEY_(\w+)$", kname)
        if m and kval is not None:
            v = g.get("_VAL_" + m.group(1))
            if v is not None:
                out.append((clean_key(kval), v))
    return out


def _report(an, tr, k, res, where, tname, stanza):
    """REPORT-<classe> -> transform tname (REGEX/FORMAT ou DELIMS/FIELDS), toutes les correspondances."""
    t = an.cfg.resolve("transforms", tname, "search")
    cfg = "[%s]" % tname  # transform exécuté (la liste complète est dans la valeur de la clé REPORT-)
    if not t:
        tr.step("search", "REPORT", k, where, cfg, _("transform [%s] introuvable") % tname, stanza=stanza)
        return
    g = lambda key, d=None: t[key].value if key in t else d
    tw = _where_of(t[list(t)[0]])
    cfg += " ; " + " ; ".join("%s = %s" % (kk, t[kk].value) for kk in ("SOURCE_KEY", "REGEX", "FORMAT", "DELIMS",
                                                                       "FIELDS", "MV_ADD") if kk in t)
    st_ = tr.step("search", "REPORT", k, dict(where, transform=tname, transform_where=tw), cfg, "", stanza=stanza)
    mv = (g("MV_ADD", "false").strip().lower() in ("true", "1", "t", "yes"))
    clean = (g("CLEAN_KEYS", "true").strip().lower() not in ("false", "0", "f", "no"))
    keep_empty = (g("KEEP_EMPTY_VALS", "false").strip().lower() in ("true", "1", "t", "yes"))
    mode = "add" if mv else "first"
    src_key = g("SOURCE_KEY", "_raw").strip()
    value, from_kv = tr.source(src_key)
    if value is None:
        st_["status"] = _("champ source %s absent : aucun effet") % src_key
        st_["noop"] = True
        return
    # Champ multivalué : le transform s'applique à chaque valeur.
    texts = [E._str(x) or "" for x in value] if isinstance(value, list) else [E._str(value) or ""]
    text = "\n".join(texts)
    found = []
    if "DELIMS" in t:
        delims = [P.unquote(x) for x in re.findall(r'"(?:[^"\\]|\\.)*"', g("DELIMS"))] or [g("DELIMS").strip()]
        delims = [d.encode().decode("unicode_escape") if "\\" in d else d for d in delims]
        if "FIELDS" in t:
            names = [P.unquote(x) for x in re.split(r"\s*,\s*", g("FIELDS")) if x.strip()]
            vals = re.split("[%s]" % re.escape(delims[0]), text) if delims[0] else [text]
            found = list(zip(names, vals))
        elif len(delims) >= 2:
            for pair in re.split("[%s]" % re.escape(delims[0]), text):
                kv = re.split("[%s]" % re.escape(delims[1]), pair, maxsplit=1)
                if len(kv) == 2:
                    found.append((clean_key(kv[0].strip()) if clean else kv[0].strip(), kv[1].strip()))
    else:
        comp, err, names = pyregex(g("REGEX", ""))
        if comp is None:
            st_["status"] = _("regex non évaluable en Python : %s") % err
            return
        fmt = g("FORMAT")
        for m in comp.finditer(text):
            if fmt:
                for nm, v in P.parse_format(fmt):
                    name = _subst(nm, m) if "$" in nm else nm
                    if "$" in nm and clean:
                        name = clean_key(name)
                    found.append((name, _subst(v, m)))
            else:
                gr = _groups(m, names)
                found += [(f, v) for f, v in gr.items() if not f.startswith(("_KEY_", "_VAL_"))]
                found += _kv_groups(gr)
            if m.end() == m.start():
                break
    found = [(f, v) for f, v in found if f and (keep_empty or v not in ("", None))]
    if not found:
        st_["status"] = _("pas de correspondance")
        st_["noop"] = True
        return
    st_["status"] = _("correspondance") + (" (MV_ADD = true)" if mv else "") + (
        _(" (champ source %s issu de KV_MODE)") % src_key if from_kv else "")
    for f, v in found:
        tr.set(st_, f, v, mode, "REPORT", k, where)


def _kv_pairs(mode, raw, auto_json=True):
    """Paires (champ, valeur) que l'extraction automatique KV_MODE trouverait dans _raw.

    Retour : (paires, statut traduit, noop). paires = None si le mode n'est pas simulé (xml, multi…)."""
    if mode in ("none", ""):
        return [], _("désactivé"), True
    obj = None
    if mode == "json" or (mode.startswith("auto") and auto_json):
        s = (raw or "").strip()
        if s.startswith("{"):
            try:
                obj = json.loads(s)
            except ValueError:
                obj = None
    if obj is not None and isinstance(obj, dict):
        return list(_flatten(obj)), _("JSON détecté"), False
    if mode == "json":
        return [], _("_raw n'est pas un objet JSON : aucun champ"), True
    if mode.startswith("auto"):
        pairs = []
        rx = re.compile(r"""(?:^|(?<=[\s,;|&\[\(\{]))([A-Za-z_][\w.\-]*)\s*=\s*("(?:[^"\\]|\\.)*"|'[^']*'|[^\s,;|&"']*)""")
        for m in rx.finditer(raw or ""):
            v = m.group(2)
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            if v != "":
                pairs.append((clean_key(m.group(1)), v))
        return pairs, _("paires clé=valeur (approximation de l'extraction automatique)"), False
    return None, _("KV_MODE = %s non simulé") % mode, False


def _kv_settings(keys):
    """(mode KV_MODE effectif, AUTO_KV_JSON) d'après les directives de recherche fusionnées."""
    res = keys.get("KV_MODE", {}).get("res") if keys.get("KV_MODE") else None
    mode = res.value.strip().lower() if res else "auto"
    auto_json = True
    if "AUTO_KV_JSON" in keys:
        auto_json = keys["AUTO_KV_JSON"]["res"].value.strip().lower() not in ("false", "0", "f", "no")
    return mode, auto_json


def _kv_mode(an, tr, res, keys, st):
    """KV_MODE (auto par défaut) : paires clé=valeur, ou JSON ; n'écrase pas les champs déjà extraits."""
    mode, auto_json = _kv_settings(keys)
    where = _where_of(res) if res else {"app": _("(défaut Splunk)"), "dir": "", "conf": "props", "stanza": "default",
                                         "key": "KV_MODE", "line": "-"}
    st_ = tr.step("search", "KV_MODE", "KV_MODE", where, "KV_MODE = %s" % mode, "")
    pairs, status, noop = _kv_pairs(mode, tr.get("_raw") or "", auto_json)
    st_["status"] = status
    st_["noop"] = noop
    for f, v in pairs or []:
        tr.set(st_, f, v, "first", "KV_MODE", "KV_MODE", where)


def _flatten(obj, prefix=""):
    """Aplatit un objet JSON comme Splunk : a.b, listes -> a{} (multivalué)."""
    for k, v in obj.items():
        name = "%s.%s" % (prefix, k) if prefix else k
        if isinstance(v, dict):
            for x in _flatten(v, name):
                yield x
        elif isinstance(v, list):
            scal = [x for x in v if not isinstance(x, (dict, list))]
            if scal:
                yield name + "{}", [E._str(x) if not isinstance(x, str) else x for x in scal] if len(scal) > 1 else (
                    E._str(scal[0]) if not isinstance(scal[0], str) else scal[0])
            for x in v:
                if isinstance(x, dict):
                    for y in _flatten(x, name + "{}"):
                        yield y
        else:
            yield name, ("true" if v is True else "false" if v is False else "null" if v is None else
                         E._str(v) if not isinstance(v, str) else v)


def _lookup(an, tr, k, res, stanza):
    """LOOKUP-<classe> : recherche dans un CSV, OUTPUT écrase / OUTPUTNEW ne remplit que les champs vides."""
    table, ins, mode, outs = P.parse_lookup(res.value)
    where = dict(_where_of(res), lookup=table)
    st_ = tr.step("search", "LOOKUP", k, where, res.value, "", stanza=stanza)
    values = [tr.get(ef) for lc, ef in ins]
    if not ins or any(v is None for v in values):
        miss = [ef for (lc, ef), v in zip(ins, values) if v is None]
        st_["status"] = _("champ(s) d'entrée absent(s) : %s — lookup non appliquée") % ", ".join(miss)
        st_["noop"] = True
        return
    rows, r, msg = _lookup_rows(an, table)
    if rows is None:
        st_["status"] = msg
        return
    found = _lookup_match(rows, r, ins, values)
    if not found:
        dm = r["default_match"].value if "default_match" in r else None
        st_["status"] = _("aucune ligne ne correspond") + (_(" (default_match = %s)") % dm if dm else "")
        st_["noop"] = True
        return
    st_["status"] = _("%d ligne(s) correspondante(s)") % len(found)
    in_cols = [lc for lc, ef in ins]
    if not outs:
        outs = [(c, c) for c in found[0].keys() if c not in in_cols]
    for lc, ef in outs:
        vals = [row.get(lc) for row in found if row.get(lc) not in (None, "")]
        if not vals:
            continue
        v = vals[0] if len(vals) == 1 else vals
        tr.set(st_, ef, v, "new" if mode == "OUTPUTNEW" else "set", "LOOKUP", k, where)


# ------------------------------------------------------------------------------------- rendu texte (CLI)
def format_explain(d):
    """Rendu texte d'explain() pour le script en ligne de commande."""
    out = []
    p = d["processing"]
    out.append("== %s%s" % (d.get("unit") or d["sourcetype"], (" — %s" % d["tech"]) if d["tech"] else ""))
    for r in p["roles"]:
        out.append("   " + r)
    if p["paths"]:
        out.append(_("Arrivée des événements :"))
        for r in p["paths"]:
            out.append("   - %s [%s] %s %s%s" % (r["entry"], r["type"], r["condition"], r["via"],
                                                (" → index %s" % ", ".join(r["indexes"])) if r["indexes"] else ""))
    out.append(_("Stanzas de recherche : %s") % ", ".join(
        "[%s]%s" % (s["stanza"], " (%s)" % s["condition"] if s["condition"] else "") for s in d["search_stanzas"]))
    out.append("")
    for r in d["rules"]:
        out.append("* " + r)
    for f in d["fields"]:
        out.append("")
        out.append(_("Champ %s — %d déclaration(s)") % (f["field"], len(f["decls"])))
        for x in f["decls"]:
            out.append("  %s #%-4s %-10s %s  %s" % ("✔" if x["retained"] else " ", x["step"], x["method"], x["key"],
                                                   _w(x["where"])))
            out.append("           %s" % x["config"][:300])
            for tr_ in (x.get("transforms") or [])[:50]:
                out.append("             · %s" % tr_[:200])
            out.append("           → %s" % x["status"])
            for o in x.get("losers") or []:
                out.append("           " + _("ignorée à la précédence : %s/%s l.%s — %s") % (
                    o["app"], o["dir"], o["line"], (o["value"] or "")[:120]))
    if not d["fields"] and d["field"]:
        out.append(_("Aucune déclaration trouvée pour le champ « %s ».") % d["field"])
    return "\n".join(out)


def format_test(r, all_steps=False, field=None):
    """Rendu texte de test_event() pour le script en ligne de commande."""
    out = ["== %s → %s · index %s%s" % (r["input"], r["final_sourcetype"], r["index"],
                                        _(" · supprimé (nullQueue)") if r["dropped"] else "")]
    for n in r["notes"]:
        out.append("   " + n)
    out.append("")
    out.append(_("Étapes :"))
    for s in r["steps"]:
        if s.get("noop") and not all_steps:
            continue
        out.append("  #%-4s %-6s %-11s %s — %s" % (s["step"], s["phase"], s["method"], s["key"], s["status"]))
        for x in s["results"]:
            mark = "»" if field and x["field"].lower() == field.lower() else " "
            out.append("        %s %s = %s  (%s)" % (mark, x["field"], x["value"][:120], x["action"]))
    if field:
        for ft in r.get("field_trace", []):
            if ft["field"].lower() != field.lower():
                continue
            out.append("")
            out.append(_("Champ %s : déclarations candidates dans l'ordre d'exécution") % ft["field"])
            for e in ft["entries"]:
                out.append("  %s #%-4s %-10s %-34s %-22s %s%s" % (
                    "✔" if e["winner"] else " ", e["step"], e["method"], e["key"], (e.get("where") or {}).get("app", ""),
                    e["outcome"], (" — « %s »" % e["value"]) if e["value"] else ""))
            out.append("  → " + (_("valeur finale « %s », donnée par l'étape %s") % (ft["value"], ft["winner_step"])
                                 if ft["winner_step"] else _("aucune déclaration ne donne de valeur avec ce log")))
    out.append("")
    out.append(_("Champs obtenus :"))
    for f in r["fields"]:
        if field and f["field"].lower() != field.lower():
            continue
        out.append("  %-28s = %-40s #%s %s %s" % (f["field"], f["value"][:40], f["step"], f["key"], _w(f["where"])))
    return "\n".join(out)
