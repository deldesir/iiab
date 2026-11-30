"""bench-upgrade.sh and bench-rollback.sh against a lab bench: real git, tar and gzip, a clock the
test moves, and stubs for everything that would touch a machine (sudo, bench, mysql, systemctl,
curl). The cases are the ones a rollback has to get right: what it comes back to, what it leaves
to a person, and how it is taken up again after stopping half way.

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
# The lab's bench. Its database is the file $LAB/db; a file $LAB/fail-<step> makes that step fail.
echo "bench $*" >> "$LAB/calls"
site=site.local; [ "$1" = --site ] && { site=$2; shift 2; }
case "$1" in
  backup)
    [ -e "$LAB/fail-backup" ] && exit 1
    n=$(( $(cat "$LAB/clock") + 1 )); echo "$n" > "$LAB/clock"      # a backup takes its second: no two sets share a name
    s=$(/usr/bin/date -d "@$n" +%Y%m%d_%H%M%S); d=$PWD/sites/$site/private/backups; mkdir -p "$d"
    gzip -c "$LAB/db" > "$d/$s-lab-database.sql.gz"
    tar -cf "$d/$s-lab-files.tar" -C "$PWD/sites" "./$site/public/files"
    tar -cf "$d/$s-lab-private-files.tar" -C "$PWD/sites" "./$site/private/files"
    touch -d "@$n" "$d/$s-lab-"*; ls "$d/$s-lab-"*;;
  migrate) [ -e "$LAB/fail-migrate" ] && exit 1; echo "schema of $(git -C apps/frappe rev-parse --short HEAD)" >> "$LAB/db";;
  build) [ -e "$LAB/fail-build" ] && exit 1;;
  mariadb) echo 0;;
esac
exit 0
''',
    "mysql": r'''#!/bin/bash
echo "mysql $*" >> "$LAB/calls"
if [ "$1" = -e ]; then : > "$LAB/db"; exit 0; fi      # DROP and CREATE: the database is empty
[ -e "$LAB/fail-import" ] && exit 1
cat > "$LAB/db"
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
NOOPS = ("systemctl", "sleep", "chown", "pkill", "uv", "mkswap", "swapon", "swapoff", "gpg")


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
        seen = subprocess.run(["bash", "-c", "command -v sudo bench mysql systemctl curl pkill"], env=self.env, capture_output=True, text=True).stdout.split()
        assert len(seen) == 6 and all(p.startswith(str(stubs)) for p in seen), seen
        # an app with three commits upstream (A, B, C), deployed at A
        up = root / "remotes" / "deldesir" / "frappe"
        up.mkdir(parents=True)
        self.git("init", "-q", "-b", "develop", cwd=up)
        shas = []
        for v in "ABC":
            (up / "version").write_text(v)
            self.git("add", "-A", cwd=up)
            self.git("-c", "user.name=lab", "-c", "user.email=lab@example.test", "commit", "-q", "-m", v, cwd=up)
            shas.append(self.git("rev-parse", "HEAD", cwd=up))
        self.A, self.B, self.C = shas
        self.app = self.bench / "apps" / "frappe"
        self.app.parent.mkdir(parents=True)
        self.git("clone", "-q", str(up), str(self.app), cwd=root)
        self.git("checkout", "-q", "-B", "develop", self.A, cwd=self.app)
        site = self.bench / "sites" / "site.local"
        for kind in ("public", "private"):
            (site / kind / "files").mkdir(parents=True)
            for n in ("one", "two"):
                (site / kind / "files" / f"{n}.txt").write_text(f"{kind} {n}\n")
        (self.bench / "sites" / "apps.txt").write_text("frappe\n")
        (site / "site_config.json").write_text('{"db_name": "lab_database_that_does_not_exist"}')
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

    def record(self) -> dict:
        return {k: v.strip('"') for k, _, v in (line.partition("=") for line in self.rec.read_text().splitlines())}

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

    @staticmethod
    def dump(path: str) -> str:
        return gzip.decompress(Path(path).read_bytes()).decode()


@pytest.fixture
def lab(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    return Lab(tmp_path)


def verdict(out: str) -> str:
    """The run's verdict line, wherever it stands (a failure after the stop is followed by the restart's line), as the hub reads it."""
    marks = ("UPGRADE-OK", "UPGRADE-FAILED", "PREFLIGHT-OK", "ROLLBACK-OK", "ROLLBACK-FAILED", "ROLLBACK-PLAN-OK")
    return next((line for line in reversed(out.splitlines()) if line.startswith(marks)), "")


def test_an_upgrade_is_undone_code_and_data_together_and_only_once(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    rec = lab.record()
    assert rec["DONE"] == "1" and rec["PREV_HEADS"].strip() == f"frappe={lab.A}" and rec["DB_BACKUP"].startswith(str(lab.hold))
    assert lab.head() == lab.B and "schema of" in lab.db()
    lab.sell("a sale on the new release")
    lab.later(10)
    out = lab.rollback()
    assert verdict(out) == "ROLLBACK-OK (the upgrade to release lab is undone)"
    assert lab.head() == lab.A and lab.db() == "opening stock\n"                       # code and data came back together
    assert "10 h ago: what was entered since then goes with it" in out                 # and the plan said what that costs
    rec = lab.record()
    assert rec["DONE"] == "rolled-back" and rec["ROLLED_BACK"]
    kept = [d for d in lab.hold.iterdir() if d.name.endswith("-before-rollback")]      # the way back from the rollback itself
    assert len(kept) == 1 and "a sale on the new release" in lab.dump(str(next(kept[0].glob("*-database.sql.gz"))))
    assert len(list(kept[0].glob("*-files.tar"))) == 2
    lab.sell("a sale after the rollback")
    again = lab.rollback()                                                             # the record is spent
    assert "ROLLBACK-FAILED" in again and "already rolled back" in again and "Nothing was touched" in again
    assert "a sale after the rollback" in lab.db() and lab.calls().count("mysql -e") == 1


def test_a_retry_after_a_rollback_starts_from_that_day_not_from_the_failed_night(lab):
    lab.fail("migrate")
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-FAILED: migrate")
    assert lab.record()["DONE"] == "0" and lab.record()["MIGRATE_STARTED"] == "1"
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and lab.head() == lab.A
    lab.mend("migrate")
    lab.later(24 * 7)
    lab.sell("a week of sales")
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    rec = lab.record()
    assert "a week of sales" in lab.dump(rec["DB_BACKUP"]) and "LATER_DB_BACKUP" not in rec     # this run's own backup, not the failed night's
    lab.sell("the morning after")
    lab.later(8)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK")
    assert lab.head() == lab.A and lab.db() == "opening stock\na week of sales\n"


def test_an_unfinished_upgrade_weeks_old_does_not_become_the_rollback_point(lab):
    lab.fail("web")
    assert "UPGRADE-FAILED: web did not answer" in lab.upgrade(lab.B)       # migrated; only the web was slow. The shop trades on B
    first = lab.record()
    assert first["DONE"] == "0" and lab.head() == lab.B
    lab.mend("web")
    lab.later(24 * 30)
    lab.sell("a month of sales")
    for stamp in ("20261110T000000", "20261120T000000"):                    # older sets, so the pruning has something to prune
        (lab.hold / stamp).mkdir()
    out = lab.upgrade(lab.C)
    assert verdict(out) == "UPGRADE-OK" and "did not finish and was not rolled back" in out
    rec = lab.record()
    assert rec["PREV_HEADS"].strip() == f"frappe={lab.B}" and "a month of sales" in lab.dump(rec["DB_BACKUP"])
    assert rec["EARLIER_HEADS"].strip() == f"frappe={lab.A}" and rec["EARLIER_DB_BACKUP"] == first["DB_BACKUP"]
    assert Path(first["DB_BACKUP"]).exists() and not (lab.hold / "20261110T000000").exists()   # the noted set is kept, an unnamed old one goes
    lab.later(6)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK")
    assert lab.head() == lab.B and "a month of sales" in lab.db()


def test_a_retry_the_same_night_keeps_the_commits_and_the_backup_of_the_first_try(lab):
    lab.fail("build")
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-FAILED: build")
    first = lab.record()
    lab.mend("build")
    lab.fail("migrate")
    lab.later(1)
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-FAILED: migrate")     # the code was already at B: the record still says A
    second = lab.record()
    assert second["PREV_HEADS"] == first["PREV_HEADS"] and second["DB_BACKUP"] != first["DB_BACKUP"]   # no migrate had run: the newer backup is as good
    lab.mend("migrate")
    lab.later(1)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    third = lab.record()
    assert third["PREV_HEADS"].strip() == f"frappe={lab.A}" and third["FIRST_STAMP"] == first["STAMP"]
    assert third["DB_BACKUP"] == second["DB_BACKUP"] and third["LATER_DB_BACKUP"] not in (second["DB_BACKUP"], "")   # a migrate had begun: its backup matches A
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK")
    assert lab.head() == lab.A and lab.db() == "opening stock\n"


def test_a_rollback_that_stopped_half_way_is_taken_up_again_by_the_same_command(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(5)
    lab.fail("import")
    out = lab.rollback()
    assert verdict(out) == "ROLLBACK-FAILED: import database" and out.splitlines()[-1] == "restarting services after failure"
    assert lab.head() == lab.A and lab.db() == ""                             # old code and no database: the worst place to stop
    lab.mend("import")
    out = lab.rollback()                                                      # every app is at its target already: it must not refuse
    assert "takes it up again" in out and verdict(out).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"
    assert lab.calls().count("backup --with-files") == 2                      # the upgrade's and the first attempt's: none of a site half way


def test_taking_up_a_rollback_never_puts_the_database_back_twice(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(5)
    lab.fail("web")
    assert "ROLLBACK-FAILED: web did not answer" in lab.rollback()            # everything is back; only the web was slow to answer
    assert lab.db() == "opening stock\n" and lab.record()["DONE"] == "1"
    lab.mend("web")
    lab.sell("a sale once the web answered")
    out = lab.rollback()
    assert verdict(out).startswith("ROLLBACK-OK") and "not repeated" in out
    assert "a sale once the web answered" in lab.db() and lab.calls().count("mysql -e") == 1
    assert lab.record()["DONE"] == "rolled-back"


def test_a_rollback_half_way_is_not_taken_up_by_a_different_one(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.fail("import")
    assert "ROLLBACK-FAILED: import database" in lab.rollback()
    lab.mend("import")
    (lab.root / "other").write_text(f"release=other\nfrappe={lab.C}\n")
    out = lab.rollback(MANIFEST=str(lab.root / "other"))
    assert "ROLLBACK-FAILED" in out and "toward other commits did not finish here" in out
    assert lab.head() == lab.A and lab.db() == ""


def test_a_rollback_leaves_to_a_person_what_only_a_person_can_decide(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(24 * 10)
    lab.sell("ten days of sales")
    out = lab.rollback()                                                      # a backup of ten days: ten days of sales would go
    assert "ROLLBACK-FAILED" in out and "240 h old" in out and "Nothing was touched" in out
    assert lab.head() == lab.B and "ten days of sales" in lab.db() and "mysql" not in lab.calls()
    assert verdict(lab.rollback(DRY_RUN="1", OLD_BACKUP_OK="1")) == "ROLLBACK-PLAN-OK"
    lab.git("checkout", "-q", "-B", "develop", lab.A)                         # the code already went back (a code-only rollback, a hand)
    out = lab.rollback(OLD_BACKUP_OK="1")
    assert "no app would change commit" in out and "Nothing was touched" in out and "ten days of sales" in lab.db()
    out = lab.rollback(OLD_BACKUP_OK="1", SAME_CODE_OK="1")
    assert verdict(out).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"


def test_a_code_only_rollback_leaves_the_data_and_the_record(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.sell("a sale on the new release")
    out = lab.rollback(RESTORE="0")
    assert verdict(out).startswith("ROLLBACK-OK") and "restore: none (code only)" in out
    assert lab.head() == lab.A and "a sale on the new release" in lab.db() and "mysql" not in lab.calls()
    rec = lab.record()
    assert rec["DONE"] == "1" and "ROLLED_BACK" not in rec and "ROLLBACK_STARTED" not in rec


def test_a_backup_that_cannot_be_read_stops_the_rollback_before_anything_moves(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    rec = lab.record()
    files, dump = Path(rec["FILES_BACKUP"]), Path(rec["DB_BACKUP"])
    whole_files, whole_dump = files.read_bytes(), dump.read_bytes()
    cut = whole_files.index(b"./site.local/public/files/two.txt")             # the header of the second file: a cut exactly between two files
    assert cut % 512 == 0
    files.write_bytes(whole_files[:cut])
    assert subprocess.run(["tar", "-tf", str(files)], capture_output=True).returncode == 0    # tar itself lists it without a word
    out = lab.rollback()
    assert "ROLLBACK-FAILED: the files backup stops before its end marker" in out and "Nothing was touched" in out
    files.write_bytes(whole_files)
    dump.write_bytes(whole_dump[: len(whole_dump) // 2])
    assert "ROLLBACK-FAILED: the database backup does not read to its end" in lab.rollback()
    dump.write_bytes(whole_dump)
    sealed = dump.with_name(dump.name.replace("-database.sql.gz", "-database-enc.sql.gz"))
    sealed.write_bytes(whole_dump)
    lab.rec.write_text(lab.rec.read_text().replace(f"DB_BACKUP={dump}", f"DB_BACKUP={sealed}"))
    out = lab.rollback()                                                      # the reason given is the real one, not a later symptom
    assert "ROLLBACK-FAILED: encrypted backup but no backup_encryption_key in site_config" in out
    assert lab.head() == lab.B and "schema of" in lab.db() and "mysql" not in lab.calls() and "ROLLBACK_STARTED" not in lab.record()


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
