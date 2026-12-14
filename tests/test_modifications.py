"""修正シート（R12-8）の単体テスト。"""

import copy
import csv
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from aapstats import cli, modifications
from aapstats.errors import ConfigError

from .test_export import export_routes, load, unwrap, yaml
from .test_p1 import make_client
from .test_plan import make_sheet

HEADER = ["リソースの種類", "ID", "名前（確認用）", "直す項目", "直したあとの値", "修正の理由", "修正者"]


def mod_routes():
    """プロジェクトとインベントリに組織を付けた応答。"""
    r = copy.deepcopy(export_routes())  # 修正は応答の辞書を直接書き換えるため、テストごとにコピーする
    base = [k for k in r if k.endswith("projects/")][0][: -len("projects/")]
    for p in r[base + "projects/"]["results"]:
        p.update({"organization": 1, "scm_branch": "", "description": ""})
    for i in r[base + "inventories/"]["results"]:
        i["organization"] = 1
    for t in r[base + "teams/"]["results"]:
        t["organization"] = 1
    return r


def write_mods(path, rows, encoding="utf-8"):
    with open(path, "w", encoding=encoding, newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(rows)
    return path


def run(command, sheet, mods, *extra):
    c, _ = make_client(mod_routes())
    out, err = io.StringIO(), io.StringIO()
    argv = [command, "--decisions", sheet, *extra]
    for m in mods:
        argv += ["--modifications", m]
    with mock.patch("aapstats.cli.load_settings", return_value=c.settings), mock.patch("aapstats.client.AapClient", return_value=c), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.sheet = os.path.join(cls.tmp.name, "sheet.csv")
        make_sheet(cls.sheet)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def mods(self, name, rows, **kw):
        return write_mods(os.path.join(self.tmp.name, name), rows, **kw)

    def plan(self, *mods):
        code, out, err = run("plan", self.sheet, mods, "--format", "json")
        return code, json.loads(out) if out else None, err


class TestRead(Base):
    def test_columns_and_encoding(self):
        p = self.mods("sjis.csv", [["プロジェクト", "5", "main-proj", "名前", "playbooks", "命名規則", "山田"], ["", "", "", "", "", "", ""]], encoding="cp932")
        mods, problems = modifications.read([p])
        self.assertEqual(problems, [])
        self.assertEqual(len(mods), 1)
        m = mods[0]
        self.assertEqual((m.kind, m.id, m.field, m.value, m.reason, m.modified_by, m.line), ("project", 5, "name", "playbooks", "命名規則", "山田", 2))

    def test_english_columns_and_kind_code(self):
        p = os.path.join(self.tmp.name, "en.csv")
        with open(p, "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows([["resource_type", "id", "field", "value"], ["job_template", "10", "credentials", "ssh, scm-main"]])
        mods, problems = modifications.read([p])
        self.assertEqual(problems, [])
        self.assertEqual((mods[0].kind, mods[0].field), ("job_template", "credentials"))

    def test_kind_specific_field_names(self):
        p = self.mods("kf.csv", [["ジョブテンプレート", "10", "", "認証情報", "ssh", "", ""], ["インベントリソース", "50", "", "プロジェクト", "main-proj", "", ""]])
        mods, _ = modifications.read([p])
        self.assertEqual([m.field for m in mods], ["credentials", "source_project"])

    def test_problems(self):
        p = self.mods(
            "bad.csv",
            [
                ["Authentication Method", "2", "", "名前", "x", "", ""],
                ["プロジェクト", "abc", "", "名前", "x", "", ""],
                ["プロジェクト", "5", "", "", "x", "", ""],
                ["プロジェクト", "6", "", "説明", "a", "", ""],
                ["プロジェクト", "6", "", "説明", "b", "", ""],
            ],
        )
        _, problems = modifications.read([p])
        text = "\n".join(x.message for x in problems)
        self.assertIn("移行先で設定してください", text)
        self.assertIn("数字ではありません", text)
        self.assertIn("直す項目が空です", text)
        self.assertIn("同じ項目を", text)

    def test_missing_columns_and_file(self):
        p = os.path.join(self.tmp.name, "cols.csv")
        with open(p, "w", encoding="utf-8") as f:
            f.write("ID,直す項目\n1,名前\n")
        _, problems = modifications.read([p])
        self.assertIn("列が足りません", problems[0].message)
        with self.assertRaises(ConfigError):
            modifications.read([os.path.join(self.tmp.name, "none.csv")])


class TestPlan(Base):
    def test_rename_propagates(self):
        p = self.mods("rename.csv", [["プロジェクト", "5", "main-proj", "名前", "playbooks", "命名規則", "山田"]])
        code, data, err = self.plan(p)
        self.assertEqual(code, 0, err)
        names = {r["name"] for r in data["resources"] if r["kind"] == "project"}
        self.assertIn("playbooks", names)
        self.assertNotIn("main-proj", names)
        m = data["modifications"][0]
        self.assertEqual((m["before"], m["after"], m["change"], m["migrated"]), ("main-proj", "playbooks", "名前: main-proj → playbooks", True))

    def test_project_org_change_aligns_templates(self):
        # プロジェクトの組織だけを変えると、使っている（移行する）テンプレートの組織も自動でそろえる（R12-13）
        p = self.mods("org1.csv", [["プロジェクト", "5", "main-proj", "組織", "OrgB", "組織の誤り", "山田"]])
        code, data, _ = self.plan(p)
        self.assertEqual(code, 0, data["problems"])
        auto = [m for m in data["modifications"] if m["kind"] == "job_template"]
        self.assertTrue(auto)
        for m in auto:
            self.assertEqual((m["before"], m["after"], m["modified_by_person"], m["migrated"]), ("Org1", "OrgB", "aapstats（自動）", True))
            self.assertIn("main-proj の組織に合わせた", m["modification_reason"])
        self.assertIn("active", {m["name"] for m in auto})

    def test_template_org_cannot_be_changed(self):
        # テンプレートの組織は、プロジェクトの組織と違う値を書くとエラー（R12-14）
        p = self.mods("org2.csv", [["プロジェクト", "5", "main-proj", "組織", "OrgB", "", "山田"], ["ジョブテンプレート", "10", "", "組織", "OrgC", "", "山田"]])
        code, data, _ = self.plan(p)
        self.assertEqual(code, 3)
        msg = [x["message"] for x in data["problems"] if x["level_code"] == "error"]
        self.assertTrue(any("ジョブテンプレートの組織は直せません" in m and "main-proj の組織（OrgB）" in m for m in msg), msg)
        self.assertNotIn("OrgC", {r["name"] for r in data["resources"] if r["kind"] == "organization"})

    def test_url_and_image_cannot_be_changed(self):
        # 移行先の値への置き換えは mapping.yml で行う（R12-14）
        p = self.mods("map.csv", [["プロジェクト", "5", "main-proj", "URL", "https://gl.example/x.git", "", ""], ["実行環境", "7", "", "イメージ", "ee:2", "", ""]])
        code, data, _ = self.plan(p)
        self.assertEqual(code, 3)
        msg = [x["message"] for x in data["problems"] if x["level_code"] == "error"]
        self.assertEqual(sum("mapping.yml" in m for m in msg), 2, msg)

    def test_project_and_templates_org_change(self):
        rows = [["プロジェクト", "5", "main-proj", "組織", "OrgB", "組織の誤り", "山田"]]
        # プロジェクトと同じ組織を書いた行は、受け付ける（何もしない。テンプレートの組織は自動でそろう）
        rows += [["ジョブテンプレート", str(i), "", "組織", "OrgB", "プロジェクトに合わせる", "山田"] for i in (10, 12, 13, 15)]
        rows += [["ジョブテンプレート", "13", "", "名前", "disabled-2", "", "山田"]]
        code, data, err = self.plan(self.mods("org2.csv", rows))
        self.assertEqual(code, 0, json.dumps(data["problems"], ensure_ascii=False))
        orgs = {r["name"] for r in data["resources"] if r["kind"] == "organization"}
        self.assertIn("OrgB", orgs)
        # インベントリの組織と違うものは警告
        self.assertTrue(any("インベントリ" in x["message"] and "inv" in x["message"] for x in data["problems"]))
        # 移行しないテンプレート（disabled-sched）を直したときは警告
        self.assertTrue(any("移行しない" in x["message"] and x["name"] == "disabled-2" for x in data["problems"]), data["problems"])

    def test_duplicate_name_in_same_org(self):
        p = self.mods("dup.csv", [["プロジェクト", "6", "old-proj", "名前", "main-proj", "", ""]])
        code, data, _ = self.plan(p)
        self.assertEqual(code, 3)
        self.assertTrue(any("main-proj" in x["message"] and "同じ" in x["message"] for x in data["problems"]), data["problems"])

    def test_apply_problems(self):
        p = self.mods(
            "apply.csv",
            [
                ["プロジェクト", "999", "", "名前", "x", "", ""],
                ["実行環境", "3", "", "名前", "x", "", ""],
                ["ジョブテンプレート", "10", "", "プロジェクト", "nothing", "", ""],
                ["ジョブテンプレート", "11", "", "フォーク数", "abc", "", ""],
                ["ジョブテンプレート", "12", "wrong-name", "説明", "d", "", ""],
            ],
        )
        code, data, _ = self.plan(p)
        self.assertEqual(code, 3)
        text = "\n".join(x["message"] for x in data["problems"])
        self.assertIn("修正シート: プロジェクト（ID 999）が AAP に見つかりません", text)
        self.assertIn("組み込みのため", text)
        self.assertIn("「nothing」が AAP に見つかりません", text)
        self.assertIn("フォーク数", text)
        self.assertIn("ID で対応づけました", text)
        self.assertTrue(any(x.get("where") for x in data["problems"] if "999" in x["message"]))

    def test_text_output_section(self):
        p = self.mods("txt.csv", [["チーム", "1", "ldap-team", "名前", "ops", "", "山田"], ["プロジェクト", "5", "", "組織", "OrgB", "", ""]])
        code, out, err = run("plan", self.sheet, [p], "--lang", "ja")
        self.assertRegex(out, r"■ 修正（\d+ 件）。移行元にないため新しく作る組織: OrgB")
        # マッピングが指すチームは、直したあとの名前で比べる（移行しないチームの警告を出さない）
        self.assertNotIn("移行しないチーム「ldap-team」", out)


@unittest.skipIf(yaml is None, "PyYAML がない")
class TestExport(Base):
    def test_export_uses_modified_values(self):
        rows = [
            ["プロジェクト", "5", "main-proj", "名前", "playbooks", "命名規則", "山田"],
            ["プロジェクト", "5", "", "組織", "OrgB", "組織の誤り", "山田"],
            ["プロジェクト", "5", "", "ブランチ", "release", "", ""],
            ["チーム", "1", "ldap-team", "名前", "ops", "", ""],
            ["ジョブテンプレート", "10", "active", "認証情報", "ssh, scm-main", "", ""],
        ]
        rows += [["ジョブテンプレート", str(i), "", "組織", "OrgB", "", ""] for i in (10, 12, 13, 15)]
        p = self.mods("export.csv", rows)
        outdir = os.path.join(self.tmp.name, "export")
        code, out, err = run("export", self.sheet, [p], "--output-dir", outdir)
        self.assertEqual(code, 0, out + err)

        def rows_of(fname, var):
            return {r["name"]: r for r in unwrap(load(os.path.join(outdir, fname))[var])}

        orgs = rows_of("01_organizations.yml", "aap_organizations")
        self.assertIn("OrgB", orgs)
        projects = rows_of("07_projects.yml", "aap_projects")
        self.assertEqual((projects["playbooks"]["organization"], projects["playbooks"]["scm_branch"]), ("OrgB", "release"))
        self.assertNotIn("main-proj", projects)
        jts = rows_of("12_job_templates.yml", "aap_job_templates")
        self.assertEqual((jts["active"]["project"], jts["active"]["organization"]), ("playbooks", "OrgB"))
        self.assertEqual(sorted(c["name"] if isinstance(c, dict) else c for c in jts["active"]["credentials"]), ["scm-main", "ssh"])
        maps = unwrap(load(os.path.join(outdir, "17_authenticator_maps.yml"))["aap_authenticator_maps"])
        self.assertEqual(maps[0]["team"], "ops")
        manifest = load(os.path.join(outdir, "manifest.yml"))
        self.assertEqual(manifest["modification_sheets"], [p])
        self.assertTrue(any(m["field"] == "name" and m["after"] == "playbooks" for m in manifest["modifications"]))
        self.assertIn("新しく作ります", out + err)
        self.assertIn("■ 当てた修正", out)

    def test_export_stops_on_modification_error(self):
        p = self.mods("err.csv", [["ジョブテンプレート", "10", "", "組織", "OrgB", "", ""]])  # プロジェクトの組織と違う
        outdir = os.path.join(self.tmp.name, "export-err")
        code, out, err = run("export", self.sheet, [p], "--output-dir", outdir)
        self.assertEqual(code, 3)
        self.assertFalse(os.path.exists(os.path.join(outdir, "manifest.yml")))



class TestAnnotate(Base):
    def test_annotate_has_modifications(self):
        p = self.mods(
            "ann.csv",
            [["プロジェクト", "5", "main-proj", "名前", "playbooks", "", ""], ["プロジェクト", "6", "", "組織", "OrgB", "", ""], ["ジョブテンプレート", "10", "wrong", "フォーク数", "x", "", ""]],
        )
        out_csv = os.path.join(self.tmp.name, "annotated.csv")
        code, out, err = run("plan", self.sheet, [p], "--annotate", out_csv)
        self.assertEqual(code, 3)
        with open(out_csv, encoding="cp932") as f:
            rows = list(csv.DictReader(f))
        row = next(r for r in rows if r["ID"] == "5" and r["リソースの種類"] == "プロジェクト")
        self.assertEqual(row["修正の内容"], "名前: main-proj → playbooks")
        row6 = next(r for r in rows if r["ID"] == "6" and r["リソースの種類"] == "プロジェクト")
        self.assertEqual(row6["修正の内容"], "組織: Org1 → OrgB")
        # 修正シートの行の問題は、修正シートの場所を付けて、リソースの行に出る
        row10 = next(r for r in rows if r["ID"] == "10" and r["リソースの種類"] == "ジョブテンプレート")
        self.assertIn("ann.csv の 4 行目", row10["問題の内容"])
        self.assertEqual(row10["確認の結果"], "エラー")
        row11 = next(r for r in rows if r["ID"] == "11" and r["リソースの種類"] == "ジョブテンプレート")
        self.assertEqual(row11["修正の内容"], "組織: Org1 → OrgB")  # プロジェクトに合わせて自動で直した（R12-13）
        # 出した CSV を、もう一度判断シートとして読める（足した列は入れ替わる）
        code2, _, err2 = run("plan", out_csv, [p], "--annotate", out_csv + "2")
        with open(out_csv + "2", encoding="cp932") as f:
            heads = next(csv.reader(f))
        self.assertEqual(heads.count("修正の内容"), 1)


class TestReviewFindings(Base):
    """レビューで見つかった不具合の再現。"""

    def test_missing_columns_does_not_crash(self):
        p = os.path.join(self.tmp.name, "cols2.csv")
        with open(p, "w", encoding="utf-8") as f:
            f.write("ID,直す項目\n5,名前\n")
        code, data, err = self.plan(p)
        self.assertEqual(code, 3, err)
        self.assertTrue(any("列が足りません" in x["message"] for x in data["problems"]))

    def test_org_rename_applies_before_org_assignment(self):
        # シートの順に関係なく、組織の名前を先に直す（同じ名前の組織が 2 つにならない）
        rows = [["プロジェクト", "5", "", "組織", "Org-NEW", "", ""], ["組織", "1", "Org1", "名前", "Org-NEW", "", ""]]
        code, data, _ = self.plan(self.mods("order.csv", rows))
        self.assertEqual(code, 0, data["problems"])
        orgs = [r["name"] for r in data["resources"] if r["kind"] == "organization"]
        self.assertEqual(orgs, ["Org-NEW"])

    def test_org_rename_to_existing_name_is_error(self):
        rows = [["プロジェクト", "5", "", "組織", "OrgB", "", ""], ["ジョブテンプレート", "10", "", "組織", "OrgB", "", ""],
                ["ジョブテンプレート", "12", "", "組織", "OrgB", "", ""], ["ジョブテンプレート", "15", "", "組織", "OrgB", "", ""],
                ["組織", "1", "Org1", "名前", "OrgB", "", ""]]
        code, data, _ = self.plan(self.mods("orgdup.csv", rows))
        # 組織の名前を先に直すため、OrgB は既存の組織（ID 1）を指す。新しい組織は作らない
        self.assertEqual(data["modifications"][0]["after"], "OrgB")
        self.assertNotIn("新しく作る", json.dumps(data["resources"], ensure_ascii=False))

    def test_empty_org_and_disallowed_fields(self):
        rows = [["プロジェクト", "5", "", "組織", "", "", ""], ["プロジェクト", "6", "", "id", "99", "", ""], ["ジョブテンプレート", "11", "", "created", "x", "", ""]]
        code, data, _ = self.plan(self.mods("bad2.csv", rows))
        self.assertEqual(code, 3)
        text = "\n".join(x["message"] for x in data["problems"])
        self.assertIn("組織を空にはできません", text)
        self.assertEqual(text.count("直せない項目です"), 2)
        self.assertEqual(data["modifications"], [])

    def test_inventory_source_project_org(self):
        # インベントリソースが使うプロジェクトだけを別の組織に移すと、移行先で作れない
        code, data, _ = self.plan(self.mods("src.csv", [["プロジェクト", "9", "src-proj", "組織", "OrgB", "", ""]]))
        self.assertEqual(code, 3)
        self.assertTrue(any("インベントリソースのインベントリの組織" in x["message"] for x in data["problems"]), data["problems"])

    def test_unrelated_modification_does_not_check_other_templates(self):
        code, data, _ = self.plan(self.mods("unrel.csv", [["認証情報", "20", "ssh", "説明", "x", "", ""]]))
        self.assertFalse(any("ジョブテンプレートの組織" in x["message"] for x in data["problems"]))

    def test_migrated_shown_as_yes(self):
        # 画面の表では「移行する」を「はい / いいえ」で出す
        code, out, _ = run("plan", self.sheet, [self.mods("om.csv", [["組織", "1", "Org1", "名前", "Org-X", "", ""]])], "--lang", "ja")
        self.assertIn("| はい ", out)


@unittest.skipIf(yaml is None, "PyYAML がない")
class TestExportNames(Base):
    def test_credential_type_and_team_names(self):
        rows = [["認証情報タイプ", "91", "api-type", "名前", "api-type2", "", ""], ["チーム", "1", "ldap-team", "名前", "ops", "", ""]]
        outdir = os.path.join(self.tmp.name, "export-names")
        code, out, err = run("export", self.sheet, [self.mods("names.csv", rows)], "--output-dir", outdir)
        self.assertEqual(code, 0, out + err)
        types = unwrap(load(os.path.join(outdir, "03_credential_types.yml"))["aap_credential_types"])
        self.assertIn("api-type2", [t["name"] for t in types])
        creds = {c["name"]: c for c in unwrap(load(os.path.join(outdir, "04_credentials.yml"))["aap_credentials"])}
        self.assertEqual(creds["src-cred"]["credential_type"], "api-type2")
        maps = unwrap(load(os.path.join(outdir, "17_authenticator_maps.yml"))["aap_authenticator_maps"])
        self.assertEqual(maps[0]["team"], "ops")
        manifest = load(os.path.join(outdir, "manifest.yml"))
        self.assertEqual(manifest["new_organizations"], [])
        self.assertTrue(all("migrated" in m for m in manifest["modifications"]))


class TestAmbiguousRefs(Base):
    """移行先のモジュールが名前だけで探す参照（インベントリ、認証情報、実行環境）の重なり。"""

    def test_renamed_credential_collides(self):
        # scm-main（プロジェクト main-proj が使う）の名前を ssh（テンプレート active が使う）にすると、どちらも作れない
        code, data, _ = self.plan(self.mods("amb.csv", [["認証情報", "22", "scm-main", "名前", "ssh", "", ""]]))
        self.assertEqual(code, 3)
        hits = [x for x in data["problems"] if "同じ名前の認証情報" in x["message"]]
        self.assertEqual({(x["kind"], x["name"]) for x in hits}, {("job_template", "active"), ("project", "main-proj")}, hits)
        self.assertIn("Org1", hits[0]["message"])

    def test_same_inventory_name_in_source_without_modifications(self):
        # 移行元で、別の組織に同じ名前のインベントリがあり、どちらも移行する
        r = mod_routes()
        base = [k for k in r if k.endswith("inventories/")][0][: -len("inventories/")]
        r[base + "organizations/"]["results"].append({"id": 2, "name": "Org2", "related": {}})
        r[base + "inventories/"]["results"][1].update({"name": "inv", "organization": 2})
        sheet = os.path.join(self.tmp.name, "amb_sheet.csv")
        make_sheet(sheet, overrides={"unused-inv": "移行"})
        c, _ = make_client(r)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("aapstats.cli.load_settings", return_value=c.settings), mock.patch("aapstats.client.AapClient", return_value=c), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = cli.main(["plan", "--decisions", sheet, "--format", "json"])
        data = json.loads(out.getvalue())
        self.assertEqual(code, 3, err.getvalue())
        hits = [x for x in data["problems"] if "同じ名前のインベントリ" in x["message"]]
        self.assertTrue(any(x["name"] == "active" for x in hits), data["problems"])
        self.assertIn("Org2", hits[0]["message"])


if __name__ == "__main__":
    unittest.main()
