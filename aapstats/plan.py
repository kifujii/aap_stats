"""移行計画の計算（R12-5）。plan と export で共通に使う。

1. 判断シートを読み、書き方の誤りを集める（decisions.py）
2. report と同じ判定（Judge）で、行ごとの判断のしかた（人が判断 / 自動）を決める
3. 人が判断する行に、判断（移行 / 移行しない）が書かれているかを確かめる
4. 人が「移行」と判断したものを起点に、deps と同じたどり方（Graph）で、一緒に必要なリソースを集める
5. 「移行しない」と判断したのに、移行するものが使っている場合を矛盾として知らせる

問題は「エラー」（export を止める）と「警告」（止めないが確かめてほしい）に分ける。
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from .commands.deps import PREFETCH as DEPS_PREFETCH
from .commands.deps import Graph
from .decisions import AUTO, HOLD, MIGRATE, SKIP, Sheet
from .report import PREFETCH as REPORT_PREFETCH
from .report import TYPE_LABEL, Judge
from .resources import Context

log = logging.getLogger("aapstats")

ERROR, WARNING = "error", "warning"
LEVEL_LABEL = {ERROR: "エラー", WARNING: "警告"}

# 移行の一覧に出す種類（判断シートにない種類も、依存関係で含まれる）
KIND_LABEL = dict(TYPE_LABEL)
KIND_LABEL.update({"organization": "組織", "inventory_source": "インベントリソース", "schedule": "スケジュール", "approval": "承認ノード"})
KIND_ORDER = [
    "organization",
    "credential_type",
    "credential",
    "execution_environment",
    "project",
    "inventory",
    "inventory_source",
    "job_template",
    "workflow_job_template",
    "approval",
    "schedule",
    "team",
    "authenticator",
]


@dataclass
class Problem:
    level: str
    message: str
    resource_type: Optional[str] = None
    id: Optional[int] = None
    name: Optional[str] = None
    where: str = ""  # 判断シートのファイルと行
    file: str = ""
    line: int = 0


@dataclass
class Included:
    kind: str
    id: int
    name: str
    by_human: bool = False
    decided_by: str = ""
    decision_reason: str = ""
    required_by: set = field(default_factory=set)


@dataclass
class Plan:
    included: Dict[Tuple[str, int], Included] = field(default_factory=dict)
    skipped: List[dict] = field(default_factory=list)  # 人が「移行しない」と判断したもの
    unused_auto: List[dict] = field(default_factory=list)  # 自動の行のうち、移行するものが使わないため含めないもの
    problems: List[Problem] = field(default_factory=list)
    items: List[dict] = field(default_factory=list)  # 判定の行（report と同じ）
    ctx: Optional[Context] = None
    graph: Optional[Graph] = None

    @property
    def errors(self):
        return [p for p in self.problems if p.level == ERROR]

    def add(self, level, message, rtype=None, oid=None, name=None, entry=None):
        where = f"{entry.file} の {entry.line} 行目" if entry is not None and entry.file else ""
        file, line = (entry.file, entry.line) if entry is not None and entry.file else ("", 0)
        self.problems.append(Problem(level, message, rtype, oid, name, where, file, line))


def prefetch_names(client):
    names = list(dict.fromkeys(DEPS_PREFETCH + REPORT_PREFETCH))
    if client.layout.supports("role_team_assignments"):
        names += ["role_team_assignments", "gateway_teams", "authenticator_maps"]
    return names


def compute(client, sheet: Sheet, unused_days=90) -> Plan:
    plan = Plan()
    for p in sheet.problems:
        plan.problems.append(Problem(ERROR, p.message, where=f"{p.file} の {p.line} 行目", file=p.file, line=p.line))

    ctx = Context(client)
    ctx.prefetch(prefetch_names(client))
    plan.ctx = ctx
    # 判断のしかたを report と同じ判定で決める。提案は使わないので、実行回数の問い合わせは省く
    items = Judge(ctx, unused_days, datetime.now(timezone.utc), check_failures=False).run()
    plan.items = items
    by_key = {(i["resource_type"], i["id"]): i for i in items}

    # --- 判断シートの行と AAP のリソースを突き合わせる
    for key, e in sheet.entries.items():
        item = by_key.get(key)
        if item is None:
            plan.add(ERROR, "判断シートにあるが、AAP に見つからない（削除された可能性がある）", e.resource_type, e.id, e.name, e)
            continue
        if e.name and item["name"] != e.name:
            plan.add(WARNING, f"判断シートの名前（{e.name}）と AAP の名前が違う。ID で対応づけた", e.resource_type, e.id, item["name"], e)

    # --- 人が判断する行の判断を確かめる
    seeds = []
    for item in items:
        key = (item["resource_type"], item["id"])
        e = sheet.entries.get(key)
        decision = e.decision if e else None
        if item["decision_mode_code"] == "human":
            if decision in (None, AUTO):
                plan.add(ERROR, "まだ判断していない", item["resource_type"], item["id"], item["name"], e)
            elif decision == HOLD:
                plan.add(ERROR, "保留のまま", item["resource_type"], item["id"], item["name"], e)
        if decision == MIGRATE:
            seeds.append((item, e))
        elif decision == SKIP:
            plan.skipped.append({**item, "decision_reason": e.decision_reason, "decided_by": e.decided_by})

    # --- 移行と判断したものを起点に、一緒に必要なリソースを集める
    g = Graph(ctx)
    plan.graph = g
    human_included = {}
    for item, e in seeds:
        rtype, oid = item["resource_type"], item["id"]
        human_included[(rtype, oid)] = e
        if rtype == "job_template":
            g.job_template(oid)
        elif rtype == "workflow_job_template":
            g.workflow(oid)
        elif rtype == "project":
            g.project(oid, None)
        elif rtype == "inventory":
            g.inventory(oid, None)
        elif rtype == "credential":
            g.credential(oid, None)
        elif rtype == "execution_environment":
            g.ee(oid, None)
        elif rtype == "credential_type":
            g.node("credential_type", oid, item["name"])
        # チームと Authentication Method は、ほかのリソースを連れてこない（下で個別に確かめる）

    managed = _managed_keys(ctx)
    for (kind, oid), f in g.flat.items():
        if (kind, oid) in managed:
            continue  # 組み込みのリソースは移行先にも最初からある
        if str(f.get("name", "")).startswith("（ID "):
            parents = "、".join(sorted(f["required_by"])) or "不明"
            plan.add(ERROR, f"移行する {parents} が使っているが、AAP に見つからない（削除済みか、権限がない）", kind, oid, None)
            continue
        plan.included[(kind, oid)] = Included(kind, oid, f["name"], required_by=set(f["required_by"]))
    for (rtype, oid), e in human_included.items():
        inc = plan.included.get((rtype, oid))
        item = by_key[(rtype, oid)]
        if inc is None:
            inc = plan.included[(rtype, oid)] = Included(rtype, oid, item["name"])
        inc.by_human = True
        inc.decided_by = e.decided_by
        inc.decision_reason = e.decision_reason
        if rtype in ("team", "authenticator"):
            _include_org(plan, ctx, rtype, item)

    # --- 矛盾: 移行しないと判断したのに、移行するものが使っている
    for s in plan.skipped:
        inc = plan.included.get((s["resource_type"], s["id"]))
        if inc is not None and inc.required_by:
            plan.add(
                ERROR,
                f"「移行しない」と判断したが、移行する {'、'.join(sorted(inc.required_by))} が使っている。"
                "このリソースを移行するか、使っている側を移行しないかを決めてください",
                s["resource_type"],
                s["id"],
                s["name"],
                sheet.entries.get((s["resource_type"], s["id"])),
            )
            del plan.included[(s["resource_type"], s["id"])]

    # --- 自動の行のうち、移行するものが使わないため含めないもの
    for item in items:
        if item["decision_mode_code"] == "auto" and (item["resource_type"], item["id"]) not in plan.included:
            e = sheet.entries.get((item["resource_type"], item["id"]))
            if not (e and e.decision == SKIP):
                plan.unused_auto.append(item)

    _check_teams(plan, ctx)
    _check_authenticator_maps(plan, ctx)
    return plan


def _managed_keys(ctx):
    keys = set()
    for name, kind in (("execution_environments", "execution_environment"), ("credentials", "credential")):
        for x in ctx.items(name):
            if x.get("managed"):
                keys.add((kind, x["id"]))
    return keys


def _include_org(plan, ctx, rtype, item):
    oid = item.get("organization_id") or None
    if oid is None:
        # 判定の行には組織の ID がないため、元のリソースから引く
        src = {"team": "teams"}.get(rtype)
        if src:
            raw = next((t for t in ctx.items(src) if t["id"] == item["id"]), {})
            oid = raw.get("organization")
    if oid:
        org = next((o for o in ctx.items("organizations") if o["id"] == oid), None)
        if org:
            inc = plan.included.setdefault(("organization", oid), Included("organization", oid, org["name"]))
            inc.required_by.add(item["name"])


ROLE_KIND = {
    "jobtemplate": "job_template",
    "job_template": "job_template",
    "workflowjobtemplate": "workflow_job_template",
    "workflow_job_template": "workflow_job_template",
    "project": "project",
    "inventory": "inventory",
    "credential": "credential",
    "executionenvironment": "execution_environment",
    "execution_environment": "execution_environment",
    "organization": "organization",
}


def _check_teams(plan, ctx):
    """移行するチームのロールのうち、対象が移行されないものを警告する（移行先では付与されない）。"""
    teams = [inc for (kind, _), inc in plan.included.items() if kind == "team"]
    if not teams:
        return
    from .errors import PermissionDenied
    from .resources_extra import _prep_team

    try:
        roles = _prep_team(ctx)["roles"]
    except PermissionDenied:
        plan.add(WARNING, "チームのロールを読む権限がないため、ロールの対象を確かめられない")
        return
    for inc in teams:
        for r in roles.get(inc.id, []):
            kind = ROLE_KIND.get(str(r.get("type") or "").replace(" ", "").lower())
            if kind is None or kind == "organization":
                continue
            if (kind, r.get("id")) not in plan.included:
                plan.add(
                    WARNING,
                    f"ロール「{r.get('role')}: {r.get('name') or r.get('id')}」の対象は移行しないため、移行先では付与されない",
                    "team",
                    inc.id,
                    inc.name,
                )


def _check_authenticator_maps(plan, ctx):
    """移行する Authentication Method のマッピングが、移行しないチームや組織を指していれば警告する。"""
    auths = {inc.id for (kind, _), inc in plan.included.items() if kind == "authenticator"}
    if not auths:
        return
    from .errors import PermissionDenied
    from .resources_extra import fetch_authenticator_maps

    try:
        maps = fetch_authenticator_maps(ctx)
    except PermissionDenied:
        plan.add(WARNING, "認証のマッピングを読む権限がないため、マッピングの対象を確かめられない")
        return
    teams = {inc.name for (kind, _), inc in plan.included.items() if kind == "team"}
    orgs = {inc.name for (kind, _), inc in plan.included.items() if kind == "organization"}
    for m in maps:
        if m.get("authenticator") not in auths:
            continue
        if m.get("map_type") == "team" and m.get("team") and m["team"] not in teams:
            plan.add(WARNING, f"マッピング「{m.get('name')}」が、移行しないチーム「{m['team']}」を指している", "authenticator", m.get("authenticator"), None)
        if m.get("map_type") in ("team", "organization") and m.get("organization") and m["organization"] not in orgs:
            plan.add(WARNING, f"マッピング「{m.get('name')}」が、移行しない組織「{m['organization']}」を指している", "authenticator", m.get("authenticator"), None)


def reason_text(inc: Included) -> str:
    parts = []
    if inc.by_human:
        who = f"（判断者: {inc.decided_by}）" if inc.decided_by else ""
        parts.append(f"人が移行と判断{who}" + (f": {inc.decision_reason}" if inc.decision_reason else ""))
    if inc.required_by:
        names = sorted(inc.required_by)
        shown = "、".join(names[:3]) + (f" ほか {len(names) - 3} 件" if len(names) > 3 else "")
        parts.append(f"移行する {shown} が使う")
    return "。".join(parts)

