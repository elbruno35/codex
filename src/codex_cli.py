#!/usr/bin/env python3
"""codex — documentation du traitement des logs par les TA Splunk (script autonome).

Exemples :
  python codex_cli.py --root ta_all:ALL --root ta_hf:HF_SH --list
  python codex_cli.py --root ta_all:ALL --root ta_hf:HF_SH --out docs
  python codex_cli.py --root TA.zip:ALL --tech fortinet --format docx,html
  python codex_cli.py --root ... --check            # code retour 2 si alerte bloquante (CI)
  python codex_cli.py --root ... --lang en          # documents et messages en anglais
  python codex_cli.py --root ... --metric-ta Splunk_TA_nix   # TA métrique : document dédié <app>_metriques

Python 3.9+ ; bibliothèque standard uniquement. Pillow (optionnel) intègre les schémas en PNG dans le .docx.

Ce script s'exécute hors de Splunk (poste de travail, job GitLab CI) : il lit des copies des apps
(dossiers ou archives .zip) au lieu de $SPLUNK_HOME/etc/apps, puis écrit dans le dossier --out :
- un document par technologie (.docx / .html / .json selon --format) ;
- alertes.csv : toutes les alertes de contrôle, dédoublonnées, au format CSV « ; » (ouvrable dans Excel) ;
- index.html : sommaire des technologies avec liens vers les documents et compteurs d'alertes ;
- <app>_metriques.docx / .html / .json : documentation de chaque TA métrique (--metric-ta) ;
- codex_hf_inputs.csv : inputs HF consolidés (si --hf-inputs fourni), à déposer dans l'app Splunk.
Codes retour : 0 = succès, 1 = technologie demandée inconnue, 2 = alerte bloquante avec --check.
"""
import argparse  # analyse des options de la ligne de commande
import csv       # écriture de alertes.csv
import io        # ouverture de fichiers texte avec encodage explicite (UTF-8)
import json      # sortie --json de --explain / --test
import os        # chemins, création du dossier de sortie, parcours des dossiers
import sys       # sys.path, sortie d'erreur et code retour du processus
import tempfile  # dossier temporaire pour extraire les archives .zip
import zipfile   # lecture des archives .zip passées à --root

# Ajoute le dossier du script en tête du chemin d'import : le paquet « codex/ » voisin est ainsi trouvé
# quel que soit le répertoire courant d'où le script est lancé (aucune installation pip nécessaire).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Imports placés après la modification de sys.path (d'où le « noqa: E402 » pour le linter).
from codex.analyze import Analyzer  # noqa: E402  moteur : précédence des .conf, technologies, alertes
from codex import export as E  # noqa: E402  génération des documents docx / html / json et CSS commune
from codex import diagram as D  # noqa: E402  schémas ; sert ici à tester la présence de Pillow
from codex import document as DOC  # noqa: E402  libellés des sévérités (SEV_LABEL) pour alertes.csv / index.html
from codex import metrics as M  # noqa: E402  TA de type métrique : détection et documentation dédiée
from codex import i18n  # noqa: E402  langue des documents et des messages (--lang)
from codex.i18n import _  # noqa: E402  traduction des textes affichés


def _extract_zip(path):
    """Extrait une archive .zip d'apps dans un dossier temporaire et retourne le dossier à analyser.

    path : chemin de l'archive. Retour : chemin du dossier contenant directement les apps.
    Le dossier temporaire n'est pas supprimé (il reste lisible pendant toute l'exécution)."""
    tmp = tempfile.mkdtemp(prefix="codex_")  # dossier unique, ex. /tmp/codex_ab12cd
    with zipfile.ZipFile(path) as z:
        z.extractall(tmp)
    # si le zip contient un unique dossier racine qui contient les apps, descendre d'un niveau
    # (on ignore les métadonnées macOS « __MACOSX » et les fichiers cachés « . »)
    entries = [e for e in os.listdir(tmp) if not e.startswith(("__MACOSX", "."))]
    if len(entries) == 1 and os.path.isdir(os.path.join(tmp, entries[0])):
        inner = os.path.join(tmp, entries[0])
        # ... sauf si ce dossier unique est lui-même une app (il contient default/ ou local/) :
        # dans ce cas le dossier parent (tmp) est bien le dossier « contenant des apps ».
        if not os.path.isdir(os.path.join(inner, "default")) and not os.path.isdir(os.path.join(inner, "local")):
            return inner
    return tmp


