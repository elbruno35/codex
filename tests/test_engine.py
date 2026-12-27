"""Tests automatiques du moteur codex sans données de TA (données synthétiques uniquement).

Lancement : python3 -m unittest discover -s tests   (depuis la racine du dépôt)
Couvre : publication GitLab (diff par empreinte, commit / merge request, dossier de base, suppressions
limitées au manifeste, erreurs), utilitaires de l'arborescence (slugs, Markdown, zip déterministe) et
construction du site GitLab Pages (découverte des dossiers)."""
import io
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.path.insert(0, HERE)

import fake_gitlab as F  # noqa: E402
from codex import gitlab as GL  # noqa: E402
from codex import publish as PUB  # noqa: E402
from codex import publish_site as SITE  # noqa: E402


def manifest(files):
    files = dict(files)
    files["_codex/manifest.json"] = json.dumps({"generator": "codex", "managed_files": sorted(list(files) + ["_codex/manifest.json"])}).encode()
    return files


class GitLabSync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = F.start()
        cls.url = "http://127.0.0.1:%d" % cls.srv.server_port

    def setUp(self):
        F.REPO.__init__()
        self.c = GL.Client(self.url, "soc/codex-docs", F.TOKEN, timeout=5)

    def test_blob_sha(self):
        self.assertEqual(GL.blob_sha(b"hello\n"), "ce013625030ba8dba906f756967f9e9ca394464a")

    def test_protected_branch_refused(self):
        with self.assertRaises(GL.GitLabError) as cm:
            GL.sync(self.c, manifest({"a/README.md": b"x"}), "main", mode="commit", message="m")
        self.assertEqual(cm.exception.status, 403)

    def test_mr_flow_and_unchanged(self):
        files = manifest({"README.md": b"# idx\n", "linux/README.md": b"# linux\n", "linux/technology.json": b"{}\n"})
        r = GL.sync(self.c, files, "main", mode="mr", dry_run=True)
        self.assertEqual(r["status"], "planned")
        r = GL.sync(self.c, files, "main", mode="mr", message="m", mr_title="t", mr_description="d")
        self.assertEqual((r["status"], r["mr"]["state"]), ("committed", "created"))
        r = GL.sync(self.c, files, "main", mode="mr", message="m2", mr_title="t2", mr_description="d")
        self.assertEqual(r["mr"]["state"], "updated")
        self.assertEqual(len(F.REPO.mrs), 1)
        F.REPO.branches["main"] = dict(F.REPO.branches["codex/export"])
        self.assertEqual(GL.sync(self.c, files, "main", mode="mr")["status"], "unchanged")

    def test_rename_keeps_manual_files(self):
        F.REPO.can_push_protected = True
        GL.sync(self.c, manifest({"linux/README.md": b"a", "linux/technology.json": b"{}"}), "main", mode="commit", message="m")
        F.REPO.branches["main"]["linux/notes.md"] = b"manuel"
        r = GL.sync(self.c, manifest({"unix/README.md": b"a", "unix/technology.json": b"{}"}), "main", mode="commit", message="m")
        self.assertEqual(r["summary"]["delete"], ["linux/README.md", "linux/technology.json"])
        self.assertIn("linux/notes.md", F.REPO.branches["main"])
        self.assertIn("notes/perso.md", F.REPO.branches["main"])

    def test_base_folder_isolated(self):
        F.REPO.can_push_protected = True
        base = "documentation"
        r = GL.sync(self.c, manifest({"README.md": b"idx", "x/README.md": b"b", "x/technology.json": b"{}"}), "main",
                    mode="commit", message="m", base=base)
        self.assertTrue(all(p.startswith(base + "/") for p in r["summary"]["create"]))
        self.assertEqual(F.REPO.branches["main"]["README.md"], b"hello\n")  # racine du projet intacte
        r = GL.sync(self.c, manifest({"README.md": b"idx", "y/README.md": b"c"}), "main", mode="commit", message="m", base=base)
        self.assertEqual(r["summary"]["delete"], [base + "/x/README.md", base + "/x/technology.json"])

    def test_bad_token(self):
        with self.assertRaises(GL.GitLabError) as cm:
            GL.Client(self.url, "soc/codex-docs", "bad", timeout=5).project_info()
        self.assertEqual(cm.exception.status, 401)

    def test_tree_pagination(self):
        F.REPO.branches["big"] = dict(("f%03d.txt" % i, b"x") for i in range(250))
        self.assertEqual(len(self.c.tree("big")), 250)

    def test_norm_base(self):
        self.assertEqual(GL.norm_base(" /a//b/ "), "a/b")
        self.assertEqual(GL.norm_base("./"), "")


class Publish(unittest.TestCase):
    def test_slugs(self):
        s = PUB.assign_slugs([{"key": "a", "name": "Cisco ASA"}, {"key": "b", "name": "cisco-asa"}, {"key": "c", "name": "Équipements réseau"}])
        self.assertEqual(sorted(s.values()), ["cisco-asa", "cisco-asa-2", "equipements-reseau"])
        self.assertTrue(PUB.slugify("_x").startswith("x"))
        self.assertTrue(PUB.slugify("public").startswith("tech-"))

    def test_markdown_escaping(self):
        t = PUB.md_table(["a"], [["x|y\nz"]])
        self.assertIn("x\\|y<br>z", t)

    def test_zip_deterministic(self):
        a = PUB.zip_bytes({"b": b"2", "a": b"1"})
        self.assertEqual(a, PUB.zip_bytes({"a": b"1", "b": b"2"}))
        self.assertEqual(zipfile.ZipFile(io.BytesIO(a)).namelist(), ["a", "b"])

    def test_managed_fallback(self):
        self.assertTrue(PUB.is_managed_fallback("linux/technology.json"))
        self.assertFalse(PUB.is_managed_fallback("linux/notes.md"))
        self.assertFalse(PUB.is_managed_fallback(".codex-site/web/index.html"))


