#!/usr/bin/env python3
"""Construit le site GitLab Pages de la documentation codex à partir des dossiers du dépôt.

Usage (dans la CI, depuis la racine du dépôt) :
    python3 .codex-site/tools/build_site.py --check        # contrôle seul (merge requests, branches)
    python3 .codex-site/tools/build_site.py --out public   # contrôle + construction du site

Découverte : chaque dossier de premier niveau (hors « _* », « .* », public) qui contient un
technology.json produit par CODEX est une technologie. Aucune liste n'est maintenue à la main : ajouter,
renommer ou supprimer un dossier (par l'export de l'app) suffit. Les données transverses sont lues dans
_codex/ (contrôles, surcouches, TA métriques, explorateur de sourcetypes).

Sortie (--out) : le viewer (.codex-site/web), les données copiées dans data/, data/technologies.json
(construit ici) et v/site-config.js (langue, version, commit, URL du projet, depuis les variables CI).
Python 3 standard uniquement. Code retour 1 si une incohérence est trouvée.
"""
import argparse
import json
import os
import re
import shutil
import sys

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
RESERVED = ("public", "node_modules")


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def discover(root, errors):
    """Technologies trouvées dans les dossiers : liste de (slug, données technology.json)."""
    out = []
    for name in sorted(os.listdir(root)):
        p = os.path.join(root, name)
        if not os.path.isdir(p) or name.startswith((".", "_")) or name in RESERVED:
            continue
        tj = os.path.join(p, "technology.json")
        if not os.path.isfile(tj):
            continue  # dossier sans rapport avec codex : ignoré
        try:
            d = load(tj)
        except ValueError as e:
            errors.append("%s : JSON invalide (%s)" % (tj, e))
            continue
        if d.get("generator") != "codex" or not str(d.get("schema", "")).startswith("codex.technology/"):
            errors.append("%s : fichier non produit par CODEX (generator/schema)" % tj)
            continue
        if not SLUG_RE.match(name) or d.get("slug") != name:
            errors.append("%s : le dossier « %s » ne correspond pas au slug « %s »" % (tj, name, d.get("slug")))
            continue
        if not os.path.isfile(os.path.join(p, "README.md")):
            errors.append("%s : README.md absent" % p)
        out.append((name, d))
    return out


def check_codex(root, errors):
    """Contrôle des références de _codex/ (fichiers de sourcetypes, surcouches, TA métriques)."""
    base = os.path.join(root, "_codex")
    if not os.path.isdir(base):
        errors.append("_codex/ absent : lancer un export depuis l'app CODEX")
        return {}
    man = {}
    try:
        man = load(os.path.join(base, "manifest.json"))
    except (OSError, ValueError) as e:
        errors.append("_codex/manifest.json illisible (%s)" % e)
    try:
        st = load(os.path.join(base, "sourcetypes.json"))
        for s, f in (st.get("files") or {}).items():
            if not os.path.isfile(os.path.join(base, "sourcetypes", f)):
                errors.append("_codex/sourcetypes/%s absent (sourcetype %s)" % (f, s))
    except (OSError, ValueError) as e:
        errors.append("_codex/sourcetypes.json illisible (%s)" % e)
    try:
        c = load(os.path.join(base, "controls.json"))
        for a in c.get("overlay_apps") or []:
            if not os.path.isfile(os.path.join(base, "overlay", a.get("file", ""))):
                errors.append("_codex/overlay/%s absent (TA %s)" % (a.get("file"), a.get("name")))
    except (OSError, ValueError) as e:
        errors.append("_codex/controls.json illisible (%s)" % e)
    try:
        m = load(os.path.join(base, "metrics", "index.json"))
        for t in m.get("tas") or []:
            if t.get("file") and not os.path.isfile(os.path.join(base, "metrics", t["file"])):
                errors.append("_codex/metrics/%s absent (TA %s)" % (t["file"], t.get("name")))
    except (OSError, ValueError) as e:
        errors.append("_codex/metrics/index.json illisible (%s)" % e)
    return man


