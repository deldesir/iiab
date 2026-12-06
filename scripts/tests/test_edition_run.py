"""edition-run.sh, run for real: a bare repository stands in for the fork, a clone for the box's
checkout, and a fake runrole records the roles it is asked to run (failing the ones named in
FAIL_ROLES). Nothing here reaches a box or the system's files: every path the script touches is
given to it in its environment."""
import os
import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "edition-run.sh"
GIT = ["git", "-c", "user.name=lab", "-c", "user.email=lab@example.test", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false",
       "-c", "init.defaultBranch=master", "-c", "advice.detachedHead=false"]


def _git(cwd, *args):
    return subprocess.run([*GIT, "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit(seed, files: dict, msg: str) -> str:
    for rel, text in files.items():
        p = seed / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", msg)
    _git(seed, "push", "-q", "origin", "HEAD:master")
    return _git(seed, "rev-parse", "HEAD")


SYSTEMCTL_FAKE = r"""#!/bin/bash
d="@UNITS@"
echo "$*" >> "$d.calls"
u="${@: -1}"                                   # the unit: the last word, after any -- or --now
case "$1" in
  list-unit-files) for f in "$d"/*.service "$d"/*.socket "$d"/*.timer; do [ -e "$f" ] || continue; grep -qw enabled "$f" && echo "$(basename "$f") enabled enabled"; done; exit 0 ;;
  list-units) for f in "$d"/*.service "$d"/*.socket "$d"/*.timer; do [ -e "$f" ] || continue; grep -qw running "$f" && echo "$(basename "$f") loaded active running x"; done; exit 0 ;;
  cat) [ -e "$d/$u" ] ;;
  is-enabled) grep -qw enabled "$d/$u" 2>/dev/null ;;
  is-active) grep -qw running "$d/$u" 2>/dev/null ;;
  enable) for n in $NOSTART; do [ "$n" = "$u" ] && exit 1; done; [ -e "$d/$u" ] || exit 1
          if [[ " $* " == *" --now "* ]]; then echo "enabled running" > "$d/$u"; else sed -i 's/^disabled/enabled/' "$d/$u"; fi ;;
  *) exit 0 ;;
esac
"""
OFF_LINES = """for o in $OFF_ROLES; do [ "${o%%:*}" = "$1" ] && echo "disabled stopped" > "@UNITS@/${o#*:}"; done
for o in $INI_OFF; do [ "${o%%:*}" = "$1" ] && sed -i "s/^${o#*:} = True$/${o#*:} = False/" "@ETC@/iiab.ini"; done
for o in $ON_AT; do [ "${o%%:*}" = "$1@$(git rev-parse --short HEAD)" ] && echo "enabled running" > "@UNITS@/${o#*:}"; done
for o in $OFF_AT; do [ "${o%%:*}" = "$1@$(git rev-parse --short HEAD)" ] && echo "disabled stopped" > "@UNITS@/${o#*:}"; done
for k in $KILL_AT; do if [ "$k" = "$1" ]; then exec 9>&-; p=$PPID; [ "$(ps -o comm= -p "$p" | tr -d ' ')" = setsid ] && p=$(ps -o ppid= -p "$p" | tr -d ' '); kill -9 "$p"; fi; done
"""


class Lab:
    """c0: the box as installed; c1: the kiwix role changed (the edition's cut); c2: a default the
    kolibri role reads changed (a patch); the nginx role changes in c1 too, but this box did not
    install it. `commit` adds more, for the cases one test needs."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.origin, self.seed, self.box = tmp / "origin.git", tmp / "seed", tmp / "box"
        subprocess.run([*GIT, "init", "-q", "--bare", str(self.origin)], check=True)
        subprocess.run([*GIT, "init", "-q", str(self.seed)], check=True)
        _git(self.seed, "remote", "add", "origin", str(self.origin))
        self.c0 = _commit(self.seed, {"roles/kiwix/tasks/main.yml": "kiwix: 1\n", "roles/kolibri/tasks/main.yml": "port: '{{ kolibri_port }}'\n",
                                      "roles/nginx/tasks/main.yml": "nginx: 1\n", "roles/3-base-server/tasks/main.yml": "stage: 1\n",
                                      # each records itself as IIAB's roles do: a box tells from its state file whether it carries it
                                      **{f"roles/{r}/tasks/install.yml": "- lineinfile:\n    path: '{{ iiab_state_file }}'\n" + f"    line: '{r}_installed: True'\n" for r in ("kiwix", "kolibri", "nginx")},
                                      "vars/default_vars.yml": "kolibri_port: 8009\nkiwix_port: 3000\n"}, "c0")
        self.c1 = _commit(self.seed, {"roles/kiwix/tasks/main.yml": "kiwix: 2\n", "roles/nginx/tasks/main.yml": "nginx: 2\n"}, "c1")
        self.c2 = _commit(self.seed, {"vars/default_vars.yml": "kolibri_port: 8010\nkiwix_port: 3000\n"}, "c2")
        subprocess.run([*GIT, "clone", "-q", str(self.origin), str(self.box)], check=True)
        _git(self.box, "reset", "-q", "--hard", self.c0)          # installed at c0; the fork has moved on since
        self.etc = tmp / "etc"
        self.etc.mkdir()
        (self.etc / "iiab.env").write_text("IIAB_RELEASE=8.3\nOS_VER=ubuntu-2404\n")
        (self.etc / "iiab_state.yml").write_text("kiwix_installed: True\nkolibri_installed: True\n")
        self.calls = tmp / "calls"
        rr = tmp / "runrole"
        rr.write_text('#!/bin/bash\nflag=""; [ "$1" = --reinstall ] && { flag="$1 "; shift; }\necho "$flag$1 $(git rev-parse --short HEAD)" >> "%s"\n'
                      'for f in $FAIL_ROLES; do [ "$f" = "$1" ] || [ "$f" = "$1@$(git rev-parse --short HEAD)" ] && exit 2; done\nexit 0\n' % self.calls)
        rr.chmod(0o755)
        # the box's services: one file a unit, holding "enabled running" as it stands; a role named in
        # OFF_ROLES (role:unit) turns its unit off, as runrole mysql alone does to MariaDB
        self.units = tmp / "units"
        self.units.mkdir()
        sc = tmp / "systemctl"
        sc.write_text(SYSTEMCTL_FAKE.replace("@UNITS@", str(self.units)))
        sc.chmod(0o755)
        rr.write_text(rr.read_text().replace("exit 0\n", "") + OFF_LINES.replace("@UNITS@", str(self.units)).replace("@ETC@", str(tmp / "etc")) + "exit 0\n")
        self.stamp = self.etc / "fleet-edition"
        self.log = tmp / "edition-run.log"

    def commit(self, files: dict, msg: str) -> str:
        return _commit(self.seed, files, msg)

    def history(self):
        d = Path(str(self.stamp) + ".history")
        return [dict(line.split("=", 1) for line in f.read_text().splitlines() if "=" in line) for f in sorted(d.glob("[0-9]*"))] if d.exists() else []

    def manifest(self, name="iiab-2026.12", commit=None, extra="", line="current", until="2027-06-30", os_ver="ubuntu-2404", run="kiwix",
                 reinstall="", previous="none", from_="none") -> Path:
        """An edition's manifest as the hub sends it: by default a copy for a box on no edition (from=none)."""
        p = self.tmp / f"{name}.manifest"
        p.write_text(f"# a lab edition\nrelease={name}\nkind=edition\nline={line}\ncaptured=2026-12-05T00:00:00Z\ncommit={commit or self.c1}\n"
                     f"base=8.3\nos={os_ver}\nuntil={until}\nrun={run}\nreinstall={reinstall}\nprevious={previous}\n"
                     + (f"from={from_}\n" if from_ is not None else "") + extra)
        return p

    def run(self, mode, manifest=None, **env):
        e = {**os.environ, "MODE": mode, "CHECKOUT": str(self.box), "STAMP": str(self.stamp), "IIAB_ENV": str(self.etc / "iiab.env"),
             "IIAB_STATE": str(self.etc / "iiab_state.yml"), "RUNROLE": str(self.tmp / "runrole"), "LOG": str(self.log),
             "LOCK": str(self.tmp / "release.lock"), "ROOT_FLOOR_GB": "0", "SYSTEMCTL": str(self.tmp / "systemctl"),
             "IIAB_INI": str(self.etc / "iiab.ini"), "LOCAL_VARS": str(self.etc / "local_vars.yml"), "TMPDIR": str(self.tmp), "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "advice.detachedHead",
             "GIT_CONFIG_VALUE_0": "false", **env}
        if manifest:
            e["MANIFEST"] = str(manifest)
        r = subprocess.run(["bash", str(SCRIPT)], env=e, capture_output=True, text=True, timeout=120)
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return r.returncode, (lines[-1] if lines else ""), "\n".join(lines)

    def head(self):
        return _git(self.box, "rev-parse", "HEAD"), _git(self.box, "rev-parse", "--abbrev-ref", "HEAD")

    def ran(self):
        out = self.calls.read_text().split("\n") if self.calls.exists() else []
        self.calls.unlink(missing_ok=True)
        return [x for x in out if x]

    def pause(self):
        """The ID of the pause a way back left, as a person reads it before resuming the box."""
        h = Path(str(self.stamp) + ".hold")
        return dict(line.split("=", 1) for line in h.read_text().splitlines() if "=" in line).get("ID", "") if h.exists() else ""

    def stamped(self):
        if not self.stamp.exists():
            return {}
        return dict(line.split("=", 1) for line in self.stamp.read_text().splitlines() if "=" in line)


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


def test_a_preflight_changes_nothing_and_names_the_roles_that_would_run(lab):
    rc, verdict, log = lab.run("preflight", lab.manifest())
    assert (rc, verdict) == (0, "EDITION-PREFLIGHT-OK"), log
    assert "roles that would run: kiwix" in log and "nginx" not in log.split("roles that would run:")[1]   # not installed here
    assert lab.head() == (lab.c0, "master") and not lab.stamp.exists() and lab.ran() == []


def test_an_upgrade_moves_the_checkout_runs_the_changed_roles_and_stamps_the_box(lab):
    rc, verdict, log = lab.run("upgrade", lab.manifest())
    assert rc == 0 and verdict.startswith("EDITION-OK: iiab-2026.12 (current line, patched until 2027-06-30)"), log
    assert lab.head() == (lab.c1, "fleet-edition")
    assert _git(lab.box, "rev-parse", "master") == lab.c0                    # the branch it came from is left where it was
    assert lab.ran() == [f"kiwix {lab.c1[:7]}"]
    s = lab.stamped()
    assert (s["EDITION"], s["LINE"], s["UNTIL"], s["COMMIT"]) == ("iiab-2026.12", "current", "2027-06-30", lab.c1)
    assert lab.history() == [{"EDITION": "", "COMMIT": lab.c0, "BRANCH": "master", "RUN": "kiwix", "REINSTALL": "", "SERVICES": "", "ENABLED": "", "INI": ""}]   # where it was, and what the move ran
    assert not Path(str(lab.stamp) + ".moving").exists()


def test_a_patch_lands_inside_the_edition_and_the_way_back_goes_one_step_at_a_time(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0
    lab.ran()
    patched = lab.manifest(extra=f"patch.1={lab.c2} 2026-12-20 security kolibri's port\n", run="kiwix kolibri")   # the patch names the role it changes
    rc, verdict, log = lab.run("upgrade", patched)
    assert rc == 0, log
    assert lab.head() == (lab.c2, "fleet-edition") and lab.ran() == [f"kolibri {lab.c2[:7]}"]     # what this move reaches, of what the edition names
    assert lab.stamped()["COMMIT"] == lab.c2 and lab.stamped()["EDITION"] == "iiab-2026.12"
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and verdict.startswith("EDITION-ROLLBACK-OK"), log
    assert lab.head() == (lab.c1, "fleet-edition") and lab.ran() == [f"kolibri {lab.c1[:7]}"]   # what that move ran, run again
    assert lab.stamped()["COMMIT"] == lab.c1
    rc, verdict, log = lab.run("rollback")
    assert rc == 0, log
    assert lab.head() == (lab.c0, "master") and lab.ran() == [f"kiwix {lab.c0[:7]}"]
    assert not lab.stamp.exists()                                             # back where it was before its first edition
    rc, verdict, log = lab.run("rollback")
    assert rc == 1 and "records no move to return from" in verdict


def test_a_role_that_fails_returns_the_box_to_where_it_started(lab):
    rc, verdict, log = lab.run("upgrade", lab.manifest(), FAIL_ROLES=f"kiwix@{lab.c1[:7]}")      # fails under the edition only
    assert rc == 1 and verdict.startswith("EDITION-FAILED: role kiwix failed under iiab-2026.12; the box is back at"), log
    assert lab.head() == (lab.c0, "master")
    assert lab.ran() == [f"kiwix {lab.c1[:7]}", f"kiwix {lab.c0[:7]}"]       # tried under the edition, then run again from where it was
    assert not lab.stamp.exists() and not Path(str(lab.stamp) + ".moving").exists()


def test_a_way_back_that_fails_too_says_the_box_needs_a_hand(lab):
    rc, verdict, log = lab.run("upgrade", lab.manifest(), FAIL_ROLES="kiwix")                    # fails at both commits
    assert rc == 1 and "on the way back role kiwix failed too" in verdict and "fleet rollback runs the way back's roles again" in verdict, log
    assert lab.head() == (lab.c0, "master") and not lab.stamp.exists()       # the checkout is returned all the same
    lab.ran()
    rc, verdict, log = lab.run("upgrade", lab.manifest())
    assert rc == 1 and "stopped half way" in verdict                          # the way back is not finished: nothing moves forward over it
    assert lab.run("rollback")[0] == 0 and lab.ran() == [f"kiwix {lab.c0[:7]}"]   # the mended role run again where the box is
    assert lab.run("upgrade", lab.manifest())[0] == 1                         # the way back paused it
    assert lab.run("upgrade", lab.manifest(), RESUME=lab.pause())[0] == 0      # resumed by name
    lab.ran()
    rc, verdict, log = lab.run("upgrade", lab.manifest(extra=f"patch.1={lab.c2} 2026-12-20 security x\n", run="kiwix kolibri"), FAIL_ROLES=f"kolibri@{lab.c2[:7]}")
    assert rc == 1 and "the box is back at" in verdict, log
    assert lab.head() == (lab.c1, "fleet-edition") and lab.stamped()["COMMIT"] == lab.c1


def test_an_edition_cut_for_another_system_is_refused_untouched(lab):
    rc, verdict, log = lab.run("upgrade", lab.manifest(os_ver="debian-12"))
    assert rc == 1 and "was cut for debian-12; this box runs ubuntu-2404" in verdict
    assert lab.head() == (lab.c0, "master") and lab.ran() == []


def test_a_checkout_with_local_changes_or_on_another_branch_is_refused(lab):
    (lab.box / "roles/kiwix/tasks/main.yml").write_text("a hand's change\n")
    rc, verdict, log = lab.run("upgrade", lab.manifest())
    assert rc == 1 and "has local changes" in verdict
    _git(lab.box, "checkout", "-q", "--", ".")
    _git(lab.box, "checkout", "-q", "-b", "someones-branch")
    rc, verdict, log = lab.run("upgrade", lab.manifest())
    assert rc == 1 and "on branch someones-branch" in verdict and lab.ran() == []


def test_a_checkout_ahead_of_the_edition_is_not_moved_back(lab):
    _git(lab.box, "reset", "-q", "--hard", lab.c2)
    rc, verdict, log = lab.run("upgrade", lab.manifest())
    assert rc == 3 and verdict.startswith("EDITION-AHEAD: the checkout") and "is past iiab-2026.12" in verdict   # nothing to do, not a failure
    assert lab.head() == (lab.c2, "master") and not lab.stamp.exists()


def test_a_commit_the_fork_does_not_hold_is_refused(lab):
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit="f" * 40))
    assert rc == 1 and "is not on the fork" in verdict and lab.head() == (lab.c0, "master")


def test_the_content_set_counts_the_newer_versions_of_the_boxs_own_files_against_their_room(lab):
    """The set is the cut box's library: a file counts when the box holds a version of it (the file at
    another size, or the same name at another date); one it holds no version of is left."""
    shelf = lab.tmp / "library" / "zims"
    shelf.mkdir(parents=True)
    (shelf / "held.zim").write_bytes(b"x" * 10)
    (shelf / "ted_en_2025-01.zim").write_bytes(b"x")
    ok = lab.manifest(extra=f"content.{shelf}/held.zim=2026-11-01 10\ncontent.{shelf}/ted_en_2026-11.zim=2026-11-01 20\n"
                            f"content.{shelf}/wikipedia_en_2026-11.zim=2026-11-01 {10 ** 18}\ncontent.{shelf}/new/huge.zim=2026-11-01 {10 ** 18}\n")
    rc, verdict, log = lab.run("preflight", ok)
    assert rc == 0 and "content: 1 file(s) of iiab-2026.12's set not on this box yet" in log, log
    assert "content: 2 file(s) of iiab-2026.12's set are not part of this box's library" in log, log
    huge = lab.manifest(extra=f"content.{shelf}/ted_en_2026-12.zim=2026-11-01 {10 ** 18}\n")
    rc, verdict, log = lab.run("upgrade", huge)
    assert rc == 1 and "content set needs" in verdict and lab.head() == (lab.c0, "master")


def test_a_patch_of_the_boxs_own_edition_weighs_no_content(lab):
    """A security patch reaches a box whatever the room its library leaves: the set was weighed when the
    box took the edition."""
    shelf = lab.tmp / "library" / "zims"
    shelf.mkdir(parents=True)
    (shelf / "ted_en_2025-01.zim").write_bytes(b"x")
    assert lab.run("upgrade", lab.manifest())[0] == 0
    m = lab.manifest(extra=f"patch.1={lab.c2} 2026-12-20 security a fix\ncontent.{shelf}/ted_en_2026-12.zim=2026-11-01 {10 ** 18}\n",
                     run="kiwix kolibri")
    rc, verdict, log = lab.run("upgrade", m)
    assert rc == 0 and verdict.startswith("EDITION-OK") and lab.head()[0] == lab.c2, log
    assert "content: a patch of iiab-2026.12, the edition this box runs, carries no content" in log, log


def test_the_same_edition_again_keeps_the_way_back(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0
    before = lab.history()
    rc, verdict, log = lab.run("upgrade", lab.manifest(line="long", until="2028-06-30"))   # promoted: the same commit, a later end
    assert rc == 0 and "already" in verdict, log
    s = lab.stamped()
    assert (s["LINE"], s["UNTIL"], s["COMMIT"]) == ("long", "2028-06-30", lab.c1) and lab.history() == before


def test_a_move_that_stopped_half_way_is_refused_until_it_is_rolled_back(lab):
    Path(str(lab.stamp) + ".moving").write_text(f"DIRECTION=forward\nTO_COMMIT={lab.c1}\nFROM_COMMIT={lab.c0}\nFROM_BRANCH=master\nROLES=kiwix\n")
    _git(lab.box, "checkout", "-q", "-B", "fleet-edition", lab.c1)           # the power went after the checkout moved, in kiwix's run
    rc, verdict, log = lab.run("upgrade", lab.manifest())
    assert rc == 1 and "stopped half way" in verdict
    rc, verdict, log = lab.run("rollback")
    assert rc == 0, log
    assert lab.head() == (lab.c0, "master") and not Path(str(lab.stamp) + ".moving").exists() and not lab.stamp.exists()
    assert lab.ran() == [f"kiwix {lab.c0[:7]}"]                              # what it ran under the edition, run again where it went back to


def test_one_run_at_a_time(lab):
    import fcntl
    with open(lab.tmp / "release.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        rc, verdict, log = lab.run("upgrade", lab.manifest())
    assert rc == 1 and "another upgrade or rollback is running" in verdict and lab.head() == (lab.c0, "master")


def test_a_role_the_edition_names_is_reinstalled(lab):
    rc, verdict, log = lab.run("upgrade", lab.manifest(reinstall="kiwix"))
    assert rc == 0 and lab.ran() == [f"--reinstall kiwix {lab.c1[:7]}"], log
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and lab.ran() == [f"--reinstall kiwix {lab.c0[:7]}"], log     # installed again on the way back too: the old one, as it was


def test_three_moves_go_back_three_times(lab):
    c3 = lab.commit({"roles/kiwix/tasks/main.yml": "kiwix: 3\n"}, "c3")
    for extra in ("", f"patch.1={lab.c2} 2026-12-20 security a\n", f"patch.1={lab.c2} 2026-12-20 security a\npatch.2={c3} 2026-12-28 security b\n"):
        assert lab.run("upgrade", lab.manifest(extra=extra, run="kiwix kolibri"))[0] == 0
    assert lab.head() == (c3, "fleet-edition") and len(lab.history()) == 3
    for want, branch, stamped in ((lab.c2, "fleet-edition", lab.c2), (lab.c1, "fleet-edition", lab.c1), (lab.c0, "master", None)):
        rc, verdict, log = lab.run("rollback")
        assert rc == 0, log
        assert lab.head() == (want, branch) and (lab.stamped().get("COMMIT") if stamped else lab.stamped()) == (stamped or {})
    rc, verdict, log = lab.run("rollback")
    assert rc == 1 and "records no move to return from" in verdict


def test_a_manifest_value_is_data_never_a_command(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0
    marker = lab.tmp / "INJECTED"
    rc, verdict, log = lab.run("upgrade", lab.manifest(line=f";touch {marker};/e;s/x/y"))
    assert rc == 1 and "neither current nor long" in verdict and not marker.exists() and lab.stamped()["LINE"] == "current"
    rc, verdict, log = lab.run("upgrade", lab.manifest(run=f"kiwix;touch {marker}"))
    assert rc == 1 and "not a role's name" in verdict and not marker.exists()
    rc, verdict, log = lab.run("upgrade", lab.manifest(run="r*"))                 # never a file pattern, wherever the run starts
    assert rc == 1 and "not a role's name" in verdict and lab.head() == (lab.c1, "fleet-edition")


def test_the_edition_names_the_roles_a_move_runs_the_stages_first(lab):
    c3 = lab.commit({"roles/2-common/tasks/packages.yml": "packages: 2\n"}, "c3")
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=c3, run="kiwix 2-common nginx"))
    assert rc == 1 and "reaches kolibri, which iiab-2026.12 does not name" in verdict      # c2's default reaches kolibri: a list short of the move stops it
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=c3, run="kiwix 2-common nginx kolibri"))
    assert rc == 0, log
    assert lab.ran() == [f"2-common {c3[:7]}", f"kiwix {c3[:7]}", f"kolibri {c3[:7]}"]   # nginx is not on this box: named, and not installed by the move
    assert "role nginx, named by iiab-2026.12, is not installed here: not run" in log
    assert "reached kiwix kolibri nginx stage 2-common" in log
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and lab.ran() == [f"2-common {lab.c0[:7]}", f"kiwix {lab.c0[:7]}", f"kolibri {lab.c0[:7]}"], log


