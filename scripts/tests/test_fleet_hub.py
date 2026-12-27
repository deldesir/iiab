"""A hub restored from its export stays quiet: the fleet command's gate, the units, the role, and the import
itself, run in a tree of its own with the machine's programs replaced by ones that write down what they are asked."""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from fleet_tool import cli, hub

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
ROLE = REPO / "roles" / "fleet_hub"
UNITS = SCRIPTS / "fleet-units"
QUIET_LINE = "ConditionPathExists=!/etc/iiab/fleet-quiet"


@pytest.fixture
def machine(scratch, fake, monkeypatch):
    """This machine's own files in the scratch tree: a fleet site with one setting, the signing key, no quiet file."""
    monkeypatch.setattr(hub, "QUIET", scratch / "fleet-quiet")
    monkeypatch.setattr(hub, "SITES", scratch / "sites")
    monkeypatch.setattr(hub, "LEASE_KEY", scratch / "fleet-lease.key")
    monkeypatch.setattr(hub, "PUSH_CONF", scratch / "fleet.conf")
    (scratch / "sites" / "fleet.local").mkdir(parents=True)
    (scratch / "sites" / "fleet.local" / "site_config.json").write_text('{"db_name": "_fleet_local"}')
    (scratch / "fleet-lease.key").write_text("a key\n")
    return scratch


def site_conf(machine):
    return json.loads((machine / "sites" / "fleet.local" / "site_config.json").read_text())


def quiet(machine, other=""):
    (machine / "fleet-quiet").write_text("restored from an export\n" + (f"other={other}\n" if other else ""))


# One line for every command, with arguments that would reach a box, the monitor, the site or the mail.
ACTS = [["check", "--all"], ["digest", "--send"], ["upgrade", "--all"], ["rollback", "box-002"], ["suspend", "box-002"], ["resume", "box-002"],
        ["export", "box-002"], ["offboard", "box-002"], ["push"], ["agent-token", "box-002"], ["deploy-agent", "box-002"], ["runrole", "box-002", "nginx"],
        ["self-update"], ["console", "update"], ["reboot", "box-002"], ["backup-pull"], ["hostname", "box-002"], ["rename", "box-002", "--alias", "x"],
        ["onboard", "--host", "h.example.test", "--business", "B", "--alias", "b"], ["dunning", "--auto"], ["authorize-key"], ["tailnet"],
        ["lease", "renew", "--all"], ["lease", "issue", "box-002"], ["lease", "revoke", "box-002"], ["lease", "deploy", "box-002"], ["lease", "daycode", "box-002"],
        ["lease", "keygen"], ["assistant", "list"], ["keys", "status"], ["keys", "apply", "--all"], ["apps", "box-002"], ["vars", "pull", "--all"], ["vars", "diff", "--all"],
        ["manifest", "capture", "--id", "2026.12-r1"], ["manifest", "set-current", "2026.12-r1"], ["edition", "publish", "edition-2026.12"]]
READS = [["list"], ["status"], ["lease", "status"], ["manifest", "list"], ["edition", "list"], ["hub"]]


def test_every_command_is_in_one_of_the_two_lists():
    assert {a[0] for a in ACTS} | {a[0] for a in READS} == set(cli.COMMANDS)


@pytest.mark.parametrize("argv", ACTS, ids=" ".join)
def test_a_quiet_hub_refuses_what_acts(machine, fake, argv):
    quiet(machine)
    before = sorted((str(p), p.read_bytes()) for p in machine.rglob("*") if p.is_file())
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    assert "this hub is quiet (restored from an export)" in str(e.value)
    assert fake.calls == []                                                   # nothing left the machine
    assert before == sorted((str(p), p.read_bytes()) for p in machine.rglob("*") if p.is_file())   # and nothing here changed


@pytest.mark.parametrize("argv", READS, ids=" ".join)
def test_a_quiet_hub_still_shows_the_fleet(machine, fake, argv, capsys):
    quiet(machine)
    assert cli.main(argv) == 0
    assert capsys.readouterr().out
    assert not [c for c in fake.calls if c[0] != "run_local" or c[1][:2] != ["systemctl", "is-active"]]


