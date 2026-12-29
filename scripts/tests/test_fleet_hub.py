"""A hub restored from its export stays quiet: the fleet command's gate, the units, the role, and the import
itself, run in a tree of its own with the machine's programs replaced by ones that write down what they are asked."""
import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from jinja2.nativetypes import NativeEnvironment

from fleet_tool import cli, hub, lease

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
ROLE = REPO / "roles" / "fleet_hub"
UNITS = SCRIPTS / "fleet-units"
QUIET_LINE = "ConditionPathExists=!/etc/iiab/fleet-quiet"


def key_pair(key):
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(key.with_suffix(".pub"))], check=True, capture_output=True)


@pytest.fixture
def machine(scratch, fake, monkeypatch):
    """This machine's own files in the scratch tree: a fleet site with one setting, the signing key and its pair, the task console, no quiet file.
    The inventory's own machine (hub.example.test) is this one."""
    for name, path in {"QUIET": "fleet-quiet", "SITES": "sites", "LEASE_KEY": "fleet-lease.key", "PUSH_CONF": "fleet.conf", "INVENTORY": "fleet.yml", "PROC": "proc",
                       "CONSOLE_UNIT": "semaphore.service"}.items():
        monkeypatch.setattr(hub, name, scratch / path)
    monkeypatch.setattr(lease, "LEASE_KEY", scratch / "fleet-lease.key")
    monkeypatch.setattr(hub, "local_addresses", lambda: {"localhost", "127.0.0.1", "hub.example.test"})
    asked = fake.run_local
    fake.alive = {("ping", "shop.example.test")}    # what finds a machine on: ping, or timeout (its ssh port); a shop answers
    fake.seen = []                                  # each program asked for, and whether the quiet file was there by then

    def run_local(argv):
        fake.seen.append((argv, hub.QUIET.exists()))
        if argv[0] == "openssl":
            return 0, subprocess.run(argv, capture_output=True, text=True).stdout, ""
        return (0 if (argv[0], argv[-1]) in fake.alive else 1, "", "") if argv[0] in ("ping", "timeout") else asked(argv)
    monkeypatch.setattr(fake, "run_local", run_local)
    fake.hosts["hub-one.example.test"] = {"run": {"fleet hub": (0, "this machine acts as the hub")}}
    (scratch / "proc").mkdir()
    (scratch / "sites" / "fleet.local").mkdir(parents=True)
    (scratch / "sites" / "fleet.local" / "site_config.json").write_text('{"db_name": "_fleet_local"}')
    (scratch / "semaphore.service").write_text("")
    key_pair(scratch / "fleet-lease.key")
    return scratch


def site_conf(machine):
    return json.loads((machine / "sites" / "fleet.local" / "site_config.json").read_text())


def quiet(machine, other=""):
    (machine / "fleet-quiet").write_text("restored from an export\n" + (f"other={other}\n" if other else ""))
    (machine / "sites" / "fleet.local" / "site_config.json").write_text('{"db_name": "_fleet_local", "pause_scheduler": 1, "mute_emails": 1}')


def started(fake):
    return [c[1][3] for c in fake.calls if c[0] == "run_local" and c[1][:3] == ["systemctl", "enable", "--now"]]


# One line for every command, with arguments that would reach a box, the monitor, the site or the mail.
ACTS = [["check", "--all"], ["digest", "--send"], ["upgrade", "--all"], ["rollback", "box-002"], ["suspend", "box-002"], ["resume", "box-002"],
        ["export", "box-002"], ["offboard", "box-002"], ["push"], ["agent-token", "box-002"], ["deploy-agent", "box-002"], ["runrole", "box-002", "nginx"],
        ["self-update"], ["console", "update"], ["reboot", "box-002"], ["backup-pull"], ["hostname", "box-002"], ["rename", "box-002", "--alias", "x"],
        ["onboard", "--host", "h.example.test", "--business", "B", "--alias", "b"], ["dunning", "--auto"], ["authorize-key"], ["tailnet"], ["updates"],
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
    assert site_conf(machine) == {"db_name": "_fleet_local", "pause_scheduler": 1, "mute_emails": 1, "before_fleet_quiet": {}}
    off = [c[1][3] for c in fake.calls if c[0] == "run_local" and c[1][:3] == ["systemctl", "disable", "--now"]]
    assert {"fleet-check.timer", "fleet-backup-pull.timer", "fleet-export.timer", "fleet-check.service", "semaphore.service"} <= set(off)
    bench = ["systemctl", "try-restart", "frappe-bench-frappe-*.service"]          # its processes keep the settings they started with
    assert all(there for argv, there in fake.seen if argv[:2] == ["systemctl", "disable"]) and (bench, True) in fake.seen
    fake.calls.clear()
    fake.seen.clear()
    assert cli.main(["hub", "act", "--other-hub", "none"]) == 0
    assert not any(there for argv, there in fake.seen if argv[:2] == ["systemctl", "enable"]) and (bench, False) in fake.seen
    assert hub.quiet_reason() is None and site_conf(machine) == {"db_name": "_fleet_local"}
    assert started(fake) == ["semaphore.service", *hub.TIMERS]


def test_a_second_quiet_keeps_where_the_hub_came_from(machine):
    quiet(machine, "http://hub.example.test:8931")
    cli.main(["hub", "quiet", "--reason", "again"])
    assert (machine / "fleet-quiet").read_text() == "restored from an export\nother=http://hub.example.test:8931\n"


def test_what_still_acts_is_named_and_the_hub_is_not_called_quiet(machine, fake, monkeypatch, capsys):
    monkeypatch.setattr(hub, "run_local", lambda argv: (0, "active" if argv[1:] == ["is-active", "semaphore.service"] else "inactive", ""))
    assert cli.main(["hub", "quiet"]) == 1
    out = capsys.readouterr().out
    assert "NOT QUIET YET" in out and "semaphore.service is running" in out


def test_a_scheduler_switched_on_again_in_the_site_is_seen(machine, capsys):
    quiet(machine)
    assert cli.main(["hub"]) == 0
    (machine / "sites/fleet.local/site_config.json").write_text('{"pause_scheduler": 0, "mute_emails": 1}')
    assert cli.main(["hub"]) == 1
    assert "fleet.local has no pause_scheduler: 1" in capsys.readouterr().out


def process(machine, number, *argv):
    (machine / "proc" / str(number)).mkdir()
    (machine / "proc" / str(number) / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))