def test_a_move_cut_short_at_its_last_lines_is_put_right_by_the_rollback(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0                            # the move done; then its last line, the record's removal, did not happen
    Path(str(lab.stamp) + ".moving").write_text(f"DIRECTION=forward\nTO_COMMIT={lab.c1}\nFROM_COMMIT={lab.c0}\nFROM_BRANCH=master\nPOP=0001\nROLES=kiwix\nREINSTALL=\n")
    lab.ran()
    rc, verdict, log = lab.run("rollback")
    assert rc == 0, log
    assert lab.head() == (lab.c0, "master") and not lab.stamp.exists() and lab.history() == []   # the stamp and the slot put back with it
    assert lab.run("rollback")[1].endswith("($HISTORY is empty)".replace("$HISTORY", str(lab.stamp) + ".history"))


def test_a_move_killed_after_it_recorded_where_the_box_stood_is_put_right(lab):
    fakebin = lab.tmp / "fakebin"
    fakebin.mkdir()
    (fakebin / "date").write_text("#!/bin/bash\n"                                  # the stamp's own date is the moment the power goes
                                  'if [ "$1" = -u ]; then exec 9>&-; for p in $PPID $(ps -o ppid= -p $PPID); do\n'
                                  '  grep -q edition-run.sh /proc/$p/cmdline 2>/dev/null && kill -9 $p; done; exit 0; fi\n'
                                  'exec /bin/date "$@"\n')
    (fakebin / "date").chmod(0o755)
    rc, verdict, log = lab.run("upgrade", lab.manifest(), PATH=f"{fakebin}:{os.environ['PATH']}")
    assert rc != 0 and Path(str(lab.stamp) + ".moving").exists() and len(lab.history()) == 1 and not lab.stamp.exists(), log
    lab.ran()
    rc, verdict, log = lab.run("rollback")
    assert rc == 0, log
    assert lab.head() == (lab.c0, "master") and not lab.stamp.exists() and lab.history() == [] and lab.ran() == [f"kiwix {lab.c0[:7]}"]


def test_a_way_back_is_never_to_an_edition_by_name(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0
    rc, verdict, log = lab.run("rollback", lab.manifest("iiab-2026.09", commit=lab.c0, until="2027-03-31"))
    assert rc == 1 and "one move at a time" in verdict and lab.head() == (lab.c1, "fleet-edition")


def test_a_way_back_that_failed_is_finished_by_the_next_rollback(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0
    lab.ran()
    rc, verdict, log = lab.run("rollback", FAIL_ROLES=f"kiwix@{lab.c0[:7]}")
    assert rc == 1 and "did not finish" in verdict and Path(str(lab.stamp) + ".moving").exists()
    assert lab.stamped()["COMMIT"] == lab.c1                                 # the stamp still says where the box last stood whole
    lab.ran()
    rc, verdict, log = lab.run("rollback")
    assert rc == 0, log
    assert lab.ran() == [f"kiwix {lab.c0[:7]}"] and lab.head() == (lab.c0, "master") and not lab.stamp.exists()
    assert not Path(str(lab.stamp) + ".moving").exists() and lab.history() == []


def test_a_box_installed_at_an_editions_tag_takes_it_and_returns_to_it(lab):
    _git(lab.box, "fetch", "-q", "origin")
    _git(lab.box, "checkout", "-q", "--detach", lab.c1)                      # git clone --branch iiab-2026.12: a detached checkout
    rc, verdict, log = lab.run("upgrade", lab.manifest())
    assert rc == 0 and lab.ran() == [] and lab.stamped()["COMMIT"] == lab.c1, log
    assert lab.run("upgrade", lab.manifest(extra=f"patch.1={lab.c2} 2026-12-20 security a\n", run="kiwix kolibri"))[0] == 0
    assert lab.run("rollback")[0] == 0 and lab.run("rollback")[0] == 0
    assert lab.head() == (lab.c1, "HEAD") and not lab.stamp.exists()


def test_a_box_on_no_edition_takes_the_plain_manifest_only_at_its_tag(lab):
    rc, verdict, log = lab.run("upgrade", lab.manifest(from_=None))
    assert rc == 1 and "a box on no edition is moved by the hub" in verdict and lab.head() == (lab.c0, "master")
    _git(lab.box, "fetch", "-q", "origin")
    _git(lab.box, "checkout", "-q", "--detach", lab.c1)                      # installed at the tag
    rc, verdict, log = lab.run("upgrade", lab.manifest(from_=None))
    assert rc == 0 and lab.stamped()["COMMIT"] == lab.c1, log


def test_a_copy_made_for_another_box_is_refused(lab):
    rc, verdict, log = lab.run("upgrade", lab.manifest(from_="iiab-2026.09"))
    assert rc == 1 and "this copy of iiab-2026.12 is for a box on iiab-2026.09" in verdict and lab.head() == (lab.c0, "master")


def test_the_editions_own_record_says_which_box_it_moves(lab):
    assert lab.run("upgrade", lab.manifest("iiab-2026.09"))[0] == 0              # the box now on iiab-2026.09 at c1
    lab.ran()
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=lab.c2, previous="iiab-2026.06", from_=None, run="kolibri"))
    assert rc == 1 and "records no move from iiab-2026.09" in verdict           # not the edition its line had before
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=lab.c2, previous="iiab-2026.09", from_=None, run="kolibri"))
    assert rc == 0 and lab.ran() == [f"kolibri {lab.c2[:7]}"], log
    rc, verdict, log = lab.run("upgrade", lab.manifest("iiab-2026.06", commit=lab.c2, previous="none", from_=None))
    assert rc == 3 and verdict.startswith("EDITION-AHEAD: this box runs iiab-2026.12, newer than iiab-2026.06")


