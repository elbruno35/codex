"""Modèle de document d'une technologie (indépendant du format de sortie).

build() transforme le modèle d'analyse d'une technologie (dictionnaire produit par
Analyzer.technology) en une liste ordonnée de blocs génériques, que export.py (HTML, JSON)
et docx.py (Word) traduisent ensuite dans leur format. Types de blocs (tuples) :
- ("title", texte) / ("subtitle", texte) : titre et sous-titre du document ;
- ("h1" | "h2" | "h3", texte) : titres de section ;
- ("p", texte) : paragraphe ;
- ("bullets", [textes]) : liste à puces ;
- ("meta" | "kpis", [(libellé, valeur)]) : tableau clé / valeur (cartouche, indicateurs) ;
- ("table", en-têtes, lignes, largeurs en DXA[, kind]) : tableau ; les largeurs sont en twips (DXA),
  leur somme vaut 15398 = largeur utile d'une page A4 paysage (docx.CONTENT_W) ; kind optionnel
  (« alerts », « fields », « summary ») pilote la mise en forme ;
- ("figure", id, légende, largeur, hauteur) : schéma, dessiné par diagram (dimensions en pixels).

Sections produites : présentation (cartouche, indicateurs, TA), cheminement du log (schéma macro),
alertes, traitement à l'indexation (par sourcetype d'entrée, puis inputs HF et alias), extraction
à la recherche (par sourcetype final, avec CIM), tableau récapitulatif des champs, annexe de lecture.
"""
import datetime  # date de génération affichée dans le cartouche
import re        # extraction de la valeur DELIMS dans la configuration d'un REPORT

from . import diagram as D    # schémas : macro, détail d'indexation, ordre d'extraction, découpage en pages
from . import knowledge as K  # référentiels : liste des directives de découpage / horodatage (PARSING_KEYS)
from .i18n import _           # traduction des textes affichés (français = texte source, anglais = catalogue)

# Libellés affichés des sévérités d'alerte (clés internes en minuscules -> libellé avec majuscule).
# Les libellés servent aussi de clé pour la couleur des lignes d'alerte (docx.SEV_FILL, CSS sev-*).
# Libellés traduits à l'utilisation (_()) ; docx / export retrouvent la clé française par sev_key().
SEV_LABEL = {"bloquant": "Bloquant", "attention": "Attention", "info": "Info"}


def sev_key(label):
    """Libellé français d'une sévérité (« Bloquant »…) à partir de son libellé affiché, éventuellement traduit.
    Sert de clé pour la couleur des lignes d'alerte (docx.SEV_FILL, classes CSS sev-*). Libellé inconnu : inchangé."""
    for v in SEV_LABEL.values():
        if label in (v, _(v)):
            return v
    return label


def _w(w):
    """Formate l'emplacement d'une définition (« where ») en texte lisible.

    w : dictionnaire avec app, et éventuellement dir (default/local), conf, stanza, key, line.
    Retour : « app/dir/conf.conf [stanza] clé l.N », ou seulement le nom de l'app si dir est absent,
    ou "" si l'emplacement est inconnu.
    """
    if not w or not w.get("app"):
        return ""
    # Chemin complet si le dossier est connu, sinon simple nom d'app (définition sans fichier précis).
    s = "%s/%s/%s.conf [%s]" % (w["app"], w["dir"], w["conf"], w["stanza"]) if w.get("dir") else "%s" % w["app"]
    if w.get("key"):
        s += " %s" % w["key"]
    # Numéro de ligne ajouté seulement s'il est significatif ("-" = inconnu).
    if w.get("line") not in (None, "", "-"):
        s += _(" l.%s") % w["line"]
    return s


def _ovr(lst):
    """Liste les définitions écrasées (perdantes de la précédence) : « app/dir : valeur ; … ».
    Chaque valeur est tronquée à 70 caractères ; "" si la liste est vide ou None."""
    return "; ".join("%s/%s : %s" % (o["app"], o["dir"], _clip(o["value"], 70)) for o in lst or [])


def _clip(s, n=400):
    """Tronque un texte à n caractères (avec « … » final) et retire les retours chariot.
    Évite que de très longues regex ou recherches déforment les tableaux."""
    s = (s or "").replace("\r", "")
    # n - 1 caractères + « … » = n caractères au total.
    return s if len(s) <= n else s[:n - 1] + "…"


