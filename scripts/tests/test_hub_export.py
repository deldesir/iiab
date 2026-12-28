"""The hub's export in two files, from the hub that writes it to the machine that stands by: the export script, what
hands its records over (fleet-backup-give records), what fetches them (take-records.sh) and the import, each run for
real in a tree of the test. The machine's programs are stand-ins, and gpg, tar, rsync and openssl are the real ones."""
import datetime as dt
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest
import yaml
from jinja2.nativetypes import NativeEnvironment

from fleet_tool import checks

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
INSTALL = SCRIPTS / "fleet-install"
GIVE = SCRIPTS / "fleet-backup-give"
ROLE = REPO / "roles" / "fleet_hub"

# Each folder of a machine that the export names; the script runs with every one of them inside the test's own tree.
FOLDERS = re.compile(r"(?<![\w.$}])/(etc|usr/local|var|library|home/frappe|opt/iiab|root)(?=/)")
# What a hub needs to act, and what only that machine has: each a text of its own, looked for in every file of the records.
SECRETS = {"etc/iiab/fleet-lease-codes/box-002.code": "secret-day-code", "etc/iiab/fleet-backup.passphrase": "secret passphrase", "etc/iiab/fleet-backup.passphrase.d/box-002": "secret-of-a-box",
           "var/lib/fleet/assistant/box-002.json": "secret-pair-of-an-assistant", "opt/iiab/snipe-it/.env": "DB_DATABASE=snipe\nAPP_KEY=secret-of-the-register",
           "opt/iiab/snipe-it/storage/app/a": "secret-invoice", "opt/iiab/snipe-it/public/uploads/a": "secret-photo", "etc/iiab/local_vars.yml": "secret-setting: x",
           "etc/iiab/fleet-vars/box-000.local_vars.yml": "a: secret-setting-pulled",
           "var/lib/fleet/runrole-vars-box-000-20261201-030000.json": '{"a": "secret-given-to-a-role"}', "var/lib/fleet/runrole-vars-former-name-20261101-030000.json": '{"a": "secret-of-a-former-name"}',
           "var/lib/fleet/site_config.site.local.before-rebuild.json": '{"a": "secret-of-a-rebuild"}',
           "home/frappe/frappe-bench/sites/shop.local/site_config.json": '{"db_name": "_shop", "db_password": "secret-of-the-other-site"}'}
RECORDS = {"etc/iiab/fleet.yml": "boxes: [{id: box-000, local: true}, {id: box-002}]\n", "etc/iiab/fleet.conf": "FLEET_PUBLIC_URL=http://hub.example.test:8931\n", "etc/iiab/fleet-catalog.yml": "services: {}\n",
           "etc/iiab/fleet-releases/r1.manifest": "r1", "etc/iiab/fleet-vars/box-002.local_vars.yml": "a: b", "var/lib/fleet/leases/box-002.json": "{}", "var/lib/fleet/checks/box-002/one.json": "{}",
           "home/frappe/frappe-bench/sites/fleet.local/site_config.json": '{"db_name": "_fleet_local", "db_password": "p", "encryption_key": "old"}',
           "home/frappe/frappe-bench/apps/fleet_ops/pyproject.toml": "", "home/frappe/frappe-bench/apps/fleet_ops/fleet_ops/public/a.js": "",
           "etc/semaphore/config.json": '{"access_key_encryption": "old", "cookie_hash": "old", "cookie_encryption": "old"}', "etc/nginx/sites-enabled/fleet-tailnet.conf": "server {\n    listen 10.9.0.99:8931;\n}\n",
           "etc/nginx/sites-enabled/shop.conf": "server {}", "root/.ssh/known_hosts": "shop.example.test ssh-ed25519 AAAA\n"}
NOT_TAKEN = {"var/lib/fleet/ssh/root@shop": "a connection", "var/lib/fleet/standby-has": "20261201-030000 whole 1", "var/lib/fleet/one.log": "a log"}

# `bench --site NAME backup` leaves a dump and two archives, as Frappe names them (sites/NAME.enc: the site encrypts its own; sites/NAME.none: it
# says it did and left nothing; sites/NAME.big: a dump of 4 MB), and prints their names at its end. Another run is writing a later one of the same
# site at that moment. The rest of what sudo is asked for is git and PostgreSQL.
SUDO = r"""#!/bin/bash
case "$*" in
  *"bench --site "*" backup"*) site=$(sed -E 's/.*--site ([^ ]+) backup.*/\1/' <<< "$*"); d=$HUB/home/frappe/frappe-bench/sites/$site/private/backups
      mkdir -p "$d"; [ ! -e "$d/../../../$site.none" ] || exit 0
      e=""; [ ! -e "$d/../../../$site.enc" ] || e=-enc
      n=$d/20261228_030000-x; { echo "dump of $site"; [ ! -e "$d/../../../$site.big" ] || head -c 4194304 /dev/zero; } | gzip > "$n-database$e.sql.gz"
      for x in files private-files; do tar -cf "$n-$x$e.tar" -T /dev/null; done; echo half > "$d/20261228_030001-x-database$e.sql.gz"
      printf '%s\n' "Backup Summary for $site at 2026-12-28 03:00:00" "Config  : $n-site_config_backup$e.json 1.0KiB" "Database: $n-database$e.sql.gz 1.0KiB" "Public  : $n-files$e.tar 10.0KiB" "Private : $n-private-files$e.tar 10.0KiB" ;;
  *pg_dump*) echo "tasks" ;;
  *"rev-parse HEAD"*) echo 0123456789012345678901234567890123456789 ;;
  *"remote get-url"*) echo https://user:secret-token@example.test/app.git ;;
  *symbolic-ref*) echo develop ;;
esac
"""


def program(folder, name, body):
    (folder / name).write_text(body if body.startswith("#!") else f"#!/bin/bash\n{body}\n")
    (folder / name).chmod(0o755)


