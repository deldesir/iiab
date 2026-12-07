"""The practice box between its patches and its rehearsals, through a terminal that hangs up, an upgrade
left half way, a lease past its grace, and a VM that goes down while it is rehearsed."""
import os
import pty
import signal
import subprocess
import sys
import time

import pytest

from fleet_tool import cli, config
from test_fleet_editions import (C1, C2, THIS, TODAY, _catalog_with_rows, _edition, _head, _no_sleep, _practice, _probe_with,
                                 _vm)
from test_fleet_tool import _script_bench_run, lease_key  # noqa: F401


def test_a_hangup_from_a_dropped_terminal_still_stops_the_vm(tmp_path):
    """The rehearsal runs in a terminal (no nohup) and the ssh session drops while the box boots or is
    being checked (nothing in flight): the terminal is hung up and SIGHUP arrives. The VM this run
    started must be stopped again."""
    ready, stopped = tmp_path / "ready", tmp_path / "stopped"
    script = tmp_path / "run.py"
    script.write_text(f"""
import os, sys, time, types
sys.path.insert(0, {str(config.SCRIPTS)!r})
os.environ["FLEET_NO_NETWORK"] = "1"
from fleet_tool import editions, vm
editions.read_edition = lambda eid: {{}}
editions.select_boxes = lambda inv, ids, all_: [{{"id": "box-004", "alias": "school", "platform": "iiab", "mode": "pull", "owner": "self", "vm": "demo-school"}}]
editions.label = lambda b: b["id"]
editions.in_window = lambda b: True
editions._start_practice_box = lambda box, power: power.update(started=True)
vm.vm_power = lambda box, on: open({str(stopped)!r}, "w").write("stopped") or True
def _rehearse(a, inv, m, box, power):
    print("checking the box before anything moves")
    open({str(ready)!r}, "w").write("ready")
    time.sleep(20)                                   # the check / the boot grace: nothing in flight
    return 0
editions._rehearse = _rehearse
editions.rehearse(types.SimpleNamespace(id="x", on="box-004", now=True), {{}})
""")
    master, slave = pty.openpty()
    p = subprocess.Popen([sys.executable, str(script)], stdin=slave, stdout=slave, stderr=slave, close_fds=True)
    os.close(slave)
    try:
        for _ in range(100):
            if ready.exists():
                break
            try:
                os.read(master, 4096)                # keep the terminal drained
            except OSError:
                pass
            time.sleep(0.1)
        assert ready.exists()
        os.close(master)                             # the ssh session drops: the terminal hangs up
        p.send_signal(signal.SIGHUP)
        p.wait(timeout=30)
    finally:
        if p.poll() is None:
            p.kill()
    assert stopped.exists(), "the hang-up ended the rehearsal and the VM it started was left running"


def test_a_practice_box_can_take_the_heads_patch_before_its_next_rehearsal(scratch, fake, bench_less, monkeypatch, capsys):
    """The head (edition-2026.09) took a security patch; the practice box is on it at the cut (C1), its VM on.
    A rehearsal of the next edition is refused until the box runs the patch (C2), and the check's own
    advice (fleet upgrade box-004) must then move it there."""
    _no_sleep(monkeypatch)
    _practice(scratch)
    _vm(fake, monkeypatch, "Running")
    _edition(scratch, eid="edition-2026.09", commit=C1, extra=f"published={TODAY} current\nprevious=none\npatch.1={C2} {TODAY} security a fix\n")
    _head(scratch, current="edition-2026.09")
    _edition(scratch, commit="f" * 40)
    run = fake.hosts["school.example.test"]["run"]
    run["targets="] = _probe_with(iiab_edition="edition-2026.09", edition_line="current", edition_until="2027-03-31", edition_commit=C1,
                                  iiab_commit=C1)
    run["true"] = (0, "")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    with pytest.raises(SystemExit, match="starts from the head"):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    inv = config.load_inventory()
    from fleet_tool import checks
    r = checks.check_box(next(b for b in inv["boxes"] if b["id"] == "box-004"), inv, config.load_catalog())
    advice = [x["message"] for x in r["findings"] if x["code"] == "edition"]
    assert any("fleet upgrade box-004" in m for m in advice), advice
    capsys.readouterr()
    cli.main(["upgrade", "box-004", "--now"])                       # what the check says to do, the VM on
    out = capsys.readouterr().out
    moved = [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "MODE=upgrade" in c[2]]
    assert moved, "no hub command moves the practice box onto its head's patch, and every rehearsal is refused until it runs it:\n" + out


