"""判断シート（R12-1〜R12-4、R12-6 の読み込み）の単体テスト。"""

import csv
import io
import json
import os
import tempfile
import unittest

from aapstats.decisions import AUTO, HOLD, MIGRATE, SKIP, read_sheets
from aapstats.report import TYPE_LABEL

from .test_p6 import judged, run_report


def sheet_rows(*argv):
    code, out, err = run_report("--format", "csv", "--lang", "ja", *argv)
    assert code == 0, err
    return list(csv.reader(io.StringIO(out.lstrip("\ufeff"))))


def write(path, rows, encoding="utf-8-sig"):
    with open(path, "w", encoding=encoding, newline="") as f:
        csv.writer(f).writerows(rows)


class TestSheetRows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.items, cls.data = judged()

    def item(self, rtype, name):
        return self.items[(rtype, name)]

    def test_templates_are_human_with_empty_decision(self):
        i = self.item("job_template", "active")
        self.assertEqual((i["decision_mode_code"], i["decision"]), ("human", ""))
        self.assertEqual(i["suggestion_code"], "migrate")

    def test_used_resources_are_auto_with_used_by(self):
        i = self.item("project", "main-proj")
        self.assertEqual((i["decision_mode_code"], i["decision"]), ("auto", "自動"))
        self.assertIn("ジョブテンプレート: active", i["used_by"])

    def test_unused_resources_are_human(self):
        i = self.item("inventory", "unused-inv")
        self.assertEqual((i["decision_mode_code"], i["decision"]), ("human", ""))

    def test_template_evidence(self):
        i = self.item("job_template", "active")
        self.assertEqual(i["run_count"], 4)
        self.assertEqual(i["success_rate"], 75.0)
        self.assertEqual(self.item("job_template", "sched-only")["enabled_schedules"], ["nightly"])
        self.assertEqual(self.item("job_template", "in-live-wf")["used_in_workflows"], ["live-wf"])

    def test_authenticators_are_human_without_suggestion(self):
        local = self.item("authenticator", "Local Database Authenticator")
        ldap = self.item("authenticator", "corp-ldap")
        for a in (local, ldap):
            self.assertEqual((a["decision_mode_code"], a["suggestion_code"]), ("human", "none"))
        self.assertIn("ローカル認証", local["suggestion_reason"])
        self.assertEqual(ldap["server_uri"], ["ldap://x"])
        self.assertEqual(ldap["map_count"], 1)
        self.assertNotIn("BIND_PASSWORD", json.dumps(ldap))

    def test_summary_counts_modes_and_decisions(self):
        s = {r["resource_label"]: r for r in self.data["summary"]}
        jt = s["ジョブテンプレート"]
        self.assertEqual((jt["human"], jt["auto"], jt["decided"], jt["undecided"]), (7, 0, 0, 7))
        self.assertEqual(s["Authentication Method"]["count"], 2)