@pytest.mark.parametrize("command", [["runrole", "box-002", "nginx"], ["backup-pull"], ["digest", "--send"], ["assistant", "setup", "box-002"], ["check", "--all"]], ids=" ".join)
def test_a_command_still_at_work_keeps_the_hub_from_being_called_quiet(machine, capsys, command):
    process(machine, 41, "python3", "/usr/local/sbin/fleet", *command)
    assert cli.main(["hub", "quiet"]) == 1
    assert f"`fleet {' '.join(command[:2])}` is at work (process 41)" in capsys.readouterr().out


def test_a_command_that_reads_and_other_programs_do_not_count_as_at_work(machine):
    process(machine, 41, "python3", "/usr/local/sbin/fleet", "hub", "quiet")
    process(machine, 42, "bash", "-c", "fleet check --all")
    process(machine, 43)
    assert cli.main(["hub", "quiet"]) == 0


def test_a_site_muted_on_purpose_stays_muted_when_the_hub_acts_again(machine, fake):
    (machine / "sites/fleet.local/site_config.json").write_text('{"mute_emails": 1}')
    for _ in range(2):                                                          # a second quiet keeps what the first one found
        assert cli.main(["hub", "quiet"]) == 0
    assert site_conf(machine)["pause_scheduler"] == 1
    assert cli.main(["hub", "act", "--other-hub", "none"]) == 0 and site_conf(machine) == {"mute_emails": 1}


def test_the_benchs_other_sites_are_named_and_paused_when_asked(machine, fake, capsys):
    shop = machine / "sites/shop.local/site_config.json"
    shop.parent.mkdir()
    shop.write_text('{"db_name": "_shop"}')
    assert cli.main(["hub", "quiet"]) == 0 and json.loads(shop.read_text()) == {"db_name": "_shop"}
    assert "go on with their jobs and their mail: shop.local" in capsys.readouterr().out
    assert cli.main(["hub", "quiet", "--own-sites"]) == 0 and json.loads(shop.read_text())["pause_scheduler"] == 1
    assert "go on with" not in capsys.readouterr().out
    assert cli.main(["hub", "act", "--other-hub", "none"]) == 0 and json.loads(shop.read_text())["mute_emails"] == 1     # the hub acts without them
    assert "Still paused on this machine: shop.local" in capsys.readouterr().out
    assert cli.main(["hub", "act", "--own-sites"]) == 0 and json.loads(shop.read_text()) == {"db_name": "_shop"}
    assert "Running here from now on: shop.local" in capsys.readouterr().out


OTHER = "http://hub-one.example.test:8931"


def refused(argv):
    with pytest.raises(SystemExit) as e:
        cli.main(["hub", "act", *argv])
    assert hub.quiet_reason()
    return str(e.value)


@pytest.mark.parametrize("code", ["200", "403", "502", "401"])
def test_any_answer_of_the_other_hub_means_that_it_is_on(machine, fake, code):
    quiet(machine, OTHER)
    fake.hosts["hub-one.example.test:8931"] = {"http": {f"{OTHER}/api/method/ping": code}}
    assert f"answers at {OTHER} (its web server says {code}): it is not off" in refused(["--other-hub", "off"]) and not started(fake)


@pytest.mark.parametrize("program, sign", [("ping", "it answers a ping"), ("timeout", "its ssh port is open")])
def test_a_hub_whose_web_server_is_down_is_still_on(machine, fake, program, sign):
    quiet(machine, OTHER)
    fake.hosts["hub-one.example.test:8931"] = {"http": {}}
    fake.alive.add((program, "hub-one.example.test"))
    assert sign in refused(["--other-hub", "off"]) and not started(fake)


@pytest.mark.parametrize("says", [(0, "this machine acts as the hub"), (1, "NOT QUIET YET: put quiet by hand"), (2, "fleet: error: invalid choice: 'hub'"), (255, "Permission denied")])
def test_the_other_hub_is_quiet_only_when_it_says_so_itself(machine, fake, says):
    quiet(machine, OTHER)
    fake.hosts["hub-one.example.test"]["run"]["fleet hub"] = says
    assert says[1] in refused(["--other-hub", "quiet"]) and not started(fake)
    fake.hosts["hub-one.example.test"]["run"]["fleet hub"] = (0, "QUIET: put quiet by hand")
    assert cli.main(["hub", "act", "--other-hub", "quiet"]) == 0 and started(fake)


def test_a_restored_hub_does_not_act_on_the_word_that_there_is_no_other(machine, fake):
    quiet(machine, OTHER)
    assert "so there is another" in refused(["--other-hub", "none"]) and not started(fake)
    quiet(machine, "http://hub.example.test:8931")                             # its own address: the same machine, built again
    assert cli.main(["hub", "act", "--other-hub", "none"]) == 0 and started(fake)


def test_silence_does_not_count_on_a_machine_that_hears_nobody(machine, fake):
    quiet(machine, OTHER)
    fake.hosts["hub-one.example.test:8931"] = {"http": {}}
    fake.alive = {("ping", "127.0.0.1"), ("ping", "hub.example.test")}          # itself is no proof of a network
    assert "this machine may be the one without a network" in refused(["--other-hub", "off"]) and not started(fake)
    fake.alive = {("timeout", "hotel-tailnet.example.test")}
    assert cli.main(["hub", "act", "--other-hub", "off"]) == 0 and started(fake)


@pytest.mark.parametrize("url", ["hub-one.example.test:8931", "http://", "ftp://hub-one.example.test"])
def test_an_address_nobody_can_ask_is_refused(machine, fake, url):
    quiet(machine)
    assert "is no address of a console" in refused(["--other-hub", "off", "--other-url", url]) and not started(fake)


