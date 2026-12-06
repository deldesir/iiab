"""Sequences of the box's own moves, in the lab: what a way back puts back."""
from pathlib import Path

import pytest

from test_edition_run import Lab, _git


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


def _unit(lab, name):
    return (lab.units / name).read_text().strip()


def _extend_runrole(lab, lines):
    rr = lab.tmp / "runrole"
    text = rr.read_text()
    assert text.endswith("exit 0\n")
    rr.write_text(text[: -len("exit 0\n")] + lines + "exit 0\n")


def test_a_rollback_does_not_record_on_a_service_it_leaves_off(lab):
    """The edition's kiwix turns foo on (its default flipped): unit on, foo_enabled = True. The way back's
    older kiwix turns it off again; the rollback leaves the unit off (on only after that move), and the
    record must say so, not False -> True."""
    (lab.etc / "iiab.ini").write_text("[foo]\nfoo_enabled = False\n")
    (lab.units / "foo.service").write_text("disabled stopped\n")
    c1, c0 = lab.c1[:7], lab.c0[:7]
    _extend_runrole(lab, f'''[ "$1@$(git rev-parse --short HEAD)" = "kiwix@{c1}" ] && {{ echo "enabled running" > "{lab.units}/foo.service"; sed -i 's/^foo_enabled = False$/foo_enabled = True/' "{lab.etc}/iiab.ini"; }}
[ "$1@$(git rev-parse --short HEAD)" = "kiwix@{c0}" ] && {{ echo "disabled stopped" > "{lab.units}/foo.service"; sed -i 's/^foo_enabled = True$/foo_enabled = False/' "{lab.etc}/iiab.ini"; }}
''')
    rc, verdict, log = lab.run("upgrade", lab.manifest())
    assert rc == 0 and _unit(lab, "foo.service") == "enabled running" and "foo_enabled = True" in (lab.etc / "iiab.ini").read_text(), log
    rc, verdict, log = lab.run("rollback")
    assert rc == 0, log
    assert _unit(lab, "foo.service") == "disabled stopped"                          # left off, as the older role leaves it
    ini = (lab.etc / "iiab.ini").read_text()
    assert "foo_enabled = False" in ini, (ini, log)                                   # the record: off, as the unit is
