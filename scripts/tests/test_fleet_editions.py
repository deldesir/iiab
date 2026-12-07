"""Editions of the distribution (D-035), on the hub's side: cut, rehearse, publish, patch, promote,
follow; the rollout and the way back for a box without a bench; the check's reading; the agent's
offline path. The box's own half, edition-run.sh, is run for real in test_edition_run.py."""
import datetime as dt
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from fleet_tool import checks, cli, config, editions, releases, upgrade
from test_fleet_tool import _agent, _script_bench_run

THIS = f"edition-{dt.datetime.now(dt.timezone.utc):%Y.%m}"
C1, C2 = "c" * 40, "d" * 40
SCRIPT = config.SCRIPTS / "edition-run.sh"


def _catalog_with_rows(scratch):
    p = scratch / "catalog.yml"
    p.write_text(p.read_text().replace("  library:\n    kind: box\n", "  library:\n    kind: box\n    role: kiwix\n"
                                       "    switches: {kiwix_install: True, kiwix_enabled: True}\n    data: [/library/zims/library.xml]\n"
                                       "    content: [/library/zims]\n"))


def _our_own(scratch):
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    owner: customer\n    platform: iiab", "    owner: self\n    platform: iiab"))


def _edition(scratch, eid=THIS, commit=C1, line="current", until=None, captured=None, extra="", published=False):
    extra += (f"published={TODAY} {line}\n" + ("" if "previous=" in extra else "previous=none\n")) if published else ""   # as publish records it
    until = until or (dt.date.today() + dt.timedelta(days=200)).isoformat()
    captured = captured or f"{dt.date.today()}T00:00:00Z"
    (scratch / "releases" / f"{eid}.manifest").write_text(
        f"release={eid}\nkind=edition\nline={line}\ncaptured={captured}\ncut_from=box-004\ncommit={commit}\nbase=8.3\nos=ubuntu-2404\n"
        f"until={until}\nreinstall=\nrole.kiwix=kiwix_enabled kiwix_install\n{extra}")


def _head(scratch, current="", long=""):
    p = scratch / "fleet.yml"
    lines = "editions:\n" + (f"  current: {current}\n" if current else "") + (f"  long: {long}\n" if long else "")
    p.write_text(p.read_text().replace("boxes:\n", lines + "boxes:\n", 1))


def _no_sleep(monkeypatch):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    monkeypatch.setattr(editions.time, "sleep", lambda s: None)


BENCH_LESS_OWNER = "    owner: customer\n    platform: iiab\n"


def _prove(scratch, eid=THIS, line="current"):
    """A rehearsal record as `rehearse` writes it: the lists it proved, in a digest, at its end."""
    p = scratch / "releases" / f"{eid}.manifest"
    m = editions.read_edition(eid)
    rec = m[f"rehearsed.{line}"]
    prev = rec.split()[1]
    p.write_text(p.read_text().replace(f"rehearsed.{line}={rec}\n", f"rehearsed.{line}={rec} {editions.rehearsed_lists(m, line, '' if prev == 'none' else prev)}\n"))


_FAKE: list = []


@pytest.fixture(autouse=True)
def _the_box_answers_as_its_check(request):
    """_checked() says where a box stands. A rollout reads each box it reaches just before planning its
    move, so the fake box's probe answers the same (a test that scripts the probe afterwards wins)."""
    _FAKE[:] = [request.getfixturevalue("fake")] if "fake" in request.fixturenames else []
    yield
    _FAKE.clear()


def _checked(box="box-004", edition="", commit="0" * 40, **more):
    """The box's last check as the new probe reports it: the edition it runs and its checkout's commit;
    and the box's probe answering the same."""
    from conftest import IIAB_PROBE
    from fleet_tool import state
    state.write_check({"id": box, "checked_at": "2026-12-05T00:00:00+00:00", "status": "OK", "iiab_edition": edition, "iiab_commit": commit, "findings": [], **more})
    host = next((b["host"] for b in config.load_inventory()["boxes"] if b["id"] == box), None)
    run = _FAKE[0].hosts.get(host, {}).get("run") if _FAKE else None
    if run is not None and run.get("targets=", (0, ""))[1].startswith("targets=\n"):      # a box without a bench
        keys = {k: v for k, v in more.items() if f"\n{k}=\n" in f"\n{IIAB_PROBE[1]}\n"}
        run["targets="] = _probe_with(iiab_edition=edition, iiab_commit=commit, **{k: "" if v is None else v for k, v in keys.items()})


CUT_READ = (0, "\n".join([f"commit={C1}", "branch=master", "on_fork=yes", "base=8.3", "revision=0", "os=ubuntu-2404", "apt.nginx=1.24.0-2ubuntu7", "==CONTENT==",
                          "content./library/zims/content/wikipedia_fr_all.zim=2026-11-01 1073741824", "content_total./library/zims=1073741900 3"]))
TODAY = dt.datetime.now(dt.timezone.utc).date()


def test_the_commit_an_edition_puts_a_box_on_is_one_rule_in_three_places(tmp_path):
    text = (f"release=edition-2026.12\nkind=edition\ncommit={C1}\nuntil=2027-06-30\npatch.1={C2} 2026-12-20 security a fix\n"
            f"patch.2=- 2026-12-28 content new library file\n")
    m = tmp_path / "e.manifest"
    m.write_text(text)
    parsed = dict(line.split("=", 1) for line in text.splitlines())
    fn = subprocess.run(["bash", "-c", f'eval "$(sed -n "/^target_of()/,/^}}/p" {SCRIPT})"; target_of {m}'], capture_output=True, text=True).stdout.strip()
    assert editions.edition_target(parsed) == _agent().edition_target(text) == fn == C2
    m.write_text(text.split("patch.1")[0])
    fn = subprocess.run(["bash", "-c", f'eval "$(sed -n "/^target_of()/,/^}}/p" {SCRIPT})"; target_of {m}'], capture_output=True, text=True).stdout.strip()
    assert editions.edition_target({"commit": C1}) == _agent().edition_target(m.read_text()) == fn == C1


def test_an_edition_is_cut_from_a_box_without_a_bench_for_the_month_it_is_cut_in(scratch, fake, bench_less, capsys):
    _catalog_with_rows(scratch)
    fake.hosts["school.example.test"]["run"]["echo dirty=yes"] = CUT_READ
    assert cli.main(["edition", "cut", THIS, "--from", "box-004", "--notes", "the first"]) == 0
    m = releases.read_manifest(THIS)
    assert (m["kind"], m["line"], m["commit"], m["base"], m["os"], m["cut_from"]) == ("edition", "current", C1, "8.3", "ubuntu-2404", "box-004")
    assert m["role.kiwix"] == "kiwix_enabled kiwix_install" and m["apt.nginx"] == "1.24.0-2ubuntu7"
    assert m["content./library/zims/content/wikipedia_fr_all.zim"] == "2026-11-01 1073741824"
    assert dt.date.fromisoformat(m["until"]) == editions.end_of_month(dt.datetime.now(dt.timezone.utc).date(), 6)
    assert releases.manifest_apps(m) == {}                                    # never mistaken for a bench manifest
    out = capsys.readouterr().out
    assert "content: 1 library file(s) or pack(s), 1.0 GB" in out
    with pytest.raises(SystemExit, match="exists"):
        cli.main(["edition", "cut", THIS, "--from", "box-004"])
    with pytest.raises(SystemExit, match="named for the month it is cut in"):
        cli.main(["edition", "cut", "edition-2020.01", "--from", "box-004"])
    with pytest.raises(SystemExit, match="cut from a box without a bench"):
        cli.main(["edition", "cut", THIS, "--from", "box-002", "--force"])
    fake.hosts["school.example.test"]["run"]["echo dirty=yes"] = (0, CUT_READ[1].replace("==CONTENT==", "dirty=yes\n==CONTENT=="))   # where the box says it
    with pytest.raises(SystemExit, match="local changes"):
        cli.main(["edition", "cut", THIS, "--from", "box-004", "--force"])
    fake.hosts["school.example.test"]["run"]["echo dirty=yes"] = (0, CUT_READ[1].replace("on_fork=yes", "on_fork=no"))
    with pytest.raises(SystemExit, match="the fork does not hold"):
        cli.main(["edition", "cut", THIS, "--from", "box-004", "--force"])
    fake.hosts["school.example.test"]["run"]["echo dirty=yes"] = (0, CUT_READ[1] + "\ndirty=yes\ncommit=" + "0" * 40 + "\ncontent./library/zims/x.zim=junk")
    assert cli.main(["edition", "cut", THIS, "--from", "box-004", "--force"]) == 0                # a file named to look like the checkout's facts
    m = releases.read_manifest(THIS)
    assert m["commit"] == C1 and "dirty" not in m and "content./library/zims/x.zim" not in m
    _head(scratch, current=THIS)
    with pytest.raises(SystemExit, match="is published"):
        cli.main(["edition", "cut", THIS, "--from", "box-004", "--force"])


def test_an_edition_is_published_only_once_it_installed_over_the_one_before(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    with pytest.raises(SystemExit, match="has not been rehearsed over a box as installed"):
        cli.main(["edition", "publish", THIS])
    with pytest.raises(SystemExit, match="never on"):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])   # a customer's box
    _our_own(scratch)
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)                         # a box installed before the cut
    run["fleet-edition.hold 2>/dev/null"] = (0, "0123456789ab\n")                       # the pause its own way back writes
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 0
    out = capsys.readouterr().out
    assert "REHEARSAL-OK" in out and out.count("started edition-run-") == 4   # preflight, up, back, up again
    modes = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "systemd-run" in c[2]]
    assert [m.split("MODE=")[1].split()[0] for m in modes] == ["preflight", "upgrade", "rollback", "upgrade"]
    assert "MANIFEST" not in modes[2]                                         # back to where the move started, not to a named edition
    assert "RESUME=" not in modes[1] and "--setenv=RESUME=0123456789ab" in modes[3]         # up again: past its own pause only
    assert releases.read_manifest(THIS)["rehearsed.current"] == f"box-004 none - {TODAY} ok {C1} {editions.lists_digest([], [], [])} unrun=-"   # with the lists it proved
    assert cli.main(["edition", "publish", THIS]) == 0
    assert config.load_inventory()["editions"]["current"] == THIS and releases.read_manifest(THIS)["published"].endswith(" current")
    notes = (scratch / "releases" / f"{THIS}.notes.md").read_text()
    assert notes.startswith(f"# {THIS}\n\n") and notes.count("\n\n") == 2 and "patched until" in notes
    # the public release page: what a box does, short; a failed move waits for a person; no story, no risk talk
    assert "waits until someone resumes it" in notes and len(notes) < 1200, notes
    assert not re.search(r"\b(Before,|used to|previously|risk|attack|vulnerab)", notes, re.I), notes
    out = capsys.readouterr().out
    assert f"tag -s {THIS} {C1}" in out and "gh release create" in out
    assert cli.main(["edition", "publish", THIS]) == 0 and "already the head" in capsys.readouterr().out


def test_a_patch_after_the_rehearsal_is_not_published_with_it(scratch, fake, bench_less, monkeypatch):
    _edition(scratch, extra=f"rehearsed.current=box-004 none - {TODAY} ok {C1}\npatch.1={C2} {TODAY} security a fix\n")
    with pytest.raises(SystemExit, match="a patch came after"):
        cli.main(["edition", "publish", THIS])


def test_a_rehearsal_that_fails_or_loses_data_is_not_publishable(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _our_own(scratch)
    _edition(scratch)
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)                         # a box installed before the cut
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-FAILED: role kiwix failed under it; the box is back")
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 1
    assert "REHEARSAL-FAILED" in capsys.readouterr().out and "failed preflight failed" in releases.read_manifest(THIS)["rehearsed.current"]
    with pytest.raises(SystemExit, match="its last rehearsal failed"):
        cli.main(["edition", "publish", THIS])
    # up and checked, but a data path gone after the move
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    listings = iter([(0, "/library/zims/library.xml present 10\n/library/zims present 99"), (0, "/library/zims/library.xml absent\n/library/zims present 99")])
    real = fake.run_on
    monkeypatch.setattr(fake, "run_on", lambda box, cmd, timeout=120: next(listings) if cmd.startswith("for p in") else real(box, cmd, timeout))
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 1
    assert "data gone after the upgrade: /library/zims/library.xml" in releases.read_manifest(THIS)["rehearsed.current"]
    modes = [c[2].split("MODE=")[1].split()[0] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2]]
    assert modes[-3:] == ["preflight", "upgrade", "rollback"] and "back to where the rehearsal began" in capsys.readouterr().out   # the practice box put back


def test_the_rollout_moves_a_box_without_a_bench_to_its_lines_edition(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _checked()
    _edition(scratch, published=True)
    _head(scratch, current=THIS)
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    assert cli.main(["upgrade", "box-004", "--now"]) == 0
    out = capsys.readouterr().out
    assert f"== box-004 school.example.test -> {THIS}" in out and "post-upgrade check OK" in out and "UPGRADE-OK" in out
    sent = [c[3] for c in fake.calls if c[0] == "scp_to" and c[1] == "box-004"]
    assert sent == ["/root/edition-run.sh.new", "/root/edition-reach.py.new", "/root/edition.manifest.new"]   # under new names
    started = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "systemd-run" in c[2]]
    assert "--setenv=MODE=upgrade" in started[0] and "--setenv=MANIFEST=/root/edition.manifest" in started[0]
    assert started[0].startswith("mv -f /root/edition-run.sh.new /root/edition-run.sh && mv -f /root/edition-reach.py.new /root/edition-reach.py"
                                 " && mv -f /root/edition.manifest.new /root/edition.manifest && systemd-run ")      # renamed in place as the run starts
    _checked(edition=THIS, commit=C1)                                             # the box reports the edition it now runs
    assert cli.main(["upgrade", "box-004", "--preflight"]) == 0
    assert "--setenv=MODE=preflight" in [c[2] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2]][-1]
    # a bench release moves the shops and leaves the box without a bench where it is; an edition the reverse
    _script_bench_run(fake, "shop.example.test", "bench-upgrade", "UPGRADE-OK 2026.10-r1")
    fake.calls.clear()
    assert cli.main(["upgrade", "box-002", "box-004", "--now", "--release", "2026.10-r1"]) == 0
    assert "== box-004: skipped (no bench: a bench release is not an edition)" in capsys.readouterr().out
    assert not [c for c in fake.calls if len(c) > 1 and c[1] == "box-004"]
    assert cli.main(["upgrade", "box-002", "box-004", "--now", "--release", THIS]) == 0
    assert "== box-002: skipped (an edition is not a bench release)" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="a box with a bench takes a bench release"):
        cli.main(["upgrade", "box-002", "--release", THIS])


def test_the_way_back_for_a_box_without_a_bench_is_its_code(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _edition(scratch, published=True)
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-ROLLBACK-OK: at abc1234")
    assert cli.main(["rollback", "box-004", "--now"]) == 0
    started = [c[2] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2]][-1]
    assert "--setenv=MODE=rollback" in started and "MANIFEST" not in started
    with pytest.raises(SystemExit, match="one move at a time"):
        cli.main(["rollback", "box-004", "--now", "--release", THIS])
    with pytest.raises(SystemExit, match="belong to a bench's rollback"):
        cli.main(["rollback", "box-004", "--dry-run"])


def test_an_edition_never_published_reaches_no_customer(scratch, fake, bench_less, monkeypatch):
    _edition(scratch, extra=f"rehearsed.current=box-004 none - {TODAY} failed preflight failed\n")
    with pytest.raises(SystemExit, match="never published"):
        cli.main(["upgrade", "--all", "--now", "--release", THIS])
    assert not [c for c in fake.calls if len(c) > 1 and c[1] == "box-004"]


