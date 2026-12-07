"""The practice box in a rollout and its rehearsal's ends: named by its alias, a lease that ran out while it
was off, an off box named before a customer, an interrupt while a failed upgrade is read, and an
interrupt after the rollback, whose own pause is lifted."""
import pytest

from fleet_tool import cli
from test_fleet_editions import (C1, C2, THIS, TODAY, _catalog_with_rows, _edition, _head, _no_sleep, _practice, _probe_with,
                                 _vm)
from test_fleet_tool import _script_bench_run


def _on_the_head_without_its_patch(scratch, fake, monkeypatch, **probe):
    _no_sleep(monkeypatch)
    _practice(scratch)
    seen, now = _vm(fake, monkeypatch, "Running")
    _edition(scratch, eid="edition-2026.09", commit=C1, extra=f"published={TODAY} current\nprevious=none\npatch.1={C2} {TODAY} security a fix\n")
    _head(scratch, current="edition-2026.09")
    run = fake.hosts["school.example.test"]["run"]
    run["targets="] = _probe_with(iiab_edition="edition-2026.09", edition_line="current", edition_until="2027-03-31", edition_commit=C1,
                                  iiab_commit=C1, **probe)
    run["true"] = (0, "")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    return seen, now


def test_a_practice_box_named_by_its_alias_takes_its_patch(scratch, fake, bench_less, monkeypatch, capsys):
    """`fleet upgrade` accepts an id, an alias or a host. Named by its alias, the practice box is skipped as unnamed."""
    _on_the_head_without_its_patch(scratch, fake, monkeypatch)
    rc = cli.main(["upgrade", "school", "--now"])
    out = capsys.readouterr().out
    moved = [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "MODE=upgrade" in c[2]]
    assert moved, f"named by its alias, the practice box was not moved (rc={rc}):\n{out}"


def test_a_practice_box_whose_lease_ran_out_while_off_takes_its_patch_without_failing_the_rollout(scratch, fake, bench_less, monkeypatch, capsys):
    """The lease ran out while the VM was off (as FLEET.md allows: its rehearsal renews it). Started by hand for
    `fleet upgrade box-004`, the move succeeds, and the post-upgrade check's lease CRIT, which a rehearsal
    passes over for a practice box, fails the upgrade and stops the editions' rollout."""
    _on_the_head_without_its_patch(scratch, fake, monkeypatch, lease="readonly 2026-10-01 - ok")
    rc = cli.main(["upgrade", "box-004", "--now"])
    out = capsys.readouterr().out
    assert [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "MODE=upgrade" in c[2]], out
    assert rc == 0 and "UPGRADE-FAILED" not in out, f"the move ran, and the practice box's expired lease failed the upgrade:\n{out}"


def test_an_off_practice_box_named_first_does_not_hold_a_customer_named_after_it(scratch, fake, bench_less, monkeypatch, capsys):
    """box-004 (practice, rank 4, VM off) and box-005 (a customer without a bench, rank 5), both named. The check of
    box-004 says it is off between rehearsals; the rollout reads that as unreachable and skips the customer."""
    _no_sleep(monkeypatch)
    _practice(scratch)
    _vm(fake, monkeypatch, "Stopped")
    p = scratch / "fleet.yml"
    p.write_text(p.read_text() + "  - id: box-005\n    alias: clinic\n    host: clinic.example.test\n    business: A clinic\n    role: customer\n"
                 "    owner: customer\n    platform: iiab\n    connectivity: public\n    canary_rank: 5\n    services: [library]\n")
    _edition(scratch, eid="edition-2026.09", commit=C1, extra=f"published={TODAY} current\nprevious=none\npatch.1={C2} {TODAY} security a fix\n")
    _head(scratch, current="edition-2026.09")
    fake.hosts["school.example.test"]["run"]["targets="] = (255, "ssh: connect to host: No route to host")
    fake.hosts["clinic.example.test"] = {"run": {"targets=": _probe_with(iiab_edition="edition-2026.09", edition_line="current", edition_until="2027-03-31",
                                                                         edition_commit=C1, iiab_commit=C1)},
                                         "http": {"https://clinic.example.test/kiwix/": "200"}, "tls": 90}
    _script_bench_run(fake, "clinic.example.test", "edition-run", "EDITION-OK: moved")
    cli.main(["upgrade", "box-004", "box-005", "--now"])
    out = capsys.readouterr().out
    moved = [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-005" and "MODE=upgrade" in c[2]]
    assert moved, "a practice box that is off, named first, held back the customer named after it:\n" + out


def test_an_interrupt_while_a_failed_upgrade_is_read_does_not_stop_the_vm_as_found(scratch, fake, bench_less, monkeypatch, capsys):
    """The upgrade fails and its own way back fails too (a move half way). The operator's Ctrl-C lands while the
    rehearsal reads the box (_half_way's check): the VM is stopped and said to be as it was before the rehearsal."""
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
        if "targets=" in cmd and runs["n"] >= 2:
            raise KeyboardInterrupt                  # Ctrl-C while the box is read after the failed upgrade
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    assert "as it was before the rehearsal" not in out, "a failed upgrade not yet read, and the VM is said to be as found:\n" + out


def test_an_interrupt_after_the_rollback_does_not_leave_its_own_pause_behind_a_vm_said_as_found(scratch, fake, bench_less, monkeypatch, capsys):
    """The rehearsal's rollback ended (edition-run.sh leaves a pause with its own ID). Ctrl-C while the rollback is
    checked: the VM is stopped as 'as it was before the rehearsal', with the rehearsal's own pause left on the box,
    which refuses the next rehearsal and the patch path until the VM is started by hand and resumed."""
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
    verdicts = {1: "EDITION-PREFLIGHT-OK", 2: "EDITION-OK: moved; roles run: kiwix", 3: "EDITION-ROLLBACK-OK: back, paused (0123456789ab)"}
    real = fake.run_on
    runs = {"n": 0, "checks": 0}

    def run_on(box, cmd, timeout=120):
        if "systemd-run" in cmd:
            runs["n"] += 1
        if cmd.startswith("tail -n +5 /root/edition-run-"):
            return 0, "step 3\n" + verdicts.get(runs["n"], "EDITION-OK: moved")
        if "targets=" in cmd and runs["n"] == 3:
            raise KeyboardInterrupt                  # Ctrl-C while the rollback is checked
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    out = capsys.readouterr().out
    lifted = [c for c in fake.calls if c[0] == "run_on" and "rm -f /etc/iiab/fleet-edition.hold" in c[2]]
    assert lifted or "as it was before the rehearsal" not in out, \
        "the box holds the rehearsal's own pause and the VM is said to be stopped as it was before:\n" + out
