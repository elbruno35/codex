"""Export de la documentation des TA vers Confluence : cibles, secrets, planification, tâches, construction
des pages. Utilisé par le handler REST (routes /confluence_*) et par la commande | codex mode=confluence_export.

- codex_confluence.conf : une stanza par cible nommée (édition, URL, espace, page parente, titres, proxy, AC,
  langue, schémas, planification). Écrit par REST (configs/conf-codex_confluence).
- storage/passwords de l'app : realm « codex_confluence » (jeton : PAT Data Center ou jeton API Cloud) et
  « codex_confluence_proxy » (mot de passe du proxy), nom = cible. Lus uniquement par le handler REST avec
  le jeton système, jamais renvoyés au navigateur.
- Recherche planifiée codex_confluence_export_<cible> : | codex mode=confluence_export target=<cible>,
  propriétaire = compte de service (rôle codex_service), désactivée tant que l'export automatique n'est pas
  activé.
- Tâches : fichiers JSON partagés avec l'export GitLab (var/run/codex/gitlab_jobs, champ kind = confluence) ;
  journal : var/log/splunk/codex_confluence.log (indexé dans _internal).
"""
import re
import threading
import time
import uuid
from urllib.parse import quote

import codex_common as TC
import codex_publish as PUBG
from codex import confluence as CF

KIND = "confluence"
CONF = "codex_confluence"
REALM_TOKEN = "codex_confluence"
REALM_PROXY = "codex_confluence_proxy"
CAPABILITY = "codex_confluence"
SAVED_PREFIX = "codex_confluence_export_"
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
# Clés d'une cible et valeurs par défaut (documentées dans README/codex_confluence.conf.spec).
DEFAULTS = {
    "kind": "dc", "url": "", "space": "", "parent_id": "", "user": "",
    "root_title": "Documentation des TA Splunk", "title_prefix": "TA · ", "lang": "fr", "diagrams": "auto",
    "delete_obsolete": "1", "proxy_url": "", "proxy_user": "", "ca_file": "", "verify_ssl": "1", "timeout": "60",
    "schedule_enabled": "0", "cron_schedule": "37 2 * * *", "run_as": "svc_codex", "description": "",
}


def _(text, lang=None):
    return TC._(text, lang)


def can_confluence(caps):
    return CAPABILITY in caps or "admin_all_objects" in caps


# --- Cibles --------------------------------------------------------------------------------------------

def list_targets(key):
    st, obj = PUBG._rest(PUBG._ns("configs/conf-%s" % CONF), key)
    out = {}
    if st == 200:
        for e in obj.get("entry") or []:
            if e["name"] == "default":
                continue
            c = dict(DEFAULTS)
            c.update(dict((k, "" if v is None else str(v)) for k, v in (e.get("content") or {}).items() if k in DEFAULTS))
            out[e["name"]] = c
    return out


def validate_target(name, v, lang):
    errs = []
    if not NAME_RE.match(name or ""):
        errs.append(_("nom de cible invalide (lettres, chiffres, _ et -, 40 caractères au plus)", lang))
    if v.get("kind") not in ("dc", "cloud"):
        errs.append(_("édition Confluence : dc (Data Center / Server) ou cloud", lang))
    if not re.match(r"^https?://[^\s/]+", v.get("url") or ""):
        errs.append(_("URL Confluence invalide (https://confluence.exemple.fr ou https://site.atlassian.net)", lang))
    if not re.match(r"^[A-Za-z0-9_~-]{1,255}$", v.get("space") or ""):
        errs.append(_("clé d'espace Confluence obligatoire (ex. SOC)", lang))
    if v.get("parent_id") and not re.match(r"^\d{1,20}$", v["parent_id"]):
        errs.append(_("page parente : identifiant numérique de la page (vide = racine de l'espace)", lang))
    if v.get("kind") == "cloud" and "@" not in (v.get("user") or ""):
        errs.append(_("Confluence Cloud : e-mail du compte obligatoire (authentification e-mail + jeton API)", lang))
    if not (v.get("root_title") or "").strip() or len(v["root_title"]) > 200:
        errs.append(_("titre de la page racine obligatoire (200 caractères au plus)", lang))
    if len(v.get("title_prefix") or "") > 60:
        errs.append(_("préfixe des titres : 60 caractères au plus", lang))
    if v.get("lang") not in ("fr", "en"):
        errs.append(_("langue : fr ou en", lang))
    if v.get("diagrams") not in ("auto", "png", "svg", "none"):
        errs.append(_("schémas : auto, png, svg ou none", lang))
    if v.get("proxy_url") and not re.match(r"^https?://[^\s]+$", v["proxy_url"]):
        errs.append(_("URL de proxy invalide (http://proxy:3128)", lang))
    if v.get("cron_schedule") and len(v["cron_schedule"].split()) != 5:
        errs.append(_("planification : expression cron à 5 champs", lang))
    try:
        if not 5 <= int(v.get("timeout") or 60) <= 600:
            raise ValueError
    except ValueError:
        errs.append(_("délai d'attente : 5 à 600 secondes", lang))
    return errs