def _gzip_tree(data):
    """Données du site compressées (x.json → x.json.gz, gzip déterministe : mtime 0) : la limite de taille de
    GitLab Pages (100 Mo par défaut) porte sur le site publié ; le JSON se compresse ~10 fois. Le navigateur
    décompresse à la lecture (site.js, DecompressionStream)."""
    import gzip
    for dirpath, _dirs, files in os.walk(data):
        for f in files:
            if not f.endswith(".json"):
                continue
            p = os.path.join(dirpath, f)
            with open(p, "rb") as fh:
                raw = fh.read()
            with open(p + ".gz", "wb") as fh:
                with gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=fh, mtime=0) as gz:
                    gz.write(raw)
            os.remove(p)


def build(root, out, techs, man, cfg_override=None, compress=True):
    """cfg_override : valeurs de site-config.js imposées (construction dans Splunk, hors CI).
    compress : données publiées en .json.gz (défaut ; --no-gzip pour un aperçu lisible)."""
    site = os.path.join(root, ".codex-site", "web")
    if os.path.exists(out):
        shutil.rmtree(out)
    shutil.copytree(site, out)
    data = os.path.join(out, "data")
    os.makedirs(data, exist_ok=True)
    entries = []
    apps = set()
    for slug, d in techs:
        os.makedirs(os.path.join(data, slug), exist_ok=True)
        shutil.copyfile(os.path.join(root, slug, "technology.json"), os.path.join(data, slug, "technology.json"))
        apps.update(d.get("apps") or [])
        entries.append({"key": d.get("key"), "name": d.get("name"), "slug": slug, "description": d.get("description", ""),
                        "apps": d.get("apps") or [], "sourcetypes": d.get("sourcetypes") or [],
                        "n_alerts": len((d.get("tables") or {}).get("alerts") or [])})
    with open(os.path.join(data, "technologies.json"), "w", encoding="utf-8") as fh:
        json.dump({"technologies": entries, "apps": len(apps)}, fh, ensure_ascii=False)
    src = os.path.join(root, "_codex")
    for dirpath, _dirs, files in os.walk(src):
        rel = os.path.relpath(dirpath, src)
        for f in files:
            if f.endswith(".json"):
                dst = os.path.join(data, "_codex", rel)
                os.makedirs(dst, exist_ok=True)
                shutil.copyfile(os.path.join(dirpath, f), os.path.join(dst, f))
    env = os.environ
    # Chemin du dossier de l'export dans le dépôt (liens vers les README dans GitLab) : « » si racine.
    proj = env.get("CI_PROJECT_DIR") or os.getcwd()
    doc_path = os.path.relpath(root, proj).replace(os.sep, "/")
    doc_path = "" if doc_path in (".", "") or doc_path.startswith("..") else doc_path
    cfg = {"doc_path": doc_path, "lang": man.get("lang") or "fr", "source_label": man.get("source_label") or "",
           "codex_version": man.get("codex_version") or "", "commit": env.get("CI_COMMIT_SHA", ""),
           "commit_short": env.get("CI_COMMIT_SHORT_SHA", ""), "project_url": env.get("CI_PROJECT_URL", ""),
           "pipeline_url": env.get("CI_PIPELINE_URL", "")}
    cfg["data_gz"] = bool(compress)
    cfg.update(cfg_override or {})
    if compress:
        _gzip_tree(data)
    with open(os.path.join(out, "v", "site-config.js"), "w", encoding="utf-8") as fh:
        fh.write("window.CODEX_SITE_CONFIG = %s;\n" % json.dumps(cfg, ensure_ascii=False))
    return entries


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
    ap.add_argument("--out", help="dossier du site à produire (public pour GitLab Pages)")
    ap.add_argument("--check", action="store_true", help="contrôle seulement")
    ap.add_argument("--no-gzip", action="store_true", help="données non compressées (aperçu, débogage)")
    a = ap.parse_args(argv)
    errors = []
    techs = discover(a.root, errors)
    man = check_codex(a.root, errors)
    if not techs:
        errors.append("aucun dossier de technologie (<dossier>/technology.json) trouvé")
    for e in errors:
        print("ERREUR : " + e, file=sys.stderr)
    print("%d technologie(s) : %s" % (len(techs), ", ".join(s for s, _d in techs)))
    if errors:
        return 1
    if a.out and not a.check:
        entries = build(a.root, os.path.abspath(a.out), techs, man, compress=not a.no_gzip)
        print("site construit dans %s (%d technologies)" % (a.out, len(entries)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
