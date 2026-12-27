/* TA-codex — écran de configuration du collecteur.
 * Aucun point d'accès propre au TA : lecture et écriture par les API natives de Splunk, relayées par Splunk Web
 *  - configs/conf-codex_collector/{collector,logging} -> local/codex_collector.conf ;
 *  - data/inputs/codex_collector/main                -> index, fréquence (interval), activation.
 * Réservé aux administrateurs de l'app (rôle codex_admin, admin, sc_admin) : les droits d'écriture du TA
 * (metadata/default.meta) l'imposent côté serveur ; l'écran le vérifie aussi (authentication/current-context). */
require(["jquery", "splunk.util", "splunkjs/mvc/simplexml/ready!"], function ($, splunkUtil) {
    "use strict";
    var APP = "TA-codex";
    var EN = /^\/?en(-|\/|$)/i.test(window.location.pathname.replace(/^\/+/, "")) ||
        !/^\/?fr/i.test(window.location.pathname.replace(/^\/+/, ""));
    var T = {
        title: ["Configuration du collecteur", "Collector settings"],
        intro: ["Le collecteur envoie, à la fréquence choisie, un instantané des fichiers analysés de cette instance dans l'index interne de l'app (secrets masqués). L'app codex, sur les search heads, le relit.",
                "At the chosen frequency, the collector sends a snapshot of this instance's analysed files to the app's internal index (secrets masked). The codex app, on the search heads, reads it back."],
        s_collect: ["Collecte", "Collection"],
        enabled: ["Collecte active", "Collection enabled"],
        index: ["Index de destination", "Destination index"],
        index_h: ["Index réservé à l'app (codex par défaut). Minuscules, chiffres, « _ » et « - », sans « - » en tête ; un nom commençant par « _ » est accepté (index interne, à créer par indexes.conf). L'index doit exister sur les indexeurs.",
                  "Index reserved to the app (codex by default). Lowercase, digits, \"_\" and \"-\", not starting with \"-\"; a name starting with \"_\" is accepted (internal index, created with indexes.conf). The index must exist on the indexers."],
        interval: ["Fréquence de collecte", "Collection frequency"],
        full: ["Envoi complet toutes les (heures)", "Full send every (hours)"],
        full_h: ["Entre deux envois complets, seuls les fichiers modifiés sont envoyés.", "Between two full sends, only changed files are sent."],
        s_files: ["Fichiers analysés", "Analysed files"],
        files: ["Fichiers de configuration", "Configuration files"],
        files_h: ["Séparés par des virgules. app.conf et les métadonnées sont toujours envoyés. Ajouter eventtypes.conf, tags.conf (couverture CIM) ou macros.conf (gouvernance) au besoin. Vide : tous les .conf.",
                  "Comma-separated. app.conf and metadata are always sent. Add eventtypes.conf, tags.conf (CIM coverage) or macros.conf (governance) if needed. Empty: all .conf files."],
        lookups: ["Lookups : nom, taille et colonnes (jamais le contenu)", "Lookups: name, size and columns (never the content)"],
        s_filters: ["Filtres et masquage", "Filters and masking"],
        exclude_apps: ["Apps exclues (regex)", "Excluded apps (regex)"],
        exclude_files: ["Fichiers exclus (regex)", "Excluded files (regex)"],
        mask_keys: ["Clés masquées (regex, vide = défaut)", "Masked keys (regex, empty = default)"],
        max_file_kb: ["Taille maximale d'un fichier (Ko)", "Maximum file size (KB)"],
        group: ["Groupe (détection des dérives)", "Group (drift detection)"],
        group_h: ["Même valeur sur des instances jumelles (ex. hf_pool pour les deux HF actif/passif).", "Same value on twin instances (e.g. hf_pool for both active/passive HFs)."],
        s_log: ["Journal (rotation)", "Log (rotation)"],
        log_size: ["Taille maximale d'un fichier (Mo)", "Maximum file size (MB)"],
        log_count: ["Nombre de fichiers conservés", "Files kept"],
        log_level: ["Niveau", "Level"],
        log_h: ["var/log/splunk/codex_collector.log, indexé dans _internal.", "var/log/splunk/codex_collector.log, indexed in _internal."],
        save: ["Enregistrer", "Save"], saving: ["Enregistrement…", "Saving…"],
        saved: ["Enregistré. Prise en compte au prochain passage du collecteur.", "Saved. Applied at the collector's next run."],
        err: ["Erreur : %s", "Error: %s"],
        bad_index: ["Nom d'index invalide : minuscules, chiffres, « _ » et « - », sans « - » en tête, ni index interne de Splunk.",
                    "Invalid index name: lowercase, digits, \"_\" and \"-\", not starting with \"-\", and not a Splunk internal index."],
        bad_num: ["Valeur numérique invalide : %s", "Invalid number: %s"],
        noadmin: ["Configuration réservée aux administrateurs de l'app (rôle codex_admin).", "Settings reserved to the app administrators (codex_admin role)."],
        journal: ["Voir le journal du collecteur", "View the collector log"],
        m15: ["15 minutes", "15 minutes"], h1: ["1 heure", "1 hour"], h6: ["6 heures", "6 hours"],
        h12: ["12 heures", "12 hours"], h24: ["24 heures", "24 hours"], m30: ["30 minutes", "30 minutes"]
    };
    function t(k) {
        var v = (T[k] || [k, k])[EN ? 1 : 0];
        for (var i = 1; i < arguments.length; i++) { v = v.replace("%s", arguments[i]); }
        return v;
    }
    function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return "&#" + c.charCodeAt(0) + ";"; }); }
    function url(path) {
        return splunkUtil.make_url("/splunkd/__raw" + path) + (path.indexOf("?") < 0 ? "?" : "&") + "output_mode=json";
    }
    function headers() { return { "X-Splunk-Form-Key": splunkUtil.getFormKey(), "X-Requested-With": "XMLHttpRequest" }; }
    var CONF = "/servicesNS/nobody/" + APP + "/configs/conf-codex_collector/";
    var INPUT = "/servicesNS/nobody/" + APP + "/data/inputs/codex_collector/main";
    var INTERVALS = [["900", "m15"], ["1800", "m30"], ["3600", "h1"], ["21600", "h6"], ["43200", "h12"], ["86400", "h24"]];

    function content(r) { return (r && r.entry && r.entry[0] && r.entry[0].content) || {}; }

    function row(label, field, help) {
        return '<div class="ta-row"><label>' + esc(label) + "</label><div>" + field +
            (help ? '<div class="ta-help">' + esc(help) + "</div>" : "") + "</div></div>";
    }
    function input(id, v, size) { return '<input type="text" id="' + id + '" value="' + esc(v) + '" size="' + (size || 40) + '">'; }

    function render(c, l, inp, admin) {
        var iv = String(inp.interval || "3600"), known = INTERVALS.some(function (x) { return x[0] === iv; });
        var sel = '<select id="ta-interval">' + INTERVALS.map(function (x) {
            return '<option value="' + x[0] + '"' + (x[0] === iv ? " selected" : "") + ">" + esc(t(x[1])) + "</option>";
        }).join("") + (known ? "" : '<option value="' + esc(iv) + '" selected>' + esc(iv) + "</option>") + "</select>";
        var lv = String(l.level || "INFO");
        var h = '<h2 class="ta-title">' + esc(t("title")) + "</h2><p class=\"ta-intro\">" + esc(t("intro")) + "</p>";
        if (!admin) { h += '<p class="ta-warn">' + esc(t("noadmin")) + "</p>"; }
        h += "<fieldset" + (admin ? "" : " disabled") + ">";
        h += "<h3>" + esc(t("s_collect")) + "</h3>";
        h += row(t("enabled"), '<input type="checkbox" id="ta-enabled"' + (String(inp.disabled) === "1" || inp.disabled === true ? "" : " checked") + ">");
        h += row(t("index"), input("ta-index", inp.index || "codex", 24), t("index_h"));
        h += row(t("interval"), sel);
        h += row(t("full"), input("ta-full", c.full_every_hours || "24", 6), t("full_h"));
        h += "<h3>" + esc(t("s_files")) + "</h3>";
        h += row(t("files"), input("ta-files", c.analyzed_files || "", 60), t("files_h"));
        h += row("", '<label class="ta-check"><input type="checkbox" id="ta-lookups"' + (/^(1|true|yes|oui|on)$/i.test(String(c.lookups)) ? " checked" : "") + "> " + esc(t("lookups")) + "</label>");
        h += "<h3>" + esc(t("s_filters")) + "</h3>";
        h += row(t("exclude_apps"), input("ta-exapps", c.exclude_apps || "", 50));
        h += row(t("exclude_files"), input("ta-exfiles", c.exclude_files || "", 50));
        h += row(t("mask_keys"), input("ta-mask", c.mask_keys || "", 50));
        h += row(t("max_file_kb"), input("ta-maxkb", c.max_file_kb || "2048", 8));
        h += row(t("group"), input("ta-group", c.group || "", 24), t("group_h"));
        h += "<h3>" + esc(t("s_log")) + "</h3>";
        h += row(t("log_size"), input("ta-logsize", l.max_size_mb || "10", 6), t("log_h"));
        h += row(t("log_count"), input("ta-logcount", l.backup_count || "5", 6));
        h += row(t("log_level"), '<select id="ta-loglevel">' + ["DEBUG", "INFO", "WARNING", "ERROR"].map(function (x) {
            return "<option" + (x === lv ? " selected" : "") + ">" + x + "</option>"; }).join("") + "</select>");
        h += '<div class="ta-actions"><button class="btn btn-primary" id="ta-save">' + esc(t("save")) + '</button> <span id="ta-msg"></span></div>';
        h += "</fieldset>";
        h += '<p><a href="' + esc(splunkUtil.make_url("/app/search/search") + "?q=" +
            encodeURIComponent('search index=_internal source="*codex_collector.log*"') + "&earliest=-24h") + '">' + esc(t("journal")) + "</a></p>";
        $("#ta-root").html(h);
        $("#ta-save").on("click", save);
    }

    function num(id, min) {
        var v = $.trim($(id).val());
        if (!/^\d+(\.\d+)?$/.test(v) || parseFloat(v) < min) { throw t("bad_num", v || "∅"); }
        return v;
    }

    function save() {
        var msg = $("#ta-msg").removeClass("ta-bad");
        var idx = $.trim($("#ta-index").val());
        // Même règle que collector_conf.valid_index : « _ » en tête accepté, index internes de Splunk refusés.
        var reserved = ["_audit", "_internal", "_introspection", "_metrics", "_metrics_rollup", "_telemetry",
            "_thefishbucket", "_configtracker", "_dsappevent", "_dsclient", "_dsphonehome"];
        if (!/^[a-z0-9_][a-z0-9_-]{0,79}$/.test(idx) || !/[a-z0-9]/.test(idx) || idx.indexOf("kvstore") >= 0 || reserved.indexOf(idx) >= 0) {
            msg.addClass("ta-bad").text(t("bad_index"));
            return;
        }
        var coll, logc;
        try {
            coll = { analyzed_files: $.trim($("#ta-files").val()), lookups: $("#ta-lookups").is(":checked") ? "1" : "0",
                full_every_hours: num("#ta-full", 1), exclude_apps: $.trim($("#ta-exapps").val()),
                exclude_files: $.trim($("#ta-exfiles").val()), mask_keys: $.trim($("#ta-mask").val()),
                max_file_kb: num("#ta-maxkb", 1), group: $.trim($("#ta-group").val()) };
            logc = { max_size_mb: num("#ta-logsize", 1), backup_count: num("#ta-logcount", 1), level: $("#ta-loglevel").val() };
        } catch (e) {
            msg.addClass("ta-bad").text(e);
            return;
        }
        msg.text(t("saving"));
        function post(path, data) { return $.ajax({ url: url(path), type: "POST", data: data, headers: headers(), dataType: "json" }); }
        $.when(post(CONF + "collector", coll), post(CONF + "logging", logc),
            post(INPUT, { index: idx, interval: $("#ta-interval").val(), disabled: $("#ta-enabled").is(":checked") ? "0" : "1" }))
            .done(function () { msg.text(t("saved")); })
            .fail(function (xhr) {
                var m = (xhr.responseJSON && xhr.responseJSON.messages && xhr.responseJSON.messages[0] &&
                    xhr.responseJSON.messages[0].text) || xhr.statusText;
                msg.addClass("ta-bad").text(t("err", m));
            });
    }

    function get(path) { return $.ajax({ url: url(path), type: "GET", headers: headers(), dataType: "json" }); }
    $.when(get(CONF + "collector"), get(CONF + "logging"), get(INPUT), get("/services/authentication/current-context"))
        .done(function (c, l, i, ctx) {
            var cc = content(ctx[0]), roles = cc.roles || [], caps = cc.capabilities || [];
            var admin = roles.indexOf("admin") >= 0 || roles.indexOf("sc_admin") >= 0 || caps.indexOf("codex_admin") >= 0;
            render(content(c[0]), content(l[0]), content(i[0]), admin);
        })
        .fail(function (xhr) { $("#ta-root").html('<p class="ta-warn">' + esc(t("noadmin")) + " (" + esc(xhr.status) + ")</p>"); });
});
