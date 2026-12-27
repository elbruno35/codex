# CODEX — script autonome

Même moteur que l'app Splunk, exécuté sur une copie des dossiers GitLab, sur le poste admin ou plus tard sur un runner. Il ne nécessite aucun accès réseau.

## Installation (poste isolé)

1. Installer Python 3.12 ou 3.13 (Windows, installateur officiel) ; Python 3.9 minimum.
2. Facultatif, mais nécessaire pour avoir les schémas dans le .docx : installer Pillow hors ligne depuis `wheels/` :
   - Windows, Python 3.12 : `py -m pip install --no-index wheels\pillow-12.3.0-cp312-cp312-win_amd64.whl`
   - Linux, runner : `pip install --no-index wheels/pillow-*-cp3XX-*manylinux*.whl` (prendre la version correspondant à Python)
   Sans Pillow, le .docx est produit sans schémas ; l'export HTML les contient toujours.

## Utilisation

```
# lister les technologies détectées
python codex_cli.py --root ta_all:ALL --root ta_hf:HF_SH --list

# générer toutes les technologies (docx + html + json) dans docs/
python codex_cli.py --root ta_all:ALL --root ta_hf:HF_SH --out docs --label "branche prod"

# une technologie, depuis un ZIP
python codex_cli.py --root export.zip:ALL --tech fortinet --format docx

# contrôle seul : code retour 2 si une alerte bloquante existe (utilisable en CI)
python codex_cli.py --root ta_all:ALL --root ta_hf:HF_SH --format json --check

# un sourcetype : traitement du log et déclarations d'un champ dans l'ordre d'exécution (✔ = déclaration retenue)
python codex_cli.py --root ta_all:ALL --explain linux_secure --field user

# tester un log d'exemple sur un sourcetype d'entrée (indexation puis recherche ; « - » = entrée standard)
python codex_cli.py --root ta_all:ALL --test private_linux --sample log.txt --host srv01 [--field user] [--all-steps] [--json]

# TA de type métrique : ses sourcetypes de métriques sortent des technologies et sont documentés dans
# <app>_metriques.docx / .html / .json (--list affiche aussi les TA métriques suggérés par la détection)
python codex_cli.py --root ta_all:ALL --metric-ta Splunk_TA_nix --metric-ta Splunk_TA_aws --out docs

# TA qui distingue ses logs par source (ex. Splunk_TA_windows) : chaque source [source::valeur fixe] d'un même
# sourcetype est documentée à part (--list affiche les TA candidats) ; --explain accepte aussi --source
python codex_cli.py --root ta_all:ALL --source-split Splunk_TA_windows --out docs
python codex_cli.py --root ta_all:ALL --source-split Splunk_TA_windows --explain WinEventLog --source WinEventLog:Security --field user
```

TA métriques (`--metric-ta APP`, répétable) : mêmes règles que le menu « TA métriques » de l'app. Seuls les sourcetypes de métriques du TA (conversion log-to-metrics `METRIC-SCHEMA-TRANSFORMS`, champs `metric_name` / `_value` écrits à l'indexation, input vers un index `datatype = metric`, nom `*metric*`) quittent la documentation des technologies ; ses sourcetypes d'événements y restent. Le document `<app>_metriques` décrit le fonctionnement des métriques dans Splunk, la collecte et les index, la conversion en métriques (où modifier, transforms, schémas, préfixe `metric_name`), les métriques et dimensions, l'usage à la recherche (mstats / mcatalog) et les alertes ; `index.html` y renvoie. La comparaison déclaré / observé (`| mcatalog`) n'est disponible que dans l'app. Avec `--lang en`, les fichiers se nomment `<app>_metrics`.

