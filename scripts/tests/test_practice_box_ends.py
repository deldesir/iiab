"""The practice box through the ends of a rehearsal: a stale backup, a lease, a signal, an interrupt on the
new edition, a box gone silent, a lost answer, nohup, and the digest and renewals that pass over it."""
import subprocess
import sys

import pytest

from fleet_tool import cli, config
from test_fleet_editions import THIS, _catalog_with_rows, _edition, _no_sleep, _practice, _probe_with, _vm
from test_fleet_tool import _script_bench_run, lease_key  # noqa: F401


def _ready(fake):
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)
    run["true"] = (0, "")
    run["fleet-edition.hold 2>/dev/null"] = (0, "0123456789ab\n")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    return run


def test_a_practice_box_off_for_a_week_is_not_refused_for_the_age_of_its_own_backup(scratch, fake, bench_less, monkeypatch):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    _vm(fake, monkeypatch, "Stopped")
    run = _ready(fake)
    run["targets="] = (0, run["targets="][1].replace("box_backup_age_h=?", "box_backup_age_h=170"))   # last copy: a week ago, when it was last on
    try:
        assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 0
    except SystemExit as e:
        pytest.fail(f"refused: {e}")


def test_a_terminate_during_the_lease_renewal_ends_the_rehearsal(tmp_path):
    moved = tmp_path / "moved"
    script = tmp_path / "run.py"
    script.write_text(f"""
import os, signal, sys, time, types
sys.path.insert(0, {str(config.SCRIPTS)!r})
os.environ["FLEET_NO_NETWORK"] = "1"
from fleet_tool import editions, lease
editions.read_edition = lambda eid: {{}}
editions.select_boxes = lambda inv, ids, all_: [{{"id": "box-004", "platform": "iiab", "mode": "pull", "owner": "self", "vm": "demo-school"}}]
editions.in_window = lambda b: True
editions._start_practice_box = lambda box, power: power.update(started=True)
editions._stop_practice_box = lambda box, power, may_stop=True: None
def renew_due(inv, boxes, ahead=False):
    os.kill(os.getpid(), signal.SIGTERM)        # as if it arrived during the lease's scp or ssh
    time.sleep(5)
    return []
lease.renew_due = renew_due
def _rehearse(a, inv, m, box, power):
    open({str(moved)!r}, "w").write("moved")
    return 0
editions._rehearse = _rehearse
editions.rehearse(types.SimpleNamespace(id="x", on="box-004", now=True), {{"auto_renew": True}})
""")
    p = subprocess.run([sys.executable, str(script)], timeout=30, capture_output=True, text=True)
    assert not moved.exists(), "SIGTERM swallowed by the lease renewal; the rehearsal went on:\n" + p.stdout + p.stderr


