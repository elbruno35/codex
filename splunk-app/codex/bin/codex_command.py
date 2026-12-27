"""Commande de recherche génératrice : | codex [technology=<clé>] [mode=technologies|sourcetypes|fields|index|indexes|inputs|alerts|apps|diverters|TA|overlay|explain|metric_tas|metric_names|gitlab_export|confluence_export|snapshot_sync|cim|declared] [app=<TA>] [sourcetype=<st>] [field=<champ>] [lang=fr|en]

Exemples :
  | codex
  | codex technology=fortinet mode=sourcetypes
  | codex technology=fortinet mode=fields sourcetype=fortigate_traffic
  | codex technology=fortinet mode=index
  | codex mode=alerts
  | codex mode=alerts lang=en

Langue (option lang, défaut « fr ») : les NOMS de champs des résultats sont internes et identiques dans
les deux langues (severite, constat, role...) ; les VALEURS textuelles (messages du moteur, rôles,
statuts, sévérités) sont produites dans la langue demandée. Les tableaux de bord renomment ensuite les
colonnes pour l'affichage.

Déclarée dans default/commands.conf, stanza [codex] : protocole « legacy » Intersplunk (chunked = false),
generating = true (la commande produit ses propres résultats, elle doit donc être en tête de recherche),
python.version = python3. Splunk lance un nouveau processus à chaque recherche : le cache de codex_common
ne survit pas d'une recherche à l'autre (contrairement au handler REST persistant).
"""
import os   # calcul du dossier du script
import sys  # sys.path et écriture sur stderr (search.log)

# Ajoute bin/ au chemin d'import : Splunk exécute le script sans garantir que son dossier y figure,
# or codex_common et le paquet codex/ y sont livrés.
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# API historique des commandes de recherche (lecture des arguments, écriture des résultats sur stdout).
import splunk.Intersplunk as si  # noqa: E402

import codex_common as TC  # noqa: E402  accès partagé au moteur et à ses paramètres
from codex_common import _  # noqa: E402  traduction des libellés produits ici (catalogue en_app.json)

# Sévérités des alertes : codes internes du moteur (français) -> texte source affiché (traduit par _).
# Les valeurs anglaises sont aussi reconnues, au cas où le moteur renverrait déjà une sévérité traduite.
SEVERITIES = {"bloquant": "bloquant", "blocking": "bloquant", "attention": "attention", "warning": "attention",
              "info": "info"}
# Statut d'une directive (mode overlay) : préfixe du statut français du moteur -> état court (texte source).
# Ordre important : « non appliqué » doit être testé avant « appliqué ».
OVERLAY_STATES = (("ÉCRASÉ", "écrasé"), ("non appliqué", "non appliqué"), ("masqué", "masqué"),
                  ("appliqué", "appliqué"))


def _w(w):
    """Formate un emplacement de configuration en texte lisible pour un champ de résultat.

    w : dictionnaire {app, dir, conf, stanza, key, line} ou None. Retour : par exemple
    « Splunk_TA_x/local/props.conf [stanza] KEY », le seul nom d'app si dir est absent, ou « » si
    l'emplacement est inconnu.
    """
    if not w or not w.get("app"):
        return ""
    s = "%s/%s/%s.conf [%s]" % (w["app"], w["dir"], w["conf"], w["stanza"]) if w.get("dir") else w["app"]
    if w.get("key"):
        s += " %s" % w["key"]  # ajoute la directive concernée
    return s


def _sev(code):
    """Libellé de sévérité dans la langue courante (« bloquant » -> « blocking » en anglais).

    code : sévérité du moteur ; une valeur inconnue est renvoyée telle quelle."""
    src = SEVERITIES.get((code or "").lower())
    return _(src) if src else code


