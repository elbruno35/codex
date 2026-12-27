/* codex — traduction des vues sans JavaScript propre (codex_alerts, codex_overlay).
 * Chargé par l'attribut script="codex_i18n_view.js" de la vue : fixe le jeton codex_lang et les jetons
 * de libellés (t_*), puis traduit le titre, la description et les entrées (voir codex_i18n.js). */

// require() de RequireJS : charge les modules listés puis appelle la fonction avec eux, dans le même ordre.
// Module de traduction chargé sous un nom propre à l'app, avec la version de l'app dans l'URL (?v=…) :
// sans cela, le navigateur garde en cache l'ancienne version du dictionnaire après une mise à jour de l'app
// (les modules RequireJS ne profitent pas du numéro de build de app.conf) et affiche les clés brutes.
requirejs.config({ paths: { "codex/i18n": "../app/codex/codex_i18n.js?v=3.4.2", "codex/prefs": "../app/codex/codex_prefs.js?v=3.4.2" } });

require([
    // Module de traduction de l'app (chemin relatif à la racine des scripts de Splunk Web : /static/js).
    "codex/i18n",
    // Plugin « ready! » : attend que le tableau de bord soit construit (entrées, jetons) ; sans valeur utile.
    "splunkjs/mvc/simplexml/ready!"
], function (I18N) {
    // Mode strict : interdit les variables globales implicites.
    "use strict";
    // Nom de vue déduit de l'URL (dernier segment du chemin) : la même feuille sert à plusieurs vues.
    I18N.applyView();
});
