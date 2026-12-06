"""iiab.ini switches kept with the units an edition turns off, through moves, rollbacks and moves cut
short, against the real edition-run.sh."""
from pathlib import Path

import pytest

from test_edition_run import Lab


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


def _units(lab, **units):
    for name, state in units.items():
        (lab.units / name).write_text(state + "\n")


def _unit(lab, name):
    return (lab.units / name).read_text().strip()


def _ini(lab):
    return (lab.etc / "iiab.ini").read_text()


def test_an_ini_switch_not_named_in_off_is_put_back_with_its_unit(lab):
    (lab.etc / "iiab.ini").write_text("[mysql]\nmysql_enabled = True\n[kiwix]\nkiwix_enabled = True\n")
    _units(lab, **{"mariadb.service": "enabled running", "kiwix-serve.service": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(extra="off=kiwix-serve.service\n"),
                               OFF_ROLES="kiwix:kiwix-serve.service kiwix:mariadb.service",
                               INI_OFF="kiwix:kiwix_enabled kiwix:mysql_enabled")
    assert rc == 0, log
    assert _unit(lab, "kiwix-serve.service") == "disabled stopped"           # named: left off, as meant
    assert _unit(lab, "mariadb.service") == "enabled running"                # not named: turned back on
    ini = _ini(lab)
    assert "mysql_enabled = True" in ini, (
        f"mariadb.service runs (turned back on, not named in off=), yet iiab.ini was left at mysql_enabled = False and recorded"
        f" RETIRED={lab.history()[-1].get('RETIRED')!r}:\n{ini}")


def test_a_move_stopped_at_the_stamp_write_is_rolled_back_with_its_ini(lab):
    (lab.etc / "iiab.ini").write_text("[mysql]\nmysql_enabled = True\n")
    _units(lab, **{"mariadb.service": "enabled running"})
    blocker = Path(str(lab.stamp) + ".new")
    blocker.mkdir()                                                           # the stamp's write fails, as on a full disk
    rc, verdict, log = lab.run("upgrade", lab.manifest(extra="off=mariadb.service\n"),
                               OFF_ROLES="kiwix:mariadb.service", INI_OFF="kiwix:mysql_enabled")
    assert rc == 1 and "could not be written" in verdict, log
    assert Path(str(lab.stamp) + ".moving").exists()
    blocker.rmdir()                                                           # room freed
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and verdict.startswith("EDITION-ROLLBACK-OK"), log
    assert _unit(lab, "mariadb.service") == "enabled running", log
    assert "mysql_enabled = True" in _ini(lab), (f"back where it started with mariadb.service running, iiab.ini still says:\n{_ini(lab)}")


# U1, same, with the history slot's write failing instead of the stamp's.
def test_a_move_stopped_at_the_slot_write_is_rolled_back_with_its_ini(lab):
    (lab.etc / "iiab.ini").write_text("[mysql]\nmysql_enabled = True\n")
    _units(lab, **{"mariadb.service": "enabled running"})
    hist = Path(str(lab.stamp) + ".history")
    (hist / "0001.new").mkdir(parents=True)                                   # the slot's write fails
    rc, verdict, log = lab.run("upgrade", lab.manifest(extra="off=mariadb.service\n"),
                               OFF_ROLES="kiwix:mariadb.service", INI_OFF="kiwix:mysql_enabled")
    assert rc == 1 and "could not be written" in verdict, log
    (hist / "0001.new").rmdir()
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and verdict.startswith("EDITION-ROLLBACK-OK"), log
    assert _unit(lab, "mariadb.service") == "enabled running", log
    assert "mysql_enabled = True" in _ini(lab), (f"back where it started with mariadb.service running, iiab.ini still says:\n{_ini(lab)}")


# U1, the older form: any move (no off=) killed after a role turned an X_enabled line False; the way back
def test_a_move_killed_after_a_role_is_rolled_back_with_its_ini(lab):
    (lab.etc / "iiab.ini").write_text("[mysql]\nmysql_enabled = True\n")
    _units(lab, **{"mariadb.service": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(run="kiwix kolibri", commit=lab.c2),
                               OFF_ROLES="kiwix:mariadb.service", INI_OFF="kiwix:mysql_enabled", KILL_AT="kolibri")
    assert rc != 0
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and verdict.startswith("EDITION-ROLLBACK-OK"), log
    assert _unit(lab, "mariadb.service") == "enabled running", log
    assert "mysql_enabled = True" in _ini(lab), (f"back where it started with mariadb.service running, iiab.ini still says:\n{_ini(lab)}")


# U1, the way back's form: a move with off= that ended (mysql_enabled left False, recorded in RETIRED=), then a
def test_a_rollback_cut_short_and_finished_puts_the_ini_back(lab):
    (lab.etc / "iiab.ini").write_text("[mysql]\nmysql_enabled = True\n")
    _units(lab, **{"mariadb.service": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(extra="off=mariadb.service mysql_enabled\n"),
                               OFF_ROLES="kiwix:mariadb.service", INI_OFF="kiwix:mysql_enabled")
    assert rc == 0 and "mysql_enabled" in lab.history()[-1].get("RETIRED", ""), log
    rc, verdict, log = lab.run("rollback", KILL_AT="kiwix")
    assert rc != 0 and Path(str(lab.stamp) + ".moving").exists()
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and verdict.startswith("EDITION-ROLLBACK-OK"), log
    assert _unit(lab, "mariadb.service") == "enabled running", log
    assert lab.history() == []                                               # the slot, and its RETIRED= record, are gone
    assert "mysql_enabled = True" in _ini(lab), (f"back where it started with mariadb.service running, iiab.ini still says:\n{_ini(lab)}")