def test_a_command_nobody_has_judged_is_refused(machine, monkeypatch):
    quiet(machine)
    monkeypatch.setitem(cli.COMMANDS, "list", lambda a, inv: pytest.fail("it ran"))
    monkeypatch.setattr(hub, "READS", {k: v for k, v in hub.READS.items() if k != "list"})
    with pytest.raises(SystemExit):
        cli.main(["list"])


def test_an_empty_or_unreadable_quiet_file_still_keeps_the_hub_quiet(machine):
    (machine / "fleet-quiet").write_text("")
    assert hub.quiet_reason() == "no reason recorded"
    (machine / "fleet-quiet").unlink()
    (machine / "fleet-quiet").mkdir()
    assert hub.quiet_reason() == "no reason recorded"


def test_quiet_stops_the_units_and_the_site_and_act_starts_them_again(machine, fake, capsys):
    assert cli.main(["hub", "quiet", "--reason", "back on the shelf"]) == 0
    assert hub.quiet_reason() == "back on the shelf"
    assert site_conf(machine) == {"db_name": "_fleet_local", "pause_scheduler": 1, "mute_emails": 1}
    off = [c[1][3] for c in fake.calls if c[0] == "run_local" and c[1][:3] == ["systemctl", "disable", "--now"]]
    assert {"fleet-check.timer", "fleet-backup-pull.timer", "fleet-export.timer", "fleet-check.service", "semaphore.service"} <= set(off)
    fake.calls.clear()
    assert cli.main(["hub", "act", "--other-hub", "off"]) == 0
    assert hub.quiet_reason() is None and site_conf(machine) == {"db_name": "_fleet_local"}
    assert [c[1][3] for c in fake.calls if c[0] == "run_local"] == ["semaphore.service", *hub.TIMERS]


def test_a_second_quiet_keeps_where_the_hub_came_from(machine):
    quiet(machine, "http://hub.example.test:8931")
    cli.main(["hub", "quiet", "--reason", "again"])
    assert (machine / "fleet-quiet").read_text() == "restored from an export\nother=http://hub.example.test:8931\n"


def test_a_unit_that_does_not_stop_is_named(machine, fake, monkeypatch, capsys):
    monkeypatch.setattr(hub, "run_local", lambda argv: (0, "active" if argv[1:] == ["is-active", "semaphore.service"] else "inactive", ""))
    assert cli.main(["hub", "quiet"]) == 1
    assert "STILL RUNNING: semaphore.service" in capsys.readouterr().out


@pytest.mark.parametrize("argv, answers, why", [
    (["hub", "act"], "000", "Say where the other one stands"),
    (["hub", "act", "--other-hub", "off"], "200", "answers at http://hub.example.test:8931: it is not off"),
])
def test_two_hubs_never_act_at_once(machine, fake, argv, answers, why):
    quiet(machine, "http://hub.example.test:8931")
    fake.hosts["hub.example.test:8931"] = {"http": {"http://hub.example.test:8931/api/method/ping": answers}}
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    assert why in str(e.value) and hub.quiet_reason() and not [c for c in fake.calls if c[0] == "run_local"]


def test_a_hub_without_the_signing_key_does_not_act(machine):
    quiet(machine)
    (machine / "fleet-lease.key").unlink()
    with pytest.raises(SystemExit) as e:
        cli.main(["hub", "act", "--other-hub", "off"])
    assert "no lease signing key" in str(e.value) and hub.quiet_reason()


# ---- the units and the role

def test_every_unit_the_hub_starts_by_itself_looks_for_the_quiet_file():
    files = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())["fleet_hub_unit_files"]
    for name in (f for f in files if f.endswith(".service")):
        assert QUIET_LINE in (UNITS / name).read_text().split("[Service]")[0].splitlines(), name
    console = (SCRIPTS / "fleet-install" / "semaphore-install.sh").read_text()
    assert "QUIET=/etc/iiab/fleet-quiet" in console and "ConditionPathExists=!$QUIET" in console.split("<<UNIT")[1].split("[Service]")[0]


