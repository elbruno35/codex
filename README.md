# CODEX — Collecte, découpage, extraction / Collection, parsing, extraction

**FR** — CODEX (collecte, découpage, extraction) documente le traitement des logs par les TA (add-ons) Splunk : technologies, sourcetypes, chaînes d'indexation (précédence, redirections, index), champs extraits à la recherche, correspondance CIM (eventtypes → tags → data models), contrôles de configuration, et schéma « Où modifier ? » (TA par précédence). Export Word (import Confluence), HTML et JSON, en français ou en anglais.

**EN** — CODEX (French acronym for *collecte, découpage, extraction*: collection, parsing, extraction) documents how Splunk TAs (add-ons) process logs: technologies, sourcetypes, index-time chains (precedence, rewrites, indexes), search-time fields, CIM mapping (eventtypes → tags → data models), configuration checks and a "Where to change?" diagram (TAs by precedence). Word (Confluence import), HTML and JSON export, in French or English.

## Contenu / Content

| Dossier / Folder | Rôle / Purpose |
|---|---|
| `src/codex/` | Moteur d'analyse (Python 3.9+, bibliothèque standard uniquement) / analysis engine (Python 3.9+, standard library only) |
| `src/codex_cli.py` | Script autonome (`--root`, `--lang fr\|en`, `--format docx\|html\|json`…) / standalone script |
| `splunk-app/codex/` | App Splunk 9.4+ pour les search heads (tableaux de bord, commande `\| codex`, API interne, exposition réglable, profils Administrateur / Data management / Utilisateur et menu par rôle) / Splunk app for search heads |
| `splunk-ta/TA-codex/` | TA pour les heavy forwarders et les indexeurs (collecteur vers l'index `codex`) / add-on for HFs and indexers |
| `tools/genlibs.py` | Génère `libraries.manifest` (inventaire des bibliothèques) / generates the library inventory |
| `tests/` | Tests automatiques du moteur sur données synthétiques (publication GitLab avec un faux GitLab, arborescence, site Pages) / automated engine tests on synthetic data |
| `paquets/` | Archives Splunk prêtes à installer (`codex-3.4.2.tgz`, `TA-codex-3.4.2.tgz`) et script autonome (`codex-cli-3.4.2.zip`), avec leurs empreintes `SHA256SUMS` / ready-to-install Splunk packages and standalone script, with checksums |
| `docs/` | Prompt maître générique (spécification complète) et notes de version / generic master prompt and release notes |
| `build.sh` | Lance les tests puis construit `dist/codex-<version>.tgz`, `dist/TA-codex-<version>.tgz` et `dist/codex-cli-<version>.zip` / builds the deliverables |

Le moteur n'existe qu'une fois (`src/codex`) ; `build.sh` le copie dans l'app (`bin/codex/`) et dans le paquet du script.
The engine exists once (`src/codex`); `build.sh` copies it into the app (`bin/codex/`) and the script package.

## Construire / Build

```bash
python3 -m unittest discover -s tests   # tests seuls / tests only (aussi lancés par build.sh)
./build.sh
# dist/codex-<version>.tgz     -> search heads (deployer SHC) / tout-en-un / Splunk Cloud
# dist/TA-codex-<version>.tgz  -> heavy forwarders et indexeurs (cluster manager)
# dist/codex-cli-<version>.zip  -> poste admin / runner GitLab hors ligne / offline admin host or runner
```

Documentation détaillée / detailed documentation : `splunk-app/codex/README.md` (app, FR + EN, un chapitre par environnement), `splunk-ta/TA-codex/README.md` (TA) et / and `src/README-cli.md` (script).

## Données / Data

Aucun TA, lookup ou document généré n'est versionné ici (voir `.gitignore`) : ce sont des données internes.
No TA, lookup or generated document is versioned here (see `.gitignore`): they are internal data.
