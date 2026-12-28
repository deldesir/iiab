"""The backup job and what a box hands it: the job (fleet-backup-mail) and the box's one command
(fleet-backup-give) run for real, on folders of the test and nowhere else. `ssh`, `sudo` and the
databases are stand-ins that come first in the path, every folder the two programs read or write is a
setting pointed into the test's own tree, and the first test holds the job to that."""
import gzip
import http.server
import io
import os
import re
import shutil
import signal
import subprocess
import tarfile
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
JOB, GIVE = REPO / "roles/ai-gateway/files/fleet-backup-mail", REPO / "scripts/fleet-backup-give"

# What sshd does with the job's key: the line in authorized_keys names the command, and what was asked is a
# variable. With root's own key (no -i) the asked command runs in a shell.
SSH = r"""#!/bin/bash
echo "$*" >> "$LAB/ssh.log"
key=""; while [[ $1 == -* ]]; do case $1 in -i) key=$2; shift 2;; -o|-F|-l|-e) shift 2;; *) shift;; esac; done
host=${1#root@}; shift
[ ! -e "$LAB/$host.says" ] || { cat "$LAB/$host.says" >&2; exit 255; }
[ ! -e "$LAB/$host.drops" ] || [[ "$*" != *"$(cat "$LAB/$host.drops")"* ]] || { echo "client_loop: send disconnect: Broken pipe" >&2; exit 255; }
[ -n "$key" ] && [ -e "$LAB/$host.line" ] || exec bash -c "$*"
[ ! -e "$LAB/$host.stream" ] || { cat "$LAB/$host.stream"; exit "$(cat "$LAB/$host.rc" 2>/dev/null || echo 0)"; }
SSH_ORIGINAL_COMMAND="$*" exec bash -c "$(cat "$LAB/$host.line")"
"""
SUDO = r"""#!/bin/bash
while [[ $1 == -* ]]; do [ "$1" != -u ] || shift; shift; done
case "$*" in
  psql*) [ ! -e "$LAB/psql-fails" ] || { echo "psql: error: connection refused" >&2; exit 2; }
         [[ $* == *"datname='"* ]] || { tr ' ' '\n' < "$LAB/databases" 2>/dev/null; exit 0; }
         for d in $(cat "$LAB/databases" 2>/dev/null); do [[ $* != *"datname='$d'"* ]] || echo 1; done ;;
  "pg_dump -Fc "*) [ ! -e "$LAB/dump-fails" ] || exit 1; echo "dump of $3" ;;
  *) exit 1 ;;
esac
"""
# The folders of a real machine that the job names as defaults; the test's configuration sets every one.
SETTINGS = ("PASSFILE", "DEST", "BOX_BACKUPS", "EXPORTS", "DUMPS", "FLOW", "BRIDGE_ENV", "BENCH")


def dump(text):
    """What a file of a backup holds here: its own name, and packed when it is a dump."""
    return gzip.compress(text.encode(), mtime=0) if text.endswith(".sql.gz") else text.encode()


