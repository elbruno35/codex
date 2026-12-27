"""Arborescence de publication de la documentation dans un dépôt Git (GitLab) : un dossier par technologie.

Organisation produite (chemins relatifs à la racine du dépôt) :

    README.md                         index des technologies (liens relatifs vers chaque dossier)
    <slug>/README.md                  documentation lisible de la technologie ; titre = nom de la technologie
    <slug>/technology.json            données de la technologie (tableaux du tableau de bord, schémas SVG)
    _codex/manifest.json              liste des fichiers gérés par l'export (périmètre des suppressions)
    _codex/README.md                  contrôles, surcouches et TA métriques (lecture dans GitLab)
    _codex/controls.json              toutes les alertes + liste des TA qui ont un bilan de surcouches
    _codex/overlay/<fichier>.json     bilan des surcouches d'un TA
    _codex/metrics/index.json         fonctionnement des métriques + TA métriques
    _codex/metrics/<fichier>.json     documentation d'un TA métrique (sans données observées)
    _codex/sourcetypes.json           sourcetypes connus (explorateur) + fichier de chacun
    _codex/sourcetypes/<fichier>.json traitement du log et déclarations des champs d'un sourcetype

Le regroupement en technologies est celui de l'Analyzer : il applique déjà les choix de la page
d'administration de l'app (renommage, fusion, TA multi-technologies, TA métriques, TA exclus).
Le site GitLab Pages (.codex-site/, voir publish_site) découvre les technologies en parcourant les dossiers.

Sortie DÉTERMINISTE : pour une même configuration, les octets produits sont identiques (clés triées,
aucune date dans les fichiers). C'est ce qui permet de ne committer que ce qui a réellement changé ; la
date et l'auteur de l'export vont dans le message de commit.

Le contenu des tableaux vient d'un « fournisseur » (objet passé à build_tree) : dans l'app Splunk, les
lignes de la commande | codex (mêmes colonnes que le tableau de bord) ; voir codex_publish dans l'app.
"""
import hashlib      # suffixe stable des noms de fichiers de sourcetypes et d'apps
import json         # sérialisation des données
import re           # slugs et échappement Markdown
import unicodedata  # suppression des accents des slugs

from .i18n import _, get_lang

SCHEMA_TECH = "codex.technology/1"
SCHEMA_MANIFEST = "codex.manifest/1"
GENERATOR = "codex"
RESERVED = ("public", "node_modules")  # noms interdits pour un dossier de technologie
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
TABLE_MODES = ("apps", "alerts", "diverters", "indexes", "inputs", "sourcetypes", "fields", "index", "cim")


def slugify(name):
    """Nom de dossier stable d'une technologie : sans accents, minuscules, tirets ; 63 caractères au plus.

    Ne commence jamais par « _ » ni « . » (préfixes réservés à _codex/ et .codex-site/)."""
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:63].strip("-")
    if not s or s in RESERVED:
        s = "tech-" + (s or hashlib.sha1((name or "").encode("utf-8")).hexdigest()[:8])
    return s


def assign_slugs(techs):
    """{clé de technologie: slug unique}. techs : liste de {key, name}. Collision : suffixe -2, -3…
    attribué dans l'ordre alphabétique des noms (stable d'un export à l'autre)."""
    out, used = {}, set()
    for t in sorted(techs, key=lambda x: ((x.get("name") or "").lower(), x["key"])):
        base = slugify(t.get("name") or t["key"])
        s, i = base, 2
        while s in used:
            s = "%s-%d" % (base[:60], i)
            i += 1
        used.add(s)
        out[t["key"]] = s
    return out


def file_stem(name):
    """Nom de fichier sûr et unique pour un sourcetype ou une app (« : », « / », casse…) :
    slug lisible + 8 caractères d'empreinte du nom exact."""
    return "%s-%s" % (slugify(name)[:50], hashlib.sha1((name or "").encode("utf-8")).hexdigest()[:8])


def _clean(o):
    """Objet sérialisable et déterministe : ensembles triés, tuples en listes, clés « resolution » retirées."""
    if isinstance(o, dict):
        return dict((str(k), _clean(v)) for k, v in o.items() if k != "resolution")
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (set, frozenset)):
        return sorted(_clean(v) for v in o)
    return o


