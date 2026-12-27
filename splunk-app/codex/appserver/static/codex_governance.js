/* codex — vue « Gouvernance des objets » (knowledge objects des apps lues).
 *
 * Source : route REST /services/codex/governance (rapport du moteur, lecture seule de la configuration) :
 *  - synthèse : apps, objets, objets partagés globalement, objets dans local/, constats par code ;
 *  - constats d'hygiène filtrables (sévérité, code, texte) et téléchargeables en CSV ;
 *  - inventaire par app et par type, liste des objets (partage, propriétaire, couches default/local) ;
 *  - propriétaires (comparés aux comptes Splunk quand la liste est lisible) et lookups (fichier présent, utilisé).
 * Même script dans le site GitLab Pages (données _codex/governance.json servies par site.js).
 * Compatible ES5 (navigateurs pris en charge par Splunk 9.4). */
requirejs.config({ paths: { "codex/i18n": "../app/codex/codex_i18n.js?v=3.4.2", "codex/prefs": "../app/codex/codex_prefs.js?v=3.4.2" } });

require([
    "jquery",
    "splunk.util",
    "codex/i18n",
    "splunkjs/mvc/simplexml/ready!"
], function ($, splunkUtil, I18N) {
    "use strict";

    var t = I18N.t;
    I18N.applyView("codex_governance");
    var MAX_ROWS = 500;   // lignes affichées par tableau (filtrer pour affiner)
    var state = { rep: null, tab: "findings", sev: "", code: "", q: "", type: "" };

    function url(path) {
        return splunkUtil.make_url("/splunkd/__raw" + path) + (path.indexOf("?") < 0 ? "?" : "&") + "output_mode=json";
    }

    function esc(s) { return $("<div/>").text(s === null || s === undefined ? "" : String(s)).html(); }

    function status(msg, err) { $("#gov-status").text(msg || "").toggleClass("codex-error", !!err); }

    function ajaxError(xhr) {
        try { return JSON.parse(xhr.responseText).error || xhr.statusText; } catch (e) { return xhr.statusText; }
    }

    /** Libellé d'un code de constat (repli : le code). */
    function codeLabel(c) { var s = t("gov_c_" + c); return s === "gov_c_" + c ? c : s; }

    function sevLabel(s) { return s === "attention" ? t("gov_sev_warn") : s === "info" ? t("gov_sev_info") : s; }

    function table(heads, rows, total) {
        var more = total > rows.length ? '<p class="cfg-muted">' + esc(t("gov_truncated", rows.length, total)) + "</p>" : "";
        return '<div class="cfg-table-wrap"><table class="table table-chrome st-table"><thead><tr><th>' +
            heads.map(function (h) { return esc(t(h)); }).join("</th><th>") + "</th></tr></thead><tbody>" +
            rows.map(function (r) { return "<tr><td>" + r.join("</td><td>") + "</td></tr>"; }).join("") +
            "</tbody></table></div>" + more;
    }

    function match(o, fields) {
        if (!state.q) { return true; }
        var q = state.q.toLowerCase();
        return fields.some(function (f) { return String(o[f] || "").toLowerCase().indexOf(q) >= 0; });
    }

    function filteredFindings() {
        return (state.rep.findings || []).filter(function (f) {
            return (!state.sev || f.severity === state.sev) && (!state.code || f.code === state.code) &&
                match(f, ["app", "type", "name", "message", "code"]);
        });
    }

    /** Encadré « Lecture du rapport » : une règle par ligne (texte du dictionnaire, HTML de confiance). */
    function rulesBox() {
        return '<div class="codex-rules"><div class="codex-rules-title">' + esc(t("gov_rules_title")) + "</div><ul>" +
            String(t("gov_rules")).split("\n").map(function (x) { return "<li>" + x + "</li>"; }).join("") + "</ul></div>";
    }

    function cards(s) {
        var items = [["gov_k_apps", s.apps], ["gov_k_objects", s.objects], ["gov_k_global", s.global],
            ["gov_k_local", s.local], ["gov_k_findings", s.findings]];
        return '<div class="gov-cards">' + items.map(function (i) {
            return '<div class="gov-card"><div class="gov-card-v">' + esc(i[1]) + '</div><div class="gov-card-l">' + esc(t(i[0])) + "</div></div>";
        }).join("") + "</div>";
    }

    function byCode(s) {
        var codes = Object.keys(s.by_code || {}).sort(function (a, b) { return s.by_code[b] - s.by_code[a] || (a < b ? -1 : 1); });
        if (!codes.length) { return '<p class="st-summary">' + esc(t("gov_none")) + "</p>"; }
        return '<div class="gov-codes">' + codes.map(function (c) {
            return '<button type="button" class="codex-tab gov-code' + (state.code === c ? " active" : "") + '" data-code="' + esc(c) +
                '" title="' + esc(t("gov_h_" + c) === "gov_h_" + c ? "" : t("gov_h_" + c)) + '">' + esc(codeLabel(c)) +
                ' <b>' + esc(s.by_code[c]) + "</b></button>";
        }).join("") + "</div>";
    }

    function bodyHtml() {
        var r = state.rep, rows, all;
        if (state.tab === "findings") {
            all = filteredFindings();
            rows = all.slice(0, MAX_ROWS).map(function (f) {
                return ['<span class="gov-sev gov-sev-' + esc(f.severity) + '">' + esc(sevLabel(f.severity)) + "</span>",
                    '<span title="' + esc(f.code) + '">' + esc(codeLabel(f.code)) + "</span>", esc(f.app), esc(f.type),
                    "<code>" + esc(f.name) + "</code>", esc(f.message)];
            });
            var help = state.code && t("gov_h_" + state.code) !== "gov_h_" + state.code ?
                '<div class="codex-rules"><div class="codex-rules-title">' + esc(codeLabel(state.code)) + "</div>" + esc(t("gov_h_" + state.code)) + "</div>" : "";
            return help + table(["gov_col_sev", "gov_col_code", "gov_col_app", "gov_col_type", "gov_col_name", "gov_col_msg"], rows, all.length);
        }
        if (state.tab === "inventory") {
            all = (r.inventory || []).filter(function (o) { return (!state.type || o.type === state.type) && match(o, ["app", "type"]); });
            rows = all.slice(0, MAX_ROWS).map(function (o) {
                return [esc(o.app), esc(o.type), esc(o["default"]), o.local ? '<b class="cfg-warn">' + esc(o.local) + "</b>" : "0", esc(o.total)];
            });
            return table(["gov_col_app", "gov_col_type", "gov_col_default", "gov_col_local", "gov_col_total"], rows, all.length);
        }
        if (state.tab === "objects") {
            all = (r.objects || []).filter(function (o) { return (!state.type || o.type === state.type) && match(o, ["app", "type", "name", "owner"]); });
            rows = all.slice(0, MAX_ROWS).map(function (o) {
                return [esc(o.app), esc(o.type), "<code>" + esc(o.name) + "</code>", esc((o.layers || []).join(" + ")),
                    o.sharing === "global" ? '<b>' + esc(t("gov_global")) + "</b>" : esc(t("gov_app")), esc(o.owner || "—")];
            });
            return table(["gov_col_app", "gov_col_type", "gov_col_name", "gov_col_layers", "gov_col_sharing", "gov_col_owner"], rows, all.length);
        }
        if (state.tab === "owners") {
            all = (r.owners || []).filter(function (o) { return match(o, ["owner"]); });
            rows = all.map(function (o) {
                var ex = o.exists === undefined ? "?" : o.exists ? '<span class="cfg-ok">✓</span>' : '<span class="cfg-bad">✗ ' + esc(t("gov_orphan")) + "</span>";
                return [esc(o.owner), esc(o.objects), ex];
            });
            return (r.users_checked ? "" : '<p class="cfg-help">' + esc(t("gov_users_unchecked")) + "</p>") +
                table(["gov_col_owner", "gov_col_count", "gov_col_exists"], rows, all.length);
        }
        all = (r.lookups || []).filter(function (o) { return match(o, ["definition", "app", "file"]); });
        rows = all.slice(0, MAX_ROWS).map(function (o) {
            var pres = o.file_present === null || o.file_present === undefined ? "—" : o.file_present ?
                '<span class="cfg-ok">✓</span> ' + esc((o.file_apps || []).join(", ")) : '<span class="cfg-bad">✗</span>';
            return ["<code>" + esc(o.definition) + "</code>", esc(o.app), esc(o.file || "—"), pres,
                o.used ? '<span class="cfg-ok">✓</span>' : '<span class="cfg-warn">' + esc(t("gov_unused")) + "</span>"];
        });
        return table(["gov_col_def", "gov_col_app", "gov_col_file", "gov_col_present", "gov_col_used"], rows, all.length);
    }

    function filtersHtml() {
        var r = state.rep, h = ['<div class="st-bar">'];
        h.push('<input type="search" id="gov-q" class="st-input" placeholder="' + esc(t("gov_filter_ph")) + '" value="' + esc(state.q) + '"/>');
        if (state.tab === "findings") {
            h.push('<select id="gov-sev"><option value="">' + esc(t("gov_all_sev")) + "</option>" +
                ["attention", "info"].map(function (s) {
                    return '<option value="' + s + '"' + (state.sev === s ? " selected" : "") + ">" + esc(sevLabel(s)) + "</option>";
                }).join("") + "</select>");
            h.push('<button type="button" class="btn" id="gov-csv">' + esc(t("gov_csv")) + "</button>");
        }
        if (state.tab === "inventory" || state.tab === "objects") {
            var types = {};
            (r.inventory || []).forEach(function (o) { types[o.type] = 1; });
            if (state.tab === "objects") { types.views = 1; }
            h.push('<select id="gov-type"><option value="">' + esc(t("gov_all_types")) + "</option>" +
                Object.keys(types).sort().map(function (x) {
                    return '<option value="' + esc(x) + '"' + (state.type === x ? " selected" : "") + ">" + esc(x) + "</option>";
                }).join("") + "</select>");
        }
        h.push("</div>");
        return h.join("");
    }

    function renderBody() {
        $("#gov-body").html(bodyHtml());
        $("#gov-codes .gov-code").each(function () { $(this).toggleClass("active", $(this).data("code") === state.code); });
    }

    function render() {
        var r = state.rep;
        var tabs = [["findings", "gov_tab_findings"], ["inventory", "gov_tab_inventory"], ["objects", "gov_tab_objects"],
            ["owners", "gov_tab_owners"], ["lookups", "gov_tab_lookups"]];
        $("#gov-root").html(
            '<div id="codex-head"><span id="gov-status"></span></div>' + rulesBox() + cards(r.summary || {}) +
            '<div id="gov-codes">' + byCode(r.summary || {}) + "</div>" +
            '<div id="codex-tabs">' + tabs.map(function (x) {
                return '<button type="button" class="codex-tab' + (state.tab === x[0] ? " active" : "") + '" data-tab="' + x[0] + '">' + esc(t(x[1])) + "</button>";
            }).join("") + "</div>" + '<div id="gov-filters">' + filtersHtml() + '</div><div id="gov-body"></div>');
        renderBody();
    }

    function csv() {
        var rows = [["severity", "code", "app", "type", "name", "message"]].concat(filteredFindings().map(function (f) {
            return [f.severity, f.code, f.app, f.type, f.name, f.message];
        }));
        var text = rows.map(function (r) {
            return r.map(function (v) { return '"' + String(v === null || v === undefined ? "" : v).replace(/"/g, '""') + '"'; }).join(",");
        }).join("\r\n");
        var a = document.createElement("a");
        a.href = URL.createObjectURL(new Blob(["﻿" + text], { type: "text/csv;charset=utf-8" }));
        a.download = "codex-governance.csv";
        document.body.appendChild(a);
        a.click();
        setTimeout(function () { URL.revokeObjectURL(a.href); $(a).remove(); }, 1000);
    }

    $("#gov-root").on("click", ".codex-tab[data-tab]", function () {
        state.tab = $(this).data("tab");
        state.type = "";
        $("#codex-tabs .codex-tab").removeClass("active");
        $(this).addClass("active");
        $("#gov-filters").html(filtersHtml());
        renderBody();
    }).on("click", ".gov-code", function () {
        var c = $(this).data("code");
        state.code = state.code === c ? "" : c;
        if (state.tab !== "findings") {
            state.tab = "findings";
            $("#codex-tabs .codex-tab").removeClass("active").filter('[data-tab="findings"]').addClass("active");
            $("#gov-filters").html(filtersHtml());
        }
        renderBody();
    }).on("input", "#gov-q", function () {
        state.q = $(this).val();
        renderBody();
    }).on("change", "#gov-sev", function () {
        state.sev = $(this).val();
        renderBody();
    }).on("change", "#gov-type", function () {
        state.type = $(this).val();
        renderBody();
    }).on("click", "#gov-csv", csv);

    $("#gov-root").html('<p id="gov-status">' + esc(t("gov_loading")) + "</p>");
    $.ajax({ url: url("/services/codex/governance?lang=" + I18N.lang), dataType: "json", timeout: 300000 })
        .done(function (r) { state.rep = r; render(); })
        .fail(function (xhr) { status(t("gov_error", ajaxError(xhr)), true); });
});
