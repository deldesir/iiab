"""The fork's own promises about roles it changed, read from the task files themselves."""
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROLES = Path(__file__).resolve().parents[2] / "roles"


def test_support_keys_are_installed_only_when_enabled_and_absent_otherwise():
    tasks = ROLES / "tailscale" / "tasks"
    main, install, off = (yaml.safe_load((tasks / n).read_text()) for n in ("main.yml", "install.yml", "support-keys-off.yml"))
    # the keys go on only when the machine's owner asked for them
    add = next(t for t in install if "lineinfile" in t and t["lineinfile"].get("path") == "/root/.ssh/authorized_keys")
    assert "tailscale_support_keys" in str(add.get("when")) and "state" not in add["lineinfile"]
    assert not [t for t in install if t.get("lineinfile", {}).get("state") == "absent"]          # the removal is not left where it runs once
    # the removal is reached on every run of the role: its include does not depend on the role being installed for the first time
    inc = next(t for t in main if t.get("include_tasks") == "support-keys-off.yml")
    assert "tailscale_installed" not in str(inc.get("when")) and "not (tailscale_support_keys" in str(inc.get("when"))
    assert [t.get("include_tasks") for t in main if "include_tasks" in t].index("support-keys-off.yml") == 1   # after the install, so a first install ends without them too
    # and it removes exactly the keys the install would add: each one matched by one pattern, each pattern matching one
    remove = next(t for t in off if t.get("lineinfile", {}).get("state") == "absent")
    assert remove["lineinfile"]["path"] == "/root/.ssh/authorized_keys" and "when" not in remove
    keys, patterns = [i["pubkey"] for i in add["with_items"]], remove["with_items"]
    assert len(keys) == len(patterns) == 3
    for key in keys:
        assert sum(bool(re.search(p, key)) for p in patterns) == 1, key[-40:]
    assert sorted(patterns) == sorted(i["regexp"] for i in add["with_items"])
    for p in patterns:                                                                           # anchored at the end of the line: no other key is caught
        assert p.endswith("$") and not re.search(p, "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexampleexampleexampleexampleexampleexample fleet@example.test")


def test_a_service_settings_file_is_rendered_at_install_on_update_and_on_every_later_pass():
    tasks = ROLES / "uv-service" / "tasks"
    env = yaml.safe_load((tasks / "env.yml").read_text())
    # one template task writes the file, keeping the previous one beside it; the .local file is created once and never rewritten
    write = next(t for t in env if "ansible.builtin.template" in t)
    assert write["ansible.builtin.template"]["dest"] == "{{ svc_env_dest }}" and write["ansible.builtin.template"]["backup"] is True
    assert write["register"] == "uv_service_env"
    local = next(t for t in env if "ansible.builtin.copy" in t)
    assert local["ansible.builtin.copy"]["dest"] == "{{ svc_env_dest }}.local" and local["ansible.builtin.copy"]["force"] is False
    assert not [t for t in env if "ansible.builtin.template" in t and t["ansible.builtin.template"]["dest"].endswith(".local")]
    # and the three entries reach it: the install, the update entry (ai-update) and the enable entry (every later pass)
    for entry in ("main.yml", "update.yml", "enable.yml"):
        includes = [t.get("ansible.builtin.include_tasks") for t in yaml.safe_load((tasks / entry).read_text())]
        assert "env.yml" in includes, entry
        assert includes.index("env.yml") < includes.index("units.yml"), entry      # before the units, which a restart loads together with it
    # a rewritten file counts as a change of the service, so the calling role restarts on update
    record = next(t for t in yaml.safe_load((tasks / "update.yml").read_text()) if "ansible.builtin.set_fact" in t and "uv_service_changed" in t["ansible.builtin.set_fact"])
    assert "uv_service_env is changed" in record["ansible.builtin.set_fact"]["uv_service_changed"]
    # on a later pass the enable entry restarts the services after rendering, when the service is enabled
    enable = yaml.safe_load((tasks / "enable.yml").read_text())
    restart = next(t for t in enable if t.get("ansible.builtin.systemd", {}).get("state") == "restarted")
    assert enable.index(restart) > [t.get("ansible.builtin.include_tasks") for t in enable].index("env.yml")


