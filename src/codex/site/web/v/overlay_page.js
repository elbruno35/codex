/* codex — site statique, vue « Bilan des surcouches » (codex_overlay.xml) : pour un TA, chaque directive
 * props.conf est-elle appliquée, écrasée, non appliquée ou masquée ? (données : _codex/overlay/<TA>.json). */
require(["jquery", "codex/i18n", "site_tables", "splunk.util", "splunkjs/mvc/simplexml/ready!"], function ($, I18N, T) {
    "use strict";
    var t = I18N.t;
    I18N.applyView("codex_overlay");
    var state = { rows: [], statut: "*" };
    $("#site-fieldset").html('<div class="site-input" id="input_ta"><label></label><select id="sel-ta"></select></div>' +
        '<div class="site-input" id="input_statut"><label></label><select id="sel-statut"></select></div>' +
        '<span id="site-status" class="codex-hint"></span>');
    $("#input_ta label").text(t("in_ta"));
    $("#input_statut label").text(t("in_statut"));
    [["*", "choice_all"], ["t_etat_overridden", "choice_overridden"], ["t_etat_applied", "choice_applied"],
     ["t_etat_notapplied", "choice_notapplied"], ["t_etat_masked", "choice_masked"]].forEach(function (c) {
        $("<option/>", { value: c[0] === "*" ? "*" : t(c[0]), text: t(c[1]) }).appendTo("#sel-statut");
    });

    function render() {
        var rows = state.rows;
        var $c = $("#site-panels").empty();
        function n(k) { return rows.filter(function (r) { return r.etat === t(k); }).length; }
        var $r = $('<div class="site-row"/>').appendTo($c);
        T.single(t("t_ov_applied"), n("t_etat_applied"), "#65a637").appendTo($r);
        var o = n("t_etat_overridden"), na = n("t_etat_notapplied");
        T.single(t("t_ov_overridden"), o, o ? "#dc4e41" : "#65a637").appendTo($r);
        T.single(t("t_ov_notapplied"), na, na ? "#d97706" : "#65a637").appendTo($r);
        // Synthèse : | chart count over stanza by etat, complétée des technologies et autres TA de la stanza.
        var etats = [], by = {};
        rows.forEach(function (r) {
            if (etats.indexOf(r.etat) < 0) { etats.push(r.etat); }
            var s = by[r.stanza] = by[r.stanza] || { stanza: r.stanza, technologie: [], autres_TA: [] };
            s[r.etat] = (s[r.etat] || 0) + 1;
            [].concat(r.technologie || []).forEach(function (x) { if (x && s.technologie.indexOf(x) < 0) { s.technologie.push(x); } });
            [].concat(r.autres_TA || []).forEach(function (x) { if (x && s.autres_TA.indexOf(x) < 0) { s.autres_TA.push(x); } });
        });
        etats.sort();
        var synth = Object.keys(by).sort().map(function (k) {
            var s = by[k];
            etats.forEach(function (e) { s[e] = s[e] || 0; });
            s.technologie.sort(); s.autres_TA.sort();
            return s;
        });
        T.table({ title: t("t_ov_synth"), columns: ["stanza", "technologie", "autres_TA"].concat(etats), rows: synth,
                  rename: "t_rename_overlay_synth", count: 20 }).appendTo($c);
        var det = rows.filter(function (r) { return state.statut === "*" || r.etat === state.statut; });
        T.table({ title: t("t_ov_detail"), columns: ["technologie", "stanza", "directive", "contexte", "etat", "statut", "dossier", "ligne", "valeur", "autres_TA"],
                  rows: det, rename: "t_rename_overlay", count: 50, colorize: ["etat"] }).appendTo($c);
    }

    function load(app) {
        T.status(t("st_loading"));
        window.CODEX_SITE.api("overlay", { app: app }).then(function (r) {
            state.rows = r.rows || [];
            T.status("");
            render();
        }, function (e) { T.status(e && e.session ? t("site_session") : (e && e.message) || "", true); });
    }

    $("#sel-statut").on("change", function () { state.statut = $(this).val(); render(); });
    $("#sel-ta").on("change", function () { load($(this).val()); });
    window.CODEX_SITE.api("controls").then(function (c) {
        var apps = c.overlay_apps || [];
        apps.forEach(function (a) { $("<option/>", { value: a.name, text: a.name + " — " + (a.role || "") }).appendTo("#sel-ta"); });
        var m = /[?&]app=([^&]*)/.exec(window.location.search || "");
        var want = m ? decodeURIComponent(m[1]) : "";
        var first = apps.filter(function (a) { return a.name === want; })[0] || apps[0];
        if (first) { $("#sel-ta").val(first.name); load(first.name); } else { T.status(t("site_no_results")); }
    }, function (e) { T.status(e && e.session ? t("site_session") : (e && e.message) || "", true); });
});
