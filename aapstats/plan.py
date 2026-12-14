"""移行計画の計算（R12-5）。plan と export で共通に使う。

1. 判断シートを読み、書き方の誤りを集める（decisions.py）
2. report と同じ判定（Judge）で、行ごとの判断のしかた（人が判断 / 自動）を決める
3. 人が判断する行に、判断（移行 / 移行しない）が書かれているかを確かめる
4. 人が「移行」と判断したものを起点に、deps と同じたどり方（Graph）で、一緒に必要なリソースを集める
5. 「移行しない」と判断したのに、移行するものが使っている場合を矛盾として知らせる

修正シート（R12-8）があれば、AAP から読んだ内容に修正を当ててから 2 以降を計算し、
修正したあとの状態で、移行先で作れない組み合わせ（組織の食い違い、名前の重複）を確かめる。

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
from .resources import Context, installer_keys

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
    modifications: Optional[object] = None
    select_by: str = "each"
    allow_custom_roles: bool = False  # 移行先でカスタムロールを作ったので、エラーを警告にする（R12-17）
    # 移行するものが使う、AAP がインストール時に作ったもの（R12-11、R12-12）。(種類, ID, 名前) → 使っているもの
    installer_refs: Dict[Tuple[str, int, str], List[str]] = field(default_factory=dict)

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
        names += ["role_team_assignments", "gateway_teams", "authenticator_maps", "role_definitions", "role_user_assignments", "users"]
    return names


def compute(client, sheet: Sheet, unused_days=90, modifications=None, allow_custom_roles=False) -> Plan:
    """modifications: 修正シートのパスの一覧（なければ None）。"""
    plan = Plan(allow_custom_roles=allow_custom_roles)
    for p in sheet.problems:
        plan.problems.append(Problem(ERROR, p.message, where=f"{p.file} の {p.line} 行目", file=p.file, line=p.line))

    ctx = Context(client)
    ctx.prefetch(prefetch_names(client))
    plan.ctx = ctx
    if modifications:
        _apply_modifications(plan, ctx, modifications)
    # 判断のしかたを report と同じ判定で決める。提案は使わないので、実行回数の問い合わせは省く
    # 選び方（R12-9）は、判断シートの「判断のしかた」から読み取る（report と同じ判定で、人が判断する行を決めるため）
    from .report import select_by_of

    plan.select_by = select_by_of(sheet)
    items = Judge(ctx, unused_days, datetime.now(timezone.utc), check_failures=False, select_by=plan.select_by).run()
    plan.items = items
    by_key = {(i["resource_type"], i["id"]): i for i in items}

    # --- 判断シートの行と AAP のリソースを突き合わせる
    from .resources_extra import local_authenticator_ids

    installer = installer_keys(ctx) | {("authenticator", i) for i in local_authenticator_ids(ctx)}
    for key, e in sheet.entries.items():
        item = by_key.get(key)
        if item is None and key in installer:
            # 前のバージョンの判断シートには行がある。移行先にもあるので書き出さない（R12-11、R12-12）
            if e.decision == MIGRATE:
                plan.add(WARNING, f"{INSTALLER_NOTE}。判断シートで「移行」としているが、書き出さない", e.resource_type, e.id, e.name, e)
            continue
        if item is None:
            plan.add(ERROR, "判断シートにあるが、AAP に見つからない（削除された可能性がある）", e.resource_type, e.id, e.name, e)
            continue
        renamed_from = {m.before for m in plan.modifications.applied if (m.kind, m.id) == key and m.field == "name"} if plan.modifications is not None else set()
        if e.name and item["name"] != e.name and e.name not in renamed_from:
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
            if (kind, oid) in g.installer and f["required_by"]:
                plan.installer_refs[(kind, oid, f["name"])] = sorted(f["required_by"])
            continue  # 組み込みのリソースは移行先にも最初からある
        if str(f.get("name", "")).startswith("（ID "):
            parents = "、".join(sorted(f["required_by"])) or "不明"
            plan.add(ERROR, f"移行する {parents} が使っているが、AAP に見つからない（削除済みか、権限がない）", kind, oid, None)
            continue
        plan.included[(kind, oid)] = Included(kind, oid, f["name"], required_by=set(f["required_by"]))
    for (kind, oid, name), users in sorted(plan.installer_refs.items()):
        plan.add(WARNING, installer_message(kind, name, users), kind, oid, name)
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
    _check_user_roles(plan, ctx)
    _check_authenticator_maps(plan, ctx)
    _check_ambiguous_refs(plan, ctx)
    _check_installer_like(plan, ctx)
    if plan.modifications is not None:
        _check_after_modifications(plan, ctx)
    return plan


def _apply_modifications(plan, ctx, paths):
    from . import modifications as M

    mods, problems = M.read(paths)
    res = M.apply(ctx, mods)
    plan.modifications = res
    for p in problems + res.problems:
        m = p.mod
        plan.add(ERROR if p.level == "error" else WARNING, f"修正シート: {p.message}", m.kind if m else None, m.id if m else None, (m.resource_name or m.name) if m else None, m)


# インストール時に作られたと思われるものを確かめる種類（R12-16）。組織は対象外（Default 組織は、お客様の設定を移す）
INSTALLER_CHECK_KINDS = {
    "team": "teams",
    "credential_type": "credential_types",
    "credential": "credentials",
    "execution_environment": "execution_environments",
    "project": "projects",
    "inventory": "inventories",
    "inventory_source": "inventory_sources",
    "job_template": "job_templates",
    "workflow_job_template": "workflow_job_templates",
    "schedule": "schedules",
}
INSTALLER_WINDOW_MINUTES = 10


def _check_installer_like(plan, ctx):
    """移行するもののうち、AAP のインストール時に作られたと思われるものをエラーにする（R12-16）。

    インストール時に作られるもの（R12-11、R12-12、R12-15）は名前や種類で外しているが、インストールのしかた
    （Automation Hub を一緒に入れたかなど）や AAP のバージョンで、ほかにも作られることがある。それを移行すると、
    移行先の同じ名前のものを上書きする。名前の一覧では知らないものを外せないため、作られた時刻で気づくようにする。
    基準は、インストール時に作られる組み込みのもの（実行環境と認証情報の managed のもの）の作成日時。
    認証情報タイプの組み込みのものは、アップグレードでも足されるため基準にしない。
    """
    from .output import parse_dt

    base = [parse_dt(x.get("created")) for name in ("execution_environments", "credentials") for x in ctx.items(name) if x.get("managed")]
    base = [t for t in base if t]
    if not base:
        return
    window = INSTALLER_WINDOW_MINUTES * 60
    for (kind, oid), inc in sorted(plan.included.items()):
        plural = INSTALLER_CHECK_KINDS.get(kind)
        if not plural:
            continue
        x = next((y for y in ctx.items(plural) if y.get("id") == oid), None)
        if not x or x.get("managed"):
            continue
        t = parse_dt(x.get("created"))
        if not t:
            continue
        gap = min(abs((t - b).total_seconds()) for b in base)
        if gap > window:
            continue
        label = KIND_LABEL.get(kind, kind)
        plan.add(
            ERROR,
            f"{label}「{x.get('name')}」は、AAP のインストール時に作られたと思われる（組み込みのリソースと {int(gap // 60)} 分の差で作られた）。"
            f"移行先にも同じ名前の{label}があれば、移行すると上書きする。aapstats はこの{label}の扱いをまだ決めていないため、書き出さない。"
            f"aapstats の開発者に知らせて、扱いを決めてください（移行先にもあるものとして外すか、移行するか）",
            kind,
            oid,
            x.get("name"),
        )


ORG_KINDS = {
    "project": "projects",
    "inventory": "inventories",
    "credential": "credentials",
    "job_template": "job_templates",
    "workflow_job_template": "workflow_job_templates",
    "team": "teams",
    "execution_environment": "execution_environments",
}


def _check_after_modifications(plan, ctx):
    """修正したあとの状態で、移行先で作れない組み合わせを確かめる（R12-8-3）。"""
    res = plan.modifications
    # 自動で直したもののうち、移行しないテンプレートのものは出さない（書き出しに表れないため）（R12-13）
    res.applied = [m for m in res.applied if not (m.auto and (m.kind, m.id) not in plan.included)]
    res.touched = {(m.kind, m.id) for m in res.applied}
    org_name = {o["id"]: o["name"] for o in ctx.items("organizations")}
    by = {kind: {x["id"]: x for x in ctx.items(plural)} for kind, plural in ORG_KINDS.items()}
    inc = plan.included

    # 修正したのに移行しないリソース（修正は書き出しに表れない）
    for kind, oid in sorted(res.touched):
        if (kind, oid) not in inc:
            m = next(m for m in res.applied if (m.kind, m.id) == (kind, oid))
            plan.add(WARNING, "修正シート: このリソースは移行しないため、修正は書き出しに表れない", kind, oid, m.resource_name, m)

    def org_of(kind, oid):
        x = by.get(kind, {}).get(oid) or {}
        return x.get("organization")

    touched = res.touched

    # ジョブテンプレートとプロジェクト・インベントリの組織（どちらかを修正したときだけ確かめる）
    for (kind, oid) in list(inc):
        if kind != "job_template":
            continue
        t = by["job_template"].get(oid) or {}
        t_org = t.get("organization")
        pid = t.get("project")
        iid = t.get("inventory")
        if not ({("job_template", oid), ("project", pid), ("inventory", iid)} & touched):
            continue
        # 組織のないテンプレートは、移行先でもプロジェクトを組織で絞らずに探す
        if t_org is not None and pid and ("project", pid) in inc and org_of("project", pid) != t_org:
            p = by["project"][pid]
            plan.add(
                ERROR,
                f"ジョブテンプレートの組織（{org_name.get(t_org)}）と、使うプロジェクト {p['name']} の組織（{org_name.get(p.get('organization'))}）が違う。"
                "移行先ではプロジェクトをテンプレートの組織の中で探すため、テンプレートを作れない。修正シートで、テンプレートの組織もそろえてください",
                "job_template",
                oid,
                t.get("name"),
            )
        if iid and ("inventory", iid) in inc and org_of("inventory", iid) not in (None, t_org):
            i = by["inventory"][iid]
            plan.add(
                WARNING,
                f"ジョブテンプレートの組織（{org_name.get(t_org)}）と、使うインベントリ {i['name']} の組織（{org_name.get(i.get('organization'))}）が違う。"
                "移行先でも、組織をまたいで使う権限が要る",
                "job_template",
                oid,
                t.get("name"),
            )

    # インベントリソースが使うプロジェクトの組織（移行先では、インベントリの組織の中でプロジェクトを探す）
    srcs = {x["id"]: x for x in ctx.items("inventory_sources")}
    for (kind, oid) in list(inc):
        if kind != "inventory_source":
            continue
        src = srcs.get(oid) or {}
        iid, pid = src.get("inventory"), src.get("source_project")
        if not pid or not ({("inventory_source", oid), ("project", pid), ("inventory", iid)} & touched):
            continue
        i_org = org_of("inventory", iid)
        if i_org is not None and org_of("project", pid) != i_org:
            p = by["project"].get(pid) or {}
            plan.add(
                ERROR,
                f"インベントリソースのインベントリの組織（{org_name.get(i_org)}）と、使うプロジェクト {p.get('name')} の組織（{org_name.get(p.get('organization'))}）が違う。"
                "移行先ではプロジェクトをインベントリの組織の中で探すため、インベントリソースを作れない。修正シートで、インベントリの組織もそろえてください",
                "inventory_source",
                oid,
                src.get("name"),
            )

    # 組織どうしの名前の重なり（移行先では 1 つの組織にまとまってしまう）
    orgs = {}
    for (k, oid) in inc:
        if k == "organization":
            orgs.setdefault(org_name.get(oid), []).append(oid)
    for name, ids in orgs.items():
        if len(ids) > 1 and any(("organization", i) in touched for i in ids):
            plan.add(ERROR, f"修正したあと、同じ名前の組織「{name}」が {len(ids)} つになる", "organization", ids[0], name)

    # 同じ組織に同じ名前が 2 つ（移行先では作れない、または取り違える）
    for kind in ORG_KINDS:
        seen = {}
        for (k, oid) in inc:
            if k != kind:
                continue
            x = by[kind].get(oid) or {}
            key = (x.get("name"), x.get("organization"))
            seen.setdefault(key, []).append(oid)
        for (name, org), ids in seen.items():
            if len(ids) > 1 and any((kind, i) in res.touched for i in ids):
                plan.add(
                    ERROR,
                    f"修正したあと、組織 {org_name.get(org)} に同じ名前「{name}」の{KIND_LABEL.get(kind, kind)}が {len(ids)} つになる（ID {', '.join(map(str, sorted(ids)))}）",
                    kind,
                    ids[0],
                    name,
                )


INSTALLER_NOTE = "AAP がインストール時に作ったもので、移行先の AAP にも同じ名前のものがある"


def installer_message(kind, name, users):
    """移行するものが、AAP がインストール時に作ったものを使うときの警告（R12-11、R12-12）。"""
    label = KIND_LABEL.get(kind, kind)
    head = f"{label}「{name}」は、{INSTALLER_NOTE}ため、書き出さない。これを使う {'、'.join(users)} は、"
    if kind == "execution_environment":
        return head + "移行先の同じ名前の実行環境（移行先の AAP のイメージ）を使う"
    return head + f"移行先の「{name}」を使う。移行元で「{name}」の中身を変えて使っていたときは、移行先の「{name}」も同じように直すか、別の名前の{label}を作って使うように直してから移行する"


def _managed_keys(ctx):
    """移行先にも最初からあるリソース。組み込みのもの（managed）と、AAP がインストール時に作ったもの（R12-11、R12-12）。"""
    keys = set(installer_keys(ctx))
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


# 移行先のモジュールが、組織で絞らずに名前だけで探す参照（ansible.controller 4.7 で確認）
# 参照する種類 → [(項目, 参照先の種類)]。"credentials" はテンプレートの summary_fields.credentials
GLOBAL_REFS = {
    "job_template": [("inventory", "inventory"), ("execution_environment", "execution_environment"), ("webhook_credential", "credential"), ("credentials", "credential")],
    "workflow_job_template": [("inventory", "inventory"), ("webhook_credential", "credential")],
    "schedule": [("inventory", "inventory")],
    "project": [("credential", "credential"), ("signature_validation_credential", "credential"), ("default_environment", "execution_environment")],
    "inventory_source": [("credential", "credential"), ("execution_environment", "execution_environment")],
}
REF_PLURAL = {"inventory": "inventories", "credential": "credentials", "execution_environment": "execution_environments"}
SRC_PLURAL = {"job_template": "job_templates", "workflow_job_template": "workflow_job_templates", "schedule": "schedules", "project": "projects", "inventory_source": "inventory_sources"}


def _check_ambiguous_refs(plan, ctx):
    """移行するリソースが名前で参照するもの（インベントリ、認証情報、実行環境）と同じ名前のものが、ほかにも移行先にできるならエラーにする。

    移行先のモジュールは、これらを組織で絞らずに名前だけで探すため、同じ名前が 2 つあると「2 items, expected 1」で失敗する。
    移行するものと、組み込みのもの（移行先にも最初からある）を数える。
    """
    inc = plan.included
    org_name = {o["id"]: o["name"] for o in ctx.items("organizations")}
    by = {k: {x["id"]: x for x in ctx.items(p)} for k, p in REF_PLURAL.items()}
    installer = installer_keys(ctx)
    pool = {}  # (参照先の種類, 名前) → [ID]
    for kind, objs in by.items():
        for oid, x in objs.items():
            if (kind, oid) in inc or x.get("managed") or (kind, oid) in installer:
                pool.setdefault((kind, x.get("name")), []).append(oid)
    for src_kind, refs in GLOBAL_REFS.items():
        for src in ctx.items(SRC_PLURAL[src_kind]):
            if (src_kind, src["id"]) not in inc:
                continue
            seen = set()  # 同じリソースに同じエラーを 2 回出さない
            for field, ref_kind in refs:
                if field == "credentials":
                    ids = [c.get("id") for c in (src.get("summary_fields") or {}).get("credentials") or [] if isinstance(c, dict)]
                else:
                    ids = [src.get(field)] if src.get(field) else []
                for rid in ids:
                    ref = by[ref_kind].get(rid)
                    if not ref:
                        continue
                    same = pool.get((ref_kind, ref.get("name")), [])
                    if len(same) < 2 or (ref_kind, ref.get("name")) in seen:
                        continue
                    seen.add((ref_kind, ref.get("name")))
                    orgs = []
                    for i in same:
                        x = by[ref_kind][i]
                        builtin = x.get("managed") or (ref_kind, i) in installer
                        orgs.append("組み込み" if builtin else (org_name.get(x.get("organization")) or "組織なし"))
                    label = KIND_LABEL.get(ref_kind, ref_kind)
                    plan.add(
                        ERROR,
                        f"使う{label}「{ref.get('name')}」と同じ名前の{label}が、移行先に {len(same)} つできる（{'、'.join(orgs)}）。"
                        f"移行先では{label}を名前だけで探すため、作れない。修正シートで、どちらかの{label}の名前を変えてください",
                        src_kind,
                        src["id"],
                        src.get("name"),
                    )


def _check_custom_roles(plan, ctx, teams):
    """移行するチームのロールに、カスタムロール（組み込みでないロールの定義）があればエラーにする（R12-17）。

    カスタムロールは移行しない。移行先に同じ名前のロールがなければ、aap-config の 15 番（チームのロール）が当日に失敗する。
    移行先で同じ名前と権限のロールを先に作ったら、--allow-custom-roles で警告にして進める。
    """
    if not ctx.client.layout.supports("role_definitions"):
        return
    from .errors import PermissionDenied

    try:
        custom = {d["id"]: d for d in ctx.items("role_definitions") if not d.get("managed")}
        assigns = ctx.items("role_team_assignments")
    except PermissionDenied:
        plan.add(WARNING, "ロールの定義を読む権限がないため、カスタムロールを使うチームのロールを確かめられない")
        return
    if not custom:
        return
    by_id = {inc.id: inc for inc in teams}
    found = {}  # チーム ID → [(ロール, 対象)]
    for a in assigns:
        if a.get("team") not in by_id or a.get("role_definition") not in custom:
            continue
        kind = ROLE_KIND.get(str((a.get("content_type") or "").split(".")[-1]).replace(" ", "").lower())
        oid = int(a["object_id"]) if str(a.get("object_id") or "").isdigit() else a.get("object_id")
        if kind is None or (kind, oid) not in plan.included:
            continue  # 書き出さないロール（対象を移行しない）
        found.setdefault(a["team"], []).append(f"{custom[a['role_definition']].get('name')}: {_sf_get(a, 'content_object', 'name') or oid}")
    level = WARNING if plan.allow_custom_roles else ERROR
    for tid, roles in sorted(found.items()):
        inc = by_id[tid]
        msg = f"チームのロール（{'、'.join(sorted(roles))}）は、カスタムロール（組み込みでないロールの定義）を使っている。aapstats はカスタムロールを移行しないため、"
        if plan.allow_custom_roles:
            msg += "移行先に同じ名前のロールがあることを確かめてください（--allow-custom-roles を指定したため警告にした）"
        else:
            msg += (
                "移行先に同じ名前のロールがないと、aap-config の 15 番（チームのロール）が失敗する。"
                "移行先の AAP で同じ名前と権限のロールを先に作り、plan と export に --allow-custom-roles を付けてください"
            )
        plan.add(level, msg, "team", tid, inc.name)


def _check_user_roles(plan, ctx):
    """移行するリソースに、ユーザーへ直接付けたロールがあれば警告する（R12-18）。

    ユーザーとユーザーへのロールは移行しない（R2）。移行先では付かないことを知らせ、付け直すかを人が決める。
    システム管理者は、もともとすべての権限を持つため知らせない。
    """
    if not ctx.client.layout.supports("role_user_assignments"):
        return
    from .errors import PermissionDenied

    try:
        assigns = ctx.items("role_user_assignments")
        superusers = {u["id"] for u in ctx.items("users") if u.get("is_superuser")}
    except PermissionDenied:
        plan.add(WARNING, "ユーザーのロールを読む権限がないため、移行先で付かないロールを確かめられない")
        return
    by_target = {}
    for a in assigns:
        if a.get("user") in superusers:
            continue
        kind = ROLE_KIND.get(str((a.get("content_type") or "").split(".")[-1]).replace(" ", "").lower())
        oid = int(a["object_id"]) if str(a.get("object_id") or "").isdigit() else a.get("object_id")
        if kind is None or (kind, oid) not in plan.included:
            continue
        user = _sf_get(a, "user", "username") or a.get("user")
        by_target.setdefault((kind, oid), []).append(f"{user}（{_sf_get(a, 'role_definition', 'name')}）")
    for (kind, oid), users in sorted(by_target.items()):
        inc = plan.included[(kind, oid)]
        plan.add(
            WARNING,
            f"ユーザーに直接付けたロールがある: {'、'.join(sorted(users))}。ユーザーとユーザーへのロールは移行しないため、移行先では付かない。"
            "必要なら、移行先で付け直すか、チームのロールに置き換えてください",
            kind,
            oid,
            inc.name,
        )


def _sf_get(item, *path):
    cur = item.get("summary_fields") or {}
    for p in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
    return cur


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
    _check_custom_roles(plan, ctx, teams)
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


def local_map_message(map_name, auth_name):
    return (
        f"マッピング「{map_name}」は、ローカル認証「{auth_name}」に付いている。ローカル認証は移行先にもあるため書き出さないが、"
        f"マッピングは移行先の「{auth_name}」に付けて書き出す。移行先で同じ権限やチームの所属を与えてよいかを確かめてください"
    )


def _check_authenticator_maps(plan, ctx):
    """移行する Authentication Method のマッピングが、移行しないチームや組織を指していれば警告する。

    ローカル認証のマッピングは、ローカル認証を書き出さなくても、移行先のローカル認証に付けて書き出す（R12-15）。
    """
    from .errors import PermissionDenied
    from .resources_extra import fetch_authenticator_maps, fetch_authenticators, local_authenticator_ids

    local = local_authenticator_ids(ctx)
    auths = {inc.id for (kind, _), inc in plan.included.items() if kind == "authenticator"} | local
    if not auths:
        return

    try:
        maps = fetch_authenticator_maps(ctx)
    except PermissionDenied:
        plan.add(WARNING, "認証のマッピングを読む権限がないため、マッピングの対象を確かめられない")
        return
    teams = {inc.name for (kind, _), inc in plan.included.items() if kind == "team"}
    orgs = {inc.name for (kind, _), inc in plan.included.items() if kind == "organization"}
    from .modifications import rename_team

    res = plan.modifications
    renames = res.renames if res is not None else {}
    org_name = {o["id"]: o["name"] for o in ctx.items("organizations")}
    team_org = {}  # 直したあとのチームの名前 → 直したあとの組織の名前
    for (kind, oid), inc in plan.included.items():
        if kind == "team":
            t = next((x for x in ctx.items("teams") if x["id"] == oid), {})
            team_org.setdefault(inc.name, set()).add(org_name.get(t.get("organization")))
    # 修正シートで組織を移したチーム（直したあとの名前）
    moved = {a.resource_name for a in res.applied if a.kind == "team" and a.field == "organization"} if res is not None else set()
    local_names = {a["id"]: a["name"] for a in fetch_authenticators(ctx) if a["id"] in local} if local else {}
    for m in maps:
        if m.get("authenticator") not in auths:
            continue
        if m.get("authenticator") in local:
            plan.add(WARNING, local_map_message(m.get("name"), local_names.get(m["authenticator"])), "authenticator", m["authenticator"], local_names.get(m["authenticator"]))
        # 修正シートで名前を直したチームや組織は、直したあとの名前で比べる
        m = {**m, "team": rename_team(res, m.get("team"), m.get("organization")), "organization": renames.get("organization", {}).get(m.get("organization"), m.get("organization"))}
        if res is not None and m.get("map_type") == "team" and m.get("team") in moved and m.get("organization") not in team_org.get(m["team"], set()):
            plan.add(
                WARNING,
                f"マッピング「{m.get('name')}」は組織「{m.get('organization')}」のチーム「{m['team']}」を指しているが、修正シートでチームの組織を移した。移行先でマッピングの組織を直してください",
                "authenticator",
                m.get("authenticator"),
                None,
            )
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

