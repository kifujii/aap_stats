"""AAP がインストール時に作った実行環境（R12-11）、Demo のリソース（R12-12）、ローカル認証（R12-15）を、移行先にもあるものとして扱うことの単体テスト。"""

import copy
import csv
import io
import json
import os
import tempfile
import unittest

from .test_export import load, unwrap, yaml
from .test_modifications import mod_routes
from .test_p6 import run_report
from .test_select_by import run, write_sheet

CREATED = "2026-12-07T05:37:10.000000Z"
DECIDE = {"active": "移行", "ldap-team": "移行", "org-team": "移行", "corp-ldap": "移行"}


def routes(org_default=None):
    r = mod_routes()
    base = [k for k in r if k.endswith("execution_environments/")][0][: -len("execution_environments/")]
    ees = r[base + "execution_environments/"]["results"]
    for e in ees:
        if e["id"] == 3:
            e["created"] = CREATED  # 組み込み（Control Plane）
    ees += [
        # インストール時のもの（名前で見分ける）。レジストリの認証情報 scm-old を持つ
        {"id": 1, "name": "Default execution environment", "organization": None, "created": "2026-12-07T05:37:11.000000Z", "image": "ee-supported-rhel8", "credential": 23},
        # インストール時のもの（組み込みと同じときに作られたことで見分ける）
        {"id": 2, "name": "Other installer ee", "organization": None, "created": "2026-12-07T05:38:00.000000Z", "image": "ee-other"},
        # 組織に属するものは、名前が同じでもインストール時のものではない
        {"id": 4, "name": "Minimal execution environment", "organization": 1, "created": CREATED, "image": "custom"},
    ]
    for t in r[base + "job_templates/"]["results"]:
        if t["name"] == "active":
            t["execution_environment"] = 1
    for o in r[base + "organizations/"]["results"]:
        o["default_environment"] = org_default
    return r


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def sheet(self, rts, extra=None, decide=None):
        code, out, err = run_report("--format", "csv", "--lang", "ja", rts=rts)
        self.assertEqual(code, 0, err)
        rows = list(csv.DictReader(io.StringIO(out.lstrip("﻿"))))
        for r in rows:
            if r["判断のしかた"] == "人が判断":
                r["判断"] = (DECIDE if decide is None else decide).get(r["名前"], "移行しない")
                r["判断者"] = "山田"
        rows += extra or []
        path = os.path.join(self.tmp.name, "sheet.csv")
        write_sheet(path, rows)
        return path, rows


class TestInstallerEe(Base):
    def test_report_does_not_list_installer_ees(self):
        _, rows = self.sheet(routes())
        names = {r["名前"] for r in rows if r["リソースの種類"] == "実行環境"}
        self.assertNotIn("Default execution environment", names)
        self.assertNotIn("Other installer ee", names)
        self.assertIn("Minimal execution environment", names)  # 組織に属するもの

    def test_plan_warns_and_excludes(self):
        sheet, _ = self.sheet(routes())
        code, out, _ = run("plan", "--decisions", sheet, "--format", "json", rts=routes())
        data = json.loads(out)
        self.assertEqual(code, 0, data["problems"])
        res = {(r["kind"], r["name"]) for r in data["resources"]}
        self.assertNotIn(("execution_environment", "Default execution environment"), res)
        # 実行環境のレジストリの認証情報も、たどらない
        self.assertNotIn(("credential", "scm-old"), res)
        warn = [p["message"] for p in data["problems"] if "インストール時" in p["message"]]
        self.assertEqual(len(warn), 1)
        self.assertIn("「Default execution environment」", warn[0])
        self.assertIn("active", warn[0])

    def test_old_sheet_row_is_warning(self):
        _, rows = self.sheet(routes())
        row = {k: "" for k in rows[0]}
        row.update({"リソースの種類": "実行環境", "ID": "1", "名前": "Default execution environment", "判断のしかた": "人が判断", "判断": "移行", "判断者": "山田"})
        sheet, _ = self.sheet(routes(), extra=[row])
        code, out, _ = run("plan", "--decisions", sheet, "--format", "json", rts=routes())
        data = json.loads(out)
        self.assertEqual(code, 0, data["problems"])
        self.assertTrue(any("判断シートで「移行」としているが、書き出さない" in p["message"] for p in data["problems"]))

    @unittest.skipIf(yaml is None, "PyYAML がない")
    def test_export_keeps_reference_by_name(self):
        rts = routes(org_default=1)
        sheet, _ = self.sheet(rts)
        outdir = os.path.join(self.tmp.name, "out")
        code, stdout, err = run("export", "--decisions", sheet, "--output-dir", outdir, rts=rts)
        self.assertEqual(code, 0, stdout + err)
        ees = [e["name"] for e in unwrap(load(os.path.join(outdir, "05_execution_environments.yml"))["aap_execution_environments"])]
        self.assertNotIn("Default execution environment", ees)
        jts = {t["name"]: t for t in unwrap(load(os.path.join(outdir, "12_job_templates.yml"))["aap_job_templates"])}
        self.assertEqual(jts["active"]["execution_environment"], "Default execution environment")
        orgs = {o["name"]: o for o in unwrap(load(os.path.join(outdir, "06_organization_settings.yml"))["aap_organization_settings"])}
        self.assertEqual(orgs["Org1"]["default_environment"], "Default execution environment")
        self.assertIn("移行先の同じ名前の実行環境", stdout + err)
        self.assertIn("組織 Org1 の既定", stdout + err)
        mapping = load(os.path.join(outdir, "mapping_values.yml"))
        self.assertNotIn("ee-supported-rhel8", mapping["execution_environment_images"])


