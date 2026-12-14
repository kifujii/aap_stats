"""AAP がインストール時に作った実行環境を、移行先にもあるものとして扱う（R12-11）の単体テスト。"""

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


class TestInstallerEe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def sheet(self, rts, extra=None):
        code, out, err = run_report("--format", "csv", "--lang", "ja", rts=rts)
        self.assertEqual(code, 0, err)
        rows = list(csv.DictReader(io.StringIO(out.lstrip("﻿"))))
        for r in rows:
            if r["判断のしかた"] == "人が判断":
                r["判断"] = DECIDE.get(r["名前"], "移行しない")
                r["判断者"] = "山田"
        rows += extra or []
        path = os.path.join(self.tmp.name, "sheet.csv")
        write_sheet(path, rows)
        return path, rows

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


if __name__ == "__main__":
    unittest.main()
