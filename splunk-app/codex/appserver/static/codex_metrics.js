/* codex — vue « TA métriques ».
 *
 * Rôle du fichier (chargé par la vue codex_metrics via l'attribut script="codex_metrics.js") :
 *  - afficher le fonctionnement des métriques dans Splunk (une règle par ligne, texte produit par le moteur) ;
 *  - lister les TA de type métrique déclarés dans la Configuration, et ceux que la détection suggère ;
 *  - pour le TA choisi (route REST /services/codex/metrics?app=…), présenter : collecte et index, conversion en
 *    métriques à l'indexation (directives, transforms, schémas METRIC-SCHEMA-*, « Où modifier ? »), métriques et
 *    dimensions, usage à la recherche, alertes ;
 *  - comparer les métriques déclarées par la configuration à celles observées sur 7 jours (| mcatalog) ;
 *  - exporter la documentation en Word ou HTML (route /metrics_export).
 * Paramètre d'URL : ?app=<TA>. Compatible ES5 (navigateurs pris en charge par Splunk 9.4). */

// Module de traduction chargé sous un nom propre à l'app, avec la version de l'app dans l'URL (?v=…) :
// sans cela, le navigateur garde en cache l'ancienne version du dictionnaire après une mise à jour de l'app
// (les modules RequireJS ne profitent pas du numéro de build de app.conf) et affiche les clés brutes.
requirejs.config({ paths: { "codex/i18n": "../app/codex/codex_i18n.js?v=3.4.2", "codex/prefs": "../app/codex/codex_prefs.js?v=3.4.2" } });

