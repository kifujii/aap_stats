"""gitlab-export（R16、R18、R21-1）の単体テスト。GitLab の API は模擬の応答で置き換える。"""

import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from aapstats import cli
from aapstats.config import Settings
from aapstats.gitlab import GitLabClient, export_groups, export_project_def, export_users, projects_from_aap_export, run_export

try:
    import yaml
except ImportError:
    yaml = None


class Resp:
    def __init__(self, status, data=None, headers=None, content=b""):
        self.status_code = status
        self._data = data
        self.headers = headers or {}
        self.text = json.dumps(data) if data is not None else ""
        self._content = content

    def json(self):
        return self._data

    def iter_content(self, n):
        yield self._content


class FakeGitLab:
    """パス → 応答（リスト・辞書・呼び出し可能）。リストは 2 ページに分けて返す。"""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.headers = {}
        self.verify = True

    def request(self, method, url, params=None, **kw):
        path = url.split("/api/v4", 1)[1]
        self.calls.append((method, path, params))
        key = (method, path) if (method, path) in self.routes else path
        h = self.routes.get(key)
        if h is None:
            return Resp(404, {"message": "404 Not found"})
        if callable(h):
            return h(params)
        if isinstance(h, list):
            page = (params or {}).get("page", 1)
            half = (len(h) + 1) // 2
            chunk = h[:half] if page == 1 else h[half:]
            return Resp(200, chunk, {"X-Next-Page": "2"} if page == 1 and len(h) > half else {})
        return Resp(200, h)


USERS = [
    {"id": 1, "username": "root", "name": "Administrator", "email": "admin@example.com", "state": "active", "is_admin": True},
    {"id": 7, "username": "gl-admin1", "name": "管理者", "email": "a@example.com", "public_email": "a@example.com", "state": "active", "is_admin": True},
    {"id": 8, "username": "gl-dev1", "name": "開発", "email": "d@example.com", "state": "blocked"},
    {"id": 9, "username": "project_5_bot_x", "name": "bot", "email": "", "bot": True},
]
GROUPS = [
    {"id": 12, "full_path": "automation/sub", "name": "sub", "visibility": "private"},
    {"id": 11, "full_path": "automation", "name": "automation", "visibility": "private", "description": "Playbook"},
]
PROJECT = {
    "id": 1,
    "path_with_namespace": "automation/aap-playbooks",
    "name": "aap-playbooks",
    "namespace": {"full_path": "automation"},
    "visibility": "private",
    "default_branch": "main",
    "description": "移行する Playbook",
    "only_allow_merge_if_pipeline_succeeds": False,
    "remove_source_branch_after_merge": True,
    "merge_method": "merge",
}


def routes(extra=None):
    r = {
        "/version": {"version": "19.5.9"},
        "/users": USERS,
        "/groups": GROUPS,
        "/groups/11/members": [{"username": "gl-admin1", "access_level": 40}, {"username": "root", "access_level": 50}, {"username": "gl-dev1", "access_level": 30}],
        "/groups/12/members": [],
        "/projects": [PROJECT, dict(PROJECT, id=2, path_with_namespace="docs/onboarding", name="onboarding", namespace={"full_path": "docs"})],
        "/projects/1/repository/branches": [{"name": "main"}, {"name": "devel"}],
        "/projects/1/protected_branches": [
            {"name": "main", "push_access_levels": [{"access_level": 0}], "merge_access_levels": [{"access_level": 30}, {"access_level": 40}], "allow_force_push": False}
        ],
        "/projects/1/members": [{"username": "gl-dev1", "access_level": 30}],
        "/projects/1/hooks": [{"url": "https://aap.example.com/hook", "push_events": True, "merge_requests_events": False, "token": "should-not-appear", "enable_ssl_verification": True}],
        ("POST", "/projects/1/export"): lambda p: Resp(202, {"message": "202 Accepted"}),
        ("GET", "/projects/1/export"): {"export_status": "finished"},
        "/projects/1/export/download": lambda p: Resp(200, None, content=b"TARBALL"),
    }
    for pid in (2,):
        r.update({f"/projects/{pid}/repository/branches": [{"name": "main"}], f"/projects/{pid}/protected_branches": [], f"/projects/{pid}/members": [], f"/projects/{pid}/hooks": []})
    r.update(extra or {})
    return r


def client(rts):
    gl = GitLabClient("https://gitlab.example.com", "token-value")
    gl.s = FakeGitLab(rts)
    return gl


