"""テンプレート単位で選ぶ判断シート（R12-9）、修正シートのひな形（R12-10）、インベントリのインスタンスグループを外す書き出し（R11-7）の単体テスト。"""

import copy
import csv
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from aapstats import cli

from .test_export import load, unwrap, yaml
from .test_modifications import mod_routes
from .test_p1 import make_client
from .test_p6 import run_report

BASE_KEY = "inventories/"


def run(command, *argv, rts=None):
    c, _ = make_client(rts or mod_routes())
    out, err = io.StringIO(), io.StringIO()
    with mock.patch("aapstats.cli.load_settings", return_value=c.settings), mock.patch("aapstats.client.AapClient", return_value=c), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
        code = cli.main([command, *argv])
    return code, out.getvalue(), err.getvalue()


def read_csv(path):
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_sheet(path, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def p(self, name):
        return os.path.join(self.tmp.name, name)

    def template_sheet(self, decide=None):
        """--select-by template で判断シートを出し、人が判断する行に判断を書く。"""
        code, out, err = run_report("--format", "csv", "--lang", "ja", "--select-by", "template", rts=mod_routes())
        self.assertEqual(code, 0, err)
        rows = list(csv.DictReader(io.StringIO(out.lstrip("﻿"))))
        decide = decide or {}
        for r in rows:
            if r["判断のしかた"] == "人が判断":
                r["判断"] = decide.get(r["名前"], "移行しない")
                r["判断者"] = "山田"
        path = self.p("sheet.csv")
        write_sheet(path, rows)
        return path, rows


class TestSelectByTemplate(Base):
    def test_templates_called_from_workflows_are_auto(self):
        _, rows = self.template_sheet()
        mode = {(r["リソースの種類"], r["名前"]): (r["判断のしかた"], r["判断"], r["使っているもの"]) for r in rows}
        # in-live-wf は live-wf から、in-dead-wf は dead-wf から、dead-wf は nested-dead から呼ばれる
        self.assertEqual(mode[("ジョブテンプレート", "in-live-wf")], ("自動", "自動", "ワークフロー: live-wf"))
        self.assertEqual(mode[("ジョブテンプレート", "in-dead-wf")][0], "自動")
        self.assertEqual(mode[("ワークフロー", "dead-wf")][0], "自動")
        # どのワークフローからも呼ばれないものは、人が判断する
        self.assertEqual(mode[("ジョブテンプレート", "active")][0], "人が判断")
        self.assertEqual(mode[("ワークフロー", "live-wf")][0], "人が判断")

    def test_default_is_each(self):
        code, out, _ = run_report("--format", "csv", "--lang", "ja", rts=mod_routes())
        rows = list(csv.DictReader(io.StringIO(out.lstrip("﻿"))))
        jt = next(r for r in rows if r["名前"] == "in-live-wf")
        self.assertEqual(jt["判断のしかた"], "人が判断")

    def test_plan_includes_templates_of_migrated_workflow(self):
        decide = {"live-wf": "移行", "active": "移行", "sched-only": "移行", "all-failed": "移行", "ldap-team": "移行", "org-team": "移行", "corp-ldap": "移行"}
        sheet, _ = self.template_sheet(decide)
        code, out, err = run("plan", "--decisions", sheet, "--format", "json")
        data = json.loads(out)
        self.assertEqual(code, 0, data["problems"])
        res = {r["name"]: r for r in data["resources"]}
        # 判断を書いていない in-live-wf は、移行する live-wf が使うので含める
        self.assertIn("in-live-wf", res)
        self.assertFalse(res["in-live-wf"]["by_human"])
        self.assertIn("live-wf", res["in-live-wf"]["reason"])
        # 呼び出し元を移行しないテンプレートは含めない
        self.assertNotIn("in-dead-wf", res)

    def test_standalone_migration_of_auto_template(self):
        decide = {"active": "移行", "ldap-team": "移行", "org-team": "移行", "corp-ldap": "移行"}
        sheet, rows = self.template_sheet(decide)
        for r in rows:
            if r["名前"] == "in-dead-wf":
                r["判断"] = "移行"  # 呼び出し元は移行しないが、単独で移行する
        write_sheet(sheet, rows)
        code, out, _ = run("plan", "--decisions", sheet, "--format", "json")
        res = {r["name"]: r for r in json.loads(out)["resources"]}
        self.assertTrue(res["in-dead-wf"]["by_human"])

    def test_report_inherits_select_by_from_previous_sheet(self):
        sheet, _ = self.template_sheet()
        code, out, err = run_report("--format", "csv", "--lang", "ja", "--decisions", sheet, rts=mod_routes())
        self.assertEqual(code, 0, err)
        rows = list(csv.DictReader(io.StringIO(out.lstrip("﻿"))))
        self.assertEqual(next(r for r in rows if r["名前"] == "in-live-wf")["判断のしかた"], "自動")
        self.assertIn("前回の判断シートに合わせて", err)
        code, out, _ = run_report("--format", "csv", "--lang", "ja", "--decisions", sheet, "--select-by", "each", rts=mod_routes())
        rows = list(csv.DictReader(io.StringIO(out.lstrip("﻿"))))
        jt = next(r for r in rows if r["名前"] == "in-live-wf")
        self.assertEqual((jt["判断のしかた"], jt["判断"]), ("人が判断", ""))


class TestModificationTemplate(Base):
    def setUp(self):
        super().setUp()
        decide = {"live-wf": "移行", "active": "移行", "sched-only": "移行", "all-failed": "移行", "ldap-team": "移行", "org-team": "移行", "corp-ldap": "移行"}
        self.sheet, _ = self.template_sheet(decide)
        self.tpl = self.p("mods.csv")
        code, _, err = run("plan", "--decisions", self.sheet, "--modification-template", self.tpl)
        self.assertEqual(code, 0, err)
        self.assertIn("修正シートのひな形を保存しました", err)

    def test_template_rows(self):
        rows = read_csv(self.tpl)
        self.assertEqual(list(rows[0]), ["リソースの種類", "ID", "名前（確認用）", "直す項目", "今の値", "直したあとの値", "修正の理由", "修正者"])
        self.assertTrue(all(r["今の値"] == r["直したあとの値"] for r in rows))
        got = {(r["リソースの種類"], r["名前（確認用）"], r["直す項目"]): r["今の値"] for r in rows}
        self.assertEqual(got[("ジョブテンプレート", "active", "プロジェクト")], "main-proj")
        self.assertEqual(got[("ジョブテンプレート", "active", "インベントリ")], "inv")
        # 直せない項目（テンプレートの組織、URL、イメージ）は出さない（R12-14）
        self.assertNotIn(("ジョブテンプレート", "active", "組織"), got)
        self.assertFalse(any(k[2] in ("URL", "イメージ") for k in got))
        self.assertIn(("ジョブテンプレート", "in-live-wf", "名前"), got)  # 依存で含めるものも出す
        self.assertNotIn(("ジョブテンプレート", "never", "名前"), got)  # 移行しないものは出さない
        self.assertFalse(any(k[1] == "builtin" for k in got))  # 組み込みは出さない

    def test_unchanged_rows_are_ignored(self):
        rows = read_csv(self.tpl)
        for r in rows:
            if r["名前（確認用）"] == "main-proj" and r["直す項目"] == "名前":
                r["直したあとの値"] = "playbooks"
        write_sheet(self.tpl, rows)
        code, out, err = run("plan", "--decisions", self.sheet, "--modifications", self.tpl, "--format", "json")
        data = json.loads(out)
        self.assertEqual(code, 0, data["problems"])
        self.assertEqual([(m["name"], m["change"]) for m in data["modifications"]], [("playbooks", "名前: main-proj → playbooks")])

    def test_stale_current_value_warns(self):
        rows = read_csv(self.tpl)
        for r in rows:
            if r["名前（確認用）"] == "active" and r["直す項目"] == "インベントリ":
                r["今の値"] = "old-inv"  # ひな形を作ったあとに、AAP で inv に変わった想定
        write_sheet(self.tpl, rows)
        code, out, _ = run("plan", "--decisions", self.sheet, "--modifications", self.tpl, "--format", "json")
        self.assertTrue(any("AAP の設定が変わった" in p["message"] for p in json.loads(out)["problems"]))

    def test_cannot_combine_with_modifications(self):
        code, _, err = run("plan", "--decisions", self.sheet, "--modifications", self.tpl, "--modification-template", self.p("x.csv"))
        self.assertEqual(code, 2)
        self.assertIn("一緒に指定できません", err)


@unittest.skipIf(yaml is None, "PyYAML がない")
class TestNoInventoryInstanceGroups(Base):
    def routes(self):
        r = mod_routes()
        base = [k for k in r if k.endswith(BASE_KEY)][0][: -len(BASE_KEY)]
        inv = r[base + "inventories/"]["results"][0]  # inv（active が使う）
        inv["prevent_instance_group_fallback"] = True
        inv.setdefault("related", {})["instance_groups"] = base + "inventories/3/instance_groups/"
        r[base + "inventories/3/instance_groups/"] = {"count": 1, "next": None, "results": [{"id": 5, "name": "mesh-a"}]}
        return r

    def export(self, *extra):
        decide = {"live-wf": "移行", "active": "移行", "sched-only": "移行", "all-failed": "移行", "ldap-team": "移行", "org-team": "移行", "corp-ldap": "移行"}
        sheet, _ = self.template_sheet(decide)
        out = self.p("export" + "".join(extra))
        code, stdout, err = run("export", "--decisions", sheet, "--output-dir", out, *extra, rts=self.routes())
        self.assertEqual(code, 0, stdout + err)
        invs = {i["name"]: i for i in unwrap(load(os.path.join(out, "08_inventories.yml"))["aap_inventories"])}
        return invs["inv"], load(os.path.join(out, "manifest.yml")), load(os.path.join(out, "mapping_values.yml")), stdout + err

    def test_default_keeps_instance_groups(self):
        inv, manifest, mapping, _ = self.export()
        self.assertEqual((inv["instance_groups"], inv["prevent_instance_group_fallback"]), (["mesh-a"], True))
        self.assertNotIn("removed_inventory_instance_groups", manifest)
        self.assertEqual(mapping["instance_groups"], ["mesh-a"])

    def test_option_removes_instance_groups(self):
        inv, manifest, mapping, out = self.export("--no-inventory-instance-groups")
        self.assertNotIn("instance_groups", inv)
        self.assertNotIn("prevent_instance_group_fallback", inv)
        self.assertEqual(manifest["removed_inventory_instance_groups"], [{"inventory": "inv", "organization": "Org1", "instance_groups": ["mesh-a"], "prevent_instance_group_fallback": True}])
        self.assertEqual(mapping["instance_groups"], [])
        self.assertIn("インスタンスグループを書き出しませんでした", out)


if __name__ == "__main__":
    unittest.main()