class SiteBuild(unittest.TestCase):
    def test_prebuilt_site_in_splunk(self):
        """2.0.2 : site construit par l'export (_site/), CI sans image ni Python, _site/ géré par le manifeste."""
        static = os.path.join(HERE, "..", "splunk-app", "codex", "appserver", "static")
        tech = {"schema": PUB.SCHEMA_TECH, "generator": "codex", "slug": "linux", "key": "linux", "name": "Linux",
                "apps": ["TA"], "sourcetypes": ["s"], "tables": {"alerts": []}}
        files = {"linux/technology.json": json.dumps(tech).encode(), "linux/README.md": b"# Linux\n"}
        for n, c in [("sourcetypes.json", {"files": {}}), ("controls.json", {"overlay_apps": []}), ("metrics/index.json", {"tas": []})]:
            files["_codex/" + n] = json.dumps(c).encode()
        files["_codex/manifest.json"] = PUB.json_bytes({"generator": "codex", "lang": "fr",
                                                        "managed_files": sorted(files) + ["_codex/manifest.json"]})
        res = SITE.prebuilt_files(files, static, "test", "Doc", "https://gitlab.exemple.fr/soc/docs")
        self.assertIn("_site/index.html", res)
        self.assertIn("_site/data/linux/technology.json.gz", res)
        self.assertNotIn("_site/data/linux/technology.json", res)
        self.assertEqual(json.loads(gzip.decompress(res["_site/data/linux/technology.json.gz"]))["slug"], "linux")
        again = SITE.prebuilt_files(files, static, "test", "Doc", "https://gitlab.exemple.fr/soc/docs")
        self.assertEqual(again["_site/data/linux/technology.json.gz"], res["_site/data/linux/technology.json.gz"])  # déterministe
        self.assertIn(b'"doc_path": "Doc"', res["_site/v/site-config.js"])
        self.assertIn(b'"data_gz": true', res["_site/v/site-config.js"])
        man = json.loads(res["_codex/manifest.json"])
        self.assertIn("_site/index.html", man["managed_files"])
        self.assertEqual(man["site_build"], "splunk")
        for base, path in (("", ".gitlab-ci.yml"), ("Doc", ".codex-site/gitlab-ci.yml")):
            ci = SITE.kit_files(static, "test", base, "splunk")[path].decode()
            self.assertNotIn("image:", ci)
            self.assertNotIn("python3", ci)
            self.assertIn('cp -R "$CODEX_DIR/_site/." public/', ci)
        inc = SITE.root_include("documentation").decode()
        self.assertIn('- local: "documentation/.codex-site/gitlab-ci.yml"', inc)
        inc = SITE.root_include("Doc", "10.1.2.3:5000/python:3.9").decode()
        self.assertIn('default:\n  image: "10.1.2.3:5000/python:3.9"', inc)
        for bad in ('"10.1.2.3:5000/python:3.9"', "10.1.2.3:5000/python:3.9 ", "Registry/Python", "http://r/x"):
            self.assertFalse(SITE.valid_image(bad), bad)
        with self.assertRaises(ValueError):  # arborescence incohérente : pas d'export d'un site cassé
            SITE.prebuilt_files({"_codex/manifest.json": b"{}"}, static, "test")

    def test_build_from_folders(self):
        d = tempfile.mkdtemp()
        try:
            base = os.path.join(d, "documentation")
            kit = SITE.kit_files(os.path.join(HERE, "..", "splunk-app", "codex", "appserver", "static"), "test",
                                 "documentation")
            self.assertIn(".codex-site/gitlab-ci.yml", kit)
            self.assertNotIn(".gitlab-ci.yml", kit)
            tech = {"schema": PUB.SCHEMA_TECH, "generator": "codex", "slug": "linux", "key": "linux", "name": "Linux",
                    "apps": ["TA"], "sourcetypes": ["s"], "tables": {"alerts": []}}
            files = dict(kit)
            files["linux/technology.json"] = json.dumps(tech).encode()
            files["linux/README.md"] = b"# Linux\n"
            files["notes/README.md"] = b"dossier manuel sans technology.json"
            for n, c in [("manifest.json", {"generator": "codex", "lang": "fr"}), ("sourcetypes.json", {"files": {}}),
                         ("controls.json", {"overlay_apps": []}), ("metrics/index.json", {"tas": []})]:
                files["_codex/" + n] = json.dumps(c).encode()
            for p, b in files.items():
                fp = os.path.join(base, p)
                os.makedirs(os.path.dirname(fp), exist_ok=True)
                with open(fp, "wb") as fh:
                    fh.write(b)
            env = dict(os.environ, CI_PROJECT_DIR=d)
            out = subprocess.run([sys.executable, os.path.join(base, ".codex-site", "tools", "build_site.py"), "--out", "public"],
                                 cwd=d, env=env, capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            with gzip.open(os.path.join(d, "public", "data", "technologies.json.gz"), "rt", encoding="utf-8") as fh:
                techs = json.load(fh)["technologies"]
            self.assertEqual([t["slug"] for t in techs], ["linux"])
            cfg = open(os.path.join(d, "public", "v", "site-config.js"), encoding="utf-8").read()
            self.assertIn('"doc_path": "documentation"', cfg)
            self.assertTrue(os.path.isfile(os.path.join(d, "public", "app", "codex", "codex_nav.js")))
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()


def _write(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(text)


class Release190(unittest.TestCase):
    """1.9.0 : format JSON compact, gouvernance des objets, couverture des champs CIM."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        apps = os.path.join(cls.tmp, "apps")
        # TA éditeur avec un local/ et des objets inutilisés ; TA maison avec un nom en double.
        _write(apps, "Splunk_TA_demo/default/app.conf", "[launcher]\nversion = 1.0\n[ui]\nlabel = Demo\n")
        _write(apps, "Splunk_TA_demo/default/props.conf",
               "[demo:auth]\nREPORT-kv = demo_kv\nLOOKUP-act = demo_actions action OUTPUT vendor_action\n"
               "FIELDALIAS-u = usr AS user\nEVAL-app = \"demo\"\n")
        _write(apps, "Splunk_TA_demo/default/transforms.conf",
               "[demo_kv]\nREGEX = (\\w+)=(\\w+)\nFORMAT = $1::$2\n[demo_unused]\nREGEX = x\n"
               "[demo_actions]\nfilename = demo_actions.csv\n[demo_missing]\nfilename = absent.csv\n")
        _write(apps, "Splunk_TA_demo/default/eventtypes.conf",
               "[demo_auth]\nsearch = sourcetype=demo:auth `demo_index`\n[demo_untagged]\nsearch = sourcetype=demo:auth\n")
        _write(apps, "Splunk_TA_demo/default/tags.conf", "[eventtype=demo_auth]\nauthentication = enabled\n")
        _write(apps, "Splunk_TA_demo/default/macros.conf", "[demo_index]\ndefinition = index=main\n[demo_dead]\ndefinition = index=x\n")
        _write(apps, "Splunk_TA_demo/metadata/default.meta", "[]\nexport = system\n")
        _write(apps, "Splunk_TA_demo/local/props.conf", "[demo:auth]\nTRUNCATE = 0\n")
        _write(apps, "Splunk_TA_demo/lookups/demo_actions.csv", "action,vendor_action\n")
        _write(apps, "Splunk_TA_demo/lookups/orphan.csv", "a\n")
        _write(apps, "TA-private-demo/default/macros.conf", "[demo_index]\ndefinition = index=other\n")
        _write(apps, "TA-private-demo/metadata/local.meta", "[macros/demo_index]\nowner = ghost\n")
        from codex.analyze import Analyzer
        cls.an = Analyzer([(apps, "SH")])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_json_bytes_roundtrip_and_compact(self):
        obj = {"b": [{"x": 1, "y": [1, 2]}, {"x": 2}], "a": "é", "c": {"d": {"e": {"f": 1}}}, "n": [1, 2, 3]}
        data = PUB.json_bytes(obj)
        self.assertEqual(json.loads(data.decode("utf-8")), obj)
        self.assertTrue(data.endswith(b"\n"))
        self.assertIn('{"x":1,"y":[1,2]}', data.decode("utf-8"))          # une ligne par élément de liste
        self.assertLess(len(data), len(json.dumps(obj, indent=1, ensure_ascii=False)))
        self.assertEqual(data, PUB.json_bytes(json.loads(data.decode("utf-8"))))  # déterministe

    def test_governance_findings(self):
        from codex import governance as GOV
        rep = GOV.report(self.an)
        codes = set((f["code"], f["name"]) for f in rep["findings"])
        self.assertIn(("TRANSFORM_INUTILISE", "demo_unused"), codes)
        self.assertNotIn(("TRANSFORM_INUTILISE", "demo_kv"), codes)
        self.assertIn(("LOOKUP_FICHIER_ABSENT", "demo_missing"), codes)
        self.assertIn(("LOOKUP_FICHIER_ORPHELIN", "orphan.csv"), codes)
        self.assertNotIn(("LOOKUP_FICHIER_ORPHELIN", "demo_actions.csv"), codes)
        self.assertIn(("MACRO_INUTILISEE", "demo_dead"), codes)
        self.assertNotIn(("MACRO_INUTILISEE", "demo_index"), codes)
        self.assertIn(("EVENTTYPE_SANS_TAG", "demo_untagged"), codes)
        self.assertNotIn(("EVENTTYPE_SANS_TAG", "demo_auth"), codes)
        self.assertIn(("NOM_EN_DOUBLE", "demo_index"), codes)
        self.assertIn("LOCAL_DANS_TA_EDITEUR", rep["summary"]["by_code"])
        self.assertIn({"owner": "ghost", "objects": 1}, rep["owners"])
        self.assertEqual(rep, GOV.report(self.an))   # déterministe

    def test_cim_coverage(self):
        cov = self.an.cim_coverage("demo:auth")
        auth = [c for c in cov if c["dataset"] == "Authentication"]
        self.assertTrue(auth, cov)
        c = auth[0]
        self.assertIn("user", c["present"])
        self.assertIn("app", c["present"])
        self.assertEqual(sorted(c["present"] + c["missing"]), sorted(c["expected"]))
        self.assertAlmostEqual(c["ratio"], round(100.0 * len(c["present"]) / len(c["expected"])), delta=1)


class SourceSplit(unittest.TestCase):
    """Distinction par source : un sourcetype dont le TA distingue les logs par stanzas [source::…]."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        apps = os.path.join(cls.tmp, "apps")
        _write(apps, "TA-demo-win/default/props.conf",
               "[demowin]\nEXTRACT-code = EventCode=(?<EventCode>\\d+)\n"
               "[source::demowin:Security]\nEVAL-action = \"success\"\nFIELDALIAS-u = Account AS user\n"
               "[source::demowin:System]\nEVAL-service = \"svc\"\n"
               "[source::(WMI:demowin|demowin)...]\nEVAL-vendor = \"demo\"\n")
        _write(apps, "TA-demo-win/default/eventtypes.conf",
               "[demowin_security]\nsearch = source=demowin:Security OR source=WMI:demowin:Security\n"
               "[demowin_logon]\nsearch = eventtype=demowin_security EventCode=4624\n"
               "[demowin_all]\nsearch = sourcetype=demowin\n")
        _write(apps, "TA-demo-win/metadata/default.meta", "[]\nexport = system\n")
        _write(apps, "TA-demo-win/default/tags.conf",
               "[eventtype=demowin_logon]\nauthentication = enabled\n[eventtype=demowin_all]\nlog = enabled\n")
        from codex.analyze import Analyzer
        cls.plain = Analyzer([(apps, "SH")])
        cls.an = Analyzer([(apps, "SH")], source_split=["TA-demo-win", "absent"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def fields(self, an, source=None):
        return set(r["field"] for r in an.fields_for("demowin", source)[0])

    def test_units_and_suggestions(self):
        self.assertEqual(self.plain.split_sources("demowin"), [])
        self.assertEqual(self.an.split_sources("demowin"), ["demowin:Security", "demowin:System"])
        self.assertEqual(self.an.split_suggestions(), {"TA-demo-win": {"demowin": ["demowin:Security", "demowin:System"]}})
        self.assertEqual(self.an.split_apps, frozenset(["TA-demo-win"]))
        u = self.an.unit_name("demowin", "demowin:Security")
        self.assertEqual(u, "demowin [source::demowin:Security]")
        self.assertEqual(self.an.parse_unit(u), ("demowin", "demowin:Security"))
        self.assertEqual(self.an.parse_unit("demowin"), ("demowin", None))

    def test_fields_per_source(self):
        self.assertTrue({"EventCode", "action", "user", "service"} <= self.fields(self.plain))
        common = self.fields(self.an)
        self.assertIn("EventCode", common)
        self.assertFalse({"action", "user", "service"} & common)
        sec = self.fields(self.an, "demowin:Security")
        self.assertTrue({"EventCode", "action", "user"} <= sec)
        self.assertNotIn("service", sec)
        # Stanza source:: à motif : conditionnelle dans les champs communs, toujours appliquée à la source qu'elle couvre.
        rows = dict((r["field"], r) for r in self.an.fields_for("demowin", "demowin:Security")[0])
        self.assertEqual(rows["vendor"]["condition"], "")
        self.assertTrue([r for r in self.an.fields_for("demowin")[0] if r["field"] == "vendor"][0]["condition"])
        self.assertIn("service", self.fields(self.an, "demowin:System"))

    def test_cim_per_source(self):
        ets = lambda src: set(c["eventtype"] for c in self.an.cim_for("demowin", src))
        self.assertEqual(ets(None), {"demowin_all"})
        self.assertEqual(ets("demowin:Security"), {"demowin_all", "demowin_security", "demowin_logon"})
        self.assertEqual(ets("demowin:System"), {"demowin_all"})
        cov = self.an.cim_coverage("demowin", source="demowin:Security")
        auth = [c for c in cov if c["dataset"] == "Authentication"][0]
        self.assertIn("action", auth["present"])
        self.assertIn("user", auth["present"])

    def test_technology_and_explain(self):
        from codex import simulate as SIM
        key = [t["key"] for t in self.an.technology_list() if "demowin" in t["sourcetypes"]][0]
        d = [s for s in self.an.technology(key)["sourcetypes"] if s["sourcetype"] == "demowin"][0]
        self.assertEqual([x["unit"] for x in d["sources"]],
                         ["demowin [source::demowin:Security]", "demowin [source::demowin:System]"])
        e = SIM.explain(self.an, "demowin [source::demowin:Security]", "user")
        self.assertEqual((e["sourcetype"], e["source"]), ("demowin", "demowin:Security"))
        self.assertTrue(e["fields"])
        self.assertEqual(SIM.explain(self.an, "demowin", "user")["fields"], [])


import fake_confluence as FC  # noqa: E402
from codex import confluence as CF  # noqa: E402


class ConfluenceSync(unittest.TestCase):
    """Publication Confluence (Data Center et Cloud) sur un faux Confluence."""

    @classmethod
    def setUpClass(cls):
        cls.srv = FC.start()
        cls.url = "http://127.0.0.1:%d" % cls.srv.server_port

    def setUp(self):
        FC.reset()

    def client(self, kind):
        return CF.Client(kind, self.url, "SOC", FC.TOKEN, user=FC.EMAIL, timeout=5)

    def docs(self, n=2, v="1"):
        root = {"title": "Doc TA", "body": "<p>index %s</p>" % v, "attachments": {}}
        pages = [{"title": "TA · t%d" % i, "body": "<p>t%d %s</p>" % (i, v), "attachments": {"t%d.svg" % i: b"<svg>%s</svg>" % v.encode()}}
                 for i in range(n)]
        return root, pages

    def run_both(self, fn):
        for kind in ("dc", "cloud"):
            with self.subTest(kind=kind):
                FC.reset()
                fn(self.client(kind))

    def test_publish_idempotent_update_delete(self):
        def go(c):
            root, pages = self.docs(3)
            r = CF.sync(c, root, pages, parent_id="500", dry_run=True)
            self.assertEqual((r["status"], len(r["summary"]["create"])), ("planned", 4))
            self.assertEqual(FC.S.writes, 0)
            r = CF.sync(c, root, pages, parent_id="500")
            self.assertEqual(r["status"], "published")
            rp = FC.S.by_title("SOC", "Doc TA")
            self.assertEqual(rp["parent"], "500")
            self.assertIn(CF.LABEL, rp["labels"])
            kid = FC.S.by_title("SOC", "TA · t1")
            self.assertEqual(kid["parent"], rp["id"])
            self.assertEqual(kid["attachments"]["t1.svg"]["data"], b"<svg>1</svg>")
            self.assertTrue(kid["message"].startswith(CF.HASH_PREFIX))
            w = FC.S.writes
            r = CF.sync(c, root, pages, parent_id="500")
            self.assertEqual((r["status"], r["summary"]["same"]), ("unchanged", 4))
            self.assertEqual(FC.S.writes, w)          # rien réécrit
            root2, pages2 = self.docs(2, "2")          # t2 disparaît, contenu modifié
            r = CF.sync(c, root2, pages2, parent_id="500")
            self.assertEqual(sorted(r["summary"]["update"]), ["Doc TA", "TA · t0", "TA · t1"])
            self.assertEqual(r["summary"]["delete"], ["TA · t2"])
            self.assertIsNone(FC.S.by_title("SOC", "TA · t2"))
            self.assertEqual(FC.S.by_title("SOC", "TA · t0")["attachments"]["t0.svg"]["data"], b"<svg>2</svg>")
        self.run_both(go)

    def test_conflicts_never_touch_manual_pages(self):
        def go(c):
            root, pages = self.docs(2)
            CF.sync(c, root, pages)
            manual = FC.S.by_title("SOC", "TA · t1")
            manual["labels"].discard(CF.LABEL)                 # page désormais « manuelle »
            manual["body"] = "<p>main</p>"
            root2, pages2 = self.docs(2, "2")
            r = CF.sync(c, root2, pages2)
            self.assertEqual(r["summary"]["conflict"], ["TA · t1"])
            self.assertEqual(FC.S.by_title("SOC", "TA · t1")["body"], "<p>main</p>")
            # Page racine homonyme non gérée : refus global.
            FC.reset()
            FC.S.pages["777"] = {"id": "777", "title": "Doc TA", "space": "SOC", "parent": None, "body": "", "version": 1,
                                 "message": "", "labels": set(), "attachments": {}}
            with self.assertRaises(CF.ConfluenceError) as cm:
                CF.sync(c, root, pages)
            self.assertEqual(cm.exception.status, 409)
        self.run_both(go)

    def test_bad_token_and_diag(self):
        bad = CF.Client("dc", self.url, "SOC", "nope", timeout=5)
        with self.assertRaises(CF.ConfluenceError) as cm:
            CF.test_connection(bad)
        self.assertEqual(cm.exception.status, 401)
        d = CF.test_connection(self.client("cloud"), "500")
        self.assertEqual((d["space"]["key"], d["parent"]["title"]), ("SOC", "Accueil SOC"))
        self.assertTrue(self.client("cloud").base.endswith("/wiki"))

    def test_storage_rendering(self):
        blocks = [("title", "x"), ("h1", "A & B"), ("p", "<script>"), ("table", ["Sév", "Msg"], [["bloquant", "a\nb"]], [1, 1], "alerts"),
                  ("figure", "f1", "Schéma", 800, 400)]
        s = CF.blocks_to_storage(blocks, {"f1": None}, {"f1": ("t-f1.png", b"x")})
        self.assertIn("<h1>A &amp; B</h1>", s)
        self.assertIn("&lt;script&gt;", s)
        self.assertIn('ac:name="status"', s)
        self.assertIn('ri:filename="t-f1.png"', s)
        self.assertIn("a<br/>b", s)
        import xml.dom.minidom
        xml.dom.minidom.parseString('<r xmlns:ac="a" xmlns:ri="r">%s</r>' % s)  # XHTML bien formé


from codex import snapshot as SNAP  # noqa: E402


class Snapshots(unittest.TestCase):
    """Collecteur de configuration (HF) et reconstruction côté search head."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        apps = os.path.join(self.tmp, "etc", "apps")
        _write(apps, "Splunk_TA_aws/default/props.conf", "[aws:cloudtrail]\nKV_MODE = json\n")
        _write(apps, "Splunk_TA_aws/local/inputs.conf",
               "[aws_cloudtrail://ct]\naccount = prod\nindex = aws\nsourcetype = aws:cloudtrail\n")
        _write(apps, "Splunk_TA_aws/local/splunk_ta_aws_account.conf",
               "[prod]\nkey_id = AKIA\nsecret_key = abc\\\n  def\ntoken = $7$xyz\nregion = eu-west-3\n")
        _write(apps, "Splunk_TA_aws/local/passwords.conf", "[credential::x:]\npassword = $7$zzz\n")
        _write(apps, "Splunk_TA_aws/metadata/local.meta", "[]\nexport = system\n")
        _write(apps, "Splunk_TA_aws/lookups/x.csv", "a\n")
        _write(apps, "TA-db/local/db_connections.conf", "[c]\npassword = clair\nhost = db1\n")
        _write(self.tmp, "etc/system/local/props.conf", "[x]\nTZ = UTC\n")
        self.roots = [(apps, "apps"), (os.path.join(self.tmp, "etc", "system"), "system")]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_collect_masks_and_excludes(self):
        files, skipped = SNAP.collect(self.roots)
        paths = [(f["app"], f["path"]) for f in files]
        self.assertIn(("Splunk_TA_aws", "metadata/local.meta"), paths)
        self.assertIn(("_system", "local/props.conf"), paths)
        self.assertNotIn(("Splunk_TA_aws", "local/passwords.conf"), paths)
        self.assertTrue(any(s["path"] == "local/passwords.conf" for s in skipped))
        self.assertFalse(any(p.endswith(".csv") for _a, p in paths))
        acc = [f for f in files if f["path"].endswith("account.conf")][0]["content"]
        self.assertIn("secret_key = ********\\", acc)
        self.assertNotIn("def", acc)
        self.assertIn("token = ********", acc)
        self.assertIn("region = eu-west-3", acc)
        self.assertIn("key_id = AKIA", acc)          # identifiant non secret conservé
        db = [f for f in files if f["app"] == "TA-db"][0]["content"]
        self.assertIn("password = ********", db)

    def test_events_delta_full_and_resolve(self):
        files, skipped = SNAP.collect(self.roots)
        ev1, st1 = SNAP.build_events("hf-cloud-01", "hf", files, {}, now=1000.0, btool_text="[x://y]\nindex = a\n")
        kinds = [e["kind"] for e in ev1]
        self.assertEqual(kinds.count("file"), len(files))
        self.assertEqual(kinds[-1], "manifest")
        self.assertTrue(ev1[-1]["full"])
        for line in SNAP.to_lines(ev1).splitlines():
            json.loads(line)
        ev2, st2 = SNAP.build_events("hf-cloud-01", "hf", files, st1, now=2000.0, btool_text="[x://y]\nindex = a\n")
        self.assertEqual([e["kind"] for e in ev2], ["manifest"])       # rien de modifié
        files[0] = dict(files[0], content="[changé]\n", sha256="f" * 64)
        ev3, st3 = SNAP.build_events("hf-cloud-01", "hf", files, st2, now=3000.0)
        self.assertEqual([e["kind"] for e in ev3], ["file", "manifest"])
        ev4, _st = SNAP.build_events("hf-cloud-01", "hf", files, st3, now=1000.0 + 25 * 3600)
        self.assertEqual(sum(1 for e in ev4 if e["kind"] == "file"), len(files))   # envoi complet périodique
        # Reconstruction : le dernier manifeste fait foi, fichiers inchangés repris de la synchro précédente.
        res = SNAP.resolve(ev1 + ev2 + ev3)
        r = res["hf-cloud-01"]
        self.assertEqual(r["missing"], [])
        self.assertEqual(len(r["docs"]), len(files))
        self.assertEqual(r["btool"], "[x://y]\nindex = a\n")
        res3 = SNAP.resolve([ev3[-1]], previous=r["docs"])
        self.assertEqual(res3["hf-cloud-01"]["missing"], [])
        res4 = SNAP.resolve([ev3[-1]])
        self.assertEqual(len(res4["hf-cloud-01"]["missing"]), len(files))
        # Arbre local analysable par le moteur.
        out = os.path.join(self.tmp, "out")
        SNAP.materialize(out, r["docs"].values(), {"hf-cloud-01": r["btool"]})
        from codex.analyze import Analyzer
        an = Analyzer([(os.path.join(out, "hf-cloud-01", "apps"), "HF")], hf_inputs=[os.path.join(out, "_inputs")])
        self.assertIn("Splunk_TA_aws", an.cfg.apps)
        self.assertTrue(os.path.isfile(os.path.join(out, "hf-cloud-01", "system", "local", "props.conf")))
        # Chemins hostiles ignorés.
        SNAP.materialize(out, [{"host": "../x", "app": "a", "path": "local/p.conf", "content": ""},
                               {"host": "h", "app": "a", "path": "../../p.conf", "content": ""}], {})
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "p.conf")))


class SnapshotsShared(unittest.TestCase):
    """TA déclarés présents sur les search heads (sh_apps) : non envoyés, listés dans le manifeste."""

    def test_sh_apps_not_sent(self):
        tmp = tempfile.mkdtemp()
        try:
            apps = os.path.join(tmp, "apps")
            for a in ("Splunk_TA_windows", "Splunk_SA_CIM", "TA-cloud-api"):
                _write(apps, a + "/default/props.conf", "[x]\nKV_MODE = auto\n")
            files, skipped = SNAP.collect([(apps, "apps")], sh_apps=["Splunk_TA_windows", " "], sh_apps_regex=r"^Splunk_SA_")
            self.assertEqual(sorted(set(f["app"] for f in files)), ["TA-cloud-api"])
            ev, _st = SNAP.build_events("hf01", "hf", files, {}, now=10.0, skipped=skipped)
            man = ev[-1]
            self.assertEqual(man["shared"], ["Splunk_SA_CIM", "Splunk_TA_windows"])
            self.assertEqual(man["skipped"], [])
            r = SNAP.resolve(ev)["hf01"]
            self.assertEqual(r["shared"], ["Splunk_SA_CIM", "Splunk_TA_windows"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


from codex import role as ROLE  # noqa: E402
from codex import collector_conf as CC  # noqa: E402
from codex import conf as CONFMOD  # noqa: E402


class UniversalPackage(unittest.TestCase):
    """Détection du profil, configuration du collecteur du TA, instantanés, dérives, fichiers analysés."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        _write(self.home, "etc/splunk.version", "VERSION=9.4.5\nPRODUCT=splunk\n")
        _write(self.home, "etc/instance.cfg", "[general]\nguid = G-1\n")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def roles(self, rest=None):
        return ROLE.detect(self.home, rest)["roles"]

    def test_detect_profiles_from_disk(self):
        self.assertEqual(self.roles(), ["standalone"])
        # HF : tcpout actif, pas d'indexation locale, pas de pairs de recherche.
        _write(self.home, "etc/system/local/outputs.conf", "[tcpout]\ndefaultGroup = idx\n[tcpout:idx]\nserver = a:9997\n")
        p = ROLE.detect(self.home)
        self.assertEqual((p["roles"], p["role"], p["collector_node"]), (["heavy_forwarder"], "hf", True))
        # Le même avec des pairs de recherche : search head qui transmet ses journaux, pas un HF.
        _write(self.home, "etc/system/local/distsearch.conf", "[distributedSearch]\nservers = https://idx1:8089\n")
        p = ROLE.detect(self.home)
        self.assertEqual(p["roles"], ["search_head"])
        self.assertFalse(p["collector_node"])
        os.remove(os.path.join(self.home, "etc/system/local/distsearch.conf"))
        # Pair d'indexeurs (server.conf) : jamais HF même s'il transmet.
        _write(self.home, "etc/system/local/server.conf", "[general]\nserverName = idx1\n[clustering]\nmode = peer\n")
        p = ROLE.detect(self.home)
        self.assertIn("indexer_peer", p["roles"])
        self.assertNotIn("heavy_forwarder", p["roles"])
        self.assertEqual((p["role"], p["server_name"], p["guid"]), ("idx", "idx1", "G-1"))
        # UF : sortie immédiate.
        _write(self.home, "etc/splunk.version", "VERSION=9.4.5\nPRODUCT=splunkforwarder\n")
        self.assertEqual(self.roles(), ["universal_forwarder"])

    def test_all_in_one_not_collector(self):
        """2.0.1 : un tout-en-un qui reçoit des forwarders (splunktcp) et sert de deployment server reste
        une instance autonome (interface active, collecteur inactif) ; role = aio corrige toute détection."""
        _write(self.home, "etc/system/local/inputs.conf", "[splunktcp://9997]\ndisabled = 0\n")
        p = ROLE.detect(self.home)
        self.assertEqual((p["roles"], p["role"], p["collector_node"]), (["indexer", "standalone"], "aio", False))
        _write(self.home, "etc/system/local/serverclass.conf", "[serverClass:linux]\nwhitelist.0 = *\n")
        p = ROLE.detect(self.home)
        self.assertEqual((p["role"], p["collector_node"]), ("aio", False))
        self.assertEqual(p["detector"], ROLE.DETECTOR)
        # Forçage : un HF détecté, déclaré aio dans codex_collector.conf (TA).
        hf = {"roles": ["heavy_forwarder"], "role": "hf", "collector_node": True}
        f = ROLE.apply_forced(hf, "aio")
        self.assertEqual((f["roles"], f["role"], f["collector_node"], f["detected_roles"]),
                         (["standalone"], "aio", False, ["heavy_forwarder"]))
        self.assertIs(ROLE.apply_forced(hf, "auto"), hf)
        self.assertIs(ROLE.apply_forced(hf, "hf_pool_cloud"), hf)  # libellé libre : sans effet

    def test_detect_with_rest(self):
        calls = []

        def rest(path):
            calls.append(path)
            if path.endswith("server/info"):
                return {"entry": [{"content": {"server_roles": ["indexer", "license_master"], "guid": "G-R",
                                               "serverName": "hf-rest"}}]}
            return None
        _write(self.home, "etc/system/local/outputs.conf", "[tcpout:idx]\nserver = a:9997\n")
        p = ROLE.detect(self.home, rest)
        self.assertEqual((p["roles"], p["guid"], p["server_name"], p["method"]), (["heavy_forwarder"], "G-R", "hf-rest", "rest"))

        def cloud(path):
            return {"entry": [{"content": {"instance_type": "cloud", "server_roles": ["search_head"]}}]} \
                if path.endswith("server/info") else None
        self.assertEqual(ROLE.detect(self.home, cloud)["roles"], ["cloud_sh"])

        def manager(path):
            if path.endswith("cluster/config"):
                return {"entry": [{"content": {"mode": "manager"}}]}
            return {"entry": [{"content": {"server_roles": ["cluster_manager", "indexer"]}}]} if path.endswith("server/info") else None
        os.remove(os.path.join(self.home, "etc/system/local/outputs.conf"))
        p = ROLE.detect(self.home, manager)
        self.assertIn("cluster_manager", p["roles"])
        os.makedirs(os.path.join(self.home, "etc", "manager-apps", "idx_base"))
        self.assertIn(os.path.join(self.home, "etc", "manager-apps"), [r[0] for r in ROLE.roots_for(self.home, p["roles"])])

    def test_collector_conf_precedence(self):
        ta = os.path.join(self.home, "etc", "apps", "TA-codex")
        m = CC.load(self.home, ta)
        self.assertEqual(CC.analyzed_files(m["collector"]["analyzed_files"]), ["inputs.conf", "props.conf", "transforms.conf"])
        self.assertEqual((m["collector"]["lookups"], m["logging"]["max_size_mb"]), ("1", "10"))
        _write(ta, "default/codex_collector.conf", "[collector]\ngroup = defaut\n[logging]\nbackup_count = 3\n")
        _write(ta, "local/codex_collector.conf", "[collector]\ngroup = hf_pool\nanalyzed_files = props, transforms.conf, bad name\n")
        m = CC.load(self.home, ta)
        self.assertEqual((m["collector"]["group"], m["logging"]["backup_count"]), ("hf_pool", "3"))
        self.assertEqual(CC.analyzed_files(m["collector"]["analyzed_files"]), ["props.conf", "transforms.conf", "bad.conf", "name.conf"])
        _write(self.home, "etc/system/local/codex_collector.conf", "[collector]\ngroup = force\n")
        self.assertEqual(CC.load(self.home, ta)["collector"]["group"], "force")
        # Nom d'index : minuscules, « _ » en tête accepté, pas de « - » en tête, ni « kvstore », ni index interne de Splunk.
        for ok in ("codex", "soc_doc-1", "_codex", "_soc_doc"):
            self.assertTrue(CC.valid_index(ok), ok)
        for bad in ("-x", "Codex", "my kvstore", "a.b", "", "_", "__", "_internal", "_audit", "x" * 81):
            self.assertFalse(CC.valid_index(bad), bad)

    def test_collect_analyzed_files_and_lookup_headers(self):
        etc = os.path.join(self.home, "etc")
        _write(etc, "apps/TA-a/default/props.conf", "[x]\nTZ = UTC\n")
        _write(etc, "apps/TA-a/default/eventtypes.conf", "[e]\nsearch = x\n")
        _write(etc, "apps/TA-a/default/app.conf", "[ui]\nlabel = A\n")
        _write(etc, "apps/TA-a/metadata/default.meta", "[]\nexport = system\n")
        _write(etc, "apps/TA-a/lookups/assets.csv", "ip,owner,secret_note\n10.0.0.1,bob,confidentiel\n")
        roots = [(os.path.join(etc, "apps"), "apps", "apps")]
        files, _sk = SNAP.collect(roots, conf_files=["props.conf"], lookups=True)
        paths = sorted(f["path"] for f in files)
        self.assertEqual(paths, ["default/app.conf", "default/props.conf", "lookups/assets.csv", "metadata/default.meta"])
        lk = [f for f in files if f["path"] == "lookups/assets.csv"][0]
        self.assertEqual(lk["content"], "ip,owner,secret_note\n")  # en-tête seulement, jamais les lignes
        self.assertEqual(lk["partial"], "header")
        self.assertNotIn("confidentiel", json.dumps(files))
        files2, _sk = SNAP.collect(roots, conf_files=None, lookups=False)
        self.assertIn("default/eventtypes.conf", [f["path"] for f in files2])
        self.assertNotIn("lookups/assets.csv", [f["path"] for f in files2])
        # Moteur : seuls les fichiers analysés sont lus (app.conf toujours).
        try:
            CONFMOD.set_analyzed(["props.conf"], lookups=False)
            self.assertTrue(CONFMOD.analyzed("props") and CONFMOD.analyzed("app"))
            self.assertFalse(CONFMOD.analyzed("eventtypes"))
            from codex.conf import Layer
            lay = Layer("TA-a", "default", os.path.join(etc, "apps", "TA-a", "default"))
            self.assertIsNone(lay.conf("eventtypes"))
            self.assertIsNotNone(lay.conf("props"))
            self.assertEqual(lay.conf_names(), ["app", "props"])
        finally:
            CONFMOD.set_analyzed(None, lookups=True)

    def test_snapshot_roots_and_drift(self):
        etc = os.path.join(self.home, "etc")
        _write(etc, "apps/TA-a/default/props.conf", "[x]\nTZ = UTC\n")
        _write(etc, "peer-apps/TA-b/default/props.conf", "[y]\nTRUNCATE = 0\n")
        roots = [(os.path.join(etc, "apps"), "apps", "apps"), (os.path.join(etc, "peer-apps"), "apps", "peer-apps")]
        files, sk = SNAP.collect(roots)
        self.assertEqual(sorted((f["root"], f["app"]) for f in files), [("apps", "TA-a"), ("peer-apps", "TA-b")])
        ev1, _s = SNAP.build_events("idx1", "idx", files, {}, now=10.0, instance={"guid": "G1", "group": "idxc"})
        man = ev1[-1]
        self.assertEqual((man["v"], man["instance"]["guid"]), (2, "G1"))
        self.assertNotIn("instance", ev1[0])
        # Même configuration présentée autrement (commentaires, ordre) : même empreinte sémantique.
        self.assertEqual(SNAP.semantic_hash("[x]\n# c\nb = 2\na = 1\n"), SNAP.semantic_hash("[x]\na = 1\n\nb = 2\n"))
        # Deuxième pair du même groupe avec un fichier modifié : dérive.
        files2 = [dict(f) for f in files]
        files2[1].update(content="[y]\nTRUNCATE = 10000\n", sha256="e" * 64, sem=SNAP.semantic_hash("[y]\nTRUNCATE = 10000\n"))
        ev2, _s = SNAP.build_events("idx2", "idx", files2, {}, now=11.0, instance={"guid": "G2", "group": "idxc"})
        # HF : racine apps seule, groupe différent (pas de comparaison avec les indexeurs).
        _write(etc, "hfapps/TA-c/default/props.conf", "[z]\n")
        files3, _sk = SNAP.collect([(os.path.join(etc, "hfapps"), "apps", "apps")])
        ev3, _s = SNAP.build_events("hf1", "hf", files3, {}, now=12.0, instance={"guid": "G3"})
        # Un événement d'un format inconnu est ignoré.
        ev_old = [{"v": 1, "host": "old", "role": "hf", "kind": "manifest", "ts": 5.0, "files": []}]
        res = SNAP.resolve(ev1 + ev2 + ev3 + ev_old)
        self.assertEqual(set(res), {"idx1", "idx2", "hf1"})
        self.assertEqual(list(res["hf1"]["docs"].values())[0]["root"], "apps")
        self.assertEqual(SNAP.doc_key("hf1", "TA-c", "default/props.conf"), list(res["hf1"]["docs"])[0])
        d = SNAP.drift(res)
        self.assertEqual([(x["group"], x["app"]) for x in d], [("idx:idxc", "TA-b")])
        self.assertEqual(len(d[0]["variants"]), 2)
        out = os.path.join(self.home, "out")
        SNAP.materialize(out, [doc for r in res.values() for doc in r["docs"].values()], {})
        self.assertTrue(os.path.isfile(os.path.join(out, "idx1", "peer-apps", "TA-b", "default", "props.conf")))
        self.assertTrue(os.path.isfile(os.path.join(out, "hf1", "apps", "TA-c", "default", "props.conf")))

    def test_peer_content_hosts(self):
        files = [{"root": "apps", "app": "A", "path": "default/x.conf", "content": "", "sha256": "1", "sem": "1",
                  "size": 0, "masked": 0}]
        ev, st = SNAP.build_events("idx9", "idx", files, {}, now=0.0 + 1, content_on_full=False)
        self.assertEqual([e["kind"] for e in ev], ["file", "manifest"])              # premier passage : contenu
        ev, st = SNAP.build_events("idx9", "idx", files, st, now=1 + 25 * 3600, content_on_full=False)
        self.assertEqual([e["kind"] for e in ev], ["manifest"])                      # envoi complet : manifeste seul


class Comments(unittest.TestCase):
    """Déclarations commentées : règle commune de lecture et alertes associées."""

    PROPS = ("[demo:c]\n"
             "  # EXTRACT-old = (?<old>\\w+)\n"
             "EVAL-ok = \"a #b\"\n"
             "EVAL-bad = \"x\" # ancien calcul\n"
             "REPORT-c = tr_c # ancien\n"
             "FIELDALIAS-a = usr AS user\n"
             "#[demo:gone]\n"
             "EXTRACT-g = (?<g>\\d+)\n"
             "; pas un commentaire = valeur\n"
             "EXTRACT-h = (?<h>a) #literal\n")

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        apps = os.path.join(cls.tmp, "apps")
        _write(apps, "TA-comm/default/app.conf", "[ui]\nlabel = Comm\n")
        _write(apps, "TA-comm/default/props.conf", cls.PROPS)
        _write(apps, "TA-comm/default/transforms.conf", "[tr_c]\nREGEX = (\\w+)\nFORMAT = c::$1\n")
        _write(apps, "TA-comm/metadata/default.meta", "[]\nexport = system\n")
        from codex.analyze import Analyzer
        cls.an = Analyzer([(apps, "SH")])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_shared_rule(self):
        from codex import confsyntax as CS
        from codex import role as ROLE
        from codex import snapshot as SNAP
        d = CS.read_text(self.PROPS)
        self.assertNotIn("EXTRACT-old", d["demo:c"])
        self.assertIn("EXTRACT-g", d["demo:c"])                       # en-tête commenté : clé dans la stanza précédente
        self.assertEqual(d["demo:c"]["; pas un commentaire"], "valeur")
        self.assertEqual(d["demo:c"]["REPORT-c"], "tr_c # ancien")
        # Commentaire terminé par « \ » : la ligne suivante reste une clé ; valeur continuée : « # » y est littéral.
        d = CS.read_text("[s]\n# note \\\nA = 1\nB = x \\\n# y\n")
        self.assertEqual(d["s"], {"A": "1", "B": "x \n# y"})
        p = os.path.join(self.tmp, "apps", "TA-comm", "default", "props.conf")
        self.assertEqual(ROLE.read_conf(p), CS.read_text(self.PROPS))
        self.assertEqual(SNAP.semantic_hash(self.PROPS), SNAP.semantic_hash(self.PROPS.replace("  # EXTRACT-old", "#x")))
        self.assertEqual(CS.inline_comment('"a #b"'), -1)
        self.assertEqual(CS.inline_comment('"x" # c'), 4)

    def alerts(self, code):
        return [a for a in self.an.alerts if a["code"] == code]

    def test_inline_comment_alerts(self):
        msgs = " | ".join(a["message"] for a in self.alerts("COMMENTAIRE_EN_LIGNE"))
        self.assertIn("EVAL-bad", msgs)
        self.assertIn("REPORT-c", msgs)
        self.assertNotIn("EVAL-ok", msgs)
        self.assertNotIn("EXTRACT-h", msgs)
        miss = [a for a in self.alerts("TRANSFORM_INTROUVABLE") if "REPORT-c" in a["message"]]
        self.assertTrue(miss and "début de ligne" in miss[0]["message"])

    def test_commented_stanza_alert(self):
        a = self.alerts("STANZA_COMMENTEE")
        self.assertEqual(len(a), 1)
        self.assertIn("[demo:gone]", a[0]["message"])
        self.assertIn("[demo:c]", a[0]["message"])

    def test_eval_with_comment(self):
        rows = [r for r in self.an.fields_for("demo:c")[0] if r["method"] == "EVAL"]
        bad = [r for r in rows if r["field"] == "bad"][0]
        self.assertTrue(bad["note"])
        self.assertEqual(bad["sources"], [])
        fields = set(r["field"] for r in self.an.fields_for("demo:c")[0])
        self.assertFalse({"ancien", "calcul"} & fields)