def test_the_role_and_the_command_name_the_same_timers_and_file():
    d = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    assert d["fleet_hub_timers"] == hub.TIMERS and set(hub.TIMERS) <= set(d["fleet_hub_unit_files"])
    assert d["fleet_hub_quiet_file"] == "/etc/iiab/fleet-quiet" and all((UNITS / f).exists() for f in d["fleet_hub_unit_files"])


# ---- the import, in a tree of its own

STUBS = {"id": "echo 0", "systemctl": "", "sudo": "", "mysql": "cat > /dev/null", "nginx": "", "chown": "", "tailscale": "exit 1",
         "install": 'while [ $# -gt 0 ]; do case "$1" in -o|-g|-m) shift ;; -*) ;; *) mkdir -p "$1" ;; esac; shift; done'}


@pytest.fixture
def lab(tmp_path):
    """A machine with the role run on it, and a bundle with one of everything; the fleet command is a stub that keeps the order of calls."""
    root, src = tmp_path / "root", tmp_path / "bundle"
    for d in ("etc/iiab", "etc/nginx/sites-enabled", "etc/semaphore", "var/lib/fleet", "var/tmp", "usr/local/sbin", "home/frappe/frappe-bench/apps/erpnext",
              "home/frappe/frappe-bench/sites/assets"):
        (root / d).mkdir(parents=True)
    (root / "home/frappe/frappe-bench/sites/apps.txt").write_text("frappe\nerpnext")
    (root / "etc/semaphore/config.json").write_text('{"postgres": {"pass": "this machine"}, "access_key_encryption": "new", "cookie_hash": "new", "cookie_encryption": "new"}')
    (root / "etc/iiab/fleet-backup.passphrase").write_text("correct horse\n")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    log = tmp_path / "calls"
    for name, body in STUBS.items():
        (stubs / name).write_text(f'#!/bin/bash\necho "{name} $*" >> "{log}"\n{body}\n')
    # what the machine holds each time the fleet command is asked says what was restored before it
    (root / "usr/local/sbin/fleet").write_text(f'#!/bin/bash\necho "fleet $* quiet=$([ -e "{root}/etc/iiab/fleet-quiet" ] && echo yes || echo no) inventory=$([ -e "{root}/etc/iiab/fleet.yml" ] && echo yes || echo no)" >> "{log}"\n')
    for p in [*stubs.iterdir(), root / "usr/local/sbin/fleet"]:
        p.chmod(0o755)
    for d in ("etc/iiab/fleet-releases", "etc/iiab/fleet-lease-codes", "var/lib/fleet/leases", "var/lib/fleet/checks/box-002", "site", "app/fleet_ops/fleet_ops/public", "semaphore", "nginx",
              "erp/shop.local", "snipeit"):
        (src / d).mkdir(parents=True)
    key = src / "etc/iiab/fleet-lease.key"
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(key.with_suffix(".pub"))], check=True, capture_output=True)
    site = {"db_name": "_fleet_local", "db_password": "it's", "encryption_key": "old", "host_name": "http://hub.example.test:8931",
            "fleet_tasks_url": "http://127.0.0.1:3002", "fleet_tasks_token": "t", "fleet_monitor_url": "http://monitor.example.test:3001"}
    for rel, text in {"MANIFEST.txt": "control-plane export\nsite: fleet.local\n", "etc/iiab/fleet.yml": "boxes: []\n", "etc/iiab/fleet-lease-codes/box-002.code": "c\n",
                      "etc/iiab/fleet.conf": "FLEET_PUBLIC_URL=http://hub.example.test:8931\nSEMAPHORE_URL=http://hub.example.test:3002\nKUMA_URL=http://monitor.example.test:3001\n",
                      "var/lib/fleet/leases/box-002.json": "{}", "var/lib/fleet/checks/box-002/one.json": "{}", "app/fleet_ops/pyproject.toml": "",
                      "site/site_config.json": json.dumps(site), "erp/shop.local/site_config.json": json.dumps({**site, "db_name": "_shop"}),
                      "semaphore/config.json": '{"access_key_encryption": "old", "cookie_hash": "old", "cookie_encryption": "old"}', "semaphore/semaphore.pgdump": "",
                      "nginx/fleet-tailnet.conf": "server {\n    listen 10.9.0.99:8931;\n}\n", "snipeit/files.tar": ""}.items():
        (src / rel).write_text(text)
    for d in ("site", "erp/shop.local"):
        subprocess.run(["bash", "-c", f"echo 'select 1;' | gzip > '{src}/{d}/20261226-x-database.sql.gz'"], check=True)
    bundle = tmp_path / "control-plane-export-20261226-030308.tar.gpg"
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "FLEET_IMPORT_ROOT": str(root), "GNUPGHOME": str(tmp_path / "gnupg")}
    (tmp_path / "gnupg").mkdir(mode=0o700)

    class Lab:
        def pack(self):
            subprocess.run(["bash", "-c", f"tar -C '{src}' -cf - . | gpg --batch --yes --quiet --symmetric --passphrase-file '{root}/etc/iiab/fleet-backup.passphrase' > '{bundle}'"],
                           check=True, env=env)

        def run(self, *args):
            r = subprocess.run(["bash", str(SCRIPTS / "fleet-install" / "import-control-plane.sh"), str(bundle), *args], capture_output=True, text=True, env=env)
            return r.returncode, r.stdout + r.stderr

        def calls(self):
            return log.read_text().splitlines() if log.exists() else []
    lab = Lab()
    lab.root, lab.src, lab.etc, lab.bench = root, src, root / "etc/iiab", root / "home/frappe/frappe-bench"
    lab.pack()
    return lab