class Hub:
    """The machine that acts: one of everything an export takes, and one of everything it keeps from the records."""

    def __init__(self, tmp):
        self.tmp, self.root, self.bin, self.out = tmp, tmp / "hub", tmp / "hub-programs", tmp / "hub/library/backups"
        for rel, text in {**SECRETS, **RECORDS, **NOT_TAKEN}.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text + ("" if text.endswith("\n") or not text else "\n"))
        for d in (self.out, self.root / "var/tmp", self.bin, tmp / "gnupg"):
            d.mkdir(parents=True, exist_ok=True)
        (tmp / "gnupg").chmod(0o700)
        self.key = self.root / "etc/iiab/fleet-lease.key"
        subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(self.key)], check=True, capture_output=True)
        subprocess.run(["openssl", "pkey", "-in", str(self.key), "-pubout", "-out", str(self.key.with_suffix(".pub"))], check=True, capture_output=True)
        program(self.bin, "sudo", SUDO)
        program(self.bin, "mysqldump", "echo the register")
        program(self.bin, "systemctl", "")
        program(self.bin, "tailscale", "exit 1")
        program(self.bin, "python3", f'exec "{sys.executable}" "$@"')
        text = FOLDERS.sub(lambda m: f"{self.root}/{m[1]}", (INSTALL / "export-control-plane.sh").read_text())
        self.script = tmp / "export.sh"
        self.script.write_text(text)
        self.env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(tmp), "HUB": str(self.root), "GNUPGHOME": str(tmp / "gnupg")}

    def export(self, *args, **env):
        r = subprocess.run(["bash", str(self.script), *args], env={**self.env, **env}, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def exports(self):
        return sorted(p.name for p in self.out.iterdir())

    def open(self, name):
        """What an encrypted file of the export holds: path to content."""
        raw = subprocess.run(["gpg", "--batch", "--quiet", "--passphrase-file", str(self.root / "etc/iiab/fleet-backup.passphrase"), "-d", str(self.out / name)], env=self.env, capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(raw)) as t:
            return {m.name.removeprefix("./"): t.extractfile(m).read() for m in t.getmembers() if m.isfile()}


@pytest.fixture
def hub(tmp_path):
    return Hub(tmp_path)


def test_the_script_runs_in_the_tests_tree_alone(hub):
    """Every folder of a machine it names is moved into the test's own tree before it runs. The one left is a word in the text of a manifest."""
    code = "\n".join(ln for ln in hub.script.read_text().splitlines() if not ln.lstrip().startswith("#"))
    assert re.findall(r"(?<![\w.$}])/(?:etc|usr|var|library|home|opt|root|run|srv|boot|tmp)\b.*", code.replace(str(hub.root), "TREE")) == ["/root"]


def test_the_records_hold_nothing_a_hub_acts_with(hub):
    rc, out = hub.export()
    assert rc == 0 and "EXPORT-OK" in out, out
    records, rest = hub.exports()
    stamp = re.fullmatch(r"control-plane-records-(\d{8}-\d{6})\.tar\.gpg", records)[1]
    assert rest == f"control-plane-rest-{stamp}.tar.gpg" and all((hub.out / f).stat().st_mode & 0o777 == 0o600 for f in (records, rest))
    has, others = hub.open(records), hub.open(rest)
    key = hub.key.read_text().splitlines()[1]
    for text in [key, *("secret-token",), *(s.split("=")[-1] if "APP_KEY" in s else re.search(r"secret[-\w ]*", s)[0] for s in SECRETS.values())]:
        assert not [n for n, body in has.items() if text.encode() in body], text
    assert [n for n in has if re.search(r"^(erp|snipeit|kuma)/|passphrase|assistant|lease-codes|lease\.key|local_vars\.yml$", n)] == ["etc/iiab/fleet-vars/box-002.local_vars.yml"]
    # and everything the other file is for is there
    assert others["etc/iiab/fleet-lease.key"] == hub.key.read_bytes() and others["etc/iiab/fleet-lease-codes/box-002.code"] == b"secret-day-code\n"
    assert {"etc/iiab/fleet-backup.passphrase", "etc/iiab/fleet-backup.passphrase.d/box-002", "var/lib/fleet/assistant/box-002.json", "erp/shop.local/site_config.json",
            "erp/shop.local/20261228_030000-x-database.sql.gz", "snipeit/snipe.sql.gz", "snipeit/files.tar", "reference/local_vars.yml", "etc/iiab/fleet-vars/box-000.local_vars.yml", "reference/nginx/shop.conf", "MANIFEST.txt",
            "var/lib/fleet/runrole-vars-box-000-20261201-030000.json", "var/lib/fleet/site_config.site.local.before-rebuild.json"} <= set(others)
    assert not [n for n in {**has, **others} if "20261228_030001" in n]          # what another run was writing


def test_the_two_files_together_hold_what_one_did(hub):
    hub.export()
    has, others = (hub.open(n) for n in hub.exports())
    want = {"etc/iiab/fleet.yml", "etc/iiab/fleet.conf", "etc/iiab/fleet-catalog.yml", "etc/iiab/fleet-lease.pub", "etc/iiab/fleet-releases/r1.manifest", "etc/iiab/fleet-vars/box-002.local_vars.yml",
            "var/lib/fleet/leases/box-002.json", "var/lib/fleet/checks/box-002/one.json", "site/site_config.json", "site/20261228_030000-x-database.sql.gz", "site/20261228_030000-x-files.tar",
            "site/20261228_030000-x-private-files.tar", "app/fleet_ops/pyproject.toml", "app/fleet_ops.commit", "semaphore/config.json", "semaphore/semaphore.pgdump", "nginx/fleet-tailnet.conf",
            "reference/known_hosts", "reference/apps.txt", "MANIFEST.txt"}
    assert want <= set(has) and not {n for n in {**has, **others} if n.rpartition("/")[2] in ("root@shop", "standby-has", "one.log")}
    assert set(has) & set(others) == {"MANIFEST.txt"}
    assert has["reference/apps.txt"].decode().split() == ["fleet_ops", "https://example.test/app.git", "develop", "0123456789012345678901234567890123456789"]
    assert b"control-plane-rest-" in has["MANIFEST.txt"] and b"control-plane-records-" in others["MANIFEST.txt"]


def test_the_rest_has_its_name_before_the_records_have_theirs(hub):
    """A hub that stands by asks for records: when it sees some, the other file is there too."""
    program(hub.bin, "mv", f'echo "$*" >> "{hub.tmp}/moved"\nexec /usr/bin/mv "$@"')
    hub.export()
    named = [ln.rpartition("/")[2] for ln in (hub.tmp / "moved").read_text().splitlines() if ".part " in ln]
    assert [n.split("-")[2] for n in named] == ["rest", "records"]


def test_an_export_goes_whole_and_an_older_one_file_export_ages_out_with_them(hub):
    for day in range(1, 5):
        (hub.out / f"control-plane-export-202612{day:02}-030000.tar.gpg").write_text("one file")
    for name in ("control-plane-rest-20261205-030000.tar.gpg", "control-plane-records-20261206-030000.tar.gpg", "control-plane-rest-20261206-030000.tar.gpg", "notes.txt", "control-plane-export-old.tar.gpg"):
        (hub.out / name).write_text("x")
    assert hub.export(KEEP="4")[0] == 0
    left = [n for n in hub.exports() if not re.search(dt.date.today().strftime("%Y%m%d"), n)]
    assert left == ["control-plane-export-20261204-030000.tar.gpg", "control-plane-export-old.tar.gpg", "control-plane-records-20261206-030000.tar.gpg",
                    "control-plane-rest-20261205-030000.tar.gpg", "control-plane-rest-20261206-030000.tar.gpg", "notes.txt"]


def test_an_export_made_with_the_clock_behind_is_kept(hub):
    for name in ("control-plane-records-20361206-030000.tar.gpg", "control-plane-rest-20361206-030000.tar.gpg"):
        (hub.out / name).write_text("x")
    assert hub.export(KEEP="1")[0] == 0
    assert [n for n in hub.exports() if "20361206" not in n] == hub.exports() and len(hub.exports()) == 2


@pytest.mark.parametrize("text", ["boxes: [", "nothing: here\n"])
def test_without_a_readable_inventory_no_settings_go_with_the_records(hub, text):
    (hub.root / "etc/iiab/fleet.yml").write_text(text)
    rc, out = hub.export()
    has, others = (hub.open(n) for n in hub.exports())
    assert rc == 0 and "WARN: the inventory does not say" in out and not [n for n in has if "fleet-vars" in n]
    assert {f"etc/iiab/fleet-vars/box-00{n}.local_vars.yml" for n in (0, 2)} <= set(others)


@pytest.mark.parametrize("where", ["var/lib/fleet/old/copy.txt", "home/frappe/frappe-bench/apps/fleet_ops/key", "etc/iiab/fleet-vars/x"])
def test_a_copy_of_the_signing_key_among_the_records_stops_the_export(hub, where):
    (hub.out / "control-plane-records-20261206-030000.tar.gpg").write_text("x")
    (hub.root / where).parent.mkdir(parents=True, exist_ok=True)
    (hub.root / where).write_text("notes\n" + hub.key.read_text())
    rc, out = hub.export(KEEP="1")
    assert rc == 1 and "EXPORT-FAILED: a copy of the lease signing key" in out and where.rpartition("/")[2] in out
    assert hub.exports() == ["control-plane-records-20261206-030000.tar.gpg"] and not list((hub.root / "var/tmp").iterdir())


def test_what_a_power_cut_left_of_an_export_is_taken_away(hub):
    folder, part = hub.root / "var/tmp/cp-export.aaaaaa", hub.out / "control-plane-rest-20261206-030000.tar.gpg.part"
    folder.mkdir()
    (folder / "fleet-lease.key").write_text("in the clear")
    part.write_text("half")
    for f in (folder, part):
        os.utime(f, (time.time() - 90000,) * 2)
    assert hub.export()[0] == 0 and not folder.exists() and not part.exists()


def test_an_export_that_does_not_read_back_leaves_the_earlier_ones(hub):
    (hub.out / "control-plane-records-20261206-030000.tar.gpg").write_text("x")
    program(hub.bin, "gpg", 'case "$*" in *--symmetric*) exec /usr/bin/gpg "$@" ;; *) /usr/bin/gpg "$@" | head -c 100 ;; esac')
    rc, out = hub.export(KEEP="1")
    assert rc == 1 and "do not read back" in out and hub.exports() == ["control-plane-records-20261206-030000.tar.gpg"]


def test_a_hub_with_neither_key_nor_other_sites_makes_an_export_too(hub):
    for rel in ("etc/iiab/fleet-lease.key", "etc/iiab/fleet-lease.pub"):
        (hub.root / rel).unlink()
    for rel in ("etc/iiab/fleet-lease-codes", "etc/iiab/fleet-backup.passphrase.d", "var/lib/fleet/assistant", "opt/iiab/snipe-it", "home/frappe/frappe-bench/sites/shop.local"):
        shutil.rmtree(hub.root / rel)
    rc, out = hub.export()
    assert rc == 0 and len(hub.exports()) == 2, out


def test_a_site_that_encrypts_its_backups_goes_too_and_one_that_left_none_is_said(hub):
    sites = hub.root / "home/frappe/frappe-bench/sites"
    assert hub.export()[0] == 0                                                 # a plain dump of an earlier night stays on the bench
    for flag, warned, there in ((".enc", False, {"20261228_030000-x-database-enc.sql.gz", "20261228_030000-x-files-enc.tar", "20261228_030000-x-private-files-enc.tar", "site_config.json"}), (".none", True, set())):
        (sites / f"shop.local{flag}").touch()
        for f in hub.exports():
            (hub.out / f).unlink()
        rc, out = hub.export()
        others = hub.open(hub.exports()[1])
        assert rc == 0 and ("WARN: backup of shop.local failed" in out) == warned and {n.rpartition("/")[2] for n in others if n.startswith("erp/")} == there, out


@pytest.mark.parametrize("flag, said", [("enc", "encrypts its own backups"), ("none", "was not backed up")])
def test_without_a_fleet_site_that_can_be_restored_there_is_no_export(hub, flag, said):
    (hub.out / "control-plane-records-20261206-030000.tar.gpg").write_text("x")
    (hub.root / f"home/frappe/frappe-bench/sites/fleet.local.{flag}").touch()
    rc, out = hub.export(KEEP="1")
    assert rc == 1 and "EXPORT-FAILED: the fleet site" in out and said in out and hub.exports() == ["control-plane-records-20261206-030000.tar.gpg"]


# ---- what the hub hands to the machine that stands by

class Pair(Hub):
    """And the machine that stands by, with the two ends of the ssh between them: the key's line on the hub names the one command."""

    def __init__(self, tmp):
        super().__init__(tmp)
        self.by, self.by_bin, self.log = tmp / "standby", tmp / "standby-programs", tmp / "asked"
        self.etc = self.by / "etc/iiab"
        for d in (self.etc, self.by_bin, self.by / "tmp"):
            d.mkdir(parents=True)
        (self.etc / "fleet-records.conf").write_text("HUB=hub.example.test\n")
        (self.etc / "fleet-records.key").write_text("a private half\n")
        give = " ".join(f"{k}={v}" for k, v in {"FLEET_GIVE_PATH": "/usr/bin:/bin", "FLEET_GIVE_EXPORTS": self.out, "FLEET_GIVE_PASS": self.root / "etc/iiab/fleet-backup.passphrase",
                                                "FLEET_GIVE_STATE": self.root / "var/lib/fleet", "FLEET_GIVE_QUIET": self.root / "etc/iiab/fleet-quiet", "FLEET_GIVE_LOCK": tmp / "lock", "GNUPGHOME": tmp / "gnupg"}.items())
        program(self.by_bin, "ssh", f'echo "$*" >> "{self.log}"\n[ ! -e "{tmp}/waits" ] || [[ "${{@: -1}}" != "$(cat "{tmp}/waits")"* ]] || exec sleep 30\n[ ! -e "{tmp}/says" ] || {{ cat "{tmp}/says" >&2; exit 255; }}\nasked="${{@: -1}}"\n'
                                    f'[ ! -e "{tmp}/gives" ] || [[ $asked != give-records* ]] || exec cat "{tmp}/gives"\n'
                                    f'[ ! -e "{tmp}/drops" ] || [[ $asked != $(cat "{tmp}/drops")* ]] || {{ {give} SSH_ORIGINAL_COMMAND="$asked" bash "{GIVE}" records | head -c 2000; exit "$(cat "{tmp}/rc")"; }}\n'
                                    f'{give} SSH_ORIGINAL_COMMAND="$asked" exec bash "{GIVE}" records')
        program(self.by_bin, "import", "")
        self.restores(0)

    def restores(self, rc):
        """A stand-in for the import: it notes what it was given and writes the quiet file as the real one does."""
        unfinished = "unfinished=yes\\n" if rc == 3 else ""
        program(self.by_bin, "import", f'echo "import $*" >> "{self.log}"\ntar -tf "$1" > "{self.tmp}/given"\n'
                                       + ("" if rc == 2 else f'printf "restored from %s\\nsince=x\\n{unfinished}" "$(basename "$1")" > "{self.etc}/fleet-quiet"\n') + f"exit {rc}")

    def standby_env(self, real=False):
        env = {"PATH": f"{self.by_bin}:/usr/bin:/bin", "HOME": str(self.tmp), "FLEET_RECORDS_ETC": str(self.etc), "FLEET_RECORDS_TMP": str(self.by / "tmp"), "FLEET_RECORDS_STATE": str(self.by / "var/lib/fleet"), "GNUPGHOME": str(self.tmp / "gnupg-standby")}
        if not real:
            env["FLEET_RECORDS_IMPORT"] = str(self.by_bin / "import")
        else:
            env |= {"FLEET_IMPORT_ROOT": str(self.by), "PATH": f"{self.by_bin}:{os.environ['PATH']}"}
        return env

    def take(self, *args, real=False):
        r = subprocess.run(["bash", str(INSTALL / "take-records.sh"), *args], env=self.standby_env(real), capture_output=True, text=True, timeout=90)
        assert not list((self.by / "tmp").iterdir())                            # opened records never stay in a folder of their own
        return r.returncode, r.stdout + r.stderr

    def asked(self):
        said = self.log.read_text().splitlines() if self.log.exists() else []
        self.log.unlink(missing_ok=True)
        return [ln.rpartition("root@hub.example.test ")[2] if "root@" in ln else ln.split()[0] for ln in said]

    def give(self, word):
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.tmp), "GNUPGHOME": str(self.tmp / "gnupg"), "FLEET_GIVE_PATH": "/usr/bin:/bin", "FLEET_GIVE_EXPORTS": str(self.out), "FLEET_GIVE_LOCK": str(self.tmp / "lock"),
               "FLEET_GIVE_PASS": str(self.root / "etc/iiab/fleet-backup.passphrase"), "FLEET_GIVE_STATE": str(self.root / "var/lib/fleet"), "FLEET_GIVE_QUIET": str(self.root / "etc/iiab/fleet-quiet")}
        return subprocess.run(["bash", str(GIVE), "records"], env={**env, **({} if word is None else {"SSH_ORIGINAL_COMMAND": word})}, capture_output=True)


