"""Units an edition turns off (off=), run by the real edition-run.sh in the lab: what a move leaves off,
what a rollback brings back, iiab.ini kept with them, and the history slot written whole or not at all."""
import subprocess

import pytest

from test_edition_run import Lab, SCRIPT


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


def _units(lab, **units):
    for name, state in units.items():
        (lab.units / name).write_text(state + "\n")


def _unit(lab, name):
    return (lab.units / name).read_text().strip()


def _extend_runrole(lab, lines):
    rr = lab.tmp / "runrole"
    text = rr.read_text()
    assert text.endswith("exit 0\n")
    rr.write_text(text[: -len("exit 0\n")] + lines + "exit 0\n")



def test_named_but_not_turned_off_stays_on_and_is_not_recorded(lab):
    _units(lab, **{"mariadb.service": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(extra="off=mariadb.service\n"))
    assert rc == 0, log
    assert _unit(lab, "mariadb.service") == "enabled running"
    assert "RETIRED" not in lab.history()[-1]


def test_enabled_not_running_named_is_left_disabled_and_rollback_enables(lab):
    _units(lab, **{"mariadb.service": "enabled stopped"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(extra="off=mariadb.service\n"), OFF_ROLES="kiwix:mariadb.service")
    assert rc == 0, log
    assert _unit(lab, "mariadb.service") == "disabled stopped"
    assert lab.history()[-1]["RETIRED"] == "mariadb.service"
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and _unit(lab, "mariadb.service") == "enabled stopped", log


def test_socket_and_timer_named_left_off_and_back(lab):
    _units(lab, **{"kiwix.socket": "enabled running", "backup.timer": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(extra="off=kiwix.socket backup.timer\n"),
                               OFF_ROLES="kiwix:kiwix.socket kiwix:backup.timer")
    assert rc == 0, log
    assert _unit(lab, "kiwix.socket") == "disabled stopped" and _unit(lab, "backup.timer") == "disabled stopped"
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and _unit(lab, "kiwix.socket") == "enabled running" and _unit(lab, "backup.timer") == "enabled running", log


def test_move_patch_then_rollback_twice(lab):
    _units(lab, **{"mariadb.service": "enabled running"})
    assert lab.run("upgrade", lab.manifest(extra="off=mariadb.service\n"), OFF_ROLES="kiwix:mariadb.service")[0] == 0
    assert _unit(lab, "mariadb.service") == "disabled stopped"
    patched = lab.manifest(run="kiwix kolibri", extra=f"off=mariadb.service\npatch.1={lab.c2} 2026-12-20 security x\n", from_=None)
    rc, verdict, log = lab.run("upgrade", patched, OFF_ROLES="kolibri:mariadb.service")
    assert rc == 0, log
    assert _unit(lab, "mariadb.service") == "disabled stopped"
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and _unit(lab, "mariadb.service") == "disabled stopped", log          # off before the patch
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and _unit(lab, "mariadb.service") == "enabled running", log           # on before the first move


def test_person_turns_on_by_hand_then_patch_turns_off_then_rollback(lab):
    _units(lab, **{"mariadb.service": "enabled running"})
    assert lab.run("upgrade", lab.manifest(extra="off=mariadb.service\n"), OFF_ROLES="kiwix:mariadb.service")[0] == 0
    _units(lab, **{"mariadb.service": "enabled running"})                                  # a person turns it back on
    patched = lab.manifest(run="kiwix kolibri", extra=f"off=mariadb.service\npatch.1={lab.c2} 2026-12-20 security x\n", from_=None)
    rc, verdict, log = lab.run("upgrade", patched, OFF_ROLES="kolibri:mariadb.service")
    assert rc == 0, log
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and _unit(lab, "mariadb.service") == "enabled running", log           # on when the patch began


def test_killed_after_left_off_finished_by_rollback(lab):
    _units(lab, **{"mariadb.service": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(run="kiwix kolibri", commit=lab.c2, extra="off=mariadb.service\n"),
                               OFF_ROLES="kiwix:mariadb.service", KILL_AT="kolibri")
    assert rc != 0
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and _unit(lab, "mariadb.service") == "enabled running", log


def test_preflight_with_and_without_off(lab):
    rc, verdict, log = lab.run("preflight", lab.manifest(extra="off=mariadb.service\n"))
    assert (rc, verdict) == (0, "EDITION-PREFLIGHT-OK"), log
    rc, verdict, log = lab.run("preflight", lab.manifest(extra="off=\n"))
    assert (rc, verdict) == (0, "EDITION-PREFLIGHT-OK"), log
    rc, verdict, log = lab.run("preflight", lab.manifest())
    assert (rc, verdict) == (0, "EDITION-PREFLIGHT-OK"), log



def test_iiab_ini_is_left_as_the_roles_wrote_it_and_put_back_by_rollback(lab):
    """iiab.ini says what the move kept on: an edition names the X_enabled switch with its unit in off=, a
    move leaves both off, and a rollback puts them back."""
    (lab.etc / "iiab.ini").write_text("[mysql]\nmysql_enabled = True\n")
    _units(lab, **{"mariadb.service": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(extra="off=mariadb.service mysql_enabled\n"),
                               OFF_ROLES="kiwix:mariadb.service", INI_OFF="kiwix:mysql_enabled")
    assert rc == 0, log
    assert _unit(lab, "mariadb.service") == "disabled stopped"
    ini = (lab.etc / "iiab.ini").read_text()
    assert "mysql_enabled = False" in ini, (ini, log)
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and "mysql_enabled = True" in (lab.etc / "iiab.ini").read_text() and _unit(lab, "mariadb.service") == "enabled running", log


DRIVER = r"""
set -u
mount -t tmpfs -o size=64k tmpfs "$T" || { echo "MOUNT-FAILED"; exit 9; }
run() { env "$@" bash "$SCRIPT"; echo "rc=$?"; tail -n 1 "$LOG"; }
run MODE=upgrade MANIFEST="$M1"
run MODE=upgrade MANIFEST="$M2" FILL="$T/fill"
rm -f "$T/fill"
echo "slot: $(ls -la "$STAMP.history")"
run MODE=rollback
echo "STAMP-AFTER-ROLLBACK: $(cat "$STAMP" 2>/dev/null | grep '^EDITION=' || echo MISSING)"
"""


def _userns() -> bool:
    return subprocess.run(["unshare", "-rm", "true"], capture_output=True).returncode == 0


def _full_disk_sequence(lab, script):
    """Inside a private mount namespace: the stamp's directory is a 64k tmpfs. The box moves to
    edition-2026.09 (c1); then to edition-2026.12 (c2), during which a role fills the disk; space is freed and
    `fleet rollback` finishes the stopped move. The box must be back on edition-2026.09."""
    t = lab.tmp / "state"
    t.mkdir()
    stamp = t / "fleet-edition"
    _extend_runrole(lab, '[ -n "${FILL:-}" ] && cat /dev/zero > "$FILL" 2>/dev/null\n')
    m1 = lab.manifest("edition-2026.09")                                                       # from=none copy, at c1
    m2 = lab.manifest(commit=lab.c2, run="kolibri", previous="edition-2026.09", from_=None)    # the edition after, at c2
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(lab.tmp), "T": str(t), "SCRIPT": str(script), "M1": str(m1), "M2": str(m2),
           "CHECKOUT": str(lab.box), "STAMP": str(stamp), "IIAB_ENV": str(lab.etc / "iiab.env"),
           "IIAB_STATE": str(lab.etc / "iiab_state.yml"), "RUNROLE": str(lab.tmp / "runrole"), "LOG": str(lab.log),
           "LOCK": str(lab.tmp / "release.lock"), "ROOT_FLOOR_GB": "0", "SYSTEMCTL": str(lab.tmp / "systemctl"),
           "IIAB_INI": str(lab.etc / "iiab.ini"), "LOCAL_VARS": str(lab.etc / "local_vars.yml"), "TMPDIR": str(lab.tmp),
           "REACH": str(SCRIPT.parent / "edition-reach.py"),
           "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "advice.detachedHead", "GIT_CONFIG_VALUE_0": "false"}
    r = subprocess.run(["unshare", "-rm", "bash", "-c", DRIVER], env=env, capture_output=True, text=True, timeout=300)
    return r.stdout + r.stderr


@pytest.mark.skipif(not _userns(), reason="needs unprivileged user namespaces (unshare -rm) for a small tmpfs")
def test_a_full_disk_while_the_slot_is_written_keeps_the_stamp_through_the_rollback(lab):
    out = _full_disk_sequence(lab, SCRIPT)
    assert "MOUNT-FAILED" not in out, out
    assert "STAMP-AFTER-ROLLBACK: EDITION=edition-2026.09" in out, out


def test_box_further_back_over_several_editions_via_copy(lab):
    _units(lab, **{"one.service": "enabled running", "two.service": "enabled running", "keep.service": "enabled running"})
    copy = lab.manifest(commit=lab.c2, run="kiwix kolibri", extra="off=one.service two.service\n")       # from=none copy, the path's units
    rc, verdict, log = lab.run("upgrade", copy, OFF_ROLES="kiwix:one.service kolibri:two.service kolibri:keep.service")
    assert rc == 0, log
    assert _unit(lab, "one.service") == "disabled stopped" and _unit(lab, "two.service") == "disabled stopped"
    assert _unit(lab, "keep.service") == "enabled running"
    assert lab.history()[-1]["RETIRED"] == "one.service two.service"
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and _unit(lab, "one.service") == "enabled running" and _unit(lab, "two.service") == "enabled running", log


def test_a_unit_removed_by_the_move_is_turned_on_again_by_rollback(lab):
    """The edition's role removes X (off=X); the older role on the way back puts its unit file back,
    disabled. X was on before the move, so the rollback turns it on again."""
    _units(lab, **{"x.service": "enabled running"})
    c1, c0 = lab.c1[:7], lab.c0[:7]
    _extend_runrole(lab, f'''[ "$1@$(git rev-parse --short HEAD)" = "kiwix@{c1}" ] && rm -f "{lab.units}/x.service"
[ "$1@$(git rev-parse --short HEAD)" = "kiwix@{c0}" ] && echo "disabled stopped" > "{lab.units}/x.service"
''')
    rc, verdict, log = lab.run("upgrade", lab.manifest(extra="off=x.service\n"))
    assert rc == 0, log
    rc, verdict, log = lab.run("rollback")
    assert rc == 0, log
    assert _unit(lab, "x.service") == "enabled running", log
