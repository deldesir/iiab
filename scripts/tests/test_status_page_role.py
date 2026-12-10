"""roles/status_page: one fixed command, root only, that runs a script from a clone and nothing more."""
import shlex
from pathlib import Path

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[2] / "roles" / "status_page"


def tasks(name):
    return yaml.safe_load((ROLE / "tasks" / name).read_text())


def render(**values):
    jinja2 = pytest.importorskip("jinja2")
    env = jinja2.Environment(trim_blocks=True, keep_trailing_newline=True)   # as the template module renders
    env.filters["quote"] = lambda s: shlex.quote(str(s))
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    return env.from_string((ROLE / "templates" / "status-page.sh.j2").read_text()).render({**defaults, **values})


def test_the_command_runs_the_script_with_its_arguments_quoted_and_passes_its_own():
    text = render(status_page_dir="/opt/iiab/status-page", status_page_script="status/page.py",
                  status_page_args=["--board", "a b"])
    last = text.strip().splitlines()[-1]
    assert last == "exec /usr/bin/python3 -I /opt/iiab/status-page/status/page.py --board 'a b' \"$@\""
    assert shlex.split(last)[:4] == ["exec", "/usr/bin/python3", "-I", "/opt/iiab/status-page/status/page.py"]


def test_the_defaults_name_no_repository_and_no_script():
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    assert defaults["status_page_repo"] == "" and defaults["status_page_script"] == ""
    assert defaults["status_page_args"] == []


def test_install_refuses_an_empty_repository_or_script_or_a_path_out_of_the_clone():
    check = tasks("install.yml")[0]["ansible.builtin.assert"]["that"]
    assert "status_page_repo | length > 0" in check and "status_page_script | length > 0" in check
    assert any("'..'" in c for c in check) and any("match('/')" in c for c in check)
    assert "status_page_args is sequence and status_page_args is not string" in check


def test_the_clone_and_the_command_are_for_root_alone():
    install = tasks("install.yml")
    folder = next(t for t in install if t.get("ansible.builtin.file", {}).get("state") == "directory")
    assert folder["ansible.builtin.file"]["mode"] == "0700" and folder["ansible.builtin.file"]["owner"] == "root"
    put = next(t for t in tasks("enable-or-disable.yml") if "ansible.builtin.template" in t)
    assert put["ansible.builtin.template"]["mode"] == "0700" and put["when"] == "status_page_enabled"


def test_disabling_removes_the_command():
    off = next(t for t in tasks("enable-or-disable.yml") if "ansible.builtin.file" in t)
    assert off["ansible.builtin.file"] == {"path": "{{ status_page_command }}", "state": "absent"}
    assert off["when"] == "not status_page_enabled"


def test_every_run_while_enabled_moves_the_clone_to_its_version_and_disabling_needs_no_clone():
    main = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())
    block = next(t for t in main if "block" in t)["block"]
    include = next(t for t in block if t.get("ansible.builtin.include_tasks") == "install.yml")
    assert include["when"] == "status_page_enabled"     # every run while enabled, not only the first
    switch = next(t for t in block if t.get("ansible.builtin.include_tasks") == "enable-or-disable.yml")
    assert "when" not in switch                        # removing the command needs neither the repository nor the network
    clone = next(t for t in tasks("install.yml") if "ansible.builtin.git" in t)["ansible.builtin.git"]
    assert clone["update"] is True and clone["force"] is True and clone["version"] == "{{ status_page_version }}"


def test_no_timer_service_port_or_web_page():
    text = "\n".join(p.read_text() for p in ROLE.rglob("*") if p.is_file() and p.suffix in (".yml", ".j2"))
    for word in ("systemd", "nginx", ".timer", ".service", "listen"):
        assert word not in text, word