@pytest.fixture
def pair(tmp_path):
    p = Pair(tmp_path)
    assert p.export()[0] == 0
    p.stamp = p.exports()[0][len("control-plane-records-"):][:15]
    return p


def test_the_standbys_key_gets_the_records_and_nothing_else(pair):
    for word in (None, "", "give-backup", "bash", "which-records; id", "which-records\nid", "give-records", "give-records ../../etc/iiab/fleet-lease", f"give-records {pair.stamp} x", f"give-records {pair.stamp}\nid",
                 f"give-records  {pair.stamp}", "have-records", f"have-records {pair.stamp}", f"have-records {pair.stamp} $(id)", f"have-records {pair.stamp} whole x", "give-rest " + pair.stamp):
        p = pair.give(word)
        assert p.returncode == 64 and p.stdout == b"" and b"records and does nothing else" in p.stderr, word
    assert pair.give("which-records").stdout.decode() == pair.stamp + "\n"
    with tarfile.open(fileobj=io.BytesIO(pair.give(f"give-records {pair.stamp}").stdout)) as t:
        names = {m.name.removeprefix("./") for m in t.getmembers() if m.isfile()}
    assert names == set(pair.open(f"control-plane-records-{pair.stamp}.tar.gpg"))
    for word in ("give-records 20200101-000000", "have-records 20200101-000000 whole"):
        p = pair.give(word)
        assert p.returncode == 1 and p.stdout == b"" and b"no records of 20200101-000000" in p.stderr
    assert not (pair.root / "var/lib/fleet/standby-has").read_text().startswith("20200101")      # what the hub's own fixture left there


