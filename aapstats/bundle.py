"""bundle: 移行元で、gitlab-config と aap-config を組み立てる（R13-3、R13-4）。

aapstats export と aapstats gitlab-export の書き出しを、雛形（aapstats/templates/）に入れて、
移行先にそのまま運べる 2 つのディレクトリを作る。

    <出力先>/
      gitlab-config/   定義（definitions/）、プロジェクトのファイル（imports/）、env/<環境名>/
      aap-config/      定義（objects/）、env/<環境名>/（置き換えの表の下書き、Vault のひな形）
      manifest.yml     組み立ての記録と、移行先で確かめること

秘密の値は入れない。PyYAML を必須にしない（R1-4）ため、読むのは aapstats 自身が書き出した YAML の、
必要な項目だけにする。
"""

import json
import os
import re
import shutil
from datetime import datetime, timezone
from urllib.parse import urlparse

from . import __version__
from .errors import ConfigError
from .yamlout import dumps

TEMPLATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
ENV_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
GITLAB_DEFS = ("gitlab_users.yml", "gitlab_groups.yml", "gitlab_projects.yml")
OBJECT_FILE = re.compile(r"^\d\d_[a-z_]+\.yml$")
PLACEHOLDER_GITLAB = "https://移行先のGitLabのURL"
PLACEHOLDER_AAP = "https://移行先のAAPのURL"


# ---------------------------------------------------------------- 読み取り


def _lines(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().splitlines()
    except OSError as e:
        raise ConfigError(f"読めません: {path}（{e.strerror}）") from None


def _value(text):
    """aapstats が書いたスカラーの値（JSON の形の文字列か、数・真偽・null）。"""
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def read_list(path, key):
    """トップレベルの `key:` のリストを読む。要素が文字列ならその値、dict なら 1 段目のスカラーの項目だけを読む。"""
    out, inside, cur = [], False, None
    for line in _lines(path):
        if not line or line.lstrip().startswith("#") or line == "---":
            continue
        if not line.startswith(" "):
            inside = line.split(":", 1)[0] == key and line.strip() != f"{key}: []"
            continue
        if not inside:
            continue
        if line.startswith("  - "):
            rest = line[4:]
            m = re.match(r"^([A-Za-z_][\w-]*): ?(.*)$", rest)
            if m and not rest.startswith('"'):
                cur = {m.group(1): _value(m.group(2))}
                out.append(cur)
            else:
                cur = None
                out.append(_value(rest))
        elif cur is not None and line.startswith("    ") and not line.startswith("     "):
            m = re.match(r"^    ([A-Za-z_][\w-]*): ?(.*)$", line)
            if m:
                cur[m.group(1)] = _value(m.group(2))
    return out


def read_scalar(path, key, sub=None):
    """トップレベルの `key: 値`、または `key:` の下の `  sub: 値` を読む。"""
    inside = False
    for line in _lines(path):
        if not line.startswith(" "):
            name, _, rest = line.partition(":")
            if name == key:
                if sub is None:
                    return _value(rest)
                inside = True
            else:
                inside = False
            continue
        if inside and line.startswith(f"  {sub}:"):
            return _value(line.split(":", 1)[1])
    return None


def _check_export(path):
    if not os.path.isfile(os.path.join(path, "manifest.yml")) or not os.path.isfile(os.path.join(path, "mapping_values.yml")):
        raise ConfigError(f"{path} は aapstats export の書き出し先ではありません（manifest.yml と mapping_values.yml がありません）")


def _check_gitlab(path):
    missing = [f for f in ("manifest.yml",) + GITLAB_DEFS if not os.path.isfile(os.path.join(path, f))]
    if missing:
        raise ConfigError(f"{path} は aapstats gitlab-export の書き出し先ではありません（{', '.join(missing)} がありません）")


# ---------------------------------------------------------------- URL の置き換え


def _split_repo(url):
    """リポジトリの URL を（ホスト, パス）に分ける。https と ssh（git@host:path、ssh://）に対応する。"""
    m = re.match(r"^[\w.-]+@([\w.-]+):(.+)$", url)
    if m:
        return m.group(1), m.group(2)
    p = urlparse(url)
    return p.hostname or "", p.path.lstrip("/")


def map_scm_urls(urls, source_gitlab, target_gitlab):
    """移行元の GitLab のリポジトリの URL を、移行先の URL に置き換える。

    戻り値: (置き換えの表, 移行元の GitLab のプロジェクトのパスの一覧, 置き換えなかった URL の一覧)
    """
    src_host = urlparse(source_gitlab).hostname if source_gitlab else None
    base = target_gitlab.rstrip("/")
    table, paths, other = {}, [], []
    for u in urls:
        host, path = _split_repo(u)
        if not src_host or host != src_host:
            other.append(u)
            continue
        project = path.strip("/").removesuffix(".git")
        paths.append(project)
        table[u] = f"{base}/{project}.git"
    return table, paths, other


# ---------------------------------------------------------------- 書き出し


def _copy_template(name, dest):
    shutil.copytree(os.path.join(TEMPLATES, name), dest, ignore=shutil.ignore_patterns("__pycache__", "_template"))


def _write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, mode)


