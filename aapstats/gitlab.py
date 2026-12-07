"""GitLab の移行（移行元側。R16、R18、R21-1）。

移行元の GitLab から、次のものを書き出す。移行先側では gitlab-config がこれを取り込む。

  gitlab_users.yml     ユーザー（ユーザー名、表示名、メールアドレス、状態、管理者か）。パスワードは書き出せない
  gitlab_groups.yml    グループ（親子の順）と、グループ単位のメンバー
  gitlab_projects.yml  プロジェクト（ブランチ、ブランチの保護、Merge Request の設定、プロジェクト単位のメンバー、Webhook）
  projects/*.tar.gz    GitLab のプロジェクトのエクスポート（Merge Request、Issue などを含む）
  projects/*.bundle    git bundle（コードだけ。インポートに失敗したときに使う）
  manifest.yml         書き出しの記録（対象に選んだ理由、各ファイルの結果、警告）

書き出さないもの: パスワード、トークン、Webhook のシークレットトークン、root とボットのユーザー。
"""

import logging
import os
import shutil
import stat
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlparse

import requests

from . import __version__
from .errors import ApiError, ConfigError
from .yamlout import dumps

log = logging.getLogger("aapstats")

ACCESS_LEVEL = {10: "Guest", 15: "Planner", 20: "Reporter", 30: "Developer", 40: "Maintainer", 50: "Owner"}
SKIP_USERS = {"root", "ghost", "support-bot", "alert-bot", "visual-review-bot", "security-bot", "automation-bot", "gitlab-admin-bot"}
MAX_RETRIES = 5


class GitLabClient:
    def __init__(self, url, token, verify=True, timeout=60):
        if not url or not token:
            raise ConfigError("GitLab の接続先とトークンが必要です。設定ファイルのプロファイルに gitlab_url と gitlab_token_file を書いてください")
        self.url = url.rstrip("/")
        self.api = self.url + "/api/v4"
        self.token = token
        self.s = requests.Session()
        self.s.headers["PRIVATE-TOKEN"] = token
        self.s.verify = verify
        self.timeout = timeout

    def request(self, method, path, ok=(200, 201, 202, 204), stream=False, **kw):
        url = path if path.startswith("http") else self.api + path
        for attempt in range(MAX_RETRIES + 1):
            try:
                r = self.s.request(method, url, timeout=self.timeout, stream=stream, **kw)
            except requests.exceptions.RequestException as e:
                raise ApiError(f"GitLab に接続できません: {url}（{e.__class__.__name__}）", url=url) from e
            if r.status_code == 429 and attempt < MAX_RETRIES:
                wait = float(r.headers.get("Retry-After") or 30)
                log.warning("GitLab の回数の制限に当たったため、%.0f 秒待ってから再試行します: %s", wait, url)
                time.sleep(wait)
                continue
            if r.status_code == 401:
                raise ApiError("GitLab の認証に失敗しました。トークンを確認してください", status=401, url=url)
            if r.status_code == 403:
                raise ApiError(f"GitLab の権限がありません（管理者のトークンが必要です）: {url}", status=403, url=url)
            if r.status_code not in ok:
                raise ApiError(f"GitLab がエラーを返しました（HTTP {r.status_code}）: {url}: {r.text[:200]}", status=r.status_code, url=url)
            return r
        raise ApiError(f"GitLab の回数の制限が続いています: {url}", url=url)

    def get(self, path, **params):
        return self.request("GET", path, params=params).json()

    def paginate(self, path, **params):
        params = dict(params, per_page=100, page=1)
        while True:
            r = self.request("GET", path, params=params)
            yield from r.json()
            nxt = r.headers.get("X-Next-Page")
            if not nxt:
                return
            params["page"] = int(nxt)

    @staticmethod
    def enc(path):
        return quote(path, safe="")


# ---------------------------------------------------------------- 対象のプロジェクト


