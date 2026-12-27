/* codex — menu latéral gauche avec icônes, choix de la langue et du thème (vues de l'app et site GitLab Pages).
 *
 * - Remplace la barre d'application horizontale de Splunk (masquée par hideAppBar="true" dans chaque vue) :
 *   menu fixe à gauche, sous la barre Splunk, en sections, icônes SVG intégrées, repliable en colonne
 *   d'icônes (choix mémorisé dans le navigateur, replié d'office sur écran étroit).
 * - Langue : FR / EN / Auto, enregistrée dans le profil CODEX de l'utilisateur (KV store, voir codex_prefs.js).
 *   Auto = langue par défaut de l'app (Configuration), sinon langue de l'interface Splunk.
 * - Thème : clair / sombre / Auto. Auto = thème par défaut de l'app, sinon thème du compte Splunk, sinon
 *   thème du système. Les vues Simple XML sont rendues dans le thème voulu par le paramètre d'URL
 *   « theme » (rechargement unique si besoin ; les liens du menu le portent déjà).
 * - Menu par rôle : entrées proposées selon le profil de l'utilisateur (Administrateur, Data management,
 *   Utilisateur, rôles Splunk supplémentaires), calculées par la route /prefs d'après Configuration > Menu latéral
 *   par rôle. Vue ouverte par son adresse mais absente du menu : contenu remplacé par un message.
 * - Droits : bouton « Modifier » (Edit) des tableaux de bord réservé aux administrateurs (l'écriture l'est de toute
 *   façon par default.meta) ; boutons d'export masqués sans la capacité codex_export.
 * - Site GitLab Pages (window.CODEX_SITE) : pages statiques, pas de Configuration / Recherche / langue
 *   (les données publiées sont dans une seule langue), thème mémorisé dans le navigateur ; le pied du menu
 *   indique la source, la version et le commit publiés.
 * Script autonome (premier script de chaque vue). ES5. */
requirejs.config({ paths: { "codex/i18n": "../app/codex/codex_i18n.js?v=3.4.2", "codex/prefs": "../app/codex/codex_prefs.js?v=3.4.2" } });