def save_target(sys_key, name, values):
    vals = dict((k, str(values.get(k, DEFAULTS[k]))) for k in DEFAULTS)
    st, o = PUBG._rest(PUBG._ns("configs/conf-%s/%s" % (CONF, quote(name, safe=""))), sys_key, "POST", vals)
    if st == 404:
        st, o = PUBG._rest(PUBG._ns("configs/conf-%s" % CONF), sys_key, "POST", dict(vals, name=name))
    if st not in (200, 201):
        raise RuntimeError("configs/conf-%s : HTTP %s %s" % (CONF, st, o))


def delete_target(sys_key, name):
    PUBG._rest(PUBG._ns("configs/conf-%s/%s" % (CONF, quote(name, safe=""))), sys_key, "DELETE")
    for realm in (REALM_TOKEN, REALM_PROXY):
        PUBG.delete_secret(sys_key, realm, name)
    PUBG._rest(PUBG._ns("saved/searches/%s" % quote(SAVED_PREFIX + name, safe="")), sys_key, "DELETE")


def secret_status(sys_key, names):
    return dict((n, {"token": bool(PUBG.get_secret(sys_key, REALM_TOKEN, n)),
                     "proxy_password": bool(PUBG.get_secret(sys_key, REALM_PROXY, n))}) for n in names)


def schedule_search(name):
    return "| codex mode=confluence_export target=%s" % name


def sync_schedule(sys_key, name, conf):
    """Crée ou met à jour la recherche planifiée de la cible (désactivée tant que schedule_enabled = 0)."""
    ss = SAVED_PREFIX + name
    enabled = conf.get("schedule_enabled") == "1"
    args = {"search": schedule_search(name), "cron_schedule": conf.get("cron_schedule") or DEFAULTS["cron_schedule"],
            "is_scheduled": "1" if enabled else "0", "disabled": "0" if enabled else "1",
            "dispatchAs": "owner", "description": "codex : export automatique vers Confluence (cible %s)" % name,
            "dispatch.earliest_time": "-1m", "dispatch.latest_time": "now", "schedule_window": "auto"}
    st, _o = PUBG._rest(PUBG._ns("saved/searches/%s" % quote(ss, safe="")), sys_key, "POST", args)
    if st == 404:
        st, _o = PUBG._rest(PUBG._ns("saved/searches"), sys_key, "POST", dict(args, name=ss))
    if st not in (200, 201):
        return {"saved_search": ss, "ok": False, "error": "HTTP %s" % st}
    acl = {"sharing": "app", "owner": conf.get("run_as") or "nobody",
           "perms.read": "admin,sc_admin,codex_admin,codex_service", "perms.write": "admin,sc_admin,codex_admin"}
    st2, _o2 = PUBG._rest(PUBG._ns("saved/searches/%s/acl" % quote(ss, safe="")), sys_key, "POST", acl)
    return {"saved_search": ss, "ok": st2 in (200, 201), "enabled": enabled,
            "error": "" if st2 in (200, 201) else "acl HTTP %s" % st2}


def make_client(conf, token, proxy_password=""):
    proxy = PUBG.GL.proxy_url_with_auth(conf.get("proxy_url") or "", conf.get("proxy_user") or "", proxy_password)
    return CF.Client(conf.get("kind") or "dc", conf["url"], conf["space"], token, user=conf.get("user") or "",
                     proxy=proxy, ca_file=conf.get("ca_file") or "", verify=conf.get("verify_ssl", "1") != "0",
                     timeout=int(conf.get("timeout") or 60))


# --- Construction des pages ----------------------------------------------------------------------------

def _png_mode(mode):
    """Vrai si les schémas sont rendus en PNG (réglage png, ou auto avec Pillow disponible)."""
    from codex import diagram as D
    return mode == "png" or (mode == "auto" and D.pil_available())


