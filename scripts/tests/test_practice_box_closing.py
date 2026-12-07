"""How a practice box's rehearsal closes, and how the check and rollouts read it: a box unread or CRIT after
a step keeps its VM on, a suspended VM is frozen not off, a clean rehearsal clears an old record, and
onboarding a box without a bench names no services."""
import pytest

from fleet_tool import checks, cli, config, editions
from test_fleet_editions import THIS, _edition, _head, _probe_with, _second_box
from test_practice_box_states import HOLD_READ, _box, _setup

DOWN = (255, "ssh: connect to host school.example.test port 22: No route to host")


def _crit():
    return (0, _probe_with(iiab_commit="0" * 40)[1].replace("disk_free_gb=120", "disk_free_gb=1"))


def _runs(monkeypatch, run, plan):
    """run_edition as the box answers it: plan maps each call (1 preflight, 2 upgrade, 3 the next...) to
    (verdict, what the probe reads after it, what the read of the pause gives after it)."""
    calls = []

    def fake(box, eid, mode, manifest=None, resume=None, said=None):
        calls.append(mode)
        verdict, probe, hold = plan.get(len(calls), ("ok", None, None))
        if probe is not None:
            run["targets="] = probe
        if hold is not None:
            run[HOLD_READ] = hold
        if isinstance(verdict, BaseException):
            raise verdict
        return verdict
    monkeypatch.setattr(editions, "run_edition", fake)
    return calls


def _stops(seen):
    return [a for a in seen if a[:2] == ["multipass", "stop"]]


@pytest.mark.parametrize("after", ["down", "crit"])
def test_a_box_unread_or_crit_after_the_planned_rollback_keeps_its_vm_on(after, scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch)
    run[HOLD_READ] = (0, "")                                                                # no pause of its own to hold it on: only the reading does
    _runs(monkeypatch, run, {3: ("ok", DOWN if after == "down" else _crit(), None)})        # the rehearsal's rollback, then its check
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 1
    out = capsys.readouterr().out
    assert not _stops(seen) and "left running: after the rollback it reads" in out, out
    assert editions.left_on_mark(_box()[1]).exists()


def test_a_failed_upgrade_that_leaves_the_box_crit_keeps_its_vm_on(scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch)
    run[HOLD_READ] = (0, "")                                                                # its way back left no pause
    _runs(monkeypatch, run, {2: ("failed", _crit(), None)})
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 1
    out = capsys.readouterr().out
    assert not _stops(seen) and "after its move failed it reads" in out and "as the rehearsal found it" not in out, out


def test_an_unread_pause_after_a_clean_step_back_keeps_the_vm_on(scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch)
    ok = _probe_with(iiab_commit="0" * 40)
    _runs(monkeypatch, run, {2: ("ok", _crit(), None), 3: ("ok", ok, (124, ""))})   # CRIT after the upgrade, a clean step back, the pause unread
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 1
    out = capsys.readouterr().out
    assert not _stops(seen) and "own pause could not be read" in out, out


def test_a_clean_step_back_lets_the_vm_stop(scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch)
    ok = _probe_with(iiab_commit="0" * 40)
    run[HOLD_READ] = (0, "")
    _runs(monkeypatch, run, {2: ("ok", _crit(), None), 3: ("ok", ok, None)})         # CRIT after the upgrade, then back and well
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 1
    assert _stops(seen) and now["state"] == "Stopped", capsys.readouterr().out


def test_the_check_warns_for_a_suspended_vm_and_names_its_left_on_record(scratch, fake, bench_less, monkeypatch):
    seen, now, run = _setup(scratch, fake, monkeypatch, "Suspended")
    run["targets="] = DOWN
    inv, box = _box()
    r = checks.check_box(box, inv, config.load_catalog())
    assert r["status"] == "WARN" and any("is suspended" in x["message"] for x in r["findings"]), r["findings"]
    editions.left_on_mark(box).write_text("an edition run (edition-run-1) may still be going on it\n")
    r = checks.check_box(box, inv, config.load_catalog())
    assert any("left on by a rehearsal that did not finish (an edition run" in x["message"] for x in r["findings"]), r["findings"]
    assert editions.left_on_mark(box).exists()