def test_the_admin_console_is_fenced_to_loopback_and_the_vpn_on_its_own_locations_only():
    tasks = yaml.safe_load((ROLES / "9-local-addons" / "tasks" / "main.yml").read_text())
    fence = next(t for t in tasks if "ansible.builtin.replace" in t)
    rx = re.compile(fence["ansible.builtin.replace"]["regexp"], re.M)
    rep = fence["ansible.builtin.replace"]["replace"]
    sample = ("location /admin {\n   alias /opt/admin/console;\n}\nlocation ~ ^/admin/(.*)\\.php$ {\n    alias x;\n}\n"
              "location /iiab-cmd-service {\n  proxy_pass http://127.0.0.1:9000;\n}\nlocation /js-menu/menu-files/images/ {\n    autoindex on;\n}\n")
    fenced, n = rx.subn(rep, sample)
    assert n == 3                                                                                 # the console's three locations
    assert "location /js-menu/menu-files/images/ {\n    autoindex on;" in fenced                  # the menu's images stay open
    assert fenced.count("allow 127.0.0.1;") == 3 and fenced.count("deny all;") == 3 and "100.64.0.0/10" in fenced
    assert rx.subn(rep, fenced)[1] == 0                                                            # idempotent: a fenced location is left alone
    # only once the console's installer has written the file, and nginx is checked and reloaded on a change
    assert "admin_console_nginx.stat.exists" in fence["when"] and "admin_console_install" in fence["when"]
    after = tasks[tasks.index(fence) + 1:]
    assert any(t.get("ansible.builtin.command") == "nginx -t" and t.get("when") == "admin_console_fenced is changed" for t in after)
    assert any(t.get("ansible.builtin.service", {}).get("state") == "reloaded" and t.get("when") == "admin_console_fenced is changed" for t in after)


def test_the_second_factor_is_a_role_setting_applied_by_the_fixtures_script():
    import py_compile
    import tempfile
    jinja2 = pytest.importorskip("jinja2")
    defaults = yaml.safe_load((ROLES / "erpnext" / "defaults" / "main.yml").read_text())
    assert defaults["erpnext_two_factor"] == ""                                                    # off unless a box says otherwise
    src = (ROLES / "erpnext" / "templates" / "db_fixtures.py.j2").read_text()
    for method in ("", "Email", "OTP App"):
        out = jinja2.Environment(trim_blocks=True).from_string(src).render(erpnext_two_factor=method, erpnext_user_name="frappe", erpnext_site_name="site.local")
        p = Path(tempfile.mkdtemp()) / "db_fixtures.py"
        p.write_text(out)
        py_compile.compile(str(p), doraise=True)
        if method:
            assert f'"two_factor_method": "{method}"' in out and '"enable_two_factor_auth": 1' in out and "settings.save(" in out
        else:
            assert "enable_two_factor_auth" not in out and "left to the site" in out                # the site's own setting is not touched


@pytest.mark.parametrize("wanted, moves", [({}, True), ({"update": False}, False)])
def test_an_installed_service_tree_moves_to_its_version_unless_update_is_false(tmp_path, wanted, moves):
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                               *args], check=True, capture_output=True, text=True).stdout.strip()
    source, tree = tmp_path / "source", tmp_path / "tree"
    git("init", "-q", "-b", "main", str(source))
    git("-C", str(source), "commit", "-q", "--allow-empty", "-m", "one")
    git("clone", "-q", str(source), str(tree))
    git("-C", str(source), "commit", "-q", "--allow-empty", "-m", "two")
    before, newest = git("-C", str(tree), "rev-parse", "HEAD"), git("-C", str(source), "rev-parse", "HEAD")
    # the role's own task over the role's own defaults, without the change of user
    task = next(t for t in yaml.safe_load((ROLES / "uv-service" / "tasks" / "main.yml").read_text()) if "ansible.builtin.git" in t and t.get("register") == "uv_service_git")
    task = {k: v for k, v in task.items() if not k.startswith("become")}
    variables = {**yaml.safe_load((ROLES / "uv-service" / "defaults" / "main.yml").read_text()), **yaml.safe_load((ROLES / "uv-service" / "vars" / "main.yml").read_text()),
                 "uv_service": {"name": "x", "repo": str(source), "dir": str(tree), **wanted}}
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "vars": variables, "tasks": [task]}]))
    run = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play)], capture_output=True, text=True, cwd=tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    assert git("-C", str(tree), "rev-parse", "HEAD") == (newest if moves else before)