def expected_format(sd):
    """Format de log attendu, déduit des directives.

    sd : modèle d'un sourcetype final (kv_mode, fields…). Combine le KV_MODE, les extractions
    à l'indexation (INDEXED_EXTRACTIONS), les REPORT à DELIMS et les extractions par regex.
    Retour : description en clair, éléments séparés par « ; ».
    """
    parts = []
    # KV_MODE : seul le premier mot compte, en minuscules ; absent -> « auto » (valeur par défaut Splunk).
    kv = (sd.get("kv_mode") or "auto").split()[0].lower()
    # Ensemble des méthodes d'extraction présentes (EXTRACT, REPORT, EVAL…).
    kinds = set(r["method"] for r in sd["fields"])
    # REPORT utilisant DELIMS : extraction de paires délimitées (ex. CSV, clé=valeur à séparateur fixe).
    delims = [r for r in sd["fields"] if r["method"] == "REPORT" and "DELIMS" in r["config"]]
    # Description du format selon la valeur de KV_MODE.
    if kv == "json":
        parts.append(_("JSON (KV_MODE=json : champs extraits automatiquement de la structure)"))
    elif kv == "xml":
        parts.append("XML (KV_MODE=xml)")
    elif kv == "auto":
        parts.append(_("Texte avec paires clé=valeur détectées automatiquement (KV_MODE=auto)"))
    elif kv == "auto_escaped":
        parts.append(_("Paires clé=valeur avec échappements (KV_MODE=auto_escaped)"))
    elif kv == "multi":
        parts.append(_("Tableau multi-lignes (KV_MODE=multi)"))
    elif kv == "none":
        parts.append(_("Pas d'extraction automatique (KV_MODE=none)"))
    # Données structurées (CSV, JSON…) extraites dès l'indexation : on cite la 1re configuration trouvée.
    if any("INDEXED_EXTRACTIONS" in r["config"] for r in sd["fields"]):
        ie = [r["config"] for r in sd["fields"] if "INDEXED_EXTRACTIONS" in r["config"]][0]
        parts.append(_("structure extraite à l'indexation (%s)") % ie)
    if delims:
        # Récupère la valeur « DELIMS = … » (jusqu'au prochain « ; ») dans la configuration du 1er REPORT.
        d = re.search(r"DELIMS = ([^;]+)", delims[0]["config"])
        parts.append(_("paires délimitées extraites par REPORT (%s)") % (d.group(1).strip() if d else "DELIMS"))
    # Extractions par expression régulière : EXTRACT-, ou REPORT- dont le transform utilise REGEX.
    if "EXTRACT" in kinds or any(r["method"] == "REPORT" and "REGEX" in r["config"] for r in sd["fields"]):
        parts.append(_("champs positionnels extraits par regex (EXTRACT/REPORT)"))
    return " ; ".join(parts)


PAGE_RATIO = 0.58  # hauteur / largeur maximale d'une image sur une page A4 paysage (avec légende)


