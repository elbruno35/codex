# CODEX — Documentation de la collecte des TA / TA collection documentation

*[Français](#français) · [English](#english)*

## Français

Documente le traitement des logs par les TA de toute l'architecture Splunk (HF, indexeurs, search heads) : technologies, sourcetypes d'entrée et finaux, chaîne d'indexation (découpage, temps, SEDCMD, TRANSFORMS, RULESET), champs créés à la recherche dans l'ordre d'évaluation, correspondance CIM, contrôles de précédence. Export Word pour la macro d'import Confluence, ou HTML.

Compatible Splunk Enterprise 9.4 (Python 3.9 embarqué), sans dépendance ni accès Internet.

### Composants

| Paquet | Où l'installer | Rôle |
|---|---|---|
| `codex-<version>.tgz` (app) | search heads (cluster de SH par le deployer), instance tout-en-un, search head Splunk Cloud | tableaux de bord, analyse, exports Word / HTML / GitLab / Confluence, configuration |
| `TA-codex-<version>.tgz` (TA) | heavy forwarders (les deux HF actif / passif) et indexeurs (par le cluster manager) | collecteur : envoie dans un index propre à l'app un instantané des fichiers analysés de l'instance (secrets masqués) |

**Index** : `codex` par défaut (nom libre : minuscules, chiffres, `_` et `-`, sans `-` en tête, ni index interne de Splunk comme `_internal` ou `_audit`). Un nom commençant par `_` (ex. `_codex`) est accepté : c'est un index « interne », absent de `index=*` et des index cherchés par défaut. Splunk Web et la CLI refusent ce nom : déclarer l'index dans `local/indexes.conf` du TA (cluster manager : `manager-apps/TA-codex/local/indexes.conf`). Il est réservé à l'app : seuls `codex_admin`, `codex_datamgmt`, `admin` et `sc_admin` peuvent le lire (`srchIndexesAllowed`), il n'est cherché par défaut pour aucun rôle, et la synchronisation le lit avec le compte système de l'app. Le TA le crée sur les indexeurs (`default/indexes.conf`, `repFactor = auto`, rétention de 30 jours). Autre nom : régler le même nom dans l'écran du TA, dans Configuration > Source de la configuration de l'app, et dans `local/authorize.conf` de l'app (`srchIndexesAllowed` des rôles `codex_admin` et `codex_datamgmt`).

**Fichiers analysés** : liste déclarée dans l'app (Configuration > Fichiers analysés) et dans le TA (écran du TA), par défaut `inputs.conf`, `props.conf`, `transforms.conf` et les lookups. `app.conf` et les métadonnées sont toujours lus. Pour les lookups, seuls le nom, la taille et la ligne d'en-tête (colonnes) sont lus, jamais le contenu. La couverture CIM utilise `eventtypes.conf` et `tags.conf`, la gouvernance `macros.conf` et `savedsearches.conf` : les ajouter à la liste pour ces vues.

**Exposition de l'API désactivée par défaut** (Configuration > Exposition de l'API, `api_exposure`) :
- l'app déclare un seul point d'accès REST dans `restmap.conf` (`[script:codex_api]`, handler persistant). Session authentifiée et capacité `codex_read` toujours exigées ; écritures et exports contrôlent en plus `codex_admin`, `codex_curate`, `codex_export`, `codex_gitlab` ou `codex_confluence`. **Exposition désactivée (défaut)** : seuls les écrans de l'app (marqueurs posés par Splunk Web et par l'app) et la commande `| codex` sont servis ; tout autre client (script, curl, intégration) reçoit un 403, journalisé dans `codex_api.log` (index `_internal` : `index=_internal source=*codex_api.log*`). **Exposition activée** : tout client authentifié ayant les capacités requises peut appeler les routes `/services/codex/*`. Ces marqueurs ne sont pas un secret : un client authentifié peut les imiter ; l'option sépare l'usage prévu des appels d'autres outils, la protection restant l'authentification, les capacités et le réseau. Pas d'`acceptFrom` (splunkd l'applique aux appels relayés par Splunk Web, ce qui bloque les écrans) : pour fermer le port de gestion aux autres machines, utiliser `server.conf` (`[httpServer] acceptFrom`) ou le pare-feu, en gardant les flux du cluster ;
- le TA ne déclare aucun point d'accès : son écran utilise les API natives de Splunk (`configs/conf-codex_collector`, `data/inputs/codex_collector`) ;
- les exports GitLab et Confluence sont des appels sortants depuis le search head.