require(["jquery", "codex/i18n", "codex/prefs"], function ($, I18N, Prefs) {
    "use strict";
    var t = I18N.t;
    var SITE = window.CODEX_SITE || null;
    var P = window.CODEX_PREFS || {};
    var KEY = "codex.nav.collapsed";

    // Icônes au trait (24x24, currentColor), dessinées pour l'app.
    var ICON = {
        brand: '<path d="M4 6l8-3 8 3v6c0 4.5-3.4 7.8-8 9-4.6-1.2-8-4.5-8-9z"/><path d="M8.5 12.5l2.5 2.5 4.5-5"/>',
        doc: '<path d="M5 4.5A1.5 1.5 0 0 1 6.5 3H18v15H6.5A1.5 1.5 0 0 0 5 19.5z"/><path d="M5 19.5A1.5 1.5 0 0 0 6.5 21H18"/><path d="M9 7.5h5M9 11h5"/>',
        explorer: '<circle cx="6" cy="6" r="2"/><circle cx="6" cy="18" r="2"/><circle cx="18" cy="12" r="2"/><path d="M8 6h3a3 3 0 0 1 3 3v0a3 3 0 0 0 2 2.8M8 18h3a3 3 0 0 0 3-3v0a3 3 0 0 1 2-2.8"/>',
        metrics: '<path d="M4 20h16"/><path d="M7 16v-4M12 16V8M17 16v-7"/><path d="M5 9l4-3 4 2 6-4"/>',
        health: '<path d="M3 12h4l2-5 4 10 2-5h6"/>',
        alerts: '<path d="M12 3l9.5 16.5h-19z"/><path d="M12 10v4.5M12 17.4v.1"/>',
        overlay: '<path d="M12 3l9 4.5-9 4.5-9-4.5z"/><path d="M3 12l9 4.5 9-4.5"/><path d="M3 16.5L12 21l9-4.5"/>',
        governance: '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/>',
        config: '<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
        search: '<circle cx="10.5" cy="10.5" r="6"/><path d="M15 15l5 5"/>',
        repo: '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="8" r="2"/><path d="M6 7v10M18 10c0 4-6 3-11 7"/>',
        lang: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3.5 3 14.5 0 18M12 3c-3 3.5-3 14.5 0 18"/>',
        light: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
        dark: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
        auto: '<circle cx="12" cy="12" r="9"/><path d="M12 3v18" /><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor"/>',
        collapse: '<path d="M15 6l-6 6 6 6"/>',
        expand: '<path d="M9 6l6 6-6 6"/>'
    };

    function svg(name) {
        return '<svg class="codex-side-ico" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" ' +
            'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + ICON[name] + "</svg>";
    }

    function esc(s) { return $("<div/>").text(s === null || s === undefined ? "" : String(s)).html(); }

    // Sections et entrées : [vue Splunk, page du site (null = absente du site), icône, clé du libellé].
    var SECTIONS = [
        ["nav_sec_doc", [["codex_dashboard", "ta", "doc", "nav_ta"],
                         ["codex_sourcetype", "sourcetype", "explorer", "nav_st"],
                         ["codex_metrics", "metrics", "metrics", "nav_mt"]]],
        ["nav_sec_checks", [["codex_health", null, "health", "nav_health"],
                            ["codex_alerts", "alerts", "alerts", "nav_alerts"],
                            ["codex_overlay", "overlay", "overlay", "nav_overlay"],
                            ["codex_governance", "governance", "governance", "nav_governance"]]],
        ["nav_sec_admin", [["codex_config", null, "config", "nav_config"],
                           ["search", null, "search", "nav_search"]]]
    ];

    // ---- Thème ------------------------------------------------------------------------------------------
    function systemTheme() {
        try { return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"; }
        catch (e) { return "light"; }
    }

    function wantedTheme() {
        if (P.theme === "light" || P.theme === "dark") { return P.theme; }
        if (!SITE && (P.default_theme === "light" || P.default_theme === "dark")) { return P.default_theme; }
        if (!SITE && (P.splunk_theme === "light" || P.splunk_theme === "dark")) { return P.splunk_theme; }
        return systemTheme();
    }

    function urlTheme() {
        var m = /[?&]theme=(light|dark)\b/.exec(window.location.search || "");
        return m ? m[1] : "";
    }

    function withTheme(href, theme) {
        // Ajoute / remplace le paramètre theme (vues Splunk seulement ; le site n'en a pas besoin).
        if (SITE) { return href; }
        var h = href.replace(/([?&])theme=(light|dark)(&|$)/, function (all, a, b, c) { return c ? a : ""; });
        return theme === "dark" ? h + (h.indexOf("?") < 0 ? "?" : "&") + "theme=dark" : h;
    }

    var THEME = wantedTheme();
    // Vue Simple XML rendue dans un autre thème que celui voulu : rechargement unique avec ?theme=.
    if (!SITE && (urlTheme() || "light") !== THEME) {
        var u = window.location.pathname + withTheme(window.location.search || "", THEME).replace(/^&/, "?") + window.location.hash;
        window.location.replace(u);
        return;
    }
    document.documentElement.classList.toggle("codex-dark", THEME === "dark");

    function current() {
        if (SITE) { return document.body.getAttribute("data-page") || ""; }
        var parts = (window.location.pathname || "").replace(/\/+$/, "").split("/");
        return parts[parts.length - 1];
    }

    function collapsedPref() {
        try {
            var v = window.localStorage.getItem(KEY);
            if (v === "1" || v === "0") { return v === "1"; }
        } catch (e) { /* stockage indisponible : préférence non mémorisée */ }
        return window.innerWidth < 900;
    }

    function savePref(v) {
        try { window.localStorage.setItem(KEY, v ? "1" : "0"); } catch (e) { /* non mémorisé */ }
    }

    // Position verticale : sous la barre Splunk (non masquée), recalculée au redimensionnement.
    function placeTop() {
        var top = 0;
        if (!SITE) {
            var bar = document.querySelector("header") || document.querySelector("[data-role='splunk-bar']");
            if (bar) { top = Math.max(0, Math.round(bar.getBoundingClientRect().bottom)); }
        }
        document.documentElement.style.setProperty("--codex-side-top", top + "px");
    }

    // Entrées du menu de l'utilisateur (route /prefs) ; réponse sans menu (service injoignable, réponse gardée
    // d'une session précédente) : toutes les entrées, Configuration réservée aux administrateurs.
    var MENU = !SITE && $.isArray(P.menu) ? P.menu : null;
    function allowed(view) {
        if (MENU) { return MENU.indexOf(view) >= 0; }
        return view !== "codex_config" || P.admin !== false;
    }

    /** Groupe de boutons à choix unique (langue ou thème). */
    function choiceGroup(kind, value, opts) {
        var h = ['<div class="codex-side-choice" role="group" data-kind="' + kind + '" aria-label="' + esc(t("nav_" + kind)) + '">',
            '<span class="codex-side-choice-ico" title="' + esc(t("nav_" + kind)) + '">' + svg(kind === "lang" ? "lang" : THEME) + "</span>"];
        opts.forEach(function (o) {
            h.push('<button type="button" class="codex-side-opt' + (o[0] === value ? " active" : "") + '" data-v="' + o[0] + '" title="' +
                esc(o[2]) + '"' + (o[0] === value ? ' aria-pressed="true"' : ' aria-pressed="false"') + ">" + esc(o[1]) + "</button>");
        });
        h.push("</div>");
        return h.join("");
    }

    function render() {
        var cur = current();
        var h = ['<div class="codex-side-brand">',
            // Logo de l'app : copie de static/appIcon_2x.png dans appserver/static (seul dossier servi sous
            // /static/app/codex/ ; le dossier static/ de l'app ne sert qu'aux icônes du lanceur Splunk).
            // Image introuvable : icône SVG intégrée à la place.
            '<img class="codex-side-logo" src="' + (SITE ? "../app/codex/" : "../../static/app/codex/") +
                'codex_logo.png?v=3.4.2" alt="" width="24" height="24">',
            '<span class="codex-side-label" title="' + esc(t("site_brand")) + '">CODEX</span></div>',
            '<ul class="codex-side-list" role="list">'];
        SECTIONS.forEach(function (sec) {
            var items = sec[1].filter(function (it) { return SITE ? !!it[1] : allowed(it[0]); });
            if (!items.length) { return; }
            h.push('<li class="codex-side-sec" role="presentation"><span class="codex-side-label">' + esc(t(sec[0])) + "</span></li>");
            items.forEach(function (it) {
                var href = SITE ? it[1] + ".html" : withTheme(it[0], THEME);
                var active = SITE ? it[1] === cur : it[0] === cur;
                var label = t(it[3]);
                h.push('<li data-view="' + it[0] + '"><a class="codex-side-item' + (active ? " active" : "") + '" href="' + esc(href) +
                    '" title="' + esc(label) + '"' + (active ? ' aria-current="page"' : "") + ">" + svg(it[2]) +
                    '<span class="codex-side-label">' + esc(label) + "</span></a></li>");
            });
        });
        h.push("</ul>");
        // Préférences : langue (app seulement) et thème.
        h.push('<div class="codex-side-prefs codex-side-label">');
        if (!SITE) {
            h.push(choiceGroup("lang", P.lang === "fr" || P.lang === "en" ? P.lang : "auto",
                [["fr", "FR", "Français"], ["en", "EN", "English"], ["auto", "Auto", t("nav_auto_lang")]]));
        }
        h.push(choiceGroup("theme", P.theme === "light" || P.theme === "dark" ? P.theme : "auto",
            [["light", t("nav_light"), t("nav_light")], ["dark", t("nav_dark"), t("nav_dark")], ["auto", "Auto", t("nav_auto_theme")]]));
        h.push("</div>");
        if (SITE) {
            var c = SITE.config || {};
            var url = /^https?:\/\//.test(c.project_url || "") ? c.project_url : "";
            h.push('<div class="codex-side-meta codex-side-label">');
            if (c.source_label) { h.push("<div>" + esc(c.source_label) + "</div>"); }
            if (c.codex_version) {
                h.push("<div>CODEX " + esc(c.codex_version) + (c.commit_short ? " · " + (url ? '<a href="' +
                    esc(url + "/-/commit/" + encodeURIComponent(c.commit || "")) + '">' + esc(c.commit_short) + "</a>" : esc(c.commit_short)) : "") + "</div>");
            }
            h.push("</div>");
            if (url) {
                h.push('<a class="codex-side-item codex-side-repo" href="' + esc(url) + '" title="' + esc(t("site_repo")) + '">' + svg("repo") +
                    '<span class="codex-side-label">' + esc(t("site_repo")) + "</span></a>");
            }
        }
        h.push('<button type="button" class="codex-side-toggle" aria-expanded="true"></button>');
        var $nav = $('<nav id="codex-side" class="codex-side" aria-label="codex"/>').html(h.join(""));
        $nav.find(".codex-side-logo").on("error", function () { $(this).replaceWith(svg("brand")); });
        $("body").prepend($nav).addClass("codex-side-on");
        var $btn = $nav.find(".codex-side-toggle");
        function apply(collapsed) {
            $("body").toggleClass("codex-side-collapsed", collapsed);
            $btn.html(svg(collapsed ? "expand" : "collapse") + '<span class="codex-side-label">' + esc(t("nav_collapse")) + "</span>")
                .attr({ "aria-expanded": collapsed ? "false" : "true", title: t(collapsed ? "nav_expand" : "nav_collapse") });
        }
        apply(collapsedPref());
        $btn.on("click", function () {
            var c = !$("body").hasClass("codex-side-collapsed");
            apply(c);
            savePref(c);
        });
        // Changement de langue ou de thème : enregistrement dans le profil, puis rechargement de la page.
        $nav.on("click", ".codex-side-opt", function () {
            var kind = $(this).closest(".codex-side-choice").data("kind");
            var v = $(this).data("v");
            var ch = {};
            ch[kind] = v;
            $nav.find(".codex-side-opt").prop("disabled", true);
            Prefs.save(ch, function () {
                var p = $.extend({}, P, ch);
                P = p;
                var th = kind === "theme" ? wantedTheme() : THEME;
                window.location.replace(window.location.pathname + withTheme(window.location.search || "", th).replace(/^&/, "?") +
                    window.location.hash);
            });
        });
        // Droits : édition des tableaux de bord réservée aux administrateurs, exports à la capacité codex_export.
        if (!SITE && P.admin === false) { $("body").addClass("codex-nonadmin"); }
        if (!SITE && P.rights && P.rights.export === false) { $("body").addClass("codex-noexport"); }
        // Vue de l'app ouverte par son adresse alors qu'elle n'est pas proposée au profil : message à la place.
        var known = [];
        SECTIONS.forEach(function (sec) { sec[1].forEach(function (it) { known.push(it[0]); }); });
        if (!SITE && known.indexOf(cur) >= 0 && !allowed(cur)) {
            var first = MENU && MENU.filter(function (v) { return v !== "search"; })[0];
            $("body").addClass("codex-view-hidden");
            $('<div class="codex-view-off" role="alert"></div>').html(esc(t("nav_view_off")) +
                (first ? ' <a href="' + esc(withTheme(first, THEME)) + '">' + esc(t("nav_view_off_go")) + "</a>" : ""))
                .prependTo($(".dashboard-body").first().length ? $(".dashboard-body").first() : $("body"));
        }
        // Service interne de l'app injoignable (capacité manquante, erreur du handler…
        // code et message de splunkd) : bandeau explicite au lieu de boutons absents sans raison.
        if (!SITE && P.offline) {
            $('<div class="codex-rest-down" role="alert"></div>')
                .text(t("rest_unreachable").replace("{0}", String(P.http || 0)).replace("{1}", P.http_msg ? " : " + P.http_msg : ""))
                .prependTo($(".dashboard-body").first().length ? $(".dashboard-body").first() : $("body"));
        }
    }

    $(function () {
        if (document.getElementById("codex-side")) { return; }
        placeTop();
        render();
        $(window).on("resize", placeTop);
        // La barre Splunk est parfois construite après ce script : nouvelle mesure une fois la page posée.
        setTimeout(placeTop, 600);
        setTimeout(placeTop, 2000);
    });
});
