/* codex — export de la documentation vers GitLab (interface).
 *
 * Module RequireJS utilisé par :
 *  - le tableau de bord « Documentation des TA » (codex.js) : bouton « GitLab » à côté des exports Word et
 *    HTML ; export manuel de TOUTES les technologies vers une cible, simulation, zip de l'arborescence ;
 *  - la page Configuration (codex_config.js) : cibles GitLab (accès, jeton, proxy, publication,
 *    déclaration de l'export automatique), test de connexion, historique des exports.
 * Toutes les opérations passent par le handler REST de l'app (/services/codex/gitlab_*), qui contrôle la
 * capacité codex_gitlab et lit les jetons avec le jeton système : le navigateur ne reçoit jamais un jeton.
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
        setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    }

    function modeLabel(m) { return m === "commit" ? t("gl_mode_commit") : t("gl_mode_mr"); }

    function link(url, text) {
        return /^https?:\/\//.test(url || "") ? '<a href="' + esc(url) + '" target="_blank" rel="noopener">' + esc(text || url) + "</a>" : "";
    }

    /** Taille lisible en Mo (une décimale). */
    function mb(n) { return (Math.round((n || 0) / 104857.6) / 10) + (I18N.lang === "fr" ? " Mo" : " MB"); }

    /** Résultat d'une tâche d'export (HTML). */
    function resultHtml(job) {
        if (job.state === "error") {
            return '<p class="cfg-bad">' + esc(t("gl_job_error", job.error || "")) + "</p>";
        }
        var r = job.result || {};
        var c = r.counts || {};
        var h = [];
        var head = r.status === "unchanged" ? t("gl_res_unchanged") : r.status === "planned" ? t("gl_res_planned")
            : t("gl_res_committed");
        h.push('<p class="' + (r.status === "planned" ? "cfg-warn" : "cfg-ok") + '">' + esc(head) + "</p>");
        h.push('<p class="cfg-help">' + esc(t("gl_res_counts", c.create || 0, c.update || 0, c["delete"] || 0, c.same || 0,
            job.duration || 0)) + (r.managed_source === "fallback" ? " " + esc(t("gl_res_fallback")) : "") + "</p>");
        if (r.size && r.size.bytes) {
            h.push('<p class="cfg-help">' + esc(t("gl_res_size", mb(r.size.bytes), r.size.files)) + " " +
                esc((r.size.parts || []).map(function (x) { return x[0] + " " + mb(x[1]); }).join(" · ")) + "</p>");
        }
        if (r.commit && r.commit.web_url) { h.push("<p>" + esc(t("gl_res_commit")) + " " + link(r.commit.web_url, r.commit.short_id) + "</p>"); }
        if (r.mr && r.mr.web_url) { h.push("<p>" + esc(t("gl_res_mr", t("gl_mr_" + (r.mr.state || "unchanged")))) + " " + link(r.mr.web_url, "!" + r.mr.iid) + "</p>"); }
        var s = r.summary || {};
        ["create", "update", "delete"].forEach(function (k) {
            if ((s[k] || []).length) {
                h.push("<details><summary>" + esc(t("gl_res_list_" + k, c[k] || (s[k] || []).length)) +
                    ((c[k] || 0) > s[k].length ? " " + esc(t("gl_res_first", s[k].length)) : "") + "</summary><ul class=\"cfg-help\">" +
                    s[k].map(function (p) { return "<li><code>" + esc(p) + "</code></li>"; }).join("") + "</ul></details>");
            }
        });
        return h.join("");
    }

    /** Suit une tâche jusqu'à la fin : onProgress(texte), puis onDone(job). */
    function follow(jobId, onProgress, onDone) {
        api("gitlab_job", "GET", { id: jobId }).done(function (r) {
            var j = r.job;
            if (j.state === "done" || j.state === "error") { onDone(j); return; }
            onProgress(j.message || t("gl_job_queued"));
            setTimeout(function () { follow(jobId, onProgress, onDone); }, 1500);
        }).fail(function (xhr) { onDone({ state: "error", error: errText(xhr) }); });
    }

    // ===================================================================================== tableau de bord
    function initDashboard(opts) {
        var $actions = $(opts.actions);
        api("gitlab_targets", "GET").done(function (res) {
            var targets = res.targets || {};
            var names = Object.keys(targets).sort();
            var $btn = $('<button class="btn" id="codex-gitlab"/>').text(t("gl_btn")).attr("title", t("gl_btn_title"));
            $actions.find("#codex-status").before($btn);
            var $panel = $('<div id="codex-gitlab-panel" class="cfg-section" style="display:none"/>');
            $(opts.after).after($panel);
            var h = ["<h3>" + esc(t("gl_panel_title")) + "</h3>", '<p class="cfg-help">' + esc(t("gl_panel_help")) + "</p>"];
            if (!names.length) {
                // Sans cible : dépôt manuel par git du zip ; les options du site restent proposées (kit, construction).
                h.push('<p class="cfg-warn">' + esc(t("gl_no_target")) + ' <a href="codex_config">' + esc(t("gl_go_config")) + "</a></p>");
                var lastFolder = "";
                try { lastFolder = window.localStorage.getItem("codex_gl_zip_folder") || ""; } catch (e) { lastFolder = ""; }
                h.push('<div class="st-bar"><label class="st-lbl">' + esc(t("gl_f_folder")) + ' <input type="text" id="gl-folder" size="34" value="' +
                    esc(lastFolder) + '" placeholder="' + esc(t("gl_zip_folder_ph")) + '"></label>' +
                    '<label class="st-lbl"><input type="checkbox" id="gl-rootci" checked> ' + esc(t("gl_zip_rootci")) + "</label></div>");
                var lastImage = "";
                try { lastImage = window.localStorage.getItem("codex_gl_zip_image") || ""; } catch (e) { lastImage = ""; }
                h.push('<div class="st-bar"><label class="st-lbl">' + esc(t("gl_zip_image")) + ' <input type="text" id="gl-image" size="44" value="' +
                    esc(lastImage) + '" placeholder="' + esc(t("gl_zip_image_ph")) + '"></label></div>');
                h.push('<div class="st-bar"><label class="st-lbl"><input type="checkbox" id="gl-site" checked> ' + esc(t("gl_with_site")) + "</label>" +
                    '<label class="st-lbl">' + esc(t("gl_f_site_build")) + ' <select id="gl-sb">' +
                    ["splunk", "ci"].map(function (m) { return '<option value="' + m + '">' + esc(t("gl_sb_" + m)) + "</option>"; }).join("") +
                    "</select></label></div>");
                h.push('<p class="cfg-muted">' + esc(t("gl_zip_help")) + "</p>");
                h.push('<div class="st-bar"><button class="btn btn-primary" id="gl-zip">' + esc(t("gl_btn_zip")) + "</button>" +
                    '<span id="gl-msg" class="codex-hint"></span></div>');
            } else {
                h.push('<div class="st-bar"><label class="st-lbl">' + esc(t("gl_target")) + ' <select id="gl-target">' +
                    names.map(function (n) {
                        var c = targets[n];
                        return '<option value="' + esc(n) + '">' + esc(n + " — " + c.project + " (" + c.branch + ")") + "</option>";
                    }).join("") + "</select></label>");
                h.push('<label class="st-lbl">' + esc(t("gl_mode")) + ' <select id="gl-mode"></select></label>');
                h.push('<label class="st-lbl"><input type="checkbox" id="gl-site"> ' + esc(t("gl_with_site")) + "</label></div>");
                h.push('<div class="st-bar"><button class="btn" id="gl-dry">' + esc(t("gl_btn_dry")) + "</button>" +
                    '<button class="btn btn-primary" id="gl-run">' + esc(t("gl_btn_run")) + "</button>" +
                    '<button class="btn" id="gl-zip">' + esc(t("gl_btn_zip")) + "</button>" +
                    '<span id="gl-msg" class="codex-hint"></span></div>');
                h.push('<p class="cfg-muted" id="gl-secret"></p>');
            }
            h.push('<div id="gl-out"></div>');
            $panel.html(h.join(""));
            $btn.on("click", function () { $panel.toggle(); });

            function fillModes() {
                var c = targets[$("#gl-target").val()] || {};
                var allowed = (c.allowed_modes || "mr").split(",").filter(function (x) { return x; });
                $("#gl-mode").html(allowed.map(function (m) {
                    return '<option value="' + m + '"' + (m === c.mode ? " selected" : "") + ">" + esc(modeLabel(m)) + "</option>";
                }).join(""));
                var sec = (res.secrets || {})[$("#gl-target").val()] || {};
                $("#gl-secret").text(sec.token ? t("gl_lang_info", c.lang, c.url) : t("gl_no_token"));
                $("#gl-run, #gl-dry").prop("disabled", !sec.token);
            }
            $("#gl-target").on("change", fillModes);
            fillModes();

            function busy(on) { $("#gl-run, #gl-dry, #gl-zip").prop("disabled", on); }

            function run(dry) {
                var target = $("#gl-target").val();
                if (!dry && !window.confirm(t("gl_confirm", target, modeLabel($("#gl-mode").val())))) { return; }
                busy(true);
                $("#gl-out").empty();
                $("#gl-msg").removeClass("codex-error").text(t("gl_job_queued"));
                api("gitlab_export", "POST", { target: target, mode: $("#gl-mode").val(), dry_run: dry ? 1 : 0,
                                              with_site: $("#gl-site").is(":checked") ? 1 : 0 })
                    .done(function (r) {
                        follow(r.job.id, function (m) { $("#gl-msg").text(m); }, function (job) {
                            busy(false);
                            $("#gl-msg").text("");
                            $("#gl-out").html(resultHtml(job));
                            fillModes();
                        });
                    })
                    .fail(function (xhr) { busy(false); $("#gl-msg").addClass("codex-error").text(errText(xhr)); });
            }
            $("#gl-dry").on("click", function () { run(true); });
            $("#gl-run").on("click", function () { run(false); });
            $("#gl-zip").on("click", function () {
                busy(true);
                $("#gl-msg").removeClass("codex-error").text(t("gl_zipping"));
                var folder = ($("#gl-folder").val() || "").trim();
                var image = ($("#gl-image").val() || "").trim().replace(/^["'«\s]+|["'»\s]+$/g, "");
                if ($("#gl-folder").length) {
                    $("#gl-image").val(image);
                    try {
                        window.localStorage.setItem("codex_gl_zip_folder", folder);
                        window.localStorage.setItem("codex_gl_zip_image", image);
                    } catch (e) { /* stockage indisponible */ }
                }
                api("gitlab_zip", "POST", { target: $("#gl-target").val() || "", with_site: $("#gl-site").is(":checked") ? 1 : 0,
                                            site_build: $("#gl-sb").val() || "", folder: folder, image: image,
                                            root_ci: $("#gl-rootci").length && !$("#gl-rootci").is(":checked") ? 0 : 1 })
                    .done(function (r) { download(r); $("#gl-msg").text(t("gl_zipped", r.filename, r.files)); })
                    .fail(function (xhr) { $("#gl-msg").addClass("codex-error").text(errText(xhr)); })
                    .always(function () { busy(false); fillModes(); });
            });
        });  // échec (403 : pas de capacité codex_gitlab) : aucun bouton
    }

    // ===================================================================================== configuration
    var FIELDS = [
        ["conn", [["name", "text"], ["url", "text"], ["project", "text"], ["folder", "text"], ["branch", "text"], ["token", "password"],
                  ["proxy_url", "text"], ["proxy_user", "text"], ["proxy_password", "password"], ["ca_file", "text"],
                  ["verify_ssl", "check"], ["timeout", "number"]]],
        ["pub", [["mode", "mode"], ["allowed_modes", "modes"], ["export_branch", "text"], ["lang", "lang"],
                 ["site_build", "sitebuild"], ["pages_url", "text"], ["description", "text"]]],
        ["sched", [["schedule_enabled", "check"], ["cron_schedule", "text"], ["run_as", "text"], ["schedule_mode", "mode"]]]
    ];

    /** Section de la page Configuration. opts.readonly : cibles et historique affichés sans les boutons de
     *  configuration (profil sans capacité de configuration des cibles, ex. Data management). */
    function initConfig(root, opts) {
        var $root = $(root);
        var RO = !!(opts && opts.readonly);
        var state = { targets: {}, secrets: {}, defaults: {}, history: [], edit: null };

        function load() {
            $root.html('<p class="cfg-help">' + esc(t("cfg_loading")) + "</p>");
            api("gitlab_targets", "GET").done(function (r) {
                state.targets = r.targets || {};
                state.secrets = r.secrets || {};
                state.defaults = r.defaults || {};
                state.history = r.history || [];
                state.prefix = r.saved_prefix || "";
                render();
            }).fail(function (xhr) {
                $root.html('<div class="cfg-section"><h3>' + esc(t("gl_cfg_title")) + '</h3><p class="cfg-warn">' +
                    esc(xhr.status === 403 ? t("gl_forbidden") : errText(xhr)) + "</p></div>");
            });
        }

        function lastExport(name) {
            return state.history.filter(function (e) { return e.target === name; })[0];
        }

        function render() {
            var names = Object.keys(state.targets).sort();
            var h = ['<div class="cfg-section"><h3>' + esc(t("gl_cfg_title")) + "</h3>",
                '<p class="cfg-help">' + t("gl_cfg_help") + "</p>"];
            if (names.length) {
                h.push('<div class="cfg-table-wrap"><table class="table table-chrome cfg-table"><thead><tr>' +
                    ["gl_col_name", "gl_col_project", "gl_col_branch", "gl_col_modes", "gl_col_lang", "gl_col_token", "gl_col_sched", "gl_col_last", ""]
                        .map(function (k) { return "<th>" + (k ? esc(t(k)) : "") + "</th>"; }).join("") + "</tr></thead><tbody>");
                names.forEach(function (n) {
                    var c = state.targets[n], s = state.secrets[n] || {}, le = lastExport(n);
                    h.push("<tr><td><b>" + esc(n) + "</b>" + (c.description ? '<div class="cfg-muted">' + esc(c.description) + "</div>" : "") + "</td>" +
                        "<td>" + esc(c.url) + "<br><code>" + esc(c.project) + (c.folder ? " / " + esc(c.folder) : "") + "</code>" + (c.proxy_url ? '<div class="cfg-muted">' + esc(t("gl_via_proxy", c.proxy_url)) + "</div>" : "") + "</td>" +
                        "<td>" + esc(c.branch) + (c.allowed_modes.indexOf("mr") >= 0 ? '<div class="cfg-muted">← ' + esc(c.export_branch) + "</div>" : "") + "</td>" +
                        "<td>" + esc(c.allowed_modes.split(",").map(modeLabel).join(", ")) + "</td>" +
                        "<td>" + esc(c.lang) + "</td>" +
                        '<td class="' + (s.token ? "cfg-ok" : "cfg-bad") + '">' + esc(s.token ? t("gl_token_set") : t("gl_token_missing")) + "</td>" +
                        "<td>" + (c.schedule_enabled === "1" ? '<span class="cfg-ok">' + esc(t("gl_sched_on", c.cron_schedule, c.run_as)) + "</span>"
                            : '<span class="cfg-muted">' + esc(t("gl_sched_off")) + "</span>") + "</td>" +
                        "<td>" + (le ? esc(le.time + " · " + (le.state === "error" ? t("gl_state_error") : le.status || "")) : "") + "</td>" +
                        (RO ? "<td></td></tr>" : '<td><button class="btn gl-edit" data-n="' + esc(n) + '">' + esc(t("gl_btn_edit")) + "</button> " +
                        '<button class="btn gl-test" data-n="' + esc(n) + '">' + esc(t("gl_btn_test")) + "</button> " +
                        '<button class="btn gl-del" data-n="' + esc(n) + '">' + esc(t("gl_btn_delete")) + "</button></td></tr>"));
                });
                h.push("</tbody></table></div>");
            } else {
                h.push('<p class="cfg-warn">' + esc(t("gl_none")) + "</p>");
            }
            h.push(RO ? '<p class="cfg-muted">' + esc(t("cfg_targets_ro")) + "</p>" :
                '<p><button class="btn btn-primary" id="gl-new">' + esc(t("gl_btn_new")) + '</button> <span id="gl-cfg-msg" class="cfg-status"></span></p>');
            h.push('<div id="gl-form"></div><div id="gl-test-out"></div>');
            // Historique
            h.push("<h4>" + esc(t("gl_hist_title")) + "</h4>");
            if (state.history.length) {
                h.push('<div class="cfg-table-wrap"><table class="table table-chrome cfg-table"><thead><tr>' +
                    ["gl_h_time", "gl_col_name", "gl_h_user", "gl_h_trigger", "gl_col_modes", "gl_h_result", "gl_h_files", "gl_h_links"]
                        .map(function (k) { return "<th>" + esc(t(k)) + "</th>"; }).join("") + "</tr></thead><tbody>" +
                    state.history.map(function (e) {
                        var c = e.counts || {};
                        return "<tr><td>" + esc(e.time) + "</td><td>" + esc(e.target) + "</td><td>" + esc(e.user) + "</td><td>" +
                            esc(e.trigger === "scheduled" ? t("gl_trigger_sched") : t("gl_trigger_manual")) + "</td><td>" + esc(modeLabel(e.mode)) +
                            (e.dry_run ? " (" + esc(t("gl_dry")) + ")" : "") + "</td><td" + (e.state === "error" ? ' class="cfg-bad"' : "") + ">" +
                            esc(e.state === "error" ? e.error : e.status) + "</td><td>" +
                            (e.counts ? esc("+" + (c.create || 0) + " ~" + (c.update || 0) + " -" + (c["delete"] || 0)) : "") + "</td><td>" +
                            link(e.commit, "commit") + " " + link(e.mr, "MR") + "</td></tr>";
                    }).join("") + "</tbody></table></div>");
            } else {
                h.push('<p class="cfg-muted">' + esc(t("gl_hist_none")) + "</p>");
            }
            h.push("</div>");
            $root.html(h.join(""));
        }

        function input(k, type, c, isNew) {
            var v = c[k] === undefined ? "" : c[k];
            var lbl = '<label class="gl-lbl">' + esc(t("gl_f_" + k)) + "</label>";
            var help = t("gl_fh_" + k);
            help = help === "gl_fh_" + k ? "" : '<div class="cfg-muted">' + esc(help) + "</div>";
            var f;
            if (type === "check") {
                f = '<input type="checkbox" data-k="' + k + '"' + (v === "1" ? " checked" : "") + ">";
            } else if (type === "mode") {
                f = '<select data-k="' + k + '">' + ["mr", "commit"].map(function (m) {
                    return '<option value="' + m + '"' + (v === m ? " selected" : "") + ">" + esc(modeLabel(m)) + "</option>";
                }).join("") + "</select>";
            } else if (type === "modes") {
                f = ["mr", "commit"].map(function (m) {
                    return '<label class="st-lbl"><input type="checkbox" data-mode="' + m + '"' + (v.split(",").indexOf(m) >= 0 ? " checked" : "") +
                        "> " + esc(modeLabel(m)) + "</label>";
                }).join(" ");
            } else if (type === "sitebuild") {
                f = '<select data-k="site_build">' + ["ci", "splunk"].map(function (m) {
                    return '<option value="' + m + '"' + ((v || "ci") === m ? " selected" : "") + ">" + esc(t("gl_sb_" + m)) + "</option>";
                }).join("") + "</select>";
            } else if (type === "lang") {
                // « target_lang » : le paramètre « lang » des appels REST est la langue de l'interface.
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
            return '<div class="gl-row">' + lbl + "<div>" + f + help + "</div></div>";
        }

        function openForm(name) {
            var isNew = !name;
            var c = $.extend({}, state.defaults, isNew ? {} : state.targets[name], { name: name || "" });
            var h = ['<div class="cfg-section gl-form"><h3>' + esc(isNew ? t("gl_form_new") : t("gl_form_edit", name)) + "</h3>"];
            FIELDS.forEach(function (g) {
                h.push("<h4>" + esc(t("gl_g_" + g[0])) + "</h4>");
                if (g[0] === "sched") { h.push('<p class="cfg-warn">' + esc(t("gl_sched_note", state.prefix + (name || "<cible>"))) + "</p>"); }
                g[1].forEach(function (f) { h.push(input(f[0], f[1], c, isNew)); });
            });
            h.push('<p><button class="btn btn-primary" id="gl-save">' + esc(t("gl_btn_save")) + '</button> <button class="btn" id="gl-cancel">' +
                esc(t("gl_btn_cancel")) + '</button> <span id="gl-form-msg" class="cfg-status"></span></p></div>');
            $("#gl-form").html(h.join(""));
            $("#gl-test-out").empty();
        }

        function collect() {
            var d = {};
            $("#gl-form [data-k]").each(function () {
                var $i = $(this), k = $i.data("k");
                d[k] = $i.is(":checkbox") ? ($i.is(":checked") ? (k === "clear_proxy_password" ? 1 : "1") : (k === "clear_proxy_password" ? 0 : "0")) : $.trim($i.val());
            });
            d.allowed_modes = $("#gl-form [data-mode]:checked").map(function () { return $(this).data("mode"); }).get().join(",");
            if (!d.token) { delete d.token; }
            if (!d.proxy_password) { delete d.proxy_password; }
            return d;
        }

        function testHtml(r) {
            if (!r.ok) { return '<p class="cfg-bad">' + esc(t("gl_test_ko", r.error)) + "</p>"; }
            var d = r.diag, w = [];
            var lvl = { 10: "Guest", 15: "Planner", 20: "Reporter", 30: "Developer", 40: "Maintainer", 50: "Owner" }[d.access_level] || d.access_level;
            var h = ['<p class="cfg-ok">' + esc(t("gl_test_ok", d.project, lvl)) + " " + link(d.web_url, d.web_url) + "</p><ul class=\"cfg-help\">"];
            h.push("<li>" + esc(t("gl_test_branch", d.branch, d.branch_exists ? t("gl_yes") : t("gl_no"), d.branch_protected ? t("gl_yes") : t("gl_no"),
                d.can_push === null ? "?" : d.can_push ? t("gl_yes") : t("gl_no"))) + "</li>");
            if (d.token) {
                h.push("<li>" + esc(t("gl_test_token", d.token.name || "", (d.token.scopes || []).join(", "), d.token.expires_at || "—")) + "</li>");
                if ((d.token.scopes || []).indexOf("api") < 0) { w.push(t("gl_warn_scope")); }
            }
            if (!d.branch_exists) { w.push(t("gl_warn_branch")); }
            var c = state.targets[r.name] || {};
            if ((c.allowed_modes || "").indexOf("commit") >= 0 && d.branch_exists && d.can_push === false) { w.push(t("gl_warn_push")); }
            if (d.access_level && d.access_level < 30) { w.push(t("gl_warn_role")); }
            h.push("</ul>");
            w.forEach(function (x) { h.push('<p class="cfg-warn">⚠ ' + esc(x) + "</p>"); });
            return h.join("");
        }

        $root.on("click", "#gl-new", function () { openForm(null); });
        $root.on("click", ".gl-edit", function () { openForm($(this).data("n")); });
        $root.on("click", "#gl-cancel", function () { $("#gl-form").empty(); });
        $root.on("click", "#gl-save", function () {
            var d = collect();
            $("#gl-form-msg").removeClass("cfg-bad").text(t("cfg_saving"));
            api("gitlab_target_save", "POST", d).done(function (r) {
                var s = r.schedule || {};
                load();
                setTimeout(function () {
                    $("#gl-cfg-msg").removeClass("cfg-bad").addClass("cfg-ok").text(t("gl_saved", r.saved) +
                        (s.ok === false ? " " + t("gl_sched_err", s.error) : ""));
                }, 400);
            }).fail(function (xhr) { $("#gl-form-msg").addClass("cfg-bad").text(errText(xhr)); });
        });
        $root.on("click", ".gl-del", function () {
            var n = $(this).data("n");
            if (!window.confirm(t("gl_confirm_delete", n))) { return; }
            api("gitlab_target_delete", "POST", { name: n }).done(load)
                .fail(function (xhr) { $("#gl-cfg-msg").addClass("cfg-bad").text(errText(xhr)); });
        });
        $root.on("click", ".gl-test", function () {
            var n = $(this).data("n");
            $("#gl-test-out").html('<p class="cfg-help">' + esc(t("gl_testing", n)) + "</p>");
            api("gitlab_test", "POST", { name: n }).done(function (r) {
                r.name = n;
                $("#gl-test-out").html('<div class="cfg-section"><h4>' + esc(t("gl_test_title", n)) + "</h4>" + testHtml(r) + "</div>");
            }).fail(function (xhr) { $("#gl-test-out").html('<p class="cfg-bad">' + esc(errText(xhr)) + "</p>"); });
        });
        load();
    }

    return { initDashboard: initDashboard, initConfig: initConfig };
});