def test_an_expired_lease_past_its_grace_does_not_hold_a_practice_box_rehearsal_back(scratch, fake, bench_less, monkeypatch):
    """FLEET.md: an expired lease never holds its rehearsal back. A practice box not rehearsed for 45 days
    (term 30, grace 15) reads readonly; a fleet without auto_renew."""
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    _vm(fake, monkeypatch, "Stopped")
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40, lease="readonly 2026-10-01 - ok")
    run["true"] = (0, "")
    run["fleet-edition.hold 2>/dev/null"] = (0, "0123456789ab\n")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    try:
        assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 0
    except SystemExit as e:
        pytest.fail(f"refused: {e}")


def test_a_rehearsal_whose_upgrade_stopped_half_way_does_not_stop_the_vm_as_found(scratch, fake, bench_less, monkeypatch, capsys):
    """The upgrade fails, and its own way back fails too: edition-run.sh leaves the move half way
    (STAMP.moving; fleet rollback finishes it). The box is not where the rehearsal found it, so the VM
    is to be left on for fleet rollback, and the output must not say it was stopped as found."""
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    seen, now = _vm(fake, monkeypatch, "Stopped")
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)
    run["true"] = (0, "")
    run["fleet-edition.hold 2>/dev/null"] = (0, "")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    verdicts = {1: "EDITION-PREFLIGHT-OK",
                2: "EDITION-FAILED: kiwix failed under the edition, and on the way back kiwix failed too: the checkout is at"
                   " abc1234; fleet rollback runs the way back's roles again once the fault is mended"}
    real = fake.run_on
    runs = {"n": 0}

    def run_on(box, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if cmd.startswith("tail -n +5 /root/edition-run-"):
            return 0, "step 3\n" + verdicts.get(runs["n"], "EDITION-OK: moved")
        if "targets=" in cmd and runs["n"] >= 2:                 # what the box says now: a move stopped half way
            return _probe_with(iiab_commit="0" * 40, edition_moving="1")
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    rc = cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert rc == 1 and runs["n"] == 2, out
    assert not [a for a in seen if a[:2] == ["multipass", "stop"]], "VM stopped with the move half way on the box:\n" + out


def test_a_practice_box_whose_vm_stopped_during_the_rehearsal_is_not_said_to_be_left_running(scratch, fake, bench_less, monkeypatch, capsys):
    """The VM stops (a crash, a host asleep) after the second upgrade: the check fails it, the way back cannot
    reach the box. The output must not say the VM was left running."""
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    seen, now = _vm(fake, monkeypatch, "Stopped")
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)
    run["true"] = (0, "")
    run["fleet-edition.hold 2>/dev/null"] = (0, "0123456789ab\n")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    real_run, real_scp = fake.run_on, fake.scp_to
    runs = {"n": 0}

    def run_on(box, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if runs["n"] >= 4 and now["state"] == "Stopped" or ("targets=" in cmd and runs["n"] == 4):
            now["state"] = "Stopped"
            return 255, "ssh: connect to host school.example.test port 22: No route to host"
        return real_run(box, cmd, timeout)

    def scp_to(b, src, dest, mode="0755"):
        if now["state"] == "Stopped" and runs["n"] >= 4:
            raise subprocess.CalledProcessError(255, ["scp"])
        return real_scp(b, src, dest, mode)
    monkeypatch.setattr(fake, "run_on", run_on)
    monkeypatch.setattr(fake, "scp_to", scp_to)
    rc = cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert rc == 1 and now["state"] == "Stopped", out
    assert "left running" not in out, "the VM is stopped, and the output says it was left running:\n" + out
