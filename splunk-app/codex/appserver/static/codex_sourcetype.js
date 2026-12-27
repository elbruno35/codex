/* codex — vue « Explorer un sourcetype ».
 *
 * Rôle du fichier (chargé par la vue codex_sourcetype via l'attribut script="codex_sourcetype.js") :
 *  - filtres présentés comme ceux de la documentation des TA (barre au-dessus du panneau) : technologie,
 *    sourcetype (ceux de la technologie choisie ; une ligne par source documentée à part, « sourcetype
 *    [source::valeur] », pour un TA déclaré « distinction par source »), champ, sourcetypes natifs ;
 *    sourcetypes connus lus par la route REST /services/codex/sourcetypes ;
 *  - onglet « Champs » : pour le champ demandé, toutes ses déclarations dans l'ordre d'exécution Splunk,
 *    avec leur effet et la déclaration retenue (route /explain) ; sans champ, la liste de tous les champs ;
 *  - onglet « Traitement du log » : entrées, chaînes d'indexation, réécritures et stanzas de recherche ;
 *  - onglet « Tester un log » : envoie un log d'exemple (route POST /test) et affiche chaque étape
 *    (indexation puis recherche) et la valeur finale de chaque champ, avec la déclaration qui l'a produite.
 * Paramètres d'URL : ?st=<sourcetype ou unité>&field=<champ>&tech=<clé> (lien direct depuis une autre page).
 * Compatible ES5 (navigateurs pris en charge par Splunk 9.4). */

// require() de RequireJS : charge les modules listés puis appelle la fonction avec eux, dans le même ordre.
// Module de traduction chargé sous un nom propre à l'app, avec la version de l'app dans l'URL (?v=…) :
// sans cela, le navigateur garde en cache l'ancienne version du dictionnaire après une mise à jour de l'app
// (les modules RequireJS ne profitent pas du numéro de build de app.conf) et affiche les clés brutes.
requirejs.config({ paths: { "codex/i18n": "../app/codex/codex_i18n.js?v=3.4.2", "codex/prefs": "../app/codex/codex_prefs.js?v=3.4.2" } });