def _compact(o):
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _lines(o, depth=0):
    """Sérialisation « un enregistrement par ligne » : dictionnaires développés jusqu'à la profondeur 2,
    listes d'objets développées jusqu'à la profondeur 3 (une ligne par élément), le reste en JSON compact."""
    ind, sub = " " * depth, " " * (depth + 1)
    if isinstance(o, dict) and o and depth < 2:
        return "{\n" + ",\n".join("%s%s:%s" % (sub, json.dumps(k, ensure_ascii=False), _lines(o[k], depth + 1))
                                   for k in sorted(o)) + "\n" + ind + "}"
    if isinstance(o, list) and o and depth < 3 and any(isinstance(x, (dict, list)) for x in o):
        return "[\n" + ",\n".join(sub + _compact(x) for x in o) + "\n" + ind + "]"
    return _compact(o)


def json_bytes(obj):
    """JSON compact et lisible en diff : une ligne par enregistrement (ligne de tableau, schéma, champ), clés
    triées, accents conservés. Environ 40 % plus petit que l'indentation complète, tout en gardant des diffs
    Git ligne à ligne exploitables."""
    return (_lines(_clean(obj)) + "\n").encode("utf-8")


# --- Markdown ------------------------------------------------------------------------------------------

def _cell(v):
    """Valeur de cellule Markdown : listes jointes, « | » échappé, retours à la ligne en <br>."""
    if v is None:
        return ""
    if isinstance(v, (list, tuple, set)):
        v = ", ".join(str(x) for x in v)
    s = str(v).replace("\\", "\\\\").replace("|", "\\|").replace("\r", "")
    return s.replace("\n", "<br>")


def md_table(heads, rows):
    """Tableau Markdown (GitLab Flavored Markdown). heads : en-têtes ; rows : listes de valeurs."""
    if not rows:
        return "_%s_\n" % _("Aucune donnée.")
    out = ["| " + " | ".join(_cell(h) for h in heads) + " |", "|" + "---|" * len(heads)]
    for r in rows:
        out.append("| " + " | ".join(_cell(v) for v in r) + " |")
    return "\n".join(out) + "\n"


def _sev_order(sev):
    return {"bloquant": 0, "blocking": 0, "attention": 1, "warning": 1}.get((sev or "").lower(), 2)


