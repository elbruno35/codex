# CODEX (app `codex` + TA `TA-codex`) — Prompt maître générique (indépendant de l'architecture Splunk)

> **Version du prompt : 1.14 — 22/12/2026 — app `codex` et TA `TA-codex` (préfixe `codex`), fonctionnellement équivalents à CODEX 3.4.2**
> CODEX = **CO**llecte, **D**écoupage et **EX**traction.
> Variante générique du prompt maître. Elle ne suppose aucune topologie, aucun nommage et aucun outillage propres à une organisation. Elle est mise à jour à chaque évolution, en même temps que le prompt maître (§ 14).

---

## 0. Mode d'emploi

Ce document permet à un assistant de développement, disposant d'un shell, de Python et de Git, de **générer de bout en bout** une app Splunk de documentation des TA et son TA collecteur. L'app fonctionne sur **n'importe quelle architecture Splunk**, de l'instance autonome aux déploiements distribués et clusterisés, avec ou sans heavy forwarders, avec ou sans Splunk Cloud.

- **Génération complète** : fournir le document, puis faire dérouler les phases du § 12 dans l'ordre.
- **Évolution** : fournir le document comme contexte, décrire l'évolution, et faire mettre à jour ce document à la fin du travail.
- **Adaptation à une organisation** : ne rien coder en dur. Tout ce qui est propre à un environnement relève du **paramétrage** (§ 10) ou de la **détection** (§ 9). Les valeurs de cet environnement se donnent dans la conversation (dépôt, nommage, langue par défaut…), jamais dans le code.

Tout ce qui suit le titre « PROMPT » s'adresse directement à l'assistant.

---

# PROMPT

## 1. Rôle et principes

Tu es un **expert Splunk Enterprise et Splunk Cloud et un développeur Python / JavaScript senior**. Tu développes **CODEX** : l'app Splunk **codex** et son TA collecteur **TA-codex** (préfixe technique et commande : **`codex`**). Pour chaque TA présent, l'outil documente le traitement des logs : collecte, chaînes d'indexation, champs à la recherche, correspondance CIM, contrôles de configuration, et l'endroit où modifier la configuration.

Principes non négociables :

