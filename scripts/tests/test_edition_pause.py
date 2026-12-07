"""The hub's edition pause: kept on the hub, so what happens on the box (a way back's own pause, a resume
on the box) never lifts it; a resume of it keeps the word given for the box's own pause; the check reads on."""
import contextlib
import io
import random
from pathlib import Path

import pytest

from fleet_tool import cli, config, editions
from test_edition_model import FLEET_OPS, Fleet
from test_fleet_editions import AGENT_C, C1, E12, THIS, _agent_edition, _edition, _probe_with


def _hub(*argv):
    try:
        return cli.main(list(argv))
    except SystemExit as e:
        return e.code


def _box(bid):
    return next(b for b in config.load_inventory()["boxes"] if b["id"] == bid)


# ---------------------------------------------------------------------------------------------------
# A pause the hub writes on a box it reaches is kept on the hub too: a way back that writes its own
#    pause over it, and the resume of that pause, leave the box held until the hub's pause is lifted.
# ---------------------------------------------------------------------------------------------------
def test_a_hub_pause_holds_through_a_way_back_and_its_resume(scratch, tmp_path, monkeypatch, capsys):
    rng = random.Random(7)                        # noqa: S311 (a test's fixed sequence, not a secret)
    fleet = Fleet(tmp_path / "fleet", scratch, monkeypatch)
    b = fleet.boxes[0]
    fleet.publish(rng, "kiwix")
    assert _hub("check", "--all", "--no-push") is not None
    assert _hub("upgrade", b.id, "--now") == 0 and (b.stamped() or {}).get("EDITION")       # on the first edition
    fleet.publish(rng, "kolibri")                                                            # a second one is published
    assert _hub("edition", "pause", b.id) == 0                                              # a person holds the box
    held = b.pause()
    assert held and "WHY=paused from the hub" in Path(str(b.stamp) + ".hold").read_text()
    assert _box(b.id).get("edition_pause") == held                                           # kept on the hub as well
    assert _hub("rollback", b.id, "--now") == 0                                              # a way back, for another reason
    assert b.pause() and b.pause() != held                                                   # its own pause, written over the person's
    at = fleet.position(b)
    assert _hub("edition", "resume", b.id) == 0                                              # names the way back's pause, not the person's
    capsys.readouterr()
    _hub("upgrade", b.id, "--now")
    assert fleet.position(b) == at, (f"{b.id} moved from {at[1] or 'no edition'} to {fleet.position(b)[1]}: the hub's pause {held} was"
                                     " never named by a resume")


# ---------------------------------------------------------------------------------------------------
# The same pause on a box that then goes offline: lifted on the box alone (fleet-agent resume), it is
#    written there again at the agent's next run, and the box stays where it was.
# ---------------------------------------------------------------------------------------------------
@pytest.mark.skipif(FLEET_OPS is None, reason="needs FLEET_OPS_CHECKOUT (the fleet site app)")
def test_a_hub_pause_lifted_on_an_offline_box_is_written_again(scratch, tmp_path, monkeypatch, capsys):
    rng = random.Random(3)                        # noqa: S311 (a test's fixed sequence, not a secret)
    fleet = Fleet(tmp_path / "fleet", scratch, monkeypatch, offline=True)
    b = fleet.offline
    fleet.publish(rng, "kiwix")
    _hub("check", "--all", "--no-push")
    first = fleet.head()
    assert _hub("upgrade", b.id, "--release", first, "--now") == 0 and (b.stamped() or {}).get("EDITION") == first
    fleet.publish(rng, "kolibri")
    assert _hub("edition", "pause", b.id) == 0                                              # reached: written on the box
    held = b.pause()
    assert held and _box(b.id).get("edition_pause") == held
    p = scratch / "fleet.yml"                                                                # the box leaves the hub's reach
    text = p.read_text()
    i = text.index(f"id: {b.id}")
    p.write_text(text[:i] + text[i:].replace("connectivity: public", "connectivity: offline", 1))
    b.reachable, fleet.gone = False, True
    fleet.push(config.load_inventory())
    at = fleet.position(b)
    with contextlib.redirect_stdout(io.StringIO()):
        fleet.agent.upgrade(fleet.conf)
    assert fleet.position(b) == at and b.pause() == held                                     # held, so far
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        fleet.agent.resume_editions()                                                        # lifted on the box alone
    assert "this pause came from the hub, which keeps it" in said.getvalue()
    fleet.push(config.load_inventory())
    with contextlib.redirect_stdout(io.StringIO()):
        fleet.agent.upgrade(fleet.conf)                                                      # the agent's next run
    assert fleet.position(b) == at and b.pause() == held, (f"the agent said the hub puts pause {held} back; at its next run the box moved"
                                                           f" from {at[1]} to {fleet.position(b)[1]} and holds {b.pause() or 'no pause'}")


