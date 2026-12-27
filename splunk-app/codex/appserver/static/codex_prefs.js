/* codex — préférences de l'utilisateur (langue, thème), chargées AVANT le dictionnaire de traduction.
 *
 * Plugin RequireJS « codex/prefs! » : codex_i18n.js en dépend, si bien que toute page attend les préférences
 * avant d'afficher un texte. Source : route REST /services/codex/prefs de l'app, qui renvoie
 *   { lang, theme }            choix de l'utilisateur (KV store de l'app, propre à chaque compte Splunk),
 *   { default_lang, default_theme }  valeurs par défaut de l'app (page Configuration),
 *   { splunk_theme }           thème du compte Splunk (user-prefs : default_system_theme | light | dark),
 *   { admin }                  vrai pour admin / sc_admin / codex_admin (édition des tableaux de bord, Configuration),
 *   { profile, rights, menu }  profil (admin | datamgmt | user), actions permises (admin, curate, export, gitlab,
 *                              confluence) et entrées du menu latéral (Configuration > Menu latéral par rôle).
 * La dernière réponse est gardée dans le navigateur : si la route ne répond pas (délai, KV store
 * indisponible), elle sert de repli. Dans le site GitLab Pages (window.CODEX_SITE), les préférences sont
 * locales au navigateur (pas de Splunk). Compatible ES5. */
define(["jquery"], function ($) {
    // Marqueur des écrans de l'app sur chaque appel de son API interne (/services/codex/*) : quand l'exposition
    // de l'API est désactivée (Configuration > Exposition de l'API), le handler ne sert que les écrans et la commande.
    if (!$.codexClientMarked) {
        $.codexClientMarked = true;
        $.ajaxPrefilter(function (opts, orig, xhr) {
            if (/\/services\/codex(\/|\?|$)/.test(opts.url || "")) { xhr.setRequestHeader("X-Codex-Client", "ui"); }
        });
    }
    "use strict";
    var KEY = "codex.prefs";

    function readLocal() {
        try { return JSON.parse(window.localStorage.getItem(KEY) || "null") || {}; } catch (e) { return {}; }
    }

    function writeLocal(p) {
        try { window.localStorage.setItem(KEY, JSON.stringify(p)); } catch (e) { /* non mémorisé */ }
    }

    // URL de la route REST, relative à la page /<locale>/app/codex/<vue>.
    var URL = "../../splunkd/__raw/services/codex/prefs?output_mode=json";

    var api = {
        load: function (name, req, onload) {
            if (window.CODEX_SITE) {
                var lp = readLocal();
                lp.site = true;
                window.CODEX_PREFS = lp;
                onload(lp);
                return;
            }
            var done = false;
            function finish(p) {
                if (done) { return; }
                done = true;
                window.CODEX_PREFS = p;
                onload(p);
            }
            $.ajax({ url: URL, dataType: "json", timeout: 4000 })
                .done(function (r) { writeLocal(r); finish(r); })
                .fail(function (x) {
                    var c = readLocal(), m = "";
                    try {
                        var j = x.responseJSON || JSON.parse(x.responseText) || {};
                        m = j.error || ((j.messages || [])[0] || {}).text || "";
                        if (j.trace && window.console) { window.console.error("codex", j.trace); }
                    } catch (e) { m = ""; }
                    c.offline = true; c.http = (x && x.status) || 0; c.http_msg = String(m).slice(0, 200);
                    finish(c);
                });
        },
        /** Enregistre un choix (lang ou theme) puis appelle done(ok). */
        save: function (changes, done) {
            var cur = $.extend({}, window.CODEX_PREFS || readLocal(), changes);
            writeLocal(cur);
            window.CODEX_PREFS = cur;
            if (window.CODEX_SITE) { done(true); return; }
            // Noms propres à la route : « lang » est réservé à la langue de la réponse (ajoutée à tout appel).
            var wire = {};
            if (changes.lang) { wire.pref_lang = changes.lang; }
            if (changes.theme) { wire.pref_theme = changes.theme; }
            require(["splunk.util"], function (splunkUtil) {
                $.ajax({
                    url: URL, type: "POST", contentType: "application/json", data: JSON.stringify(wire), dataType: "json",
                    headers: { "X-Splunk-Form-Key": splunkUtil.getFormKey(), "X-Requested-With": "XMLHttpRequest" }
                }).done(function () { done(true); }).fail(function () { done(false); });
            });
        }
    };
    return api;
});