def _q(s):
    return json.dumps(s, ensure_ascii=False)


def _gitlab_connection(url):
    return f"""---
# 移行先の GitLab（aapstats bundle が作成）
gitlab_url: {url}
gitlab_validate_certs: true
# 管理者のトークン（スコープ api）。Vault（vault_gitlab_token）か、環境変数 GITLAB_TOKEN から読む
gitlab_token: "{{{{ vault_gitlab_token | default(lookup('ansible.builtin.env', 'GITLAB_TOKEN'), true) }}}}"
"""


def _aap_connection(url):
    return f"""---
# 移行先の AAP（aapstats bundle が作成）
aap_hostname: {url}
aap_validate_certs: true
# トークン（Write スコープ）。Vault（vault_aap_token）か、環境変数 AAP_TOKEN から読む。
# AAP のジョブとして流すときは、「Red Hat Ansible Automation Platform」の認証情報が AAP_TOKEN を渡す
aap_token: "{{{{ vault_aap_token | default(lookup('ansible.builtin.env', 'AAP_TOKEN'), true) }}}}"
"""


def _mapping(table, other, images, groups, scm_creds, need_owner):
    out = [
        "---",
        "# 移行元の値 → 移行先の値の置き換え（R11-4）。aapstats bundle が下書きを作成",
        "# 移行元で使っている値の一覧は mapping_values.yml を参照する。表にない値は、移行元の値のまま使う",
        "aap_mapping:",
        "  # AAP のプロジェクトが読むリポジトリの URL",
    ]
    out.append("  scm_urls:" if table else "  scm_urls: {}")
    out += [f"    {_q(k)}: {_q(v)}" for k, v in table.items()]
    if other:
        out.append("    # 移行元の GitLab 以外のリポジトリ。移行先で URL が変わるなら、行頭の # を外して右側を書き換える")
        out.append("    # （scm_urls: {} のときは、{} を消してから書く）" if not table else "    #")
        out += [f"    # {_q(u)}: {_q(u)}" for u in other]
    out.append("  # 実行環境のイメージ。移行先で取得できる場所に変わるなら、右側を書き換える")
    if images:
        out.append("  execution_environment_images:")
        out += [f"    {_q(i)}: {_q(i)}" for i in images]
    else:
        out.append("  execution_environment_images: {}")
    out.append("  # インスタンスグループ。移行先の名前が違うなら、右側を書き換える")
    if groups:
        out.append("  instance_groups:")
        out += [f"    {_q(g)}: {_q(g)}" for g in groups]
    else:
        out.append("  instance_groups: {}")
    out.append("  # 環境によって変わる、秘密でない入力値（認証情報の名前ごと）。秘密の値は vault.enc.yml に入れる")
    if scm_creds:
        out.append("  credential_inputs:")
        for c, tops in scm_creds.items():
            out.append(f"    {_q(c)}:")
            out.append(f"      # gitlab-config の output/deploy_tokens_<環境名>.yml の、グループ {'、'.join(tops)} の username を書く（デプロイトークンのユーザー名）")
            out.append('      username: ""')
    else:
        out.append("  credential_inputs: {}")
    out += [
        "",
        "# 組織に属さない認証情報（移行元では作成者の個人の持ち物）を作るときの持ち主。",
        "# user / team / organization のいずれかを書く",
        "aap_credential_default_owner:",
        "  user: admin",
    ]
    if not need_owner:
        out.insert(-3, "# （今回の書き出しには、組織に属さない認証情報はありません）")
    return "\n".join(out) + "\n"