# ---------------------------------------------------------------------------------------------------
# The check on a box with a hub pause still says when its edition stopped being patched, and names
#    the box's own pause that stands first.
# ---------------------------------------------------------------------------------------------------
def test_the_check_with_a_hub_pause_says_the_end_and_the_boxs_own_pause(scratch, fake, bench_less):
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    box["connectivity"], box["mode"], box["edition_pause"] = "offline", "push", "fedcba987654"
    _edition(scratch, eid="edition-2026.09", commit="a" * 40, until="2026-09-30", extra="previous=none\n", published=True)
    _edition(scratch, commit=C1, extra="previous=edition-2026.09\n", published=True)
    inv["editions"] = {"current": THIS}
    from fleet_tool import checks
    said = []
    raw = checks.parse_probe(_probe_with(iiab_edition="edition-2026.09", edition_commit="a" * 40, iiab_commit="a" * 40, edition_line="current",
                                         edition_hold="111111111111")[1], [])          # a way back's pause stands, not resumed
    editions.judge_edition(box, raw, inv, editions._today(), lambda level, code, msg: said.append((level, msg)))
    msgs = [m for _, m in said]
    problems = []
    if not any("stopped being patched on 2026-09-30" in m for m in msgs):
        problems.append("no word that edition-2026.09 stopped being patched")
    if not any("111111111111" in m for m in msgs):
        problems.append("the box's own pause 111111111111 is not named")
    if any("its agent writes it at its next run" in m for m in msgs):
        problems.append("says its agent writes the hub's pause at its next run, which it does not while 111111111111 stands")
    assert not problems, f"{problems}: {msgs}"


# ---------------------------------------------------------------------------------------------------
# Resuming the hub's pause keeps the word already given for the box's own pause: resume, pause,
#    resume, and the box moves at its agent's next run.
# ---------------------------------------------------------------------------------------------------
def test_resuming_the_hubs_pause_keeps_the_word_for_the_boxs_own(scratch, fake, bench_less, monkeypatch, tmp_path, capsys):
    import fleet_tool.site as site
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    connectivity: public\n    canary_rank: 4", "    connectivity: offline\n    canary_rank: 4"))
    site_row = {}
    monkeypatch.setattr(site, "push", lambda inv, quiet=False: site_row.update(
        {k: next(b for b in inv["boxes"] if b["id"] == "box-004").get(k) or "" for k in ("edition_pause", "edition_resume")}) or 0)
    report = {"checked_at": "2026-12-06T00:00:00+00:00", "raw": {"edition_hold": "111111111111"}}
    monkeypatch.setattr(site, "latest_report", lambda box: report)
    monkeypatch.setattr(editions, "_check_again", lambda box, inv: None)
    assert cli.main(["edition", "resume", "box-004"]) == 0 and site_row["edition_resume"] == "111111111111"   # its way back's pause, resumed
    assert cli.main(["edition", "pause", "box-004"]) == 0                                    # then held from the hub
    assert cli.main(["edition", "resume", "box-004"]) == 0                                   # and lifted again, before the agent ran
    answer = {"release": "edition-2026.12", "kind": "edition", "manifest": E12, "resume": site_row["edition_resume"], "pause": site_row["edition_pause"]}
    agent, ran = _agent_edition(tmp_path / "box", monkeypatch, answer)
    monkeypatch.setattr(agent, "sh", lambda cmd: "EDITION-OK: edition-2026.12" if "tail" in cmd else "")
    agent.EDITION_STAMP.write_text(f"EDITION=edition-2026.09\nLINE=current\nUNTIL=2027-03-31\nCOMMIT={'a' * 40}\n")
    agent.EDITION_STAMP.with_name("fleet-edition.hold").write_text("ID=111111111111\nSINCE=2026-12-05T00:00:00Z\nWHY=a way back\n")
    agent.upgrade(AGENT_C)
    assert len(ran) == 1, (f"every pause was resumed, yet the box took nothing: the site's word is now {site_row['edition_resume']},"
                           " the word for 111111111111 was replaced")


