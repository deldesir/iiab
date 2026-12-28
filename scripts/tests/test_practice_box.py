"""A practice box kept in a VM, stopped between rehearsals: its record, the monitors, the nightly
renewal and reboot pass over it, and a rehearsal starts it, gives it time, and stops it on every way out."""
import datetime as dt
import json
import subprocess
import sys
import types

import pytest

from fleet_tool import cli, config, transport
from test_fleet_editions import THIS, _catalog_with_rows, _edition, _no_sleep, _practice, _probe_with, _vm, _vm_elsewhere
from test_fleet_tool import _script_bench_run, lease_key  # noqa: F401  (fixture)


def test_onboard_with_vm_and_the_default_owner_does_not_leave_an_unloadable_inventory(scratch, fake, bench_less):
    fake.hosts["vm.example.test"] = {"run": {}, "http": {}}
    with pytest.raises(SystemExit):
        # --owner defaults to customer: an easy slip
        cli.main(["onboard", "--host", "vm.example.test", "--business", "Practice", "--alias", "practice", "--vm", "practice"])
    config.load_inventory()          # every later fleet command (the nightly check included) starts here


def test_an_interrupt_while_waiting_for_the_started_vm_stops_it_again(scratch, fake, bench_less, monkeypatch):
    _no_sleep(monkeypatch)
    _edition(scratch)
    _practice(scratch)
    seen, now = _vm(fake, monkeypatch, "Stopped")
    real = fake.run_on

    def run_on(box, cmd, timeout=120):
        if cmd == "true":
            raise KeyboardInterrupt
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    assert now["state"] == "Stopped", [a for a in seen if a[0] == "multipass"]


def test_an_interrupt_during_the_box_side_run_does_not_stop_the_vm_under_it(scratch, fake, bench_less, monkeypatch):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    seen, now = _vm(fake, monkeypatch, "Stopped")
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)
    run["true"] = (0, "")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    real = fake.run_on
    state = {"started": False}

    def run_on(box, cmd, timeout=120):
        if "systemd-run" in cmd:
            state["started"] = True
        if "tail -n +5" in cmd and state["started"]:
            raise KeyboardInterrupt                      # the operator's Ctrl-C while the box's run goes on
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    assert state["started"]
    stops = [a for a in seen if a[:2] == ["multipass", "stop"]]
    assert not stops, "multipass stop sent while edition-run.sh was still running on the box under systemd-run"


def test_a_running_answering_practice_box_is_not_refused_when_its_host_cannot_be_asked(scratch, fake, bench_less, monkeypatch, capsys):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    owner: customer\n    platform: iiab\n",
                                       "    owner: self\n    platform: iiab\n    vm: {name: demo-school, host: winhost}\n"))
    _vm_elsewhere(fake, monkeypatch, "Running", host_up=False)          # the host's sshd does not answer; the VM is on the tailnet itself
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = _probe_with(iiab_commit="0" * 40)               # the box answers its probe
    run["true"] = (0, "")
    run["fleet-edition.hold 2>/dev/null"] = (0, "0123456789ab\n")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    try:
        rc = cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"])
    except SystemExit as e:
        pytest.fail(f"refused although the box answers: {e}")
    assert rc == 0


def test_the_nightly_renewal_does_not_report_a_practice_box_that_is_off_as_not_renewed(lease_key, scratch, fake, bench_less, monkeypatch):  # noqa: F811
    lease = lease_key
    _practice(scratch)
    _vm(fake, monkeypatch, "Stopped")
    yml = scratch / "fleet.yml"
    yml.write_text(yml.read_text() + "auto_renew: true\n")
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-004")
    today = lease.today_for(box)
    lease.stored_path("box-004").parent.mkdir(parents=True, exist_ok=True)
    lease.stored_path("box-004").write_text(json.dumps(lease.sign({"v": 1, "box": "box-004", "issued": (today - dt.timedelta(days=12)).isoformat(),
                                                                    "expires": (today + dt.timedelta(days=18)).isoformat(), "grace_days": 14, "ladder": False})))
    fake.hosts["school.example.test"]["run"]["targets="] = (255, "ssh: connect to host school.example.test port 22: No route to host")
    real_scp = fake.scp_to

    def scp_to(b, src, dest, mode="0755"):
        if b["id"] == "box-004":                                         # what scp does to a stopped VM
            raise subprocess.CalledProcessError(1, ["scp"])
        return real_scp(b, src, dest, mode)
    monkeypatch.setattr(fake, "scp_to", scp_to)
    assert cli.main(["check", "--all", "--no-push"]) == 0
    digest = (scratch / "state" / "latest-digest.txt").read_text()
    assert "box-004 school: NOT renewed" not in digest, [ln for ln in digest.splitlines() if "lease" in ln]