def build(tech, images=None, source_label="", generated=None, sliced=False):
    """Retourne (blocs, figures). figures : {id: Canvas}. images : {id: png bytes} (optionnel).

    tech : modèle d'analyse d'une technologie (Analyzer.technology) ;
    images : non utilisé pour construire les blocs (les PNG sont injectés plus tard par docx) ;
    source_label : origine de la configuration affichée dans le cartouche ;
    generated : date de génération affichée (par défaut : maintenant, « jj/mm/aaaa hh:mm ») ;
    sliced : découper les grands schémas en parties tenant sur une page (export Word).
    """
    images = images or {}
    # Format de date traduit (jj/mm/aaaa en français, aaaa-mm-jj en anglais).
    generated = generated or datetime.datetime.now().strftime(_("%d/%m/%Y %H:%M"))
    blocks = []         # blocs du document, dans l'ordre d'affichage
    figures = {}        # canevas des schémas, indexés par identifiant de figure
    add = blocks.append  # raccourci d'écriture pour ajouter un bloc

    def figure(fid, cv, caption):
        """Ajoute un schéma (canevas cv) au document, découpé en plusieurs parties si sliced.

        fid : identifiant de la figure ; caption : légende. Chaque partie reçoit un identifiant
        « fid~2 », « fid~3 »… (la 1re garde fid) et une légende « (partie i/n) ».
        """
        # Découpage en tranches de rapport hauteur/largeur ≤ PAGE_RATIO pour tenir sur une page.
        parts = D.slices(cv, PAGE_RATIO) if sliced else [cv]
        for i, part in enumerate(parts):
            pid = fid if i == 0 else "%s~%d" % (fid, i + 1)
            cap = caption if len(parts) == 1 else _("%s (partie %d/%d)") % (caption, i + 1, len(parts))
            figures[pid] = part
            # Hauteur : celle de la vue (vh) pour une tranche, sinon la hauteur totale du canevas.
            add(("figure", pid, cap, part.w, part.vh if part.vh is not None else part.h))

    # --- Données de synthèse utilisées par la présentation ---
    # Sourcetypes finaux (après réécritures éventuelles à l'indexation).
    sts = tech["sourcetypes"]
    # Nombre de champs documentés : tous les champs sauf les champs dynamiques (méthode « DYN »).
    n_fields = sum(len([r for r in s["fields"] if r["method"] not in ("DYN",)]) for s in sts)
    # Décompte des alertes par sévérité.
    sev = {}
    for a in tech["alerts"]:
        sev[a["severity"]] = sev.get(a["severity"], 0) + 1
    # Modes de collecte distincts : ceux des chaînes d'indexation, à défaut ceux des sourcetypes.
    modes = sorted(set(c["collection"] for c in tech["chains"])) or sorted(set(s["collection"] for s in sts))

    # --- En-tête : titre, sous-titre et cartouche ---
    add(("title", tech["name"]))
    add(("subtitle", _("Traitement des logs dans Splunk — documentation générée automatiquement")))
    add(("meta", [(_("Généré le"), generated), (_("Source de configuration"), source_label or "—"),
                  (_("TA analysés"), ", ".join(a["name"] for a in tech["apps"])),
                  (_("Référentiel CIM"), tech.get("cim_source", ""))]))

    # --- Section 1 : présentation ---
    # --- Où modifier ? : TA impliqués par précédence (indexation / recherche), en tête de document ---
    add(("h1", _("Où modifier la configuration ?")))
    add(("p", _("Pour chaque flux, les TA impliqués sont affichés de gauche à droite, du moins prioritaire au plus "
              "prioritaire : le TA le plus à droite (★) porte la configuration qui s'applique, c'est là qu'il faut "
              "créer ou surcharger. Ligne Indexation : précédence globale (000_ gagne, zzz_ perd), sur le tier qui "
              "parse le flux. Ligne Recherche : précédence app/user (zzz_ gagne). Pour une surcharge, seuls les "
              "noms des clés ou des champs concernés sont indiqués ; le détail est dans les sections suivantes.")))
    figure("where", D.where_diagram(tech), _("Où modifier ? — TA par précédence"))

    add(("h1", _("1. Présentation")))
    # Description de la technologie, ou indication de l'endroit où la renseigner si elle est absente.
    add(("p", tech["description"] or _("Description absente du TA (app.conf [launcher] description, ou codex.conf "
                                        "[codex] description).")))
    # Indicateurs clés ; les sourcetypes d'entrée incluent ceux reçus d'une autre technologie (upstream).
    add(("kpis", [(_("Sourcetypes d'entrée"), str(len(tech["entries"]) + len(tech.get("upstream", [])))),
                  (_("Sourcetypes finaux"), str(len(sts))),
                  (_("Alias (rename)"), str(len(tech["aliases"]))),
                  (_("Champs documentés"), str(n_fields)),
                  (_("Alertes"), _("%d bloquant · %d attention · %d info") % (sev.get("bloquant", 0), sev.get("attention", 0),
                                                                      sev.get("info", 0)))]))
    add(("p", _("Mode(s) de collecte : ") + "; ".join(modes)))
    # Tableau des TA impliqués (au plus 6 inputs modulaires listés par TA pour limiter la hauteur).
    add(("h2", _("TA impliqués")))
    rows = []
    for a in tech["apps"]:
        rows.append([a["name"], a["label"], a["version"] or "—", a["role"], a["root"] or "—",
                     ", ".join(a["modular_inputs"][:6]) or "—"])
    add(("table", [_("TA (dossier)"), _("Libellé"), _("Version"), _("Rôle"), _("Dossier GitLab"), _("Inputs modulaires")], rows,
         [2600, 3600, 1200, 2600, 1700, 3698]))
    # TA d'autres technologies qui reconnaissent leurs logs dans un sourcetype de celle-ci (ex. TA Cisco officiels
    # sur [syslog]) : présentés à part, hors de la liste des TA et des schémas.
    if tech.get("diverters"):
        add(("h2", _("TA d'autres technologies qui peuvent détourner des logs")))
        add(("p", _("Ces TA n'appartiennent pas à cette technologie mais appliquent, à l'indexation, une réécriture de "
                    "sourcetype sur un de ses sourcetypes : un événement qui correspond à leur REGEX quitte cette "
                    "technologie. Ils ne figurent ni dans la liste des TA ni dans les schémas ; une modification de "
                    "leurs transforms peut toutefois changer ce que reçoit cette technologie.")))
        rows = []
        for d in tech["diverters"]:
            for r in d["redirects"]:
                rows.append([d["name"], d["declared_techs"], r["source"], ", ".join(r["targets"]),
                             ", ".join(r["techs"]), d["version"] or "—"])
        add(("table", [_("TA (dossier)"), _("Technologies du TA"), _("Sourcetype source"), _("Redirigé vers"),
                       _("Technologie cible"), _("Version")], rows, [2800, 2200, 2400, 3800, 2400, 1798]))

    # --- Section 2 : cheminement du log (schéma macro de bout en bout) ---
    add(("h1", _("2. Cheminement du log")))
    add(("p", _("Vue d'ensemble : collecte, parsing (indexeurs pour les flux HEC, heavy forwarders pour les inputs API), indexation, extraction à la recherche "
              "sur les search heads et correspondance CIM. Les conditions de redirection figurent sur les flèches.")))
    figure("macro", D.macro(tech), _("Schéma macro — cheminement des logs %s") % tech["name"])

    # --- Section 3 : alertes produites par les contrôles automatiques ---
    add(("h1", _("3. Alertes et points d'attention")))
    if tech["alerts"]:
        rows = [[_(SEV_LABEL[a["severity"]]), a["code"], a["message"], a["where"]] for a in tech["alerts"]]
        # kind « alerts » : fond de la 1re cellule coloré selon la sévérité.
        add(("table", [_("Sévérité"), _("Contrôle"), _("Constat"), _("Emplacement")], rows, [1300, 2600, 8098, 3400],
             "alerts"))
    else:
        add(("p", _("Aucune anomalie détectée par les contrôles automatiques.")))

    # --- Section 4 : traitement à l'indexation (contexte global de précédence) ---
    add(("h1", _("4. Traitement à l'indexation")))
    add(("p", _("Tier de parsing : les flux syslog arrivent par le relais sur les collecteurs HEC des indexeurs, qui "
              "portent tous les TA sauf ceux déployés uniquement sur les HF ; les inputs API et les imports manuels "
              "sont parsés par les heavy forwarders, qui portent tous les TA. La configuration effective ci-dessous "
              "est calculée pour le tier qui parse réellement chaque flux.")))
    add(("p", _("Précédence appliquée : contexte global. system/local, puis tous les <app>/local par ordre ASCII "
              "croissant du nom d'app, puis tous les <app>/default, puis system/default. Une app « 000_… » gagne, "
              "une app « zzz_… » perd, sauf si sa valeur est dans local/ et l'autre dans default/.")))
    # Une sous-section par chaîne d'indexation (un sourcetype d'entrée et son traitement).
    for ch in tech["chains"]:
        title = ch["sourcetype"]
        # Entrée reçue d'une autre technologie (TA pivot qui réécrit vers celle-ci).
        if ch.get("upstream"):
            title += _(" (entrée de la technologie %s)") % (ch.get("upstream_tech") or "?")
        add(("h2", _("Entrée : ") + title))
        add(("p", _("Collecte : %s. Parsing : %s.") % (ch["collection"], ch.get("tier", ""))))
        # Stanzas [source::…] qui attribuent ce sourcetype, le cas échéant.
        if ch.get("assigned_by_source"):
            add(("p", _("Sourcetype attribué par : %s.") % ", ".join(ch["assigned_by_source"])))
        # Schéma détaillé seulement s'il y a un traitement à montrer (SEDCMD, TRANSFORMS ou RULESET).
        if ch["sedcmd"] or ch["transforms"] or ch["rulesets"]:
            figure("chain:" + ch["sourcetype"], D.chain_detail(ch), _("Schéma détaillé — indexation de %s") % ch["sourcetype"])
        # Index de destination : index par défaut (relais / inputs HF), puis redirections par TRANSFORMS.
        add(("h3", _("Index de destination")))
        irows = []
        for d in ch.get("default_indexes", []):
            # Au plus 15 hôtes listés, « … » s'il y en a davantage ; le nombre total est indiqué avant.
            irows.append([d["index"], _("par défaut"), "%d — %s" % (d["count"], ", ".join(d["hosts"][:15]) +
                                                               (" …" if len(d["hosts"]) > 15 else "")), d["origin"]])
        if not ch.get("default_indexes"):
            # Index par défaut inconnu : il dépend de sources externes non fournies à l'outil.
            irows.append([_("(non renseigné)"), _("par défaut"), "—",
                          ch.get("missing_index_reason") or _("lookup des relais ou inputs des HF non fournis à l'outil")])
        for it in ch["indexes"]:
            irows.append([it["index"], (_("si REGEX ") + it["condition"]) if it["condition"] else _("toujours"),
                          "—", "TRANSFORMS %s" % it["via"]])
        add(("table", [_("Index"), _("Condition"), _("Hôtes / inputs"), _("Origine")], irows, [2600, 5398, 4400, 3000]))
        # Flux HEC (endpoint /event) : les directives de découpage / horodatage ne s'appliquent pas.
        hec = ch.get("collection_mode") == "hec"
        # Directives effectives de props.conf, regroupées par famille.
        rows = []
        for p in ch["parsing"]:
            # Directive de parsing (K.PARSING_KEYS) sur flux HEC : déclarée, utile en import manuel seulement.
            status = _("Déclaré — appliqué en import manuel uniquement (HEC /event)") if hec and p["key"] in K.PARSING_KEYS \
                else _("Appliqué")
            rows.append([p["key"], _clip(p["value"], 300), _w(p["where"]), _ovr(p["overridden"]) or "—", status])
        for s in ch["sedcmd"]:
            rows.append([s["key"], _clip(s["value"], 300), _w(s["where"]), _ovr(s["overridden"]) or "—", _("Appliqué")])
        for t in ch["transforms"]:
            # TRANSFORMS- : signalé si l'une des stanzas transforms référencées est introuvable.
            rows.append([t["key"], t["value"], _w(t["where"]), _ovr(t["overridden"]) or "—",
                         _("Appliqué") if not any(a.get("missing") for a in t["actions"]) else _("Référence(s) introuvable(s)")])
        for r in ch["rulesets"]:
            # RULESET- (ingest actions) : même contrôle de référence que les TRANSFORMS-.
            rows.append([r["key"], _clip(r["value"], 300), _w(r["where"]), _ovr(r["overridden"]) or "—",
                         _("Appliqué") if not any(a.get("missing") for a in r["actions"]) else _("Règle(s) introuvable(s)")])
        for o in ch["other"]:
            rows.append([o["key"], _clip(o["value"], 200), _w(o["where"]), _ovr(o["overridden"]) or "—", "—"])
        if rows:
            add(("h3", _("Directives effectives (props.conf, contexte global)")))
            # 5 colonnes dont la 2e commence par « Valeur » (ou sa traduction) : docx affiche cette colonne en chasse fixe.
            add(("table", [_("Directive"), _("Valeur effective"), _("Définie dans"), _("Valeurs écrasées"), _("Statut")], rows,
                 [2600, 4600, 3600, 2898, 1700]))
        # Écarts entre la configuration vue par les HF et celle vue par les indexeurs.
        if ch.get("hf_diff"):
            add(("h3", _("Écarts pour un import manuel sur HF")))
            add(("p", _("Ces directives proviennent de TA déployés uniquement sur les HF : elles s'appliquent à un "
                        "import manuel sur HF mais pas aux flux HEC parsés par les indexeurs.")))
            # idx_value None : la directive n'existe pas du tout sur les indexeurs.
            add(("table", [_("Directive"), _("Valeur sur HF (import)"), _("Valeur sur les indexeurs"), _("Définie dans")],
                 [[d["key"], _clip(d["hf_value"], 300), _clip(d["idx_value"], 300) if d["idx_value"] is not None
                   else _("non appliquée"), _w(d["where"])] for d in ch["hf_diff"]], [3000, 4700, 3998, 3700]))
        # Détail des stanzas transforms appelées (TRANSFORMS- puis RULESET-), dans l'ordre d'application.
        trows = []
        for t in ch["transforms"] + ch["rulesets"]:
            for a in t["actions"]:
                if a.get("missing"):
                    # Stanza absente : présente seulement sur les HF (hf_only) ou introuvable partout.
                    trows.append([a["name"], t["key"], _("ABSENT DES INDEXEURS (défini dans %s)") % ", ".join(a["hf_only"])
                                  if a.get("hf_only") else _("INTROUVABLE"), "—", "—"])
                    continue
                # Configuration brute de la stanza : « clé = valeur ; … », valeurs tronquées à 160 caractères.
                cfg = " ; ".join("%s = %s" % (k, _clip(v, 160)) for k, v in a["raw"].items())
                # Effet : cibles « DEST_KEY → valeur », sinon champs produits, sinon type d'action.
                eff = ", ".join("%s → %s" % (k, v) for k, v in a["targets"]) or (
                    ", ".join(a["fields"]) if a["fields"] else a.get("kind", ""))
                trows.append([a["name"], t["key"], cfg, eff, _("conditionnel") if a.get("conditional") else _("toujours")])
        if trows:
            add(("h3", _("Transforms appliqués, dans l'ordre")))
            add(("table", [_("Stanza transforms"), _("Appelée par"), _("Configuration"), _("Effet"), _("Condition")], trows,
                 [2700, 2400, 6098, 2900, 1300]))
        # Sourcetypes finaux produits par cette entrée (réécritures conditionnelles ou non).
        if ch["finals"]:
            frows = []
            for f in ch["finals"]:
                # Condition : « sinon (inchangé) » pour le sourcetype d'origine conservé (self) ;
                # « si REGEX … » (+ groupe de capture éventuel) pour une réécriture conditionnelle ;
                # « toujours » pour une réécriture inconditionnelle.
                frows.append([f["sourcetype"], _("sinon (inchangé)") if f.get("self") else (
                    (_("si REGEX %s%s") % (f["condition"], _(" — capture « %s »") % f["capture"] if f.get("capture") else ""))
                    if f.get("condition") else _("toujours")), f.get("via") or "—"])
            add(("h3", _("Sourcetypes produits")))
            add(("table", [_("Sourcetype final"), _("Condition"), _("Transform")], frows, [4000, 8398, 3000]))

    # Inputs des heavy forwarders (fournis à l'outil) : index et sourcetype des collectes API.
    # Sourcetypes déclarés par les TA mais qui ne reçoivent aucun événement (collecte HF sans input actif, ou
    # produits uniquement par de tels flux) : simplement listés, sans documentation de champs.
    if tech.get("unused"):
        add(("h2", _("Sourcetypes déclarés mais non utilisés")))
        add(("p", _("Ces sourcetypes existent dans la configuration des TA mais ne reçoivent aucun événement : aucun "
                    "input actif ne les collecte et aucun flux utilisé ne les produit par réécriture.")))
        add(("table", [_("Sourcetype"), _("TA"), _("Raison")],
             [[u["sourcetype"], ", ".join(u["apps"]) or "—", u["reason"]] for u in tech["unused"]],
             [3600, 3600, 8198]))
    if tech.get("hf_inputs"):
        add(("h2", _("Inputs API sur les heavy forwarders")))
        add(("p", _("Inputs de collecte API exécutés sur les HF. Ils sont lus dans les inputs.conf des TA analysés "
                  "(default/ et local/, précédence globale comme btool) et, s'il a été fourni, dans l'export btool / "
                  "CSV des HF, qui fait alors foi. Ils fixent l'index et, s'il est indiqué, le sourcetype des "
                    "collectes API.")))
        # Colonnes : origine (inputs.conf des TA ou nom du HF), TA, stanza, index, sourcetype, état, intervalle,
        # fichier et ligne d'où vient la valeur d'index retenue.
        add(("table", [_("Source"), _("TA"), _("Input"), _("Index"), _("Sourcetype"), _("Désactivé"), _("Intervalle"),
                       _("Déclaration")],
             [[r["hf"], r["app"], r["stanza"], r["index"], r["sourcetype"] or _("(fixé par l'input)"), r["disabled"],
               r["interval"] or "—", r.get("where") or "—"] for r in tech["hf_inputs"]],
             [1500, 1900, 3300, 1500, 2000, 900, 1000, 3298]))
    # Sourcetypes alias (directive rename) : simples renommages, sans configuration propre.
    if tech["aliases"]:
        add(("h2", _("Sourcetypes alias (rename)")))
        add(("p", _("Ces sourcetypes n'ont pas de configuration propre : à la recherche, ils apparaissent sous le nom "
                    "cible et reçoivent les extractions de celui-ci.")))
        add(("table", [_("Sourcetype"), _("Renommé en"), _("Défini dans")],
             [[a["sourcetype"], a["rename"], _w(a["where"])] for a in tech["aliases"]], [4000, 4000, 7398]))

    def fields_table(frows):
        """Tableau des champs, trié par ordre d'évaluation, puis méthode, puis nom de champ."""
        rows = []
        for r in sorted(frows, key=lambda r: (r["order"], r["method"], r["field"])):
            # Remarques : concaténation des éléments non vides (condition, note, valeurs écrasées).
            rows.append([r["field"], r["method_label"], _("Indexation") if r["phase"] == "index" else _("Recherche"),
                         _clip(r["config"], 500), ", ".join(r["sources"][:6]) or "—", _w(r["where"]) or "—",
                         ", ".join(r["cim"]) or "—",
                         "; ".join(x for x in [r["condition"], r["note"],
                                               (_("écrase : ") + _ovr(r["overridden"])) if r["overridden"] else ""] if x) or "—"])
        # kind « fields » : 1re colonne en gras, colonnes techniques en chasse fixe.
        add(("table", [_("Champ"), _("Méthode"), _("Phase"), _("Configuration"), _("Champ(s) source"), _("Définie dans"),
                       _("CIM"), _("Remarques")],
             rows, [1700, 1500, 1000, 4100, 1500, 2600, 1500, 1498], "fields"))

    def cim_table(cim, title, level="h3"):
        """Correspondance CIM : seuls les eventtypes porteurs d'au moins un tag sont retenus."""
        cim = [c for c in cim if c["tags"]]
        if cim:
            add((level, title))
            add(("table", [_("Eventtype"), _("Recherche"), _("Tags"), _("Data model / dataset")],
                 [[c["eventtype"], _clip(c["search"], 200), ", ".join(c["tags"]),
                   ", ".join("%s.%s" % (d["model"], d["dataset"]) for d in c["datasets"]) or "—"] for c in cim],
                 [3000, 6398, 3000, 3000]))

    # --- Section 5 : extraction à la recherche (contexte app/user de précédence) ---
    add(("h1", _("5. Extraction à la recherche (search heads)")))
    add(("p", _("Précédence appliquée : contexte app/user. Pour chaque app, par ordre ASCII décroissant, local puis "
              "default, uniquement pour les objets exportés (export = system). Une app « zzz_… » gagne. Ordre "
              "d'évaluation : EXTRACT → REPORT → KV_MODE → FIELDALIAS → EVAL → LOOKUP ; les EVAL- sont "
              "indépendants les uns des autres.")))
    # Une sous-section par sourcetype final.
    for sd in sts:
        add(("h2", _("Sourcetype : ") + sd["sourcetype"]))
        # Cartouche du sourcetype : format attendu, KV_MODE (et son emplacement), provenance, collecte,
        # stanzas props.conf appliquées (avec leur contexte éventuel entre parenthèses).
        info = [(_("Format de log attendu"), expected_format(sd)),
                ("KV_MODE", "%s%s" % (sd["kv_mode"], " — " + _w(sd["kv_where"]) if sd.get("kv_where") else "")),
                (_("Provenance"), (_("réécriture depuis ") + ", ".join(sd["from"])) if sd["from"] else _("sourcetype d'entrée")),
                (_("Collecte"), sd["collection"]),
                (_("Stanzas appliquées"), ", ".join("[%s]%s" % (s, " (" + c + ")" if c else "") for s, c in sd["search_stanzas"]))]
        if sd.get("foreign"):
            # Sourcetype appartenant à une autre technologie mais atteint par cette entrée.
            info.append((_("Remarque"), _("sourcetype défini par une autre technologie (%s)%s") % (
                sd["tech"], _(" ; %d autre(s) chemin(s) d'arrivée propre(s) à cette technologie, documenté(s) avec "
                              "elle") % sd["other_paths"] if sd.get("other_paths") else "")))
        if sd["dynamic"]:
            info.append((_("Champs dynamiques"), "; ".join(sd["dynamic"])))
        if sd.get("sources"):
            # Distinction par source : les champs ci-dessous sont communs ; ceux de chaque source suivent.
            info.append((_("Sources documentées à part"), ", ".join(x["source"] for x in sd["sources"])))
        add(("meta", info))
        # Tous les chemins par lesquels un événement obtient ce sourcetype.
        if sd.get("paths"):
            add(("h3", _("Chemins d'arrivée")))
            add(("p", _("Toutes les façons dont un événement prend ce sourcetype : arrivée directe, ou réécriture par "
                        "un transform, y compris depuis un TA pivot d'une autre technologie.")))
            add(("table", [_("Entrée"), _("Type"), _("Transform"), _("Condition"), _("Index"), _("Statut")],
                 [[p_["entry"], p_["type"], p_["via"] or "—", p_["condition"] or "—",
                   "; ".join(p_["indexes"]) or "—", p_["status"]] for p_ in sd["paths"]],
                 [2300, 1500, 2400, 4198, 3200, 1800]))
        # Bandeau visuel de l'ordre d'extraction des champs.
        figure("strip:" + sd["sourcetype"], D.search_strip(sd), _("Ordre d'extraction — %s") % sd["sourcetype"])
        # Tableau des champs, trié par ordre d'évaluation, puis méthode, puis nom de champ.
        fields_table(sd["fields"])
        cim_table(sd["cim"], _("Correspondance CIM"))
        # Sources documentées à part : champs propres à chaque source (les champs communs sont ci-dessus), puis
        # correspondance CIM de la source (eventtypes communs et eventtypes de cette source).
        for so in sd.get("sources") or []:
            add(("h3", _("Source : %s") % so["source"]))
            own = [r for r in so["fields"] if r["stanza"] == "source::" + so["source"]]
            add(("p", _("Champs propres à cette source, en plus des champs communs ci-dessus : %d (stanza [source::%s]).")
                 % (len(own), so["source"])))
            if own:
                fields_table(own)
            cim_table(so["cim"], _("Correspondance CIM — %s") % so["source"], "h4")

    # --- Section 6 : tableau récapitulatif de tous les champs, tous sourcetypes confondus ---
    add(("h1", _("6. Tableau récapitulatif des champs")))
    add(("p", _("Un champ par ligne et par sourcetype final, dans l'ordre d'évaluation. Les champs dynamiques "
              "(KV_MODE, DELIMS sans FIELDS, FORMAT $1::$2) sont signalés ; les champs « attendus » sont ceux "
              "que la configuration référence et qui doivent provenir de l'extraction dynamique.")))
    rows = []
    for sd in sts:
        # Même tri que dans la section 5 ; configuration tronquée plus courte (160) pour la synthèse.
        for r in sorted(sd["fields"], key=lambda r: (r["order"], r["method"], r["field"])):
            rows.append([sd["sourcetype"], r["field"], r["method_label"], _clip(r["config"], 160),
                         _w(r["where"]) or "—", ", ".join(r["cim"]) or "—"])
        for so in sd.get("sources") or []:
            for r in sorted(so["fields"], key=lambda r: (r["order"], r["method"], r["field"])):
                if r["stanza"] == "source::" + so["source"]:
                    rows.append([so["unit"], r["field"], r["method_label"], _clip(r["config"], 160),
                                 _w(r["where"]) or "—", ", ".join(r["cim"]) or "—"])
    add(("table", [_("Sourcetype"), _("Champ"), _("Méthode"), _("Configuration"), _("Définie dans"), _("CIM")], rows,
         [2200, 2000, 1800, 4698, 3000, 1700], "summary"))

    # --- Annexe : clés de lecture du document ---
    add(("h1", _("Annexe — Lecture de ce document")))
    # Chaque puce est traduite individuellement (texte source = chaîne concaténée).
    add(("bullets", [_(b) for b in [
        "Configuration effective calculée comme btool, attribut par attribut, avec deux contextes distincts : "
        "global pour l'indexation, app/user pour la recherche.",
        "« Valeurs écrasées » liste les définitions perdantes, de la plus prioritaire à la moins prioritaire.",
        "Une réécriture de sourcetype à l'indexation ne rejoue pas les directives d'indexation du sourcetype cible "
        "(découpage, temps, SEDCMD, TRANSFORMS, RULESET), sauf CLONE_SOURCETYPE.",
        "Flux HEC /event : l'événement arrive déjà découpé et horodaté ; les directives de découpage et de temps "
        "restent documentées car elles servent aux imports manuels sur les HF.",
        "Les champs dynamiques (KV_MODE, DELIMS sans FIELDS, FORMAT $1::$2, INDEXED_EXTRACTIONS) ne peuvent pas "
        "être listés à partir des fichiers seuls.",
        "Pour corriger le nom ou la description d'une technologie : default/codex.conf dans un TA, stanza [codex], "
        "clés technology et description.",
    ]]))
    return blocks, figures
