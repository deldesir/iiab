"""bench-upgrade.sh and bench-rollback.sh against a lab bench: real git, tar, gzip and gpg, a clock
the test moves, and stubs for everything that would touch a machine (sudo, bench, mysql,
systemctl, curl). The cases are the ones a way back has to get right: what it returns to, what it
leaves to a person, and that it refuses, changing nothing, whenever it cannot be sure.

No test reaches a real bench. The scripts are handed another BENCH, the stubs are the only bench,
mysql, systemctl and curl on the PATH, and the lab refuses to run if either is not so."""
import gzip
import os
import pwd
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]

STUBS = {
    "sudo": r'''#!/bin/bash
# sudo -u USER -H bash -lc CMD: the command itself, as the caller, on the caller's PATH
while [ $# -gt 0 ]; do case "$1" in -u) shift 2;; -H) shift;; *) break;; esac; done
if [ "$1" = bash ] && [ "$2" = -lc ]; then shift 2; exec bash -c "$@"; fi
exec "$@"
''',
    "bench": r'''#!/bin/bash
# The lab's bench. Its database is the file $LAB/db (no file: no tables); a file $LAB/fail-<step> makes that step fail.
echo "bench $*" >> "$LAB/calls"
site=site.local; [ "$1" = --site ] && { site=$2; shift 2; }
case "$1" in
  backup)
    { [ -e "$LAB/fail-backup" ] || [ ! -s "$LAB/db" ]; } && exit 1     # a site with no tables cannot back itself up
    n=$(( $(cat "$LAB/clock") + 1 )); echo "$n" > "$LAB/clock"      # a backup takes its second: no two sets share a name
    s=$(/usr/bin/date -d "@$n" +%Y%m%d_%H%M%S); d=$PWD/sites/$site/private/backups; mkdir -p "$d"
    gzip -c "$LAB/db" > "$d/$s-lab-database.sql.gz"
    tar -cf "$d/$s-lab-files.tar" -C "$PWD/sites" "./$site/public/files"
    tar -cf "$d/$s-lab-private-files.tar" -C "$PWD/sites" "./$site/private/files"
    touch -d "@$n" "$d/$s-lab-"*; ls "$d/$s-lab-"*;;
  migrate)
    if [ -e "$LAB/fail-migrate" ]; then echo "half a migration" >> "$LAB/db"; exit 1; fi    # a migrate that fails leaves its mark
    echo "schema of $(git -C apps/frappe rev-parse --short HEAD)" >> "$LAB/db";;
  build) [ -e "$LAB/fail-build" ] && exit 1;;
  mariadb) echo 0;;
esac
exit 0
''',
    "mysql": r'''#!/bin/bash
# -N -e: how many tables (5 when the lab's database holds anything, 0 when not); -e: DROP and CREATE; otherwise an import from stdin
if [ "$1" = -N ]; then { [ -e "$LAB/fail-server" ] && exit 1; }; if [ -s "$LAB/db" ]; then echo 5; else echo 0; fi; exit 0; fi
echo "mysql $*" >> "$LAB/calls"
if [ "$1" = -e ]; then { [ -e "$LAB/fail-drop" ] && exit 1; }; : > "$LAB/db"; exit 0; fi
if [ -e "$LAB/fail-import" ]; then head -c 20 > "$LAB/db"; exit 1; fi      # an import that dies leaves a piece
cat > "$LAB/db"
''',
    "mysqldump": r'''#!/bin/bash
echo "mysqldump $*" >> "$LAB/calls"
cat "$LAB/db"
''',
    "tar": r'''#!/bin/bash
# the real tar, except that an extraction can be made to fail (a full disk)
case " $* " in *" -xf "*) [ -e "$LAB/fail-extract" ] && exit 2;; esac
exec /usr/bin/tar "$@"
''',
    "curl": r'''#!/bin/bash
if [ -e "$LAB/fail-web" ]; then printf 000; else printf 200; fi
''',
    "date": r'''#!/bin/bash
# The lab's clock, except where the caller names a date itself.
for a in "$@"; do case "$a" in -d*|--date*) exec /usr/bin/date "$@";; esac; done
exec /usr/bin/date -d "@$(cat "$LAB/clock")" "$@"
''',
    "fallocate": "#!/bin/bash\nexit 1\n",
}
NOOPS = ("systemctl", "sleep", "chown", "pkill", "uv", "mkswap", "swapon", "swapoff")