def test_a_hub_that_is_quiet_hands_over_nothing(pair):
    """Two hubs that are quiet do not follow each other."""
    (pair.root / "etc/iiab/fleet-quiet").write_text("put quiet by hand\n")
    for word in ("which-records", f"give-records {pair.stamp}"):
        p = pair.give(word)
        assert p.returncode == 1 and p.stdout == b"" and b"this hub is quiet" in p.stderr
    rc, out = pair.take()
    assert rc == 1 and "this hub is quiet" in out


def test_records_dated_ahead_are_passed_over(pair):
    (pair.out / "control-plane-records-20361228-030000.tar.gpg").write_text("x")
    assert pair.give("which-records").stdout.decode() == pair.stamp + "\n"


def test_a_backup_being_handed_over_does_not_keep_the_records_waiting(pair):
    held = subprocess.Popen(["flock", str(pair.tmp / "lock"), "sleep", "20"])
    time.sleep(0.5)
    assert pair.give("which-records").returncode == 0
    subprocess.run(["pkill", "-P", str(held.pid)], check=False)
    held.kill()


def test_records_that_do_not_open_are_said_so(pair):
    (pair.root / "etc/iiab/fleet-backup.passphrase").write_text("another one\n")
    p = pair.give(f"give-records {pair.stamp}")
    assert p.returncode == 1 and b"do not open" in p.stderr
    rc, out = pair.take()
    assert rc == 1 and "did not give its records" in out and pair.asked() == ["which-records", f"give-records {pair.stamp}"]


# ---- what the machine that stands by does with them

def test_it_fetches_an_export_once_and_says_so_to_the_hub(pair):
    rc, out = pair.take()
    assert rc == 0 and f"restored the records of {pair.stamp} (whole)" in out, out
    assert pair.asked() == ["which-records", f"give-records {pair.stamp}", "import", f"have-records {pair.stamp} whole"]
    assert (pair.root / "var/lib/fleet/standby-has").read_text().split()[:2] == [pair.stamp, "whole"]
    assert "./MANIFEST.txt" in (pair.tmp / "given").read_text() and "lease.key" not in (pair.tmp / "given").read_text()
    rc, out = pair.take()
    assert rc == 0 and "up to date" in out and pair.asked() == ["which-records"]


def test_it_offers_its_own_key_alone_and_takes_no_unknown_host_key(pair):
    pair.take()
    for ln in [ln for ln in (pair.log.read_text().splitlines()) if "root@" in ln]:
        for option in ("-F /dev/null", f"-i {pair.etc}/fleet-records.key", "IdentitiesOnly=yes", "IdentityAgent=none", "ControlPath=none", "BatchMode=yes", "StrictHostKeyChecking=yes"):
            assert option in ln


def test_warnings_are_told_to_the_hub_and_a_stopped_import_is_not_called_restored(pair):
    pair.restores(1)
    assert pair.take()[0] == 0 and pair.asked()[-1] == f"have-records {pair.stamp} with-warnings"
    for rc_import in (2, 3):
        (pair.etc / "fleet-quiet").unlink(missing_ok=True)
        (pair.root / "var/lib/fleet/standby-has").unlink(missing_ok=True)
        pair.restores(rc_import)
        rc, out = pair.take("--now")
        assert rc == 1 and "were not restored" in out and pair.asked()[-1] == "import" and not (pair.root / "var/lib/fleet/standby-has").exists()
        rc, out = pair.take()                                                   # the next hour: the same export is not fetched again
        assert rc == 1 and "left for twelve hours" in out and pair.asked() == ["which-records"]
    (pair.etc / "fleet-records.failed").write_text(f"{pair.stamp} {int(time.time()) - 43300}\n")
    pair.restores(0)
    assert pair.take()[0] == 0 and not (pair.etc / "fleet-records.failed").exists()      # after an import that stopped, the same export counts as not restored


def test_the_same_records_come_once_more_when_it_is_told(pair):
    """An import ended with warnings, and what they ask for is done."""
    pair.restores(1)
    rc, out = pair.take()
    assert rc == 0 and "take-records.sh --now" in out
    assert pair.take()[1].startswith("up to date")
    pair.restores(0)
    pair.asked()
    rc, out = pair.take("--now")
    assert rc == 0 and "take-records.sh --now" not in out and pair.asked() == ["which-records", f"give-records {pair.stamp}", "import", f"have-records {pair.stamp} whole"]


def test_what_a_power_cut_left_is_taken_away(standby):
    folders = [standby.by / "tmp/fleet-records.aaaaaa", standby.by / "var/tmp/cp-import.aaaaaa"]
    for f in folders:
        f.mkdir()
        (f / "records.tar").write_text("opened")
        os.utime(f, (time.time() - 90000,) * 2)
    assert standby.take(real=True)[0] == 0 and not [f for f in folders if f.exists()]


def test_a_newer_export_is_fetched_although_the_last_one_failed(pair):
    (pair.etc / "fleet-records.failed").write_text(f"20261201-030000 {int(time.time())}\n")
    assert pair.take()[0] == 0


def test_nothing_older_is_restored(pair):
    (pair.etc / "fleet-quiet").write_text(f"restored from control-plane-records-{old(-1)}.tar\n")
    for args in ((), ("--now",)):
        rc, out = pair.take(*args)
        assert rc == 1 and "nothing older is restored" in out and pair.asked() == ["which-records"]


