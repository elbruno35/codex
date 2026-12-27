/* codex — site statique GitLab Pages : socle commun à toutes les pages.
 *
 * Le site réutilise TELS QUELS les scripts des tableaux de bord de l'app Splunk (../app/codex/*.js,
 * copiés par l'export avec le kit du site). Ce fichier fournit ce que Splunk Web fournissait :
 *  - les modules RequireJS de Splunk Web remplacés par des équivalents statiques : « splunk.util »,
 *    « splunkjs/mvc » (modèle de jetons), « splunkjs/mvc/simplexml/ready! », « splunkjs/mvc/searchmanager »
 *    (aucune recherche possible : données observées non publiées) ;
 *  - un transport jQuery qui répond aux appels REST /services/codex/<action> à partir des fichiers JSON
 *    publiés dans ../data/ (construits par la CI à partir des dossiers de technologies du dépôt) ;
 *  - la fonction de traduction pour les messages du transport (le menu latéral est codex_nav.js de l'app).
 * Compatible ES5. Aucune ressource externe (CSP « self »). */
(function () {
    "use strict";
    var CFG = window.CODEX_SITE_CONFIG || {};
    var m = /[?&]lang=(fr|en)/.exec(window.location.search || "");
    // Langue de l'interface = langue des données exportées (forçable par ?lang=), lue par codex_i18n.js.
    window.$C = { LOCALE: m ? m[1] : (CFG.lang || "fr") };
    var DATA = "../data/";
    var cache = {};

    requirejs.config({
        baseUrl: "./",
        waitSeconds: 60,
        paths: { jquery: "../vendor/jquery-3.7.1.min", "codex/i18n": "../app/codex/codex_i18n",
                 "codex/prefs": "../app/codex/codex_prefs" }
    });

    /** Lecture d'un fichier JSON publié (mis en cache). Échec réseau / réponse non JSON : session Pages
     *  expirée le plus souvent (redirection vers l'authentification GitLab). */
    /** Données compressées (data_gz, limite de taille de GitLab Pages) : x.json.gz décompressé ici. Si le
     *  serveur l'a déjà décompressé (Content-Encoding), le contenu ne commence pas par l'en-tête gzip. */
    function decodeBody(buf) {
        var b = new Uint8Array(buf);
        if (!(b.length > 2 && b[0] === 0x1f && b[1] === 0x8b)) {
            return Promise.resolve(new TextDecoder("utf-8").decode(b));
        }
        if (typeof window.DecompressionStream === "undefined") {
            return Promise.reject({ status: 501, session: false, browser: true });
        }
        var stream = new Blob([b]).stream().pipeThrough(new window.DecompressionStream("gzip"));
        return new Response(stream).text();
    }

    function getJSON(path) {
        if (!cache[path]) {
            cache[path] = new Promise(function (resolve, reject) {
                var x = new XMLHttpRequest();
                x.open("GET", DATA + path + (CFG.data_gz ? ".gz" : ""), true);
                x.responseType = "arraybuffer";
                x.onload = function () {
                    if (x.status === 200) {
                        decodeBody(x.response).then(function (txt) {
                            try { resolve(JSON.parse(txt)); } catch (e) { reject({ status: 401, session: true }); } // page de connexion
                        }, reject);
                        return;
                    } else {
                        reject({ status: x.status === 404 ? 404 : x.status || 503, session: x.status !== 404 });
                    }
                };
                x.onerror = function () { reject({ status: 503, session: true }); };
                x.send();
            });
            cache[path].catch(function () { delete cache[path]; });
        }
        return cache[path];
    }

    function q(url) {
        var out = {};
        var i = url.indexOf("?");
        if (i < 0) { return out; }
        url.substring(i + 1).split("&").forEach(function (kv) {
            if (!kv) { return; }
            var p = kv.split("=");
            out[decodeURIComponent(p[0])] = decodeURIComponent((p.slice(1).join("=") || "").replace(/\+/g, " "));
        });
        return out;
    }

    function techBySlugOrKey(key) {
        return getJSON("technologies.json").then(function (r) {
            var t = (r.technologies || []).filter(function (x) { return x.key === key || x.slug === key; })[0];
            if (!t) { throw { status: 404, message: "technologie inconnue : " + key }; }
            return t;
        });
    }

    /** Réponse statique à un appel REST de l'app : action = dernier segment de /services/codex/<action>. */
    function api(action, p) {
        p = p || {};
        var lang = window.$C.LOCALE;
        switch (action) {
        case "":
        case "technologies":
            return getJSON("technologies.json").then(function (r) {
                return { technologies: r.technologies, apps: r.apps, lang: lang };
            });
        case "figures":
            return techBySlugOrKey(p.key).then(function (t) {
                return getJSON(t.slug + "/technology.json");
            }).then(function (d) { return { key: d.key, figures: d.figures || {}, lang: lang }; });
        case "technology_data":  // propre au site : données complètes d'une technologie
            return techBySlugOrKey(p.key).then(function (t) { return getJSON(t.slug + "/technology.json"); });
        case "sourcetypes":
            return getJSON("_codex/sourcetypes.json").then(function (r) {
                return { sourcetypes: r.sourcetypes || [], native_hidden: 0, lang: lang };
            });
        case "explain":
            return getJSON("_codex/sourcetypes.json").then(function (r) {
                var f = (r.files || {})[p.sourcetype];
                if (!f) { throw { status: 404, message: (window.CODEX_T ? window.CODEX_T("site_st_unknown", p.sourcetype) : p.sourcetype) }; }
                return getJSON("_codex/sourcetypes/" + f);
            }).then(function (d) {
                // Même filtre que le serveur : nom exact (casse ignorée), sinon nom contenant le texte.
                var out = JSON.parse(JSON.stringify(d));
                if (p.field) {
                    var fl = p.field.toLowerCase();
                    var sel = out.fields.filter(function (x) { return x.field.toLowerCase() === fl; });
                    if (!sel.length) { sel = out.fields.filter(function (x) { return x.field.toLowerCase().indexOf(fl) >= 0; }); }
                    out.fields = sel;
                }
                out.field = p.field || "";
                out.lang = lang;
                return out;
            });
        case "metrics":
            return getJSON("_codex/metrics/index.json").then(function (idx) {
                var out = { overview: idx.overview, tas: idx.tas, lang: lang };
                if (!p.app) { return out; }
                var ta = (idx.tas || []).filter(function (x) { return x.name === p.app; })[0];
                if (!ta || !ta.file) {
                    throw { status: 404, message: window.CODEX_T ? window.CODEX_T("site_metric_not_published", p.app) : p.app };
                }
                return getJSON("_codex/metrics/" + ta.file).then(function (doc) { out.doc = doc; return out; });
            });
        case "governance":  // gouvernance des knowledge objects (rapport publié par l'export)
            return getJSON("_codex/governance.json");
        case "controls":  // propre au site : alertes + TA avec bilan de surcouches
            return getJSON("_codex/controls.json");
        case "overlay":
            return getJSON("_codex/controls.json").then(function (c) {
                var a = (c.overlay_apps || []).filter(function (x) { return x.name === p.app; })[0];
                if (!a) { return { rows: [] }; }
                return getJSON("_codex/overlay/" + a.file);
            });
        default:
            return Promise.reject({ status: 404, message: "non disponible dans le site statique : " + action });
        }
    }

    window.CODEX_SITE = { api: api, getJSON: getJSON, config: CFG };

    // ---- Modules Splunk Web remplacés ------------------------------------------------------------------
    define("splunk.util", ["jquery"], function ($) {
        // Transport : toute URL produite par make_url ci-dessous est servie par api().
        $.ajaxTransport("+*", function (options) {
            if (String(options.url).indexOf("codex-static:") !== 0) { return undefined; }
            return {
                send: function (headers, complete) {
                    var url = options.url.substring("codex-static:".length);
                    var mm = /\/services\/codex\/?([^?\/]*)/.exec(url);
                    var p = q(url);
                    if (options.data && typeof options.data === "string") {
                        try { $.extend(p, JSON.parse(options.data)); } catch (e) { $.extend(p, q("?" + options.data)); }
                    }
                    api(mm ? mm[1] : "", p).then(function (obj) {
                        complete(200, "success", { text: JSON.stringify(obj) });
                    }, function (err) {
                        var msg = err && err.session ? (window.CODEX_T ? window.CODEX_T("site_session") : "session")
                            : (err && err.message) || "HTTP " + ((err && err.status) || 500);
                        complete((err && err.status) || 500, "error", { text: JSON.stringify({ error: msg }) });
                    });
                },
                abort: function () {}
            };
        });
        return {
            make_url: function (path) { return "codex-static:" + path; },
            getFormKey: function () { return ""; }
        };
    });

    define("splunkjs/mvc", [], function () {
        // Modèle de jetons minimal (get / set / unset / on("change:x")) : remplace les jetons Simple XML.
        function Model() { this.attrs = {}; this.handlers = {}; }
        Model.prototype.get = function (k) { return this.attrs[k]; };
        Model.prototype.on = function (ev, fn) {
            var self = this;
            ev.split(" ").forEach(function (e) { (self.handlers[e] = self.handlers[e] || []).push(fn); });
        };
        Model.prototype.set = function (k, v) {
            var vals = {};
            if (typeof k === "object") { vals = k; } else { vals[k] = v; }
            var self = this;
            Object.keys(vals).forEach(function (key) {
                var old = self.attrs[key];
                self.attrs[key] = vals[key];
                if (old !== vals[key]) {
                    (self.handlers["change:" + key] || []).forEach(function (fn) { fn(self, vals[key]); });
                }
            });
        };
        Model.prototype.unset = function (k) {
            if (!(k in this.attrs)) { return; }
            delete this.attrs[k];
            var self = this;
            (this.handlers["change:" + k] || []).forEach(function (fn) { fn(self, undefined); });
        };
        var models = { "default": new Model(), submitted: new Model() };
        return { Components: { get: function (name) { return models[name]; } }, Model: Model };
    });

    define("splunkjs/mvc/simplexml/ready", [], function () {
        return {
            load: function (name, req, onload) {
                if (document.readyState !== "loading") { onload(true); } else {
                    document.addEventListener("DOMContentLoaded", function () { onload(true); });
                }
            }
        };
    });

    define("splunkjs/mvc/searchmanager", [], function () {
        // Aucune recherche Splunk dans le site : chaque recherche échoue aussitôt (onglet masqué de toute façon).
        function SearchManager() {
            var self = this;
            this.h = {};
            setTimeout(function () {
                (self.h["search:error"] || []).concat(self.h["search:fail"] || []).forEach(function (f) {
                    f({ message: "static site" });
                });
            }, 0);
        }
        SearchManager.prototype.on = function (ev, fn) {
            var self = this;
            ev.split(" ").forEach(function (e) { (self.h[e] = self.h[e] || []).push(fn); });
        };
        SearchManager.prototype.data = function () { return { on: function () {} }; };
        SearchManager.prototype.cancel = function () {};
        return SearchManager;
    });

    // Export vers GitLab : fonction propre à l'app Splunk, absente du site.
    define("codex/gitlab", [], function () {
        return { initDashboard: function () {}, initConfig: function () {} };
    });
    define("codex/confluence", [], function () {
        return { initDashboard: function () {}, initConfig: function () {} };
    });

    // ---- Menu et traductions ---------------------------------------------------------------------------
    // Le menu latéral est celui de l'app (../app/codex/codex_nav.js, chargé par chaque page) ; on expose ici
    // la fonction de traduction aux messages du transport.
    require(["codex/i18n"], function (I18N) { window.CODEX_T = I18N.t; });
}());
