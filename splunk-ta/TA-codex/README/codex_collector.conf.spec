# Configuration du collecteur de TA-codex.
# Précédence : etc/system/local > <TA>/local > <TA>/default.

[collector]
analyzed_files = <liste>
* Fichiers de configuration analysés, séparés par des virgules (ex. inputs.conf, props.conf, transforms.conf).
* app.conf et les métadonnées (metadata/*.meta) sont toujours envoyés (identité et export des objets).
* Ajouter eventtypes.conf, tags.conf (couverture CIM) et macros.conf (gouvernance) au besoin.
* Vide : tous les fichiers .conf.
* Défaut : inputs.conf, props.conf, transforms.conf

lookups = <booléen>
* 1 : pour chaque lookups/*.csv, envoi du nom, de la taille et de la ligne d'en-tête (colonnes) seulement ;
  le contenu n'est jamais lu au-delà de la première ligne.
* Défaut : 1

full_every_hours = <nombre>
* Envoi complet de tous les fichiers toutes les N heures (entre-temps : fichiers modifiés seulement).
* Défaut : 24

roots = auto | <liste>
* Racines lues : auto (selon le rôle détecté : etc/apps, etc/system/local, peer-apps sur un indexeur en
  cluster…) ou liste explicite (apps, system, peer-apps, manager-apps, shcluster, deployment-apps).
* Défaut : auto

group = <texte>
* Libellé de regroupement des instances jumelles pour la détection des dérives (ex. hf_pool).

role = auto | aio | hf | idx | cm | deployer | ds | sh | shc | <libellé>
* Remplace le rôle détecté (valeurs connues) ou l'annonce comme libellé.
* Défaut : auto

peer_content_hosts = <liste>
* Indexeurs qui envoient le contenu des fichiers (les autres n'envoient que les empreintes). Vide : tous.

exclude_apps = <regex>
exclude_files = <regex>
* Apps et fichiers (chemin relatif à l'app) exclus. Les secrets (passwords.conf, clés, certificats…) ne
  sont jamais envoyés.

mask_keys = <regex>
* Clés dont la valeur est masquée (défaut : password, secret, token, api_key, credential…).

max_file_kb = <nombre>
* Taille maximale d'un fichier envoyé. Défaut : 2048

sh_apps = <liste>
sh_apps_regex = <regex>
* TA également installés sur les search heads : non envoyés (l'app les documente depuis sa propre copie).

[logging]
max_size_mb = <nombre>
* Taille maximale de var/log/splunk/codex_collector.log avant rotation. Défaut : 10
backup_count = <nombre>
* Nombre de fichiers conservés après rotation. Défaut : 5
level = DEBUG | INFO | WARNING | ERROR
* Défaut : INFO
