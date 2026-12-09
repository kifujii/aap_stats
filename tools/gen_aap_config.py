"""aap-config の雛形の playbook（aapstats/templates/aap-config/playbooks/）を生成する。

playbook を直すときは、このスクリプトを直してから実行する:
    python3 tools/gen_aap_config.py
"""

import os

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "aapstats", "templates", "aap-config", "playbooks")

HEADER = """---
# {title}
# 単独でも実行できる:
#   ansible-playbook playbooks/{fname} -e aap_env=<環境名> --ask-vault-pass
# 指定した名前のリソースだけを流す:
#   -e '{{"aap_only": ["名前1", "名前2"]}}'
- name: "{title}"
  hosts: localhost
  gather_facts: false
  vars_files:
    - ../env/{{{{ aap_env }}}}/connection.yml
    - ../env/{{{{ aap_env }}}}/mapping.yml
    - ../objects/{objfile}
    # 秘密の値。最初に見つかったファイルを読む（AAP のジョブでは、暗号化してコミットした vault.enc.yml を読む）
    - - ../env/{{{{ aap_env }}}}/vault.yml
      - ../env/{{{{ aap_env }}}}/vault.enc.yml
      - ../env/no_vault.yml
  module_defaults:
    group/ansible.controller.controller:
      controller_host: "{{{{ aap_hostname }}}}"
      controller_oauthtoken: "{{{{ aap_token }}}}"
      validate_certs: "{{{{ aap_validate_certs }}}}"
    group/ansible.platform.gateway:
      aap_hostname: "{{{{ aap_hostname }}}}"
      aap_token: "{{{{ aap_token }}}}"
      aap_validate_certs: "{{{{ aap_validate_certs }}}}"
  tasks:
"""

LOOP = """    loop: "{{{{ {var} if not (aap_only | default([])) else ({var} | selectattr('name', 'in', aap_only) | list) }}}}"
    loop_control:
      label: "{label}"
"""


def p(name, expr=None):
    """モジュールの引数 1 つ。値がなければ省く。"""
    return f'      {name}: "{{{{ {expr or "item." + name} | default(omit) }}}}"\n'


def yaml_dict(name):
    """AAP の API は変数を YAML の文字列で返すが、モジュールは辞書で受け取るため変換する。
    !unsafe を付けた文字列は、from_yaml で変換したあとも中の {{ }} が展開されない（EE で確認済み）。"""
    return (
        f"      {name}: \"{{{{ (((item.{name} | from_yaml) or {{}}) if item.{name} is string else item.{name})"
        f" if item.{name} is defined else omit }}}}\"\n"
    )


def mapped(name, table):
    """置き換えの対応表（aap_mapping.<table>）にあれば置き換える。"""
    return f"      {name}: \"{{{{ (aap_mapping.{table}[item.{name}] | default(item.{name})) if item.{name} is defined else omit }}}}\"\n"


def mapped_list(name, table):
    return (
        f"      {name}: \"{{{{ (item.{name} | map('extract', dict(item.{name} | zip(item.{name})) | combine(aap_mapping.{table})) | list)"
        f" if item.{name} is defined else omit }}}}\"\n"
    )


def indent(text):
    return "".join(("  " + line) if line.strip() else line for line in text.splitlines(True))


def T(title, module, params, var, label="{{ item.name }}", extra=""):
    lines = f"- name: \"{title}\"\n  {module}:\n" + "".join("  " + x[4:] if x.startswith("    ") else x for x in params)
    lines += extra
    lines += f"  loop: \"{{{{ {var} if not (aap_only | default([])) else ({var} | selectattr('name', 'in', aap_only) | list) }}}}\"\n"
    lines += f"  loop_control:\n    label: \"{label}\"\n"
    return indent(lines)


ASK_JT = [
    "ask_credential_on_launch", "ask_diff_mode_on_launch", "ask_execution_environment_on_launch", "ask_forks_on_launch",
    "ask_instance_groups_on_launch", "ask_inventory_on_launch", "ask_job_slice_count_on_launch", "ask_job_type_on_launch",
    "ask_labels_on_launch", "ask_limit_on_launch", "ask_scm_branch_on_launch", "ask_skip_tags_on_launch", "ask_tags_on_launch",
    "ask_timeout_on_launch", "ask_variables_on_launch", "ask_verbosity_on_launch",
]
ASK_WF = ["ask_inventory_on_launch", "ask_labels_on_launch", "ask_limit_on_launch", "ask_scm_branch_on_launch", "ask_skip_tags_on_launch", "ask_tags_on_launch", "ask_variables_on_launch"]

