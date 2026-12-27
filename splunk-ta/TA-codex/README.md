# TA-codex — collecteur de configuration / configuration collector

*[Français](#français) · [English](#english)*

## Français

Collecteur de l'app `codex`. Installé sur les heavy forwarders et les indexeurs, il envoie dans l'index de l'app (`codex` par défaut) un instantané des fichiers de configuration analysés de l'instance, pour que l'app documente la collecte et l'indexation telles qu'elles sont réellement déployées.

- **Entrée modulaire** `codex_collector://main` (Python 3, aucune dépendance) : à chaque intervalle, envoi des fichiers modifiés ; envoi complet toutes les `full_every_hours` heures.
- **Fichiers analysés** (`analyzed_files`) : par défaut `inputs.conf`, `props.conf`, `transforms.conf` ; `app.conf` et les métadonnées sont toujours envoyés. **Lookups** (`lookups = 1`) : nom, taille et ligne d'en-tête seulement.
- **Secrets** : jamais envoyés (`passwords.conf`, `identities.conf`, clés, certificats, `bin/`) ; valeurs des clés sensibles et valeurs chiffrées `$7$…` masquées (`mask_keys`).
- **Index** : `default/indexes.conf` crée `codex` (rétention 30 jours, `repFactor = auto`). Taille maximale ou volumes : `local/indexes.conf` (ex. `maxTotalDataSizeMB = 2048`). Autre nom possible, y compris commençant par `_` (ex. `_codex`, index « interne », absent de `index=*`) : Splunk Web et la CLI refusent ce nom, il se déclare donc dans `local/indexes.conf`, par exemple :
  ```
  [_codex]
  homePath   = $SPLUNK_DB/_codex/db
  coldPath   = $SPLUNK_DB/_codex/colddb
  thawedPath = $SPLUNK_DB/_codex/thaweddb
  frozenTimePeriodInSecs = 2592000
  repFactor = auto
  ```
  Régler ensuite le même nom dans l'écran du TA (`index` de l'entrée), dans Configuration > Source de la configuration de l'app et dans `srchIndexesAllowed` des rôles `codex_admin` et `codex_datamgmt` (`local/authorize.conf` de l'app). Les index internes de Splunk (`_internal`, `_audit`…) sont refusés. L'accès est restreint par les rôles de l'app.
- **Journal** : `var/log/splunk/codex_collector.log` (indexé dans `_internal`), rotation réglable (taille en Mo, nombre de fichiers).
- **Aucun point d'accès REST** : l'écran utilise les API natives de Splunk (`configs/conf-codex_collector`, `data/inputs/codex_collector`).
- **Administration** : écran « Configuration du collecteur », réservé à `codex_admin`, `admin`, `sc_admin` (`metadata/default.meta`).
- **TA masqué** : absent de l'accueil et du menu des applications (`show_in_nav = false`). L'écran s'ouvre par `https://<hf>:8000/app/TA-codex/codex_ta_config` ou Applications > Gérer les applications > TA-codex > Lancer l'application.

### Chapitre 1 — Architecture distribuée

**Heavy forwarders (actif et passif)** : installer le TA sur les deux HF (Gérer les apps > Installer depuis un fichier, ou deployment server avec `excludeFromUpdate = $app_root$/local`), redémarrer, puis régler dans l'écran : index, fréquence de collecte, fichiers analysés, lookups, rotation des journaux, **groupe** identique sur les deux HF (ex. `hf_pool`). Les deux HF envoient ; Splunk doit être démarré sur le passif.

**Indexeurs (cluster manager)** : copier le TA dans `etc/manager-apps/` ; générer `local/codex_collector.conf` et `local/inputs.conf` depuis l'app (Configuration > Configuration du TA) et les déposer dans `etc/manager-apps/TA-codex/local/` ; `splunk validate cluster-bundle` puis `splunk apply cluster-bundle`. L'index est créé sur chaque pair. `peer_content_hosts` limite l'envoi du contenu à un ou deux pairs.

