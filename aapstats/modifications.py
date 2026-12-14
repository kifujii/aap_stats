"""修正シート（R12-8）: 移行するときに、名前・組織・設定を直す。

修正シートは CSV。1 行に 1 項目を書く。

    リソースの種類, ID, 名前（確認用）, 直す項目, 直したあとの値, 修正の理由, 修正者
    プロジェクト,    8, aap-playbooks,  組織,     OrgA,            組織の誤り,   山田

決まり:
- 行は「リソースの種類」と「ID」で特定する（ID は判断シートにある）。名前は取り違えの確認に使う
- 列名は日本語でも英語（resource_type, id, name, field, value, reason, modified_by）でもよい。
  文字コードは UTF-8 と Shift_JIS を読む
- 修正は、AAP から読んだ内容（メモリの上だけ）に当ててから、plan と export の計算をする。
  そのため、参照している側（テンプレートが使うプロジェクトの名前など）も、自動で直ったものとして書き出される
- 当てる順番は、シートの行の順ではなく、組織の名前 → ほかのリソースの名前 → 組織 → そのほかの項目の順。
  そのため、組織の値や参照の値（プロジェクト、インベントリなど）には、直したあとの名前を書く
- 移行元にない組織を書いたときは、新しく作る組織として扱う

移行元の AAP には何も書き込まない。
"""

import csv
import io
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .decisions import _decode
from .errors import ConfigError

# 種類 → (日本語の名前, 取得の名前)
KINDS = {
    "organization": ("組織", "organizations"),
    "team": ("チーム", "teams"),
    "credential_type": ("認証情報タイプ", "credential_types"),
    "credential": ("認証情報", "credentials"),
    "execution_environment": ("実行環境", "execution_environments"),
    "project": ("プロジェクト", "projects"),
    "inventory": ("インベントリ", "inventories"),
    "inventory_source": ("インベントリソース", "inventory_sources"),
    "job_template": ("ジョブテンプレート", "job_templates"),
    "workflow_job_template": ("ワークフロー", "workflow_job_templates"),
    "schedule": ("スケジュール", "schedules"),
}
LABEL_TO_KIND = {v[0]: k for k, v in KINDS.items()}

# 参照の項目 → 参照先の取得の名前
REFS = {
    "organization": "organizations",
    "project": "projects",
    "source_project": "projects",
    "inventory": "inventories",
    "credential": "credentials",
    "webhook_credential": "credentials",
    "signature_validation_credential": "credentials",
    "execution_environment": "execution_environments",
    "default_environment": "execution_environments",
}
LIST_REFS = {"credentials": "credentials"}

# 日本語の項目名 → API の項目名（種類ごとに違うものは KIND_FIELDS で上書きする）
FIELD_JA = {
    "名前": "name",
    "組織": "organization",
    "説明": "description",
    "実行環境": "execution_environment",
    "既定の実行環境": "default_environment",
    "インベントリ": "inventory",
    "プロジェクト": "project",
    "認証情報": "credential",
    "ブランチ": "scm_branch",
    "Playbook": "playbook",
    "URL": "scm_url",
    "イメージ": "image",
    "変数": "variables",
    "追加の変数": "extra_vars",
    "制限": "limit",
    "フォーク数": "forks",
    "タイムアウト": "timeout",
    "有効": "enabled",
    "スケジュール": "rrule",
}
KIND_FIELDS = {
    "job_template": {"認証情報": "credentials"},
    "inventory_source": {"プロジェクト": "source_project", "ソースのパス": "source_path"},
}
# summary_fields の名前を直す項目（項目 → 参照先の取得の名前）。リストのものは別に扱う
SF_KEYS = dict(REFS)