def tech_markdown(name, description, tables, ctx):
    """README.md d'un dossier de technologie. Le titre (# …) est le nom de la technologie.

    tables : lignes de la commande | codex par mode (apps, alerts, sourcetypes, indexes, inputs, fields,
    index, diverters). ctx : {version, source_label, pages_url, key}."""
    L = ["# %s" % name, ""]
    if description and description != name:
        L += [description, ""]
    L += ["> " + _("Documentation générée par CODEX %s à partir de la configuration « %s ». Ne pas modifier :"
                   " ce fichier est remplacé à chaque export.") % (ctx["version"], ctx["source_label"]), ""]
    if ctx.get("pages_url"):
        L += ["[%s](%s/v/ta.html?tech=%s)" % (_("Ouvrir dans le site de documentation (schémas, champs, explorateur)"),
                                               ctx["pages_url"].rstrip("/"), ctx["key"]), ""]
    apps = tables.get("apps") or []
    sts = tables.get("sourcetypes") or []
    alerts = sorted(tables.get("alerts") or [], key=lambda a: (_sev_order(a.get("severite")), a.get("controle") or ""))
    L += ["## " + _("Synthèse"), "",
          md_table([_("TA"), _("Sourcetypes finaux"), _("Alertes")],
                   [[len(apps), len([s for s in sts if s.get("role") == _("final")]), len(alerts)]]), ""]
    L += ["## " + _("TA impliqués"), "",
          md_table([_("TA"), _("Libellé"), _("Version"), _("Rôle")],
                   [[a.get("TA"), a.get("libelle"), a.get("version"), a.get("role")] for a in apps]), ""]
    L += ["## " + _("Sourcetypes"), "",
          md_table([_("Sourcetype"), _("Rôle"), _("Collecte"), _("Vers"), _("Provenance"), _("Champs"), _("CIM")],
                   [[s.get("sourcetype"), s.get("role"), s.get("collecte"), s.get("vers"), s.get("provenance"),
                     s.get("nb_champs"), s.get("cim")] for s in sts]), ""]
    idx = tables.get("indexes") or []
    L += ["## " + _("Index déclarés"), "",
          md_table([_("Sourcetype"), _("Index"), _("Condition"), _("Origine"), _("Entrée")],
                   [[r.get("sourcetype"), r.get("index"), r.get("condition"), r.get("origine"), r.get("entree")]
                    for r in idx]), ""]
    inputs = tables.get("inputs") or []
    if inputs:
        L += ["## " + _("Inputs API (heavy forwarders)"), "",
              md_table([_("Origine"), _("TA"), _("Stanza"), _("Index"), _("Sourcetype"), _("Désactivé")],
                       [[r.get("hf"), r.get("app"), r.get("stanza"), r.get("index"), r.get("sourcetype"), r.get("disabled")]
                        for r in inputs]), ""]
    div = tables.get("diverters") or []
    if div:
        L += ["## " + _("TA d'autres technologies qui peuvent détourner des logs"), "",
              md_table([_("TA"), _("Sourcetype source"), _("Redirigé vers"), _("Technologie cible")],
                       [[d.get("TA"), d.get("source"), d.get("vers"), d.get("technologie_cible")] for d in div]), ""]
    L += ["## " + _("Alertes"), "",
          md_table([_("Sévérité"), _("Contrôle"), _("Sourcetype"), _("Constat")],
                   [[a.get("severite"), a.get("controle"), a.get("sourcetype"), a.get("constat")] for a in alerts]), ""]
    cim = tables.get("cim") or []
    if cim:
        L += ["## " + _("Couverture des champs CIM"), "",
              md_table([_("Sourcetype"), _("Data model"), _("Dataset"), _("Couverture"), _("Champs manquants")],
                       [[r.get("sourcetype"), r.get("modele"), r.get("dataset"), "%s (%s %%)" % (r.get("couverture"), r.get("pct")),
                         ", ".join(r.get("manquants") or [])] for r in cim]), ""]
    # Champs : un bloc repliable par sourcetype final (les tableaux peuvent être longs).
    fields = tables.get("fields") or []
    if fields:
        L += ["## " + _("Champs créés — ordre d'évaluation"), ""]
        by = {}
        for r in fields:
            by.setdefault(r.get("sourcetype"), []).append(r)
        for st in sorted(by):
            L += ["<details><summary><b>%s</b> — %s</summary>" % (_cell(st), _("%d déclaration(s)") % len(by[st])), "",
                  md_table([_("Champ"), _("Méthode"), _("Phase"), _("Ordre"), _("Configuration"), _("Défini dans"), _("Ligne")],
                           [[r.get("champ"), r.get("methode"), r.get("phase"), r.get("ordre"), r.get("configuration"),
                             r.get("definie_dans"), r.get("ligne")] for r in by[st]]),
                  "</details>", ""]
    index = tables.get("index") or []
    if index:
        L += ["## " + _("Directives d'indexation effectives"), "",
              md_table([_("Sourcetype"), _("Étape"), _("Directive"), _("Valeur"), _("Défini dans"), _("Ligne")],
                       [[r.get("sourcetype"), r.get("etape"), r.get("directive"), r.get("valeur"), r.get("definie_dans"),
                         r.get("ligne")] for r in index]), ""]
    return "\n".join(L).rstrip() + "\n"


def root_markdown(entries, ctx, n_alerts, metric_tas):
    """README.md racine : index des technologies avec liens relatifs vers chaque dossier."""
    L = ["# " + _("Documentation des TA Splunk"), "",
         "> " + _("Généré par CODEX %s à partir de la configuration « %s ». Un dossier par technologie (regroupement"
                  " défini dans la page Configuration de l'app) : README.md (documentation) et technology.json"
                  " (données).") % (ctx["version"], ctx["source_label"]), ""]
    if ctx.get("pages_url"):
        L += ["[%s](%s)" % (_("Site de documentation (GitLab Pages)"), ctx["pages_url"]), ""]
    L += ["## " + _("Technologies"), "",
          md_table([_("Technologie"), _("Dossier"), _("TA"), _("Sourcetypes"), _("Alertes")],
                   [["[%s](%s/README.md)" % (e["name"].replace("]", "\\]"), e["slug"]), "`%s/`" % e["slug"],
                     ", ".join(e["apps"]), e["n_sourcetypes"], e["n_alerts"]] for e in entries]), ""]
    L += ["## " + _("Vues transverses"), "",
          "- [%s](_codex/README.md) — %s" % (_("Contrôles, surcouches et TA métriques"),
                                            _("%d alerte(s), %d TA métrique(s)") % (n_alerts, len(metric_tas))), ""]
    return "\n".join(L).rstrip() + "\n"


