"""aapstats report: 判断シートを出す（R5-5、R5-6、R12-1〜R12-4）。

判断シートは、移行するかどうかを人が判断するための一覧。ツールは判断の材料と提案を出すだけで、
判断の列は人が書く。判定（提案）の考え方は report.py を参照。

出力:
- table: 判断の条件、サマリー、種類ごとの一覧（提案と判断のしかた）
- csv  : 判断シート。Excel で開き、「判断」「判断の理由」「判断者」の列に書き込む
- json : {"conditions": [...], "summary": [...], "items": [...]}

--decisions 前回の判断シート で、前回までの判断を引き継ぐ（R12-4）。
"""

import logging
from datetime import datetime, timezone

from .. import filters
from ..decisions import AUTO, DECISION_LABEL, read_sheets
from ..errors import ConfigError
from ..report import CODE, PREFETCH, TYPE_LABEL, TYPE_ORDER, Judge, select_by_of, summary
from ..resources import Context

log = logging.getLogger("aapstats")

# 判断シート（CSV）の列。判断の列を名前の近くに置き、Excel で探さずに書き込めるようにする
SHEET_COLUMNS = [
    "resource_type",
    "resource_label",
    "id",
    "name",
    "organization",
    "decision_mode",
    "decision",
    "decision_reason",
    "decided_by",
    "suggestion",
    "suggestion_reason",
    "used_by",
    "change_note",
    # 判断の材料
    "last_job_run",
    "run_count",
    "success_rate",
    "enabled_schedules",
    "used_in_workflows",
    "project",
    "playbook",
    "inventory",
    "roles",
    "auth_type",
    "enabled",
    "server_uri",
    "map_count",
    "description",
    "created_by",
    "modified_by",
    "suggestion_code",
]
JSON_COLUMNS = SHEET_COLUMNS[:1] + ["decision_mode_code"] + SHEET_COLUMNS[1:]
TABLE_COLUMNS = ["id", "name", "organization", "decision_mode", "decision", "suggestion", "suggestion_reason"]
SUMMARY_COLUMNS = ["resource_label", "count", "human", "auto", "migrate", "review", "unneeded", "decided", "undecided"]


def merge_previous(items, sheet):
    """前回の判断シートの判断を、ID で引き継ぐ（R12-4）。変化があった行には印を付ける。"""
    seen = set()
    for i in items:
        key = (i["resource_type"], i["id"])
        prev = sheet.get(*key)
        if prev is None:
            if sheet.entries:
                i["change_note"] = "新規"
            continue
        seen.add(key)
        notes = []
        if prev.name and i["name"] and prev.name != i["name"]:
            notes.append(f"名前が変わった（前回: {prev.name}）")
        if prev.suggestion_code and prev.suggestion_code != i["suggestion_code"]:
            before = {v: k for k, v in CODE.items()}.get(prev.suggestion_code)
            from ..report import LABEL

            notes.append(f"提案が変わった（前回: {LABEL.get(before, prev.suggestion_code)}）")
        if i["decision_mode_code"] == "human":
            if prev.decision and prev.decision != AUTO:
                i["decision"] = DECISION_LABEL[prev.decision]
                i["decision_reason"] = prev.decision_reason
                i["decided_by"] = prev.decided_by
            elif prev.decision == AUTO:
                notes.append("人が判断する行になった（どこからも使われなくなった、またはワークフローから呼ばれなくなった）")
        else:
            if prev.decision and prev.decision != AUTO:
                # 自動の行に人が判断を書いていた場合は、その判断を残す（plan で矛盾がないかを確かめる）
                i["decision"] = DECISION_LABEL[prev.decision]
                i["decision_reason"] = prev.decision_reason
                i["decided_by"] = prev.decided_by
                notes.append("自動で含める行に、人の判断が書かれている")
        i["change_note"] = "、".join(notes)
    gone = [e for k, e in sheet.entries.items() if k not in seen]
    if gone:
        log.warning(
            "前回の判断シートにあった %d 件が、AAP に見つかりません（削除された可能性があります）: %s",
            len(gone),
            "、".join(f"{TYPE_LABEL[e.resource_type]} {e.name}（ID {e.id}）" for e in gone[:10]) + (" ほか" if len(gone) > 10 else ""),
        )