def _overlay_rows(an, app, lang):
    """Lignes du mode overlay, complétées d'un champ « etat » (état court traduit : appliqué, écrasé,
    non appliqué, masqué) qui sert aux filtres et aux couleurs des tableaux de bord dans les deux langues.

    L'état est déduit du statut FRANÇAIS du moteur (texte stable) : le rapport est donc calculé une
    première fois en français (calcul léger : résolution de précédence déjà en cache dans l'Analyzer),
    puis dans la langue demandée ; les deux listes sont produites dans le même ordre.
    """
    TC.use_lang("fr")
    states = []  # état court (texte source français) de chaque ligne
    for r in an.overlay_report(app):
        st = r.get("statut") or ""
        states.append(next((v for pfx, v in OVERLAY_STATES if st.startswith(pfx)), ""))
    TC.use_lang(lang)  # retour à la langue demandée pour les textes affichés
    rows = an.overlay_report(app)
    for r, st in zip(rows, states):
        r["etat"] = _(st) if st else ""
    return rows


def _units(t, st_filter):
    """Unités documentées d'une technologie, filtrées par sourcetype= : [(unité, lignes de champs)].

    Unité = sourcetype final (champs communs si ses sources sont documentées à part) ou une de ses sources
    (« sourcetype [source::valeur] », voir Analyzer.unit_name). Filtre absent ou « * » : chaque sourcetype puis,
    pour ses sources, seulement leurs champs propres (pas de répétition des champs communs) ; filtre = une
    unité : tous ses champs."""
    out = []
    for s in t["sourcetypes"]:
        base = dict(s, unit=s["sourcetype"])
        if not st_filter or st_filter in ("*", s["sourcetype"]):
            out.append((base, s["fields"]))
        for so in s.get("sources") or []:
            if not st_filter or st_filter == "*":
                out.append((so, [r for r in so["fields"] if r["stanza"] == "source::" + so["source"]]))
            elif st_filter == so["unit"]:
                out.append((so, so["fields"]))
    return out


