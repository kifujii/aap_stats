"""bundle（R13-3、R13-4）の単体テスト。"""

import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from aapstats import bundle, cli
from aapstats.errors import ConfigError
from aapstats.yamlout import dumps

from .test_export import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_GL = "https://gitlab.old.example.com"
DST_GL = "https://gitlab.new.example.com"
DST_AAP = "https://aap.new.example.com"


def write(path, data, header=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(dumps(data, header=header))


def make_export(d, scm_urls, projects, credentials, images=(), groups=()):
    write(os.path.join(d, "manifest.yml"), {"aapstats_version": "0.1.0", "decisions": []})
    write(os.path.join(d, "mapping_values.yml"), {"scm_urls": list(scm_urls), "execution_environment_images": list(images), "instance_groups": list(groups)})
    write(os.path.join(d, "vault_template.yml"), {"vault_credentials": {"scm": {"password": ""}}})
    write(os.path.join(d, "01_organizations.yml"), {"aap_organizations": [{"name": "Default"}]})
    write(os.path.join(d, "04_credentials.yml"), {"aap_credentials": credentials}, header=["aapstats 0.1.0 export"])
    write(os.path.join(d, "07_projects.yml"), {"aap_projects": projects}, header=["aapstats 0.1.0 export"])


def make_gitlab(d, groups=("automation", "docs"), projects=("automation/playbooks",)):
    write(os.path.join(d, "manifest.yml"), {"aapstats_version": "0.1.0", "source": {"url": SRC_GL, "version": "19.5.9"}, "counts": {"users": 1}})
    write(os.path.join(d, "gitlab_users.yml"), {"gitlab_users": [{"username": "u1"}]})
    write(os.path.join(d, "gitlab_groups.yml"), {"gitlab_groups": [{"path": g, "name": g} for g in groups], "gitlab_group_members": []})
    write(os.path.join(d, "gitlab_projects.yml"), {"gitlab_projects": [{"path": x} for x in projects]})
    os.makedirs(os.path.join(d, "projects"))
    for f in ("automation__playbooks.tar.gz", "automation__playbooks.bundle"):
        with open(os.path.join(d, "projects", f), "wb") as fh:
            fh.write(b"x")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.exp = self.p("export")
        self.gl = self.p("gitlab")
        self.out = self.p("bundle")

    def p(self, *parts):
        return os.path.join(self.tmp.name, *parts)

    def read(self, *parts):
        with open(os.path.join(self.out, *parts), encoding="utf-8") as f:
            return f.read()

    def standard(self, **kw):
        make_export(
            self.exp,
            scm_urls=[f"{SRC_GL}/automation/playbooks.git", "https://github.com/acme/roles.git"],
            projects=[
                {"name": "playbooks", "scm_url": f"{SRC_GL}/automation/playbooks.git", "credential": "scm"},
                {"name": "roles", "scm_url": "https://github.com/acme/roles.git", "credential": "github"},
            ],
            credentials=[{"name": "scm", "credential_type": "Source Control", "organization": "Default"}, {"name": "github", "credential_type": "Source Control"}],
            images=["registry.example.com/ee:1"],
            **kw,
        )
        make_gitlab(self.gl)


class TestBuild(Base):
    def test_full(self):
        self.standard()
        m = bundle.build(self.exp, self.gl, self.out, "target", target_gitlab=DST_GL, target_aap=DST_AAP)

        # gitlab-config: 定義、プロジェクトのファイル、環境の設定
        for f in ("gitlab_users.yml", "gitlab_groups.yml", "gitlab_projects.yml", "export_manifest.yml", "gitlab_new_projects.yml"):
            self.assertTrue(os.path.exists(os.path.join(self.out, "gitlab-config", "definitions", f)), f)
        imp = os.path.join(self.out, "gitlab-config", "imports", "automation__playbooks.tar.gz")
        self.assertEqual(stat.S_IMODE(os.stat(imp).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.out).st_mode), 0o700)
        self.assertIn(f"gitlab_url: {DST_GL}", self.read("gitlab-config", "env", "target", "connection.yml"))
        self.assertIn('gitlab_deploy_token_groups: ["automation"]', self.read("gitlab-config", "env", "target", "settings.yml"))
        self.assertFalse(os.path.exists(os.path.join(self.out, "gitlab-config", "env", "_template")))
        self.assertTrue(os.path.exists(os.path.join(self.out, "gitlab-config", "playbooks", "apply.yml")))

        # aap-config: 定義、置き換えの表の下書き、Vault のひな形
        objs = os.listdir(os.path.join(self.out, "aap-config", "objects"))
        self.assertIn("04_credentials.yml", objs)
        self.assertIn("manifest.yml", objs)
        self.assertNotIn(".gitkeep", objs)
        self.assertNotIn("mapping_values.yml", objs)
        envd = os.path.join(self.out, "aap-config", "env", "target")
        self.assertTrue(os.path.exists(os.path.join(envd, "vault_template.yml")))
        self.assertFalse(os.path.exists(os.path.join(envd, "vault.yml")))
        self.assertIn(f"aap_hostname: {DST_AAP}", self.read("aap-config", "env", "target", "connection.yml"))
        mapping = self.read("aap-config", "env", "target", "mapping.yml")
        self.assertIn(f'"{SRC_GL}/automation/playbooks.git": "{DST_GL}/automation/playbooks.git"', mapping)
        self.assertIn('# "https://github.com/acme/roles.git"', mapping)  # 移行元の GitLab 以外は置き換えない
        self.assertIn('"registry.example.com/ee:1": "registry.example.com/ee:1"', mapping)
        self.assertIn('"scm":\n', mapping)  # 移行先の GitLab を読む認証情報だけ
        self.assertNotIn('"github":', mapping)
        self.assertIn("aap_credential_default_owner:", mapping)
        self.assertIn("グループ automation の username", mapping)

        # 確かめること
        todo = "\n".join(m["todo"])
        self.assertIn("github.com/acme/roles.git", todo)
        self.assertIn("認証情報 scm に、グループ automation のデプロイトークン", todo)
        self.assertIn("組織に属さない認証情報", todo)  # github に組織がない
        self.assertIn("vault_template.yml", todo)
        self.assertNotIn("URL を書く", todo)
        self.assertIn("todo:", self.read("manifest.yml"))

    def test_mapping_is_yaml(self):
        yaml = importlib.util.find_spec("yaml")
        if yaml is None:
            self.skipTest("PyYAML がない")
        import yaml as y

        self.standard()
        bundle.build(self.exp, self.gl, self.out, "target", target_gitlab=DST_GL, target_aap=DST_AAP)
        d = y.safe_load(self.read("aap-config", "env", "target", "mapping.yml"))
        self.assertEqual(d["aap_mapping"]["scm_urls"], {f"{SRC_GL}/automation/playbooks.git": f"{DST_GL}/automation/playbooks.git"})
        self.assertEqual(d["aap_mapping"]["credential_inputs"], {"scm": {"username": ""}})
        y.safe_load(self.read("gitlab-config", "env", "target", "settings.yml"))
        y.safe_load(self.read("manifest.yml"))

    def test_placeholders_without_target_urls(self):
        self.standard()
        m = bundle.build(self.exp, self.gl, self.out, "prod")
        self.assertIn(bundle.PLACEHOLDER_GITLAB, self.read("gitlab-config", "env", "prod", "connection.yml"))
        self.assertIn(bundle.PLACEHOLDER_AAP, self.read("aap-config", "env", "prod", "connection.yml"))
        self.assertTrue(any("移行先の GitLab の URL を書く" in t for t in m["todo"]))
        self.assertTrue(any("移行先の AAP の URL を書く" in t for t in m["todo"]))

    def test_user_namespace_and_ssh(self):
        make_export(
            self.exp,
            scm_urls=["git@gitlab.old.example.com:automation/sub/deep.git", f"{SRC_GL}/alice/own.git"],
            projects=[{"name": "deep", "scm_url": "git@gitlab.old.example.com:automation/sub/deep.git", "credential": "scm"}],
            credentials=[{"name": "scm", "credential_type": "Source Control", "organization": "Default"}],
        )
        make_gitlab(self.gl)
        m = bundle.build(self.exp, self.gl, self.out, "target", target_gitlab=DST_GL + "/", target_aap=DST_AAP)
        mapping = self.read("aap-config", "env", "target", "mapping.yml")
        self.assertIn(f'"git@gitlab.old.example.com:automation/sub/deep.git": "{DST_GL}/automation/sub/deep.git"', mapping)
        self.assertIn('gitlab_deploy_token_groups: ["automation"]', self.read("gitlab-config", "env", "target", "settings.yml"))
        self.assertTrue(any("alice/own" in t and "ユーザーの名前空間" in t for t in m["todo"]))
        self.assertFalse(any("組織に属さない" in t for t in m["todo"]))

    def test_credential_reads_two_groups(self):
        make_export(
            self.exp,
            scm_urls=[f"{SRC_GL}/automation/a.git", f"{SRC_GL}/docs/b.git"],
            projects=[{"name": "a", "scm_url": f"{SRC_GL}/automation/a.git", "credential": "scm"}, {"name": "b", "scm_url": f"{SRC_GL}/docs/b.git", "credential": "scm"}],
            credentials=[{"name": "scm", "credential_type": "Source Control", "organization": "Default"}],
        )
        make_gitlab(self.gl)
        m = bundle.build(self.exp, self.gl, self.out, "target", target_gitlab=DST_GL, target_aap=DST_AAP)
        self.assertEqual(m["made"]["aap-config"]["credential_inputs"], {"scm": {"deploy_token_groups": ["automation", "docs"]}})
        self.assertTrue(any("複数のグループ（automation、docs）" in t for t in m["todo"]))
        self.assertIn('gitlab_deploy_token_groups: ["automation", "docs"]', self.read("gitlab-config", "env", "target", "settings.yml"))

    def test_only_one_side(self):
        make_gitlab(self.gl)
        m = bundle.build(None, self.gl, self.out, "target", target_gitlab=DST_GL)
        self.assertTrue(os.path.isdir(os.path.join(self.out, "gitlab-config")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "aap-config")))
        self.assertIn('gitlab_deploy_token_groups: []', self.read("gitlab-config", "env", "target", "settings.yml"))
        self.assertNotIn("aap-config", m["made"])

    def test_errors(self):
        self.standard()
        with self.assertRaises(ConfigError):
            bundle.build(None, None, self.out, "target")
        with self.assertRaises(ConfigError):
            bundle.build(self.exp, None, self.out, "bad/env")
        with self.assertRaises(ConfigError):
            bundle.build(self.exp, None, self.out, "target", target_aap="aap.example.com")
        with self.assertRaises(ConfigError):
            bundle.build(self.gl, None, self.out, "target")  # export の書き出しではない
        with self.assertRaises(ConfigError):
            bundle.build(None, self.exp, self.out, "target")  # gitlab-export の書き出しではない

    def test_non_empty_output_needs_force(self):
        self.standard()
        bundle.build(self.exp, self.gl, self.out, "target")
        with self.assertRaises(ConfigError):
            bundle.build(self.exp, self.gl, self.out, "target")
        with open(os.path.join(self.out, "aap-config", "stale.txt"), "w") as f:
            f.write("old")
        bundle.build(self.exp, self.gl, self.out, "target", target_gitlab=DST_GL, force=True)
        self.assertFalse(os.path.exists(os.path.join(self.out, "aap-config", "stale.txt")))
        self.assertIn(DST_GL, self.read("gitlab-config", "env", "target", "connection.yml"))