# 直せる項目（export が書き出す設定の項目）。名前・組織・参照の項目は別に扱う
# 修正シートでは直せない項目（R12-14）。項目 → 理由
NOT_EDITABLE = {
    "scm_url": "移行先の GitLab の URL への置き換えは、bundle が作る mapping.yml の scm_urls で行います。移行元の URL の誤りも、mapping.yml で正しい URL に置き換えてください",
    "image": "移行先のイメージへの置き換えは、mapping.yml の execution_environment_images で行います。移行元のイメージの誤りも、mapping.yml で正しいイメージに置き換えてください",
}
SCALAR_FIELDS = {
    "description", "scm_branch", "scm_refspec", "scm_url", "scm_clean", "scm_delete_on_update", "scm_track_submodules",
    "scm_update_on_launch", "scm_update_cache_timeout", "allow_override", "timeout", "playbook", "image", "pull",
    "variables", "extra_vars", "limit", "forks", "verbosity", "job_tags", "skip_tags", "job_type", "diff_mode",
    "become_enabled", "allow_simultaneous", "use_fact_cache", "job_slice_count", "host_filter", "max_hosts",
    "source_path", "source_vars", "overwrite", "overwrite_vars", "update_on_launch", "update_cache_timeout",
    "enabled", "rrule", "survey_enabled",
}

KEYS = {
    "resource_type": ("resource_type", "リソースの種類（コード）"),
    "resource_label": ("resource_label", "リソースの種類"),
    "id": ("id", "ID"),
    "name": ("name", "名前（確認用）", "名前"),
    "field": ("field", "直す項目"),
    "value": ("value", "直したあとの値"),
    "current": ("current", "今の値"),
    "reason": ("reason", "修正の理由"),
    "modified_by": ("modified_by", "修正者"),
}


@dataclass
class Modification:
    kind: str
    id: int
    name: Optional[str]
    field_label: str
    field: str
    value: str
    reason: str = ""
    modified_by: str = ""
    file: str = ""
    line: int = 0
    current: Optional[str] = None  # ひな形の「今の値」（ひな形から作ったときだけ）
    before: Optional[str] = None  # 当てる前の値（表示用）
    resource_name: Optional[str] = None  # 当てたあとのリソースの名前
    auto: bool = False  # 修正シートにはなく、aapstats が自動で直したもの（R12-13）

    @property
    def where(self):
        return f"{self.file} の {self.line} 行目" if self.file else ""


@dataclass
class Problem:
    level: str  # error / warning
    message: str
    mod: Optional[Modification] = None


@dataclass
class Result:
    applied: List[Modification] = field(default_factory=list)
    problems: List[Problem] = field(default_factory=list)
    new_orgs: List[str] = field(default_factory=list)
    renames: Dict[str, Dict[str, str]] = field(default_factory=dict)  # 種類 → {前の名前: 新しい名前}（チームを除く）
    team_renames: Dict[Tuple[str, str], str] = field(default_factory=dict)  # (移行元の組織の名前, 前の名前) → 新しい名前
    original: Dict[Tuple[str, int], Tuple[str, object]] = field(default_factory=dict)  # (種類, ID) → (移行元の名前, 移行元の組織 ID)
    touched: set = field(default_factory=set)  # 修正したリソース (kind, id)


def _field_name(kind, label):
    label = (label or "").strip()
    return KIND_FIELDS.get(kind, {}).get(label) or FIELD_JA.get(label) or label


