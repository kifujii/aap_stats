"""aapstats plan: 判断シートを取り込み、移行計画を確かめる（R12-5）。

人の判断を取り込み、移行するリソースの一覧と、それぞれを移行する理由を出す。
判断の漏れ、書き方の誤り、矛盾があれば一覧で知らせ、終了コード 3 で終わる。
export は、この計画に問題がないときだけ書き出す。

出力:
- table: 判断の取り込み結果のサマリー、問題の一覧、移行するリソースの一覧
- csv  : 移行するリソースの一覧と問題の一覧（section 列で区別）
- json : {"summary": [...], "problems": [...], "resources": [...], "skipped": [...], "modifications": [...]}

--modifications で修正シート（R12-8）を指定すると、修正したあとの状態で確かめ、修正の一覧も出す。
"""

import logging

from ..decisions import read_sheets
from ..errors import EXIT_DECISIONS, EXIT_OK, ConfigError
from ..plan import KIND_LABEL, KIND_ORDER, LEVEL_LABEL, compute, reason_text
from ..report import TYPE_LABEL

log = logging.getLogger("aapstats")

RESOURCE_COLUMNS = ["kind_label", "id", "name", "reason"]
PROBLEM_COLUMNS = ["level", "kind_label", "id", "name", "message", "where"]
MODIFICATION_COLUMNS = ["kind_label", "id", "name", "change", "modification_reason", "modified_by_person", "migrated"]
SUMMARY_COLUMNS = ["kind_label", "migrate_total", "migrate_by_human", "migrate_by_dependency", "skipped", "unused_auto"]


def build_rows(plan):
    resources = []
    for (kind, oid), inc in sorted(plan.included.items(), key=lambda kv: (KIND_ORDER.index(kv[0][0]) if kv[0][0] in KIND_ORDER else 99, kv[1].name or "")):
        reason = reason_text(inc)
        if oid < 0:  # 修正シートで指定した、移行元にない組織（ID はない）
            oid, reason = None, f"移行元になく、修正シートで指定したため新しく作る。{reason}"
        resources.append({"kind": kind, "kind_label": KIND_LABEL.get(kind, kind), "id": oid, "name": inc.name, "by_human": inc.by_human, "reason": reason})
    problems = [
        {
            "level": LEVEL_LABEL[p.level],
            "level_code": p.level,
            "kind": p.resource_type,
            "kind_label": KIND_LABEL.get(p.resource_type, p.resource_type or ""),
            "id": p.id,
            "name": p.name,
            "message": p.message,
            "where": p.where,
        }
        # 判断シートを上から直していけるよう、エラーを先に、判断シートの行の順に並べる
        for p in sorted(plan.problems, key=lambda p: (p.level != "error", p.file == "", p.file, p.line, KIND_ORDER.index(p.resource_type) if p.resource_type in KIND_ORDER else 99, p.name or ""))
    ]
    summary = []
    for kind in KIND_ORDER:
        inc = [r for r in resources if r["kind"] == kind]
        skipped = [s for s in plan.skipped if s["resource_type"] == kind]
        unused = [u for u in plan.unused_auto if u["resource_type"] == kind]
        if not (inc or skipped or unused):
            continue
        summary.append(
            {
                "kind_label": KIND_LABEL[kind],
                "migrate_total": len(inc),
                "migrate_by_human": sum(1 for r in inc if r["by_human"]),
                "migrate_by_dependency": sum(1 for r in inc if not r["by_human"]),
                "skipped": len(skipped),
                "unused_auto": len(unused),
            }
        )
    skipped = [
        {"kind_label": TYPE_LABEL.get(s["resource_type"], s["resource_type"]), "id": s["id"], "name": s["name"], "reason": s.get("decision_reason", ""), "decided_by": s.get("decided_by", "")}
        for s in plan.skipped
    ]
    return summary, problems, resources, skipped


def modification_rows(plan):
    from ..modifications import describe

    res = plan.modifications
    if res is None:
        return []
    return [
        {
            "kind": m.kind,
            "kind_label": KIND_LABEL.get(m.kind, m.kind),
            "id": m.id,
            "name": m.resource_name,
            "field": m.field,
            "before": m.before,
            "after": m.value,
            "change": describe(m),
            "modification_reason": m.reason,
            "modified_by_person": m.modified_by,
            "migrated": (m.kind, m.id) in plan.included,
        }
        for m in res.applied
    ]


