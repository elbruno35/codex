/* codex — site statique : tableaux et indicateurs au rendu des panneaux Simple XML de l'app.
 * En-têtes : listes « rename » du dictionnaire (t_rename_*), comme les recherches des tableaux de bord ;
 * couleurs : mêmes palettes que les <format type="color"> des vues ; pagination : option « count ». */
define(["jquery", "codex/i18n"], function ($, I18N) {
    "use strict";
    var t = I18N.t;
    // Palettes des vues Simple XML (sévérités, écarts d'index, états des surcouches), dans les deux langues.
    var COLORS = {
        "bloquant": "#DC2626", "attention": "#D97706", "info": "#0284C7", "blocking": "#DC2626", "warning": "#D97706",
        "écrasé": "#DC2626", "non appliqué": "#D97706", "masqué": "#94A3B8", "appliqué": "#16A34A",
        "overridden": "#DC2626", "not applied": "#D97706", "masked": "#94A3B8", "applied": "#16A34A"
    };

    /** {champ: libellé} à partir d'une liste « champ AS "Libellé", … » (clé du dictionnaire). */
    function renames(key) {
        var out = {};
        if (!key) { return out; }
        var re = /([A-Za-z0-9_]+)\s+AS\s+"([^"]*)"/g;
        var s = t(key);
        var mm = re.exec(s);
        while (mm) { out[mm[1]] = mm[2]; mm = re.exec(s); }
        return out;
    }

    function esc(s) { return $("<div/>").text(s === null || s === undefined ? "" : String(s)).html(); }

    function cellHtml(v) {
        if (Array.isArray(v)) { return v.map(esc).join("<br>"); }
        return esc(v);
    }

    /**
     * Panneau tableau. opts : { title, columns: [champs], rows: [objets], rename: clé t_rename_*,
     * count: lignes par page, colorize: [champs colorés], pct: [champs pourcentage colorés par seuil],
     * links: {champ: function(row) -> href},
     * onClick: {champ: function(row)} }. Retour : élément jQuery du panneau.
     */
    function table(opts) {
        var ren = renames(opts.rename);
        var cols = opts.columns;
        var count = opts.count || 10;
        var $p = $('<div class="site-panel"/>');
        if (opts.title) { $("<h3/>", { "class": "site-panel-title", text: opts.title }).appendTo($p); }
        var $body = $("<div/>").appendTo($p);
        var page = 0;
        function draw() {
            var rows = opts.rows || [];
            if (!rows.length) {
                $body.html('<p class="site-empty">' + esc(t("site_no_results")) + "</p>");
                return;
            }
            var pages = Math.ceil(rows.length / count);
            if (page >= pages) { page = pages - 1; }
            var h = ['<table class="site-table"><thead><tr>'];
            cols.forEach(function (c) { h.push("<th>" + esc(ren[c] || c) + "</th>"); });
            h.push("</tr></thead><tbody>");
            rows.slice(page * count, page * count + count).forEach(function (r, i) {
                h.push('<tr data-i="' + (page * count + i) + '">');
                cols.forEach(function (c) {
                    var v = r[c];
                    var style = "";
                    if ((opts.colorize || []).indexOf(c) >= 0 && COLORS[String(v).toLowerCase()]) {
                        style = ' style="background:' + COLORS[String(v).toLowerCase()] + ';color:#fff;white-space:nowrap"';
                    }
                    // Pourcentage coloré comme dans Splunk : rouge < 50, orange < 80, vert au-delà.
                    if ((opts.pct || []).indexOf(c) >= 0 && v !== "" && v !== undefined && v !== null && !isNaN(parseFloat(v))) {
                        var n = parseFloat(v);
                        style = ' style="background:' + (n < 50 ? "#DC2626" : n < 80 ? "#D97706" : "#16A34A") + ';color:#fff;white-space:nowrap"';
                    }
                    var inner = cellHtml(v);
                    if (opts.links && opts.links[c] && v !== "" && v !== undefined && v !== null) {
                        inner = '<a href="' + esc(opts.links[c](r)) + '">' + inner + "</a>";
                    } else if (opts.onClick && opts.onClick[c]) {
                        inner = '<a href="#" class="site-click" data-c="' + esc(c) + '">' + inner + "</a>";
                    }
                    h.push("<td" + style + ">" + inner + "</td>");
                });
                h.push("</tr>");
            });
            h.push("</tbody></table>");
            if (pages > 1) {
                h.push('<div class="site-pager">');
                h.push('<a href="#" data-p="' + (page - 1) + '" class="' + (page === 0 ? "disabled" : "") + '">« ' + esc(t("site_prev")) + "</a>");
                var from = Math.max(0, page - 4), to = Math.min(pages, from + 10);
                for (var p = from; p < to; p++) {
                    h.push('<a href="#" data-p="' + p + '" class="' + (p === page ? "active" : "") + '">' + (p + 1) + "</a>");
                }
                h.push('<a href="#" data-p="' + (page + 1) + '" class="' + (page >= pages - 1 ? "disabled" : "") + '">' + esc(t("site_next")) + " »</a>");
                h.push('<span class="site-count">' + esc(t("site_rows", rows.length)) + "</span></div>");
            }
            $body.html(h.join(""));
        }
        $body.on("click", ".site-pager a", function (e) {
            e.preventDefault();
            if ($(this).hasClass("disabled")) { return; }
            page = parseInt($(this).data("p"), 10);
            draw();
        });
        $body.on("click", "a.site-click", function (e) {
            e.preventDefault();
            var r = (opts.rows || [])[parseInt($(this).closest("tr").data("i"), 10)];
            opts.onClick[$(this).data("c")](r);
        });
        $p.data("redraw", function (rows) { opts.rows = rows; page = 0; draw(); });
        draw();
        return $p;
    }

    /** Indicateur (panneau <single>) : titre + valeur, couleur facultative (bloc). */
    function single(title, value, color) {
        var $p = $('<div class="site-panel site-single"/>');
        $("<h3/>", { "class": "site-panel-title", text: title }).appendTo($p);
        $("<div/>", { "class": "site-single-value", text: String(value) })
            .css(color ? { background: color, color: "#fff" } : {}).appendTo($p);
        return $p;
    }

    /** Tri des alertes comme les vues : bloquant, attention, puis le reste. */
    function sevRank(v) {
        v = String(v || "").toLowerCase();
        return v === t("t_sev_block").toLowerCase() ? 0 : v === t("t_sev_warn").toLowerCase() ? 1 : 2;
    }

    function status(msg, err) {
        $("#site-status").text(msg || "").toggleClass("codex-error", !!err);
    }

    return { table: table, single: single, renames: renames, esc: esc, sevRank: sevRank, status: status, COLORS: COLORS };
});
