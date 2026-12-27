# Kit du site GitLab Pages — codex

Ce dossier (`.codex-site/`) et `.gitlab-ci.yml` sont écrits par l'app Splunk codex quand l'option
« installer / mettre à jour le site GitLab Pages » est cochée lors d'un export. Ils ne sont **jamais**
supprimés par un export ordinaire. Ne pas les modifier à la main : la mise à jour suivante du kit les remplace.

## Organisation du dépôt

```
README.md                    index des technologies (généré)
<technologie>/README.md      documentation lisible ; le titre est le nom de la technologie (généré)
<technologie>/technology.json données de la technologie (généré)
_codex/                      données transverses : contrôles, surcouches, TA métriques, sourcetypes (généré)
.codex-site/                 ce kit : viewer statique (web/) et script de construction (tools/)
.gitlab-ci.yml               pipeline : contrôle (MR, branches) et publication Pages (branche par défaut)
```

Les dossiers de technologies suivent le regroupement défini dans la page **Configuration** de l'app
(renommage, fusion, TA multi-technologies). Le site les **découvre** à la construction : aucun index à
maintenir. Un dossier qui ne contient pas de `technology.json` produit par CODEX est ignoré.

## Export dans un dossier du projet (réglage « Dossier de l'export » de la cible)

Si l'export va dans un dossier (ex. `documentation/`) d'un projet qui contient autre chose,
tout ce qui précède est **dans ce dossier**, et le kit n'écrit pas de `.gitlab-ci.yml` (GitLab ne lit que
celui de la racine du projet, que l'export ne touche jamais). Il écrit à la place
`<dossier>/.codex-site/gitlab-ci.yml`, à inclure depuis le `.gitlab-ci.yml` **à la racine** du projet :

```yaml
include:
  - local: "documentation/.codex-site/gitlab-ci.yml"
```

Si le `.gitlab-ci.yml` racine définit `stages:`, il doit contenir `test` et `deploy`. Le site est publié
dans `public/` à la racine (job `pages`) ; un projet n'a qu'un site Pages.

## Vues du site

Identiques aux tableaux de bord de l'app (mêmes scripts, mêmes textes, même langue que l'export) :

- **Documentation des TA** (`v/ta.html`, vue par défaut) : schémas, TA, alertes, index déclarés, inputs,
  sourcetypes, champs, directives d'indexation ;
- **Explorer un sourcetype** (`v/sourcetype.html?st=…&field=…`) : ordre d'exécution des champs et
  traitement du log ;
- **TA métriques**, **Contrôles de configuration**, **Bilan des surcouches**.

Absents du site (ils demandent un Splunk) : le testeur de log, les données observées (index alimentés,
`| mcatalog`), les exports Word/HTML et l'export vers GitLab.

## Réglages GitLab à faire une fois

1. **Settings > General > Visibility > Pages : « Only Project Members »** (contrôle d'accès Pages ;
   l'administrateur de l'instance doit avoir activé `gitlab_pages['access_control'] = true`).
2. Runner disponible pour le projet. Deux modes (réglage « Construction du site » de la cible, dans l'app) :
   - **dans GitLab** (défaut) : le job `pages` exécute `build_site.py` ; il faut Python 3 (runner shell avec
     `python3`, ou image `CODEX_CI_IMAGE`, `python:3.12-alpine` par défaut, ou une image Python 3 du registre interne) ;
   - **dans Splunk** : chaque export écrit le site déjà construit dans `_site/` ; le job `pages` le copie
     dans `public/` avec l'image par défaut du runner. Ni Python, ni image à télécharger, rien à installer.
     Pour ce mode, ne pas modifier `_site/` à la main (il est remplacé à chaque export).
3. Jeton de l'app : **Project Access Token**, rôle **Developer**, scope **api**, date d'expiration
   (365 jours au plus par défaut). Avec le rôle Developer, la branche par défaut protégée n'accepte pas de
   push : utiliser le mode **merge request** (recommandé), ou autoriser explicitement le push.

## GitLab 17.10 et suivants

Le job peut porter un nom libre avec `pages: true` (la clé `artifacts` devient implicite) :

```yaml
publier-site:
  stage: deploy
  image: $CODEX_CI_IMAGE
  script:
    - python3 .codex-site/tools/build_site.py --out public
  pages: true
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
```

## Aperçu local

```
python3 .codex-site/tools/build_site.py --out public          # export à la racine
python3 "documentation/.codex-site/tools/build_site.py" --out public   # export dans un dossier
python3 -m http.server -d public 8000     # puis http://localhost:8000/
```

Bibliothèques embarquées : RequireJS 2.3.7 et jQuery 3.7.1 (licence MIT, voir `web/vendor/`).

## Taille du site

Les données du site (`data/**`) sont publiées compressées (`.json.gz`, environ 10 fois plus petites) : la
limite de GitLab Pages (« Maximum size of pages », 100 Mo par défaut) porte sur le site publié. Le navigateur
les décompresse à la lecture (navigateurs récents : Chrome/Edge 80+, Firefox 113+, Safari 16.4+). Aperçu
local non compressé : `build_site.py --out public --no-gzip`.