def test_a_hub_that_does_not_know_the_other_ones_address_asks_for_it(machine, fake):
    quiet(machine)
    fake.hosts["hub-one.example.test:8931"] = {"http": {}}
    assert "Say where the other one stands" in refused([])
    assert "add --other-url" in refused(["--other-hub", "off"]) and "add --other-url" in refused(["--other-hub", "quiet"])
    assert cli.main(["hub", "act", "--other-hub", "off", "--other-url", OTHER]) == 0 and started(fake)


def test_a_machine_that_is_not_the_inventorys_own_does_not_act(machine, fake, monkeypatch):
    quiet(machine)
    monkeypatch.setattr(hub, "local_addresses", lambda: {"localhost", "127.0.0.1", "10.9.0.7"})
    assert "is on box-001, and that is not this machine" in refused(["--other-hub", "none"])
    monkeypatch.setattr(hub, "local_addresses", lambda: {"localhost", "127.0.0.1", "shop.example.test"})
    inv = machine / "fleet.yml"
    inv.write_text(inv.read_text().replace("host: shop.example.test", "host: shop.example.test\n    local: true"))
    assert "is on box-001, and that is not this machine" in refused(["--other-hub", "none"])      # one of its two records is still the other machine's
    (machine / "fleet.yml").unlink()
    assert "no inventory" in refused(["--other-hub", "none"]) and not started(fake)


def test_a_machine_the_inventory_does_not_name_as_the_hub_does_not_act(machine, fake):
    quiet(machine)
    inv = machine / "fleet.yml"
    inv.write_text(inv.read_text().replace("role: hub", "role: customer").replace("role: till", "role: hub"))
    assert "this machine is box-001 and the inventory's hub is box-002" in refused(["--other-hub", "none"]) and not started(fake)


def test_a_hub_with_a_second_record_of_its_own_acts(machine, fake):
    quiet(machine)
    inv = machine / "fleet.yml"
    inv.write_text(inv.read_text() + "  - {id: box-001-erp, alias: ours, host: hub.example.test, business: Ours, role: customer, owner: self, connectivity: public, canary_rank: 9, services: [erp], local: true}\n")
    assert cli.main(["hub", "act", "--other-hub", "none"]) == 0 and started(fake)


def test_a_hub_without_the_right_signing_key_does_not_act(machine, fake):
    quiet(machine)
    (machine / "fleet-lease.pub").write_text("another key\n")
    assert "is not the pair" in refused(["--other-hub", "none"])
    (machine / "fleet-lease.key").unlink()
    assert "no lease signing key" in refused(["--other-hub", "none"]) and not started(fake)


def test_an_import_that_did_not_end_keeps_the_hub_quiet(machine, fake):
    quiet(machine)
    with (machine / "fleet-quiet").open("a") as fh:
        fh.write("unfinished=yes\n")
    assert "did not end" in refused(["--other-hub", "none"]) and not started(fake)


def test_a_hub_does_not_act_while_an_import_is_at_work(machine, fake, monkeypatch):
    quiet(machine)
    held = os.open(machine, os.O_RDONLY)                  # the folder of the quiet file, as the import holds it
    fcntl.flock(held, fcntl.LOCK_EX)
    assert "an import is at work" in refused(["--other-hub", "none"]) and not started(fake)
    os.close(held)
    seen, asked = [], fake.run_local

    def run_local(argv):                                  # and no import starts meanwhile, to the last unit
        fd = os.open(machine, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen.append("free")
        except BlockingIOError:
            seen.append("held")
        finally:
            os.close(fd)
        return asked(argv)
    monkeypatch.setattr(fake, "run_local", run_local)
    assert cli.main(["hub", "act", "--other-hub", "none"]) == 0 and started(fake) and set(seen) == {"held"}


def own_site(machine, name, **conf):
    p = machine / "sites" / name / "site_config.json"
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps(conf))
    return p


def test_a_restored_site_wakes_only_when_asked_and_goes_quiet_with_the_hub_after_that(machine, fake):
    quiet(machine)
    (machine / "sites/fleet.local/site_config.json").write_text('{"pause_scheduler": 1, "mute_emails": 1, "restored_from_export": "b"}')
    shop = own_site(machine, "shop.local", pause_scheduler=1, mute_emails=1, restored_from_export="b")
    paused = own_site(machine, "paused.local", pause_scheduler=1)
    assert cli.main(["hub", "act", "--other-hub", "none", "--own-sites"]) == 0
    assert json.loads(shop.read_text()) == {"came_with_the_hub": "b"} and json.loads(paused.read_text()) == {"pause_scheduler": 1}
    assert cli.main(["hub", "quiet"]) == 0 and json.loads(shop.read_text())["mute_emails"] == 1


def test_a_site_from_an_older_export_does_not_wake(machine, fake):
    quiet(machine)
    (machine / "sites/fleet.local/site_config.json").write_text('{"pause_scheduler": 1, "mute_emails": 1, "restored_from_export": "new"}')
    shop = own_site(machine, "shop.local", pause_scheduler=1, mute_emails=1, restored_from_export="old")
    assert "shop.local came from an older export" in refused(["--other-hub", "none", "--own-sites"]) and not started(fake)
    assert cli.main(["hub", "act", "--other-hub", "none"]) == 0 and json.loads(shop.read_text())["pause_scheduler"] == 1


def test_a_site_that_still_runs_on_the_other_machine_does_not_wake(machine, fake):
    quiet(machine, OTHER)
    shop = own_site(machine, "shop.local", pause_scheduler=1, mute_emails=1, before_fleet_quiet={})
    fake.hosts["hub-one.example.test"]["run"]["fleet hub"] = (0, f"QUIET: by hand\n  {hub.GO_ON}other.local, shop.local (`fleet hub quiet --own-sites` pauses them too)\nNo check")
    assert "shop.local still runs on the other machine" in refused(["--other-hub", "quiet", "--own-sites"]) and not started(fake)
    assert cli.main(["hub", "act", "--other-hub", "quiet"]) == 0 and json.loads(shop.read_text())["pause_scheduler"] == 1


