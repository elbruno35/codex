"""Génère libraries.manifest : inventaire exhaustif des bibliothèques importées par l'app CODEX.
Analyse statique (AST Python, require() JavaScript) : aucune bibliothèque n'est oubliée ni inventée."""
import ast, glob, json, os, re, sys

ROOT = sys.argv[1]            # racine de l'app (ou du paquet CLI)
OUT = sys.argv[2]             # fichier à écrire
VERSION = sys.argv[3]         # version de l'app

ROLE = {  # rôle de chaque module de la bibliothèque standard dans codex
    "copy": "copie des résultats mémorisés (correspondance CIM par sourcetype) avant de les rendre à l'appelant",
    "hashlib": "empreinte SHA-1 des blobs Git (export GitLab : seuls les fichiers modifiés sont envoyés)",
    "ssl": "export GitLab : vérification du certificat, autorité de certification personnalisée",
    "urllib.request": "export GitLab : appels de l'API REST v4 (proxy HTTPS facultatif)",
    "urllib.error": "export GitLab : erreurs HTTP de l'API",
    "posixpath": "export GitLab : chemins des fichiers dans le dépôt",
    "unicodedata": "export GitLab : noms de dossiers des technologies sans accents",
    "threading": "export GitLab : tâche d'export en arrière-plan dans le handler REST",
    "subprocess": "collecteur du TA : sortie de « splunk btool inputs list --debug » (inputs actifs des HF)",
    "logging": "journaux de l'app et du TA dans var/log/splunk (indexés dans _internal)",
    "logging.handlers": "rotation des journaux (taille maximale et nombre de fichiers réglables par les administrateurs)",
    "xml.etree.ElementTree": "entrée modulaire du TA : configuration XML transmise par splunkd (clé de session)",
    "socket": "instantanés de configuration : nom de la machine (repli quand serverName est absent)",
    "pickle": "cache d'analyse persistant (var/run/codex/cache) : démarrage rapide du handler et de la commande",
    "importlib.util": "site GitLab Pages construit dans Splunk : chargement du script de construction du kit (tools/build_site.py)",
    "gzip": "site GitLab Pages : données publiées compressées (.json.gz) pour respecter la taille maximale de Pages",
    "time": "export GitLab : horodatage des tâches et de l'historique, attente entre reprises",
    "uuid": "export GitLab : identifiant des tâches d'export",
    "shutil": "kit GitLab Pages : construction du site par la CI (build_site.py)",
    "argparse": "options de la ligne de commande (script autonome)",
    "colorsys": "teintes des cheminements au-delà de 16 flux dans les schémas",
    "fnmatch": "testeur de log : lookups match_type = WILDCARD",
    "ipaddress": "testeur de log : cidrmatch() et lookups match_type = CIDR",
    "urllib.parse": "testeur de log : fonction eval urldecode()",
    "base64": "transport des fichiers exportés et des images PNG dans les réponses REST",
    "csv": "lecture de la lookup des relais syslog et écriture des CSV (alertes, inputs HF)",
    "datetime": "date de génération des documents",
    "io": "flux mémoire pour CSV, PNG et ZIP",
    "json": "réponses REST, lecture des data models CIM, export JSON",
    "math": "géométrie des flèches dans les schémas",
    "os": "parcours des dossiers apps/, chemins, variables d'environnement",
    "re": "analyse des fichiers .conf et des regex Splunk",
    "struct": "lecture de l'en-tête PNG (dimensions des images insérées dans le .docx)",
    "sys": "sys.path, arguments, codes retour",
    "tempfile": "extraction temporaire des archives ZIP de TA (script autonome)",
    "traceback": "trace des erreurs dans search.log / splunkd.log",
    "warnings": "neutralisation des avertissements de compilation des regex",
    "xml.sax.saxutils": "échappement XML (SVG, HTML, OOXML)",
    "zipfile": "écriture du .docx (archive OOXML) et lecture des TA fournis en ZIP",
}
SPLUNK_PY = {
    "splunk.rest": "appels REST internes de splunkd (configuration des cibles GitLab, coffre storage/passwords, recherches planifiées)",
    "splunk.Intersplunk": "protocole des commandes de recherche legacy (commande | codex)",
    "splunk.persistconn.application": "handler REST persistant (/services/codex/*, réservé aux écrans de l'app, capacité codex_read)",
}
OPTIONAL = {
    "PIL": {"name": "Pillow", "license": "MIT-CMU (HPND)", "required": False,
            "role": "rendu PNG des schémas par le script autonome ; absent de l'app (le navigateur convertit "
                    "les schémas en PNG). Import protégé : sans Pillow, export SVG/HTML uniquement."},
}
SPLUNK_JS = {
    "jquery": "requêtes AJAX et manipulation du DOM (fourni par Splunk Web)",
    "splunk.util": "construction des URL Splunk Web (make_url) et clé de formulaire CSRF",
    "splunkjs/mvc": "jetons du tableau de bord Simple XML (SplunkJS Stack, fourni par Splunk Web)",
    "splunkjs/mvc/searchmanager": "recherche | mcatalog lancée depuis la vue TA métriques (SplunkJS Stack, fourni par Splunk Web)",
    "splunkjs/mvc/simplexml/ready!": "attente du chargement complet du tableau de bord Simple XML",
}

