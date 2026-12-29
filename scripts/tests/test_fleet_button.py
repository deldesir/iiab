"""The program behind the buttons of the fleet's page (scripts/fleet-button), against a stand-in systemd: what it starts, what it refuses, and how it says a run ended.
Its root rule and the task console's off switch are in roles/fleet_hub."""
import fcntl
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
ROLE = SCRIPTS.parent / "roles/fleet_hub/tasks/enable-or-disable.yml"


@pytest.fixture
def button(tmp_path, monkeypatch):
    loader = importlib.machinery.SourceFileLoader("fleet_button", str(SCRIPTS / "fleet-button"))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    b = importlib.util.module_from_spec(importlib.util.spec_from_loader("fleet_button", loader))
    loader.exec_module(b)
    b.RUNS, b.asked, b.going, b.starts, b.answers = tmp_path / "runs", [], {}, True, True

    def run(argv, **kw):
        assert isinstance(argv, list) and not kw.get("shell")            # nothing it is handed is ever read by a shell
        b.asked.append(argv)
        ok, out = b.answers, ""
        if argv[0] == "systemd-run":
            ok, out = b.starts, ""
        elif argv[1] == "list-units":
            out = "\n".join(f"{u} loaded active running" for u in b.going)
        elif argv[1] == "show":
            out = b.going.get(argv[-1], "inactive") + "\n"
        return types.SimpleNamespace(returncode=0 if ok else 1, stdout=out, stderr="" if ok else "Failed to start transient service unit\n")
    monkeypatch.setattr(b.subprocess, "run", run)
    monkeypatch.setattr(b.time, "time", lambda: 1798458897.4)
    return b


def says(b, capsys, *args):
    """(exit code, what it printed, what it complained of)"""
    try:
        b.main(list(args))
        rc = 0
    except SystemExit as e:
        rc = e.code
    out = capsys.readouterr()
    return rc, out.out.strip(), out.err.strip()


def started(b):
    return [a[a.index("--") + 1:] for a in b.asked if a[0] == "systemd-run"]


@pytest.mark.parametrize("action, command", [
    ("check", ["/usr/local/sbin/fleet", "check", "box-004"]),
    ("reboot", ["/usr/local/sbin/fleet", "reboot", "box-004"]),          # never --now: the machine's night window is the fleet command's to keep
    ("suspend", ["/usr/local/sbin/fleet", "suspend", "box-004", "--reason=asked on the fleet's page"]),
    ("resume", ["/usr/local/sbin/fleet", "resume", "box-004"])])
def test_each_action_is_one_fixed_command_in_a_service_of_its_own(button, capsys, action, command):
    assert says(button, capsys, "start", action, "box-004") == (0, "1798458897", "")
    assert started(button) == [command]
    log, end = button.RUNS / "1798458897.log", button.RUNS / "1798458897.end"
    assert button.asked == [["systemctl", "list-units", "--plain", "--no-legend", "fleet-button-*"], [
        "systemd-run", "--quiet", "--collect", "--unit=fleet-button-1798458897", f"--description=fleet {action} box-004, asked on the fleet's page", "--service-type=exec", "--setenv=PYTHONUNBUFFERED=1",
        f"--property=StandardOutput=append:{log}", f"--property=StandardError=append:{log}", "--property=KillMode=process",
        f"--property=ExecStopPost=/bin/sh -c 'echo \"$$EXIT_CODE $$EXIT_STATUS\" > {end}.new && sync {end}.new && mv {end}.new {end}'", "--", *command]]
    button.asked.clear()
    assert says(button, capsys, "stop", "1798458897") == (0, "", "") and button.asked == [["systemctl", "stop", "--no-block", "fleet-button-1798458897"]]
    assert (button.RUNS / "1798458897.log").stat().st_mode & 0o777 == 0o600 and button.RUNS.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("name", ["box-004; id", "box-004\nid", "box-004\n", "$(id)", "`id`", "box-004 --now", "--now", "-h", "all", "", " box-004", "../box-004", "box_004", "BOX-004", "bóx",
                                  "box-٤", "x" * 41, "box-004\0"])
def test_a_name_that_is_not_a_machines_starts_nothing(button, capsys, name):
    assert says(button, capsys, "start", "check", name) == (2, "", "fleet-button: not the name of one machine")
    assert not button.asked and not button.RUNS.exists()


@pytest.mark.parametrize("args", [("start", "upgrade", "box-004"), ("start", "runrole", "box-004"), ("start", "check;id", "box-004"), ("start", "", "box-004"), ("start", "check"), ("start", "reboot", "box-004", "--now"),
                                  ("start", "suspend", "box-004", "--reason=x"), ("ended", "1798458897"), ("state",), ("state", "../../etc/shadow"), ("state", "17984588971"), ("state", "١٢"), ("state", "12"),
                                  ("stop", "12"), ("stop", "*"), ("--help",), ()])
