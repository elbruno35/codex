"""Gouvernance des knowledge objects : inventaire, partage, propriétaires et contrôles d'hygiène.

Lecture seule de la configuration déjà chargée par l'Analyzer (aucun appel Splunk) :
- inventaire par app et par type d'objet (default/ et local/) ;
- partage de chaque objet (metadata : export = system -> global, sinon app) et propriétaire (local.meta) ;
- constats d'hygiène :
  * LOCAL_DANS_TA_EDITEUR : objets dans local/ d'un TA éditeur (modifiés sur place, perdus ou masqués à la
    mise à jour ; à déplacer dans un TA de surcharge) ;
  * TRANSFORM_INUTILISE : stanza de transforms.conf référencée par aucun REPORT-/TRANSFORMS-/LOOKUP- ni par
    une recherche (lookup / inputlookup / outputlookup) ;
  * LOOKUP_FICHIER_ABSENT : définition de lookup dont le fichier CSV n'existe dans aucune app ;
  * LOOKUP_FICHIER_ORPHELIN : fichier CSV d'un dossier lookups/ qu'aucune définition ni recherche n'utilise ;
  * MACRO_INUTILISEE : macro référencée par aucune recherche (eventtypes, macros, recherches planifiées, vues) ;
  * EVENTTYPE_SANS_TAG : eventtype sans tag activé (aucun effet sur les data models CIM) ;
  * NOM_EN_DOUBLE : même nom de transforms / macro / eventtype / recherche dans plusieurs apps (une seule
    définition gagne, selon la précédence) ;
  * RECHERCHE_PLANIFIEE_TA : recherche planifiée active livrée dans un TA (coût de recherche, à valider) ;
  * NOM_AVEC_ESPACE : nom d'objet contenant des espaces (références fragiles dans les recherches).
Le rapport est trié et déterministe (export GitLab reproductible).
"""
import os
import re

from .i18n import _

# Types d'objets inventoriés : fichier .conf -> clé du libellé.
TYPES = (("props", "props"), ("transforms", "transforms"), ("eventtypes", "eventtypes"), ("tags", "tags"),
         ("macros", "macros"), ("savedsearches", "savedsearches"), ("collections", "collections"),
         ("workflow_actions", "workflow_actions"), ("fields", "fields"), ("datamodels", "datamodels"))
VENDOR_RE = re.compile(r"^(Splunk_TA_|Splunk_SA_|TA-(?!private)|SA-|DA-)", re.I)
MACRO_REF_RE = re.compile(r"`([^`(\s]+)(?:\([^`]*\))?`")
LOOKUP_REF_RE = re.compile(r"\b(?:lookup|inputlookup|outputlookup)\s+(?:[a-z_]+=\S+\s+)*\"?([\w.\-:]+)", re.I)


def _views(app):
    """Vues Simple XML / Dashboard Studio de l'app : {nom: (couche, texte)}."""
    out = {}
    for layer in (app.default, app.local):
        d = os.path.join(layer.path, "data", "ui", "views")
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for f in names:
            if f.endswith(".xml"):
                try:
                    with open(os.path.join(d, f), "rb") as fh:
                        out[f[:-4]] = (layer.kind, fh.read().decode("utf-8", "replace"))
                except OSError:
                    pass
    return out


def _lookup_files(app):
    try:
        return sorted(f for f in os.listdir(os.path.join(app.path, "lookups"))
                      if f.lower().endswith((".csv", ".csv.gz", ".kmz")))
    except OSError:
        return []


def _sharing(app, conf, name):
    """(partage, propriétaire) d'un objet d'après les metadata de l'app (objet, type, puis app)."""
    meta = app.meta
    export, owner = None, ""
    for key in ("", conf, "%s/%s" % (conf, name)):
        m = meta.get(key, {})
        if "export" in m:
            export = m["export"]
        if m.get("owner"):
            owner = m["owner"]
    return ("global" if (export or "none").strip() == "system" else "app"), owner