class TestDefinitions(unittest.TestCase):
    def test_users_skip_root_and_bots(self):
        users = export_users(client(routes()))
        self.assertEqual([u["username"] for u in users], ["gl-admin1", "gl-dev1"])
        self.assertEqual(users[1]["state"], "blocked")
        self.assertTrue(users[0]["is_admin"])

    def test_groups_parent_first_and_members(self):
        groups, members = export_groups(client(routes()))
        self.assertEqual([g["path"] for g in groups], ["automation", "automation/sub"])
        self.assertEqual(groups[1]["parent"], "automation")
        self.assertEqual({(m["username"], m["role"]) for m in members}, {("gl-admin1", "Maintainer"), ("gl-dev1", "Developer")})

    def test_project_definition(self):
        d = export_project_def(client(routes()), PROJECT)
        self.assertEqual(d["branches"], ["devel", "main"])
        self.assertEqual(d["protected_branches"], [{"name": "main", "push_access_level": 0, "merge_access_level": 30, "allow_force_push": False}])
        self.assertEqual(d["members"], [{"username": "gl-dev1", "access_level": 30, "role": "Developer"}])
        self.assertEqual(d["hooks"][0]["url"], "https://aap.example.com/hook")
        self.assertNotIn("token", d["hooks"][0])

    def test_projects_from_aap_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "mapping_values.yml"), "w", encoding="utf-8") as f:
                f.write('---\nscm_urls:\n  - "https://gitlab.example.com/automation/aap-playbooks.git"\n  - "https://github.com/x/y.git"\nexecution_environment_images:\n  - "registry/x"\n')
            paths, others = projects_from_aap_export(tmp, "https://gitlab.example.com")
        self.assertEqual(paths, ["automation/aap-playbooks"])
        self.assertEqual(others, ["https://github.com/x/y.git"])


def make_repo(tmp):
    repo = os.path.join(tmp, "src")
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True, env=env)
    with open(os.path.join(repo, "a.yml"), "w") as f:
        f.write("---\n")
    subprocess.run(["git", "-C", repo, "add", "."], check=True, env=env)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "init"], check=True, env=env)
    subprocess.run(["git", "-C", repo, "branch", "devel"], check=True, env=env)
    return repo


@unittest.skipIf(yaml is None or shutil.which("git") is None, "PyYAML か git がない")
class TestRunExport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = make_repo(self.tmp.name)

    def test_export_and_bundle(self):
        rts = routes()
        rts["/projects"] = [dict(PROJECT, http_url_to_repo=self.repo)]
        out = os.path.join(self.tmp.name, "out")
        m = run_export(client(rts), out, [("automation/aap-playbooks", "指定"), ("nope/x", "指定")])
        self.assertIn("成功", m["projects"][0]["export"])
        self.assertIn("ブランチとタグ 2 個", m["projects"][0]["bundle"])
        self.assertTrue(any("nope/x" in w for w in m["warnings"]))
        public = [w for w in m["warnings"] if "公開メールアドレス" in w]
        self.assertEqual(len(public), 1)
        self.assertTrue(public[0].endswith(": gl-dev1"))
        projects = yaml.safe_load(open(os.path.join(out, "gitlab_projects.yml"), encoding="utf-8"))["gitlab_projects"]
        self.assertEqual(projects[0]["export_file"], "projects/automation__aap-playbooks.tar.gz")
        self.assertEqual(open(os.path.join(out, projects[0]["export_file"]), "rb").read(), b"TARBALL")
        bundle = os.path.join(out, projects[0]["bundle_file"])
        heads = subprocess.run(["git", "bundle", "list-heads", bundle], capture_output=True, text=True).stdout
        self.assertIn("refs/heads/devel", heads)
        for name in os.listdir(out):
            p = os.path.join(out, name)
            if os.path.isfile(p):
                self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        text = "".join(open(os.path.join(out, n), encoding="utf-8").read() for n in os.listdir(out) if n.endswith(".yml"))
        self.assertNotIn("token-value", text)
        self.assertNotIn("should-not-appear", text)

    def test_export_failure_keeps_bundle(self):
        rts = routes({("GET", "/projects/1/export"): {"export_status": "failed"}})
        rts["/projects"] = [dict(PROJECT, http_url_to_repo=self.repo)]
        m = run_export(client(rts), os.path.join(self.tmp.name, "out"), [("automation/aap-playbooks", "指定")])
        self.assertIn("失敗", m["projects"][0]["export"])
        self.assertIn("成功", m["projects"][0]["bundle"])
        self.assertTrue(any("git bundle でコードだけ" in w for w in m["warnings"]))

    def test_mode_none_writes_definitions_only(self):
        out = os.path.join(self.tmp.name, "out")
        m = run_export(client(routes()), out, None, mode="none")
        self.assertEqual(m["counts"]["projects"], 2)
        self.assertFalse(os.path.exists(os.path.join(out, "projects")))
        # エクスポートのファイルを作らないときは、作成者の結び付きに関係しないため警告しない
        self.assertFalse(any("公開メールアドレス" in w for w in m["warnings"]))


class TestCommand(unittest.TestCase):
    def test_requires_target_selection_and_gitlab_settings(self):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(host=None, gitlab_url="https://gitlab.example.com", gitlab_token="t")
            with mock.patch("aapstats.cli.load_settings", return_value=settings), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
                self.assertEqual(cli.main(["gitlab-export", "--output-dir", os.path.join(tmp, "o")]), 2)
            self.assertIn("--all", err.getvalue())
            settings = Settings(host=None)
            with mock.patch("aapstats.cli.load_settings", return_value=settings), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
                self.assertEqual(cli.main(["gitlab-export", "--all", "--output-dir", os.path.join(tmp, "o2")]), 2)
            self.assertIn("gitlab_url", err.getvalue())


if __name__ == "__main__":
    unittest.main()
