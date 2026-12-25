"""The erpnext role: the storefront is published only when asked, and the desk's fixtures can run again and again."""
import importlib.util
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[2] / "roles" / "erpnext"


def _files_a_run_includes(tmp_path, **local_vars):
    """Run the role's own main.yml over its own defaults, each task file it includes replaced by one that leaves a mark."""
    main = (ROLE / "tasks" / "main.yml").read_text()
    names = re.findall(r"include_tasks: (\S+)", main)
    (tmp_path / "main.yml").write_text(main)
    for name in names:
        (tmp_path / name).write_text(yaml.safe_dump([{"ansible.builtin.lineinfile": {"path": str(tmp_path / "marks"), "line": name, "create": True, "mode": "0644"}}]))
    variables = {**yaml.safe_load((ROLE / "defaults" / "main.yml").read_text()), "erpnext_install": True, "erpnext_enabled": True, "erpnext_installed": True,
                 "skip_role_on_error": False, "iiab_state_file": "x", "iiab_ini_file": str(tmp_path / "iiab.ini"), **local_vars}
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "vars": variables,
                                     "tasks": [{"ansible.builtin.import_tasks": "main.yml"}]}]))
    run = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play)], capture_output=True, text=True, cwd=tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    return (tmp_path / "marks").read_text().split()


@pytest.mark.parametrize("local_vars, cli, publish", [
    ({}, False, False),
    ({"storefront_repo": "https://example.test/shop.git"}, True, False),
    ({"storefront_repo": "https://example.test/shop.git", "storefront_publish": True}, True, True),
    ({"storefront_publish": True}, False, False),
])
def test_a_run_updates_builder_cli_and_publishes_the_storefront_only_when_asked(tmp_path, local_vars, cli, publish):
    ran = _files_a_run_includes(tmp_path, **local_vars)
    assert ("builder-cli.yml" in ran, "storefront-sync.yml" in ran) == (cli, publish)
    if publish:
        assert ran.index("builder-cli.yml") < ran.index("storefront-sync.yml")      # the tool is there before it is used


def test_the_builder_cli_tasks_reach_neither_the_site_nor_its_pages():
    tasks = (ROLE / "tasks" / "builder-cli.yml").read_text()
    commands = "\n".join(line for line in tasks.splitlines() if not line.lstrip().startswith("#"))
    assert "npm install -g ." in commands
    assert not re.search(r"builder push|--publish|bench|storefront_dir", commands)


class _Site:
    """As much of a Frappe site as the fixtures use: records in tables, child rows kept when only their parent is deleted."""

    children = {"Workspace": {"roles": "Has Role"}, "Workspace Sidebar": {"items": "Workspace Sidebar Item"}}

    def __init__(self):
        self.tables = {}
        self.db = self

    def _match(self, row, want):
        return row.get("name") == want if isinstance(want, str) else all(row.get(k) == v for k, v in want.items())

    def exists(self, doctype, want):
        return any(self._match(r, want) for r in self.tables.get(doctype, []))

    def delete(self, doctype, want):
        self.tables[doctype] = [r for r in self.tables.get(doctype, []) if not self._match(r, want)]

    def set_value(self, doctype, name, field, value):
        next(r for r in self.tables[doctype] if r["name"] == name)[field] = value

    def commit(self):
        pass

    def get_meta(self, doctype):
        fields = [types.SimpleNamespace(options=o) for o in self.children.get(doctype, {}).values()]
        return types.SimpleNamespace(get_table_fields=lambda: fields)

    def get_doc(self, record):
        def insert(ignore_permissions=False):
            doctype, name = record["doctype"], record.get("name") or record["label"]
            children = self.children.get(doctype, {})
            self.tables.setdefault(doctype, []).append({**{k: v for k, v in record.items() if k not in children}, "name": name})
            for field, child in children.items():
                for row in record.get(field, []):
                    self.tables.setdefault(child, []).append({**row, "parent": name, "parenttype": doctype})
        return types.SimpleNamespace(insert=insert)


def test_the_desk_has_each_webshop_entry_once_however_often_the_role_runs(tmp_path, monkeypatch, capsys):
    template = (ROLE / "templates" / "db_fixtures.py.j2").read_text()
    script = re.sub(r"\{% if erpnext_two_factor.*?\{% else %\}\n(.*?)\{% endif %\}\n", r"\1", template, flags=re.S)      # as rendered with no second factor
    assert "{%" not in script and "{{" not in script
    site = _Site()
    # a row of another record stays
    site.tables["Has Role"] = [{"role": "Accounts User", "parent": "Accounting", "parenttype": "Workspace"}]
    monkeypatch.setitem(sys.modules, "frappe", site)
    (tmp_path / "db_fixtures.py").write_text(script)
    spec = importlib.util.spec_from_file_location("db_fixtures", tmp_path / "db_fixtures.py")
    fixtures = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixtures)
    for _ in range(3):
        fixtures.run()
    assert "Error" not in capsys.readouterr().out
    assert [r["label"] for r in site.tables["Workspace Sidebar Item"]] == ["Items", "Collections", "Categories", "Pending Carts", "Orders", "Reviews", "Settings"]
    assert [(r["parent"], r["role"]) for r in site.tables["Has Role"]] == [("Accounting", "Accounts User"), ("Webshop", "System Manager"), ("Webshop", "Website Manager")]
    assert sorted(r["name"] for r in site.tables["Workspace"]) == ["POSNext", "Webshop"]