def codex_markdown(alerts, overlay_apps, metric_tas, ctx, gov=None):
    """_codex/README.md : contrôles (toutes les alertes), TA avec bilan de surcouches, TA métriques,
    synthèse de gouvernance des knowledge objects (détail dans governance.json)."""
    counts = {}
    for a in alerts:
        counts[a.get("severite")] = counts.get(a.get("severite"), 0) + 1
    L = ["# " + _("Contrôles, surcouches et TA métriques"), "",
         "> " + _("Généré par CODEX %s. Données transverses utilisées par le site de documentation.") % ctx["version"], "",
         "## " + _("Contrôles"), "",
         md_table([_("Sévérité"), _("Nombre")], [[k, counts[k]] for k in sorted(counts, key=_sev_order)]), "",
         md_table([_("Sévérité"), _("Contrôle"), _("Technologies"), _("Sourcetype"), _("Constat")],
                  [[a.get("severite"), a.get("controle"), a.get("technologie"), a.get("sourcetype"), a.get("constat")]
                   for a in sorted(alerts, key=lambda a: (_sev_order(a.get("severite")), a.get("controle") or ""))]), "",
         "## " + _("Surcouches"), "",
         md_table([_("TA"), _("Rôle"), _("Fichier")],
                  [[o["name"], o.get("role"), "`overlay/%s`" % o["file"]] for o in overlay_apps]), "",
         "## " + _("TA métriques"), "",
         md_table([_("TA"), _("Libellé"), _("Déclaré"), _("Fichier")],
                  [[m["name"], m.get("label"), _("oui") if m.get("declared") else _("suggéré"),
                    "`metrics/%s`" % m["file"] if m.get("file") else ""] for m in metric_tas]), ""]
    if gov:
        sm = gov.get("summary") or {}
        bc = sm.get("by_code") or {}
        L += ["## " + _("Gouvernance des objets"), "",
              md_table([_("Indicateur"), _("Nombre")],
                       [[_("Apps"), sm.get("apps", 0)], [_("Objets"), sm.get("objects", 0)],
                        [_("Partagés globalement"), sm.get("global", 0)], [_("Dans local/"), sm.get("local", 0)],
                        [_("Constats"), sm.get("findings", 0)]]), "",
              md_table([_("Contrôle"), _("Nombre")], [[k, bc[k]] for k in sorted(bc, key=lambda k: (-bc[k], k))]), "",
              _("Détail : `governance.json`."), ""]
    return "\n".join(L).rstrip() + "\n"


# --- Arborescence --------------------------------------------------------------------------------------

