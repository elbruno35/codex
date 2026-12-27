/* codex — affichage des schémas et export Confluence (Word / HTML).
 * Les schémas sont produits en SVG par l'endpoint /services/codex/figures ; pour l'export Word,
 * le navigateur les convertit en PNG (canvas) puis les envoie à /services/codex/export.
 *
 * Rôle du fichier (chargé par le tableau de bord Simple XML via l'attribut script="codex.js") :
 *  - réagir au choix d'une technologie (jeton « tech ») et d'un sourcetype (jeton « st ») ;
 *  - interroger les endpoints REST personnalisés de l'app (/services/codex/*) ;
 *  - découper la page en onglets (Schémas, TA et alertes, Collecte et index, Sourcetypes et CIM, Champs,
 *    Indexation) : jetons tab_* dont dépendent les lignes de la vue ;
 *  - afficher les schémas SVG renvoyés, avec un onglet par schéma ;
 *  - exporter la documentation en Word (schémas convertis en PNG côté navigateur) ou en HTML,
 *    puis déclencher le téléchargement du fichier renvoyé (encodé en base64) par le serveur ;
 *  - appliquer la langue de l'utilisateur (module codex_i18n) : jetons de la vue, textes de la page, et
 *    paramètre lang transmis à chaque appel REST (schémas et documents produits dans cette langue). */

// require() de RequireJS : charge les modules listés puis appelle la fonction avec eux, dans le même ordre.
// Module de traduction chargé sous un nom propre à l'app, avec la version de l'app dans l'URL (?v=…) :
// sans cela, le navigateur garde en cache l'ancienne version du dictionnaire après une mise à jour de l'app
// (les modules RequireJS ne profitent pas du numéro de build de app.conf) et affiche les clés brutes.
requirejs.config({ paths: { "codex/i18n": "../app/codex/codex_i18n.js?v=3.4.2", "codex/prefs": "../app/codex/codex_prefs.js?v=3.4.2",
                            "codex/gitlab": "../app/codex/codex_gitlab.js?v=3.4.2",
                            "codex/confluence": "../app/codex/codex_confluence.js?v=3.4.2" } });