def test_the_long_lines_jump_runs_its_own_lists(lab):
    assert lab.run("upgrade", lab.manifest("iiab-2025.06", line="long"))[0] == 0
    lab.ran()
    jump = lab.manifest(commit=lab.c2, line="long", previous="iiab-2026.09", from_=None, run="nginx",
                        extra="previous.long=iiab-2025.06\nrun.long=kiwix kolibri\nreinstall.long=\n")
    rc, verdict, log = lab.run("upgrade", jump)
    assert rc == 0 and lab.ran() == [f"kolibri {lab.c2[:7]}"], log              # of the long line's lists, what this jump reaches


def test_a_reinstall_that_failed_half_way_is_finished_by_the_next_rollback(lab):
    rr = lab.tmp / "runrole"
    rr.write_text('#!/bin/bash\nstate="%s"\nflag=""; [ "$1" = --reinstall ] && { flag=1; shift; }\nv=$1\n'      # runrole's own handling of the state file
                  'echo "${flag:+--reinstall }$1 $(git rev-parse --short HEAD)" >> "%s"\n'
                  'if [ -n "$flag" ]; then grep -q "^${v}_" "$state" || { echo "has no line(s)"; exit 1; }; sed -i "/^${v}_/d" "$state"; fi\n'
                  'for f in $FAIL_ROLES; do [ "$f" = "$1" ] || [ "$f" = "$1@$(git rev-parse --short HEAD)" ] && exit 2; done\n'
                  'grep -q "^${v}_installed" "$state" || echo "${v}_installed: True" >> "$state"\nexit 0\n' % (lab.etc / "iiab_state.yml", lab.calls))
    rc, verdict, log = lab.run("upgrade", lab.manifest(reinstall="kiwix"), FAIL_ROLES="kiwix")   # fails under the edition and on the way back
    assert rc == 1 and "failed too" in verdict, log
    lab.ran()
    rc, verdict, log = lab.run("rollback")                                      # mended: a plain run installs it again, its lines being gone
    assert rc == 0 and lab.ran() == [f"kiwix {lab.c0[:7]}"] and "kiwix_installed: True" in (lab.etc / "iiab_state.yml").read_text(), log