def build_tree(provider, version, source_label, pages_url=""):
    """Construit l'arborescence complète : {chemin relatif: octets}.

    provider : objet fournissant les données dans la langue courante (voir codex_publish dans l'app) :
      technologies() -> [{key, name, description, apps, sourcetypes}] ;
      tables(key) -> {mode: [lignes]} ; figures(key) -> {id: {svg, w, h}} ;
      sourcetypes() -> [{sourcetype, tech, tech_key, roles, apps, origins, native, sources}] ;
      explain(st ou « st [source::valeur] ») -> dict ;
      alerts() -> [lignes] ; overlay_apps() -> [{name, label, role}] ; overlay(app) -> [lignes] ;
      metrics_index() -> {overview, tas} ; metrics_doc(app) -> dict ;
      governance() -> rapport de gouvernance (facultatif : _codex/governance.json).
    version : version de CODEX ; source_label : libellé de la configuration documentée ;
    pages_url : URL du site GitLab Pages (liens dans les README), facultative.
    """
    lang = get_lang()
    ctx = {"version": version, "source_label": source_label, "pages_url": (pages_url or "").rstrip("/")}
    files = {}
    techs = provider.technologies()
    slugs = assign_slugs(techs)
    entries = []
    for t in sorted(techs, key=lambda x: slugs[x["key"]]):
        slug = slugs[t["key"]]
        tables = provider.tables(t["key"])
        files["%s/technology.json" % slug] = json_bytes({
            "schema": SCHEMA_TECH, "generator": GENERATOR, "codex_version": version, "lang": lang,
            "key": t["key"], "slug": slug, "name": t["name"], "description": t.get("description") or "",
            "apps": t.get("apps") or [], "sourcetypes": t.get("sourcetypes") or [],
            "tables": tables, "figures": provider.figures(t["key"])})
        files["%s/README.md" % slug] = tech_markdown(t["name"], t.get("description"), tables,
                                                     dict(ctx, key=t["key"])).encode("utf-8")
        entries.append({"key": t["key"], "name": t["name"], "slug": slug, "apps": t.get("apps") or [],
                        "n_sourcetypes": len(t.get("sourcetypes") or []), "n_alerts": len(tables.get("alerts") or [])})
    # Données transverses (_codex/).
    alerts = provider.alerts()
    ov = []
    for a in provider.overlay_apps():
        rows = provider.overlay(a["name"])
        if not rows:
            continue
        fn = file_stem(a["name"]) + ".json"
        files["_codex/overlay/" + fn] = json_bytes({"app": a["name"], "rows": rows})
        ov.append(dict(a, file=fn))
    files["_codex/controls.json"] = json_bytes({"alerts": alerts, "overlay_apps": ov})
    mi = provider.metrics_index()
    mtas = []
    for m in mi.get("tas") or []:
        m = dict(m)
        if m.get("declared"):
            m["file"] = file_stem(m["name"]) + ".json"
            files["_codex/metrics/" + m["file"]] = json_bytes(provider.metrics_doc(m["name"]))
        mtas.append(m)
    files["_codex/metrics/index.json"] = json_bytes({"overview": mi.get("overview") or [], "tas": mtas})
    sts, stfiles = provider.sourcetypes(), {}
    for s in sts:
        # Le sourcetype, puis chacune de ses sources documentées à part (« sourcetype [source::valeur] »).
        for unit in [s["sourcetype"]] + ["%s [source::%s]" % (s["sourcetype"], x) for x in s.get("sources") or []]:
            fn = file_stem(unit) + ".json"
            files["_codex/sourcetypes/" + fn] = json_bytes(provider.explain(unit))
            stfiles[unit] = fn
    files["_codex/sourcetypes.json"] = json_bytes({"sourcetypes": sts, "files": stfiles, "native_hidden": 0})
    gov_fn = getattr(provider, "governance", None)
    gov = gov_fn() if gov_fn else None
    if gov is not None:
        files["_codex/governance.json"] = json_bytes(gov)
    files["_codex/README.md"] = codex_markdown(alerts, ov, mtas, ctx, gov).encode("utf-8")
    files["README.md"] = root_markdown(entries, ctx, len(alerts), [m for m in mtas if m.get("declared")]).encode("utf-8")
    managed = sorted(files) + ["_codex/manifest.json"]
    files["_codex/manifest.json"] = json_bytes({
        "schema": SCHEMA_MANIFEST, "generator": GENERATOR, "codex_version": version, "lang": lang,
        "source_label": source_label, "pages_url": ctx["pages_url"],
        "technologies": [{"key": e["key"], "name": e["name"], "slug": e["slug"]} for e in entries],
        "managed_files": sorted(managed)})
    return files


def is_managed_fallback(path):
    """Sans manifeste lisible (premier export sur un dépôt existant) : fichiers que l'export peut supprimer.
    Seulement README.md / technology.json d'un dossier de premier niveau, le README racine et _codex/."""
    parts = path.split("/")
    if path == "README.md" or parts[0] == "_codex":
        return True
    return len(parts) == 2 and SLUG_RE.match(parts[0]) is not None and parts[1] in ("README.md", "technology.json")


def zip_bytes(files, extra=None):
    """Archive zip déterministe de l'arborescence (dates fixes, ordre trié) : export manuel / contrôle.
    extra : autres fichiers {chemin: octets} ajoutés (ex. kit du site)."""
    import io
    import zipfile
    allf = dict(files)
    allf.update(extra or {})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(allf):
            zi = zipfile.ZipInfo(p, date_time=(2020, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            z.writestr(zi, allf[p])
    return buf.getvalue()