UNIT_ONLY = ("OnFailure", "OnSuccess", "StartLimitIntervalSec", "StartLimitBurst", "ConditionPathExists")


def misplaced(text):
    """The lines of a unit file that systemd reads under [Unit] alone and that stand in another section: it ignores them."""
    section, found = "", []
    for line in text.splitlines():
        if re.fullmatch(r"\[[A-Za-z]+\]\s*", line):
            section = line.strip()
        elif line.split("=")[0].strip() in UNIT_ONLY and section != "[Unit]":
            found.append(f"{section} {line}")
    return found


def test_a_unit_file_keeps_what_belongs_under_unit_there():
    assert misplaced("[Unit]\nOnFailure=a.service\n[Service]\nType=oneshot\n") == []
    assert misplaced("[Unit]\nDescription=x\n[Service]\nOnFailure=a.service\n") == ["[Service] OnFailure=a.service"]
    files = [p for p in ROLES.rglob("*") if re.search(r"\.(service|timer|path|socket|target)(\.j2)?$", p.name) and "0-DEPRECATED-ROLES" not in p.parts]
    assert len(files) > 50
    assert {str(p.relative_to(ROLES)): bad for p in files if (bad := misplaced(p.read_text(encoding="utf-8")))} == {}


def test_a_database_exists_before_the_flow_engine_turns_an_extension_on_in_it():
    tasks = ROLES / "rapidpro" / "tasks"
    install, database = (yaml.safe_load((tasks / n).read_text()) for n in ("install.yml", "database.yml"))
    includes = [t.get("ansible.builtin.include_tasks") for t in install]
    assert "bun.yml" in includes and "pgvector.yml" not in includes          # the install runs before the database is made
    steps = [next(k for k in t if k.startswith(("community.", "ansible."))) for t in database]
    assert steps.index("community.postgresql.postgresql_db") < steps.index("ansible.builtin.include_tasks")


def test_a_first_install_of_the_flow_engine_brings_the_source_its_docs_step_reads():
    tasks = ROLES / "rapidpro" / "tasks"
    install, static = (yaml.safe_load((tasks / n).read_text()) for n in ("install.yml", "static.yml"))
    reads = [t for t in static if "rapidpro_mailroom_src_dir" in str(t)]
    clones = [t["ansible.builtin.git"] for t in install if "rapidpro_mailroom_src_dir" in str(t.get("ansible.builtin.git"))]
    assert reads and len(clones) == 1
    assert clones[0]["update"] is False                                      # a tree that is there stays on its version


def test_the_first_admin_of_the_flow_engine_is_made_without_a_username():
    tasks = yaml.safe_load((ROLES / "rapidpro" / "tasks" / "admin.yml").read_text())
    create = next(t for t in tasks if t["name"] == "Create the admin user")
    command = create["ansible.builtin.shell"]
    assert "createsuperuser" not in command                                  # it asks for a username, and RapidPro's users have none
    assert "create_user(" in command and "is_superuser=True" in command
    assert "rapidpro_admin_password" not in command and create["no_log"] is True   # the password goes by the environment only


def test_every_database_task_names_its_database_and_login_in_full():
    dropped = {"db", "login", "host", "unix_socket", "port"}                 # short names community.postgresql 5.0.0 refuses

    def tasks(items):
        for t in items or []:
            yield t
            for part in ("block", "rescue", "always"):
                yield from tasks(t.get(part))

    seen, short = 0, []
    for path in sorted(ROLES.glob("*/tasks/*.yml")):
        found = yaml.safe_load(path.read_text())
        for t in tasks(found if isinstance(found, list) else []):
            for module, options in t.items():
                if module.split(".")[-1].startswith("postgresql_") and isinstance(options, dict):
                    seen += 1
                    short += [f"{path.parent.parent.name}/{path.name}: {t.get('name')}"] if dropped & set(options) else []
    assert seen and not short, short