def build(export_dir, gitlab_dir, out_dir, env, target_gitlab=None, target_aap=None, force=False):
    """2 つのディレクトリを組み立てる。戻り値は manifest（dict）。"""
    if not export_dir and not gitlab_dir:
        raise ConfigError("--export と --gitlab の少なくとも一方を指定してください")
    if not ENV_NAME.match(env):
        raise ConfigError(f"--env には英数字、-、_ だけを使ってください（指定値: {env}）")
    for url, opt in ((target_gitlab, "--target-gitlab-url"), (target_aap, "--target-aap-url")):
        if url and not re.match(r"^https?://[^/\s]+", url):
            raise ConfigError(f"{opt} には https:// から始まる URL を指定してください（指定値: {url}）")
    if export_dir:
        _check_export(export_dir)
    if gitlab_dir:
        _check_gitlab(gitlab_dir)
    if os.path.exists(out_dir) and os.listdir(out_dir):
        if not force:
            raise ConfigError(f"出力先 {out_dir} は空ではありません。別のディレクトリを指定するか、作り直すときは --force を付けてください")
        for name in ("gitlab-config", "aap-config", "manifest.yml"):
            p = os.path.join(out_dir, name)
            if os.path.isdir(p):
                shutil.rmtree(p)
            elif os.path.exists(p):
                os.remove(p)
    os.makedirs(out_dir, exist_ok=True)
    os.chmod(out_dir, 0o700)

    todo, made = [], {}
    gl_url = (target_gitlab or PLACEHOLDER_GITLAB).rstrip("/")
    aap_url = (target_aap or PLACEHOLDER_AAP).rstrip("/")
    source_gitlab = read_scalar(os.path.join(gitlab_dir, "manifest.yml"), "source", "url") if gitlab_dir else None

    scm_urls = read_list(os.path.join(export_dir, "mapping_values.yml"), "scm_urls") if export_dir else []
    table, repo_paths, other = map_scm_urls(scm_urls, source_gitlab, gl_url) if source_gitlab else ({}, [], list(scm_urls))

    # ---- gitlab-config
    if gitlab_dir:
        dest = os.path.join(out_dir, "gitlab-config")
        _copy_template("gitlab-config", dest)
        for f in GITLAB_DEFS:
            shutil.copy2(os.path.join(gitlab_dir, f), os.path.join(dest, "definitions", f))
        shutil.copy2(os.path.join(gitlab_dir, "manifest.yml"), os.path.join(dest, "definitions", "export_manifest.yml"))
        n_files = 0
        src_projects = os.path.join(gitlab_dir, "projects")
        if os.path.isdir(src_projects):
            for f in sorted(os.listdir(src_projects)):
                if f.endswith((".tar.gz", ".bundle")):
                    shutil.copy2(os.path.join(src_projects, f), os.path.join(dest, "imports", f))
                    os.chmod(os.path.join(dest, "imports", f), 0o600)
                    n_files += 1
        envdir = os.path.join(dest, "env", env)
        _write(os.path.join(envdir, "connection.yml"), _gitlab_connection(gl_url))
        # AAP が読むリポジトリのグループに、デプロイトークンを作る（R22）
        groups = {g.get("path") for g in read_list(os.path.join(gitlab_dir, "gitlab_groups.yml"), "gitlab_groups") if isinstance(g, dict)}
        token_groups, user_ns = [], []
        for p in repo_paths:
            ns = p.rsplit("/", 1)[0] if "/" in p else ""
            top = ns.split("/", 1)[0]
            if top in groups:
                if top not in token_groups:
                    token_groups.append(top)
            else:
                user_ns.append(p)
        settings = "\n".join(_lines(os.path.join(TEMPLATES, "gitlab-config", "env", "_template", "settings.yml"))) + "\n"
        settings = settings.replace("gitlab_deploy_token_groups: []", f"gitlab_deploy_token_groups: [{', '.join(_q(g) for g in token_groups)}]")
        _write(os.path.join(envdir, "settings.yml"), settings)
        made["gitlab-config"] = {"definitions": list(GITLAB_DEFS), "imports": n_files, "deploy_token_groups": token_groups}
        if not target_gitlab:
            todo.append(f"gitlab-config/env/{env}/connection.yml と aap-config/env/{env}/mapping.yml: 移行先の GitLab の URL を書く（--target-gitlab-url を付けて作り直してもよい）")
        todo.append(f"gitlab-config/env/{env}/settings.yml: gitlab_runner_available（Runner があるか）と gitlab_notice_contact（ユーザーへの案内に書く問い合わせ先）を確かめる")
        # 共通の CI のリポジトリ（R20）。gitlab-config は作らないため、書き出したプロジェクトにあるかを確かめる
        ci_project = next((ln.split(":", 1)[1].strip() for ln in settings.splitlines() if ln.startswith("gitlab_ci_templates_project:")), "")
        exported = {x.get("path") for x in read_list(os.path.join(gitlab_dir, "gitlab_projects.yml"), "gitlab_projects") if isinstance(x, dict)}
        todo.append(
            f"gitlab-config/env/{env}/settings.yml: 共通の CI のリポジトリのパス（gitlab_ci_templates_project）と、"
            "lint のジョブの値（gitlab_ci_lint_image、gitlab_ci_lint_fetch、gitlab_ci_lint_rules、gitlab_ci_lint_jobs）を、お客様の環境に合わせる"
        )
        if ci_project and ci_project not in exported:
            todo.append(
                f"gitlab-config/env/{env}/settings.yml: gitlab_ci_templates_project の今の値（{ci_project}）は、書き出したプロジェクトにありません。"
                "共通の CI のリポジトリを gitlab-export の --project で書き出したかと、パスが合っているかを確かめてください（移行先にないと、gitlab-config が途中で止まります）"
            )
        for p in user_ns:
            todo.append(f"リポジトリ {p} はユーザーの名前空間にあり、グループのデプロイトークンで読めません。AAP から読む認証情報を別に用意してください")
        if n_files == 0:
            todo.append("gitlab-export の書き出しにプロジェクトのファイルがありません（--mode none で書き出した場合）。プロジェクトは取り込まれません")

    # ---- aap-config
    if export_dir:
        dest = os.path.join(out_dir, "aap-config")
        _copy_template("aap-config", dest)
        objects = sorted(f for f in os.listdir(export_dir) if OBJECT_FILE.match(f))
        for f in objects + ["manifest.yml"]:
            shutil.copy2(os.path.join(export_dir, f), os.path.join(dest, "objects", f))
        gk = os.path.join(dest, "objects", ".gitkeep")
        if objects and os.path.exists(gk):
            os.remove(gk)
        envdir = os.path.join(dest, "env", env)
        _write(os.path.join(envdir, "connection.yml"), _aap_connection(aap_url))
        for f in ("mapping_values.yml", "vault_template.yml"):
            if os.path.exists(os.path.join(export_dir, f)):
                shutil.copy2(os.path.join(export_dir, f), os.path.join(envdir, f))
        mv = os.path.join(export_dir, "mapping_values.yml")
        images = [i for i in read_list(mv, "execution_environment_images") if isinstance(i, str)]
        igroups = [g for g in read_list(mv, "instance_groups") if isinstance(g, str)]
        # 移行先の GitLab を読むプロジェクトの、Source Control の認証情報（デプロイトークンを入れる）
        cred_file = os.path.join(export_dir, "04_credentials.yml")
        proj_file = os.path.join(export_dir, "07_projects.yml")
        creds = read_list(cred_file, "aap_credentials") if os.path.exists(cred_file) else []
        projs = read_list(proj_file, "aap_projects") if os.path.exists(proj_file) else []
        # 認証情報 → 読むリポジトリのトップレベルのグループ（どのグループのデプロイトークンを入れるか）
        scm_creds = {}
        for p in projs:
            if isinstance(p, dict) and p.get("scm_url") in table and p.get("credential"):
                top = _split_repo(table[p["scm_url"]])[1].split("/", 1)[0]
                tops = scm_creds.setdefault(p["credential"], [])
                if top not in tops:
                    tops.append(top)
        need_owner = any(isinstance(c, dict) and not c.get("organization") for c in creds)
        _write(os.path.join(envdir, "mapping.yml"), _mapping(table, other, images, igroups, scm_creds, need_owner))
        made["aap-config"] = {"objects": objects, "scm_urls": len(table), "credential_inputs": {c: {"deploy_token_groups": t} for c, t in scm_creds.items()}}
        if not target_aap:
            todo.append(f"aap-config/env/{env}/connection.yml: 移行先の AAP の URL を書く（--target-aap-url を付けて作り直してもよい）")
        for u in other:
            todo.append(f"aap-config/env/{env}/mapping.yml: リポジトリ {u} は移行元の GitLab のものではないため、置き換えていません。移行先で URL が変わるなら書き換える")
        if images:
            todo.append(f"aap-config/env/{env}/mapping.yml: 実行環境のイメージ（{len(images)} 件）を、移行先の AAP が取得できるかを確かめ、場所が変わるなら右側を書き換える")
        if igroups:
            todo.append(f"aap-config/env/{env}/mapping.yml: インスタンスグループ（{len(igroups)} 件）が移行先にあるかを確かめる")
        for c, tops in scm_creds.items():
            g = "、".join(tops)
            todo.append(
                f"aap-config/env/{env}/mapping.yml と vault.enc.yml: 認証情報 {c} に、グループ {g} のデプロイトークン（gitlab-config の output/deploy_tokens_{env}.yml）を入れる。"
                f"username は mapping.yml の credential_inputs に、token は vault の vault_credentials の {c} の password に入れる（GitLab の移行のあと）"
            )
            if len(tops) > 1:
                todo.append(f"認証情報 {c} は、複数のグループ（{g}）のリポジトリを読みます。1 つのデプロイトークンでは読めないため、移行先で読み方を決めてください")
        if need_owner:
            todo.append(f"aap-config/env/{env}/mapping.yml: 組織に属さない認証情報の持ち主（aap_credential_default_owner、下書きは user: admin）を確かめる")
        if os.path.exists(os.path.join(envdir, "vault_template.yml")):
            todo.append(f"aap-config/env/{env}/vault_template.yml を vault.enc.yml にコピーして暗号化し、ansible-vault edit で秘密の値を入れる（移行先で行う）")

    manifest = {
        "aapstats_version": __version__,
        "bundled_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "env": env,
        "source": {
            "aap_export": os.path.abspath(export_dir) if export_dir else None,
            "gitlab_export": os.path.abspath(gitlab_dir) if gitlab_dir else None,
            "gitlab_url": source_gitlab,
        },
        "target": {"gitlab_url": target_gitlab, "aap_url": target_aap},
        "made": made,
        "todo": todo,
    }
    _write(os.path.join(out_dir, "manifest.yml"), dumps(manifest, header=["aapstats bundle の記録"]))
    return manifest