def test_a_failed_edition_never_holds_the_shops_back(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _checked()
    _edition(scratch, published=True)
    _head(scratch, current=THIS)
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    canary_rank: 4\n", "    canary_rank: 0\n"))       # the box without a bench first in the order
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-FAILED: the checkout is ahead of it")
    _script_bench_run(fake, "shop.example.test", "bench-upgrade", "UPGRADE-OK 2026.10-r1")
    assert cli.main(["upgrade", "box-004", "box-002", "--now"]) == 1                      # said, and the shop upgraded all the same
    out = capsys.readouterr().out
    assert "EDITION-FAILED box-004 — the editions' rollout stops here; the shops' goes on" in out and "UPGRADE-OK 2026.10-r1" in out
    p.write_text(p.read_text().replace("    platform: iiab\n", "    platform: iiab\n    maintenance_window: \"03:00-03:01\"\n"))
    fake.calls.clear()
    monkeypatch.setattr(upgrade, "in_window", lambda b: b["id"] != "box-004")
    assert cli.main(["upgrade", "box-004", "box-002"]) == 0                                # outside its own window: it waits, the shop goes on
    assert "== box-004: skipped, outside its maintenance window" in capsys.readouterr().out
    assert not [c for c in fake.calls if len(c) > 1 and c[1] == "box-004" and c[0] == "run_on" and "systemd-run" in c[2]]


def _probe_with(**kv):
    from conftest import IIAB_PROBE
    out = IIAB_PROBE[1]
    for k, v in kv.items():
        out = out.replace(f"{k}=", f"{k}={v}", 1) if f"\n{k}=\n" in f"\n{out}\n" else out
    return (0, out)


def test_the_check_reads_the_edition_its_end_and_its_line(scratch, fake, bench_less):
    inv = lambda: config.load_inventory()          # noqa: E731
    box = lambda: next(b for b in inv()["boxes"] if b["id"] == "box-004")   # noqa: E731
    catalog = config.load_catalog()
    soon = (dt.date.today() + dt.timedelta(days=60)).isoformat()
    _edition(scratch, until=soon)
    host = fake.hosts["school.example.test"]["run"]
    host["targets="] = _probe_with(iiab_edition=THIS, edition_line="current", edition_until=soon, edition_commit=C1)
    r = checks.check_box(box(), inv(), catalog)
    assert not [x for x in r["findings"] if x["code"] == "edition"] and r["iiab_edition"] == THIS
    _head(scratch, current=THIS)
    text = checks.build_digest(inv(), {"box-004": r})
    assert f"Editions: current {THIS} (patched to {soon}), long none" in text
    assert f"1 box on {THIS}, which stops being patched on" in text and "box-004" in text and f"edition {THIS}" in text
    # a patch on the line the box has not taken
    _edition(scratch, until=soon, extra=f"patch.1={C2} {dt.date.today()} security a fix\n")
    r = checks.check_box(box(), inv(), catalog)
    assert [x["message"] for x in r["findings"] if x["code"] == "edition"] == [f"{THIS} without its newest patch (1 on the line): fleet upgrade box-004"]
    # an edition past its end
    _edition(scratch, eid="edition-2025.01", until="2025-07-31")
    host["targets="] = _probe_with(iiab_edition="edition-2025.01", edition_line="current", edition_until="2025-07-31", edition_commit=C1)
    r = checks.check_box(box(), inv(), catalog)
    assert [x["level"] for x in r["findings"] if x["code"] == "edition"] == ["WARN"] and "stopped being patched on 2025-07-31" in r["problems"][0]
    # none at all, with an edition on its line
    host["targets="] = _probe_with()
    r = checks.check_box(box(), inv(), catalog)
    assert [(x["level"], x["message"]) for x in r["findings"] if x["code"] == "edition"] == [("INFO", f"on no edition (its checkout is kept by hand, or as installed); fleet upgrade box-004 moves it to {THIS}"
                                                                                   " unless its checkout is past it (then it is installed again at the edition's tag)")]
    # past its line's head (a box that follows the long line, on a newer current edition): said, never pushed back
    _head(scratch, long="edition-2025.06")
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    platform: iiab\n", "    platform: iiab\n    edition_line: long\n"))
    host["targets="] = _probe_with(iiab_edition=THIS, edition_line="current", edition_until=soon, edition_commit=C1)
    r = checks.check_box(box(), inv(), catalog)
    assert [x["message"] for x in r["findings"] if x["code"] == "edition"] == [f"runs {THIS}, newer than the head of its long line (edition-2025.06): it stays there until that line reaches it"]
    # a move stopped half way: the one thing to do is said, not an upgrade the box would refuse
    host["targets="] = _probe_with(iiab_edition=THIS, edition_line="current", edition_until=soon, edition_commit=C1, edition_moving="1")
    r = checks.check_box(box(), inv(), catalog)
    assert [x["message"] for x in r["findings"] if x["code"] == "edition"] == ["a move between editions stopped half way on the box: fleet rollback box-004 finishes it, back to where it started"]


def test_a_fleet_without_editions_digests_as_before(scratch, fake):
    inv = config.load_inventory()
    text = checks.build_digest(inv, {})
    assert "Editions" not in text and "edition" not in text


def test_a_python_below_the_agents_floor_is_said(scratch, fake, bench_less):
    fake.hosts["school.example.test"]["run"]["targets="] = (0, _probe_with()[1].replace("python_version=3.12.3", "python_version=3.8.10"))
    inv = config.load_inventory()
    r = checks.check_box(next(b for b in inv["boxes"] if b["id"] == "box-004"), inv, config.load_catalog())
    assert [x["level"] for x in r["findings"] if x["code"] == "python"] == ["WARN"]


def test_the_probe_reads_the_boxs_edition_and_its_python(tmp_path):
    stamp = tmp_path / "fleet-edition"
    stamp.write_text(f"EDITION=edition-2026.12\nLINE=long\nUNTIL=2028-06-30\nCOMMIT={C1}\nPREVIOUS_COMMIT=\n")
    env = {**os.environ, "B": "", "S": "", "TARGETS": "", "UNITS": "", "IIAB_ENV": "/nonexistent", "LOCAL_VARS": "/nonexistent",
           "EDITION_STAMP": str(stamp), "CONTENT": str(tmp_path)}
    raw = checks.parse_probe(subprocess.run(["bash", str(checks.PROBE)], capture_output=True, text=True, timeout=60, env=env).stdout, [])
    assert (raw["iiab_edition"], raw["edition_line"], raw["edition_until"], raw["edition_commit"]) == ("edition-2026.12", "long", "2028-06-30", C1)
    assert raw["python_version"].startswith("3.")
    env["EDITION_STAMP"] = str(tmp_path / "none")
    raw = checks.parse_probe(subprocess.run(["bash", str(checks.PROBE)], capture_output=True, text=True, timeout=60, env=env).stdout, [])
    assert raw["iiab_edition"] == "" and raw["edition_commit"] == ""


def test_roles_on_a_box_on_an_edition_run_from_its_edition(scratch, fake, bench_less):
    from fleet_tool import transport
    fake.hosts["school.example.test"]["run"]["rev-parse --abbrev-ref HEAD"] = (0, "IIAB-EDITION abc1234 edition-2026.12")
    ok, note = transport.refresh_checkout(next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-004"))
    assert ok and "the box's edition edition-2026.12" in note and "not from master" in note
    sent = [c[2] for c in fake.calls if c[0] == "run_on"][-1]
    assert sent.index("fleet-edition") < sent.index("git fetch")              # recognised before anything is fetched or merged


def test_editions_stay_apart_from_the_shops_releases(scratch, fake, bench_less, monkeypatch, capsys):
    _edition(scratch)
    with pytest.raises(SystemExit, match="fleet edition, not fleet manifest"):
        cli.main(["manifest", "set-current", THIS])
    assert cli.main(["manifest", "list"]) == 0 and "an edition of the distribution" in capsys.readouterr().out
    import requests
    sent: dict = {}

    class Session:
        def __init__(self):
            self.headers: dict = {}

        def post(self, url, json=None, timeout=None):
            sent.update(json or {})

            class Answer:
                def raise_for_status(self):
                    pass

                def json(self):
                    return {"message": {}}
            return Answer()

    monkeypatch.setattr(requests, "Session", Session)
    _head(scratch, current=THIS)
    (scratch / "fleet.conf").write_text("FLEET_SITE_URL=https://fleet.example.test\nFLEET_SITE_NAME=fleet.local\nFLEET_API_KEY=k\nFLEET_API_SECRET=s\n")
    assert cli.main(["push"]) == 0
    assert [r["release"] for r in sent["releases"]] == ["2026.10-r1"]
    assert [(e["edition"], e["head_of"], e["target"]) for e in sent["editions"]] == [(THIS, "current", C1)] and "kind=edition" in sent["editions"][0]["manifest"]
    assert sent["edition_heads"] == {"current": THIS, "long": ""}
    assert {b["box_id"]: b["edition_line"] for b in sent["boxes"]} == {"box-001": "", "box-002": "", "box-003": "", "box-004": "current"}


def test_a_box_follows_one_line_and_a_shop_none(scratch, fake, bench_less):
    assert cli.main(["edition", "follow", "box-004", "long"]) == 0
    assert next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-004")["edition_line"] == "long"
    with pytest.raises(SystemExit, match="takes the shops' release"):
        cli.main(["edition", "follow", "box-002", "long"])


def test_a_current_edition_that_has_run_a_quarter_becomes_the_long_one(scratch, fake, bench_less, capsys):
    old = (dt.date.today() - dt.timedelta(days=100)).isoformat()
    _edition(scratch, captured=f"{old}T00:00:00Z")
    with pytest.raises(SystemExit, match="never published"):
        cli.main(["edition", "promote", THIS])
    with open(scratch / "releases" / f"{THIS}.manifest", "a") as fh:
        fh.write(f"published={old} current\n")
    with pytest.raises(SystemExit, match="rehearse .* --for long"):
        cli.main(["edition", "promote", THIS])                                             # the long line's jump is proved first
    with open(scratch / "releases" / f"{THIS}.manifest", "a") as fh:
        fh.write(f"rehearsed.long=box-004 none - {TODAY} ok {C1}\n")
    _prove(scratch, line="long")
    assert cli.main(["edition", "promote", THIS]) == 0
    m = releases.read_manifest(THIS)
    assert m["line"] == "long" and m["until"] == editions.end_of_month(dt.datetime.now(dt.timezone.utc).date(), 18).isoformat()
    assert config.load_inventory()["editions"]["long"] == THIS
    _edition(scratch, eid="edition-2099.01", extra=f"published={dt.date.today()} current\n")
    with pytest.raises(SystemExit, match="a quarter"):
        cli.main(["edition", "promote", "edition-2099.01"])
    _edition(scratch, eid="edition-2020.01", captured="2020-01-05T00:00:00Z", extra=f"published=2020-01-06 current\nrehearsed.long=box-004 none - {TODAY} ok {C1}\n")
    with pytest.raises(SystemExit, match="newer than edition-2020.01"):
        cli.main(["edition", "promote", "edition-2020.01"])                                   # never backwards


def test_a_role_that_writes_no_installed_line_is_refused_until_it_records_itself_or_is_left(scratch, fake, bench_less, capsys, monkeypatch):
    """hardening writing no installed line, no box records it: named, a move would run it nowhere, so the patch stops;
    left, it goes through."""
    _catalog_with_rows(scratch)
    _edition(scratch)
    _records_nothing(fake, monkeypatch, {"hardening"}, reach="hardening\nkiwix\n")
    with pytest.raises(SystemExit, match="hardening writes no installed line"):
        cli.main(["edition", "patch", THIS, "--kind", "security", "--commit", C2, "--note", "sshd fix", "--run", "hardening", "kiwix"])
    assert cli.main(["edition", "patch", THIS, "--kind", "security", "--commit", C2, "--note", "sshd fix", "--run", "kiwix", "--leave", "hardening"]) == 0


def test_a_patch_lands_inside_the_edition(scratch, fake, bench_less, capsys, monkeypatch):
    _catalog_with_rows(scratch)
    _edition(scratch)
    on_fork = {"v": "  origin/edition/" + THIS + "\n"}
    monkeypatch.setattr(fake, "run_local", lambda argv: (0, on_fork["v"], "") if "--contains" in argv else (0, "", ""))
    assert cli.main(["edition", "patch", THIS, "--kind", "security", "--commit", C2, "--note", "nginx header fix"]) == 0
    m = releases.read_manifest(THIS)
    assert m["patch.1"].startswith(f"{C2} ") and m["patch.1"].endswith(" security nginx header fix") and editions.edition_target(m) == C2
    with pytest.raises(SystemExit, match="full commit"):
        cli.main(["edition", "patch", THIS, "--kind", "security", "--commit", "abc", "--note", "x"])
    on_fork["v"] = "  some-local-branch\n"
    with pytest.raises(SystemExit, match="not on the fork"):
        cli.main(["edition", "patch", THIS, "--kind", "security", "--commit", "e" * 40, "--note", "x"])
    fake.hosts["school.example.test"]["run"]["echo dirty=yes"] = (0, CUT_READ[1].replace("1073741824", "2147483648"))
    assert cli.main(["edition", "patch", THIS, "--kind", "content", "--from", "box-004", "--note", "the library file of December"]) == 0
    m = releases.read_manifest(THIS)
    assert m["content./library/zims/content/wikipedia_fr_all.zim"] == "2026-11-01 2147483648" and m["patch.2"].startswith("- ")
    assert editions.edition_target(m) == C2                                    # a content patch moves no commit


def _agent_edition(tmp_path, monkeypatch, answer):
    agent = _agent()
    monkeypatch.setattr(agent, "STATE", tmp_path / "state")
    monkeypatch.setattr(agent, "EDITION_STAMP", tmp_path / "fleet-edition")
    monkeypatch.setattr(agent, "EDITION_RUN", tmp_path / "root" / "edition-run.sh")
    monkeypatch.setattr(agent, "EDITION_MANIFEST", tmp_path / "root" / "edition.manifest")
    (tmp_path / "root").mkdir(parents=True)
    agent.EDITION_RUN.write_text("#!/bin/bash\n")
    monkeypatch.setattr(agent, "post_json", lambda *a, **k: {"message": answer})
    monkeypatch.setattr(agent, "report", lambda c: 0)
    ran = []
    def fake_run(argv, env=None, **k):                                    # the edition's script recorded; the agent's own reads answered empty
        if argv[-1] == str(agent.EDITION_RUN):
            ran.append((argv, env))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
    monkeypatch.setattr(agent.subprocess, "run", fake_run)
    return agent, ran


def test_an_offline_box_without_a_bench_takes_its_edition_itself(tmp_path, monkeypatch, capsys):
    text = f"release=edition-2026.12\nkind=edition\nline=current\ncommit={C1}\nuntil=2027-06-30\n"
    c = {"PLATFORM": "iiab", "EDITION_BY_AGENT": "1", "FLEET_HUB_URL": "https://hub.example.test", "FLEET_BOX_ID": "box-004", "FLEET_AGENT_TOKEN": "t", "MAINTENANCE_WINDOW": ""}
    agent, ran = _agent_edition(tmp_path, monkeypatch, {"release": "edition-2026.12", "kind": "edition", "manifest": text})
    monkeypatch.setattr(agent, "sh", lambda cmd: "EDITION-OK: edition-2026.12" if "tail" in cmd else "")
    assert agent.upgrade(c) == 0
    (argv, env), = ran
    assert argv[0] == "systemd-run" and "--wait" in argv and argv[-1] == str(agent.EDITION_RUN)                # in a unit of its own
    assert "--setenv=MODE=upgrade" in argv and f"--setenv=MANIFEST={agent.EDITION_MANIFEST}" in argv
    assert agent.EDITION_MANIFEST.read_text() == text
    ran.clear()
    agent.EDITION_STAMP.unlink(missing_ok=True)                                              # moved back on site: no stamp, and the hold
    agent.EDITION_STAMP.with_name("fleet-edition.hold").write_text("ID=0123456789ab\nSINCE=2026-12-05T00:00:00Z\n")
    monkeypatch.setattr(agent, "post_json", lambda *a, **k: {"message": {"release": "edition-2026.12", "kind": "edition", "manifest": text,
                                                                         "head": "edition-2026.12", "head_commit": C1, "resume": ""}})
    assert agent.upgrade(c) == 0 and ran == [] and "editions are paused since" in capsys.readouterr().out
    agent.EDITION_STAMP.with_name("fleet-edition.hold").unlink()
    promoted = text.replace("until=2027-06-30", "until=2028-06-30").replace("line=current", "line=long")
    monkeypatch.setattr(agent, "post_json", lambda *a, **k: {"message": {"release": "edition-2026.12", "kind": "edition", "manifest": promoted}})
    agent.EDITION_STAMP.write_text(f"EDITION=edition-2026.12\nLINE=current\nUNTIL=2027-06-30\nCOMMIT={C1}\n")   # a box standing on the commit
    assert agent.upgrade(dict(c, MAINTENANCE_WINDOW="25:00-25:01")) == 0 and ran == []      # its stamp is due a rewrite, in its window
    assert "pending" in capsys.readouterr().out
    agent.EDITION_STAMP.with_name("fleet-edition.moving").write_text("DIRECTION=forward\n")
    assert agent.upgrade(c) == 1 and ran == [] and "stopped half way" in capsys.readouterr().out
    agent2, ran2 = _agent_edition(tmp_path / "shop", monkeypatch, {"release": "edition-2026.12", "kind": "edition", "manifest": text})
    assert agent2.upgrade(dict(c, PLATFORM="frappe")) == 1 and ran2 == []                   # never a bench pinned to an edition


def test_the_release_notes_never_say_nothing_changed_when_they_could_not_read_it(scratch, fake, bench_less, monkeypatch):
    _edition(scratch, eid="edition-2026.09", commit=C1)
    _edition(scratch, commit=C2, extra=f"rehearsed.current=box-004 edition-2026.09 {C1} {TODAY} ok {C2}\n")
    _prove(scratch)
    _head(scratch, current="edition-2026.09")
    monkeypatch.setattr(fake, "run_local", lambda argv: (2, "", "unreadable") if "edition-reach.py" in " ".join(argv) else (0, "", ""))
    assert cli.main(["edition", "publish", THIS]) == 0
    notes = (scratch / "releases" / f"{THIS}.notes.md").read_text()
    assert "could not be read on the hub" in notes and "nothing in the roles changed" not in notes


def test_iiab_update_stops_on_a_box_on_an_edition_before_it_pulls(scratch):
    text = (config.SCRIPTS / "iiab-update").read_text()
    assert text.index('== "fleet-edition"') < text.index("git pull https://github.com/")


def test_a_role_that_changed_since_the_head_is_named_or_left_when_cut(scratch, fake, bench_less, monkeypatch):
    _catalog_with_rows(scratch)
    _edition(scratch, eid="edition-2026.09", commit=C2, extra=f"published={TODAY} current\n")
    _head(scratch, current="edition-2026.09")
    fake.hosts["school.example.test"]["run"]["echo dirty=yes"] = CUT_READ
    diff = {"rc": 0, "out": "kiwix\nnginx\n"}                                       # what edition-reach.py answers (0-init it never names)
    monkeypatch.setattr(fake, "run_local", lambda argv: (diff["rc"], diff["out"], "") if "edition-reach.py" in " ".join(argv) else (0, "", ""))
    with pytest.raises(SystemExit, match="the roles kiwix, nginx changed since edition-2026.09"):
        cli.main(["edition", "cut", THIS, "--from", "box-004"])
    assert cli.main(["edition", "cut", THIS, "--from", "box-004", "--run", "kiwix", "--leave", "nginx"]) == 0
    assert releases.read_manifest(THIS)["run"] == "kiwix"
    diff["rc"] = 2
    with pytest.raises(SystemExit, match="cannot be read in the hub's checkout"):
        cli.main(["edition", "cut", THIS, "--from", "box-004", "--force", "--run", "kiwix"])


def test_a_patch_names_the_roles_it_changes_and_they_join_the_edition(scratch, fake, bench_less, monkeypatch):
    _edition(scratch, extra="run=kiwix\n")
    monkeypatch.setattr(fake, "run_local", lambda argv: (0, "  origin/edition/x\n", "") if "--contains" in argv
                        else (0, "kolibri\n", "") if "edition-reach.py" in " ".join(argv) else (0, "", ""))
    with pytest.raises(SystemExit, match="the roles kolibri changed in this patch"):
        cli.main(["edition", "patch", THIS, "--kind", "security", "--commit", C2, "--note", "a fix"])
    assert cli.main(["edition", "patch", THIS, "--kind", "security", "--commit", C2, "--reinstall", "kolibri", "--note", "a fix"]) == 0
    m = releases.read_manifest(THIS)
    assert m["reinstall"] == "kolibri" and m["run"] == "kiwix" and editions.edition_target(m) == C2


def test_the_next_edition_carries_the_heads_patches(scratch, fake, bench_less, monkeypatch):
    _edition(scratch, eid="edition-2026.09", commit=C1, extra=f"published={TODAY} current\npatch.1={'e' * 40} {TODAY} security a fix\n")
    _head(scratch, current="edition-2026.09")
    _edition(scratch, commit=C2, extra=f"rehearsed.current=box-004 edition-2026.09 {'e' * 40} {TODAY} ok {C2}\n")
    monkeypatch.setattr(fake, "run_local", lambda argv: (1, "", "") if "--is-ancestor" in argv else (0, "", ""))
    with pytest.raises(SystemExit, match="does not carry what edition-2026.09's boxes run"):
        cli.main(["edition", "publish", THIS])
    monkeypatch.setattr(fake, "run_local", lambda argv: (0, "", ""))
    p = scratch / "releases" / f"{THIS}.manifest"
    p.write_text(p.read_text().replace(f"edition-2026.09 {'e' * 40}", f"edition-2026.09 {C1}"))      # rehearsed from the head before its patch
    with pytest.raises(SystemExit, match="a patch came since"):
        cli.main(["edition", "publish", THIS])


def test_a_rehearsal_starts_from_the_head_as_its_boxes_run_it(scratch, fake, bench_less, monkeypatch):
    _our_own(scratch)
    _edition(scratch, eid="edition-2026.09", commit=C1, extra=f"published={TODAY} current\npatch.1={C2} {TODAY} security a fix\n")
    _head(scratch, current="edition-2026.09")
    _edition(scratch, commit="f" * 40)
    fake.hosts["school.example.test"]["run"]["targets="] = _probe_with(iiab_edition="edition-2026.09", edition_line="current", edition_until="2027-03-31", edition_commit=C1)
    with pytest.raises(SystemExit, match=f"runs edition-2026.09 at {C1[:10]}; .* edition-2026.09 at {C2[:10]}"):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])               # its boxes run the patch: the practice box must too