py_files = sorted(glob.glob(os.path.join(ROOT, "**", "*.py"), recursive=True))
internal = {os.path.splitext(os.path.basename(f))[0] for f in py_files} | {"codex"}
found = {}  # module -> fichiers qui l'importent
for f in py_files:
    rel = os.path.relpath(f, ROOT).replace(os.sep, "/")
    for n in ast.walk(ast.parse(open(f, encoding="utf-8").read())):
        names = []
        if isinstance(n, ast.Import):
            names = [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.level == 0:
            names = [n.module]
        for m in names:
            found.setdefault(m, set()).add(rel)

def files(m):
    return sorted(found[m])

stdlib, splunk, optional, internals, unknown = [], [], [], [], []
for m in sorted(found):
    top = m.split(".")[0]
    if m in SPLUNK_PY:
        splunk.append({"module": m, "provider": "Splunk Enterprise (Python embarqué)", "role": SPLUNK_PY[m],
                       "used_by": files(m)})
    elif top in OPTIONAL:
        o = dict(OPTIONAL[top]); o.update({"module": m, "used_by": files(m)}); optional.append(o)
    elif top in internal:
        internals.append({"module": m, "used_by": files(m)})
    elif m in ROLE:
        stdlib.append({"module": m, "role": ROLE[m], "used_by": files(m)})
    else:
        unknown.append(m)
if unknown:
    sys.exit("modules non répertoriés : %s" % unknown)

js = []
SITE_MARK = os.sep + os.path.join("codex", "site") + os.sep  # kit GitLab Pages : servi par GitLab, pas par Splunk
for f in sorted(glob.glob(os.path.join(ROOT, "**", "*.js"), recursive=True)):
    if SITE_MARK in f:
        continue
    src = open(f, encoding="utf-8").read()
    m = re.search(r"require\(\s*\[(.*?)\]", src, re.S)
    if m:
        for dep in re.findall(r'"([^"]+)"', m.group(1)):
            js.append((dep, os.path.relpath(f, ROOT).replace(os.sep, "/")))
jsmods = {}
for dep, f in js:
    if dep.startswith(("../app/", "codex/")):  # modules internes de l'app (chemin relatif ou nom déclaré dans requirejs.config)
        continue  # module JavaScript propre à l'app (ex. codex_i18n) : pas une bibliothèque externe
    if dep not in SPLUNK_JS:
        sys.exit("module JS non répertorié : %s" % dep)
    jsmods.setdefault(dep, set()).add(f)

_appconf = os.path.join(ROOT, "default", "app.conf")
APP_ID = ((re.search(r"^id = (.+)$", open(_appconf, encoding="utf-8").read(), re.M) if os.path.isfile(_appconf) else None)
          or [None, "codex-cli"])[1].strip()
manifest = {
    "app": APP_ID,
    "version": VERSION,
    "generated_by": "analyse statique des imports Python (AST) et des require() JavaScript",
    "summary": "Dans Splunk : uniquement la bibliothèque standard Python, des modules fournis par Splunk "
               "Enterprise et des modules JavaScript fournis par Splunk Web. Le kit du site GitLab Pages "
               "(codex/site, copié dans le dépôt GitLab, jamais exécuté par Splunk) embarque RequireJS et jQuery.",
    "runtime": {"splunk": ">=9.4", "python": ["3.9", "3.13"], "python_minimum": "3.9"},
    "python": {
        "standard_library": stdlib,
        "splunk_provided": splunk,
        "optional_third_party": optional,
        "internal_modules": internals,
    },
    "javascript": {
        "splunk_web_provided": [{"module": d, "role": SPLUNK_JS[d], "used_by": sorted(jsmods[d])}
                                for d in sorted(jsmods)],
    },
    "vendored_third_party": [
        {"name": "RequireJS", "version": "2.3.7", "license": "MIT", "path": "codex/site/web/vendor/require-2.3.7.js",
         "role": "chargeur de modules du site GitLab Pages (mêmes scripts que les tableaux de bord de l'app)",
         "executed_by_splunk": False},
        {"name": "jQuery", "version": "3.7.1", "license": "MIT", "path": "codex/site/web/vendor/jquery-3.7.1.min.js",
         "role": "DOM et requêtes du site GitLab Pages (Splunk Web fournit jQuery dans l'app)",
         "executed_by_splunk": False}] if os.path.isdir(os.path.join(ROOT, "codex", "site")) or
        os.path.isdir(os.path.join(ROOT, "bin", "codex", "site")) else [],
}
with open(OUT, "w", encoding="utf-8") as fh:
    json.dump(manifest, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
print("%s : %d stdlib, %d Splunk, %d optionnels, %d JS" % (OUT, len(stdlib), len(splunk), len(optional), len(jsmods)))