def rows_for(mode, key, st_filter, *options_app, **kw):
    """Calcule les lignes de résultat de la commande selon le mode demandé.

    mode : vue à produire (voir les branches ci-dessous). key : clé de technologie ou None.
    st_filter : sourcetype à retenir (modes fields et index ; None ou « * » = tous).
    options_app : nom de TA optionnel (mode overlay), passé en argument positionnel supplémentaire.
    kw : option nommée lang (« fr » par défaut, ou « en ») : langue des valeurs produites.
    Retour : liste de dictionnaires, un par résultat Splunk (les listes deviennent des champs multivalués).
    Lève ValueError si la technologie est inconnue.
    """
    lang = TC.norm_lang(kw.get("lang"))  # « fr » ou « en »
    an = TC.get_analyzer(lang=lang)  # fixe aussi la langue globale du moteur
    out = []
    # mode=overlay [app=<TA>] : pour chaque directive props.conf du TA, appliquée ou écrasée (par qui).
    if mode == "overlay":
        return _overlay_rows(an, options_app[0] if options_app else "", lang)
    # mode=metric_tas : TA de type métrique déclarés (metric_list) et suggérés (raisons de la détection).
    # mode=metric_names app=<TA> : métriques (noms ou motifs) déclarées par la configuration d'un TA métrique.
    if mode in ("metric_tas", "metric_names"):
        from codex import metrics as MET
        if mode == "metric_tas":
            sugg = MET.suggestions(an)
            for n in sorted(set(an.metric_apps) | set(sugg), key=lambda x: x.lower()):
                out.append({"TA": n, "libelle": an.cfg.apps[n].label, "declare": 1 if n in an.metric_apps else 0,
                            "raisons": sugg.get(n, [])})
            return out
        app = options_app[0] if options_app else ""
        if app not in an.cfg.apps:
            raise ValueError(_("TA inconnu : %s", lang) % app)
        d = MET.doc_for_app(an, app)
        for n in d["names"]:
            out.append({"metric_name": n["metric_name"], "type": n["kind"], "origine": n["source"],
                        "sourcetype": n["sourcetype"].split(", "), "index": [i["index"] for i in d["indexes"]]})
        return out
    # mode=explain sourcetype=<st> [field=<champ>] : déclarations de chaque champ du sourcetype dans l'ordre
    # d'exécution Splunk, avec leur effet et la déclaration retenue (retenue=1) ; ne demande pas de technologie.
    if mode == "explain":
        if not st_filter:
            raise ValueError(_("mode=explain : paramètre sourcetype obligatoire", lang))
        from codex import simulate as SIM
        d = SIM.explain(an, st_filter, kw.get("field") or None)
        for f in d["fields"]:
            for x in f["decls"]:
                out.append({"champ": f["field"], "etape": x["step"], "methode": x["method"], "cle": x["key"],
                            "stanza": x["stanza"], "definie_dans": _w(x["where"]), "ligne": x["where"].get("line", ""),
                            "configuration": x["config"], "transforms": x.get("transforms") or [],
                            "effet": x["status"], "retenue": 1 if x["retained"] else 0,
                            "ecrase_precedence": ["%s/%s: %s" % (o["app"], o["dir"], (o["value"] or "")[:120])
                                                  for o in x.get("losers") or []]})
        return out
    # mode=TA : inventaire de toutes les apps (copie de chaque dictionnaire de apps_overview).
    if mode in ("TA", "ta"):
        return [dict(a, techs=a["techs"]) for a in an.apps_overview()]
    # mode=technologies, ou tout mode sans technology= (sauf alerts) : liste des technologies.
    # mode=inputs sans technologie : tous les inputs connus (inputs.conf des TA + export HF), pour diagnostic
    # (vérifier qu'un input est bien lu, son index et le sourcetype qu'il déclare).
    if mode == "inputs" and not key:
        return [dict(r) for r in an.hf_inputs]
    # mode=declared : sourcetypes documentés de toutes les technologies, avec les index attendus ; sert de
    # référence à la vue « Santé de l'ingestion » (comparaison avec les données réellement indexées).
    # role = final (sourcetype interrogé en recherche) ou entree (sourcetype de collecte, avant réécriture).
    if mode == "declared" and not key:
        for tl in an.technology_list():
            t = TC.get_technology(tl["key"], lang)
            idx = {}
            for r in an.indexes_for(t):
                if not str(r["index"]).startswith("("):   # « (inconnu) » : index non déterminable
                    idx.setdefault(r["sourcetype"], set()).add(r["index"])
            seen = set()
            for s in t["sourcetypes"]:
                seen.add(s["sourcetype"])
                out.append({"sourcetype": s["sourcetype"], "technologie": tl["name"], "role": "final",
                            "index": sorted(idx.get(s["sourcetype"], ()))})
            for c in t["chains"]:
                if c["sourcetype"] not in seen:
                    seen.add(c["sourcetype"])
                    out.append({"sourcetype": c["sourcetype"], "technologie": tl["name"], "role": "entree",
                                "index": sorted(set().union(*[idx.get(f["sourcetype"], set()) for f in c["finals"]]))})
        return out
    if mode == "technologies" or (not key and mode not in ("alerts",)):
        for t in an.technology_list():
            out.append({"key": t["key"], "technologie": t["name"], "TA": t["apps"], "nb_sourcetypes": len(t["sourcetypes"]),
                        "sourcetypes": t["sourcetypes"]})
        return out
    # mode=alerts sans technologie : alertes de toutes les technologies.
    if mode == "alerts" and not key:
        # Les alertes sont produites au fil des analyses : on analyse d'abord chaque technologie et chaque
        # sourcetype pour que an.alerts soit complet (liste indépendante des vues déjà consultées).
        TC.ensure_complete(lang)
        seen = set()  # dédoublonnage sur (code de contrôle, message)
        for a in an.alerts:
            kk = (a["code"], a["message"])
            if kk in seen:
                continue
            seen.add(kk)
            out.append({"severite": _sev(a["severity"]), "controle": a["code"], "sourcetype": a["sourcetype"],
                        "technologie": sorted(x for x in a["techs"] if x), "constat": a["message"], "emplacement": a["where"]})
        return out
    # Modes suivants : ils portent sur une technologie précise, qui doit exister.
    if key not in an.techs:
        raise ValueError(_("technologie inconnue : %s") % key)
    t = TC.get_technology(key, lang)  # analyse complète de la technologie (dans la langue demandée)
    # mode=apps : TA de la technologie (libellé, version, rôle, inputs modulaires).
    if mode == "apps":
        for a in t["apps"]:
            out.append({"TA": a["name"], "libelle": a["label"], "version": a["version"], "role": a["role"],
                        "inputs_modulaires": a["modular_inputs"]})
    # mode=diverters : TA d'autres technologies qui peuvent détourner des événements de celle-ci (réécriture de
    # sourcetype sur un de ses sourcetypes, ex. TA Cisco sur [syslog]) ; une ligne par sourcetype source.
    elif mode == "diverters":
        for d in t.get("diverters", []):
            for r in d["redirects"]:
                out.append({"TA": d["name"], "technologies_ta": d["declared_techs"], "source": r["source"],
                            "vers": r["targets"], "technologie_cible": r["techs"], "version": d["version"]})
    # mode=sourcetypes (défaut avec technology=) : trois familles de lignes, distinguées par « role ».
    elif mode == "sourcetypes":
        # 1) sourcetypes d'entrée (chaînes d'indexation) : collecte, sourcetypes finaux visés et nombre
        #    d'actions TRANSFORMS, RULESET et SEDCMD ; « amont » si le flux vient d'une autre technologie.
        for c in t["chains"]:
            out.append({"sourcetype": c["sourcetype"], "role": _("entrée") + (_(" (amont : %s)") % c["upstream_tech"] if c.get("upstream") else ""),
                        "collecte": c["collection"], "vers": [f["sourcetype"] for f in c["finals"]],
                        "nb_transforms": sum(len(x["actions"]) for x in c["transforms"]),
                        "nb_ruleset": sum(len(x["actions"]) for x in c["rulesets"]), "nb_sedcmd": len(c["sedcmd"])})
        # 2) sourcetypes finaux (ceux interrogés en recherche) : datasets CIM « modèle.dataset »,
        #    champs extraits (méthode DYN = champs attendus mais dynamiques, comptés à part).
        for s in t["sourcetypes"]:
            cim = sorted(set("%s.%s" % (d["model"], d["dataset"]) for c in s["cim"] for d in c["datasets"]))
            out.append({"sourcetype": s["sourcetype"], "role": _("final"), "kv_mode": s["kv_mode"],
                        "provenance": s["from"] or _("direct"), "nb_champs": len([r for r in s["fields"] if r["method"] != "DYN"]),
                        "nb_champs_attendus": len([r for r in s["fields"] if r["method"] == "DYN"]),
                        "dynamique": s["dynamic"], "cim": cim, "collecte": s["collection"]})
            # Sources documentées à part (TA « distinction par source ») : une ligne par source, nommée
            # « sourcetype [source::valeur] » (valeur des listes de choix et des filtres sourcetype=).
            for so in s.get("sources") or []:
                cim2 = sorted(set("%s.%s" % (d["model"], d["dataset"]) for c in so["cim"] for d in c["datasets"]))
                out.append({"sourcetype": so["unit"], "role": _("final"), "kv_mode": s["kv_mode"],
                            "provenance": "source::%s" % so["source"],
                            "nb_champs": len([r for r in so["fields"] if r["method"] != "DYN"]),
                            "nb_champs_attendus": len([r for r in so["fields"] if r["method"] == "DYN"]),
                            "dynamique": so["dynamic"], "cim": cim2, "collecte": s["collection"]})
        # 3) sourcetypes déclarés mais non utilisés (aucun input actif, aucun flux utilisé ne les produit).
        for u in t.get("unused", []):
            out.append({"sourcetype": u["sourcetype"], "role": _("non utilisé"), "provenance": u["reason"],
                        "TA": u["apps"]})
        # 4) alias : sourcetypes renommés (directive rename de props.conf).
        for a in t["aliases"]:
            out.append({"sourcetype": a["sourcetype"], "role": _("alias"), "provenance": "rename → %s" % a["rename"]})
    # mode=fields [sourcetype=<st>] : un résultat par champ et par sourcetype final, dans l'ordre
    # d'application (ordre, méthode, nom), avec l'emplacement de la définition et ce qu'elle écrase.
    elif mode == "fields":
        for s, rows in _units(t, st_filter):
            for r in sorted(rows, key=lambda r: (r["order"], r["method"], r["field"])):
                out.append({"sourcetype": s["unit"], "champ": r["field"], "methode": r["method_label"],
                            "phase": _("indexation") if r["phase"] == "index" else _("recherche"), "ordre": r["order"],
                            "configuration": r["config"], "sources": r["sources"], "definie_dans": _w(r["where"]),
                            "ligne": r["where"].get("line", ""), "cim": r["cim"], "condition": r["condition"],
                            "remarque": r["note"],
                            # définitions masquées par la précédence (valeur tronquée à 120 caractères)
                            "ecrase": ["%s/%s: %s" % (o["app"], o["dir"], o["value"][:120]) for o in r["overridden"]]})
    # mode=cim [sourcetype=<st>] : couverture des champs CIM par dataset atteint (tags), par sourcetype final.
    elif mode == "cim":
        for s, _rows in _units(t, st_filter):
            for c in s.get("cim_coverage", []):
                out.append({"sourcetype": s["unit"], "modele": c["model"], "dataset": c["dataset"],
                            "couverture": "%d/%d" % (len(c["present"]), len(c["expected"])), "pct": c["ratio"],
                            "manquants": c["missing"], "presents": c["present"],
                            "remarque": _("borne basse : champs KV_MODE / dynamiques non énumérables") if c["dynamic"] else ""})
    # mode=index [sourcetype=<st>] : directives appliquées à l'indexation, par étape de traitement.
    elif mode == "index":
        for c in t["chains"]:
            if st_filter and st_filter not in ("*", c["sourcetype"]):
                continue
            # Étapes dans l'ordre du pipeline : découpage/horodatage, SEDCMD, TRANSFORMS, RULESET, autres.
            for grp, items in (("parsing", c["parsing"]), ("sedcmd", c["sedcmd"]), ("transforms", c["transforms"]),
                               ("ruleset", c["rulesets"]), ("autre", c["other"])):
                for it in items:
                    # étape : noms techniques inchangés dans les deux langues, sauf « autre » (traduit)
                    out.append({"sourcetype": c["sourcetype"], "etape": _(grp) if grp == "autre" else grp, "directive": it["key"], "valeur": it["value"],
                                "definie_dans": _w(it["where"]), "ligne": it["where"].get("line", ""),
                                "ecrase": ["%s/%s: %s" % (o["app"], o["dir"], o["value"][:120]) for o in it["overridden"]]})
    # mode=indexes : index attendus par sourcetype final (index par défaut des entrées
    # + réécritures d'index).
    elif mode == "indexes":
        for r in an.indexes_for(t):
            out.append(r)
    # mode=inputs : inputs HF rattachés à la technologie (copie de chaque ligne).
    elif mode == "inputs":
        for r in t.get("hf_inputs", []):
            out.append(dict(r))
    # mode=alerts avec technology= : alertes de cette seule technologie.
    elif mode == "alerts":
        for a in t["alerts"]:
            out.append({"severite": _sev(a["severity"]), "controle": a["code"], "sourcetype": a["sourcetype"],
                        "constat": a["message"], "emplacement": a["where"]})
    # Un mode inconnu avec une technologie valide renvoie simplement zéro résultat.
    return out