def read(paths) -> Tuple[List[Modification], List[Problem]]:
    mods, problems = [], []
    for path in paths:
        try:
            with open(path, "rb") as f:
                text = _decode(f.read(), path)
        except OSError as e:
            raise ConfigError(f"修正シートを開けません: {path}（{e.strerror}）") from None
        reader = csv.reader(io.StringIO(text))
        try:
            headers = [(h or "").strip().lstrip("﻿") for h in next(reader)]
        except StopIteration:
            problems.append(Problem("error", f"{path}: ファイルが空です"))
            continue
        cols = {}
        for key, names in KEYS.items():
            for i, h in enumerate(headers):
                if h in names:
                    cols.setdefault(key, i)
        missing = [KEYS[k][1] for k in ("id", "field", "value") if k not in cols]
        if missing or ("resource_type" not in cols and "resource_label" not in cols):
            problems.append(Problem("error", f"{path}: 列が足りません（必要な列: リソースの種類、ID、直す項目、直したあとの値）"))
            continue

        def cell(row, key):
            i = cols.get(key)
            return row[i].strip() if i is not None and i < len(row) else ""

        for line, row in enumerate(reader, start=2):
            if not any(c.strip() for c in row):
                continue
            m = Modification("", 0, cell(row, "name") or None, cell(row, "field"), "", cell(row, "value"), cell(row, "reason"), cell(row, "modified_by"), path, line)
            label = cell(row, "resource_type") or cell(row, "resource_label")
            kind = label if label in KINDS else LABEL_TO_KIND.get(label)
            if kind is None:
                hint = "（Authentication Method は修正シートでは直せません。移行先で設定してください）" if label in ("authenticator", "Authentication Method") else ""
                problems.append(Problem("error", f"リソースの種類 '{label}' は修正シートで扱えません{hint}", m))
                continue
            m.kind = kind
            try:
                m.id = int(float(cell(row, "id")))
            except ValueError:
                problems.append(Problem("error", f"ID '{cell(row, 'id')}' が数字ではありません", m))
                continue
            if not m.field_label:
                problems.append(Problem("error", "直す項目が空です", m))
                continue
            m.field = _field_name(kind, m.field_label)
            if "current" in cols:
                m.current = cell(row, "current")
                if m.value == m.current:
                    continue  # ひな形のまま（値を変えていない）の行は、修正として扱わない
            mods.append(m)
    # 同じリソースの同じ項目を 2 回直していないか
    seen = {}
    for m in mods:
        k = (m.kind, m.id, m.field)
        if k in seen and seen[k].value != m.value:
            problems.append(Problem("error", f"同じ項目を {seen[k].where} でも直しています（{seen[k].value} と {m.value}）", m))
        seen[k] = m
    return mods, problems


def _coerce(old, value):
    """前の値の型に合わせる。"""
    if isinstance(old, bool):
        v = value.strip().lower()
        if v in ("true", "yes", "はい", "有効", "1"):
            return True
        if v in ("false", "no", "いいえ", "無効", "0"):
            return False
        raise ValueError("true か false を書いてください")
    try:
        if isinstance(old, int):
            return int(value)
        if isinstance(old, float):
            return float(value)
    except ValueError:
        raise ValueError(f"数字を書いてください（「{value}」は数字ではありません）") from None
    return value


def rename_team(res, team_name, org_name):
    """名前だけで指しているチーム（認証のマッピング）の、直したあとの名前。org_name は移行元の組織の名前。"""
    if res is None or not isinstance(team_name, str):
        return team_name
    return res.team_renames.get((org_name, team_name), team_name)


