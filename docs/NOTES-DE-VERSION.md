# CODEX — Notes de version

CODEX s'appelait auparavant tacoldoc (app `collect-documentation`, TA `TA-collect-documentation`).

---

# CODEX 3.4.2 — Nouveau nom, TA masqué, déclarations commentées

## Nouveau nom : CODEX

CODEX = **CO**llecte, **D**écoupage et **EX**traction. Le nom remplace tacoldoc partout.

| Élément | Avant | Maintenant |
|---|---|---|
| App (dossier, id) | `collect-documentation` | `codex`, libellé « CODEX — Documentation de la collecte » |
| TA (dossier, id) | `TA-collect-documentation` | `TA-codex`, libellé « CODEX — Collecteur (TA) » |
| Paquets | `collect-documentation-*.tgz`, `TA-collect-documentation-*.tgz`, `tacoldoc-cli-*.zip` | `codex-3.4.2.tgz`, `TA-codex-3.4.2.tgz`, `codex-cli-3.4.2.zip` |
| Commande | `\| tacoldoc` | `\| codex` |
| Rôles | `tacoldoc_user`, `tacoldoc_datamgmt`, `tacoldoc_admin`, `tacoldoc_service` | `codex_user`, `codex_datamgmt`, `codex_admin`, `codex_service` |
| Capacités | `tacoldoc_read`, `_admin`, `_curate`, `_export`, `_gitlab`, `_confluence` | `codex_read`, `codex_admin`, `codex_curate`, `codex_export`, `codex_gitlab`, `codex_confluence` |
| Index, sourcetype | `tacoldoc`, `tacoldoc:snapshot` | `codex`, `codex:snapshot` |
| Fichiers de configuration | `tacoldoc_settings.conf`, `tacoldoc_gitlab.conf`, `tacoldoc_confluence.conf`, `tacoldoc_collector.conf` | `codex_settings.conf`, `codex_gitlab.conf`, `codex_confluence.conf`, `codex_collector.conf` |
| Fichier facultatif d'un TA documenté | `default/tacoldoc.conf`, stanza `[tacoldoc]` | `default/codex.conf`, stanza `[codex]` |
| Compte de service | `svc_tacoldoc` | `svc_codex` |
| Journaux et données de travail | `tacoldoc_*.log`, `var/lib/tacoldoc`, `var/run/tacoldoc` | `codex_*.log`, `var/lib/codex`, `var/run/codex` |
| Export GitLab et site | `_tacoldoc/`, `.tacoldoc-site/`, `TACOLDOC_DIR`, `TACOLDOC_CI_IMAGE`, job `tacoldoc-check` | `_codex/`, `.codex-site/`, `CODEX_DIR`, `CODEX_CI_IMAGE`, job `codex-check` |
| Étiquette Confluence | `tacoldoc-managed` | `codex-managed` |

Le menu latéral et le site GitLab Pages affichent « CODEX ».

## TA masqué

Le TA n'apparaît plus sur l'accueil ni dans le menu des applications (`[ui] show_in_nav = false`, l'app reste accessible). L'écran du collecteur s'ouvre par `https://<hf>:8000/app/TA-codex/codex_ta_config` ou par Applications > Gérer les applications > TA-codex > Lancer l'application. Le réglage figure dans la spécification `app.conf` de Splunk 10.6 (« Determines whether this app appears in the global app dropdown »). Son effet sur la page d'accueil reste à vérifier sur votre version.

## Déclarations commentées

- **Une seule règle de lecture des .conf** (`confsyntax.py`), utilisée par le moteur, la détection du rôle, les empreintes des instantanés et le collecteur :
  - `#` n'est un commentaire qu'en début de ligne (même indenté) ;
  - `;` n'est pas un commentaire ;
  - un `#` après une valeur fait partie de la valeur.

  Avant, la détection du rôle et les empreintes prenaient `;` pour un commentaire et appliquaient la continuation `\` avant de reconnaître le commentaire.
- **Nouvelle alerte `COMMENTAIRE_EN_LIGNE`** (attention) : un « # » précédé d'un blanc, hors guillemets, dans la valeur d'un `REPORT-`, `TRANSFORMS-`, `EVAL-`, `FIELDALIAS-` ou `LOOKUP-`. `EXTRACT` et `REGEX` sont exclus, car « # » y est un caractère littéral.
- **EVAL avec commentaire en fin de ligne** : le champ est marqué « Probablement non créé » dans la liste des champs. Les mots du commentaire ne sont plus comptés comme des champs lus.
- **`TRANSFORM_INTROUVABLE`** : quand le nom introuvable contient un « # », le message indique que le commentaire fait partie de la valeur.
- **Nouvelle alerte `STANZA_COMMENTEE`** (info) : un en-tête commenté (`#[x]`) suivi de clés actives. Ces clés restent dans la stanza précédente.

## Mise à jour

1. Désinstaller l'app `collect-documentation` et le TA `TA-collect-documentation` sur toutes les instances. Supprimer `var/lib/tacoldoc` et `var/run/tacoldoc`.
2. Installer `codex-3.4.2.tgz` sur les search heads et `TA-codex-3.4.2.tgz` sur les HF et les indexeurs. Redémarrer Splunk.
3. Créer l'index `codex` (ou garder un nom libre et le régler dans l'écran du TA et dans Configuration > Collecte).
4. Créer le compte `svc_codex` (rôle `codex_service`) et réattribuer les rôles `codex_*` aux utilisateurs.
5. Refaire la configuration : réglages de l'app, cibles GitLab et Confluence avec leurs jetons.
6. Renommer `tacoldoc.conf` en `codex.conf` (stanza `[codex]`) dans les TA qui en portent un.
7. GitLab : supprimer à la main `_tacoldoc/` et `.tacoldoc-site/` du dépôt de documentation, puis refaire un export avec « installer / mettre à jour le site ». Confluence : les pages `tacoldoc-managed` ne sont plus reconnues ; les supprimer avant le premier export, sinon elles apparaissent en conflit.

## Ce qui ne passe pas d'une version à l'autre

- Les données de l'ancien index `tacoldoc` : la synchronisation lit l'index `codex`. Elles se reconstituent au premier passage du collecteur (envoi complet).
- Les préférences des utilisateurs (nouvelle collection KV `codex_user_prefs`).
- L'historique des exports (`tacoldoc_gitlab.log`, `tacoldoc_confluence.log`) reste dans `_internal` sous l'ancien nom.

## Vérifications

- **Tests automatiques** : 39 tests réussis, dont 4 nouveaux sur les commentaires (règle commune, alertes, EVAL).
- **Site GitLab Pages** construit avec l'app, à partir de TA de test (commentaires, distinction par source), en français et en anglais : toutes les pages parcourues dans le navigateur, sans erreur JavaScript ; alertes visibles dans Contrôles ; mention « Probablement non créé » dans l'onglet Champs.
- **Cohérence des paquets** : scripts et styles des vues, menus, gestionnaires REST, commande et entrée modulaire tous présents.
- **pyflakes et ESLint** : aucune nouvelle remarque.
- **AppInspect** (`private_app`) : 0 échec sur les deux paquets.
- **Non vérifié ici** : le harnais des écrans Splunk n'a pas été reconstruit. La page Configuration et l'écran du TA sont à contrôler en recette, ainsi que l'effet de `show_in_nav` sur l'accueil.
- **À valider avec btool** : le cas d'un commentaire terminé par « \ ». CODEX considère que la ligne suivante n'est pas rattachée au commentaire.
