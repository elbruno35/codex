/* codex — tableau de bord de configuration.
 * Lecture : /services/codex/settings ; écriture : route /services/codex/settings_save du handler, qui contrôle
 * le profil (Administrateur : tout ; Data management : lookup, regroupement, nom affiché dans les exports) et écrit par l'API conf
 * /servicesNS/nobody/codex/configs/conf-codex_settings/settings) -> local/codex_settings.conf, répliqué en SHC.
 *
 * Rôle du fichier (chargé par le tableau de bord de configuration via l'attribut script="codex_config.js") :
 *  - lire les paramètres courants, la liste des TA installés et l'état de la lookup des relais syslog ;
 *  - générer le formulaire : lookup relais, cases à cocher par TA (Exclure / HF seulement),
 *    regroupement forcé par technologie, libellé de la source ;
 *  - menu latéral par rôle (matrice profils x entrées) et tableau des droits de chaque profil ;
 *  - enregistrer les valeurs dans la stanza [settings] de codex_settings.conf, puis relire l'analyse.
 * Passer par l'API REST conf (plutôt qu'écrire le fichier) garantit la réplication de la modification sur tous les membres d'un search head cluster (SHC).
 * Textes de la page dans la langue de l'utilisateur (module codex_i18n) ; la lecture des paramètres
 * transmet lang pour que l'inventaire (rôles des TA, technologies) soit produit dans cette langue. */

// require() de RequireJS : charge les modules listés puis appelle la fonction avec eux, dans le même ordre.
// Module de traduction chargé sous un nom propre à l'app, avec la version de l'app dans l'URL (?v=…) :
// sans cela, le navigateur garde en cache l'ancienne version du dictionnaire après une mise à jour de l'app
// (les modules RequireJS ne profitent pas du numéro de build de app.conf) et affiche les clés brutes.
requirejs.config({ paths: { "codex/i18n": "../app/codex/codex_i18n.js?v=3.4.2", "codex/prefs": "../app/codex/codex_prefs.js?v=3.4.2",
                            "codex/gitlab": "../app/codex/codex_gitlab.js?v=3.4.2",
                            "codex/confluence": "../app/codex/codex_confluence.js?v=3.4.2" } });