def parse_roots(values):
    """Convertit les valeurs de --root (« CHEMIN:ETIQUETTE ») en liste [(chemin, étiquette)].

    values : liste de chaînes, une par option --root. Le chemin peut être un dossier ou une archive .zip
    (extraite au passage). Sans étiquette, le nom du dossier sert d'étiquette. L'étiquette indique
    le périmètre de déploiement (ex. ALL, HF_SH) et sert à --hf-only-label."""
    roots = []
    for v in values:
        path, label = v, ""
        # Sépare sur le dernier « : », sauf pour un chemin Windows sans étiquette (« C:\\... » :
        # deuxième caractère « : » et un seul « : » dans la valeur) qu'il ne faut pas couper.
        if ":" in v and not (len(v) > 1 and v[1] == ":" and v.count(":") == 1):
            path, label = v.rsplit(":", 1)
        if path.lower().endswith(".zip"):
            path = _extract_zip(path)  # on analyse ensuite le dossier extrait
        # normpath retire un éventuel « / » final pour que basename renvoie bien le nom du dossier
        roots.append((path, label or os.path.basename(os.path.normpath(path))))
    return roots


def read_mapping(path):
    """Fichier de correspondance optionnel : une ligne « app = Technologie ».

    path : chemin du fichier (option --mapping) ou None. Les lignes vides, les commentaires « # » et les
    lignes sans « = » sont ignorés. Retour : {nom_app: nom_technologie} (vide si aucun fichier), transmis
    à l'analyseur pour forcer le regroupement d'une app dans une technologie."""
    out = {}
    if not path:
        return out
    with io.open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                a, t = line.split("=", 1)  # coupe au premier « = » seulement (le nom peut en contenir)
                out[a.strip()] = t.strip()
    return out