def projects_from_aap_export(export_dir, gitlab_url):
    """aapstats export の mapping_values.yml の scm_urls から、この GitLab のプロジェクトのパスを取り出す。"""
    import json

    path = os.path.join(export_dir, "mapping_values.yml")
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError as e:
        raise ConfigError(f"aapstats export の結果を読めません: {path}（{e.strerror}）") from None
    urls, in_scm = [], False
    for line in lines:
        if line.startswith("scm_urls:"):
            in_scm = line.strip() != "scm_urls: []"
            continue
        if in_scm and line.startswith("  - "):
            urls.append(json.loads(line[4:]))
        elif line and not line.startswith(" "):
            in_scm = False
    host = urlparse(gitlab_url).netloc
    out, other = [], []
    for u in urls:
        p = urlparse(u)
        if p.netloc != host:
            other.append(u)
            continue
        out.append(p.path.strip("/").removesuffix(".git"))
    return out, other


# ---------------------------------------------------------------- 定義


def export_users(gl, no_public_email=None):
    """no_public_email にリストを渡すと、公開メールアドレスが空のユーザー名を入れる。"""
    users = []
    for u in gl.paginate("/users", exclude_internal=True, without_project_bots=True):
        if u.get("bot") or u["username"] in SKIP_USERS or u["username"].startswith(("project_", "group_")):
            continue
        users.append(
            {
                "username": u["username"],
                "name": u.get("name"),
                "email": u.get("email") or u.get("public_email"),
                "state": u.get("state"),
                "is_admin": bool(u.get("is_admin")),
            }
        )
        if no_public_email is not None and not u.get("public_email"):
            no_public_email.append(u["username"])
    return users


def export_groups(gl):
    groups = sorted(gl.paginate("/groups", all_available=True), key=lambda g: (g["full_path"].count("/"), g["full_path"]))
    out, members = [], []
    for g in groups:
        parent = g["full_path"].rsplit("/", 1)[0] if "/" in g["full_path"] else None
        row = {"path": g["full_path"], "name": g["name"], "visibility": g.get("visibility")}
        if g.get("description"):
            row["description"] = g["description"]
        if parent:
            row["parent"] = parent
        out.append(row)
        for m in gl.paginate(f"/groups/{g['id']}/members"):
            if m["username"] in SKIP_USERS or m.get("bot"):
                continue
            members.append({"group": g["full_path"], "username": m["username"], "access_level": m["access_level"], "role": ACCESS_LEVEL.get(m["access_level"], str(m["access_level"]))})
    return out, members


def export_project_def(gl, p):
    pid = p["id"]
    row = {
        "path": p["path_with_namespace"],
        "name": p["name"],
        "namespace": p["namespace"]["full_path"],
        "visibility": p.get("visibility"),
        "default_branch": p.get("default_branch"),
    }
    if p.get("description"):
        row["description"] = p["description"]
    row["branches"] = sorted(b["name"] for b in gl.paginate(f"/projects/{pid}/repository/branches"))
    row["protected_branches"] = [
        {
            "name": b["name"],
            "push_access_level": min((a["access_level"] for a in b.get("push_access_levels", [])), default=0),
            "merge_access_level": min((a["access_level"] for a in b.get("merge_access_levels", [])), default=40),
            "allow_force_push": bool(b.get("allow_force_push")),
        }
        for b in gl.paginate(f"/projects/{pid}/protected_branches")
    ]
    row["merge_settings"] = {
        "only_allow_merge_if_pipeline_succeeds": bool(p.get("only_allow_merge_if_pipeline_succeeds")),
        "remove_source_branch_after_merge": bool(p.get("remove_source_branch_after_merge")),
        "merge_method": p.get("merge_method"),
    }
    row["members"] = [
        {"username": m["username"], "access_level": m["access_level"], "role": ACCESS_LEVEL.get(m["access_level"], str(m["access_level"]))}
        for m in gl.paginate(f"/projects/{pid}/members")
        if m["username"] not in SKIP_USERS and not m.get("bot")
    ]
    hooks = []
    for h in gl.paginate(f"/projects/{pid}/hooks"):
        hook = {"url": h["url"]}
        for k, v in h.items():
            if k.endswith("_events") and isinstance(v, bool):
                hook[k] = v
        hook["enable_ssl_verification"] = bool(h.get("enable_ssl_verification", True))
        hooks.append(hook)
    row["hooks"] = hooks
    return row


