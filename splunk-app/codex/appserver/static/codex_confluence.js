/* codex — export de la documentation vers Confluence (interface).
 *
 * Module RequireJS utilisé par :
 *  - le tableau de bord « Documentation des TA » (codex.js) : bouton « Confluence » ; export manuel de TOUTES
 *    les technologies vers une cible (page racine + une page par technologie + Contrôles et gouvernance),
 *    simulation, aperçu (zip des pages au format de stockage) ;
 *  - la page Configuration (codex_config.js) : cibles Confluence (Data Center / Server ou Cloud, espace, page
 *    parente, jeton, proxy, titres, déclaration de l'export planifié), test de connexion, historique.
 * Toutes les opérations passent par le handler REST de l'app (/services/codex/confluence_*), qui contrôle la
 * capacité codex_confluence et lit les jetons avec le jeton système : le navigateur ne reçoit jamais un jeton.
 * Compatible ES5. */
define(["jquery", "splunk.util", "codex/i18n"], function ($, splunkUtil, I18N) {
    "use strict";
    var t = I18N.t;

    function api(action, method, data) {
        data = $.extend({}, data || {}, { lang: I18N.lang });
        var opts = {
            url: splunkUtil.make_url("/splunkd/__raw/services/codex/" + action) + "?output_mode=json",
            type: method || "GET", dataType: "json",
            headers: { "X-Splunk-Form-Key": splunkUtil.getFormKey(), "X-Requested-With": "XMLHttpRequest" }
        };
        if (method === "POST") {
            opts.data = JSON.stringify(data);
            opts.contentType = "application/json";
        } else {
            opts.url += "&" + $.param(data);
        }
        return $.ajax(opts);
    }

    function esc(s) { return $("<div/>").text(s === null || s === undefined ? "" : String(s)).html(); }

    function errText(xhr) {
        return (xhr && xhr.responseJSON && xhr.responseJSON.error) || (xhr && xhr.statusText) || "?";
    }

    function download(res) {
        var bin = atob(res.content_b64);
        var bytes = new Uint8Array(bin.length);
        for (var i = 0; i < bin.length; i++) { bytes[i] = bin.charCodeAt(i); }
        var a = document.createElement("a");
        a.href = URL.createObjectURL(new Blob([bytes], { type: res.mime }));
        a.download = res.filename;
        document.body.appendChild(a);
        a.click();
        setTimeout(function () { URL.revokeObjectURL(a.href); $(a).remove(); }, 1000);
    }

    function link(url, text) {
        return /^https?:\/\//.test(url || "") ? '<a href="' + esc(url) + '" target="_blank" rel="noopener">' + esc(text || url) + "</a>" : "";
    }

    function kindLabel(k) { return k === "cloud" ? "Cloud" : "Data Center / Server"; }

    function mb(n) { return (Math.round((n || 0) / 104857.6) / 10) + (I18N.lang === "fr" ? " Mo" : " MB"); }

    /** Résultat d'une tâche d'export (HTML). */
    function resultHtml(job) {
        if (job.state === "error") {
            return '<p class="cfg-bad">' + esc(t("cf_job_error", job.error || "")) + "</p>";
        }
        var r = job.result || {}, c = r.counts || {}, h = [];
        var head = r.status === "unchanged" ? t("cf_res_unchanged") : r.status === "planned" ? t("cf_res_planned") : t("cf_res_published");
        h.push('<p class="' + (r.status === "planned" ? "cfg-warn" : "cfg-ok") + '">' + esc(head) + " " +
            link((r.root || {}).url, (r.root || {}).title) + "</p>");
        h.push('<p class="cfg-help">' + esc(t("cf_res_counts", c.create || 0, c.update || 0, c["delete"] || 0, c.same || 0,
            job.duration || 0)) + (r.size ? " " + esc(t("cf_res_size", r.size.pages, r.size.attachments, mb(r.size.bytes))) : "") + "</p>");
        if (c.conflict) {
            h.push('<p class="cfg-bad">⚠ ' + esc(t("cf_res_conflict", c.conflict)) + "</p>");
        }
        var pages = (r.pages || []).filter(function (p) { return p.action !== "same"; });
        if (pages.length) {
            h.push('<details><summary>' + esc(t("cf_res_pages", pages.length)) + '</summary><ul class="cfg-help">' +
                pages.map(function (p) {
                    return "<li>" + esc(t("cf_act_" + p.action)) + " — " + (p.url ? link(p.url, p.title) : esc(p.title)) + "</li>";
                }).join("") + "</ul></details>");
        }
        return h.join("");
    }

    function follow(jobId, onProgress, onDone) {
        api("confluence_job", "GET", { id: jobId }).done(function (r) {
            var j = r.job;
            if (j.state === "done" || j.state === "error") { onDone(j); return; }
            onProgress(j.message || t("gl_job_queued"));
            setTimeout(function () { follow(jobId, onProgress, onDone); }, 1500);
        }).fail(function (xhr) { onDone({ state: "error", error: errText(xhr) }); });
    }

    // ===================================================================================== tableau de bord
    function initDashboard(opts) {
        var $actions = $(opts.actions);
        api("confluence_targets", "GET").done(function (res) {
            var targets = res.targets || {};
            var names = Object.keys(targets).sort();
            var $btn = $('<button class="btn" id="codex-confluence"/>').text("Confluence").attr("title", t("cf_btn_title"));
            $actions.find("#codex-status").before($btn);
            var $panel = $('<div id="codex-confluence-panel" class="cfg-section" style="display:none"/>');
            $(opts.after).after($panel);
            var h = ["<h3>" + esc(t("cf_panel_title")) + "</h3>", '<p class="cfg-help">' + esc(t("cf_panel_help")) + "</p>"];
            if (!names.length) {
                h.push('<p class="cfg-warn">' + esc(t("cf_no_target")) + ' <a href="codex_config">' + esc(t("gl_go_config")) + "</a></p>");
            } else {
                h.push('<div class="st-bar"><label class="st-lbl">' + esc(t("gl_target")) + ' <select id="cf-target">' +
                    names.map(function (n) {
                        var c = targets[n];
                        return '<option value="' + esc(n) + '">' + esc(n + " — " + c.space + " · " + c.root_title) + "</option>";
                    }).join("") + "</select></label></div>");
                h.push('<div class="st-bar"><button class="btn" id="cf-dry">' + esc(t("gl_btn_dry")) + "</button>" +
                    '<button class="btn btn-primary" id="cf-run">' + esc(t("cf_btn_run")) + "</button>" +
                    '<button class="btn" id="cf-zip">' + esc(t("cf_btn_zip")) + "</button>" +
                    '<span id="cf-msg" class="codex-hint"></span></div>');
                h.push('<p class="cfg-muted" id="cf-secret"></p>');
            }
            h.push('<div id="cf-out"></div>');
            $panel.html(h.join(""));
            $btn.on("click", function () { $panel.toggle(); });

            function refresh() {
                var n = $("#cf-target").val(), c = targets[n] || {}, sec = (res.secrets || {})[n] || {};
                $("#cf-secret").text(sec.token ? t("cf_target_info", kindLabel(c.kind), c.url, c.space, c.lang) : t("cf_no_token"));
                $("#cf-run, #cf-dry").prop("disabled", !sec.token);
            }
            $("#cf-target").on("change", refresh);
            refresh();

            function busy(on) { $("#cf-run, #cf-dry, #cf-zip").prop("disabled", on); }

            function run(dry) {
                var target = $("#cf-target").val();
                if (!dry && !window.confirm(t("cf_confirm", target))) { return; }
                busy(true);
                $("#cf-out").empty();
                $("#cf-msg").removeClass("codex-error").text(t("gl_job_queued"));
                api("confluence_export", "POST", { target: target, dry_run: dry ? 1 : 0 }).done(function (r) {
                    follow(r.job.id, function (m) { $("#cf-msg").text(m); }, function (job) {
                        busy(false);
                        $("#cf-msg").text("");
                        $("#cf-out").html(resultHtml(job));
                        refresh();
                    });
                }).fail(function (xhr) { busy(false); refresh(); $("#cf-msg").addClass("codex-error").text(errText(xhr)); });
            }
            $("#cf-dry").on("click", function () { run(true); });
            $("#cf-run").on("click", function () { run(false); });
            $("#cf-zip").on("click", function () {
                busy(true);
                $("#cf-msg").removeClass("codex-error").text(t("gl_zipping"));
                api("confluence_zip", "POST", { target: $("#cf-target").val() })
                    .done(function (r) { download(r); $("#cf-msg").text(t("cf_zipped", r.filename, r.files)); })
                    .fail(function (xhr) { $("#cf-msg").addClass("codex-error").text(errText(xhr)); })
                    .always(function () { busy(false); refresh(); });
            });
        });  // échec (403 : pas de capacité codex_confluence) : aucun bouton
    }

    // ===================================================================================== configuration
    var FIELDS = [
        ["conn", [["name", "text"], ["kind", "kind"], ["url", "text"], ["space", "text"], ["parent_id", "text"],
                  ["cf_user", "text"], ["token", "password"], ["proxy_url", "text"], ["proxy_user", "text"],
                  ["proxy_password", "password"], ["ca_file", "text"], ["verify_ssl", "check"], ["timeout", "number"]]],
        ["pub", [["root_title", "text"], ["title_prefix", "text"], ["lang", "lang"], ["diagrams", "diagrams"],
                 ["delete_obsolete", "check"], ["description", "text"]]],
        ["sched", [["schedule_enabled", "check"], ["cron_schedule", "text"], ["run_as", "text"]]]
    ];

    /** Section de la page Configuration. opts.readonly : cibles et historique affichés sans les boutons de
     *  configuration (profil sans capacité de configuration des cibles, ex. Data management). */
    function initConfig(root, opts) {
        var $root = $(root);
        var RO = !!(opts && opts.readonly);
        var state = { targets: {}, secrets: {}, defaults: {}, history: [] };

        function load() {
            $root.html('<p class="cfg-help">' + esc(t("cfg_loading")) + "</p>");
            api("confluence_targets", "GET").done(function (r) {
                state.targets = r.targets || {};
                state.secrets = r.secrets || {};
                state.defaults = r.defaults || {};
                state.history = r.history || [];
                state.prefix = r.saved_prefix || "";
                render();
            }).fail(function (xhr) {
                $root.html('<div class="cfg-section"><h3>' + esc(t("cf_cfg_title")) + '</h3><p class="cfg-warn">' +
                    esc(xhr.status === 403 ? t("cf_forbidden") : errText(xhr)) + "</p></div>");
            });
        }

        function render() {
            var names = Object.keys(state.targets).sort();
            var h = ['<div class="cfg-section"><h3>' + esc(t("cf_cfg_title")) + "</h3>", '<p class="cfg-help">' + t("cf_cfg_help") + "</p>"];
            if (names.length) {
                h.push('<div class="cfg-table-wrap"><table class="table table-chrome cfg-table"><thead><tr>' +
                    ["gl_col_name", "cf_col_conf", "cf_col_pages", "gl_col_lang", "gl_col_token", "gl_col_sched", "gl_col_last", ""]
                        .map(function (k) { return "<th>" + (k ? esc(t(k)) : "") + "</th>"; }).join("") + "</tr></thead><tbody>");
                names.forEach(function (n) {
                    var c = state.targets[n], s = state.secrets[n] || {};
                    var le = state.history.filter(function (e) { return e.target === n; })[0];
                    h.push("<tr><td><b>" + esc(n) + "</b>" + (c.description ? '<div class="cfg-muted">' + esc(c.description) + "</div>" : "") + "</td>" +
                        "<td>" + esc(kindLabel(c.kind)) + "<br>" + esc(c.url) + "<br><code>" + esc(c.space) + (c.parent_id ? " / " + esc(c.parent_id) : "") + "</code>" +
                        (c.proxy_url ? '<div class="cfg-muted">' + esc(t("gl_via_proxy", c.proxy_url)) + "</div>" : "") + "</td>" +
                        "<td>" + esc(c.root_title) + '<div class="cfg-muted">' + esc(t("cf_prefix_info", c.title_prefix)) + "</div></td>" +
                        "<td>" + esc(c.lang) + "</td>" +
                        '<td class="' + (s.token ? "cfg-ok" : "cfg-bad") + '">' + esc(s.token ? t("gl_token_set") : t("gl_token_missing")) + "</td>" +
                        "<td>" + (c.schedule_enabled === "1" ? '<span class="cfg-ok">' + esc(t("gl_sched_on", c.cron_schedule, c.run_as)) + "</span>"
                            : '<span class="cfg-muted">' + esc(t("gl_sched_off")) + "</span>") + "</td>" +
                        "<td>" + (le ? esc(le.time + " · " + (le.state === "error" ? t("gl_state_error") : le.status || "")) : "") + "</td>" +
                        (RO ? "<td></td></tr>" : '<td><button class="btn cf-edit" data-n="' + esc(n) + '">' + esc(t("gl_btn_edit")) + "</button> " +
                        '<button class="btn cf-test" data-n="' + esc(n) + '">' + esc(t("gl_btn_test")) + "</button> " +
                        '<button class="btn cf-del" data-n="' + esc(n) + '">' + esc(t("gl_btn_delete")) + "</button></td></tr>"));
                });
                h.push("</tbody></table></div>");
            } else {
                h.push('<p class="cfg-warn">' + esc(t("cf_none")) + "</p>");
            }
            h.push(RO ? '<p class="cfg-muted">' + esc(t("cfg_targets_ro")) + "</p>" :
                '<p><button class="btn btn-primary" id="cf-new">' + esc(t("cf_btn_new")) + '</button> <span id="cf-cfg-msg" class="cfg-status"></span></p>');
            h.push('<div id="cf-form"></div><div id="cf-test-out"></div>');
            h.push("<h4>" + esc(t("gl_hist_title")) + "</h4>");
            if (state.history.length) {
                h.push('<div class="cfg-table-wrap"><table class="table table-chrome cfg-table"><thead><tr>' +
                    ["gl_h_time", "gl_col_name", "gl_h_user", "gl_h_trigger", "gl_h_result", "cf_h_pages", "gl_h_links"]
                        .map(function (k) { return "<th>" + esc(t(k)) + "</th>"; }).join("") + "</tr></thead><tbody>" +
                    state.history.map(function (e) {
                        var c = e.counts || {};
                        return "<tr><td>" + esc(e.time) + "</td><td>" + esc(e.target) + "</td><td>" + esc(e.user) + "</td><td>" +
                            esc(e.trigger === "scheduled" ? t("gl_trigger_sched") : t("gl_trigger_manual")) + (e.dry_run ? " (" + esc(t("gl_dry")) + ")" : "") +
                            "</td><td" + (e.state === "error" ? ' class="cfg-bad"' : "") + ">" + esc(e.state === "error" ? e.error : e.status) + "</td><td>" +
                            (e.counts ? esc("+" + (c.create || 0) + " ~" + (c.update || 0) + " -" + (c["delete"] || 0) + (c.conflict ? " ⚠" + c.conflict : "")) : "") +
                            "</td><td>" + link(e.root, t("cf_root")) + "</td></tr>";
                    }).join("") + "</tbody></table></div>");
            } else {
                h.push('<p class="cfg-muted">' + esc(t("gl_hist_none")) + "</p>");
            }
            h.push("</div>");
            $root.html(h.join(""));
        }

        function input(k, type, c, isNew) {
            var v = k === "cf_user" ? c.user : c[k];
            v = v === undefined || v === null ? "" : v;
            var lbl = '<label class="gl-lbl">' + esc(t("cf_f_" + k)) + "</label>";
            var help = t("cf_fh_" + k);
            help = help === "cf_fh_" + k ? "" : '<div class="cfg-muted">' + esc(help) + "</div>";
            var f;
            if (type === "check") {
                f = '<input type="checkbox" data-k="' + k + '"' + (v === "1" ? " checked" : "") + ">";
            } else if (type === "kind") {
                f = '<select data-k="kind">' + ["dc", "cloud"].map(function (m) {
                    return '<option value="' + m + '"' + (v === m ? " selected" : "") + ">" + esc(kindLabel(m)) + "</option>";
                }).join("") + "</select>";
            } else if (type === "diagrams") {
                f = '<select data-k="diagrams">' + ["auto", "png", "svg", "none"].map(function (m) {
                    return '<option value="' + m + '"' + (v === m ? " selected" : "") + ">" + esc(t("cf_dia_" + m)) + "</option>";
                }).join("") + "</select>";
            } else if (type === "lang") {
                f = '<select data-k="target_lang"><option value="fr"' + (v === "fr" ? " selected" : "") + '>Français</option><option value="en"' +
                    (v === "en" ? " selected" : "") + ">English</option></select>";
            } else if (type === "password") {
                var set = k === "token" ? (state.secrets[c.name] || {}).token : (state.secrets[c.name] || {}).proxy_password;
                f = '<input type="password" autocomplete="new-password" class="cfg-input" data-k="' + k + '" placeholder="' +
                    esc(set && !isNew ? t("gl_secret_keep") : "") + '">';
                if (k === "proxy_password" && set && !isNew) {
                    f += ' <label class="st-lbl"><input type="checkbox" data-k="clear_proxy_password"> ' + esc(t("gl_clear_proxy_pwd")) + "</label>";
                }
            } else {
                f = '<input type="' + (type === "number" ? "number" : "text") + '" class="cfg-input" data-k="' + k + '" value="' + esc(v) + '"' +
                    (k === "name" && !isNew ? " readonly" : "") + ">";
            }
            return '<div class="gl-row" data-row="' + k + '">' + lbl + "<div>" + f + help + "</div></div>";
        }

        function openForm(name) {
            var isNew = !name;
            var c = $.extend({}, state.defaults, isNew ? {} : state.targets[name], { name: name || "" });
            var h = ['<div class="cfg-section gl-form"><h3>' + esc(isNew ? t("cf_form_new") : t("cf_form_edit", name)) + "</h3>"];
            FIELDS.forEach(function (g) {
                h.push("<h4>" + esc(t("cf_g_" + g[0])) + "</h4>");
                if (g[0] === "sched") { h.push('<p class="cfg-warn">' + esc(t("cf_sched_note", state.prefix + (name || "<cible>"))) + "</p>"); }
                g[1].forEach(function (f) { h.push(input(f[0], f[1], c, isNew)); });
            });
            h.push('<p><button class="btn btn-primary" id="cf-save">' + esc(t("gl_btn_save")) + '</button> <button class="btn" id="cf-cancel">' +
                esc(t("gl_btn_cancel")) + '</button> <span id="cf-form-msg" class="cfg-status"></span></p></div>');
            $("#cf-form").html(h.join(""));
            $("#cf-test-out").empty();
            toggleKind();
        }

        /** E-mail du compte : Cloud seulement. */
        function toggleKind() {
            $('#cf-form [data-row="cf_user"]').toggle($('#cf-form [data-k="kind"]').val() === "cloud");
        }

        function collect() {
            var d = {};
            $("#cf-form [data-k]").each(function () {
                var $i = $(this), k = $i.data("k");
                if ($i.is(":checkbox")) {
                    d[k] = k === "clear_proxy_password" ? ($i.is(":checked") ? 1 : 0) : ($i.is(":checked") ? "1" : "0");
                } else {
                    d[k] = k === "title_prefix" ? $i.val() : $.trim($i.val());
                }
            });
            if (!d.token) { delete d.token; }
            if (!d.proxy_password) { delete d.proxy_password; }
            return d;
        }

        function testHtml(r) {
            if (!r.ok) { return '<p class="cfg-bad">' + esc(t("cf_test_ko", r.error)) + "</p>"; }
            var d = r.diag;
            var h = ['<p class="cfg-ok">' + esc(t("cf_test_ok", kindLabel(d.kind), d.user)) + "</p><ul class=\"cfg-help\">"];
            h.push("<li>" + esc(t("cf_test_space", d.space.key, d.space.name || "")) + "</li>");
            if (d.parent) { h.push("<li>" + esc(t("cf_test_parent", d.parent.id, d.parent.title)) + "</li>"); }
            h.push("</ul>");
            return h.join("");
        }

        $root.on("change", '#cf-form [data-k="kind"]', toggleKind);
        $root.on("click", "#cf-new", function () { openForm(null); });
        $root.on("click", ".cf-edit", function () { openForm($(this).data("n")); });
        $root.on("click", "#cf-cancel", function () { $("#cf-form").empty(); });
        $root.on("click", "#cf-save", function () {
            $("#cf-form-msg").removeClass("cfg-bad").text(t("cfg_saving"));
            api("confluence_target_save", "POST", collect()).done(function (r) {
                var s = r.schedule || {};
                load();
                setTimeout(function () {
                    $("#cf-cfg-msg").removeClass("cfg-bad").addClass("cfg-ok").text(t("gl_saved", r.saved) +
                        (s.ok === false ? " " + t("gl_sched_err", s.error) : ""));
                }, 400);
            }).fail(function (xhr) { $("#cf-form-msg").addClass("cfg-bad").text(errText(xhr)); });
        });
        $root.on("click", ".cf-del", function () {
            var n = $(this).data("n");
            if (!window.confirm(t("cf_confirm_delete", n))) { return; }
            api("confluence_target_delete", "POST", { name: n }).done(load)
                .fail(function (xhr) { $("#cf-cfg-msg").addClass("cfg-bad").text(errText(xhr)); });
        });
        $root.on("click", ".cf-test", function () {
            var n = $(this).data("n");
            $("#cf-test-out").html('<p class="cfg-help">' + esc(t("gl_testing", n)) + "</p>");
            api("confluence_test", "POST", { name: n }).done(function (r) {
                $("#cf-test-out").html('<div class="cfg-section"><h4>' + esc(t("gl_test_title", n)) + "</h4>" + testHtml(r) + "</div>");
            }).fail(function (xhr) { $("#cf-test-out").html('<p class="cfg-bad">' + esc(errText(xhr)) + "</p>"); });
        });
        load();
    }

    return { initDashboard: initDashboard, initConfig: initConfig };
});
