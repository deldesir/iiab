"""Sequences across runs and boxes: the editions' rollout and a canary in trouble, the pause and its resume, the rehearsal."""

import pytest

from fleet_tool import checks, cli, config, editions, releases
from test_fleet_editions import _the_box_answers_as_its_check  # noqa: F401 (the fake box answers as its check here too)
from test_fleet_editions import (C1, C2, THIS, TODAY, _checked, _edition, _head, _no_sleep, _probe_with, _second_box, _catalog_with_rows,
                                 _our_own)
from test_fleet_tool import _script_bench_run


def test_a_canary_whose_move_stopped_half_way_does_not_let_the_rollout_pass_it_the_next_night(scratch, fake, bench_less, monkeypatch, capsys):
    """Night 1: the canary's move fails and its way back fails too (or the box loses power mid-move): the
    rollout stops there. Night 2: the canary still holds .moving; it must stop the editions' rollout again,
    as a paused one does, not let box-005 (after it in canary order) take the edition that broke it."""
    _no_sleep(monkeypatch)
    _second_box(scratch, fake, rank=5)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=none\n", published=True)
    _head(scratch, current=THIS)
    # night 2: the nightly check read the canary's stopped move (no pause: a way back that failed writes none)
    _checked(box="box-004", edition="", commit="0" * 40, edition_moving="1")
    _checked(box="box-005", edition="", commit="0" * 40)
    monkeypatch.setattr(editions, "changed_roles", lambda since, until: ["kiwix"])
    _script_bench_run(fake, "school2.example.test", "edition-run", "EDITION-OK: moved")
    cli.main(["upgrade", "box-004", "box-005", "--now"])
    out = capsys.readouterr().out
    moved = [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-005" and "MODE=upgrade" in c[2]]
    assert not moved, out          # box-005 moved past a canary whose move is broken


def test_a_canary_unreachable_since_its_move_does_not_let_the_rollout_pass_it(scratch, fake, bench_less, monkeypatch, capsys):
    """Night 2 after a move that took the canary off the network (its firewall or network role): the nightly
    check finds it unreachable. The rollout must not call it 'not checked since editions came' and move box-005."""
    from fleet_tool import state
    _no_sleep(monkeypatch)
    _second_box(scratch, fake, rank=5)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=none\n", published=True)
    _head(scratch, current=THIS)
    state.write_check({"id": "box-004", "checked_at": "2026-12-05T00:00:00+00:00", "status": "CRIT", "unreachable": True,
                       "findings": [{"level": "CRIT", "code": "unreachable", "message": "unreachable: ssh exit 255"}]})
    fake.hosts["school.example.test"]["run"]["targets="] = (255, "ssh: connect to host school.example.test port 22: No route to host")   # still
    _checked(box="box-005", edition="", commit="0" * 40)
    monkeypatch.setattr(editions, "changed_roles", lambda since, until: ["kiwix"])
    _script_bench_run(fake, "school2.example.test", "edition-run", "EDITION-OK: moved")
    cli.main(["upgrade", "box-004", "box-005", "--now"])
    out = capsys.readouterr().out
    moved = [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-005" and "MODE=upgrade" in c[2]]
    assert not moved, out


def test_a_box_that_follows_the_long_line_from_a_newer_current_edition_still_takes_its_own_editions_security_patch(scratch, fake, bench_less, monkeypatch, capsys):
    """box-004 ran the current line to THIS (at C1), then was set to follow the long line, whose head is
    edition-2026.06. THIS then takes a security patch (C2). The box's own edition's patch is a sound move
    (the box script takes a patch of its own edition; the fleet site answers it to an offline box), but the
    hub leaves the reachable box on C1, and the check says nothing about the patch."""
    _no_sleep(monkeypatch)
    _edition(scratch, eid="edition-2026.06", commit="b" * 40, line="long",
             extra="published=2026-06-10 current\nprevious=none\nrun.long=\nreinstall.long=\nprevious.long=none\n")
    _edition(scratch, commit=C1, extra=f"run=kiwix\npublished={TODAY} current\nprevious=edition-2026.06\npatch.1={C2} {TODAY} security a fix\n")
    _head(scratch, current=THIS, long="edition-2026.06")
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    platform: iiab\n", "    platform: iiab\n    edition_line: long\n"))
    _checked(edition=THIS, commit=C1, edition_commit=C1)
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    cli.main(["upgrade", "box-004", "--now"])
    out = capsys.readouterr().out
    started = [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "MODE=upgrade" in c[2]]
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    raw = checks.parse_probe(_probe_with(iiab_edition=THIS, edition_commit=C1, iiab_commit=C1)[1], [])
    found = [x for x in checks.evaluate(box, raw, inv, config.load_catalog())["findings"] if x["code"] == "edition"]
    said = "; ".join(f"{x['level']} {x['message']}" for x in found)
    assert started and f"-> {THIS}" in out, out                                              # the hub moves it to its own patch
    assert "without its own edition's newest patch" in said, said                            # and the check says so


def test_a_rehearsal_whose_first_data_listing_could_not_be_read_does_not_record_the_data_in_place(scratch, fake, bench_less, monkeypatch, capsys):
    """The listing before the move fails (an ssh hiccup: rc 255, nothing read); after the upgrade the library
    file is gone. The rehearsal must not record 'ok' and print 'data in place'."""
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _our_own(scratch)
    _edition(scratch)
    run = fake.hosts["school.example.test"]["run"]
    run["targets="] = _probe_with(iiab_commit="0" * 40)
    run["fleet-edition.hold 2>/dev/null"] = (0, "0123456789ab\n")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    listings = iter([(255, ""), (0, "/library/zims/library.xml absent\n/library/zims present 99")] + [(0, "/library/zims/library.xml absent\n/library/zims present 99")] * 5)
    real = fake.run_on
    monkeypatch.setattr(fake, "run_on", lambda box, cmd, timeout=120: next(listings) if cmd.startswith("for p in") else real(box, cmd, timeout))
    with pytest.raises(SystemExit, match="data could not be read before the rehearsal"):   # nothing moved, nothing recorded
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    assert "rehearsed.current" not in releases.read_manifest(THIS)
    assert not [c for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2] and "edition-run.sh" in c[2]]


def test_a_commit_read_from_a_manifest_reaches_git_only_as_a_commit(scratch, fake, bench_less, monkeypatch):
    """changed_roles() hands git only 40-hex commits ('from a box's report or a manifest'); publish hands git
    the head's commit= as it stands in its manifest, an option included."""
    _edition(scratch, eid="edition-2026.09", commit="--all", published=True)
    _edition(scratch, commit=C1)
    _head(scratch, current="edition-2026.09")
    argvs = []
    monkeypatch.setattr(fake, "run_local", lambda argv: argvs.append(list(argv)) or (1, "", ""))
    with pytest.raises(SystemExit):
        cli.main(["edition", "publish", THIS])
    to_git = [a for a in argvs if a[:1] == ["git"]]
    assert not [a for a in to_git if any(x.startswith("-") and x not in ("-C", "--is-ancestor", "-q") for x in a[3:])], to_git


def test_a_paused_offline_box_after_a_stop_is_not_told_its_agent_follows_its_line(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _second_box(scratch, fake, connectivity="offline", rank=5)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=none\n", published=True)
    _head(scratch, current=THIS)
    _checked(box="box-004", edition="", commit="0" * 40, edition_hold="0123456789ab")
    _checked(box="box-005", edition="", commit=C1, edition_hold="abcdefabcdef")            # paused too: its agent takes nothing
    cli.main(["upgrade", "box-004", "box-005", "--now"])
    out = capsys.readouterr().out
    assert "box-005: offline box: its agent follows its line's head by itself" not in out, out


def test_an_offline_canary_whose_move_stopped_half_way_stops_the_rollout_as_a_paused_one_does(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    connectivity: public\n    canary_rank: 4", "    connectivity: offline\n    canary_rank: 4"))
    _second_box(scratch, fake, rank=5)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=none\n", published=True)
    _head(scratch, current=THIS)
    _checked(box="box-004", edition="", commit=C1, edition_moving="1")                   # its agent's move broke both ways
    _checked(box="box-005", edition="", commit="0" * 40)
    monkeypatch.setattr(editions, "changed_roles", lambda since, until: ["kiwix"])
    _script_bench_run(fake, "school2.example.test", "edition-run", "EDITION-OK: moved")
    cli.main(["upgrade", "box-004", "box-005", "--now"])
    out = capsys.readouterr().out
    assert not [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-005" and "MODE=upgrade" in c[2]], out


def test_a_failed_rehearsal_of_the_next_edition_does_not_hold_the_heads_security_patch_from_the_customers(scratch, fake, bench_less, monkeypatch, capsys):
    """box-004 (ours, canary rank 4) rehearses the next edition; its upgrade fails and the box returns
    itself, paused. box-005 (a customer, rank 5) is on the published head, which took a security patch.
    The night's rollout must still give box-005 that proved patch path."""
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _our_own(scratch)
    _second_box(scratch, fake, rank=5)
    _edition(scratch, eid="edition-2026.09", commit="a" * 40, extra=f"run=kiwix\npatch.1={'e' * 40} {TODAY} security a fix\n", published=True)
    _edition(scratch, commit=C1, extra="run=kiwix\n")                                        # the next edition, not published
    _head(scratch, current="edition-2026.09")
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_edition="edition-2026.09", edition_commit="e" * 40, iiab_commit="e" * 40)
    run["fleet-edition.hold 2>/dev/null"] = (0, "0123456789ab\n")                       # the pause its failed move wrote
    real = editions.run_edition
    def run_edition(box, eid, mode, manifest=None, resume=None, said=None):                          # preflight passes; the upgrade's role fails and the box returns, paused
        return "ok" if mode == "preflight" else "failed"
    monkeypatch.setattr(editions, "run_edition", run_edition)
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 1
    monkeypatch.setattr(editions, "run_edition", real)
    assert any(c[0] == "run_on" and "= 0123456789ab ] && rm -f /etc/iiab/fleet-edition.hold" in c[2] for c in fake.calls)   # lifted by the rehearsal
    _checked(box="box-004", edition="edition-2026.09", commit="e" * 40, edition_commit="e" * 40)  # so the nightly check reads no pause
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: at edition-2026.09 already")
    _checked(box="box-005", edition="edition-2026.09", commit="a" * 40, edition_commit="a" * 40)
    _script_bench_run(fake, "school2.example.test", "edition-run", "EDITION-OK: moved")
    fake.calls.clear()
    cli.main(["upgrade", "box-004", "box-005", "--now"])
    out = capsys.readouterr().out
    assert [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-005" and "MODE=upgrade" in c[2]], out


def test_a_canary_paused_resumed_failing_again_and_resumed_again_moves_as_its_resume_says(scratch, fake, bench_less, monkeypatch, capsys):
    """Paused (P1) and resumed; its move fails again and the box writes P2 (no check is written after a failed
    move). The person resumes it again, as told; resume says 'fleet upgrade box-004 moves it past that pause'.
    That upgrade must carry P2, not stop on P1 from the check written before the failed move."""
    _no_sleep(monkeypatch)
    _edition(scratch, eid="edition-2026.09", commit="a" * 40, published=True)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=edition-2026.09\n", published=True)
    _head(scratch, current=THIS)
    _checked(edition="edition-2026.09", commit="a" * 40, edition_commit="a" * 40, edition_hold="111111111111")
    hold = fake.hosts["school.example.test"]["run"]
    hold["targets="] = _probe_with(iiab_edition="edition-2026.09", edition_commit="a" * 40, iiab_commit="a" * 40, edition_hold="111111111111")   # what the box reports
    hold["fleet-edition.hold ]; then id="] = (0, "pause=111111111111\n")
    assert cli.main(["edition", "resume", "box-004"]) == 0
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-FAILED: role kiwix failed under edition-2026.12; the box is back at aaaaaaa (edition-2026.09) with kiwix run again, and paused")
    assert cli.main(["upgrade", "box-004", "--now"]) == 1                                 # failed again: the box wrote P2
    hold["targets="] = _probe_with(iiab_edition="edition-2026.09", edition_commit="a" * 40, iiab_commit="a" * 40, edition_hold="222222222222")   # what it reports since
    first = [c[2] for c in fake.calls if c[0] == "run_on" and "MODE=upgrade" in c[2]]
    assert first and "--setenv=RESUME=111111111111" in first[0]                           # the first resume was carried and the move ran
    hold["fleet-edition.hold ]; then id="] = (0, "pause=222222222222\n")
    assert cli.main(["edition", "resume", "box-004"]) == 0
    said = capsys.readouterr().out
    assert "fleet upgrade box-004 moves it past that pause" in said
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    fake.calls.clear()
    cli.main(["upgrade", "box-004", "--now"])
    out = capsys.readouterr().out
    started = [c[2] for c in fake.calls if c[0] == "run_on" and "MODE=upgrade" in c[2]]
    assert started and "--setenv=RESUME=222222222222" in started[0], out