def test_a_hub_that_comes_back_writes_down_who_acts_and_asks_it(machine, fake, capsys):
    (machine / "fleet-quiet").write_text("")                                  # made by hand before the network was plugged in, as the guide says
    assert cli.main(["hub", "quiet"]) == 0 and "No other hub is written down here" in capsys.readouterr().out
    assert cli.main(["hub", "quiet", "--other-url", OTHER]) == 0 and "No other hub" not in capsys.readouterr().out
    assert "so there is another" in refused(["--other-hub", "none"])
    assert "does not say that it is quiet" in refused(["--other-hub", "quiet"]) and not started(fake)
    assert cli.main(["hub", "quiet", "--other-url", "http://hub-two.example.test:8931"]) == 0
    assert (machine / "fleet-quiet").read_text().count("other=") == 1 and hub.quiet_note("other") == "http://hub-two.example.test:8931"


def test_an_address_given_by_hand_does_not_hide_the_recorded_one(machine, fake):
    quiet(machine, OTHER)
    fake.hosts["hub-one.example.test:8931"] = {"http": {f"{OTHER}/api/method/ping": "200"}}
    fake.hosts["hub-typo.example.test:8931"] = {"http": {}}
    assert f"answers at {OTHER}" in refused(["--other-hub", "off", "--other-url", "http://hub-typo.example.test:8931"]) and not started(fake)


@pytest.mark.parametrize("state", ["quiet", "off"])
def test_this_machine_is_not_the_other_hub(machine, fake, state):
    quiet(machine)
    fake.hosts["hub.example.test"].setdefault("run", {})["fleet hub"] = (0, "QUIET: by hand")
    fake.hosts["hub.example.test:8931"] = {"http": {}}
    assert "is this machine, not the other hub" in refused(["--other-hub", state, "--other-url", "http://hub.example.test:8931"]) and not started(fake)


def test_a_record_without_a_role_is_named_before_the_hub_acts(machine, fake):
    quiet(machine)
    inv = machine / "fleet.yml"
    inv.write_text(inv.read_text().replace("    role: till\n", ""))
    assert "box-002 has no `role`" in refused(["--other-hub", "none"]) and not started(fake)


def test_a_hub_without_a_task_console_acts(machine, fake):
    quiet(machine)
    (machine / "semaphore.service").unlink()
    assert cli.main(["hub", "act", "--other-hub", "none"]) == 0 and started(fake) == hub.TIMERS


# ---- the units and the role

def test_every_unit_the_hub_starts_by_itself_looks_for_the_quiet_file():
    files = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())["fleet_hub_unit_files"]
    waits = "fleet-records.service"                      # the other way round: it runs on a hub that is quiet, or is none yet
    head = (UNITS / waits).read_text().split("[Service]")[0].splitlines()
    assert [ln for ln in head if ln.startswith("Condition")] == ["ConditionPathExists=|/etc/iiab/fleet-quiet", "ConditionPathExists=|!/etc/iiab/fleet.yml"]
    for name in (f for f in files if f.endswith(".service") and f != waits):
        assert QUIET_LINE in (UNITS / name).read_text().split("[Service]")[0].splitlines(), name
    console = (SCRIPTS / "fleet-install" / "semaphore-install.sh").read_text()
    assert "QUIET=/etc/iiab/fleet-quiet" in console and "ConditionPathExists=!$QUIET" in console.split("<<UNIT")[1].split("[Service]")[0]


def test_the_role_and_the_command_name_the_same_timers_and_file():
    d = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    assert d["fleet_hub_timers"] == hub.TIMERS and set(hub.TIMERS) <= set(d["fleet_hub_unit_files"])
    assert d["fleet_hub_quiet_file"] == "/etc/iiab/fleet-quiet" and all((UNITS / f).exists() for f in d["fleet_hub_unit_files"])


def test_the_task_console_installs_on_a_machine_that_never_had_one(tmp_path):
    lines = (SCRIPTS / "fleet-install" / "semaphore-install.sh").read_text().replace("/usr/local/bin/semaphore", str(tmp_path / "semaphore")).splitlines()
    head = [ln for ln in lines if ln.startswith(("set -", "fingerprint()", "BEFORE="))]
    r = subprocess.run(["bash", "-c", f"CONF={tmp_path}/config.json\n" + "\n".join(head) + '\necho "on: $BEFORE"'], capture_output=True, text=True)
    assert len(head) == 3 and r.returncode == 0 and r.stdout.startswith("on: "), r.stderr


@pytest.mark.parametrize("enabled, inventory, is_quiet, console, timers", [
    (True, True, False, "started", "started"), (True, True, True, "stopped", "stopped"), (False, True, False, "stopped", "stopped"),
    (True, False, False, "started", "stopped")], ids=["acts", "quiet", "disabled", "new"])
def test_what_the_role_starts(enabled, inventory, is_quiet, console, timers):
    tasks = yaml.safe_load((ROLE / "tasks" / "enable-or-disable.yml").read_text())
    known = {"fleet_hub_enabled": enabled, "fleet_hub_console": True, "fleet_hub_standby_for": "", "fleet_hub_files": {"results": [{"stat": {"exists": inventory}}, {"stat": {"exists": is_quiet}}]}}
    jinja = NativeEnvironment()
    known |= {k: jinja.from_string(v).render(known) for t in tasks for k, v in t.get("ansible.builtin.set_fact", {}).items()}
    units = {t["ansible.builtin.systemd"]["name"]: t["ansible.builtin.systemd"] for t in tasks if "enabled" in t.get("ansible.builtin.systemd", {})}
    assert {n: (jinja.from_string(u["state"]).render(known), jinja.from_string(u["enabled"]).render(known)) for n, u in units.items()} == {
        "semaphore.service": (console, console == "started"), "{{ item }}": (timers, timers == "started"), "fleet-records.timer": ("stopped", False)}
    starts = next(i for i, t in enumerate(tasks) if t.get("ansible.builtin.systemd", {}) == units["semaphore.service"])
    assert starts < next(i for i, t in enumerate(tasks) if "install-fleet.sh" in str(t.get("ansible.builtin.command")))          # the command's script fills the console's forms


def stops(task, **known):
    """Whether a role's fail task would stop the run: every line of its `when` holds."""
    jinja = NativeEnvironment()
    return all(jinja.from_string("{{ " + str(line) + " }}").render(known) for line in task["when"])