def gitlab_export_rows(options, lang):
    """mode=gitlab_export target=<cible> [dry_run=1] [publish_mode=mr|commit] : export vers GitLab.

    Utilisé par la recherche planifiée codex_gitlab_export_<cible> (export automatique). La commande ne lit
    aucun secret : elle appelle le handler REST de l'app avec le jeton de session de la recherche (passauth),
    qui contrôle la capacité codex_gitlab de l'utilisateur (compte de service run_as) puis exécute l'export
    de façon synchrone (wait=1). Retour : une ligne de résultat (état, nombres de fichiers, commit, MR)."""
    import json
    import splunk.rest as R
    key = TC.SESSION.get("key")
    if not key:
        raise ValueError(_("mode=gitlab_export : jeton de session indisponible (passauth = true attendu)", lang))
    target = options.get("target") or ""
    if not target:
        raise ValueError(_("mode=gitlab_export : paramètre target obligatoire", lang))
    args = {"target": target, "wait": "1", "lang": lang, "codex_client": "command",
            "trigger": "scheduled" if options.get("trigger", "scheduled") == "scheduled" else "manual",
            "dry_run": "1" if options.get("dry_run") in ("1", "true") else "0"}
    if options.get("publish_mode"):
        args["mode"] = options["publish_mode"]
    resp, content = R.simpleRequest("/services/codex/gitlab_export?output_mode=json", sessionKey=key, method="POST",
                                    postargs=args, raiseAllErrors=False, timeout=3600)
    try:
        body = json.loads(content)
    except (TypeError, ValueError):
        body = {"error": str(content)[:500]}
    status = int(getattr(resp, "status", 0) or resp.get("status", 0))
    job = body.get("job") or {}
    res = job.get("result") or {}
    counts = res.get("counts") or {}
    return [{"target": target, "http_status": status, "etat": job.get("state") or "error",
             "statut": res.get("status") or "", "mode": job.get("mode") or args.get("mode", ""),
             "crees": counts.get("create", 0), "modifies": counts.get("update", 0), "supprimes": counts.get("delete", 0),
             "identiques": counts.get("same", 0), "commit": (res.get("commit") or {}).get("web_url") or "",
             "merge_request": (res.get("mr") or {}).get("web_url") or "", "duree_s": job.get("duration", ""),
             "erreur": job.get("error") or body.get("error") or ""}]


