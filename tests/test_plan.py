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
