"""export（R11-2、R14）の単体テスト。"""

import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aapstats import cli
from aapstats.export import FILES

from .test_p1 import make_client
from .test_p2 import BASE, page
from .test_p6 import routes
from .test_plan import make_sheet

try:
    import yaml
except ImportError:  # PyYAML がない環境では、読み込みを使うテストを飛ばす
    yaml = None

MODULE_ARGS = json.loads((Path(__file__).parent / "fixtures" / "module_args.json").read_text(encoding="utf-8"))


def export_routes():
    r = routes()
    r[BASE + "credentials/"] = page(
        [
            {"id": 20, "name": "ssh", "organization": 1, "credential_type": 1, "inputs": {"username": "root", "password": "$encrypted$"}, "summary_fields": {"credential_type": {"name": "Machine"}}},
            {"id": 21, "name": "dead-cred", "credential_type": 90, "inputs": {}},
            {"id": 22, "name": "scm-main", "credential_type": 2, "inputs": {"username": "bot", "ssh_key_data": "$encrypted$"}, "summary_fields": {"credential_type": {"name": "Source Control"}}},
            {"id": 23, "name": "scm-old", "credential_type": 2, "inputs": {}},
            {"id": 24, "name": "src-cred", "credential_type": 91, "inputs": {"url": "https://api", "token": "plain-but-secret-field"}},
            {"id": 25, "name": "galaxy", "credential_type": 4, "inputs": {}},
            {"id": 26, "name": "builtin", "credential_type": 4, "managed": True},
        ]
    )
    r[BASE + "credential_types/"] = page(
        [
            {"id": 90, "name": "my-type", "kind": "cloud", "inputs": {"fields": [{"id": "token", "secret": True}]}, "injectors": {"env": {"T": "{{ token }}"}}},
            {"id": 91, "name": "api-type", "kind": "cloud", "inputs": {"fields": [{"id": "url"}, {"id": "token", "secret": True}]}, "injectors": {"env": {"API_TOKEN": "{{ token }}"}}},
        ]
    )
    # 通常のインベントリ（ソースなし）のホストとグループ
    r[BASE + "inventories/"]["results"][1]["related"] = {"hosts": BASE + "inventories/4/hosts/", "groups": BASE + "inventories/4/groups/"}
    r[BASE + "inventories/4/hosts/"] = page([{"id": 1, "name": "web1", "enabled": True, "variables": "ansible_host: 10.0.0.1\npy: '{{ ansible_playbook_python }}'"}])
    r[BASE + "inventories/4/groups/"] = page([{"id": 7, "name": "web", "variables": "", "related": {"hosts": BASE + "groups/7/hosts/", "children": BASE + "groups/7/children/"}}])
    r[BASE + "groups/7/hosts/"] = page([{"name": "web1"}])
    r[BASE + "groups/7/children/"] = page([])
    return r


def run_export(sheet, outdir, *extra):
    c, _ = make_client(export_routes())
    out, err = io.StringIO(), io.StringIO()
    argv = ["export", "--decisions", sheet, "--output-dir", outdir, *extra]
    with mock.patch("aapstats.cli.load_settings", return_value=c.settings), mock.patch("aapstats.client.AapClient", return_value=c), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def load(path):
    class Loader(yaml.SafeLoader):
        pass

    Loader.add_constructor("!unsafe", lambda loader, node: {"__unsafe__": loader.construct_scalar(node)})
    with open(path, encoding="utf-8") as f:
        return yaml.load(f, Loader=Loader)


def unwrap(v):
    if isinstance(v, dict) and set(v) == {"__unsafe__"}:
        return v["__unsafe__"]
    if isinstance(v, dict):
        return {k: unwrap(x) for k, x in v.items()}
    if isinstance(v, list):
        return [unwrap(x) for x in v]
    return v