def test_the_way_back_returns_to_where_the_box_stood(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0                            # on the edition at c1
    _git(lab.box, "checkout", "-q", "master")
    _git(lab.box, "reset", "-q", "--hard", lab.c2)                               # then kept by hand on master, a commit further on
    c3 = lab.commit({"roles/kiwix/tasks/main.yml": "kiwix: 3\n"}, "c3")
    assert lab.run("upgrade", lab.manifest(commit=c3, extra=f"patch.1={c3} 2026-12-28 security x\n"))[0] == 0
    assert lab.run("rollback")[0] == 0
    assert lab.head() == (lab.c2, "master") and lab.stamped()["COMMIT"] == lab.c1     # where it stood, with the stamp it had


def test_a_stage_named_to_be_installed_again_is_run(lab):
    c3 = lab.commit({"roles/2-common/tasks/main.yml": "x: 1\n"}, "c3")
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=c3, run="kiwix kolibri", reinstall="2-common"))
    assert rc == 0 and lab.ran() == [f"2-common {c3[:7]}", f"kiwix {c3[:7]}", f"kolibri {c3[:7]}"], log


REACH = Path(__file__).resolve().parent.parent / "edition-reach.py"


def _reach(lab, since, until):
    r = subprocess.run(["python3", str(REACH), str(lab.seed), since, until], capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout.split("\n")[:-1]


def test_a_box_that_missed_its_editions_patch_needs_the_patchs_roles_too(lab):
    assert lab.run("upgrade", lab.manifest("iiab-2026.09"))[0] == 0             # on iiab-2026.09 at its cut, c1; its patch c2 (kolibri) never taken
    lab.ran()
    c3 = lab.commit({"roles/kiwix/tasks/main.yml": "kiwix: 3\n"}, "c3")       # the next edition: only kiwix changed since the patch
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=c3, previous="iiab-2026.09", from_=None, run="kiwix"))
    assert rc == 1 and "reaches kolibri" in verdict and lab.head() == (lab.c1, "fleet-edition")
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=c3, from_="iiab-2026.09", run="kolibri kiwix"))   # the hub's copy: its whole path
    assert rc == 0 and sorted(lab.ran()) == [f"kiwix {c3[:7]}", f"kolibri {c3[:7]}"], log