def confluence_export_rows(options, lang):
    """mode=confluence_export target=<cible> [dry_run=1] : export vers Confluence (recherche planifiée
    codex_confluence_export_<cible>). Même principe que gitlab_export : appel synchrone du handler REST avec le
    jeton de session de la recherche (passauth), qui contrôle la capacité codex_confluence du compte de service."""
    import json
    import splunk.rest as R
    key = TC.SESSION.get("key")
    if not key:
        raise ValueError(_("mode=confluence_export : jeton de session indisponible (passauth = true attendu)", lang))
    target = options.get("target") or ""
    if not target:
        raise ValueError(_("mode=confluence_export : paramètre target obligatoire", lang))
    args = {"target": target, "wait": "1", "lang": lang, "codex_client": "command",
            "trigger": "scheduled" if options.get("trigger", "scheduled") == "scheduled" else "manual",
            "dry_run": "1" if options.get("dry_run") in ("1", "true") else "0"}
    resp, content = R.simpleRequest("/services/codex/confluence_export?output_mode=json", sessionKey=key, method="POST",
                                    postargs=args, raiseAllErrors=False, timeout=3600)
    try:
        body = json.loads(content)
    except (TypeError, ValueError):
        body = {"error": str(content)[:500]}
    status = int(getattr(resp, "status", 0) or resp.get("status", 0))
    job = body.get("job") or {}
    res = job.get("result") or {}
    counts = res.get("counts") or {}
    return [{"target": target, "http_status": status, "etat": job.get("state") or "error", "statut": res.get("status") or "",
             "crees": counts.get("create", 0), "modifies": counts.get("update", 0), "supprimes": counts.get("delete", 0),
             "identiques": counts.get("same", 0), "conflits": counts.get("conflict", 0),
             "page_racine": (res.get("root") or {}).get("url") or "", "duree_s": job.get("duration", ""),
             "erreur": job.get("error") or body.get("error") or ""}]


