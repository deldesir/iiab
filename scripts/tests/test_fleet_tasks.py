"""The task wrappers (scripts/fleet-tasks): what the task console runs for a named task. They
are handed a machine id and little else, from a form or from the fleet site's console
too, so nothing they are handed may reach the fleet command as an option of its own."""
import os
import subprocess
from pathlib import Path

import pytest

TASKS = Path(__file__).resolve().parents[1] / "fleet-tasks"


def run(tmp_path, script, **env):
    """Run one wrapper with a pretend sudo that writes down what it was asked to run."""
    said = tmp_path / "ran"
    said.unlink(missing_ok=True)
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "sudo").write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$RAN"\n')
    (fake / "sudo").chmod(0o755)
    r = subprocess.run(["bash", str(TASKS / script)], env={"PATH": f"{fake}:{os.environ['PATH']}", "RAN": str(said), **env}, capture_output=True, text=True)
    return r.returncode, (said.read_text().splitlines() if said.exists() else None)


@pytest.mark.parametrize("script", ["check.sh", "reboot.sh", "suspend.sh", "resume.sh", "preflight.sh", "upgrade.sh", "runrole.sh"])
@pytest.mark.parametrize("bad", ["--all", "-x", "--now", "--help", "box-004 --now", "Box-004", "box;id", "$(id)"])
def test_a_machine_id_is_never_an_option(tmp_path, script, bad):
    rc, ran = run(tmp_path, script, BOX=bad, ROLE="tailscale")
    assert rc == 2 and ran is None, (script, bad, ran)                 # refused before the fleet command is reached


def test_what_each_wrapper_runs_for_a_plain_id(tmp_path):
    fleet = ["-n", "/usr/local/sbin/fleet"]
    assert run(tmp_path, "check.sh", BOX="box-004") == (0, [*fleet, "check", "box-004"])
    assert run(tmp_path, "check.sh") == (0, [*fleet, "check", "--all"])                      # no id: the whole fleet, as before
    assert run(tmp_path, "reboot.sh", BOX="box-004") == (0, [*fleet, "reboot", "box-004"])
    assert run(tmp_path, "reboot.sh", BOX="box-004", NOW="yes") == (0, [*fleet, "reboot", "box-004", "--now"])
    assert run(tmp_path, "reboot.sh", BOX="all") == (0, [*fleet, "reboot", "--all"])        # the operator's own word for every remote box
    assert run(tmp_path, "resume.sh", BOX="box-004") == (0, [*fleet, "resume", "box-004"])
    assert run(tmp_path, "suspend.sh", BOX="box-004", REASON="three months late") == (0, [*fleet, "suspend", "box-004", "--reason=three months late"])
    assert run(tmp_path, "suspend.sh", BOX="box-004", REASON="--anyway -x") == (0, [*fleet, "suspend", "box-004", "--reason=--anyway -x"])     # one argument, never an option
    assert run(tmp_path, "suspend.sh", BOX="box-004") == (0, [*fleet, "suspend", "box-004", "--reason="])
    assert run(tmp_path, "runrole.sh", BOX="box-004", ROLE="tailscale") == (0, [*fleet, "runrole", "box-004", "tailscale"])
    assert run(tmp_path, "runrole.sh", BOX="box-004", ROLE="--tags") == (2, None)
    assert run(tmp_path, "update-tool.sh") == (0, [*fleet, "self-update"])
    assert run(tmp_path, "update-console.sh") == (0, [*fleet, "console", "update"])
    assert run(tmp_path, "update-console.sh", MIGRATE="yes") == (0, [*fleet, "console", "update", "--migrate"])
    assert run(tmp_path, "update-console.sh", MIGRATE="--now") == (0, [*fleet, "console", "update"])          # anything but yes is no
    rc, ran = run(tmp_path, "runrole.sh", BOX="box-004", ROLE="ai-update", VARS='{"ai_update_accept_migrations": true}')
    assert rc == 0 and ran[:-1] == [*fleet, "runrole", "box-004", "ai-update", "--vars"] and "fleet-runrole-vars." in ran[-1]
    assert not Path(ran[-1]).exists()                                                        # the wrapper's file is removed after the run
    for script in ("reboot.sh", "suspend.sh", "resume.sh"):
        assert run(tmp_path, script) == (2, None)                                            # no id at all


def test_the_console_restarts_one_machine_and_always_inside_its_window(tmp_path):
    fleet = ["-n", "/usr/local/sbin/fleet"]
    assert run(tmp_path, "reboot.sh", BOX="box-004", NOW="yes", FLEET_FROM_CONSOLE="1") == (0, [*fleet, "reboot", "box-004"])     # the window is not the page's to set aside
    assert run(tmp_path, "reboot.sh", BOX="all", FLEET_FROM_CONSOLE="1") == (2, None)
    assert run(tmp_path, "reboot.sh", BOX="all", FLEET_FROM_CONSOLE="0") == (0, [*fleet, "reboot", "--all"])                      # an operator at the task console keeps both