@pytest.mark.parametrize("inventory, enabled, named, stopped", [
    (True, False, False, True), (True, True, True, False), (True, False, True, False), (False, False, False, False), (True, True, False, False)],
    ids=["a hub whose settings don't say", "a hub that is on", "a hub switched off by name", "a machine without a fleet", "on for this run alone"])
def test_a_hub_whose_settings_do_not_name_the_switch_is_left_as_it_is(inventory, enabled, named, stopped):
    tasks = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())
    [stop] = [t for t in tasks if "ansible.builtin.fail" in t]
    assert stops(stop, fleet_hub_carries={"stat": {"exists": inventory}}, fleet_hub_enabled=enabled, fleet_hub_named={"rc": 0 if named else 1}) is stopped
    assert tasks.index(stop) < next(n for n, t in enumerate(tasks) if "block" in t)          # before anything is installed or stopped
    look = next(t for t in tasks if t.get("register") == "fleet_hub_named")
    for text, rc in (("fleet_hub_enabled: True\n", 0), ("fleet_hub_enabled: False  # off\n", 0), ("# fleet_hub_enabled: True\nfleet_hub_install: True\n", 1), ("", 1)):
        r = subprocess.run(["bash", "-c", look["ansible.builtin.command"].replace("{{ iiab_local_vars_file }}", "/dev/stdin")], input=text, text=True)
        assert r.returncode == rc, text


@pytest.mark.parametrize("there, rc, stopped", [(True, 1, True), (True, 0, False), (False, 1, False)], ids=["it is down", "it answers", "no site yet"])
def test_a_fleet_site_that_does_not_answer_is_not_made_again(there, rc, stopped):
    tasks = yaml.safe_load((ROLE / "tasks" / "install.yml").read_text())
    [stop] = [t for t in tasks if "ansible.builtin.fail" in t and "fleet_hub_site_apps.rc != 0" in t["when"]]
    assert stops(stop, fleet_hub_site={"stat": {"exists": there}}, fleet_hub_site_apps={"rc": rc}) is stopped
    asked = next(n for n, t in enumerate(tasks) if t.get("register") == "fleet_hub_site_apps")
    made = next(n for n, t in enumerate(tasks) if "fleet-site-create.sh" in str(t.get("ansible.builtin.command")))
    assert asked < tasks.index(stop) < made


# ---- the scripts that look for the quiet file, each run in a tree of its own

class Tree:
    """A script of fleet-install with the machine's folders replaced by a scratch tree, and the machine's programs by ones that write down what they are asked."""

    def __init__(self, base):
        self.root, self.log, self.bin = base / "tree", base / "asked", base / "programs"
        for d in ("etc/iiab", "etc/semaphore", "etc/sudoers.d", "etc/systemd/system", "etc/nginx/sites-enabled", "usr/local/sbin", "usr/local/bin", "usr/local/lib", "var/lib/fleet",
                  "var/tmp", "library/backups/fleet", "home/frappe/frappe-bench/sites", "scripts/fleet-install", "scripts/fleet_tool"):
            (self.root / d).mkdir(parents=True)
        self.bin.mkdir()
        for name in ("sudo", "systemctl", "mysql", "nginx", "chown", "visudo", "curl", "ssh", "gpg", "python3", "useradd", "rsync"):
            self.program(name)
        self.program("id", "echo 0")
        self.program("tailscale", "echo 10.9.0.7")
        self.program("hostname", "echo 10.8.0.5 10.9.0.7")

    def program(self, name, body=""):
        (self.bin / name).write_text(f'#!/bin/bash\necho "{name} $*" >> "{self.log}"\n{body}\n')
        (self.bin / name).chmod(0o755)

    def run(self, script, *args):
        text = re.sub(r"(?<![\w.$}])/(etc|usr/local|var|library|home/frappe)/", rf"{self.root}/\1/", (SCRIPTS / "fleet-install" / script).read_text())
        (self.root / "scripts/fleet-install" / script).write_text(text)
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.root)}
        r = subprocess.run(["bash", str(self.root / "scripts/fleet-install" / script), *args], capture_output=True, text=True, env=env, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def asked(self, program=""):
        return [ln for ln in (self.log.read_text().splitlines() if self.log.exists() else []) if ln.startswith(program)]


@pytest.fixture
def tree(tmp_path):
    return Tree(tmp_path)


@pytest.mark.parametrize("script", ["export-control-plane.sh", "restore-drill.sh"])
def test_a_quiet_hub_makes_no_export_and_no_drill(tree, script):
    (tree.root / "etc/iiab/fleet-backup.passphrase").write_text("p")
    (tree.root / "etc/iiab/fleet-quiet").write_text("restored\n")
    rc, out = tree.run(script, *(["shop.example.test"] if script == "restore-drill.sh" else []))
    assert rc == 2 and "this hub is quiet" in out and not tree.asked()


@pytest.mark.parametrize("is_quiet, runs, filled", [(False, True, True), (True, True, False), (False, False, False)], ids=["acts", "quiet", "console off"])
def test_the_consoles_forms_are_filled_only_where_it_runs(tree, is_quiet, runs, filled):
    (tree.root / "scripts/fleet").write_text("#!/bin/bash\necho fleet\n")
    (tree.root / "scripts/fleet-kuma-seed").write_text("")
    (tree.root / "scripts/fleet-backup-give").write_text("")
    (tree.root / "etc/semaphore/config.json").write_text("{}")
    (tree.root / "etc/nginx/sites-enabled/semaphore-tailnet.conf").write_text("")
    (tree.root / "etc/iiab/fleet.conf").write_text("FLEET_PUBLIC_URL=http://10.8.0.5:8931\nSEMAPHORE_URL=http://127.0.0.1:3002\nKUMA_URL=http://10.8.0.5:3001\n")
    if is_quiet:
        (tree.root / "etc/iiab/fleet-quiet").write_text("restored\n")
    tree.program("systemctl", "exit 0" if runs else "exit 3")
    rc, out = tree.run("install-fleet.sh")
    assert rc == 0 and bool([c for c in tree.asked("python3") if "semaphore-seed.py" in c]) == filled, out
    assert (tree.root / "etc/iiab/fleet.conf").read_text() == (                # written before it joined the VPN, brought to its address there
        "FLEET_PUBLIC_URL=http://10.9.0.7:8931\nSEMAPHORE_URL=http://10.9.0.7:3002\nKUMA_URL=http://10.8.0.5:3001\n")


def test_the_consoles_address_waits_for_its_door(tree):
    (tree.root / "scripts/fleet").write_text("#!/bin/bash\necho fleet\n")
    (tree.root / "scripts/fleet-kuma-seed").write_text("")
    (tree.root / "scripts/fleet-backup-give").write_text("")
    (tree.root / "etc/iiab/fleet.conf").write_text("SEMAPHORE_URL=http://127.0.0.1:3002\n")
    assert tree.run("install-fleet.sh")[0] == 0 and (tree.root / "etc/iiab/fleet.conf").read_text() == "SEMAPHORE_URL=http://127.0.0.1:3002\n"


def test_an_address_somebody_chose_stays(tree):
    (tree.root / "scripts/fleet").write_text("#!/bin/bash\necho fleet\n")
    (tree.root / "scripts/fleet-kuma-seed").write_text("")
    (tree.root / "scripts/fleet-backup-give").write_text("")
    (tree.root / "etc/iiab/fleet.conf").write_text("FLEET_PUBLIC_URL=http://hub.example.test:8931\n")
    assert tree.run("install-fleet.sh")[0] == 0 and (tree.root / "etc/iiab/fleet.conf").read_text() == "FLEET_PUBLIC_URL=http://hub.example.test:8931\n"


@pytest.mark.parametrize("is_quiet", [False, True])
def test_the_task_console_is_installed_and_stays_off_on_a_quiet_hub(tree, is_quiet):
    (tree.root / "usr/local/bin/semaphore").write_text("#!/bin/bash\necho 2.19.16\n")
    (tree.root / "usr/local/bin/semaphore").chmod(0o755)
    (tree.root / "etc/semaphore/config.json").write_text('{"postgres": {"pass": "p"}, "interface": "127.0.0.1", "web_host": "http://127.0.0.1:3002"}')
    tree.program("install", "true")
    tree.program("sudo", "[ ! -p /dev/stdin ] || cat >/dev/null\necho 1")      # what is piped to it is read: a pipe closed early ends the script
    tree.program("curl", "echo pong")
    tree.program("python3", f'exec {sys.executable} "$@"')
    if is_quiet:
        (tree.root / "etc/iiab/fleet-quiet").write_text("restored\n")
    rc, _ = tree.run("semaphore-install.sh")
    said = (tree.root / "var/lib/fleet/semaphore-install.log").read_text()
    started_it = [c for c in tree.asked("systemctl") if re.search(r"(enable|restart).* semaphore", c)]
    assert rc == 0 and "SEMAPHORE-INSTALL-OK" in said and bool(started_it) != is_quiet, said
    assert ("systemctl disable -q --now semaphore" in tree.asked()) == is_quiet
    assert json.loads((tree.root / "etc/semaphore/config.json").read_text())["web_host"] == "http://10.9.0.7:3002"     # it joined the VPN after its first install


def test_a_quiet_hub_leaves_the_monitor_alone(tmp_path):
    (tmp_path / "socketio.py").write_text("")
    (tmp_path / "quiet").write_text("restored\n")
    r = subprocess.run([sys.executable, str(SCRIPTS / "fleet-kuma-seed"), "--conf", str(tmp_path / "none")], capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(tmp_path), "FLEET_QUIET": str(tmp_path / "quiet")}, timeout=60)
    assert r.returncode == 1 and "this hub is quiet" in r.stderr, r.stderr