require([
    // jQuery fourni par Splunk Web : manipulation du DOM, requêtes AJAX ($.ajax), promesses ($.Deferred).
    "jquery",
    // Utilitaires Splunk Web : make_url() (préfixe d'URL/locale) et getFormKey() (jeton anti-CSRF).
    "splunk.util",
    // Framework SplunkJS MVC : registre des composants, dont le modèle des jetons du tableau de bord.
    "splunkjs/mvc",
    // Module de traduction de l'app (FR/EN) : langue détectée, dictionnaire, jetons de la vue.
    "codex/i18n",
    // Export vers GitLab (bouton « GitLab » à côté de Word / HTML) ; module neutre dans le site GitLab Pages.
    "codex/gitlab",
    // Export vers Confluence (bouton « Confluence ») ; module neutre dans le site GitLab Pages.
    "codex/confluence",
    // Plugin « ready! » : attend que le tableau de bord Simple XML soit entièrement construit
    // (panneaux, entrées, jetons) avant d'exécuter ce code ; il ne fournit pas de valeur utile.
    "splunkjs/mvc/simplexml/ready!"
], function ($, splunkUtil, mvc, I18N, GitLab, Confluence) {
    // Mode strict : interdit les variables globales implicites et rend certaines erreurs explicites.
    "use strict";

    // Raccourci de traduction : t("clé", arguments...) -> texte dans la langue de l'utilisateur.
    var t = I18N.t;
    // Jetons de langue (codex_lang, t_*) et textes non remplaçables par jeton (titre, entrées) :
    // les recherches « | codex ... lang=$codex_lang$ » de la vue démarrent à ce moment.
    I18N.applyView("codex_dashboard");
    // Textes du panneau HTML (non traduits par jeton pour ne pas redessiner ce panneau, rempli par ce script).
    $("#codex-title").text(t("title_select"));
    // Bandeau en tête du tableau de bord : précédences appliquées par Splunk (TA et création des champs).
    // Précédences Splunk : une règle par ligne (encadré « Règles appliquées »).
    $("#codex-precedence").html(I18N.rulesHtml("dash_precedence"));
    $("#codex-export-docx").text(t("btn_export_docx"));
    $("#codex-export-html").text(t("btn_export_html"));
    // Bouton et panneau d'export vers GitLab (affichés seulement avec la capacité codex_gitlab).
    GitLab.initDashboard({ actions: "#codex-actions", after: "#codex-head" });
    // Bouton et panneau d'export vers Confluence (affichés seulement avec la capacité codex_confluence).
    Confluence.initDashboard({ actions: "#codex-actions", after: "#codex-head" });

    // Modèle des jetons « default » du tableau de bord : permet de lire (get) les valeurs des entrées
    // (tech, st) et de s'abonner à leurs changements (on("change:...")).
    var tokens = mvc.Components.get("default");
    // État courant de la page, partagé par toutes les fonctions :
    //  - key     : identifiant de la technologie affichée (valeur du jeton « tech ») ;
    //  - name    : nom lisible de cette technologie (renseigné par l'endpoint « technologies ») ;
    //  - figures : dictionnaire { identifiant de schéma -> { svg, w, h } } renvoyé par « figures » ;
    //  - current : identifiant du schéma affiché (« macro » = vue d'ensemble par défaut).
    var state = { key: null, name: null, figures: {}, current: "macro" };

    /**
     * Appelle un endpoint REST personnalisé de l'app : /services/codex/<action>.
     * @param {string} action - nom de l'endpoint (« figures », « technologies », « export »).
     * @param {string} [method] - verbe HTTP ; « GET » par défaut.
     * @param {Object} [data] - paramètres : corps JSON en POST, chaîne de requête sinon ; le paramètre
     *        lang (langue de l'utilisateur) y est toujours ajouté.
     * @returns {jqXHR} promesse jQuery résolue avec la réponse JSON décodée.
     */
    function api(action, method, data) {
        // Copie des paramètres complétée de la langue (l'objet de l'appelant n'est pas modifié).
        data = $.extend({}, data || {}, { lang: I18N.lang });
        // make_url ajoute le préfixe racine et la locale de Splunk Web (ex. /fr-FR/...) ;
        // « /splunkd/__raw » fait relayer la requête par Splunk Web vers splunkd (port de gestion),
        // avec la session de l'utilisateur, sans réécriture de la réponse.
        // output_mode=json demande à splunkd une réponse JSON plutôt que le XML (Atom) par défaut.
        var url = splunkUtil.make_url("/splunkd/__raw/services/codex/" + action) + "?output_mode=json";
        // Options passées à $.ajax.
        var opts = {
            url: url,
            // Verbe HTTP : GET si aucun n'est précisé.
            type: method || "GET",
            // La réponse est interprétée comme du JSON (res est déjà un objet dans .done()).
            dataType: "json",
            // X-Splunk-Form-Key : clé de formulaire exigée par Splunk Web contre les attaques CSRF
            // (sinon les requêtes modifiantes via /splunkd/__raw sont refusées).
            // X-Requested-With : signale un appel AJAX, ce qui évite une redirection vers la page
            // de connexion si la session a expiré (on obtient alors une erreur exploitable).
            headers: { "X-Splunk-Form-Key": splunkUtil.getFormKey(), "X-Requested-With": "XMLHttpRequest" }
        };
        if (method === "POST") {
            // En POST, les données partent dans le corps, sérialisées en JSON (objet vide par défaut).
            opts.data = JSON.stringify(data || {});
            // Indique au serveur que le corps est du JSON (et non un formulaire encodé).
            opts.contentType = "application/json";
        } else if (data) {
            // En GET, les paramètres sont ajoutés à l'URL ; « & » car « ?output_mode=json » est déjà présent.
            // $.param encode l'objet en « clé=valeur&... » avec échappement des caractères spéciaux.
            opts.url += "&" + $.param(data);
        }
        // Lance la requête et renvoie la promesse (jqXHR) pour chaîner .done()/.fail()/.then().
        return $.ajax(opts);
    }

    /**
     * Affiche un message dans la zone d'état #codex-status.
     * @param {string} [msg] - texte à afficher ; chaîne vide si absent (efface le message).
     * @param {boolean} [isError] - true pour styliser le message comme une erreur.
     */
    function status(msg, isError) {
        // .text() échappe le contenu (pas d'injection HTML) ; toggleClass ajoute/retire la classe d'erreur
        // selon le booléen (!! convertit undefined en false).
        $("#codex-status").text(msg || "").toggleClass("codex-error", !!isError);
    }

    /**
     * Calcule le libellé d'onglet lisible correspondant à un identifiant de schéma.
     * @param {string} fid - identifiant : « macro », « chain:<sourcetype> » ou « strip:<sourcetype> ».
     * @returns {string} libellé affiché sur l'onglet.
     */
    function label(fid) {
        // Schéma de synthèse de la technologie.
        if (fid === "macro") { return t("tab_macro"); }
        // Schéma « Où modifier ? » : TA impliqués par précédence (indexation / recherche).
        if (fid === "where") { return t("tab_where"); }
        // Chaîne d'indexation : substring(6) retire le préfixe « chain: » (6 caractères).
        if (fid.indexOf("chain:") === 0) { return t("tab_chain", fid.substring(6)); }
        // Bandeau d'extraction au moment de la recherche : substring(6) retire le préfixe « strip: ».
        if (fid.indexOf("strip:") === 0) { return t("tab_strip", fid.substring(6)); }
        // Identifiant inconnu : affiché tel quel.
        return fid;
    }

    /**
     * (Re)construit la barre d'onglets #codex-tabs : un bouton par schéma disponible.
     * Les bandeaux « strip: » ne sont affichés que pour le sourcetype sélectionné.
     */
    function renderTabs() {
        // Vide le conteneur des onglets et garde sa référence jQuery ($t).
        var $t = $("#codex-tabs").empty();
        // Identifiants des schémas disponibles, dans l'ordre fourni par le serveur.
        var ids = Object.keys(state.figures);
        // Sourcetype actuellement choisi dans l'entrée du tableau de bord (jeton « st »).
        var st = tokens.get("st");
        ids.forEach(function (fid) {
            // n'afficher que les bandeaux du sourcetype sélectionné (ou tous si « * »)
            // Concrètement : un bandeau « strip: » est ignoré si aucun sourcetype précis n'est choisi
            // (vide ou « * ») ou s'il concerne un autre sourcetype.
            if (fid.indexOf("strip:") === 0 && (!st || st === "*" || fid !== "strip:" + st)) { return; }
            // Crée le bouton d'onglet ; classe « active » sur l'onglet du schéma affiché.
            $("<button/>", { "class": "codex-tab" + (fid === state.current ? " active" : ""), text: label(fid) })
                // Au clic : mémorise le schéma choisi, redessine les onglets (onglet actif) et le schéma.
                .on("click", function () { state.current = fid; renderTabs(); renderFigure(); })
                // Ajoute le bouton à la barre d'onglets.
                .appendTo($t);
        });
        // Ajoute éventuellement une indication à droite des onglets.
        renderHint();
    }

    /**
     * Ajoute à la barre d'onglets une indication invitant à choisir un sourcetype,
     * lorsque aucun sourcetype précis n'est sélectionné (bandeaux « strip: » alors masqués).
     */
    function renderHint() {
        // Valeur courante du jeton « st ».
        var st = tokens.get("st");
        if (!st || st === "*") {
            // Crée un <span> d'aide (text: échappe le contenu) et l'ajoute après les onglets.
            $("<span/>", { "class": "codex-hint", text: t("hint_choose_st") })
                .appendTo("#codex-tabs");
        }
    }

    /**
     * Affiche dans #codex-figure le SVG du schéma courant (state.current), ou un message s'il n'existe pas.
     */
    function renderFigure() {
        // Schéma courant (undefined si absent du dictionnaire).
        var f = state.figures[state.current];
        // .html() insère le balisage SVG brut produit par le serveur
        // (le SVG doit être interprété, pas échappé).
        $("#codex-figure").html(f ? f.svg : $("<p/>").text(t("no_figure")));
        // Règles propres à l'onglet affiché (une par ligne), au-dessus du schéma.
        var rk = state.current === "where" ? "rules_where" : state.current === "macro" ? "rules_macro" :
            state.current.indexOf("chain:") === 0 ? "rules_chain" : state.current.indexOf("strip:") === 0 ? "rules_strip" : "";
        $("#codex-tab-rules").html(rk ? I18N.rulesHtml(rk) : "");
    }

    /**
     * Charge les schémas et les informations d'une technologie, puis met à jour l'affichage.
     * @param {string} key - identifiant de la technologie (valeur du jeton « tech »).
     */
    function load(key) {
        // Aucune technologie choisie : rien à charger.
        if (!key) { return; }
        // Réinitialise l'état pour la nouvelle technologie.
        state.key = key;
        state.figures = {};
        state.current = "macro";
        // Désactive les boutons d'export tant que les schémas ne sont pas chargés.
        $("#codex-export-docx, #codex-export-html").prop("disabled", true);
        status(t("st_analyzing"));
        // Appel REST GET /services/codex/figures?key=<key> : renvoie { figures: { id: { svg, w, h } } }.
        api("figures", "GET", { key: key }).done(function (res) {
            // Mémorise les schémas (objet vide si la réponse n'en contient pas).
            state.figures = res.figures || {};
            // Premier schéma affiché : « Où modifier ? » s'il existe (en tête du document), sinon la vue d'ensemble.
            if (state.figures.where && state.current === "macro") { state.current = "where"; }
            // Affiche les onglets et le schéma par défaut (« macro »).
            renderTabs();
            renderFigure();
            // Les exports deviennent possibles.
            $("#codex-export-docx, #codex-export-html").prop("disabled", false);
            // Efface le message « Analyse… ».
            status("");
        }).fail(function (xhr) {
            // Affiche le message d'erreur JSON du serveur s'il existe, sinon le statut HTTP textuel.
            status(t("err_generic", (xhr.responseJSON && xhr.responseJSON.error) || xhr.statusText), true);
        });
        // Appel REST GET /services/codex/technologies (en parallèle) : liste de toutes les technologies,
        // utilisée ici pour retrouver le nom, les sourcetypes et les TA de la technologie choisie.
        api("technologies", "GET").done(function (res) {
            // « tech » (et non « t », réservé à la fonction de traduction) : une technologie de la liste.
            (res.technologies || []).forEach(function (tech) {
                // Ne retient que la technologie dont la clé correspond.
                if (tech.key === key) {
                    // Nom lisible conservé dans l'état.
                    state.name = tech.name;
                    // Titre de la page : nom, nombre de sourcetypes et liste des TA (apps) concernés.
                    $("#codex-title").text(t("title_tech", tech.name, tech.sourcetypes.length, tech.apps.join(", ")));
                }
            });
        });
    }

    // SVG -> PNG (dataURL) via canvas, échelle 2 pour la netteté
    /**
     * Convertit un SVG en image PNG encodée en data URL (« data:image/png;base64,... »).
     * Pourquoi un canvas : Word n'affiche pas de façon fiable le SVG ; le navigateur sait dessiner
     * le SVG dans un <canvas>, qui sait ensuite s'exporter en PNG, sans aucune bibliothèque côté serveur.
     * @param {string} svg - balisage SVG complet.
     * @param {number} w - largeur du schéma en pixels.
     * @param {number} h - hauteur du schéma en pixels.
     * @returns {Promise} promesse jQuery résolue avec la data URL PNG, ou avec null en cas d'échec
     *          (jamais rejetée, pour ne pas interrompre la conversion des autres schémas).
     */
    function svgToPng(svg, w, h) {
        // Objet différé jQuery : la conversion est asynchrone (chargement de l'image).
        var d = $.Deferred();
        // Facteur d'agrandissement : image 2x plus grande pour rester nette une fois imprimée/zoomée.
        var scale = 2;
        // Élément image qui servira à décoder le SVG.
        var img = new Image();
        // Blob (fichier en mémoire) contenant le SVG, typé pour que le navigateur
        // le lise comme une image SVG.
        var blob = new Blob([svg], { type: "image/svg+xml;charset=utf-8" });
        // URL temporaire « blob: » pointant vers ce Blob, utilisable comme source de l'image.
        var url = URL.createObjectURL(blob);
        // Une fois le SVG chargé et décodé par le navigateur :
        img.onload = function () {
            // Canvas hors écran, dimensionné à la taille du schéma multipliée par l'échelle.
            var c = document.createElement("canvas");
            c.width = Math.round(w * scale);
            c.height = Math.round(h * scale);
            // Contexte de dessin 2D du canvas.
            var ctx = c.getContext("2d");
            // Fond blanc : sinon les zones transparentes du SVG deviendraient noires/transparentes dans Word.
            ctx.fillStyle = "#FFFFFF";
            ctx.fillRect(0, 0, c.width, c.height);
            // Dessine le SVG étiré à la taille du canvas (d'où l'agrandissement x2).
            ctx.drawImage(img, 0, 0, c.width, c.height);
            // Libère l'URL temporaire (évite une fuite mémoire).
            URL.revokeObjectURL(url);
            // Résout la promesse avec le contenu du canvas encodé en PNG base64.
            d.resolve(c.toDataURL("image/png"));
        };
        // SVG illisible : libère l'URL et résout avec null (le schéma sera simplement omis).
        img.onerror = function () { URL.revokeObjectURL(url); d.resolve(null); };
        // Démarre le chargement de l'image (déclenche onload ou onerror).
        img.src = url;
        // Renvoie une promesse en lecture seule (l'appelant ne peut pas la résoudre lui-même).
        return d.promise();
    }

    /**
     * Fait télécharger par le navigateur un fichier renvoyé par l'endpoint « export ».
     * @param {Object} res - réponse JSON :
     *        { content_b64: contenu en base64, mime: type MIME, filename: nom }.
     */
    function download(res) {
        // Décode le base64 en chaîne « binaire » (un caractère par octet) ; le base64 permet de
        // transporter un fichier binaire (docx) dans une réponse JSON.
        var bin = atob(res.content_b64);
        // Tableau d'octets de même longueur.
        var bytes = new Uint8Array(bin.length);
        // Copie chaque code de caractère (0-255) dans le tableau d'octets.
        for (var i = 0; i < bin.length; i++) { bytes[i] = bin.charCodeAt(i); }
        // Blob typé (ex. application/vnd.openxmlformats-officedocument.wordprocessingml.document).
        var blob = new Blob([bytes], { type: res.mime });
        // Lien <a> temporaire servant à déclencher le téléchargement.
        var a = document.createElement("a");
        // L'adresse du lien est une URL « blob: » vers le fichier en mémoire.
        a.href = URL.createObjectURL(blob);
        // L'attribut download force l'enregistrement sous ce nom au lieu de l'ouverture.
        a.download = res.filename;
        // Le lien doit être dans le document pour que le clic fonctionne dans tous les navigateurs.
        document.body.appendChild(a);
        // Clic simulé : lance le téléchargement.
        a.click();
        // Après 1 s (le temps que le téléchargement démarre) : libère l'URL et retire le lien du DOM.
        setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    }

    // Gestionnaire du bouton « Export Word » : récupère les schémas découpés en pages, les convertit
    // un par un en PNG, puis demande au serveur de générer le .docx et le télécharge.
    $("#codex-export-docx").on("click", function () {
        // PNG obtenus : { identifiant de schéma -> data URL }.
        var images = {};
        // Nombre de schémas déjà convertis (pour l'indicateur de progression).
        var done = 0;
        // Schémas renvoyés par le serveur pour l'export : { identifiant -> { svg, w, h } }.
        var pages = {};
        // Liste des identifiants de ces schémas.
        var ids = [];
        status(t("st_preparing"));
        // Étape 1 — Appel REST GET /services/codex/figures?key=...&sliced=1 : sliced=1 demande des schémas
        // découpés pour tenir sur une page Word. .then() renvoie une nouvelle promesse chaînable.
        var chain = api("figures", "GET", { key: state.key, sliced: 1 }).then(function (res) {
            pages = res.figures || {};
            ids = Object.keys(pages);
            status(t("st_converting", 0, ids.length));
        });
        // Étape 2 — conversion SVG -> PNG, schéma après schéma (séquentiellement, pour limiter la mémoire
        // utilisée par les canvas et afficher une progression régulière).
        chain = chain.then(function () {
            // Promesse déjà résolue servant de point de départ à la chaîne séquentielle.
            var c2 = $.Deferred().resolve().promise();
            ids.forEach(function (fid) {
                // Chaque conversion est accrochée à la fin de la précédente.
                c2 = c2.then(function () {
                // Schéma à convertir.
                var f = pages[fid];
                // Renvoyer la promesse fait attendre la fin de la conversion avant l'étape suivante.
                return svgToPng(f.svg, f.w, f.h).then(function (png) {
                    // Ne garde que les conversions réussies (png null en cas d'échec).
                    if (png) { images[fid] = png; }
                    done += 1;
                    status(t("st_converting", done, ids.length));
                });
                });
            });
            // Renvoie la fin de la chaîne : l'étape 3 n'a lieu qu'après la dernière conversion.
            return c2;
        });
        // Étape 3 — Appel REST POST /services/codex/export (corps JSON) : le serveur construit le .docx
        // avec les PNG fournis et renvoie le fichier encodé en base64.
        chain.then(function () {
            status(t("st_gen_docx"));
            return api("export", "POST", { key: state.key, format: "docx", images: images });
        }).done(function (res) {
            // Succès : téléchargement du fichier et rappel de la façon de l'importer dans Confluence.
            download(res);
            status(t("st_downloaded_docx", res.filename));
        }).fail(function (xhr) {
            // Échec de n'importe quelle étape : message JSON du serveur si disponible ;
            // xhr est testé car il peut ne pas être un objet requête selon l'étape en échec.
            status(t("err_export", (xhr && xhr.responseJSON && xhr.responseJSON.error) || t("err_see_log")), true);
        });
    });

    // Gestionnaire du bouton « Export HTML » : le serveur génère directement le HTML (schémas SVG inclus),
    // aucune conversion côté navigateur n'est nécessaire.
    $("#codex-export-html").on("click", function () {
        status(t("st_gen_html"));
        // Appel REST POST /services/codex/export avec format=html ; réponse { content_b64, mime, filename }.
        api("export", "POST", { key: state.key, format: "html" }).done(function (res) {
            download(res);
            status(t("st_downloaded", res.filename));
        }).fail(function () { status(t("err_export_html"), true); });
    });

    // Changement de technologie (jeton « tech ») : recharge tout ; v est la nouvelle valeur du jeton
    // (m, le modèle des jetons, n'est pas utilisé).
    tokens.on("change:tech", function (m, v) { load(v); });
    // Changement de sourcetype (jeton « st ») : affiche son bandeau d'extraction s'il existe,
    // puis redessine les onglets (les bandeaux visibles dépendent de « st »).
    tokens.on("change:st", function () {
        var st = tokens.get("st");
        // Sourcetype précis dont le bandeau existe : il devient le schéma affiché.
        if (st && st !== "*" && state.figures["strip:" + st]) { state.current = "strip:" + st; renderFigure(); }
        renderTabs();
    });
    // ------------------------------------------------------------------------------------ onglets de la page
    // La page est découpée en onglets pour éviter un affichage trop long : chaque ligne du tableau de bord dépend
    // du jeton de son onglet (depends="$tab_<id>$" dans la vue) ; seul le jeton de l'onglet choisi est posé.
    // L'onglet ouvert est gardé dans l'adresse (#<id>), pour un lien direct ou un rechargement.
    var PAGE_TABS = [["figs", "dash_tab_figs"], ["ta", "dash_tab_ta"], ["collect", "dash_tab_collect"],
                     ["st", "dash_tab_st"], ["fields", "dash_tab_fields"], ["index", "dash_tab_index"]];
    // Modèle des jetons « submitted » : les dépendances des lignes y sont aussi évaluées (formulaire).
    var submitted = mvc.Components.get("submitted");
    var page = { tab: null, alerts: 0 };

    /** Barre d'onglets de la page ; l'onglet « TA et alertes » porte le nombre d'alertes de la technologie. */
    function renderPageTabs() {
        var $b = $("#codex-pagetabs").empty();
        PAGE_TABS.forEach(function (x) {
            var on = x[0] === page.tab;
            var $btn = $("<button/>", { type: "button", "class": "cfg-tab" + (on ? " is-active" : ""), role: "tab",
                                        "aria-selected": on ? "true" : "false", "data-tab": x[0], text: t(x[1]) });
            if (x[0] === "ta" && page.alerts > 0) {
                $btn.append($("<span/>", { "class": "cfg-tab-count", text: page.alerts, title: t("dash_tab_alerts_n", page.alerts) }));
            }
            $btn.on("click", function () { showPageTab(x[0]); }).appendTo($b);
        });
    }

    /** Affiche un onglet de la page : pose son jeton, retire ceux des autres onglets. */
    function showPageTab(tab) {
        page.tab = tab;
        PAGE_TABS.forEach(function (x) {
            [tokens, submitted].forEach(function (m) {
                if (!m) { return; }
                if (x[0] === tab) { m.set("tab_" + x[0], "1"); } else { m.unset("tab_" + x[0]); }
            });
        });
        renderPageTabs();
        if (window.history && window.history.replaceState) {
            window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search + "#" + tab);
        }
    }

    // Nombre d'alertes renvoyé par la recherche du panneau « Alertes » (jeton nb_alerts posé à la fin de la recherche).
    tokens.on("change:nb_alerts", function (m, v) { page.alerts = parseInt(v, 10) || 0; renderPageTabs(); });
    var hashTab = (window.location.hash || "").replace("#", "");
    showPageTab(PAGE_TABS.some(function (x) { return x[0] === hashTab; }) ? hashTab : "figs");

    // Au chargement de la page : si une technologie est déjà choisie
    // (valeur par défaut ou URL form.tech=...),
    // l'événement change:tech ne se produira pas, d'où ce chargement initial explicite.
    if (tokens.get("tech")) { load(tokens.get("tech")); }
});