@unittest.skipIf(yaml is None, "PyYAML がない")
class TestExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        sheet = os.path.join(cls.tmp.name, "sheet.csv")
        make_sheet(sheet, overrides={"unused-inv": "移行"})
        cls.outdir = os.path.join(cls.tmp.name, "export")
        cls.code, cls.out, cls.err = run_export(sheet, cls.outdir)
        cls.data = {}
        for fname, var, _ in FILES:
            cls.data[var] = load(os.path.join(cls.outdir, fname))[var]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def rows(self, var):
        return {r["name"]: r for r in unwrap(self.data[var])}

    def test_exit_code_and_files(self):
        self.assertEqual(self.code, 0, self.err)
        names = sorted(os.listdir(self.outdir))
        self.assertEqual(names, sorted([f for f, _, _ in FILES] + ["vault_template.yml", "mapping_values.yml", "manifest.yml"]))
        for n in names:
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.outdir, n)).st_mode), 0o600)

    def test_keys_match_module_arguments(self):
        def check(rows, options, where):
            for row in rows:
                extra = set(row) - set(options)
                self.assertEqual(extra, set(), f"{where} にモジュールにない項目: {extra}")
                for k, v in row.items():
                    sub = options[k].get("suboptions")
                    if sub and isinstance(v, dict):
                        check([v], sub, f"{where}.{k}")
                    elif sub and isinstance(v, list):
                        check([x for x in v if isinstance(x, dict)], sub, f"{where}.{k}")

        for fname, var, module in FILES:
            if module is None:
                continue
            check(unwrap(self.data[var]), MODULE_ARGS[module], fname)

    def test_credentials_secret_values_are_vault_references(self):
        creds = self.rows("aap_credentials")
        self.assertEqual(creds["ssh"]["inputs"], {"username": "root", "password": "{{ vault_credentials['ssh']['password'] }}"})
        self.assertEqual(creds["scm-main"]["inputs"]["ssh_key_data"], "{{ vault_credentials['scm-main']['ssh_key_data'] }}")
        # 型の定義で秘密の項目は、値が平文で返っていても書き出さない
        self.assertEqual(creds["src-cred"]["inputs"], {"url": "https://api", "token": "{{ vault_credentials['src-cred']['token'] }}"})
        self.assertNotIn("builtin", creds)
        self.assertNotIn("dead-cred", creds)
        vault = load(os.path.join(self.outdir, "vault_template.yml"))
        self.assertEqual(vault["vault_credentials"]["ssh"], {"password": ""})
        for fname in os.listdir(self.outdir):
            text = Path(self.outdir, fname).read_text(encoding="utf-8")
            self.assertNotIn("$encrypted$", text)
            self.assertNotIn("plain-but-secret-field", text)

    def test_templates_in_source_values_are_unsafe(self):
        raw = self.data["aap_credential_types"]
        api = next(t for t in raw if t["name"] == "api-type")
        self.assertEqual(api["injectors"]["env"]["API_TOKEN"], {"__unsafe__": "{{ token }}"})
        host = self.data["aap_hosts"][0]
        self.assertIn("__unsafe__", host["variables"])
        ssh = next(c for c in self.data["aap_credentials"] if c["name"] == "ssh")
        self.assertIsInstance(ssh["inputs"]["password"], str)  # Vault の参照には印を付けない

    def test_dependencies_and_references_by_name(self):
        jts = self.rows("aap_job_templates")
        self.assertEqual(jts["active"]["project"], "main-proj")
        self.assertEqual(jts["active"]["inventory"], "inv")
        self.assertEqual(jts["active"]["credentials"], ["ssh"])
        self.assertNotIn("never", jts)
        projects = self.rows("aap_projects")
        self.assertEqual(projects["main-proj"]["credential"], "scm-main")
        self.assertEqual(self.rows("aap_inventory_sources")["src"]["source_project"], "src-proj")
        self.assertEqual(self.rows("aap_schedules")["nightly"]["unified_job_template"], "sched-only")

    def test_workflow_nodes(self):
        wf = self.rows("aap_workflow_job_templates")["live-wf"]
        self.assertTrue(wf["destroy_current_nodes"])
        node = wf["workflow_nodes"][0]
        self.assertEqual(node["unified_job_template"], {"name": "in-live-wf", "type": "job_template", "organization": {"name": "Org1"}} if "organization" in node["unified_job_template"] else {"name": "in-live-wf", "type": "job_template"})

    def test_hosts_and_groups_of_static_inventory(self):
        self.assertEqual(self.rows("aap_hosts")["web1"]["inventory"], "unused-inv")
        self.assertEqual(self.rows("aap_groups")["web"]["hosts"], ["web1"])

    def test_team_roles_and_mapping(self):
        roles = unwrap(self.data["aap_team_roles"])
        self.assertTrue(all(set(r) == {"team", "team_organization", "role_definition", "object_type", "object_name", "object_organization"} for r in roles))
        mapping = load(os.path.join(self.outdir, "mapping_values.yml"))
        self.assertEqual(set(mapping), {"scm_urls", "execution_environment_images", "instance_groups"})

    def test_manifest_records_decisions(self):
        m = load(os.path.join(self.outdir, "manifest.yml"))
        d = {(x["type"], x["name"]): x for x in m["decisions"]}
        self.assertEqual(d[("job_template", "active")]["decision"], "移行")
        self.assertEqual(d[("job_template", "active")]["decided_by"], "山田")
        self.assertEqual(d[("job_template", "never")]["decision"], "移行しない")
        self.assertEqual(m["source"]["host"], "https://aap.example.com")


class TestExportGuards(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_errors_write_nothing(self):
        sheet = os.path.join(self.tmp.name, "sheet.csv")
        make_sheet(sheet, overrides={"active": ""})
        outdir = os.path.join(self.tmp.name, "out")
        code, _, err = run_export(sheet, outdir)
        self.assertEqual(code, 3)
        self.assertFalse(os.path.exists(outdir))
        self.assertIn("書き出しませんでした", err)

    def test_non_empty_output_dir_requires_force(self):
        sheet = os.path.join(self.tmp.name, "sheet.csv")
        make_sheet(sheet)
        outdir = os.path.join(self.tmp.name, "out")
        os.makedirs(outdir)
        Path(outdir, "x").write_text("x")
        code, _, err = run_export(sheet, outdir)
        self.assertEqual(code, 2)
        code, _, _ = run_export(sheet, outdir, "--force")
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