# ---- the import, in a tree of its own

STUBS = {"id": "echo 0", "systemctl": "", "sudo": "",
         # a new bench: its databases hold tables and no company; everything else is swallowed
         "mysql": 'case "$*" in *information_schema*) echo 90 ;; *tabCompany*) cat "$(dirname "$0")/companies" ;; *"count(*)"*) echo 3 ;; *app_name*) cat "$(dirname "$0")/apps" ;; *-e*) ;; *) cat ;; esac', "nginx": "", "chown": "", "tailscale": "exit 1",
         "install": 'while [ $# -gt 0 ]; do case "$1" in -o|-g|-m) shift ;; -*) ;; *) mkdir -p "$1" ;; esac; shift; done'}


@pytest.fixture
def lab(tmp_path):
    """A machine with the role run on it, and a bundle with one of everything; the fleet command is a stub that keeps the order of calls."""
    root, src = tmp_path / "root", tmp_path / "bundle"
    for d in ("etc/iiab", "etc/nginx/sites-enabled", "etc/semaphore", "var/lib/fleet", "var/tmp", "run", "usr/local/sbin", "home/frappe/frappe-bench/apps/erpnext",
              "home/frappe/frappe-bench/sites/assets"):
        (root / d).mkdir(parents=True)
    (root / "home/frappe/frappe-bench/sites/apps.txt").write_text("frappe\nerpnext")
    (root / "etc/semaphore/config.json").write_text('{"postgres": {"pass": "this machine"}, "access_key_encryption": "new", "cookie_hash": "new", "cookie_encryption": "new"}')
    (root / "etc/iiab/fleet-backup.passphrase").write_text("correct horse\n")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "companies").write_text("0\n")
    (stubs / "apps").write_text("frappe\nerpnext\n")
    log = tmp_path / "calls"
    for name, body in STUBS.items():
        (stubs / name).write_text(f'#!/bin/bash\necho "{name} $*" >> "{log}"\n{body}\n')
    # what the machine holds each time the fleet command is asked says what was restored before it
    (root / "usr/local/sbin/fleet").write_text(f'#!/bin/bash\necho "fleet $* quiet=$([ -e "{root}/etc/iiab/fleet-quiet" ] && echo yes || echo no) inventory=$([ -e "{root}/etc/iiab/fleet.yml" ] && echo yes || echo no)" >> "{log}"\n'
                                                 f'[ "$1" != list ] || {{ echo id; grep -o "box-[0-9]*" "{root}/etc/iiab/fleet.yml"; }}\n')
    for p in [*stubs.iterdir(), root / "usr/local/sbin/fleet"]:
        p.chmod(0o755)
    for d in ("etc/iiab/fleet-releases", "etc/iiab/fleet-lease-codes", "var/lib/fleet/leases", "var/lib/fleet/checks/box-002", "site", "app/fleet_ops/fleet_ops/public", "semaphore", "nginx", "reference",
              "erp/shop.local", "snipeit"):
        (src / d).mkdir(parents=True)
    key_pair(src / "etc/iiab/fleet-lease.key")
    site = {"db_name": "_fleet_local", "db_password": "it's", "encryption_key": "old", "host_name": "http://hub.example.test:8931",
            "fleet_tasks_url": "http://127.0.0.1:3002", "fleet_tasks_token": "t", "fleet_monitor_url": "http://monitor.example.test:3001"}
    for rel, text in {"MANIFEST.txt": "control-plane export\nsite: fleet.local\n", "etc/iiab/fleet.yml": "boxes: [{id: box-002}]\n", "etc/iiab/fleet-lease-codes/box-002.code": "c\n",
                      "etc/iiab/fleet.conf": "FLEET_PUBLIC_URL=http://hub.example.test:8931\nSEMAPHORE_URL=http://hub.example.test:3002\nKUMA_URL=http://monitor.example.test:3001\n",
                      "var/lib/fleet/leases/box-002.json": "{}", "var/lib/fleet/checks/box-002/one.json": "{}", "app/fleet_ops/pyproject.toml": "",
                      "site/site_config.json": json.dumps(site), "erp/shop.local/site_config.json": json.dumps({**site, "db_name": "_shop", "mute_emails": 1, "came_with_the_hub": "an older one"}),
                      "semaphore/config.json": '{"access_key_encryption": "old", "cookie_hash": "old", "cookie_encryption": "old"}', "semaphore/semaphore.pgdump": "",
                      "nginx/fleet-tailnet.conf": "server {\n    listen 10.9.0.99:8931;\n}\n", "snipeit/files.tar": "",
                      "reference/known_hosts": "shop.example.test ssh-ed25519 AAAA\nother.example.test ssh-ed25519 BBBB\n",
                      "reference/apps.txt": "crm https://example.test/crm.git develop abc\nerpnext https://example.test/erpnext.git develop def\n"}.items():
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
    lab.root, lab.src, lab.etc, lab.bench, lab.companies = root, src, root / "etc/iiab", root / "home/frappe/frappe-bench", stubs / "companies"
    lab.pack()
    return lab