def apply(ctx, mods) -> Result:
    """修正を ctx の内容（メモリの上）に当てる。"""
    res = Result()
    by_id = {kind: {x["id"]: x for x in ctx.items(plural)} for kind, (_, plural) in KINDS.items()}
    plural_of = {plural: kind for kind, (_, plural) in KINDS.items()}

    def find_by_name(plural, name, org=None):
        hits = [x for x in ctx.items(plural) if x.get("name") == name]
        if len(hits) > 1 and org is not None:
            same = [x for x in hits if x.get("organization") == org]
            hits = same or hits
        return hits

    for kind, objs in by_id.items():
        for oid, x in objs.items():
            res.original[(kind, oid)] = (x.get("name"), x.get("organization"))
    org_name0 = {oid: n for (k, oid), (n, _) in res.original.items() if k == "organization"}

    # 組織の名前 → ほかの名前 → 組織 → そのほか、の順に当てる（組織の値や参照の値は、直したあとの名前で引くため）
    def order(m):
        if m.field == "name":
            return 0 if m.kind == "organization" else 1
        return 2 if m.field == "organization" else 3

    new_org_id = -1
    jt_orgs = []  # ジョブテンプレートの組織の行。プロジェクトの組織が決まってから確かめる（R12-14）
    for m in sorted(mods, key=order):
        obj = by_id[m.kind].get(m.id)
        label = KINDS[m.kind][0]
        if obj is None:
            hint = "（組み込みの認証情報タイプは直せません）" if m.kind == "credential_type" else ""
            res.problems.append(Problem("error", f"{label}（ID {m.id}）が AAP に見つかりません{hint}", m))
            continue
        m.resource_name = obj.get("name")
        if m.current is not None and m.field != "name":
            now = current_text(obj, m.field, by_id, plural_of)
            if now is not None and now != m.current:
                res.problems.append(Problem("warning", f"修正シートの「今の値」（{m.current}）と、AAP の今の値（{now}）が違います。修正シートを作ったあとに、AAP の設定が変わった可能性があります", m))
        if m.name and m.name != obj.get("name") and not any(a.kind == m.kind and a.id == m.id and a.field == "name" for a in res.applied):
            res.problems.append(Problem("warning", f"修正シートの名前（{m.name}）と AAP の名前（{obj.get('name')}）が違います。ID で対応づけました", m))
        if obj.get("managed"):
            res.problems.append(Problem("error", f"{label} {obj.get('name')} は組み込みのため、直せません", m))
            continue
        if m.field in NOT_EDITABLE:
            res.problems.append(Problem("error", f"{label}の「{m.field_label}」は、修正シートでは直せません。{NOT_EDITABLE[m.field]}", m))
            continue
        if m.kind == "job_template" and m.field == "organization":
            jt_orgs.append((m, obj))
            continue
        try:
            if m.field == "name":
                if not m.value:
                    raise ValueError("名前を空にはできません")
                m.before = obj.get("name")
                if m.kind == "team":
                    name0, org0 = res.original[(m.kind, m.id)]
                    res.team_renames[(org_name0.get(org0), name0)] = m.value
                else:
                    res.renames.setdefault(m.kind, {})[obj["name"]] = m.value
                obj["name"] = m.value
            elif m.field == "organization":
                if m.kind == "organization":
                    raise ValueError("組織に組織は設定できません")
                if "organization" not in obj:
                    raise ValueError(f"{label}には組織がありません")
                if not m.value:
                    raise ValueError("組織を空にはできません。移す先の組織の名前を書いてください")
                hits = find_by_name("organizations", m.value)
                if not hits:
                    # 移行元にない組織は、新しく作る組織として扱う
                    org = {"id": new_org_id, "name": m.value, "description": "", "related": {}, "summary_fields": {}, "new_by_modification": True}
                    new_org_id -= 1
                    ctx.items("organizations").append(org)
                    by_id["organization"][org["id"]] = org
                    res.new_orgs.append(m.value)
                    hits = [org]
                m.before = (by_id["organization"].get(obj.get("organization")) or {}).get("name")
                obj["organization"] = hits[0]["id"]
            elif m.field in REFS:
                if m.field not in obj:
                    raise ValueError(f"{label}には「{m.field_label}」の項目がありません")
                plural = REFS[m.field]
                m.before = (by_id[plural_of[plural]].get(obj.get(m.field)) or {}).get("name") if obj.get(m.field) else None
                if m.value == "":
                    obj[m.field] = None
                else:
                    hits = find_by_name(plural, m.value, obj.get("organization"))
                    if not hits:
                        raise ValueError(f"{KINDS[plural_of[plural]][0]}「{m.value}」が AAP に見つかりません（名前を直したときは、直したあとの名前を書く）")
                    if len(hits) > 1:
                        raise ValueError(f"{KINDS[plural_of[plural]][0]}「{m.value}」が複数あります（組織: {', '.join(str((by_id['organization'].get(h.get('organization')) or {}).get('name')) for h in hits)}）")
                    obj[m.field] = hits[0]["id"]
            elif m.field in LIST_REFS:
                plural = LIST_REFS[m.field]
                names = [v.strip() for v in m.value.replace("、", ",").split(",") if v.strip()]
                items = []
                for n in names:
                    hits = find_by_name(plural, n, obj.get("organization"))
                    if len(hits) != 1:
                        raise ValueError(f"認証情報「{n}」が{'見つかりません' if not hits else '複数あります'}")
                    items.append({"id": hits[0]["id"], "name": n})
                sf = obj.setdefault("summary_fields", {})
                m.before = ", ".join(c.get("name", "") for c in sf.get("credentials") or [])
                sf["credentials"] = items
            else:
                if m.field not in SCALAR_FIELDS or m.field not in obj or isinstance(obj.get(m.field), (dict, list)):
                    raise ValueError(f"{label}の「{m.field_label}」は直せない項目です（README の「直す項目」を見てください）")
                if m.value == "" and isinstance(obj.get(m.field), (bool, int, float)):
                    raise ValueError(f"「{m.field_label}」は空にできません")
                m.before = obj.get(m.field)
                obj[m.field] = _coerce(obj.get(m.field), m.value)
        except ValueError as e:
            res.problems.append(Problem("error", str(e), m))
            continue
        m.resource_name = obj.get("name")
        res.applied.append(m)
        res.touched.add((m.kind, m.id))

    _check_job_template_orgs(res, by_id, jt_orgs)
    _align_job_template_orgs(res, by_id)
    for m in res.applied:  # 名前を直したリソースは、どの行も直したあとの名前で示す
        m.resource_name = by_id[m.kind][m.id].get("name")
    if res.applied:
        _refresh_summary_names(ctx, by_id, plural_of)
    return res