class TestCommand(Base):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        # 設定ファイルがなくても、プロファイルを付けなくても動く
        with mock.patch.dict(os.environ, {"HOME": self.tmp.name}), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = cli.main(["bundle", *argv])
        return code, out.getvalue(), err.getvalue()

    def test_cli(self):
        self.standard()
        code, out, err = self.run_cli("--export", self.exp, "--gitlab", self.gl, "--output-dir", self.out, "--target-gitlab-url", DST_GL, "--target-aap-url", DST_AAP)
        self.assertEqual(code, 0, err)
        self.assertIn("■ 移行先で確かめること", out)
        self.assertIn("  1. ", out)
        self.assertIn("vault_credentials の scm の password に入れる", out)  # 長い文も切らない

    def test_cli_json_and_error(self):
        self.standard()
        code, out, _ = self.run_cli("--export", self.exp, "--output-dir", self.out, "--format", "json")
        self.assertEqual(code, 0)
        self.assertIn('"todo"', out)
        code, _, err = self.run_cli("--export", self.exp, "--output-dir", self.out)
        self.assertEqual(code, 2)
        self.assertIn("--force", err)


    def test_ci_templates_project_not_exported(self):
        # 共通の CI のリポジトリ（settings.yml の gitlab_ci_templates_project）を書き出していなければ知らせる（R20）
        self.standard()
        m = bundle.build(self.exp, self.gl, self.out, "target", target_gitlab=DST_GL, target_aap=DST_AAP)
        self.assertTrue(any("platform/ci-templates）は、書き出したプロジェクトにありません" in t for t in m["todo"]), m["todo"])
        self.assertTrue(any("gitlab_ci_lint_image" in t for t in m["todo"]))

    def test_ci_templates_project_exported(self):
        make_export(self.exp, scm_urls=[], projects=[], credentials=[])
        make_gitlab(self.gl, groups=("automation", "platform"), projects=("automation/playbooks", "platform/ci-templates"))
        m = bundle.build(self.exp, self.gl, self.out, "target", target_gitlab=DST_GL, target_aap=DST_AAP)
        self.assertFalse(any("書き出したプロジェクトにありません" in t for t in m["todo"]), m["todo"])


