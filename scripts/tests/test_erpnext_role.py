"""The erpnext role: the storefront is published only when asked, and the desk's fixtures can run again and again."""
import copy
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
    """As much of a Frappe site as the fixtures use: records in tables, savepoints, child rows kept when only their parent is deleted.

    With module_navigation the site has Sidebar records, and its Workspace Sidebar records are an archive that refuses a new row."""

    children = {"Workspace": {"roles": "Has Role"}, "Workspace Sidebar": {"items": "Workspace Sidebar Item"}}

    def __init__(self, module_navigation, apps):
        self.tables = {"DocType": [{"name": "Sidebar"}]} if module_navigation else {}
        self.archived, self.apps, self.db, self.saved = module_navigation, apps, self, {}

    def _match(self, row, want):
        return row.get("name") == want if isinstance(want, str) else all(row.get(k) == v for k, v in want.items())

    def exists(self, doctype, want):
        return any(self._match(r, want) for r in self.tables.get(doctype, []))

    def delete(self, doctype, want):
        self.tables[doctype] = [r for r in self.tables.get(doctype, []) if not self._match(r, want)]

    def set_value(self, doctype, name, field, value):
        next(r for r in self.tables[doctype] if r["name"] == name)[field] = value

    def savepoint(self, name):
        self.saved[name] = copy.deepcopy(self.tables)

    def rollback(self, *, save_point):
        self.tables = copy.deepcopy(self.saved[save_point])

    def commit(self):
        pass

    def get_installed_apps(self):
        return self.apps

    def get_meta(self, doctype):
        fields = [types.SimpleNamespace(options=o) for o in self.children.get(doctype, {}).values()]
        return types.SimpleNamespace(get_table_fields=lambda: fields)

    def get_doc(self, record):
        def insert(ignore_permissions=False, ignore_links=False):
            doctype, name = record["doctype"], record.get("name") or record["label"]
            if doctype == "Workspace Sidebar" and self.archived:
                raise ValueError(f"{name} is an archive of the previous navigation")
            if record.get("link_to") and not ignore_links and not self.exists(record["link_type"], record["link_to"]):
                raise ValueError(f"Could not find Link To: {record['link_to']}")
            children = self.children.get(doctype, {})
            self.tables.setdefault(doctype, []).append({**{k: v for k, v in record.items() if k not in children}, "name": name})
            for field, child in children.items():
                for row in record.get(field, []):
                    self.tables.setdefault(child, []).append({**row, "parent": name, "parenttype": doctype})
        return types.SimpleNamespace(insert=insert)


@pytest.fixture
def fixtures(tmp_path, monkeypatch):
    """The role's script, run a number of times on a site."""
    template = (ROLE / "templates" / "db_fixtures.py.j2").read_text()
    script = re.sub(r"\{% if erpnext_two_factor.*?\{% else %\}\n(.*?)\{% endif %\}\n", r"\1", template, flags=re.S)      # as rendered with no second factor
    assert "{%" not in script and "{{" not in script
    (tmp_path / "db_fixtures.py").write_text(script)

    def run(site, times):
        monkeypatch.setitem(sys.modules, "frappe", site)
        spec = importlib.util.spec_from_file_location("db_fixtures", tmp_path / "db_fixtures.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for _ in range(times):
            module.run()
    return run


ENTRIES = ["Items", "Collections", "Categories", "Pending Carts", "Orders", "Reviews", "Settings"]


def test_the_desk_has_each_webshop_entry_once_however_often_the_role_runs(fixtures, capsys):
    site = _Site(module_navigation=False, apps=["pos_next", "webshop"])
    site.tables["Workspace Sidebar"] = [{"name": "POSNext"}]
    site.tables["Has Role"] = [{"role": "Accounts User", "parent": "Accounting", "parenttype": "Workspace"}]      # a row of another record stays
    fixtures(site, 3)
    assert "Error" not in capsys.readouterr().out
    assert [r["label"] for r in site.tables["Workspace Sidebar Item"]] == ENTRIES
    assert [(r["parent"], r["role"]) for r in site.tables["Has Role"]] == [("Accounting", "Accounts User"), ("Webshop", "System Manager"), ("Webshop", "Website Manager")]
    assert sorted(r["name"] for r in site.tables["Workspace"]) == ["POSNext", "Webshop"]
    assert sorted(r["name"] for r in site.tables["Desktop Icon"]) == ["POSNext", "Webshop"]


@pytest.mark.parametrize("archive", [[], [{"name": "Webshop", "title": "as the site had it"}]])
def test_an_archived_sidebar_is_left_as_it_is_and_the_icons_are_made(fixtures, capsys, archive):
    site = _Site(module_navigation=True, apps=["pos_next", "webshop"])
    site.tables["Workspace Sidebar"] = copy.deepcopy(archive)
    fixtures(site, 2)
    assert "Error" not in capsys.readouterr().out
    assert site.tables["Workspace Sidebar"] == archive
    assert sorted(r["name"] for r in site.tables["Desktop Icon"]) == ["POSNext", "Webshop"]


def test_a_step_that_fails_deletes_nothing_and_the_rest_goes_on(fixtures, capsys):
    site = _Site(module_navigation=True, apps=["pos_next"])                    # no webshop app, and an icon left from before
    old = {"name": "Webshop", "label": "Webshop", "app": "webshop"}
    site.tables["Desktop Icon"] = [dict(old)]
    fixtures(site, 2)
    assert "Error creating Webshop Desktop Icon" in capsys.readouterr().out
    assert old in site.tables["Desktop Icon"] and sorted(r["name"] for r in site.tables["Desktop Icon"]) == ["POSNext", "Webshop"]