AUTO_BY = "aapstats（自動）"


def _check_job_template_orgs(res, by_id, rows):
    """ジョブテンプレートの組織の行を確かめる（R12-14）。

    AAP では、テンプレートの組織は常にプロジェクトの組織になるため、テンプレートの組織は直せない。
    値が（修正を当てたあとの）プロジェクトの組織と同じなら、何もしない（組織は _align_job_template_orgs でそろう）。
    違えばエラーにする。
    """
    for m, t in rows:
        p = by_id["project"].get(t.get("project")) or {}
        p_org = (by_id["organization"].get(p.get("organization")) or {}).get("name")
        if p and m.value == p_org:
            continue
        where = f"使うプロジェクト {p.get('name')} の組織（{p_org}）" if p else "プロジェクトを使わないテンプレートの組織"
        res.problems.append(
            Problem(
                "error",
                f"ジョブテンプレートの組織は直せません。AAP では、テンプレートの組織は{where}になります。"
                "組織を変えたいときは、プロジェクトの組織を直すか、テンプレートのプロジェクトを別の組織のプロジェクトに付け替えてください（テンプレートの組織は自動でそろいます）",
                m,
            )
        )


def _align_job_template_orgs(res, by_id):
    """プロジェクトの組織や、テンプレートのプロジェクトを直したとき、ジョブテンプレートの組織をプロジェクトの組織にそろえる（R12-13）。

    AAP は、ジョブテンプレートを保存するたびに、テンプレートの組織をプロジェクトの組織で上書きする（移行先の AAP 2.6 で確認）。
    移行先のモジュールは、プロジェクトをテンプレートの組織の中で探すため、そろえないとテンプレートを作れない。
    テンプレートの組織は、修正シートでは直せない（R12-14、_check_job_template_orgs）。
    """
    moved_projects = {m.id for m in res.applied if m.kind == "project" and m.field == "organization"}
    project_changed = {m.id for m in res.applied if m.kind == "job_template" and m.field == "project"}
    org_name = lambda oid: (by_id["organization"].get(oid) or {}).get("name")  # noqa: E731
    for tid, t in sorted(by_id["job_template"].items()):
        pid = t.get("project")
        if not pid or (pid not in moved_projects and tid not in project_changed):
            continue
        p = by_id["project"].get(pid) or {}
        if p.get("organization") is None or p.get("organization") == t.get("organization"):
            continue
        m = Modification(
            "job_template",
            tid,
            t.get("name"),
            "組織",
            "organization",
            org_name(p["organization"]),
            reason=f"使うプロジェクト {p.get('name')} の組織に合わせた（AAP では、テンプレートの組織はプロジェクトの組織になる）",
            modified_by=AUTO_BY,
            before=org_name(t.get("organization")),
            resource_name=t.get("name"),
            auto=True,
        )
        t["organization"] = p["organization"]
        res.applied.append(m)
        res.touched.add(("job_template", tid))