require([
    // jQuery fourni par Splunk Web : manipulation du DOM et requêtes AJAX ($.ajax).
    "jquery",
    // Utilitaires Splunk Web : make_url() (préfixe d'URL/locale) et getFormKey() (jeton anti-CSRF).
    "splunk.util",
    // Module de traduction de l'app (FR/EN) : langue détectée, dictionnaire, jetons de la vue.
    "codex/i18n",
    // Cibles d'export GitLab (section « Export vers GitLab », panneau #gl-root).
    "codex/gitlab",
    // Cibles d'export Confluence (section « Export vers Confluence », panneau #cf-root).
    "codex/confluence",
    // Plugin « ready! » : attend que le tableau de bord Simple XML soit construit (élément #cfg-root présent)
    // avant d'exécuter ce code ; il ne fournit pas de valeur utile, d'où son absence des paramètres.
    "splunkjs/mvc/simplexml/ready!"
], function ($, splunkUtil, I18N, GitLab, Confluence) {
    // Mode strict : interdit les variables globales implicites et rend certaines erreurs explicites.
    "use strict";

    // Raccourci de traduction : t("clé", arguments...) -> texte dans la langue de l'utilisateur.
    var t = I18N.t;
    // Langue de la vue : jeton codex_lang, titre et description de la page traduits.
    I18N.applyView("codex_config");
    // Message d'attente (écrit en français dans la vue) remplacé par sa traduction.
    $("#cfg-root").html($("<p/>").text(t("cfg_loading")));
    // Droits de l'utilisateur (route /prefs, chargée avant la page) : Administrateur = tout modifiable ; Data management
    // = lookup, regroupement et nom affiché dans les exports modifiables, le reste en lecture seule. Réponse sans droits
    // (service injoignable) : formulaire complet, le serveur refuse de toute façon ce qui n'est pas permis.
    var RG = (window.CODEX_PREFS || {}).rights || { admin: true, curate: true, export: true, gitlab: true, confluence: true };
    // Sections GitLab et Confluence : indépendantes du formulaire des paramètres (enregistrement propre à chaque cible).
    // Onglets de la page (même ordre que CONFIG_TABS côté serveur) et onglets ouverts à l'utilisateur (route /prefs,
    // puis /settings) ; sans réponse : tous (le serveur refuse de toute façon ce qui n'est pas permis).
    var TABS = ["doc", "collect", "exports", "access", "general"];
    var OPEN = $.isArray((window.CODEX_PREFS || {}).tabs) ? window.CODEX_PREFS.tabs : TABS.slice();
    var CUR = null;
    // Points d'alerte des onglets (gardés pour être remis après un nouveau rendu de la page).
    var ALERTS = {};
    // Sections GitLab et Confluence (onglet Exports) : chargées seulement si l'onglet est ouvert.
    if (OPEN.indexOf("exports") >= 0) {
        GitLab.initConfig("#gl-root", { readonly: !RG.gitlab });
        Confluence.initConfig("#cf-root", { readonly: !RG.confluence });
        exportAlerts();
    }

    // Entrées du menu latéral (même ordre que codex_nav.js) : [section, [[vue, clé du libellé]]].
    var MENU_SECTIONS = [
        ["nav_sec_doc", [["codex_dashboard", "nav_ta"], ["codex_sourcetype", "nav_st"], ["codex_metrics", "nav_mt"]]],
        ["nav_sec_checks", [["codex_health", "nav_health"], ["codex_alerts", "nav_alerts"], ["codex_overlay", "nav_overlay"],
                            ["codex_governance", "nav_governance"]]],
        ["nav_sec_admin", [["codex_config", "nav_config"], ["search", "nav_search"]]]
    ];

    // État de la page :
    //  - settings : paramètres lus (relay_lookup, exclude_list, hf_only_list, mapping_list, source_label) ;
    //  - apps     : TA installés renvoyés par le serveur
    //               (nom, libellé, rôle, technologies, nb de sourcetypes) ;
    //  - filter   : texte du champ de filtre, en minuscules (vide = aucun filtre).
    // Les clés excl_hidden / hf_hidden y sont ajoutées par renderApps()
    // (cases cochées masquées par le filtre).
    // map : associations « TA -> nom de technologie » saisies dans le tableau (mapping_list), conservées
    // même pour les lignes masquées par le filtre.
    var state = { settings: {}, apps: [], filter: "", map: {}, menu: { datamgmt: [], user: [], roles: {} }, tabs: { datamgmt: [], roles: {} } };

    /**
     * Construit l'URL d'appel à splunkd via le relais de Splunk Web.
     * @param {string} path - chemin REST splunkd (ex. « /services/codex/settings »), avec ou sans « ? ».
     * @returns {string} URL complète se terminant par output_mode=json.
     */
    function url(path) {
        // make_url ajoute le préfixe racine et la locale ; « /splunkd/__raw » relaie vers splunkd
        // avec la session de l'utilisateur. On ajoute « ? » ou « & » selon que le chemin a déjà
        // des paramètres, puis output_mode=json pour obtenir du JSON au lieu du XML (Atom) renvoyé par défaut par splunkd.
        return splunkUtil.make_url("/splunkd/__raw" + path) + (path.indexOf("?") < 0 ? "?" : "&") + "output_mode=json";
    }

    /**
     * En-têtes HTTP communs à tous les appels REST.
     * @returns {Object} X-Splunk-Form-Key : clé de formulaire anti-CSRF exigée par Splunk Web
     *          (indispensable pour le POST d'enregistrement) ; X-Requested-With : marque l'appel comme AJAX,
     *          pour obtenir une erreur plutôt qu'une redirection vers la page de connexion
     *          si la session expire.
     */
    function headers() {
        return { "X-Splunk-Form-Key": splunkUtil.getFormKey(), "X-Requested-With": "XMLHttpRequest" };
    }

    /**
     * Échappe une valeur pour l'insérer sans risque dans du HTML (protection contre l'injection / XSS).
     * Astuce : jQuery .text() place la valeur comme texte dans un <div> temporaire,
     * puis .html() relit le résultat échappé.
     * @param {*} s - valeur quelconque ; null ou undefined donnent une chaîne vide.
     * @returns {string} texte échappé (&, <, >).
     */
    function esc(s) {
        return $("<div/>").text(s == null ? "" : String(s)).html();
    }

    /**
     * Découpe une liste séparée par des virgules (format des paramètres du .conf) en tableau.
     * @param {string} s - ex. « TA_a, TA_b,,TA_c ».
     * @returns {string[]} éléments sans espaces autour, éléments vides retirés (ex. ["TA_a","TA_b","TA_c"]).
     */
    function splitList(s) {
        return (s || "").split(",").map(function (x) { return x.trim(); }).filter(function (x) { return x; });
    }


    /**
     * Convertit mapping_list (« TA1=Techno1;TA2=Techno2 ») en objet { TA: Technologie }.
     * @param {string} s - valeur brute de mapping_list.
     * @returns {Object} associations ; les entrées mal formées sont ignorées.
     */
    function mappingToObject(s) {
        var out = {};
        (s || "").split(";").forEach(function (x) {
            var i = x.indexOf("=");
            if (i > 0 && x.substring(i + 1).trim()) { out[x.substring(0, i).trim()] = x.substring(i + 1).trim(); }
        });
        return out;
    }


    /**
     * Produit le HTML décrivant le résultat de la vérification de la lookup des relais syslog.
     * @param {Object} r - { declared: nom configuré, path: chemin trouvé (vide si introuvable),
     *                       rows: nb de lignes, sourcetypes: nb de sourcetypes,
     *                       anomalies: nb de lignes incomplètes }.
     * @returns {string} fragment HTML (les valeurs venant du serveur sont échappées par esc()).
     */
    function relayStatus(r) {
        // Pas de chemin : le fichier n'a été trouvé dans aucune app.
        if (!r.path) {
            // Le texte traduit contient du HTML statique ; seule la valeur du serveur est échappée.
            return t("cfg_relay_missing", esc(r.declared));
        }
        // Fichier trouvé : chemin, volumétrie, et avertissement s'il existe des lignes incomplètes.
        return t("cfg_relay_found", esc(r.path), r.rows, r.sourcetypes) +
            (r.anomalies ? ' — <span class="cfg-warn">' + esc(t("cfg_relay_anomalies", r.anomalies)) + "</span>" : "");
    }

    /**
     * Construit tout le formulaire de configuration dans #cfg-root à partir de la réponse de lecture.
     * @param {Object} data - réponse de /services/codex/settings :
     *        { settings: {...}, apps: [...], relay: {...}, technologies: [{ name }, ...] }.
     */
    function render(data) {
        // Mémorise paramètres et TA dans l'état (valeurs vides par défaut).
        state.settings = data.settings || {};
        state.apps = data.apps || [];
        // TA actuellement exclus et TA « HF seulement », sous forme de tableaux.
        var excl = splitList(state.settings.exclude_list);
        var hf = splitList(state.settings.hf_only_list);
        // TA déclarés « métrique » et TA suggérés par la détection ({TA: [raisons]}).
        var metric = splitList(state.settings.metric_list);
        state.suggest = data.metric_suggest || {};
        // TA qui distinguent leurs logs par source : déclarés, et candidats ({TA: {sourcetype: [sources]}}).
        var split = splitList(state.settings.source_split_list);
        state.split_suggest = data.split_suggest || {};
        // Noms de technologie déjà forcés (mapping_list) : affichés dans la colonne « Technologie » du tableau.
        // Associations effectives renvoyées par le serveur (stanza [mapping] + mapping_list), sinon mapping_list seul.
        state.map = $.extend({}, data.mapping || mappingToObject(state.settings.mapping_list));
        // Menu latéral par profil (copie modifiable par la matrice) et droits renvoyés par le serveur.
        var m = data.menu || {};
        state.menu = { datamgmt: (m.datamgmt || []).slice(), user: (m.user || []).slice(), roles: $.extend(true, {}, m.roles || {}) };
        if (data.rights) { RG = data.rights; }
        // Onglets par rôle (copie modifiable par la matrice) et onglets ouverts à l'utilisateur.
        var tc = data.tabs_config || {};
        state.tabs = { datamgmt: (tc.datamgmt || TABS.slice()).slice(), roles: $.extend(true, {}, tc.roles || {}) };
        Object.keys(state.menu.roles).forEach(function (r) { if (!state.tabs.roles[r]) { state.tabs.roles[r] = []; } });
        Object.keys(state.tabs.roles).forEach(function (r) { if (!state.menu.roles[r]) { state.menu.roles[r] = []; } });
        if ($.isArray(data.tabs)) { OPEN = data.tabs; }
        // Morceaux de HTML assemblés à la fin (plus efficace que des insertions successives dans le DOM).
        var html = [];
        // Profil non administrateur : ce qu'il peut modifier, le reste est en lecture seule.
        if (!RG.admin) {
            html.push('<div class="cfg-role-note">' + esc(t(RG.curate && OPEN.indexOf("doc") >= 0 ? "cfg_role_curate" : "cfg_role_readonly")) + "</div>");
        }
        // Barre d'onglets (remplie par renderTabs) : Documentation, Collecte, Exports, Accès, Général.
        html.push('<div class="cfg-tabs" id="cfg-tabs" role="tablist"></div>');
        // Section 1 : champ texte du nom/chemin de la lookup des relais + résultat de sa vérification.
        // Titres et aides : textes du dictionnaire (HTML statique de confiance, sans donnée du serveur).
        html.push('<div class="cfg-section" data-tab="doc"><h3>' + esc(t("cfg_s1_title")) + "</h3>" +
            '<p class="cfg-help">' + t("cfg_s1_help") + "</p>" +
            // Valeur échappée car insérée dans un attribut HTML.
            '<input type="text" id="cfg-relay" class="cfg-input" value="' + esc(state.settings.relay_lookup) + '"/> ' +
            '<div id="cfg-relay-status" class="cfg-status">' + relayStatus(data.relay || {}) + "</div></div>");
        // Section 2 : filtre, compteur et tableau des TA (le corps #cfg-apps est rempli par renderApps()).
        html.push('<div class="cfg-section" data-tab="doc"><h3>' + esc(t("cfg_s2_title")) + "</h3>" +
            '<p class="cfg-help">' + t("cfg_s2_help") + "</p>" +
            '<input type="text" id="cfg-filter" class="cfg-input" placeholder="' + esc(t("cfg_filter_ph")) + '"/> ' +
            '<span class="cfg-count" id="cfg-count"></span>' +
            '<div class="cfg-table-wrap"><table class="table table-striped cfg-table"><thead><tr>' +
            // En-têtes de colonnes traduits.
            ["cfg_col_excl", "cfg_col_hf", "cfg_col_metric", "cfg_col_split", "cfg_col_ta", "cfg_col_label", "cfg_col_role", "cfg_col_techs", "cfg_col_rename",
             "cfg_col_sts"]
                .map(function (k) { return "<th>" + esc(t(k)) + "</th>"; }).join("") +
            '</tr></thead><tbody id="cfg-apps"></tbody></table></div></div>');
        // Section 3 : zone de texte du regroupement forcé TA -> technologie,
        // et rappel des technologies détectées.
        html.push('<div class="cfg-section" data-tab="doc"><h3>' + esc(t("cfg_s4_title")) + "</h3>" +
            '<p class="cfg-help">' + esc(t("cfg_s4_help")) + "</p>" +
            '<input type="text" id="cfg-label" class="cfg-input" value="' + esc(state.settings.source_label) + '"/></div>');
        // Section 4 : langue et thème par défaut des utilisateurs (« Auto » : langue / thème du compte Splunk).
        // Chaque utilisateur peut ensuite choisir les siens dans le menu latéral (profil CODEX).
        function sel(id, cur, opts) {
            return '<select id="' + id + '" class="cfg-select">' + opts.map(function (o) {
                return '<option value="' + o[0] + '"' + (o[0] === (cur || "auto") ? " selected" : "") + ">" + esc(t(o[1])) + "</option>";
            }).join("") + "</select>";
        }
        html.push('<div class="cfg-section" data-tab="general"><h3>' + esc(t("cfg_s5_title")) + "</h3>" +
            '<p class="cfg-help">' + esc(t("cfg_s5_help")) + "</p>" +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-lang">' + esc(t("cfg_default_lang")) + "</label>" +
            sel("cfg-lang", state.settings.default_lang, [["auto", "cfg_auto_lang"], ["fr", "cfg_lang_fr"], ["en", "cfg_lang_en"]]) + "</div>" +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-theme">' + esc(t("cfg_default_theme")) + "</label>" +
            sel("cfg-theme", state.settings.default_theme, [["auto", "cfg_auto_theme"], ["light", "nav_light"], ["dark", "nav_dark"]]) +
            "</div></div>");
        // Section 6 : source de la configuration documentée (apps locales ou instantanés des HF envoyés par
        // TA-codex sur les HF et indexeurs, dans un index) ; état des instantanés et synchronisation immédiate.
        var st = state.settings;
        html.push('<div class="cfg-section" data-tab="collect"><h3>' + esc(t("cfg_src_title")) + "</h3>" +
            '<p class="cfg-help">' + t("cfg_src_help") + "</p>" +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-src">' + esc(t("cfg_src_mode")) + "</label>" +
            sel("cfg-src", st.config_source || "auto", [["auto", "cfg_src_auto"], ["local", "cfg_src_local"], ["snapshot", "cfg_src_snapshot"]]) + "</div>" +
            '<div id="cfg-src-eff" class="cfg-muted"></div>' +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-sidx">' + esc(t("cfg_src_index")) + '</label><div><input type="text" id="cfg-sidx" class="cfg-input" value="' +
            esc(st.snapshot_index || "codex") + '"/><div class="cfg-muted">' + esc(t("cfg_src_index_help")) + "</div></div></div>" +
            '<details class="cfg-adv"><summary>' + esc(t("cfg_src_adv")) + "</summary>" +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-shosts">' + esc(t("cfg_src_hosts")) + '</label><div><input type="text" id="cfg-shosts" class="cfg-input" value="' +
            esc(st.snapshot_hosts || "*") + '"/><div class="cfg-muted">' + esc(t("cfg_src_hosts_help")) + "</div></div></div>" +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-sroles">' + esc(t("cfg_src_roles")) + '</label><input type="text" id="cfg-sroles" class="cfg-input" value="' +
            esc(st.snapshot_roles || "hf,idx") + '"/></div>' +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-swin">' + esc(t("cfg_src_window")) + '</label><input type="number" min="1" max="720" id="cfg-swin" class="cfg-input" value="' +
            esc(st.snapshot_window_h || "26") + '"/></div>' +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-sprio">' + esc(t("cfg_src_prio")) + "</label><div>" +
            sel("cfg-sprio", st.snapshot_priority || "local", [["local", "cfg_src_prio_local"], ["snapshot", "cfg_src_prio_snapshot"]]) +
            '<div class="cfg-muted">' + esc(t("cfg_src_prio_help")) + "</div></div></div>" +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-smerge">' + esc(t("cfg_src_merge")) + '</label><div><input type="checkbox" id="cfg-smerge"' +
            ((st.snapshot_merge_local || "1") === "1" ? " checked" : "") + '/> <span class="cfg-muted">' + esc(t("cfg_src_merge_help")) + "</span></div></div></details>" +
            '<div id="cfg-snap-status"></div>' +
            '<p><button class="btn" id="cfg-snap-sync">' + esc(t("cfg_src_sync")) + '</button> <span id="cfg-snap-msg" class="cfg-status"></span></p></div>');
        // Section 7 : fichiers analysés (moteur de l'app ; même liste proposée pour le TA ci-dessous).
        html.push('<div class="cfg-section" data-tab="collect"><h3>' + esc(t("cfg_files_title")) + "</h3>" +
            '<p class="cfg-help">' + esc(t("cfg_files_help")) + "</p>" +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-files">' + esc(t("cfg_files_label")) + '</label><div><input type="text" id="cfg-files" class="cfg-input" value="' +
            esc(st.analyzed_files == null ? "inputs.conf, props.conf, transforms.conf" : st.analyzed_files) + '"/>' +
            '<div class="cfg-muted">' + esc(t("cfg_files_cim")) + "</div></div></div>" +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-lookups">' + esc(t("cfg_files_lookups")) + '</label><input type="checkbox" id="cfg-lookups"' +
            ((st.analyze_lookups || "1") === "1" ? " checked" : "") + "/></div></div>");
        // Section 8 : journaux de l'app (exports GitLab et Confluence) : rotation par taille.
        html.push('<div class="cfg-section" data-tab="general"><h3>' + esc(t("cfg_log_title")) + "</h3>" +
            '<p class="cfg-help">' + esc(t("cfg_log_help")) + "</p>" +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-logsize">' + esc(t("cfg_log_size")) + '</label><input type="number" min="1" max="1024" id="cfg-logsize" class="cfg-input" value="' +
            esc(st.log_max_size_mb || "10") + '"/></div>' +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-logcount">' + esc(t("cfg_log_count")) + '</label><input type="number" min="1" max="100" id="cfg-logcount" class="cfg-input" value="' +
            esc(st.log_backup_count || "5") + '"/></div></div>');
        // Section 9 : exposition de l'API interne à d'autres clients que les écrans et la commande.
        html.push('<div class="cfg-section" data-tab="access"><h3>' + esc(t("cfg_api_title")) + "</h3>" +
            '<p class="cfg-help">' + esc(t("cfg_api_help")) + "</p>" +
            '<div class="gl-row"><label class="gl-lbl" for="cfg-api">' + esc(t("cfg_api_label")) + '</label><div><input type="checkbox" id="cfg-api"' +
            ((st.api_exposure || "0") === "1" ? " checked" : "") + '/> <span class="cfg-muted">' + esc(t("cfg_api_note")) + "</span></div></div></div>");
        // Section 10 : menu latéral par rôle (matrice remplie par renderMenu) et droits de chaque profil.
        html.push('<div class="cfg-section" id="cfg-menu-sec" data-tab="access"><h3>' + esc(t("cfg_menu_title")) + "</h3>" +
            '<p class="cfg-help">' + esc(t("cfg_menu_help")) + "</p>" +
            '<div class="cfg-table-wrap"><table class="table table-chrome cfg-table cfg-menu-table" id="cfg-menu"></table></div>' +
            (RG.admin ? '<div class="gl-row"><label class="gl-lbl" for="cfg-menu-role">' + esc(t("cfg_menu_add")) + "</label><div>" +
                '<input type="text" id="cfg-menu-role" class="cfg-input" placeholder="' + esc(t("cfg_menu_add_ph")) + '"/> ' +
                '<button class="btn" id="cfg-menu-addbtn">' + esc(t("cfg_menu_add_btn")) + '</button> <span id="cfg-menu-msg" class="cfg-status"></span>' +
                '<div class="cfg-muted">' + esc(t("cfg_menu_add_help")) + "</div></div></div>" : "") +
            '<p class="cfg-muted">' + esc(t("cfg_menu_note")) + "</p></div>");
        html.push(rightsHtml());
        // Bouton d'enregistrement et zone de message de résultat.
        html.push('<div class="cfg-actions"><button class="btn btn-primary" id="cfg-save">' + esc(t("cfg_save")) + "</button> " +
            '<span id="cfg-msg"></span></div>');
        // Insère tout le formulaire en une seule opération (remplace le contenu précédent, y compris
        // les anciens gestionnaires d'événements, recréés ci-dessous).
        $("#cfg-root").html(html.join(""));
        // Remplit le tableau des TA avec les cases cochées selon la configuration lue.
        renderApps(excl, hf, metric, split);
        renderMenu();
        // Sections enregistrées à part : fréquence de synchronisation (recherche planifiée) et génération du
        // fichier de configuration du TA (téléchargé, à déposer sur les HF ou dans le bundle du cluster manager).
        $("#cfg-root").append('<div id="cfg-sync" class="cfg-section" data-tab="collect"></div><div id="cfg-tagen" class="cfg-section" data-tab="collect"></div>');
        // Bouton d'enregistrement en bas de page (barre fixée au bas de l'écran), après toutes les sections.
        $("#cfg-root .cfg-actions").appendTo("#cfg-root");
        syncFreq();
        taGen();
        // Saisie dans le filtre (événement « input » = à chaque frappe) : mémorise le filtre en minuscules
        // puis redessine le tableau en conservant les cases cochées (visibles et masquées) via checked().
        $("#cfg-filter").on("input", function () {
            state.filter = $(this).val().toLowerCase();
            renderApps(checked("excl"), checked("hf"), checked("metric"), checked("split"));
        });
        // Clic sur « Enregistrer » : appelle save().
        $("#cfg-save").on("click", save);
        snapStatus();
        $("#cfg-snap-sync").on("click", function () {
            $("#cfg-snap-sync").prop("disabled", true);
            $("#cfg-snap-msg").removeClass("cfg-bad").text(t("cfg_src_syncing"));
            $.ajax({ url: url("/services/codex/snapshot_sync"), type: "POST", data: JSON.stringify({ force: 1, lang: I18N.lang }),
                contentType: "application/json", headers: headers(), dataType: "json" })
                .done(function (r) {
                    var m = r.meta || {};
                    $("#cfg-snap-msg").text(t("cfg_src_synced", m.events || 0, Object.keys(m.hosts || {}).length, m.duration || 0));
                    snapRender(r.status);
                })
                .fail(function (xhr) { $("#cfg-snap-msg").addClass("cfg-bad").text((xhr.responseJSON && xhr.responseJSON.error) || xhr.statusText); })
                .always(function () { $("#cfg-snap-sync").prop("disabled", false); });
        });
        // Matrice du menu : case cochée / décochée, ajout et retrait d'un rôle Splunk (administrateurs seulement).
        $("#cfg-menu").on("change", "input[data-col]", function () {
            var col = $(this).data("col"), view = $(this).data("view");
            var list = col === "datamgmt" || col === "user" ? state.menu[col] : state.menu.roles[col];
            var i = list.indexOf(view);
            if ($(this).is(":checked") && i < 0) { list.push(view); }
            if (!$(this).is(":checked") && i >= 0) { list.splice(i, 1); }
        });
        $("#cfg-menu").on("change", "input[data-tcol]", function () {
            var col = String($(this).data("tcol")), tab = $(this).attr("data-tab");
            var list = col === "datamgmt" ? state.tabs.datamgmt : (state.tabs.roles[col] = state.tabs.roles[col] || []);
            var i = list.indexOf(tab);
            if ($(this).is(":checked") && i < 0) { list.push(tab); }
            if (!$(this).is(":checked") && i >= 0) { list.splice(i, 1); }
        });
        $("#cfg-menu").on("click", ".cfg-menu-del", function () {
            delete state.tabs.roles[$(this).data("role")];
            delete state.menu.roles[$(this).data("role")];
            renderMenu();
        });
        $("#cfg-menu-addbtn").on("click", function () {
            var r = ($("#cfg-menu-role").val() || "").trim().toLowerCase();
            if (!/^[a-z0-9][a-z0-9_.-]{0,99}$/.test(r) || ["admin", "sc_admin", "codex_admin", "codex_datamgmt", "codex_user"].indexOf(r) >= 0) {
                $("#cfg-menu-msg").addClass("cfg-bad").text(t("cfg_menu_add_bad"));
                return;
            }
            $("#cfg-menu-msg").removeClass("cfg-bad").text("");
            if (!state.menu.roles[r]) { state.menu.roles[r] = []; }
            if (!state.tabs.roles[r]) { state.tabs.roles[r] = []; }
            $("#cfg-menu-role").val("");
            renderMenu();
        });
        lockForm();
        renderTabs();
        // Modification d'un champ : pastille « non enregistré » sur l'onglet de la section.
        $("#cfg-root").off(".dirty").on("input.dirty change.dirty", ".cfg-section[data-tab] input, .cfg-section[data-tab] select, .cfg-section[data-tab] textarea", function () {
            if (this.id === "cfg-filter" || $(this).closest("#cfg-sync, #cfg-tagen").length) { return; }
            markTab($(this).closest(".cfg-section").attr("data-tab"), "dirty", true);
        });
        // Saisie d'un nom de technologie : mémorisée aussitôt (y compris si la ligne est ensuite masquée par le filtre).
        $("#cfg-apps").on("input", "input[data-kind='tech']", function () {
            var app = $(this).data("app"), v = $(this).val().trim();
            if (v) { state.map[app] = v; } else { delete state.map[app]; }
        });
    }

    /** Nom d'index accepté par l'app (même règle que collector_conf.valid_index côté serveur). */
    function validIndex(v) {
        var reserved = ["_audit", "_internal", "_introspection", "_metrics", "_metrics_rollup", "_telemetry",
            "_thefishbucket", "_configtracker", "_dsappevent", "_dsclient", "_dsphonehome"];
        return /^[a-z0-9_][a-z0-9_-]{0,79}$/.test(v) && /[a-z0-9]/.test(v) && v.indexOf("kvstore") < 0 && reserved.indexOf(v) < 0;
    }

    /** Barre d'onglets : seulement les onglets ouverts au rôle ; onglet initial = celui de l'adresse (#exports…),
     *  sinon Documentation, sinon le premier ouvert. Aucun onglet ouvert : message à la place de la page. */
    function renderTabs() {
        var open = TABS.filter(function (x) { return OPEN.indexOf(x) >= 0; });
        if (!open.length) {
            $("#cfg-root").html('<div class="cfg-role-note">' + esc(t("cfg_tabs_none")) + "</div>");
            $("#gl-root, #cf-root").hide();
            return;
        }
        $("#cfg-tabs").html(open.map(function (x) {
            return '<button type="button" class="cfg-tab" role="tab" data-tab="' + x + '" id="cfg-tab-' + x + '">' + esc(t("cfg_tab_" + x)) +
                '<span class="cfg-tab-mark" aria-hidden="true"></span></button>';
        }).join("")).on("click", ".cfg-tab", function () { showTab($(this).attr("data-tab"), true); });
        // Sections d'onglets fermés au rôle : retirées de la page (pas seulement masquées).
        $("#cfg-root .cfg-section[data-tab]").filter(function () { return open.indexOf($(this).attr("data-tab")) < 0; }).remove();
        Object.keys(ALERTS).forEach(function (k) { markTab(k, "alert", ALERTS[k][0], ALERTS[k][1]); });
        var h = (window.location.hash || "").replace("#", "");
        var first = open.indexOf(h) >= 0 ? h : (CUR && open.indexOf(CUR) >= 0 ? CUR : (open.indexOf("doc") >= 0 ? "doc" : open[0]));
        // Adresse avec un onglet fermé au rôle : corrigée vers l'onglet affiché.
        showTab(first, !!h && h !== first);
    }

    /** Affiche un onglet : ses sections (et GitLab / Confluence pour Exports), barre d'enregistrement si l'onglet a
     *  des réglages modifiables par le rôle ; l'onglet est gardé dans l'adresse (#onglet). */
    function showTab(tab, push) {
        CUR = tab;
        $("#cfg-tabs .cfg-tab").each(function () {
            var on = $(this).attr("data-tab") === tab;
            $(this).toggleClass("is-active", on).attr("aria-selected", on ? "true" : "false");
        });
        $("#cfg-root .cfg-section[data-tab]").each(function () { $(this).toggle($(this).attr("data-tab") === tab); });
        $("#gl-root, #cf-root").toggle(tab === "exports");
        var canSave = RG.admin ? tab !== "exports" : (RG.curate && tab === "doc");
        $("#cfg-root .cfg-actions").toggle(canSave);
        if (push && window.history && window.history.replaceState) {
            window.history.replaceState(null, "", window.location.pathname + window.location.search + "#" + tab);
        }
    }

    /** Pastille sur un onglet : « dirty » (modifications non enregistrées) ou « alert » (point d'attention). */
    function markTab(tab, kind, on, title) {
        var $b = $("#cfg-tab-" + tab);
        $b.toggleClass("has-" + kind, !!on);
        if (kind === "alert") { ALERTS[tab] = [!!on, title]; $b.attr("title", on ? (title || "") : ""); }
        if (kind === "dirty") { $b.find(".cfg-tab-mark").attr("title", on ? t("cfg_tab_dirty") : ""); }
    }

    /** Point d'alerte sur l'onglet Exports : dernier export d'au moins une cible GitLab ou Confluence en échec. */
    function exportAlerts() {
        var failed = false, pending = 2;
        function check(r) {
            var seen = {};
            ((r && r.history) || []).forEach(function (e) {
                if (seen[e.target]) { return; }
                seen[e.target] = true;
                if (e.state === "error") { failed = true; }
            });
        }
        function done() { pending -= 1; if (!pending) { setTimeout(function () { markTab("exports", "alert", failed, t("cfg_tab_alert_exports")); }, 0); } }
        $.ajax({ url: url("/services/codex/gitlab_targets"), dataType: "json" }).done(check).always(done);
        $.ajax({ url: url("/services/codex/confluence_targets"), dataType: "json" }).done(check).always(done);
    }

    /** Matrice du menu latéral : une ligne par entrée (groupées par section), une colonne par profil puis par rôle
     *  Splunk supplémentaire. Administrateur : tout, non modifiable ; Utilisateur : jamais la Configuration. */
    function renderMenu() {
        var roles = Object.keys(state.menu.roles).sort();
        var ro = !RG.admin;
        var cols = [["admin", t("cfg_prof_admin"), "codex_admin"], ["datamgmt", t("cfg_prof_datamgmt"), "codex_datamgmt"],
            ["user", t("cfg_prof_user"), "codex_user"]];
        var h = ["<thead><tr><th>" + esc(t("cfg_menu_entry")) + "</th>"];
        cols.forEach(function (c) { h.push("<th>" + esc(c[1]) + '<div class="cfg-muted"><code>' + esc(c[2]) + "</code></div></th>"); });
        roles.forEach(function (r) {
            h.push("<th><code>" + esc(r) + "</code>" + (ro ? "" : ' <button class="btn cfg-menu-del" data-role="' + esc(r) + '" title="' +
                esc(t("cfg_menu_del")) + '">×</button>') + '<div class="cfg-muted">' + esc(t("cfg_menu_extra")) + "</div></th>");
        });
        h.push("</tr></thead><tbody>");
        MENU_SECTIONS.forEach(function (sec) {
            h.push('<tr><td class="cfg-menu-sec" colspan="' + (4 + roles.length) + '">' + esc(t(sec[0])) + "</td></tr>");
            sec[1].forEach(function (it) {
                var v = it[0];
                h.push("<tr><td>" + esc(t(it[1])) + "</td>");
                h.push('<td><input type="checkbox" checked disabled title="' + esc(t("cfg_menu_admin_all")) + '"/></td>');
                ["datamgmt", "user"].forEach(function (col) {
                    var never = col === "user" && v === "codex_config";
                    h.push('<td><input type="checkbox" data-col="' + col + '" data-view="' + v + '"' +
                        (!never && state.menu[col].indexOf(v) >= 0 ? " checked" : "") + (never || ro ? " disabled" : "") +
                        (never ? ' title="' + esc(t("cfg_menu_never")) + '"' : "") + "/></td>");
                });
                roles.forEach(function (r) {
                    h.push('<td><input type="checkbox" data-col="' + esc(r) + '" data-view="' + v + '"' +
                        (state.menu.roles[r].indexOf(v) >= 0 ? " checked" : "") + (ro ? " disabled" : "") + "/></td>");
                });
                h.push("</tr>");
            });
        });
        // Onglets de la page Configuration : Administrateur tous, Utilisateur jamais (page non ouverte).
        h.push('<tr><td class="cfg-menu-sec" colspan="' + (4 + roles.length) + '">' + esc(t("cfg_tabs_matrix")) + "</td></tr>");
        TABS.forEach(function (tab) {
            h.push("<tr><td>" + esc(t("cfg_tab_" + tab)) + "</td>");
            h.push('<td><input type="checkbox" checked disabled title="' + esc(t("cfg_menu_admin_all")) + '"/></td>');
            h.push('<td><input type="checkbox" data-tcol="datamgmt" data-tab="' + tab + '"' + (state.tabs.datamgmt.indexOf(tab) >= 0 ? " checked" : "") +
                (ro ? " disabled" : "") + "/></td>");
            h.push('<td><input type="checkbox" disabled title="' + esc(t("cfg_tabs_never")) + '"/></td>');
            roles.forEach(function (r) {
                h.push('<td><input type="checkbox" data-tcol="' + esc(r) + '" data-tab="' + tab + '"' +
                    ((state.tabs.roles[r] || []).indexOf(tab) >= 0 ? " checked" : "") + (ro ? " disabled" : "") + "/></td>");
            });
            h.push("</tr>");
        });
        h.push("</tbody>");
        $("#cfg-menu").html(h.join(""));
    }

    /** Tableau (informatif) des actions permises à chaque profil : elles viennent des capacités de authorize.conf. */
    function rightsHtml() {
        var Y = '<span class="cfg-yes" aria-label="✓">✓</span>', N = '<span class="cfg-no" aria-label="—">—</span>';
        var rows = [["cfg_r_view", 1, 1, 1], ["cfg_r_cfg_open", 1, 1, 0], ["cfg_r_curate", 1, 1, 0], ["cfg_r_cfg_all", 1, 0, 0],
            ["cfg_r_export", 1, 1, 0], ["cfg_r_targets", 1, 0, 0], ["cfg_r_edit", 1, 0, 0]];
        return '<div class="cfg-section" data-tab="access"><h3>' + esc(t("cfg_rights_title")) + '</h3><p class="cfg-help">' + esc(t("cfg_rights_help")) + "</p>" +
            '<table class="table table-chrome cfg-table cfg-rights-table"><thead><tr><th></th><th>' + esc(t("cfg_prof_admin")) + "</th><th>" +
            esc(t("cfg_prof_datamgmt")) + "</th><th>" + esc(t("cfg_prof_user")) + "</th></tr></thead><tbody>" +
            rows.map(function (r) {
                return "<tr><td>" + esc(t(r[0])) + "</td><td>" + (r[1] ? Y : N) + "</td><td>" + (r[2] ? Y : N) + "</td><td>" + (r[3] ? Y : N) + "</td></tr>";
            }).join("") + "</tbody></table></div>";
    }

    /** Profil non administrateur : champs non modifiables désactivés (Data management garde la lookup, le
     *  regroupement et le nom affiché dans les exports), actions d'administration retirées. */
    function lockForm() {
        if (RG.admin) { return; }
        var keep = RG.curate ? "#cfg-relay, #cfg-label, #cfg-filter, input[data-kind='tech']" : "#cfg-filter";
        $("#cfg-root .cfg-section").find("input, select, textarea").not(keep).prop("disabled", true);
        $("#cfg-root .cfg-section").each(function () {
            if (!$(this).find("input, select, textarea").not(":disabled").not("#cfg-filter").length) { $(this).addClass("cfg-locked"); }
        });
        $("#cfg-snap-sync, #cfg-menu-addbtn").remove();
        if (!RG.curate) { $("#cfg-root .cfg-actions").remove(); }
    }

    /**
     * Liste les TA cochés pour une colonne, y compris ceux masqués par le filtre.
     * @param {string} kind - « excl » (colonne Exclure), « hf » (HF seulement), « metric » (TA métrique) ou
     *        « split » (Par source).
     * @returns {string[]} noms des TA cochés.
     */
    function checked(kind) {
        var out = [];
        // Cases cochées visibles de la colonne : le nom du TA est lu dans l'attribut data-app.
        $("#cfg-apps input[data-kind='" + kind + "']:checked").each(function () { out.push($(this).data("app")); });
        // conserver les cases des lignes masquées par le filtre
        // (state.excl_hidden, state.hf_hidden ou state.metric_hidden, alimentés par renderApps ; sans doublon).
        (state[kind + "_hidden"] || []).forEach(function (a) { if (out.indexOf(a) < 0) { out.push(a); } });
        return out;
    }

    /**
     * Cellule « Par source » d'un TA : case proposée seulement pour un TA candidat (ou déjà coché), avec les
     * sourcetypes concernés et leur nombre de sources (détail dans l'infobulle).
     * @param {string} app - nom du TA.
     * @param {boolean} on - case cochée.
     * @returns {string} cellule HTML.
     */
    function splitCell(app, on) {
        var sug = state.split_suggest[app] || {};
        var sts = Object.keys(sug).sort();
        if (!sts.length && !on) { return '<td class="cfg-muted">—</td>'; }
        var tip = sts.map(function (st) { return st + " : " + sug[st].join(", "); }).join("\n");
        return '<td><input type="checkbox" data-kind="split" data-app="' + esc(app) + '"' + (on ? " checked" : "") + "/>" +
            (sts.length ? ' <span class="cfg-muted cfg-suggest" title="' + esc(tip) + '">' +
                esc(sts.map(function (st) { return t("cfg_split_n", st, sug[st].length); }).join(", ")) + "</span>" : "") + "</td>";
    }

    /**
     * Remplit le corps du tableau des TA (#cfg-apps) en appliquant le filtre courant.
     * @param {string[]} excl - TA à afficher cochés dans « Exclure ».
     * @param {string[]} hf - TA à afficher cochés dans « HF seulement ».
     * @param {string[]} metric - TA à afficher cochés dans « TA métrique ».
     * @param {string[]} split - TA à afficher cochés dans « Par source ».
     */
    function renderApps(excl, hf, metric, split) {
        metric = metric || [];
        split = split || [];
        // Lignes HTML du tableau.
        var rows = [];
        // TA cochés mais masqués par le filtre, à conserver pour l'enregistrement.
        var hiddenExcl = [], hiddenHf = [], hiddenMetric = [], hiddenSplit = [];
        // Nombre de lignes affichées (pour le compteur).
        var shown = 0;
        state.apps.forEach(function (a) {
            // Texte de recherche : nom, libellé et technologies du TA, en minuscules.
            var txt = (a.name + " " + a.label + " " + (a.techs || []).join(" ")).toLowerCase();
            // Visible si aucun filtre ou si le filtre apparaît dans ce texte.
            var visible = !state.filter || txt.indexOf(state.filter) >= 0;
            if (!visible) {
                // Ligne masquée : on retient ses cases cochées pour ne pas les perdre.
                if (excl.indexOf(a.name) >= 0) { hiddenExcl.push(a.name); }
                if (hf.indexOf(a.name) >= 0) { hiddenHf.push(a.name); }
                if (metric.indexOf(a.name) >= 0) { hiddenMetric.push(a.name); }
                if (split.indexOf(a.name) >= 0) { hiddenSplit.push(a.name); }
                // Passe au TA suivant (return dans forEach = « continue »).
                return;
            }
            shown += 1;
            // Ligne du tableau ; toutes les valeurs textuelles sont échappées par esc().
            rows.push("<tr>" +
                // Case « Exclure » : data-kind identifie la colonne, data-app le TA (lus par checked()).
                '<td><input type="checkbox" data-kind="excl" data-app="' + esc(a.name) + '"' +
                (excl.indexOf(a.name) >= 0 ? " checked" : "") + "/></td>" +
                // Case « HF seulement ».
                '<td><input type="checkbox" data-kind="hf" data-app="' + esc(a.name) + '"' +
                (hf.indexOf(a.name) >= 0 ? " checked" : "") + "/></td>" +
                // Case « TA métrique » : ses sourcetypes de métriques sont documentés dans le menu « TA métriques ».
                // Suggestion de la détection (index metric, METRIC-SCHEMA-TRANSFORMS, metric_name/_value indexés…)
                // affichée sous la case tant qu'elle n'est pas cochée ; le détail est dans l'infobulle.
                '<td><input type="checkbox" data-kind="metric" data-app="' + esc(a.name) + '"' +
                (metric.indexOf(a.name) >= 0 ? " checked" : "") + "/>" +
                (state.suggest[a.name] && metric.indexOf(a.name) < 0 ? ' <span class="cfg-warn cfg-suggest" title="' +
                    esc(state.suggest[a.name].join("\n")) + '">' + esc(t("cfg_metric_suggested")) + "</span>" : "") + "</td>" +
                // Case « Par source » : proposée seulement pour un TA dont un sourcetype a plusieurs stanzas
                // [source::<valeur fixe>] ; sous la case, les sourcetypes concernés (sources dans l'infobulle).
                splitCell(a.name, split.indexOf(a.name) >= 0) +
                // Nom du TA ; mention si le serveur l'exclut déjà par un motif interne sans qu'il soit coché.
                "<td><code>" + esc(a.name) + "</code>" + (a.excluded && excl.indexOf(a.name) < 0 ?
                    ' <span class="cfg-muted">' + esc(t("cfg_excluded_internal")) + "</span>" : "") + "</td>" +
                // Libellé, rôle, technologies et nombre de sourcetypes du TA.
                "<td>" + esc(a.label) + "</td><td>" + esc(a.role) + "</td><td>" + esc((a.techs || []).join(", ")) +
                // Champ de renommage : vide = détection automatique ; un nom = technologie forcée pour ce TA
                // (même nom sur plusieurs TA = regroupement). Le nom détecté est proposé en indication.
                '</td><td><input type="text" class="cfg-input cfg-tech" data-kind="tech" data-app="' + esc(a.name) +
                '" value="' + esc(state.map[a.name] || "") + '" placeholder="' +
                esc((a.techs || []).join(", ") || t("cfg_rename_ph")) + '"/></td>' +
                "<td>" + a.n_sourcetypes + "</td></tr>");
        });
        // Mémorise les cases masquées (lues par checked() lors du prochain filtrage ou de l'enregistrement).
        state.excl_hidden = hiddenExcl;
        state.hf_hidden = hiddenHf;
        state.metric_hidden = hiddenMetric;
        state.split_hidden = hiddenSplit;
        // Remplace le contenu du tableau et met à jour le compteur « affichées / total ».
        $("#cfg-apps").html(rows.join(""));
        $("#cfg-count").text(t("cfg_count", shown, state.apps.length));
    }

    /**
     * Lit la configuration et l'analyse courantes, puis construit le formulaire.
     */
    function load() {
        // Appel REST GET /services/codex/settings (endpoint de l'app) : paramètres, TA, état de la lookup ;
        // lang = langue de l'utilisateur (rôles des TA et noms produits par le moteur dans cette langue).
        $.ajax({ url: url("/services/codex/settings?lang=" + encodeURIComponent(I18N.lang)), headers: headers(), dataType: "json" })
            // Succès : render() reçoit directement la réponse JSON décodée.
            .done(render)
            // Échec : message d'erreur (JSON du serveur ou statut HTTP) à la place du formulaire.
            .fail(function (xhr) {
                $("#cfg-root").html('<p class="cfg-bad">' +
                    esc(t("cfg_read_error", (xhr.responseJSON && xhr.responseJSON.error) || xhr.statusText)) + "</p>");
            });
    }

    var FREQS = [["*/15 * * * *", "cfg_f_m15"], ["53 * * * *", "cfg_f_h1"], ["17 */6 * * *", "cfg_f_h6"],
        ["17 */12 * * *", "cfg_f_h12"], ["17 3 * * *", "cfg_f_h24"]];
    var SYNC = "/servicesNS/nobody/codex/saved/searches/codex_snapshot_sync";

    /** Fréquence de synchronisation des instantanés : cron de la recherche planifiée codex_snapshot_sync
     *  (API native saved/searches ; écriture réservée aux administrateurs de l'app). */
    function syncFreq() {
        $.ajax({ url: url(SYNC), headers: headers(), dataType: "json" }).done(function (r) {
            var c = (r.entry && r.entry[0] && r.entry[0].content) || {}, cur = c.cron_schedule || "17 * * * *";
            var known = FREQS.some(function (f) { return f[0] === cur; });
            var opts = FREQS.map(function (f) {
                return '<option value="' + esc(f[0]) + '"' + (f[0] === cur ? " selected" : "") + ">" + esc(t(f[1])) + "</option>";
            }).join("") + (known ? "" : '<option value="' + esc(cur) + '" selected>' + esc(cur) + "</option>");
            $("#cfg-sync").html("<h3>" + esc(t("cfg_sync_title")) + '</h3><p class="cfg-help">' + esc(t("cfg_sync_help")) + "</p>" +
                '<div class="gl-row"><label class="gl-lbl" for="cfg-syncf">' + esc(t("cfg_sync_freq")) + '</label><select id="cfg-syncf" class="cfg-select">' +
                opts + '</select> <label><input type="checkbox" id="cfg-syncon"' + (c.is_scheduled === false || c.is_scheduled === "0" ? "" : " checked") +
                "/> " + esc(t("cfg_sync_on")) + '</label> <button class="btn" id="cfg-syncsave">' + esc(t("cfg_sync_save")) +
                '</button> <span id="cfg-syncmsg" class="cfg-status"></span></div>');
            if (!RG.admin) {
                $("#cfg-syncf, #cfg-syncon").prop("disabled", true);
                $("#cfg-syncsave").remove();
                $("#cfg-sync").addClass("cfg-locked");
            }
            $("#cfg-syncsave").on("click", function () {
                $("#cfg-syncmsg").removeClass("cfg-bad").text(t("cfg_saving"));
                $.ajax({ url: url(SYNC), type: "POST", headers: headers(), dataType: "json",
                    data: { cron_schedule: $("#cfg-syncf").val(), is_scheduled: $("#cfg-syncon").is(":checked") ? "1" : "0" } })
                    .done(function () { $("#cfg-syncmsg").text(t("cfg_saved")); })
                    .fail(function (xhr) { $("#cfg-syncmsg").addClass("cfg-bad").text(t("cfg_save_error", xhr.statusText)); });
            });
        }).fail(function () { $("#cfg-sync").remove(); });
    }

    var INTERVALS = [["900", "cfg_f_m15"], ["3600", "cfg_f_h1"], ["21600", "cfg_f_h6"], ["43200", "cfg_f_h12"], ["86400", "cfg_f_h24"]];

    /** Génération de la configuration du TA (local/codex_collector.conf et local/inputs.conf), à déposer
     *  sur les HF (si l'écran du TA n'est pas utilisé) ou dans etc/manager-apps/TA-codex/local/
     *  du cluster manager (indexeurs). Rien n'est écrit sur le serveur : fichiers produits dans le navigateur. */
    function taGen() {
        var st = state.settings;
        $("#cfg-tagen").html("<h3>" + esc(t("cfg_ta_title")) + '</h3><p class="cfg-help">' + esc(t("cfg_ta_help")) + "</p>" +
            '<div class="gl-row"><label class="gl-lbl" for="tg-interval">' + esc(t("cfg_ta_interval")) + '</label><select id="tg-interval" class="cfg-select">' +
            INTERVALS.map(function (f) { return '<option value="' + f[0] + '"' + (f[0] === "3600" ? " selected" : "") + ">" + esc(t(f[1])) + "</option>"; }).join("") + "</select></div>" +
            '<div class="gl-row"><label class="gl-lbl" for="tg-full">' + esc(t("cfg_ta_full")) + '</label><input type="number" min="1" id="tg-full" class="cfg-input" value="24"/></div>' +
            '<div class="gl-row"><label class="gl-lbl" for="tg-group">' + esc(t("cfg_ta_group")) + '</label><input type="text" id="tg-group" class="cfg-input" value=""/></div>' +
            '<div class="gl-row"><label class="gl-lbl" for="tg-peer">' + esc(t("cfg_ta_peer")) + '</label><input type="text" id="tg-peer" class="cfg-input" value=""/></div>' +
            '<p><button class="btn" id="tg-conf">' + esc(t("cfg_ta_dl_conf")) + '</button> <button class="btn" id="tg-inputs">' + esc(t("cfg_ta_dl_inputs")) +
            '</button></p><pre id="tg-preview" class="cfg-pre"></pre>');
        function confText() {
            return "# " + t("cfg_ta_c1") + "\n# " + t("cfg_ta_c2") + "\n" +
                "[collector]\nanalyzed_files = " + ($("#cfg-files").val() || "").trim() + "\nlookups = " + ($("#cfg-lookups").is(":checked") ? "1" : "0") +
                "\nfull_every_hours = " + (parseInt($("#tg-full").val(), 10) || 24) + "\ngroup = " + ($("#tg-group").val() || "").trim() +
                "\npeer_content_hosts = " + ($("#tg-peer").val() || "").trim() +
                "\n\n[logging]\nmax_size_mb = " + (parseInt($("#cfg-logsize").val(), 10) || 10) + "\nbackup_count = " + (parseInt($("#cfg-logcount").val(), 10) || 5) + "\n";
        }
        function inputsText() {
            return "# " + t("cfg_ta_c3") + "\n" +
                "[codex_collector://main]\nindex = " + (($("#cfg-sidx").val() || "").trim() || st.snapshot_index || "codex") +
                "\ninterval = " + $("#tg-interval").val() + "\ndisabled = 0\n";
        }
        function download(name, text) {
            var a = document.createElement("a");
            a.href = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
            a.download = name;
            document.body.appendChild(a);
            a.click();
            setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 500);
        }
        function preview() { $("#tg-preview").text(confText() + "\n" + inputsText()); }
        $("#cfg-root").on("input change", "#cfg-files, #cfg-lookups, #cfg-sidx, #cfg-logsize, #cfg-logcount, #tg-interval, #tg-full, #tg-group, #tg-peer", preview);
        $("#tg-conf").on("click", function () { download("codex_collector.conf", confText()); });
        $("#tg-inputs").on("click", function () { download("inputs.conf", inputsText()); });
        preview();
    }

    /** État des instantanés de configuration (hôtes, âge, fichiers) : route /snapshot_status. */
    function snapStatus() {
        $.ajax({ url: url("/services/codex/snapshot_status") + "&lang=" + I18N.lang, dataType: "json" })
            .done(snapRender)
            .fail(function () { $("#cfg-snap-status").html('<p class="cfg-muted">' + esc(t("cfg_src_nostatus")) + "</p>"); });
    }

    function snapRender(r) {
        var rows = (r && r.hosts) || [], m = (r && r.meta) || null, pa = (r && r.params) || {}, nd = (r && r.node) || {};
        // Rôle détecté de cette instance et source effectivement utilisée (« auto » résolu).
        $("#cfg-src-eff").html(esc(t("cfg_src_eff", nd.role || "?", t(pa.source === "snapshot" ? "cfg_src_snapshot" : "cfg_src_local"),
            t("cfg_src_" + (pa.configured || "auto")))));
        if (!rows.length) {
            // Instance autonome (ou source forcée « local ») : l'absence d'instantané est normale.
            var alone = nd.role === "aio" || pa.configured === "local";
            $("#cfg-snap-status").html('<p class="' + (alone ? "cfg-muted" : "cfg-warn") + '">' + esc(t(alone ? "cfg_src_none_local" : "cfg_src_none")) + "</p>");
            return;
        }
        var h = ['<p class="cfg-muted">' + esc(t("cfg_src_meta", m && m.synced_at ? new Date(m.synced_at * 1000).toLocaleString() : "—",
            (m && m.index) || "", (m && m.generation) || "")) + "</p>",
            '<div class="cfg-table-wrap"><table class="table table-chrome cfg-table"><thead><tr>' +
            ["cfg_src_c_host", "cfg_src_c_role", "cfg_src_c_group", "cfg_src_c_age", "cfg_src_c_files", "cfg_src_c_hfonly", "cfg_src_c_local", "cfg_src_c_shared", "cfg_src_c_missing", "cfg_src_c_btool", "cfg_src_c_used"]
                .map(function (k) { return "<th>" + esc(t(k)) + "</th>"; }).join("") + "</tr></thead><tbody>"];
        rows.forEach(function (x) {
            var old = x.stale || (x.age_h !== null && x.age_h > ((r.params && r.params.window_h) || 26));
            var inst = x.instance || {};
            h.push("<tr><td><b>" + esc(x.host) + "</b>" + (inst.codex_version ? '<div class="cfg-muted">CODEX ' + esc(inst.codex_version) +
                " · " + esc(t("cfg_src_fmt", x.format || 1)) + "</div>" : '<div class="cfg-muted">' + esc(t("cfg_src_fmt", x.format || 1)) + "</div>") +
                "</td><td>" + esc(x.role) + ((inst.profile || []).length ? '<div class="cfg-muted">' + esc(inst.profile.join(", ")) + "</div>" : "") +
                "</td><td>" + esc(x.group || "") + '</td><td class="' + (old ? "cfg-bad" : "cfg-ok") + '">' +
                esc(x.age_h === null ? "?" : t("cfg_src_age", x.age_h)) + (x.stale ? " · " + esc(t("cfg_src_stale")) : "") + "</td><td>" + esc(x.files) +
                '</td><td title="' + esc((x.hf_only || []).join("\n")) + '"><b>' + esc((x.hf_only || []).length) + "</b></td><td>" +
                esc(x.also_local || 0) +
                '</td><td title="' + esc((x.shared || []).join("\n")) + '">' + esc((x.shared || []).length) +
                "</td><td" + (x.missing ? ' class="cfg-warn" title="' + esc((x.missing_sample || []).join("\n")) + '"' : "") + ">" + esc(x.missing || 0) +
                "</td><td>" + (x.btool ? "✓" : "—") + "</td><td>" + (x.used ? '<span class="cfg-ok">✓</span>' : "—") + "</td></tr>");
        });
        h.push("</tbody></table></div>");
        // Dérives entre instances jumelles (même groupe) : fichiers différents ou absents sur certaines.
        var dr = (r && r.drift) || [];
        // Point d'alerte sur l'onglet Collecte : instantané plus vieux que la fenêtre relue, ou dérive détectée.
        markTab("collect", "alert", dr.length > 0 || rows.some(function (x) {
            return x.stale || (x.age_h !== null && x.age_h > ((r.params && r.params.window_h) || 26));
        }), t("cfg_tab_alert_collect"));
        if (dr.length) {
            h.push('<details><summary class="cfg-warn">' + esc(t("cfg_src_drift", dr.length)) + '</summary><div class="cfg-table-wrap">' +
                '<table class="table table-chrome cfg-table"><thead><tr><th>' + [t("cfg_src_c_group"), "App", t("cfg_src_d_file"), t("cfg_src_d_variants")].map(esc).join("</th><th>") +
                "</th></tr></thead><tbody>" + dr.slice(0, 200).map(function (d) {
                    return "<tr><td>" + esc(d.group) + "</td><td>" + esc((d.root !== "apps" ? d.root + ":" : "") + d.app) + "</td><td><code>" + esc(d.path) +
                        "</code></td><td>" + d.variants.map(function (v) { return "<code>" + esc(v.sem) + "</code> " + esc(v.hosts.join(", ")); }).join("<br>") +
                        (d.missing_on.length ? '<br><span class="cfg-warn">' + esc(t("cfg_src_d_absent", d.missing_on.join(", "))) + "</span>" : "") + "</td></tr>";
                }).join("") + "</tbody></table></div></details>");
        } else if (rows.length > 1) {
            h.push('<p class="cfg-ok">' + esc(t("cfg_src_nodrift")) + "</p>");
        }
        // Détail : TA propres aux HF (documentés depuis l'instantané) par hôte.
        rows.forEach(function (x) {
            if ((x.hf_only || []).length) {
                h.push('<details><summary class="cfg-help">' + esc(t("cfg_src_hfonly_list", x.host, x.hf_only.length)) +
                    '</summary><p class="cfg-help"><code>' + x.hf_only.map(esc).join("</code> <code>") + "</code></p></details>");
            }
        });
        $("#cfg-snap-status").html(h.join(""));
    }

    /**
     * Enregistre les valeurs du formulaire dans codex_settings.conf (stanza [settings]) via l'API REST conf.
     */
    function save() {
        // Corps de la requête : un champ par clé de la stanza ; les listes sont jointes par des virgules.
        var body = {
            relay_lookup: $("#cfg-relay").val().trim(),
            exclude_list: checked("excl").join(","),
            hf_only_list: checked("hf").join(","),
            metric_list: checked("metric").join(","),
            source_split_list: checked("split").join(","),
            // Associations TA -> technologie saisies dans le tableau (y compris pour des TA non affichés).
            mapping_list: Object.keys(state.map).sort().map(function (k) { return k + "=" + state.map[k]; }).join(";"),
            source_label: $("#cfg-label").val().trim(),
            default_lang: $("#cfg-lang").val() || "auto",
            default_theme: $("#cfg-theme").val() || "auto",
            config_source: $("#cfg-src").val() || "auto",
            snapshot_index: $("#cfg-sidx").val().trim() || "codex",
            analyzed_files: $("#cfg-files").val().trim(),
            analyze_lookups: $("#cfg-lookups").is(":checked") ? "1" : "0",
            log_max_size_mb: String(Math.max(1, parseInt($("#cfg-logsize").val(), 10) || 10)),
            log_backup_count: String(Math.max(1, parseInt($("#cfg-logcount").val(), 10) || 5)),
            api_exposure: $("#cfg-api").is(":checked") ? "1" : "0",
            snapshot_hosts: $("#cfg-shosts").val().trim() || "*",
            snapshot_roles: $("#cfg-sroles").val().trim() || "hf",
            snapshot_window_h: $("#cfg-swin").val() || "26",
            snapshot_merge_local: $("#cfg-smerge").is(":checked") ? "1" : "0",
            snapshot_priority: $("#cfg-sprio").val() || "local",
            // Menu latéral par rôle (matrice).
            menu_datamgmt: state.menu.datamgmt.join(","),
            menu_user: state.menu.user.filter(function (v) { return v !== "codex_config"; }).join(","),
            menu_roles: Object.keys(state.menu.roles).sort().map(function (r) { return r + "=" + state.menu.roles[r].join("|"); }).join(";"),
            // Onglets de la page Configuration par rôle (matrice, partie basse).
            tabs_datamgmt: TABS.filter(function (x) { return state.tabs.datamgmt.indexOf(x) >= 0; }).join(","),
            tabs_roles: Object.keys(state.tabs.roles).sort().map(function (r) {
                return r + "=" + TABS.filter(function (x) { return state.tabs.roles[r].indexOf(x) >= 0; }).join("|"); }).join(";")
        };
        // Data management : seulement la lookup des relais, le regroupement des TA et le nom affiché dans les exports.
        if (!RG.admin) {
            body = { relay_lookup: body.relay_lookup, mapping_list: body.mapping_list, source_label: body.source_label };
        }
        // Nom d'index : minuscules, chiffres, « _ » et « - », sans « - » en tête (« _ » accepté), ni index interne de Splunk.
        if (RG.admin && !validIndex(body.snapshot_index)) {
            $("#cfg-msg").addClass("cfg-bad").text(t("cfg_src_index_bad"));
            return;
        }
        // Retire un éventuel style d'erreur précédent et signale l'enregistrement en cours.
        $("#cfg-msg").removeClass("cfg-bad").text(t("cfg_saving"));
        // Appel REST POST /services/codex/settings_save (handler de l'app) : le serveur contrôle le profil (toutes
        // les clés pour un administrateur, trois pour Data management) et les valeurs, puis écrit
        // local/codex_settings.conf par l'API conf de splunkd (répliquée en SHC).
        $.ajax({
            url: url("/services/codex/settings_save"),
            type: "POST",
            contentType: "application/json",
            data: JSON.stringify({ settings: body, lang: I18N.lang }),
            // Clé anti-CSRF obligatoire pour ce POST.
            headers: headers(),
            dataType: "json"
        }).done(function () {
            $("#cfg-msg").text(t("cfg_saved"));
            // Relit après 600 ms, laissant à splunkd le temps de prendre en compte la nouvelle configuration.
            setTimeout(load, 600);
        }).fail(function (xhr) {
            // Message du handler ({ error }) ou de splunkd ({ messages: [{ text }] }), à défaut statut HTTP.
            var j = xhr.responseJSON || {};
            var m = j.error || (j.messages && j.messages[0] && j.messages[0].text) || xhr.statusText;
            $("#cfg-msg").addClass("cfg-bad").text(t("cfg_save_error", m));
        });
    }

    // Lecture initiale au chargement du tableau de bord.
    load();
});