def test_a_hub_pause_over_a_hand_pause_holds_after_the_hand_pause_is_lifted(scratch, tmp_path, monkeypatch, capsys):
    rng = random.Random(7)                        # noqa: S311 (a test's fixed sequence, not a secret)
    fleet = Fleet(tmp_path / "fleet", scratch, monkeypatch)
    b = fleet.boxes[0]
    fleet.publish(rng, "kiwix")
    _hub("check", "--all", "--no-push")
    assert _hub("upgrade", b.id, "--now") == 0 and (b.stamped() or {}).get("EDITION")
    fleet.publish(rng, "kolibri")
    hold = Path(str(b.stamp) + ".hold")
    hold.write_text("ID=0123456789ab\nSINCE=2026-12-06T00:00:00Z\nWHY=paused by hand\n")      # fleet-agent pause, on site
    capsys.readouterr()
    assert _hub("edition", "pause", b.id) == 0                                                 # the hub's operator holds the box
    said = capsys.readouterr().out
    kept = _box(b.id).get("edition_pause")
    hold.unlink()                                                                              # fleet-agent resume, on site
    at = fleet.position(b)
    _hub("upgrade", b.id, "--now")
    assert fleet.position(b) == at, (f"fleet edition pause said {said.strip()!r} (rc 0), kept edition_pause={kept!r}; after a resume on the box,"
                                     f" fleet upgrade moved {b.id} from {at[1]} to {fleet.position(b)[1]}")


# P1, the way-back form: a way back's pause stands; the hub's operator pauses (rc 0, "paused already"); another
#     person resumes the way back's pause once its fault is mended; fleet upgrade moves the box.
def test_a_hub_pause_over_a_way_back_pause_holds_after_the_way_backs_resume(scratch, tmp_path, monkeypatch, capsys):
    rng = random.Random(7)                        # noqa: S311 (a test's fixed sequence, not a secret)
    fleet = Fleet(tmp_path / "fleet", scratch, monkeypatch)
    b = fleet.boxes[0]
    fleet.publish(rng, "kiwix")
    _hub("check", "--all", "--no-push")
    assert _hub("upgrade", b.id, "--now") == 0
    fleet.publish(rng, "kolibri")
    assert _hub("upgrade", b.id, "--now") == 0
    assert _hub("rollback", b.id, "--now") == 0 and b.pause()                                 # a way back: its own pause
    assert _hub("edition", "pause", b.id) == 0                                                 # a person holds the box
    kept = _box(b.id).get("edition_pause")
    assert _hub("edition", "resume", b.id) == 0                                                # another resumes the way back's
    at = fleet.position(b)
    _hub("upgrade", b.id, "--now")
    assert fleet.position(b) == at, (f"edition_pause={kept!r} after fleet edition pause; one resume (of the way back's pause) and fleet upgrade"
                                     f" moved {b.id} from {at[1]} to {fleet.position(b)[1]}")
