"""A rehearsal that stops short after it began to move a practice box leaves the VM on, records why, and says
so without guessing where the box stands; a box that went down on its own is said to be off."""
import pytest

from fleet_tool import cli, config
from test_fleet_editions import THIS, _catalog_with_rows, _edition, _no_sleep, _practice, _probe_with, _vm
from test_fleet_tool import _script_bench_run

HOLD_READ = "fleet-edition.hold 2>/dev/null"


def _setup(scratch, fake, monkeypatch, hold="0123456789ab\n"):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    seen, now = _vm(fake, monkeypatch, "Stopped")
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)
    run["true"] = (0, "")
    run[HOLD_READ] = (0, hold)
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    return seen, now


def test_an_interrupt_after_the_rollback_leaves_the_vm_on_without_guessing_the_edition(scratch, fake, bench_less, monkeypatch, capsys):
    """What the cleanup says and does at this end of the rehearsal."""
    seen, now = _setup(scratch, fake, monkeypatch)
    verdicts = {1: "EDITION-PREFLIGHT-OK", 2: "EDITION-OK: moved; roles run: kiwix", 3: "EDITION-ROLLBACK-OK: back, paused (0123456789ab)"}
    real = fake.run_on
    runs = {"n": 0}

    def run_on(box, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if cmd.startswith("tail -n +5 /root/edition-run-"):
            return 0, "step 3\n" + verdicts.get(runs["n"], "EDITION-OK: moved")
        if HOLD_READ in cmd and runs["n"] == 3:
            raise KeyboardInterrupt                  # Ctrl-C just after the rollback's verdict was printed
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert "EDITION-ROLLBACK-OK" in out
    assert "on the new edition" not in out and "fleet rollback box-004" not in out, \
        "the rollback ended, yet the cleanup says the box is on the new edition and asks for another rollback:\n" + out


def test_interrupt_after_the_way_back_of_a_failed_rehearsal_does_not_leave_its_pause_behind_a_vm_said_as_found(scratch, fake, bench_less, monkeypatch, capsys):
    """What the cleanup says and does at this end of the rehearsal."""
    seen, now = _setup(scratch, fake, monkeypatch, hold="fedcba987654\n")
    verdicts = {1: "EDITION-PREFLIGHT-OK", 2: "EDITION-OK: moved; roles run: kiwix", 3: "EDITION-ROLLBACK-OK: back, paused (fedcba987654)"}
    real = fake.run_on
    runs = {"n": 0}
    good = _probe_with(iiab_commit="0" * 40)
    crit = (0, good[1].replace("disk_free_gb=120", "disk_free_gb=1"))  # CRIT: disk free 1 GB

    def run_on(box, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if cmd.startswith("tail -n +5 /root/edition-run-"):
            return 0, "step 3\n" + verdicts.get(runs["n"], "EDITION-OK: moved")
        if "targets=" in cmd and runs["n"] == 2:
            return crit
        if HOLD_READ in cmd and runs["n"] == 3:
            raise KeyboardInterrupt                  # Ctrl-C while the way back's pause is read
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert "-- back to where the rehearsal began" in out, out
    lifted = [c for c in fake.calls if c[0] == "run_on" and "rm -f /etc/iiab/fleet-edition.hold" in c[2]]
    assert lifted or "as it was before the rehearsal" not in out, \
        "the box holds the way back's own pause and the VM is said to be stopped as it was before:\n" + out


def test_the_cleanup_does_not_say_a_pause_is_lifted_when_it_was_not(scratch, fake, bench_less, monkeypatch, capsys):
    """What the cleanup says and does at this end of the rehearsal."""
    seen, now = _setup(scratch, fake, monkeypatch)
    verdicts = {1: "EDITION-PREFLIGHT-OK", 2: "EDITION-OK: moved; roles run: kiwix", 3: "EDITION-ROLLBACK-OK: back, paused (0123456789ab)"}
    real = fake.run_on
    runs = {"n": 0}

    def run_on(box, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if cmd.startswith("tail -n +5 /root/edition-run-"):
            return 0, "step 3\n" + verdicts.get(runs["n"], "EDITION-OK: moved")
        if "targets=" in cmd and runs["n"] == 3:
            raise KeyboardInterrupt                  # Ctrl-C while the rollback is checked
        if "rm -f /etc/iiab/fleet-edition.hold" in cmd:
            return 255, "ssh: connect to host school.example.test port 22: No route to host"
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert "is lifted" not in out, "the lift failed over ssh and the cleanup says it is lifted:\n" + out


def test_a_second_ctrl_c_during_the_cleanups_lift_does_not_leave_the_vm_on(scratch, fake, bench_less, monkeypatch, capsys):
    """What the cleanup says and does at this end of the rehearsal."""
    seen, now = _setup(scratch, fake, monkeypatch)
    verdicts = {1: "EDITION-PREFLIGHT-OK", 2: "EDITION-OK: moved; roles run: kiwix", 3: "EDITION-ROLLBACK-OK: back, paused (0123456789ab)"}
    real = fake.run_on
    runs = {"n": 0}

    def run_on(box, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if cmd.startswith("tail -n +5 /root/edition-run-"):
            return 0, "step 3\n" + verdicts.get(runs["n"], "EDITION-OK: moved")
        if "targets=" in cmd and runs["n"] == 3:
            raise KeyboardInterrupt                  # first Ctrl-C while the rollback is checked
        if "rm -f /etc/iiab/fleet-edition.hold" in cmd:
            raise KeyboardInterrupt                  # second Ctrl-C while the cleanup lifts the pause
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert now["state"] == "Stopped" or "left running" in out, "VM left on silently:\n" + out


def test_interrupt_after_a_failed_upgrade_that_went_back_by_itself_does_not_leave_its_pause_behind(scratch, fake, bench_less, monkeypatch, capsys):
    """What the cleanup says and does at this end of the rehearsal."""
    seen, now = _setup(scratch, fake, monkeypatch, hold="aaaabbbbcccc\n")
    verdicts = {1: "EDITION-PREFLIGHT-OK",
                2: "EDITION-FAILED: kiwix failed under the edition; the box is back at abc1234, paused (aaaabbbbcccc)"}
    real = fake.run_on
    runs = {"n": 0}

    def run_on(box, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if cmd.startswith("tail -n +5 /root/edition-run-"):
            return 0, "step 3\n" + verdicts.get(runs["n"], "EDITION-OK: moved")
        if HOLD_READ in cmd and runs["n"] == 2:
            raise KeyboardInterrupt                  # Ctrl-C while the failed move's pause is read for lifting
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    lifted = [c for c in fake.calls if c[0] == "run_on" and "rm -f /etc/iiab/fleet-edition.hold" in c[2]]
    assert lifted or "as it was before the rehearsal" not in out, \
        "the box holds the failed move's own pause and the VM is said to be stopped as it was before:\n" + out



def test_a_vm_left_on_is_recorded_warned_by_the_check_and_forgotten_once_off(scratch, fake, bench_less, monkeypatch):
    from fleet_tool import checks, editions

    _practice(scratch)
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    mark = editions.left_on_mark(box)
    seen, now = _vm(fake, monkeypatch, "Running")
    editions._stop_practice_box(box, {"touched": True, "done": False, "keep_on": ""})
    assert "did not finish" in mark.read_text() and now["state"] == "Running"
    fake.hosts["school.example.test"]["run"]["targets="] = _probe_with(iiab_commit="0" * 40)
    r = checks.check_box(box, inv, config.load_catalog())
    assert any(x["code"] == "practice" and "left on by a rehearsal that did not finish" in x["message"] for x in r["findings"]), r["findings"]
    now["state"] = "Stopped"
    fake.hosts["school.example.test"]["run"]["targets="] = (255, "ssh: connect to host: No route to host")
    checks.check_box(box, inv, config.load_catalog())
    assert not mark.exists()
    editions._stop_practice_box(box, {"touched": False, "done": False, "keep_on": ""})   # nothing moved yet: stopped
    assert now["state"] == "Stopped" and not mark.exists()