def test_an_interrupt_after_the_upgrade_does_not_stop_the_vm_with_the_box_on_the_new_edition(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    seen, now = _vm(fake, monkeypatch, "Stopped")
    _ready(fake)
    real = fake.run_on
    runs = {"n": 0}

    def run_on(box, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if "targets=" in cmd and runs["n"] == 2:          # preflight and upgrade done: the check after the upgrade
            raise KeyboardInterrupt
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert runs["n"] == 2
    assert not [a for a in seen if a[:2] == ["multipass", "stop"]], "VM stopped with the box on the new edition:\n" + out


def test_the_wait_after_start_uses_the_settled_reading(scratch, fake, bench_less, monkeypatch):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    _vm(fake, monkeypatch, "Stopped")
    _ready(fake)
    settled = _probe_with(iiab_commit="0" * 40)
    probes = iter([(124, "timeout")] + [settled] * 50)                  # the first probe on a slow boot times out
    real = fake.run_on

    def run_on(box, cmd, timeout=120):
        if "targets=" in cmd and box["id"] == "box-004":
            return next(probes)
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    try:
        assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 0
    except SystemExit as e:
        pytest.fail(f"refused on the stale first reading although the box settled: {e}")


def test_a_practice_box_that_went_down_after_the_second_upgrade_does_not_pass_its_rehearsal(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    seen, now = _vm(fake, monkeypatch, "Stopped")
    _ready(fake)
    real = fake.run_on
    runs = {"n": 0}

    def run_on(box, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if "targets=" in cmd and runs["n"] == 4:          # preflight, upgrade, rollback, upgrade again: the box powered off after it
            now["state"] = "Stopped"
            return 255, "ssh: connect to host school.example.test port 22: No route to host"
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    rc = cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert rc != 0 and "REHEARSAL-OK" not in out, out


def test_a_start_whose_answer_was_lost_does_not_stop_the_vm_under_the_run(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    seen, now = _vm(fake, monkeypatch, "Stopped")
    _ready(fake)
    real = fake.run_on
    runs = {"n": 0}

    def run_on(box, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
            if runs["n"] == 2:                            # the upgrade: unit started, then the retry's mv found no .new file
                return 1, "mv: cannot stat '/root/edition-run.sh.new': No such file or directory"
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert not [a for a in seen if a[:2] == ["multipass", "stop"]], "VM stopped while the upgrade's unit may run:\n" + out


def test_a_rehearsal_started_under_nohup_survives_the_hangup(tmp_path):
    done = tmp_path / "done"
    script = tmp_path / "run.py"
    script.write_text(f"""
import os, signal, sys, time, types
signal.signal(signal.SIGHUP, signal.SIG_IGN)        # what nohup leaves to the process
sys.path.insert(0, {str(config.SCRIPTS)!r})
os.environ["FLEET_NO_NETWORK"] = "1"
from fleet_tool import editions
editions.read_edition = lambda eid: {{}}
editions.select_boxes = lambda inv, ids, all_: [{{"id": "box-004", "platform": "iiab", "mode": "pull", "owner": "self"}}]
editions.in_window = lambda b: True
def _rehearse(a, inv, m, box, power):
    os.kill(os.getpid(), signal.SIGHUP)              # the ssh session that ran nohup closes
    time.sleep(1)
    open({str(done)!r}, "w").write("done")
    return 0
editions._rehearse = _rehearse
editions.rehearse(types.SimpleNamespace(id="x", on="box-004", now=True), {{}})
""")
    p = subprocess.run([sys.executable, str(script)], timeout=30, capture_output=True, text=True)
    assert done.exists(), "a hang-up under nohup ended the rehearsal:\n" + p.stdout + p.stderr


def test_the_digest_does_not_ask_to_renew_a_practice_box_lease_the_night_leaves_alone(lease_key, scratch, fake, bench_less, monkeypatch):  # noqa: F811
    import datetime as dt
    import json
    lease = lease_key
    _practice(scratch)
    _vm(fake, monkeypatch, "Stopped")
    yml = scratch / "fleet.yml"
    yml.write_text(yml.read_text() + "auto_renew: true\n")
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    today = lease.today_for(box)
    lease.stored_path("box-004").parent.mkdir(parents=True, exist_ok=True)
    lease.stored_path("box-004").write_text(json.dumps(lease.sign({"v": 1, "box": "box-004", "issued": (today - dt.timedelta(days=20)).isoformat(),
                                                                    "expires": (today + dt.timedelta(days=10)).isoformat(), "grace_days": 14, "ladder": False})))
    fake.hosts["school.example.test"]["run"]["targets="] = (255, "ssh: connect to host school.example.test port 22: No route to host")
    assert cli.main(["check", "--all", "--no-push"]) == 0
    digest = (scratch / "state" / "latest-digest.txt").read_text()
    assert "lease to renew" not in digest.splitlines()[0], digest.splitlines()[:6]


def test_lease_renew_all_passes_over_a_practice_box_that_is_off(lease_key, scratch, fake, bench_less, monkeypatch, capsys):  # noqa: F811
    import datetime as dt
    import json
    lease = lease_key
    _practice(scratch)
    _vm(fake, monkeypatch, "Stopped")
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    today = lease.today_for(box)
    lease.stored_path("box-004").parent.mkdir(parents=True, exist_ok=True)
    lease.stored_path("box-004").write_text(json.dumps(lease.sign({"v": 1, "box": "box-004", "issued": (today - dt.timedelta(days=20)).isoformat(),
                                                                    "expires": (today + dt.timedelta(days=10)).isoformat(), "grace_days": 14, "ladder": False})))
    real_scp = fake.scp_to

    def scp_to(b, src, dest, mode="0755"):
        if b["id"] == "box-004":
            raise subprocess.CalledProcessError(1, ["scp"])
        return real_scp(b, src, dest, mode)
    monkeypatch.setattr(fake, "scp_to", scp_to)
    rc = cli.main(["lease", "renew", "--all"])
    out = capsys.readouterr().out
    assert rc == 0, out