def test_the_import_goes_quiet_before_it_restores_anything(lab):
    rc, out = lab.run()
    assert rc == 1 and "not on the VPN" in out and out.count("IMPORT-WARN: ") == 1, out
    first = next(c for c in lab.calls() if c.startswith("fleet hub quiet"))
    assert first == "fleet hub quiet quiet=yes inventory=no"                  # the file is there, the inventory is not yet
    quiet_file = (lab.etc / "fleet-quiet").read_text()
    assert quiet_file.startswith("restored from control-plane-export-20261226-030308.tar.gpg\n") and "other=http://hub.example.test:8931\n" in quiet_file
    assert not [c for c in lab.calls() if re.search(r"systemctl.* (enable|start|restart)\b.*(fleet-|semaphore)", c)]
    assert not [c for c in lab.calls() if "enable-scheduler" in c or "scheduler enable" in c]


def test_the_restored_site_is_paused_muted_and_knows_no_other_machine(lab):
    lab.run()
    conf = json.loads((lab.bench / "sites/fleet.local/site_config.json").read_text())
    assert (conf["pause_scheduler"], conf["mute_emails"], conf["encryption_key"], conf["host_name"]) == (1, 1, "old", "http://127.0.0.1:8931")
    assert not [k for k in conf if k.startswith("fleet_")]
    assert not list((lab.bench / "sites/fleet.local").glob("*.sql"))          # the file that held the password is gone
    assert "http://hub.example.test" not in (lab.etc / "fleet.conf").read_text() and "KUMA_URL=http://monitor.example.test:3001" in (lab.etc / "fleet.conf").read_text()
    console = json.loads((lab.root / "etc/semaphore/config.json").read_text())
    assert (console["access_key_encryption"], console["postgres"]["pass"]) == ("old", "this machine")
    assert "listen 127.0.0.1:8931;" in (lab.root / "etc/nginx/sites-enabled/fleet-tailnet.conf").read_text()