def demo_routes():
    """Default 組織に Demo Job Template と Demo Inventory があり、移行する active が Demo Inventory を使う。"""
    r = mod_routes()
    base = [k for k in r if k.endswith("organizations/")][0][: -len("organizations/")]
    r[base + "organizations/"]["results"].append({"id": 2, "name": "Default"})
    r[base + "inventories/"]["results"].append({"id": 50, "name": "Demo Inventory", "organization": 2, "kind": "", "total_hosts": 1})
    jts = r[base + "job_templates/"]["results"]
    active = next(t for t in jts if t["name"] == "active")
    demo = copy.deepcopy(active)
    demo.update({"id": 60, "name": "Demo Job Template", "organization": 2, "inventory": 50})
    jts.append(demo)
    active["inventory"] = 50
    return r


class TestDemoResources(Base):
    def test_report_does_not_list_demo(self):
        _, rows = self.sheet(demo_routes())
        names = {r["名前"] for r in rows}
        self.assertNotIn("Demo Job Template", names)
        self.assertNotIn("Demo Inventory", names)

    def test_plan_warns_and_excludes(self):
        sheet, _ = self.sheet(demo_routes())
        code, out, _ = run("plan", "--decisions", sheet, "--format", "json", rts=demo_routes())
        data = json.loads(out)
        self.assertEqual(code, 0, data["problems"])
        self.assertNotIn(("inventory", "Demo Inventory"), {(r["kind"], r["name"]) for r in data["resources"]})
        warn = [p["message"] for p in data["problems"] if "Demo Inventory" in p["message"]]
        self.assertEqual(len(warn), 1)
        self.assertIn("active", warn[0])
        self.assertIn("別の名前のインベントリを作って", warn[0])

    def test_old_sheet_row_is_warning(self):
        _, rows = self.sheet(demo_routes())
        row = {k: "" for k in rows[0]}
        row.update({"リソースの種類": "ジョブテンプレート", "ID": "60", "名前": "Demo Job Template", "判断のしかた": "人が判断", "判断": "移行", "判断者": "山田"})
        sheet, _ = self.sheet(demo_routes(), extra=[row])
        code, out, _ = run("plan", "--decisions", sheet, "--format", "json", rts=demo_routes())
        data = json.loads(out)
        self.assertEqual(code, 0, data["problems"])
        self.assertNotIn("Demo Job Template", {r["name"] for r in data["resources"]})
        self.assertTrue(any("判断シートで「移行」としているが、書き出さない" in p["message"] for p in data["problems"]))

    @unittest.skipIf(yaml is None, "PyYAML がない")
    def test_export_keeps_reference_by_name(self):
        rts = demo_routes()
        sheet, _ = self.sheet(rts)
        outdir = os.path.join(self.tmp.name, "out")
        code, stdout, err = run("export", "--decisions", sheet, "--output-dir", outdir, rts=rts)
        self.assertEqual(code, 0, stdout + err)
        invs = [i["name"] for i in unwrap(load(os.path.join(outdir, "08_inventories.yml"))["aap_inventories"])]
        self.assertNotIn("Demo Inventory", invs)
        jts = {t["name"]: t for t in unwrap(load(os.path.join(outdir, "12_job_templates.yml"))["aap_job_templates"])}
        self.assertEqual(jts["active"]["inventory"], "Demo Inventory")
        self.assertNotIn("Demo Job Template", jts)
        self.assertIn("移行先の「Demo Inventory」を使う", stdout + err)

    def test_same_name_in_other_org_is_not_demo(self):
        r = demo_routes()
        base = [k for k in r if k.endswith("inventories/")][0][: -len("inventories/")]
        for i in r[base + "inventories/"]["results"]:
            if i["id"] == 50:
                i["organization"] = 1  # Default 組織にないものは、利用者が作ったもの
        _, rows = self.sheet(r)
        self.assertIn("Demo Inventory", {x["名前"] for x in rows})