def test_only_four_actions_and_the_runs_it_knows(button, capsys, args):
    rc, out, err = says(button, capsys, *args)
    assert (rc, out) == (2, "") and err.startswith("fleet-button: ") and not button.asked


def test_two_presses_in_one_second_are_two_runs(button, capsys):
    assert [says(button, capsys, "start", "check", b)[1] for b in ("box-004", "box-005", "box-004")] == ["1798458897", "1798458898", "1798458899"]
    assert [c[2] for c in started(button)] == ["box-004", "box-005", "box-004"]


@pytest.mark.parametrize("systemd, end, state", [
    ("active", None, "running"), ("activating", None, "running"), ("", None, "running"),      # an empty answer is not an end
    ("deactivating", "exited 0\n", "running"),                          # its end is written, and it is not over yet
    ("inactive", "exited 0\n", "done"), ("inactive", "exited 1\n", "failed"), ("inactive", "exited 143\n", "failed"),
    ("inactive", "killed TERM\n", "stopped"), ("inactive", "killed KILL\n", "stopped"), ("inactive", "dumped SEGV\n", "stopped"),
    ("failed", "exited 1\n", "failed"),
    ("inactive", None, "lost"), ("inactive", "", "lost")])                # the machine went off under it
def test_how_a_run_stands(button, capsys, monkeypatch, systemd, end, state):
    says(button, capsys, "start", "reboot", "box-004")
    (button.RUNS / "1798458897.log").write_text("== box-004: rebooting\n\n   back after ~50s\n")
    if end is not None:
        (button.RUNS / "1798458897.end").write_text(end)
    button.going = {"fleet-button-1798458897": systemd}
    os.utime(button.RUNS / "1798458897.log", (1798458990, 1798458990))
    monkeypatch.setattr(button.time, "time", lambda: 1798459050.2)        # a minute after the last line it printed
    rc, out, _ = says(button, capsys, "state", "1798458897")
    assert rc == 0 and json.loads(out) == {"state": state, "began": True, "quiet": 60, "lines": ["== box-004: rebooting", "   back after ~50s"]}
    monkeypatch.setattr(button.time, "time", lambda: 1798455390.0)        # the clock was set back an hour
    assert json.loads(says(button, capsys, "state", "1798458897")[1])["quiet"] == 0
    (button.RUNS / "1798458897.log").write_text("waiting: another fleet command holds the inventory\n")
    said = json.loads(says(button, capsys, "state", "1798458897")[1])     # its turn had not come
    assert not said["began"] and said["state"] == ("waiting" if state == "running" else state)


def test_a_systemd_that_does_not_answer_says_nothing_of_how_a_run_ended(button, capsys):
    says(button, capsys, "start", "check", "box-004")
    button.answers = False
    assert says(button, capsys, "state", "1798458897") == (2, "", "fleet-button: systemd did not answer")
    assert says(button, capsys, "stop", "1798458897")[0] == 2


def test_the_last_lines_of_a_long_run(button, capsys):
    says(button, capsys, "start", "check", "box-004")
    (button.RUNS / "1798458897.log").write_bytes(b"\xff" * 70000 + b"\n" + b"".join(b"line %d\n" % i for i in range(60)))
    assert json.loads(says(button, capsys, "state", "1798458897")[1])["lines"] == [f"line {i}" for i in range(20, 60)]


def test_a_run_that_did_not_start_leaves_nothing_behind(button, capsys, monkeypatch):
    button.starts = False
    real = button.subprocess.run

    def run(argv, **kw):
        if argv[0] == "systemd-run":
            (button.RUNS / "1798458897.end").write_text("exited 1\n")      # systemd may have come as far as its end
        return real(argv, **kw)
    monkeypatch.setattr(button.subprocess, "run", run)
    assert says(button, capsys, "start", "check", "box-004") == (2, "", "fleet-button: systemd did not start it: Failed to start transient service unit")
    assert not list(button.RUNS.iterdir())


def test_where_no_record_can_be_kept_nothing_starts(button, capsys, tmp_path):
    (tmp_path / "file").write_text("")
    button.RUNS = tmp_path / "file/runs"
    assert says(button, capsys, "start", "check", "box-004") == (2, "", "fleet-button: no record of a run can be kept here (Not a directory)") and not started(button)


