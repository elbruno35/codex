# Cibles d'export Confluence de CODEX (page Configuration, section « Export vers Confluence »).
# Une stanza par cible ; le jeton (PAT Data Center ou jeton API Cloud) et le mot de passe du proxy sont dans
# storage/passwords de l'app (realms codex_confluence et codex_confluence_proxy, nom = cible), jamais ici.

[<cible>]

kind = dc|cloud
* dc : Confluence Data Center / Server (jeton d'accès personnel, en-tête Authorization: Bearer).
* cloud : Confluence Cloud (e-mail du compte + jeton API Atlassian, authentification Basic).
* Défaut : dc

url = <url>
* URL de base de Confluence : https://confluence.exemple.fr (avec le contexte éventuel, ex. /confluence)
* ou, pour Cloud, https://site.atlassian.net (/wiki est ajouté automatiquement).

space = <clé>
* Clé de l'espace qui reçoit la documentation (ex. SOC).

parent_id = <identifiant>
* Identifiant numérique de la page sous laquelle la page racine est créée. Vide = racine de l'espace.

user = <e-mail>
* Confluence Cloud seulement : e-mail du compte propriétaire du jeton API.

root_title = <string>
* Titre de la page racine (index des technologies). Les titres sont uniques dans un espace.
* Défaut : Documentation des TA Splunk

title_prefix = <string>
* Préfixe des titres des pages de technologie et de la page « Contrôles et gouvernance »
* (évite les collisions de titres dans l'espace). Défaut : « TA · »

lang = fr|en
* Langue de la documentation publiée. Défaut : fr

diagrams = auto|png|svg|none
* Schémas joints aux pages : png (Pillow requis), svg, auto (png si Pillow est disponible, sinon svg) ou none.
* Défaut : auto

delete_obsolete = 0|1
* 1 : met à la corbeille les pages gérées (étiquette codex-managed) sous la racine qui ne sont plus produites.
* Défaut : 1

proxy_url = <url>
proxy_user = <string>
* Proxy HTTPS facultatif (mot de passe dans storage/passwords, realm codex_confluence_proxy).

ca_file = <chemin>
* Fichier PEM d'autorité de certification (AC interne). Vide = magasin système.

verify_ssl = 0|1
* Vérification du certificat TLS. Défaut : 1

timeout = <secondes>
* Délai d'attente par requête (5 à 600). Défaut : 60

schedule_enabled = 0|1
* Active la recherche planifiée codex_confluence_export_<cible>. Défaut : 0

cron_schedule = <cron>
* Planification de l'export automatique (5 champs). Défaut : 37 2 * * *

run_as = <utilisateur>
* Compte de service propriétaire de la recherche planifiée (dispatchAs = owner) ; lui attribuer le rôle
* codex_service. Défaut : svc_codex

description = <string>
* Description libre de la cible.