# インベントリソースは、同期するまでホストを取り込まない。作ったあとに一度同期し、終わるまで待つ
# （移行元でワークフローの同期ノードや「起動時に更新」に頼っていた場合も、移行直後からホストがあるようにする）
INVENTORY_SYNC = """  - name: "インベントリソースを同期する（ホストを取り込む）"
    ansible.controller.inventory_source_update:
      name: "{{ item.name }}"
      inventory: "{{ item.inventory }}"
      organization: "{{ item.organization | default(omit) }}"
      wait: true
      timeout: "{{ aap_inventory_sync_timeout | default(600) }}"
    when: (aap_sync_inventory_sources | default(true) | bool) and not ansible_check_mode
    loop: "{{ aap_inventory_sources if not (aap_only | default([])) else (aap_inventory_sources | selectattr('name', 'in', aap_only) | list) }}"
    loop_control:
      label: "{{ item.inventory }} / {{ item.name }}"
"""



def empty_check(var, field, where):
    """空の値（"")が残っていれば、適用の前に止めるタスク。値そのものは画面に出さない。"""
    return f"""  - name: "空の値が残っていないか確かめる（vault.yml と mapping.yml の入れ忘れ）"
    ansible.builtin.assert:
      that: aap_empty_values | length == 0
      fail_msg: "値が空です: {{{{ aap_empty_values | join('、') }}}}。{where}"
      success_msg: "空の値はありません"
      quiet: true
    vars:
      aap_empty_values: >-
        {{%- set out = [] -%}}{{%- for c in {var} | default([]) -%}}
        {{%- for k, v in ({field}).items() -%}}{{%- if v is string and v == '' -%}}{{%- set _ = out.append(c.name ~ ' の ' ~ k) -%}}{{%- endif -%}}{{%- endfor -%}}
        {{%- endfor -%}}{{{{ out }}}}
    no_log: false
"""


EMPTY_CREDENTIALS = empty_check(
    "aap_credentials",
    "(c.inputs | default({})) | combine(aap_mapping.credential_inputs[c.name] | default({}))",
    "秘密の値は env/<環境名>/vault.yml に、秘密でない値（デプロイトークンのユーザー名など）は mapping.yml の credential_inputs に入れてください",
)
EMPTY_AUTHENTICATORS = empty_check(
    "aap_authenticators",
    "c.configuration | default({})",
    "秘密の値は env/<環境名>/vault.yml の vault_authenticators に入れてください",
)

