"""Editions are named edition-YYYY.MM. The older name, iiab-YYYY.MM, is still read from a box's stamp
and from the hub's files, and takes the current name: the hub renames its own once, a box rewrites its
stamp at its next move."""
import datetime as dt
from pathlib import Path

import pytest

from fleet_tool import checks, cli, config, editions
from test_edition_run import lab  # noqa: F401  (the fixture)
from test_fleet_editions import _edition, _head

C = "a" * 40


def test_the_hub_renames_its_older_editions_once(scratch):
    rel = scratch / "releases"
    (rel / "iiab-2026.12.manifest").write_text(
        f"# fleet edition iiab-2026.12 - cut 2026-12-07T00:00:00Z from box-008\nrelease=iiab-2026.12\nkind=edition\nline=current\n"
        f"commit={C}\nprevious=none\nrehearsed.current=box-007 none - 2026-12-07 ok {C} x unrun=-\npublished=2026-12-07 current\n")
    (rel / "iiab-2026.12.notes.md").write_text("# iiab-2026.12\n\niiab-2026.12 is the current edition of the distribution.\n")
    _head(scratch, current="iiab-2026.12")
    done = editions.migrate_old_edition_names(config.load_inventory())
    assert not (rel / "iiab-2026.12.manifest").exists() and not (rel / "iiab-2026.12.notes.md").exists()
    m = (rel / "edition-2026.12.manifest").read_text()
    assert "release=edition-2026.12" in m and "iiab-2026.12" not in m
    assert (rel / "edition-2026.12.notes.md").read_text().startswith("# edition-2026.12\n")
    inv = config.load_inventory()
    assert inv["editions"] == {"current": "edition-2026.12"} and editions.published(inv, "edition-2026.12")
    assert len(done) == 3
    assert editions.migrate_old_edition_names(inv) == []                      # once: nothing left to rename


def test_a_rename_that_would_overwrite_an_edition_leaves_it_for_a_person(scratch, capsys):
    rel = scratch / "releases"
    (rel / "iiab-2026.12.manifest").write_text("release=iiab-2026.12\nkind=edition\n")
    (rel / "edition-2026.12.manifest").write_text("release=edition-2026.12\nkind=edition\n")
    editions.migrate_old_edition_names(config.load_inventory())
    assert (rel / "iiab-2026.12.manifest").exists()
    assert (rel / "edition-2026.12.manifest").read_text() == "release=edition-2026.12\nkind=edition\n"
    assert "left for a person" in capsys.readouterr().err


def test_a_command_that_takes_the_lock_renames_the_hubs_editions_before_it_runs(scratch, capsys):
    _edition(scratch, eid="iiab-2026.12", published=True)
    _head(scratch, current="iiab-2026.12")
    assert cli.main(["edition", "list"]) == 0
    out = capsys.readouterr().out
    assert "edition-2026.12" in out and "iiab-2026.12" not in out
    assert (scratch / "releases" / "edition-2026.12.manifest").exists()


def test_a_box_stamped_before_the_rename_is_read_under_the_current_name():
    assert checks.parse_probe(f"iiab_edition=iiab-2026.12\nedition_commit={C}\n", [])["iiab_edition"] == "edition-2026.12"
    assert checks.parse_probe("iiab_edition=edition-2027.01\n", [])["iiab_edition"] == "edition-2027.01"
    assert checks.parse_probe("iiab_edition=\n", [])["iiab_edition"] == ""


def test_an_edition_is_cut_only_under_the_current_name(scratch):
    month = f"{dt.datetime.now(dt.timezone.utc):%Y.%m}"
    assert editions.is_edition_id(f"edition-{month}") and not editions.is_edition_id(f"iiab-{month}")
    with pytest.raises(SystemExit, match="edition-YYYY.MM"):
        cli.main(["edition", "cut", f"iiab-{month}", "--from", "box-004"])


def test_an_editions_patches_land_on_a_branch_named_for_its_month():
    assert editions.patch_branch("edition-2026.12") == "edition/2026.12"
    assert editions.patch_branch("iiab-2026.12") == "edition/2026.12"


def test_a_box_stamped_before_the_rename_takes_the_current_name_and_moves_on(lab):  # noqa: F811
    assert lab.run("upgrade", lab.manifest())[0] == 0                           # on edition-2026.12 at c1
    for f in [lab.stamp, *Path(str(lab.stamp) + ".history").glob("[0-9]*")]:     # as stamped before the rename
        f.write_text(f.read_text().replace("EDITION=edition-2026.12", "EDITION=iiab-2026.12"))
    assert lab.stamped()["EDITION"] == "iiab-2026.12"
    c3 = lab.commit({"roles/kiwix/tasks/main.yml": "kiwix: 3\n"}, "c3")
    rc, verdict, log = lab.run("upgrade", lab.manifest(name="edition-2027.01", commit=c3, run="kiwix kolibri",   # c2 changed what kolibri reads
                                                        previous="edition-2026.12", from_="edition-2026.12"))
    assert rc == 0 and verdict.startswith("EDITION-OK"), log
    assert lab.stamped()["EDITION"] == "edition-2027.01"
    assert not [h for h in lab.history() if h.get("EDITION", "").startswith("iiab-")], lab.history()