require([
    // jQuery fourni par Splunk Web : DOM et requêtes AJAX.
    "jquery",
    // Utilitaires Splunk Web : make_url() (préfixe d'URL/locale) et getFormKey() (jeton anti-CSRF).
    "splunk.util",
    // Module de traduction de l'app (FR/EN).
    "codex/i18n",
    // Attend que le tableau de bord soit construit (élément #st-root présent).
    "splunkjs/mvc/simplexml/ready!"
], function ($, splunkUtil, I18N) {
    "use strict";

    var t = I18N.t;          // traduction d'une clé du dictionnaire
    var LANG = I18N.lang;    // « fr » ou « en » : transmis au serveur (textes produits par le moteur)
    I18N.applyView("codex_sourcetype");

    // État de la page : liste des sourcetypes, sélection courante, derniers résultats et onglet affiché.
    var state = { list: [], st: "", field: "", explain: null, test: null, tab: "fields", tech: "", autoSource: "" };

    /** URL d'appel à splunkd via le relais de Splunk Web (réponse JSON). */
    function url(path) {
        return splunkUtil.make_url("/splunkd/__raw" + path) + (path.indexOf("?") < 0 ? "?" : "&") + "output_mode=json";
    }

    /** En-têtes communs : jeton anti-CSRF (POST) et marquage AJAX. */
    function headers() {
        return { "X-Splunk-Form-Key": splunkUtil.getFormKey(), "X-Requested-With": "XMLHttpRequest" };
    }

    /** Échappe une valeur pour l'insérer dans du HTML. */
    function esc(s) {
        return $("<div/>").text(s === null || s === undefined ? "" : String(s)).html();
    }

    /** Provenance courte d'une déclaration : « app/dir/props.conf [stanza] l.N ». */
    function where(w) {
        if (!w || !w.app) { return ""; }
        var s = w.app + (w.dir ? "/" + w.dir : "") + (w.conf ? "/" + w.conf + ".conf" : "");
        if (w.stanza) { s += " [" + w.stanza + "]"; }
        if (w.line !== undefined && w.line !== "" && w.line !== "-") { s += " l." + w.line; }
        if (w.transform && w.transform_where) {
            s += " → " + w.transform_where.app + "/" + w.transform_where.dir + "/transforms.conf [" + w.transform + "]";
            if (w.transform_where.line) { s += " l." + w.transform_where.line; }
        }
        return s;
    }

    /** Message d'état (en haut de page) ; err = true pour une erreur. */
    function status(msg, err) {
        $("#st-status").text(msg || "").toggleClass("codex-error", !!err);
    }

    /** Lit un paramètre de l'URL de la page. */
    function param(name) {
        var m = new RegExp("[?&]" + name + "=([^&]*)").exec(window.location.search || "");
        return m ? decodeURIComponent(m[1].replace(/\+/g, " ")) : "";
    }

    /** Message d'erreur lisible à partir d'une réponse AJAX en échec. */
    function ajaxError(xhr) {
        try {
            var r = JSON.parse(xhr.responseText);
            return r.error || xhr.statusText;
        } catch (e) {
            return xhr.statusText || "HTTP " + xhr.status;
        }
    }

    // ------------------------------------------------------------------------------------------ squelette
    /** Barre de filtres, présentée comme celle de la documentation des TA : placée au-dessus du panneau (même
     *  emplacement que les entrées d'un tableau de bord Splunk), libellé au-dessus de chaque entrée. */
    function fieldset() {
        var h = ['<div class="codex-fieldset" id="st-fieldset">'];
        h.push('<div class="codex-input"><label for="st-tech">' + esc(t("st_label_tech")) + '</label><select id="st-tech"></select></div>');
        h.push('<div class="codex-input codex-input-wide"><label for="st-st">' + esc(t("st_label_st")) +
               '</label><select id="st-st"></select></div>');
        h.push('<div class="codex-input"><label for="st-field">' + esc(t("st_label_field")) + '</label><input type="text" id="st-field" list="st-fields" autocomplete="off" placeholder="' +
               esc(t("st_ph_field")) + '"><datalist id="st-fields"></datalist></div>');
        // Sourcetypes natifs Splunk (etc/system, apps exclues) non utilisés : masqués sauf demande.
        h.push('<div class="codex-input codex-input-check"><label><input type="checkbox" id="st-native"> ' + esc(t("st_show_native")) + "</label></div>");
        h.push('<span id="st-status" class="codex-hint"></span></div>');
        var $fs = $(h.join(""));
        // Splunk : avant la ligne du tableau de bord ; site GitLab Pages : avant le panneau.
        var $row = $("#st-root").closest(".dashboard-row, .site-panel");
        if ($row.length) { $fs.insertBefore($row); } else { $fs.prependTo($("#st-root").parent()); }
    }

    function skeleton() {
        var h = [];
        fieldset();
        h.push('<div id="st-head" class="st-head"></div>');
        h.push('<div id="codex-tabs">');
        [["fields", "st_tab_fields"], ["proc", "st_tab_proc"], ["test", "st_tab_test"]].forEach(function (x) {
            h.push('<button class="codex-tab" data-tab="' + x[0] + '">' + esc(t(x[1])) + "</button>");
        });
        h.push("</div>");
        // Chaque onglet commence par ses règles (une par ligne), puis son contenu (rempli après chargement).
        h.push('<div id="st-pane-fields" class="st-pane">' + I18N.rulesHtml("st_rules_fields") + '<div id="st-fields-out"></div></div>');
        h.push('<div id="st-pane-proc" class="st-pane">' + I18N.rulesHtml("st_rules_proc") + '<div id="st-proc-out"></div></div>');
        h.push('<div id="st-pane-test" class="st-pane">' + I18N.rulesHtml("st_rules_test") + testForm() + '<div id="st-test-out"></div></div>');
        $("#st-root").html(h.join(""));
        $("#st-tech").on("change", function () { state.tech = $(this).val(); fillSourcetypes(); });
        $("#st-st").on("change", function () { load(); });
        $("#st-field").on("change", function () { load(); });
        $("#st-field").on("keydown", function (e) { if (e.which === 13) { load(); } });
        $("#codex-tabs").on("click", ".codex-tab", function () { showTab($(this).data("tab")); });
        $("#st-run").on("click", runTest);
        $("#st-root").on("click", ".st-pick", function (e) {
            e.preventDefault();
            $("#st-field").val($(this).data("f"));
            load();
        });
        $("#st-root").on("change", "#st-all-steps", function () { renderTest(); });
        $("#st-native").on("change", function () { loadList(); });
        showTab(state.tab);
    }

    function showTab(tab) {
        state.tab = tab;
        $(".codex-tab").removeClass("active").filter('[data-tab="' + tab + '"]').addClass("active");
        $(".st-pane").hide();
        $("#st-pane-" + tab).show();
    }

    function testForm() {
        return '<div class="cfg-section">' +
            '<textarea id="st-raw" class="cfg-textarea st-raw" rows="6" placeholder="' + esc(t("st_ph_raw")) + '"></textarea>' +
            '<div class="st-bar"><label class="st-lbl">host <input id="st-host" class="st-input st-input-small"></label>' +
            '<label class="st-lbl">source <input id="st-source" class="st-input"></label>' +
            '<label class="st-lbl"><input type="checkbox" id="st-all-steps"> ' + esc(t("st_all_steps")) + "</label>" +
            '<button id="st-run" class="btn btn-primary">' + esc(t("st_btn_test")) + "</button></div></div>";
    }

    // ------------------------------------------------------------------------------------------ chargement
    /** Unité documentée : le sourcetype, ou « sourcetype [source::valeur] » (source documentée à part). */
    function unitName(st, src) { return src ? st + " [source::" + src + "]" : st; }
    function parseUnit(u) {
        var m = /^(.*\S) \[source::(.+)\]$/.exec(u || "");
        return m ? { st: m[1], source: m[2] } : { st: u || "", source: "" };
    }

    /** Liste des technologies (sélecteur « Technologie ») : toutes, chaque technologie, sans technologie. */
    function fillTechs() {
        var techs = {}, none = 0;
        state.list.forEach(function (s) {
            if (s.tech_key) { techs[s.tech_key] = techs[s.tech_key] || { name: s.tech, n: 0 }; techs[s.tech_key].n += 1; } else { none += 1; }
        });
        var keys = Object.keys(techs).sort(function (a, b) { return techs[a].name.toLowerCase() < techs[b].name.toLowerCase() ? -1 : 1; });
        var opts = ['<option value="">' + esc(t("st_all_techs", state.list.length)) + "</option>"];
        keys.forEach(function (k) { opts.push('<option value="' + esc(k) + '">' + esc(techs[k].name + " (" + techs[k].n + " st)") + "</option>"); });
        if (none) { opts.push('<option value="-">' + esc(t("st_no_tech", none)) + "</option>"); }
        $("#st-tech").html(opts.join(""));
        if (state.tech && state.tech !== "-" && !techs[state.tech]) { state.tech = ""; }
        $("#st-tech").val(state.tech);
    }

    /** Sourcetypes de la technologie choisie (sélecteur « Sourcetype ») ; chaque source documentée à part suit
     *  son sourcetype. La sélection courante est gardée si elle appartient encore à la liste. */
    function fillSourcetypes() {
        var cur = $("#st-st").val() || state.st;
        var keep = false;
        var opts = ['<option value="">' + esc(t("st_choose_st")) + "</option>"];
        state.list.forEach(function (s) {
            if (state.tech === "-" ? s.tech_key : state.tech && s.tech_key !== state.tech) { return; }
            // Infobulle : technologie, rôles et ORIGINE (pourquoi ce sourcetype est listé).
            var tip = (s.tech ? s.tech + " · " : "") + (s.roles || []).join(", ") +
                ((s.origins || []).length ? " — " + s.origins.join(" ; ") : "");
            [""].concat(s.sources || []).forEach(function (src) {
                var u = unitName(s.sourcetype, src);
                if (u === cur) { keep = true; }
                opts.push('<option value="' + esc(u) + '" title="' + esc(tip) + '">' + esc(u) + "</option>");
            });
        });
        $("#st-st").html(opts.join(""));
        $("#st-st").val(keep ? cur : "");
    }

    function loadList() {
        status(t("st_loading"));
        var native = $("#st-native").is(":checked");
        $.ajax({ url: url("/services/codex/sourcetypes?lang=" + LANG + (native ? "&native=1" : "")), headers: headers(), dataType: "json" })
            .done(function (r) {
                state.list = r.sourcetypes || [];
                status(native || !r.native_hidden ? t("st_count", state.list.length) : t("st_count_hidden", state.list.length, r.native_hidden));
                var st = param("st"), f = param("field");
                if (st && !state.explain) {
                    // Lien direct : technologie du sourcetype demandé (ou ?tech=), puis sélection et chargement.
                    var item = state.list.filter(function (x) { return x.sourcetype === parseUnit(st).st; })[0];
                    state.tech = param("tech") || (item && item.tech_key) || "";
                    state.st = st;
                    $("#st-field").val(f);
                }
                fillTechs();
                fillSourcetypes();
                if (st && !state.explain && $("#st-st").val()) { load(); }
            })
            .fail(function (xhr) { status(ajaxError(xhr), true); });
    }

    function load() {
        var st = $.trim($("#st-st").val() || "");
        var f = $.trim($("#st-field").val());
        if (!st) { status(t("st_need_st"), true); return; }
        state.st = st;
        state.field = f;
        // Source documentée à part : proposée dans le testeur (champ source) tant que l'utilisateur ne l'a pas changée.
        var src = parseUnit(st).source;
        if (!$.trim($("#st-source").val()) || $("#st-source").val() === state.autoSource) { $("#st-source").val(src); }
        state.autoSource = src;
        status(t("st_loading"));
        $.ajax({ url: url("/services/codex/explain?lang=" + LANG + "&sourcetype=" + encodeURIComponent(st) +
                         (f ? "&field=" + encodeURIComponent(f) : "")), headers: headers(), dataType: "json" })
            .done(function (r) {
                state.explain = r;
                status(t("st_count", state.list.length));
                renderHead();
                renderFields();
                renderProc();
                if (state.test && state.test.input !== st) { state.test = null; $("#st-test-out").empty(); }
                renderTest();
            })
            .fail(function (xhr) { status(ajaxError(xhr), true); });
    }

    function renderHead() {
        var d = state.explain;
        var h = '<span class="st-name">' + esc(d.sourcetype) + "</span>";
        if (d.source) { h += ' <span class="st-chip st-chip-info">source::' + esc(d.source) + "</span>"; }
        if (d.tech) { h += ' <span class="st-chip">' + esc(t("st_tech")) + " : " + esc(d.tech) + "</span>"; }
        if (!d.source && (d.sources || []).length) {
            h += ' <span class="st-chip" title="' + esc(d.sources.join("\n")) + '">' + esc(t("st_common_fields", d.sources.length)) + "</span>";
        }
        (d.processing.roles || []).forEach(function (r) { h += ' <span class="st-chip">' + esc(r) + "</span>"; });
        if (!d.known) { h += ' <span class="st-chip st-chip-warn">' + esc(t("st_unknown")) + "</span>"; }
        // Origine du sourcetype (props.conf de tel TA, lookup des relais, input, réécriture, natif Splunk).
        var item = state.list.filter(function (x) { return x.sourcetype === d.sourcetype; })[0];
        if (item && item.origins && item.origins.length) {
            h += '<div class="cfg-muted st-origins">' + esc(t("st_origin")) + " " + item.origins.map(esc).join(" · ") + "</div>";
        }
        $("#st-head").html(h);
        $("#st-fields").html((d.all_fields || []).map(function (f) { return '<option value="' + esc(f) + '">'; }).join(""));
    }

    // ------------------------------------------------------------------------------------------ onglet Champs
    function declRows(decls) {
        var h = ['<table class="table table-chrome st-table"><thead><tr><th>' + [t("st_col_step"), t("st_col_method"),
            t("st_col_key"), t("st_col_where"), t("st_col_config"), t("st_col_effect")].map(esc).join("</th><th>") +
            "</th></tr></thead><tbody>"];
        decls.forEach(function (x) {
            var cfg = esc(x.config);
            if (x.transforms && x.transforms.length) {
                // Transforms du REPORT repliés (liste longue) : déplier pour voir REGEX / FORMAT de chacun.
                cfg = "<details><summary>" + esc(t("st_n_transforms", x.transforms.length)) + '</summary><ol class="st-tlist">' +
                    x.transforms.map(function (tr) { return "<li><code>" + esc(tr) + "</code></li>"; }).join("") + "</ol></details>";
            }
            var eff = esc(x.status);
            (x.losers || []).forEach(function (o) {
                eff += '<div class="st-loser">' + esc(t("st_loser", o.app + "/" + o.dir + (o.stanza ? " [" + o.stanza + "]" : "") +
                                                     " l." + o.line, (o.value || "").substring(0, 160))) + "</div>";
            });
            h.push('<tr class="' + (x.retained ? "st-retained" : "") + '"><td class="st-num">' + esc(x.step) +
                   (x.retained ? ' <span class="st-ok">✔ ' + esc(t("st_retained")) + "</span>" : "") +
                   "</td><td>" + esc(x.method) + "</td><td><code>" + esc(x.key) + "</code>" +
                   (x.stanza && x.stanza !== state.explain.sourcetype ? '<div class="cfg-muted">[' + esc(x.stanza) + "]</div>" : "") +
                   "</td><td>" + esc(where(x.where)) + '</td><td class="st-cfg">' + cfg + "</td><td>" + eff + "</td></tr>");
        });
        h.push("</tbody></table>");
        return h.join("");
    }

    function renderFields() {
        var d = state.explain;
        var h = [];
        if (state.field) {
            if (!d.fields.length) {
                h.push('<p class="cfg-warn">' + esc(t("st_no_field", state.field)) + "</p>");
            }
            d.fields.forEach(function (f) {
                h.push('<div class="cfg-section"><h3>' + esc(f.field) + ' <span class="cfg-count">' +
                       esc(t("st_n_decl", f.decls.length)) + "</span></h3>");
                var ret = f.decls.filter(function (x) { return x.retained; })[0];
                if (ret) {
                    h.push('<p class="st-summary">' + esc(t("st_retained_is", ret.step, ret.method, ret.key, where(ret.where))) + "</p>");
                }
                h.push(declRows(f.decls) + "</div>");
            });
        } else {
            h.push('<p class="cfg-help">' + esc(t("st_pick_field")) + "</p>");
            h.push('<table class="table table-chrome st-table"><thead><tr><th>' + [t("st_col_field"), t("st_col_ndecl"),
                t("st_col_retained")].map(esc).join("</th><th>") + "</th></tr></thead><tbody>");
            d.fields.forEach(function (f) {
                var ret = f.decls.filter(function (x) { return x.retained; })[0];
                h.push('<tr><td><a href="#" class="st-pick" data-f="' + esc(f.field) + '">' + esc(f.field) + "</a></td><td>" +
                       f.decls.length + "</td><td>" + (ret ? esc("#" + ret.step + " " + ret.method + " " + ret.key + " — " +
                       (ret.where.app || "")) : "") + "</td></tr>");
            });
            h.push("</tbody></table>");
        }
        // Toutes les étapes de recherche, dans l'ordre d'exécution.
        h.push('<details class="st-rules"><summary>' + esc(t("st_all_search_steps", d.steps.length)) + "</summary>");
        h.push('<table class="table table-chrome st-table"><thead><tr><th>' + [t("st_col_step"), t("st_col_phase"),
            t("st_col_method"), t("st_col_key"), t("st_col_where"), t("st_col_fields")].map(esc).join("</th><th>") +
            "</th></tr></thead><tbody>");
        d.steps.forEach(function (s) {
            h.push("<tr><td>" + s.step + "</td><td>" + esc(s.phase === "index" ? t("st_phase_index") : t("st_phase_search")) +
                   "</td><td>" + esc(s.method) + "</td><td><code>" + esc(s.key) + "</code>" +
                   (s.condition ? '<div class="cfg-muted">' + esc(s.condition) + "</div>" : "") + "</td><td>" +
                   esc(where(s.where)) + "</td><td>" + esc((s.fields || []).join(", ")) + "</td></tr>");
        });
        h.push("</tbody></table></details>");
        $("#st-fields-out").html(h.join(""));
    }

    // ------------------------------------------------------------------------------------------ onglet Traitement
    function renderProc() {
        var d = state.explain, p = d.processing;
        var h = ['<div class="cfg-section"><h3>' + esc(t("st_paths")) + "</h3>"];
        if (!p.paths.length) {
            h.push('<p class="cfg-help">' + esc(t("st_no_path")) + "</p>");
        } else {
            h.push('<table class="table table-chrome st-table"><thead><tr><th>' + [t("st_col_entry"), t("st_col_type"),
                t("st_col_condition"), t("st_col_transform"), t("st_col_index")].map(esc).join("</th><th>") + "</th></tr></thead><tbody>");
            p.paths.forEach(function (r) {
                h.push("<tr><td>" + esc(r.entry) + "</td><td>" + esc(r.type) + '<div class="cfg-muted">' + esc(r.status) +
                       "</div></td><td>" + esc(r.condition) + "</td><td>" + esc(r.via) + "</td><td>" + (r.indexes || []).map(esc).join("<br>") + "</td></tr>");
            });
            h.push("</tbody></table>");
        }
        h.push("</div>");
        p.entries.forEach(function (e) {
            h.push('<div class="cfg-section"><h3>' + esc(t("st_entry_chain", e.entry)) + ' <span class="cfg-count">' +
                   esc(e.collection) + (e.indexes.length ? " · index " + e.indexes.join(", ") : "") + "</span></h3>");
            // Sourcetypes en sortie : une ligne par sortie, repliés au-delà de 5 (pivots qui redirigent beaucoup).
            var outs = e.outputs.map(function (o) {
                return "<li><b>" + esc(o.sourcetype) + "</b>" + (o.condition ? ' <span class="cfg-muted">' + esc(o.condition) + "</span>" : "") + "</li>";
            }).join("");
            h.push(e.outputs.length > 5 ?
                '<details><summary>' + esc(t("st_outputs")) + " " + e.outputs.length + '</summary><ul class="st-tlist">' + outs + "</ul></details>" :
                '<div class="cfg-help">' + esc(t("st_outputs")) + '<ul class="st-tlist">' + outs + "</ul></div>");
            if (e.steps.length) {
                h.push('<details><summary>' + esc(t("st_index_steps", e.steps.length)) + "</summary>");
                h.push('<table class="table table-chrome st-table"><thead><tr><th>' + [t("st_col_step"), t("st_col_key"),
                    t("st_col_config"), t("st_col_effect"), t("st_col_where")].map(esc).join("</th><th>") + "</th></tr></thead><tbody>");
                e.steps.forEach(function (s, i) {
                    h.push("<tr><td>" + (i + 1) + "</td><td><code>" + esc(s.key) + "</code></td><td>" + esc(s.value) + "</td><td>" +
                           esc(s.effect) + "</td><td>" + esc(where(s.where)) + "</td></tr>");
                });
                h.push("</tbody></table></details>");
            }
            h.push("</div>");
        });
        h.push('<div class="cfg-section"><h3>' + esc(t("st_search_stanzas")) + "</h3><ul>");
        d.search_stanzas.forEach(function (s) {
            h.push("<li><code>[" + esc(s.stanza) + "]</code> " + esc(s.condition || t("st_always")) + "</li>");
        });
        h.push("</ul></div>");
        $("#st-proc-out").html(h.join(""));
    }

    // ------------------------------------------------------------------------------------------ onglet Tester
    function runTest() {
        var st = parseUnit(state.st || $.trim($("#st-st").val() || "")).st;
        var raw = $("#st-raw").val();
        if (!st) { status(t("st_need_st"), true); return; }
        if (!$.trim(raw)) { status(t("st_need_raw"), true); return; }
        status(t("st_testing"));
        $.ajax({
            url: url("/services/codex/test"), type: "POST", headers: headers(), dataType: "json",
            contentType: "application/json",
            data: JSON.stringify({ sourcetype: st, raw: raw, host: $.trim($("#st-host").val()),
                                   source: $.trim($("#st-source").val()), lang: LANG })
        }).done(function (r) {
            state.test = r;
            status("");
            renderTest();
        }).fail(function (xhr) { status(ajaxError(xhr), true); });
    }

    function renderTest() {
        var r = state.test;
        if (!r) { return; }
        var showAll = $("#st-all-steps").is(":checked");
        var fl = (state.field || "").toLowerCase();
        var h = ['<div class="cfg-section"><h3>' + esc(t("st_test_result")) + "</h3><p>"];
        h.push('<span class="st-chip">' + esc(t("st_in_st")) + " : " + esc(r.input) + "</span> ");
        h.push('<span class="st-chip' + (r.final_sourcetype !== r.input ? " st-chip-info" : "") + '">' + esc(t("st_final_st")) +
               " : " + esc(r.final_sourcetype) + "</span> ");
        h.push('<span class="st-chip">index : ' + esc(r.index) + "</span> ");
        if (r.dropped) { h.push('<span class="st-chip st-chip-warn">' + esc(t("st_dropped")) + "</span>"); }
        h.push("</p>");
        (r.notes || []).forEach(function (n) { h.push('<p class="cfg-help">' + esc(n) + "</p>"); });
        if (r.raw !== undefined && $("#st-raw").val().replace(/\r\n/g, "\n").replace(/^\n+|\n+$/g, "") !== r.raw) {
            h.push('<p class="cfg-help">' + esc(t("st_raw_after")) + '</p><pre class="st-pre">' + esc(r.raw) + "</pre>");
        }
        // Verdict par champ : toutes les déclarations candidates (EXTRACT, REPORT, KV_MODE, FIELDALIAS, EVAL, LOOKUP)
        // dans l'ordre d'exécution et ce que chacune a donné sur CE log ; ✔ = celle qui fournit la valeur finale.
        // Champ demandé : affiché ouvert ; sinon, champs déclarés plusieurs fois, repliés.
        var traces = (r.field_trace || []).filter(function (ft) {
            return fl ? ft.field.toLowerCase() === fl : ft.entries.length > 1;
        });
        if (traces.length) {
            h.push("<h4>" + esc(fl ? t("st_verdict_title") : t("st_verdict_multi", traces.length)) + "</h4>");
            traces.forEach(function (ft) {
                var body = ['<table class="table table-chrome st-table"><thead><tr><th>' + [t("st_col_step"), t("st_col_method"),
                    t("st_col_key"), t("st_col_where"), t("st_col_results"), t("st_col_value")].map(esc).join("</th><th>") +
                    "</th></tr></thead><tbody>"];
                ft.entries.forEach(function (e) {
                    body.push('<tr class="' + (e.winner ? "st-retained" : (e.lost ? "st-lost" : "")) + '"><td class="st-num">' + e.step +
                              (e.winner ? ' <span class="st-ok">✔</span>' : "") + "</td><td>" + esc(e.method) + "</td><td><code>" +
                              esc(e.key) + '</code><div class="cfg-muted st-cfg">' + esc(e.config) + "</div></td><td>" + esc(where(e.where)) +
                              "</td><td>" + esc(e.outcome) + "</td><td><code>" + esc(e.value) + "</code></td></tr>");
                });
                body.push("</tbody></table>");
                var verdict = ft.winner_step ? t("st_verdict_win", ft.field, ft.value, ft.winner_step) : t("st_verdict_none", ft.field);
                if (fl) {
                    h.push('<p class="st-summary">' + esc(verdict) + "</p>" + body.join(""));
                } else {
                    h.push("<details><summary>" + esc(verdict + " — " + t("st_n_decl", ft.entries.length)) + "</summary>" + body.join("") + "</details>");
                }
            });
        } else if (fl) {
            h.push('<p class="cfg-warn">' + esc(t("st_no_field", state.field)) + "</p>");
        }
        // Champs obtenus.
        h.push("<h4>" + esc(t("st_fields_out", r.fields.length)) + "</h4>");
        h.push('<table class="table table-chrome st-table"><thead><tr><th>' + [t("st_col_field"), t("st_col_value"),
            t("st_col_step"), t("st_col_method"), t("st_col_key"), t("st_col_where")].map(esc).join("</th><th>") + "</th></tr></thead><tbody>");
        r.fields.forEach(function (f) {
            var hit = fl && f.field.toLowerCase() === fl;
            h.push('<tr class="' + (hit ? "st-retained" : "") + '"><td><b>' + esc(f.field) + "</b></td><td><code>" + esc(f.value) +
                   "</code></td><td>" + f.step + "</td><td>" + esc(f.method) + "</td><td><code>" + esc(f.key) + "</code></td><td>" +
                   esc(where(f.where)) + "</td></tr>");
        });
        h.push("</tbody></table>");
        // Étapes.
        // Étapes sans effet (regex sans correspondance, champ source absent…) masquées sauf demande.
        var steps = r.steps.filter(function (s) { return showAll || !s.noop; });
        h.push("<h4>" + esc(t("st_steps_out", steps.length, r.steps.length)) + "</h4>");
        h.push('<table class="table table-chrome st-table"><thead><tr><th>' + [t("st_col_step"), t("st_col_phase"), t("st_col_method"),
            t("st_col_key"), t("st_col_effect"), t("st_col_results"), t("st_col_where")].map(esc).join("</th><th>") + "</th></tr></thead><tbody>");
        steps.forEach(function (s) {
            var res = s.results.map(function (x) {
                var hit = fl && x.field.toLowerCase() === fl;
                return '<div class="' + (hit ? "st-hit" : "") + '"><b>' + esc(x.field) + "</b> = <code>" + esc(x.value) + "</code> — " + esc(x.action) + "</div>";
            }).join("");
            h.push("<tr><td>" + s.step + "</td><td>" + esc(s.phase === "index" ? t("st_phase_index") : t("st_phase_search")) + "</td><td>" +
                   esc(s.method) + "</td><td><code>" + esc(s.key) + '</code><div class="cfg-muted st-cfg">' + esc(s.config) + "</div></td><td>" +
                   esc(s.status) + "</td><td>" + res + "</td><td>" + esc(where(s.where)) + "</td></tr>");
        });
        h.push("</tbody></table></div>");
        $("#st-test-out").html(h.join(""));
    }

    skeleton();
    loadList();
});