def test_the_import_goes_quiet_before_it_restores_anything(lab):
    rc, out = lab.run()
    assert rc == 1 and "not on the VPN" in out and out.count("IMPORT-WARN: ") == 1, out
    first = next(c for c in lab.calls() if c.startswith("fleet hub quiet"))
    assert first == "fleet hub quiet quiet=yes inventory=no"                  # the file is there, the inventory is not yet
    quiet_file = (lab.etc / "fleet-quiet").read_text()
    assert quiet_file.startswith("restored from control-plane-export-20261226-030308.tar.gpg\n") and "other=http://hub.example.test:8931\n" in quiet_file
    assert "unfinished" not in quiet_file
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
    assert "left in control-plane-export-20261226-030308.tar.gpg: the lease signing key, the day-code secrets" in out
    assert not (lab.etc / "fleet-lease.key").exists() and not (lab.etc / "fleet-lease-codes").exists() and (lab.etc / "fleet-lease.pub").exists()
    assert not list((lab.root / "var/tmp").iterdir())                         # nor in what the run unpacked
    rc, out = lab.run("--lease-secrets")
    assert rc == 0 and "1 day-code secrets" in out
    assert (lab.etc / "fleet-lease.key").stat().st_mode & 0o777 == 0o600 and (lab.etc / "fleet-lease-codes/box-002.code").exists()


def test_a_signing_key_that_is_not_the_boxes_pair_is_said(lab):
    lab.run()
    (lab.etc / "fleet-lease.pub").write_text("another key\n")
    rc, out = lab.run("--lease-secrets")
    assert rc == 2 and "not the pair" in out and not (lab.etc / "fleet-lease.key").exists() and not list((lab.root / "run").iterdir())


def test_a_machine_that_acts_as_a_hub_is_not_replaced(lab):
    (lab.etc / "fleet.yml").write_text("boxes: [mine]\n")
    for args in ((), ("--own-sites",), ("--lease-secrets",)):
        rc, out = lab.run(*args)
        assert rc == 2 and "acts as a hub" in out
    assert (lab.etc / "fleet.yml").read_text() == "boxes: [mine]\n" and not (lab.etc / "fleet-quiet").exists()


def test_a_newer_bundle_replaces_what_an_older_one_left(lab):
    lab.run()
    (lab.src / "etc/iiab/fleet.yml").write_text("boxes: [{id: box-002}, {id: box-003}]\n")
    (lab.src / "var/lib/fleet/leases/box-002.json").unlink()
    (lab.root / "var/lib/fleet/venv").mkdir()
    lab.pack()
    rc, out = lab.run()
    assert rc == 1 and (lab.etc / "fleet.yml").read_text() == "boxes: [{id: box-002}, {id: box-003}]\n" and "boxes: 2 " in out
    assert not (lab.root / "var/lib/fleet/leases/box-002.json").exists() and (lab.root / "var/lib/fleet/venv").exists()


def test_a_second_run_does_not_warn_about_what_the_first_one_wrote(lab):
    warned = [[ln for ln in lab.run()[1].splitlines() if ln.startswith("IMPORT-WARN: ")] for _ in range(2)]
    assert warned[0] == warned[1] and len(warned[0]) == 1                     # only that the machine is not on the VPN


def test_the_other_sites_come_only_when_asked_for_and_the_asset_register_never(lab):
    _, out = lab.run()
    assert not (lab.bench / "sites/shop.local").exists() and "the other sites of its bench (--own-sites)" in out
    lab.run("--own-sites")
    conf = json.loads((lab.bench / "sites/shop.local/site_config.json").read_text())
    assert (conf["pause_scheduler"], conf["mute_emails"], conf["db_name"], conf["before_fleet_quiet"]) == (1, 1, "_shop", {"mute_emails": 1})