**Search heads** : ne pas installer le TA (l'app lit leur configuration directement).

### Chapitre 2 — Instance tout-en-un

Facultatif : l'app suffit. Installé, le TA crée l'index localement et envoie ses instantanés ; l'app reste en source locale.

### Chapitre 3 — Splunk Cloud Platform

Installer le TA uniquement sur les heavy forwarders du client (Splunk Enterprise) qui envoient vers Splunk Cloud. Créer l'index `codex` sur Splunk Cloud (Paramètres > Index ou ACS) : le `indexes.conf` du TA n'y est pas utilisé. Ne pas installer le TA sur le search head ni les indexeurs Splunk Cloud.

### Fichier `codex_collector.conf`

Voir `README/codex_collector.conf.spec`. Précédence : `etc/system/local` > `local/` du TA > `default/` du TA.

### Désinstallation

Supprimer le TA, redémarrer, puis supprimer `$SPLUNK_HOME/var/lib/codex/` (état du collecteur). Les instantanés indexés expirent selon la rétention.

## English

Collector of the `codex` app. Installed on heavy forwarders and indexers, it sends to the app's index (`codex` by default) a snapshot of the instance's analysed configuration files, so the app documents collection and indexing as actually deployed.

- **Modular input** `codex_collector://main` (Python 3, no dependency): changed files at each interval; full send every `full_every_hours` hours.
- **Analysed files** (`analyzed_files`): `inputs.conf`, `props.conf`, `transforms.conf` by default; `app.conf` and metadata are always sent. **Lookups** (`lookups = 1`): name, size and header line only.
- **Secrets**: never sent (`passwords.conf`, `identities.conf`, keys, certificates, `bin/`); sensitive key values and encrypted `$7$…` values masked (`mask_keys`).
- **Index**: `default/indexes.conf` creates `codex` (30-day retention, `repFactor = auto`). Maximum size or volumes: `local/indexes.conf` (e.g. `maxTotalDataSizeMB = 2048`). Another name is possible, including one starting with `_` (e.g. `_codex`, an "internal" index left out of `index=*`): Splunk Web and the CLI refuse such a name, so declare it in `local/indexes.conf`, for example:
  ```
  [_codex]
  homePath   = $SPLUNK_DB/_codex/db
  coldPath   = $SPLUNK_DB/_codex/colddb
  thawedPath = $SPLUNK_DB/_codex/thaweddb
  frozenTimePeriodInSecs = 2592000
  repFactor = auto
  ```
  Then set the same name in the add-on screen (input `index`), in the app's Configuration > Configuration source and in `srchIndexesAllowed` of the `codex_admin` and `codex_datamgmt` roles (the app's `local/authorize.conf`). Splunk internal indexes (`_internal`, `_audit`…) are refused. Access is restricted by the app roles.
- **Log**: `var/log/splunk/codex_collector.log` (indexed in `_internal`), configurable rotation (size in MB, number of files).
- **No REST endpoint**: the screen uses Splunk's native APIs (`configs/conf-codex_collector`, `data/inputs/codex_collector`).
- **Administration**: "Collector configuration" screen, restricted to `codex_admin`, `admin`, `sc_admin` (`metadata/default.meta`).
- **Hidden TA**: not shown on the home page or in the app menu (`show_in_nav = false`). Open the screen at `https://<hf>:8000/app/TA-codex/codex_ta_config` or Apps > Manage Apps > TA-codex > Launch app.

### Chapter 1 — Distributed architecture

**Heavy forwarders (active and passive)**: install the add-on on both HFs (Manage apps > Install app from file, or a deployment server with `excludeFromUpdate = $app_root$/local`), restart, then set in the screen: index, collection frequency, analysed files, lookups, log rotation, the same **group** on both HFs (e.g. `hf_pool`). Both HFs send; Splunk must be running on the passive one.

**Indexers (cluster manager)**: copy the add-on to `etc/manager-apps/`; generate `local/codex_collector.conf` and `local/inputs.conf` from the app (Configuration > Add-on configuration) and put them in `etc/manager-apps/TA-codex/local/`; `splunk validate cluster-bundle` then `splunk apply cluster-bundle`. The index is created on each peer. `peer_content_hosts` limits content sending to one or two peers.

**Search heads**: do not install the add-on (the app reads their configuration directly).

### Chapter 2 — All-in-one instance

Optional: the app is enough. When installed, the add-on creates the index locally and sends its snapshots; the app stays on the local source.

### Chapter 3 — Splunk Cloud Platform

Install the add-on only on the customer's heavy forwarders (Splunk Enterprise) sending to Splunk Cloud. Create the `codex` index on Splunk Cloud (Settings > Indexes or ACS): the add-on's `indexes.conf` is not used there. Do not install the add-on on the Splunk Cloud search head or indexers.

### `codex_collector.conf` file

See `README/codex_collector.conf.spec`. Precedence: `etc/system/local` > add-on `local/` > add-on `default/`.

### Uninstall

Remove the add-on, restart, then delete `$SPLUNK_HOME/var/lib/codex/` (collector state). Indexed snapshots expire with the retention.