def yes_no(rows):
    """画面の表では、「移行する」を「はい / いいえ」で出す（JSON は true / false のまま）。"""
    return [{**r, "migrated": "はい" if r["migrated"] else "いいえ"} for r in rows]


def run(client, args, renderer):
    if getattr(args, "modification_template", None) and args.modifications:
        raise ConfigError("--modification-template と --modifications は一緒に指定できません。ひな形は、修正を当てる前の値で作るためです")
    sheet = read_sheets(args.decisions, TYPE_LABEL)
    plan = compute(client, sheet, client.settings.unused_days, modifications=args.modifications, allow_custom_roles=args.allow_custom_roles)
    summary, problems, resources, skipped = build_rows(plan)
    mods = modification_rows(plan)
    if getattr(args, "annotate", None):
        from ..annotate import write

        n = write(plan, args.decisions, args.annotate)
        log.info("plan の結果を書き込んだ判断シートを保存しました: %s（%d 行。「確認の結果」の列で絞り込むと、直す行が分かります）", args.annotate, n)
    if getattr(args, "modification_template", None):
        from ..annotate import _read_raw
        from ..modifications import write_template

        _, enc = _read_raw(args.decisions[0])  # 判断シートと同じ文字コードで出す（Excel で開くため）
        n = write_template(plan.ctx, set(plan.included), args.modification_template, encoding=enc)
        log.info(
            "修正シートのひな形を保存しました: %s（%d 行）。直したい行の「直したあとの値」だけを書き換えてください。値を変えなかった行は修正として扱いません",
            args.modification_template,
            n,
        )
        if plan.errors:
            log.warning("問題が残っているため、ひな形にない移行するリソースがあるかもしれません。問題を直したあとで、もう一度ひな形を出すことを勧めます")

    if renderer.fmt == "json":
        import json

        json.dump({"summary": summary, "problems": problems, "resources": resources, "skipped": skipped, "modifications": mods}, renderer.out, ensure_ascii=False, indent=2, default=str)
        renderer.out.write("\n")
    else:
        sections = [("summary", "■ サマリー", summary, SUMMARY_COLUMNS)]
        if problems:
            sections.append(("problems", f"■ 問題（エラー {len(plan.errors)} 件、警告 {len(problems) - len(plan.errors)} 件）", problems, PROBLEM_COLUMNS))
        if plan.modifications is not None:
            new_orgs = plan.modifications.new_orgs
            title = f"■ 修正（{len(mods)} 件）" + (f"。移行元にないため新しく作る組織: {', '.join(new_orgs)}" if new_orgs else "")
            sections.append(("modifications", title, yes_no(mods), MODIFICATION_COLUMNS))
        sections.append(("resources", f"■ 移行するリソース（{len(resources)} 件）", resources, RESOURCE_COLUMNS))
        renderer.document(sections)

    if plan.errors:
        log.error("%sに問題が %d 件あります。直してから、もう一度 plan を実行してください（export はこの状態では書き出しません）", "判断シートか修正シート" if plan.modifications is not None else "判断シート", len(plan.errors))
        return EXIT_DECISIONS
    log.info("問題はありません。移行するリソースは %d 件です。この内容で export できます", len(resources))
    return EXIT_OK


def add_arguments(parser):
    parser.add_argument(
        "--allow-custom-roles",
        action="store_true",
        help="チームのロールで使うカスタムロールを、移行先で同じ名前で作ったときに付ける。カスタムロールのエラーを警告にする（カスタムロールは移行しない）",
    )
    parser.add_argument("--decisions", action="append", required=True, metavar="CSV", help="判断を書き込んだ判断シート（複数指定可）")
    parser.add_argument(
        "--modifications",
        action="append",
        metavar="CSV",
        help="移行するときに名前・組織・設定を直す修正シート（複数指定可）。修正したあとの状態で確かめる",
    )
    parser.add_argument(
        "--modification-template",
        metavar="CSV",
        help="移行するリソースの修正シートのひな形を書き出す。名前・組織・説明と主な設定を 1 行に 1 項目で、今の値を入れて出す",
    )
    parser.add_argument(
        "--annotate",
        metavar="CSV",
        help="判断シートの各行の先頭に plan の結果（確認の結果、問題の内容、plan での扱い、移行する理由）を足した CSV を書き出す。"
        "この CSV に判断を書き直して、そのまま次の plan の --decisions に指定できる",
    )