class Lab:
    def __init__(self, tmp):
        self.tmp, self.bin = tmp, tmp / "bin"
        self.site = tmp / "bench/sites/site.local"
        for d in (self.bin, self.site / "private/backups", self.site / "public/files/deep", self.site / "private/files", tmp / "box", tmp / "exports", tmp / "dumps"):
            d.mkdir(parents=True)
        for name, text in (("ssh", SSH), ("sudo", SUDO)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        (tmp / "pass").write_text("a passphrase\n")
        (tmp / "key").write_text("a private half\n")
        (tmp / "bridge").write_text("EMAIL_SEND_AUTH=x\n")
        path = f"{self.bin}:/usr/bin:/bin"
        self.env = {"PATH": path, "LAB": str(tmp), "HOME": str(tmp), "FLEET_GIVE_PATH": path, "FLEET_GIVE_BENCH": str(tmp / "bench"),
                    "FLEET_GIVE_BOX": str(tmp / "box"), "FLEET_GIVE_EXPORTS": str(tmp / "exports"), "FLEET_GIVE_DUMPS": str(tmp / "dumps"),
                    "FLEET_GIVE_FLOW": str(tmp / "flow"), "FLEET_GIVE_LOCK": str(tmp / "lock"),
                    "FLEET_GIVE_PASS": str(tmp / "pass"), "FLEET_GIVE_STATE": str(tmp / "state"), "FLEET_GIVE_QUIET": str(tmp / "quiet")}

    def shop(self, enc=False, hours=3):
        end = "-enc.sql.gz" if enc else ".sql.gz"
        for stamp, age in (("20261227_060008", hours + 24), ("20261228_060008", hours)):
            for name in (f"{stamp}-site_local-database{end}", f"{stamp}-site_local-site_config_backup{'-enc' * enc}.json"):
                f = self.site / "private/backups" / name
                f.write_bytes(dump(name))
                os.utime(f, (time.time() - age * 3600,) * 2)
        (self.site / "public/files/logo of shop.png").write_text("logo")
        (self.site / "public/files/logo of shop.png").chmod(0o644)
        (self.site / "public/files/deep/é.txt").write_text("deep")
        if not (self.site / "public/files/link").is_symlink():
            (self.site / "public/files/link").symlink_to("deep/é.txt")
        (self.site / "private/files/bill.pdf").write_text("bill")
        (self.site / "site_config.json").write_text('{"db_password": "never-this", "backup_encryption_key": "own-key"}')

    def line(self, host, kind):
        (self.tmp / f"{host}.line").write_text(f"{GIVE} {kind}")

    def job(self, boxes, key=True, more="", dry="1"):
        at = {"PASSFILE": "pass", "DEST": "dest-key" if key else "dest", "BOX_BACKUPS": "box", "EXPORTS": "exports", "DUMPS": "dumps", "FLOW": "flow", "BRIDGE_ENV": "bridge", "BENCH": "bench"}
        assert set(at) == set(SETTINGS)
        (self.tmp / "conf").write_text(f'RECIPIENT=me@example.test\nBOXES="{boxes}"\n' + "".join(f"{k}={self.tmp}/{v}\n" for k, v in at.items()) + (f"SSH_KEY={self.tmp}/key\n" if key else "") + more)
        p = subprocess.run(["bash", str(JOB)], env={**self.env, "FLEET_BACKUP_CONF": str(self.tmp / "conf"), "FLEET_BACKUP_PASSDIR": str(self.tmp / "none"),
                           "TMPDIR": str(self.tmp), "DRY_RUN": dry, "KEEP_WORK": "1"}, capture_output=True, text=True)
        self.work = Path(re.search(r"workdir kept: (\S+)", p.stdout)[1])
        return p.returncode, p.stdout + p.stderr

    def give(self, kind, word="give-backup"):
        e = {**self.env, **({} if word is None else {"SSH_ORIGINAL_COMMAND": word})}
        return subprocess.run(["bash", str(GIVE), *([kind] if kind else [])], env=e, capture_output=True)

    def bundle(self, label):
        """The names and contents of the bundle the last run made for a box, opened with the passphrase."""
        f = next(iter(self.work.glob(f"{label}-*.tar.gpg")))
        raw = subprocess.run(["gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase-file", str(self.tmp / "pass"), "-d", str(f)],
                             capture_output=True, check=True, env={**os.environ, "GNUPGHOME": str(self.tmp / "gnupg")}).stdout
        with tarfile.open(fileobj=io.BytesIO(raw)) as t:
            return {m.name.removeprefix("./"): t.extractfile(m).read() for m in t.getmembers() if m.isfile()}


@pytest.fixture
def lab(tmp_path):
    (tmp_path / "gnupg").mkdir(mode=0o700)
    return Lab(tmp_path)


def tree(folder):
    out = {}
    for p in sorted(folder.rglob("*")):
        st = p.lstat()
        if p.is_symlink():
            out[str(p.relative_to(folder))] = os.readlink(p)
        elif not p.is_dir() and not p.name.endswith(".tar.gpg"):
            out[str(p.relative_to(folder))] = (oct(st.st_mode), p.read_bytes(), "" if p.name.endswith(".dump") else int(st.st_mtime))
    return out


def test_the_job_names_a_machines_folders_as_settings_only():
    """Its commands reach a folder through a setting, so a test, or a try, never writes into a real machine's."""
    code = [ln for ln in JOB.read_text().splitlines() if not ln.lstrip().startswith("#")]
    given = [ln for ln in code if re.match(rf"({'|'.join(SETTINGS)}|CONF|PASSDIR)=", ln)]
    for ln in code:
        if ln not in given:
            assert not re.search(r"(?<![\w$}])/(library|var|opt|etc|home|run)/", ln.split("   #")[0]), ln


@pytest.mark.parametrize("enc", [False, True])
def test_the_jobs_own_key_brings_the_nights_whole_backup(lab, enc):
    lab.shop(enc)
    (lab.tmp / "databases").write_text("extenddb extenddb_catalog")
    lab.line("shop.example.test", "shop")
    rc, out = lab.job("shop.example.test")
    assert rc == 0 and "all boxes backed up" in out, out
    mine = lab.bundle("shop.example.test")
    note = mine.pop("RESTORE.txt").decode()
    db = "20261228_060008-site_local-database" + ("-enc.sql.gz" if enc else ".sql.gz")
    assert set(mine) == {db, f"20261228_060008-site_local-site_config_backup{'-enc' * enc}.json", "uploaded-files.tar.gz", "extenddb-nightly.dump", "extenddb_catalog-nightly.dump"}
    assert mine[db] == dump(db) and mine["extenddb-nightly.dump"] == b"dump of extenddb\n"      # last night's set, and not the one before
    assert ("--backup-encryption-key 'own-key'" in note) == enc and "never-this" not in note and "stand-in's databases" in note
    with tarfile.open(fileobj=io.BytesIO(mine["uploaded-files.tar.gz"])) as t:
        names = {m.name: m for m in t.getmembers()}
    assert {"files/public/logo of shop.png", "files/public/deep/é.txt", "files/public/link", "files/private/bill.pdf"} <= set(names)
    assert names["files/public/link"].issym() and names["files/public/logo of shop.png"].mode == 0o644
    kept = lab.tmp / "dest-key/shop.example.test"
    assert not list(kept.rglob("backup-key")) and not list(kept.rglob("given"))            # the site's own key goes into the sealed bundle and nowhere else


@pytest.mark.parametrize("enc", [False, True])
def test_both_ways_leave_the_same_copy_and_the_same_bundle(lab, enc):
    lab.shop(enc)
    (lab.tmp / "flow").mkdir()
    (lab.tmp / "databases").write_text("temba extenddb extenddb_catalog")
    lab.line("shop.example.test", "shop")
    for again in range(2):
        bundles = []
        for key in (False, True):
            rc, out = lab.job("shop.example.test", key=key)
            assert rc == 0, out
            b = lab.bundle("shop.example.test")
            with tarfile.open(fileobj=io.BytesIO(b.pop("uploaded-files.tar.gz"))) as t:
                bundles.append((b, sorted((m.name, m.mode, m.size, m.linkname) for m in t.getmembers() if not m.isdir())))
        assert bundles[0] == bundles[1]
        old, new = tree(lab.tmp / "dest/shop.example.test"), tree(lab.tmp / "dest-key/shop.example.test")
        assert old == new and len(old) >= 8 and ("files/public/logo of shop.png" in new) == (again == 0)
        (lab.site / "public/files/logo of shop.png").unlink(missing_ok=True)                # the second time: a file taken off the shop leaves the copy too


@pytest.mark.parametrize("key", [True, False])
def test_the_job_says_which_key_it_signed_in_with(lab, key):
    """A try whose configuration forgot the key would otherwise look like one that used it."""
    lab.shop()
    lab.line("shop.example.test", "shop")
    rc, out = lab.job("shop.example.test", key=key)
    assert rc == 0 and out.count(f"with {lab.tmp}/key\n" if key else "with root's own key\n") == 2, out


def test_with_its_own_key_the_job_offers_no_other_and_asks_one_word(lab):
    lab.shop()
    lab.line("shop.example.test", "shop")
    assert lab.job("shop.example.test")[0] == 0
    said = (lab.tmp / "ssh.log").read_text().splitlines()
    assert len(said) == 1 and said[0].endswith("root@shop.example.test give-backup")
    for option in ("-F /dev/null", f"-i {lab.tmp}/key", "IdentitiesOnly=yes", "IdentityAgent=none", "ControlPath=none", "BatchMode=yes"):
        assert option in said[0]
    (lab.tmp / "shop.example.test.line").unlink()                                          # the key is on the box without its limit: the word is no program there
    rc, out = lab.job("shop.example.test")
    assert rc == 1 and "FAILED: shop.example.test" in out
    (lab.tmp / "ssh.log").unlink()
    assert lab.job("shop.example.test", key=False)[0] == 0                                 # the setting empty: as before, and root's own key
    said = (lab.tmp / "ssh.log").read_text()
    assert "-i " not in said and "give-backup" not in said


def test_the_box_answers_nothing_but_the_one_word(lab):
    lab.shop()
    for word in (None, "", "bash", "cat /etc/shadow", "give-backup; id", "give-backup ", "rsync --server --sender . /", "internal-sftp", "give-backup\nid", "$(id)"):
        p = lab.give("shop", word)
        assert p.returncode == 64 and p.stdout == b"" and b"does nothing else" in p.stderr, word
    for kind in ("", "root", "shop; id"):
        p = lab.give(kind)
        assert p.returncode == 1 and p.stdout == b"" and b"names no kind of machine" in p.stderr


def test_who_signs_in_cannot_point_it_at_other_folders(lab):
    """The first lines alone, up to the settings: what they come to with and without a sign-in."""
    text = GIVE.read_text()
    text = text[:text.index("\nstop() {")] + '\necho "$PATH $BENCH $BOX_BACKUPS $EXPORTS $DUMPS $FLOW $LOCK $PASS $STATE $QUIET"\n'
    here = subprocess.run(["bash", "-c", text], env=lab.env, capture_output=True, text=True).stdout
    there = subprocess.run(["bash", "-c", text], env={**lab.env, "SSH_CONNECTION": "10.0.0.1 5 10.0.0.2 22"}, capture_output=True, text=True).stdout
    assert here.count(str(lab.tmp)) == 10 and str(lab.tmp) not in there and "/home/frappe/frappe-bench /library/backups/box /library/backups /var/backups" in there and there.endswith(" /etc/iiab/fleet-backup.passphrase /var/lib/fleet /etc/iiab/fleet-quiet\n")


def test_a_box_that_cannot_give_a_whole_backup_fails_the_run(lab):
    lab.line("shop.example.test", "shop")
    (lab.site / "private/backups/20261228_060008-site_local-files.tar").write_text("no database")
    rc, out = lab.job("shop.example.test")
    assert rc == 1 and "no finished database backup in" in out and "FAILED: shop.example.test" in out
    lab.shop()
    (lab.tmp / "flow").mkdir()
    (lab.tmp / "databases").write_text("temba")
    (lab.tmp / "dump-fails").touch()
    rc, out = lab.job("shop.example.test")
    assert rc == 1 and "the database temba could not be dumped" in out and not (lab.tmp / "dest-key/shop.example.test").exists()      # nothing half taken
    (lab.tmp / "dump-fails").unlink()
    assert lab.job("shop.example.test")[0] == 0 and "pg_restore --clean --if-exists -d temba" in lab.bundle("shop.example.test")["RESTORE.txt"].decode()
    (lab.tmp / "databases").write_text("")
    for _ in range(2):                                                                       # the flow engine is there and its database is not, or nothing answers: the rest goes, and the run fails
        rc, out = lab.job("shop.example.test")
        assert rc == 1 and "mailed without the flow engine's database" in out and "FAILED: shop.example.test" in out
        assert "20261228_060008-site_local-database.sql.gz" in lab.bundle("shop.example.test")
        (lab.tmp / "psql-fails").touch()
    (lab.tmp / "flow").rmdir()
    assert lab.job("shop.example.test")[0] == 0                                             # a shop without the flow engine asks nothing of PostgreSQL
    (lab.tmp / "dumps/extenddb-nightly.dump").write_text("another night's")
    rc, out = lab.job("shop.example.test")
    assert rc == 1 and "mailed without the database extenddb" in out
    (lab.tmp / "dumps/extenddb-nightly.dump").unlink()
    whole = lab.give("shop").stdout
    half = whole[:len(whole) // 2]
    for cut, rc_ssh in ((half, 0), (half, 255), (whole[:5120], 1), (b"", 0), (b"hello\n", 0), (whole, 1)):      # cut short, whatever ssh says of it
        (lab.tmp / "shop.example.test.stream").write_bytes(cut)
        (lab.tmp / "shop.example.test.rc").write_text(str(rc_ssh))
        rc, out = lab.job("shop.example.test")
        assert rc == 1 and "FAILED: shop.example.test" in out, (len(cut), rc_ssh, out)


def test_a_box_that_hands_over_something_else_is_refused(lab):
    """A box somebody else holds: what it sends must not bring a file of this machine into the mail."""
    lab.shop()
    lab.line("shop.example.test", "shop")
    (lab.tmp / "own-secret").write_text("the observer's own")
    whole = lab.give("shop").stdout

    def send(keep=lambda m: True, *extra):
        out = io.BytesIO()
        with tarfile.open(fileobj=io.BytesIO(whole)) as old, tarfile.open(fileobj=out, mode="w", format=tarfile.GNU_FORMAT) as new:
            for m in filter(keep, old.getmembers()):
                new.addfile(m, old.extractfile(m) if m.isfile() else None)
            for t in extra:
                new.addfile(t)
        (lab.tmp / "shop.example.test.stream").write_bytes(out.getvalue())
        return lab.job("shop.example.test")

    def odd(name, to="", kind=tarfile.SYMTYPE):
        t = tarfile.TarInfo(name)
        t.type, t.linkname = kind, to
        return t
    secret = str(lab.tmp / "own-secret")
    for one in (odd("./backup-key", secret), odd("./temba-nightly.dump", secret), odd("./20261228_060008-more", "/etc/hostname"), odd("./pipe", kind=tarfile.FIFOTYPE)):
        rc, out = send(lambda m: True, one)
        assert rc == 1 and "no plain file" in out, out
    for top in ("./public", "./public/files"):                                              # the folder of the uploads, itself a link to a folder here
        rc, out = send(lambda m, top=top: not m.name.startswith(top), odd(top, str(lab.tmp)))
        assert rc == 1 and "no plain file" in out, out
    rc, out = send(lambda m: m.name != "given")
    assert rc == 1 and "is not whole" in out
    assert send()[0] == 0                                                                   # and as it was, it passes


def test_a_machine_that_turns_the_job_away_is_a_fault_and_one_that_is_off_is_not(lab):
    (lab.tmp / "exports/control-plane-export-20261227-030401.tar.gpg").write_text("older")
    os.utime(lab.tmp / "exports/control-plane-export-20261227-030401.tar.gpg", (time.time() - 90000,) * 2)
    (lab.tmp / "exports/control-plane-export-20261228-030425.tar.gpg").write_text("sealed")
    lab.line("hub.example.test", "hub")
    rc, out = lab.job("hub=hub.example.test")
    assert rc == 0 and [p.name for p in (lab.tmp / "dest-key/hub.example.test").rglob("*.gpg")] == ["control-plane-export-20261228-030425.tar.gpg"], out
    assert lab.job("hub=hub.example.test", key=False)[0] == 0
    assert [p.name for p in (lab.tmp / "dest/hub.example.test").rglob("*.gpg")] == ["control-plane-export-20261228-030425.tar.gpg"]
    for key in (True, False):
        for says, off in (("ssh: connect to host hub.example.test port 22: Connection timed out", True), ("ssh: Could not resolve hostname hub.example.test: Name or service not known", True),
                          ("Connection to 10.0.0.1 port 22 timed out", True), ("Read from remote host hub.example.test: No route to host", True),
                          ("Connection to hub.example.test closed by remote host.", True), ("Connection closed by 10.0.0.1 port 22", False), ("Connection reset by 10.0.0.1 port 22", False), ("root@hub.example.test: Permission denied (publickey).", False),
                          ("Host key verification failed.", False), ('Load key "/k": invalid format\nroot@hub.example.test: Permission denied (publickey).', False)):
            (lab.tmp / "hub.example.test.says").write_text(says + "\n")
            rc, out = lab.job("hub=hub.example.test", key=key)
            assert (rc, "UNREACHABLE" in out, "FAILED: hub.example.test" in out) == ((0, True, False) if off else (1, False, True)), (key, says, out)
            assert says.splitlines()[-1] in out                                             # and ssh's own words are in the log
            rc, out = lab.job("box=hub.example.test", key=key)
            assert (rc, "UNREACHABLE" in out) == ((0, True) if off else (1, False)), (key, says, out)


def export(lab, stamp, *parts, hours=2):
    for part in parts:
        f = lab.tmp / f"exports/control-plane-{part}-{stamp}.tar.gpg"
        f.write_text(f"{part} of {stamp}")
        os.utime(f, (time.time() - hours * 3600,) * 2)


def copies(lab, key):
    out = {p.name: p.read_text() for p in (lab.tmp / ("dest-key" if key else "dest") / "hub.example.test").rglob("*.gpg")}
    shutil.rmtree(lab.tmp / ("dest-key" if key else "dest"), ignore_errors=True)
    return out


@pytest.mark.parametrize("key", [True, False], ids=["its own key", "root's key"])
def test_both_files_of_the_hubs_export_leave_the_hub(lab, key):
    export(lab, "20261227-030401", "export", hours=26)
    export(lab, "20261228-030425", "records", "rest")
    (lab.tmp / "exports/control-plane-records-20261229-030000.tar.gpg.part").write_text("being written")
    (lab.tmp / "exports/control-plane-notes-20261229-030000.tar.gpg").write_text("something else")
    lab.line("hub.example.test", "hub")
    rc, out = lab.job("hub=hub.example.test", key=key)
    assert rc == 0, out
    assert copies(lab, key) == {f"control-plane-{p}-20261228-030425.tar.gpg": f"{p} of 20261228-030425" for p in ("records", "rest")}
    for part in ("records", "rest"):                                            # each in a mail of its own, which says what it is
        assert f"control-plane-{part}-20261228-030425.tar.gpg" in out and (lab.work / f"control-plane-{part}-20261228-030425.tar.gpg").exists()


@pytest.mark.parametrize("key", [True, False], ids=["its own key", "root's key"])
@pytest.mark.parametrize("half", ["records", "rest"])
def test_half_an_export_fails_the_run_and_the_last_whole_one_goes(lab, key, half):
    """The names say which one is newer, whatever the files' own dates say."""
    lab.line("hub.example.test", "hub")
    export(lab, "20261228-030425", half, hours=30)
    rc, out = lab.job("hub=hub.example.test", key=key)
    assert rc == 1 and "FAILED: hub.example.test" in out and copies(lab, key) == {}, out
    export(lab, "20261227-030401", "records", "rest")
    export(lab, "20261226-030401", "export", hours=1)
    rc, out = lab.job("hub=hub.example.test", key=key)
    assert rc == 1 and "a half of the newest export" in out and "FAILED: hub.example.test" in out, out
    assert set(copies(lab, key)) == {f"control-plane-{p}-20261227-030401.tar.gpg" for p in ("records", "rest")}


@pytest.mark.parametrize("key", [True, False], ids=["its own key", "root's key"])
def test_an_export_dated_ahead_does_not_hide_the_later_ones(lab, key):
    """A clock that was wrong for one night: its export would stay the newest for years."""
    export(lab, "20361228-030000", "records", "rest")
    export(lab, "20261228-030425", "records", "rest")
    lab.line("hub.example.test", "hub")
    rc, out = lab.job("hub=hub.example.test", key=key)
    assert rc == 0 and set(copies(lab, key)) == {f"control-plane-{p}-20261228-030425.tar.gpg" for p in ("records", "rest")}, out


def test_a_mail_carries_its_text_to_the_end(lab):
    """The real curl, and a mail bridge that keeps what it is sent."""
    got = []

    class Bridge(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(self.rfile.read(int(self.headers["Content-Length"])).decode(errors="replace"))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Bridge)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    export(lab, "20261228-030425", "records", "rest")
    lab.line("hub.example.test", "hub")
    rc, out = lab.job("hub=hub.example.test", more=f"BRIDGE_URL=http://127.0.0.1:{server.server_port}/send-file\n", dry="0")
    server.shutdown()
    assert rc == 0 and len(got) == 2, out
    for part, mail in zip(("records", "rest"), got):
        assert f'filename="control-plane-{part}-20261228-030425.tar.gpg"' in mail and f"{part} of 20261228-030425" in mail and "me@example.test" in mail
        assert f"gpg -d control-plane-{part}-20261228-030425.tar.gpg | tar x" in mail and "import-control-plane.sh control-plane-records-20261228-030425.tar.gpg" in mail
        assert "Keep both in one folder" in mail and "days." in mail


@pytest.mark.parametrize("key", [True, False], ids=["its own key", "root's key"])
def test_a_hub_without_an_export_fails_the_run(lab, key):
    lab.line("hub.example.test", "hub")
    rc, out = lab.job("hub=hub.example.test", key=key)
    assert rc == 1 and "FAILED: hub.example.test" in out, out


def test_the_backup_key_and_the_records_key_do_not_open_each_others_door(lab):
    export(lab, "20261228-030425", "records", "rest")
    for word in ("which-records", "give-records 20261228-030425", "have-records 20261228-030425 whole"):
        assert lab.give("hub", word).returncode == 64
    p = lab.give("records", "give-backup")
    assert p.returncode == 64 and p.stdout == b""


def test_a_box_without_a_bench_hands_over_its_newest_dated_copy(lab):
    for day in ("2026-12-27", "2026-12-28"):
        (lab.tmp / "box" / day).mkdir()
        (lab.tmp / "box" / day / f"box-data-{day}.tar.gz").write_text(day)
    (lab.tmp / "box/2026-12-28/school.sql.gz.new").write_text("not finished")
    os.utime(lab.tmp / "box/2026-12-27", (time.time() - 90000,) * 2)
    lab.line("school.example.test", "box")
    for key in (True, True, False, False):                     # the second run of a day leaves the first one's bundle out
        rc, out = lab.job("box=school.example.test", key=key)
        assert rc == 0, out
        got = lab.bundle("school.example.test")
        assert set(got) == {"box-data-2026-12-28.tar.gz", "RESTORE.txt"} and got["box-data-2026-12-28.tar.gz"] == b"2026-12-28"
        assert 'tar -xzpf "$f" -C /' in got["RESTORE.txt"].decode()


def test_a_stopped_job_deletes_its_work_folder(lab):
    """A stop signals every process of the job, the ones its clean-up has just started too, and the folder holds unpacked dumps."""
    lab.job("box=school.example.test")                         # writes the configuration
    kept = set(lab.tmp.glob("dest*-work.*"))
    for name, text in (("ssh", 'touch "$LAB/asked"; sleep 30 & wait'), ("rm", 'sleep 0.5; exec /usr/bin/rm "$@"')):
        (lab.bin / name).write_text(f"#!/bin/sh\n{text}\n")
        (lab.bin / name).chmod(0o755)
    p = subprocess.Popen(["bash", str(JOB)], env={**lab.env, "FLEET_BACKUP_CONF": str(lab.tmp / "conf"), "FLEET_BACKUP_PASSDIR": str(lab.tmp / "none"), "DRY_RUN": "1"},
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(400):
        if (lab.tmp / "asked").exists():
            break
        time.sleep(0.05)
    assert set(lab.tmp.glob("dest*-work.*")) - kept
    for _ in range(2):
        os.killpg(p.pid, signal.SIGTERM)
        time.sleep(0.2)
    p.wait(timeout=20)
    assert set(lab.tmp.glob("dest*-work.*")) == kept


def test_root_s_own_key_says_too_when_the_flow_engines_database_is_not_there(lab):
    """As with the job's key: the rest is mailed and the run fails, since nobody reads a night's journal when all is said to be well."""
    lab.shop()
    (lab.tmp / "flow").mkdir()
    for how in ("databases", "psql-fails", "shop.example.test.drops"):                       # the last: the line drops as the box is asked whether it has one
        (lab.tmp / how).write_text("test -d" if how.endswith("drops") else "")
        rc, out = lab.job("shop.example.test", key=False)
        assert rc == 1 and "mailed without the flow engine's database" in out and "FAILED: shop.example.test" in out
        assert "20261228_060008-site_local-database.sql.gz" in lab.bundle("shop.example.test")
    (lab.tmp / "shop.example.test.drops").unlink()
    (lab.tmp / "flow").rmdir()
    assert lab.job("shop.example.test", key=False)[0] == 0


@pytest.mark.parametrize("key", [True, False])
def test_a_dump_still_being_written_is_not_the_nights_backup(lab, key):
    lab.shop(hours=20)
    lab.line("shop.example.test", "shop")
    made = lab.site / "private/backups"
    (made / "20261228_190000-site_local-database.sql.gz").write_bytes(dump("x.sql.gz")[:9])      # no copy of the site's settings beside it yet
    (made / "20261228_200000-site_local-partial-database.sql.gz").write_text("two tables")
    (made / "20261228_200000-site_local-site_config_backup.json").write_text("{}")
    rc, out = lab.job("shop.example.test", key=key)
    assert rc == 0 and "20261228_060008-site_local-database.sql.gz" in lab.bundle("shop.example.test") and "STALE 20h" in out, out
    (made / "20261228_190000-site_local-site_config_backup.json").write_text("{}")
    for cut in (dump("x.sql.gz")[:9], b""):                                                  # its set looks finished, and the dump is cut short or empty
        (made / "20261228_190000-site_local-database.sql.gz").write_bytes(cut)
        rc, out = lab.job("shop.example.test", key=key)
        assert rc == 1 and "20261228_190000-site_local-database.sql.gz is not whole" in out, out
    (made / "20261228_190000-site_local-database.sql.gz").write_bytes(dump("x.sql.gz"))
    rc, out = lab.job("shop.example.test", key=key)
    assert rc == 0 and "20261228_190000-site_local-database.sql.gz" in lab.bundle("shop.example.test") and "STALE" not in out, out


@pytest.mark.parametrize("key", [True, False])
def test_a_backups_name_brings_no_file_of_this_machine(lab, key):
    """The folder of the backups is the web account's: a name with blanks would read as several files here."""
    lab.shop()
    lab.line("shop.example.test", "shop")
    for name in (f"x {lab.tmp}/pass y-database.sql.gz", "20261228_230000-$(touch HACKED)-database.sql.gz", "20261228_230000 -site_local-database.sql.gz"):
        (lab.site / "private/backups" / name.replace("/", "_")).write_text("odd")
    rc, out = lab.job("shop.example.test", key=key)
    assert rc == 0 and set(lab.bundle("shop.example.test")) == {"20261228_060008-site_local-database.sql.gz", "20261228_060008-site_local-site_config_backup.json",
                                                                "uploaded-files.tar.gz", "RESTORE.txt"}, out


def test_a_box_that_never_ends_does_not_keep_the_others_waiting(lab):
    lab.shop()
    lab.line("shop.example.test", "shop")
    (lab.tmp / "slow.example.test.line").write_text("sleep 60")
    began = time.time()
    rc, out = lab.job("slow.example.test shop.example.test", more="TAKE_LIMIT=2s\n")
    assert rc == 1 and time.time() - began < 40 and "did not end within 2s" in out and "FAILED: slow.example.test" in out and lab.bundle("shop.example.test")


def test_what_cannot_be_unpacked_or_does_not_fit_fails_the_run(lab):
    lab.shop()
    lab.line("shop.example.test", "shop")
    whole = lab.give("shop").stdout

    def send(*extra):
        out = io.BytesIO()
        with tarfile.open(fileobj=io.BytesIO(whole)) as old, tarfile.open(fileobj=out, mode="w", format=tarfile.GNU_FORMAT) as new:
            for t in extra:
                new.addfile(t, io.BytesIO(b"x" * t.size))
            for m in old.getmembers():
                new.addfile(m, old.extractfile(m) if m.isfile() else None)
        (lab.tmp / "shop.example.test.stream").write_bytes(out.getvalue())
        return lab.job("shop.example.test")
    one, under = tarfile.TarInfo("./a"), tarfile.TarInfo("./a/b")
    one.size = under.size = 1
    rc, out = send(one, under)                                                              # everything else is there, the last file too
    assert rc == 1 and "could not be unpacked" in out and not (lab.tmp / "dest-key/shop.example.test").exists(), out
    huge = lab.tmp / "huge"
    with huge.open("wb") as fh:
        fh.truncate(1 << 43)
    p = subprocess.run(["tar", "-C", str(lab.tmp), "-S", "--format=gnu", "-cf", "-", "./huge"], capture_output=True, check=True)
    (lab.tmp / "shop.example.test.stream").write_bytes(p.stdout[:-10240] + whole if p.stdout[-10240:].strip(b"\0") == b"" else p.stdout.rstrip(b"\0") + b"\0" * (-len(p.stdout.rstrip(b"\0")) % 512) + whole)
    rc, out = lab.job("shop.example.test")
    assert rc == 1 and ("larger than the room left" in out or "could not be unpacked" in out) and not (lab.tmp / "dest-key/shop.example.test").exists(), out


def test_one_backup_at_a_time_and_nothing_for_other_accounts_to_read(lab):
    lab.shop()
    (lab.tmp / "databases").write_text("extenddb")
    lab.line("shop.example.test", "shop")
    held = subprocess.Popen(["flock", str(lab.tmp / "lock"), "sleep", "30"])
    time.sleep(0.5)
    rc, out = lab.job("shop.example.test")
    held.kill()
    subprocess.run(["pkill", "-P", str(held.pid)], check=False)
    assert rc == 1 and "FAILED: shop.example.test" in out
    subprocess.run(["fuser", "-k", str(lab.tmp / "lock")], capture_output=True, check=False)
    assert lab.job("shop.example.test")[0] == 0
    assert (lab.tmp / "dumps/extenddb-nightly.dump").stat().st_mode & 0o077 == 0 and not list((lab.tmp / "dumps").glob("*.new"))
    assert (lab.tmp / "dest-key").stat().st_mode & 0o077 == 0 and self_made(lab.tmp / "dest-key")


def self_made(folder):
    return all(p.stat().st_mode & 0o077 == 0 for p in folder.iterdir())


def test_a_key_that_is_named_and_not_there_stops_the_job_before_anything(lab):
    lab.shop()
    (lab.tmp / "conf").write_text(f'RECIPIENT=me@example.test\nBOXES="shop.example.test"\nDEST={lab.tmp}/dest\nPASSFILE={lab.tmp}/pass\nSSH_KEY={lab.tmp}/no-such-key\n')
    p = subprocess.run(["bash", str(JOB)], env={**lab.env, "FLEET_BACKUP_CONF": str(lab.tmp / "conf")}, capture_output=True, text=True)
    assert p.returncode == 2 and "is not there" in p.stderr and not (lab.tmp / "ssh.log").exists()


def test_the_program_comes_with_the_roles():
    assert "    - fleet-backup-give\n" in (REPO / "roles/fleet_agent/tasks/enable-or-disable.yml").read_text()
    assert "/usr/local/sbin/fleet-backup-give" in (REPO / "scripts/fleet-install/install-fleet.sh").read_text()