def local_routes():
    """ローカル認証に、チーム org-team を与えるマッピング admins が付いている。"""
    r = mod_routes()
    key = [k for k in r if k.endswith("authenticator_maps/")][0]
    r[key]["results"].append({"id": 2, "name": "admins", "authenticator": 1, "map_type": "team", "team": "org-team", "organization": "Org1", "triggers": {"always": {}}})
    r[key]["count"] = 2
    return r


class TestLocalAuthenticator(Base):
    def test_plan_warns_local_map(self):
        sheet, rows = self.sheet(local_routes())
        self.assertNotIn("Local Database Authenticator", {r["名前"] for r in rows})
        code, out, _ = run("plan", "--decisions", sheet, "--format", "json", rts=local_routes())
        data = json.loads(out)
        self.assertEqual(code, 0, data["problems"])
        self.assertNotIn("Local Database Authenticator", {r["name"] for r in data["resources"]})
        self.assertTrue(any("マッピング「admins」は、ローカル認証" in p["message"] for p in data["problems"]), data["problems"])

    def test_old_sheet_row_is_warning(self):
        _, rows = self.sheet(local_routes())
        row = {k: "" for k in rows[0]}
        row.update({"リソースの種類": "Authentication Method", "ID": "1", "名前": "Local Database Authenticator", "判断のしかた": "人が判断", "判断": "移行", "判断者": "山田"})
        sheet, _ = self.sheet(local_routes(), extra=[row])
        code, out, _ = run("plan", "--decisions", sheet, "--format", "json", rts=local_routes())
        data = json.loads(out)
        self.assertEqual(code, 0, data["problems"])
        self.assertTrue(any("判断シートで「移行」としているが、書き出さない" in p["message"] for p in data["problems"]))

    @unittest.skipIf(yaml is None, "PyYAML がない")
    def test_export_writes_local_maps_only(self):
        for decide in (DECIDE, {k: v for k, v in DECIDE.items() if k != "corp-ldap"}):
            with self.subTest(corp_ldap="corp-ldap" in decide):
                rts = local_routes()
                sheet, _ = self.sheet(rts, decide=decide)
                outdir = os.path.join(self.tmp.name, f"out{len(decide)}")
                code, stdout, err = run("export", "--decisions", sheet, "--output-dir", outdir, rts=rts)
                self.assertEqual(code, 0, stdout + err)
                auths = [a["name"] for a in unwrap(load(os.path.join(outdir, "16_authenticators.yml"))["aap_authenticators"])]
                self.assertNotIn("Local Database Authenticator", auths)
                maps = {m["name"]: m for m in unwrap(load(os.path.join(outdir, "17_authenticator_maps.yml"))["aap_authenticator_maps"])}
                self.assertEqual(maps["admins"]["authenticator"], "Local Database Authenticator")
                self.assertEqual("corp-ldap" in decide, "corp-ldap" in auths)
                self.assertIn("移行先の「Local Database Authenticator」に付けて書き出す", stdout + err)