def _refresh_summary_names(ctx, by_id, plural_of):
    """各リソースの summary_fields に入っている参照先の名前を、修正したあとの名前にそろえる。"""
    ujt = {}
    for kind in ("job_template", "workflow_job_template", "project", "inventory_source"):
        ujt.update({k: v for k, v in by_id[kind].items()})
    for plural in list(ctx._cache):
        for obj in ctx.items(plural):
            if not isinstance(obj, dict):
                continue
            sf = obj.get("summary_fields")
            if not isinstance(sf, dict):
                continue
            for key, ref_plural in SF_KEYS.items():
                target_id = obj.get(key)
                if target_id is None or ref_plural not in plural_of:
                    continue
                target = by_id[plural_of[ref_plural]].get(target_id)
                if target is None:
                    continue
                cur = sf.get(key) if isinstance(sf.get(key), dict) else {}
                sf[key] = {**cur, "id": target_id, "name": target.get("name")}
            for c in sf.get("credentials") or []:
                if isinstance(c, dict) and c.get("id") in by_id["credential"]:
                    c["name"] = by_id["credential"][c["id"]].get("name")
            u = sf.get("unified_job_template")
            if isinstance(u, dict) and obj.get("unified_job_template") in ujt and u.get("unified_job_type") != "workflow_approval":
                u["name"] = ujt[obj["unified_job_template"]].get("name")


# ひな形に出す項目（R12-10）。種類ごとの主な設定（日本語の項目名）
TEMPLATE_FIELDS = {
    "organization": ["名前", "説明"],
    "team": ["名前", "組織", "説明"],
    "credential_type": ["名前", "説明"],
    "credential": ["名前", "組織", "説明"],
    "execution_environment": ["名前", "組織", "説明"],
    "project": ["名前", "組織", "説明", "ブランチ", "認証情報", "既定の実行環境"],
    "inventory": ["名前", "組織", "説明", "変数"],
    "inventory_source": ["名前", "説明", "プロジェクト", "ソースのパス", "認証情報", "実行環境"],
    "job_template": ["名前", "説明", "プロジェクト", "Playbook", "インベントリ", "認証情報", "実行環境", "制限", "追加の変数"],
    "workflow_job_template": ["名前", "組織", "説明", "インベントリ", "追加の変数"],
    "schedule": ["名前", "説明", "スケジュール", "有効"],
}
TEMPLATE_HEADER = ["リソースの種類", "ID", "名前（確認用）", "直す項目", "今の値", "直したあとの値", "修正の理由", "修正者"]


def current_text(obj, field, by_id, plural_of):
    """項目の今の値を、修正シートに書く形の文字列にする。項目がなければ None。"""
    if field in LIST_REFS:
        return ", ".join(c.get("name", "") for c in (obj.get("summary_fields") or {}).get("credentials") or [] if isinstance(c, dict))
    if field not in obj:
        return None
    v = obj.get(field)
    if field in REFS:
        if v is None:
            return ""
        target = by_id[plural_of[REFS[field]]].get(v)
        return target.get("name") if target else ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return None
    return str(v)


def template_rows(ctx, included):
    """移行するリソースの修正シートのひな形の行。included は (種類, ID) の集まり。"""
    by_id = {kind: {x["id"]: x for x in ctx.items(plural)} for kind, (_, plural) in KINDS.items()}
    plural_of = {plural: kind for kind, (_, plural) in KINDS.items()}
    rows = []
    for kind in KINDS:
        for oid in sorted(i for k, i in included if k == kind and i > 0):
            obj = by_id[kind].get(oid)
            if obj is None or obj.get("managed"):
                continue
            for label in TEMPLATE_FIELDS.get(kind, []):
                now = current_text(obj, _field_name(kind, label), by_id, plural_of)
                if now is None:
                    continue
                rows.append([KINDS[kind][0], oid, obj.get("name"), label, now, now, "", ""])
    return rows


def write_template(ctx, included, path, encoding="utf-8-sig"):
    rows = template_rows(ctx, included)
    with open(path, "w", encoding=encoding, newline="", errors="replace") as f:
        w = csv.writer(f)
        w.writerow(TEMPLATE_HEADER)
        w.writerows(rows)
    try:
        import os

        os.chmod(path, 0o600)
    except OSError:
        pass
    return len(rows)


def describe(m: Modification) -> str:
    before = "（なし）" if m.before in (None, "") else m.before
    return f"{m.field_label}: {before} → {m.value if m.value != '' else '（なし）'}"