def test_what_a_change_reaches_counts_a_default_changed_inside_and_a_chain_of_includes(lab):
    base = lab.commit({"vars/default_vars.yml": "kolibri_port: 8009\nwatchdog:\n  - sshd\nrun_dir: >-\n  /run/a\n",
                       "roles/monit/tasks/main.yml": "w: '{{ watchdog }}'\n", "roles/www_options/tasks/main.yml": "d: '{{ run_dir }}'\n",
                       "roles/helper-a/tasks/main.yml": "a: 1\n", "roles/helper-b/tasks/main.yml": "- include_role:\n    name: helper-a\n",
                       "roles/app/tasks/main.yml": "- include_role:\n    name: helper-b\n", "roles/7-edu-apps/tasks/main.yml": "- include_role:\n    name: app\n"}, "base")
    c3 = lab.commit({"vars/default_vars.yml": "kolibri_port: 8009\nwatchdog:\n  - sshd\n  - httpd\nrun_dir: >-\n  /run/b\n",
                     "roles/helper-a/tasks/main.yml": "a: 2\n"}, "c3")
    rc, out = _reach(lab, base, c3)
    assert rc == 0 and out == ["app", "helper-a", "helper-b", "monit", "www_options"]   # inside a list and a folded value; includes followed; no stage
    c4 = lab.commit({"roles/7-edu-apps/tasks/main.yml": "x: 2\n", "roles/0-init/tasks/main.yml": "y: 1\n", "roles/0-DEPRECATED-ROLES/kalite/x": "z\n"}, "c4")
    assert _reach(lab, c3, c4) == (0, ["stage 0-init", "stage 7-edu-apps"])          # 0-init a stage of its own; the retired roles nowhere
    assert _reach(lab, "f" * 40, c4)[0] == 2


def test_a_box_at_the_tag_takes_its_editions_patch(lab):
    _git(lab.box, "fetch", "-q", "origin")
    _git(lab.box, "checkout", "-q", "--detach", lab.c1)                      # installed at the tag, before the patch came
    rc, verdict, log = lab.run("upgrade", lab.manifest(from_=None, run="kiwix kolibri", extra=f"patch.1={lab.c2} 2026-12-20 security a\n"))
    assert rc == 0 and lab.head() == (lab.c2, "fleet-edition") and lab.ran() == [f"kolibri {lab.c2[:7]}"], log


def test_the_way_back_to_master_puts_master_where_the_box_stood(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0                            # master at c0, the box on the edition at c1
    _git(lab.box, "branch", "-q", "-f", "master", lab.c2)                        # master moved by hand since
    assert lab.run("rollback")[0] == 0
    assert lab.head() == (lab.c0, "master") and not lab.stamp.exists()


PY310 = "/root/.local/share/uv/python/cpython-3.10-linux-x86_64-gnu/bin/python3.10"


def test_a_box_at_the_tag_of_a_later_edition_takes_it_without_the_hubs_copy(lab):
    _git(lab.box, "fetch", "-q", "origin")
    _git(lab.box, "checkout", "-q", "--detach", lab.c1)                      # installed at iiab-2026.12's tag; the line had an edition before
    rc, verdict, log = lab.run("upgrade", lab.manifest(from_=None, previous="iiab-2026.09"))
    assert rc == 0 and lab.stamped()["EDITION"] == "iiab-2026.12", log


def test_a_changed_stage_left_on_purpose_is_left(lab):
    c3 = lab.commit({"roles/2-common/tasks/packages.yml": "packages: 2\n"}, "c3")
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=c3, run="kiwix kolibri", extra="left=2-common\n"))
    assert rc == 0 and lab.ran() == [f"kiwix {c3[:7]}", f"kolibri {c3[:7]}"], log


def test_a_named_stage_runs_only_when_its_move_reaches_it(lab):
    assert lab.run("upgrade", lab.manifest(run="kiwix 2-common"))[0] == 0     # c0 -> c1: no stage changed, nothing outside the roles
    assert lab.ran() == [f"kiwix {lab.c1[:7]}"]
    c3 = lab.commit({"scripts/iiab-network": "#!/bin/sh\n"}, "c3")           # a script the stage installs
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=c3, run="kiwix kolibri 2-common", extra=f"patch.1={c3} 2026-12-20 security x\n"))
    assert rc == 0 and lab.ran()[0] == f"2-common {c3[:7]}", log


def test_a_mention_of_a_roles_name_is_not_an_include(lab):
    base = lab.commit({"roles/kiwix/tasks/main.yml": "- include_tasks: nginx.yml\n", "roles/kolibri/tasks/main.yml": "- include_role:\n    name: nginx\n"}, "base")
    c3 = lab.commit({"roles/nginx/tasks/main.yml": "nginx: 3\n"}, "c3")
    rc, out = _reach(lab, base, c3)
    assert rc == 0 and out == ["kolibri", "nginx"]                            # kiwix only names a file called nginx.yml


def test_the_reading_falls_back_to_a_python_that_has_pyyaml(lab):
    import shutil
    if not Path(PY310).exists() or subprocess.run([PY310, "-c", "import yaml"]).returncode == 0:
        pytest.skip("no Python without PyYAML here to stand for a box's system Python")
    rc, verdict, log = lab.run("upgrade", lab.manifest(), REACH_PYTHONS=f"{PY310} {shutil.which('python3')}")
    assert rc == 0, log
    assert lab.run("rollback")[0] == 0
    rc, verdict, log = lab.run("upgrade", lab.manifest(), REACH_PYTHONS=PY310, RESUME=lab.pause())
    assert rc == 1 and "no Python with PyYAML" in verdict