def test_records_dated_ahead_give_way_when_it_is_told(standby):
    """The hub's clock was wrong for one night, and is right again."""
    (standby.etc / "fleet.yml").write_text("boxes: [{id: box-009}]\n")
    (standby.etc / "fleet-quiet").write_text("restored from control-plane-records-20361228-030000.tar\nmade=2114136000\n")
    for args in ((), ("--now",)):
        rc, out = standby.take(*args, real=True)
        assert rc == 1 and "If a clock was wrong" in out and "take-records.sh --older" in out
    rc, out = standby.take("--older", real=True)
    assert rc == 0 and "box-009" not in (standby.etc / "fleet.yml").read_text(), out
    assert standby.take(real=True)[1].startswith("up to date")


def test_a_hub_that_acted_keeps_its_records_until_it_is_told(pair):
    """It is quiet again, and what it did as a hub is not in the other one's export yet."""
    (pair.etc / "fleet.yml").write_text("boxes: []\n")
    for reason in ("put quiet by hand\nother=http://hub.example.test:8931\n", "", "back on the shelf\n"):
        (pair.etc / "fleet-quiet").write_text(reason)
        rc, out = pair.take()
        assert rc == 1 and "put quiet by hand" in out and not pair.asked()
    assert pair.take("--now")[0] == 0 and "import" in pair.asked()
    assert pair.take()[0] == 0 and pair.asked() == ["which-records"]           # it follows the other hub from then on


def test_what_an_earlier_time_as_a_hub_left_is_named(pair):
    assert "from an earlier time" not in pair.take()[1]
    (pair.etc / "fleet-lease-codes").mkdir()
    (pair.by / "var/lib/fleet/assistant").mkdir(parents=True)
    rc, out = pair.take()
    assert rc == 0 and f"only a hub that acts needs: {pair.etc}/fleet-lease-codes {pair.by}/var/lib/fleet/assistant (" in out


def old(hours):
    return (dt.datetime.now() - dt.timedelta(hours=hours)).strftime("%Y%m%d-%H%M%S")


@pytest.mark.parametrize("hours, rc", [(None, 0), (20, 0), (60, 1)])
@pytest.mark.parametrize("says", ["ssh: connect to host hub.example.test port 22: Connection timed out", "Connection to hub.example.test closed by remote host.", "Connection reset by 10.9.0.1 port 22"])
def test_a_hub_that_is_off_is_no_fault_until_the_records_are_old(pair, says, hours, rc):
    (pair.tmp / "says").write_text(says + "\n")
    if hours:
        (pair.etc / "fleet-quiet").write_text(f"restored from control-plane-records-{old(hours)}.tar\n")
    got, out = pair.take()
    assert got == rc and "does not answer" in out and says in out


@pytest.mark.parametrize("says", ["root@hub.example.test: Permission denied (publickey).", "Host key verification failed.", "Connection closed by 10.0.0.1 port 22"])
def test_a_hub_that_turns_it_away_is_a_fault_at_once(pair, says):
    (pair.tmp / "says").write_text(says + "\n")
    rc, out = pair.take()
    assert rc == 1 and "did not give its records" in out and says in out


def test_a_hub_whose_export_is_old_is_said(pair):
    stamp = old(60)
    for part in ("records", "rest"):
        (pair.out / f"control-plane-{part}-{pair.stamp}.tar.gpg").rename(pair.out / f"control-plane-{part}-{stamp}.tar.gpg")
    assert pair.take()[0] == 0
    rc, out = pair.take()
    assert rc == 1 and "its newest export is of" in out and "fleet-export.timer" in out


