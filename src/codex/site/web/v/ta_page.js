/* codex — site statique, vue « Documentation des TA » : entrées et panneaux tableaux du tableau de bord
 * par défaut (codex_dashboard.xml), répartis dans les mêmes onglets que dans Splunk (Schémas, TA et alertes,
 * Collecte et index, Sourcetypes et CIM, Champs, Indexation). La barre d'onglets, les schémas, leurs onglets et
 * leurs règles sont affichés par le script de l'app lui-même (../app/codex/codex.js), piloté
 * par les mêmes jetons « tech », « st » et « tab_<onglet> ».
 * Données : technologies.json et <dossier>/technology.json (lignes de | codex exportées par l'app).
 * Différence assumée avec Splunk : le panneau des index ne montre que la configuration déclarée (pas
 * d'événements observés sur 7 jours). */
require(["jquery", "splunkjs/mvc", "codex/i18n", "site_tables", "splunk.util", "splunkjs/mvc/simplexml/ready!"],
    function ($, mvc, I18N, T) {
        "use strict";
        var t = I18N.t;
        var tokens = mvc.Components.get("default");
        var state = { data: null, champ: "*" };
        var panels = {};

        function param(name) {
            var mm = new RegExp("[?&]" + name + "=([^&]*)").exec(window.location.search || "");
            return mm ? decodeURIComponent(mm[1].replace(/\+/g, " ")) : "";
        }

        // Entrées (fieldset Simple XML) : technologie, sourcetype final ; filtre de champ dans son panneau.
        var $fs = $("#site-fieldset");
        $fs.html('<div class="site-input" id="input_tech"><label></label><select id="sel-tech"></select></div>' +
                 '<div class="site-input" id="input_st"><label></label><select id="sel-st"></select></div>' +
                 '<span id="site-status" class="codex-hint"></span>');
        $("#input_tech label").text(t("in_tech"));
        $("#input_st label").text(t("in_st"));

        function wildcard(pat, v) {
            if (!pat || pat === "*") { return true; }
            var re = new RegExp("^" + pat.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*") + "$", "i");
            return re.test(String(v || ""));
        }

        function finals() {
            return (state.data.tables.sourcetypes || []).filter(function (r) { return r.role === t("t_role_final"); });
        }

        function renderSt() {
            var cur = tokens.get("st") || "*";
            var $s = $("#sel-st").empty();
            $("<option/>", { value: "*", text: t("choice_all") }).appendTo($s);
            finals().map(function (r) { return r.sourcetype; }).sort().forEach(function (st) {
                $("<option/>", { value: st, text: st }).appendTo($s);
            });
            $s.val(cur);
            if ($s.val() !== cur) { $s.val("*"); tokens.set("st", "*"); }
        }

        // Source documentée à part (« sourcetype [source::valeur] ») : les tables exportées ne portent sous ce nom
        // que les champs propres à la source ; les champs communs sont sous le nom du sourcetype.
        function unitBase(st) {
            var m = /^(.*\S) \[source::(.+)\]$/.exec(st || "");
            return m ? m[1] : null;
        }

        function fieldRows() {
            var st = tokens.get("st") || "*";
            var base = unitBase(st);
            return (state.data.tables.fields || []).filter(function (r) {
                return (st === "*" || r.sourcetype === st || (base && r.sourcetype === base)) && wildcard(state.champ, r.champ);
            });
        }

        function cimRows() {
            var st = tokens.get("st") || "*";
            return (state.data.tables.cim || []).filter(function (r) { return st === "*" || r.sourcetype === st; })
                .sort(function (a, b) { return (parseFloat(a.pct) || 0) - (parseFloat(b.pct) || 0); });
        }

        // Onglets de la page : un bloc data-pagetab n'est affiché que si le jeton tab_<onglet> est posé (par codex.js).
        var TABS = ["figs", "ta", "collect", "st", "fields", "index"];
        function applyTabs() {
            $("[data-pagetab]").each(function () { $(this).toggle(!!tokens.get("tab_" + $(this).attr("data-pagetab"))); });
        }
        TABS.forEach(function (x) { tokens.on("change:tab_" + x, applyTabs); });

        function renderPanels() {
            var d = state.data;
            var tb = d.tables;
            var $c = $("#site-panels").empty();
            function pane(tab) { return $('<div/>', { "data-pagetab": tab }).appendTo($c); }
            // TA et alertes (le nombre d'alertes est affiché sur l'onglet : jeton nb_alerts, comme dans Splunk).
            var $ta = pane("ta");
            var row1 = $('<div class="site-row"/>').appendTo($ta);
            T.table({ title: t("t_dash_apps"), columns: ["TA", "libelle", "version", "role", "inputs_modulaires"],
                      rows: tb.apps, rename: "t_rename_apps", count: 10 }).appendTo(row1);
            var alerts = (tb.alerts || []).slice().sort(function (a, b) { return T.sevRank(a.severite) - T.sevRank(b.severite); });
            T.table({ title: t("t_dash_alerts"), columns: ["severite", "controle", "sourcetype", "constat", "emplacement"],
                      rows: alerts, rename: "t_rename_alerts", count: 10, colorize: ["severite"] }).appendTo(row1);
            tokens.set("nb_alerts", String(alerts.length));
            if ((tb.diverters || []).length) {
                T.table({ title: t("t_dash_diverters"), columns: ["TA", "technologies_ta", "source", "vers", "technologie_cible", "version"],
                          rows: tb.diverters, rename: "t_rename_diverters", count: 10 }).appendTo($ta);
            }
            // Collecte et index.
            var $col = pane("collect");
            var idx = (tb.indexes || []).slice().sort(function (a, b) {
                return (a.sourcetype + "\u0000" + a.index).localeCompare(b.sourcetype + "\u0000" + b.index);
            });
            T.table({ title: t("site_dash_indexes"), columns: ["sourcetype", "index", "condition", "origine", "entree"],
                      rows: idx, rename: "t_rename_indexes", count: 20 }).appendTo($col);
            var inputs = (tb.inputs || []).map(function (r) {
                return $.extend({}, r, { origine: r.hf, TA: r.app, declaration: r.where });
            });
            T.table({ title: t("t_dash_inputs"), columns: ["origine", "TA", "stanza", "type", "index", "sourcetype", "disabled", "interval", "declaration"],
                      rows: inputs, rename: "t_rename_inputs", count: 10 }).appendTo($col);
            // Sourcetypes et CIM : un clic sur un sourcetype final le choisit ; couverture CIM du sourcetype choisi.
            var $st = pane("st");
            T.table({ title: t("t_dash_sourcetypes"),
                      columns: ["sourcetype", "role", "collecte", "vers", "provenance", "kv_mode", "nb_champs", "nb_champs_attendus",
                                "dynamique", "cim", "nb_sedcmd", "nb_transforms", "nb_ruleset"],
                      rows: tb.sourcetypes, rename: "t_rename_sourcetypes", count: 20,
                      onClick: { sourcetype: function (r) {
                          if (r.role === t("t_role_final")) { tokens.set("st", r.sourcetype); $("#sel-st").val(r.sourcetype); }
                      } } }).appendTo($st);
            panels.cim = T.table({ title: t("t_dash_cim") + " (" + (tokens.get("st") || "*") + ")",
                columns: ["sourcetype", "modele", "dataset", "couverture", "pct", "manquants", "remarque"],
                rows: cimRows(), rename: "t_rename_cim", count: 20, pct: ["pct"] });
            panels.cim.appendTo($st);
            // Champs : filtre texte (joker *), clic sur un champ -> explorateur de sourcetype.
            var $fp = pane("fields").addClass("site-panel-wrap");
            var $filter = $('<div class="site-input" id="input_champ"><label></label><input type="text" id="in-champ"></div>');
            $filter.find("label").text(t("in_champ"));
            $filter.find("input").val(state.champ).on("change keyup", function () {
                state.champ = $.trim($(this).val()) || "*";
                panels.fields.data("redraw")(fieldRows());
            });
            panels.fields = T.table({ title: t("t_dash_fields") + " (" + (tokens.get("st") || "*") + ")",
                columns: ["sourcetype", "champ", "methode", "phase", "ordre", "configuration", "sources", "definie_dans", "ligne",
                          "cim", "condition", "remarque", "ecrase"],
                rows: fieldRows(), rename: "t_rename_fields", count: 50,
                links: { champ: function (r) {
                    return "sourcetype.html?st=" + encodeURIComponent(r.sourcetype) + "&field=" + encodeURIComponent(r.champ);
                } } });
            panels.fields.find(".site-panel-title").after($filter);
            panels.fields.appendTo($fp);
            // Indexation.
            T.table({ title: t("t_dash_index"), columns: ["sourcetype", "etape", "directive", "valeur", "definie_dans", "ligne", "ecrase"],
                      rows: tb.index, rename: "t_rename_index", count: 30 }).appendTo(pane("index"));
            applyTabs();
        }

        function loadTech(key) {
            if (!key) { return; }
            T.status(t("st_analyzing"));
            window.CODEX_SITE.api("technology_data", { key: key }).then(function (d) {
                state.data = d;
                T.status("");
                renderSt();
                renderPanels();
                if (d.slug && window.CODEX_SITE.config.project_url) {
                    var cfg = window.CODEX_SITE.config;
                    var rel = (cfg.doc_path ? cfg.doc_path + "/" : "") + d.slug + "/README.md";
                    $("#site-md-link").attr("href", cfg.project_url + "/-/blob/" + encodeURIComponent(cfg.commit || "HEAD") + "/" +
                        rel.split("/").map(encodeURIComponent).join("/")).text(t("site_md_link")).show();
                }
                var u = "ta.html?tech=" + encodeURIComponent(key) + (tokens.get("st") && tokens.get("st") !== "*" ? "&st=" + encodeURIComponent(tokens.get("st")) : "");
                if (window.history && window.history.replaceState) { window.history.replaceState(null, "", u); }
            }, function (e) {
                T.status(e && e.session ? t("site_session") : (e && e.message) || "HTTP " + ((e && e.status) || ""), true);
            });
        }

        applyTabs();
        tokens.on("change:tech", function (m, v) { loadTech(v); });
        tokens.on("change:st", function () {
            if (!state.data) { return; }
            panels.fields.find(".site-panel-title").first().text(t("t_dash_fields") + " (" + (tokens.get("st") || "*") + ")");
            panels.fields.data("redraw")(fieldRows());
            panels.cim.find(".site-panel-title").first().text(t("t_dash_cim") + " (" + (tokens.get("st") || "*") + ")");
            panels.cim.data("redraw")(cimRows());
        });
        $("#sel-tech").on("change", function () { tokens.set("st", "*"); tokens.set("tech", $(this).val()); });
        $("#sel-st").on("change", function () { tokens.set("st", $(this).val()); });

        window.CODEX_SITE.api("technologies").then(function (r) {
            var $s = $("#sel-tech").empty();
            var list = (r.technologies || []).slice().sort(function (a, b) { return a.name.localeCompare(b.name); });
            list.forEach(function (x) {
                $("<option/>", { value: x.key, text: x.name + " (" + x.sourcetypes.length + " st)" }).appendTo($s);
            });
            var want = param("tech");
            var first = list.filter(function (x) { return x.key === want || x.slug === want; })[0] || list[0];
            if (!first) { T.status(t("site_no_results")); return; }
            $s.val(first.key);
            tokens.set("st", param("st") || "*");
            tokens.set("tech", first.key);
        }, function (e) {
            T.status(e && e.session ? t("site_session") : (e && e.message) || "", true);
        });
    });