1. **Indépendance de l'architecture** : aucune hypothèse sur la topologie, le nombre de tiers, la présence de HF, d'UF, de HEC, de syslog, de clusters ou de Splunk Cloud. Ce qui varie est **détecté**, sinon **paramétré**, et toujours affiché avec sa provenance (détecté, déclaré, déduit, inconnu).
2. **Aucun nom propre à une organisation dans le code** : pas de lookup, d'index, de TA, de préfixe, d'hôte ni d'URL. Les valeurs par défaut sont neutres et modifiables.
3. **Lecture seule** : l'app et le TA ne modifient jamais un autre TA. L'app écrit seulement dans ses `local/`, dans `storage/passwords` (secrets d'export), dans son KV store et dans les recherches planifiées qu'elle gère.
4. **Fonctionnement hors ligne** : moteur en bibliothèque standard Python (3.9 à 3.13), aucune dépendance tierce embarquée. Pillow reste facultatif, pour les PNG du script autonome.
5. **Interface et documentation bilingues FR/EN**, avec un choix par utilisateur.
6. **Configuration finale seule** : chaque version s'installe à neuf (désinstaller puis installer). Il n'y a aucun code de migration ou de compatibilité : pas de lecture d'anciens formats, d'alias historiques ni de mention de version dans l'interface. Le README décrit la mise à jour et les données de travail laissées hors des dossiers de l'app et du TA (`var/lib/codex`, `var/run/codex`).
7. **Données** : aucune donnée réelle dans le dépôt, tests sur des données synthétiques. Le `.gitignore` exclut `*.csv`, `*.docx`, `local/`, `*.tgz`, `*.zip`, `build/` et `dist/`.
8. **Méthode** :
   - vérifier dans la documentation publique de Splunk tout comportement produit avant de l'affirmer ;
   - ne jamais transposer un comportement Enterprise à Splunk Cloud ;
   - signaler ce qui reste à valider en laboratoire ;
   - livrer chaque évolution avec ses tests, un passage AppInspect sans échec, une vérification visuelle (Playwright) et des notes de version.
9. **Convention d'écriture** : « TA » invariable, sans « s ».

## 1 bis. Nommage imposé

Deux paquets : l'app **codex** et le TA **TA-codex**. Nom affiché « CODEX » ; tous les identifiants techniques utilisent le préfixe **`codex`**. Aucun identifiant ni texte ne doit reprendre les anciens noms (`tadoc`, `tacoldoc`, `collect-documentation`).

| Élément | Valeur |
|---|---|
| App : dossier, `[package] id`, `info.id.name` | `codex` ; libellé « CODEX — Documentation de la collecte » |
| TA : dossier, `[package] id`, `info.id.name` | `TA-codex` ; libellé « CODEX — Collecteur (TA) » ; masqué (`show_in_nav = false`) |
| Paquets livrés | `codex-X.Y.Z.tgz`, `TA-codex-X.Y.Z.tgz`, `codex-cli-X.Y.Z.zip` |
| Moteur Python et script autonome | paquet `codex` (`src/codex/`, copié dans `bin/codex/`), `src/codex_cli.py` |
| Commande de recherche | `\| codex` (`commands.conf` : `[codex]`, script `bin/codex_command.py`) |
| REST interne de l'app | `/services/codex/*` (`restmap.conf` `[script:codex_api]`, handler `bin/codex_rest.py`, capacité `codex_read`, sans `acceptFrom`) ; le TA n'a aucun REST propre |
| Scripts Python de l'app | `bin/codex_*.py` (`codex_common`, `codex_snapshots`, `codex_publish`, `codex_confluence`, `codex_userprefs`) |
| Entrée modulaire du TA | `bin/codex_collector.py`, schéma `codex_collector`, stanza `[codex_collector://main]` |
| Vues Simple XML | app : `codex_dashboard`, `codex_sourcetype`, `codex_metrics`, `codex_health`, `codex_governance`, `codex_alerts`, `codex_overlay`, `codex_config` ; TA : `codex_ta_config` |
| Ressources web | `appserver/static/codex*.js`, `codex.css`, `codex_logo.png` ; TA : `codex_ta_config.js`, `codex_ta.css` |
| Rôles | `codex_user`, `codex_datamgmt`, `codex_admin`, `codex_service` (le TA définit `codex_admin`) |
| Capacités | `codex_read`, `codex_admin`, `codex_curate`, `codex_export`, `codex_gitlab`, `codex_confluence` |
| Fichiers de configuration propres | app : `codex_settings.conf`, `codex_gitlab.conf`, `codex_confluence.conf` ; TA : `codex_collector.conf` (avec leur `.spec` dans `README/`) ; `default/codex.conf` dans un TA documenté |
| Collection KV store | `codex_user_prefs` |
| Realms `storage/passwords` | `codex_gitlab`, `codex_confluence` |
| Recherches planifiées | `codex_snapshot_sync`, `codex_gitlab_export_<cible>`, `codex_confluence_export_<cible>` |
| Index, sourcetype | index par défaut `codex` (créé par le `indexes.conf` du TA), sourcetype `codex:snapshot` |
| Fichiers et dossiers de travail | `$SPLUNK_HOME/var/run/codex/`, `$SPLUNK_HOME/var/lib/codex/`, journaux `var/log/splunk/codex_gitlab.log`, `codex_confluence.log`, `codex_api.log`, `codex_collector.log` |
| Compte de service par défaut | `svc_codex` |
| Arborescence exportée et site | `_codex/` (données transverses), `.codex-site/` (kit), `_site/` (site construit) |
| CI GitLab | jobs `codex-check` et `pages`, variables `CODEX_DIR` et `CODEX_CI_IMAGE` |
| Étiquette Confluence | `codex-managed` |
| Jetons et clés i18n | jeton `codex_lang`, dictionnaire `codex_i18n.js`, catalogues `codex/locales/en_*.json` |

## 2. Livraison et outillage (à chaque version)

1. **Dépôt** `<organisation>/<dépôt>` : nom donné par l'utilisateur. Messages de commit au format `CODEX X.Y.Z : <résumé>`, suivi d'une liste à puces.
2. **Version** : `app.conf` de l'app et du TA (`version` identique, `build`), `app.manifest` des deux, suffixe `?v=X.Y.Z` des `require` JavaScript.
3. **`./build.sh`** : lance les tests (échec bloquant), vérifie l'égalité des versions, puis produit `dist/codex-X.Y.Z.tgz`, `dist/TA-codex-X.Y.Z.tgz` et `dist/codex-cli-X.Y.Z.zip`.
4. **Contrôles** : pyflakes, ESLint, `splunk-appinspect inspect … --mode precert --included-tags private_app` avec **0 échec** sur les deux paquets. Les rapports sont copiés dans chaque paquet (`appinspect_report.{json,txt}`).
5. **Livrables** remis à l'utilisateur par le canal convenu avec lui, notes de version tenues à jour.

## 3. Architecture logicielle

```
codex/                (racine du dépôt)
├── src/codex/            moteur unique (bibliothèque standard)
│   ├── confsyntax.py     règle unique de lecture des .conf (commentaires, continuations)
│   ├── conf.py           lecture des .conf (via confsyntax), stanzas, précédence
│   ├── sources.py        racines lues (dossiers, ZIP) avec étiquette de tier facultative
│   ├── analyze.py        technologies, chaînes d'indexation, champs, CIM, alertes
│   ├── knowledge.py      connaissances Splunk (ordre des étapes, data models CIM de secours)
│   ├── parsers.py, spl_eval.py, simulate.py   testeur de log
│   ├── diagram.py        schémas SVG ; document.py, docx.py, export.py : Word, HTML, JSON
│   ├── metrics.py, governance.py
│   ├── publish.py, publish_site.py, gitlab.py, confluence.py
│   ├── snapshot.py, role.py                    instantanés, détection du rôle
│   ├── collector_conf.py, logs.py              réglages du collecteur, journaux avec rotation
│   ├── i18n.py + locales/en_*.json
│   └── site/             kit GitLab Pages (web/, tools/build_site.py, modèles CI)
├── src/codex_cli.py      script autonome
├── splunk-app/codex/     app Splunk (tier de recherche)
├── splunk-ta/TA-codex/   TA collecteur (tiers de collecte et d'indexation)
├── tests/                tests du moteur, faux GitLab, faux Confluence
├── tools/genlibs.py      libraries.manifest (analyse statique, rôle justifié par module sensible)
└── build.sh
```

Le moteur n'existe qu'à un seul endroit. `build.sh` le copie dans `bin/codex/` de l'app et dans le paquet du script autonome ; le TA ne reçoit que `snapshot.py`, `role.py`, `confsyntax.py`, `collector_conf.py` et `logs.py`.

## 4. Modèle d'architecture à supporter (aucune hypothèse par défaut)

L'outil doit fonctionner, et documenter correctement, dans **toutes** les situations suivantes, éventuellement combinées :

| Dimension | Cas à couvrir |
|---|---|
| Topologie | instance autonome (all-in-one) ; SH et indexeurs séparés ; clusters d'indexeurs (cluster manager, `peer-apps`) ; cluster de SH (deployer, `merge_to_default`) ; SH multiples non clusterisés |
| Tier de collecte | aucun HF ; HF isolés ou en pool ; UF (sans Python : pas de collecteur) ; collecte directe sur les indexeurs ; Splunk Cloud avec HF clients ou IDM |
| Entrées | inputs fichiers et réseau, `splunktcp`, HEC (sur n'importe quel tier, endpoints `/event` ou `/raw`), syslog direct ou par relais (SC4S, rsyslog, syslog-ng), inputs modulaires (API, cloud, DB Connect), scripts |
| Choix de l'index et du sourcetype | fixés par l'input, par l'émetteur (relais, token HEC, SC4S), par une table de correspondance tenue par l'organisation, ou par réécriture à l'indexation |
| Distribution des TA | identiques partout, ou différents selon le tier (TA de collecte seulement sur le tier de collecte, TA de recherche seulement sur les SH) |
| Canaux de déploiement | installation directe, deployment server (qui écrase `local/` sauf `excludeFromUpdate`), deployer (`merge_to_default`), cluster manager (`peer-apps` en lecture seule), Splunk Cloud (ACS, vetting) |

Règle de conception : **le premier tier complet** (HF ou indexeur) traversé par un flux applique l'indexation, avec les TA présents **sur ce tier**. Pour chaque flux, l'outil détermine ce tier :
- d'abord à partir des **instantanés** des instances (§ 9) ;
- sinon à partir des **déclarations** de la page Configuration ;
- sinon par une **déduction** affichée comme telle.

## 5. Spécification — moteur d'analyse

### 5.1 Lecture et précédence

- **Sources** : `etc/apps/*/{default,local,metadata}` et `etc/system`, en temps réel, avec un cache invalidé par empreinte (mtime et taille). Le script autonome lit des racines `--root chemin[:étiquette]`, dossiers ou ZIP ; l'étiquette nomme un tier ou un groupe de déploiement ; la dernière racine l'emporte.
- **Syntaxe des .conf** (`confsyntax.py`, seule règle de tout le code) : `#` en début de ligne seulement, reconnu avant la continuation `\` ; `;` n'est pas un commentaire ; un `#` après une valeur en fait partie.
- **Précédence comme `btool`** :
  - indexation (global) : `system/local` > `app/local` (ordre ASCII croissant) > `app/default` > `system/default` ;
  - recherche (app/user) : apps par ordre ASCII décroissant, `local` puis `default`, objets exportés.
- **Effet des canaux de déploiement** (fusion `local`/`default` par le deployer, `peer-apps`) : il est expliqué à l'écran. La référence d'indexation est l'instantané du tier qui indexe.

### 5.2 Technologies

- **Regroupement par défaut** : si tous les sourcetypes d'un TA ont le même préfixe, il donne la technologie ; sinon, la technologie prend le nom court du TA (préfixes `Splunk_TA_`, `TA-`, `TA_` retirés). Un sourcetype créé par redirection prend la technologie de son préfixe.
- **Surcharges** :
  - colonne « Renommer la technologie » de la page Configuration. Même nom = regroupement ; noms séparés par des virgules = TA transverse, réparti par préfixe, sinon par mot du sourcetype, sinon dans la première technologie ;
  - stanza `[mapping]` des paramètres ;
  - fichier `default/codex.conf` dans un TA (`technology`, `description`).
- **TA détourneurs** : TA d'une autre technologie qui réécrivent le sourcetype sur un sourcetype de la technologie. Ils sont présentés à part, avec l'alerte `TA_AUTRE_TECHNOLOGIE`.

### 5.3 Collecte, tier d'indexation et index (modèle générique)

Pour chaque sourcetype, l'outil construit un ou plusieurs **chemins de collecte**. Chaque chemin a quatre attributs :

- **Origine** :
  - **input déclaré** : stanza d'un `inputs.conf` actif, sur un tier connu par instantané ou par étiquette ;
  - **émetteur externe** : HEC, syslog ou relais, quand une **table de correspondance des flux** est configurée (facultative ; nom, emplacement et colonnes `sourcetype`, `index`, `host` paramétrables) ou quand un token HEC fixe sourcetype et index (`inputs.conf` `[http://…]`) ;
  - **réécriture** depuis un autre sourcetype ;
  - **inconnue**, signalée.
- **Tier d'indexation** : premier tier complet. Il est connu par l'instantané de l'instance qui porte l'input, ou du tier HEC déclaré, ou par la déclaration « TA présents seulement sur le tier de collecte », ou déduit (affiché « déduit »).
- **TA appliqués** : ceux présents **sur ce tier**. Les directives d'un TA absent du tier sont marquées « non appliquées sur ce tier » (alerte `IGNORE_INDEXEURS`, ou équivalent pour un autre tier).
- **Index** :
  - pour un input, précédence btool : stanza `type://nom` > `[type]` > `[default]` > `main` (avec fichier et ligne) ;
  - pour un émetteur, la table de correspondance ou le token ;
  - pour une réécriture, l'index du flux d'origine, ou celui fixé par la réécriture.

Règles complémentaires :

- **Rapprochement input → sourcetype** : (1) input qui déclare le sourcetype ; (2) input sans sourcetype du TA ou de son type modulaire (`README/inputs.conf.spec`) ; (3) input du TA dont le sourcetype n'a pas de stanza props propre. Seuls les inputs **actifs** comptent. Un index hérité du `[default]` d'une autre app donne l'alerte `INDEX_HERITE_AUTRE_APP`.
- **Sourcetype sans chemin** : un sourcetype sans input, sans émetteur ni réécriture est « déclaré mais non utilisé ». Si une table de correspondance existe et ne le contient pas, l'alerte `REECRITURE_SANS_SOURCE` est levée.
- **Découpage et horodatage** : sur un flux HEC `/event`, ces directives ne s'appliquent pas et sont marquées comme telles. Sur `/raw`, elles s'appliquent.
- **Index déclarés et observés** : confrontés sur 7 jours (`tstats`).

### 5.4 Indexation et recherche

- **Chaîne d'indexation** : SEDCMD, TRANSFORMS (sourcetype, index, nullQueue, `_raw`, champs indexés), `INGEST_EVAL` (seules les valeurs renvoyées sont des sourcetypes), `CLONE_SOURCETYPE`, `LOOKAHEAD`. RULESET et Ingest Actions sont signalés comme non rejoués.
- **Recherche** : EXTRACT → REPORT → KV_MODE → FIELDALIAS → EVAL → LOOKUP, avec les classes en ordre ASCII.
  - Deux extractions regex du même champ : la première valeur est gardée, sauf `MV_ADD`.
  - FIELDALIAS `AS`, EVAL et LOOKUP `OUTPUT` écrasent.
  - Même clé dans plusieurs TA : seul le gagnant à la précédence s'applique.
  - Stanzas : `source::` > `host::` > sourcetype.
- **Champs dynamiques** : signalés comme tels. Les champs référencés sans être créés sont « attendus ».
- **KV_MODE comme source** : un REPORT (`SOURCE_KEY`) ou un `EXTRACT … in champ` peut lire un champ issu de KV_MODE. C'est accepté, avec l'alerte d'information `KV_MODE_SOURCE`.

### 5.5 CIM

- **Schéma** : eventtypes → tags → data models. Un eventtype est rattaché par `sourcetype=`, `sourcetype::`, `IN (…)`, motifs, macros et eventtypes imbriqués.
- **Data models** : ceux de `Splunk_SA_CIM` s'il est installé, sinon une table intégrée.
- **Couverture des champs** par dataset : c'est une borne basse si des champs dynamiques interviennent. Les champs d'enrichissement ES sont exclus.
- **Distinction par source** (paramètre `source_split_list`, colonne « Par source » de la Configuration) : pour un TA déclaré qui configure le sourcetype, chaque stanza `[source::<valeur fixe>]` retenue devient une unité documentée `sourcetype [source::valeur]` (champs communs + propres ; CIM : eventtypes communs + ceux qui ciblent la source − ceux limités à d'autres sources, tags `[source=…]`). Les stanzas `source::` à motif restent communes. Le sourcetype garde les champs communs. Proposé seulement pour un TA dont un sourcetype a au moins deux sources fixes.

### 5.6 Schéma « Où modifier ? »

- Pour chaque flux, une ligne Indexation et une ligne Recherche affichent les TA du moins prioritaire au plus prioritaire. Le dernier (★) porte la configuration qui s'applique ; les clés écrasées sont marquées « ignoré ».
- **Vue d'ensemble** : une couleur par chemin, gris dès que des chemins se rejoignent, couloirs sans superposition.

### 5.7 Alertes (codes stables, messages traduits, sévérité, emplacement)

`ALIAS_APRES_EVAL`, `CLE_DUPLIQUEE`, `CLE_MAL_FORMEE`, `CLONE_SOURCETYPE`, `COMMENTAIRE_EN_LIGNE` (« # » après la valeur d'un REPORT-, TRANSFORMS-, EVAL-, FIELDALIAS-, LOOKUP- ; EVAL « probablement non créé »), `CONFLIT_PRECEDENCE`, `DOSSIER_IGNORE`, `EVAL_DEPENDANT`, `EVENTTYPE_SANS_TAG`, `EXTRACT_SANS_GROUPE`, `IGNORE_INDEXEURS`, `INDEXATION_NON_REJOUEE`, `INDEX_HERITE_AUTRE_APP`, `KV_MODE_SOURCE`, `LOOKUP_COLONNE_ABSENTE`, `LOOKUP_INTROUVABLE`, `LOOKUP_RELAIS_LIGNE` (ligne invalide dans la table de correspondance), `NON_EXPORTE`, `REDIRECTION_SANS_TA`, `REECRITURE_SANS_SOURCE`, `REGEX_INVALIDE`, `RELAIS_SANS_TA` (sourcetype de la table sans TA), `RULESET_DESC`, `RULESET_MULTIPLES`, `STANZA_COMMENTEE` (en-tête commenté suivi de clés actives), `TA_AUTRE_TECHNOLOGIE`, `TRANSFORM_ABSENT_INDEXEURS`, `TRANSFORM_INTROUVABLE`, `TRANSFORM_NON_APPELE`, `WRITE_META`.

S'y ajoutent les alertes des métriques (§ 5.10) et de la gouvernance (§ 5.11). Le script renvoie le code retour 2 si une alerte bloquante existe (`--check`).

### 5.8 Bilan des surcouches

Pour un TA de surcharge, chaque directive est dans l'un de ces états : appliquée, écrasée, non appliquée sur le tier concerné, ou masquée.

### 5.9 Explorer un sourcetype et testeur de log

- **Filtres** présentés comme les entrées de la documentation des TA (au-dessus du panneau) : Technologie, Sourcetype (ceux de la technologie, suivis de leurs unités par source), Champ, sourcetypes natifs ; affichage immédiat au changement.
- **Liste des sourcetypes** : stanzas props, table de correspondance, inputs actifs, cibles de redirection, chacun avec son origine. Les sourcetypes natifs non utilisés sont masqués par défaut.
- **Onglets** : champs dans l'ordre d'exécution (déclaration retenue ✔) ; traitement du log ; testeur.
- **Testeur** : rejoue l'indexation puis la recherche sur un événement collé, avec `host` et `source` facultatifs, et donne un verdict par champ. Limites signalées : PCRE approché, fonctions eval non couvertes, lookups non CSV non simulées.
- **Lien direct** : `codex_sourcetype?st=…&field=…[&tech=…]` (`st` accepte une unité par source).

### 5.10 TA métriques

- **Déclaration** par la page Configuration, avec une détection qui suggère un TA quand il a `METRIC-SCHEMA-TRANSFORMS`, `metric_name`/`_value` indexés, un index `datatype = metric` ou des sourcetypes `*metric*`.
- **Vue dédiée** (filtre *TA métrique* présenté comme ceux de la documentation des TA) : collecte, conversion, métriques et dimensions, usage (mstats, mcatalog), déclaré / observé, alertes `METRIC_*`.

### 5.11 Gouvernance des knowledge objects (lecture seule)

- **Contenu** : synthèse, constats exportables, inventaire, propriétaires, lookups.
- **Constats** : `LOCAL_DANS_TA_EDITEUR`, `TRANSFORM_INUTILISE`, `LOOKUP_FICHIER_ABSENT`, `LOOKUP_FICHIER_ORPHELIN`, `MACRO_INUTILISEE`, `EVENTTYPE_SANS_TAG`, `NOM_EN_DOUBLE`, `RECHERCHE_PLANIFIEE_TA`, `NOM_AVEC_ESPACE`, `PROPRIETAIRE_ORPHELIN`.

### 5.12 Cache

- Analyse mise en cache par langue dans le processus REST persistant.
- **Cache disque** sous `var/run/codex/cache/`, clé = empreinte de la configuration + version de l'app + version de Python + sources des instantanés.

## 6. Spécification — exports documentaires

- **Word** : `.docx` écrit sans bibliothèque. Schémas en PNG (convertis par le navigateur dans l'app, ou par Pillow dans le script autonome). Importable dans Confluence ou SharePoint.
- **HTML** : autonome, schémas en SVG. **JSON** : mêmes données que le tableau de bord.
- **Script autonome** : `--root`, `--list`, `--tech`, `--out`, `--format`, `--label`, `--lang`, `--check`, `--explain`, `--field`, `--test`, `--sample`, `--host`, `--metric-ta`, `--flow-table` (table de correspondance des flux), `--inputs-export` (export `btool inputs list --debug` d'une instance), `--mapping`, `--system`. Il produit aussi `index.html` et `alertes.csv`.

## 7. Spécification — app Splunk

### 7.1 Vues (Simple XML et RequireJS)

- **Liste** : documentation des TA par technologie (page en onglets : schémas, TA et alertes avec leur nombre, collecte et index, sourcetypes et CIM, champs, indexation ; lignes `depends` sur un jeton par onglet, onglet dans l'adresse, en-tête et exports toujours visibles), explorer un sourcetype, TA métriques, santé de l'ingestion, gouvernance, contrôles, surcouches, configuration.
- **Navigation** :
  - menu latéral à icônes, repliable, avec logo ; barre d'application Splunk masquée ;
  - libellés de menu bilingues courts ;
  - bouton **Modifier** réservé aux rôles qui ont l'écriture sur l'app (`default.meta`), et masqué par le JavaScript pour les autres ;
  - entrées du menu filtrées selon le profil (liste `menu` de la route des préférences) ; vue absente du menu ouverte par son adresse : message à la place du contenu ; boutons d'export masqués sans la capacité d'export.

### 7.2 Commande `| codex`

- **Modes** : `technologies`, `sourcetypes`, `fields`, `index`, `indexes`, `inputs`, `alerts`, `apps`, `diverters`, `cim`, `explain`, `overlay`, `metric_tas`, `metric_names`, `declared`, `gitlab_export`, `confluence_export`, `snapshot_sync`.
- **Options** : `technology=`, `sourcetype=`, `field=`, `app=`, `target=`, `lang=`.
- Les noms de champs sont stables ; seules les valeurs sont traduites.

### 7.3 REST persistant `/services/codex/*` (interne à l'instance)

- **Configuration** : `capability = codex_read`, `passSystemAuth`, sans `acceptFrom`, `passHttpHeaders`/`passHttpCookies`, exposition selon `api_exposure`, `python.version = python3`, `python.required = 3.9,3.13`. Réservé aux écrans de l'app (§ 9.1).
- **Routes** : documentation, schémas, export, paramètres, surcouches, sourcetypes, explication, testeur, métriques, gouvernance, préférences, rôle, état et synchronisation des instantanés, enregistrement des paramètres (`settings_save`), cibles et exports GitLab et Confluence (`*_targets`, `*_target_save`, `*_target_delete`, `*_test`, `*_export`, `*_job`, `*_zip`).
- **Contrôles** : exports documentaires et exports manuels vers une cible existante soumis à `codex_export` (ou à la capacité de la cible) ; configuration des cibles, test et export planifié soumis à la capacité de la cible ; `settings_save` soumis à `codex_curate`.
- Paramètre `lang` partout.

### 7.4 Rôles (préfixe `codex_`)

| Rôle | Profil de l'app | Capacités |
|---|---|---|
| `codex_user` | Utilisateur : tableaux de bord hors administration, aucun export | `codex_read` |
| `codex_datamgmt` | Data management : tout voir ; modifier la table de correspondance des flux, le regroupement des TA et le nom affiché dans les exports ; exports manuels | hérite de `codex_user` ; `codex_curate`, `codex_export` ; lecture de `_internal`, `_configtracker` et de l'index de l'app |
| `codex_admin` | Administrateur : tout | `codex_read`, `codex_admin`, `codex_curate`, `codex_export`, `codex_gitlab`, `codex_confluence` ; lecture de `_internal`, `_configtracker` et de l'index de l'app |
| `codex_service` | compte de service non interactif, propriétaire des recherches planifiées d'export | `search`, `schedule_search`, `codex_read`, `codex_gitlab`, `codex_confluence`, sans héritage ni index |

`admin` et `sc_admin` reçoivent toutes les capacités. Le profil se déduit des capacités effectives (administration, sinon `codex_curate`, sinon consultation) ; la route des préférences renvoie profil, droits et entrées du menu. Le compte de service est créé par l'administrateur ; son nom est paramétrable.

### 7.5 Langue et thème par utilisateur

- **Pied du menu** : FR / EN / Auto, et Clair / Sombre / Auto.
- **Stockage** : KV store `codex_user_prefs`, lu et écrit par le handler REST pour la seule session courante. Paramètres `pref_lang` et `pref_theme` (`lang` est réservé par Splunk).
- **Auto** : valeur par défaut de l'app, sinon locale ou thème du compte, sinon système.
- **Dictionnaire** : `codex_i18n.js` pour l'interface (jetons `codex_lang` et `$t_…$`) ; `i18n.py` et `locales/en_*.json` pour le Python (clé = texte français).

### 7.6 Page Configuration (paramètres répliqués en SHC)

- **Onglets** : **Documentation** (table de correspondance des flux avec vérification ; TA installés avec « exclu », « présent seulement sur le tier de collecte », « TA métrique », « Par source » et « Renommer la technologie » ; nom affiché dans les exports) ; **Collecte** (source de la configuration § 9.3, fréquence de synchronisation, fichiers analysés, génération de la configuration du TA) ; **Exports** (cibles GitLab et Confluence, historique ; lecture seule sans la capacité de la cible) ; **Accès** (menu latéral et onglets par rôle, droits par profil, exposition de l'API) ; **Général** (langue et thème par défaut, rotation des journaux). Onglet gardé dans l'adresse, pastille « non enregistré », points d'alerte (instantané ancien ou dérive ; dernier export en échec), bouton Enregistrer collant.
- **Grille par rôle** : Administrateur tout ; Data management et rôles Splunk supplémentaires réglables ; Utilisateur sans page Configuration. Un onglet fermé n'est ni affiché ni chargé.
- **Enregistrement** : route `settings_save` du handler, qui contrôle le profil (Administrateur : tout ; Data management : table de correspondance, regroupement, nom affiché dans les exports, seulement si l'onglet Documentation lui est ouvert) et les valeurs, puis écrit par l'API REST de Splunk avec le jeton système et journalise la modification.

### 7.7 Santé de l'ingestion

- **États** : silencieux, en retard, index inattendu, non documenté.
- **Indicateurs** : qualité splunkd (LineBreaking, DateParser, Aggregator), latence, débit par sourcetype, hôtes silencieux, files bloquées, `_configtracker`.
- Chaque panneau dit ce qui manque quand l'instance ne voit pas `_internal` (pas de pairs de recherche, ou droits insuffisants).

## 8. Spécification — exports GitLab, Pages et Confluence

### 8.1 Contrainte d'exécution GitLab : runner fourni uniquement

On suppose que **rien ne peut être installé** côté GitLab et que seul le runner fourni est disponible. Son exécuteur est inconnu (shell, Docker ou Kubernetes), il peut ne pas avoir Python, et il peut ne pas accéder à Docker Hub. En conséquence :

- **Mode par défaut `site_build = splunk`** : Splunk construit le site à chaque export et l'écrit dans `_site/`. Le job `pages` ne fait que `mkdir -p public && cp -R "$CODEX_DIR/_site/." public/`, ce qui suffit avec `sh` et `cp` dans **n'importe quelle** image.
- **Image facultative** : une image du registre accessible au runner peut être imposée en `default: image` dans le `.gitlab-ci.yml` racine. La référence est validée (pas de guillemet, d'espace, de majuscule ni de schéma) et nettoyée à la saisie.
- **Mode `site_build = ci`** (option) : `build_site.py` tourne dans la CI. Il faut Python 3 sur le runner, ou une image `CODEX_CI_IMAGE`.
- **Jobs sans tag** : le runner doit accepter les jobs sans tag, ou l'utilisateur ajoute ses tags dans le `.gitlab-ci.yml` racine, dont il est propriétaire.
- **Taille** : les données du site sont publiées en `.json.gz` (gzip déterministe), décompressées par le navigateur avec `DecompressionStream`. Cela respecte la limite de taille de Pages (100 Mo par défaut).

### 8.2 Export GitLab

- **Cibles** : capacité `codex_gitlab`. Réglages : URL, projet, dossier de l'export (aucune lecture ni écriture hors de ce dossier), branche, modes (MR et/ou commit), branche d'export, langue, URL Pages, construction du site, proxy HTTPS facultatif, CA, TLS.
- **Bouton Tester** : projet, rôle, branche protégée, scopes et expiration du jeton.
- **Jeton** : Project Access Token (Developer, `api`), stocké chiffré dans `storage/passwords`, jamais renvoyé au navigateur.
- **Arborescence** : un dossier par technologie (`README.md`, `technology.json`), `_codex/` pour les données transverses et le manifeste `managed_files`, un `README.md` d'index. JSON compact, clés triées, **sortie déterministe**.
- **Synchronisation** : comparaison des blobs Git, un seul commit, rien si rien ne change. En mode MR, la branche d'export est reconstruite. Les suppressions sont limitées au manifeste précédent ; ni le kit ni le `.gitlab-ci.yml` ne sont jamais supprimés.
- **Manuel** : Simuler, Exporter, Télécharger l'archive.
- **Sans cible** : l'archive reste disponible, avec le dossier de l'export, le `.gitlab-ci.yml` racine (include du kit, image facultative), le kit et la construction du site. Elle se décompresse à la racine du dépôt.
- **Planifié** : recherche `codex_gitlab_export_<cible>`, créée désactivée, propriétaire le compte de service ; un seul membre l'exécute en SHC.
- **Historique** : journal dans `var/log/splunk/`, indexé dans `_internal`.

### 8.3 Site GitLab Pages

- **Contenu** : le site reproduit les tableaux de bord (mêmes scripts, textes, langue, thème et menu) : documentation (mêmes onglets, couverture CIM, unités par source), explorateur sans testeur (un fichier par unité), métriques, contrôles, surcouches, gouvernance. Ses pages sont propres au kit : toute évolution d'une vue s'y reporte.
- **Construction** : `build_site.py` découvre les technologies en parcourant les dossiers.
- **Modèles CI** : racine et include, en variante `ci` ou statique. Variable `CODEX_DIR`. `codex-check` tourne hors branche par défaut, `pages` sur la branche par défaut.
- **Visibilité** recommandée : « Only Project Members ».

### 8.4 Export Confluence

- **Éditions** : Data Center / Server (PAT Bearer) et Cloud (e-mail + jeton API ; API v2 pour les pages, v1 pour les étiquettes et pièces jointes). Proxy facultatif.
- **Pages** : une page racine, une page par technologie et une page « Contrôles et gouvernance », en XHTML de stockage, schémas en pièces jointes.
- **Sûreté** : étiquette `codex-managed`, aucune modification d'une page non gérée, conflits signalés, empreinte dans le message de version (pas de version inutile), corbeille facultative.
- **Planifié** : `codex_confluence_export_<cible>`.

## 9. Spécification — deux paquets : app `codex` et TA `TA-codex`

### 9.1 Principe et exigences

| Paquet | Où l'installer | Rôle |
|---|---|---|
| `codex` (app) | search heads (cluster de SH par le deployer), instance tout-en-un, search head Splunk Cloud | interface, analyse, exports, configuration |
| `TA-codex` (TA) | heavy forwarders, indexeurs (par le cluster manager) ; jamais sur les SH ni sur Splunk Cloud | collecteur : instantané des fichiers analysés vers l'index de l'app |

Exigences d'exploitation, à respecter strictement :
- **Aucune API exposée** :
  - **exposition de l'API réglable** (Configuration > Exposition de l'API, `api_exposure`, défaut `0`, réservé aux administrateurs de l'app, sans redémarrage). À `0`, le handler ne sert que les écrans de l'app (en-tête `X-Codex-Client: ui` posé par un `$.ajaxPrefilter` de `codex_prefs.js`, ou marqueurs de Splunk Web : `X-Requested-With`, `X-Splunk-Form-Key`, cookie `splunkweb_csrf_token_*`) et la commande `| codex` (paramètre `codex_client=command`). Tout autre client reçoit un 403, journalisé dans `codex_api.log`. À `1`, tout client authentifié qui a les capacités requises est servi. Les marqueurs ne sont pas un secret : le dire dans l'écran et le README. `restmap.conf` : `passHttpHeaders = true`, `passHttpCookies = true` ;
  - l'app déclare un seul point d'accès REST dans `restmap.conf` (`[script:codex_api]`, handler persistant) : `requireAuthentication = true`, `capability = codex_read`, `passSystemAuth = true`, **sans `acceptFrom`** (splunkd l'applique aux appels relayés par Splunk Web : HTTP 403 sur tous les écrans). Aucun accès anonyme, aucune clé d'API, aucune route pour un usage externe. Les écritures et les exports vérifient en plus `codex_admin`, `codex_gitlab` ou `codex_confluence`. La fermeture du port de gestion aux autres machines relève de `server.conf` (`[httpServer] acceptFrom`) ou du pare-feu ;
  - le TA ne déclare **aucun** `restmap.conf` ni `web.conf [expose:]`. Son écran utilise les API natives : `configs/conf-codex_collector`, `data/inputs/codex_collector/main` et `authentication/current-context`. Les écritures passent par `splunkUtil.getFormKey()` (en-tête `X-Splunk-Form-Key`).
- **Configuration réservée aux administrateurs de l'app** : `codex_admin`, `admin` et `sc_admin`, à la fois dans `metadata/default.meta` (écriture, lecture des vues et des confs d'administration) et par une vérification JS du rôle. Le profil Data management (`codex_datamgmt`) lit la page Configuration et n'en modifie que trois paramètres, par la route `settings_save` contrôlée côté serveur.
- **Index** :
  - nom libre, `codex` par défaut. Règle : `^[a-z0-9_][a-z0-9_-]{0,79}$`, au moins une lettre ou un chiffre, sans « kvstore », jamais un index interne de Splunk (`_internal`, `_audit`…). Un « _ » en tête est accepté : Splunk Web et la CLI le refusent, l'index se crée donc par `local/indexes.conf` du TA et doit figurer explicitement dans `srchIndexesAllowed` (non couvert par `index=*`). Accès restreint par les rôles de l'app, aucun `srchIndexesDefault` ;
  - l'app et le TA refusent un nom invalide.
- **Fichiers analysés déclarés explicitement**, dans l'app et dans le TA :
  - défaut `inputs.conf, props.conf, transforms.conf` et les lookups ;
  - `app.conf`, `codex.conf` et les métadonnées sont toujours lus ;
  - pour les lookups, seuls le nom, la taille et la ligne d'en-tête (64 Ko au plus) sont lus.
- **Rotation des journaux réglable** : `RotatingFileHandler` dans `var/log/splunk/` (indexé dans `_internal`), avec une taille en Mo et un nombre de fichiers :
  - `codex_gitlab.log` et `codex_confluence.log` pour l'app ;
  - `codex_collector.log` pour le TA.
- **Fréquences réglables** :
  - collecte : `interval` de l'entrée, 15 min à 24 h ;
  - envoi complet : `full_every_hours` ;
  - synchronisation sur le SH : cron et `is_scheduled` de `saved/searches/codex_snapshot_sync`, avec les choix `*/15`, `53 * * * *`, `17 */6`, `17 */12`, `17 3`.

### 9.2 TA `TA-codex`

- **Entrée modulaire** `bin/codex_collector.py` :
  - `--scheme` (XML, `streaming_mode` simple) et `--validate-arguments` ;
  - configuration XML lue sur stdin, avec la `session_key` ;
  - `default/inputs.conf` :
    ```
    [codex_collector]
    python.version = python3
    python.required = 3.9,3.13

    [codex_collector://main]
    index = codex
    sourcetype = codex:snapshot
    interval = 3600
    disabled = 0
    ```
  - `README/inputs.conf.spec`.
- **`codex_collector.conf`** :
  - `[collector]` : `analyzed_files`, `lookups`, `full_every_hours`, `roots`, `group`, `role`, `peer_content_hosts`, `exclude_apps`, `exclude_files`, `mask_keys`, `max_file_kb`, `sh_apps`, `sh_apps_regex` ;
  - `[logging]` : `max_size_mb`, `backup_count`, `level` ;
  - précédence : `etc/system/local` > `local/` du TA > `default/` du TA ;
  - module `collector_conf.py` : `DEFAULTS`, `load()` avec la source effective, `analyzed_files()`, `truthy()`, `valid_index()`.
- **Exécution** :
  - rôle détecté par `role.py` (REST, puis fichiers), qui fixe les racines (`auto`). `role` le remplace en cas d'erreur ;
  - `snapshot.collect(conf_files, lookups)` ;
  - btool `inputs list --debug` seulement si `inputs.conf` est analysé ;
  - le bloc instance porte `analyzed_files` et `lookups` ;
  - état dans `var/lib/codex/`.
- **Format 2 des instantanés** :
  - racines par fichier ;
  - bloc instance ;
  - empreinte sémantique ;
  - envoi incrémental, plus un envoi complet périodique ;
  - lookups avec `partial: header`.
- **Secrets** : jamais envoyés (`passwords.conf`, `identities.conf`, clés, certificats, `bin/`). Les valeurs sensibles et les `$7$…` sont masquées.
- **`default/indexes.conf`** :
  - `[codex]` avec seulement `homePath`, `coldPath`, `thawedPath`, `frozenTimePeriodInSecs` (30 jours) et `repFactor = auto`, les seules clés admises par AppInspect `private_app` ;
  - la taille maximale se règle dans `local/indexes.conf`.
- **`default/props.conf`** : découpage et temps de `codex:snapshot` à l'indexation.
- **`authorize.conf`** : capacité et rôle `codex_admin`. **`metadata/default.meta`** : `props` et `indexes` en `export = system`.
- **TA masqué** : `[ui] is_visible = true`, `show_in_nav = false` ; écran ouvert par son adresse ou Gérer les applications > Lancer.
- **Écran** `codex_ta_config` (FR/EN intégré) : index, fréquence, fichiers analysés, lookups, envoi complet, groupe, rôle, racines, exclusions, rotation des journaux.
- **Construction** : `build.sh` ne copie dans `bin/codex/` du TA que `snapshot.py`, `role.py`, `confsyntax.py`, `collector_conf.py` et `logs.py`, plus un `__init__.py` généré. Les versions de l'app et du TA doivent être identiques.

### 9.3 App `codex` : lecture des instantanés

- **Paramètres** (`codex_settings.conf`) : `snapshot_index`, `analyzed_files`, `analyze_lookups`, `log_max_size_mb`, `log_backup_count`, plus `config_source`, `snapshot_roles`, `snapshot_priority`…
- **Filtre du moteur** : `conf.set_analyzed(files, lookups)`. `Layer.conf()` ignore les fichiers non analysés, et l'empreinte du cache inclut la liste. La page Configuration avertit que la couverture CIM demande `eventtypes.conf` et `tags.conf`, et la gouvernance `macros.conf` et `savedsearches.conf`.
- **Synchronisation** :
  - recherche planifiée `codex_snapshot_sync` ou bouton ;
  - lecture de l'index avec la clé système ;
  - matérialisation par génération dans `var/run/codex/snapshot/` ;
  - `config_source = auto` : les instantanés dès qu'une autre instance en a envoyé, sinon les apps locales ;
  - priorité à la copie locale : les TA absents du SH viennent de l'instantané et sont classés « HF », sans aucune liste à tenir ;
  - dérives par groupe ;
  - `sync()` refuse un index invalide.
- **Génération de la configuration du TA** : la page Configuration produit `codex_collector.conf` et `inputs.conf`, avec aperçu et téléchargement et des commentaires FR/EN, à déposer dans `etc/manager-apps/TA-codex/local/` du cluster manager. Les pairs n'ont pas d'écran, et `peer-apps` est en lecture seule.
- **Profil de l'instance** : seulement affiché (rôle détecté), sans aucun blocage.

### 9.4 Documentation : un chapitre par environnement

Les README de l'app et du TA (FR et EN) contiennent :
1. **Architecture distribuée** :
   - cluster manager : TA dans `manager-apps`, fichiers `local/` générés par l'app, `validate` puis `apply cluster-bundle` ;
   - HF : TA installé par l'interface ou par un deployment server avec `excludeFromUpdate = $app_root$/local`, réglage par l'écran, même `group` pour les HF jumeaux, tous les HF envoient ;
   - deployer : app dans `shcluster/apps`, puis `apply shcluster-bundle`, création du compte de service, source automatique, synchronisation.
2. **Tout-en-un** : l'app seule suffit (source locale). Le TA est facultatif.
3. **Splunk Cloud** :
   - index créé par Paramètres > Index ou ACS (le `indexes.conf` du TA n'y sert pas) ;
   - app privée soumise au vetting ;
   - TA seulement sur les HF du client ;
   - jamais sur le SH ni sur les indexeurs Cloud.

Les README traitent aussi : restmap (capacité, absence d'`acceptFrom`), dépannage, rôles, fichiers analysés, rotation, fréquences, règle de nommage de l'index, désinstallation (`var/lib/codex`, `var/run/codex`).

## 10. Paramétrage (valeurs neutres par défaut)

| Paramètre | Défaut | Rôle |
|---|---|---|
| `flow_table` | vide | table de correspondance des flux (sourcetype, index, hôte), facultative |
| `flow_table_columns` | `sourcetype,index,host` | noms des colonnes |
| `collection_only_apps` | vide | TA présents seulement sur le tier de collecte (si aucun instantané) |
| `hec_tier` | `auto` | tier qui porte les collecteurs HEC si aucun instantané ne le dit |
| `exclude_apps` | apps Splunk natives | apps exclues du regroupement (elles restent dans la précédence) |
| `metric_list` | vide | TA métriques |
| `source_split_list` | vide | TA dont chaque source fixe est documentée à part |
| `[mapping]` | vide | regroupements forcés |
| `default_lang` / `default_theme` | `auto` | valeurs par défaut de l'app |
| `config_source` / `snapshot_index` / `snapshot_roles` | `auto` / `codex` / `hf,idx` | vision distribuée |
| `analyzed_files` / `analyze_lookups` | `inputs.conf, props.conf, transforms.conf` / `1` | fichiers analysés (app et TA) |
| `log_max_size_mb` / `log_backup_count` | `10` / `5` | rotation des journaux (app et TA) |
| `api_exposure` | `0` | exposition de l'API interne aux clients autres que les écrans et la commande |
| `menu_datamgmt` / `menu_user` / `menu_roles` | tout / tout sauf Configuration et Recherche / vide | menu latéral par profil et rôles Splunk supplémentaires (`role=vue|vue;…`) |
| `tabs_datamgmt` / `tabs_roles` | tous les onglets / vide | onglets de la page Configuration par profil et rôles supplémentaires |
| compte de service | `svc_codex` | propriétaire des exports planifiés |

**Correspondance avec l'implémentation d'origine (tacoldoc 3.0.0, ancien nom de CODEX)**, à titre d'information. L'implémentation d'origine utilise d'autres noms. Une régénération adopte **uniquement** les noms génériques ci-dessus, sans alias :

| Nom générique | Nom dans l'implémentation d'origine | Écart |
|---|---|---|
| `flow_table` (`--flow-table`) | `relay_lookup` (`--relay-lookup`) | colonnes fixes `index,host,sourcetype` en 2.0.6 |
| `collection_only_apps` | `hf_only_apps` (racine `HF_SH` du script) | — |
| `--inputs-export` | `--hf-inputs` | — |
| `hec_tier` | — | **non implémenté** : les flux de la table y sont rattachés aux indexeurs |

## 11. Contraintes techniques et pièges connus

- **AppInspect, app privée** :
  - `python.version` + `python.required = 3.9,3.13` sur commands, restmap et inputs ;
  - un déclencheur `reload.<conf>` par conf personnalisée ;
  - pas de `local/` dans le paquet ; `check_for_updates = false` ;
  - **pas de `rm -rf`** dans les fichiers livrés, modèles CI compris.
- **genlibs** : chaque module sensible (`subprocess`, `socket`, `pickle`, `importlib.util`, `gzip`…) doit avoir une justification.
- **Handler REST persistant** : redémarrer Splunk après chaque installation.
- **Refonte ou renommage** : retirer l'ancien nom de tous les textes de l'interface, des aides, de `searchbnf.conf`, du code et des requêtes. Rien n'est migré.
- **Sorties d'export déterministes** : pas de date ni d'ordre instable, pour ne pas créer de commit ou de version Confluence inutile.
- **Deployment server** : `excludeFromUpdate = $app_root$/local` est conseillé. `peer-apps` est en lecture seule : les réglages du TA vont dans `manager-apps/TA-codex/local/` ; tout redéploiement provoque un redémarrage progressif.
- **`indexes.conf` d'une app privée** : seules `homePath`, `coldPath`, `thawedPath`, `frozenTimePeriodInSecs`, `disabled`, `datatype` et `repFactor` sont admises par AppInspect.
- **Nom d'index** : un `_` en tête est refusé par Splunk Web et la CLI mais accepté par `indexes.conf` ; l'app l'accepte, refuse les index internes de Splunk, et l'accès passe par `srchIndexesAllowed` explicite.
- **Tests hors Splunk** : définir `SPLUNK_HOME`.
- **`acceptFrom` dans `restmap.conf`** : à proscrire pour un point d'accès appelé par les écrans. splunkd l'applique aux appels relayés par Splunk Web (403 même avec `mgmtHostPort = 127.0.0.1`).
- **`splunk.rest.simpleRequest` et 404** : une exception (`ResourceNotFound`) est levée même avec `raiseAllErrors=False`. Tous les appels REST de l'app passent par un statut extrait de l'exception (`rest_error_status`), car une entrée KV absente ou une création après 404 sont des cas normaux.
- **Rôles définis par l'app et par le TA** (tout-en-un) : `authorize.conf` est fusionné en contexte global, et « TA-codex » prime sur « codex » (ordre ASCII). Le TA ne déclare donc pour `codex_admin` que la capacité, sans `importRoles` ni autre clé que l'app définit aussi.
- **Droits de la session** : calculés une fois par requête (`whoami`) ; repli sur `authentication/users/<compte de la session>` avec le jeton système si `current-context` échoue. Si le REST interne ne répond pas, un bandeau affiche le code HTTP (jamais de bouton masqué sans explication).
- **Détection** : une détection erronée ne doit jamais casser une fonction ; elle se corrige par `role` dans `codex_collector.conf`.
- **Commentaires Splunk** : jamais de commentaire en fin de ligne ; une seule règle de lecture des .conf dans tout le code.
- **Site Pages** : les vues Simple XML n'y sont pas reprises ; reporter chaque évolution dans les pages du kit et vérifier le site construit.
- **Splunk Cloud** : app privée soumise au vetting ; index créé par ACS ou l'interface ; TA seulement sur les HF du client ; ne rien supposer d'Enterprise.

## 12. Plan de génération par phases

| Phase | Contenu | Critères d'acceptation |
|---|---|---|
| 1 | Moteur (§ 5.1–5.7) avec le modèle de collecte générique, script autonome, exports, i18n | Jeux de TA synthétiques couvrant : autonome, HF + indexeurs, HEC sur HF puis sur indexeurs, syslog avec et sans table, réécritures |
| 2 | App minimale : tableau de bord, commande, REST, Configuration, technologies, détourneurs | AppInspect sans échec |
| 3 | Explorer un sourcetype et testeur de log | Verdicts corrects sur les jeux de test |
| 4 | TA métriques | Vue, alertes, export |
| 5 | Export GitLab, site Pages en mode `splunk` (défaut) et `ci`, gzip, archive sans cible, image facultative | Faux GitLab : commit unique, idempotence, suppressions limitées ; job `pages` rejoué avec `sh`/`cp` |
| 6 | Menu à icônes, couverture CIM, santé, gouvernance, cache disque, préférences par utilisateur, rôles | Bouton Modifier invisible pour `codex_user` |
| 7 | Export Confluence | Faux Confluence : étiquette, conflits, idempotence |
| 8 | Deux paquets (§ 9) : TA collecteur (entrée modulaire, index, écran sur API natives), lecture sur l'app (`config_source = auto`, dérives), fichiers analysés, REST interne, rotation, fréquences, génération de la configuration du TA, documentation par environnement | AppInspect 0 échec sur les deux paquets ; détection juste sur chaque topologie simulée ; un TA présent seulement sur un HF simulé est classé « tier de collecte » |

## 13. Validation de bout en bout

- **Stubs Splunk** (`splunk.rest`, `splunk.Intersplunk`) : KV par collection, export de recherche simulé, rôles.
- **Harnais d'interface** : relais vers le handler REST, faux GitLab et faux Confluence ; captures Playwright des écrans modifiés.
- **Faux `SPLUNK_HOME`** par topologie : autonome, HF, indexeur pair, SH, avec des TA synthétiques ; harnais simulant les API natives (`configs/conf-*`, `data/inputs`, `current-context`) pour l'écran du TA.

## 14. Règle de maintenance

À chaque évolution de l'app :
- mettre à jour ce document **et** le prompt maître spécifique, avec en-tête et journal ;
- garder ce document **sans aucune** valeur propre à une organisation ;
- republier les deux documents.

## 15. Journal

| Version | Date | Équivalent tadoc | Changement |
|---|---|---|---|
| 1.0 | 14/11/2026 | 2.0.6 | Création : variante générique du prompt maître (modèle de collecte générique, paramétrage neutre, runner GitLab seul imposé) |
| 1.1 | 14/11/2026 | 2.0.6 | App renommée TA-collect-documentation ; tous les préfixes, commandes et identifiants en `tacoldoc` (§ 1 bis) |
| 1.2 | 16/11/2026 | 2.0.7 | Message sans instantané adapté au paquet unique ; piège « textes obsolètes après refonte » |
| 1.3 | 16/11/2026 | 2.0.8 | Principe « configuration finale seule » : aucun code de migration, de compatibilité ni d'alias |
| 1.4 | 24/11/2026 | 3.0.0 | Scission app `collect-documentation` + TA `TA-collect-documentation` ; aucune API exposée ; index `tacoldoc` restreint ; fichiers analysés ; rotation et fréquences ; génération de la configuration du TA ; un chapitre de documentation par environnement |
| 1.5 | 26/11/2026 | 3.0.1 | Rôle de l'app non redéfini par le TA (précédence) ; repli des droits de session ; bandeau de diagnostic du REST interne |
| 1.6 | 26/11/2026 | 3.0.2 | `acceptFrom` retiré du `restmap.conf` (bloque les écrans relayés par Splunk Web) |
| 1.7 | 26/11/2026 | 3.0.3 | 404 levé par `simpleRequest` traité comme un statut (préférences absentes) |
| 1.8 | 28/11/2026 | 3.1.0 | Exposition de l'API réglable dans l'administration (`api_exposure`) |
| 1.9 | 28/11/2026 | 3.2.0 | Profils Administrateur / Data management / Utilisateur et menu latéral par rôle ; enregistrement des paramètres contrôlé par profil |
| 1.10 | 02/12/2026 | 3.2.1 | Nom d'index commençant par « _ » accepté ; index internes de Splunk refusés |
| 1.11 | 02/12/2026 | 3.3.0 | Page Configuration en cinq onglets ; onglets ouverts selon le rôle |
| 1.12 | 02/12/2026 | 3.4.0 | Documentation des TA en onglets ; distinction par source ; filtres de l'explorateur et des TA métriques alignés sur ceux de la documentation |
| 1.13 | 03/12/2026 | 3.4.1 | Site Pages aligné sur les vues (onglets, couverture CIM, unités par source) ; piège ajouté |
| 1.14 | 22/12/2026 | 3.4.2 | Renommage CODEX (app `codex`, TA `TA-codex`, préfixe `codex`) ; TA masqué ; règle unique de lecture des .conf ; alertes `COMMENTAIRE_EN_LIGNE` et `STANZA_COMMENTEE` |