class TestTemplates(unittest.TestCase):
    @unittest.skipIf(shutil.which("ansible-playbook") is None or yaml is None, "ansible-playbook か PyYAML がない")
    def test_ci_lint_template_renders(self):
        """共通の lint のジョブの定義（R20-4、R20-5）を、settings.yml の値から git と embed の両方で作れる。"""
        gc = os.path.join(bundle.TEMPLATES, "gitlab-config")
        rules = {".yamllint": "extends: default\n\nrules:\n  truthy: disable\n", ".ansible-lint": "skip_list:\n  - yaml\n"}
        with tempfile.TemporaryDirectory() as d:
            play = [{
                "hosts": "localhost", "gather_facts": False,
                "vars_files": [os.path.join(gc, "env", "_template", "settings.yml")],
                "vars": {"gl_rule_contents": rules},
                "tasks": [{"ansible.builtin.copy": {
                    "dest": os.path.join(d, "{{ item }}.yml"),
                    "content": "{{ lookup('ansible.builtin.template', '%s', template_vars={'gitlab_ci_lint_fetch': item, 'gitlab_ci_templates_project': 'infra/lint-common'}) }}" % os.path.join(gc, "files", "ci-lint.yml.j2"),
                }, "loop": ["git", "embed"]}],
            }]
            with open(os.path.join(d, "play.yml"), "w", encoding="utf-8") as f:
                json.dump(play, f)
            r = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", os.path.join(d, "play.yml")], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(os.path.join(d, "git.yml"), encoding="utf-8") as f:
                git = yaml.safe_load(f)
            with open(os.path.join(d, "embed.yml"), encoding="utf-8") as f:
                embed = yaml.safe_load(f)
        for doc in (git, embed):
            self.assertEqual(doc["variables"]["CI_TEMPLATES_PROJECT"], "infra/lint-common")  # 固定の名前ではない
            self.assertEqual(doc[".lint-base"]["image"], "gitlab-runner-lint:latest")
            self.assertEqual(doc[".lint-base"]["rules"][2], {"if": '$CI_COMMIT_BRANCH == "devel"'})
            self.assertEqual(doc["ansible-lint"]["script"], ["/opt/ansible-lint-wrapper.sh"])
        self.assertIn("cp /tmp/ci-templates/.ansible-lint .ansible-lint", git[".lint-base"]["before_script"])
        self.assertIn("cat > .yamllint <<'CI_LINT_RULES_EOF'\nextends: default\n\nrules:\n  truthy: disable\nCI_LINT_RULES_EOF\n", embed[".lint-base"]["before_script"])

    def test_playbooks_match_generator(self):
        """aap-config の playbook は tools/gen_aap_config.py で生成したものと同じ（手で直していない）。"""
        spec = importlib.util.spec_from_file_location("gen_aap_config", os.path.join(ROOT, "tools", "gen_aap_config.py"))
        gen = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gen)
        with tempfile.TemporaryDirectory() as d:
            gen.main(d)
            tpl = os.path.join(bundle.TEMPLATES, "aap-config", "playbooks")
            self.assertEqual(sorted(os.listdir(d)), sorted(os.listdir(tpl)))
            for f in os.listdir(d):
                with open(os.path.join(d, f), encoding="utf-8") as a, open(os.path.join(tpl, f), encoding="utf-8") as b:
                    self.assertEqual(a.read(), b.read(), f"{f} が生成スクリプトの出力と違う。python3 tools/gen_aap_config.py を実行する")

    def test_no_environment_values_in_templates(self):
        """雛形に、検証環境の URL や名前が残っていない。"""
        bad = ("sandbox", "opentlc", "kifujii", "gitlab-src", "corp-ldap")
        for dirpath, _, files in os.walk(bundle.TEMPLATES):
            for f in files:
                with open(os.path.join(dirpath, f), encoding="utf-8") as fh:
                    text = fh.read()
                for b in bad:
                    self.assertNotIn(b, text, os.path.join(dirpath, f))


if __name__ == "__main__":
    unittest.main()