def test_the_seed_prunes_the_monitors_of_a_box_that_became_a_practice_box(scratch, fake, bench_less, monkeypatch, tmp_path, capsys):
    import importlib.machinery
    import importlib.util
    calls = []

    class Client:
        def __init__(self, **kw):
            self.connected = False
            self.handlers = {}

        def on(self, ev):
            def deco(fn):
                self.handlers[ev] = fn
                return fn
            return deco

        def connect(self, *a, **kw):
            self.connected = True

        def disconnect(self):
            self.connected = False

        def call(self, ev, data=None, timeout=None):
            calls.append((ev, data))
            if ev == "needSetup":
                return False
            if ev == "login":
                self.handlers["monitorList"]({"1": {"id": 1, "name": "box-004 school home", "url": "https://school.example.test/"},
                                              "2": {"id": 2, "name": "box-004 school library", "url": "https://school.example.test/kiwix/"}})
                return {"ok": True}
            if ev == "getSettings":
                return {"data": {}}
            return {"ok": True, "monitorID": 9}

    monkeypatch.setitem(sys.modules, "socketio", types.SimpleNamespace(Client=Client))
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **kw: types.SimpleNamespace(json=lambda: {"type": "dashboard"}))
    monkeypatch.setattr("time.sleep", lambda s: None)
    catalog = scratch / "catalog.yml"
    catalog.write_text(catalog.read_text().replace("      - {path: /kiwix/, expect: 200}", "      - {path: /kiwix/, expect: 200, monitor: {name: library}}"))
    _practice(scratch)                                                  # vm: added to the record of a box seeded before
    conf = tmp_path / "fleet.conf"
    conf.write_text("KUMA_URL=http://kuma.test\nKUMA_ADMIN_PASSWORD=x\nKUMA_PUSH_TOKEN=" + "a" * 32 + "\n")
    loader = importlib.machinery.SourceFileLoader("kuma_seed", str(config.SCRIPTS / "fleet-kuma-seed"))
    spec = importlib.util.spec_from_loader("kuma_seed", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod.INVENTORY = scratch / "fleet.yml"
    mod.CATALOG = scratch / "catalog.yml"
    monkeypatch.setattr(sys, "argv", ["fleet-kuma-seed", "--conf", str(conf), "--no-notification", "--prune", "--no-push-monitors"])
    assert mod.main() == 0
    out = capsys.readouterr().out
    deleted = [d for ev, d in calls if ev == "deleteMonitor"]
    assert sorted(deleted) == [1, 2], "the practice box's old monitors are left in place:\n" + out


def test_reboot_all_passes_over_a_practice_box_that_is_off(scratch, fake, bench_less, monkeypatch, capsys):
    from fleet_tool import upgrade
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    _practice(scratch)
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    canary_rank: 4\n", "    canary_rank: 2\n"))     # rank 2, id box-004: after box-002, before box-003
    _vm(fake, monkeypatch, "Stopped")
    for h in ("shop.example.test", "hotel-tailnet.example.test"):
        fake.hosts[h]["run"].update({"flock -n": (0, "lock-free"), "systemctl reboot": (0, "")})
    fake.hosts["school.example.test"]["run"]["targets="] = (255, "ssh: connect to host: No route to host")
    fake.hosts["school.example.test"]["run"]["flock -n"] = (255, "ssh: connect to host: No route to host")
    fake.hosts["hotel-tailnet.example.test"]["http"]["http://hotel-tailnet.example.test/erp/api/method/ping"] = "200"
    rc = cli.main(["reboot", "--all", "--now"])
    out = capsys.readouterr().out
    assert "== box-003: rebooting" in out and rc == 0, out


def test_every_multipass_call_is_bounded_in_time(scratch, monkeypatch):
    from fleet_tool import vm
    seen = []

    def run(argv, **kw):
        seen.append(list(argv))
        return types.SimpleNamespace(returncode=0, stdout=json.dumps({"info": {"demo-school": {"state": "Stopped"}}}), stderr="")
    monkeypatch.delenv("FLEET_NO_NETWORK", raising=False)
    monkeypatch.setattr(transport, "backend", transport.Real())
    monkeypatch.setattr(transport.subprocess, "run", run)
    assert vm.vm_state({"vm": {"name": "demo-school", "host": "winhost"}}) == "Stopped"
    vm.vm_power({"vm": "demo-school"}, True)
    assert [a[:2] for a in seen] == [["timeout", "60"], ["timeout", "300"]], seen


def test_a_rehearsal_lets_a_freshly_started_box_settle_before_its_first_check(scratch, fake, bench_less, monkeypatch):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    _vm(fake, monkeypatch, "Stopped")
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    booting = (0, _probe_with(iiab_commit="0" * 40)[1].replace("units=active", "units=activating").replace("uptime_s=900000", "uptime_s=20"))
    settled = _probe_with(iiab_commit="0" * 40)
    probes = iter([booting] + [settled] * 50)
    run["true"] = (0, "")
    run["fleet-edition.hold 2>/dev/null"] = (0, "0123456789ab\n")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    real = fake.run_on

    def run_on(box, cmd, timeout=120):
        if "targets=" in cmd and box["id"] == "box-004":
            return next(probes)
        return real(box, cmd, timeout)
    monkeypatch.setattr(fake, "run_on", run_on)
    try:
        assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 0
    except SystemExit as e:
        pytest.fail(f"refused on the first reading after boot: {e}")


def test_a_practice_box_whose_lease_ran_out_while_it_was_off_can_still_rehearse(scratch, fake, bench_less, monkeypatch):
    _no_sleep(monkeypatch)
    _catalog_with_rows(scratch)
    _edition(scratch)
    _practice(scratch)
    _vm(fake, monkeypatch, "Stopped")
    gone = (dt.date.today() - dt.timedelta(days=3)).isoformat()
    run = fake.hosts["school.example.test"]["run"]
    run["for p in"] = (0, "/library/zims/library.xml present 10\n/library/zims present 99")
    run["targets="] = (0, _probe_with(iiab_commit="0" * 40)[1].replace("\nlease=\n", f"\nlease=restricted {gone} - ok\n"))
    run["true"] = (0, "")
    run["fleet-edition.hold 2>/dev/null"] = (0, "0123456789ab\n")
    _script_bench_run(fake, "school.example.test", "edition-run", "EDITION-OK: moved")
    try:
        assert cli.main(["edition", "rehearse", THIS, "--on", "box-004", "--now"]) == 0
    except SystemExit as e:
        pytest.fail(f"refused: {e}")


def test_a_terminated_rehearsal_stops_the_vm_it_started(tmp_path):
    marker = tmp_path / "stopped"
    script = tmp_path / "run.py"
    script.write_text(f"""
import os, signal, sys, time
sys.path.insert(0, {str(config.SCRIPTS)!r})
os.environ["FLEET_NO_NETWORK"] = "1"
from fleet_tool import editions
editions.read_edition = lambda eid: {{}}
editions.select_boxes = lambda inv, ids, all_: [{{"id": "box-004", "platform": "iiab", "mode": "pull", "owner": "self", "vm": "demo-school"}}]
editions.in_window = lambda b: True
editions._start_practice_box = lambda box, power: power.update(started=True)
editions._stop_practice_box = lambda box, power, may_stop=True: open({str(marker)!r}, "w").write("stopped")
def _rehearse(a, inv, m, box, power):
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(5)
editions._rehearse = _rehearse
import types
editions.rehearse(types.SimpleNamespace(id="x", on="box-004", now=True), {{}})
""")
    subprocess.run([sys.executable, str(script)], timeout=30)
    assert marker.exists(), "the VM started by the rehearsal was not stopped on SIGTERM"