def test_a_named_rollout_stops_at_a_suspended_practice_box(scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch, "Suspended")
    _second_box(scratch, fake, rank=5)
    _edition(scratch, published=True)
    _head(scratch, current=THIS)
    run["targets="] = DOWN
    cli.main(["upgrade", "box-004", "box-005", "--now"])
    out = capsys.readouterr().out
    assert "is suspended" in out and "the editions' rollout stops here" in out, out
    assert not [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-005" and "MODE=upgrade" in c[2]]


def test_a_practice_box_named_alone_and_off_is_listed_as_waiting(scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch, "Stopped")
    _edition(scratch, published=True)
    _head(scratch, current=THIS)
    run["targets="] = DOWN
    assert cli.main(["upgrade", "box-004", "--now"]) == 0
    out = capsys.readouterr().out
    assert "not moved (a practice box, its VM off" in out and "waiting (their window, or a hand): box-004" in out, out


def test_a_rehearsal_on_a_vm_found_on_clears_an_old_record_or_replaces_it(scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch, "Running")
    inv, box = _box()
    mark = editions.left_on_mark(box)
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text("it is not back where the rehearsal found it\n")
    _runs(monkeypatch, run, {})
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 0
    assert not mark.exists() and not _stops(seen), capsys.readouterr().out
    mark.write_text("it is not back where the rehearsal found it\n")
    _edition(scratch)                                                                          # a fresh edition to rehearse again
    _runs(monkeypatch, run, {3: (KeyboardInterrupt(), None, None)})
    with pytest.raises(KeyboardInterrupt):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    assert "did not finish" in mark.read_text() and not _stops(seen)


def test_onboarding_a_box_without_a_bench_names_no_services(scratch, fake):
    import yaml
    p = scratch / "fleet.yml"                                                                 # defaults that name a bench's services, as a hub's do
    p.write_text(p.read_text().replace("defaults:\n", "defaults:\n  services: [erp, pos]\n", 1))
    fake.hosts["lib2.example.test"] = {"run": {}, "http": {}}
    assert cli.main(["onboard", "--host", "lib2.example.test", "--business", "A library", "--alias", "lib-two", "--platform", "iiab"]) == 0
    fake.hosts["shop3.example.test"] = {"run": {}, "http": {}}
    assert cli.main(["onboard", "--host", "shop3.example.test", "--business", "A shop", "--alias", "shop-three"]) == 0
    written = {b["alias"]: b for b in yaml.safe_load(p.read_text())["boxes"]}               # the file as written, defaults not filled in
    assert written["lib-two"].get("services") == [] and "services" not in written["shop-three"]
    loaded = {b["alias"]: b for b in config.load_inventory()["boxes"]}
    assert loaded["lib-two"]["services"] == [] and loaded["shop-three"]["services"] == ["erp", "pos"]


# what the read of the rehearsal's own pause gives on a box with no pause file (the read tests the file first)
NO_HOLD = (0, "")


def test_a_failed_preflight_with_no_pause_file_stops_the_vm(scratch, fake, bench_less, monkeypatch, capsys):
    """A preflight that fails writes no pause file: nothing holds the VM on, and it is stopped."""
    seen, now, run = _setup(scratch, fake, monkeypatch, "Stopped")
    run[HOLD_READ] = NO_HOLD
    _runs(monkeypatch, run, {1: ("failed", None, None)})
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 1
    out = capsys.readouterr().out
    assert _stops(seen) and now["state"] == "Stopped", out
    assert not editions.left_on_mark(_box()[1]).exists(), out


def test_a_failed_preflight_on_a_vm_found_on_writes_no_left_on_record(scratch, fake, bench_less, monkeypatch, capsys):
    seen, now, run = _setup(scratch, fake, monkeypatch, "Running")
    run[HOLD_READ] = NO_HOLD
    _runs(monkeypatch, run, {1: ("failed", None, None)})
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 1
    out = capsys.readouterr().out
    mark = editions.left_on_mark(_box()[1])
    assert not mark.exists(), f"record: {mark.read_text()!r}\n{out}"


def test_an_upgrade_refused_before_it_touched_anything_and_reading_well_stops_the_vm(scratch, fake, bench_less, monkeypatch, capsys):
    """An upgrade refused before it touched anything leaves no pause and a box that reads well: the VM is stopped."""
    seen, now, run = _setup(scratch, fake, monkeypatch, "Stopped")
    run[HOLD_READ] = NO_HOLD
    _runs(monkeypatch, run, {2: ("failed", _probe_with(iiab_commit="0" * 40), None)})
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 1
    out = capsys.readouterr().out
    assert _stops(seen) and now["state"] == "Stopped", out


def test_a_stale_suspended_practice_box_does_not_rename_where_the_rollout_stopped(scratch, fake, bench_less, monkeypatch, capsys):
    """A rollout already stopped at another box is not said to stop at a practice box read suspended before."""
    from fleet_tool import config
    seen, now, run = _setup(scratch, fake, monkeypatch, "Suspended")
    _second_box(scratch, fake, rank=3)
    _edition(scratch, published=True)
    _head(scratch, current=THIS)
    run["targets="] = (255, "ssh: connect to host school.example.test port 22: No route to host")
    from fleet_tool import checks, state
    inv = config.load_inventory()
    b4 = next(b for b in inv["boxes"] if b["id"] == "box-004")
    state.write_check(checks.check_box(b4, inv, config.load_catalog()))          # a nightly check: unreachable, VM suspended
    assert state.latest_check("box-004")["vm_state"] == "Suspended"
    monkeypatch.setattr(editions, "run_edition", lambda *a, **k: "failed")      # box-005's move fails
    monkeypatch.setattr(editions, "plan_move", lambda b, inv, eid: (scratch / "releases" / f"{eid}.manifest", ""))
    rc = cli.main(["upgrade", "box-005", "box-004", "--now"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "the editions' rollout stopped at box-005" in out.splitlines()[-1], out



def test_the_read_of_its_own_pause_tells_no_file_from_a_failed_read(scratch, fake, bench_less, monkeypatch, tmp_path):
    import subprocess
    seen, now, run = _setup(scratch, fake, monkeypatch)
    ok = _probe_with(iiab_commit="0" * 40)
    _runs(monkeypatch, run, {2: ("ok", _crit(), None), 3: ("ok", ok, None)})
    cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    cmd = next(c[2] for c in fake.calls if c[0] == "run_on" and "if [ -e /etc/iiab/fleet-edition.hold ]" in c[2])   # the read after the step back
    hold = tmp_path / "fleet-edition.hold"
    real = cmd.replace("/etc/iiab/fleet-edition.hold", str(hold))
    r = subprocess.run(["bash", "-c", real], capture_output=True, text=True)
    assert (r.returncode, r.stdout) == (0, ""), r                                            # no file: no pause, and read well
    hold.write_text("ID=0123456789ab\nWHY=a way back\n")
    r = subprocess.run(["bash", "-c", real], capture_output=True, text=True)
    assert (r.returncode, r.stdout.strip()) == (0, "0123456789ab"), r
