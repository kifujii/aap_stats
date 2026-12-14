"""移行対象の書き出し（R11-2、R14-1〜R14-5）。

plan.compute の結果（移行するリソース）を、ansible.controller / ansible.platform のモジュールの引数の形の
YAML に書き出す。参照先は ID ではなく名前で書く（移行先では ID が変わるため）。

書き出すファイル（番号は適用する順）:
  01_organizations.yml          ansible.platform.organization
  02_teams.yml                  ansible.platform.team
  03_credential_types.yml       ansible.controller.credential_type
  04_credentials.yml            ansible.controller.credential（秘密の値は Vault の変数を参照する）
  05_execution_environments.yml ansible.controller.execution_environment
  06_organization_settings.yml  ansible.controller.organization（既定の実行環境、Galaxy 認証情報など）
  07_projects.yml               ansible.controller.project
  08_inventories.yml            ansible.controller.inventory
  09_inventory_sources.yml      ansible.controller.inventory_source
  10_hosts.yml                  ansible.controller.host（インベントリソースのないインベントリだけ）
  11_groups.yml                 ansible.controller.group（同上）
  12_job_templates.yml          ansible.controller.job_template（サーベイを含む）
  13_workflow_job_templates.yml ansible.controller.workflow_job_template（ノードとつながりを含む）
  14_schedules.yml              ansible.controller.schedule
  15_team_roles.yml             チームのロール。モジュールは対象を ID で指定するため、種類と名前で書き、適用時に ID を引く
  16_authenticators.yml         ansible.platform.authenticator（秘密の値は Vault の変数を参照する）
  17_authenticator_maps.yml     ansible.platform.authenticator_map
  vault_template.yml            Vault に入れる秘密の値のひな形（値は空）
  mapping_values.yml            環境によって変わる値の一覧（置き換えの対応表を作るため。R14-3）
  manifest.yml                  判断の記録、移行元、書き出した日時、plan のサマリー（R14-5）
"""

import logging
import os
import re
from collections import defaultdict
from datetime import datetime, timezone

from . import __version__
from .errors import ApiError, PermissionDenied
from .plan import installer_message
from .resources import installer_ee_ids
from .resources_extra import sanitize
from .yamlout import Unsafe, dumps

log = logging.getLogger("aapstats")

ENCRYPTED = "$encrypted$"
_TEMPLATE_MARKS = ("{{", "{%", "{#")
_VAULT_REF = re.compile(r"^\{\{ vault_(credentials|authenticators)\['(?:[^'\\]|\\.)*'\]\['[^']*'\] \}\}$")