def test_a_rollback_started_at_a_console_never_waits_on_the_keyboard(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0
    e = {**os.environ, "MODE": "rollback", "CHECKOUT": str(lab.box), "STAMP": str(lab.stamp), "IIAB_ENV": str(lab.etc / "iiab.env"),
         "IIAB_STATE": str(lab.etc / "iiab_state.yml"), "RUNROLE": str(lab.tmp / "runrole"), "LOG": str(lab.log), "LOCK": str(lab.tmp / "release.lock"),
         "ROOT_FLOOR_GB": "0", "SYSTEMCTL": str(lab.tmp / "systemctl"), "IIAB_INI": str(lab.etc / "iiab.ini"), "LOCAL_VARS": str(lab.etc / "local_vars.yml")}
    proc = subprocess.Popen(["bash", str(SCRIPT)], env=e, stdin=subprocess.PIPE)            # stdin left open, as a terminal's is
    try:
        assert proc.wait(timeout=60) == 0
    finally:
        proc.kill()
        proc.stdin.close()
    assert lab.head() == (lab.c0, "master")


def _units(lab, **units):
    for name, state in units.items():
        (lab.units / name.replace("_", "-")).write_text(state + "\n")


def _unit(lab, name):
    return (lab.units / name).read_text().strip()


def test_a_service_a_role_turned_off_is_turned_back_on_both_ways(lab):
    _units(lab, **{"mariadb.service": "enabled running", "nginx.service": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(), OFF_ROLES="kiwix:mariadb.service")       # runrole kiwix turns MariaDB off
    assert rc == 0 and verdict.startswith("EDITION-OK"), log
    assert _unit(lab, "mariadb.service") == "enabled running" and "service mariadb.service, on when the move started" in log
    rc, verdict, log = lab.run("rollback", OFF_ROLES="kiwix:mariadb.service")
    assert rc == 0 and _unit(lab, "mariadb.service") == "enabled running", log
    assert lab.head() == (lab.c0, "master")


def test_a_service_that_was_not_on_is_left_as_it_was(lab):
    _units(lab, **{"apt-daily.service": "static running", "matomo-old.service": "enabled stopped"})   # run by a timer; stopped by hand
    rc, verdict, log = lab.run("upgrade", lab.manifest(), OFF_ROLES="kiwix:apt-daily.service")
    assert rc == 0, log
    assert _unit(lab, "apt-daily.service") == "disabled stopped" and _unit(lab, "matomo-old.service") == "enabled stopped"
    assert not [c for c in (lab.units.parent / "units.calls").read_text().splitlines() if c.startswith("enable")]


def test_a_service_that_will_not_start_again_fails_the_move_and_returns_the_box(lab):
    _units(lab, **{"mariadb.service": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(), OFF_ROLES=f"kiwix:mariadb.service", NOSTART="mariadb.service")
    assert rc == 1 and "service mariadb.service (on when the move started, it would not start again) failed under iiab-2026.12" in verdict, log
    assert lab.head()[0] == lab.c0 and not lab.stamped()


def test_a_move_stopped_half_way_is_finished_with_the_services_it_found(lab):
    _units(lab, **{"mariadb.service": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(run="kiwix kolibri", commit=lab.c2), OFF_ROLES="kiwix:mariadb.service", KILL_AT="kolibri")
    assert rc != 0 and _unit(lab, "mariadb.service") == "disabled stopped"           # killed after kiwix turned it off
    moving = Path(str(lab.stamp) + ".moving").read_text()
    assert "SERVICES=mariadb.service" in moving
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and _unit(lab, "mariadb.service") == "enabled running", log
    assert lab.head() == (lab.c0, "master")



def test_a_named_stage_whose_own_directory_changed_runs_with_nothing_outside_the_roles(lab):
    assert lab.run("upgrade", lab.manifest(commit=lab.c2, run="kiwix kolibri"))[0] == 0
    lab.ran()
    c3 = lab.commit({"roles/3-base-server/tasks/main.yml": "stage: 2\n", "roles/4-server-options/tasks/main.yml": "stage: 1\n"}, "c3")
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=lab.c2, run="kiwix kolibri 3-base-server 4-server-options",
                                                       extra=f"patch.1={c3} 2026-12-20 security x\n", from_=None))
    assert rc == 0 and lab.ran() == [f"3-base-server {c3[:7]}", f"4-server-options {c3[:7]}"], log      # both stages, nothing outside


def test_a_change_confined_to_0_init_is_named_and_run(lab):
    assert lab.run("upgrade", lab.manifest(commit=lab.c2, run="kiwix kolibri"))[0] == 0
    lab.ran()
    c3 = lab.commit({"roles/0-init/tasks/main.yml": "init: 2\n"}, "c3")
    patch = f"patch.1={c3} 2026-12-20 security x\n"
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=lab.c2, run="kiwix kolibri", extra=patch, from_=None))
    assert rc == 1 and "reaches 0-init" in verdict                                           # not named: refused
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=lab.c2, run="kiwix kolibri 0-init", extra=patch, from_=None))
    assert rc == 0 and lab.ran() == [f"0-init {c3[:7]}"], log


def test_a_file_moved_between_roles_or_named_outside_ascii_reaches_its_roles(lab):
    base = lab.commit({"roles/kiwix/files/shared.conf": "a long enough line for git to see a rename\n" * 4}, "base")
    (lab.seed / "roles/kolibri/files").mkdir(parents=True)
    _git(lab.seed, "mv", "roles/kiwix/files/shared.conf", "roles/kolibri/files/shared.conf")       # moved between roles
    c3 = lab.commit({}, "c3")
    assert _reach(lab, base, c3) == (0, ["kiwix", "kolibri"])
    c4 = lab.commit({"roles/nginx/files/caf\u00e9.txt": "b\n"}, "c4")
    assert _reach(lab, c3, c4) == (0, ["nginx"])


