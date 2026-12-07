"""A practice box's VM in the states a rehearsal can meet: suspended (frozen, not off), already on, a second
Ctrl-C in the cleanup, the step back read before the VM stops, and its own pause lifted only when it is."""
import pytest

from fleet_tool import checks, cli, config, editions
from test_fleet_editions import C1, THIS, _catalog_with_rows, _edition, _no_sleep, _practice, _probe_with, _vm
from test_fleet_tool import _script_bench_run

HOLD_READ = "fleet-edition.hold 2>/dev/null"


def _setup(scratch, fake, monkeypatch, state="Stopped"):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    seen, now = _vm(fake, monkeypatch, state)
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)
    run["true"] = (0, "")
    run[HOLD_READ] = (0, "0123456789ab\n")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    return seen, now, run


def _box():
    inv = config.load_inventory()
    return inv, next(b for b in inv["boxes"] if b["id"] == "box-004")


def test_a_suspended_vm_keeps_the_record_of_the_run_left_in_flight(scratch, fake, bench_less, monkeypatch):
    _, now, run = _setup(scratch, fake, monkeypatch, "Running")
    inv, box = _box()
    mark = editions.left_on_mark(box)
    editions.RUN_IN_FLIGHT["box-004"] = "edition-run-1"         # Ctrl-C while the upgrade's unit ran: left on
    try:
        editions._stop_practice_box(box, {"touched": True, "done": False, "keep_on": ""})
    finally:
        editions.RUN_IN_FLIGHT.pop("box-004", None)
    assert mark.exists() and "may still be going" in mark.read_text()
    now["state"] = "Suspended"                                  # saved by its host (multipass suspend, a host that sleeps): the run frozen in it
    run["targets="] = (255, "ssh: connect to host school.example.test port 22: No route to host")
    r = checks.check_box(box, inv, config.load_catalog())
    assert mark.exists(), ("a suspended VM resumes with the edition run still in it, yet the check drops the record: "
                           f"{r['status']} {[x['message'] for x in r['findings'] if x['code'] == 'practice']}")


def test_a_rehearsal_does_not_stop_a_resumed_vm_under_a_move_the_probe_reads_running(scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch, "Suspended")
    run["targets="] = _probe_with(iiab_commit=C1, edition_moving="running")   # checkout already at the target, the release lock held
    with pytest.raises(SystemExit) as e:
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    stops = [a for a in seen if a[:2] == ["multipass", "stop"]]
    assert not stops, f"VM stopped while the probe read a move under way on the box (refused with: {e.value}):\n{out}"


def test_a_rehearsal_that_does_not_own_the_vm_keeps_its_left_on_record(scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch, "Running")
    inv, box = _box()
    mark = editions.left_on_mark(box)
    editions._stop_practice_box(box, {"touched": True, "done": True,
                                      "keep_on": "it is not back where the rehearsal found it, and fleet rollback box-004 needs it on"})
    assert mark.exists() and now["state"] == "Running"
    run["targets="] = _probe_with(iiab_commit=C1)               # still on the new edition: not back
    with pytest.raises(SystemExit):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    capsys.readouterr()
    assert now["state"] == "Running" and not [a for a in seen if a[:2] == ["multipass", "stop"]]
    r = checks.check_box(box, inv, config.load_catalog())
    warned = [x["message"] for x in r["findings"] if x["code"] == "practice"]
    assert mark.exists() or warned, (f"VM still on, box still not back, and neither the record nor the check says so: {r['status']} "
                                     f"{[x['message'] for x in r['findings']]}")


def test_a_second_ctrl_c_in_the_cleanup_does_not_leave_the_vm_on_silently(scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch, "Stopped")
    _, box = _box()
    mark = editions.left_on_mark(box)
    real_on, real_local = fake.run_on, fake.run_local
    runs = {"n": 0, "first": False}

    def run_on(b, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if "targets=" in cmd and runs["n"] == 2:                 # first Ctrl-C: the check after the upgrade
            runs["first"] = True
            raise KeyboardInterrupt
        return real_on(b, cmd, timeout)

    def run_local(argv):
        if runs["first"] and "info" in argv:                    # second Ctrl-C: while the cleanup reads the VM's state
            raise KeyboardInterrupt
        return real_local(argv)
    monkeypatch.setattr(fake, "run_on", run_on)
    monkeypatch.setattr(fake, "run_local", run_local)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert now["state"] == "Stopped" or "left running" in out or mark.exists(), "VM left on, unrecorded and unsaid:\n" + out


def test_the_way_back_is_read_before_the_vm_is_stopped(scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch, "Stopped")
    real = fake.run_on
    runs = {"n": 0}
    reads_after_back = []
    good = _probe_with(iiab_commit="0" * 40)
    crit = (0, good[1].replace("disk_free_gb=120", "disk_free_gb=1"))

    def run_on(b, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if "targets=" in cmd:
            if runs["n"] >= 5:
                reads_after_back.append(cmd)
            if runs["n"] >= 4:                                  # CRIT after the second upgrade, and still after the way back
                return crit
        return real(b, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    rc = cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert rc == 1 and "-- back to where the rehearsal began" in out and runs["n"] == 5, out
    assert reads_after_back or now["state"] == "Running", "the way back was never checked and the VM was stopped:\n" + out


def test_a_failed_lift_is_not_said_lifted_before_the_vm_is_stopped(scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch, "Stopped")
    real = fake.run_on
    runs = {"n": 0}
    good = _probe_with(iiab_commit="0" * 40)
    crit = (0, good[1].replace("disk_free_gb=120", "disk_free_gb=1"))

    def run_on(b, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if "targets=" in cmd and runs["n"] == 2:
            return crit                                         # CRIT after the upgrade: back, then the lift
        if "rm -f /etc/iiab/fleet-edition.hold" in cmd:
            return 255, "ssh: connect to host school.example.test port 22: Connection timed out"
        return real(b, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert not ("is lifted" in out and now["state"] == "Stopped"), "lift failed over ssh, said lifted, VM stopped:\n" + out