def run(client, args, renderer):
    days = client.settings.unused_days
    if days < 1:
        raise ConfigError("--unused-days には 1 以上を指定してください")
    only = None
    if args.only:
        only = {c.strip() for c in args.only.split(",") if c.strip()}
        bad = only - set(CODE.values())
        if bad:
            raise ConfigError(f"--only に指定できるのは {', '.join(CODE.values())} です（指定値: {', '.join(sorted(bad))}）")
    types = None
    if args.resource:
        types = {t.strip() for t in args.resource.split(",") if t.strip()}
        bad = types - set(TYPE_ORDER)
        if bad:
            raise ConfigError(f"--resource に指定できるのは {', '.join(TYPE_ORDER)} です（指定値: {', '.join(sorted(bad))}）")

    previous = None
    if args.decisions:
        previous = read_sheets(args.decisions, TYPE_LABEL)
        if previous.problems:
            for p in previous.problems:
                log.error("%s の %d 行目: %s", p.file, p.line, p.message)
            raise ConfigError("前回の判断シートに誤りがあります。上の行を直してから、もう一度実行してください")

    now = datetime.now(timezone.utc)
    ctx = Context(client)
    names = PREFETCH + (["role_team_assignments", "gateway_teams", "authenticator_maps"] if client.layout.supports("role_team_assignments") else [])
    ctx.prefetch(names)

    hist = filters.history_days(client, "job_templates", now)
    if hist is not None and hist < days:
        log.warning(
            "残っているジョブ履歴は %d 日分で、判定の %d 日に足りません。実行の有無はテンプレートの最終実行日時"
            "（last_job_run）で判定しますが、「すべて失敗」の判定と実行回数は、残っている %d 日分だけで数えます",
            hist,
            days,
            hist,
        )

    select_by = args.select_by or (select_by_of(previous) if previous is not None else "each")
    if previous is not None and not args.select_by and select_by == "template":
        log.info("前回の判断シートに合わせて、テンプレート単位で選ぶ判断シートを出します（1 つずつ選ぶときは --select-by each）")
    items = Judge(ctx, days, now, check_failures=not args.no_failure_check, select_by=select_by).run()
    if previous is not None:
        merge_previous(items, previous)
    summ = summary(items)  # サマリーは絞り込み前の全体で出す
    if types:
        items = [i for i in items if i["resource_type"] in types]
    if only:
        items = [i for i in items if i["suggestion_code"] in only]

    cond = [
        {"item": "host", "value": client.settings.host},
        {"item": "unused_days", "value": days},
        {"item": "judged_at", "value": now.strftime("%Y-%m-%dT%H:%M:%SZ")},
        {"item": "history_days", "value": hist},
        {"item": "failure_check", "value": not args.no_failure_check},
        {"item": "previous_sheets", "value": ", ".join(args.decisions) if args.decisions else "なし"},
        {"item": "select_by", "value": SELECT_BY_LABEL[select_by]},
    ]

    if renderer.fmt == "json":
        import json

        json.dump(
            {"conditions": cond, "summary": summ, "items": [{c: i.get(c) for c in JSON_COLUMNS} for i in items]},
            renderer.out,
            ensure_ascii=False,
            indent=2,
            default=str,
        )
        renderer.out.write("\n")
    elif renderer.fmt == "csv":
        renderer.rows(items, SHEET_COLUMNS)
    else:
        sections = [
            ("conditions", "■ 判断の条件", cond, ["item", "value"]),
            ("summary", "■ サマリー", summ, SUMMARY_COLUMNS),
        ]
        for rtype in TYPE_ORDER:
            sub = [i for i in items if i["resource_type"] == rtype]
            if sub:
                cols = TABLE_COLUMNS + (["last_job_run"] if rtype in ("job_template", "workflow_job_template") else [])
                sections.append((rtype, f"■ {TYPE_LABEL[rtype]}", sub, cols))
        renderer.document(sections)
        log.info("判断を書き込むときは、--format csv で判断シートを出してください")
    log.info("リソース: %d 件（API リクエスト数 %d）", len(items), client.request_count)
    return 0


SELECT_BY_LABEL = {"each": "1 つずつ選ぶ", "template": "テンプレート単位で選ぶ"}


def add_arguments(parser):
    parser.add_argument(
        "--select-by",
        choices=["each", "template"],
        help="選び方。each: テンプレートを 1 つずつ判断する（既定）。template: ワークフローから呼ばれるテンプレートは「自動」にし、"
        "呼び出し元のワークフローを移行すれば一緒に移行する。--decisions を付けて省いたときは、前回の判断シートに合わせる",
    )
    parser.add_argument("--unused-days", type=int, metavar="N", help="この日数より前に最後に実行されたテンプレートを未使用とみなす（既定: 90。設定ファイルの unused_days でも指定可）")
    parser.add_argument("--no-failure-check", action="store_true", help="「直近の実行がすべて失敗」の判定と実行回数の集計をしない（テンプレートごとの API の問い合わせを省く）")
    parser.add_argument("--only", metavar="CODES", help="出す行を、ツールの提案でカンマ区切りで絞る: migrate, review, unneeded, none")
    parser.add_argument("--resource", metavar="TYPES", help="出すリソースの種類をカンマ区切りで指定する: " + ", ".join(TYPE_ORDER))
    parser.add_argument(
        "--decisions",
        action="append",
        metavar="CSV",
        help="前回の判断シート。判断・判断の理由・判断者を ID で引き継ぐ（複数指定可）",
    )