def test_a_box_with_a_move_stopped_half_way_is_never_called_past_its_edition(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0
    lab.stamp.write_text(lab.stamp.read_text().replace("EDITION=iiab-2026.12", "EDITION=iiab-2027.03"))
    Path(str(lab.stamp) + ".moving").write_text("DIRECTION=forward\n")
    rc, verdict, log = lab.run("upgrade", lab.manifest(from_=None))
    assert rc == 1 and "a move stopped half way" in verdict



def test_a_rollback_leaves_off_a_service_the_move_it_undoes_turned_on(lab):
    _units(lab, **{"kiwix-extra.service": "disabled stopped", "mariadb.service": "enabled running"})
    env = {"ON_AT": f"kiwix@{lab.c1[:7]}:kiwix-extra.service", "OFF_AT": f"kiwix@{lab.c0[:7]}:kiwix-extra.service kiwix@{lab.c0[:7]}:mariadb.service"}
    assert lab.run("upgrade", lab.manifest(), **env)[0] == 0 and _unit(lab, "kiwix-extra.service") == "enabled running"
    rc, verdict, log = lab.run("rollback", **env)
    assert rc == 0 and lab.head() == (lab.c0, "master"), log
    assert _unit(lab, "kiwix-extra.service") == "disabled stopped"                 # as the older role leaves it
    assert _unit(lab, "mariadb.service") == "enabled running"                      # on before the move and when the way back began


def test_a_move_that_fails_both_ways_still_turns_back_on_what_its_roles_turned_off(lab):
    _units(lab, **{"mariadb.service": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(run="kiwix kolibri", commit=lab.c2), OFF_ROLES="kiwix:mariadb.service", FAIL_ROLES="kolibri")
    assert rc == 1 and "on the way back role kolibri failed too" in verdict and Path(str(lab.stamp) + ".moving").exists()
    assert _unit(lab, "mariadb.service") == "enabled running", log


def test_every_service_is_tried_when_one_will_not_start(lab):
    _units(lab, **{"apache2.service": "enabled running", "mariadb.service": "enabled running", "nginx.service": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(), OFF_ROLES="kiwix:apache2.service kiwix:mariadb.service kiwix:nginx.service",
                               NOSTART="apache2.service nginx.service")
    assert rc == 1 and "services apache2.service nginx.service (on when the move started, they would not start again)" in verdict, log
    assert _unit(lab, "mariadb.service") == "enabled running"


def test_a_unit_name_never_reaches_systemctl_as_an_option(lab):
    _units(lab, **{"-h.service": "enabled running", "mariadb.service": "enabled running"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(), OFF_ROLES="kiwix:-h.service kiwix:mariadb.service")
    assert rc == 0, log
    calls = (lab.units.parent / "units.calls").read_text().splitlines()
    assert "enable --now -- mariadb.service" in calls and not [c for c in calls if "-h.service" in c]


def test_a_role_left_only_on_the_long_lines_jump_is_not_left_on_a_step(lab):
    rc, verdict, log = lab.run("preflight", lab.manifest(run="kolibri", extra="left.long=kiwix\n"))
    assert rc == 1 and "reaches kiwix" in verdict


def test_a_file_name_with_a_quote_a_tab_or_a_colon_reaches_its_role(lab):
    base = lab.commit({"roles/kiwix/files/plain": "a\n"}, "base")
    c3 = lab.commit({'roles/kiwix/files/a"b': "1\n", "roles/kolibri/files/tab\tname": "2\n", "roles/nginx/files/a:b.conf": "3\n"}, "c3")
    assert _reach(lab, base, c3) == (0, ["kiwix", "kolibri", "nginx"])



def test_a_rollback_of_a_patch_leaves_off_a_service_the_patch_turned_on(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0                              # on iiab-2026.12: the next slot is written from a stamp
    c3 = lab.commit({"roles/kiwix/tasks/main.yml": "kiwix: 3\n"}, "c3")
    _units(lab, **{"kiwix-extra.service": "disabled stopped"})
    env = {"ON_AT": f"kiwix@{c3[:7]}:kiwix-extra.service", "OFF_AT": f"kiwix@{lab.c1[:7]}:kiwix-extra.service"}
    rc, verdict, log = lab.run("upgrade", lab.manifest(run="kiwix kolibri", extra=f"patch.1={c3} 2026-12-20 security x\n", from_=None), **env)   # c3 is on c2
    assert rc == 0 and _unit(lab, "kiwix-extra.service") == "enabled running", log
    assert lab.history()[-1]["SERVICES"] == ""
    rc, verdict, log = lab.run("rollback", **env)
    assert rc == 0 and lab.head()[0] == lab.c1 and _unit(lab, "kiwix-extra.service") == "disabled stopped", log
    assert "SERVICES" not in lab.stamped()                                         # the stamp put back carries no slot's lines



def test_a_way_back_that_ends_leaves_a_hold_and_a_move_forward_removes_it(lab):
    hold = Path(str(lab.stamp) + ".hold")
    assert lab.run("upgrade", lab.manifest())[0] == 0 and not hold.exists()
    assert lab.run("rollback")[0] == 0
    first = dict(line.split("=", 1) for line in hold.read_text().splitlines())
    assert re.fullmatch(r"[0-9a-f]{12}", first["ID"]) and first["SINCE"].startswith("20")
    assert lab.run("upgrade", lab.manifest(), RESUME=first["ID"])[0] == 0 and not hold.exists()
    assert lab.run("rollback")[0] == 0
    assert dict(line.split("=", 1) for line in hold.read_text().splitlines())["ID"] != first["ID"]     # each pause its own
    probe = next(ln for ln in (SCRIPT.parent / "fleet-probe").read_text().splitlines() if ln.startswith('echo "edition_hold='))
    said = lambda: subprocess.run(["bash", "-c", probe], env={"PATH": "/usr/bin:/bin", "EDITION_STAMP": str(lab.stamp)}, capture_output=True, text=True).stdout.strip()   # noqa: E731
    assert said() == "edition_hold=" + dict(line.split("=", 1) for line in hold.read_text().splitlines())["ID"]
    hold.write_text("SINCE=x\n")
    assert said() == "edition_hold=held"
    hold.unlink()
    assert said() == "edition_hold="



def _ini(lab, text):
    (lab.etc / "iiab.ini").write_text(text)


def test_a_socket_or_timer_on_and_a_unit_enabled_but_not_running_are_kept(lab):
    _units(lab, **{"kiwix.socket": "enabled running", "backup.timer": "enabled running", "mariadb.service": "enabled stopped"})
    rc, verdict, log = lab.run("upgrade", lab.manifest(), OFF_ROLES="kiwix:kiwix.socket kiwix:backup.timer kiwix:mariadb.service")
    assert rc == 0, log
    assert _unit(lab, "kiwix.socket") == "enabled running" and _unit(lab, "backup.timer") == "enabled running"
    assert _unit(lab, "mariadb.service") == "enabled stopped"                          # enabled again, never started
    assert "unit kiwix.socket, on when the move started" in log and "enabled again, not started" in log




def test_an_enabled_line_of_iiab_ini_the_roles_turned_off_is_put_back(lab):
    _ini(lab, "[mysql]\nmysql_enabled = True\n[kiwix]\nkiwix_enabled = True\n")
    rc, verdict, log = lab.run("upgrade", lab.manifest(), INI_OFF="kiwix:mysql_enabled")
    assert rc == 0 and "mysql_enabled = True" in (lab.etc / "iiab.ini").read_text() and "put back" in log, log
    assert lab.run("rollback", INI_OFF="kiwix:mysql_enabled")[0] == 0 and "mysql_enabled = True" in (lab.etc / "iiab.ini").read_text()




def test_a_move_that_fails_and_returns_the_box_pauses_it(lab):
    rc, verdict, log = lab.run("upgrade", lab.manifest(), FAIL_ROLES=f"kiwix@{lab.c1[:7]}")
    assert rc == 1 and verdict.endswith("and paused"), log
    hold = dict(line.split("=", 1) for line in Path(str(lab.stamp) + ".hold").read_text().splitlines())
    assert re.fullmatch(r"[0-9a-f]{12}", hold["ID"]) and hold["WHY"] == "role kiwix failed under iiab-2026.12"


def test_a_way_back_whose_pause_cannot_be_written_keeps_the_record_of_the_move(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0
    Path(str(lab.stamp) + ".hold.new").mkdir()                                         # the pause cannot be written
    rc, verdict, log = lab.run("rollback")
    assert rc == 1 and "its pause could not be written" in verdict
    assert Path(str(lab.stamp) + ".moving").exists() and lab.head() == (lab.c0, "master")   # back, and the box takes nothing
    Path(str(lab.stamp) + ".hold.new").rmdir()
    assert lab.run("rollback")[0] == 0 and Path(str(lab.stamp) + ".hold").exists() and not Path(str(lab.stamp) + ".moving").exists()


def test_a_paused_box_moves_only_when_told_its_pauses_id(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0 and lab.run("rollback")[0] == 0
    pause = lab.pause()
    lab.ran()
    for mode, env in (("preflight", {}), ("upgrade", {}), ("upgrade", {"RESUME": "ffffffffffff"})):
        rc, verdict, log = lab.run(mode, lab.manifest(), **env)
        assert rc == 1 and f"paused (pause {pause}: a way back to" in verdict and "nothing was touched" in verdict, verdict
    assert lab.ran() == [] and lab.head() == (lab.c0, "master")
    rc, verdict, log = lab.run("upgrade", lab.manifest(), RESUME=pause)
    assert rc == 0 and f"resumed by name (pause {pause})" in log and not lab.pause()
    Path(str(lab.stamp) + ".hold").write_text("SINCE=x\n")                                  # a pause without an ID: the box only
    rc, verdict, log = lab.run("upgrade", lab.manifest(), RESUME="held")
    assert rc == 1 and "pause without an ID" in verdict and "fleet-agent resume on the box" in verdict


def test_a_run_reads_a_copy_of_its_manifest_of_its_own(lab):
    """A manifest put in place by a later run, while this one is reading its own, is not read half way."""
    m = lab.manifest()
    fake_py = lab.tmp / "py-that-swaps"
    fake_py.write_text(f'#!/bin/bash\nprintf "content./nowhere/x=2026-01-01 999999999999999\\n" >> "{m}"\nexec python3 "$@"\n')
    fake_py.chmod(0o755)
    rc, verdict, log = lab.run("preflight", m, REACH_PYTHONS=str(fake_py), TMPDIR=str(lab.tmp))
    assert rc == 0 and verdict == "EDITION-PREFLIGHT-OK", log                                # the swap after the copy is not this run's
    assert not list(lab.tmp.glob("edition-manifest.*"))                                    # and the copy is gone


def test_a_rollback_keeps_enabled_a_unit_on_before_the_move_that_failed_since(lab):
    _units(lab, **{"mariadb.service": "enabled running"})
    assert lab.run("upgrade", lab.manifest())[0] == 0
    (lab.units / "mariadb.service").write_text("enabled stopped\n")                         # it crashed after the move
    rc, verdict, log = lab.run("rollback", OFF_AT=f"kiwix@{lab.c0[:7]}:mariadb.service")   # the older role, alone, disables it
    assert rc == 0 and _unit(lab, "mariadb.service") == "enabled stopped", log            # enabled again, not started


def test_a_slot_an_earlier_script_wrote_with_retired_units_brings_them_back_on_the_way_back(lab):
    _units(lab, **{"oldsvc.service": "enabled running"})
    assert lab.run("upgrade", lab.manifest())[0] == 0
    slot = sorted(Path(str(lab.stamp) + ".history").glob("[0-9]*"))[-1]
    slot.write_text(slot.read_text() + "RETIRED=oldsvc.service\n")                      # as the script before this one wrote it
    (lab.units / "oldsvc.service").write_text("disabled stopped\n")                       # as that move left it
    assert lab.run("rollback")[0] == 0 and _unit(lab, "oldsvc.service") == "enabled running"


def _hardening_patch(lab):
    """hardening (fail2ban, an sshd drop-in) applied whole on the box, recording nothing in the state file; a fix to it after."""
    lab.c0 = lab.commit({"roles/hardening/tasks/main.yml": "fail2ban: 1\n"}, "hardening as applied")
    _git(lab.box, "fetch", "-q", "origin")
    _git(lab.box, "reset", "-q", "--hard", lab.c0)
    fix = lab.commit({"roles/hardening/tasks/main.yml": "fail2ban: 2\n"}, "fix")
    lab.stamp.write_text(f"EDITION=iiab-2026.12\nLINE=current\nUNTIL=2027-06-30\nCOMMIT={lab.c0}\nAPPLIED=x\n")
    return fix


def test_a_role_that_writes_no_installed_line_runs_wherever_a_move_reaches_it(lab):
    fix = _hardening_patch(lab)
    m = lab.manifest(commit=lab.c0, run="hardening", extra=f"patch.1={fix} 2026-12-20 security sshd fix\n", from_=None)
    rc, verdict, log = lab.run("upgrade", m)
    assert rc == 0 and verdict.startswith("EDITION-OK") and lab.stamped()["COMMIT"] == fix, log
    assert lab.ran() == [f"hardening {fix[:7]}"], log


def test_a_role_that_writes_no_installed_line_reached_and_not_named_stops_the_move(lab):
    fix = _hardening_patch(lab)
    m = lab.manifest(commit=lab.c0, run="kiwix", extra=f"patch.1={fix} 2026-12-20 security sshd fix\n", from_=None)
    rc, verdict, log = lab.run("upgrade", m)
    assert rc == 1 and "reaches hardening" in verdict and "nothing was touched" in verdict, log
    assert lab.head()[0] == lab.c0 and lab.ran() == []


def test_a_stage_installs_nothing_the_box_never_installed_and_keeps_the_installs_stage(lab):
    """A stage includes every role its settings ask for and installs those not installed, and writes its own
    number as the install's STAGE: run with the roles this box never installed held back, STAGE put back."""
    (lab.etc / "iiab.env").write_text("IIAB_RELEASE=8.3\nOS_VER=ubuntu-2404\nSTAGE=9\n")
    rr = lab.tmp / "runrole"
    rr.write_text(rr.read_text().replace("exit 0\n", "") + 'echo "$1 extra=${RUNROLE_EXTRA_VARS:-}" >> "@EXTRA@"\n'
                  'case "$1" in [0-9]-*) sed -i "s/^STAGE=.*/STAGE=${1%%-*}/" "@ENV@" ;; esac\nexit 0\n'
                  .replace("@EXTRA@", str(lab.tmp / "extra")).replace("@ENV@", str(lab.etc / "iiab.env")))
    stage = lab.commit({"roles/3-base-server/tasks/main.yml": "stage: 2\n"}, "the stage changed")
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=stage, run="3-base-server kiwix kolibri"))
    assert rc == 0 and verdict.startswith("EDITION-OK"), log
    said = dict(ln.split(" extra=") for ln in (lab.tmp / "extra").read_text().splitlines())
    assert said["3-base-server"] == '"nginx_install":False,"nginx_enabled":False,' and said["kiwix"] == "" and said["kolibri"] == "", said   # nginx: never installed here
    assert "STAGE=9\n" in (lab.etc / "iiab.env").read_text() and "STAGE in iiab.env, 9 when the move started, was set to 3" in log, log


def test_a_rollback_keeps_on_a_unit_enabled_before_the_move_and_started_since(lab):
    """MariaDB enabled but failed when the move started; a person starts it after the move; the way back's
    roles turn it off: enabled before the move and on when the way back began, it is on again after it."""
    (lab.units / "mariadb.service").write_text("enabled stopped\n")
    (lab.units / "kiwix-serve.service").write_text("enabled running\n")
    assert lab.run("upgrade", lab.manifest())[0] == 0
    (lab.units / "mariadb.service").write_text("enabled running\n")
    rc, verdict, log = lab.run("rollback", OFF_ROLES="kiwix:mariadb.service")
    assert rc == 0 and verdict.startswith("EDITION-ROLLBACK-OK"), log
    assert (lab.units / "mariadb.service").read_text().split() == ["enabled", "running"], log


def test_a_move_cut_during_its_git_checkout_is_finished_by_the_rollback(lab):
    """The record written, then git's checkout cut half way by a power cut: some of the edition's files on
    disk, HEAD still the old commit, git's lock left. The way back puts the checkout back, by force."""
    moving = Path(str(lab.stamp) + ".moving")
    moving.write_text(f"DIRECTION=forward\nTO_COMMIT={lab.c1}\nFROM_COMMIT={lab.c0}\nFROM_BRANCH=master\nPOP=0001\nROLES=kiwix\nREINSTALL=\n"
                      "SERVICES=\nENABLED=\n")
    (lab.box / "roles/kiwix/tasks/main.yml").write_text("kiwix: 2\n")
    (lab.box / ".git" / "index.lock").write_text("")
    rc, verdict, log = lab.run("upgrade", lab.manifest())
    assert rc == 1 and "stopped half way" in verdict, log                                # every run but the way back refuses
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and verdict.startswith("EDITION-ROLLBACK-OK") and lab.head() == (lab.c0, "master"), log
    assert "put back by the way back" in log and not (lab.box / ".git" / "index.lock").exists()
    assert _git(lab.box, "status", "--porcelain", "--untracked-files=no") == ""


def test_a_move_whose_record_cannot_be_written_ends_as_one_stopped_half_way(lab):
    """Where the box stood cannot be recorded (a full disk, here a file where the history would go): no OK
    without the way back. The record of the move stays, and the rollback returns the box."""
    (lab.tmp / "afile").write_text("")
    history = str(lab.tmp / "afile" / "history")
    rc, verdict, log = lab.run("upgrade", lab.manifest(), HISTORY=history)
    assert rc == 1 and "could not be written" in verdict and Path(str(lab.stamp) + ".moving").exists(), log
    assert not lab.stamped()                                                            # the stamp still says where it stood: nowhere
    rc, verdict, log = lab.run("rollback", HISTORY=history)
    assert rc == 0 and verdict.startswith("EDITION-ROLLBACK-OK") and lab.head() == (lab.c0, "master"), log


def test_a_stage_whose_runrole_cannot_hold_a_role_back_fails_rather_than_install_it(lab):
    """A commit from before runrole read RUNROLE_EXTRA_VARS: the stage would install nginx, which the box's
    settings ask for and it never installed. It is not run; the move fails and returns, as for a failed role."""
    (lab.etc / "local_vars.yml").write_text("nginx_install: True\nkiwix_install: True\nbluetooth_install: True\n")
    stage = lab.commit({"roles/3-base-server/tasks/main.yml": "- name: NGINX\n  include_role:\n    name: nginx\n- name: KIWIX\n  include_role:\n"
                                                             "    name: kiwix\n  when: kiwix_install\n",
                        "roles/bluetooth/tasks/install.yml": "- lineinfile:\n    path: '{{ iiab_state_file }}'\n    line: 'bluetooth_installed: True'\n"}, "the stage changed")   # another stage's role
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=stage, run="3-base-server kiwix kolibri"))
    assert rc == 1 and "stage 3-base-server (it would install nginx) failed" in verdict and "back at" in verdict, log
    assert lab.head() == (lab.c0, "master") and not any(c.startswith("3-base-server") for c in lab.ran()), log
