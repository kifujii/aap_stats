"""plan（R12-5）の単体テスト。"""

import csv
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from aapstats import cli

from .test_p1 import make_client
from .test_p6 import routes, run_report

# 人が判断する行の判断（名前 → 判断）。書かれていない行は「移行」にする
SKIPS = {"never", "dead-wf", "nested-dead", "in-dead-wf", "disabled-sched", "unused-inv", "never-ee", "dead-cred", "empty-team", "dead-team", "Local Database Authenticator"}


def make_sheet(path, overrides=None, drop=()):
    code, out, err = run_report("--format", "csv", "--lang", "ja")
    assert code == 0, err
    rows = list(csv.reader(io.StringIO(out.lstrip("﻿"))))
    c = {h: i for i, h in enumerate(rows[0])}
    body = []
    for r in rows[1:]:
        name = r[c["名前"]]
        if name in drop:
            continue
        if r[c["判断のしかた"]] == "人が判断":
            r[c["判断"]] = "移行しない" if name in SKIPS else "移行"
            r[c["判断者"]] = "山田"
        if overrides and name in overrides:
            r[c["判断"]] = overrides[name]
        body.append(r)
    with open(path, "w", encoding="cp932", newline="") as f:
        csv.writer(f).writerows([rows[0]] + body)
    return rows[0], body


def run_plan(*sheets):
    c, _ = make_client(routes())
    out, err = io.StringIO(), io.StringIO()
    argv = ["plan", "--format", "json"]
    for s in sheets:
        argv += ["--decisions", s]
    with mock.patch("aapstats.cli.load_settings", return_value=c.settings), mock.patch("aapstats.client.AapClient", return_value=c), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
        code = cli.main(argv)
    return code, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()