def test_no_more_than_eight_runs_at_once_and_the_last_five_hundred_kept(button, capsys):
    button.going = {f"fleet-button-{i}.service": "active" for i in range(8)}
    assert says(button, capsys, "start", "check", "box-004") == (2, "", "fleet-button: too many runs are going already") and not started(button)
    button.going.popitem()
    button.RUNS.mkdir()
    for i in range(501):
        for kind in ("log", "end"):
            (button.RUNS / f"{1000 + i}.{kind}").write_text("exited 0")
    assert says(button, capsys, "start", "check", "box-004")[0] == 0
    left = sorted(p.name for p in button.RUNS.iterdir())
    assert "1000.log" not in left and "1000.end" not in left and "1001.log" in left and len(left) == 1001


def test_a_run_that_waits_for_another_fleet_command_says_so(button, capsys, tmp_path):
    """With the real lock of the fleet command: what it prints last while it waits, and once it goes on."""
    says(button, capsys, "start", "check", "box-004")
    log = button.RUNS / "1798458897.log"
    button.going = {"fleet-button-1798458897": "active"}
    (tmp_path / "state").mkdir()
    code = "import sys; sys.path.insert(0, sys.argv[1]); from fleet_tool import config; config.acquire_lock(); input()"
    with open(tmp_path / "state/.lock", "w") as first, log.open("w") as to:
        fcntl.flock(first, fcntl.LOCK_EX)
        second = subprocess.Popen([sys.executable, "-u", "-c", code, str(SCRIPTS)], stdin=subprocess.PIPE, stdout=to, stderr=to, env={"FLEET_STATE": str(tmp_path / "state"), "PATH": "/usr/bin:/bin"})
        until(lambda: "waiting" in log.read_text())
        assert json.loads(says(button, capsys, "state", "1798458897")[1])["state"] == "waiting"
        fcntl.flock(first, fcntl.LOCK_UN)
        until(lambda: "ended" in log.read_text())
        assert json.loads(says(button, capsys, "state", "1798458897")[1])["state"] == "running"
        second.communicate(b"\n", timeout=20)


def until(true):
    import time as clock
    for _ in range(200):
        if true():
            return
        clock.sleep(0.05)
    raise AssertionError("it never came")


# ---- the role

def steps(buttons=True, enabled=True, console=True):
    """The tasks of the role that touch the root rule, the program or the task console, with whether each runs under these settings."""
    from jinja2.nativetypes import NativeEnvironment
    known = {"fleet_hub_enabled": enabled, "fleet_hub_buttons": buttons, "fleet_hub_console": console, "fleet_hub_page_user": "frappe", "fleet_hub_scripts": "/s",
             "fleet_hub_console_files": {"results": [{"stat": {"exists": True}}, {"stat": {"exists": True}}]}, "fleet_hub_console_gone": {"changed": True}}
    env = NativeEnvironment()
    return [t for t in yaml.safe_load(ROLE.read_text()) if "when" not in t or "fleet_hub_units" in str(t["when"]) or env.from_string("{{ " + t["when"] + " }}").render(known)]


def test_the_root_rule_names_one_program_and_goes_with_the_setting():
    rule = next(t["ansible.builtin.copy"] for t in steps() if t.get("ansible.builtin.copy", {}).get("dest") == "/etc/sudoers.d/fleet-button")
    assert [ln for ln in rule["content"].splitlines() if not ln.startswith("#")] == ["{{ fleet_hub_page_user }} ALL=(root) NOPASSWD: /usr/local/sbin/fleet-button"]
    assert (rule["mode"], rule["owner"], rule["validate"]) == ("0440", "root", "visudo -cf %s")
    program = next(t["ansible.builtin.copy"] for t in steps() if t.get("ansible.builtin.copy", {}).get("dest") == "/usr/local/sbin/fleet-button")
    assert (program["mode"], program["owner"]) == ("0755", "root")
    for off in (steps(buttons=False), steps(enabled=False)):
        assert not [t for t in off if t.get("ansible.builtin.copy", {}).get("dest", "").endswith("/fleet-button")]
        assert ["/etc/sudoers.d/fleet-button", "/usr/local/sbin/fleet-button"] in [t.get("with_items") for t in off]


def test_the_task_console_goes_with_its_root_rule_and_its_door():
    gone = ["/etc/systemd/system/semaphore.service", "/etc/sudoers.d/semaphore-fleet", "/etc/nginx/sites-enabled/semaphore-tailnet.conf"]
    off = steps(console=False)
    order = [t.get("with_items") == gone or t.get("ansible.builtin.systemd", {}).get("name") == "semaphore.service" for t in off]
    assert order.count(True) == 2 and next(t for t in off if t.get("ansible.builtin.systemd", {}).get("name") == "semaphore.service")["ansible.builtin.systemd"]["state"] == "stopped"
    assert gone not in [t.get("with_items") for t in steps()]
