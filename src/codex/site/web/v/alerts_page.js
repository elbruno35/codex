/* codex — site statique, vue « Contrôles de configuration » (codex_alerts.xml) : compteurs par sévérité
 * et toutes les alertes (données : _codex/controls.json). */
require(["jquery", "codex/i18n", "site_tables", "splunk.util", "splunkjs/mvc/simplexml/ready!"], function ($, I18N, T) {
    "use strict";
    var t = I18N.t;
    I18N.applyView("codex_alerts");
    window.CODEX_SITE.api("controls").then(function (c) {
        var rows = (c.alerts || []).slice().sort(function (a, b) {
            return T.sevRank(a.severite) - T.sevRank(b.severite) || String(a.controle).localeCompare(String(b.controle));
        });
        function n(sev) { return rows.filter(function (r) { return String(r.severite) === t(sev); }).length; }
        var $r = $('<div class="site-row"/>').appendTo("#site-panels");
        var nb = n("t_sev_block");
        T.single(t("t_alerts_blocking"), nb, nb ? "#dc4e41" : "#65a637").appendTo($r);
        T.single(t("t_alerts_warning"), n("t_sev_warn")).appendTo($r);
        T.single(t("t_alerts_info"), n("t_sev_info")).appendTo($r);
        T.table({ title: t("t_alerts_all"), columns: ["severite", "controle", "sourcetype", "technologie", "constat", "emplacement"],
                  rows: rows, rename: "t_rename_alerts", count: 50, colorize: ["severite"] }).appendTo("#site-panels");
    }, function (e) { T.status(e && e.session ? t("site_session") : (e && e.message) || "", true); });
});