PLAYBOOKS = [
    ("01_organizations.yml", "組織を作る", "01_organizations.yml", [
        T("組織", "ansible.platform.organization", [p("name"), p("description")], "aap_organizations"),
    ]),
    ("02_teams.yml", "チームを作る", "02_teams.yml", [
        T("チーム", "ansible.platform.team", [p("name"), p("organization"), p("description")], "aap_teams", "{{ item.organization }} / {{ item.name }}"),
    ]),
    ("03_credential_types.yml", "カスタム認証情報タイプを作る", "03_credential_types.yml", [
        T("認証情報タイプ", "ansible.controller.credential_type", [p("name"), p("description"), p("kind"), p("inputs"), p("injectors")], "aap_credential_types"),
    ]),
    ("04_credentials.yml", "認証情報を作る（秘密の値は Vault から）", "04_credentials.yml", [
        EMPTY_CREDENTIALS,
        T("認証情報", "ansible.controller.credential", [p("name"), p("credential_type"),
          # 組織に属さない認証情報は、環境ごとに決めた持ち主（aap_credential_default_owner）で作る
          "      organization: \"{{ item.organization | default(aap_credential_default_owner.organization | default(omit)) }}\"\n",
          "      user: \"{{ omit if item.organization is defined else (aap_credential_default_owner.user | default(omit)) }}\"\n",
          "      team: \"{{ omit if item.organization is defined else (aap_credential_default_owner.team | default(omit)) }}\"\n",
          p("description"),
          # 環境によって変わる入力値（GitLab のユーザー名など）は、mapping.yml の credential_inputs で上書きする
          "      inputs: \"{{ (item.inputs | default({})) | combine(aap_mapping.credential_inputs[item.name] | default({})) }}\"\n",
          # チェックモード（E-8）では、比べられない秘密の値を比べない（秘密の値だけの違いでは changed にしない）
          "      update_secrets: \"{{ not ansible_check_mode }}\"\n"],
          "aap_credentials", extra="  no_log: \"{{ aap_no_log | default(true) }}\"\n"),
    ]),
    ("05_execution_environments.yml", "実行環境を作る", "05_execution_environments.yml", [
        T("実行環境", "ansible.controller.execution_environment", [p("name"), mapped("image", "execution_environment_images"), p("organization"), p("description"), p("pull"), p("credential")], "aap_execution_environments"),
    ]),
    ("06_organization_settings.yml", "組織の設定（既定の実行環境、Galaxy 認証情報、インスタンスグループ）", "06_organization_settings.yml", [
        T("組織の設定", "ansible.controller.organization", [p("name"), p("default_environment"), p("galaxy_credentials"), mapped_list("instance_groups", "instance_groups"), p("max_hosts")], "aap_organization_settings"),
    ]),
    ("07_projects.yml", "プロジェクトを作る（同期の完了を待つ）", "07_projects.yml", [
        T("プロジェクト", "ansible.controller.project", [p(x) for x in ["name", "organization", "description", "scm_type"]] + [mapped("scm_url", "scm_urls")]
          + [p(x) for x in ["scm_branch", "scm_refspec", "scm_clean", "scm_delete_on_update", "scm_track_submodules", "scm_update_on_launch", "scm_update_cache_timeout", "allow_override", "timeout", "local_path", "credential", "signature_validation_credential", "default_environment"]]
          + ["      wait: true\n"], "aap_projects"),
    ]),
    ("08_inventories.yml", "インベントリを作る", "08_inventories.yml", [
        # kind は空（通常のインベントリ）でも渡す。省くと AAP の '' と違うと判定され、チェックモードで changed になる
        T("インベントリ", "ansible.controller.inventory", [p(x) for x in ["name", "organization", "description"]] + ["      kind: \"{{ item.kind | default('') }}\"\n", p("host_filter")] + [yaml_dict("variables")] + [p(x) for x in ["prevent_instance_group_fallback", "input_inventories"]] + [mapped_list("instance_groups", "instance_groups")], "aap_inventories"),
    ]),
    ("09_inventory_sources.yml", "インベントリソースを作る", "09_inventory_sources.yml", [
        T("インベントリソース", "ansible.controller.inventory_source", [p(x) for x in ["name", "inventory", "organization", "description", "source", "source_path"]] + [yaml_dict("source_vars")] + [p(x) for x in ["overwrite", "overwrite_vars", "update_on_launch", "update_cache_timeout", "timeout", "verbosity", "enabled_var", "enabled_value", "host_filter", "limit", "scm_branch", "source_project", "credential", "execution_environment"]], "aap_inventory_sources", "{{ item.inventory }} / {{ item.name }}"),
        INVENTORY_SYNC,
    ]),
    ("10_hosts.yml", "ホストを作る（インベントリソースのないインベントリ）", "10_hosts.yml", [
        T("ホスト", "ansible.controller.host", [p(x) for x in ["name", "inventory", "description", "enabled"]] + [yaml_dict("variables")], "aap_hosts", "{{ item.inventory }} / {{ item.name }}"),
    ]),
    ("11_groups.yml", "グループを作る（先にグループを作り、そのあとで子のグループを結び付ける）", "11_groups.yml", [
        T("グループ", "ansible.controller.group", [p(x) for x in ["name", "inventory", "description"]] + [yaml_dict("variables")] + [p("hosts")], "aap_groups", "{{ item.inventory }} / {{ item.name }}"),
        T("グループの子", "ansible.controller.group", [p("name"), p("inventory"), p("children")], "aap_groups | selectattr('children', 'defined') | list", "{{ item.inventory }} / {{ item.name }}"),
    ]),
    ("12_job_templates.yml", "ジョブテンプレートを作る", "12_job_templates.yml", [
        T("ジョブテンプレート", "ansible.controller.job_template",
          [p(x) for x in ["name", "organization", "description", "project", "inventory", "credentials", "execution_environment", "job_type", "playbook", "scm_branch", "forks", "limit", "verbosity", "job_tags", "skip_tags", "start_at_task", "timeout", "use_fact_cache", "host_config_key", "become_enabled", "diff_mode", "allow_simultaneous", "job_slice_count", "force_handlers", "prevent_instance_group_fallback", "webhook_service", "webhook_credential", "survey_enabled", "survey_spec"] + ASK_JT]
          + [yaml_dict("extra_vars")]
          + [mapped_list("instance_groups", "instance_groups")], "aap_job_templates"),
    ]),
    ("13_workflow_job_templates.yml", "ワークフローを作る（ノードとつながりを含む）", "13_workflow_job_templates.yml", [
        T("ワークフロー", "ansible.controller.workflow_job_template",
          [yaml_dict("extra_vars")] + [p(x) for x in ["name", "organization", "description", "inventory", "limit", "scm_branch", "job_tags", "skip_tags", "allow_simultaneous", "survey_enabled", "webhook_service", "webhook_credential", "survey_spec", "workflow_nodes", "destroy_current_nodes"] + ASK_WF],
          "aap_workflow_job_templates"),
    ]),
    ("14_schedules.yml", "スケジュールを作る", "14_schedules.yml", [
        T("スケジュール", "ansible.controller.schedule", [p(x) for x in ["name", "unified_job_template", "rrule", "enabled", "organization", "description", "extra_data", "inventory", "execution_environment", "job_type", "job_tags", "skip_tags", "limit", "diff_mode", "verbosity", "scm_branch", "forks", "timeout", "job_slice_count"]], "aap_schedules", "{{ item.unified_job_template }} / {{ item.name }}"),
    ]),
    ("16_authenticators.yml", "Authentication Method を作る（秘密の値は Vault から）", "16_authenticators.yml", [
        EMPTY_AUTHENTICATORS,
        T("Authentication Method", "ansible.platform.authenticator", [p(x) for x in ["name", "type", "enabled", "order", "create_objects", "remove_users", "configuration"]], "aap_authenticators", extra="  no_log: \"{{ aap_no_log | default(true) }}\"\n"),
    ]),
    ("17_authenticator_maps.yml", "認証のマッピングを作る", "17_authenticator_maps.yml", [
        T("認証のマッピング", "ansible.platform.authenticator_map", [p(x) for x in ["name", "authenticator", "map_type", "organization", "team", "role", "revoke", "order", "triggers"]], "aap_authenticator_maps", "{{ item.authenticator }} / {{ item.name }}"),
    ]),
]