**Administration réservée aux administrateurs de l'app** (`codex_admin`, `admin`, `sc_admin`) : page Configuration de l'app, écran du TA, fichiers `codex_*.conf` (droits d'écriture dans `metadata/default.meta`). Le profil Data management (`codex_datamgmt`) voit la page Configuration et n'y modifie que la lookup des relais, le regroupement des TA et le nom affiché dans les exports : la page enregistre par la route `/services/codex/settings_save` du handler, qui contrôle le profil et les valeurs avant d'écrire `local/codex_settings.conf` avec le jeton système (modification journalisée dans `codex_api.log`).

**Réglages d'administration** :
- *rotation des journaux* : taille maximale (Mo) et nombre de fichiers conservés, pour `codex_gitlab.log` et `codex_confluence.log` (app, Configuration > Journaux de l'app) et pour `codex_collector.log` (écran du TA). Journaux dans `var/log/splunk`, indexés dans `_internal` ;
- *fréquence* : collecte (écran du TA, paramètre `interval` de l'entrée), envoi complet (heures), synchronisation sur le search head (Configuration > Fréquence de synchronisation).

### Rôles

| Rôle | Profil de l'app | Droits |
|---|---|---|
| `codex_user` | **Utilisateur** : analystes | tableaux de bord en consultation, hors administration ; aucun export (Word, HTML, GitLab, Confluence) ; capacité `codex_read` ; hérite de `user` ; aucun accès à l'index de l'app |
| `codex_datamgmt` | **Data management** : équipe qui tient le référentiel des TA | tout voir, page Configuration comprise ; modifier la lookup des relais, le regroupement des TA par technologie (colonne « Renommer la technologie ») et le nom affiché dans les exports ; exports manuels (Word, HTML, GitLab et Confluence vers une cible existante, zip) ; pas de configuration des cibles, ni des autres paramètres, ni d'édition des tableaux de bord ; capacités `codex_read`, `codex_curate`, `codex_export` ; lecture de `_internal`, `_configtracker` et de l'index de l'app |
| `codex_admin` | **Administrateur** : référents de l'app | tout : page Configuration complète (menu par rôle compris), écran du TA, cibles et exports GitLab et Confluence, édition des tableaux de bord ; capacités `codex_admin`, `codex_curate`, `codex_export`, `codex_gitlab`, `codex_confluence` ; lecture de `_internal`, `_configtracker` et de l'index de l'app |
| `codex_service` | **fonctionnement** : compte de service non interactif (`svc_codex`, à créer) | propriétaire des recherches planifiées d'export ; capacités `search`, `schedule_search`, `codex_read`, `codex_gitlab`, `codex_confluence` |

`admin` et `sc_admin` ont le profil Administrateur. Le profil d'un compte se déduit de ses capacités effectives (rôles hérités compris) : `codex_admin` → Administrateur, sinon `codex_curate` → Data management, sinon Utilisateur.

**Menu latéral par rôle** (Configuration > Menu latéral par rôle) : matrice des entrées du menu proposées à chaque profil. L'Administrateur voit tout ; par défaut, Data management voit tout et l'Utilisateur tout sauf la section Administration (Configuration, Recherche). La Configuration n'est jamais proposée à l'Utilisateur. Des rôles Splunk supplémentaires (ex. `soc_analyst`) peuvent être ajoutés en colonne : leurs entrées complètent le menu du profil des comptes qui possèdent ce rôle directement. Le menu règle l'affichage : une vue retirée du menu affiche un message si elle est ouverte par son adresse ; les droits restent ceux des capacités, contrôlés par le serveur à chaque appel. Le bouton « Modifier » (Edit) des tableaux de bord n'apparaît qu'aux administrateurs, et l'écriture des vues leur est réservée par `metadata/default.meta`.

**Page Configuration en onglets** :

| Onglet | Contenu | Modifiable par |
|---|---|---|
| Documentation | lookup des relais, TA analysés et regroupement par technologie, nom affiché dans les exports | Administrateur, Data management |
| Collecte | source de la configuration (index, état par hôte, dérives), fréquence de synchronisation, fichiers analysés, génération de la configuration du TA | Administrateur |
| Exports | cibles GitLab et Confluence, historique | Administrateur (Data management : lecture) |
| Accès | menu latéral et onglets par rôle, droits par profil, exposition de l'API | Administrateur |
| Général | langue et thème par défaut, journaux de l'app (rotation) | Administrateur |

L'onglet ouvert est gardé dans l'adresse (`…/codex_config#exports`). Une pastille bleue signale des modifications non enregistrées ; un point orange signale, sur Collecte, un instantané plus ancien que la fenêtre relue ou une dérive, et sur Exports, un dernier export en échec. Le bouton « Enregistrer » reste visible en bas de page sur les onglets modifiables par le rôle.

**Onglets par rôle** (Configuration > Accès, partie basse de la grille) : l'Administrateur a tous les onglets ; l'Utilisateur n'ouvre pas la page Configuration ; pour Data management (et les rôles Splunk supplémentaires de ses comptes), chaque onglet se coche ou se décoche (`tabs_datamgmt`, `tabs_roles`). Un onglet fermé n'est pas affiché, ses données (cibles d'export) ne sont pas chargées, et le serveur refuse l'enregistrement de Data management si l'onglet Documentation ne lui est pas ouvert. Aucun onglet ouvert : la page affiche un message.

Le TA définit aussi le rôle `codex_admin` (capacité `codex_admin`) pour son écran sur les HF.

### Chapitre 1 — Architecture distribuée : cluster de SH (deployer), cluster d'indexeurs (cluster manager), deux HF actif / passif

1. **Indexeurs (cluster manager)** :
   1. copier `TA-codex/` dans `$SPLUNK_HOME/etc/manager-apps/` du cluster manager ;
   2. réglages du collecteur : dans l'app, Configuration > **Configuration du TA (génération)**, télécharger `codex_collector.conf` et `inputs.conf`, et les déposer dans `etc/manager-apps/TA-codex/local/` (les pairs n'ont pas d'écran : `peer-apps` est en lecture seule) ;
   3. `splunk validate cluster-bundle`, puis `splunk apply cluster-bundle` : redémarrage progressif des pairs. L'index `codex` est créé sur chaque pair ;
   4. chaque pair envoie sa configuration (racines `peer-apps` et `etc/apps`). Pour limiter le volume, `peer_content_hosts` (un ou deux pairs envoient le contenu, les autres seulement les empreintes : les dérives entre pairs restent visibles).
2. **Heavy forwarders (les deux, actif et passif)** :
   1. installer `TA-codex` sur chaque HF (Gérer les apps > Installer depuis un fichier, ou deployment server avec `excludeFromUpdate = $app_root$/local` dans la classe de serveurs, pour garder les réglages) ;
   2. redémarrer le HF ;
   3. ouvrir l'écran du TA, absent de l'accueil et du menu des applications : `https://<hf>:8000/app/TA-codex/codex_ta_config`, ou Applications > Gérer les applications > TA-codex > Lancer l'application (compte `codex_admin` ou `admin`) : vérifier l'index (`codex`), la fréquence, les fichiers analysés ; mettre le même **groupe** sur les deux HF (ex. `hf_pool`) : l'écran des dérives de l'app compare alors les deux HF (TA ou inputs absents du passif) ;
   4. le HF transmet les instantanés aux indexeurs par son `outputs.conf` habituel. Le HF passif doit avoir Splunk démarré pour envoyer les siens.
3. **Search heads (deployer)** :
   1. copier `codex/` dans `$SPLUNK_HOME/etc/shcluster/apps/` du deployer ;
   2. `splunk apply shcluster-bundle -target https://<membre>:8089` : redémarrage progressif des membres ;
   3. créer le compte `svc_codex` (rôle `codex_service`) et attribuer `codex_user` / `codex_datamgmt` / `codex_admin` ;
   4. dans l'app, Configuration > Source de la configuration : source **Automatique**, index `codex`, puis **Synchroniser maintenant**. Le tableau d'état liste les HF et les indexeurs ; les réglages de la page sont répliqués entre les membres.
4. **Vérifier** : `| codex mode=technologies` dans l'app ; journal du collecteur sur un HF : `index=_internal source=*codex_collector.log*`.

### Chapitre 2 — Instance tout-en-un

1. Installer l'app `codex` (Gérer les apps > Installer depuis un fichier), redémarrer Splunk.
2. L'app documente directement les TA de l'instance (source **Automatique** → apps locales). Le TA n'est pas nécessaire.
3. Facultatif, pour tester le TA : l'installer aussi, redémarrer. Son `indexes.conf` crée l'index `codex` localement. L'app ignore les instantanés que l'instance s'envoie à elle-même et reste en source locale.
4. Régler les fichiers analysés, la rotation des journaux et la fréquence de synchronisation dans Configuration.

### Chapitre 3 — Splunk Cloud Platform

1. **Index** : créer `codex` (type événements) par Paramètres > Index ou par l'API ACS. Le `indexes.conf` du TA n'est pas utilisé sur Splunk Cloud.
2. **App** : installer `codex` sur le search head comme app privée (Gérer les apps > Installer une app depuis un fichier, ou ACS), après la validation automatique de Splunk Cloud. Points à valider lors de cette validation : handler REST persistant du `restmap.conf`, recherches planifiées, collection KV store.
3. **TA** : à installer seulement sur les heavy forwarders du client (Splunk Enterprise), qui envoient les instantanés vers Splunk Cloud par leurs `outputs.conf` (application de transfert universelle de Splunk Cloud). Ne pas l'installer sur le search head ni sur les indexeurs de Splunk Cloud (gérés par Splunk : leur configuration n'est pas lue).
4. Rôles et compte de service : comme au chapitre 1 ; `sc_admin` reçoit les capacités de l'app.
5. Dans l'app : source Automatique, index `codex`, Synchroniser maintenant.

### Mise à jour

Désinstaller l'ancienne version puis installer la nouvelle (app et TA de même version), et redémarrer. Données de travail hors des dossiers, recréées au besoin : `$SPLUNK_HOME/var/lib/codex/` (état du collecteur), `$SPLUNK_HOME/var/run/codex/` (cache d'analyse, instantanés reconstruits) ; les instantanés indexés expirent selon la rétention de l'index.

**Secrets** : jamais envoyés (`passwords.conf`, `identities.conf`, clés, certificats, `bin/`) ; valeurs des clés sensibles (`password`, `secret`, `token`, `api_key`, `credential`…) et valeurs chiffrées `$7$…` remplacées par `********` avant envoi (`mask_keys`).

Redémarrer Splunk après chaque installation ou mise à jour de l'app : le handler REST est persistant et garde sinon l'ancien code en mémoire.

### Dépannage

- **Bandeau rouge « API de l'app non exposée » (HTTP 403) sur les écrans** : les marqueurs des écrans ne sont pas parvenus au handler (proxy intermédiaire qui retire les en-têtes, par exemple). Activer l'exposition (Configuration > Exposition de l'API) ou, si la page Configuration est inaccessible, mettre `api_exposure = 1` dans `local/codex_settings.conf` de l'app (pris en compte sans redémarrage).
- **Bandeau rouge « Le service interne de l'app ne répond pas »** : le bandeau affiche le code HTTP et le message de splunkd. 403 : le compte n'a pas la capacité `codex_read` (rôles `codex_user`, `codex_datamgmt`, `codex_admin`, `admin`, `sc_admin`), ou un `acceptFrom` a été ajouté au `restmap.conf` de l'app (à retirer de `local/restmap.conf`). Autre code : consulter `index=_internal sourcetype=splunkd codex_rest`.
- **Pas d'entrée Configuration ni de bouton GitLab avec un compte administrateur** : contrôler les droits vus par Splunk avec `| rest /services/authentication/current-context splunk_server=local | table username roles capabilities` (`codex_admin` et `codex_gitlab` doivent apparaître), puis vider le cache du navigateur (préférences gardées dans le stockage local) et recharger.

### Utilisation

- **Tableau de bord** : choisir une technologie. Il affiche les schémas (vue d'ensemble, indexation par entrée, recherche par sourcetype), les TA, les alertes, les sourcetypes, les champs et les directives d'indexation.
- **Schéma « Où modifier ? »** (en tête du document et premier onglet du tableau de bord) : pour chaque flux, une ligne Indexation et une ligne Recherche affichent les TA impliqués de gauche à droite, du moins prioritaire au plus prioritaire (indexation : précédence globale, 000_ gagne ; recherche : précédence app/user, zzz_ gagne). Le TA le plus à droite (★) porte la configuration qui s'applique : c'est là qu'il faut créer ou surcharger. Pour une surcharge, seuls les noms des clés (indexation) ou des champs (recherche) concernés sont indiqués ; une clé écrasée par un TA plus prioritaire est marquée « ignoré ».
- **Couleurs du schéma d'ensemble** : chaque cheminement (entrée issue d'une collecte) a sa propre couleur, de la collecte jusqu'au sourcetype final (flèches et liseré des boîtes). Dès que plusieurs cheminements se rejoignent (même sourcetype final, ou groupe de sourcetypes traités dans une même boîte), la suite est en gris neutre.
- **Lisibilité des schémas** : chaque flèche a son propre couloir et ses propres points de départ et d'arrivée (aucun lien superposé) ; chaque boîte d'entrée indique les TA qui portent sa chaîne ; les index par défaut affichent les motifs d'hôtes de la lookup des relais (ou les inputs), pas un nombre d'hôtes.
- **Exporter Word (Confluence)** : le navigateur convertit les schémas en PNG, l'app assemble le `.docx` et le télécharge. Il s'importe ensuite avec la macro d'import Word de Confluence.
- **Exporter HTML** : document autonome avec les schémas en SVG.
- **Commande** `| codex` :
  - `| codex` : technologies
  - `| codex technology=fortinet mode=sourcetypes|fields|index|alerts|apps|diverters [sourcetype=<st>]`
  - `mode=diverters` : TA d'autres technologies qui peuvent détourner des logs de la technologie (réécriture de sourcetype à l'indexation sur un de ses sourcetypes, ex. TA Cisco officiels sur `[syslog]`). Ils sont retirés de la liste des TA et des schémas, présentés dans un panneau dédié et signalés par l'alerte `TA_AUTRE_TECHNOLOGIE`
  - `| codex mode=explain sourcetype=<st> [field=<champ>]` : déclarations des champs d'un sourcetype dans l'ordre d'exécution, effet de chacune et déclaration retenue (`retenue=1`)
  - `| codex mode=metric_tas` : TA métriques déclarés et suggérés (raisons) ; `| codex mode=metric_names app=<TA>` : métriques (noms ou motifs) déclarées par la configuration du TA
  - `| codex mode=alerts` : tous les contrôles
  - option `lang=fr|en` (défaut `fr`) sur toutes les formes : `| codex mode=alerts lang=en`
- **Endpoint REST interne** (écrans et commande seulement, sauf exposition de l'API activée ; session et capacité `codex_read` exigées) `/services/codex/{technologies,technology,figures,export,settings,overlay,sourcetypes,explain,test,metrics,metrics_export,gitlab_*}`, paramètre `lang=fr|en` sur toutes les routes.

### Langue (français / anglais)

Chaque utilisateur choisit sa langue dans le pied du **menu latéral** (FR / EN / Auto). Le choix est enregistré dans son profil CODEX (collection KV store `codex_user_prefs` de l'app, une entrée par compte, lue et écrite par le handler REST pour le seul utilisateur de la session) et le suit sur tous ses navigateurs. **Auto** = langue par défaut de l'app (page Configuration, `default_lang`), sinon langue de l'interface Splunk de l'utilisateur (`$C.LOCALE` : `fr…` → français, sinon anglais).

- **Tableaux de bord** : le module `appserver/static/codex_i18n.js` contient le dictionnaire FR/EN de tous les textes de l'interface (mêmes clés dans les deux langues). À l'ouverture d'une vue, il fixe le jeton `codex_lang` (`fr`/`en`) et un jeton par libellé (`$t_...$` : titres de panneaux, valeurs calculées en SPL, listes `rename` des en-têtes de colonnes). Toutes les recherches `| codex ... lang=$codex_lang$` attendent ce jeton. Titre, description, libellés des entrées et choix statiques des listes déroulantes sont traduits par le JavaScript (Simple XML ne les remplace pas par jeton). Les vues sans JavaScript propre chargent `codex_i18n_view.js`.
- **Menu de l'app** : les libellés du menu sont ceux des vues, bilingues et courts (« Contrôles · Checks »), car Splunk ne permet pas de les traduire dynamiquement.
- **Commande** `| codex` : option `lang` (défaut `fr`). Les **noms** de champs restent identiques dans les deux langues (`severite`, `constat`, `role`...) ; les **valeurs** (messages du moteur, rôles, sévérités, états) sont produites dans la langue demandée. Les tableaux de bord renomment les colonnes à l'affichage. En mode `overlay`, le champ `etat` (appliqué / écrasé / non appliqué / masqué, traduit) sert aux filtres et aux couleurs.
- **Endpoint REST** : paramètre `lang` (query string ou corps JSON) ; documents Word/HTML, schémas et messages d'erreur dans cette langue ; chaque réponse indique la langue retenue (`lang`).
- **Moteur** : `bin/codex/i18n.py` (`set_lang`, `_`) et les catalogues `bin/codex/locales/en_*.json` (texte français → texte anglais ; `en_app.json` pour les textes des scripts de l'app). Un texte absent du catalogue reste en français.
- **Cache** : l'analyse est mise en cache **par langue** dans le processus REST persistant ; une modification de configuration invalide toutes les langues. L'analyse complète est aussi **sauvegardée sur disque** (`$SPLUNK_HOME/var/run/codex/cache/`, clé = empreinte de la configuration + version de l'app + version de Python) : redémarrage de splunkd et commande `| codex` (nouveau processus à chaque recherche) repartent en ~0,1 s au lieu de plusieurs secondes.

### Thème (clair / sombre)

L'app suit le thème du compte Splunk (préférences utilisateur, `default_system_theme` = thème du système) ; chaque utilisateur peut le forcer dans le pied du menu latéral (Clair / Sombre / Auto), enregistré dans son profil CODEX. Auto = thème par défaut de l'app (Configuration, `default_theme`), sinon thème du compte Splunk, sinon thème du système. Les vues Simple XML sont rendues dans le thème retenu par le paramètre d'URL `theme` (rechargement unique si besoin ; les liens du menu le portent). Le site GitLab Pages propose le même choix, mémorisé dans le navigateur.

### Temps réel

L'app lit `etc/apps/*/{default,local,metadata}` et `etc/system` au moment de l'appel. Un cache est invalidé dès qu'un fichier `.conf` ou `.meta` change (empreinte mtime + taille).

### Tableaux de bord

Navigation par le **menu latéral gauche à icônes** (sections Documentation, Contrôles, Administration), repliable en colonne d'icônes ; la barre d'application horizontale de Splunk est masquée dans les vues de l'app. Le même menu équipe le site GitLab Pages.

- **Documentation des TA** : choix de la technologie (et du sourcetype final), puis une page en onglets pour éviter un affichage trop long : *Schémas* (règles de précédence, « Où modifier ? », vue d'ensemble, chaînes d'indexation, ordre d'extraction), *TA et alertes* (le nombre d'alertes est affiché sur l'onglet ; TA d'autres technologies qui peuvent détourner des logs), *Collecte et index* (index déclarés / observés, inputs), *Sourcetypes et CIM* (sourcetypes, **couverture des champs CIM** : pour chaque dataset atteint par les tags, champs attendus présents / manquants, hors champs d'enrichissement ES ; borne basse si KV_MODE ou extraction dynamique), *Champs*, *Indexation* (directives d'indexation). L'en-tête (technologie, export Word/HTML/GitLab/Confluence) reste visible ; l'onglet ouvert est gardé dans l'adresse (ex. `#fields`). Commande : `| codex technology=<clé> mode=cim`.
- **Santé de l'ingestion** : sourcetypes documentés confrontés aux données indexées (`| tstats` sur la période : *silencieux*, *en retard* selon le seuil, *index inattendu*, *non documenté*), qualité des données vue par splunkd (LineBreakingProcessor, DateParserVerbose, AggregatorMiningProcessor de `splunkd.log`), latence d'indexation (échantillon de 15 min, moyenne / p95 / max / min), débit par sourcetype (`per_sourcetype_thruput`), hôtes silencieux, files d'attente bloquées et modifications de configuration des TA (`_configtracker`). Référence : `| codex mode=declared` (sourcetypes et index attendus de toutes les technologies). Accès à `_internal` requis pour la qualité, le débit et les files.
- **Gouvernance des objets** : knowledge objects des apps lues (props, transforms, eventtypes, tags, macros, recherches, vues…) : synthèse, constats d'hygiène filtrables et exportables en CSV (`LOCAL_DANS_TA_EDITEUR`, `TRANSFORM_INUTILISE`, `LOOKUP_FICHIER_ABSENT`, `LOOKUP_FICHIER_ORPHELIN`, `MACRO_INUTILISEE`, `EVENTTYPE_SANS_TAG`, `NOM_EN_DOUBLE`, `RECHERCHE_PLANIFIEE_TA`, `NOM_AVEC_ESPACE`, `PROPRIETAIRE_ORPHELIN`), inventaire, objets (partage, propriétaire, couches), propriétaires (comparés aux comptes Splunk si le rôle peut les lister) et lookups. Lecture seule ; aussi publié dans l'export GitLab (`_codex/governance.json`) et le site Pages.
- **Explorer un sourcetype** : filtres présentés comme ceux de la Documentation des TA, au-dessus du panneau : *Technologie* (« Toutes », chaque technologie avec son nombre de sourcetypes, « Sans technologie »), *Sourcetype* (ceux de la technologie choisie ; chaque source documentée à part suit son sourcetype, voir *Distinction par source*), *Champ* et « Inclure les sourcetypes natifs Splunk ». Un changement de sourcetype ou de champ affiche aussitôt le résultat.
  - Liste des sourcetypes : stanzas `[nom]` des `props.conf` des TA, sourcetypes de la lookup des relais, sourcetypes fixés par un input **actif** (`inputs.conf` des TA, export des inputs des HF) et cibles de redirection (`FORMAT = sourcetype::…`, valeurs renvoyées par `INGEST_EVAL` ; les valeurs calculées à l'exécution ne sont pas listées). Chaque proposition indique son origine (« Listé car : … »). Les sourcetypes natifs Splunk (stanza seulement dans `etc/system` ou dans une app exclue, ex. `learned`) qu'aucune entrée n'utilise sont masqués ; la case « Inclure les sourcetypes natifs Splunk » les fait apparaître.
  - Onglet *Champs — ordre d'exécution* : toutes les déclarations du champ dans l'ordre où Splunk les exécute (indexation, puis EXTRACT → REPORT → KV_MODE → FIELDALIAS → EVAL → LOOKUP, classes dans l'ordre ASCII), avec pour chacune le TA, le fichier, la ligne, la configuration, son effet et la **déclaration retenue** (✔). Les valeurs perdantes à la précédence (même clé dans un autre TA) sont indiquées sous la déclaration gagnante. Les transforms d'un même `REPORT-` sont listés dans l'ordre de la liste.
  - Onglet *Traitement du log* : comment les événements arrivent avec ce sourcetype (réception directe, réécriture depuis une autre entrée et sa condition, index), directives d'indexation de chaque entrée dans l'ordre, sourcetypes en sortie, stanzas appliquées à la recherche.
  - Onglet *Tester un log* : coller un événement brut et choisir le sourcetype d'entrée ; l'app rejoue l'indexation (SEDCMD, TRANSFORMS : sourcetype, index, nullQueue, réécriture de `_raw`, champs indexés, INGEST_EVAL) puis la recherche sur le sourcetype obtenu (EXTRACT, REPORT avec REGEX/FORMAT ou DELIMS/FIELDS et MV_ADD, KV_MODE auto/json, FIELDALIAS AS/ASNEW, EVAL calculés en parallèle, LOOKUP fichier CSV avec OUTPUT/OUTPUTNEW, WILDCARD, CIDR, casse). Chaque étape indique ce qu'elle a trouvé, ignoré ou écrasé ; chaque champ final indique la déclaration qui a produit sa valeur. `host` et `source` (facultatifs) activent les stanzas `[host::…]` / `[source::…]`.
  - **Quelle déclaration s'applique à ce log ?** Avec un champ renseigné (ex. `user`), le résultat du test commence par le verdict : toutes les déclarations qui peuvent créer ce champ (EXTRACT, chaque transform d'un REPORT, KV_MODE, FIELDALIAS, EVAL, LOOKUP), dans l'ordre d'exécution, avec ce que chacune a donné sur ce log (pas de correspondance, valeur créée, ignorée car le champ avait déjà une valeur, écrasée, non exécutée car la même clé est redéfinie par un TA prioritaire) et la déclaration gagnante (✔). Sans champ, le verdict est donné pour tous les champs déclarés plusieurs fois. Attention à l'ordre ASCII des classes : `EXTRACT-log10` s'exécute avant `EXTRACT-log2`.
  - **Champs issus de KV_MODE comme source** : Splunk documente KV_MODE après EXTRACT/REPORT, mais un `REPORT` (`SOURCE_KEY`) ou un `EXTRACT … in champ` peut en pratique lire un champ extrait par KV_MODE (les TA Splunk O365, AWS, Windows en dépendent). Le testeur rend donc ces champs lisibles comme source avant l'étape KV_MODE (« champ source … issu de KV_MODE »), sans qu'ils comptent comme déjà remplis. L'alerte d'information `KV_MODE_SOURCE` liste les extractions qui reposent sur ce comportement non documenté (alternative documentée : EVAL ; diagnostic : `| kv reload=t`).
  - Lien direct : `/app/codex/codex_sourcetype?st=<sourcetype>&field=<champ>` (`st` peut être `sourcetype [source::valeur]` ; `&tech=<clé>` facultatif, sinon la technologie du sourcetype) ; un clic sur un nom de champ dans la Documentation des TA ouvre cette vue.
  - Règles Splunk appliquées : deux extractions regex différentes du même champ → la première valeur trouvée est gardée (sauf `MV_ADD = true`) ; FIELDALIAS `AS`, EVAL et LOOKUP `OUTPUT` écrasent la valeur (la dernière de ces étapes l'emporte) ; même clé dans plusieurs TA → seule la valeur gagnante à la précédence s'applique ; même clé dans plusieurs stanzas → `source::` > `host::` > sourcetype.
  - Limites du testeur : regex PCRE converties pour Python (groupes atomiques et quantificateurs possessifs approchés) ; fonctions eval courantes (if, case, coalesce, match, replace, split, mvindex, cidrmatch…), les autres sont signalées « non évaluée » ; lookups KV store, scripts et temporelles, KV_MODE xml/multi et Ingest Actions non simulés ; la recherche à l'indexation tient compte de `LOOKAHEAD` (4096 caractères par défaut).
- **TA métriques** : TA de type métrique déclarés dans la page Configuration (colonne « TA métrique »), choisis dans le filtre *TA métrique* placé comme ceux de la Documentation des TA ; l'en-tête affiche le TA et les exports Word / HTML. Leurs sourcetypes de métriques sortent de la documentation des TA (les sourcetypes d'événements du même TA y restent) et sont documentés ici :
  - encadré *Fonctionnement des métriques dans Splunk* (point de mesure, index `datatype = metric`, format natif / log-to-metrics / champs `metric_name` et `_value` indexés, mesures et dimensions, champs indexés obligatoires, nom des métriques, tier d'indexation, mstats/mcatalog, licence 150 octets) ;
  - onglets *Collecte et index* (input, index et type d'index, intervalle), *Conversion en métriques* (où modifier ★, transforms d'indexation dans l'ordre, schémas `[metric-schema:…]`, préfixe `metric_name`, champs indexés), *Métriques et dimensions*, *Usage à la recherche* (recherches planifiées, macros et vues utilisant mstats / mcatalog), *Déclaré / observé* (`| mcatalog` sur 7 jours : métriques déclarées observées ou non, métriques observées non déclarées) et *Alertes* (`METRIC_INDEX_EVENEMENTS`, `METRIC_SCHEMA_INTROUVABLE`, `METRIC_CHAMPS_NON_INDEXES`, `METRIC_RECHERCHE_IGNOREE`) ;
  - export Word / HTML ; lien direct `/app/codex/codex_metrics?app=<TA>`.
  - Détection automatique : un TA avec `METRIC-SCHEMA-TRANSFORMS`, des champs `metric_name` / `_value` écrits à l'indexation, un input vers un index de type metric ou des sourcetypes `*metric*` est « suggéré » (badge et infobulle dans la Configuration) ; il n'est traité comme TA métrique qu'une fois coché.
- **Distinction par source** : certains TA distinguent leurs logs par le champ `source` et pas seulement par le sourcetype (ex. `Splunk_TA_windows` : sourcetype `WinEventLog`, sources `WinEventLog:Security`, `WinEventLog:System`…, avec une stanza `[source::…]` par source et des eventtypes qui ciblent la source). Cocher le TA dans la colonne *Par source* de la Configuration (proposée seulement pour un TA dont un sourcetype a au moins deux sources à valeur fixe ; sourcetypes concernés indiqués à côté) : chaque source est alors documentée à part sous le nom `sourcetype [source::valeur]` — champs propres, correspondance et couverture CIM (eventtypes communs et eventtypes de la source, tags `[source=…]`) — dans la liste *Sourcetype final*, les tableaux, l'explorateur, l'export Word/HTML (sous-section par source) et l'export GitLab. Le sourcetype garde les champs communs à toutes ses sources ; une stanza `[source::…]` à motif (ex. `(WMI:WinEventLog|WinEventLog)...`) reste commune et s'applique sans condition aux sources qu'elle couvre. Script : `--source-split <TA>` (répétable) ; `--list` affiche les TA candidats.
- **Contrôles de configuration** : toutes les alertes.
- **Bilan des surcouches** : pour un TA (surcouche maison, TA pivot comme zzz_ta_custom_cloud ou zzz_ta_custom_linux), chaque directive est-elle appliquée, écrasée par un autre TA, ou non appliquée sur les indexeurs ?
- **Configuration** : lookup des relais (avec vérification immédiate), TA exclus de l'analyse, TA HF seulement, TA métriques et TA distingués par source (cases à cocher sur la liste des TA installés), renommage de la technologie directement dans cette liste (colonne « Renommer la technologie » : vide = nom détecté ; même nom sur plusieurs TA = regroupement ; plusieurs noms séparés par des virgules, ex. « aws, gcp, azure » pour un TA cloud transverse = le TA participe à plusieurs technologies, chaque sourcetype allant dans celle de son préfixe, sinon dans celle dont le nom est un mot du sourcetype — `google:gcp:audit` → gcp —, sinon dans la première ; les technologies de même nom sont fusionnées. Sans déclaration : un TA dont tous les sourcetypes ont le même préfixe forme la technologie de ce préfixe (`isilon:*` → isilon, `scx:apache:*` → scx), sinon la technologie porte le nom court du TA (`Splunk_TA_aws` → aws) ; un sourcetype créé par redirection prend la technologie de son préfixe. Un TA qui configure les sourcetypes d'une autre technologie y est signalé, alerte `TA_AUTRE_TECHNOLOGIE`), libellé de la source. Enregistrement via l'API REST de Splunk dans `local/codex_settings.conf`, répliqué en SH cluster (`server.conf`, `conf_replication_include.codex_settings`). Droit d'écriture sur l'app requis.

### Export vers GitLab et site GitLab Pages

- **Cibles** (page Configuration, section « Export vers GitLab », capacité `codex_gitlab`) : une cible par projet GitLab (ex. prod / préprod) avec URL, projet, **dossier de l'export** (ex. `documentation` ; vide = racine du projet ; rien n'est lu, écrit ni supprimé hors de ce dossier), branche cible, modes autorisés (merge request et/ou commit direct), branche d'export, langue de la documentation, URL du site Pages, proxy HTTPS facultatif (utilisateur / mot de passe), certificat d'autorité (PEM), vérification TLS. Bouton **Tester** : accès au projet, rôle, branche (existe, protégée, push autorisé), scopes et expiration du jeton.
- **Jeton** : *Project Access Token*, rôle **Developer**, scope **api**, avec date d'expiration. Il est chiffré dans `storage/passwords` de l'app (realm `codex_gitlab`, nom = cible), répliqué en SHC, lu uniquement par le handler REST avec le jeton système (`passSystemAuth`) et jamais renvoyé au navigateur. Avec le rôle Developer, la branche par défaut protégée refuse le commit direct : utiliser la merge request.
- **Export manuel** : bouton **GitLab** du tableau de bord, à côté de Word et HTML. Il publie **toutes** les technologies : cible, mode, option « installer / mettre à jour le site GitLab Pages ». **Simuler** montre les fichiers qui seraient créés, modifiés ou supprimés sans rien écrire ; **Télécharger l'arborescence (zip)** produit la même arborescence pour un contrôle ou un dépôt manuel par `git`.
- **Organisation du dépôt** : un dossier par technologie, selon le regroupement de la page Configuration. Chaque dossier contient `README.md` (titre = nom de la technologie : TA, sourcetypes, index déclarés, alertes, champs, directives d'indexation) et `technology.json` (mêmes données que le tableau de bord, schémas SVG compris). `_codex/` contient les données transverses (contrôles, surcouches, TA métriques, explorateur de sourcetypes, gouvernance, manifeste) ; `README.md` à la racine sert d'index. **Taille** : JSON compact (une ligne par élément de liste, clés triées : diff Git lisible) ; le résultat de chaque export indique la taille totale et les parties les plus lourdes.
- **Ce qui est envoyé** : la sortie est identique d'un export à l'autre tant que la configuration ne change pas. L'export compare l'empreinte Git de chaque fichier à celle du dépôt et n'envoie que les différences, en **un seul commit** ; sans changement, aucun commit ni pipeline. Mode merge request : la branche d'export est reconstruite depuis la branche cible, puis la MR ouverte est mise à jour ou créée. **Suppressions** : seulement les fichiers listés dans le manifeste de l'export précédent (une technologie renommée ou fusionnée disparaît) ; un fichier ajouté à la main n'est jamais supprimé, ni `.codex-site/` ni `.gitlab-ci.yml`.
- **Export automatique (déclaré, à valider)** : par cible, case « Activer », planification cron, compte de service (`svc_codex` par défaut, rôle `codex_service`) et mode. La recherche planifiée `codex_gitlab_export_<cible>` (`| codex mode=gitlab_export target=<cible>`) est créée dans tous les cas et reste **désactivée** tant que la case n'est pas cochée ; en SHC, le captain la confie à un seul membre.
- **Historique** : chaque export (manuel, planifié, simulation) est écrit dans `$SPLUNK_HOME/var/log/splunk/codex_gitlab.log` (indexé dans `_internal`) et affiché dans la page Configuration (utilisateur, mode, fichiers, liens commit / MR, erreur).
- **Site GitLab Pages** : le kit `.codex-site/` + `.gitlab-ci.yml` est écrit par l'option du même nom. La CI découvre les technologies en parcourant les dossiers (aucune liste à maintenir) et publie un site identique aux tableaux de bord : mêmes scripts, textes et langue. Il reprend la documentation des TA (vue par défaut), l'explorateur de sourcetypes (sans testeur), les TA métriques, les contrôles et le bilan des surcouches. Ni données observées, ni exports serveur. Réglage GitLab : *Settings > General > Visibility > Pages : Only Project Members* (contrôle d'accès Pages activé par l'administrateur de l'instance). Export dans un dossier : le kit écrit `<dossier>/.codex-site/gitlab-ci.yml`, à inclure depuis le `.gitlab-ci.yml` racine du projet (`include: - local: "<dossier>/.codex-site/gitlab-ci.yml"`). Détails dans `.codex-site/README.md`.
- **Construction du site** (réglage de la cible) : **dans GitLab** (défaut, le job `pages` exécute Python : runner shell avec `python3` ou image `CODEX_CI_IMAGE`) ou **dans Splunk** : chaque export, planifié compris, écrit le site déjà construit dans `_site/` et le job `pages` le copie avec l'image par défaut du runner, sans Python ni image à télécharger (runner fourni, rien à installer). Après un changement de mode : export manuel avec l'option du site (le `.gitlab-ci.yml` change).

### Export planifié vers Confluence

- **Cibles** (page Configuration, section « Export vers Confluence », capacité `codex_confluence`) : une cible par espace, **Data Center / Server** (jeton d'accès personnel, en-tête Bearer) ou **Cloud** (e-mail + jeton API). Réglages : URL, clé d'espace, page parente (identifiant ; vide = racine de l'espace), titre de la page racine, préfixe des titres (« TA · » par défaut, évite les collisions de titres dans l'espace), langue, schémas (PNG si Pillow est disponible dans le Python de Splunk, sinon SVG ; ou aucun), corbeille des pages obsolètes, proxy HTTPS (utilisateur / mot de passe), certificat d'autorité, vérification TLS. Bouton **Tester** : compte, espace, page parente. Jeton chiffré dans `storage/passwords` (realm `codex_confluence`), jamais renvoyé au navigateur ; le compte doit pouvoir créer, modifier et supprimer des pages et des pièces jointes dans l'espace.
- **Pages publiées** : sous la page parente, une **page racine** (index des technologies), **une page par technologie** (même contenu que l'export Word : cartouche, synthèse, schémas en pièces jointes, TA, sourcetypes, index, champs, couverture CIM, alertes) et une page **Contrôles et gouvernance** (toutes les alertes, synthèse et constats de gouvernance).
- **Sûreté** : chaque page publiée porte l'étiquette `codex-managed` ; CODEX ne modifie ni ne supprime aucune autre page. Une page de même titre créée à la main est signalée en **conflit** et laissée intacte (page racine homonyme : l'export s'arrête sans rien modifier). Les pages gérées qui ne correspondent plus à une technologie vont à la corbeille de l'espace (option).
- **Ce qui est envoyé** : l'empreinte du contenu est inscrite dans le message de version de chaque page ; une page inchangée n'est pas réécrite (ni nouvelle version, ni notification aux observateurs) ; les pièces jointes ne sont renvoyées que si elles ont changé.
- **Manuel** : bouton **Confluence** du tableau de bord (simulation, publication, aperçu des pages au format de stockage en zip). **Planifié** : par cible, case « Activer » et planification cron ; recherche planifiée `codex_confluence_export_<cible>` (`| codex mode=confluence_export target=<cible>`), propriétaire = compte de service avec le rôle `codex_service`, désactivée tant que la case n'est pas cochée.
- **Historique** : `$SPLUNK_HOME/var/log/splunk/codex_confluence.log` (indexé dans `_internal`), affiché dans la page Configuration.

### Paramètres — `local/codex_settings.conf`

```
[settings]
exclude_apps = ^(search|launcher|...)$      # apps exclues du regroupement (restent dans la précédence)
hf_only_apps = ^(TA_a|TA_b)$                # TA déployés uniquement sur les HF (dossier HF_SH)
metric_list = Splunk_TA_nix, Splunk_TA_aws  # TA de type métrique (menu « TA métriques »)
source_split_list = Splunk_TA_windows      # TA dont chaque source [source::…] à valeur fixe est documentée à part
source_label = SH prod — configuration installée
default_lang = auto                          # auto | fr | en (choix de l'utilisateur prioritaire)
default_theme = auto                         # auto | light | dark
analyzed_files = inputs.conf, props.conf, transforms.conf   # fichiers analysés (vide = tous)
analyze_lookups = 1                          # lookups : en-tête (colonnes) seulement
log_max_size_mb = 10                         # rotation des journaux de l'app
log_backup_count = 5
snapshot_index = codex                    # index du TA-codex
api_exposure = 0                             # 1 = API ouverte aux autres clients authentifiés
menu_datamgmt = codex_dashboard,...,codex_config,search   # menu du profil Data management
menu_user = codex_dashboard,...,codex_governance          # menu du profil Utilisateur
menu_roles = soc_analyst=codex_health|search                 # rôles Splunk supplémentaires
tabs_datamgmt = doc,collect,exports,access,general               # onglets de la Configuration (Data management)
tabs_roles = soc_analyst=doc|exports                             # onglets des rôles supplémentaires

[mapping]
zzz_ta_custom_cloud = Cloud (surcharges)    # regroupement forcé app -> technologie
```

Nom et description d'une technologie : ajouter dans un TA `default/codex.conf` :

```
[codex]
technology = Fortinet FortiGate
description = Pare-feux FortiGate du périmètre IT, collectés par le relais syslog.
```

### Ce qu'il faut savoir

- **Précédence** : deux contextes, comme `btool`.
  - Indexation (contexte global) : `system/local` > `<app>/local` par ordre ASCII croissant > `<app>/default` > `system/default`. `000_` gagne, `zzz_` perd.
  - Recherche (contexte app/user) : pour chaque app par ordre ASCII décroissant, `local` puis `default`, objets exportés uniquement. `zzz_` gagne.
- **SH cluster** : par défaut, le deployer fusionne le `local/` des TA dans leur `default/` (`deployer_push_mode = merge_to_default`). Sur les membres, la distinction local/default est perdue et la précédence d'indexation affichée peut différer de celle des HF. Pour l'indexation, la référence est le script autonome lancé sur les dossiers GitLab ; l'app fait foi pour la recherche.
- **Champs dynamiques** (KV_MODE, DELIMS sans FIELDS, FORMAT `$1::$2`, INDEXED_EXTRACTIONS) : signalés comme tels. Les champs que la configuration référence sans les créer sont listés comme « attendus ».
- **Mode de collecte et tier de parsing** (tous les TA sont sur les HF et les indexeurs, sauf les TA « HF », présents uniquement sur les HF) :
  - sourcetype présent dans la lookup syslog → relais → HEC `/event` sur les **indexeurs** (sans les TA « HF ») ; les directives de découpage et de temps sont marquées « appliquées en import manuel uniquement » ;
  - sourcetype d'un TA déclaré « HF » → collecte sur les HF (tous les TA) ; index lu dans les inputs ;
  - sinon (lookup présente) → le sourcetype n'arrive **que par réécriture** d'un autre sourcetype : son index est celui du flux d'origine. Si aucune redirection vers lui n'est trouvée, l'alerte `REECRITURE_SANS_SOURCE` le signale (ligne manquante dans la lookup, TA à déclarer « HF », ou redirection portée par un TA non analysé) ;
  - sans lookup des relais : déduction de repli (inputs déclarés, inputs modulaires, technologies cloud), sinon syslog.
- **TA HF seulement** : avec le TA-codex sur les HF, les TA absents du search head sont reconnus automatiquement. Sans le TA, le SH ne sait pas quels TA sont absents des indexeurs : les déclarer dans `local/codex_settings.conf` (`hf_only_apps = ^(TA_a|TA_b)$`) pour que l'indexation des flux HEC soit calculée sans eux et que les directives ignorées soient signalées.
- **Index par défaut** :
  - syslog : lu dans la lookup des relais `syslog_relays.csv` (colonnes `index,host,sourcetype`), cherchée dans les `lookups/` de toutes les apps. Autre nom ou chemin : `relay_lookup` dans `local/codex_settings.conf` ;
  - API : l'index est lu dans les `inputs.conf` (default/ et local/) de tous les TA analysés, stanza par stanza (`type://nom`), avec la précédence globale de btool : index de la stanza, sinon de la stanza du type (`[type]`), sinon de `[default]`, sinon `main`. Le rattachement au sourcetype se fait par le `sourcetype` déclaré dans l'input ou, à défaut, par le TA ou le type d'input modulaire (`README/inputs.conf.spec`). Le document indique pour chaque input le fichier et la ligne de l'index retenu. Ordre de rapprochement input → sourcetype : 1) input qui déclare ce sourcetype ; 2) input sans sourcetype du TA ou d'un de ses types d'input modulaire ; 3) input du TA qui déclare un sourcetype sans stanza props.conf propre (sourcetype final fixé par le code ou une réécriture). Seuls les inputs actifs fixent un index (un input désactivé, souvent une stanza modèle de l'éditeur, ne collecte rien). Un index hérité du `[default]` de inputs.conf d'une autre app est affiché tel que Splunk l'applique, avec la mention « index hérité de [default] de <app> » et l'alerte `INDEX_HERITE_AUTRE_APP`. Un sourcetype collecté sur HF sans aucun input actif, et qu'aucun flux utilisé ne produit par réécriture, est listé comme « déclaré mais non utilisé » (section dédiée du document, boîte grise du schéma, rôle `non utilisé` dans `| codex mode=sourcetypes`). Un TA déclaré « HF seulement » est traité comme une collecte sur HF. Quand l'index reste inconnu, le schéma et le document indiquent ce qui a été cherché. Diagnostic : `| codex mode=inputs` liste tous les inputs lus (index, sourcetype, fichier et ligne) ;
  - sans le TA-codex sur les HF, si leurs inputs ne sont pas dans les TA déployés sur le SH (créés par l'interface du HF, par exemple), générer `codex_hf_inputs.csv` avec le script (`--hf-inputs` sur l'export `splunk btool inputs list --debug` de chaque HF), puis le charger comme fichier de lookup dans l'app CODEX (*Paramètres → Lookups → Fichiers de table de lookup*, app `codex`, partage au niveau de l'app). Ces inputs font foi sur ceux des TA pour une même stanza ;
  - le tableau de bord compare les index déclarés aux index observés sur 7 jours (`tstats`) : « conforme », « déclaré, jamais observé », « observé, non déclaré ».
- **CIM (schéma d'ensemble)** : trois colonnes, eventtypes déclarés → tags → data models. Un eventtype est rattaché à un sourcetype par `sourcetype=`, `sourcetype::`, `sourcetype IN (…)`, motifs `*`, macros développées (macros.conf) et eventtypes imbriqués (`eventtype=X`). Les champs attendus par le CIM sont comptés qu'ils viennent de props.conf (EXTRACT, FIELDALIAS, EVAL) ou de transforms.conf (REPORT, lookups).
- **CIM** : si `Splunk_SA_CIM` est installé, ses data models sont lus ; sinon une table intégrée est utilisée.

### Fichiers à la racine de l'app

- `app.manifest` : manifeste Splunk (schéma 2.0.0) : identifiant, version, déploiements pris en charge (standalone, distribué, SH cluster), Splunk Enterprise ≥ 9.4.
- `libraries.manifest` : inventaire exhaustif des bibliothèques utilisées, généré par analyse statique des imports Python et des `require()` JavaScript : bibliothèque standard Python, modules fournis par Splunk (`splunk.Intersplunk`, `splunk.persistconn.application`), modules JavaScript fournis par Splunk Web (`jquery`, `splunk.util`, `splunkjs/mvc`). Aucune bibliothèque tierce n'est embarquée ; Pillow est optionnel et ne sert qu'au script autonome.
- `appinspect_report.json` et `appinspect_report.txt` : résultat de Splunk AppInspect (mode `precert`) sur le paquet livré.

### Python

Les scripts sont compatibles Python 3.9 (Splunk 9.4) et 3.13 (Splunk 10.x). `commands.conf` et `restmap.conf` déclarent `python.version = python3` (lu par Splunk 9.4) et `python.required = 3.9,3.13` (lu à partir de Splunk 10.2, prioritaire). Sur 9.4, `splunk btool check` peut signaler `python.required` comme clé inconnue : c'est sans effet.

## English

Documents how the add-ons (TAs) across the whole Splunk architecture (HFs, indexers, search heads) process logs: technologies, input and final sourcetypes, index-time chain (line breaking, timestamp, SEDCMD, TRANSFORMS, RULESET), search-time fields in evaluation order, CIM mapping, precedence checks. Word export for the Confluence import macro, or HTML.

Compatible with Splunk Enterprise 9.4 (embedded Python 3.9), with no dependency and no Internet access.

### Components

| Package | Where to install it | Purpose |
|---|---|---|
| `codex-<version>.tgz` (app) | search heads (search head cluster through the deployer), all-in-one instance, Splunk Cloud search head | dashboards, analysis, Word / HTML / GitLab / Confluence exports, configuration |
| `TA-codex-<version>.tgz` (add-on) | heavy forwarders (both active / passive HFs) and indexers (through the cluster manager) | collector: sends a snapshot of the instance's analysed files to an index reserved to the app (secrets masked) |

**Index**: `codex` by default (any name: lowercase, digits, `_` and `-`, not starting with `-`, and not a Splunk internal index such as `_internal` or `_audit`). A name starting with `_` (e.g. `_codex`) is accepted: it is an "internal" index, left out of `index=*` and of default searched indexes. Splunk Web and the CLI refuse such a name: declare the index in the add-on's `local/indexes.conf` (cluster manager: `manager-apps/TA-codex/local/indexes.conf`). It is reserved to the app: only `codex_admin`, `codex_datamgmt`, `admin` and `sc_admin` can read it (`srchIndexesAllowed`), it is searched by default for no role, and the synchronisation reads it with the app's system account. The add-on creates it on the indexers (`default/indexes.conf`, `repFactor = auto`, 30-day retention). Another name: set the same name in the add-on screen, in the app's Configuration > Configuration source, and in the app's `local/authorize.conf` (`srchIndexesAllowed` of the `codex_admin` and `codex_datamgmt` roles).

**Analysed files**: list declared in the app (Configuration > Analysed files) and in the add-on (add-on screen), by default `inputs.conf`, `props.conf`, `transforms.conf` and lookups. `app.conf` and metadata are always read. For lookups, only the name, size and header line (columns) are read, never the content. CIM coverage uses `eventtypes.conf` and `tags.conf`, governance `macros.conf` and `savedsearches.conf`: add them to the list for these views.

**API exposure disabled by default** (Configuration > API exposure, `api_exposure`):
- the app declares a single REST endpoint in `restmap.conf` (`[script:codex_api]`, persistent handler). An authenticated session and the `codex_read` capability are always required; writes and exports also check `codex_admin`, `codex_curate`, `codex_export`, `codex_gitlab` or `codex_confluence`. **Exposure disabled (default)**: only the app screens (markers set by Splunk Web and the app) and the `| codex` command are served; any other client (script, curl, integration) gets a 403, logged in `codex_api.log` (`_internal` index: `index=_internal source=*codex_api.log*`). **Exposure enabled**: any authenticated client with the required capabilities can call the `/services/codex/*` routes. These markers are not a secret: an authenticated client can imitate them; the option separates intended use from calls by other tools, protection remaining authentication, capabilities and the network. No `acceptFrom` (splunkd applies it to calls relayed by Splunk Web, which blocks the screens): to close the management port to other machines, use `server.conf` (`[httpServer] acceptFrom`) or the firewall, keeping cluster traffic;
- the add-on declares no endpoint: its screen uses Splunk's native APIs (`configs/conf-codex_collector`, `data/inputs/codex_collector`);
- GitLab and Confluence exports are outbound calls from the search head.

**Administration restricted to the app administrators** (`codex_admin`, `admin`, `sc_admin`): the app's Configuration page, the add-on screen, the `codex_*.conf` files (write permissions in `metadata/default.meta`). The Data management profile (`codex_datamgmt`) sees the Configuration page and only changes the relay lookup, the grouping of TA and the name shown in exports there: the page saves through the handler's `/services/codex/settings_save` route, which checks the profile and the values before writing `local/codex_settings.conf` with the system token (change logged in `codex_api.log`).

**Administration settings**:
- *log rotation*: maximum size (MB) and number of files kept, for `codex_gitlab.log` and `codex_confluence.log` (app, Configuration > App logs) and for `codex_collector.log` (add-on screen). Logs in `var/log/splunk`, indexed in `_internal`;
- *frequency*: collection (add-on screen, input `interval`), full send (hours), synchronisation on the search head (Configuration > Synchronisation frequency).

### Roles

| Role | App profile | Rights |
|---|---|---|
| `codex_user` | **User**: analysts | dashboards read-only, except administration; no export (Word, HTML, GitLab, Confluence); `codex_read` capability; inherits `user`; no access to the app's index |
| `codex_datamgmt` | **Data management**: team maintaining the TA reference | sees everything, Configuration page included; changes the relay lookup, the grouping of TA by technology ("Rename technology" column) and the name shown in exports; manual exports (Word, HTML, GitLab and Confluence to an existing target, zip); no target configuration, no other settings, no dashboard editing; `codex_read`, `codex_curate`, `codex_export` capabilities; reads `_internal`, `_configtracker` and the app's index |
| `codex_admin` | **Administrator**: app owners | everything: full Configuration page (menu by role included), add-on screen, GitLab and Confluence targets and exports, dashboard editing; `codex_admin`, `codex_curate`, `codex_export`, `codex_gitlab`, `codex_confluence` capabilities; reads `_internal`, `_configtracker` and the app's index |
| `codex_service` | **operation**: non-interactive service account (`svc_codex`, to create) | owner of the scheduled export searches; `search`, `schedule_search`, `codex_read`, `codex_gitlab`, `codex_confluence` capabilities |

`admin` and `sc_admin` have the Administrator profile. An account's profile follows from its effective capabilities (inherited roles included): `codex_admin` → Administrator, otherwise `codex_curate` → Data management, otherwise User.

**Side menu by role** (Configuration > Side menu by role): matrix of the menu entries offered to each profile. The Administrator sees everything; by default, Data management sees everything and User everything except the Administration section (Configuration, Search). Configuration is never offered to User. Additional Splunk roles (e.g. `soc_analyst`) can be added as columns: their entries extend the profile menu of the accounts that hold that role directly. The menu controls display: a view removed from the menu shows a message when opened by its address; rights remain those of the capabilities, checked by the server on every call. The dashboards' "Edit" button only appears to administrators, and writing views is reserved to them by `metadata/default.meta`.

**Tabbed Configuration page**:

| Tab | Content | Editable by |
|---|---|---|
| Documentation | relay lookup, analysed add-ons and grouping by technology, name shown in exports | Administrator, Data management |
| Collection | configuration source (index, per-host status, drift), synchronisation frequency, analysed files, add-on configuration generation | Administrator |
| Exports | GitLab and Confluence targets, history | Administrator (Data management: read) |
| Access | side menu and tabs by role, rights by profile, API exposure | Administrator |
| General | default language and theme, app logs (rotation) | Administrator |

The open tab is kept in the address (`…/codex_config#exports`). A blue dot flags unsaved changes; an orange dot flags, on Collection, a snapshot older than the read window or a drift, and on Exports, a failed last export. The "Save" button stays visible at the bottom of the page on the tabs the role can edit.

**Tabs by role** (Configuration > Access, lower part of the grid): the Administrator has every tab; User does not open the Configuration page; for Data management (and the additional Splunk roles of its accounts), each tab is ticked or unticked (`tabs_datamgmt`, `tabs_roles`). A closed tab is not displayed, its data (export targets) is not loaded, and the server refuses Data management saves if the Documentation tab is not open to it. No open tab: the page shows a message.

The add-on also defines the `codex_admin` role (`codex_admin` capability) for its screen on the HFs.

### Chapter 1 — Distributed architecture: search head cluster (deployer), indexer cluster (cluster manager), two active / passive HFs

1. **Indexers (cluster manager)**:
   1. copy `TA-codex/` to `$SPLUNK_HOME/etc/manager-apps/` on the cluster manager;
   2. collector settings: in the app, Configuration > **Add-on configuration (generation)**, download `codex_collector.conf` and `inputs.conf` and put them in `etc/manager-apps/TA-codex/local/` (peers have no screen: `peer-apps` is read-only);
   3. `splunk validate cluster-bundle`, then `splunk apply cluster-bundle`: rolling restart of the peers. The `codex` index is created on each peer;
   4. each peer sends its configuration (`peer-apps` and `etc/apps` roots). To reduce volume, use `peer_content_hosts` (one or two peers send the content, the others only the fingerprints: drift between peers stays visible).
2. **Heavy forwarders (both, active and passive)**:
   1. install `TA-codex` on each HF (Manage apps > Install app from file, or a deployment server with `excludeFromUpdate = $app_root$/local` in the server class, to keep the settings);
   2. restart the HF;
   3. open the TA screen, which is hidden from the home page and the app menu: `https://<hf>:8000/app/TA-codex/codex_ta_config`, or Apps > Manage Apps > TA-codex > Launch app (`codex_admin` or `admin` account): check the index (`codex`), the frequency, the analysed files; set the same **group** on both HFs (e.g. `hf_pool`): the app's drift screen then compares the two HFs (add-ons or inputs missing on the passive one);
   4. the HF forwards the snapshots to the indexers through its usual `outputs.conf`. The passive HF must have Splunk running to send its own.
3. **Search heads (deployer)**:
   1. copy `codex/` to `$SPLUNK_HOME/etc/shcluster/apps/` on the deployer;
   2. `splunk apply shcluster-bundle -target https://<member>:8089`: rolling restart of the members;
   3. create the `svc_codex` account (`codex_service` role) and assign `codex_user` / `codex_datamgmt` / `codex_admin`;
   4. in the app, Configuration > Configuration source: **Automatic** source, `codex` index, then **Synchronise now**. The status table lists the HFs and indexers; the page settings are replicated between members.
4. **Check**: `| codex mode=technologies` in the app; collector log on a HF: `index=_internal source=*codex_collector.log*`.

### Chapter 2 — All-in-one instance

1. Install the `codex` app (Manage apps > Install app from file), restart Splunk.
2. The app documents the instance's add-ons directly (**Automatic** source → local apps). The add-on is not needed.
3. Optional, to test the add-on: install it too, restart. Its `indexes.conf` creates the `codex` index locally. The app ignores the snapshots the instance sends to itself and stays on the local source.
4. Set the analysed files, log rotation and synchronisation frequency in Configuration.

### Chapter 3 — Splunk Cloud Platform

1. **Index**: create `codex` (events type) through Settings > Indexes or the ACS API. The add-on's `indexes.conf` is not used on Splunk Cloud.
2. **App**: install `codex` on the search head as a private app (Manage apps > Install app from file, or ACS), after Splunk Cloud's automated vetting. Items checked by the vetting: persistent REST handler in `restmap.conf`, scheduled searches, KV store collection.
3. **Add-on**: install it only on the customer's heavy forwarders (Splunk Enterprise), which send the snapshots to Splunk Cloud through their `outputs.conf` (Splunk Cloud universal forwarder credentials app). Do not install it on the Splunk Cloud search head or indexers (managed by Splunk: their configuration is not read).
4. Roles and service account: as in chapter 1; `sc_admin` receives the app capabilities.
5. In the app: Automatic source, `codex` index, Synchronise now.

### Upgrade

Uninstall the previous version then install the new one (app and add-on of the same version), and restart. Working data outside the folders, recreated as needed: `$SPLUNK_HOME/var/lib/codex/` (collector state), `$SPLUNK_HOME/var/run/codex/` (analysis cache, rebuilt snapshots); indexed snapshots expire with the index retention.

**Secrets**: never sent (`passwords.conf`, `identities.conf`, keys, certificates, `bin/`); values of sensitive keys (`password`, `secret`, `token`, `api_key`, `credential`…) and encrypted `$7$…` values replaced by `********` before sending (`mask_keys`).

Restart Splunk after each installation or upgrade of the app: the REST handler is persistent and otherwise keeps the old code in memory.

### Troubleshooting

- **Red banner "App API not exposed" (HTTP 403) on the screens**: the screen markers did not reach the handler (an intermediate proxy stripping headers, for example). Enable exposure (Configuration > API exposure) or, if the Configuration page is unreachable, set `api_exposure = 1` in the app's `local/codex_settings.conf` (applied without restart).
- **Red banner "The app's internal service does not answer"**: the banner shows the HTTP code and splunkd's message. 403: the account lacks the `codex_read` capability (roles `codex_user`, `codex_datamgmt`, `codex_admin`, `admin`, `sc_admin`), or an `acceptFrom` was added to the app's `restmap.conf` (remove it from `local/restmap.conf`). Other code: check `index=_internal sourcetype=splunkd codex_rest`.
- **No Configuration entry or GitLab button with an administrator account**: check the rights Splunk sees with `| rest /services/authentication/current-context splunk_server=local | table username roles capabilities` (`codex_admin` and `codex_gitlab` must appear), then clear the browser cache (preferences kept in local storage) and reload.

### Usage

- **Dashboard**: choose a technology. It shows the diagrams (overview, index time per input, search time per sourcetype), the TAs, the alerts, the sourcetypes, the fields and the index-time directives.
- **"Where to change?" diagram** (at the top of the document and first tab of the dashboard): for each flow, an Index time row and a Search time row show the TAs involved from left to right, from lowest to highest priority (index time: global precedence, 000_ wins; search time: app/user precedence, zzz_ wins). The rightmost TA (★) holds the configuration that applies: that is where to create or override. For an override, only the names of the keys (index time) or fields (search time) involved are shown; a key overridden by a higher-priority TA is marked "ignored".
- **Overview diagram colours**: each path (input coming from a collection) has its own colour, from the collection to the final sourcetype (arrows and box borders). As soon as several paths merge (same final sourcetype, or group of sourcetypes processed in the same box), the rest is neutral grey.
- **Diagram readability**: each arrow has its own lane and its own start and end points (no overlapping links); each input box shows the TAs that carry its chain; default indexes show the host patterns of the relay lookup (or the inputs), not a number of hosts.
- **Export Word (Confluence)**: the browser converts the diagrams to PNG, the app builds the `.docx` and downloads it. It is then imported with the Confluence Word import macro.
- **Export HTML**: standalone document with SVG diagrams.
- **Command** `| codex`:
  - `| codex`: technologies
  - `| codex technology=fortinet mode=sourcetypes|fields|index|alerts|apps|diverters [sourcetype=<st>]`
  - `mode=diverters`: TA of other technologies that may divert the technology's logs (index-time sourcetype rewrite on one of its sourcetypes, e.g. the official Cisco TA on `[syslog]`). They are removed from the TA list and diagrams, shown in a dedicated panel and flagged by the `TA_AUTRE_TECHNOLOGIE` alert
  - `| codex mode=explain sourcetype=<st> [field=<field>]`: field declarations of a sourcetype in execution order, effect of each one and winning declaration (`retenue=1`)
  - `| codex mode=metric_tas`: declared and suggested metric TAs (reasons); `| codex mode=metric_names app=<TA>`: metrics (names or patterns) declared by the TA configuration
  - `| codex mode=alerts`: all checks
  - option `lang=fr|en` (default `fr`) on every form: `| codex mode=alerts lang=en`
- **Internal REST endpoint** (app screens and command only unless API exposure is enabled; session and `codex_read` capability required) `/services/codex/{technologies,technology,figures,export,settings,overlay,sourcetypes,explain,test,metrics,metrics_export,gitlab_*}`, parameter `lang=fr|en` on every route.

### Language (French / English)

Each user picks a language in the footer of the **side menu** (FR / EN / Auto). The choice is stored in their CODEX profile (the app's `codex_user_prefs` KV store collection, one entry per account, read and written by the REST handler for the session user only) and follows them across browsers. **Auto** = app default language (Configuration page, `default_lang`), otherwise the user's Splunk interface language (`$C.LOCALE`: `fr…` → French, otherwise English).

- **Dashboards**: the module `appserver/static/codex_i18n.js` holds the FR/EN dictionary of every UI text (same keys in both languages). When a view opens, it sets the `codex_lang` token (`fr`/`en`) and one token per label (`$t_...$`: panel titles, values computed in SPL, `rename` lists for column headers). Every `| codex ... lang=$codex_lang$` search waits for that token. Title, description, input labels and static dropdown choices are translated by JavaScript (Simple XML does not substitute tokens there). Views without their own JavaScript load `codex_i18n_view.js`.
- **App menu**: menu entries are the view labels, short and bilingual ("Contrôles · Checks"), because Splunk cannot translate them dynamically.
- **Command** `| codex`: option `lang` (default `fr`). Field **names** are identical in both languages (`severite`, `constat`, `role`...); field **values** (engine messages, roles, severities, states) are produced in the requested language. Dashboards rename the columns for display. In `overlay` mode, the `etat` field (applied / overridden / not applied / masked, translated) drives filters and colours.
- **REST endpoint**: parameter `lang` (query string or JSON body); Word/HTML documents, diagrams and error messages in that language; each response states the language used (`lang`).
- **Engine**: `bin/codex/i18n.py` (`set_lang`, `_`) and the catalogues `bin/codex/locales/en_*.json` (French text → English text; `en_app.json` for the app scripts' own texts). A text missing from the catalogue stays in French.
- **Cache**: the analysis is cached **per language** in the persistent REST process; a configuration change invalidates all languages. The full analysis is also **saved to disk** (`$SPLUNK_HOME/var/run/codex/cache/`, key = configuration fingerprint + app version + Python version): a splunkd restart and the `| codex` command (a new process for every search) start in ~0.1 s instead of several seconds.

### Theme (light / dark)

The app follows the Splunk account theme (user preferences, `default_system_theme` = system theme); each user can force it in the side menu footer (Light / Dark / Auto), stored in their CODEX profile. Auto = app default theme (Configuration, `default_theme`), otherwise the Splunk account theme, otherwise the system theme. Simple XML views are rendered in that theme through the `theme` URL parameter (one reload if needed; menu links carry it). The GitLab Pages site offers the same choice, remembered in the browser.

### Real time

The app reads `etc/apps/*/{default,local,metadata}` and `etc/system` when called. A cache is invalidated as soon as a `.conf` or `.meta` file changes (mtime + size fingerprint).

### Dashboards

Navigation through the **left sidebar with icons** (Documentation, Checks, Administration sections), collapsible to an icon column; Splunk's horizontal app bar is hidden in the app's views. The GitLab Pages site uses the same menu.

- **TA documentation**: pick the technology (and the final sourcetype), then a tabbed page to avoid an overly long display: *Diagrams* (precedence rules, "Where to change?", overview, index-time chains, extraction order), *TAs and alerts* (the number of alerts is shown on the tab; TAs of other technologies that can divert logs), *Collection and indexes* (declared / observed indexes, inputs), *Sourcetypes and CIM* (sourcetypes, **CIM field coverage**: for each dataset reached through tags, expected fields present / missing, ES enrichment fields excluded; lower bound with KV_MODE or dynamic extraction), *Fields*, *Index time* (index-time directives). The header (technology, Word/HTML/GitLab/Confluence export) stays visible; the open tab is kept in the address (e.g. `#fields`). Command: `| codex technology=<key> mode=cim`.
- **Ingestion health**: documented sourcetypes compared with indexed data (`| tstats` over the period: *silent*, *late* per threshold, *unexpected index*, *undocumented*), data quality seen by splunkd (LineBreakingProcessor, DateParserVerbose, AggregatorMiningProcessor in `splunkd.log`), indexing latency (15-min sample, average / p95 / max / min), throughput per sourcetype (`per_sourcetype_thruput`), silent hosts, blocked queues and add-on configuration changes (`_configtracker`). Reference: `| codex mode=declared` (expected sourcetypes and indexes of all technologies). Access to `_internal` is required for quality, throughput and queues.
- **Object governance**: knowledge objects of the apps read (props, transforms, eventtypes, tags, macros, searches, views…): summary, hygiene findings that can be filtered and exported as CSV (`LOCAL_DANS_TA_EDITEUR`, `TRANSFORM_INUTILISE`, `LOOKUP_FICHIER_ABSENT`, `LOOKUP_FICHIER_ORPHELIN`, `MACRO_INUTILISEE`, `EVENTTYPE_SANS_TAG`, `NOM_EN_DOUBLE`, `RECHERCHE_PLANIFIEE_TA`, `NOM_AVEC_ESPACE`, `PROPRIETAIRE_ORPHELIN`), inventory, objects (sharing, owner, layers), owners (checked against Splunk accounts when the role can list them) and lookups. Read only; also published in the GitLab export (`_codex/governance.json`) and the Pages site.
- **Sourcetype explorer**: filters laid out like the TA documentation ones, above the panel: *Technology* ("All", each technology with its number of sourcetypes, "No technology"), *Sourcetype* (those of the chosen technology; each separately documented source follows its sourcetype, see *Split by source*), *Field* and "Include native Splunk sourcetypes". Changing the sourcetype or the field shows the result straight away.
  - Sourcetype list: `[name]` stanzas of the TA `props.conf` files, sourcetypes of the relay lookup, sourcetypes set by an **active** input (TA `inputs.conf`, HF inputs export) and rewrite targets (`FORMAT = sourcetype::…`, values returned by `INGEST_EVAL`; values computed at run time are not listed). Each entry shows its origin ("Listed because: …"). Native Splunk sourcetypes (stanza only in `etc/system` or in an excluded app, e.g. `learned`) that no input uses are hidden; the "Include native Splunk sourcetypes" checkbox shows them.
  - *Fields — execution order* tab: every declaration of the field in the order Splunk runs them (index time, then EXTRACT → REPORT → KV_MODE → FIELDALIAS → EVAL → LOOKUP, classes in ASCII order), each with its TA, file, line, configuration, effect and the **winning declaration** (✔). Values that lose precedence (same key in another TA) are listed under the winning declaration. Transforms of one `REPORT-` are listed in list order.
  - *Log processing* tab: how events arrive with this sourcetype (direct reception, rewrite from another input and its condition, index), index-time directives of each input in order, output sourcetypes, stanzas applied at search time.
  - *Test a log* tab: paste a raw event and pick the entry sourcetype; the app replays index time (SEDCMD, TRANSFORMS: sourcetype, index, nullQueue, `_raw` rewrite, indexed fields, INGEST_EVAL) then search time on the resulting sourcetype (EXTRACT, REPORT with REGEX/FORMAT or DELIMS/FIELDS and MV_ADD, KV_MODE auto/json, FIELDALIAS AS/ASNEW, EVAL computed in parallel, CSV file LOOKUP with OUTPUT/OUTPUTNEW, WILDCARD, CIDR, case). Each step shows what it found, ignored or overwrote; each final field shows the declaration that produced its value. `host` and `source` (optional) enable `[host::…]` / `[source::…]` stanzas.
  - **Which declaration applies to this log?** With a field filled in (e.g. `user`), the test result starts with the verdict: every declaration that can create this field (EXTRACT, each transform of a REPORT, KV_MODE, FIELDALIAS, EVAL, LOOKUP), in execution order, with what each one gave on this log (no match, value created, ignored because the field already had a value, overwritten, not run because the same key is redefined by a higher-precedence TA) and the winning declaration (✔). Without a field, the verdict is given for every field declared several times. Mind the ASCII order of classes: `EXTRACT-log10` runs before `EXTRACT-log2`.
  - **KV_MODE fields as a source**: Splunk documents KV_MODE after EXTRACT/REPORT, but a `REPORT` (`SOURCE_KEY`) or an `EXTRACT … in field` can in practice read a field extracted by KV_MODE (Splunk's O365, AWS and Windows TA rely on it). The tester therefore makes these fields readable as a source before the KV_MODE step ("source field … from KV_MODE"), without counting them as already filled. The `KV_MODE_SOURCE` info alert lists the extractions that rely on this undocumented behaviour (documented alternative: EVAL; diagnosis: `| kv reload=t`).
  - Direct link: `/app/codex/codex_sourcetype?st=<sourcetype>&field=<field>` (`st` may be `sourcetype [source::value]`; `&tech=<key>` is optional, otherwise the sourcetype's technology); clicking a field name in the TA documentation opens this view.
  - Splunk rules applied: two different regex extractions of the same field → the first value found is kept (unless `MV_ADD = true`); FIELDALIAS `AS`, EVAL and LOOKUP `OUTPUT` overwrite the value (the last of these steps wins); same key in several TA → only the value that wins precedence applies; same key in several stanzas → `source::` > `host::` > sourcetype.
  - Tester limits: PCRE regexes converted for Python (atomic groups and possessive quantifiers approximated); common eval functions (if, case, coalesce, match, replace, split, mvindex, cidrmatch…), others are reported "not evaluated"; KV store, scripted and time-based lookups, KV_MODE xml/multi and Ingest Actions are not simulated; index-time matching honours `LOOKAHEAD` (4096 characters by default).
- **Metric TAs**: metric-type TAs declared in the Configuration page ("Metric TA" column), picked in the *Metric TA* filter laid out like the TA documentation ones; the header shows the TA and the Word / HTML exports. Their metric sourcetypes leave the TA documentation (event sourcetypes of the same TA stay there) and are documented here:
  - *How metrics work in Splunk* box (data point, `datatype = metric` index, native format / log-to-metrics / indexed `metric_name` and `_value` fields, measures and dimensions, mandatory indexed fields, metric names, indexing tier, mstats/mcatalog, 150-byte licence);
  - tabs *Collection and indexes* (input, index and index type, interval), *Conversion to metrics* (where to change ★, index-time transforms in order, `[metric-schema:…]` schemas, `metric_name` prefix, indexed fields), *Metrics and dimensions*, *Search-time usage* (scheduled searches, macros and views using mstats / mcatalog), *Declared / observed* (`| mcatalog` over 7 days: declared metrics observed or not, observed metrics not declared) and *Alerts* (`METRIC_INDEX_EVENEMENTS`, `METRIC_SCHEMA_INTROUVABLE`, `METRIC_CHAMPS_NON_INDEXES`, `METRIC_RECHERCHE_IGNOREE`);
  - Word / HTML export; direct link `/app/codex/codex_metrics?app=<TA>`.
  - Automatic detection: a TA with `METRIC-SCHEMA-TRANSFORMS`, `metric_name` / `_value` fields written at index time, an input to a metric-type index or `*metric*` sourcetypes is "suggested" (badge and tooltip in Configuration); it is handled as a metric TA only once ticked.
- **Split by source**: some TAs tell their logs apart by the `source` field and not only by sourcetype (e.g. `Splunk_TA_windows`: sourcetype `WinEventLog`, sources `WinEventLog:Security`, `WinEventLog:System`…, with one `[source::…]` stanza per source and eventtypes that target the source). Tick the TA in the *By source* column of the Configuration (offered only for a TA where a sourcetype has at least two fixed-value sources; the sourcetypes concerned are shown next to it): each source is then documented separately as `sourcetype [source::value]` — its own fields, CIM mapping and coverage (shared eventtypes and the source's eventtypes, `[source=…]` tags) — in the *Final sourcetype* list, the tables, the explorer, the Word/HTML export (one subsection per source) and the GitLab export. The sourcetype keeps the fields shared by all its sources; a wildcard `[source::…]` stanza (e.g. `(WMI:WinEventLog|WinEventLog)...`) stays shared and applies unconditionally to the sources it covers. Script: `--source-split <TA>` (repeatable); `--list` shows candidate TAs.
- **Configuration checks**: all alerts.
- **Overlay review**: for one TA (in-house overlay, pivot TA such as zzz_ta_custom_cloud or zzz_ta_custom_linux), is each directive applied, overridden by another TA, or not applied on the indexers?
- **Configuration**: relay lookup (checked immediately), TAs excluded from the analysis, HF-only TAs, metric TAs and TAs split by source (checkboxes on the list of installed TAs), technology renaming directly in that list ("Rename technology" column: empty = detected name; same name on several TAs = grouping; several comma-separated names, e.g. "aws, gcp, azure" for a cross-cutting cloud TA = the TA belongs to several technologies, each sourcetype going to its prefix's technology, otherwise to the one whose name is a word of the sourcetype — `google:gcp:audit` → gcp —, otherwise to the first one; technologies with the same name are merged. Without a declaration: a TA whose sourcetypes all share the same prefix forms that prefix's technology (`isilon:*` → isilon, `scx:apache:*` → scx), otherwise the technology takes the TA's short name (`Splunk_TA_aws` → aws); a sourcetype created by a redirect takes its prefix's technology. A TA that configures another technology's sourcetypes is flagged there, `TA_AUTRE_TECHNOLOGIE` alert), source label. Saved through the Splunk REST API into `local/codex_settings.conf`, replicated across the SH cluster (`server.conf`, `conf_replication_include.codex_settings`). Write permission on the app required.

### Export to GitLab and GitLab Pages site

- **Targets** (Configuration page, "Export to GitLab" section, `codex_gitlab` capability): one target per GitLab project (e.g. prod / preprod) with URL, project, **export folder** (e.g. `documentation`; empty = project root; nothing is read, written or deleted outside it), target branch, allowed modes (merge request and/or direct commit), export branch, documentation language, Pages site URL, optional HTTPS proxy (user / password), CA certificate (PEM), TLS verification. **Test** button: project access, role, branch (exists, protected, push allowed), token scopes and expiry.
- **Token**: *Project Access Token*, **Developer** role, **api** scope, with an expiry date. It is encrypted in the app's `storage/passwords` (realm `codex_gitlab`, name = target), replicated across the SHC, read only by the REST handler with the system token (`passSystemAuth`) and never sent to the browser. With the Developer role, the protected default branch rejects direct commits: use merge request.
- **Manual export**: **GitLab** button on the dashboard, next to Word and HTML. It publishes **all** technologies: target, mode, "install / update the GitLab Pages site" option. **Dry run** lists the files that would be created, updated or deleted without writing anything; **Download the tree (zip)** produces the same tree for review or a manual `git` push.
- **Repository layout**: one folder per technology, following the grouping of the Configuration page. Each folder holds `README.md` (title = technology name: TAs, sourcetypes, declared indexes, alerts, fields, index-time directives) and `technology.json` (same data as the dashboard, SVG diagrams included). `_codex/` holds cross-cutting data (checks, overlays, metric TAs, sourcetype explorer, governance, manifest); the root `README.md` is the index. **Size**: compact JSON (one line per list item, sorted keys: readable Git diff); each export result shows the total size and the heaviest parts.
- **What is sent**: the output is identical from one export to the next as long as the configuration does not change. The export compares each file's Git hash with the repository and sends only the differences, in **a single commit**; with no change, no commit and no pipeline. Merge request mode: the export branch is rebuilt from the target branch, then the open MR is updated or created. **Deletions**: only files listed in the previous export's manifest (a renamed or merged technology disappears); a file added by hand is never deleted, nor are `.codex-site/` and `.gitlab-ci.yml`.
- **Automatic export (declared, to be validated)**: per target, "Enable" checkbox, cron schedule, service account (`svc_codex` by default, `codex_service` role) and mode. The scheduled search `codex_gitlab_export_<target>` (`| codex mode=gitlab_export target=<target>`) is always created and stays **disabled** until the box is ticked; in an SHC, the captain assigns it to a single member.
- **History**: each export (manual, scheduled, dry run) is written to `$SPLUNK_HOME/var/log/splunk/codex_gitlab.log` (indexed in `_internal`) and shown in the Configuration page (user, mode, files, commit / MR links, error).
- **GitLab Pages site**: the `.codex-site/` kit + `.gitlab-ci.yml` is written by the option of the same name. The CI discovers technologies by walking the folders (no list to maintain) and publishes a site identical to the dashboards: same scripts, texts and language. It covers the TA documentation (default view), the sourcetype explorer (without the tester), metric TAs, checks and overlay review. No observed data and no server-side exports. GitLab setting: *Settings > General > Visibility > Pages: Only Project Members* (Pages access control enabled by the instance administrator). Export into a folder: the kit writes `<folder>/.codex-site/gitlab-ci.yml`, to be included from the project's root `.gitlab-ci.yml` (`include: - local: "<folder>/.codex-site/gitlab-ci.yml"`). Details in `.codex-site/README.md`.
- **Site build** (target setting): **in GitLab** (default, the `pages` job runs Python: shell runner with `python3` or `CODEX_CI_IMAGE` image) or **in Splunk**: every export, scheduled ones included, writes the already-built site to `_site/` and the `pages` job copies it with the runner's default image, without Python or any image to pull (provided runner, nothing to install). After changing the mode: manual export with the site option (the `.gitlab-ci.yml` changes).

### Scheduled export to Confluence

- **Targets** (Configuration page, "Export to Confluence" section, `codex_confluence` capability): one target per space, **Data Center / Server** (personal access token, Bearer header) or **Cloud** (e-mail + API token). Settings: URL, space key, parent page (ID; empty = space root), root page title, title prefix ("TA · " by default, avoids title collisions in the space), language, diagrams (PNG if Pillow is available in Splunk's Python, otherwise SVG; or none), trashing of obsolete pages, HTTPS proxy (user / password), certificate authority, TLS verification. **Test** button: account, space, parent page. Token encrypted in `storage/passwords` (realm `codex_confluence`), never sent back to the browser; the account must be able to create, edit and delete pages and attachments in the space.
- **Published pages**: under the parent page, a **root page** (technology index), **one page per technology** (same content as the Word export: header, summary, diagrams as attachments, add-ons, sourcetypes, indexes, fields, CIM coverage, alerts) and a **Checks and governance** page (every alert, governance summary and findings).
- **Safety**: every published page carries the `codex-managed` label; codex never changes or deletes any other page. A page with the same title created by hand is reported as a **conflict** and left untouched (same-title root page: the export stops without changing anything). Managed pages that no longer match a technology go to the space trash (option).
- **What is sent**: the content fingerprint is written in each page's version message; an unchanged page is not rewritten (no new version, no watcher notification); attachments are only re-sent when they change.
- **Manual**: **Confluence** button on the dashboard (dry run, publish, storage-format page preview as a zip). **Scheduled**: per target, "Enable" checkbox and cron schedule; scheduled search `codex_confluence_export_<target>` (`| codex mode=confluence_export target=<target>`), owned by a service account with the `codex_service` role, disabled until the checkbox is ticked.
- **History**: `$SPLUNK_HOME/var/log/splunk/codex_confluence.log` (indexed in `_internal`), shown in the Configuration page.

### Settings — `local/codex_settings.conf`

```
[settings]
exclude_apps = ^(search|launcher|...)$      # apps excluded from grouping (still part of precedence)
hf_only_apps = ^(TA_a|TA_b)$                # TAs deployed only on HFs (HF_SH folder)
metric_list = Splunk_TA_nix, Splunk_TA_aws  # metric-type TAs ("Metric TA" menu)
source_split_list = Splunk_TA_windows      # TAs whose fixed-value [source::…] stanzas are each documented separately
source_label = SH prod — installed configuration
default_lang = auto                          # auto | fr | en (user choice wins)
default_theme = auto                         # auto | light | dark
analyzed_files = inputs.conf, props.conf, transforms.conf   # analysed files (empty = all)
analyze_lookups = 1                          # lookups: header (columns) only
log_max_size_mb = 10                         # app log rotation
log_backup_count = 5
snapshot_index = codex                    # TA-codex index
api_exposure = 0                             # 1 = API open to other authenticated clients
menu_datamgmt = codex_dashboard,...,codex_config,search   # Data management profile menu
menu_user = codex_dashboard,...,codex_governance          # User profile menu
menu_roles = soc_analyst=codex_health|search                 # additional Splunk roles
tabs_datamgmt = doc,collect,exports,access,general               # Configuration tabs (Data management)
tabs_roles = soc_analyst=doc|exports                             # tabs of additional roles

[mapping]
zzz_ta_custom_cloud = Cloud (overrides)    # forced grouping app -> technology
```

Name and description of a technology: add `default/codex.conf` to a TA:

```
[codex]
technology = Fortinet FortiGate
description = FortiGate firewalls of the IT perimeter, collected by the syslog relay.
```

### Things to know

- **Precedence**: two contexts, like `btool`.
  - Index time (global context): `system/local` > `<app>/local` in ascending ASCII order > `<app>/default` > `system/default`. `000_` wins, `zzz_` loses.
  - Search time (app/user context): for each app in descending ASCII order, `local` then `default`, exported objects only. `zzz_` wins.
- **SH cluster**: by default, the deployer merges the TAs' `local/` into their `default/` (`deployer_push_mode = merge_to_default`). On members, the local/default distinction is lost and the index-time precedence shown may differ from the HFs'. For index time, the reference is the standalone script run on the GitLab folders; the app is authoritative for search time.
- **Dynamic fields** (KV_MODE, DELIMS without FIELDS, FORMAT `$1::$2`, INDEXED_EXTRACTIONS): flagged as such. Fields referenced by the configuration without being created are listed as "expected".
- **Collection mode and parsing tier** (all TAs are on HFs and indexers, except "HF" TAs, present only on HFs):
  - sourcetype present in the syslog lookup → relay → HEC `/event` on the **indexers** (without "HF" TAs); line-breaking and timestamp directives are marked "applied on manual import only";
  - sourcetype of a TA declared "HF" → collection on the HFs (all TAs); index read from the inputs;
  - otherwise (lookup present) → the sourcetype **only arrives through rewriting** of another sourcetype: its index is the one of the original flow. If no redirection to it is found, the `REECRITURE_SANS_SOURCE` alert reports it (missing lookup row, TA to declare "HF", or redirection held by a TA that is not analysed);
  - without a relay lookup: fallback deduction (declared inputs, modular inputs, cloud technologies), otherwise syslog.
- **HF-only TAs**: with TA-codex on the HFs, add-ons missing from the search head are recognised automatically. Without the add-on, the SH cannot know which TAs are missing from the indexers: declare them in `local/codex_settings.conf` (`hf_only_apps = ^(TA_a|TA_b)$`) so that index-time processing of HEC flows is computed without them and ignored directives are reported.
- **Default indexes**:
  - syslog: read from the relay lookup `syslog_relays.csv` (columns `index,host,sourcetype`), searched in the `lookups/` folders of all apps. Other name or path: `relay_lookup` in `local/codex_settings.conf`;
  - API: the index is read from the `inputs.conf` files (default/ and local/) of all analysed TAs, stanza by stanza (`type://name`), with btool's global precedence: index of the stanza, otherwise of the type stanza (`[type]`), otherwise of `[default]`, otherwise `main`. The link to the sourcetype is made through the `sourcetype` declared in the input or, failing that, through the TA or the modular input type (`README/inputs.conf.spec`). For each input, the document gives the file and line of the index used. Input → sourcetype matching order: 1) input that declares this sourcetype; 2) input without sourcetype of the TA or of one of its modular input types; 3) input of the TA that declares a sourcetype without its own props.conf stanza (final sourcetype set by code or a rewrite). Only active inputs set an index (a disabled input, often a vendor template stanza, collects nothing). An index inherited from another app's `[default]` in inputs.conf is shown as Splunk applies it, with the note "index inherited from [default] of <app>" and the `INDEX_HERITE_AUTRE_APP` alert. A sourcetype collected on an HF without any active input, and produced by no used flow through rewriting, is listed as "declared but unused" (dedicated section of the document, grey box in the diagram, role `unused` in `| codex mode=sourcetypes lang=en`). A TA declared "HF only" is treated as an HF collection. When the index remains unknown, the diagram and the document state what was searched. Diagnosis: `| codex mode=inputs` lists every input read (index, sourcetype, file and line);
  - without TA-codex on the HFs, if their inputs are not in the TAs deployed on the SH (created through the HF's UI, for example), generate `codex_hf_inputs.csv` with the script (`--hf-inputs` on the `splunk btool inputs list --debug` export of each HF), then upload it as a lookup file in the CODEX app (*Settings → Lookups → Lookup table files*, app `codex`, shared at app level). These inputs take precedence over the TAs' inputs for the same stanza;
  - the dashboard compares declared indexes with indexes observed over 7 days (`tstats`): "compliant", "declared, never observed", "observed, not declared".
- **CIM**: if `Splunk_SA_CIM` is installed, its data models are read; otherwise a built-in table is used.

### Files at the root of the app

- `app.manifest`: Splunk manifest (schema 2.0.0): identifier, version, supported deployments (standalone, distributed, SH cluster), Splunk Enterprise ≥ 9.4.
- `libraries.manifest`: exhaustive inventory of the libraries used, generated by static analysis of Python imports and JavaScript `require()` calls: Python standard library, modules provided by Splunk (`splunk.Intersplunk`, `splunk.persistconn.application`), JavaScript modules provided by Splunk Web (`jquery`, `splunk.util`, `splunkjs/mvc`). No third-party library is bundled; Pillow is optional and only used by the standalone script.
- `appinspect_report.json` and `appinspect_report.txt`: Splunk AppInspect result (`precert` mode) on the delivered package.

### Python

The scripts are compatible with Python 3.9 (Splunk 9.4) and 3.13 (Splunk 10.x). `commands.conf` and `restmap.conf` declare `python.version = python3` (read by Splunk 9.4) and `python.required = 3.9,3.13` (read from Splunk 10.2 onwards, takes precedence). On 9.4, `splunk btool check` may report `python.required` as an unknown key: this has no effect.

## Icône

`static/appIcon.png` (36×36), `appIcon_2x.png` (72×72) et leurs variantes `appIconAlt*` : tirées de l'image Designer.jpg (hexagone, fond extérieur transparent), affichées dans le lanceur et la barre d'application de Splunk.

## Icon

`static/appIcon.png` (36×36), `appIcon_2x.png` (72×72) and their `appIconAlt*` variants: made from the Designer.jpg image (hexagon, transparent outer background), shown in the Splunk launcher and app bar.
