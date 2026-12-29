"""The erpnext role: the storefront is published only when asked, and the desk's fixtures can run again and again."""
import copy
import importlib.util
import json
import re
import subprocess
import sys
import types
from pathlib import Path

import jinja2
import pytest
import yaml

ROLE = Path(__file__).resolve().parents[2] / "roles" / "erpnext"


def _files_a_run_includes(tmp_path, tags="all", **local_vars):
    """Run the role's own main.yml over its own defaults, each task file it includes replaced by one that leaves a mark."""
    tmp_path.mkdir(exist_ok=True)
    main = (ROLE / "tasks" / "main.yml").read_text()
    names = re.findall(r"include_tasks: (\S+)", main)
    (tmp_path / "main.yml").write_text(main)
    for name in names:
        mark = {"ansible.builtin.lineinfile": {"path": str(tmp_path / "marks"), "line": name, "create": True, "mode": "0644"}}
        tasks = yaml.safe_load((ROLE / "tasks" / name).read_text())
        (tmp_path / name).write_text(yaml.safe_dump([{**mark, "tags": sorted({tag for task in tasks for tag in task.get("tags", [])})}]))
    variables = {**yaml.safe_load((ROLE / "defaults" / "main.yml").read_text()), "erpnext_install": True, "erpnext_enabled": True, "erpnext_installed": True,
                 "skip_role_on_error": False, "iiab_state_file": "x", "iiab_ini_file": str(tmp_path / "iiab.ini"), **local_vars}
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "vars": variables,
                                     "tasks": [{"ansible.builtin.import_tasks": "main.yml"}]}]))
    run = subprocess.run(["ansible-playbook", "-i", "localhost,", "--tags", tags, str(play)], capture_output=True, text=True, cwd=tmp_path)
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


class _Till:
    """The till's branding record and the site's names, as the script reads and writes them."""

    def __init__(self, record=None, app_name=None, company=None):
        self.single = {"BrainWise Branding": record, "Website Settings": {"app_name": app_name}, "Global Defaults": {"default_company": company}}
        self.db, self.commits = self, 0

    def exists(self, doctype, name):
        return doctype == "DocType" and self.single.get(name) is not None

    def get_single_value(self, doctype, field):
        return self.single[doctype].get(field)

    def set_single_value(self, doctype, field, value):
        self.single[doctype][field] = value

    def commit(self):
        self.commits += 1

    def get_single(self, doctype):
        fields = dict(self.single[doctype])
        return types.SimpleNamespace(get=fields.get, set=fields.__setitem__, generate_signature=lambda: fields.update(encrypted_signature=f"signed {fields['brand_text']}"))


VENDOR = {"enabled": 1, "brand_text": "Powered by", "brand_name": "BrainWise", "brand_url": "https://vendor.test", "enable_server_validation": 1, "log_tampering_attempts": 1}


def _name_the_till(site, monkeypatch, business="", host="https://shop.test/erp"):
    script = (ROLE / "templates" / "till_name.py.j2").read_text()
    script = re.sub(r"\{\{ erpnext_business_name.*?\}\}", json.dumps(business), script)
    script = re.sub(r"\{\{ erpnext_host_name.*?\}\}", json.dumps(host), script)
    assert "{{" not in script
    monkeypatch.setitem(sys.modules, "frappe", site)
    module = types.ModuleType("till_name")
    exec(script, module.__dict__)  # noqa: S102 (the role's own script)
    module.run()
    return site.single["BrainWise Branding"]


@pytest.mark.parametrize("business, app_name, company, shown", [
    ("Chez Rose", "Frappe", "Demo Company", "Chez Rose"),      # local_vars first
    ("", "Corner Shop", "Demo Company", "Corner Shop"),                      # then the site's own name
    ("", "Frappe", "Demo Company", "Demo Company"),                      # Frappe's default is not a shop
])
def test_the_till_carries_the_shops_name_and_address(monkeypatch, business, app_name, company, shown):
    site = _Till(dict(VENDOR), app_name, company)
    record = _name_the_till(site, monkeypatch, business)
    assert (record["brand_text"], record["brand_name"], record["brand_url"]) == (shown, "POS", "https://shop.test")
    assert record["enabled"] == 1                                        # off would bring the app's default back
    assert record["encrypted_signature"] == f"signed {shown}"


def test_a_named_till_is_written_once(monkeypatch, capsys):
    site = _Till(dict(VENDOR))
    first = dict(_name_the_till(site, monkeypatch, "Chez Rose"))
    assert _name_the_till(site, monkeypatch, "Chez Rose") == first
    assert site.commits == 1 and "already Chez Rose POS" in capsys.readouterr().out


def test_a_name_the_site_already_has_stays_without_one_in_local_vars(monkeypatch):
    own = {**VENDOR, "brand_text": "Corner Shop", "brand_name": "POS"}
    site = _Till(dict(own), app_name="Another name")
    assert _name_the_till(site, monkeypatch) == own and site.commits == 0


@pytest.mark.parametrize("record", [None, dict(VENDOR)])
def test_a_site_without_a_till_or_without_a_name_is_left_alone(monkeypatch, record):
    site = _Till(copy.deepcopy(record), app_name="Frappe")
    assert _name_the_till(site, monkeypatch) == record and site.commits == 0


def test_every_run_names_the_till_and_the_tag_runs_that_step_alone(tmp_path):
    assert "till-name.yml" in _files_a_run_includes(tmp_path / "all")
    assert _files_a_run_includes(tmp_path / "tagged", tags="till-name") == ["till-name.yml"]