TEAM_ROLES = """    - name: "チームのロール（対象の ID を名前から引いてから割り当てる）"
      ansible.controller.role_team_assignment:
        role_definition: "{{ item.role_definition }}"
        team: "{{ item.team }}"
        object_id: >-
          {{ lookup('ansible.controller.controller_api', aap_role_endpoints[item.object_type],
                    query_params=({'name': item.object_name} | combine({'organization__name': item.object_organization} if (item.object_organization and item.object_type != 'organization') else {})),
                    host=aap_hostname, oauth_token=aap_token, verify_ssl=aap_validate_certs,
                    return_ids=true, expect_one=true) | int }}
      loop: "{{ aap_team_roles if not (aap_only | default([])) else (aap_team_roles | selectattr('team', 'in', aap_only) | list) }}"
      loop_control:
        label: "{{ item.team }} → {{ item.role_definition }}: {{ item.object_name }}"
  vars:
    # 対象の種類 → API のエンドポイント
    aap_role_endpoints:
      job_template: job_templates
      workflow_job_template: workflow_job_templates
      project: projects
      inventory: inventories
      credential: credentials
      execution_environment: execution_environments
      organization: organizations
"""


def main(root=ROOT):
    os.makedirs(root, exist_ok=True)
    for fname, title, objfile, tasks in PLAYBOOKS:
        with open(os.path.join(root, fname), "w", encoding="utf-8") as f:
            f.write(HEADER.format(title=title, fname=fname, objfile=objfile))
            f.write("\n".join(tasks))
    with open(os.path.join(root, "15_team_roles.yml"), "w", encoding="utf-8") as f:
        f.write(HEADER.format(title="チームのロールを割り当てる", fname="15_team_roles.yml", objfile="15_team_roles.yml").replace("  tasks:\n", "  tasks:\n"))
        f.write(TEAM_ROLES.replace("\n    - name:", "\n    - name:"))
    names = [x[0] for x in PLAYBOOKS] + ["15_team_roles.yml"]
    order = sorted(names)
    with open(os.path.join(root, "apply.yml"), "w", encoding="utf-8") as f:
        f.write("---\n# すべての種類を、番号の順に適用する\n#   ansible-playbook playbooks/apply.yml -e aap_env=<環境名> --ask-vault-pass\n")
        for n in order:
            f.write(f"- name: \"{n}\"\n  ansible.builtin.import_playbook: {n}\n")


if __name__ == "__main__":
    main()