class TestInstallerLike(Base):
    """インストール時に作られたと思われる、まだ扱いを決めていないものを plan でエラーにする（R12-16）。"""

    def routes(self, ssh_created, jt_created="2027-01-10T09:00:00Z"):
        r = routes()
        base = [k for k in r if k.endswith("credentials/")][0][: -len("credentials/")]
        for c in r[base + "credentials/"]["results"]:
            if c["name"] == "ssh":  # active が使う
                c["created"] = ssh_created
        for t in r[base + "job_templates/"]["results"]:
            t["created"] = jt_created
        return r

    def plan(self, rts):
        sheet, _ = self.sheet(rts)
        code, out, _ = run("plan", "--decisions", sheet, "--format", "json", rts=rts)
        data = json.loads(out)
        return code, [p for p in data["problems"] if "インストール時に作られたと思われる" in p["message"]]

    def test_created_with_builtin_is_error(self):
        code, errs = self.plan(self.routes("2026-12-07T05:39:00Z"))  # 組み込みの実行環境の 2 分後
        self.assertEqual(code, 3)
        self.assertEqual([(e["kind"], e["name"], e["level_code"]) for e in errs], [("credential", "ssh", "error")])
        self.assertIn("1 分の差", errs[0]["message"])

    def test_created_later_is_ok(self):
        code, errs = self.plan(self.routes("2026-12-07T06:30:00Z"))  # 50 分後（お客様が作ったもの）
        self.assertEqual((code, errs), (0, []))

    def test_handled_ones_are_not_reported(self):
        # Default execution environment（R12-11）は組み込みと同じときに作られているが、扱いを決めているので出さない
        code, errs = self.plan(self.routes("2026-12-07T06:30:00Z", jt_created="2026-12-07T05:40:00Z"))
        self.assertEqual({e["name"] for e in errs}, {"active"})  # テンプレートは引っかかるが、実行環境は出ない


if __name__ == "__main__":
    unittest.main()


class TestRoleChecks(Base):
    """カスタムロール（R12-17）とユーザーのロール（R12-18）は移行せず、plan で知らせる。"""

    def routes(self):
        r = mod_routes()
        b = "/api/controller/v2/"
        pg = lambda rows: {"count": len(rows), "next": None, "results": rows}  # noqa: E731
        r[b + "role_definitions/"] = pg([{"id": 100, "name": "Custom Exec", "managed": False}])
        r[b + "role_team_assignments/"]["results"].append(
            {"team": 3, "role_definition": 100, "content_type": "awx.jobtemplate", "object_id": "10", "summary_fields": {"role_definition": {"name": "Custom Exec"}, "content_object": {"name": "active"}}}
        )
        r[b + "users/"] = pg([{"id": 50, "username": "alice", "is_superuser": False}, {"id": 51, "username": "root", "is_superuser": True}])

        def ua(user, name, oid, obj):
            return {"user": user, "content_type": "awx.jobtemplate", "object_id": str(oid), "summary_fields": {"user": {"username": name}, "role_definition": {"name": "JobTemplate Execute"}, "content_object": {"name": obj}}}

        r[b + "role_user_assignments/"] = pg([ua(50, "alice", 10, "active"), ua(51, "root", 10, "active"), ua(50, "alice", 16, "never")])
        return r

    def plan(self, *extra):
        rts = self.routes()
        sheet, _ = self.sheet(rts)
        code, out, _ = run("plan", "--decisions", sheet, "--format", "json", *extra, rts=rts)
        return code, json.loads(out)["problems"]

    def test_custom_role_is_error(self):
        code, problems = self.plan()
        self.assertEqual(code, 3)
        errs = [p for p in problems if "カスタムロール" in p["message"]]
        self.assertEqual([(p["level_code"], p["name"]) for p in errs], [("error", "org-team")])
        self.assertIn("Custom Exec: active", errs[0]["message"])

    def test_allow_custom_roles_makes_warning(self):
        code, problems = self.plan("--allow-custom-roles")
        self.assertEqual(code, 0, problems)
        self.assertEqual([p["level_code"] for p in problems if "カスタムロール" in p["message"]], ["warning"])

    def test_user_roles_warn(self):
        _, problems = self.plan("--allow-custom-roles")
        warns = [p for p in problems if "ユーザーに直接付けたロール" in p["message"]]
        # 移行する active のものだけ。システム管理者（root）と、移行しない never のものは出さない
        self.assertEqual([(p["level_code"], p["name"]) for p in warns], [("warning", "active")])
        self.assertIn("alice（JobTemplate Execute）", warns[0]["message"])
        self.assertNotIn("root", warns[0]["message"])