def main(argv=None):
    """Point d'entrée : analyse les options, lance l'analyse et écrit les sorties.

    argv : liste d'arguments (None = sys.argv[1:], utile pour les tests). Retour : code retour du
    processus (0 succès, 1 technologie inconnue, 2 alerte bloquante avec --check)."""
    ap = argparse.ArgumentParser(description="Documente le traitement des logs par les TA Splunk.")
    # --root (obligatoire, répétable) : chaque dossier/zip d'apps et son étiquette de périmètre.
    ap.add_argument("--root", action="append", required=True,
                    help="dossier (ou .zip) contenant des apps, suivi de :ETIQUETTE (ex. ta_all:ALL)")
    # --system : etc/system d'une instance, pour intégrer system/local et system/default à la précédence.
    ap.add_argument("--system", help="dossier etc/system (optionnel) pour inclure system/local et system/default")
    # --mapping : fichier lu par read_mapping() pour forcer l'affectation d'apps à une technologie.
    ap.add_argument("--mapping", help="fichier « app = Technologie » pour forcer un regroupement")
    # --out : dossier où sont écrits documents, alertes.csv, index.html (créé si absent).
    ap.add_argument("--out", default="codex_out", help="dossier de sortie (défaut : codex_out)")
    # --tech (répétable) : limite la génération à certaines clés (voir --list) ; sinon toutes.
    ap.add_argument("--tech", action="append", help="clé(s) de technologie à générer (défaut : toutes)")
    # --format : liste séparée par des virgules des formats de document à produire.
    ap.add_argument("--format", default="docx,html,json", help="formats : docx,html,json")
    # --list : affiche le tableau des technologies détectées et quitte sans rien écrire.
    ap.add_argument("--list", action="store_true", help="liste les technologies et s'arrête")
    # --check : mode CI ; le code retour 2 fait échouer le pipeline en cas d'alerte bloquante.
    ap.add_argument("--check", action="store_true", help="code retour 2 si au moins une alerte bloquante")
    # --hf-only-label (répétable) : étiquettes de --root dont les TA ne sont pas sur les indexeurs.
    ap.add_argument("--hf-only-label", action="append",
                    help="étiquette(s) de racine dont les TA ne sont déployés que sur les HF (défaut : HF_SH)")
    # --relay-lookup : lookup des relais syslog donnant l'index par défaut de chaque sourcetype syslog.
    ap.add_argument("--relay-lookup", default="syslog_relays.csv",
                    help="lookup des relais syslog (index,host,sourcetype) : chemin, ou nom cherché dans les lookups/ des apps")
    # --hf-inputs (répétable) : inputs des heavy forwarders, seule source de l'index des collectes API.
    ap.add_argument("--hf-inputs", action="append",
                    help="export des inputs d'un HF (sortie « splunk btool inputs list --debug », inputs.conf, ou dossier). "
                         "Le nom du fichier sert de nom de HF. Répétable.")
    # --label : texte « source » affiché dans les documents et l'index (sinon construit depuis --root).
    ap.add_argument("--label", default="", help="libellé de la source (ex. branche GitLab, commit)")
    # --lang : langue des documents, de alertes.csv, de index.html et des messages (aide argparse en français).
    # Exploration d'un sourcetype et testeur de log (sortie texte, ou JSON avec --json).
    ap.add_argument("--explain", metavar="SOURCETYPE",
                    help=_("explique le traitement d'un sourcetype et les déclarations de ses champs (ordre d'exécution, déclaration retenue)"))
    ap.add_argument("--field", help=_("avec --explain / --test : champ à détailler"))
    ap.add_argument("--test", metavar="SOURCETYPE", help=_("teste un log d'exemple sur ce sourcetype d'entrée (avec --sample)"))
    ap.add_argument("--sample", help=_("fichier contenant le log d'exemple (« - » = entrée standard)"))
    ap.add_argument("--host", default="", help=_("host de l'événement testé (active les stanzas [host::…])"))
    ap.add_argument("--source", default="", help=_("source de l'événement testé (active les stanzas [source::…])"))
    ap.add_argument("--all-steps", action="store_true", help=_("avec --test : affiche aussi les étapes sans effet"))
    ap.add_argument("--json", action="store_true", help=_("avec --explain / --test : résultat JSON"))
    # --metric-ta (répétable) : TA de type métrique ; ses sourcetypes de métriques sortent des technologies
    # et sont documentés à part (<app>_metriques.*). --list affiche les TA suggérés par la détection.
    ap.add_argument("--metric-ta", action="append", metavar="APP",
                    help=_("TA de type métrique (répétable) : ses sourcetypes de métriques sont documentés dans <app>_metriques au lieu de la documentation des technologies"))
    # --source-split (répétable) : TA dont les stanzas [source::<valeur fixe>] distinguent les logs d'un même
    # sourcetype (ex. Splunk_TA_windows) ; chaque source est documentée à part. --list affiche les TA candidats.
    ap.add_argument("--source-split", action="append", metavar="APP",
                    help=_("TA qui distingue ses logs par source (répétable) : chaque source d'un même sourcetype est documentée à part"))
    ap.add_argument("--lang", choices=i18n.LANGS, default="fr",
                    help="langue des documents / document language : fr (défaut) ou en")
    args = ap.parse_args(argv)
    # Langue fixée AVANT la construction de l'Analyzer : les textes du modèle sont produits à ce moment-là.
    i18n.set_lang(args.lang)

    roots = parse_roots(args.root)  # [(chemin, étiquette)], archives .zip déjà extraites
    # Construction de l'analyseur : lit toutes les apps, applique la précédence Splunk et regroupe les
    # TA par technologie. Sans --hf-only-label, l'étiquette HF_SH est considérée « HF uniquement ».
    an = Analyzer(roots, system_dir=args.system, overrides=read_mapping(args.mapping),
                  hf_only_labels=tuple(args.hf_only_label or ["HF_SH"]),
                  relay_lookup=args.relay_lookup, hf_inputs=args.hf_inputs,
                  metric_list=args.metric_ta or [], source_split=args.source_split or [])
    unknown_m = sorted((set(args.metric_ta or []) | set(args.source_split or [])) - set(an.cfg.apps))
    if unknown_m:
        print(_("TA inconnu : %s") % ", ".join(unknown_m), file=sys.stderr)
        return 1
    # Rappel des sources externes effectivement trouvées (sans elles, certains index restent inconnus).
    print(_("Lookup relais : %s") % (an.relay_path or _("non trouvée (index par défaut des flux syslog non renseigné)")))
    # Inputs fournis par export HF (--hf-inputs) d'une part, lus dans les inputs.conf des TA d'autre part.
    hf_rows = [r for r in an.hf_inputs if r not in an.conf_inputs]
    print(_("Inputs HF     : %d input(s) fournis, %d lu(s) dans les inputs.conf des TA%s") % (
        len(hf_rows), len(an.conf_inputs),
        "" if an.hf_inputs else _(" (index par défaut des collectes API non renseigné)")))
    techs = an.technology_list()  # [{key, name, apps, sourcetypes, ...}] pour chaque technologie
    if args.explain or args.test:
        # Exploration d'un sourcetype (--explain) et/ou test d'un log d'exemple (--test --sample fichier).
        from codex import simulate as SIM
        if args.explain:
            d = SIM.explain(an, args.explain, args.field, args.source or None)
            print(json.dumps(d, ensure_ascii=False, indent=1, default=str) if args.json else SIM.format_explain(d))
        if args.test:
            if not args.sample:
                print(_("--test exige --sample"), file=sys.stderr)
                return 1
            if args.sample == "-":
                raw = sys.stdin.read()
            else:
                with open(args.sample, "r", encoding="utf-8", errors="replace") as fh:
                    raw = fh.read()
            r = SIM.test_event(an, args.test, raw, args.host, args.source)
            print(json.dumps(r, ensure_ascii=False, indent=1, default=str) if args.json else
                  SIM.format_test(r, args.all_steps, args.field))
        return 0
    if args.list:
        # Mode --list : tableau à colonnes fixes (clé, nom tronqué à 34 car., nb de sourcetypes, TA).
        print("%-14s %-34s %4s  %s" % (_("clé"), _("technologie"), "st", "TA"))
        for t in techs:
            print("%-14s %-34s %4d  %s" % (t["key"], t["name"][:34], len(t["sourcetypes"]), ", ".join(t["apps"])))
        # TA métriques déclarés (--metric-ta) puis suggérés par la détection (à déclarer avec --metric-ta).
        sugg = M.suggestions(an)
        if an.metric_apps or sugg:
            print("")
            print(_("TA métriques :"))
            for app in sorted(an.metric_apps):
                print("  %-34s %s" % (app, _("déclaré (--metric-ta)")))
            for app in sorted(set(sugg) - an.metric_apps):
                print("  %-34s %s : %s" % (app, _("suggéré"), "; ".join(sugg[app][:3])))
        # Distinction par source : TA déclarés (--source-split) puis candidats (sourcetype : nombre de sources).
        ssug = an.split_suggestions()
        if an.split_apps or ssug:
            print("")
            print(_("Distinction par source :"))
            for app in sorted(set(ssug) | an.split_apps):
                state = _("déclaré (--source-split)") if app in an.split_apps else _("candidat")
                print("  %-34s %s : %s" % (app, state, ", ".join("%s (%d)" % (k, len(v)) for k, v in
                                                                  sorted((ssug.get(app) or {}).items()))))
        return 0

    # Technologies à générer : celles de --tech, sinon toutes ; une clé inconnue est une erreur (code 1).
    wanted = set(args.tech or [t["key"] for t in techs])
    unknown = wanted - set(t["key"] for t in techs)
    if unknown:
        print(_("Technologie(s) inconnue(s) : %s (voir --list)") % ", ".join(sorted(unknown)), file=sys.stderr)
        return 1
    # Formats demandés, en minuscules (les entrées vides, comme dans « docx,,html », sont ignorées).
    fmts = set(f.strip().lower() for f in args.format.split(",") if f.strip())
    os.makedirs(args.out, exist_ok=True)  # crée le dossier de sortie (sans erreur s'il existe déjà)
    # Libellé de source par défaut : « ETIQUETTE (nom_du_dossier) » par racine, joints par « + ».
    label = args.label or " + ".join("%s (%s)" % (lbl, os.path.basename(os.path.normpath(p))) for p, lbl in roots)
    if "docx" in fmts and not D.pil_available():
        # Pillow sert à convertir les schémas SVG en PNG pour Word ; sans lui on avertit sans bloquer.
        print(_("Pillow absent : les schémas ne seront pas intégrés au .docx (ils restent dans l'export HTML)."),
              file=sys.stderr)

    index_rows = []  # (document, compteurs par sévérité, nom de fichier sans extension) pour index.html
    all_alerts = []  # (nom de technologie, alerte) pour alertes.csv et le contrôle --check
    for t in techs:
        if t["key"] not in wanted:
            continue
        doc = an.technology(t["key"])  # analyse complète de la technologie (dictionnaire sérialisable)
        # Chemin de base des fichiers : nom de technologie rendu compatible avec un nom de fichier.
        base = os.path.join(args.out, E.safe_name(doc["name"]))
        if "docx" in fmts:
            with open(base + ".docx", "wb") as fh:  # binaire : to_docx renvoie des octets (archive OOXML)
                fh.write(E.to_docx(doc, source_label=label))
        if "html" in fmts:
            with io.open(base + ".html", "w", encoding="utf-8") as fh:
                fh.write(E.to_html(doc, source_label=label))
        if "json" in fmts:
            with io.open(base + ".json", "w", encoding="utf-8") as fh:
                fh.write(E.to_json(doc))
        # Compte les alertes de la technologie par sévérité et les accumule pour alertes.csv.
        sev = {"bloquant": 0, "attention": 0, "info": 0}
        for a in doc["alerts"]:
            sev[a["severity"]] += 1
            all_alerts.append((doc["name"], a))
        index_rows.append((doc, sev, os.path.basename(base)))
        # Ligne de synthèse console : nb de sourcetypes, nb total de champs, alertes Bloquant/Attention/Info.
        print(_("%-34s %3d sourcetypes  %4d champs  alertes B/A/I = %d/%d/%d") % (
            doc["name"][:34], len(doc["sourcetypes"]), sum(len(s["fields"]) for s in doc["sourcetypes"]),
            sev["bloquant"], sev["attention"], sev["info"]))

    # Documentation des TA métriques (--metric-ta) : un document par TA.
    metric_rows = []
    for app in sorted(an.metric_apps):
        mdoc = M.doc_for_app(an, app)
        base = os.path.join(args.out, E.safe_name(app) + _("_metriques"))
        if "docx" in fmts:
            with open(base + ".docx", "wb") as fh:
                fh.write(E.metrics_docx(mdoc, source_label=label))
        if "html" in fmts:
            with io.open(base + ".html", "w", encoding="utf-8") as fh:
                fh.write(E.metrics_html(mdoc, source_label=label))
        if "json" in fmts:
            with io.open(base + ".json", "w", encoding="utf-8") as fh:
                fh.write(json.dumps(mdoc, ensure_ascii=False, indent=1, default=str))
        metric_rows.append((mdoc, os.path.basename(base)))
        print(_("%-34s %3d sourcetypes  %4d métriques  alertes = %d") % (
            app[:34], len(mdoc["sourcetypes"]), len(mdoc["names"]), len(mdoc["alerts"])))

    # inputs HF consolidés : à charger dans l'app Splunk (lookup codex_hf_inputs.csv)
    # Seuls les inputs fournis (exports des HF) sont écrits : ceux des inputs.conf des TA sont relus par l'app.
    if hf_rows:
        from codex import sources as S  # import local : seulement utile dans ce cas
        S.write_hf_inputs_csv(hf_rows, os.path.join(args.out, S.HF_INPUTS_LOOKUP))
    # alertes (CSV) et index HTML
    # utf-8-sig (BOM) et séparateur « ; » : ouverture directe, accents corrects, dans Excel français ;
    # newline="" évite les lignes vides parasites du module csv sous Windows.
    with io.open(os.path.join(args.out, "alertes.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        # En-têtes traduits ; le nom du fichier (alertes.csv) reste inchangé.
        w.writerow([_("technologie"), _("sévérité"), _("contrôle"), "sourcetype", _("constat"), _("emplacement")])
        seen = set()  # une alerte partagée par plusieurs technologies n'est écrite qu'une fois
        for name, a in all_alerts:
            k = (a["code"], a["message"])  # clé de dédoublonnage : code de contrôle + message
            if k in seen:
                continue
            seen.add(k)
            # Sévérité : libellé (traduit) en minuscules, soit la clé interne en français (« bloquant »…).
            w.writerow([name, _(DOC.SEV_LABEL[a["severity"]]).lower(), a["code"], a["sourcetype"], a["message"], a["where"]])
    # index.html : page autonome (CSS des documents incluse) listant les technologies générées.
    with io.open(os.path.join(args.out, "index.html"), "w", encoding="utf-8") as fh:
        # En-tête HTML + titre + sous-titre (libellé de source) + en-têtes de colonnes du tableau.
        # Textes traduits ; attribut lang selon la langue courante.
        fh.write('<!DOCTYPE html><html lang="%s"><head><meta charset="utf-8"><title>%s</title>'
                 '<style>%s</style></head><body><h1 class="title">%s</h1>'
                 '<div class="subtitle">%s</div><table><thead><tr><th>%s</th><th>TA</th><th>Sourcetypes</th>'
                 '<th>%s</th><th>%s</th><th>%s</th><th>%s</th></tr></thead><tbody>' % (
                     i18n.get_lang(), _("Technologies Splunk"), E.CSS, _("Traitement des logs — technologies"), label,
                     _("Technologie"), _(DOC.SEV_LABEL["bloquant"]), _(DOC.SEV_LABEL["attention"]),
                     _(DOC.SEV_LABEL["info"]), _("Documents")))
        for doc, sev, fn in index_rows:
            # Liens relatifs vers les seuls formats effectivement générés, séparés par « · ».
            links = " · ".join('<a href="%s.%s">%s</a>' % (fn, f, f) for f in ("docx", "html", "json") if f in fmts)
            # Une ligne par technologie : nom, TA, nb de sourcetypes, compteurs d'alertes, liens.
            fh.write("<tr><td>%s</td><td>%s</td><td>%d</td><td>%d</td><td>%d</td><td>%d</td><td>%s</td></tr>" % (
                doc["name"], ", ".join(a["name"] for a in doc["apps"]), len(doc["sourcetypes"]),
                sev["bloquant"], sev["attention"], sev["info"], links))
        fh.write("</tbody></table>")
        if metric_rows:
            # Section des TA métriques : un lien par document généré.
            fh.write('<h2>%s</h2><table><thead><tr><th>TA</th><th>Sourcetypes</th><th>%s</th><th>%s</th>'
                     '<th>%s</th></tr></thead><tbody>' % (_("TA métriques"), _("Métriques"), _("Alertes"), _("Documents")))
            for mdoc, fn in metric_rows:
                links = " · ".join('<a href="%s.%s">%s</a>' % (fn, f, f) for f in ("docx", "html", "json") if f in fmts)
                fh.write("<tr><td>%s</td><td>%d</td><td>%d</td><td>%d</td><td>%s</td></tr>" % (
                    mdoc["app"], len(mdoc["sourcetypes"]), len(mdoc["names"]), len(mdoc["alerts"]), links))
            fh.write("</tbody></table>")
        fh.write("</body></html>")  # fermeture du tableau et du document
    print(_("Sortie : %s") % os.path.abspath(args.out))
    # Mode CI : code 2 si au moins une alerte bloquante parmi les technologies générées.
    if args.check and any(a["severity"] == "bloquant" for _n, a in all_alerts):
        return 2
    return 0


# Exécution directe (pas lors d'un import) : le code retour de main() devient celui du processus.
if __name__ == "__main__":
    sys.exit(main())