class TestPlan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def path(self, name="sheet.csv"):
        return os.path.join(self.tmp.name, name)

    def included(self, data):
        return {(r["kind"], r["name"]): r for r in data["resources"]}

    def test_ok_plan_includes_dependencies(self):
        make_sheet(self.path())
        code, data, err = run_plan(self.path())
        self.assertEqual(code, 0, err)
        self.assertEqual([p for p in data["problems"] if p["level_code"] == "error"], [])
        inc = self.included(data)
        self.assertTrue(inc[("job_template", "active")]["by_human"])
        self.assertIn("人が移行と判断", inc[("job_template", "active")]["reason"])
        for key in [("project", "main-proj"), ("inventory", "inv"), ("inventory_source", "src"), ("project", "src-proj"), ("credential", "src-cred"), ("credential", "scm-main"), ("credential", "ssh"), ("organization", "Org1"), ("schedule", "nightly")]:
            self.assertIn(key, inc)
            self.assertFalse(inc[key]["by_human"])
        self.assertIn("移行する active、in-live-wf、sched-only が使う", inc[("project", "main-proj")]["reason"])
        # 人が移行しないと判断したものと、それだけが使うものは含めない
        for key in [("job_template", "never"), ("credential", "dead-cred"), ("execution_environment", "never-ee"), ("credential_type", "my-type")]:
            self.assertNotIn(key, inc)

    def test_undecided_and_hold_are_errors(self):
        make_sheet(self.path(), overrides={"active": "", "sched-only": "保留"})
        code, data, _ = run_plan(self.path())
        self.assertEqual(code, 3)
        msgs = {(p["name"], p["message"]) for p in data["problems"]}
        self.assertIn(("active", "まだ判断していない"), msgs)
        self.assertIn(("sched-only", "保留のまま"), msgs)
        self.assertTrue(all(p["where"] for p in data["problems"] if p["name"] in ("active", "sched-only")))

    def test_missing_row_is_undecided(self):
        make_sheet(self.path(), drop={"patch-x", "in-live-wf"})
        code, data, _ = run_plan(self.path())
        self.assertEqual(code, 3)
        self.assertIn(("in-live-wf", "まだ判断していない"), {(p["name"], p["message"]) for p in data["problems"]})

    def test_contradiction_with_workflow(self):
        make_sheet(self.path(), overrides={"in-live-wf": "移行しない"})
        code, data, _ = run_plan(self.path())
        self.assertEqual(code, 3)
        p = next(p for p in data["problems"] if p["name"] == "in-live-wf")
        self.assertIn("live-wf", p["message"])
        self.assertNotIn(("job_template", "in-live-wf"), self.included(data))

    def test_contradiction_with_auto_resource(self):
        # 自動の行に人が「移行しない」と書いたが、移行するテンプレートが使っている
        make_sheet(self.path(), overrides={"main-proj": "移行しない"})
        code, data, _ = run_plan(self.path())
        self.assertEqual(code, 3)
        self.assertIn("active", next(p for p in data["problems"] if p["name"] == "main-proj")["message"])

    def test_team_role_warning_and_org(self):
        make_sheet(self.path(), overrides={"dead-team": "移行"})
        code, data, _ = run_plan(self.path())
        self.assertEqual(code, 0)  # 警告だけなら止めない
        w = [p for p in data["problems"] if p["level_code"] == "warning" and p["name"] == "dead-team"]
        self.assertTrue(w and "never" in w[0]["message"])

    def test_unknown_row_and_name_mismatch(self):
        header, body = make_sheet(self.path())
        c = {h: i for i, h in enumerate(header)}
        extra = list(body[0])
        extra[c["ID"]] = "9999"
        body[1][c["名前"]] = "renamed-in-sheet"
        with open(self.path(), "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows([header] + body + [extra])
        code, data, _ = run_plan(self.path())
        self.assertEqual(code, 3)
        msgs = [p["message"] for p in data["problems"]]
        self.assertTrue(any("AAP に見つからない" in m for m in msgs))
        self.assertTrue(any("名前（renamed-in-sheet）" in m for m in msgs))

    def test_sheet_format_error_stops(self):
        with open(self.path(), "w", encoding="utf-8") as f:
            f.write("resource_type,id,decision\njob_template,10,maybe\n")
        code, data, _ = run_plan(self.path())
        self.assertEqual(code, 3)
        self.assertIn("2 行目", data["problems"][0]["where"])


if __name__ == "__main__":
    unittest.main()


def run_plan_annotate(out_path, *sheets):
    c, _ = make_client(routes())
    out, err = io.StringIO(), io.StringIO()
    argv = ["plan", "--annotate", out_path]
    for s in sheets:
        argv += ["--decisions", s]
    with mock.patch("aapstats.cli.load_settings", return_value=c.settings), mock.patch("aapstats.client.AapClient", return_value=c), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
        code = cli.main(argv)
    return code, err.getvalue()


def read_csv(path, encoding):
    with open(path, encoding=encoding, newline="") as f:
        rows = list(csv.reader(f))
    head = rows[0]
    return head, [dict(zip(head, r)) for r in rows[1:]]


class TestAnnotate(unittest.TestCase):
    """plan --annotate（判断シートに plan の結果を書き込む）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def by_name(self, rows):
        return {(r["リソースの種類"], r["名前"]): r for r in rows}

    def test_annotate_marks_rows_and_keeps_encoding(self):
        make_sheet(self.path("sheet.csv"), overrides={"active": "", "in-live-wf": "移行しない"})  # cp932 で保存される
        code, err = run_plan_annotate(self.path("out.csv"), self.path("sheet.csv"))
        self.assertEqual(code, 3, err)
        head, rows = read_csv(self.path("out.csv"), "cp932")  # 元の判断シートと同じ文字コード
        self.assertEqual(head[:4], ["確認の結果", "問題の内容", "plan での扱い", "移行する理由"])
        self.assertIn("判断", head)  # 元の列は残す
        r = self.by_name(rows)
        self.assertEqual(r[("ジョブテンプレート", "active")]["確認の結果"], "エラー")
        self.assertIn("まだ判断していない", r[("ジョブテンプレート", "active")]["問題の内容"])
        self.assertEqual(r[("ジョブテンプレート", "active")]["plan での扱い"], "未判断")
        self.assertIn("live-wf", r[("ジョブテンプレート", "in-live-wf")]["問題の内容"])
        ok = r[("ジョブテンプレート", "sched-only")]
        self.assertEqual((ok["確認の結果"], ok["plan での扱い"]), ("OK", "移行する（人が判断）"))
        self.assertEqual(r[("プロジェクト", "main-proj")]["plan での扱い"], "移行する（依存で含める）")
        self.assertIn("が使う", r[("プロジェクト", "main-proj")]["移行する理由"])
        self.assertEqual(r[("ジョブテンプレート", "never")]["plan での扱い"], "移行しない（人が判断）")
        # 判断シートにないが、依存で含めるリソースは末尾に足す
        self.assertEqual(r[("スケジュール", "nightly")]["plan での扱い"], "移行する（依存で含める）")
        self.assertEqual(r[("組織", "Org1")]["plan での扱い"], "移行する（依存で含める）")
        self.assertNotIn(("インベントリソース", "src"), r)  # src を使う active が未判断のため、まだ含まれない

    def test_annotated_sheet_can_be_used_as_next_input(self):
        """出した CSV に判断を書き直して、そのまま次の plan に使える。足した列は入れ替わり、増えない。"""
        make_sheet(self.path("sheet.csv"), overrides={"active": ""})
        run_plan_annotate(self.path("round1.csv"), self.path("sheet.csv"))
        head, rows = read_csv(self.path("round1.csv"), "cp932")
        for r in rows:
            if r["名前"] == "active":
                r["判断"] = "移行"
        with open(self.path("round1.csv"), "w", encoding="cp932", newline="") as f:
            w = csv.writer(f)
            w.writerow(head)
            w.writerows([[r[h] for h in head] for r in rows])
        code, err = run_plan_annotate(self.path("round2.csv"), self.path("round1.csv"))
        self.assertEqual(code, 0, err)
        head2, rows2 = read_csv(self.path("round2.csv"), "cp932")
        self.assertEqual(head2.count("確認の結果"), 1)
        keys = [(r["リソースの種類"], r["名前"]) for r in rows2]
        self.assertEqual(len(keys), len(set(keys)))  # 前回足した行（依存で含めるもの）が重複しない
        self.assertIn(("インベントリソース", "src"), keys)  # active を移行にしたので、src が依存で含まれる
        self.assertTrue(all(r["確認の結果"] == "OK" for r in rows2))
        self.assertEqual(self.by_name(rows2)[("ジョブテンプレート", "active")]["plan での扱い"], "移行する（人が判断）")

    def test_multiple_sheets_add_source_columns(self):
        header, body = make_sheet(self.path("all.csv"))
        c = {h: i for i, h in enumerate(header)}
        a = [r for r in body if r[c["リソースの種類"]] == "ジョブテンプレート"]
        b = [r for r in body if r[c["リソースの種類"]] != "ジョブテンプレート"]
        for name, part in (("a.csv", a), ("b.csv", b)):
            with open(self.path(name), "w", encoding="utf-8-sig", newline="") as f:
                csv.writer(f).writerows([header] + part)
        code, err = run_plan_annotate(self.path("out.csv"), self.path("a.csv"), self.path("b.csv"))
        self.assertEqual(code, 0, err)
        head, rows = read_csv(self.path("out.csv"), "utf-8-sig")
        self.assertEqual(head[4:6], ["判断シートのファイル", "行"])
        r = self.by_name(rows)
        self.assertEqual(r[("ジョブテンプレート", "active")]["判断シートのファイル"], "a.csv")
        self.assertEqual(r[("プロジェクト", "main-proj")]["判断シートのファイル"], "b.csv")
        self.assertTrue(r[("プロジェクト", "main-proj")]["行"].isdigit())