Distinction par source (`--source-split APP`, répétable) : mêmes règles que la colonne « Par source » de la page Configuration de l'app. Pour chaque sourcetype configuré par le TA, chaque stanza `[source::<valeur fixe>]` retenue devient une unité documentée à part, `sourcetype [source::valeur]` : champs propres (en plus des champs communs du sourcetype), correspondance et couverture CIM (eventtypes communs et eventtypes qui ciblent la source). Les stanzas `[source::…]` à motif restent communes.

Exploration d'un sourcetype (`--explain`) et testeur de log (`--test`) : mêmes règles que la vue « Explorer un sourcetype » de l'app. Ordre Splunk à la recherche EXTRACT → REPORT → KV_MODE → FIELDALIAS → EVAL → LOOKUP (classes dans l'ordre ASCII) ; deux extractions regex du même champ : la première valeur trouvée est gardée (sauf `MV_ADD = true`) ; FIELDALIAS `AS`, EVAL et LOOKUP `OUTPUT` écrasent la valeur ; même clé dans plusieurs TA : seule la valeur gagnante à la précédence s'applique. Avec `--test … --field user`, la sortie commence par le verdict pour ce champ : chaque déclaration candidate dans l'ordre d'exécution, ce qu'elle a donné sur le log et la déclaration gagnante (✔). Le testeur est une simulation (regex PCRE converties pour Python, fonctions eval courantes) : les étapes qu'il ne sait pas évaluer sont signalées.

Mode de collecte : sourcetype dans la lookup syslog → HEC (indexeurs) ; TA de la racine `HF_SH` → collecte sur HF ; sinon, avec la lookup, le sourcetype n'arrive que par réécriture (alerte `REECRITURE_SANS_SOURCE` si aucune redirection vers lui n'est trouvée).

Tiers : les flux syslog sont reçus par les collecteurs HEC des **indexeurs**, qui ont tous les TA sauf ceux du dossier `HF_SH`. Les apps d'une racine étiquetée `HF_SH` sont donc exclues du calcul de l'indexation des flux HEC, et les directives qu'elles portent sont signalées comme non exécutées. Les inputs API et les imports manuels sont calculés avec tous les TA (vue HF). Autre étiquette : `--hf-only-label <ETIQUETTE>`.

Index par défaut :
- syslog : `--relay-lookup syslog_relays.csv` (défaut) : chemin du fichier, ou nom cherché dans les `lookups/` des apps lues ;
- API : les `inputs.conf` (default/ et local/) des TA lus sont analysés automatiquement : pour chaque stanza `type://nom`, index effectif (stanza, sinon `[type]`, sinon `[default]`, sinon `main`), sourcetype, état et fichier/ligne de déclaration. Rien à fournir si les inputs sont dans GitLab avec les TA.
- API, inputs créés directement sur les HF (hors GitLab) : fournir en plus un export des inputs par HF, le nom du fichier servant de nom de HF ; pour une même stanza, l'export du HF fait foi :
  ```
  # sur chaque HF
  $SPLUNK_HOME/bin/splunk btool inputs list --debug > hf-api-01.txt
  # sur le poste admin
  python codex_cli.py --root ... --hf-inputs hf-api-01.txt --hf-inputs hf-api-02.txt --out docs
  ```
  Le script produit aussi `codex_hf_inputs.csv` (inputs des exports HF uniquement), à charger comme lookup dans l'app Splunk codex.

Options :
- `--mapping fichier.txt` : lignes « app = Technologie » pour forcer un regroupement.
- `--system <etc/system>` : inclut `system/local` et `system/default`.

Sorties dans `--out` :
- `<Technologie>.docx` : pour l'import Word dans Confluence ;
- `<Technologie>.html` ;
- `<Technologie>.json` ;
- `index.html` ;
- `alertes.csv` : séparateur `;`, ouvrable dans Excel.

Si une même app figure dans plusieurs racines, la dernière racine passée l'emporte.

`libraries.manifest` liste les bibliothèques utilisées (bibliothèque standard Python uniquement ; Pillow optionnel pour les PNG).