require([
    "jquery",
    "splunk.util",
    // Gestionnaire de recherche SplunkJS : exécute la recherche | mcatalog (métriques observées).
    "splunkjs/mvc/searchmanager",
    "codex/i18n",
    "splunkjs/mvc/simplexml/ready!"
], function ($, splunkUtil, SearchManager, I18N) {
    "use strict";

    var t = I18N.t;
    var LANG = I18N.lang;
    I18N.applyView("codex_metrics");

    // État : liste des TA, TA courant, documentation reçue, onglet affiché, recherche d'observation.
    var state = { tas: [], app: "", doc: null, tab: "collect", search: null, observed: null };

    /** URL d'appel à splunkd via le relais de Splunk Web (réponse JSON). */
    function url(path) {
        return splunkUtil.make_url("/splunkd/__raw" + path) + (path.indexOf("?") < 0 ? "?" : "&") + "output_mode=json";
    }

    /** En-têtes communs : jeton anti-CSRF et marquage AJAX. */
    function headers() {
        return { "X-Splunk-Form-Key": splunkUtil.getFormKey(), "X-Requested-With": "XMLHttpRequest" };
    }

    /** Échappe une valeur pour l'insérer dans du HTML. */
    function esc(s) {
        return $("<div/>").text(s === null || s === undefined ? "" : String(s)).html();
    }

    /** Provenance courte « app/dir/conf.conf [stanza] l.N ». */
    function where(w) {
        if (!w || !w.app) { return ""; }
        return w.app + "/" + (w.dir || "") + "/" + (w.conf || "") + ".conf" + (w.stanza ? " [" + w.stanza + "]" : "") +
            (w.line !== undefined && w.line !== "" ? " l." + w.line : "");
    }

    /** Message d'état ; err = true pour une erreur. */
    function status(msg, err) {
        $("#mt-status").text(msg || "").toggleClass("codex-error", !!err);
    }

    /** Message d'erreur lisible à partir d'une réponse AJAX en échec. */
    function ajaxError(xhr) {
        try { return JSON.parse(xhr.responseText).error || xhr.statusText; } catch (e) { return xhr.statusText; }
    }

    /** Tableau HTML : en-têtes (clés du dictionnaire) et lignes (valeurs déjà échappées si html = true). */
    function table(heads, rows, html) {
        return '<table class="table table-chrome st-table"><thead><tr><th>' + heads.map(function (h) { return esc(t(h)); })
            .join("</th><th>") + "</th></tr></thead><tbody>" + rows.map(function (r) {
                return "<tr><td>" + r.map(function (v) { return html ? v : esc(v); }).join("</td><td>") + "</td></tr>";
            }).join("") + "</tbody></table>";
    }

    /** Encadré « Fonctionnement des métriques » : une règle par ligne (texte du moteur). */
    function overviewHtml(lines) {
        return '<div class="codex-rules"><div class="codex-rules-title">' + esc(t("mt_overview_title")) + "</div><ul>" +
            lines.map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ul></div>";
    }

    // ---------------------------------------------------------------------------------------------- squelette
    /** Barre de filtres, présentée comme celle de la documentation des TA : placée au-dessus du panneau (même
     *  emplacement que les entrées d'un tableau de bord Splunk), libellé au-dessus de l'entrée. */
    function fieldset() {
        var $fs = $('<div class="codex-fieldset" id="mt-fieldset"><div class="codex-input codex-input-wide"><label for="mt-ta">' +
                    esc(t("mt_label_ta")) + '</label><select id="mt-ta"></select></div><span id="mt-status" class="codex-hint"></span></div>');
        // Splunk : avant la ligne du tableau de bord ; site GitLab Pages : avant le panneau.
        var $row = $("#mt-root").closest(".dashboard-row, .site-panel");
        if ($row.length) { $fs.insertBefore($row); } else { $fs.prependTo($("#mt-root").parent()); }
    }

    function skeleton() {
        var h = [];
        fieldset();
        // En-tête comme dans la documentation des TA : TA affiché à gauche, exports Word / HTML à droite.
        h.push('<div id="codex-head"><div id="mt-head" class="st-head"></div><div id="codex-actions">' +
               '<button id="mt-docx" class="btn btn-primary" disabled>' + esc(t("btn_export_docx")) + "</button>" +
               '<button id="mt-html" class="btn" disabled>' + esc(t("btn_export_html")) + "</button></div></div>");
        h.push('<div id="mt-hint" class="cfg-help"></div>');
        h.push('<div id="mt-overview"></div>');
        h.push('<div id="codex-tabs">');
        [["collect", "mt_tab_collect"], ["convert", "mt_tab_convert"], ["names", "mt_tab_names"],
         ["usage", "mt_tab_usage"], ["observed", "mt_tab_observed"], ["alerts", "mt_tab_alerts"]].forEach(function (x) {
            h.push('<button class="codex-tab" data-tab="' + x[0] + '">' + esc(t(x[1])) + "</button>");
        });
        h.push("</div>");
        ["collect", "convert", "names", "usage", "observed", "alerts"].forEach(function (k) {
            h.push('<div id="mt-pane-' + k + '" class="st-pane"></div>');
        });
        $("#mt-root").html(h.join(""));
        $("#mt-ta").on("change", function () { loadDoc($(this).val()); });
        $("#codex-tabs").on("click", ".codex-tab", function () { showTab($(this).data("tab")); });
        $("#mt-docx").on("click", function () { exportDoc("docx"); });
        $("#mt-html").on("click", function () { exportDoc("html"); });
        showTab(state.tab);
    }

    function showTab(tab) {
        state.tab = tab;
        $(".codex-tab").removeClass("active").filter('[data-tab="' + tab + '"]').addClass("active");
        $(".st-pane").hide();
        $("#mt-pane-" + tab).show();
        if (tab === "observed") { observe(); }
    }

    // ---------------------------------------------------------------------------------------------- chargement
    function loadList() {
        status(t("st_loading"));
        $.ajax({ url: url("/services/codex/metrics?lang=" + LANG), headers: headers(), dataType: "json" })
            .done(function (r) {
                $("#mt-overview").html(overviewHtml(r.overview || []));
                state.tas = r.tas || [];
                var declared = state.tas.filter(function (x) { return x.declared; });
                var suggested = state.tas.filter(function (x) { return !x.declared; });
                var opts = ['<option value="">' + esc(t("mt_choose")) + "</option>"];
                declared.forEach(function (x) {
                    opts.push('<option value="' + esc(x.name) + '">' + esc(x.name + " — " + (x.label || "")) + "</option>");
                });
                if (suggested.length) {
                    opts.push('<optgroup label="' + esc(t("mt_group_suggested")) + '">' + suggested.map(function (x) {
                        return '<option value="' + esc(x.name) + '">' + esc(x.name + " — " + t("mt_not_declared")) + "</option>";
                    }).join("") + "</optgroup>");
                }
                $("#mt-ta").html(opts.join(""));
                $("#mt-hint").html(declared.length ? "" : esc(t("mt_none_declared")));
                status(t("mt_count", declared.length, suggested.length));
                var m = /[?&]app=([^&]*)/.exec(window.location.search || "");
                var pre = m ? decodeURIComponent(m[1]) : (declared[0] && declared[0].name) || "";
                if (pre) { $("#mt-ta").val(pre); loadDoc(pre); }
            })
            .fail(function (xhr) { status(ajaxError(xhr), true); });
    }

    function loadDoc(app) {
        state.app = app;
        state.doc = null;
        state.observed = null;
        $("#mt-docx, #mt-html").prop("disabled", true);
        $(".st-pane").empty();
        $("#mt-head").empty();
        if (!app) { return; }
        status(t("st_loading"));
        $.ajax({ url: url("/services/codex/metrics?lang=" + LANG + "&app=" + encodeURIComponent(app)), headers: headers(),
                 dataType: "json" })
            .done(function (r) {
                state.doc = r.doc;
                status("");
                $("#mt-docx, #mt-html").prop("disabled", false);
                render();
                if (state.tab === "observed") { observe(); }
            })
            .fail(function (xhr) { status(ajaxError(xhr), true); });
    }

    // ---------------------------------------------------------------------------------------------- rendu
    function render() {
        var d = state.doc;
        var head = '<span class="st-name">' + esc(d.app) + "</span> " +
            '<span class="st-chip">' + esc(d.label || "") + "</span> " +
            '<span class="st-chip">' + esc(t("mt_version")) + " " + esc(d.version || "—") + "</span> " +
            '<span class="st-chip">' + esc(t("mt_n_st", d.sourcetypes.length)) + "</span> " +
            (d.declared ? "" : '<span class="st-chip st-chip-warn">' + esc(t("mt_not_declared_long")) + "</span>");
        $("#mt-head").html(head);
        renderCollect(d);
        renderConvert(d);
        renderNames(d);
        renderUsage(d);
        renderAlerts(d);
        $("#mt-pane-observed").html('<p class="cfg-help">' + esc(t("mt_observed_help")) + '</p><div id="mt-observed-out"></div>');
    }

    function renderCollect(d) {
        var rows = [];
        d.sourcetypes.forEach(function (s) {
            if (!s.inputs.length) { rows.push([s.sourcetype, s.collection, "—", s.indexes.join(", ") || "—", "—", "—"]); }
            s.inputs.forEach(function (x) {
                rows.push([s.sourcetype, s.collection, x.stanza + (x.disabled ? " " + t("mt_disabled") : ""), x.index || "—",
                           x.index_type || t("mt_unknown"), x.interval || "—"]);
            });
        });
        var h = [d.sourcetypes.length ? table(["st_col_sourcetype", "mt_col_collect", "mt_col_input", "st_col_index",
                                                "mt_col_index_type", "mt_col_interval"], rows)
                 : '<p class="cfg-help">' + esc(t("mt_no_st")) + "</p>"];
        if (d.indexes.length) {
            h.push("<h4>" + esc(t("mt_indexes")) + "</h4>" + table(["st_col_index", "mt_col_index_type", "mt_col_defined_in"],
                d.indexes.map(function (i) { return [i.index, i.type || t("mt_unknown_conf"), i.defined_in || "—"]; })));
        }
        $("#mt-pane-collect").html(h.join(""));
    }

    function renderConvert(d) {
        var h = [];
        d.sourcetypes.forEach(function (s) {
            h.push('<div class="cfg-section"><h3>' + esc(s.sourcetype) + ' <span class="cfg-count">' + esc(s.tier || "") +
                   "</span></h3>");
            h.push('<p class="cfg-help">' + esc(t("mt_detected")) + " " + s.reasons.map(esc).join(" ; ") + "</p>");
            if (s.where.length) {
                // « Où modifier ? » : TA de gauche (moins prioritaire) à droite (configuration appliquée, ★).
                h.push('<p class="st-summary">' + esc(t("mt_where")) + " " + s.where.map(function (x, i) {
                    return esc(x.app + " (" + x.dir + ")") + (i === s.where.length - 1 ? " ★" : "");
                }).join(" → ") + "</p>");
            }
            if (s.keys.length) {
                h.push(table(["mt_col_key", "st_col_value", "st_col_where"], s.keys.map(function (k) {
                    return [k.key, k.value, where(k.where)];
                })));
            }
            if (s.steps.length) {
                h.push("<h4>" + esc(t("mt_steps")) + "</h4>" + table(["st_col_key", "st_col_transform", "st_col_effect",
                    "st_col_condition"], s.steps.map(function (x) {
                        return [x.key, x.transform, x.effect, x.regex ? "REGEX " + x.regex : t("st_always")];
                    })));
            }
            s.schemas.forEach(function (sc) {
                var rows = Object.keys(sc.measures).sort().map(function (pk) {
                    var m = sc.measures[pk];
                    var val = m[0] === "all" ? t("mt_allnums") : m[0] === "except" ? t("mt_nums_except", m[1].join(", ")) :
                        m[1].join(", ");
                    return ["METRIC-SCHEMA-MEASURES" + (pk ? "-" + pk : ""), val];
                });
                if (sc.blacklist.length) { rows.push(["METRIC-SCHEMA-BLACKLIST-DIMS", sc.blacklist.join(", ")]); }
                if (sc.whitelist.length) { rows.push(["METRIC-SCHEMA-WHITELIST-DIMS", sc.whitelist.join(", ")]); }
                h.push("<h4>" + esc(sc.name) + ' <span class="cfg-muted">' + esc(where(sc.where)) + "</span></h4>" +
                       table(["mt_col_param", "st_col_value"], rows));
            });
            if (s.metric_name_sources.length) {
                h.push("<p>" + esc(t("mt_prefix")) + " " + s.metric_name_sources.map(function (x) {
                    return "<code>" + esc(x.exact && x.literals.length ? x.literals[0] : x.value) + "</code> (" + esc(x.via) + ")";
                }).join(" | ") + "</p>");
            }
            if (s.indexed_fields.length) {
                h.push('<p class="cfg-help">' + esc(t("mt_indexed_fields")) + " " + s.indexed_fields.map(esc).join(", ") + "</p>");
            }
            h.push("</div>");
        });
        $("#mt-pane-convert").html(h.join("") || '<p class="cfg-help">' + esc(t("mt_no_st")) + "</p>");
    }

    function renderNames(d) {
        var h = [];
        h.push(d.names.length ? table(["mt_col_metric", "mt_col_kind", "mt_col_origin", "st_col_sourcetype"],
            d.names.map(function (n) { return [n.metric_name, n.kind, n.source, n.sourcetype]; }))
            : '<p class="cfg-help">' + esc(t("mt_no_names")) + "</p>");
        var dims = [];
        d.sourcetypes.forEach(function (s) {
            s.schemas.forEach(function (sc) {
                dims.push([s.sourcetype, sc.whitelist.length ? t("mt_dims_only", sc.whitelist.join(", ")) :
                    t("mt_dims_all") + (sc.blacklist.length ? " " + t("mt_dims_except", sc.blacklist.join(", ")) : "")]);
            });
        });
        if (dims.length) { h.push("<h4>" + esc(t("mt_dims")) + "</h4>" + table(["st_col_sourcetype", "mt_dims"], dims)); }
        $("#mt-pane-names").html(h.join(""));
    }

    function renderUsage(d) {
        var h = [];
        h.push(d.usage.length ? table(["st_col_type", "mt_col_app", "mt_col_name", "mt_col_commands", "mt_col_refs"],
            d.usage.map(function (u) { return [u.type, u.app, u.name, u.commands.join(", "), u.matches.join(", ")]; }))
            : '<p class="cfg-help">' + esc(t("mt_no_usage")) + "</p>");
        var ign = d.sourcetypes.filter(function (s) { return s.search_keys_ignored.length; });
        if (ign.length) {
            h.push("<h4>" + esc(t("mt_ignored")) + "</h4>" + table(["st_col_sourcetype", "mt_col_keys"],
                ign.map(function (s) { return [s.sourcetype, s.search_keys_ignored.join(", ")]; })));
        }
        $("#mt-pane-usage").html(h.join(""));
    }

    function renderAlerts(d) {
        $("#mt-pane-alerts").html(d.alerts.length ? table(["mt_col_sev", "mt_col_code", "mt_col_msg"],
            d.alerts.map(function (a) { return [a.severity, a.code, a.message]; }))
            : '<p class="cfg-help">' + esc(t("mt_no_alert")) + "</p>");
    }

    // ---------------------------------------------------------------------------------------------- observé
    /** Lance | mcatalog sur 7 jours (une fois par TA) et compare aux métriques déclarées. */
    function observe() {
        var d = state.doc;
        if (!d || state.observed === d.app) { return; }
        state.observed = d.app;
        var idx = d.indexes.map(function (i) { return i.index; }).filter(function (i) { return i && i.indexOf("$") < 0; });
        // mcatalog parcourt les index de métriques ; filtre ensuite sur les index déclarés du TA s'ils sont connus.
        var q = "| mcatalog values(metric_name) as metric_name WHERE index=* BY index | mvexpand metric_name" +
            (idx.length ? ' | search index IN (' + idx.map(function (i) { return '"' + i.replace(/"/g, "") + '"'; }).join(",") + ")" : "") +
            " | table index metric_name | head 5000";
        $("#mt-observed-out").html('<p class="cfg-help">' + esc(t("mt_observing")) + "</p>");
        if (state.search) { state.search.cancel(); }
        state.search = new SearchManager({ id: "mt_obs_" + new Date().getTime(), search: q, earliest_time: "-7d@d",
                                            latest_time: "now", autostart: true, preview: false });
        var results = state.search.data("results", { count: 0 });
        results.on("data", function () {
            var rows = results.data() ? results.data().rows : [];
            compare(d, rows);
        });
        state.search.on("search:done", function (props) {
            if (props && props.content && props.content.resultCount === 0) { compare(d, []); }
        });
        state.search.on("search:error search:fail", function (err) {
            $("#mt-observed-out").html('<p class="cfg-bad">' + esc(t("mt_observe_error", (err && err.message) || "")) + "</p>");
        });
    }

    function compare(d, rows) {
        var re = d.observe_regex ? new RegExp(d.observe_regex) : null;
        var observed = rows.map(function (r) { return { index: r[0], name: r[1] }; });
        // Chaque métrique déclarée porte sa regex de comparaison (« match ») : nom exact ou motif à préfixe connu.
        // Sans regex (nom calculé à l'indexation, préfixe dynamique), la comparaison n'est pas possible.
        var decl = d.names.map(function (n) {
            var rx = null;
            try { rx = n.match ? new RegExp(n.match) : null; } catch (e) { rx = null; }
            var hits = rx ? observed.filter(function (o) { return rx.test(o.name); }) : [];
            return [n.metric_name, n.sourcetype, !rx ? t("mt_cannot_compare") : hits.length ? t("mt_seen", hits.length,
                hits.map(function (o) { return o.index; }).filter(function (v, i, a) { return a.indexOf(v) === i; }).join(", "))
                : t("mt_not_seen")];
        });
        var extra = observed.filter(function (o) { return re && !re.test(o.name); }).slice(0, 500).map(function (o) {
            return [o.index, o.name];
        });
        var h = ["<h4>" + esc(t("mt_decl_vs_obs")) + "</h4>" + table(["mt_col_metric", "st_col_sourcetype", "mt_col_observed"], decl)];
        h.push("<h4>" + esc(t("mt_obs_not_decl", re ? extra.length : 0, observed.length)) + "</h4>");
        if (!re) {
            h.push('<p class="cfg-help">' + esc(t("mt_no_regex")) + "</p>");
        } else if (extra.length) {
            h.push(table(["st_col_index", "mt_col_metric"], extra));
        }
        $("#mt-observed-out").html(h.join(""));
    }

    // ---------------------------------------------------------------------------------------------- export
    function exportDoc(fmt) {
        if (!state.app) { return; }
        status(t("mt_exporting"));
        $.ajax({ url: url("/services/codex/metrics_export"), type: "POST", headers: headers(), dataType: "json",
                 contentType: "application/json",
                 data: JSON.stringify({ app: state.app, format: fmt, lang: LANG }) })
            .done(function (r) {
                // Fichier en base64 -> Blob -> lien de téléchargement temporaire.
                var bin = atob(r.content_b64), bytes = new Uint8Array(bin.length);
                for (var i = 0; i < bin.length; i++) { bytes[i] = bin.charCodeAt(i); }
                var blob = new Blob([bytes], { type: r.mime });
                var a = document.createElement("a");
                a.href = URL.createObjectURL(blob);
                a.download = r.filename;
                document.body.appendChild(a);
                a.click();
                setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
                status("");
            })
            .fail(function (xhr) { status(ajaxError(xhr), true); });
    }

    skeleton();
    loadList();
});