def _figures(figures, mode, slug):
    """{id: (nom de fichier, octets)} des schémas joints selon le réglage « diagrams ». PNG : schémas découpés
    en parties de hauteur raisonnable ; SVG : un fichier par schéma (non découpé : un SVG découpé contient
    le dessin complet à chaque partie)."""
    from codex import diagram as D
    if mode == "none":
        return {}
    png = _png_mode(mode)
    out = {}
    for fid, cv in figures.items():
        if png:
            data = D.to_png(cv, 2)
            if data:
                out[fid] = ("%s-%s.png" % (slug, fid), data)
                continue
            if mode == "png":
                continue
        out[fid] = ("%s-%s.svg" % (slug, fid), D.to_svg(cv).encode("utf-8"))
    return out


def build_pages(conf):
    """(page racine, pages filles) dans la langue de la cible : une page par technologie, une page
    « Contrôles et gouvernance ». Contenu déterministe (pas d'horodatage) : une page inchangée n'est pas
    réécrite."""
    from codex import document as DOC
    from codex import export as E
    from codex import governance as GOV
    from codex import publish as PUB
    lang = conf.get("lang") or "fr"
    prefix = conf.get("title_prefix") or ""
    with TC.LOCK:
        TC.use_lang(lang)
        prov = PUBG.Provider(lang)
        version = PUBG.app_version()
        label = TC.source_label(lang)
        techs = prov.technologies()
        slugs = PUB.assign_slugs(techs)
        stamp = _("codex %s (date : historique de la page)", lang) % version
        note = _("Page générée par CODEX %s à partir de la configuration « %s ». Ne pas modifier : elle est remplacée "
                 "à chaque export (étiquette %s).", lang) % (version, label, CF.LABEL)
        pages, index_rows = [], []
        for t in sorted(techs, key=lambda x: x["name"].lower()):
            tech = TC.get_technology(t["key"], lang)
            blocks, figures = DOC.build(tech, source_label=label, generated=stamp,
                                        sliced=_png_mode(conf.get("diagrams") or "auto"))
            imgs = _figures(figures, conf.get("diagrams") or "auto", slugs[t["key"]])
            body = CF.info_macro(note) + "\n" + CF.blocks_to_storage(blocks, figures, imgs, E.MONO_COLS)
            title = prefix + t["name"]
            pages.append({"title": title, "body": body, "attachments": dict(imgs.values())})
            n_alerts = len(tech.get("alerts") or [])
            index_rows.append([CF.page_link(title, t["name"]), CF.esc(t.get("description") or ""),
                               CF.esc(", ".join(t["apps"])), str(len(t["sourcetypes"])), str(n_alerts)])
        # Contrôles et gouvernance.
        alerts = prov.alerts()
        gov = GOV.report(prov.an)
        ctl_title = prefix + _("Contrôles et gouvernance", lang)
        counts = {}
        for a in alerts:
            counts[a.get("severite")] = counts.get(a.get("severite"), 0) + 1
        sev_order = lambda s: {"bloquant": 0, "blocking": 0, "attention": 1, "warning": 1}.get(str(s).lower(), 2)  # noqa: E731

        def sev_cell(j, v):
            if j == 0:
                return CF.status_macro(v, CF.SEV_COLOURS.get(str(v).lower(), "Grey"))
            return CF.esc(", ".join(v) if isinstance(v, (list, tuple)) else v)
        sm = gov["summary"]
        bc = sm.get("by_code") or {}
        ctl = [CF.info_macro(note),
               "<h1>%s</h1>" % CF.esc(_("Contrôles de configuration", lang)),
               CF.table([_("Sévérité", lang), _("Nombre", lang)], [[k, counts[k]] for k in sorted(counts, key=sev_order)]),
               CF.table([_("Sévérité", lang), _("Contrôle", lang), _("Technologies", lang), _("Sourcetype", lang), _("Constat", lang)],
                        [[a.get("severite"), a.get("controle"), a.get("technologie"), a.get("sourcetype"), a.get("constat")]
                         for a in sorted(alerts, key=lambda a: (sev_order(a.get("severite")), a.get("controle") or ""))], sev_cell),
               "<h1>%s</h1>" % CF.esc(_("Gouvernance des objets", lang)),
               CF.table([_("Indicateur", lang), _("Nombre", lang)],
                        [[_("Apps", lang), sm.get("apps", 0)], [_("Objets", lang), sm.get("objects", 0)],
                         [_("Partagés globalement", lang), sm.get("global", 0)], [_("Dans local/", lang), sm.get("local", 0)],
                         [_("Constats", lang), sm.get("findings", 0)]]),
               CF.table([_("Contrôle", lang), _("Nombre", lang)], [[k, bc[k]] for k in sorted(bc, key=lambda k: (-bc[k], k))]),
               CF.table([_("Sévérité", lang), _("Contrôle", lang), _("App", lang), _("Type", lang), _("Objet", lang), _("Constat", lang)],
                        [[f["severity"], f["code"], f["app"], f["type"], f["name"], f["message"]] for f in gov["findings"]], sev_cell)]
        pages.append({"title": ctl_title, "body": "\n".join(ctl), "attachments": {}})
        # Page racine : index.
        heads = [_("Technologie", lang), _("Description", lang), _("TA", lang), _("Sourcetypes", lang), _("Alertes", lang)]
        root_body = "\n".join([
            CF.info_macro(note),
            "<p>%s</p>" % CF.esc(_("Documentation du traitement des logs par les TA Splunk : une page par technologie "
                                   "(schémas, TA, sourcetypes, index, champs, couverture CIM, alertes).", lang)),
            '<table data-layout="full-width"><tbody><tr>%s</tr>%s</tbody></table>' % (
                "".join("<th>%s</th>" % CF.esc(h) for h in heads),
                "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in r) for r in index_rows)),
            "<p>%s</p>" % CF.page_link(ctl_title)])
        root = {"title": conf.get("root_title") or DEFAULTS["root_title"], "body": root_body, "attachments": {}}
    return root, pages


def preview_zip(conf):
    """Zip des pages (format de stockage XHTML) et des schémas, pour un contrôle avant publication."""
    from codex import publish as PUB
    root, pages = build_pages(conf)
    files = {}
    for i, p in enumerate([root] + pages):
        stem = "%02d-%s" % (i, PUB.file_stem(p["title"]))
        files["%s/page.xhtml" % stem] = ("<!-- %s -->\n" % p["title"].replace("--", "- -") + p["body"]).encode("utf-8")
        for n, data in (p.get("attachments") or {}).items():
            files["%s/%s" % (stem, n)] = data
    return PUB.zip_bytes(files), len(pages) + 1


# --- Export --------------------------------------------------------------------------------------------

def run_export(job, conf, token, proxy_password=""):
    lang = conf.get("lang") or "fr"

    def progress(msg):
        job.update(state="running", message=msg, updated=time.time())
        PUBG.job_write(job)

    started = time.time()
    try:
        progress(_("Construction de la documentation (toutes les technologies)", lang))
        root, pages = build_pages(conf)
        client = make_client(conf, token, proxy_password)
        res = CF.sync(client, root, pages, parent_id=conf.get("parent_id") or "", dry_run=job.get("dry_run"),
                      delete_obsolete=conf.get("delete_obsolete", "1") == "1", progress=progress)
        s = res["summary"]
        res["counts"] = {"create": len(s["create"]), "update": len(s["update"]), "delete": len(s["delete"]),
                         "same": s["same"], "conflict": len(s["conflict"])}
        res["size"] = {"pages": len(pages) + 1, "attachments": sum(len(p["attachments"]) for p in pages),
                       "bytes": sum(len(p["body"].encode("utf-8")) + sum(len(x) for x in p["attachments"].values())
                                    for p in [root] + pages)}
        job.update(state="done", result=res, message="", updated=time.time(), duration=round(time.time() - started, 1),
                   api_calls=client.calls)
    except CF.ConfluenceError as e:
        job.update(state="error", error=str(e), http_status=e.status, updated=time.time(),
                   duration=round(time.time() - started, 1))
    except Exception as e:
        import traceback
        job.update(state="error", error="%s: %s" % (type(e).__name__, e), trace=traceback.format_exc()[-1500:],
                   updated=time.time(), duration=round(time.time() - started, 1))
    PUBG.job_write(job)
    r = job.get("result") or {}
    PUBG.log_event({"event": "export_end", "job": job["id"], "target": job["target"], "user": job.get("user"),
                    "trigger": job.get("trigger"), "dry_run": bool(job.get("dry_run")), "state": job["state"],
                    "status": r.get("status"), "counts": r.get("counts"), "root": (r.get("root") or {}).get("url"),
                    "error": job.get("error"), "duration": job.get("duration")}, KIND)
    return job


def start_export(target, conf, token, proxy_password, dry_run, user, trigger, wait=False):
    PUBG._purge_jobs()
    job = {"id": uuid.uuid4().hex, "kind": KIND, "target": target, "dry_run": bool(dry_run), "user": user,
           "trigger": trigger, "state": "queued", "created": time.time(), "updated": time.time(), "message": ""}
    PUBG.job_write(job)
    PUBG.log_event({"event": "export_start", "job": job["id"], "target": target, "user": user, "trigger": trigger,
                    "dry_run": bool(dry_run)}, KIND)
    if wait:
        return run_export(job, conf, token, proxy_password)
    th = threading.Thread(target=run_export, args=(job, conf, token, proxy_password), name="codex-confluence-" + job["id"])
    th.daemon = True
    th.start()
    return job