class Lab:
    def __init__(self, root: Path):
        self.root, self.bench, self.rec, self.hold = root, root / "bench", root / "last.env", root / "hold"
        stubs = root / "stubs"
        stubs.mkdir()
        for name, body in {**STUBS, **{n: "#!/bin/bash\nexit 0\n" for n in NOOPS}}.items():
            (stubs / name).write_text(body)
            (stubs / name).chmod(0o755)
        self.env = {"PATH": f"{stubs}:/usr/bin:/bin", "LAB": str(root), "HOME": str(root), "TZ": "UTC", "LC_ALL": "C",
                    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
                    "BENCH": str(self.bench), "BENCH_USER": pwd.getpwuid(os.geteuid()).pw_name,
                    "REC": str(self.rec), "LAST_ENV": str(self.rec), "HOLD": str(self.hold), "LOG": str(root / "log"),
                    "SWAPFILE": str(root / "swap")}
        # the lab is a lab: another bench, and nothing on the PATH ahead of the stubs
        assert self.env["BENCH"] != "/home/frappe/frappe-bench"
        seen = subprocess.run(["bash", "-c", "command -v sudo bench mysql mysqldump systemctl curl pkill"], env=self.env, capture_output=True, text=True).stdout.split()
        assert len(seen) == 7 and all(p.startswith(str(stubs)) for p in seen), seen
        # an app with three commits upstream (A, B, C), deployed at A
        self.upstream = root / "remotes" / "deldesir" / "frappe"
        self.upstream.mkdir(parents=True)
        self.git("init", "-q", "-b", "develop", cwd=self.upstream)
        shas = []
        for v in "ABC":
            (self.upstream / "version").write_text(v)
            self.git("add", "-A", cwd=self.upstream)
            self.git("-c", "user.name=lab", "-c", "user.email=lab@example.test", "commit", "-q", "-m", v, cwd=self.upstream)
            shas.append(self.git("rev-parse", "HEAD", cwd=self.upstream))
        self.A, self.B, self.C = shas
        self.app = self.bench / "apps" / "frappe"
        self.app.parent.mkdir(parents=True)
        self.git("clone", "-q", str(self.upstream), str(self.app), cwd=root)
        self.git("checkout", "-q", "-B", "develop", self.A, cwd=self.app)
        self.site = self.bench / "sites" / "site.local"
        for kind in ("public", "private"):
            (self.site / kind / "files").mkdir(parents=True)
            for n in ("one", "two"):
                (self.site / kind / "files" / f"{n}.txt").write_text(f"{kind} {n}\n")
        (self.bench / "sites" / "apps.txt").write_text("frappe\n")
        (self.site / "site_config.json").write_text('{"db_name": "lab_database_that_does_not_exist"}')
        (self.bench / "env" / "bin").mkdir(parents=True)
        (self.bench / "env" / "bin" / "python").write_text("#!/bin/bash\nexit 0\n")
        (self.bench / "env" / "bin" / "python").chmod(0o755)
        (root / "db").write_text("opening stock\n")
        (root / "clock").write_text("1793498400\n")          # 2026-11-01 02:00 UTC
        (root / "calls").write_text("")

    def git(self, *args, cwd=None) -> str:
        return subprocess.run(["git", *args], cwd=cwd or self.app, env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def _run(self, script: str, **extra) -> str:
        """Run a script; what it wrote in this run (its log, or the plan a dry run prints)."""
        log = self.root / "log"
        before = len(log.read_text().splitlines()) if log.exists() else 0
        p = subprocess.run(["bash", str(SCRIPTS / script)], env={**self.env, **extra}, capture_output=True, text=True, timeout=180)
        return "\n".join((log.read_text().splitlines()[before:] if log.exists() else []) + p.stdout.splitlines())

    def upgrade(self, target: str, **env) -> str:
        (self.root / "manifest").write_text(f"release=lab\nfrappe={target}\n")
        return self._run("bench-upgrade.sh", MANIFEST=str(self.root / "manifest"), **env)

    def rollback(self, **env) -> str:
        return self._run("bench-rollback.sh", **env)

    @staticmethod
    def read(record: Path) -> dict:
        return {k: v.strip('"') for k, _, v in (line.partition("=") for line in Path(record).read_text().splitlines())}

    def record(self) -> dict:
        return self.read(self.rec)

    def runs(self) -> list[Path]:
        """The records of the runs kept on disk, oldest first."""
        return sorted(self.hold.glob("*/record.env"))

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def db(self) -> str:
        return (self.root / "db").read_text()

    def sell(self, what: str) -> None:
        with (self.root / "db").open("a") as f:
            f.write(what + "\n")

    def later(self, hours: int) -> None:
        clock = self.root / "clock"
        clock.write_text(f"{int(clock.read_text()) + hours * 3600}\n")

    def fail(self, step: str) -> None:
        (self.root / f"fail-{step}").write_text("")

    def mend(self, step: str) -> None:
        (self.root / f"fail-{step}").unlink()

    def calls(self) -> str:
        return (self.root / "calls").read_text()

    def safety_sets(self) -> list[Path]:
        return sorted(d for d in self.hold.iterdir() if d.name.endswith("-before-rollback"))

    @staticmethod
    def dump(path) -> str:
        return gzip.decompress(Path(path).read_bytes()).decode()


@pytest.fixture
def lab(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    lab = Lab(tmp_path)
    yield lab
    if shutil.which("gpgconf"):                      # gpg starts an agent in the lab's home: it does not outlive the test
        subprocess.run(["gpgconf", "--kill", "gpg-agent"], env=lab.env, capture_output=True)


def verdict(out: str) -> str:
    """The run's verdict line, wherever it stands (a failure after the stop is followed by the restart's line), as the hub reads it."""
    marks = ("UPGRADE-OK", "UPGRADE-FAILED", "PREFLIGHT-OK", "ROLLBACK-OK", "ROLLBACK-FAILED", "ROLLBACK-PLAN-OK")
    return next((line for line in reversed(out.splitlines()) if line.startswith(marks)), "")


def untouched(lab, out: str, head: str, db: str) -> bool:
    """A refusal: said as one, the code where it was, the database as it was, and no drop sent."""
    return verdict(out).startswith("ROLLBACK-FAILED") and "Nothing was touched" in out and lab.head() == head and lab.db() == db


# ---- the plain case, and what a record is

def test_an_upgrade_is_undone_code_and_data_together_and_only_once(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    rec = lab.record()
    assert rec["DONE"] == "1" and rec["PREV_HEADS"].strip() == f"frappe={lab.A}" and rec["MIGRATE_DONE"] == "1" and "STARTED_AFTER" not in rec
    assert lab.rec.is_symlink() and lab.rec.resolve() == lab.runs()[0] and Path(rec["DB_BACKUP"]).parent == lab.runs()[0].parent   # the record lives beside its backup
    assert lab.head() == lab.B and "schema of" in lab.db()
    lab.sell("a sale on the new release")
    lab.later(10)
    out = lab.rollback()
    assert verdict(out) == "ROLLBACK-OK (the upgrade to release lab is undone)"
    assert lab.head() == lab.A and lab.db() == "opening stock\n"                       # code and data came back together
    assert "10 h ago: what was entered since then goes with it" in out                 # and the plan said what that costs
    rec = lab.record()
    assert rec["DONE"] == "rolled-back" and rec["ROLLED_BACK"]
    kept = lab.safety_sets()                                                           # what was replaced is held: the way back from the rollback itself
    assert len(kept) == 1 and "a sale on the new release" in lab.dump(next(kept[0].glob("*-database.sql.gz"))) and len(list(kept[0].glob("*-files.tar"))) == 2
    lab.sell("a sale after the rollback")
    again = lab.rollback()                                                             # the record is spent
    assert "already rolled back" in again and untouched(lab, again, lab.A, "opening stock\na sale after the rollback\n")
    assert lab.calls().count("mysql -e") == 1 and "runs on record" in again


def test_every_run_keeps_its_own_record_and_history_goes_only_after_a_success(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    first = lab.runs()[0]
    lab.later(24)
    lab.fail("migrate")
    assert verdict(lab.upgrade(lab.C)).startswith("UPGRADE-FAILED: migrate")
    lab.later(24)
    assert verdict(lab.upgrade(lab.C)).startswith("UPGRADE-FAILED: migrate")
    assert len(lab.runs()) == 3 and lab.runs()[0] == first and lab.read(first)["DONE"] == "1"      # nothing is pruned while upgrades fail
    assert lab.read(first)["PREV_HEADS"].strip() == f"frappe={lab.A}"                               # and no later run rewrote an earlier record
    lab.mend("migrate")
    lab.later(24)
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK"
    assert len(lab.runs()) == 4                                                                     # this success is the newest; the one before it is still the newest EARLIER one
    lab.later(24)
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK"                                              # a run after a success: what lies before that success goes
    kept = lab.runs()
    assert len(kept) == 2 and first not in kept and all(lab.read(r)["DONE"] == "1" for r in kept)
    assert Path(lab.record()["DB_BACKUP"]).exists()


# ---- an upgrade that did not finish, then another

def test_a_retry_after_a_rollback_starts_clean_from_that_day(lab):
    lab.fail("migrate")
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-FAILED: migrate")
    assert lab.record()["DONE"] == "0" and lab.record()["CHANGED"] == "1" and "MIGRATE_DONE" not in lab.record()
    lab.later(1)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and lab.head() == lab.A and lab.db() == "opening stock\n"
    lab.mend("migrate")
    lab.sell("a sale after the rollback")
    lab.later(1)                                                              # the same night, or a week later: it makes no difference any more
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    rec = lab.record()
    assert "STARTED_AFTER" not in rec and lab.dump(rec["DB_BACKUP"]) == "opening stock\na sale after the rollback\n"
    lab.later(1)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and lab.db() == "opening stock\na sale after the rollback\n" and lab.head() == lab.A


def test_a_run_after_one_that_broke_off_is_no_place_to_return_to_and_a_person_chooses(lab):
    lab.fail("build")
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-FAILED: build")    # the code moved, the database did not
    lab.mend("build")
    lab.fail("migrate")
    lab.later(1)
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-FAILED: migrate")
    lab.mend("migrate")
    lab.later(1)
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and "its record says so" in out
    first, second, third = lab.runs()
    assert "STARTED_AFTER" not in lab.read(first) and "did not finish" in lab.read(second)["STARTED_AFTER"] and "did not finish" in lab.read(third)["STARTED_AFTER"]
    assert "half a migration" in lab.dump(lab.read(third)["DB_BACKUP"])       # the last run's own backup is a database half migrated
    lab.sell("the morning after")
    lab.later(8)
    out = lab.rollback()                                                      # so the default is refused, and the runs are listed
    assert "began on a mixed state" in out and untouched(lab, out, lab.B, lab.db()) and str(first) in out
    out = lab.rollback(LAST_ENV=str(first))                                   # the person names the run that started whole
    assert verdict(out).startswith("ROLLBACK-OK") and lab.head() == lab.A and lab.db() == "opening stock\n"
    assert "the morning after" in lab.dump(next(lab.safety_sets()[-1].glob("*-database.sql.gz")))
    assert lab.read(first)["DONE"] == "rolled-back"


def test_an_upgrade_that_only_failed_its_web_check_is_a_whole_state_to_start_from(lab):
    lab.fail("web")
    assert "UPGRADE-FAILED: web did not answer" in lab.upgrade(lab.B)         # migrated; only the web was slow. The shop trades on B
    assert lab.record()["DONE"] == "0" and lab.record()["MIGRATE_DONE"] == "1" and lab.head() == lab.B
    lab.mend("web")
    lab.later(24 * 30)
    lab.sell("a month of sales")
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK"
    rec = lab.record()
    assert "STARTED_AFTER" not in rec and rec["PREV_HEADS"].strip() == f"frappe={lab.B}" and "a month of sales" in lab.dump(rec["DB_BACKUP"])
    lab.later(6)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and lab.head() == lab.B and "a month of sales" in lab.db()
    assert len(lab.runs()) == 2                                               # and the run of a month ago is still on record for a person


def test_a_night_that_changed_nothing_does_not_spoil_the_next_nights_record(lab):
    away = lab.upstream.with_name("frappe.away")
    lab.upstream.rename(away)                                                 # the forge is unreachable: the upgrade stops at the fetch
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-FAILED: frappe: fetch")
    assert "CHANGED" not in lab.record() and lab.head() == lab.A
    away.rename(lab.upstream)
    lab.later(24 * 7)
    lab.sell("a week of sales")
    lab.fail("migrate")
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-FAILED: migrate")
    second = lab.runs()[1]
    assert "STARTED_AFTER" not in lab.read(second) and "a week of sales" in lab.dump(lab.read(second)["DB_BACKUP"])   # this record starts whole: A and the week
    for _ in range(3):                                                        # three more failed nights
        lab.later(24)
        assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-FAILED: migrate")
    assert second in lab.runs() and Path(lab.read(second)["DB_BACKUP"]).exists()          # the newest data that matches the working code is still held
    out = lab.rollback(LAST_ENV=str(second), OLD_BACKUP_OK="1")
    assert verdict(out).startswith("ROLLBACK-OK") and lab.head() == lab.A and lab.db() == "opening stock\na week of sales\n"


# ---- a rollback that stopped, and what comes after

def test_a_rollback_that_stopped_after_the_drop_is_run_again_with_a_persons_word(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(5)
    lab.fail("import")
    out = lab.rollback()
    assert verdict(out) == "ROLLBACK-FAILED: import database" and out.splitlines()[-1] == "restarting services after failure"
    assert lab.head() == lab.A                                                # old code and a piece of a database: the worst place to stop
    lab.mend("import")
    out = lab.rollback()                                                      # nothing is taken up silently
    assert "no app would change commit" in out and verdict(out).startswith("ROLLBACK-FAILED") and "Nothing was touched" in out
    piece = lab.db()
    lab.fail("backup")                                                        # a site in that state cannot back itself up; the server still can
    out = lab.rollback(SAME_CODE_OK="1")
    assert verdict(out).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"
    assert "mysqldump" in lab.calls() and len(lab.safety_sets()) == 2         # even the piece was dumped and held before it was replaced
    assert piece and lab.dump(next(lab.safety_sets()[-1].glob("*-as-found-database.sql.gz"))) == piece


def test_a_site_with_no_tables_is_recognised_from_the_database_not_from_a_note(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(2)
    (lab.root / "db").write_text("")                                          # the database is empty, whoever emptied it; no record says so
    record, held, backups = lab.rec.read_text(), sorted(p.name for p in lab.hold.iterdir()), lab.calls().count("backup --with-files")
    for how in ({}, {"PREFLIGHT_ONLY": "1"}):                                 # the upgrade, and the preflight run before it
        out = lab.upgrade(lab.C, **how)
        assert verdict(out).startswith("UPGRADE-FAILED: the site's database") and "holds no tables" in out, how
    assert lab.rec.read_text() == record and sorted(p.name for p in lab.hold.iterdir()) == held and lab.calls().count("backup --with-files") == backups
    lab.later(24 * 10)
    out = lab.rollback()                                                      # ten days on: there is nothing in it to lose, so its age is not asked
    assert verdict(out).startswith("ROLLBACK-OK") and "holds no tables now" in out and lab.db() == "opening stock\n"
    assert not lab.safety_sets() and "mysqldump" not in lab.calls()
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK"


def test_a_note_that_the_database_was_dropped_is_never_believed_over_the_database(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(3)
    lab.fail("extract")                                                       # the import succeeds; then the files do not fit on the disk
    out = lab.rollback()
    assert verdict(out) == "ROLLBACK-FAILED: extract public files" and lab.db() == "opening stock\n"
    rec = lab.record()
    assert rec["ROLLBACK_STARTED"] and "ROLLED_BACK" not in rec               # the record reads "begun, not ended"; the shop is on a live database
    lab.mend("extract")
    lab.sell("three weeks of sales")
    lab.later(24 * 21)
    assert verdict(lab.upgrade(lab.B, PREFLIGHT_ONLY="1")) .startswith("PREFLIGHT-OK")       # an upgrade is not locked out by that record
    out = lab.rollback()
    assert "no app would change commit" in out and untouched(lab, out, lab.A, "opening stock\nthree weeks of sales\n")
    out = lab.rollback(SAME_CODE_OK="1")                                      # the age is asked, because the database holds tables
    assert "507 h old" in out and untouched(lab, out, lab.A, "opening stock\nthree weeks of sales\n")
    out = lab.rollback(SAME_CODE_OK="1", OLD_BACKUP_OK="1")                   # two words from a person; and still what goes is held first
    assert verdict(out).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"
    assert "three weeks of sales" in lab.dump(next(lab.safety_sets()[-1].glob("*-database.sql.gz")))


def test_a_drop_the_server_refused_changes_nothing_and_says_so(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(3)
    lab.sell("a sale")
    lab.fail("drop")
    out = lab.rollback()
    assert verdict(out) == "ROLLBACK-FAILED: recreate database" and "a sale" in lab.db()
    lab.mend("drop")
    lab.fail("server")                                                        # and a server that does not say what the database holds
    out = lab.rollback(SAME_CODE_OK="1")
    assert "did not say what the site's database holds" in out and "Nothing was touched" in out and "a sale" in lab.db()
    lab.mend("server")
    conf = lab.site / "site_config.json"
    named = conf.read_text()
    conf.write_text("{}")                                                     # or a site whose config does not name its database
    out = lab.rollback(SAME_CODE_OK="1")
    assert "database name could not be read" in out and "Nothing was touched" in out and "a sale" in lab.db()
    conf.write_text(named)


def test_once_the_backup_is_back_the_record_is_spent_whatever_follows(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(5)
    lab.fail("web")
    out = lab.rollback()
    assert verdict(out).startswith("ROLLBACK-FAILED: web did not answer") and "not a rollback to run again" in out
    assert lab.db() == "opening stock\n" and lab.record()["DONE"] == "rolled-back"       # everything is back; only the web was slow to answer
    lab.mend("web")
    lab.sell("a sale once the web answered")
    out = lab.rollback(SAME_CODE_OK="1", OLD_BACKUP_OK="1")                   # no word reopens a spent record
    assert "already rolled back" in out and untouched(lab, out, lab.A, "opening stock\na sale once the web answered\n")
    assert lab.calls().count("mysql -e") == 1
    lab.later(6)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and "STARTED_AFTER" not in lab.record()   # and the next upgrade starts whole
    assert "a sale once the web answered" in lab.dump(lab.record()["DB_BACKUP"])


def test_an_upgrade_over_a_rollback_that_stopped_is_marked_and_the_earlier_run_stays(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    first = lab.runs()[0]
    lab.later(3)
    lab.fail("build")
    assert verdict(lab.rollback()) == "ROLLBACK-FAILED: build"                # the code is back at A, the database is B's, the shop sells on
    assert lab.head() == lab.A and "schema of" in lab.db()
    lab.mend("build")
    lab.later(1)
    out = lab.upgrade(lab.B)                                                  # someone goes forward again instead
    assert verdict(out) == "UPGRADE-OK" and "a rollback begun" in lab.record()["STARTED_AFTER"]
    assert first in lab.runs() and Path(lab.read(first)["DB_BACKUP"]).exists()            # the only backup that matches A is not pruned
    lab.later(2)
    out = lab.rollback()
    assert "began on a mixed state" in out and untouched(lab, out, lab.B, lab.db())       # old code over a migrated database is no place to return to
    out = lab.rollback(LAST_ENV=str(first))
    assert verdict(out).startswith("ROLLBACK-OK") and lab.head() == lab.A and lab.db() == "opening stock\n"


def test_a_second_run_while_the_site_still_has_its_database_is_asked_everything_again(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(3)
    lab.fail("build")
    assert verdict(lab.rollback()) == "ROLLBACK-FAILED: build"
    lab.mend("build")
    assert verdict(lab.rollback(RESTORE="0")).startswith("ROLLBACK-OK")       # someone settles for the code alone
    assert lab.record()["CODE_ONLY_ROLLBACK"]
    lab.sell("ten days of sales")
    lab.later(24 * 10)
    out = lab.rollback()                                                      # the same command, ten days later
    assert "no app would change commit" in out and untouched(lab, out, lab.A, lab.db())
    out = lab.rollback(SAME_CODE_OK="1")
    assert verdict(out).startswith("ROLLBACK-FAILED: the backup to put back is 243 h old") and "ten days of sales" in lab.db() and "mysql -e" not in lab.calls()
    out = lab.rollback(SAME_CODE_OK="1", OLD_BACKUP_OK="1")
    assert verdict(out).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"
    safety = lab.safety_sets()
    assert len(safety) == 3 and "ten days of sales" in lab.dump(next(safety[-1].glob("*-database.sql.gz")))     # what goes was backed up first, and held


# ---- what is left to a person, and what stops before anything moves

def test_a_rollback_leaves_to_a_person_what_only_a_person_can_decide(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(24 * 10)
    lab.sell("ten days of sales")
    out = lab.rollback()                                                      # a backup of ten days: ten days of sales would go
    assert "240 h old" in out and untouched(lab, out, lab.B, lab.db()) and "mysql -e" not in lab.calls()
    assert verdict(lab.rollback(DRY_RUN="1", OLD_BACKUP_OK="1")) == "ROLLBACK-PLAN-OK"
    lab.git("checkout", "-q", "-B", "develop", lab.A)                         # the code already went back, by a hand
    out = lab.rollback(OLD_BACKUP_OK="1")
    assert "no app would change commit" in out and "Nothing was touched" in out and "ten days of sales" in lab.db()
    out = lab.rollback(OLD_BACKUP_OK="1", SAME_CODE_OK="1")
    assert verdict(out).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"


def test_a_code_only_rollback_leaves_the_data_and_says_so_in_the_record(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.sell("a sale on the new release")
    out = lab.rollback(RESTORE="0")
    assert verdict(out).startswith("ROLLBACK-OK") and "restore: none (code only)" in out
    assert lab.head() == lab.A and "a sale on the new release" in lab.db() and "mysql -e" not in lab.calls()
    rec = lab.record()
    assert rec["DONE"] == "1" and "ROLLED_BACK" not in rec and "ROLLBACK_STARTED" not in rec and rec["CODE_ONLY_ROLLBACK"]
    lab.later(24)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    assert "the code alone" in lab.record()["STARTED_AFTER"]                  # old code over the new schema: the next record knows where it started


def test_a_backup_that_cannot_be_read_stops_the_rollback_before_anything_moves(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    rec = lab.record()
    files, dump = Path(rec["FILES_BACKUP"]), Path(rec["DB_BACKUP"])
    whole_files, whole_dump, db = files.read_bytes(), dump.read_bytes(), lab.db()
    cut = whole_files.index(b"./site.local/public/files/two.txt")             # the header of the second file: a cut exactly between two files
    assert cut % 512 == 0
    files.write_bytes(whole_files[:cut])
    assert subprocess.run(["/usr/bin/tar", "-tf", str(files)], capture_output=True).returncode == 0    # tar itself lists it without a word
    out = lab.rollback()
    assert "the files backup stops before its end marker" in out and untouched(lab, out, lab.B, db)
    files.write_bytes(whole_files)
    dump.write_bytes(whole_dump[: len(whole_dump) // 2])
    out = lab.rollback()
    assert "the database backup does not read to its end" in out and untouched(lab, out, lab.B, db)
    dump.write_bytes(whole_dump)
    sealed = dump.with_name(dump.name.replace("-database.sql.gz", "-database-enc.sql.gz"))
    sealed.write_bytes(whole_dump)
    lab.rec.write_text(lab.rec.read_text().replace(f"DB_BACKUP={dump}", f"DB_BACKUP={sealed}"))
    out = lab.rollback()                                                      # the reason given is the real one, not a later symptom
    assert "encrypted backup but no backup_encryption_key in site_config" in out and untouched(lab, out, lab.B, db)
    assert "mysql -e" not in lab.calls() and "ROLLBACK_STARTED" not in lab.record() and not lab.safety_sets()


def test_an_encrypted_backup_set_is_read_and_put_back_with_the_sites_key(lab):
    if not shutil.which("gpg"):
        pytest.skip("gpg is not installed")
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    rec, text = lab.record(), lab.rec.read_text()
    for name in ("DB_BACKUP", "FILES_BACKUP", "PRIVATE_BACKUP"):             # the same set, as the framework writes it when the site encrypts its backups
        plain = Path(rec[name])
        sealed = plain.with_name(plain.name.replace("-database.sql.gz", "-database-enc.sql.gz").replace("-files.tar", "-files-enc.tar"))
        subprocess.run(["gpg", "--batch", "--yes", "--quiet", "--symmetric", "--cipher-algo", "AES256", "--pinentry-mode", "loopback",
                        "--passphrase", "lab-key-123", "-o", str(sealed), str(plain)], env=lab.env, check=True, capture_output=True)
        text = text.replace(f"{name}={plain}", f"{name}={sealed}")
    lab.rec.write_text(text)
    conf, one = lab.site / "site_config.json", lab.site / "public" / "files" / "one.txt"
    one.write_text("changed after the upgrade\n")
    lab.sell("a sale on the new release")
    lab.later(2)
    conf.write_text('{"db_name": "lab_database_that_does_not_exist", "backup_encryption_key": "another key"}')
    out = lab.rollback()
    assert "the database backup does not read to its end" in out and untouched(lab, out, lab.B, lab.db()) and "mysql -e" not in lab.calls()
    conf.write_text('{"db_name": "lab_database_that_does_not_exist", "backup_encryption_key": "lab-key-123"}')
    out = lab.rollback()
    assert verdict(out).startswith("ROLLBACK-OK") and "backup read to its end: ok" in out
    assert lab.head() == lab.A and lab.db() == "opening stock\n" and one.read_text() == "public one\n"


def test_a_bench_that_carries_other_sites_is_not_returned_one_site_at_a_time(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    other = lab.bench / "sites" / "records.local"
    other.mkdir()
    (other / "site_config.json").write_text('{"db_name": "another"}')         # as on the hub: the fleet's own records beside the shop's
    lab.later(2)
    out = lab.rollback()
    assert "also carries records.local" in out and untouched(lab, out, lab.B, lab.db())
    assert verdict(lab.rollback(RESTORE="0")).startswith("ROLLBACK-OK") and lab.head() == lab.A     # the code alone may still go back, by a person's choice


def test_the_import_does_not_warn_about_the_lines_its_own_first_run_rewrote(tmp_path):
    same = next(line for line in (SCRIPTS / "fleet-install" / "import-control-plane.sh").read_text().splitlines() if line.startswith("same() {"))

    def is_same(a: Path, b: Path) -> bool:
        return subprocess.run(["bash", "-c", same + '\nsame "$1" "$2"', "_", str(a), str(b)]).returncode == 0
    for d in ("bundle", "here"):
        (tmp_path / d).mkdir()
    bundle, here = tmp_path / "bundle" / "fleet.conf", tmp_path / "here" / "fleet.conf"
    bundle.write_text("FLEET_PUBLIC_URL=http://old-hub.example.test:8931\nSEMAPHORE_URL=http://old-hub.example.test:3002\nKUMA_URL=http://observer.example.test:3001\n")
    here.write_text("FLEET_PUBLIC_URL=http://new-hub.example.test:8931\nSEMAPHORE_URL=http://new-hub.example.test:3002\nKUMA_URL=http://observer.example.test:3001\n")
    assert is_same(bundle, here)                                              # only what the import rewrites differs
    here.write_text(here.read_text().replace("observer", "elsewhere"))
    assert not is_same(bundle, here)                                          # a real difference is still named
    a, b = tmp_path / "bundle" / "fleet.yml", tmp_path / "here" / "fleet.yml"
    a.write_text("FLEET_PUBLIC_URL=one\n")
    b.write_text("FLEET_PUBLIC_URL=two\n")
    assert not is_same(a, b)                                                  # and the exception is fleet.conf's alone