def snapshot_sync_rows(options, lang):
    """mode=snapshot_sync [force=1] : synchronise les instantanés de configuration des HF (index -> KV store)
    par le handler REST (recherche planifiée codex_snapshot_sync). Une ligne par hôte."""
    import json
    import splunk.rest as R
    key = TC.SESSION.get("key")
    if not key:
        raise ValueError(_("mode=snapshot_sync : jeton de session indisponible (passauth = true attendu)", lang))
    args = {"lang": lang, "codex_client": "command", "force": "1" if options.get("force") in ("1", "true") else "0"}
    resp, content = R.simpleRequest("/services/codex/snapshot_sync?output_mode=json", sessionKey=key, method="POST",
                                    postargs=args, raiseAllErrors=False, timeout=900)
    try:
        body = json.loads(content)
    except (TypeError, ValueError):
        body = {"error": str(content)[:500]}
    status = int(getattr(resp, "status", 0) or resp.get("status", 0))
    if body.get("skipped"):
        return [{"etat": "ignore", "http_status": status, "detail": body.get("reason", "")}]
    if body.get("error"):
        return [{"etat": "erreur", "http_status": status, "detail": body["error"]}]
    m = body.get("meta") or {}
    rows = []
    for h, i in sorted((m.get("hosts") or {}).items()):
        rows.append({"etat": "perime" if i.get("stale") else "ok", "hote": h, "role": i.get("role"), "fichiers": i.get("files"),
                     "manquants": i.get("missing"), "instantane": i.get("snapshot"), "generation": m.get("generation"),
                     "evenements": m.get("events"), "duree_s": m.get("duration")})
    return rows or [{"etat": "vide", "http_status": status, "detail": _("aucun instantané dans l'index", lang)}]