def test_the_nginx_tag_refreshes_the_nginx_files_alone(tmp_path):
    assert "nginx.yml" not in _files_a_run_includes(tmp_path / "all")
    assert _files_a_run_includes(tmp_path / "tagged", tags="erpnext-nginx") == ["nginx.yml"]
    tasks = yaml.safe_load((ROLE / "tasks" / "nginx.yml").read_text())
    tagged = [task for task in tasks if "erpnext-nginx" in task.get("tags", [])]
    # the first one opens the whole sites folder to nginx, which an install needs once
    assert tagged == tasks[1:] and "chmod" in tasks[0]["ansible.builtin.shell"]


@pytest.mark.parametrize("accounts, before, after", [
    ([], 0, 1),
    ([{"status": "Inactive", "disabled": 0}], 0, 1),
    ([{"status": "Active", "disabled": 1}], 0, 1),
    ([{"status": "Active", "disabled": 0}], 1, 0),       # an account was added since
    ([{"status": "Active", "disabled": 0}], 0, 0),
    ([], 1, 1),
    ([], None, None),                                    # the site has no such job
])
def test_whatsapps_nightly_job_runs_only_with_an_active_account(monkeypatch, accounts, before, after):
    commits, job = [], None if before is None else types.SimpleNamespace(name="sync", stopped=before)

    def exists(doctype, want):
        assert doctype == "WA Account"
        return any(all(a[k] == v for k, v in want.items()) for a in accounts)

    def set_value(doctype, name, field, value):
        assert (doctype, name) == ("Scheduled Job Type", "sync")
        setattr(job, field, value)

    db = types.SimpleNamespace(get_value=lambda *args, **kwargs: job, exists=exists, set_value=set_value, commit=lambda: commits.append(1))
    monkeypatch.setitem(sys.modules, "frappe", types.SimpleNamespace(db=db))
    module = types.ModuleType("whatsapp_jobs")
    exec((ROLE / "templates" / "whatsapp_jobs.py.j2").read_text(), module.__dict__)  # noqa: S102 (the role's own script)
    module.run()
    assert (job and job.stopped) == after
    assert len(commits) == (1 if before != after else 0)


def test_the_whatsapp_tag_runs_that_step_alone(tmp_path):
    assert _files_a_run_includes(tmp_path, tags="whatsapp-jobs") == ["whatsapp-jobs.yml"]


@pytest.mark.parametrize("own_folder, settings", [(False, "/etc/mysql/mariadb.conf.d/99-erpnext.cnf"), (True, "/etc/mariadb/mariadb.conf.d/99-erpnext.cnf")])
def test_mariadb_is_found_where_each_ubuntu_keeps_it(own_folder, settings):
    # the folders of the mariadb-common packages of Ubuntu 26.04 and 27.04
    tasks = {name: yaml.safe_load((ROLE / "tasks" / name).read_text()) for name in ("dependencies.yml", "site.yml")}
    looked, = [t for t in tasks["dependencies.yml"] if t.get("register") == "mariadb_own_folder"]
    assert looked["ansible.builtin.stat"]["path"] == "/etc/mariadb/mariadb.conf.d"
    written, = [t["ansible.builtin.template"] for t in tasks["dependencies.yml"] if t.get("notify") == "Restart mariadb"]
    assert jinja2.Template(written["dest"]).render(mariadb_own_folder={"stat": {"exists": own_folder}}) == settings
    asked = [value["login_unix_socket"] for t in tasks["site.yml"] for key, value in t.items() if key.startswith("ansible.mysql.")]
    assert asked == ["{{ mariadb_socket }}"] * 3


@pytest.mark.parametrize(("release", "library"), [
    ("ubuntu-2404", "libmysqlclient-dev"), ("ubuntu-2604", "libmysqlclient-dev"), ("ubuntu-2704", "libmariadb-dev"),
])
def test_the_database_client_can_log_in_to_mariadb(release, library):
    # libmysqlclient 9.7 of Ubuntu 27.04 has no mysql_native_password, the login of a MariaDB user with a password
    tasks = yaml.safe_load((ROLE / "tasks" / "dependencies.yml").read_text())
    packages, = [t["ansible.builtin.apt"]["name"] for t in tasks if t["name"] == "Install ERPNext system dependencies"]
    env = jinja2.Environment(autoescape=True)
    env.tests["version"] = lambda ours, other, how: {">=": ours >= other}[how]
    asked = {env.from_string(p).render(is_ubuntu=True, os_ver=release) for p in packages}
    assert asked & {"libmysqlclient-dev", "libmariadb-dev"} == {library}


def test_a_build_starts_every_service_it_stopped():
    # systemctl(1): a pattern names the units in memory only, and the one of a stopped worker is gone from it
    tasks = yaml.safe_load((ROLE / "tasks" / "build.yml").read_text())
    after = tasks[next(i for i, t in enumerate(tasks) if "block" in t) + 1:]
    assert not [t["name"] for t in after if "*" in str(t.get("ansible.builtin.shell"))]
    started = [t for t in after if t.get("ansible.builtin.systemd", {}).get("state") == "restarted"]
    assert len(started) == 1 and {"frappe-bench-web.target", "frappe-bench-workers.target", "frappe-bench-frappe-schedule.service"} <= set(started[0]["loop"])