def test_a_stop_while_it_fetches_does_not_count_against_the_export(pair):
    (pair.tmp / "waits").write_text("give-records")
    p = subprocess.Popen(["bash", str(INSTALL / "take-records.sh")], env=pair.standby_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(100):
        if pair.log.exists() and "give-records" in pair.log.read_text():
            break
        time.sleep(0.1)
    time.sleep(0.3)
    os.killpg(p.pid, signal.SIGTERM)
    assert p.wait(20) != 0 and not (pair.etc / "fleet-records.failed").exists() and not (pair.etc / "fleet-quiet").exists()
    (pair.tmp / "waits").unlink()
    assert pair.take()[0] == 0                                                  # which also finds nothing left in the folder it unpacks in


@pytest.mark.parametrize("ended", ["0", "255", "1"])
def test_records_cut_short_never_reach_the_import(pair, ended):
    (pair.tmp / "drops").write_text("give-records")
    (pair.tmp / "rc").write_text(ended)
    rc, out = pair.take()
    assert rc == 1 and "import" not in pair.asked(), out


@pytest.mark.parametrize("size, rc", [(1024, 1), (1500, 1), (1536, 1), (20480, 1), (None, 0)])
def test_records_cut_after_their_manifest_never_reach_the_import(pair, size, rc):
    """The manifest stands anywhere among the records, as the disk of the hub has them, and ssh may end well although a pipe before it did not."""
    folder = pair.tmp / "some"
    folder.mkdir()
    (folder / "MANIFEST.txt").write_text("a hub's\n")
    (folder / "more").write_bytes(b"x" * 40000)
    raw = subprocess.run(["tar", "-C", str(folder), "-cf", "-", "./MANIFEST.txt", "./more"], capture_output=True, check=True).stdout
    (pair.tmp / "gives").write_bytes(raw[:size])
    got, out = pair.take()
    assert got == rc and ("import" in pair.asked()) == (rc == 0) and ("not whole" in out) == (rc == 1), out


def test_a_machine_that_acts_takes_nobodys_records(pair):
    (pair.etc / "fleet.yml").write_text("boxes: []\n")
    rc, out = pair.take()
    assert rc == 0 and "acts as the hub" in out and not pair.asked()


@pytest.mark.parametrize("conf", ["", "HUB=\n", "HUB=-oProxyCommand=id\n", "HUB=a b\n", "HUB=$(id)\n"])
def test_an_address_that_is_none_is_refused_before_anything_is_asked(pair, conf):
    (pair.etc / "fleet-records.conf").write_text(conf)
    rc, out = pair.take()
    assert rc == 1 and not pair.asked()


# ---- the whole way: the export, the hand-over, the real import

STANDBY = {"id": "echo 0", "systemctl": "", "nginx": "", "chown": "", "tailscale": "exit 1", "sudo": "",
           "mysql": 'case "$*" in *information_schema*) echo 90 ;; *tabCompany*) echo 0 ;; *"count(*)"*) echo 3 ;; *app_name*) echo erpnext ;; *-e*) ;; *) cat ;; esac',
           "install": 'while [ $# -gt 0 ]; do case "$1" in -o|-g|-m) shift ;; -*) ;; *) mkdir -p "$1" ;; esac; shift; done'}


@pytest.fixture
def standby(pair):
    """A machine with the role run on it: the bench, the consoles' files, the fleet command. No passphrase is on it."""
    for d in ("etc/nginx/sites-enabled", "etc/semaphore", "var/lib/fleet", "var/tmp", "run", "usr/local/sbin", "home/frappe/frappe-bench/apps/erpnext", "home/frappe/frappe-bench/sites/assets"):
        (pair.by / d).mkdir(parents=True, exist_ok=True)
    (pair.by / "home/frappe/frappe-bench/sites/apps.txt").write_text("frappe\nerpnext\n")
    (pair.by / "etc/semaphore/config.json").write_text('{"postgres": {"pass": "this machine"}, "access_key_encryption": "new", "cookie_hash": "new", "cookie_encryption": "new"}')
    for name, body in STANDBY.items():
        program(pair.by_bin, name, body)
    program(pair.by / "usr/local/sbin", "fleet", f'[ "$1" != list ] || {{ echo id; grep -o "box-[0-9]*" "{pair.etc}/fleet.yml"; }}')
    return pair


def bring(pair, *args, name=None, **more):
    """The import by hand, on the machine that stands by."""
    f = pair.out / (name or f"control-plane-records-{pair.stamp}.tar.gpg")
    env = {**os.environ, "PATH": f"{pair.by_bin}:{os.environ['PATH']}", "FLEET_IMPORT_ROOT": str(pair.by), "GNUPGHOME": str(pair.tmp / "gnupg"), **more}
    r = subprocess.run(["bash", str(INSTALL / "import-control-plane.sh"), str(f), *args], capture_output=True, text=True, env=env, timeout=90)
    return r.returncode, r.stdout + r.stderr


def everything(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file() and not p.is_symlink()}


def test_a_night_from_the_export_to_the_standby_leaves_no_key_there(standby):
    rc, out = standby.take(real=True)
    assert rc == 0 and f"restored the records of {standby.stamp}" in out, out
    here = everything(standby.by)
    assert here["etc/iiab/fleet.yml"] == RECORDS["etc/iiab/fleet.yml"].encode() and here["var/lib/fleet/checks/box-002/one.json"] == b"{}\n"
    assert here["etc/iiab/fleet-quiet"].startswith(f"restored from control-plane-records-{standby.stamp}.tar\n".encode())
    for text in (standby.key.read_text().splitlines()[1], "secret-day-code", "secret passphrase", "secret-of-a-box", "secret-pair", "secret-of-the-register", "secret-of-the-other-site", "secret-setting", "secret-given-to-a-role", "secret-of-a-former-name", "secret-of-a-rebuild"):
        assert not [n for n, body in here.items() if text.encode() in body], text
    assert "sites/shop.local" not in " ".join(here)
    assert standby.take(real=True)[1].startswith("up to date")


def test_a_take_over_finds_the_rest_beside_the_records(standby):
    assert standby.take(real=True)[0] == 0
    rc, out = bring(standby, "--lease-secrets")
    assert rc == 2 and "put the fleet passphrase at" in out                    # nobody left it there: its owner brings it
    (standby.etc / "fleet-backup.passphrase").write_text("secret passphrase\n")
    rc, out = bring(standby, "--own-sites")
    assert rc == 1 and json.loads((standby.by / "home/frappe/frappe-bench/sites/shop.local/site_config.json").read_text())["db_name"] == "_shop", out
    assert not (standby.etc / "fleet-lease.key").exists() and not list((standby.by / "var/tmp").iterdir())
    for named in ("records", "rest"):                                          # whichever of the two is named
        rc, out = bring(standby, "--lease-secrets", name=f"control-plane-{named}-{standby.stamp}.tar.gpg")
        assert rc == 0 and "1 day-code secrets" in out, out
    here = everything(standby.by)
    assert here["etc/iiab/fleet-lease.key"] == standby.key.read_bytes() and here["etc/iiab/fleet-lease-codes/box-002.code"] == b"secret-day-code\n"
    assert here["etc/iiab/fleet-backup.passphrase.d/box-002"] == b"secret-of-a-box\n" and here["var/lib/fleet/assistant/box-002.json"] == b"secret-pair-of-an-assistant\n"
    assert "etc/iiab/fleet-vars/box-000.local_vars.yml" not in here and here["etc/iiab/fleet-vars/box-002.local_vars.yml"] == b"a: b\n"
    assert not list((standby.by / "run").iterdir())
    newer = old(0)
    for part in ("records", "rest"):
        (standby.out / f"control-plane-{part}-{standby.stamp}.tar.gpg").rename(standby.out / f"control-plane-{part}-{newer}.tar.gpg")
    assert standby.take(real=True)[0] == 0 or newer == standby.stamp
    assert (standby.etc / "fleet-lease.key").exists() and (standby.by / "var/lib/fleet/assistant/box-002.json").exists()      # a newer night takes none of it away again


@pytest.mark.parametrize("args", [("--own-sites",), ("--lease-secrets",)])
def test_without_the_rest_beside_it_nothing_is_touched(standby, args):
    (standby.etc / "fleet-backup.passphrase").write_text("secret passphrase\n")
    (standby.out / f"control-plane-rest-{standby.stamp}.tar.gpg").rename(standby.tmp / "elsewhere")
    before = everything(standby.by)
    rc, out = bring(standby, *args)
    assert rc == 2 and f"control-plane-rest-{standby.stamp}.tar.gpg" in out and everything(standby.by) == before
    assert bring(standby)[0] == 1                                              # the records alone restore the hub


def test_the_rest_alone_is_no_hub(standby):
    (standby.etc / "fleet-backup.passphrase").write_text("secret passphrase\n")
    rc, out = bring(standby, name=f"control-plane-rest-{standby.stamp}.tar.gpg")
    assert rc == 2 and "Name its records" in out and not (standby.etc / "fleet-quiet").exists()


@pytest.mark.parametrize("args", [(), ("--lease-secrets",)])
def test_an_import_with_no_room_to_open_the_export_is_not_a_restored_one(standby, args):
    assert standby.take(real=True)[0] == 0
    (standby.etc / "fleet-backup.passphrase").write_text("secret passphrase\n")
    program(standby.by_bin, "mktemp", "exit 1")
    rc, out = bring(standby, *args)
    assert rc == 2 and "no room in" in out


@pytest.mark.parametrize("args, little, enough", [((), 5000, 12000), (("--own-sites",), 13000, 21000)])
def test_an_import_asks_for_room_before_it_takes_anything_away(standby, args, little, enough):
    """The records here stay whole when the disk could not hold the new ones: a database is dropped before it is loaded. Each site's is of 4 MB here, counted twice."""
    for site in ("fleet.local", "shop.local"):
        (standby.root / f"home/frappe/frappe-bench/sites/{site}.big").touch()
    for f in standby.exports():
        (standby.out / f).unlink()
    assert standby.export()[0] == 0
    standby.stamp = standby.exports()[0][len("control-plane-records-"):][:15]
    assert standby.take(real=True)[0] == 0
    (standby.etc / "fleet-backup.passphrase").write_text("secret passphrase\n")
    before = everything(standby.by)
    for free, rc_wanted in ((little, 2), (enough, 1)):
        program(standby.by_bin, "df", f'printf "Filesystem 1024-blocks Used Available Capacity Mounted\\n/dev/x 900000 1 {free} 1%% /\\n"')
        rc, out = bring(standby, *args)
        assert rc == rc_wanted and ("MB free" in out and everything(standby.by) == before) == (rc == 2), out


def test_what_is_unpacked_is_closed_to_other_accounts(standby):
    """Whatever an archive says of its own folder: here one file with everything, whose folder is open to all."""
    passphrase = standby.etc / "fleet-backup.passphrase"
    passphrase.write_text("secret passphrase\n")
    gpg = ["gpg", "--batch", "--quiet", "--passphrase-file", str(passphrase)]
    folder = standby.tmp / "opened"
    folder.mkdir()
    for f in reversed(standby.exports()):
        raw = subprocess.run([*gpg, "-d", str(standby.out / f)], env=standby.env, capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(raw)) as t:
            assert t.getmember(".").mode == 0o700
        subprocess.run(["tar", "-C", str(folder), "-xf", "-"], input=raw, check=True)
    folder.chmod(0o755)
    raw = subprocess.run(["tar", "-C", str(folder), "-cf", "-", "."], capture_output=True, check=True).stdout
    subprocess.run([*gpg, "--symmetric", "-o", str(standby.out / f"control-plane-export-{standby.stamp}.tar.gpg")], input=raw, env=standby.env, check=True)
    look = f'stat -c %a "{standby.by}"/{{}}/cp-import.* >> "{standby.tmp}/modes"\n'
    program(standby.by_bin, "systemctl", look.format("var/tmp"))
    program(standby.by_bin, "openssl", look.format("run") + 'exec /usr/bin/openssl "$@"')
    for args, rcs in (((), (0, 1)), (("--own-sites",), (0, 1)), (("--lease-secrets",), (0,))):
        (standby.tmp / "modes").unlink(missing_ok=True)
        rc, out = bring(standby, *args, name=f"control-plane-export-{standby.stamp}.tar.gpg")
        assert rc in rcs and set((standby.tmp / "modes").read_text().split()) == {"700"}, out


def test_a_site_that_encrypts_its_backups_is_left_in_the_export(standby):
    (standby.root / "home/frappe/frappe-bench/sites/shop.local.enc").touch()
    shutil.rmtree(standby.root / "home/frappe/frappe-bench/sites/shop.local/private")
    for f in standby.exports():
        (standby.out / f).unlink()
    assert standby.export()[0] == 0
    standby.stamp = standby.exports()[0][len("control-plane-records-"):][:15]
    (standby.etc / "fleet-backup.passphrase").write_text("secret passphrase\n")
    rc, out = bring(standby, "--own-sites")
    assert rc == 1 and "shop.local: its backup in this export is encrypted by the site itself" in out and not (standby.by / "home/frappe/frappe-bench/sites/shop.local").exists()


def test_an_import_that_breaks_off_early_is_not_a_restored_one(standby):
    (standby.etc / "fleet-backup.passphrase").write_text("secret passphrase\n")
    program(standby.by_bin, "sed", 'case "$*" in *FLEET_PUBLIC_URL=//p*) exit 1 ;; *) exec /usr/bin/sed "$@" ;; esac')
    rc, out = bring(standby)
    assert rc == 3 and "IMPORT-STOPPED" in out and not (standby.etc / "fleet-quiet").exists()


def rename(p, stamp):
    """The hub's export, as if it had been made at another moment."""
    for part in ("records", "rest"):
        (p.out / f"control-plane-{part}-{p.stamp}.tar.gpg").rename(p.out / f"control-plane-{part}-{stamp}.tar.gpg")
    p.stamp = stamp


def acted(p, how, hours):
    """A quiet machine with an inventory of its own, whose records are of so many hours from now (the export is of now)."""
    at = time.time() + hours * 3600
    said = dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat(timespec="seconds")
    (p.etc / "fleet.yml").write_text("boxes: [{id: box-009}]\n")
    state = p.by / "var/lib/fleet"
    (state / "checks/box-009").mkdir(parents=True, exist_ok=True)
    check = state / "checks/box-009/one.json"
    check.write_text("{}")
    os.utime(check, (at if how in ("check", "empty") else at - 90 * 86400,) * 2)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    (state / "actions.log").write_text(f"{'2026-01-01T00:00:00+00:00' if how != 'command' else said} [root] runrole box-009 nginx\n{now} [root] hub quiet reason='put quiet by hand'\n")
    (p.etc / "fleet-quiet").write_text({"restored": f"restored from control-plane-records-20261201-030000.tar\nmade={int(at)}\nsince={now}\n", "empty": "",
                                        "broken off": f"restored from control-plane-records-20261201-030000.tar\nmade={int(at)}\nunfinished=yes\n"}.get(how, f"put quiet by hand\nsince={now}\n"))


HOWS = {"restored": "before the records here", "check": "acted as a hub after this export", "command": "acted as a hub after this export", "empty": "acted as a hub after this export", "broken off": "did not end"}


@pytest.mark.parametrize("zone", ["Pacific/Kiritimati", "Pacific/Honolulu"])
@pytest.mark.parametrize("how", HOWS)
def test_an_import_never_puts_older_records_over_newer_ones(standby, how, zone):
    """The last whole export anyone has may be of the night before the one this machine already follows. The machine lives in another zone than the hub."""
    (standby.etc / "fleet-backup.passphrase").write_text("secret passphrase\n")
    shutil.copy(standby.key.with_suffix(".pub"), standby.etc / "fleet-lease.pub")
    acted(standby, how, 0.5)
    before = everything(standby.by)
    for args in ((), ("--own-sites",)):
        rc, out = bring(standby, *args, TZ=zone)
        assert rc == 2 and HOWS[how] in out and "--older" in out and everything(standby.by) == before, out
    rc, out = bring(standby, "--lease-secrets", TZ=zone)                        # what the older one is still good for
    assert rc == 0 and (standby.etc / "fleet-lease.key").exists() and "box-009" in (standby.etc / "fleet.yml").read_text(), out
    assert bring(standby, "--own-sites", "--older", TZ=zone)[0] in (0, 1) and "box-009" not in (standby.etc / "fleet.yml").read_text()


@pytest.mark.parametrize("zone", ["Pacific/Kiritimati", "Pacific/Honolulu"])
@pytest.mark.parametrize("how", HOWS)
def test_a_newer_export_is_never_taken_for_an_older_one(standby, how, zone):
    """A hub that was off for months is put quiet today, on the day the other one is lost."""
    (standby.etc / "fleet-backup.passphrase").write_text("secret passphrase\n")
    acted(standby, how, -0.5)
    rc, out = bring(standby, TZ=zone)
    assert rc in (0, 1) and "box-009" not in (standby.etc / "fleet.yml").read_text(), out
    made = re.search(r"^made=(\d+)$", (standby.etc / "fleet-quiet").read_text(), re.M)[1]
    assert abs(int(made) - time.time()) < 120


def test_following_again_needs_an_export_made_after_this_machine_acted(standby):
    acted(standby, "command", 0.5)
    rc, out = standby.take("--now", real=True)
    assert rc == 1 and "acted as a hub after this export" in out and "box-009" in (standby.etc / "fleet.yml").read_text()
    acted(standby, "command", -0.5)
    rc, out = standby.take("--now", real=True)
    assert rc == 0 and "box-009" not in (standby.etc / "fleet.yml").read_text(), out


@pytest.mark.parametrize("args", [("--now", "--older"), ("--force",), ("", "")])
def test_words_it_does_not_know_are_refused(pair, args):
    rc, out = pair.take(*args)
    assert rc == 1 and "usage" in out and not pair.asked()


def test_it_says_when_nothing_will_fetch_the_next_ones(pair):
    program(pair.by_bin, "systemctl", "exit 1")
    assert "the timer is off" in pair.take("--now")[1]
    rename(pair, old(-0.1))
    program(pair.by_bin, "systemctl", "")
    assert "the timer is off" not in pair.take("--now")[1]


def test_the_hubs_mail_settings_follow_and_this_machines_own_stay(standby):
    own, hubs = standby.etc / "second-brain-offsite.conf", standby.etc / "fleet-backup.conf"
    own.write_text("this machine's\n")
    for night, text in enumerate(("one", "two", "two", None, "three")):      # one night without it: what is known of it stays
        for f in ("fleet-backup.conf", "second-brain-offsite.conf"):
            (standby.root / "etc/iiab" / f).unlink(missing_ok=True)
            if text:
                (standby.root / "etc/iiab" / f).write_text(text + "\n")
        for f in standby.exports():
            (standby.out / f).unlink()
        assert standby.export()[0] == 0
        standby.stamp = standby.exports()[0][len("control-plane-records-"):][:15]
        rename(standby, old(10 - night))
        rc, out = standby.take(real=True)
        assert rc == 0 and hubs.read_text() == (text or "two") + "\n" and own.read_text() == "this machine's\n", out
        assert ("second-brain-offsite.conf was here already" in out) == bool(text) and "fleet-backup.conf was here already" not in out


def test_an_import_holds_its_lock_to_the_end_and_gpg_does_not_get_it(standby):
    (standby.etc / "fleet-backup.passphrase").write_text("secret passphrase\n")
    probe = f'flock -n "{standby.etc}" true && echo free >> "{standby.tmp}/lock-seen" || echo held >> "{standby.tmp}/lock-seen"\n'
    program(standby.by_bin, "systemctl", probe)
    program(standby.by_bin, "gpg", f'{probe}[ ! -e /proc/$$/fd/8 ] || echo inherited >> "{standby.tmp}/lock-seen"\nexec /usr/bin/gpg "$@"')
    assert bring(standby)[0] in (0, 1)
    assert set((standby.tmp / "lock-seen").read_text().split()) == {"held"}
    assert subprocess.run(["flock", "-n", str(standby.etc), "true"]).returncode == 0


def test_two_imports_never_run_at_once(standby):
    held = subprocess.Popen(["flock", str(standby.etc), "sleep", "20"])
    time.sleep(0.5)
    rc, out = standby.take(real=True)
    subprocess.run(["pkill", "-P", str(held.pid)], check=False)
    held.kill()
    assert rc == 1 and "another import is at work" in out


def test_a_hub_that_was_let_act_while_the_export_was_read_is_not_put_quiet_again(standby):
    (standby.etc / "fleet-backup.passphrase").write_text("secret passphrase\n")
    (standby.etc / "fleet-quiet").write_text("restored from control-plane-records-20260101-030000.tar\n")
    (standby.etc / "fleet.yml").write_text("boxes: [{id: box-009}]\n")
    program(standby.by_bin, "gpg", f'/usr/bin/gpg "$@"; rc=$?; rm -f "{standby.etc}/fleet-quiet"; exit $rc')
    rc, out = bring(standby)
    assert rc == 2 and "acts as a hub" in out and (standby.etc / "fleet.yml").read_text() == "boxes: [{id: box-009}]\n" and not (standby.etc / "fleet-quiet").exists()


# ---- what the check and the digest say of it

@pytest.mark.parametrize("files, hours", [
    ({"control-plane-records-20261228-030000.tar.gpg": 2, "control-plane-rest-20261228-030000.tar.gpg": 2}, 2),
    ({"control-plane-records-20261228-030000.tar.gpg": 2, "control-plane-rest-20261225-030000.tar.gpg": 74}, 74),       # one file no longer arrives
    ({"control-plane-records-20261228-030000.tar.gpg": 2}, None),
    ({"control-plane-records-20261228-030000.tar.gpg": 2, "control-plane-export-20261227-030000.tar.gpg": 26}, 26),
    ({"20261228_060008-site_local-database.sql.gz": 3, "x.txt": 1}, 3)])
def test_the_hubs_copy_is_as_old_as_the_older_of_its_two_files(scratch, fake, monkeypatch, files, hours):
    now = time.time()
    folder = scratch / "backups/hub.example.test" / dt.date.today().isoformat()     # the scratch tree has a dump there
    shutil.rmtree(folder)
    folder.mkdir()
    for name, age in files.items():
        (folder / name).write_text("x")
        os.utime(folder / name, (now - age * 3600,) * 2)
    here = checks.hub_backup_age_hours("hub.example.test")
    said = "".join(f"{now - age * 3600:.7f} {name}\n" for name, age in files.items()) + f"NOW {int(now)}\n"
    monkeypatch.setattr(checks, "_BACKUP_BOX", {"id": "box-002", "host": "shop.example.test"})
    fake.hosts["shop.example.test"].setdefault("run", {})["-printf"] = (0, said)
    there = checks.hub_backup_age_hours("elsewhere.example.test")
    assert [None if a is None else round(a) for a in (here, there)] == [hours, hours]


def test_an_observer_that_does_not_answer_gives_no_age(scratch, fake, monkeypatch):
    monkeypatch.setattr(checks, "_BACKUP_BOX", {"id": "box-002", "host": "shop.example.test"})
    fake.hosts["shop.example.test"].setdefault("run", {})["-printf"] = (255, "ssh: connect to host shop.example.test port 22: Connection timed out")
    assert checks.hub_backup_age_hours("elsewhere.example.test") is None


@pytest.mark.parametrize("text, said", [(None, None), (f"{old(5)} whole 1", None), (f"{old(40)} whole 1", None), (f"{old(60)} whole 1", "2.5d old"), (f"{old(5)} with-warnings 1", "with warnings"),
                                        ("20361228-030000 whole 1", "still to come"),
                                        ("", "cannot be read"), ("nonsense", "cannot be read")])
def test_the_digest_speaks_of_the_standby_only_when_something_is_wrong(scratch, monkeypatch, text, said):
    monkeypatch.setattr(checks, "STATE", scratch / "state")
    (scratch / "state").mkdir(exist_ok=True)
    if text is not None:
        (scratch / "state/standby-has").write_text(text)
    notes = checks.standby_notes()
    assert (not notes) if said is None else (len(notes) == 1 and said in notes[0]), notes


# ---- the role

@pytest.mark.parametrize("enabled, hub_at, runs", [(True, "10.9.0.7", True), (True, "", False), (False, "10.9.0.7", False)])
def test_the_role_fetches_only_where_a_hub_is_named(enabled, hub_at, runs):
    tasks = yaml.safe_load((ROLE / "tasks" / "enable-or-disable.yml").read_text())
    jinja = NativeEnvironment()
    jinja.filters["b64decode"] = lambda s: "ssh-ed25519 AAAA records\n" if s else ""
    known = {"fleet_hub_enabled": enabled, "fleet_hub_standby_for": hub_at, "fleet_hub_console": True, "fleet_hub_files": {"results": [{"stat": {"exists": False}}] * 2}, "fleet_hub_records_key": {"content": "x"}}
    facts = next(t["ansible.builtin.set_fact"] for t in tasks if "ansible.builtin.set_fact" in t)
    known["fleet_hub_stands_by"] = jinja.from_string(facts["fleet_hub_stands_by"]).render(known)
    assert known["fleet_hub_stands_by"] is runs
    timer = next(t["ansible.builtin.systemd"] for t in tasks if t.get("ansible.builtin.systemd", {}).get("name") == "fleet-records.timer")
    assert (jinja.from_string(timer["enabled"]).render(known), jinja.from_string(timer["state"]).render(known)) == (runs, "started" if runs else "stopped")
    assert all(t["when"] == "fleet_hub_stands_by" for t in tasks if "fleet-records" in json.dumps(t) and "ansible.builtin.systemd" not in t)
    files = {i["name"]: jinja.from_string(i["content"]).render(known) for t in tasks for i in t.get("with_items", []) if isinstance(i, dict)}
    assert files["fleet-records.conf"].strip() == f"HUB={hub_at}" and files["fleet-records.line"].strip() == 'restrict,command="/usr/local/sbin/fleet-backup-give records" ssh-ed25519 AAAA records'


def test_the_line_the_role_writes_is_one_the_list_of_keys_takes(tmp_path):
    from fleet_tool import keys
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "k")], check=True)
    (tmp_path / "line").write_text('restrict,command="/usr/local/sbin/fleet-backup-give records" ' + (tmp_path / "k.pub").read_text())
    line, fp, only = keys.read_key_file(str(tmp_path / "line"))
    assert only == 'restrict,command="/usr/local/sbin/fleet-backup-give records"' and fp and line.startswith(only)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__]))