def test_the_lease_secrets_stay_in_the_bundle_until_they_are_asked_for(lab):
    _, out = lab.run()
    assert "left in the bundle: the lease signing key and the day-code secrets" in out
    assert not (lab.etc / "fleet-lease.key").exists() and not (lab.etc / "fleet-lease-codes").exists() and (lab.etc / "fleet-lease.pub").exists()
    assert not list((lab.root / "var/tmp").iterdir())                         # nor in what the run unpacked
    rc, out = lab.run("--lease-secrets")
    assert rc == 0 and "1 day-code secrets" in out
    assert (lab.etc / "fleet-lease.key").stat().st_mode & 0o777 == 0o600 and (lab.etc / "fleet-lease-codes/box-002.code").exists()


def test_a_signing_key_that_is_not_the_boxes_pair_is_said(lab):
    lab.run()
    (lab.etc / "fleet-lease.pub").write_text("another key\n")
    rc, out = lab.run("--lease-secrets")
    assert rc == 2 and "not the pair" in out


def test_a_machine_that_acts_as_a_hub_is_not_replaced(lab):
    (lab.etc / "fleet.yml").write_text("boxes: [mine]\n")
    for args in ((), ("--own-sites",), ("--lease-secrets",)):
        rc, out = lab.run(*args)
        assert rc == 2 and "acts as a hub" in out
    assert (lab.etc / "fleet.yml").read_text() == "boxes: [mine]\n" and not (lab.etc / "fleet-quiet").exists()


def test_a_newer_bundle_replaces_what_an_older_one_left(lab):
    lab.run()
    (lab.src / "etc/iiab/fleet.yml").write_text("boxes: [newer]\n")
    (lab.src / "var/lib/fleet/leases/box-002.json").unlink()
    (lab.root / "var/lib/fleet/venv").mkdir()
    lab.pack()
    rc, out = lab.run()
    assert rc == 1 and (lab.etc / "fleet.yml").read_text() == "boxes: [newer]\n"
    assert not (lab.root / "var/lib/fleet/leases/box-002.json").exists() and (lab.root / "var/lib/fleet/venv").exists()


def test_the_other_sites_come_only_when_asked_for_and_the_asset_register_never(lab):
    _, out = lab.run()
    assert not (lab.bench / "sites/shop.local").exists() and "the other sites of its bench (--own-sites)" in out
    lab.run("--own-sites")
    conf = json.loads((lab.bench / "sites/shop.local/site_config.json").read_text())
    assert (conf["pause_scheduler"], conf["mute_emails"], conf["db_name"]) == (1, 1, "_shop")


def test_on_the_vpn_the_console_waits_for_the_list_of_who_may_reach_it(lab):
    stub = Path(lab.root.parent / "bin" / "tailscale")
    stub.write_text("#!/bin/bash\necho 10.9.0.7\n")
    rc, out = lab.run()
    door = lab.root / "etc/nginx/sites-enabled/fleet-tailnet.conf"
    assert rc == 1 and "every machine on the VPN would reach the console" in out and not door.exists()
    (door.parent / "tailnet-fence.conf").write_text("")
    rc, out = lab.run()
    assert rc == 0 and "IMPORT-OK: this hub is quiet" in out and "listen 10.9.0.7:8931;" in door.read_text(), out


def test_a_bundle_that_does_not_open_changes_nothing(lab):
    (lab.etc / "fleet-backup.passphrase").write_text("wrong\n")
    rc, out = lab.run()
    assert rc == 2 and "does not open" in out and not (lab.etc / "fleet-quiet").exists() and not (lab.etc / "fleet.yml").exists()


def test_a_fleet_command_that_cannot_keep_a_hub_quiet_stops_the_import(lab):
    (lab.root / "usr/local/sbin/fleet").write_text("#!/bin/bash\nexit 2\n")
    rc, out = lab.run()
    assert rc == 2 and "./runrole fleet_hub" in out and not (lab.etc / "fleet-quiet").exists()


def test_a_quiet_hub_makes_no_export():
    text = (SCRIPTS / "fleet-install" / "export-control-plane.sh").read_text()
    assert text.index("[ ! -e /etc/iiab/fleet-quiet ]") < text.index("mktemp")
