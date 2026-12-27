# Cibles d'export de la documentation codex vers GitLab (une stanza par cible ; nom : lettres, chiffres, _ et -).
# Le jeton (Project Access Token) et le mot de passe du proxy sont dans storage/passwords de l'app
# (realms codex_gitlab et codex_gitlab_proxy, nom = cible), jamais dans ce fichier.

[<cible>]
url = <string>
* URL de l'instance GitLab, ex. https://gitlab.exemple.fr

project = <string>
* Projet cible : chemin groupe/projet ou identifiant numérique.

folder = <string>
* Dossier du projet qui reçoit l'export (ex. documentation). Vide : racine du projet.
* Rien n'est lu, écrit ni supprimé hors de ce dossier. Avec un dossier, le kit du site écrit
* <dossier>/.codex-site/gitlab-ci.yml, à inclure depuis le .gitlab-ci.yml racine du projet.

branch = <string>
* Branche cible (celle qui publie GitLab Pages, en général la branche par défaut). Défaut : main

mode = mr|commit
* Mode proposé par défaut à l'export manuel. mr : branche d'export + merge request ; commit : commit direct.

allowed_modes = <liste>
* Modes autorisés pour cette cible, séparés par des virgules (mr, commit). Ex. prod : mr seulement.

export_folder = <string>
* Dossier du projet qui reçoit l'export (ex. documentation). Vide : racine du projet.
* Rien n'est lu, écrit ni supprimé hors de ce dossier. Avec un dossier, le kit du site écrit
* <dossier>/.codex-site/gitlab-ci.yml, à inclure depuis le .gitlab-ci.yml racine du projet.

branch = <string>
* Branche de travail du mode mr (reconstruite depuis la branche cible à chaque export). Défaut : codex/export

lang = fr|en
* Langue de la documentation exportée et du site.

pages_url = <string>
* URL du site GitLab Pages (liens dans les README). Facultatif.

site_build = ci|splunk
* Construction du site GitLab Pages. ci : le job « pages » construit le site avec Python (image
* CODEX_CI_IMAGE, python:3.12-alpine par défaut, ou runner shell avec python3). splunk : chaque export
* (planifié compris) écrit le site déjà construit dans _site/ ; le job « pages » le copie, avec l'image par
* défaut du runner, sans Python ni téléchargement d'image (runner fourni, rien à installer). Changer ce
* réglage demande un export manuel avec « installer / mettre à jour le site » (le .gitlab-ci.yml change).
* Défaut : ci

proxy_url = <string>
* Proxy HTTPS, ex. http://proxy.exemple.fr:3128. Vide : connexion directe.

proxy_user = <string>
* Utilisateur du proxy (mot de passe dans storage/passwords). Facultatif.

ca_file = <string>
* Fichier PEM de l'autorité de certification de GitLab (et du proxy), présent sur chaque membre du SHC.
* Vide : magasin de certificats du système.

verify_ssl = 0|1
* Vérification du certificat de GitLab. Défaut : 1 (ne désactiver que pour un test).

timeout = <entier>
* Délai d'attente par requête GitLab, en secondes (5 à 600). Défaut : 60

schedule_enabled = 0|1
* Export automatique. La recherche planifiée codex_gitlab_export_<cible> est créée dans tous les cas,
* désactivée tant que schedule_enabled = 0.

cron_schedule = <cron>
* Planification de l'export automatique (5 champs). Défaut : 17 2 * * *

run_as = <utilisateur>
* Compte de service propriétaire de la recherche planifiée (dispatchAs = owner) ; lui attribuer le rôle
* codex_service (capacités codex_read et codex_gitlab). Défaut : svc_codex

schedule_mode = mr|commit
* Mode de publication de l'export automatique (doit faire partie de allowed_modes).

description = <string>
* Commentaire libre.