def test_a_rehearsal_that_ends_crit_puts_the_box_back(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _our_own(scratch)
    _edition(scratch)
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)                         # a box installed before the cut
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    statuses = iter(["OK", "OK", "OK", "CRIT"])                                           # before; after up; after back; after up again
    real = checks.check_box

    def check(b, i, c):
        r = real(b, i, c)
        r["status"] = next(statuses, "OK")
        return r
    monkeypatch.setattr(checks, "check_box", check)
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 1
    modes = [c[2].split("MODE=")[1].split()[0] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2]]
    assert modes == ["preflight", "upgrade", "rollback", "upgrade", "rollback"] and "back to where the rehearsal began" in capsys.readouterr().out


def test_a_box_past_its_edition_is_skipped_and_the_rollout_goes_on(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _checked()
    _edition(scratch, published=True)
    _head(scratch, current=THIS)
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    canary_rank: 4\n", "    canary_rank: 0\n"))
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-AHEAD: the checkout (abc1234) is past it")
    _script_bench_run(fake, "shop.example.test", "bench-upgrade", "UPGRADE-OK 2026.10-r1")
    assert cli.main(["upgrade", "box-004", "box-002", "--now"]) == 0
    out = capsys.readouterr().out
    assert f"box-004 is past {THIS}: nothing to do" in out and "UPGRADE-OK (past their edition: box-004)" in out


def test_a_box_installed_at_a_tag_runs_its_roles_where_it_stands(scratch, fake, bench_less):
    from fleet_tool import transport
    sent = []
    real = fake.run_on

    def run_on(box, cmd, timeout=120):
        sent.append(cmd)
        return real(box, cmd, timeout)
    fake.run_on = run_on
    transport.refresh_checkout(next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-004"))
    assert "fleet-edition|HEAD) echo IIAB-EDITION" in sent[-1]                        # a detached checkout is left where it is
    transport.refresh_checkout(next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-002"))
    assert "IIAB-EDITION" not in sent[-1]                                         # a shop, detached or on the edition's branch, is refused as before


def test_an_offline_box_past_its_edition_does_nothing(tmp_path, monkeypatch, capsys):
    text = f"release=edition-2026.12\nkind=edition\nline=current\ncommit={C1}\nuntil=2027-06-30\n"
    agent, ran = _agent_edition(tmp_path, monkeypatch, {"release": "edition-2026.12", "kind": "edition", "manifest": text})
    monkeypatch.setattr(agent.subprocess, "run", lambda argv, env=None, **k: subprocess.CompletedProcess(argv, 3, stdout="", stderr=""))
    monkeypatch.setattr(agent, "sh", lambda cmd: "EDITION-AHEAD: past it" if "tail" in cmd else "")
    c = {"PLATFORM": "iiab", "EDITION_BY_AGENT": "1", "FLEET_HUB_URL": "https://hub.example.test", "FLEET_BOX_ID": "box-004", "FLEET_AGENT_TOKEN": "t", "MAINTENANCE_WINDOW": ""}
    assert agent.upgrade(c) == 0 and "past it; nothing to do" in capsys.readouterr().out and not (agent.STATE / "agent-applied-edition").exists()


def test_a_rehearsal_on_a_box_that_would_not_move_is_refused(scratch, fake, bench_less, monkeypatch):
    _our_own(scratch)
    _edition(scratch)
    fake.hosts["school.example.test"]["run"]["targets="] = _probe_with(iiab_commit=C1)    # the box it was cut from: already at the cut
    with pytest.raises(SystemExit, match="moves nothing proves nothing"):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])


def test_a_box_further_back_is_sent_its_whole_path(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _edition(scratch, eid="edition-2026.06", commit="a" * 40, extra="run=kolibri\nprevious=none\n", published=True)
    _edition(scratch, eid="edition-2026.09", commit="b" * 40, extra="run=calibre-web\nprevious=edition-2026.06\n", published=True)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=edition-2026.09\n", published=True)
    _head(scratch, current=THIS)
    _checked(edition="edition-2026.06", commit="a" * 40)
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    assert cli.main(["upgrade", "box-004", "--now"]) == 0
    assert "from edition-2026.06 over edition-2026.09, edition-2026.12" in capsys.readouterr().out
    copy = next(c for c in fake.calls if c[0] == "scp_to" and c[3] == "/root/edition.manifest.new")[2]
    sent = dict(ln.split("=", 1) for ln in Path(copy).read_text().splitlines() if "=" in ln and not ln.startswith("#"))
    assert (sent["from"], sent["run"]) == ("edition-2026.06", "calibre-web kiwix")           # the roles of every edition it passes
    _checked(edition="edition-2025.01", commit="f" * 40)
    fake.calls.clear()
    assert cli.main(["upgrade", "box-004", "--now"]) == 0
    assert "no recorded path from edition-2025.01" in capsys.readouterr().out and not [c for c in fake.calls if c[0] == "scp_to"]


def test_a_box_on_no_edition_moves_only_when_its_jump_is_named(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _edition(scratch, commit=C1, extra="run=kiwix\nleft=nginx\nprevious=none\n", published=True)
    _head(scratch, current=THIS)
    _checked()
    changed = {"out": "kiwix\nnginx\nkolibri\n"}
    monkeypatch.setattr(fake, "run_local", lambda argv: (0, changed["out"], "") if "edition-reach.py" in " ".join(argv) else (0, "", ""))
    assert cli.main(["upgrade", "box-004", "--now"]) == 0
    assert "reaches roles no edition on its path names (kolibri)" in capsys.readouterr().out
    changed["out"] = "kiwix\nnginx\n"
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    assert cli.main(["upgrade", "box-004", "--now"]) == 0 and "UPGRADE-OK" in capsys.readouterr().out


def test_the_hub_reads_a_change_with_the_boxs_own_reading(scratch, fake, bench_less, monkeypatch):
    seen = []
    monkeypatch.setattr(fake, "run_local", lambda argv: seen.append(argv) or ((0, "kiwix\nrivebot\nstage 2-common\n", "") if "edition-reach.py" in " ".join(argv)
                                                                             else (0, "", "")))
    assert editions.changed_roles(C1, C2) == ["2-common", "kiwix", "rivebot"]           # a stage that changed must be named too
    assert any(a[:2] == [sys.executable, str(config.EDITION_REACH)] for a in seen)      # the script the box runs, under the tool's own Python
    monkeypatch.setattr(fake, "run_local", lambda argv: (2, "", "unreadable") if "edition-reach.py" in " ".join(argv) else (0, "", ""))
    assert editions.changed_roles(C1, C2) is None


def test_a_stage_is_never_named_to_run(scratch, fake, bench_less, monkeypatch):
    _catalog_with_rows(scratch)
    fake.hosts["school.example.test"]["run"]["echo dirty=yes"] = CUT_READ
    for how in ("--reinstall", "--run"):
        with pytest.raises(SystemExit, match="a move never runs a stage"):
            cli.main(["edition", "cut", THIS, "--from", "box-004", how, "2-common"])


def test_the_long_lines_jump_is_recorded_with_its_lists_at_the_promotion(scratch, fake, bench_less):
    old = (dt.date.today() - dt.timedelta(days=100)).isoformat()
    _edition(scratch, eid="edition-2025.06", commit="a" * 40, line="long", extra="published=2025-06-10 current\n")
    _edition(scratch, eid="edition-2026.06", commit="b" * 40, extra="run=kolibri\nreinstall=calibre-web\npublished=2026-06-10 current\n")
    _edition(scratch, captured=f"{old}T00:00:00Z", commit=C1, extra=f"run=kiwix\npublished={old} current\nrehearsed.long=box-004 edition-2025.06 {'a' * 40} {TODAY} ok {C1}\n")
    _prove(scratch, line="long")
    _head(scratch, long="edition-2025.06")
    assert cli.main(["edition", "promote", THIS]) == 0
    m = releases.read_manifest(THIS)
    assert (m["previous.long"], m["run.long"], m["reinstall.long"]) == ("edition-2025.06", "kolibri kiwix", "calibre-web")


def test_a_box_that_missed_its_own_patch_is_sent_that_patchs_roles_with_the_next(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _edition(scratch, eid="edition-2026.09", commit="a" * 40, extra=f"run=kolibri\npatch.1={'b' * 40} {TODAY} security x\n", published=True)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=edition-2026.09\n", published=True)
    _head(scratch, current=THIS)
    _checked(edition="edition-2026.09", commit="a" * 40)                              # on the edition before, without its patch
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    assert cli.main(["upgrade", "box-004", "--now"]) == 0
    copy = next(c for c in fake.calls if c[0] == "scp_to" and c[3] == "/root/edition.manifest.new")[2]
    sent = dict(ln.split("=", 1) for ln in Path(copy).read_text().splitlines() if "=" in ln and not ln.startswith("#"))
    assert (sent["from"], sent["run"]) == ("edition-2026.09", "kolibri kiwix")


def test_a_patch_after_the_promotion_joins_the_long_lines_jump(scratch, fake, bench_less, monkeypatch):
    _edition(scratch, extra="run=kiwix\nrun.long=kiwix\nreinstall.long=\nprevious.long=edition-2025.06\n")
    monkeypatch.setattr(fake, "run_local", lambda argv: (0, "  origin/edition/x\n", "") if "--contains" in argv
                        else (0, "kolibri\n", "") if "edition-reach.py" in " ".join(argv) else (0, "", ""))
    assert cli.main(["edition", "patch", THIS, "--kind", "security", "--commit", C2, "--run", "kolibri", "--note", "a fix"]) == 0
    m = releases.read_manifest(THIS)
    assert m["run"] == "kiwix kolibri" and m["run.long"] == "kiwix kolibri"


def test_an_edition_past_its_end_is_said_wherever_the_box_stands(scratch, fake, bench_less):
    inv = lambda: config.load_inventory()          # noqa: E731
    box = lambda: next(b for b in inv()["boxes"] if b["id"] == "box-004")   # noqa: E731
    _edition(scratch, eid="edition-2026.03", until="2026-09-30")
    _edition(scratch, eid="edition-2025.06", line="long", until="2027-12-31")
    _head(scratch, long="edition-2025.06")
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    platform: iiab\n", "    platform: iiab\n    edition_line: long\n"))
    fake.hosts["school.example.test"]["run"]["targets="] = _probe_with(iiab_edition="edition-2026.03", edition_until="2026-09-30", edition_commit=C1)
    r = checks.check_box(box(), inv(), config.load_catalog())
    assert [x["level"] for x in r["findings"] if x["code"] == "edition"] == ["WARN"] and "stopped being patched on 2026-09-30" in r["problems"][0]
    assert "which stopped being patched on 30 September 2026" in checks.build_digest(inv(), {"box-004": r})


def test_a_move_under_way_is_not_a_move_that_stopped(scratch, fake, bench_less):
    inv = config.load_inventory()
    fake.hosts["school.example.test"]["run"]["targets="] = _probe_with(iiab_edition=THIS, edition_moving="running")
    r = checks.check_box(next(b for b in inv["boxes"] if b["id"] == "box-004"), inv, config.load_catalog())
    assert [(x["level"], x["message"]) for x in r["findings"] if x["code"] == "edition"] == [("INFO", "a move between editions is under way on the box")]


def test_an_offline_box_says_where_it_stands_when_it_asks(tmp_path, monkeypatch):
    text = f"release=edition-2026.12\nkind=edition\nline=current\ncommit={C1}\nuntil=2027-06-30\n"
    agent, ran = _agent_edition(tmp_path, monkeypatch, {"release": "edition-2026.12", "kind": "edition", "manifest": text})
    asked = []
    monkeypatch.setattr(agent, "post_json", lambda url, body, **k: asked.append(body) or {"message": {"release": "", "kind": "edition"}})
    agent.EDITION_STAMP.write_text(f"EDITION=edition-2026.09\nLINE=current\nUNTIL=2027-03-31\nCOMMIT={'a' * 40}\n")
    agent.upgrade({"PLATFORM": "iiab", "EDITION_BY_AGENT": "1", "FLEET_HUB_URL": "https://hub.example.test", "FLEET_BOX_ID": "box-004", "FLEET_AGENT_TOKEN": "t"})
    assert (asked[0]["have"], asked[0]["have_commit"]) == ("edition-2026.09", "a" * 40)


def test_a_commit_a_box_reports_is_never_handed_to_git_unless_it_is_one(scratch, fake, bench_less, monkeypatch, capsys, tmp_path):
    _edition(scratch, published=True)
    _head(scratch, current=THIS)
    seen = []
    monkeypatch.setattr(fake, "run_local", lambda argv: seen.append(argv) or (0, "", ""))
    _checked(commit=f"--output={tmp_path / 'precious'}")
    assert cli.main(["upgrade", "box-004", "--now"]) == 0
    assert "reports a commit that is not one" in capsys.readouterr().out
    assert not [a for a in seen if any("--output" in str(x) for x in a)]
    assert editions.changed_roles("--output=/x", C2) is None and not [a for a in seen if "--output=/x" in a]
    r = subprocess.run(["python3", str(config.EDITION_REACH), "/nonexistent", "--output=/tmp/x", C2], capture_output=True, text=True)
    assert r.returncode == 2 and "40 hex digits" in r.stderr


def test_the_copy_for_a_box_further_back_carries_what_every_edition_on_its_path_left(scratch, fake, bench_less, monkeypatch):
    _no_sleep(monkeypatch)
    _edition(scratch, eid="edition-2026.06", commit="a" * 40, extra="run=kolibri\nprevious=none\n", published=True)
    _edition(scratch, eid="edition-2026.09", commit="b" * 40, extra="run=calibre-web\nleft=nginx\nprevious=edition-2026.06\n", published=True)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=edition-2026.09\n", published=True)
    _head(scratch, current=THIS)
    _checked(edition="edition-2026.06", commit="a" * 40)
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    assert cli.main(["upgrade", "box-004", "--now"]) == 0
    copy = next(c for c in fake.calls if c[0] == "scp_to" and c[3] == "/root/edition.manifest.new")[2]
    sent = dict(ln.split("=", 1) for ln in Path(copy).read_text().splitlines() if "=" in ln and not ln.startswith("#"))
    assert sent["left"] == "nginx"                                               # left by edition-2026.09, which the box passes


def test_a_patch_must_reach_every_edition_published_after_it(scratch, fake, bench_less, monkeypatch):
    _edition(scratch, eid="edition-2026.09", commit="a" * 40, extra="run=kiwix\n", published=True)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=edition-2026.09\n", published=True)
    def git(argv):
        if "--contains" in argv:
            return 0, "  origin/edition/2026.09\n", ""
        if "--is-ancestor" in argv:
            return (1, "", "") if argv[-1] == C1 else (0, "", "")             # the patch is not in edition-2026.12
        return 0, "", ""
    monkeypatch.setattr(fake, "run_local", git)
    with pytest.raises(SystemExit, match="edition-2026.12 is published after edition-2026.09 and does not carry"):
        cli.main(["edition", "patch", "edition-2026.09", "--kind", "security", "--commit", "e" * 40, "--note", "a fix"])




def test_an_offline_box_on_no_edition_is_told_the_truth(scratch, fake, bench_less):
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    connectivity: public\n    canary_rank: 4", "    connectivity: offline\n    canary_rank: 4"))
    _edition(scratch, published=True)
    _head(scratch, current=THIS)
    inv = config.load_inventory()
    raw = checks.parse_probe(_probe_with()[1], [])
    r = checks.evaluate(next(b for b in inv["boxes"] if b["id"] == "box-004"), raw, inv, config.load_catalog())
    assert any("its agent takes an edition only when the box stands at that edition's tag or one of its patches" in x["message"] for x in r["findings"])



AGENT_C = {"PLATFORM": "iiab", "EDITION_BY_AGENT": "1", "FLEET_HUB_URL": "https://hub.example.test", "FLEET_BOX_ID": "box-004", "FLEET_AGENT_TOKEN": "t",
           "MAINTENANCE_WINDOW": ""}
E09 = f"release=edition-2026.09\nkind=edition\nline=current\ncommit={'a' * 40}\nuntil=2027-03-31\n"
E12 = f"release=edition-2026.12\nkind=edition\nline=current\ncommit={C1}\nuntil=2027-06-30\nprevious=edition-2026.09\n"


def test_a_box_the_hub_reaches_never_takes_an_edition_by_its_agent(tmp_path, monkeypatch, capsys):
    """The fleet site says who moves the box; its word wins over the configuration the deploy wrote."""
    agent, ran = _agent_edition(tmp_path, monkeypatch, {"release": "edition-2026.12", "kind": "edition", "manifest": E12, "moved_by": "hub"})
    assert agent.upgrade(AGENT_C) == 0
    assert ran == [] and "its agent takes no edition" in capsys.readouterr().out


def test_a_box_that_went_offline_is_moved_by_its_agent_without_a_new_deploy(tmp_path, monkeypatch, capsys):
    """Deployed while the hub reached it (EDITION_BY_AGENT empty), then marked offline: the site's word moves it."""
    text = f"release=edition-2026.12\nkind=edition\nline=current\ncommit={C1}\nuntil=2027-06-30\n"
    agent, ran = _agent_edition(tmp_path, monkeypatch, {"release": "edition-2026.12", "kind": "edition", "manifest": text, "moved_by": "agent"})
    agent.upgrade({**AGENT_C, "EDITION_BY_AGENT": ""})
    assert ran, capsys.readouterr().out


def test_a_site_that_does_not_say_who_moves_the_box_leaves_it_to_the_deploys_word(tmp_path, monkeypatch, capsys):
    agent, ran = _agent_edition(tmp_path, monkeypatch, {"release": "edition-2026.12", "kind": "edition", "manifest": E12})
    assert agent.upgrade({**AGENT_C, "EDITION_BY_AGENT": ""}) == 0
    assert ran == [] and "its agent takes no edition" in capsys.readouterr().out




def test_a_box_with_a_move_stopped_half_way_is_never_planned(scratch, fake, bench_less):
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=none\n", published=True)
    _checked(edition="edition-2027.03", commit=C1, edition_moving="1")                    # its stamp already names where it was going
    sent, why = editions.plan_move(next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-004"), config.load_inventory(), "edition-2026.12")
    assert sent is None and "a move stopped half way on it: fleet rollback box-004" in why




def test_a_box_on_no_edition_says_where_its_checkout_stands(tmp_path, monkeypatch):
    agent, ran = _agent_edition(tmp_path, monkeypatch, {})
    sent = []
    monkeypatch.setattr(agent, "post_json", lambda url, body: sent.append(body) or {"message": {}})
    monkeypatch.setattr(agent, "checkout_commit", lambda: "c" * 40)
    agent.upgrade(AGENT_C)
    assert sent[-1]["have"] == "" and sent[-1]["have_commit"] == "c" * 40
    agent.EDITION_STAMP.write_text(f"EDITION=edition-2026.09\nLINE=current\nUNTIL=2027-03-31\nCOMMIT={'a' * 40}\n")
    agent.upgrade(AGENT_C)
    assert sent[-1]["have"] == "edition-2026.09" and sent[-1]["have_commit"] == "a" * 40           # on an edition: its stamp's commit


def _paused(agent, pause="0123456789ab"):
    agent.EDITION_STAMP.with_name("fleet-edition.hold").write_text((f"ID={pause}\n" if pause else "") + "SINCE=2026-12-05T00:00:00Z\n")


def _pause_file(agent):
    return agent.EDITION_STAMP.with_name("fleet-edition.hold")


def test_a_paused_box_takes_nothing_whatever_its_line_publishes_until_its_own_pause_is_resumed(tmp_path, monkeypatch, capsys):
    answer = {"release": "edition-2026.12", "kind": "edition", "manifest": E12, "head": "edition-2026.12", "head_commit": C1, "resume": ""}
    agent, ran = _agent_edition(tmp_path, monkeypatch, answer)
    monkeypatch.setattr(agent, "sh", lambda cmd: "EDITION-OK: moved")
    agent.EDITION_STAMP.write_text(f"EDITION=edition-2026.09\nLINE=current\nUNTIL=2027-03-31\nCOMMIT={'a' * 40}\n")
    _paused(agent)
    assert agent.upgrade(AGENT_C) == 0 and ran == [] and "fleet edition resume box-004" in capsys.readouterr().out
    answer.update(head="edition-2027.03", head_commit="d" * 40)                                  # the line publishes: still paused
    assert agent.upgrade(AGENT_C) == 0 and ran == []
    answer.update(resume="ffffffffffff")                                                      # a word given for another pause
    assert agent.upgrade(AGENT_C) == 0 and ran == [] and _pause_file(agent).exists()
    answer.update(resume="0123456789ab")                                                      # its own
    assert agent.upgrade(AGENT_C) == 0 and len(ran) == 1 and not _pause_file(agent).exists()
    assert "resumed from the hub (pause 0123456789ab)" in capsys.readouterr().out


def test_a_later_pause_is_not_lifted_by_the_word_given_for_an_earlier_one(tmp_path, monkeypatch):
    answer = {"release": "edition-2026.12", "kind": "edition", "manifest": E12, "head": "edition-2026.12", "head_commit": C1, "resume": "0123456789ab"}
    agent, ran = _agent_edition(tmp_path, monkeypatch, answer)
    agent.EDITION_STAMP.write_text(f"EDITION=edition-2026.09\nLINE=current\nUNTIL=2027-03-31\nCOMMIT={'a' * 40}\n")
    _paused(agent, "abcdefabcdef")                                                            # moved back again after the first resume
    assert agent.upgrade(AGENT_C) == 0 and ran == [] and _pause_file(agent).exists()




def test_fleet_agent_resume_lifts_the_pause_on_the_box(tmp_path, monkeypatch, capsys):
    agent, ran = _agent_edition(tmp_path, monkeypatch, {})
    assert agent.resume_editions() == 0 and "no pause on this box" in capsys.readouterr().out
    _paused(agent)
    assert agent.resume_editions() == 0 and not _pause_file(agent).exists()


def test_a_paused_box_with_a_move_stopped_half_way_says_the_move_first(tmp_path, monkeypatch, capsys):
    agent, ran = _agent_edition(tmp_path, monkeypatch, {"release": "edition-2026.12", "kind": "edition", "manifest": E12, "resume": "0123456789ab"})
    agent.EDITION_STAMP.write_text(f"EDITION=edition-2026.09\nLINE=current\nUNTIL=2027-03-31\nCOMMIT={'a' * 40}\n")
    _paused(agent)
    agent.EDITION_STAMP.with_name("fleet-edition.moving").write_text("DIRECTION=forward\n")
    assert agent.upgrade(AGENT_C) == 1 and ran == [] and "a move stopped half way" in capsys.readouterr().out
    assert _pause_file(agent).exists()                                                        # untouched while the move stands


def test_the_check_warns_of_a_paused_offline_box_with_the_command(scratch, fake, bench_less):
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    connectivity: public\n    canary_rank: 4", "    connectivity: offline\n    canary_rank: 4"))
    _edition(scratch, eid="edition-2026.09", commit="a" * 40, published=True)
    _edition(scratch, commit=C1, extra="previous=edition-2026.09\n", published=True)
    _head(scratch, current=THIS)
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    for have in ("edition-2026.09", ""):
        raw = checks.parse_probe(_probe_with(iiab_edition=have, edition_commit="a" * 40 if have else "", edition_hold="0123456789ab")[1], [])
        found = [x for x in checks.evaluate(box, raw, inv, config.load_catalog())["findings"] if x["code"] == "edition"]
        assert [x["level"] for x in found] == ["WARN"] and "paused (pause 0123456789ab)" in found[0]["message"]
        assert "fleet edition resume box-004" in found[0]["message"]


def test_fleet_edition_resume_sends_the_pause_id_of_an_offline_box_through_the_fleet_site(scratch, fake, bench_less, monkeypatch):
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    connectivity: public\n    canary_rank: 4", "    connectivity: offline\n    canary_rank: 4"))
    import fleet_tool.site as site
    pushed = []
    monkeypatch.setattr(site, "push", lambda inv, quiet=False: pushed.append(next(b for b in inv["boxes"] if b["id"] == "box-004").get("edition_resume")) or 0)
    with pytest.raises(SystemExit, match="reports no pause"):
        cli.main(["edition", "resume", "box-004"])
    _checked(edition="edition-2026.09", commit="a" * 40, edition_hold="0123456789ab")
    assert cli.main(["edition", "resume", "box-004"]) == 0 and pushed == ["0123456789ab"]
    assert "edition_resume: 0123456789ab" in (scratch / "fleet.yml").read_text()
    _checked(edition="edition-2026.09", commit="a" * 40, edition_hold="--x")
    with pytest.raises(SystemExit, match="not one"):
        cli.main(["edition", "resume", "box-004"])




def test_a_pause_without_an_id_or_without_a_site_that_carries_resumes_is_lifted_on_the_box_only(tmp_path, monkeypatch, capsys):
    answer = {"release": "edition-2026.12", "kind": "edition", "manifest": E12, "resume": "held"}
    agent, ran = _agent_edition(tmp_path, monkeypatch, answer)
    agent.EDITION_STAMP.write_text(f"EDITION=edition-2026.09\nLINE=current\nUNTIL=2027-03-31\nCOMMIT={'a' * 40}\n")
    _paused(agent, "")
    assert agent.upgrade(AGENT_C) == 0 and ran == [] and "pause without an ID: fleet-agent resume on the box" in capsys.readouterr().out
    _paused(agent)
    answer.pop("resume")                                                                     # a fleet site that predates resumes
    assert agent.upgrade(AGENT_C) == 0 and ran == [] and "carries no resume yet: fleet-agent resume on the box" in capsys.readouterr().out


def test_the_agent_tells_a_move_under_way_from_one_that_stopped(tmp_path, monkeypatch, capsys):
    import fcntl
    agent, ran = _agent_edition(tmp_path, monkeypatch, {"release": "edition-2026.12", "kind": "edition", "manifest": E12})
    monkeypatch.setattr(agent, "RELEASE_LOCK", tmp_path / "release.lock")
    agent.EDITION_STAMP.with_name("fleet-edition.moving").write_text("DIRECTION=forward\n")
    with open(tmp_path / "release.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)                                                       # a move holds the lock
        assert agent.upgrade(AGENT_C) == 0 and "a move is under way" in capsys.readouterr().out
    assert agent.upgrade(AGENT_C) == 1 and "a move stopped half way" in capsys.readouterr().out




def test_fleet_edition_resume_reads_the_boxs_newest_report_and_never_names_held(scratch, fake, bench_less, monkeypatch):
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    connectivity: public\n    canary_rank: 4", "    connectivity: offline\n    canary_rank: 4"))
    import fleet_tool.site as site
    monkeypatch.setattr(site, "push", lambda inv, quiet=False: 0)
    _checked(edition="edition-2026.09", commit="a" * 40, edition_hold="aaaaaaaaaaaa")             # the hub's last check: an older pause
    monkeypatch.setattr(site, "latest_report", lambda box: {"checked_at": "x", "raw": {"edition_hold": "bbbbbbbbbbbb"}})
    assert cli.main(["edition", "resume", "box-004"]) == 0
    assert "edition_resume: bbbbbbbbbbbb" in (scratch / "fleet.yml").read_text()
    monkeypatch.setattr(site, "latest_report", lambda box: {"checked_at": "x", "raw": {"edition_hold": "held"}})
    with pytest.raises(SystemExit, match="pause without an ID"):
        cli.main(["edition", "resume", "box-004"])


def test_the_check_on_a_paused_box_still_says_its_end_and_where_it_can_go(scratch, fake, bench_less):
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    connectivity: public\n    canary_rank: 4", "    connectivity: offline\n    canary_rank: 4"))
    _edition(scratch, eid="edition-2026.03", commit="a" * 40, extra="until=2026-09-30\n", published=True)
    _head(scratch, current=THIS)
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    raw = checks.parse_probe(_probe_with(iiab_edition="edition-2026.03", edition_commit="a" * 40, edition_until="2026-09-30", edition_hold="0123456789ab")[1], [])
    msgs = [x["message"] for x in checks.evaluate(box, raw, inv, config.load_catalog())["findings"] if x["code"] == "edition"]
    assert any("paused" in m for m in msgs) and any("stopped being patched on 2026-09-30" in m for m in msgs)
    raw = checks.parse_probe(_probe_with(iiab_commit="e" * 40, edition_hold="0123456789ab")[1], [])        # on no edition, at no edition's commit
    msgs = [x["message"] for x in checks.evaluate(box, raw, inv, config.load_catalog())["findings"] if x["code"] == "edition"]
    assert any("at a commit no edition carries" in m for m in msgs)


def test_the_rollout_says_a_paused_offline_box_waits_for_its_resume(scratch, fake, bench_less, monkeypatch, capsys):
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    connectivity: public\n    canary_rank: 4", "    connectivity: offline\n    canary_rank: 4"))
    _no_sleep(monkeypatch)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=none\n", published=True)
    _head(scratch, current=THIS)
    _checked(edition="", commit=C1, edition_hold="0123456789ab")
    cli.main(["upgrade", "box-004", "--now"])
    out = capsys.readouterr().out
    assert "box-004: paused (pause 0123456789ab): fleet edition resume box-004" in out and "the editions' rollout stops here" in out




def test_the_check_says_a_checkout_moved_by_hand_since_its_last_move(scratch, fake, bench_less):
    _edition(scratch, commit=C1, published=True)
    _head(scratch, current=THIS)
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    raw = checks.parse_probe(_probe_with(iiab_edition=THIS, edition_commit=C1, iiab_commit="e" * 40)[1], [])
    msgs = [x["message"] for x in checks.evaluate(box, raw, inv, config.load_catalog())["findings"] if x["code"] == "edition"]
    assert any("has moved by hand since its last move" in m and "remove /etc/iiab/fleet-edition" in m for m in msgs)


def test_the_agent_reads_the_moves_verdict_from_its_log_not_from_the_units_exit(tmp_path, monkeypatch, capsys):
    agent, ran = _agent_edition(tmp_path, monkeypatch, {"release": "edition-2026.12", "kind": "edition", "manifest": E12})   # systemd-run answers 0
    monkeypatch.setattr(agent, "sh", lambda cmd: "EDITION-FAILED: role kiwix failed under edition-2026.12")
    assert agent.upgrade(AGENT_C) == 1 and len(ran) == 1
    monkeypatch.setattr(agent, "sh", lambda cmd: "EDITION-AHEAD: this box runs edition-2027.03")
    assert agent.upgrade(AGENT_C) == 0 and "this box is past it" in capsys.readouterr().out


def test_a_paused_box_the_hub_reaches_is_moved_no_further_before_its_resume_and_then_past_that_pause_only(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _edition(scratch, eid="edition-2026.09", commit="a" * 40, published=True)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=edition-2026.09\n", published=True)
    _head(scratch, current=THIS)
    _checked(edition="edition-2026.09", commit="a" * 40, edition_hold="0123456789ab")
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    sent, why = editions.plan_move(box, inv, THIS)
    assert sent is None and "paused (pause 0123456789ab): fleet edition resume box-004" in why
    raw = checks.parse_probe(_probe_with(iiab_edition="edition-2026.09", edition_commit="a" * 40, edition_hold="0123456789ab")[1], [])
    found = [x for x in checks.evaluate(box, raw, inv, config.load_catalog())["findings"] if x["code"] == "edition"]
    assert found[0]["level"] == "WARN" and "then fleet upgrade box-004" in found[0]["message"]
    fake.hosts["school.example.test"]["run"]["fleet-edition.hold ]; then id="] = (0, "pause=abcdefabcdef\n")   # on the box now: a later pause
    assert cli.main(["edition", "resume", "box-004"]) == 0
    assert not [c for c in fake.calls if c[0] == "run_on" and "rm -f /etc/iiab/fleet-edition.hold" in c[2]]   # the move removes it
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    assert box["edition_resume"] == "abcdefabcdef"                                           # the pause read now, not the check's
    _checked(edition="edition-2026.09", commit="a" * 40, edition_hold="abcdefabcdef")
    found = [x for x in checks.evaluate(box, dict(raw, edition_hold="abcdefabcdef"), inv, config.load_catalog())["findings"] if x["code"] == "edition"]
    assert [x["level"] for x in found] == ["INFO"] and "is resumed" in found[0]["message"]
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    assert cli.main(["upgrade", "box-004", "--now"]) == 0
    started = [c[2] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2] and "MODE=upgrade" in c[2]]
    assert started and "--setenv=RESUME=abcdefabcdef" in started[0]                         # the move carries the word


def test_fleet_edition_resume_on_a_box_the_hub_reaches_refuses_a_pause_without_an_id(scratch, fake, bench_less):
    fake.hosts["school.example.test"]["run"]["fleet-edition.hold ]; then id="] = (0, "pause=held\n")
    with pytest.raises(SystemExit, match="pause without an ID"):
        cli.main(["edition", "resume", "box-004"])
    fake.hosts["school.example.test"]["run"]["fleet-edition.hold ]; then id="] = (0, "pause=\n")
    with pytest.raises(SystemExit, match="has no pause"):
        cli.main(["edition", "resume", "box-004"])
    fake.hosts["school.example.test"]["run"]["fleet-edition.hold ]; then id="] = (0, "pause=--x;rm\n")
    with pytest.raises(SystemExit, match="not one"):
        cli.main(["edition", "resume", "box-004"])


def test_a_paused_canary_stops_the_editions_rollout(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=none\n", published=True)
    _head(scratch, current=THIS)
    _checked(edition="", commit="0" * 40, edition_hold="0123456789ab")
    rc = cli.main(["upgrade", "box-004", "--now"])
    out = capsys.readouterr().out
    assert rc != 0 and "box-004: paused (pause 0123456789ab)" in out and "the editions' rollout stops here" in out   # stopped, not waiting
    assert not [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "systemd-run" in c[2]]


def test_lists_changed_after_the_rehearsal_are_not_published_and_a_patch_carries_a_new_commit(scratch, fake, bench_less, monkeypatch):
    _edition(scratch, extra=f"run=kiwix\nrehearsed.current=box-004 none - {TODAY} ok {C1}\n")
    _prove(scratch)
    editions._set_keys(THIS, {"run": "kiwix mysql"})                                         # a list changed after the rehearsal
    with pytest.raises(SystemExit, match="changed after its rehearsal"):
        cli.main(["edition", "publish", THIS])
    _edition(scratch, eid="edition-2026.09", commit="a" * 40, published=True)
    monkeypatch.setattr(fake, "run_local", lambda argv: (0, "  origin/edition/2026.09\n", "") if "--contains" in argv else (0, "", ""))
    with pytest.raises(SystemExit, match="a patch carries a new commit"):
        cli.main(["edition", "patch", "edition-2026.09", "--kind", "security", "--commit", "a" * 40, "--run", "mysql", "--note", "lists only"])


def test_a_rehearsal_never_starts_on_a_paused_box(scratch, fake, bench_less, monkeypatch):
    _edition(scratch)
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("  - id: box-004\n", "  - id: box-004\n", 1).replace(
        BENCH_LESS_OWNER, BENCH_LESS_OWNER.replace("owner: customer", "owner: self"), 1))
    fake.hosts["school.example.test"]["run"]["targets="] = _probe_with(iiab_commit="0" * 40, edition_hold="0123456789ab")
    with pytest.raises(SystemExit, match="paused \\(pause 0123456789ab\\): fleet edition resume box-004 once a person has looked, then rehearse"):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])


def test_each_move_of_the_agent_writes_a_log_of_its_own(tmp_path, monkeypatch):
    agent, ran = _agent_edition(tmp_path, monkeypatch, {"release": "edition-2026.12", "kind": "edition", "manifest": E12})
    read = []
    monkeypatch.setattr(agent, "sh", lambda cmd: read.append(cmd) or "EDITION-FAILED: x")
    agent.upgrade(AGENT_C)
    (argv, _), = ran
    log = next(a[len("--setenv=LOG="):] for a in argv if a.startswith("--setenv=LOG="))
    assert f"-{os.getpid()}.log" in log and read == [f"tail -n 1 {log}"]                    # the verdict read from that run's log only


def _second_box(scratch, fake, connectivity="public", rank=5):
    from conftest import BENCH_LESS_BOX, IIAB_PROBE
    text = BENCH_LESS_BOX.replace("box-004", "box-005").replace("alias: school", "alias: school2").replace("school.example.test", "school2.example.test") \
        .replace("canary_rank: 4", f"canary_rank: {rank}").replace("connectivity: public", f"connectivity: {connectivity}")
    (scratch / "fleet.yml").write_text((scratch / "fleet.yml").read_text() + text)
    fake.hosts["school2.example.test"] = {"run": {"targets=": IIAB_PROBE}, "http": {"https://school2.example.test/kiwix/": "200"}, "tls": 90}


def test_a_practice_box_resumed_by_name_is_rehearsed_past_that_pause(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _our_own(scratch)
    _edition(scratch)                                                                       # the first edition: no head yet
    run = fake.hosts["school.example.test"]["run"]
    run["targets="] = _probe_with(iiab_commit="0" * 40, edition_hold="0123456789ab")        # paused by a first rehearsal that failed
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    with pytest.raises(SystemExit, match="fleet edition resume box-004 once a person has looked, then rehearse"):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    run["fleet-edition.hold ]; then id="] = (0, "pause=0123456789ab\n")
    assert cli.main(["edition", "resume", "box-004"]) == 0                                   # as told
    run["fleet-edition.hold 2>/dev/null"] = (0, "abcdefabcdef\n")                          # the pause its own way back writes
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 0
    modes = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "systemd-run" in c[2]]
    assert ["RESUME=0123456789ab" in m for m in modes] == [True, True, False, False] and "RESUME=abcdefabcdef" in modes[3]


def test_a_paused_offline_box_stops_the_editions_rollout_and_its_offline_followers_are_told_the_truth(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    connectivity: public\n    canary_rank: 4", "    connectivity: offline\n    canary_rank: 4"))
    _second_box(scratch, fake, rank=5)                                                       # reachable, after it
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=none\n", published=True)
    _head(scratch, current=THIS)
    _checked(box="box-004", edition="", commit=C1, edition_hold="0123456789ab")
    _checked(box="box-005")
    rc = cli.main(["upgrade", "box-004", "box-005", "--now"])
    out = capsys.readouterr().out
    assert rc != 0 and "box-004: paused (pause 0123456789ab)" in out and "the editions' rollout stops here" in out
    assert not [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-005" and "MODE=upgrade" in c[2]]
    p.write_text(p.read_text().replace("    connectivity: public\n    canary_rank: 5", "    connectivity: offline\n    canary_rank: 5"))
    cli.main(["upgrade", "box-004", "box-005", "--now"])
    assert "box-005: offline box: its agent follows its line's head by itself, and the stop at box-004 does not hold it" in capsys.readouterr().out


def test_a_paused_canary_outside_its_window_or_frozen_still_stops_the_editions_rollout(scratch, fake, bench_less, monkeypatch, capsys):
    import fleet_tool.upgrade as up
    _no_sleep(monkeypatch)
    _second_box(scratch, fake, rank=5)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=none\n", published=True)
    _head(scratch, current=THIS)
    _checked(box="box-004", edition="", commit="0" * 40, edition_hold="0123456789ab")      # the canary failed its move and is paused
    _checked(box="box-005")
    _script_bench_run(fake, "school2.example.test", "edition-run", "EDITION-OK: moved")
    monkeypatch.setattr(up, "in_window", lambda b: b["id"] != "box-004")                     # the nightly rollout, outside the canary's window
    rc = cli.main(["upgrade", "box-004", "box-005"])
    out = capsys.readouterr().out
    assert rc != 0 and "box-004: paused" in out and not [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-005" and "MODE=upgrade" in c[2]]


def test_lists_changed_while_a_rehearsal_runs_are_not_proved_by_it(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _our_own(scratch)
    _edition(scratch, extra="run=kiwix\n")
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    real = editions.run_edition
    def run_edition(box, eid, mode, manifest=None, resume=None, said=None):
        if mode == "rollback":
            editions._set_keys(THIS, {"run": "kiwix mysql"})                                # a patch of the lists while it runs
        return real(box, eid, mode, manifest, resume)
    monkeypatch.setattr(editions, "run_edition", run_edition)
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 0
    with pytest.raises(SystemExit, match="changed after its rehearsal"):
        cli.main(["edition", "publish", THIS])


def test_a_long_rehearsal_proves_the_jump_it_sent_not_one_patched_while_it_ran(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _our_own(scratch)
    old = (dt.date.today() - dt.timedelta(days=100)).isoformat()
    _edition(scratch, eid="edition-2025.06", commit="a" * 40, line="long", extra="published=2025-06-10 current\nprevious=none\nrun.long=\nreinstall.long=\nprevious.long=none\n")
    _edition(scratch, eid="edition-2026.06", commit="b" * 40, extra="run=kolibri\npublished=2026-06-10 current\nprevious=edition-2025.06\n")
    _edition(scratch, eid="edition-2026.09", captured=f"{old}T00:00:00Z", commit=C1, extra=f"run=kiwix\npublished={old} current\nprevious=edition-2026.06\n")
    _head(scratch, current="edition-2026.09", long="edition-2025.06")
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_edition="edition-2025.06", edition_commit="a" * 40, iiab_commit="a" * 40)
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    real = editions.run_edition
    def run_edition(box, eid, mode, manifest=None, resume=None, said=None):
        if mode == "rollback":
            editions._set_keys("edition-2026.06", {"run": "kolibri mysql"})                  # an edition the jump passes over, patched while it runs
        return real(box, eid, mode, manifest, resume)
    monkeypatch.setattr(editions, "run_edition", run_edition)
    assert cli.main(["edition", "rehearse", "edition-2026.09", "--for", "long", "--on", "box-004", "--now"]) == 0
    with pytest.raises(SystemExit, match="changed after its rehearsal"):
        cli.main(["edition", "promote", "edition-2026.09"])


def test_fleet_agent_pause_writes_a_pause_with_its_own_id_and_resume_lifts_it(tmp_path, monkeypatch, capsys):
    agent, ran = _agent_edition(tmp_path, monkeypatch, {"release": "edition-2026.12", "kind": "edition", "manifest": E12, "resume": ""})
    assert agent.pause_editions() == 0
    hold = dict(ln.split("=", 1) for ln in _pause_file(agent).read_text().splitlines())
    assert re.fullmatch(r"[0-9a-f]{12}", hold["ID"]) and hold["WHY"] == "paused by hand"
    assert agent.pause_editions() == 0 and "paused already" in capsys.readouterr().out.splitlines()[-1]
    assert agent.upgrade(AGENT_C) == 0 and ran == []                                          # its agent takes nothing
    assert agent.resume_editions() == 0 and not _pause_file(agent).exists()


def test_a_box_following_the_long_line_before_its_first_promotion_takes_its_editions_security_patch(scratch, fake, bench_less, monkeypatch, capsys):
    """No long edition published yet: the box's own edition's newest patch still reaches it (D-009), and the
    check says it is behind it."""
    _no_sleep(monkeypatch)
    _edition(scratch, commit=C1, extra=f"run=kiwix\npublished={TODAY} current\nprevious=none\npatch.1={C2} {TODAY} security a fix\n")
    _head(scratch, current=THIS)
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    platform: iiab\n", "    platform: iiab\n    edition_line: long\n"))
    _checked(edition=THIS, commit=C1, edition_commit=C1)
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    cli.main(["upgrade", "box-004", "--now"])
    out = capsys.readouterr().out
    started = [c for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "MODE=upgrade" in c[2]]
    assert started and "no edition published on its long line yet" not in out, out
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    raw = checks.parse_probe(_probe_with(iiab_edition=THIS, edition_commit=C1, iiab_commit=C1)[1], [])
    found = [x for x in checks.evaluate(box, raw, inv, config.load_catalog())["findings"] if x["code"] == "edition"]
    assert any("where nothing is published yet, without its own edition's newest patch" in str(x) for x in found), found


def test_a_rehearsal_refuses_a_practice_box_whose_checkout_was_moved_by_hand(scratch, fake, bench_less, monkeypatch, capsys):
    """Its stamp names the head at C1, its checkout stands elsewhere: a rehearsal would start from there and
    prove nothing about the boxes on the head."""
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _our_own(scratch)
    _edition(scratch, eid="edition-2026.09", commit=C1, extra=f"published={TODAY} current\nprevious=none\nrun=\n")
    _head(scratch, current="edition-2026.09")
    _edition(scratch, commit="f" * 40, extra="run=\nleft=\n")
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_edition="edition-2026.09", edition_line="current", edition_until="2027-03-31", edition_commit=C1, iiab_commit="e" * 40)
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    with pytest.raises(SystemExit, match="moved by hand since its last move"):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    assert "rehearsed.current" not in releases.read_manifest(THIS)


def test_the_lines_first_edition_refuses_a_role_that_never_writes_to_the_state_file(scratch, fake, bench_less, monkeypatch):
    """No head on the line, so no change to read: the roles the cut names are judged all the same."""
    _catalog_with_rows(scratch)
    fake.hosts["school.example.test"]["run"]["echo dirty=yes"] = CUT_READ
    monkeypatch.setattr(fake, "run_local", lambda argv: (1, "", "") if argv[3:5] == ["grep", "-q"] and argv[-1] == "roles/hardening/" else (0, "", ""))
    with pytest.raises(SystemExit, match="hardening writes no installed line"):
        cli.main(["edition", "cut", THIS, "--from", "box-004", "--run", "hardening"])


def test_a_cut_whose_commit_the_hub_cannot_read_after_fetching_stops_before_judging_its_roles(scratch, fake, bench_less, monkeypatch):
    _catalog_with_rows(scratch)
    fake.hosts["school.example.test"]["run"]["echo dirty=yes"] = CUT_READ
    seen = []
    def run_local(argv):
        seen.append(argv[3] if len(argv) > 3 else "")
        return (128, "", "") if argv[3:5] == ["cat-file", "-e"] and argv[-1].endswith("^{commit}") else (0, "", "")
    monkeypatch.setattr(fake, "run_local", run_local)
    with pytest.raises(SystemExit, match="cannot be read in the hub's checkout"):
        cli.main(["edition", "cut", THIS, "--from", "box-004", "--run", "hardening"])
    assert "fetch" in seen                                                       # fetched first


def _records_nothing(fake, monkeypatch, roles, reach="", contains=False):
    """The hub's checkout answers: the named `roles` write no installed line; edition-reach.py answers `reach`."""
    def run_local(argv):
        if "--contains" in argv:
            return 0, "  origin/edition/x\n", ""
        if "edition-reach.py" in " ".join(argv):
            return 0, reach, ""
        if argv[3:5] == ["grep", "-q"]:
            return (1, "", "") if argv[-1].strip("/").split("/")[-1] in roles else (0, "", "")
        return 0, "", ""
    monkeypatch.setattr(fake, "run_local", run_local)


def test_a_patch_after_which_a_role_named_plainly_records_nothing_is_refused(scratch, fake, bench_less, monkeypatch):
    """social-code was named at the cut; the patch moves its record out of its own files: named, it would run nowhere,
    so the patch stops until the role records itself again or is left."""
    _edition(scratch, extra="run=social-code\n")
    _records_nothing(fake, monkeypatch, {"social-code"}, reach="social-code\n")
    with pytest.raises(SystemExit, match="social-code writes no installed line"):
        cli.main(["edition", "patch", THIS, "--kind", "security", "--commit", C2, "--note", "a fix"])


def test_a_cut_naming_plainly_a_role_that_records_nothing_is_refused_though_it_did_not_change(scratch, fake, bench_less, monkeypatch):
    _catalog_with_rows(scratch)
    _edition(scratch, eid="edition-2026.09", commit=C2, extra=f"published={TODAY} current\n")
    _head(scratch, current="edition-2026.09")
    fake.hosts["school.example.test"]["run"]["echo dirty=yes"] = CUT_READ
    _records_nothing(fake, monkeypatch, {"uv"}, reach="kiwix\n")
    with pytest.raises(SystemExit, match="uv writes no installed line"):
        cli.main(["edition", "cut", THIS, "--from", "box-004", "--run", "kiwix", "uv"])






def test_the_release_notes_never_call_a_stage_a_reached_role(scratch, monkeypatch):
    _edition(scratch, eid="edition-2026.09", commit=C1, extra=f"published={TODAY} current\n")
    _edition(scratch, commit=C2, extra="previous=edition-2026.09\n")
    monkeypatch.setattr(editions, "changed_roles", lambda since, until: ["3-base-server", "kiwix"])
    notes = editions._notes(THIS, releases.read_manifest(THIS), "edition-2026.09")
    assert "the change reaches the roles kiwix (the stages 3-base-server changed too: a move runs none)" in notes, notes




def test_promote_writes_the_long_jump_its_rehearsal_proved(scratch, fake, bench_less, monkeypatch):
    """The long jump: every current edition's roles since the long head, each once, as the long rehearsal proved them."""
    _edition(scratch, eid="edition-2025.06", commit="a" * 40, line="long", extra="published=2025-06-10 current\n")
    old = (dt.date.today() - dt.timedelta(days=100)).isoformat()
    _edition(scratch, eid="edition-2026.06", commit="b" * 40, extra=f"run=uv kiwix\npublished={old} current\n")
    _edition(scratch, captured=f"{old}T00:00:00Z", commit=C1, extra=f"run=uv\npublished={old} current\n")
    _head(scratch, current=THIS, long="edition-2025.06")
    monkeypatch.setattr(editions, "proved_for", lambda m, line, prev: None)
    assert cli.main(["edition", "promote", THIS]) == 0
    m = releases.read_manifest(THIS)
    assert m["run.long"].split() == ["uv", "kiwix"] and m["reinstall.long"] == "", m["run.long"]




def test_a_role_the_commit_does_not_carry_is_refused(scratch, fake, bench_less, monkeypatch):
    _edition(scratch, extra="run=kiwix\n")
    monkeypatch.setattr(fake, "run_local", lambda argv: (0, "  origin/edition/x\n", "") if "--contains" in argv
                        else (0, "kiwix\n", "") if "edition-reach.py" in " ".join(argv)
                        else (128, "", "") if argv[3:5] == ["cat-file", "-e"] and argv[-1].endswith(":roles/osm-vector-maps/tasks") else (0, "", ""))
    with pytest.raises(SystemExit, match="osm-vector-maps: not in"):
        cli.main(["edition", "patch", THIS, "--kind", "security", "--commit", C2, "--note", "x", "--run", "osm-vector-maps"])


def test_the_check_warns_of_hardening_applied_without_its_record(scratch, fake, bench_less):
    """A box that applied hardening before the role recorded itself: an edition's hardening fix would skip it, so the
    check says which command writes the record."""
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    raw = checks.parse_probe(_probe_with(iiab_edition=THIS, edition_commit=C1, iiab_commit=C1, hardening="unrecorded")[1], [])
    found = [x for x in checks.evaluate(box, raw, inv, config.load_catalog())["findings"] if x["code"] == "edition"]
    assert any("hardening is applied but its state file does not record it" in str(x) and "fleet runrole box-004 hardening" in str(x) for x in found), found
    raw = checks.parse_probe(_probe_with(iiab_edition=THIS, edition_commit=C1, iiab_commit=C1, hardening="recorded")[1], [])
    assert not [x for x in checks.evaluate(box, raw, inv, config.load_catalog())["findings"] if "hardening" in str(x)]


def test_the_hardening_advice_fits_where_the_box_stands(scratch, fake, bench_less, monkeypatch):
    """At a commit whose hardening does not write the line, or on no edition, the box takes an edition first (a role
    run on master would move it past the edition); during a move, no advice at all."""
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    def edition_findings(**kv):
        raw = checks.parse_probe(_probe_with(**kv)[1], [])
        return [str(x) for x in checks.evaluate(box, raw, inv, config.load_catalog())["findings"] if x["code"] == "edition"]
    monkeypatch.setattr(fake, "run_local", lambda argv: (1, "", "") if argv[3:5] == ["grep", "-q"] else (0, "", ""))   # an older hardening
    older = edition_findings(iiab_edition=THIS, edition_commit=C1, iiab_commit=C1, hardening="unrecorded")
    assert any("once it stands on an edition whose hardening writes the line (fleet upgrade box-004" in x and "fleet runrole box-004 hardening" in x
               for x in older), older
    monkeypatch.setattr(fake, "run_local", lambda argv: (0, "", ""))
    nowhere = edition_findings(iiab_edition="", iiab_commit=C1, hardening="unrecorded")
    assert any("once it stands on an edition" in x for x in nowhere), nowhere
    moving = edition_findings(iiab_edition=THIS, edition_commit=C1, iiab_commit=C1, edition_moving="1", hardening="unrecorded")
    assert not [x for x in moving if "hardening" in x], moving


def test_runrole_waits_for_a_move_between_editions(scratch, fake, bench_less, capsys):
    fake.hosts["school.example.test"]["run"]["fleet-edition.moving"] = (0, "moving\n")
    with pytest.raises(SystemExit, match="a move between editions is under way or stopped half way"):
        cli.main(["runrole", "box-004", "hardening"])


def test_apps_sets_no_switch_on_a_box_whose_move_is_under_way(scratch, fake, bench_less):
    """Mid-move, fleet apps changes nothing: the move would run its roles with the new setting."""
    cat = scratch / "catalog.yml"                                                # library switched through the box's own vars
    cat.write_text(cat.read_text().replace("  library:\n    kind: box\n", "  library:\n    kind: box\n    role: kiwix\n"
                                          "    switches: {kiwix_install: true, kiwix_enabled: true}\n"))
    fake.hosts["school.example.test"]["run"]["fleet-edition.moving"] = (0, "moving\n")
    with pytest.raises(SystemExit, match="nothing was changed"):
        cli.main(["apps", "box-004", "disable", "library"])
    assert not [c for c in fake.calls if c[0] == "run_on" and "local_vars.yml" in c[2]]


def test_a_refused_lock_is_said_where_the_hub_reads_and_never_blamed_for_a_role_failure(scratch, fake, capsys, monkeypatch):
    from fleet_tool import upgrade
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    run = fake.hosts["shop.example.test"]["run"]
    run["git fetch -q origin master"] = (0, "IIAB-OK abc1234")
    run["systemd-run"] = (0, "")
    run["wc -l <"] = (0, "2\ninactive")
    run["sed -n '1,2p'"] = (0, "PLAY RECAP\nfailed=0 unreachable=0")
    run["tail -n 25"] = (0, "ok=3 changed=0 unreachable=0 failed=0")
    assert cli.main(["runrole", "shop", "wuzapi"]) == 0
    started = next(c[2] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2])
    assert "flock -n -E 75 /run/lock/bench-release.lock" in started and "[ $rc -ne 75 ] ||" in started and "fleet-runrole-wuzapi-" in started, started


def test_the_hardening_advice_to_an_offline_box_on_no_edition_and_to_a_checkout_moved_by_hand(scratch, fake, bench_less, monkeypatch):
    inv = config.load_inventory()
    box = dict(next(b for b in inv["boxes"] if b["id"] == "box-004"))
    monkeypatch.setattr(fake, "run_local", lambda argv: (0, "", ""))
    offline = dict(box, mode="push")
    said = editions.hardening_advice(offline, checks.parse_probe(_probe_with(iiab_edition="", iiab_commit=C1, hardening="unrecorded")[1], []))
    assert "installed again at an edition's tag" in said, said
    moved = editions.hardening_advice(box, checks.parse_probe(_probe_with(iiab_edition=THIS, edition_commit=C1, iiab_commit=C2, hardening="unrecorded")[1], []))
    assert "once it stands on an edition" in moved, moved


def test_a_move_check_that_cannot_read_the_box_changes_nothing(scratch, fake, bench_less):
    """No answer from the box (its ssh failed): whether a move is under way is not known, so nothing is written or run."""
    cat = scratch / "catalog.yml"
    cat.write_text(cat.read_text().replace("  library:\n    kind: box\n", "  library:\n    kind: box\n    role: kiwix\n"
                                          "    switches: {kiwix_install: true, kiwix_enabled: true}\n"))
    fake.hosts["school.example.test"]["run"]["fleet-edition.moving"] = (255, "ssh: connect to host: No route to host")
    with pytest.raises(SystemExit, match="could not be read"):
        cli.main(["apps", "box-004", "disable", "library"])
    assert not [c for c in fake.calls if c[0] == "run_on" and "local_vars.yml" in c[2]]


def test_the_hardening_advice_to_an_offline_box_at_an_editions_tag_or_moved_by_hand(scratch, fake, bench_less, monkeypatch):
    _edition(scratch, extra=f"published={TODAY} current\n")                           # THIS at C1
    inv = config.load_inventory()
    offline = dict(next(b for b in inv["boxes"] if b["id"] == "box-004"), mode="push")
    monkeypatch.setattr(fake, "run_local", lambda argv: (0, "", ""))
    at_tag = editions.hardening_advice(offline, checks.parse_probe(_probe_with(iiab_edition="", iiab_commit=C1, hardening="unrecorded")[1], []))
    assert "its agent moves it" in at_tag, at_tag
    moved = editions.hardening_advice(offline, checks.parse_probe(_probe_with(iiab_edition=THIS, edition_commit=C1, iiab_commit=C2,
                                                                               hardening="unrecorded")[1], []))
    assert "put back where its stamp says" in moved and "its agent moves it" not in moved, moved


def test_the_rollout_plans_each_box_from_a_reading_taken_just_before_its_move(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=none\n", published=True)
    _head(scratch, current=THIS)
    monkeypatch.setattr(editions, "changed_roles", lambda since, until: ["kiwix"])
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    run = fake.hosts["school.example.test"]["run"]
    _checked(edition="", commit="0" * 40, edition_hold="0123456789ab")                     # paused at its last check
    run["targets="] = _probe_with(iiab_commit="0" * 40)                                     # resumed on site since
    assert cli.main(["upgrade", "box-004", "--now"]) == 0, capsys.readouterr().out
    calls = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-004"]
    read = next(i for i, c in enumerate(calls) if "TARGETS=" in c)
    moved = next(i for i, c in enumerate(calls) if "systemd-run" in c and "MODE=upgrade" in c)
    assert read < moved
    _checked(edition="", commit="0" * 40)                                                   # as it was at its last check
    run["targets="] = _probe_with(iiab_commit="0" * 40, edition_moving="1")                 # a move cut short on it since
    fake.calls.clear()
    assert cli.main(["upgrade", "box-004", "--now"]) == 1
    out = capsys.readouterr().out
    assert "a move stopped half way on it" in out and "the editions' rollout stops here" in out, out
    assert not [c for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2]]


def test_a_rehearsal_records_the_named_roles_its_box_did_not_run_and_publish_says_so(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch, extra="run=kiwix hardening\n")
    _our_own(scratch)
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)
    run["fleet-edition.hold 2>/dev/null"] = (0, "0123456789ab\n")
    _script_bench_run(fake, "school.example.test", "edition-run", f"EDITION-OK: {THIS} (current line, patched until 2027-06-30) at {C1[:10]}; roles run: kiwix")
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 0
    out = capsys.readouterr().out
    assert "REHEARSAL-OK" in out and "not run on box-004, which does not record them: hardening" in out, out
    assert releases.read_manifest(THIS)["rehearsed.current"].endswith(" unrun=hardening")
    assert cli.main(["edition", "list"]) == 0 and "(did not run hardening)" in capsys.readouterr().out
    assert cli.main(["edition", "publish", THIS]) == 0
    assert "did not run hardening, which it names (box-004's state file does not record them" in capsys.readouterr().out


def test_publish_says_when_a_rehearsal_did_not_record_the_roles_it_ran(scratch, fake, bench_less, monkeypatch, capsys):
    _edition(scratch, extra=f"run=kiwix\nrehearsed.current=box-004 none - {TODAY} ok {C1}\n")
    _prove(scratch)                                                                       # a record written before the roles run were noted
    assert editions.rehearsal(editions.read_edition(THIS), "current")["unrun"] is None
    monkeypatch.setattr(fake, "run_local", lambda argv: (0, "", ""))
    assert cli.main(["edition", "publish", THIS]) == 0
    assert "did not record which of the roles it names it ran" in capsys.readouterr().out


def test_the_hub_pauses_a_box_it_reaches_on_the_box_under_the_release_lock(scratch, fake, bench_less, capsys):
    run = fake.hosts["school.example.test"]["run"]
    run["fleet-edition.hold; if [ -e"] = (0, "written=yes\n")
    assert cli.main(["edition", "pause", "box-004"]) == 0
    sent = next(c[2] for c in fake.calls if c[0] == "run_on" and "fleet-edition.hold; if [ -e" in c[2])
    assert sent.startswith("flock -n -E 75 /run/lock/bench-release.lock /bin/sh -c ") and "WHY=%s" in sent and "paused from the hub" in sent
    pid = re.search(r"\b([0-9a-f]{12})\b", sent).group(1)
    assert f"paused (pause {pid})" in capsys.readouterr().out and _box004()["edition_pause"] == pid      # kept on the hub too
    assert cli.main(["edition", "pause", "box-004"]) == 0 and f"paused from the hub already (pause {pid})" in capsys.readouterr().out
    inv = config.load_inventory()                                                            # the box's own answers, without the hub's pause
    next(b for b in inv["boxes"] if b["id"] == "box-004").pop("edition_pause")
    config.save_inventory(inv)
    run["fleet-edition.hold; if [ -e"] = (0, "already=0123456789ab\n")                  # a pause of its own stands: the hub's is kept behind it
    assert cli.main(["edition", "pause", "box-004"]) == 0 and "holds a pause of its own (0123456789ab)" in capsys.readouterr().out
    behind = _box004()["edition_pause"]
    assert re.fullmatch(r"[0-9a-f]{12}", behind) and behind != "0123456789ab"
    inv = config.load_inventory()
    next(b for b in inv["boxes"] if b["id"] == "box-004").pop("edition_pause")
    config.save_inventory(inv)
    run["fleet-edition.hold; if [ -e"] = (75, "locked=yes\n")
    with pytest.raises(SystemExit, match="a move or an upgrade is running"):
        cli.main(["edition", "pause", "box-004"])
    run["fleet-edition.hold; if [ -e"] = (255, "ssh: connect to host: No route to host")
    with pytest.raises(SystemExit, match="could not be written"):
        cli.main(["edition", "pause", "box-004"])


def test_the_hub_pauses_an_offline_box_through_the_fleet_site_and_resumes_it_the_same_way(scratch, fake, bench_less, monkeypatch, capsys):
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    connectivity: public\n    canary_rank: 4", "    connectivity: offline\n    canary_rank: 4"))
    import fleet_tool.site as site
    pushed = []
    monkeypatch.setattr(site, "push", lambda inv, quiet=False: pushed.append(
        {k: next(b for b in inv["boxes"] if b["id"] == "box-004").get(k) for k in ("edition_pause", "edition_resume")}) or 0)
    assert cli.main(["edition", "pause", "box-004"]) == 0
    pid = pushed[-1]["edition_pause"]
    assert re.fullmatch(r"[0-9a-f]{12}", pid) and f"the fleet site carries the pause ({pid})" in capsys.readouterr().out
    assert not [c for c in fake.calls if c[0] == "run_on"]                                  # an offline box is not reached
    assert cli.main(["edition", "pause", "box-004"]) == 0 and "paused from the hub already" in capsys.readouterr().out and len(pushed) == 1
    assert cli.main(["edition", "resume", "box-004"]) == 0                                  # whether or not its agent wrote it yet
    assert pushed[-1] == {"edition_pause": None, "edition_resume": None}                   # a resume given for the box's own pause is kept


def test_an_offline_boxs_agent_writes_the_hubs_pause_takes_nothing_and_moves_again_once_resumed(tmp_path, monkeypatch, capsys):
    answer = {"release": "edition-2026.12", "kind": "edition", "manifest": E12, "resume": "", "pause": "fedcba987654"}
    agent, ran = _agent_edition(tmp_path, monkeypatch, answer)
    monkeypatch.setattr(agent, "sh", lambda cmd: "EDITION-OK: edition-2026.12" if "tail" in cmd else "")
    agent.EDITION_STAMP.write_text(f"EDITION=edition-2026.09\nLINE=current\nUNTIL=2027-03-31\nCOMMIT={'a' * 40}\n")
    hold = agent.EDITION_STAMP.with_name("fleet-edition.hold")
    assert agent.upgrade(AGENT_C) == 0 and ran == []
    assert hold.read_text().startswith("ID=fedcba987654\n") and "WHY=paused from the hub" in hold.read_text()
    assert "paused from the hub (pause fedcba987654)" in capsys.readouterr().out
    agent.resume_editions()                                                                 # lifted on the box alone: the hub puts it back
    assert "this pause came from the hub, which keeps it" in capsys.readouterr().out
    assert agent.upgrade(AGENT_C) == 0 and ran == [] and hold.exists()
    hold.write_text("ID=111111111111\nSINCE=2026-12-06T00:00:00Z\nWHY=a way back\n")      # a pause of its own stands: the hub's is not written over it
    assert agent.upgrade(AGENT_C) == 0 and hold.read_text().startswith("ID=111111111111\n")
    hold.write_text("ID=fedcba987654\nSINCE=2026-12-06T00:00:00Z\nWHY=paused from the hub\n")
    answer.update(pause="", resume="fedcba987654")                                          # resumed from the hub
    assert agent.upgrade(AGENT_C) == 0 and not hold.exists() and len(ran) == 1


def test_a_sync_carries_the_hubs_pause_of_a_box_without_a_bench(scratch, fake, bench_less, monkeypatch):
    import requests
    import fleet_tool.site as site
    inv = config.load_inventory()
    next(b for b in inv["boxes"] if b["id"] == "box-004")["edition_pause"] = "fedcba987654"
    sent = []

    class Session:
        headers: dict = {}

        def post(self, url, json=None, timeout=None):
            sent.append(json)
            return type("R", (), {"raise_for_status": lambda self: None, "json": lambda self: {"message": "ok"}})()
    monkeypatch.setattr(requests, "Session", Session)
    monkeypatch.setattr(site, "load_push_conf", lambda: {"FLEET_API_KEY": "k", "FLEET_API_SECRET": "s", "FLEET_SITE_NAME": "fleet.local",
                                                         "FLEET_SITE_URL": "http://fleet.local"})
    assert site.push(inv, quiet=True) == 0
    boxes = sent[0]["boxes"]
    assert next(b for b in boxes if b["box_id"] == "box-004")["edition_pause"] == "fedcba987654"
    assert all(b["edition_pause"] == "" for b in boxes if b["platform"] == "frappe")


def _connectivity(value):
    inv = config.load_inventory()
    next(b for b in inv["boxes"] if b["id"] == "box-004")["connectivity"] = value
    config.save_inventory(inv)


def _box004():
    return next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-004")


def test_the_hubs_pause_of_an_offline_box_holds_it_once_the_hub_reaches_it_and_resume_lifts_it(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    import fleet_tool.site as site
    monkeypatch.setattr(site, "push", lambda inv, quiet=False: 0)
    _connectivity("offline")
    assert cli.main(["edition", "pause", "box-004"]) == 0
    pid = _box004()["edition_pause"]
    _connectivity("public")                                                                 # reachable again before its agent wrote it
    _edition(scratch, eid="edition-2026.09", commit="a" * 40, extra="previous=none\n", published=True)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=edition-2026.09\n", published=True)
    _head(scratch, current=THIS)
    _checked(edition="edition-2026.09", commit="a" * 40, edition_commit="a" * 40)              # no hold on the box
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    capsys.readouterr()
    assert cli.main(["upgrade", "box-004", "--now"]) == 1
    assert f"paused (pause {pid})" in capsys.readouterr().out
    assert not [c for c in fake.calls if c[0] == "run_on" and "MODE=upgrade" in c[2]]
    fake.hosts["school.example.test"]["run"]["rm -f /etc/iiab/fleet-edition.hold"] = (0, "")
    assert cli.main(["edition", "resume", "box-004"]) == 0
    assert not _box004().get("edition_pause") and not _box004().get("edition_resume")
    assert cli.main(["upgrade", "box-004", "--now"]) == 0
    assert [c for c in fake.calls if c[0] == "run_on" and "MODE=upgrade" in c[2]]


def test_the_check_says_whether_an_offline_box_holds_the_hubs_pause(scratch, fake, bench_less):
    from fleet_tool import checks
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    box["connectivity"], box["mode"], box["edition_pause"] = "offline", "push", "fedcba987654"
    _edition(scratch, eid="edition-2026.09", commit="a" * 40, extra="previous=none\n", published=True)
    _edition(scratch, commit=C1, extra="previous=edition-2026.09\n", published=True)
    inv["editions"] = {"current": THIS}
    said = []
    raw = checks.parse_probe(_probe_with(iiab_edition="edition-2026.09", edition_commit="a" * 40, iiab_commit="a" * 40, edition_line="current")[1], [])
    editions.judge_edition(box, raw, inv, editions._today(), lambda level, code, msg: said.append((level, msg)))
    assert any(lv == "WARN" and "does not hold that pause yet" in m and "fedcba987654" in m for lv, m in said), said
    said.clear()
    raw = checks.parse_probe(_probe_with(iiab_edition="edition-2026.09", edition_commit="a" * 40, iiab_commit="a" * 40, edition_line="current",
                                         edition_hold="fedcba987654")[1], [])
    editions.judge_edition(box, raw, inv, editions._today(), lambda level, code, msg: said.append((level, msg)))
    assert any(lv == "WARN" and "paused from the hub (pause fedcba987654)" in m for lv, m in said), said


def test_an_offline_agent_replaces_a_resumed_pause_with_the_hubs_and_moves_nothing(tmp_path, monkeypatch, capsys):
    answer = {"release": "edition-2026.12", "kind": "edition", "manifest": E12, "resume": "111111111111", "pause": "fedcba987654"}
    agent, ran = _agent_edition(tmp_path, monkeypatch, answer)
    monkeypatch.setattr(agent, "sh", lambda cmd: "EDITION-OK: edition-2026.12" if "tail" in cmd else "")
    agent.EDITION_STAMP.write_text(f"EDITION=edition-2026.09\nLINE=current\nUNTIL=2027-03-31\nCOMMIT={'a' * 40}\n")
    hold = agent.EDITION_STAMP.with_name("fleet-edition.hold")
    hold.write_text("ID=111111111111\nSINCE=2026-12-06T00:00:00Z\nWHY=role kiwix failed\n")      # resumed by a person already
    assert agent.upgrade(AGENT_C) == 0 and ran == [] and hold.read_text().startswith("ID=fedcba987654\n")
    hold.write_text("ID=\nSINCE=2026-12-06T00:00:00Z\n")                                   # a pause without an ID is never written over
    answer["resume"] = ""
    assert agent.upgrade(AGENT_C) == 0 and ran == [] and hold.read_text().startswith("ID=\n")


def test_the_hubs_pause_of_a_box_it_reaches_replaces_a_pause_already_resumed(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    inv = config.load_inventory()
    next(b for b in inv["boxes"] if b["id"] == "box-004")["edition_resume"] = "111111111111"   # fleet edition resume, given earlier
    config.save_inventory(inv)
    _edition(scratch, eid="edition-2026.09", commit="a" * 40, extra="previous=none\n", published=True)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=edition-2026.09\n", published=True)
    _head(scratch, current=THIS)
    _checked(edition="edition-2026.09", commit="a" * 40, edition_commit="a" * 40, edition_hold="111111111111")
    run = fake.hosts["school.example.test"]["run"]
    run["fleet-edition.hold; if [ -e"] = (0, "written=yes\n")
    assert cli.main(["edition", "pause", "box-004"]) == 0
    sent = next(c[2] for c in fake.calls if c[0] == "run_on" and "fleet-edition.hold; if [ -e" in c[2])
    assert "111111111111" in sent, sent                                                     # the resumed one is named, to be replaced
    assert not _box004().get("edition_resume")
    pid = re.search(r"printf [^;]* ([0-9a-f]{12}) ", sent).group(1)
    run["targets="] = _probe_with(iiab_edition="edition-2026.09", edition_commit="a" * 40, iiab_commit="a" * 40, edition_hold=pid)
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    assert cli.main(["upgrade", "box-004", "--now"]) == 1
    assert not [c for c in fake.calls if c[0] == "run_on" and "MODE=upgrade" in c[2]]


def test_the_pause_command_run_by_a_real_shell_writes_replaces_a_resumed_pause_and_waits_for_the_lock(scratch, fake, bench_less, tmp_path):
    import fcntl
    import subprocess as sp
    inv = config.load_inventory()
    next(b for b in inv["boxes"] if b["id"] == "box-004")["edition_resume"] = "111111111111"
    config.save_inventory(inv)
    fake.hosts["school.example.test"]["run"]["fleet-edition.hold; if [ -e"] = (0, "written=yes\n")
    assert cli.main(["edition", "pause", "box-004"]) == 0
    cmd = next(c[2] for c in fake.calls if c[0] == "run_on" and "fleet-edition.hold; if [ -e" in c[2])
    hold, lock = tmp_path / "fleet-edition.hold", tmp_path / "bench-release.lock"
    cmd = cmd.replace("/etc/iiab/fleet-edition.hold", str(hold)).replace("/run/lock/bench-release.lock", str(lock))
    sh = lambda: sp.run(["bash", "-c", cmd], capture_output=True, text=True)            # noqa: E731
    hold.write_text("ID=111111111111\nWHY=a way back\n")                                   # resumed: replaced
    r = sh()
    assert r.returncode == 0 and "written=yes" in r.stdout and hold.read_text().startswith("ID=") and "111111111111" not in hold.read_text()
    hold.write_text("ID=222222222222\nWHY=a way back\n")                                   # not resumed: said, kept
    r = sh()
    assert r.returncode == 0 and "already=222222222222" in r.stdout and hold.read_text().startswith("ID=222222222222")
    hold.unlink()
    with open(lock, "w") as fh:                                                            # a move holds the lock
        fcntl.flock(fh, fcntl.LOCK_EX)
        r = sh()
    assert r.returncode == 75 and "locked=yes" in r.stdout and not hold.exists()
    r = sh()
    assert r.returncode == 0 and "written=yes" in r.stdout and hold.exists()


def test_list_says_when_a_rehearsal_did_not_record_the_roles_it_ran(scratch, fake, bench_less, capsys):
    _edition(scratch, extra=f"run=kiwix\nrehearsed.current=box-004 none - {TODAY} ok {C1}\n")
    _prove(scratch)
    assert cli.main(["edition", "list"]) == 0
    row = next(ln for ln in capsys.readouterr().out.splitlines() if ln.startswith(THIS))
    assert "which roles it ran not recorded" in row, row


def test_an_edition_and_its_security_patch_name_the_units_their_roles_turn_off(scratch, fake, bench_less, capsys, monkeypatch):
    _catalog_with_rows(scratch)
    fake.hosts["school.example.test"]["run"]["echo dirty=yes"] = CUT_READ
    with pytest.raises(SystemExit, match="--off takes units' names"):
        cli.main(["edition", "cut", THIS, "--from", "box-004", "--off", "mariadb"])
    assert cli.main(["edition", "cut", THIS, "--from", "box-004", "--off", "mariadb.service"]) == 0
    assert releases.read_manifest(THIS)["off"] == "mariadb.service"
    monkeypatch.setattr(fake, "run_local", lambda argv: (0, "  origin/edition/" + THIS + "\n", "") if "--contains" in argv else (0, "", ""))
    assert cli.main(["edition", "patch", THIS, "--kind", "security", "--commit", C2, "--note", "a fix", "--off", "apache2.service"]) == 0
    assert releases.read_manifest(THIS)["off"] == "mariadb.service apache2.service"


def test_a_box_further_back_is_sent_the_units_every_edition_on_its_path_turns_off(scratch, fake, bench_less):
    _edition(scratch, eid="edition-2026.06", commit="a" * 40, extra="run=kolibri\nprevious=none\noff=one.service\n", published=True)
    _edition(scratch, eid="edition-2026.09", commit="b" * 40, extra="run=calibre-web\nprevious=edition-2026.06\noff=two.service\n", published=True)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=edition-2026.09\noff=three.service\n", published=True)
    _checked(edition="edition-2026.06", commit="a" * 40)
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    sent, how = editions.plan_move(box, inv, THIS)
    keys = dict(ln.split("=", 1) for ln in sent.read_text().splitlines() if "=" in ln and not ln.startswith("#"))
    assert keys["off"] == "two.service three.service" and keys["from"] == "edition-2026.06", (keys["off"], how)   # not the one it stands on
    _checked(edition="edition-2026.09", commit="b" * 40)
    assert editions.plan_move(box, inv, THIS)[0].name == f"{THIS}.manifest"                 # the edition before: the manifest itself, its own off=


def test_a_promotion_records_the_units_its_jump_turns_off_and_the_digest_holds_them(scratch, fake, bench_less):
    old = (dt.date.today() - dt.timedelta(days=100)).isoformat()
    assert editions.lists_digest(["kiwix"], [], []) == editions.lists_digest(["kiwix"], [], [], [])   # a digest from before stays as it was
    assert editions.lists_digest(["kiwix"], [], []) != editions.lists_digest(["kiwix"], [], [], ["one.service"])
    _edition(scratch, eid="edition-2026.09", commit="b" * 40, captured=f"{old}T00:00:00Z", extra=f"published={old} current\nprevious=none\noff=two.service\n")
    _edition(scratch, captured=f"{old}T00:00:00Z", extra=f"published={old} current\nprevious=edition-2026.09\noff=three.service\n")
    with open(scratch / "releases" / f"{THIS}.manifest", "a") as fh:
        fh.write(f"rehearsed.long=box-004 none - {TODAY} ok {C1}\n")
    _prove(scratch, line="long")
    assert cli.main(["edition", "promote", THIS]) == 0
    assert releases.read_manifest(THIS)["off.long"] == "two.service three.service"


def _practice(scratch, vm="demo-school"):
    """box-004 as a box of our own kept in a VM on the hub."""
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    owner: customer\n    platform: iiab\n", f"    owner: self\n    platform: iiab\n    vm: {vm}\n"))


def _vm(fake, monkeypatch, state):
    """multipass on the hub, answering for demo-school; start and stop change its state."""
    import json
    seen = []
    now = {"state": state}

    def run_local(argv):
        assert argv[0] == "timeout" and argv[1].isdigit(), argv          # every call on the VM is bounded in time
        argv = argv[2:]
        seen.append(list(argv))
        if argv[:2] == ["multipass", "info"]:
            return 0, json.dumps({"info": {"demo-school": {"state": now["state"]}}}), ""
        if argv[:2] == ["multipass", "start"]:
            now["state"] = "Running"
            return 0, "", ""
        if argv[:2] == ["multipass", "stop"]:
            now["state"] = "Stopped"
            return 0, "", ""
        return 0, "", ""
    monkeypatch.setattr(fake, "run_local", run_local)
    return seen, now


def test_only_a_box_of_our_own_without_a_bench_is_kept_in_a_vm(scratch, fake, bench_less):
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    platform: iiab\n", "    platform: iiab\n    vm: demo-school\n"))
    with pytest.raises(SystemExit, match="only a box of our own"):
        config.load_inventory()
    _our_own(scratch)
    assert config.load_inventory()["boxes"][-1]["vm"] == "demo-school"
    p.write_text(p.read_text().replace("vm: demo-school", "vm: Demo_School"))
    with pytest.raises(SystemExit, match="is not a VM's name"):
        config.load_inventory()


def test_a_practice_box_off_between_rehearsals_is_said_by_the_check_and_left_by_monitors_and_rollouts(scratch, fake, bench_less, monkeypatch, capsys):
    from fleet_tool import checks
    from fleet_tool.monitors import planned_monitors
    _practice(scratch)
    _vm(fake, monkeypatch, "Stopped")
    fake.hosts["school.example.test"]["run"]["targets="] = (255, "ssh: connect to host: No route to host")
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    r = checks.check_box(box, inv, config.load_catalog())
    assert r["status"] == "OK" and any(x["code"] == "practice" and "off between rehearsals" in x["message"] for x in r["findings"]), r["findings"]
    _vm(fake, monkeypatch, "Running")                                                       # on, and not answering: as any box
    r = checks.check_box(box, inv, config.load_catalog())
    assert r["status"] == "CRIT" and "its VM demo-school on the hub is Running" in "; ".join(x["message"] for x in r["findings"])
    assert planned_monitors(box, config.load_catalog(), inv) == []
    _edition(scratch, published=True)
    _head(scratch, current=THIS)
    assert cli.main(["upgrade", "box-004", "--now"]) == 1                                  # named: tried, and it does not answer
    assert "unreachable" in capsys.readouterr().out
    assert not [c for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2]]


def test_a_rehearsal_starts_a_practice_box_that_is_off_and_stops_it_again(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    seen, now = _vm(fake, monkeypatch, "Stopped")
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)
    run["fleet-edition.hold 2>/dev/null"] = (0, "0123456789ab\n")
    run["true"] = (0, "")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 0
    out = capsys.readouterr().out
    assert "REHEARSAL-OK" in out and "-- starting box-004 school" in out and "box-004 school's VM stopped again" in out
    assert [a[1] for a in seen if a[0] == "multipass" and a[1] in ("start", "stop")] == ["start", "stop"] and now["state"] == "Stopped"
    seen.clear()
    run["targets="] = _probe_with(iiab_commit=C1)                                          # at the edition already: refused after the start
    with pytest.raises(SystemExit, match="moves nothing proves nothing"):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    assert [a[1] for a in seen if a[0] == "multipass" and a[1] in ("start", "stop")] == ["start", "stop"] and now["state"] == "Stopped"
    seen.clear()
    now["state"] = "Running"                                                               # on already: left on
    with pytest.raises(SystemExit):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    assert not [a for a in seen if a[0] == "multipass" and a[1] in ("start", "stop")]


def _vm_elsewhere(fake, monkeypatch, state, host_up=True):
    """multipass on another machine the hub reaches over ssh (a Windows host will do); start and stop change its state."""
    import json
    seen = []
    now = {"state": state}

    def run_local(argv):
        if argv[:1] == ["timeout"]:
            argv = argv[2:]
        seen.append(list(argv))
        if argv[:1] != ["ssh"]:
            return 0, "", ""
        if not host_up:
            return 255, "", "ssh: connect to host winhost port 22: Connection timed out"
        cmd = argv[argv.index("multipass"):]
        if cmd[1] == "info":
            return 0, json.dumps({"info": {"demo-school": {"state": now["state"]}}}), ""
        now["state"] = "Running" if cmd[1] == "start" else "Stopped"
        return 0, "", ""
    monkeypatch.setattr(fake, "run_local", run_local)
    return seen, now


def test_a_practice_box_vm_on_another_host_is_asked_over_ssh(scratch, fake, bench_less, monkeypatch, capsys):
    from fleet_tool import checks
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    owner: customer\n    platform: iiab\n",
                                       "    owner: self\n    platform: iiab\n    vm: {name: demo-school, host: admin@winhost}\n"))
    assert config.load_inventory()["boxes"][-1]["vm"] == {"name": "demo-school", "host": "admin@winhost"}
    fake.hosts["school.example.test"]["run"]["targets="] = (255, "ssh: connect to host: No route to host")
    seen, now = _vm_elsewhere(fake, monkeypatch, "Stopped")
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    r = checks.check_box(box, inv, config.load_catalog())
    assert r["status"] == "OK" and "is stopped on admin@winhost" in "; ".join(x["message"] for x in r["findings"]), r["findings"]
    assert seen[-1][:3] == ["ssh", "-o", "BatchMode=yes"] and seen[-1][5:] == ["admin@winhost", "multipass", "info", "--format", "json", "demo-school"]
    _vm_elsewhere(fake, monkeypatch, "Stopped", host_up=False)                               # the host asleep: not known, not CRIT
    r = checks.check_box(box, inv, config.load_catalog())
    assert r["status"] == "WARN" and "could not be asked either" in "; ".join(x["message"] for x in r["findings"]), r["findings"]
    _edition(scratch)
    with pytest.raises(SystemExit, match="start demo-school on its host first"):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    for bad, why in (("{name: demo-school, host: 'a b'}", "is not a host"), ("{name: demo-school, port: 22}", "takes name and host")):
        p.write_text(re.sub(r"vm: \{.*\}", f"vm: {bad}", p.read_text()))
        with pytest.raises(SystemExit, match=why):
            config.load_inventory()


def test_a_rehearsal_starts_a_practice_box_on_another_host_and_stops_it_again(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    owner: customer\n    platform: iiab\n",
                                       "    owner: self\n    platform: iiab\n    vm: {name: demo-school, host: winhost}\n"))
    seen, now = _vm_elsewhere(fake, monkeypatch, "Stopped")
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)
    run["fleet-edition.hold 2>/dev/null"] = (0, "0123456789ab\n")
    run["true"] = (0, "")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 0
    assert [a[a.index("multipass") + 1] for a in seen if a[0] == "ssh" and a[a.index("multipass") + 1] in ("start", "stop")] == ["start", "stop"]
    assert all("winhost" in a for a in seen if a[0] == "ssh") and now["state"] == "Stopped"
    assert "its VM demo-school on winhost" in capsys.readouterr().out



def test_a_hub_pause_kept_behind_the_boxs_own_holds_once_that_one_is_lifted(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _edition(scratch, eid="edition-2026.09", commit="a" * 40, extra="previous=none\n", published=True)
    _edition(scratch, commit=C1, extra="run=kiwix\nprevious=edition-2026.09\n", published=True)
    _head(scratch, current=THIS)
    _checked(edition="edition-2026.09", commit="a" * 40, edition_commit="a" * 40, edition_hold="0123456789ab")   # a hand pause stands
    run = fake.hosts["school.example.test"]["run"]
    run["fleet-edition.hold; if [ -e"] = (0, "already=0123456789ab\n")
    assert cli.main(["edition", "pause", "box-004"]) == 0
    run["targets="] = _probe_with(iiab_edition="edition-2026.09", edition_commit="a" * 40, iiab_commit="a" * 40)   # lifted on the box
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    assert cli.main(["upgrade", "box-004", "--now"]) == 1
    assert not [c for c in fake.calls if c[0] == "run_on" and "MODE=upgrade" in c[2]]