def mark_unsafe(value):
    """移行元から取った値のうち、Jinja2 の式を含む文字列に !unsafe の印を付ける。

    Vault の変数の参照（export が入れたもの）は、適用するときに展開させるため印を付けない。
    """
    if isinstance(value, dict):
        return {k: mark_unsafe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [mark_unsafe(v) for v in value]
    if isinstance(value, str) and any(m in value for m in _TEMPLATE_MARKS) and not _VAULT_REF.match(value):
        return Unsafe(value)
    return value

# 各ファイルの変数名とモジュール
FILES = [
    ("01_organizations.yml", "aap_organizations", "ansible.platform.organization"),
    ("02_teams.yml", "aap_teams", "ansible.platform.team"),
    ("03_credential_types.yml", "aap_credential_types", "ansible.controller.credential_type"),
    ("04_credentials.yml", "aap_credentials", "ansible.controller.credential"),
    ("05_execution_environments.yml", "aap_execution_environments", "ansible.controller.execution_environment"),
    ("06_organization_settings.yml", "aap_organization_settings", "ansible.controller.organization"),
    ("07_projects.yml", "aap_projects", "ansible.controller.project"),
    ("08_inventories.yml", "aap_inventories", "ansible.controller.inventory"),
    ("09_inventory_sources.yml", "aap_inventory_sources", "ansible.controller.inventory_source"),
    ("10_hosts.yml", "aap_hosts", "ansible.controller.host"),
    ("11_groups.yml", "aap_groups", "ansible.controller.group"),
    ("12_job_templates.yml", "aap_job_templates", "ansible.controller.job_template"),
    ("13_workflow_job_templates.yml", "aap_workflow_job_templates", "ansible.controller.workflow_job_template"),
    ("14_schedules.yml", "aap_schedules", "ansible.controller.schedule"),
    ("15_team_roles.yml", "aap_team_roles", None),
    ("16_authenticators.yml", "aap_authenticators", "ansible.platform.authenticator"),
    ("17_authenticator_maps.yml", "aap_authenticator_maps", "ansible.platform.authenticator_map"),
]

JT_FIELDS = [
    "job_type",
    "playbook",
    "scm_branch",
    "forks",
    "limit",
    "verbosity",
    "extra_vars",
    "job_tags",
    "skip_tags",
    "start_at_task",
    "timeout",
    "use_fact_cache",
    "host_config_key",
    "become_enabled",
    "diff_mode",
    "allow_simultaneous",
    "job_slice_count",
    "force_handlers",
    "prevent_instance_group_fallback",
    "webhook_service",
    "survey_enabled",
]
JT_ASK = [
    "ask_credential_on_launch",
    "ask_diff_mode_on_launch",
    "ask_execution_environment_on_launch",
    "ask_forks_on_launch",
    "ask_instance_groups_on_launch",
    "ask_inventory_on_launch",
    "ask_job_slice_count_on_launch",
    "ask_job_type_on_launch",
    "ask_labels_on_launch",
    "ask_limit_on_launch",
    "ask_scm_branch_on_launch",
    "ask_skip_tags_on_launch",
    "ask_tags_on_launch",
    "ask_timeout_on_launch",
    "ask_variables_on_launch",
    "ask_verbosity_on_launch",
]
WF_FIELDS = ["extra_vars", "limit", "scm_branch", "job_tags", "skip_tags", "allow_simultaneous", "survey_enabled", "webhook_service"]
WF_ASK = [
    "ask_inventory_on_launch",
    "ask_labels_on_launch",
    "ask_limit_on_launch",
    "ask_scm_branch_on_launch",
    "ask_skip_tags_on_launch",
    "ask_tags_on_launch",
    "ask_variables_on_launch",
]
PROJECT_FIELDS = [
    "scm_type",
    "scm_url",
    "scm_branch",
    "scm_refspec",
    "scm_clean",
    "scm_delete_on_update",
    "scm_track_submodules",
    "scm_update_on_launch",
    "scm_update_cache_timeout",
    "allow_override",
    "timeout",
    "local_path",
]
SOURCE_FIELDS = [
    "source",
    "source_path",
    "source_vars",
    "overwrite",
    "overwrite_vars",
    "update_on_launch",
    "update_cache_timeout",
    "timeout",
    "verbosity",
    "enabled_var",
    "enabled_value",
    "host_filter",
    "limit",
    "scm_branch",
]
SCHEDULE_PROMPTS = ["job_type", "job_tags", "skip_tags", "limit", "diff_mode", "verbosity", "scm_branch", "forks", "timeout", "job_slice_count"]
NODE_PROMPTS = ["limit", "scm_branch", "job_type", "job_tags", "skip_tags", "diff_mode", "forks", "timeout", "job_slice_count"]
UJT_TYPE = {
    "job": "job_template",
    "workflow_job": "workflow_job_template",
    "project_update": "project",
    "inventory_update": "inventory_source",
    "workflow_approval": "workflow_approval",
}


OBJECT_PLURAL = {
    "organization": "organizations",
    "team": "teams",
    "job_template": "job_templates",
    "workflow_job_template": "workflow_job_templates",
    "project": "projects",
    "inventory": "inventories",
    "credential": "credentials",
    "execution_environment": "execution_environments",
}


def _sf(item, *path):
    cur = item.get("summary_fields") or {}
    for p in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
    return cur


def _put(d, key, value):
    """None と空文字は書かない（モジュールの既定値に任せる）。0 と False は書く。"""
    if value is None or value == "":
        return
    d[key] = value


class Exporter:
    def __init__(self, client, plan, inventory_instance_groups=True):
        self.client = client
        # False のとき、インベントリのインスタンスグループと prevent_instance_group_fallback を書き出さない（R14）
        self.inventory_instance_groups = inventory_instance_groups
        self.removed_inventory_instance_groups = []  # 外したもの（manifest.yml に残す）
        self.plan = plan
        self.ctx = plan.ctx
        self.inc = plan.included
        self.warnings = []
        self.vault = {"vault_credentials": {}, "vault_authenticators": {}}
        self.mapping = {"scm_urls": set(), "execution_environment_images": set(), "instance_groups": set()}
        self.by_id = {}
        for name in (
            "organizations",
            "teams",
            "credentials",
            "execution_environments",
            "projects",
            "inventories",
            "inventory_sources",
            "job_templates",
            "workflow_job_templates",
            "schedules",
        ):
            self.by_id[name] = {x["id"]: x for x in self.ctx.items(name)}
        self.all_cred_types = self._all_credential_types()
        self.installer_ees = installer_ee_ids(self.ctx)
        self.installer_org_refs = {}  # インストール時の実行環境を既定にしている組織（R12-11）

    # ------------------------------------------------------------ 共通

    def ids(self, kind):
        return sorted(oid for (k, oid) in self.inc if k == kind)

    def name(self, plural, oid):
        x = self.by_id[plural].get(oid) if oid else None
        return x["name"] if x else None

    def org_name(self, oid):
        return self.name("organizations", oid)

    def warn(self, msg):
        self.warnings.append(msg)
        log.warning("%s", msg)

    def get_list(self, url):
        try:
            return list(self.client.paginate(url))
        except (PermissionDenied, ApiError) as e:
            self.warn(f"取得できませんでした: {url}（{e}）")
            return []

    def _all_credential_types(self):
        """組み込みを含むすべての認証情報タイプ（秘密の入力項目を知るため）。"""
        path = self.client.layout.resource_path("credential_types")
        types = {t["id"]: dict(t) for t in self.client.paginate(path)}
        # 修正シートで直した名前（メモリの上の内容）を優先する
        for t in self.ctx.items("credential_types"):
            if t["id"] in types:
                types[t["id"]]["name"] = t["name"]
        return types

    def instance_groups(self, obj):
        url = (obj.get("related") or {}).get("instance_groups")
        if not url:
            return None
        names = [g["name"] for g in self.get_list(url)]
        self.mapping["instance_groups"].update(names)
        return names or None

    # ------------------------------------------------------------ 組織・チーム

    def organizations(self):
        out, settings = [], []
        for oid in self.ids("organization"):
            o = self.by_id["organizations"][oid]
            row = {"name": o["name"]}
            _put(row, "description", o.get("description"))
            out.append(row)
            s = {"name": o["name"]}
            if o.get("default_environment"):
                ee = self.name("execution_environments", o["default_environment"])
                # 移行先にも最初からある実行環境（組み込みと、インストール時のもの）は、名前のまま参照する
                if ("execution_environment", o["default_environment"]) in self.inc or self.by_id["execution_environments"].get(o["default_environment"], {}).get("managed") or o["default_environment"] in self.installer_ees:
                    s["default_environment"] = ee
                    if o["default_environment"] in self.installer_ees:
                        self.installer_org_refs.setdefault(ee, []).append(f"組織 {o['name']} の既定")
            galaxy_url = (o.get("related") or {}).get("galaxy_credentials")
            if galaxy_url:
                galaxy = [self.name("credentials", c["id"]) or c["name"] for c in self.get_list(galaxy_url) if ("credential", c["id"]) in self.inc or c.get("managed")]
                _put(s, "galaxy_credentials", galaxy or None)
            _put(s, "instance_groups", self.instance_groups(o))
            if o.get("max_hosts"):
                s["max_hosts"] = o["max_hosts"]
            if len(s) > 1:
                settings.append(s)
        return out, settings

    def teams(self):
        out = []
        for tid in self.ids("team"):
            t = self.by_id["teams"].get(tid)
            if not t:
                continue
            row = {"name": t["name"], "organization": self.org_name(t.get("organization"))}
            _put(row, "description", t.get("description"))
            out.append(row)
        return out

    def team_roles(self):
        from .plan import ROLE_KIND
        from .resources_extra import _prep_team

        teams = self.ids("team")
        if not teams:
            return []
        try:
            roles = _prep_team(self.ctx)["roles"]
        except PermissionDenied:
            self.warn("チームのロールを読む権限がないため、ロールは書き出しません")
            return []
        out = []
        for tid in teams:
            t = self.by_id["teams"][tid]
            for r in roles.get(tid, []):
                kind = ROLE_KIND.get(str(r.get("type") or "").replace(" ", "").lower())
                if kind is None:
                    self.warn(f"チーム {t['name']} のロール「{r.get('role')}」は、対象の種類（{r.get('type')}）を扱えないため書き出しません")
                    continue
                if kind != "organization" and (kind, r.get("id")) not in self.inc:
                    continue  # 対象を移行しない（plan で警告済み）
                if kind == "organization" and ("organization", r.get("id")) not in self.inc:
                    continue
                out.append(
                    {
                        "team": t["name"],
                        "team_organization": self.org_name(t.get("organization")),
                        "role_definition": r.get("role"),
                        "object_type": kind,
                        "object_name": self._object_name(kind, r.get("id")) or r.get("name"),
                        "object_organization": self._object_org(kind, r.get("id")),
                    }
                )
        return out

    def _object_name(self, kind, oid):
        """ロールの対象の名前。修正シートで名前を直したときも、直したあとの名前にする。"""
        plural = OBJECT_PLURAL.get(kind)
        return self.name(plural, oid) if plural in self.by_id else None

    def _renamed(self, kind, name):
        """修正シートで直した組織の名前（名前だけで持っている参照のため）。"""
        res = getattr(self.plan, "modifications", None)
        if res is None or not isinstance(name, str):
            return name
        return res.renames.get(kind, {}).get(name, name)

    def _object_org(self, kind, oid):
        plural = {
            "job_template": "job_templates",
            "workflow_job_template": "workflow_job_templates",
            "project": "projects",
            "inventory": "inventories",
            "credential": "credentials",
            "execution_environment": "execution_environments",
        }.get(kind)
        if not plural:
            return None
        x = self.by_id[plural].get(oid) or {}
        return self.org_name(x.get("organization"))

    # ------------------------------------------------------------ 認証情報

    def credential_types(self):
        out = []
        for tid in self.ids("credential_type"):
            t = self.all_cred_types.get(tid)
            if not t:
                continue
            row = {"name": t["name"], "kind": t.get("kind")}
            _put(row, "description", t.get("description"))
            row["inputs"] = t.get("inputs") or {}
            row["injectors"] = t.get("injectors") or {}
            out.append(row)
        return out

    def credentials(self):
        out = []
        sources = self._credential_input_sources()
        for cid in self.ids("credential"):
            c = self.by_id["credentials"].get(cid)
            if not c:
                continue
            ctype = self.all_cred_types.get(c.get("credential_type")) or {}
            secret_fields = {f.get("id") for f in (ctype.get("inputs") or {}).get("fields", []) if f.get("secret")}
            inputs = {}
            for k, v in (c.get("inputs") or {}).items():
                if k in secret_fields or v == ENCRYPTED:
                    inputs[k] = self._vault_ref("vault_credentials", c["name"], k)
                else:
                    inputs[k] = v
            row = {"name": c["name"], "credential_type": ctype.get("name") or _sf(c, "credential_type", "name")}
            _put(row, "organization", self.org_name(c.get("organization")))
            _put(row, "description", c.get("description"))
            row["inputs"] = inputs
            out.append(row)
            if not c.get("organization"):
                self.warn(
                    f"認証情報 {c['name']} は組織に属していません（移行元では作成者の個人の持ち物）。"
                    "移行先で作るには持ち主（ユーザー、チーム、組織）が必要なため、適用するときに持ち主を決めてください"
                )
            if cid in sources:
                self.warn(f"認証情報 {c['name']} は、外部の秘密情報管理（{', '.join(sources[cid])}）から値を取っています。この連携は書き出さないため、移行先で設定し直してください")
        return out

    def _credential_input_sources(self):
        try:
            path = self.client.layout.path("controller", "credential_input_sources/")
            out = defaultdict(list)
            for s in self.client.paginate(path):
                out[s.get("target_credential")].append(_sf(s, "source_credential", "name") or str(s.get("source_credential")))
            return out
        except (PermissionDenied, ApiError):
            return {}

    def _vault_ref(self, var, owner, field):
        self.vault[var].setdefault(owner, {})[field] = ""
        owner_q = owner.replace("\\", "\\\\").replace("'", "\\'")
        return "{{ " + f"{var}['{owner_q}']['{field}']" + " }}"

    # ------------------------------------------------------------ 実行環境・プロジェクト

    def execution_environments(self):
        out = []
        for eid in self.ids("execution_environment"):
            e = self.by_id["execution_environments"].get(eid)
            if not e:
                continue
            row = {"name": e["name"], "image": e.get("image")}
            _put(row, "organization", self.org_name(e.get("organization")))
            _put(row, "description", e.get("description"))
            _put(row, "pull", e.get("pull"))
            _put(row, "credential", self.name("credentials", e.get("credential")))
            self.mapping["execution_environment_images"].add(e.get("image"))
            out.append(row)
        return out

    def projects(self):
        out = []
        for pid in self.ids("project"):
            p = self.by_id["projects"].get(pid)
            if not p:
                continue
            row = {"name": p["name"], "organization": self.org_name(p.get("organization"))}
            _put(row, "description", p.get("description"))
            for f in PROJECT_FIELDS:
                _put(row, f, p.get(f))
            if row.get("scm_type") is None:
                row["scm_type"] = "manual"
            _put(row, "credential", self.name("credentials", p.get("credential")))
            _put(row, "signature_validation_credential", self.name("credentials", p.get("signature_validation_credential")))
            _put(row, "default_environment", self.name("execution_environments", p.get("default_environment")))
            if p.get("scm_url"):
                self.mapping["scm_urls"].add(p["scm_url"])
            if row["scm_type"] == "manual":
                self.warn(f"プロジェクト {p['name']} は手動（manual）です。Playbook のファイルは書き出さないため、移行先のサーバーに配置してください")
            out.append(row)
        return out

    # ------------------------------------------------------------ インベントリ

    def inventories(self):
        out = []
        for iid in self.ids("inventory"):
            i = self.by_id["inventories"].get(iid)
            if not i:
                continue
            row = {"name": i["name"], "organization": self.org_name(i.get("organization"))}
            _put(row, "description", i.get("description"))
            _put(row, "kind", i.get("kind"))
            _put(row, "host_filter", i.get("host_filter"))
            _put(row, "variables", i.get("variables") if i.get("variables") not in ("", "---", "{}") else None)
            if i.get("prevent_instance_group_fallback") and self.inventory_instance_groups:
                row["prevent_instance_group_fallback"] = True
            if i.get("kind") == "constructed":
                url = (i.get("related") or {}).get("input_inventories")
                if url:
                    row["input_inventories"] = [self.name("inventories", x["id"]) or x["name"] for x in self.get_list(url)]
            if self.inventory_instance_groups:
                _put(row, "instance_groups", self.instance_groups(i))
            else:
                url = (i.get("related") or {}).get("instance_groups")
                groups = [g["name"] for g in self.get_list(url)] if url else []
                if groups or i.get("prevent_instance_group_fallback"):
                    self.removed_inventory_instance_groups.append(
                        {
                            "inventory": i["name"],
                            "organization": row["organization"],
                            "instance_groups": groups,
                            "prevent_instance_group_fallback": bool(i.get("prevent_instance_group_fallback")),
                        }
                    )
            out.append(row)
        if self.removed_inventory_instance_groups:
            names = "、".join(f"{r['inventory']}（{'、'.join(r['instance_groups']) or 'なし'}）" for r in self.removed_inventory_instance_groups)
            self.warn(
                f"インベントリ {len(self.removed_inventory_instance_groups)} 件のインスタンスグループを書き出しませんでした（--no-inventory-instance-groups）: {names}。"
                "移行先では、テンプレート、組織、既定のインスタンスグループの順に使われます。必要なら移行のあとに付け直してください（manifest.yml の removed_inventory_instance_groups に記録）"
            )
        return out

    def inventory_sources(self):
        out = []
        for sid in self.ids("inventory_source"):
            s = self.by_id["inventory_sources"].get(sid)
            if not s:
                continue
            inv = self.by_id["inventories"].get(s.get("inventory")) or {}
            row = {"name": s["name"], "inventory": inv.get("name"), "organization": self.org_name(inv.get("organization"))}
            _put(row, "description", s.get("description"))
            for f in SOURCE_FIELDS:
                _put(row, f, s.get(f))
            _put(row, "source_project", self.name("projects", s.get("source_project")))
            _put(row, "credential", self.name("credentials", s.get("credential")))
            _put(row, "execution_environment", self.name("execution_environments", s.get("execution_environment")))
            out.append(row)
        return out

    def hosts_and_groups(self):
        """インベントリソースのない通常のインベントリだけ、ホストとグループを書き出す（R14-4）。"""
        with_source = {s.get("inventory") for s in self.ctx.items("inventory_sources")}
        hosts, groups = [], []
        for iid in self.ids("inventory"):
            i = self.by_id["inventories"].get(iid)
            if not i or i.get("kind") or iid in with_source:
                continue
            rel = i.get("related") or {}
            for h in self.get_list(rel.get("hosts")) if rel.get("hosts") else []:
                row = {"name": h["name"], "inventory": i["name"]}
                _put(row, "description", h.get("description"))
                row["enabled"] = h.get("enabled", True)
                _put(row, "variables", h.get("variables") if h.get("variables") not in ("", "---", "{}") else None)
                hosts.append(row)
            for g in self.get_list(rel.get("groups")) if rel.get("groups") else []:
                grel = g.get("related") or {}
                row = {"name": g["name"], "inventory": i["name"]}
                _put(row, "description", g.get("description"))
                _put(row, "variables", g.get("variables") if g.get("variables") not in ("", "---", "{}") else None)
                ghosts = [x["name"] for x in self.get_list(grel["hosts"])] if grel.get("hosts") else []
                children = [x["name"] for x in self.get_list(grel["children"])] if grel.get("children") else []
                _put(row, "hosts", ghosts or None)
                _put(row, "children", children or None)
                groups.append(row)
        return hosts, groups

    # ------------------------------------------------------------ テンプレート

    def survey(self, t):
        url = (t.get("related") or {}).get("survey_spec")
        if not url:
            return None
        try:
            spec = self.client.get(url)
        except (PermissionDenied, ApiError):
            return None
        if not spec or not spec.get("spec"):
            return None
        for q in spec.get("spec", []):
            if q.get("type") == "password" and q.get("default") == ENCRYPTED:
                q["default"] = ""
                self.warn(f"テンプレート {t['name']} のサーベイの質問「{q.get('question_name')}」はパスワードの既定値を持っています。値は書き出さないため、移行先で入れ直してください")
        return spec

    def job_templates(self):
        out = []
        for tid in self.ids("job_template"):
            t = self.by_id["job_templates"].get(tid)
            if not t:
                continue
            row = {"name": t["name"]}
            _put(row, "organization", self.org_name(t.get("organization")))
            _put(row, "description", t.get("description"))
            _put(row, "project", _sf(t, "project", "name") or self.name("projects", t.get("project")))
            _put(row, "inventory", _sf(t, "inventory", "name") or self.name("inventories", t.get("inventory")))
            creds = [c.get("name") or self.name("credentials", c.get("id")) for c in (_sf(t, "credentials") or [])]
            _put(row, "credentials", creds or None)
            _put(row, "execution_environment", _sf(t, "execution_environment", "name") or self.name("execution_environments", t.get("execution_environment")))
            for f in JT_FIELDS:
                _put(row, f, t.get(f))
            for f in JT_ASK:
                if t.get(f):
                    row[f] = True
            _put(row, "webhook_credential", self.name("credentials", t.get("webhook_credential")))
            _put(row, "survey_spec", self.survey(t))
            _put(row, "instance_groups", self.instance_groups(t))
            out.append(row)
        return out

    def workflow_job_templates(self):
        nodes_by_wf = defaultdict(list)
        for n in self.ctx.items("workflow_job_template_nodes"):
            nodes_by_wf[n.get("workflow_job_template")].append(n)
        out = []
        for wid in self.ids("workflow_job_template"):
            w = self.by_id["workflow_job_templates"].get(wid)
            if not w:
                continue
            row = {"name": w["name"]}
            _put(row, "organization", self.org_name(w.get("organization")))
            _put(row, "description", w.get("description"))
            _put(row, "inventory", _sf(w, "inventory", "name") or self.name("inventories", w.get("inventory")))
            for f in WF_FIELDS:
                _put(row, f, w.get(f))
            for f in WF_ASK:
                if w.get(f):
                    row[f] = True
            _put(row, "webhook_credential", self.name("credentials", w.get("webhook_credential")))
            _put(row, "survey_spec", self.survey(w))
            nodes = sorted(nodes_by_wf.get(wid, []), key=lambda n: n["id"])
            row["workflow_nodes"] = self._nodes(w, nodes)
            # 既存のノードを消してから作り直す（移行先に古いノードが残らないように）
            row["destroy_current_nodes"] = True
            out.append(row)
        return out

    def _nodes(self, w, nodes):
        ident = {n["id"]: (n.get("identifier") or str(n["id"])) for n in nodes}
        out = []
        for n in nodes:
            node = {"identifier": ident[n["id"]]}
            ujt = n.get("unified_job_template")
            utype, uname = self._resolve_ujt(n)
            if ujt is None:
                self.warn(f"ワークフロー {w['name']} のノード {node['identifier']} はテンプレートがないため、空のノードとして書き出します")
            elif utype == "workflow_approval":
                node["unified_job_template"] = {"name": uname, "type": "workflow_approval"}
                desc = _sf(n, "unified_job_template", "description")
                _put(node["unified_job_template"], "description", desc)
                timeout = self._approval_timeout(ujt)
                if timeout is not None:
                    node["unified_job_template"]["timeout"] = timeout
            else:
                target = {"name": uname, "type": utype}
                org = self._ujt_org(utype, ujt)
                if utype == "inventory_source":
                    src = self.by_id["inventory_sources"].get(ujt) or {}
                    inv = self.by_id["inventories"].get(src.get("inventory")) or {}
                    target["inventory"] = {"organization": {"name": self.org_name(inv.get("organization"))}}
                elif org:
                    target["organization"] = {"name": org}
                node["unified_job_template"] = target
            for f in NODE_PROMPTS:
                _put(node, f, n.get(f))
            if n.get("extra_data"):
                node["extra_data"] = n["extra_data"]
            if n.get("inventory"):
                inv = self.by_id["inventories"].get(n["inventory"]) or {}
                node["inventory"] = {"name": inv.get("name") or _sf(n, "inventory", "name"), "organization": {"name": self.org_name(inv.get("organization"))}}
            if n.get("all_parents_must_converge"):
                node["all_parents_must_converge"] = True
            related = {}
            for key in ("success_nodes", "failure_nodes", "always_nodes"):
                ids = [x for x in n.get(key) or [] if x in ident]
                if ids:
                    related[key] = [{"identifier": ident[x]} for x in ids]
            cred_url = (n.get("related") or {}).get("credentials")
            if cred_url:
                creds = self.get_list(cred_url)
                if creds:
                    related["credentials"] = [
                        {"name": self.name("credentials", c["id"]) or c["name"], "organization": {"name": self.org_name(c.get("organization"))}} for c in creds
                    ]
            if related:
                node["related"] = related
            out.append(node)
        return out

    def _resolve_ujt(self, obj):
        """ノードやスケジュールが指すテンプレートの種類と名前。summary_fields がなければ ID から引く。"""
        oid = obj.get("unified_job_template")
        utype = UJT_TYPE.get(_sf(obj, "unified_job_template", "unified_job_type"))
        uname = _sf(obj, "unified_job_template", "name")
        if oid is not None and (utype is None or uname is None):
            for kind, plural in (("job_template", "job_templates"), ("workflow_job_template", "workflow_job_templates"), ("project", "projects"), ("inventory_source", "inventory_sources")):
                x = self.by_id[plural].get(oid)
                if x:
                    return utype or kind, uname or x["name"]
        return utype, uname

    def _ujt_org(self, utype, oid):
        plural = {"job_template": "job_templates", "workflow_job_template": "workflow_job_templates", "project": "projects"}.get(utype)
        if not plural:
            return None
        x = self.by_id[plural].get(oid) or {}
        return self.org_name(x.get("organization"))

    def _approval_timeout(self, ujt_id):
        try:
            t = self.client.get(self.client.layout.path("controller", f"workflow_approval_templates/{ujt_id}/"))
            return t.get("timeout")
        except (PermissionDenied, ApiError):
            return None

    def schedules(self):
        out = []
        for sid in self.ids("schedule"):
            s = self.by_id["schedules"].get(sid)
            if not s:
                continue
            ujt = s.get("unified_job_template")
            utype, uname = self._resolve_ujt(s)
            row = {"name": s["name"], "unified_job_template": uname, "rrule": s.get("rrule"), "enabled": bool(s.get("enabled"))}
            _put(row, "organization", self._ujt_org(utype, ujt))
            _put(row, "description", s.get("description"))
            if s.get("extra_data"):
                row["extra_data"] = s["extra_data"]
            _put(row, "inventory", self.name("inventories", s.get("inventory")))
            _put(row, "execution_environment", self.name("execution_environments", s.get("execution_environment")))
            for f in SCHEDULE_PROMPTS:
                _put(row, f, s.get(f))
            out.append(row)
        return out

    # ------------------------------------------------------------ Authentication Method

    def authenticators(self):
        from .resources_extra import fetch_authenticator_maps, fetch_authenticators

        from .plan import local_map_message
        from .resources_extra import local_authenticator_ids

        ids = set(self.ids("authenticator"))
        local = local_authenticator_ids(self.ctx)  # ローカル認証のマッピングも書き出す（R12-15）
        if not ids and not local:
            return [], []
        auths = {a["id"]: a for a in fetch_authenticators(self.ctx)}
        out = []
        legacy = self.client.layout.flavor != "gateway"
        for aid in sorted(ids - local):
            a = auths.get(aid)
            if not a:
                continue
            conf, masked = sanitize(a.get("configuration") or {})
            for key in masked:
                if "." in key or "[" in key:
                    self.warn(f"Authentication Method {a['name']} の設定 {key} は入れ子の秘密の値です。移行先で設定し直してください")
                    continue
                conf[key] = self._vault_ref("vault_authenticators", a["name"], key)
            atype = a.get("type")
            if legacy:
                atype = "ansible_base.authentication.authenticator_plugins.ldap"
                for k in ("ORGANIZATION_MAP", "TEAM_MAP", "USER_FLAGS_BY_GROUP", "REQUIRE_GROUP", "DENY_GROUP"):
                    conf.pop(k, None)
            row = {"name": a["name"], "type": atype}
            if a.get("enabled") is not None:
                row["enabled"] = bool(a.get("enabled"))
            for f in ("order", "create_objects", "remove_users"):
                if a.get(f) is not None:
                    row[f] = a[f]
            row["configuration"] = conf
            out.append(row)
        maps = []
        names = {aid: auths[aid]["name"] for aid in ids | local if aid in auths}
        for m in fetch_authenticator_maps(self.ctx):
            if m.get("authenticator") not in names:
                continue
            if m["authenticator"] in local:
                self.warn(local_map_message(m.get("name"), names[m["authenticator"]]))
            row = {"name": m.get("name"), "authenticator": names[m["authenticator"]], "map_type": m.get("map_type")}
            for f in ("organization", "team", "role", "revoke", "order"):
                v = m.get(f)
                if isinstance(v, int) and f in ("organization", "team"):
                    v = self.name("organizations" if f == "organization" else "teams", v) or _sf(m, f, "name") or v
                elif f == "organization":
                    v = self._renamed(f, v)
                elif f == "team":
                    from .modifications import rename_team

                    v = rename_team(getattr(self.plan, "modifications", None), v, m.get("organization"))
                _put(row, f, v)
            triggers, masked = sanitize(m.get("triggers") or {})
            row["triggers"] = triggers
            maps.append(row)
            if legacy:
                self.warn(f"マッピング {row['name']} は AAP 2.4 以前の形式です。移行先（2.5 以降）の条件（triggers）の形に書き直してください")
        return out, maps

    # ------------------------------------------------------------ 全体

    def build(self):
        orgs, org_settings = self.organizations()
        refs = {(kind, name): list(users) for (kind, _, name), users in self.plan.installer_refs.items()}
        for ee, users in self.installer_org_refs.items():
            refs.setdefault(("execution_environment", ee), []).extend(users)
        for (kind, name), users in sorted(refs.items()):
            self.warn(installer_message(kind, name, users))
        hosts, groups = self.hosts_and_groups()
        auths, maps = self.authenticators()
        data = {
            "aap_organizations": orgs,
            "aap_teams": self.teams(),
            "aap_credential_types": self.credential_types(),
            "aap_credentials": self.credentials(),
            "aap_execution_environments": self.execution_environments(),
            "aap_organization_settings": org_settings,
            "aap_projects": self.projects(),
            "aap_inventories": self.inventories(),
            "aap_inventory_sources": self.inventory_sources(),
            "aap_hosts": hosts,
            "aap_groups": groups,
            "aap_job_templates": self.job_templates(),
            "aap_workflow_job_templates": self.workflow_job_templates(),
            "aap_schedules": self.schedules(),
            "aap_team_roles": self.team_roles(),
            "aap_authenticators": auths,
            "aap_authenticator_maps": maps,
        }
        self._check_duplicate_names(data)
        res = getattr(self.plan, "modifications", None)
        for org in (res.new_orgs if res else []):
            self.warn(f"組織 {org} は移行元になく、修正シートで指定したため、新しく作ります。チームのロールや組織の設定（既定の実行環境など）は、移行先で設定してください")
        return mark_unsafe(data)

    def _check_duplicate_names(self, data):
        for var in ("aap_projects", "aap_inventories", "aap_job_templates", "aap_workflow_job_templates", "aap_credentials"):
            seen = defaultdict(list)
            for r in data[var]:
                seen[r["name"]].append(r.get("organization"))
            for name, orgs in seen.items():
                if len(orgs) > 1:
                    self.warn(
                        f"{var} に同じ名前「{name}」が {len(orgs)} 件あります（組織: {', '.join(str(o) for o in orgs)}）。"
                        "名前で参照するとき、組織を指定しないと取り違えるおそれがあります"
                    )


def write(outdir, data, exporter, manifest):
    os.makedirs(outdir, exist_ok=True)
    try:
        os.chmod(outdir, 0o700)
    except OSError:
        pass
    written = []
    host = manifest["source"]["host"]
    stamp = manifest["exported_at"]

    def save(fname, content):
        path = os.path.join(outdir, fname)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(path, 0o600)
        written.append(fname)

    for fname, var, module in FILES:
        rows = data[var]
        header = [
            f"aapstats {__version__} export",
            f"移行元: {host}",
            f"書き出した日時: {stamp}",
            f"モジュール: {module}" if module else "モジュール: なし（対象を ID で指定するモジュールのため、適用するときに名前から ID を引く）",
            f"件数: {len(rows)}",
        ]
        save(fname, dumps({var: rows}, header=header))

    vault = {k: v for k, v in exporter.vault.items()}
    save(
        "vault_template.yml",
        dumps(
            vault,
            header=[
                "Vault に入れる秘密の値のひな形（値は空）",
                "値を入れてから ansible-vault encrypt で暗号化してください。このファイルのまま使わないでください",
            ],
        ),
    )
    mapping = {k: sorted(x for x in v if x) for k, v in exporter.mapping.items()}
    save(
        "mapping_values.yml",
        dumps(
            mapping,
            header=["環境によって変わる値の一覧（移行元の値）", "移行先の値への置き換えの対応表を作るときに使ってください（R11-4）"],
        ),
    )
    manifest = dict(manifest, warnings=exporter.warnings, files=written + ["manifest.yml"])
    save("manifest.yml", dumps(manifest, header=["書き出しの記録（判断の一覧、移行元、書き出した日時、plan のサマリー）"]))
    return written + ["manifest.yml"]


def build_manifest(client, plan, summary, sheets, modification_sheets=None, modifications=None):
    decisions = []
    for (kind, oid), inc in sorted(plan.included.items()):
        if inc.by_human:
            decisions.append({"type": kind, "id": oid, "name": inc.name, "decision": "移行", "decision_reason": inc.decision_reason, "decided_by": inc.decided_by})
    for s in plan.skipped:
        decisions.append({"type": s["resource_type"], "id": s["id"], "name": s["name"], "decision": "移行しない", "decision_reason": s.get("decision_reason", ""), "decided_by": s.get("decided_by", "")})
    return {
        "aapstats_version": __version__,
        "exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": {"host": client.settings.host, "profile": client.settings.profile, "api_layout": client.layout.flavor},
        "decision_sheets": list(sheets),
        "summary": summary,
        "decisions": decisions,
        "modification_sheets": list(modification_sheets or []),
        "modifications": [
            {k: m[k] for k in ("kind", "id", "name", "field", "before", "after", "modification_reason", "modified_by_person", "migrated")} for m in (modifications or [])
        ],
    }