def main():
    """Point d'entrée appelé par Splunk : lit les options, calcule les lignes et les renvoie à la recherche."""
    lang = TC.DEFAULT_LANG  # langue des messages d'erreur tant que les options ne sont pas lues
    try:
        # Arguments de la commande : mots-clés libres (non utilisés) et options « nom=valeur ».
        keywords, options = si.getKeywordsAndOptions()
        # Retire les guillemets éventuels autour des valeurs (ex. technology="fortinet").
        options = dict((k, (v or "").strip('"').strip("'")) for k, v in options.items())
        # Langue des valeurs produites : lang=fr|en (défaut fr ; « fr-FR », « en-US »... acceptés).
        lang = TC.norm_lang(options.get("lang"))
        # Jeton de session de la recherche (passauth) : appels du handler REST (exports, synchronisation) et
        # lecture des instantanés de configuration (collection KV). Lu une seule fois : stdin est consommé.
        _r, _d, sett = si.getOrganizedResults()
        TC.SESSION["key"] = sett.get("sessionKey") or None
        key = options.get("technology") or options.get("key")  # « key » accepté comme alias
        # Mode par défaut : sourcetypes si une technologie est donnée, sinon liste des technologies.
        mode = options.get("mode") or ("sourcetypes" if key else "technologies")
        if mode == "gitlab_export":
            si.outputResults(gitlab_export_rows(options, lang))
            return
        if mode == "confluence_export":
            si.outputResults(confluence_export_rows(options, lang))
            return
        if mode == "snapshot_sync":
            si.outputResults(snapshot_sync_rows(options, lang))
            return
        # « ta » accepté comme alias de « app » (mode overlay).
        rows = rows_for(mode, key, options.get("sourcetype"), options.get("app") or options.get("ta"), lang=lang,
                        field=options.get("field") or options.get("champ"))
        si.outputResults(rows)  # écrit les résultats (CSV) sur stdout, lus par splunkd
    except Exception as e:
        import traceback
        sys.stderr.write(traceback.format_exc())  # visible dans search.log (Job Inspector)
        # Message d'erreur affiché dans l'interface de recherche à la place des résultats.
        si.generateErrorResults(_("codex : %s: %s (détail dans search.log)", lang) % (type(e).__name__, e))


# Exécuté par Splunk comme script : lancement de la commande.
if __name__ == "__main__":
    main()