def report(an):
    """Rapport de gouvernance : {inventory, objects, findings, owners, lookups, summary}."""
    cfg = an.cfg
    apps = dict((n, a) for n, a in cfg.apps.items() if not an.is_excluded(n))
    inventory, objects, findings = [], [], []
    names = {}          # (type, nom) -> [apps]
    texts = []          # textes de recherche (macros, eventtypes, recherches planifiées, vues)
    refs_transforms = set()
    lookup_defs = {}    # nom de définition -> (app, fichier ou "")

    def finding(sev, code, app, otype, name, msg):
        findings.append({"severity": sev, "code": code, "app": app, "type": otype, "name": name, "message": msg})

    for an_name in sorted(apps, key=str.lower):
        app = apps[an_name]
        vendor = bool(VENDOR_RE.match(an_name))
        for conf, _key in TYPES:
            d_st = set(app.default.conf(conf).stanzas) if app.default.conf(conf) else set()
            l_st = set(app.local.conf(conf).stanzas) if app.local.conf(conf) else set()
            d_st.discard("default")
            l_st.discard("default")
            if not (d_st or l_st):
                continue
            inventory.append({"app": an_name, "type": conf, "default": len(d_st), "local": len(l_st),
                              "total": len(d_st | l_st)})
            for st in sorted(d_st | l_st):
                sharing, owner = _sharing(app, conf, st)
                layers = [k for k, s in (("default", d_st), ("local", l_st)) if st in s]
                objects.append({"app": an_name, "type": conf, "name": st, "layers": layers, "sharing": sharing,
                                "owner": owner})
                names.setdefault((conf, st), []).append(an_name)
                if " " in st.strip() and conf in ("transforms", "macros", "eventtypes", "savedsearches"):
                    finding("info", "NOM_AVEC_ESPACE", an_name, conf, st,
                            _("nom avec espace : les références dans les recherches doivent être entre guillemets"))
            if vendor and l_st and conf in ("props", "transforms", "eventtypes", "tags", "macros", "savedsearches"):
                finding("attention", "LOCAL_DANS_TA_EDITEUR", an_name, conf, ", ".join(sorted(l_st)[:8]) +
                        (" …" if len(l_st) > 8 else ""),
                        _("%d objet(s) dans local/ d'un TA éditeur : modifications sur place, à déplacer dans un TA de "
                          "surcharge (sinon masquées ou perdues lors d'une mise à jour)") % len(l_st))
        # Textes de recherche et références.
        for conf, field in (("macros", "definition"), ("eventtypes", "search"), ("savedsearches", "search")):
            for layer in (app.default, app.local):
                cf = layer.conf(conf)
                if not cf:
                    continue
                for st, kv in cf.stanzas.items():
                    if field in kv:
                        texts.append(kv[field].value)
        for name, (_kind, txt) in _views(app).items():
            texts.append(txt)
            sharing, owner = _sharing(app, "views", name)
            objects.append({"app": an_name, "type": "views", "name": name, "layers": [_kind], "sharing": sharing,
                            "owner": owner})
        # Références des transforms depuis props, et définitions de lookups.
        for layer in (app.default, app.local):
            cf = layer.conf("props")
            if cf:
                for st, kv in cf.stanzas.items():
                    for k, e in kv.items():
                        ku = k.upper()
                        if ku.startswith(("REPORT-", "TRANSFORMS-", "RULESET-")):
                            # Listes séparées par virgules (REPORT/TRANSFORMS) ou espaces (RULESET des ingest actions).
                            refs_transforms.update(x for x in re.split(r"[,\s]+", e.value) if x)
                        elif ku.startswith("LOOKUP-"):
                            m = re.match(r"\s*(\S+)", e.value)
                            if m:
                                refs_transforms.add(m.group(1))
                        elif ku == "METRIC-SCHEMA-TRANSFORMS":
                            refs_transforms.update(x.strip() for x in e.value.split(",") if x.strip())
            tf = layer.conf("transforms")
            if tf:
                for st, kv in tf.stanzas.items():
                    if any(k in kv for k in ("filename", "collection", "external_cmd", "external_type")):
                        lookup_defs[st] = (an_name, kv["filename"].value.strip() if "filename" in kv else "")
    blob = "\n".join(texts)
    for m in LOOKUP_REF_RE.finditer(blob):
        refs_transforms.add(m.group(1))
    macro_refs = set(m.group(1) for m in MACRO_REF_RE.finditer(blob))
    # Fichiers de lookup présents (toutes apps lues, exclues comprises : un fichier peut être partagé).
    files = {}
    for n, a in cfg.apps.items():
        for f in _lookup_files(a):
            files.setdefault(f, []).append(n)
    referenced_files = set(fn for _a, fn in lookup_defs.values() if fn)
    for m in LOOKUP_REF_RE.finditer(blob):
        if m.group(1).lower().endswith(".csv"):
            referenced_files.add(m.group(1))
    lookups = []
    for name in sorted(lookup_defs):
        app_n, fn = lookup_defs[name]
        present = fn in files if fn else None
        lookups.append({"definition": name, "app": app_n, "file": fn, "file_present": present,
                        "file_apps": files.get(fn, []), "used": name in refs_transforms})
        if fn and not present:
            finding("attention", "LOOKUP_FICHIER_ABSENT", app_n, "transforms", name,
                    _("le fichier %s n'existe dans aucun dossier lookups/ : le lookup échouera") % fn)
    for fn in sorted(files):
        for app_n in files[fn]:
            if app_n in apps and fn not in referenced_files:
                finding("info", "LOOKUP_FICHIER_ORPHELIN", app_n, "lookups", fn,
                        _("fichier de lookup utilisé par aucune définition ni recherche"))
    # Transforms et macros inutilisés.
    for o in objects:
        if o["type"] == "transforms" and o["name"] not in refs_transforms and o["name"] not in lookup_defs:
            finding("info", "TRANSFORM_INUTILISE", o["app"], "transforms", o["name"],
                    _("référencé par aucun REPORT-, TRANSFORMS-, RULESET- ou LOOKUP- de props.conf"))
        elif o["type"] == "transforms" and o["name"] in lookup_defs and o["name"] not in refs_transforms:
            finding("info", "TRANSFORM_INUTILISE", o["app"], "transforms", o["name"],
                    _("définition de lookup utilisée par aucun LOOKUP- ni aucune recherche lue"))
        elif o["type"] == "macros":
            base = o["name"].split("(")[0]
            if base not in macro_refs:
                finding("info", "MACRO_INUTILISEE", o["app"], "macros", o["name"],
                        _("macro référencée par aucune recherche lue (eventtypes, macros, recherches, vues)"))
    # Eventtypes sans tag.
    tagged = set()
    for st in cfg.all_stanzas("tags"):
        if st.startswith("eventtype="):
            r = cfg.resolve("tags", st, "global")  # inventaire : tags de toutes les apps, exportés ou non
            if any(e.value.strip().lower() == "enabled" for e in r.values()):
                tagged.add(st[len("eventtype="):])
    for o in objects:
        if o["type"] == "eventtypes" and o["name"] not in tagged:
            finding("info", "EVENTTYPE_SANS_TAG", o["app"], "eventtypes", o["name"],
                    _("aucun tag activé : l'eventtype n'alimente aucun data model CIM"))
    # Noms en double entre apps.
    for (conf, st), lst in sorted(names.items()):
        if conf in ("transforms", "macros", "eventtypes", "savedsearches") and len(set(lst)) > 1:
            finding("attention", "NOM_EN_DOUBLE", ", ".join(sorted(set(lst))), conf, st,
                    _("défini dans %d apps : une seule définition s'applique (précédence)") % len(set(lst)))
    # Recherches planifiées actives livrées par des TA.
    for an_name in sorted(apps, key=str.lower):
        app = apps[an_name]
        for layer in (app.default, app.local):
            cf = layer.conf("savedsearches")
            if not cf:
                continue
            for st, kv in sorted(cf.stanzas.items()):
                sched = kv.get("enableSched")
                dis = kv.get("disabled")
                if sched and sched.value.strip().lower() in ("1", "true") and not (
                        dis and dis.value.strip().lower() in ("1", "true")):
                    finding("info", "RECHERCHE_PLANIFIEE_TA", an_name, "savedsearches", st,
                            _("recherche planifiée active (%s) : coût de recherche à valider")
                            % (kv["cron_schedule"].value if "cron_schedule" in kv else "?"))
    owners = {}
    for o in objects:
        if o["owner"]:
            owners.setdefault(o["owner"], 0)
            owners[o["owner"]] += 1
    sev_rank = {"attention": 0, "info": 1}
    findings.sort(key=lambda f: (sev_rank.get(f["severity"], 2), f["code"], f["app"].lower(), f["name"]))
    summary = {"apps": len(apps), "objects": len(objects),
               "global": len([o for o in objects if o["sharing"] == "global"]),
               "local": len([o for o in objects if "local" in o["layers"]]),
               "findings": len(findings)}
    counts = {}
    for f in findings:
        counts[f["code"]] = counts.get(f["code"], 0) + 1
    summary["by_code"] = counts
    return {"inventory": inventory, "objects": objects, "findings": findings,
            "owners": [{"owner": k, "objects": v} for k, v in sorted(owners.items())],
            "lookups": lookups, "summary": summary}