# ---------------------------------------------------------------- プロジェクトのファイル


def project_export(gl, project, outdir, timeout):
    """GitLab のプロジェクトのエクスポートを作り、ファイルに保存する。"""
    pid = project["id"]
    gl.request("POST", f"/projects/{pid}/export", ok=(202,))
    end = time.time() + timeout
    status = None
    while time.time() < end:
        status = gl.get(f"/projects/{pid}/export").get("export_status")
        if status == "finished":
            break
        if status == "failed":
            raise ApiError(f"エクスポートに失敗しました: {project['path_with_namespace']}")
        time.sleep(3)
    else:
        raise ApiError(f"エクスポートが {timeout} 秒で終わりませんでした: {project['path_with_namespace']}（状態: {status}）")
    fname = project["path_with_namespace"].replace("/", "__") + ".tar.gz"
    path = os.path.join(outdir, fname)
    r = gl.request("GET", f"/projects/{pid}/export/download", stream=True)
    with _open_private(path, "wb") as f:
        for chunk in r.iter_content(1024 * 1024):
            f.write(chunk)
    return fname, os.path.getsize(path)


def project_bundle(gl, project, outdir):
    """git bundle を作る。トークンはコマンドの引数に載せず、GIT_ASKPASS で環境変数から渡す。"""
    if not shutil.which("git"):
        raise ConfigError("git コマンドがないため、git bundle を作れません")
    fname = project["path_with_namespace"].replace("/", "__") + ".bundle"
    # git -C でリポジトリのディレクトリに移ってから実行するため、絶対パスにする
    path = os.path.abspath(os.path.join(outdir, fname))
    url = project["http_url_to_repo"]
    with tempfile.TemporaryDirectory(prefix="aapstats-git-") as tmp:
        askpass = os.path.join(tmp, "askpass.sh")
        with open(askpass, "w") as f:
            f.write('#!/bin/sh\ncase "$1" in Username*) echo oauth2 ;; *) printf "%s" "$AAPSTATS_GIT_PASSWORD" ;; esac\n')
        os.chmod(askpass, stat.S_IRWXU)
        env = dict(os.environ, GIT_ASKPASS=askpass, AAPSTATS_GIT_PASSWORD=gl.token, GIT_TERMINAL_PROMPT="0")
        if gl.s.verify is False:
            env["GIT_SSL_NO_VERIFY"] = "1"
        repo = os.path.join(tmp, "repo.git")
        _git(["clone", "--quiet", "--mirror", url, repo], env)
        heads = _git(["-C", repo, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/tags"], env).split()
        if not heads:
            return None, 0, []  # 空のリポジトリ
        _git(["-C", repo, "bundle", "create", path, "--branches", "--tags"], env)
        _git(["bundle", "verify", path], env)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return fname, os.path.getsize(path), heads


def _git(args, env):
    r = subprocess.run(["git", *args], env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise ApiError(f"git {args[0]} に失敗しました: {r.stderr.strip()[:300]}")
    return r.stdout


def _open_private(path, mode):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    return os.fdopen(fd, mode)


# ---------------------------------------------------------------- 全体


def run_export(gl, outdir, selection, mode="both", export_timeout=600):
    """selection: [(プロジェクトのパス, 選んだ理由)] または None（すべて）。"""
    os.makedirs(outdir, exist_ok=True)
    os.chmod(outdir, 0o700)
    projdir = os.path.join(outdir, "projects")
    warnings = []

    version = gl.get("/version").get("version")
    no_public_email = []
    users = export_users(gl, no_public_email)
    groups, group_members = export_groups(gl)

    all_projects = {p["path_with_namespace"]: p for p in gl.paginate("/projects", statistics=False, simple=False)}
    if selection is None:
        targets = [(path, "すべて") for path in sorted(all_projects)]
    else:
        targets = []
        for path, reason in selection:
            if path not in all_projects:
                warnings.append(f"プロジェクト {path} は移行元の GitLab に見つかりません（{reason}）")
                continue
            targets.append((path, reason))

    defs, results = [], []
    if mode != "none":
        os.makedirs(projdir, exist_ok=True)
        os.chmod(projdir, 0o700)
    for path, reason in targets:
        p = all_projects[path]
        log.info("書き出しています: %s", path)
        row = export_project_def(gl, p)
        result = {"path": path, "reason": reason}
        if mode in ("both", "export"):
            try:
                fname, size = project_export(gl, p, projdir, export_timeout)
                row["export_file"] = "projects/" + fname
                result["export"] = f"成功（{size} バイト）"
            except (ApiError, ConfigError) as e:
                result["export"] = f"失敗: {e}"
                warnings.append(f"{path} のエクスポートに失敗しました。git bundle でコードだけを移してください（{e}）")
        if mode in ("both", "bundle"):
            try:
                fname, size, refs = project_bundle(gl, p, projdir)
                if fname:
                    row["bundle_file"] = "projects/" + fname
                    result["bundle"] = f"成功（{size} バイト、ブランチとタグ {len(refs)} 個）"
                else:
                    result["bundle"] = "空のリポジトリのため作りません"
            except (ApiError, ConfigError) as e:
                result["bundle"] = f"失敗: {e}"
                warnings.append(f"{path} の git bundle に失敗しました（{e}）")
        defs.append(row)
        results.append(result)

    # 対象のプロジェクトのメンバーやグループに出てくるユーザーが、ユーザーの一覧にいるか
    known = {u["username"] for u in users}
    for m in group_members + [dict(m, project=d["path"]) for d in defs for m in d["members"]]:
        if m["username"] not in known:
            warnings.append(f"メンバー {m['username']} はユーザーの一覧にありません（ボットか、管理者のトークンで見えないユーザーの可能性）")

    # エクスポートのファイルの Merge Request や Issue の作成者は、公開メールアドレスで移行先のユーザーに結び付く。
    # 空のユーザーの作成者は、インポートを実行したユーザーに置き換わる
    if mode in ("both", "export") and defs and no_public_email:
        warnings.append(
            "公開メールアドレス（Public email）が空のユーザーがいます。このまま移すと、Merge Request や Issue の作成者が"
            "インポートを実行したユーザーに置き換わります。移行元で公開メールアドレスを設定してから書き出し直してください: "
            + "、".join(no_public_email)
        )

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    head = [f"aapstats {__version__} gitlab-export", f"移行元: {gl.url}（GitLab {version}）", f"書き出した日時: {stamp}"]
    _save(outdir, "gitlab_users.yml", dumps({"gitlab_users": users}, header=head + [f"件数: {len(users)}", "パスワードは書き出せないため、移行先で仮のパスワードを設定する"]))
    _save(outdir, "gitlab_groups.yml", dumps({"gitlab_groups": groups, "gitlab_group_members": group_members}, header=head + [f"グループ: {len(groups)}、メンバー: {len(group_members)}"]))
    _save(outdir, "gitlab_projects.yml", dumps({"gitlab_projects": defs}, header=head + [f"件数: {len(defs)}"]))
    manifest = {
        "aapstats_version": __version__,
        "exported_at": stamp,
        "source": {"url": gl.url, "version": version},
        "mode": mode,
        "counts": {"users": len(users), "groups": len(groups), "group_members": len(group_members), "projects": len(defs)},
        "projects": results,
        "warnings": warnings,
    }
    _save(outdir, "manifest.yml", dumps(manifest, header=["GitLab の書き出しの記録"]))
    return manifest


def _save(outdir, name, text):
    with _open_private(os.path.join(outdir, name), "w") as f:
        f.write(text)