class TestReadSheets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def test_ja_headers_shift_jis_and_excel_float_id(self):
        p = self.path("sjis.csv")
        write(
            p,
            [
                ["リソースの種類", "ID", "名前", "判断", "判断の理由", "判断者", "メモ"],
                ["ジョブテンプレート", "10.0", "active", "移行", "毎日使う", "山田", "x"],
                ["ジョブテンプレート", "11", "old", " 移行しない ", "", "", ""],
                ["チーム", "3", "t", "保留", "", "", ""],
                ["プロジェクト", "5", "p", "自動", "", "", ""],
            ],
            encoding="cp932",
        )
        sheet = read_sheets([p], TYPE_LABEL)
        self.assertEqual(sheet.problems, [])
        e = sheet.get("job_template", 10)
        self.assertEqual((e.decision, e.decision_reason, e.decided_by, e.line), (MIGRATE, "毎日使う", "山田", 2))
        self.assertEqual(sheet.get("job_template", 11).decision, SKIP)
        self.assertEqual(sheet.get("team", 3).decision, HOLD)
        self.assertEqual(sheet.get("project", 5).decision, AUTO)

    def test_english_headers_and_values(self):
        p = self.path("en.csv")
        write(p, [["resource_type", "id", "name", "decision"], ["job_template", "10", "active", "Migrate"], ["team", "3", "t", "skip"]])
        sheet = read_sheets([p], TYPE_LABEL)
        self.assertEqual((sheet.get("job_template", 10).decision, sheet.get("team", 3).decision), (MIGRATE, SKIP))

    def test_problems_have_line_numbers(self):
        p = self.path("bad.csv")
        write(
            p,
            [
                ["resource_type", "id", "name", "decision"],
                ["job_template", "abc", "x", "移行"],
                ["unknown", "1", "x", "移行"],
                ["job_template", "12", "x", "たぶん移行"],
            ],
        )
        problems = read_sheets([p], TYPE_LABEL).problems
        self.assertEqual([pr.line for pr in problems], [2, 3, 4])
        self.assertIn("たぶん移行", problems[2].message)

    def test_missing_columns(self):
        p = self.path("nocol.csv")
        write(p, [["name", "decision"], ["x", "移行"]])
        self.assertIn("列が見つかりません", read_sheets([p], TYPE_LABEL).problems[0].message)

    def test_conflict_between_files(self):
        a, b = self.path("a.csv"), self.path("b.csv")
        write(a, [["resource_type", "id", "decision"], ["job_template", "10", "移行"], ["job_template", "11", ""]])
        write(b, [["resource_type", "id", "decision"], ["job_template", "10", "移行しない"], ["job_template", "11", "移行"]])
        sheet = read_sheets([a, b], TYPE_LABEL)
        self.assertEqual(len(sheet.problems), 1)
        self.assertIn("判断が", sheet.problems[0].message)
        self.assertEqual(sheet.get("job_template", 11).decision, MIGRATE)  # 空欄より判断の書かれた行を優先


class TestCarryOver(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_previous_decisions_are_carried_over(self):
        rows = sheet_rows()
        header, body = rows[0], rows[1:]
        col = {h: i for i, h in enumerate(header)}
        for r in body:
            if r[col["名前"]] == "active":
                r[col["判断"]], r[col["判断の理由"]], r[col["判断者"]] = "移行", "毎日使う", "山田"
            if r[col["名前"]] == "never":
                r[col["名前"]] = "never-renamed-in-sheet"
                r[col["判断"]] = "移行しない"
            if r[col["名前"]] == "sched-only":
                r[col["ツールの提案（コード）"]] = "unneeded"  # 前回は別の提案だったことにする
        body = [r for r in body if r[col["名前"]] != "disabled-sched"]  # 前回はなかった行
        p = os.path.join(self.tmp.name, "prev.csv")
        write(p, [header] + body, encoding="cp932")

        items, data = judged("--decisions", p)
        active = items[("job_template", "active")]
        self.assertEqual((active["decision"], active["decision_reason"], active["decided_by"]), ("移行", "毎日使う", "山田"))
        never = items[("job_template", "never")]
        self.assertEqual(never["decision"], "移行しない")
        self.assertIn("名前が変わった", never["change_note"])
        self.assertIn("提案が変わった", items[("job_template", "sched-only")]["change_note"])
        self.assertEqual(items[("job_template", "disabled-sched")]["change_note"], "新規")
        self.assertEqual(items[("project", "main-proj")]["decision"], "自動")
        jt = {r["resource_label"]: r for r in data["summary"]}["ジョブテンプレート"]
        self.assertEqual((jt["decided"], jt["undecided"]), (2, 5))

    def test_previous_sheet_with_errors_stops(self):
        p = os.path.join(self.tmp.name, "bad.csv")
        write(p, [["resource_type", "id", "decision"], ["job_template", "10", "maybe"]])
        code, _, err = run_report("--decisions", p)
        self.assertEqual(code, 2)
        self.assertIn("2 行目", err)


if __name__ == "__main__":
    unittest.main()
