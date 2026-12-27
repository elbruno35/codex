"""Kit du site GitLab Pages : fichiers à écrire dans le dépôt (.codex-site/ et .gitlab-ci.yml).

Le viewer statique (codex/site/web) réutilise tels quels les scripts des tableaux de bord de l'app ; ils
sont donc copiés depuis appserver/static de l'app installée (même version que les données exportées).
"""
import importlib.util
import json
import os
import re
import shutil
import tempfile

SITE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "site")
# Scripts et feuille de style de l'app réutilisés par le site (dans .codex-site/web/app/codex/).
APP_FILES = ("codex_nav.js", "codex_prefs.js", "codex.js", "codex_i18n.js", "codex_sourcetype.js", "codex_metrics.js", "codex_governance.js",
             "codex.css", "codex_logo.png")


def _read(p):
    with open(p, "rb") as fh:
        return fh.read()


IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/:@-]{0,254}$")  # référence d'image Docker (sans guillemet ni espace)


def valid_image(image):
    """Référence d'image Docker plausible (registre:port/chemin:tag ou @sha256:…), en minuscules."""
    return bool(IMAGE_RE.match(image or "")) and "://" not in image


def root_include(base, image=""):
    """.gitlab-ci.yml racine minimal qui inclut les jobs du kit placé dans le dossier base (dépôt manuel par
    archive). image : image Docker imposée aux jobs (runner Docker dont l'image par défaut n'est pas
    accessible, ex. registre interne) ; vide = image par défaut du runner. À n'utiliser que si le projet n'a
    pas déjà son propre .gitlab-ci.yml (sinon : ajouter ces blocs à celui-ci)."""
    b = (base or "").strip("/")
    txt = ("# Site de documentation des TA (GitLab Pages) — codex.\n"
           "# Les jobs sont dans le kit du site ; si le projet a déjà d'autres jobs, ajouter seulement ces blocs.\n"
           "include:\n  - local: \"%s/.codex-site/gitlab-ci.yml\"\n" % b)
    return txt.encode("utf-8") + image_block(image)


def image_block(image):
    """Bloc « default: image » à ajouter à un .gitlab-ci.yml racine (vide si pas d'image)."""
    if not image:
        return b""
    if not valid_image(image):
        raise ValueError("image Docker invalide : %s" % image)
    return ("\n# Image des jobs (registre accessible au runner) ; les jobs codex n'ont besoin que de sh et cp.\n"
            "default:\n  image: \"%s\"\n" % image).encode("utf-8")


PREBUILT_DIR = "_site"  # site déjà construit (mode site_build = splunk), copié tel quel par la CI


def kit_files(app_static_dir, version, base="", site_build="ci"):
    """{chemin relatif au dossier de l'export: octets} du kit. app_static_dir : appserver/static de l'app.

    base : dossier du dépôt qui reçoit l'export (« » = racine du projet).
    - racine : .gitlab-ci.yml complet écrit à la racine (dans le dossier de l'export) ;
    - sous-dossier : GitLab ne lit que le .gitlab-ci.yml de la racine du projet, que l'export ne touche
      jamais ; le kit écrit .codex-site/gitlab-ci.yml, à inclure depuis ce fichier racine
      (include: local: "<dossier>/.codex-site/gitlab-ci.yml").
    site_build : ci (le job pages construit le site avec Python) | splunk (le site est construit par
    l'export dans _site/ ; le job pages le copie avec l'image par défaut du runner, sans Python ni image)."""
    out = {}
    web = os.path.join(SITE_DIR, "web")
    for dirpath, dirs, files in os.walk(web):
        dirs.sort()
        for f in sorted(files):
            if f.startswith(".") or f.endswith((".pyc", ".map")):
                continue
            full = os.path.join(dirpath, f)
            rel = os.path.relpath(full, web).replace(os.sep, "/")
            out[".codex-site/web/" + rel] = _read(full)
    for f in APP_FILES:
        p = os.path.join(app_static_dir, f)
        if os.path.isfile(p):
            out[".codex-site/web/app/codex/" + f] = _read(p)
    out[".codex-site/tools/build_site.py"] = _read(os.path.join(SITE_DIR, "tools", "build_site.py"))
    out[".codex-site/README.md"] = _read(os.path.join(SITE_DIR, "README.md"))
    out[".codex-site/VERSION"] = ("codex %s\n" % version).encode("utf-8")
    base = (base or "").strip("/")
    static = "-static" if site_build == "splunk" else ""
    if base:
        tpl = _read(os.path.join(SITE_DIR, "gitlab-ci-include%s.yml" % static)).decode("utf-8")
        out[".codex-site/gitlab-ci.yml"] = tpl.replace("__CODEX_DIR__", base.replace('"', '\\"')).encode("utf-8")
    else:
        tpl = _read(os.path.join(SITE_DIR, "gitlab-ci%s.yml" % static)).decode("utf-8")
        out[".gitlab-ci.yml"] = tpl.replace("__CODEX_DIR__", ".").encode("utf-8")
    return out


def _build_module():
    spec = importlib.util.spec_from_file_location("codex_build_site", os.path.join(SITE_DIR, "tools", "build_site.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def prebuilt_files(files, app_static_dir, version, base="", project_url=""):
    """Site GitLab Pages construit ici (mode site_build = splunk) à partir de l'arborescence de l'export.

    files : {chemin: octets} produits par l'export (dossiers de technologies, _codex/). Retour : nouvelle
    arborescence = files + _site/** ; le manifeste (_codex/manifest.json) liste aussi _site/** dans
    managed_files, pour que l'export suivant supprime les fichiers devenus inutiles. Lève ValueError si
    l'arborescence est incohérente (mêmes contrôles que codex-check)."""
    bs = _build_module()
    kit = kit_files(app_static_dir, version, base)
    tmp = tempfile.mkdtemp(prefix="codex_site_")
    try:
        root = os.path.join(tmp, "repo")
        for p, data in list(files.items()) + [(p, d) for p, d in kit.items() if p.startswith(".codex-site/web/")]:
            full = os.path.join(root, *p.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as fh:
                fh.write(data)
        errors = []
        techs = bs.discover(root, errors)
        man = bs.check_codex(root, errors)
        if not techs:
            errors.append("aucune technologie")
        if errors:
            raise ValueError("; ".join(errors[:5]))
        out = os.path.join(tmp, "public")
        b = (base or "").strip("/")
        bs.build(root, out, techs, man, {"doc_path": b, "commit": "", "commit_short": "", "pipeline_url": "",
                                         "project_url": project_url or "", "built_by": "splunk"})
        res = dict(files)
        for dirpath, dirs, fnames in os.walk(out):
            dirs.sort()
            for f in sorted(fnames):
                full = os.path.join(dirpath, f)
                rel = os.path.relpath(full, out).replace(os.sep, "/")
                with open(full, "rb") as fh:
                    res[PREBUILT_DIR + "/" + rel] = fh.read()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    mp = "_codex/manifest.json"
    if mp in res:
        m = json.loads(res[mp].decode("utf-8"))
        m["managed_files"] = sorted(set(m.get("managed_files") or []) | set(p for p in res if p.startswith(PREBUILT_DIR + "/")))
        m["site_build"] = "splunk"
        from .publish import json_bytes
        res[mp] = json_bytes(m)
    return res