def in_use(lab, site, db):
    (lab.bench / "sites" / site).mkdir(exist_ok=True)
    (lab.bench / "sites" / site / "site_config.json").write_text(json.dumps({"db_name": db}))
    lab.companies.write_text("1\n")


def test_a_site_in_use_is_never_replaced(lab):
    in_use(lab, "shop.local", "_shop")
    rc, out = lab.run("--own-sites")
    assert rc == 1 and "shop.local: a site of that name is in use" in out
    assert json.loads((lab.bench / "sites/shop.local/site_config.json").read_text()) == {"db_name": "_shop"}


def test_a_database_that_another_site_uses_is_never_replaced(lab):
    in_use(lab, "site.local", "_shop")                                         # another name, and the same database as the bundle's shop.local
    rc, out = lab.run("--own-sites")
    assert rc == 1 and "shop.local: its database has the name of the one site.local uses" in out and not (lab.bench / "sites/shop.local").exists()


def test_a_fleet_site_in_use_on_a_machine_that_is_not_a_quiet_hub_is_refused(lab):
    in_use(lab, "fleet.local", "_fleet_local")
    rc, out = lab.run()
    assert rc == 2 and "the fleet site on this machine is in use" in out and not (lab.etc / "fleet-quiet").exists()
    (lab.etc / "fleet-quiet").write_text("put quiet by hand\n")
    assert lab.run()[0] == 1 and "restored_from_export" in (lab.bench / "sites/fleet.local/site_config.json").read_text()


def test_the_machines_own_files_stay(lab):
    (lab.etc / "fleet-backup.conf").write_text("BOXES=mine\n")
    (lab.src / "etc/iiab/fleet-backup.conf").write_text("BOXES=\n")
    for name in ("lease-state.json", "lease-clock", "agent-last-report.json"):
        (lab.root / "var/lib/fleet" / name).write_text("mine")
        (lab.src / "var/lib/fleet" / name).write_text("the other hub's")
    lab.pack()
    rc, out = lab.run()
    assert "fleet-backup.conf was here already" in out and (lab.etc / "fleet-backup.conf").read_text() == "BOXES=mine\n"
    assert {(lab.root / "var/lib/fleet" / n).read_text() for n in ("lease-state.json", "lease-clock", "agent-last-report.json")} == {"mine"}


def test_an_export_whose_other_site_failed_restores_the_rest(lab):
    next((lab.src / "erp/shop.local").glob("*.sql.gz")).unlink()
    lab.pack()
    rc, out = lab.run("--own-sites")
    assert rc == 1 and "shop.local: the export holds no backup of it" in out and "=== " in out and "what is here" in out


def test_a_run_that_stops_on_the_way_says_so_and_the_next_one_ends(lab):
    good = (lab.companies.parent / "mysql").read_text()
    (lab.companies.parent / "mysql").write_text(good.replace('*-e*) ;; *) cat ;;', '*-e*) ;; *) exit 1 ;;'))
    rc, out = lab.run()
    assert rc == 3 and "IMPORT-STOPPED" in out and "unfinished=yes" in (lab.etc / "fleet-quiet").read_text() and not list((lab.root / "var/tmp").iterdir())
    (lab.companies.parent / "mysql").write_text(good)
    assert lab.run()[0] == 1 and "unfinished" not in (lab.etc / "fleet-quiet").read_text()


@pytest.mark.parametrize("broken", ["_fleet_local) exit 1", "*tabManaged*) exit 1"], ids=["its database does not load", "its boxes cannot be read"])
def test_a_hub_without_its_fleet_sites_records_is_not_finished(lab, broken):
    mysql = lab.companies.parent / "mysql"
    mysql.write_text(mysql.read_text().replace('case "$*" in ', 'case "$*" in ' + broken + " ;; "))
    rc, out = lab.run()
    assert rc == 3 and "IMPORT-STOPPED" in out and "unfinished=yes" in (lab.etc / "fleet-quiet").read_text(), out


def test_the_history_of_a_clone_that_was_here_is_kept(lab):
    git = lab.bench / "apps/fleet_ops/.git"
    git.mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git.parent / "old.py").write_text("")
    _, out = lab.run()
    assert (git / "HEAD").exists() and not (git.parent / "old.py").exists() and "its history was kept" in out


def test_records_that_cannot_be_read_are_not_called_restored(lab):
    fleet = lab.root / "usr/local/sbin/fleet"
    fleet.write_text(fleet.read_text().replace('[ "$1" != list ]', '[ "$1" != list ] || exit 1; [ "$1" != list ]'))
    rc, out = lab.run()
    assert rc == 1 and "the inventory names 1 boxes and the fleet command here shows 0" in out and "IMPORT-OK" not in out


def test_the_boxes_host_keys_are_added_once(lab):
    (lab.root / "root/.ssh").mkdir(parents=True)
    (lab.root / "root/.ssh/known_hosts").write_text("mine.example.test ssh-ed25519 CCCC\nshop.example.test ssh-ed25519 AAAA\n")
    lab.run()
    lab.run()
    assert (lab.root / "root/.ssh/known_hosts").read_text().splitlines() == [
        "mine.example.test ssh-ed25519 CCCC", "shop.example.test ssh-ed25519 AAAA", "other.example.test ssh-ed25519 BBBB"]


def test_a_site_whose_app_is_missing_is_named_with_where_the_app_comes_from(lab):
    (lab.companies.parent / "apps").write_text("crm\nerpnext\n")
    rc, out = lab.run()
    assert rc == 1 and "lacks the apps it uses: crm." in out and "  crm: https://example.test/crm.git (develop)" in out
    assert not [c for c in lab.calls() if "bench --site fleet.local migrate" in c]


def test_mail_and_tasks_that_waited_in_the_export_do_not_start_here(lab):
    lab.run()
    assert [c for c in lab.calls() if c.startswith("mysql") and "tabEmail Queue" in c and "Not Sent" in c]
    assert [c for c in lab.calls() if c.startswith("sudo -u postgres psql") and "update task set status = 'stopped'" in c]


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
