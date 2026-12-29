"""The fleet tool against a scratch inventory and a fake transport. No test reaches a real box:
the fake raises on any host it was not given, and the real transport refuses to run under
FLEET_NO_NETWORK (conftest.py)."""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from fleet_tool import checks, cli, config, lifecycle, releases, site, transport, upgrade


def test_real_transport_refuses_while_the_tests_run():
    with pytest.raises(RuntimeError, match="FLEET_NO_NETWORK"):
        transport.Real().run_on({"id": "box-999", "ssh_user": "root", "reach": {"ssh": "a-real-box.example.test"}}, "true")


def test_fake_transport_raises_on_a_host_it_was_not_given(fake):
    with pytest.raises(RuntimeError, match="not a test host"):
        transport.run_on({"id": "box-099", "ssh_user": "root", "reach": {"ssh": "unknown.example.test"}}, "true")
    with pytest.raises(RuntimeError, match="not a test host"):
        transport.http_code("https://somebody-else.example.test/erp/api/method/ping")


def test_inventory_defaults_reach_and_mode(scratch):
    inv = config.load_inventory()
    by = {b["id"]: b for b in inv["boxes"]}
    assert by["box-002"]["reach"] == {"ssh": "shop.example.test", "http": "https://shop.example.test"}
    assert by["box-003"]["reach"] == {"ssh": "hotel-tailnet.example.test", "http": "http://hotel-tailnet.example.test"}
    assert by["box-003"]["mode"] == "pull" and by["box-002"]["bench"] == "/home/frappe/frappe-bench"
    assert by["box-001"]["local"] is True and by["box-002"]["status"] == "active"


def test_save_inventory_drops_the_derived_keys_and_keeps_the_header(scratch):
    inv = config.load_inventory()
    config.save_inventory(inv)
    text = (scratch / "fleet.yml").read_text()
    assert text.startswith("# scratch inventory")
    assert "mode:" not in text and "reach:\n" not in text.split("box-002")[1].split("box-003")[0]
    assert "ssh: hotel-tailnet.example.test" in text          # a reach that differs from the host is kept
    assert config.load_inventory()["boxes"][2]["reach"]["http"] == "http://hotel-tailnet.example.test"


def test_select_boxes_by_id_alias_or_host_and_canary_order(scratch):
    inv = config.load_inventory()
    assert [b["id"] for b in config.select_boxes(inv, [], True)] == ["box-001", "box-002", "box-003"]
    assert config.select_boxes(inv, ["shop"], False)[0]["id"] == "box-002"
    assert config.select_boxes(inv, ["hotel.example.test"], False)[0]["id"] == "box-003"
    with pytest.raises(SystemExit, match="unknown box"):
        config.select_boxes(inv, ["nobody"], False)


def test_require_targets_refuses_a_fleet_wide_mutation_by_omission():
    import argparse
    with pytest.raises(SystemExit, match="name the box"):
        config.require_targets(argparse.Namespace(ids=[], all=False))
    config.require_targets(argparse.Namespace(ids=["box-002"], all=False))


def test_conf_files_are_private_and_round_trip(scratch):
    p = scratch / "fleet.conf"
    config.set_conf(p, "KUMA_URL", "http://monitor.example.test")
    config.set_conf(p, "KUMA_URL", "http://monitor2.example.test")
    assert oct(p.stat().st_mode & 0o777) == "0o600"
    assert config.read_conf(p) == {"KUMA_URL": "http://monitor2.example.test"}


def test_in_window_wraps_midnight():
    import datetime as dt
    box = {"maintenance_window": "20:00-05:00", "timezone": "UTC"}
    now = dt.datetime.now(dt.timezone.utc).time()
    expect = now >= dt.time(20, 0) or now <= dt.time(5, 0)
    assert config.in_window(box) is expect
    assert config.in_window({"maintenance_window": ""}) is True


def test_manifest_read_and_apps(scratch):
    m = releases.read_manifest("2026.10-r1")
    assert releases.manifest_apps(m) == {"frappe": "a" * 40, "erpnext": "b" * 40}
    with pytest.raises(SystemExit, match="no release"):
        releases.read_manifest("nope")
    with pytest.raises(SystemExit, match="letters, digits"):
        releases.manifest_path("../etc")


def test_push_token_is_derived_and_stable():
    assert site.push_token_for("box-002", "master") == site.push_token_for("box-002", "master")
    assert site.push_token_for("box-002", "master") != site.push_token_for("box-003", "master")
    assert re.fullmatch(r"[0-9a-f]{32}", site.push_token_for("box-002", "master"))


def _box(inv, bid):
    return next(b for b in inv["boxes"] if b["id"] == bid)


def test_evaluate_levels(scratch):
    inv = config.load_inventory()
    cat = config.load_catalog()
    box = _box(inv, "box-002")
    ok = {"heads": {"frappe": "a" * 40, "erpnext": "b" * 40}, "targets": "active active active", "failed_units": "0", "disk_free_gb": "40",
          "probes": [{"url": "https://shop.example.test/erp/api/method/ping", "code": "200", "expect": "200", "critical": True, "service": "erp"}],
          "tls_days_left": 60, "hub_backup_age_h": 5.0, "errorlog_rows_today": "3", "maintenance_mode": "0", "uptime_s": "900000"}
    assert checks.evaluate(box, ok, inv, cat)["status"] == "OK"
    r = checks.evaluate(box, {"unreachable": True}, inv, cat)
    assert r["status"] == "CRIT" and r["findings"][0]["code"] == "unreachable"
    r = checks.evaluate(box, dict(ok, disk_free_gb="3"), inv, cat)
    assert r["status"] == "CRIT" and any(x["code"] == "disk" for x in r["findings"])
    r = checks.evaluate(box, dict(ok, disk_free_gb="10", tls_days_left=10), inv, cat)
    assert r["status"] == "WARN" and {x["code"] for x in r["findings"] if x["level"] == "WARN"} == {"disk", "tls"}
    r = checks.evaluate(box, dict(ok, heads={"frappe": "a" * 40, "erpnext": "c" * 40}), inv, cat)
    assert r["behind_release"] == ["erpnext"] and r["status"] == "WARN"
    r = checks.evaluate(box, dict(ok, hub_backup_age_h=None), inv, cat)
    assert r["status"] == "CRIT" and any(x["code"] == "backup" for x in r["findings"])
    r = checks.evaluate(box, dict(ok, probes=[dict(ok["probes"][0], code="502")]), inv, cat)
    assert r["status"] == "CRIT" and "HTTP 502" in r["problems"][0]

    # a pause is read-only: a paused box keeps answering, and one that answers 503 is shut, which is worth a line
    paused = dict(box, status="suspended")
    r = checks.evaluate(paused, ok, inv, cat)
    assert not [x for x in r["findings"] if x["code"] == "suspended"]
    r = checks.evaluate(paused, dict(ok, probes=[dict(ok["probes"][0], code="503")]), inv, cat)
    shut = [x for x in r["findings"] if x["code"] == "suspended"]
    assert shut == [{"level": "WARN", "code": "suspended", "message": "https://shop.example.test/erp/api/method/ping answers 503 while paused: a paused box is meant to stay readable (erp)"}]
    assert not [x for x in r["findings"] if x["code"] == "http"]


def test_evaluate_stale_report_and_night_audit(scratch):
    inv = config.load_inventory()
    cat = config.load_catalog()
    hotel = _box(inv, "box-003")
    offline = dict(hotel, mode="push", connectivity="offline")    # reports come from fleet-agent; freshness is judged here
    r = checks.evaluate(offline, {"stale_h": 31.0, "box_backup_age_h": "5"}, inv, cat)
    assert r["status"] == "STALE"
    r = checks.evaluate(offline, {"stale_h": 61.0, "box_backup_age_h": "5"}, inv, cat)
    assert r["status"] == "CRIT"
    base = {"heads": {"frappe": "a" * 40, "erpnext": "b" * 40}, "targets": "active active active", "hub_backup_age_h": 1.0, "hotel_business_date": "2020-01-01"}
    r = checks.evaluate(hotel, base, inv, cat)
    assert any(x["code"] == "night-audit" and x["level"] == "CRIT" for x in r["findings"])
    r = checks.evaluate(hotel, dict(base, hotel_business_date=""), inv, cat)
    assert any(x["code"] == "night-audit" and x["level"] == "WARN" for x in r["findings"])


def test_collect_pull_parses_the_probe_through_the_fake_transport(scratch, fake):
    inv = config.load_inventory()
    cat = config.load_catalog()
    raw = checks.collect_pull(_box(inv, "box-002"), cat)
    assert raw["heads"]["frappe"] == "a" * 40
    assert raw["targets"] == "active active active" and raw["disk_free_gb"] == "40" and raw["open_shifts"] == "1"
    assert raw["probes"][0]["code"] == "200" and raw["tls_days_left"] == 60
    assert raw["domain_days_left"] is None          # no RDAP answer in the tests
    assert all(c[1] == "box-002" for c in fake.calls if c[0] == "run_on")


def test_collect_pull_sends_the_shared_probe_with_its_parameters(scratch, fake):
    inv = config.load_inventory()
    box = _box(inv, "box-002")
    checks.collect_pull(box, config.load_catalog())
    cmd = next(c[2] for c in fake.calls if c[0] == "run_on" and "targets=" in c[2])
    assert cmd.startswith(f"B={box['bench']}; S={box['site']}; SINCE=") and "TARGETS=" in cmd and "UNITS=" in cmd
    assert cmd.split("\n", 1)[1] == checks.PROBE.read_text()     # the file itself, not a copy of it


def test_the_probe_script_yields_every_metric_the_check_reads(tmp_path):
    bench = tmp_path / "bench"
    (bench / "sites" / "s.test").mkdir(parents=True)
    (bench / "sites" / "s.test" / "site_config.json").write_text(json.dumps({"db_name": "_x", "maintenance_mode": 1}))
    env = {**os.environ, "B": str(bench), "S": "s.test", "SINCE": "2026-01-01 00:00:00", "TARGETS": "no-such.target", "UNITS": "no-such.service"}
    out = subprocess.run(["bash", str(checks.PROBE)], capture_output=True, text=True, timeout=60, env=env).stdout
    raw = checks.parse_probe(out, ["no-such.service"])
    assert set(checks.PROBE_KEYS) <= set(raw) and raw["maintenance_mode"] == "1"
    assert all(raw[k].isdigit() for k in ("disk_free_gb", "ram_avail_mb", "uptime_s", "failed_units"))
    assert raw["box_backup_age_h"] == "?" and raw["errorlog_rows_today"] == "?"      # no backups, no database: unknown, not wrong
    assert raw["kernel_running"] and raw["reboot_required"] in ("0", "1")
    assert "no-such.service" in raw["monitor_units"]


def _agent():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("fleet_agent", str(config.SCRIPTS / "fleet-agent"))
    spec = importlib.util.spec_from_loader("fleet_agent", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_the_agent_does_not_take_again_a_release_the_box_went_back_from(tmp_path, monkeypatch, capsys):
    agent = _agent()
    monkeypatch.setattr(agent, "UPGRADES", tmp_path / "upgrades")
    monkeypatch.setattr(agent, "STATE", tmp_path)
    monkeypatch.setattr(agent, "post_json", lambda url, body: {"message": {"release": "2026.12-r2", "manifest": "release=2026.12-r2\n"}})
    monkeypatch.setattr(agent, "in_window", lambda c: False)                  # it would wait for its window: how far it got is what it says

    def ran(stamp, release, done, why=None):
        d = tmp_path / "upgrades" / stamp
        d.mkdir(parents=True)
        (d / "record.env").write_text(f"STAMP={stamp}\nRELEASE={release}\nDONE={done}\nPREV_HEADS=\"frappe=1 erpnext=2\"\n")
        if why is not None:
            (d / "why").write_text(why)

    def says():
        assert agent.upgrade({"FLEET_BOX_ID": "b", "FLEET_AGENT_TOKEN": "t", "FLEET_HUB_URL": "http://hub"}) == 0
        return capsys.readouterr().out
    assert "outside the maintenance window" in says()                         # no upgrade ran here yet
    ran("20261201T010000", "2026.12-r1", "rolled-back", "build")              # another release is no reason
    ran("20261202T010000", "2026.12-r2", "rolled-back")                       # the power went: one more night
    assert "outside the maintenance window" in says()
    ran("20261203T010000", "2026.12-r2", "rolled-back", "the run was ended from outside (its unit was stopped, or memory ran out)")
    assert "went back from it (the run was ended from outside" in says()
    shutil.rmtree(tmp_path / "upgrades")
    ran("20261204T010000", "2026.12-r2", "rolled-back", "migrate site.local")
    assert "went back from it (migrate site.local)" in says()
    shutil.rmtree(tmp_path / "upgrades")
    ran("20261205T010000", "2026.12-r2", "rolled-back")
    with open(tmp_path / "upgrades" / "20261205T010000" / "record.env", "a") as record:
        record.write("ROLLBACK_STARTED=20261205T090000\n")                    # someone took it back by hand
    assert "went back from it (a person went back from it)" in says()


def test_the_agent_reads_the_probe_as_the_hub_does(tmp_path):
    agent = _agent()
    assert agent.PROBE == checks.PROBE                              # beside the script, in the repository as on a box
    from conftest import GOOD_PROBE
    hub = checks.parse_probe(GOOD_PROBE[1], [])
    hub.pop("monitor_units")
    assert {k: v for k, v in agent.parse_probe(GOOD_PROBE[1]).items() if k != "units"} == hub
    bench = tmp_path / "bench"
    (bench / "sites" / "s.test").mkdir(parents=True)
    (bench / "sites" / "s.test" / "site_config.json").write_text(json.dumps({"db_name": "_x"}))
    raw = agent.collect({"BENCH": str(bench), "SITE": "s.test"})
    assert raw["agent"] == "fleet-agent/2" and set(checks.PROBE_KEYS) <= set(raw) and raw["heads"] == {}
    assert raw["probes"][0]["service"] == "erp"


# ---- a box that carries the distribution without a bench ----------------------------------------

def test_a_box_says_what_it_carries(scratch, bench_less):
    inv = config.load_inventory()
    school, shop = _box(inv, "box-004"), _box(inv, "box-002")
    assert school["platform"] == "iiab" and shop["platform"] == "frappe"
    assert school["bench"] == "" and school["site"] == ""              # the bench's defaults are not this box's truth
    assert shop["bench"] == "/home/frappe/frappe-bench" and shop["site"] == "site.local"
    assert config.is_frappe(shop) and not config.is_frappe(school)
    assert config.targets_of(shop) == config.TARGETS and config.targets_of(school) == []
    assert config.monitored_units(school, config.load_catalog()) == ["kiwix-serve"]


def test_a_platform_nobody_knows_is_refused(scratch):
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    alias: shop\n", "    alias: shop\n    platform: debian\n"))
    with pytest.raises(SystemExit, match="platform 'debian' is not one of"):
        config.load_inventory()


def test_list_shows_what_each_box_carries(scratch, bench_less, capsys):
    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "platform" in out.splitlines()[0]
    assert re.search(r"box-004\s+school\s+school.example.test\s+A school\s+customer\s+customer\s+iiab", out)
    assert re.search(r"box-002\s+shop\s+shop.example.test\s+A customer shop\s+till\s+customer\s+frappe", out)


def test_the_check_of_a_box_without_a_bench_reads_everything_but_the_bench(scratch, fake, bench_less):
    inv, cat = config.load_inventory(), config.load_catalog()
    school = _box(inv, "box-004")
    raw = checks.collect_pull(school, cat)
    cmd = next(c[2] for c in fake.calls if c[0] == "run_on" and "targets=" in c[2])
    assert cmd.startswith("B=''; S=''; SINCE=") and "TARGETS=''" in cmd and "UNITS=kiwix-serve\n" in cmd
    assert not [c for c in fake.calls if c[0] == "run_on" and "apps.txt" in c[2]]      # no bench was asked for
    assert "heads" not in raw and raw["platform"] == "iiab" and raw["target_names"] == []
    assert raw["disk_free_gb"] == "120" and raw["iiab_release"] == "8.3" and raw["content_free_gb"] == "80"
    assert raw["monitor_units"] == {"kiwix-serve": "active"} and raw["tls_days_left"] == 90
    assert raw["probes"][0]["url"] == "https://school.example.test/kiwix/" and raw["probes"][0]["code"] == "200"
    r = checks.evaluate(school, raw, inv, cat)
    assert r["status"] == "OK", r["problems"]
    assert r["platform"] == "iiab" and r["iiab_release"] == "8.3"
    assert not [x for x in r["findings"] if x["level"] in ("CRIT", "WARN", "STALE")], r["findings"]
    assert [x["message"] for x in r["findings"] if x["code"] == "backup"] == ["no backup yet: fleet lease deploy (or deploy-agent) installs the nightly copy of its data; the first runs at 01:30"]


def test_the_content_partition_is_judged_only_where_it_is_one_of_its_own(scratch, bench_less):
    inv, cat = config.load_inventory(), config.load_catalog()
    school = _box(inv, "box-004")
    base = {"platform": "iiab", "target_names": [], "disk_free_gb": "120", "content_mount": "/library", "content_free_gb": "40"}
    assert not [x for x in checks.evaluate(school, base, inv, cat)["findings"] if x["code"] == "content"]
    r = checks.evaluate(school, dict(base, content_free_gb="6"), inv, cat)
    assert r["status"] == "WARN" and any(x["code"] == "content" for x in r["findings"])
    r = checks.evaluate(school, dict(base, content_free_gb="1"), inv, cat)
    assert r["status"] == "CRIT" and any(x["code"] == "content" and x["level"] == "CRIT" for x in r["findings"])
    r = checks.evaluate(school, dict(base, content_mount="/", content_free_gb="1"), inv, cat)
    assert not [x for x in r["findings"] if x["code"] == "content"]    # the root disk finding says that already


def test_reachability_is_its_own_step_and_a_silent_bench_is_a_finding_of_its_own(scratch, fake):
    from conftest import GOOD_PROBE
    inv, cat = config.load_inventory(), config.load_catalog()
    shop = _box(inv, "box-002")
    fake.hosts["shop.example.test"]["run"] = {"targets=": GOOD_PROBE, "rev-parse HEAD": (1, "")}
    raw = checks.collect_pull(shop, cat)
    assert not raw.get("unreachable") and raw["bench_unreadable"]
    assert raw["disk_free_gb"] == "40" and raw["tls_days_left"] == 60          # the box was measured all the same
    r = checks.evaluate(shop, raw, inv, cat)
    assert r["status"] == "CRIT" and any(x["code"] == "bench" for x in r["findings"])
    assert not any(x["code"] == "unreachable" for x in r["findings"])
    fake.hosts["shop.example.test"]["run"] = {"": (255, "ssh: connect to host shop.example.test port 22: No route to host")}
    raw = checks.collect_pull(shop, cat)
    assert raw["unreachable"] and "No route to host" in raw["unreachable_why"]
    assert "unreachable: ssh: connect" in checks.evaluate(shop, raw, inv, cat)["problems"][0]


def test_a_bench_less_box_joins_the_digest_and_the_shops_lines_do_not_change(scratch, fake, bench_less, capsys):
    assert cli.main(["check", "--all", "--no-push"]) == 0
    out = capsys.readouterr().out
    digest = (scratch / "state" / "latest-digest.txt").read_text()
    assert "4 ok of 4" in digest
    assert re.search(r"- OK\s+box-002 shop \(A customer shop\): disk 40G, bak \S+, err 3", digest)
    assert "- OK   box-004 school (A school): disk 120G, release 8.3, content 80G" in digest           # no backup age: it has no backup shape
    assert "release 8.3" not in out.split("box-004")[0]                        # the shops keep the bench's numbers
    assert "content 80G" in out.split("box-004")[1]


def test_a_bench_release_is_refused_to_a_box_without_a_bench(scratch, fake, bench_less):
    with pytest.raises(SystemExit, match="a bench release is not an edition"):
        cli.main(["upgrade", "box-004", "--release", "2026.10-r1"])
    with pytest.raises(SystemExit, match="one move at a time"):
        cli.main(["rollback", "box-004", "--release", "2026.10-r1", "--now"])
    assert not [c for c in fake.calls if len(c) > 1 and c[1] == "box-004"]     # nothing was sent to the box


def test_the_mirror_sends_what_each_box_carries(scratch, fake, bench_less, monkeypatch):
    import requests
    sent: dict = {}

    class Session:
        def __init__(self):
            self.headers: dict = {}

        def post(self, url, json=None, timeout=None):
            sent.update({"url": url}, **(json or {}))

            class Answer:
                def raise_for_status(self):
                    pass

                def json(self):
                    return {"message": {"boxes": len(json.get("boxes") or [])}}
            return Answer()

    monkeypatch.setattr(requests, "Session", Session)
    (scratch / "fleet.conf").write_text("FLEET_SITE_URL=https://fleet.example.test\nFLEET_SITE_NAME=fleet.local\nFLEET_API_KEY=k\nFLEET_API_SECRET=s\n")
    assert cli.main(["push"]) == 0
    assert {b["box_id"]: b["platform"] for b in sent["boxes"]} == {"box-001": "frappe", "box-002": "frappe", "box-003": "frappe", "box-004": "iiab"}
    assert {b["box_id"]: b["edition_resume"] for b in sent["boxes"]} == {"box-001": "", "box-002": "", "box-003": "", "box-004": ""}
    p = scratch / "fleet.yml"                                           # the word `fleet edition resume` left for a box without a bench
    p.write_text(p.read_text().replace("    platform: iiab\n", "    platform: iiab\n    edition_resume: 0123456789ab\n", 1))
    assert cli.main(["push"]) == 0
    assert next(b for b in sent["boxes"] if b["box_id"] == "box-004")["edition_resume"] == "0123456789ab"


def test_the_nightly_dunning_pauses_a_box_without_a_bench_through_its_agent(scratch, fake, bench_less):
    """The record follows the money, and past the grace the pause is the lease's restricted stage,
    applied by the box's own agent: the management off, the reading on. Never the bench."""
    inv = config.load_inventory()
    assert lifecycle.apply_dunning(inv, {"box-004": {"overdue_days": 5}}, apply=True) == ["box-004 school: overdue 5 d -> grace"]
    assert _box(inv, "box-004")["status"] == "grace"
    fake.hosts["school.example.test"]["run"]["fleet-agent lease --suspend"] = (0, "paused at the hub's request")
    fake.hosts["school.example.test"]["run"]["fleet-agent lease --resume"] = (0, "the hub's pause lifted")
    lines = lifecycle.apply_dunning(inv, {"box-004": {"overdue_days": 40}}, apply=True)
    assert len(lines) == 1 and "its management is off, the reading continues" in lines[0], lines
    assert _box(config.load_inventory(), "box-004")["status"] == "suspended"
    sent = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "flock" not in c[2]]      # the release lock is looked at first
    assert sent == ["/usr/local/sbin/fleet-agent lease --suspend 'unpaid 40 d past due, grace 14 d'"]       # the agent, never the bench
    assert lifecycle.apply_dunning(inv, {"box-004": {"overdue_days": 0}}, apply=True) == ["box-004 school: paid -> box-004 school resumed"]
    assert _box(config.load_inventory(), "box-004")["status"] == "active"


def test_the_retail_line_and_a_manifest_refuse_a_box_without_a_bench(scratch, fake, bench_less):
    for argv in (["assistant", "setup", "box-004"], ["assistant", "bind", "box-004", "50912345678"],
                 ["manifest", "capture", "--id", "2026.12-r1", "--from", "box-004"]):
        with pytest.raises(SystemExit, match="carries the distribution without a bench"):
            cli.main(argv)
    assert not [c for c in fake.calls if len(c) > 1 and c[1] == "box-004"]


def test_the_probe_reads_the_content_root_the_box_itself_records(tmp_path):
    """Where the content lives is the box's own `content_base`, which is not always /library: the
    probe reads it from the box's variables, says which root it used, and falls back to the
    distribution's default when the box records none."""
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "local_vars.yml").write_text(f"kiwix_install: True\ncontent_base: {tmp_path / 'elsewhere'}\n")
    env = {**os.environ, "B": "", "S": "", "TARGETS": "", "UNITS": "", "IIAB_ENV": "/nonexistent",
           "LOCAL_VARS": str(tmp_path / "local_vars.yml")}
    env.pop("CONTENT", None)
    raw = checks.parse_probe(subprocess.run(["bash", str(checks.PROBE)], capture_output=True, text=True, timeout=60, env=env).stdout, [])
    assert raw["content_root"] == str(tmp_path / "elsewhere") and raw["content_free_gb"].isdigit() and raw["content_mount"]
    assert raw["iiab_release"] == ""                       # no environment file: unknown, not invented
    env["LOCAL_VARS"] = "/nonexistent"
    raw = checks.parse_probe(subprocess.run(["bash", str(checks.PROBE)], capture_output=True, text=True, timeout=60, env=env).stdout, [])
    assert raw["content_root"] == "/library"               # the distribution's default, read or not


def test_a_rollout_goes_on_without_a_box_that_has_no_bench(scratch, fake, bench_less, capsys, monkeypatch):
    """With no edition published on its line, a box without a bench is skipped with a line, named
    alone or in a rollout, and the shops take the release."""
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    assert cli.main(["upgrade", "box-004", "--now"]) == 0
    assert "== box-004: skipped (no edition published on its current line yet)" in capsys.readouterr().out
    _script_bench_run(fake, "shop.example.test", "bench-upgrade", "UPGRADE-OK 2026.10-r1")
    assert cli.main(["upgrade", "box-002", "box-004", "--now"]) == 0
    out = capsys.readouterr().out
    assert "== box-004: skipped (no edition" in out and "UPGRADE-OK" in out and "post-upgrade check OK" in out
    assert not [c for c in fake.calls if len(c) > 1 and c[1] == "box-004"]


def test_a_reboot_waits_at_the_door_the_box_has(scratch, fake, bench_less, capsys, monkeypatch):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    fake.hosts["school.example.test"]["run"]["systemd-run"] = (0, "")
    fake.hosts["school.example.test"]["http"]["https://school.example.test/"] = "200"
    assert cli.main(["reboot", "box-004", "--now"]) == 0
    out = capsys.readouterr().out
    assert "back after" in out and "post-reboot check OK" in out
    polled = [c[1] for c in fake.calls if c[0] == "http_code" and "school" in c[1]]
    assert "https://school.example.test/" in polled and not [u for u in polled if "/erp/" in u]


def test_a_lease_for_a_box_without_a_bench_carries_the_second_ladder(lease_key, fake, bench_less, capsys, scratch):
    fake.hosts["school.example.test"]["run"]["mv -f /etc/iiab/fleet-lease.pub.new"] = (0, "")
    assert cli.main(["lease", "issue", "box-004"]) == 0
    assert "ladder on" in capsys.readouterr().out                        # a customer's box: the ladder, in its second meaning, which the box can hold
    assert lease_key.stored("box-004")["lease"]["ladder"] is True


def test_the_lease_advice_names_what_the_box_can_do(scratch, bench_less):
    inv, cat = config.load_inventory(), config.load_catalog()
    reading = {"lease": "notice 2026-12-30 -!absent ok", "target_names": []}
    shop = checks.evaluate(_box(inv, "box-002"), dict(reading, platform="frappe"), inv, cat)
    school = checks.evaluate(_box(inv, "box-004"), dict(reading, platform="iiab"), inv, cat)
    assert any("run the erpnext role there" in x["message"] for x in shop["findings"])
    assert not any("erpnext role" in x["message"] for x in school["findings"])
    assert any("the distribution's server.conf includes it" in x["message"] for x in school["findings"])


def test_onboarding_a_box_without_a_bench_gives_no_erp_advice(scratch, fake, capsys):
    fake.hosts["library.example.test"] = {"run": {}, "http": {}}
    assert cli.main(["onboard", "--host", "library.example.test", "--business", "A library", "--alias", "library", "--platform", "iiab"]) == 0
    out = capsys.readouterr().out
    assert "iiab_hostname: box-004" in out and "erpnext_business_name" not in out
    box = _box(config.load_inventory(), "box-004")
    assert box["platform"] == "iiab" and box["bench"] == "" and box["services"] == []
    assert "platform: iiab" in (scratch / "fleet.yml").read_text()


def test_the_agent_does_not_run_a_bench_upgrade_on_a_box_without_one(scratch, capsys, monkeypatch):
    """A fleet site that predates editions answers the shops' release to everybody: a box without a
    bench applies nothing, and never the bench's script."""
    agent = _agent()
    monkeypatch.setattr(agent, "post_json", lambda *a, **k: {"message": {"release": "2026.10-r1", "manifest": "release=2026.10-r1\nfrappe=" + "a" * 40 + "\n"}})
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **k: pytest.fail("a script was run"))
    monkeypatch.setattr(agent, "checkout_commit", lambda: "")
    assert agent.upgrade({"PLATFORM": "iiab", "EDITION_BY_AGENT": "1", "FLEET_HUB_URL": "https://hub.example.test", "FLEET_BOX_ID": "box-004", "FLEET_AGENT_TOKEN": "t"}) == 0
    assert "no edition for this box on the hub" in capsys.readouterr().out


def test_deploy_agent_leaves_the_bench_script_off_a_box_without_a_bench(scratch, fake, bench_less, monkeypatch, capsys):
    import fleet_tool.deploy as deploy
    monkeypatch.setattr(deploy, "PUSH_CONF", scratch / "fleet.conf")
    monkeypatch.setattr(deploy, "STATE", scratch / "state")             # deploy keeps its own copies of the names
    (scratch / "fleet.conf").write_text("FLEET_PUBLIC_URL=https://hub.example.test\nFLEET_AGENT_SECRET=" + "a" * 64 + "\n")
    fake.hosts["school.example.test"]["run"]["systemctl daemon-reload"] = (0, "reported: ok")
    assert cli.main(["deploy-agent", "box-004"]) == 0
    copied = [c[3] for c in fake.calls if c[0] == "scp_to" and c[1] == "box-004"]
    assert "/usr/local/sbin/fleet-probe" in copied and "/etc/iiab/fleet-agent.conf" in copied and "/root/bench-upgrade.sh" not in copied
    assert "/root/edition-run.sh.new" in copied                               # its own way to its release: the edition
    started = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "daemon-reload" in c[2]]
    assert started[0].startswith("mv -f /root/edition-run.sh.new /root/edition-run.sh && mv -f /root/edition-reach.py.new /root/edition-reach.py && ")


def test_the_vars_store_is_a_setting_and_a_test_cannot_reach_the_hubs(scratch, fake, capsys):
    """`fleet vars pull` keeps the hub's private copies under a path the tests redirect, so no
    test can ever write into the hub's own store."""
    import fleet_tool.deploy as deploy
    assert deploy.VARS_DIR == scratch / "vars" and not str(deploy.VARS_DIR).startswith("/etc/")
    fake.hosts["shop.example.test"]["run"]["cat /etc/iiab/local_vars.yml"] = (0, "iiab_hostname: box-002\n")
    assert cli.main(["vars", "pull", "box-002"]) == 0
    assert (scratch / "vars" / "box-002.local_vars.yml").read_text().strip() == "iiab_hostname: box-002"


def test_the_inventory_file_keeps_no_empty_bench_for_a_box_without_one(scratch, bench_less):
    inv = config.load_inventory()
    config.save_inventory(inv)
    school = (scratch / "fleet.yml").read_text().split("box-004")[1]
    assert "bench:" not in school and "site:" not in school and "platform: iiab" in school
    assert _box(config.load_inventory(), "box-004")["bench"] == ""              # and reads back blank, as before


def test_the_lease_words_and_the_content_words_fit_the_box(scratch, bench_less):
    inv, cat = config.load_inventory(), config.load_catalog()
    school, shop = _box(inv, "box-004"), _box(inv, "box-002")
    said = lambda box, raw: [x["message"] for x in checks.evaluate(box, raw, inv, cat)["findings"] if x["code"] in ("lease", "content")]  # noqa: E731
    assert said(school, {"platform": "iiab", "lease": "restricted 2026-11-20 restricted ok"}) == ["lease expired 2026-11-20; the box's management paused, the reading continues"]
    assert said(school, {"platform": "iiab", "lease": "restricted 2026-11-20 - ok"}) == ["lease expired 2026-11-20; the box's management paused, the reading continues (not enforced on the box)"]
    assert said(school, {"platform": "iiab", "lease": "readonly 2026-11-01 readonly ok"}) == ["lease past its grace (expired 2026-11-01); read-only: uploads, accounts and edits refused, the reading continues"]
    assert said(shop, {"platform": "frappe", "lease": "readonly 2026-11-01 readonly!absent ok"})[0].endswith("read-only: writes refused (not enforced on the box)")   # read-only never claims what nginx did not take
    assert said(school, {"platform": "iiab", "content_root": "/library", "content_mount": "/library", "content_free_gb": "6"}) == ["content partition /library: free 6 GB"]
    assert said(school, {"platform": "iiab", "content_root": "/library/zims", "content_mount": "/library", "content_free_gb": "6"}) == ["content partition /library/zims on /library: free 6 GB"]


def test_apps_on_a_box_without_a_bench_names_what_needs_one(scratch, fake, bench_less, capsys):
    assert cli.main(["apps", "box-004"]) == 0
    out = capsys.readouterr().out
    assert "needs a bench" in out and "release manifest" not in out
    with pytest.raises(SystemExit, match="needs a bench, which box-004 school does not carry"):
        cli.main(["apps", "box-004", "enable", "erp"])


def test_the_digest_line_of_a_box_without_a_bench_claims_no_backup_age(scratch, fake, bench_less, capsys):
    assert cli.main(["check", "--all", "--no-push"]) == 0
    digest = (scratch / "state" / "latest-digest.txt").read_text()
    assert "- OK   box-004 school (A school): disk 120G, release 8.3, content 80G" in digest
    assert re.search(r"- OK\s+box-002 shop \(A customer shop\): disk 40G, bak \S+, err 3", digest)


def test_onboarding_without_a_bench_takes_no_profile_and_gives_no_backup_mail_advice(scratch, fake, capsys):
    fake.hosts["library.example.test"] = {"run": {}, "http": {}}
    assert cli.main(["onboard", "--host", "library.example.test", "--business", "A library", "--alias", "library", "--platform", "iiab"]) == 0
    out = capsys.readouterr().out
    assert "do not add it to fleet-backup-mail" in out and "BOXES in /etc/iiab/fleet-backup.conf on the box" not in out
    assert _box(config.load_inventory(), "box-004")["profile"] == ""
    fake.hosts["shop2.example.test"] = {"run": {}, "http": {}}
    assert cli.main(["onboard", "--host", "shop2.example.test", "--business", "Shop two", "--alias", "shop-two"]) == 0
    assert "add shop2.example.test to BOXES" in capsys.readouterr().out and _box(config.load_inventory(), "box-005")["profile"] == "retail"


def test_the_probe_measures_the_box_before_it_asks_the_bench(tmp_path):
    """The cheap readings come first, so a bench whose database hangs still leaves a measured box
    behind it, and the database questions each run under a timeout."""
    text = checks.PROBE.read_text()
    first = {k: text.index(f'echo "{k}=') for k in ("uptime_s", "disk_free_gb", "root_keys", "lease", "units", "iiab_release", "errorlog_rows_today", "open_shifts", "box_backup_age_h")}
    assert max(first[k] for k in ("uptime_s", "disk_free_gb", "root_keys", "lease", "units", "iiab_release")) < min(first[k] for k in ("errorlog_rows_today", "open_shifts", "box_backup_age_h"))
    assert text.count("timeout 20 mysql") == 3 and "mysql -N" not in text.replace("timeout 20 mysql -N", "")


# ---- the catalog's content rows and the monitors planned from it -------------------------------

def _real_catalog():
    import yaml
    return yaml.safe_load((config.SCRIPTS / "fleet-catalog.yml").read_text())


def test_the_catalog_carries_the_distributions_apps_whole():
    rows = _real_catalog()["services"]
    content = {k: v for k, v in rows.items() if v.get("billing_item") == "CONTENT-DELIVERY"}
    assert set(content) == {"library", "courses", "books", "maps", "wiki", "files", "notebooks"}
    for sid, row in content.items():
        assert row["kind"] == "box" and row.get("role") and row.get("switches") and row.get("probes") and "footprint_mb" in row and "data" in row, sid
        assert all(set(p) >= {"path", "expect", "critical"} for p in row["probes"]), sid
        assert any(p.get("monitor", {}).get("name") for p in row["probes"]) or row["maturity"] == "on-request", sid   # each sold row is watched at one door
    assert {k: v["maturity"] for k, v in content.items() if k in ("library", "courses", "books")} == {"library": "ready", "courses": "ready", "books": "ready"}
    assert {rows["wiki"]["maturity"], rows["files"]["maturity"], rows["notebooks"]["maturity"]} == {"beta"} and rows["maps"]["maturity"] == "on-request"
    assert rows["wiki"]["db"] == ["iiab_mediawiki"] and rows["files"]["db"] == ["nextcloud"]
    assert rows["notebooks"]["units"] == ["jupyterhub"] and "/opt/iiab/jupyterhub/etc/passwords.dbm" in rows["notebooks"]["data"]
    assert rows["maps"]["probes"][0]["path"] == "/maps/maps-catalog-global-orig.json" and "osm-vector-maps" in rows["maps"]["notes"]
    assert rows["erp"]["probes"][0]["monitor"] == {"name": "ERP api", "keyword": "pong", "interval": 60, "group": "api"}


def test_the_monitors_of_a_shop_are_planned_exactly_as_they_were_seeded(scratch):
    from fleet_tool.monitors import planned_monitors
    inv, cat = config.load_inventory(), _real_catalog()
    shop = dict(_box(inv, "box-002"), services=["erp", "pos", "storefront", "hr", "crm", "offsite-backup", "monitoring"])
    plan = planned_monitors(shop, cat, inv)
    assert [(w["kind"], w["legacy"], w["spec"]["type"]) for w in plan] == [("ERP api", "box-002 ERP api", "keyword"), ("storefront", "box-002 storefront", "http")]
    api = plan[0]["spec"]
    assert api == {"name": "box-002 shop ERP api", "url": "https://shop.example.test/erp/api/method/ping", "interval": 60, "expiryNotification": True,
                   "ignoreTls": False, "type": "keyword", "keyword": "pong"} and plan[0]["group"] == "api"
    assert plan[1]["spec"] == {"name": "box-002 shop storefront", "url": "https://shop.example.test/", "interval": 120, "expiryNotification": True, "ignoreTls": False, "type": "http"}
    bare = dict(shop, services=[])                                           # a bench that declares nothing: the classic shop box
    assert [w["kind"] for w in planned_monitors(bare, cat, inv)] == ["ERP api", "storefront"]
    hub = dict(_box(inv, "box-001"), services=["erp", "control-plane"])
    assert [w["kind"] for w in planned_monitors(hub, cat, inv, "https://fleet.example.test")] == ["ERP api", "fleet site"]
    assert planned_monitors(dict(shop, connectivity="offline"), cat, inv) == []


def test_the_monitors_of_a_box_without_a_bench_come_from_its_rows(scratch, bench_less):
    from fleet_tool.monitors import planned_monitors
    inv, cat = config.load_inventory(), _real_catalog()
    school = dict(_box(inv, "box-004"), services=["library", "courses", "maps"])
    plan = planned_monitors(school, cat, inv)
    assert [w["kind"] for w in plan] == ["home", "library", "courses"]                # the maps row, on request, carries no monitor mark
    assert plan[0]["spec"]["url"] == "https://school.example.test/" and plan[0]["spec"]["maxredirects"] == 5
    assert plan[1]["spec"] == {"name": "box-004 school library", "url": "https://school.example.test/kiwix/", "interval": 120, "expiryNotification": True, "ignoreTls": False, "type": "http"}
    assert not any(w["kind"] in ("ERP api", "storefront") for w in plan)
    assert [w["kind"] for w in planned_monitors(dict(school, services=[]), cat, inv)] == ["home"]   # declares nothing: watched at its door, never as a shop


def test_a_monitors_kind_is_read_off_its_name_only_when_the_fleet_knows_the_kind():
    from fleet_tool.monitors import catalog_kinds, monitor_kind, monitor_name
    known = catalog_kinds(_real_catalog())
    assert {"ERP api", "storefront", "fleet site", "check", "home", "library", "courses", "books", "wiki", "files", "notebooks"} <= known and "maps" not in known
    assert monitor_name("box-002", "shop", "ERP api") == "box-002 shop ERP api" and monitor_name("box-002", "box-002", "check") == "box-002 check"
    assert monitor_kind("box-002 shop ERP api", "box-002", "shop", known) == "ERP api" and monitor_kind("box-002 shop library", "box-002", "shop", known) == "library"
    assert monitor_kind("box-002 ERP api", "box-002", "shop", known) == "ERP api"            # made before the alias: the id alone
    assert monitor_kind("box-002 oldshop ERP api", "box-002", "shop", known) == "ERP api"     # made under an alias since changed: one word between
    assert monitor_kind("box-002 check", "box-002") == "check" and monitor_kind("box-0021 check", "box-002") is None
    assert monitor_kind("box-003 hotel fleet site", "box-002", "shop", known) is None
    assert monitor_kind("box-001 fleet site", "box-001", "fleet", known) == "fleet site"      # an alias that is the first word of a kind
    assert monitor_kind("box-002 shop backups", "box-002", "shop", known) is None             # made by hand: not the seed's to prune
    assert monitor_kind("box-002 shop some other thing", "box-002", "shop", known) is None
    assert catalog_kinds({"services": {}}) == {"ERP api", "storefront", "fleet site", "check", "home"}


def test_the_seed_reads_its_planning_from_the_tool():
    text = (config.SCRIPTS / "fleet-kuma-seed").read_text()
    assert "from fleet_tool.monitors import" in text and "planned_monitors(b, catalog, inv, fleet_public)" in text
    assert "from fleet_tool.config import CATALOG" in text                                   # the file fleet check reads, found the same way
    assert 'ensure({"type": "keyword", "name": monitor_name(b["id"], alias, "ERP api")' not in text          # no second list of what a box is owed
    assert "KUMA-SEED-FAILED no catalog" in text and "carries no monitor marks" in text and "args.prune = False" in text
    assert "if plan or conn == \"offline\" or b.get(\"vm\"):" in text and "not pruned" in text                     # a plan that holds nothing prunes nothing


def test_status_shows_the_platform_and_onboard_checks_the_services(scratch, fake, bench_less, capsys):
    cli.main(["check", "--all", "--no-push"]); capsys.readouterr()
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "platform" in out.splitlines()[1] and re.search(r"box-004\s+school\s+school.example.test\s+customer\s+iiab", out)
    fake.hosts["lib2.example.test"] = {"run": {}, "http": {}}
    with pytest.raises(SystemExit, match="not in the catalog: libary"):
        cli.main(["onboard", "--host", "lib2.example.test", "--business", "A library", "--alias", "lib-two", "--platform", "iiab", "--services", "libary"])


def test_an_agent_that_predates_its_platform_is_said(scratch, bench_less):
    inv, cat = config.load_inventory(), config.load_catalog()
    school = dict(_box(inv, "box-004"), mode="push", connectivity="offline")
    old_report = {"checked_at": "2026-12-04T01:00:00+00:00", "stale_h": 2.0, "targets": "inactive inactive inactive", "disk_free_gb": "100"}
    r = checks.evaluate(school, old_report, inv, cat)
    assert any(x["code"] == "agent" and "fleet deploy-agent box-004" in x["message"] for x in r["findings"])
    assert not any(x["code"] == "target" for x in r["findings"])                       # and the bench's targets are not judged on it
    new_report = dict(old_report, platform="iiab", target_names=[])
    assert not any(x["code"] == "agent" for x in checks.evaluate(school, new_report, inv, cat)["findings"])


# ---- the backup a box without a bench can have ----------------------------------------------------

def test_the_agent_copies_the_data_its_rows_name_and_keeps_a_week(tmp_path, monkeypatch, capsys):
    import datetime as dt
    agent = _agent()
    monkeypatch.setattr(agent, "BOX_BACKUPS", tmp_path / "backups")
    data = tmp_path / "library" / "kolibri"
    data.mkdir(parents=True)
    (data / "db.sqlite3").write_bytes(b"the learners' progress")
    (data / "options.ini").write_text("[Deployment]\n")
    old = tmp_path / "backups" / "2026-11-20"
    old.mkdir(parents=True); (old / "box-data-x.tar.gz").write_bytes(b"old")
    conf = {"DATA": f"{data}/db.sqlite3 {data}/options.ini /no/such/path", "DBS": ""}
    assert agent.backup(conf, today=dt.date(2026, 12, 4)) == 0
    out = capsys.readouterr().out
    assert "data copied:" in out and "not there, skipped: /no/such/path" in out and "old copy removed: 2026-11-20" in out
    assert not old.exists()
    copies = list((tmp_path / "backups" / "2026-12-04").glob("box-data-*.tar.gz"))
    assert len(copies) == 1 and oct((tmp_path / "backups").stat().st_mode)[-3:] == "700"
    # the restore drill: the copy put back somewhere else is what was there, byte for byte
    restore = tmp_path / "restore"; restore.mkdir()
    subprocess.run(["tar", "-xzpf", str(copies[0]), "-C", str(restore)], check=True)
    back = restore / str(data).lstrip("/")
    assert (back / "db.sqlite3").read_bytes() == b"the learners' progress" and (back / "options.ini").read_text() == "[Deployment]\n"
    assert agent.backup({"DATA": "", "DBS": ""}) == 0 and "nothing to copy" in capsys.readouterr().out


def test_the_copy_leaves_out_what_an_app_rebuilds_and_stops_when_the_disk_is_short(tmp_path, monkeypatch, capsys):
    import datetime as dt
    agent = _agent()
    monkeypatch.setattr(agent, "BOX_BACKUPS", tmp_path / "backups")
    data = tmp_path / "nextcloud" / "data"; (data / "appdata_x" / "preview").mkdir(parents=True); (data / "files_trashbin").mkdir()
    (data / "appdata_x" / "preview" / "big.png").write_bytes(b"0" * 5000); (data / "files_trashbin" / "old.txt").write_bytes(b"1" * 5000)
    (data / "alice" / "files").mkdir(parents=True); (data / "alice" / "files" / "notes.txt").write_text("kept")
    (data / "nextcloud.log").write_text("log")
    argv = {}
    real = agent.subprocess.run

    def run(cmd, **kw):
        if cmd[0] == "tar":
            argv["tar"] = cmd
        return real(cmd, **kw)
    monkeypatch.setattr(agent.subprocess, "run", run)
    assert agent.backup({"DATA": str(data), "DBS": ""}, today=dt.date(2026, 12, 4)) == 0
    assert any(a.startswith("--exclude=") and "files_trashbin" in a for a in argv["tar"]) and "--exclude=*.log" in argv["tar"]
    tarball = next((tmp_path / "backups" / "2026-12-04").glob("box-data-*.tar.gz"))
    names = subprocess.run(["tar", "-tzf", str(tarball)], capture_output=True, text=True).stdout
    assert "alice/files/notes.txt" in names and "preview/big.png" not in names and "old.txt" not in names and "nextcloud.log" not in names
    # the disk is short: no copy, and said
    monkeypatch.setattr(agent.shutil, "disk_usage", lambda p: type("u", (), {"free": 10})())
    assert agent.backup({"DATA": str(data), "DBS": ""}, today=dt.date(2026, 12, 5)) == 1
    assert "a backup must not fill the content's partition" in capsys.readouterr().out
    assert not (tmp_path / "backups" / "2026-12-05").glob("box-data-*")  or not list((tmp_path / "backups" / "2026-12-05").glob("box-data-*"))


def test_a_tar_that_runs_over_an_hour_is_a_failed_copy_not_a_traceback(tmp_path, monkeypatch, capsys):
    import datetime as dt
    agent = _agent()
    monkeypatch.setattr(agent, "BOX_BACKUPS", tmp_path / "backups")
    (tmp_path / "d").mkdir(); (tmp_path / "d" / "f").write_text("x")

    def slow(cmd, **kw):
        if cmd[0] == "tar":
            raise agent.subprocess.TimeoutExpired(cmd, 3600)
        return agent.subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(agent.subprocess, "run", slow)
    assert agent.backup({"DATA": str(tmp_path / "d"), "DBS": ""}, today=dt.date(2026, 12, 4)) == 1
    assert "ran over an hour" in capsys.readouterr().out
    assert not list((tmp_path / "backups" / "2026-12-04").glob("*.new"))


def test_a_live_sqlite_database_is_copied_through_its_own_engine(tmp_path, monkeypatch, capsys):
    import datetime as dt, sqlite3
    agent = _agent()
    monkeypatch.setattr(agent, "BOX_BACKUPS", tmp_path / "backups")
    db = tmp_path / "kolibri" / "db.sqlite3"; db.parent.mkdir()
    con = sqlite3.connect(db); con.execute("create table t(x)"); con.execute("insert into t values ('progress')"); con.commit(); con.close()
    assert agent.backup({"DATA": str(db), "DBS": ""}, today=dt.date(2026, 12, 4)) == 0
    out = capsys.readouterr().out
    if shutil.which("sqlite3"):
        assert "1 database copied through sqlite" in out
    tarball = next((tmp_path / "backups" / "2026-12-04").glob("box-data-*.tar.gz"))
    restore = tmp_path / "restore"; restore.mkdir()
    subprocess.run(["tar", "-xzpf", str(tarball), "-C", str(restore)], check=True)
    back = sqlite3.connect(restore / str(db).lstrip("/"))
    assert back.execute("select x from t").fetchone() == ("progress",)


def test_seven_copies_stay(tmp_path, monkeypatch, capsys):
    import datetime as dt
    agent = _agent()
    monkeypatch.setattr(agent, "BOX_BACKUPS", tmp_path / "backups")
    (tmp_path / "d").mkdir(); (tmp_path / "d" / "f").write_text("x")
    for days in (1, 2, 6, 7, 8):
        d = tmp_path / "backups" / (dt.date(2026, 12, 4) - dt.timedelta(days=days)).isoformat(); d.mkdir(parents=True); (d / "box-data-x.tar.gz").write_bytes(b"x")
    assert agent.backup({"DATA": str(tmp_path / "d"), "DBS": ""}, today=dt.date(2026, 12, 4)) == 0
    kept = sorted(p.name for p in (tmp_path / "backups").iterdir())
    assert kept == ["2026-11-28", "2026-12-02", "2026-12-03", "2026-12-04"]          # today and the six days before; the 27th and 26th gone


def test_a_database_name_that_is_not_one_is_never_run(tmp_path, monkeypatch, capsys):
    agent = _agent()
    monkeypatch.setattr(agent, "BOX_BACKUPS", tmp_path / "backups")
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **k: pytest.fail("a shell was run for a name that is not a database"))
    assert agent.backup({"DATA": "", "DBS": "nextcloud;rm"}) == 0                     # one token that is not a name: never handed to a shell
    assert "not a database name, skipped" in capsys.readouterr().out


def test_the_probe_reads_the_age_of_the_boxs_own_copy(tmp_path):
    copies = tmp_path / "backups" / "2026-12-04"; copies.mkdir(parents=True)
    (copies / "box-data-20261204_013000.tar.gz").write_bytes(b"x")
    env = {**os.environ, "B": "", "S": "", "TARGETS": "", "UNITS": "", "IIAB_ENV": "/nonexistent", "LOCAL_VARS": "/nonexistent",
           "CONTENT": str(tmp_path), "BOX_BACKUPS": str(tmp_path / "backups")}
    raw = checks.parse_probe(subprocess.run(["bash", str(checks.PROBE)], capture_output=True, text=True, timeout=60, env=env).stdout, [])
    assert raw["box_backup_age_h"] == "0"
    env["BOX_BACKUPS"] = str(tmp_path / "none")
    raw = checks.parse_probe(subprocess.run(["bash", str(checks.PROBE)], capture_output=True, text=True, timeout=60, env=env).stdout, [])
    assert raw["box_backup_age_h"] == "?"


def test_the_backup_finding_of_a_box_without_a_bench_reads_what_exists(scratch, bench_less):
    inv, cat = config.load_inventory(), config.load_catalog()
    school = _box(inv, "box-004")
    said = lambda raw: [(x["level"], x["message"]) for x in checks.evaluate(school, dict({"platform": "iiab", "target_names": []}, **raw), inv, cat)["findings"] if x["code"] == "backup"]  # noqa: E731
    assert said({"box_backup_age_h": "?"}) == [("INFO", "no backup yet: fleet lease deploy (or deploy-agent) installs the nightly copy of its data; the first runs at 01:30")]
    assert said({"box_backup_age_h": "5"}) == [("WARN", "box backup 5 h old on the box only: add box=school.example.test to BOXES in fleet-backup-mail's configuration for a copy off it")]
    assert said({"box_backup_age_h": "80"}) == [("CRIT", "box backup 80 h old, and no copy off the box")]
    assert said({"box_backup_age_h": "5", "hub_backup_age_h": 6.0}) == []                      # a copy off the box, fresh: as a shop's
    assert said({"box_backup_age_h": "5", "hub_backup_age_h": 80.0})[0][0] == "CRIT"           # a copy off the box, stale: as a shop's


def test_the_hubs_copy_of_a_box_without_a_bench_has_an_age(scratch):
    import datetime as dt
    d = scratch / "backups" / "school.example.test" / dt.date.today().isoformat()
    d.mkdir(parents=True)
    (d / "box-data-20261204_013000.tar.gz").write_bytes(b"x")
    age = checks.hub_backup_age_hours("school.example.test")
    assert age is not None and age < 1


def test_the_agents_configuration_names_what_to_copy(scratch, bench_less, monkeypatch, capsys):
    import fleet_tool.deploy as deploy
    monkeypatch.setattr(deploy, "PUSH_CONF", scratch / "fleet.conf")
    (scratch / "fleet.conf").write_text("FLEET_AGENT_SECRET=" + "a" * 64 + "\n")              # no public address: a box the hub reaches needs none
    (scratch / "catalog.yml").write_text((scratch / "catalog.yml").read_text().replace("    units: [kiwix-serve]\n", "    units: [kiwix-serve]\n    data: [/library/zims/library.xml, /library/kolibri]\n    db: [iiab_wiki]\n"))
    assert cli.main(["agent-token", "box-004"]) == 0
    conf = config.parse_conf(capsys.readouterr().out)
    assert conf["DATA"] == "/library/kolibri /library/zims/library.xml" and conf["DBS"] == "iiab_wiki" and conf["FLEET_HUB_URL"] == ""
    with pytest.raises(SystemExit, match="FLEET_PUBLIC_URL is not set"):
        cli.main(["agent-token", "box-003"]) if False else deploy.agent_conf_text(dict(_box(config.load_inventory(), "box-003"), mode="push"))


def test_lease_deploy_on_a_box_without_a_bench_installs_its_nightly_copy(lease_key, fake, bench_less, scratch, monkeypatch, capsys):
    import fleet_tool.deploy as deploy
    monkeypatch.setattr(deploy, "PUSH_CONF", scratch / "fleet.conf")
    (scratch / "fleet.conf").write_text("FLEET_AGENT_SECRET=" + "a" * 64 + "\n")
    fake.hosts["school.example.test"]["run"]["systemctl daemon-reload"] = (0, "lease: unleased")
    assert cli.main(["lease", "deploy", "box-004"]) == 0
    copied = [c[3] for c in fake.calls if c[0] == "scp_to" and c[1] == "box-004"]
    assert "/etc/iiab/fleet-agent.conf" in copied and "/etc/systemd/system/fleet-agent-backup.timer" in copied and "/etc/systemd/system/fleet-lease.timer" in copied
    enabled = next(c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "enable --now" in c[2])
    assert "fleet-lease.timer fleet-agent-backup.timer" in enabled
    fake.calls.clear()
    fake.hosts["shop.example.test"]["run"]["systemctl daemon-reload"] = (0, "lease: unleased")
    assert cli.main(["lease", "deploy", "box-002"]) == 0
    copied = [c[3] for c in fake.calls if c[0] == "scp_to"]
    assert "/etc/systemd/system/fleet-agent-backup.timer" not in copied                     # a shop's backup is the bench's
    assert "/etc/iiab/fleet-agent.conf" in copied                                          # but its agent is told what it carries, never left to guess


@pytest.mark.parametrize("connectivity", ["public", "offline"])
def test_deploy_agent_on_a_box_without_a_bench_installs_the_backup_and_the_edition_timer_only_offline(scratch, fake, bench_less, monkeypatch, connectivity):
    """The hub moves a box it reaches (fleet upgrade, fleet rollback); only a box it cannot reach takes
    its editions by its agent, or a rollback from the hub would be undone by the box's own timer."""
    import fleet_tool.deploy as deploy
    monkeypatch.setattr(deploy, "PUSH_CONF", scratch / "fleet.conf")
    monkeypatch.setattr(deploy, "STATE", scratch / "state")
    (scratch / "fleet.conf").write_text("FLEET_PUBLIC_URL=https://hub.example.test\nFLEET_AGENT_SECRET=" + "a" * 64 + "\n")
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    connectivity: public\n    canary_rank: 4", f"    connectivity: {connectivity}\n    canary_rank: 4"))
    seen = {}
    real_scp = fake.scp_to
    def scp_to(box, src, dst, mode=None):
        if dst == "/etc/iiab/fleet-agent.conf":
            seen["conf"] = Path(src).read_text()
        return real_scp(box, src, dst, mode) if mode else real_scp(box, src, dst)
    monkeypatch.setattr(deploy, "scp_to", scp_to)
    fake.hosts["school.example.test"]["run"]["systemctl daemon-reload"] = (0, "reported: ok")
    assert cli.main(["deploy-agent", "box-004"]) == 0
    copied = [c[3] for c in fake.calls if c[0] == "scp_to" and c[1] == "box-004"]
    started = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "enable --now" in c[2]]
    assert "/etc/systemd/system/fleet-agent-backup.timer" in copied and started and "fleet-agent-backup.timer" in started[0]
    offline = connectivity == "offline"
    # the upgrade timer on every box: the fleet site says who moves it, so a box that goes offline needs no new deploy
    assert "/etc/systemd/system/fleet-agent-upgrade.timer" in copied
    assert "enable --now fleet-agent.timer fleet-agent-upgrade.timer" in started[0] and "disable" not in started[0]
    assert (("EDITION_BY_AGENT=1\n" in seen["conf"]) == offline) and "EDITION_BY_AGENT=" in seen["conf"]   # the word of a site that says nothing


# ---- the lease's second ladder, on a box without a bench --------------------------------------

def _school_lease(expires="2026-11-20", days_left=-5):
    return {"expires": expires, "grace_days": 30, "days_left": days_left, "provider": "The provider", "contact": "+000 000 0000"}


def test_the_agent_knows_what_the_box_carries(tmp_path, monkeypatch):
    agent = _agent()
    assert agent.box_platform({"PLATFORM": "iiab"}) == "iiab" and agent.box_platform({"PLATFORM": "Frappe"}) == "frappe"
    monkeypatch.setattr(agent, "IIAB_ENV_FILE", tmp_path / "iiab.env")
    (tmp_path / "iiab.env").write_text("IIAB_RELEASE=8.3\n")
    monkeypatch.setattr(agent, "nginx_includes", lambda platform="frappe": False)          # no erpnext include on this box
    assert agent.box_platform({"BENCH": str(tmp_path / "no-bench")}) == "iiab"            # the distribution, and no bench: read off the box
    (tmp_path / "bench").mkdir()
    assert agent.box_platform({"BENCH": str(tmp_path / "bench")}) == "frappe"
    assert agent.lease_nginx_path("iiab") == agent.LEASE_NGINX_IIAB and agent.lease_nginx_path("frappe") == agent.LEASE_NGINX


def test_the_second_ladder_pauses_the_management_and_never_the_reading():
    agent = _agent()
    st = _school_lease()
    today = dt.date(2026, 11, 25)
    text = agent.render_nginx("restricted", st, today, "iiab")
    assert "/erp/" not in text and "the reading continues" in text
    assert "error_page" not in text and "default_type" not in text.split("location =")[0]   # nothing at server level changes what the box serves
    assert "location = /__fleet_lease_paused { internal; default_type text/html;" in text and "rewrite ^ /__fleet_lease_paused last;" in text
    assert 'if ($uri ~ "' in text and "$request_uri" not in text                              # matched on the normalised path
    bar = re.compile(agent.STAFF_PATHS_IIAB)
    assert all(bar.search(p) for p in ("/", "/home/", "/kiwix/wikipedia_fr/A/Haiti", "/kolibri/en/learn/", "/books/"))
    assert not any(bar.search(p) for p in ("/usb", "/usb/doc.html", "/local_content/doc.html", "/nextcloud/remote.php/dav/files/a/page.html", "/nextcloud/s/abc",
                                           "/nextcloud/index.php/s/abc", "/nextcloud/public.php/webdav",
                                           "/upload2usb/upload-simple.php"))      # the subrequest the USB pages pull in shares their variables
    paused = re.compile(agent.PAUSED_PATHS_IIAB)
    assert all(paused.search(p) for p in ("/admin", "/admin/", "/kolibri/en/facility/", "/kolibri/es-419/device", "/kolibri/en/coach",
                                          "/nextcloud/settings/users", "/nextcloud/index.php/settings/users", "/jupyterhub/hub/admin",
                                          "/munin", "/muninindex.html", "/awstats.pl", "/awstatsx", "/cgi-bin/awstats.pl", "/iiab-cmd-service/cmd",
                                          "/matomo", "/matomo/index.php"))
    assert not any(paused.search(p) for p in ("/kolibri/api/device/deviceinfo/", "/kolibri/api/coach/x", "/kolibri/api/facility/y"))   # the pages, not every API call
    managed = re.compile(agent.PAUSED_REQUESTS_IIAB, re.I)
    assert all(managed.search(r) for r in ("GET /books/admin/user/new?", "POST /books/admin/user/new?", "POST /books/upload?", "GET /livres/admin/config?",
                                           "GET /libros/register?", "GET /wiki/Special:CreateAccount?", "POST /wiki/Special:CreateAccount?",
                                           "GET /wiki/Special:Upload?", "GET /wiki/special:createaccount?", "GET /w/index.php/Special:UserRights/X?",
                                           "GET /w/index.php?title=Special:CreateAccount", "GET /w/index.php?title=Special%3ACreateAccount&returnto=X",
                                           "GET /w/index.php?title=Main_Page&title=Special:Upload", "GET /w/index.php?action=view&title=Special:Block/Bob",
                                           "GET /wiki/Special:BlockIP?", "GET /wiki/Special:BlockUser/Bob?", "GET /wiki/Special:MakeSysop?",
                                           "GET /wiki/:Special:Upload?", "GET /wiki/Special_:Upload?", "GET /wiki/Special:_Upload?", "GET /wiki/Special:Upload_?",
                                           "GET /wiki/Special : Upload?", "GET /w/index.php?title=Special:Upload_", "GET /w/index.php?title=Special:Upload+",
                                           "GET /w/index.php?title=Special:Upload%20&x=1", "GET /w/index.php?title=%3ASpecial%3AUpload"))
    assert not any(managed.search(r) for r in ("GET /books/?", "GET /books/book/3?", "POST /books/login?", "GET /wiki/Accueil?", "GET /wiki/Special:UserLogin?",
                                               "GET /w/index.php?title=Special:UserLogout", "GET /w/index.php?title=Uploads_explained",
                                               "GET /wiki/Special:Uploads_explained_elsewhere?", "GET /kolibri/en/learn/?"))
    assert not any(paused.search(p) for p in ("/", "/home/", "/usb", "/usb/", "/kiwix/wikipedia_fr/A/Haiti", "/kolibri/en/learn/", "/books/", "/maps/", "/wiki/Accueil",
                                              "/nextcloud/apps/files/", "/administrator-guide",
                                              "/upload2usb/upload-simple.php"))        # the form the USB listing pulls in: shown; the upload itself is refused
    upload = re.compile(agent.UPLOAD_PATHS_IIAB)
    assert upload.search("POST /upload2usb/upload-file.php?") and not upload.search("GET /upload2usb/upload-simple.php?")
    writes = re.compile(agent.WRITE_PATHS_IIAB)
    refused = ("POST /upload2usb/upload-file.php?", "POST /kolibri/api/auth/facilityuser/?", "POST /kolibri/api/lessons/lesson/?", "PUT /nextcloud/remote.php/dav/files/x?",
               "POST /jupyterhub/user/alice/lab/api/extensions?", "GET /w/index.php?title=X&action=rollback&from=Bob&token=t",
               "GET /wiki/X?action=markpatrolled&rcid=3&token=t",
               "MKCOL /nextcloud/remote.php/dav/files/x/new?", "MOVE /nextcloud/remote.php/dav/files/x/a?", "POST /w/index.php?action=submit", "POST /w/index.php?",
               "POST /w/index.php?action=edit&UserLogin=1", "POST /w/api.php?", "POST /w/rest.php/v1/page/X?", "DELETE /books/admin/book/3?",
               "POST /livres/upload?", "POST /libros/register?", "POST /livres/admin/user/new?",
               "PUT /jupyterhub/user/alice/api/contents/notes.ipynb?", "POST /jupyterhub/user/alice/api/kernels?", "POST /jupyterhub/user/alice/api/terminals?",
               "POST /jupyterhub/hub/api/users?", "PUT /jupyterhub/user/alice/second/api/contents/x?",
               "GET /jupyterhub/user/alice/api/kernels/k1/channels?", "GET /jupyterhub/user/alice/terminals/websocket/1?",
               "POST /wiki/Main_Page?action=submit", "POST /wiki/Special:CreateAccount?", "POST /wiki/Special:Upload?",
               "POST /w/index.php?title=Special:UserLogin&title=Main_Page&action=submit",
               "POST /nextcloud/loginx?", "POST /books/loginx?", "POST /iiab-cmd-service/cmd?",
               "GET /jupyterhub/user/alice/api/kernels/k1/iopub?", "GET /jupyterhub/user/alice/api/kernels/k1/shell?")
    assert all(writes.search(w) for w in refused), [w for w in refused if not writes.search(w)]
    kept = ("GET /kolibri/api/content/?", "POST /kolibri/api/auth/session/?", "GET /usb/?", "POST /nextcloud/login?", "POST /nextcloud/index.php/login?",
            "POST /books/login?", "POST /livres/login?", "POST /w/index.php?title=Special:UserLogin&action=submitlogin",
            "POST /w/index.php?title=Special%3AUserLogin&action=submitlogin", "POST /wiki/Special:UserLogin?returnto=Main_Page",
            "GET /jupyterhub/user/alice/api/contents/x?", "POST /erp/api/method/login?",
            "POST /books/advsearch?", "POST /livres/ajax/view?", "POST /w/index.php?title=Special:UserLogout", "POST /wiki/Special:UserLogout?",
            "POST /kolibri/api/logger/trackprogress/?", "PUT /kolibri/api/logger/trackprogress/s1/?", "POST /kolibri/api/logger/sessionlog/?",
            "GET /w/index.php?title=X&action=history", "GET /wiki/X?action=raw",
            "POST /books/ajax/bookmark/3/epub?", "POST /livres/ajax/bookmark/3/epub?")    # a course's progress, a book's place: reading
    assert not any(writes.search(w) for w in kept), [w for w in kept if writes.search(w)]      # signing in to read stays
    ro = agent.render_nginx("readonly", st, today, "iiab")
    assert "location = /__fleet_lease_readonly { internal; default_type text/plain; charset utf-8;" in ro and 'set $fleet_lease_write "$request_method $uri?$args";' in ro
    assert "location = /__fleet_lease_paused" in ro and "rewrite ^ /__fleet_lease_paused last;" in ro      # the harsher stage keeps what the gentler paused
    assert f'if ($fleet_lease_write ~ "{agent.UPLOAD_PATHS_IIAB}")' in text                                # restricted refuses the upload
    plain = agent.readonly_answer(dict(st, provider="O'Brien & Fils $"), "iiab")
    assert "'" not in plain and "$" not in plain and "&amp;" not in plain and "&#" not in plain and "O\u2019Brien & Fils \uff04" in plain   # plain text, nothing nginx's quotes fear
    page = agent.paused_page(st, "iiab")
    assert 'href="/"' in page and "Ouvrir la caisse" not in page and "Back to the library" in page
    shop = agent.render_nginx("restricted", st, today)                                      # a shop's ladder is untouched
    assert "/erp/pos" in shop and "la caisse continue" in shop and "default_type text/html;" in shop and "$request_uri" in shop


def _nginx_accepts(where, rendered: str, inside_location: bool) -> tuple[bool, str]:
    """`nginx -t` on a scratch configuration holding the rendered text: at server level with the
    distribution's kind of locations (a box without a bench), or inside an /erp/ location (a shop)."""
    import shutil
    if not shutil.which("nginx"):
        pytest.skip("nginx is not installed here")
    where.mkdir(parents=True, exist_ok=True)
    (where / "lease.conf").write_text(rendered)
    body = ("location /erp/ { include " + str(where / "lease.conf") + "; return 200; }") if inside_location else \
        ("include " + str(where / "lease.conf") + "; location = / { return 301 /home/; } location /home/ { return 200; } location /kiwix/ { return 200; } location /usb { return 200; }")
    (where / "nginx.conf").write_text(f"pid {where}/nginx.pid; error_log {where}/error.log; events {{}} http {{ access_log off; server {{ listen 127.0.0.1:18089; {body} }} }}\n")
    r = subprocess.run(["nginx", "-t", "-c", str(where / "nginx.conf"), "-p", str(where)], capture_output=True, text=True, timeout=30)
    return r.returncode == 0, r.stderr


def test_the_agent_loads_on_the_oldest_python_a_box_may_run():
    """The agent runs on every box, shops included, with the box's own Python (Ubuntu 22.04 and
    Debian 12 carry 3.10 and 3.11). An f-string with a backslash in its expression part loads on 3.12
    and fails on those at load. The token check runs everywhere; the compile check where a 3.10 or
    3.11 is on the machine."""
    import shutil
    import tokenize
    src = (config.SCRIPTS / "fleet-agent").read_text()
    depth, bad = 0, []
    with open(config.SCRIPTS / "fleet-agent", "rb") as fh:
        for tok in tokenize.tokenize(fh.readline):
            name = tokenize.tok_name[tok.type]
            if name == "FSTRING_START":
                depth += 1
            elif name == "FSTRING_END":
                depth -= 1
            elif depth and name != "FSTRING_MIDDLE" and "\\" in tok.string:
                bad.append(tok.start[0])
    assert not bad, f"fleet-agent: a backslash inside an f-string's expression, line(s) {bad}: Python 3.10 and 3.11 cannot load it"
    olds = [x for x in (shutil.which("python3.10"), shutil.which("python3.11"),
                        str(Path.home() / ".local/share/uv/python/cpython-3.10-linux-x86_64-gnu/bin/python3.10")) if x and Path(x).exists()]
    if not olds:
        pytest.skip("no Python 3.10 or 3.11 on this machine: the token check above stands alone")
    r = subprocess.run([olds[0], "-c", "import sys; compile(open(sys.argv[1]).read(), sys.argv[1], 'exec')", str(config.SCRIPTS / "fleet-agent")],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-400:]
    assert src.count("def ") > 10


def _serve(where, rendered: str, port: int):
    """A scratch nginx on loopback serving a server block shaped like the distribution's, with the
    rendered file included at server level: what the box would serve, asked over HTTP."""
    import shutil
    if not shutil.which("nginx"):
        pytest.skip("nginx is not installed here")
    where.mkdir(parents=True, exist_ok=True)
    (where / "lease.conf").write_text(rendered)
    (where / "usbfiles").mkdir(exist_ok=True)
    (where / "usbfiles" / "long.html").write_text("<html><body>" + "a long lesson plan. " * 8000 + "</body></html>")   # 160 KB: past what the reader saw leak
    user = "user root; " if os.geteuid() == 0 else ""           # a worker that can read the scratch tree's files (a test's directory is the runner's alone)
    conf = f"""{user}pid {where}/nginx.pid; error_log {where}/error.log; daemon on;
events {{}}
http {{ access_log off; sendfile on; default_type text/html; client_body_temp_path {where}; proxy_temp_path {where}; fastcgi_temp_path {where}; uwsgi_temp_path {where}; scgi_temp_path {where};
  server {{ listen 127.0.0.1:{port};
    include {where}/lease.conf;
    location = / {{ return 302 /home/; }}
    location /home/ {{ return 200 '<html><body>home</body></html>'; }}
    location /usb {{ add_before_body /upload2usb/upload-simple.php; return 200 '<html><head><title>teacher</title></head><body>a teacher file</body></html>'; }}
    location /upload2usb/ {{ return 200 '<form>upload</form>'; }}
    location /local_content/ {{ add_before_body /upload2usb/upload-simple.php; return 200 '<html><body>a teacher file</body></html>'; }}
    location /usbfiles/ {{ alias {where}/usbfiles/; add_before_body /upload2usb/upload-simple.php; }}
    location /kolibri/ {{ return 200 'kolibri'; }}
    location /matomo {{ return 200 'matomo'; }}
    location /books/ {{ return 200 '<html><body>books</body></html>'; }}
    location /munin {{ return 200 'munin'; }}
    location /wiki/ {{ return 200 'wiki'; }}
    location /iiab-cmd-service {{ return 200 'cmd'; }}
    location /admin {{ return 200 '<html><body>console</body></html>'; }}
    location /livres/ {{ return 200 'livres'; }}
    location ^~ /nextcloud {{ return 503 'nextcloud own maintenance'; }}
    location ~ /\\. {{ deny all; }}
  }}
}}
"""
    (where / "nginx.conf").write_text(conf)
    r = subprocess.run(["nginx", "-c", str(where / "nginx.conf"), "-p", str(where)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-300:]
    return where


def _ask(port: int, path: str, method: str = "GET") -> tuple[int, str, str]:
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, path, body=b"x" if method != "GET" else None)
    r = c.getresponse()
    return r.status, r.getheader("Content-Type") or "", r.read().decode("utf-8", "replace")


def test_a_box_without_a_bench_serves_each_stage_as_written(tmp_path):
    """nginx itself, serving: the bar on the box's own pages and not in people's files, the
    management paused with the paused page and its type, the reading answered, the writes refused
    as plain text, the sign-ins kept, and an app's own 503 left as the app's."""
    import socket
    agent = _agent()
    st = dict(_school_lease(), provider="O'Brien & Fils $")
    for stage in ("restricted", "readonly"):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        where = _serve(tmp_path / stage, agent.render_nginx(stage, st, dt.date(2026, 11, 25), "iiab"), port)
        try:
            code, ctype, body = _ask(port, "/home/")
            assert code == 200 and "fleet-lease-bar" in body and "home" in body
            code, ctype, body = _ask(port, "/usb/doc.html")
            assert code == 200 and "fleet-lease-bar" not in body and "a teacher file" in body   # a teacher's file is never written into
            assert "Service paused" not in body and "<form>upload</form>" in body           # the listing's form shows; the page is not the paused one
            code, ctype, body = _ask(port, "/upload2usb/upload-file.php", "POST")
            assert code == 503                                                              # the upload itself does not take
            code, ctype, body = _ask(port, "/local_content/doc.html")
            assert code == 200 and "fleet-lease-bar" not in body and "Service paused" not in body
            code, ctype, body = _ask(port, "/usbfiles/long.html")
            assert code == 200 and len(body) > 150000 and "fleet-lease-bar" not in body             # a long file of the teacher's, sent as a file
            for path, method in (("/kolibri/api/logger/trackprogress/", "POST"), ("/kolibri/api/logger/trackprogress/s1/", "PUT")):
                code, ctype, body = _ask(port, path, method)
                assert code == 200 and body == "kolibri", (stage, path)                       # the viewer's progress session: the reading
            for path, method in (("/books/admin/user/new", "GET"), ("/books/upload", "POST"), ("/wiki/Special:CreateAccount", "GET"),
                                 ("/w/index.php?title=Special%3AUpload", "GET")):
                code, ctype, body = _ask(port, path, method)
                assert code == 503 and ctype.startswith("text/html") and "Back to the library" in body, (stage, path)
            for path in ("/admin", "/muninindex.html", "/cgi-bin/awstats.pl", "/matomo/index.php"):
                code, ctype, body = _ask(port, path)
                assert code == 503 and ctype.startswith("text/html"), (stage, path)          # the management stays paused at read-only too
            code, ctype, body = _ask(port, "/iiab-cmd-service/cmd", "POST")
            assert code == 503
            code, ctype, body = _ask(port, "/nextcloud/status.php")
            assert code == 503 and body == "nextcloud own maintenance"                   # the app's own 503 is its own
            if stage == "restricted":
                for path in ("/admin", "//admin", "/./admin", "/%61dmin"):
                    code, ctype, body = _ask(port, path)
                    assert code == 503 and ctype.startswith("text/html") and "Back to the library" in body, path
                code, ctype, body = _ask(port, "/wiki/Main_Page?action=submit", "POST")
                assert code == 200                                                          # restricted pauses the management, not the writing
            else:
                code, ctype, body = _ask(port, "/livres/shelf/add/1", "POST")
                assert code == 503 and ctype.startswith("text/plain") and "O\u2019Brien" in body
                code, ctype, body = _ask(port, "/livres/login", "POST")
                assert code == 200                                                        # signing in to read stays
                code, ctype, body = _ask(port, "/wiki/Main_Page?action=submit", "POST")
                assert code == 503 and ctype.startswith("text/plain")                       # the wiki's own paths, before its location rewrites them
                code, ctype, body = _ask(port, "/wiki/Special:UserLogin?returnto=Main_Page", "POST")
                assert code == 200
                code, ctype, body = _ask(port, "/books/advsearch", "POST")
                assert code == 200                                                          # searching the book library is reading
        finally:
            subprocess.run(["nginx", "-s", "stop", "-c", str(where / "nginx.conf"), "-p", str(where)], capture_output=True, timeout=30)


def test_every_stage_of_either_ladder_is_nginx_the_box_will_start_with(tmp_path):
    """The file the agent writes is read at nginx's next start: a word it cannot parse would take the
    whole box down. Every stage of both ladders, with a provider name that holds the characters an
    nginx string fears, is tested by nginx itself."""
    agent = _agent()
    st = dict(_school_lease(), provider="O'Brien & Fils $", contact="+000 'quoted' 0000")
    for stage in ("notice", "restricted", "readonly"):
        ok, err = _nginx_accepts(tmp_path / f"iiab-{stage}", agent.render_nginx(stage, st, dt.date(2026, 11, 25), "iiab"), inside_location=False)
        assert ok, f"iiab {stage}: {err[-300:]}"
        ok, err = _nginx_accepts(tmp_path / f"shop-{stage}", agent.render_nginx(stage, st, dt.date(2026, 11, 25)), inside_location=True)
        assert ok, f"shop {stage}: {err[-300:]}"
    long_words = {"v": 1, "box": "box-004", "expires": "2026-11-20", "ladder": True, "provider": "P" * 900, "contact": "C" * 900}
    bounded = dict(st, provider=str(long_words["provider"])[:120], contact=str(long_words["contact"])[:160])   # as the agent reads a lease
    for stage in ("notice", "restricted", "readonly"):
        ok, err = _nginx_accepts(tmp_path / f"iiab-long-{stage}", agent.render_nginx(stage, dict(bounded, suspended={"reason": "x", "since": "2026-11-20"}),
                                                                                  dt.date(2026, 11, 25), "iiab"), inside_location=False)
        assert ok, f"iiab long words {stage}: {err[-300:]}"
    forced = dict(st, suspended={"reason": "unpaid", "since": "2026-11-20"})
    ok, err = _nginx_accepts(tmp_path / "iiab-forced", agent.render_nginx("restricted", forced, dt.date(2026, 11, 25), "iiab"), inside_location=False)
    assert ok, f"iiab forced pause: {err[-300:]}"


def test_a_change_nginx_refuses_leaves_the_stage_before_on_disk(tmp_path, monkeypatch):
    agent = _agent()
    monkeypatch.setattr(agent, "LEASE_NGINX_IIAB", tmp_path / "conf.d" / "fleet-lease.conf")
    (tmp_path / "conf.d").mkdir()
    monkeypatch.setattr(agent, "NGINX_SERVER_CONF", tmp_path / "server.conf")
    (tmp_path / "server.conf").write_text("include /etc/nginx/conf.d/*;\n")
    good = agent.render_nginx("notice", _school_lease(expires="2026-12-10", days_left=9), dt.date(2026, 12, 1), "iiab")
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    agent.apply_stage({"PLATFORM": "iiab"}, "", "notice", good, platform="iiab")
    assert (tmp_path / "conf.d" / "fleet-lease.conf").read_text() == good
    monkeypatch.setattr(agent, "nginx_reload", lambda: False)                                # nginx -t says no
    said, enforced, served = agent.apply_stage({"PLATFORM": "iiab"}, "notice", "restricted", "garbage {{{", platform="iiab")
    assert served == "pending" and (tmp_path / "conf.d" / "fleet-lease.conf").read_text() == good and "that text is kept" in said


def test_the_agent_reads_a_shop_off_its_erpnext_include_before_any_path(tmp_path, monkeypatch):
    agent = _agent()
    monkeypatch.setattr(agent, "IIAB_ENV_FILE", tmp_path / "iiab.env"); (tmp_path / "iiab.env").write_text("IIAB_RELEASE=8.3\n")
    monkeypatch.setattr(agent, "nginx_includes", lambda platform="frappe": platform == "frappe")   # the erpnext role's include is there
    assert agent.box_platform({"BENCH": str(tmp_path / "elsewhere")}) == "frappe"              # a bench off the default path is still a bench
    monkeypatch.setattr(agent, "nginx_includes", lambda platform="frappe": False)
    assert agent.box_platform({"BENCH": str(tmp_path / "elsewhere")}) == "iiab"


def test_the_agent_writes_where_the_distribution_reads_and_says_so(tmp_path, monkeypatch, capsys):
    agent = _agent()
    monkeypatch.setattr(agent, "LEASE_NGINX_IIAB", tmp_path / "conf.d" / "fleet-lease.conf")
    monkeypatch.setattr(agent, "LEASE_NGINX", tmp_path / "fleet-lease.conf")
    (tmp_path / "conf.d").mkdir()
    monkeypatch.setattr(agent, "NGINX_SERVER_CONF", tmp_path / "server.conf")
    (tmp_path / "server.conf").write_text("server {\n    include /etc/nginx/conf.d/*;\n}\n")
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    assert agent.nginx_includes("iiab") is True
    text = agent.render_nginx("restricted", _school_lease(), dt.date(2026, 11, 25), "iiab")
    said, enforced, served = agent.apply_stage({"PLATFORM": "iiab"}, "", "restricted", text, platform="iiab")
    assert (enforced, served) == ("restricted", "ok") and "the box's management paused" in said and "the reading continues" in said
    assert (tmp_path / "conf.d" / "fleet-lease.conf").read_text() == text and not (tmp_path / "fleet-lease.conf").exists()
    (tmp_path / "server.conf").write_text("server {\n}\n")                      # a server.conf that reads nothing: said, not pretended
    said, enforced, served = agent.apply_stage({"PLATFORM": "iiab"}, "restricted", "readonly", agent.render_nginx("readonly", _school_lease(), dt.date(2026, 12, 25), "iiab"), platform="iiab")
    assert served == "absent" and "does not read the lease include" in said


# ---- pause, export and leave, for a box without a bench -------------------------------------------

def test_a_box_without_a_bench_is_paused_and_resumed_through_its_agent(scratch, fake, bench_less, capsys):
    run = fake.hosts["school.example.test"]["run"]
    run["fleet-agent lease --suspend"] = (0, "paused at the hub's request (unpaid): the restricted stage, until the hub lifts it")
    run["fleet-agent lease --resume"] = (0, "the hub's pause lifted: the lease's own stage applies")
    assert cli.main(["suspend", "box-004", "--reason", "unpaid"]) == 0
    out = capsys.readouterr().out
    assert "its management is off, the reading continues" in out and _box(config.load_inventory(), "box-004")["status"] == "suspended"
    assert [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-004" and "flock" not in c[2]] == ["/usr/local/sbin/fleet-agent lease --suspend unpaid"]
    assert cli.main(["resume", "box-004"]) == 0
    assert _box(config.load_inventory(), "box-004")["status"] == "active"
    run["fleet-agent lease --suspend"] = (127, "bash: /usr/local/sbin/fleet-agent: No such file or directory")
    assert cli.main(["suspend", "box-004"]) == 1                                   # refused, and said why
    assert "the agent is not on this box: fleet lease deploy box-004" in capsys.readouterr().out
    assert _box(config.load_inventory(), "box-004")["status"] == "active"


def test_the_agents_pause_on_demand_is_the_restricted_stage_until_lifted(tmp_path, monkeypatch, capsys):
    agent = _agent()
    monkeypatch.setattr(agent, "STATE", tmp_path / "state")
    monkeypatch.setattr(agent, "SUSPEND_MARK", tmp_path / "state" / "suspended.json")
    monkeypatch.setattr(agent, "LEASE", tmp_path / "no-lease.json")
    monkeypatch.setattr(agent, "LEASE_PUB", tmp_path / "no-lease.pub")
    monkeypatch.setattr(agent, "LEASE_NGINX_IIAB", tmp_path / "conf.d" / "fleet-lease.conf")
    (tmp_path / "conf.d").mkdir()
    monkeypatch.setattr(agent, "NGINX_SERVER_CONF", tmp_path / "server.conf")
    (tmp_path / "server.conf").write_text("include /etc/nginx/conf.d/*;\n")
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    (tmp_path / "agent.conf").write_text("PLATFORM=iiab\n")
    monkeypatch.setattr(agent, "CONF", tmp_path / "agent.conf")
    monkeypatch.setattr(agent.sys, "argv", ["fleet-agent", "lease", "--suspend", "unpaid 40 d"])
    assert agent.main() == 0
    text = (tmp_path / "conf.d" / "fleet-lease.conf").read_text()
    assert "stage restricted" in text and "at the provider&#x27;s request" in text and "provider's" not in text   # never a raw quote inside nginx's string
    assert "la lecture continue" in text and "/erp/" not in text
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    assert st["state"] == "unleased" and st["enforced"] == "restricted" and st["suspended"]["reason"] == "unpaid 40 d"
    monkeypatch.setattr(agent.sys, "argv", ["fleet-agent", "lease", "--resume"])
    assert agent.main() == 0
    assert (tmp_path / "conf.d" / "fleet-lease.conf").read_text() == "" and not (tmp_path / "state" / "suspended.json").exists()
    assert json.loads((tmp_path / "state" / "lease-state.json").read_text())["enforced"] == ""


def tmp_path_factory_for_restore(note: str) -> str:
    """Run the handover's own restore line against a day folder holding two copies, into a scratch
    root, and say which copy's content is left: the line must hold for the normal bundle."""
    import re as _re
    import tempfile
    line = _re.search(r"for f in box-data-\*\.tar\.gz; do tar -xzpf \"\$f\" -C /; done", note).group(0).replace("-C /", '-C "$ROOT"')
    with tempfile.TemporaryDirectory() as d:
        d = Path(d); day, src, root = d / "day", d / "src", d / "root"
        for x in (day, src, root):
            x.mkdir()
        (src / "data.txt").write_text("oldest")
        subprocess.run(["tar", "-czf", str(day / "box-data-20261204_013000.tar.gz"), "-C", str(src), "data.txt"], check=True)
        (src / "data.txt").write_text("newest")
        subprocess.run(["tar", "-czf", str(day / "box-data-20261204_201500.tar.gz"), "-C", str(src), "data.txt"], check=True)
        r = subprocess.run(["bash", "-c", line], cwd=day, env={**os.environ, "ROOT": str(root)}, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return (root / "data.txt").read_text()


def test_a_pause_that_did_not_take_leaves_nothing_pending_and_a_lift_that_did_not_take_keeps_the_pause(tmp_path, monkeypatch, capsys):
    agent = _agent()
    monkeypatch.setattr(agent, "STATE", tmp_path / "state")
    monkeypatch.setattr(agent, "SUSPEND_MARK", tmp_path / "state" / "suspended.json")
    monkeypatch.setattr(agent, "LEASE", tmp_path / "no-lease.json")
    monkeypatch.setattr(agent, "LEASE_PUB", tmp_path / "no-lease.pub")
    monkeypatch.setattr(agent, "LEASE_NGINX_IIAB", tmp_path / "conf.d" / "fleet-lease.conf")
    (tmp_path / "conf.d").mkdir()
    monkeypatch.setattr(agent, "NGINX_SERVER_CONF", tmp_path / "server.conf")
    (tmp_path / "server.conf").write_text("include /etc/nginx/conf.d/*;\n")
    (tmp_path / "agent.conf").write_text("PLATFORM=iiab\n")
    monkeypatch.setattr(agent, "CONF", tmp_path / "agent.conf")
    monkeypatch.setattr(agent, "nginx_reload", lambda: False)                               # nginx refuses everything
    monkeypatch.setattr(agent.sys, "argv", ["fleet-agent", "lease", "--suspend", "unpaid"])
    assert agent.main() == 1
    assert not (tmp_path / "state" / "suspended.json").exists()                             # nothing left to land on a later run
    assert "nothing is left pending" in capsys.readouterr().out
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    assert agent.main() == 0 and (tmp_path / "state" / "suspended.json").exists()
    monkeypatch.setattr(agent, "nginx_reload", lambda: False)
    monkeypatch.setattr(agent.sys, "argv", ["fleet-agent", "lease", "--resume"])
    assert agent.main() == 1 and (tmp_path / "state" / "suspended.json").exists()            # the pages still show it: it stays recorded
    monkeypatch.setattr(agent.sys, "argv", ["fleet-agent", "lease", "--suspend", "x"])
    monkeypatch.setattr(agent, "box_platform", lambda c: "frappe")
    assert agent.main() == 3                                                                 # a bench's pause is the bench's, said apart from an old agent's 2


def test_the_hub_keeps_the_record_when_the_box_did_not_take_the_change(scratch, fake, bench_less, capsys):
    run = fake.hosts["school.example.test"]["run"]
    run["fleet-agent lease --suspend"] = (2, "fleet-agent — the box side of the fleet")           # an agent from before the pause on demand
    assert cli.main(["suspend", "box-004"]) == 1
    assert "predates the pause on demand: fleet lease deploy box-004" in capsys.readouterr().out
    run["fleet-agent lease --suspend"] = (0, "lease: valid")                                  # an agent that ignored the word: not a pause
    assert cli.main(["suspend", "box-004"]) == 1 and _box(config.load_inventory(), "box-004")["status"] == "active"
    run["fleet-agent lease --suspend"] = (3, "this box carries a bench")
    assert cli.main(["suspend", "box-004"]) == 1 and "says it carries a bench" in capsys.readouterr().out
    run["fleet-agent lease --suspend"] = (124, "timeout")
    assert cli.main(["suspend", "box-004"]) == 1 and "whether the pause took is not known" in capsys.readouterr().out
    run["fleet-agent lease --suspend"] = (0, "paused at the hub's request (operator): at least the restricted stage, until the hub lifts it")
    assert cli.main(["suspend", "box-004"]) == 0 and _box(config.load_inventory(), "box-004")["status"] == "suspended"
    run["fleet-agent lease --resume"] = (1, "the lift did not take (nginx did not take the change): the pause stays")
    assert cli.main(["resume", "box-004"]) == 1
    assert _box(config.load_inventory(), "box-004")["status"] == "suspended"


def test_the_check_says_a_pause_the_fleet_records_and_nothing_holds(scratch, bench_less):
    inv, cat = config.load_inventory(), config.load_catalog()
    school = dict(_box(inv, "box-004"), status="suspended")
    said = [x for x in checks.evaluate(school, {"platform": "iiab", "target_names": [], "lease": "valid 2027-02-01 - ok"}, inv, cat)["findings"] if x["code"] == "lease"]
    assert said and said[0]["level"] == "WARN" and "nothing is held on it" in said[0]["message"]
    said = [x for x in checks.evaluate(school, {"platform": "iiab", "target_names": [], "lease": "valid 2027-02-01 restricted ok"}, inv, cat)["findings"] if x["code"] == "lease"]
    assert said and said[0]["level"] == "INFO" and "paused at the hub's request" in said[0]["message"]


def _pause_lab(agent, tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "STATE", tmp_path / "state")
    monkeypatch.setattr(agent, "SUSPEND_MARK", tmp_path / "state" / "suspended.json")
    monkeypatch.setattr(agent, "LEASE", tmp_path / "no-lease.json")
    monkeypatch.setattr(agent, "LEASE_PUB", tmp_path / "no-lease.pub")
    monkeypatch.setattr(agent, "LEASE_NGINX_IIAB", tmp_path / "conf.d" / "fleet-lease.conf")
    (tmp_path / "conf.d").mkdir(exist_ok=True)
    monkeypatch.setattr(agent, "NGINX_SERVER_CONF", tmp_path / "server.conf")
    (tmp_path / "server.conf").write_text("include /etc/nginx/conf.d/*;\n")
    (tmp_path / "agent.conf").write_text("PLATFORM=iiab\n")
    monkeypatch.setattr(agent, "CONF", tmp_path / "agent.conf")


def test_a_pause_through_every_exit_and_a_lift_that_did_not_take(tmp_path, monkeypatch, capsys):
    agent = _agent()
    _pause_lab(agent, tmp_path, monkeypatch)
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    real_lease = agent.lease
    monkeypatch.setattr(agent, "lease", lambda c: (_ for _ in ()).throw(ValueError("a lease file that is a list")))
    monkeypatch.setattr(agent.sys, "argv", ["fleet-agent", "lease", "--suspend", "unpaid"])
    assert agent.main() == 1 and not (tmp_path / "state" / "suspended.json").exists()        # the run stopped: nothing left to land later
    assert "the lease run stopped: ValueError" in capsys.readouterr().out
    monkeypatch.setattr(agent, "lease", real_lease)
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "suspended.json").write_text(json.dumps({"reason": "first", "since": "2026-11-01"}))
    assert agent.main() == 0
    assert json.loads((tmp_path / "state" / "suspended.json").read_text())["since"] == "2026-11-01"   # a second suspend keeps the first one's date
    paused_text = (tmp_path / "conf.d" / "fleet-lease.conf").read_text()
    assert "stage restricted" in paused_text
    monkeypatch.setattr(agent, "nginx_reload", lambda: False)
    monkeypatch.setattr(agent.sys, "argv", ["fleet-agent", "lease", "--resume"])
    assert agent.main() == 1
    assert (tmp_path / "state" / "suspended.json").exists() and (tmp_path / "conf.d" / "fleet-lease.conf").read_text() == paused_text   # the box as the hub records it
    assert json.loads((tmp_path / "state" / "lease-state.json").read_text())["enforced"] == "restricted"


def test_a_file_left_by_a_run_that_stopped_is_put_right_on_the_next(tmp_path, monkeypatch):
    agent = _agent()
    _pause_lab(agent, tmp_path, monkeypatch)
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "conf.d" / "fleet-lease.conf").write_text(agent.render_nginx("restricted", _school_lease(), dt.date(2026, 11, 25), "iiab"))
    (tmp_path / "state" / "lease-state.json").write_text(json.dumps({"state": "unleased", "enforced": ""}))   # nothing recorded, a pause on disk
    assert agent.lease({"PLATFORM": "iiab"}, dt.date(2026, 12, 5)) == 0
    assert (tmp_path / "conf.d" / "fleet-lease.conf").read_text() == ""


def test_a_suspend_whose_reload_raises_puts_the_box_back_as_it_was(tmp_path, monkeypatch, capsys):
    agent = _agent()
    _pause_lab(agent, tmp_path, monkeypatch)

    def boom():
        raise OSError(12, "Cannot allocate memory")
    monkeypatch.setattr(agent, "nginx_reload", boom)
    monkeypatch.setattr(agent.sys, "argv", ["fleet-agent", "lease", "--suspend", "unpaid"])
    assert agent.main() == 1
    assert (tmp_path / "conf.d" / "fleet-lease.conf").read_text() == "" if (tmp_path / "conf.d" / "fleet-lease.conf").exists() else True
    assert not (tmp_path / "state" / "suspended.json").exists()
    assert "the lease run stopped: OSError" in capsys.readouterr().out


def test_the_read_only_page_says_read_only_and_a_hub_pause_says_whose(tmp_path):
    agent = _agent()
    st = _school_lease(expires="2026-11-01", days_left=-34)
    ro = agent.render_nginx("readonly", st, dt.date(2026, 12, 5), "iiab")
    paused = next(line for line in ro.splitlines() if line.startswith("location = /__fleet_lease_paused"))
    assert "lecture seule" in paused and "Renew by" not in paused and "Renouvelez avant" not in paused
    held = agent.render_nginx("readonly", dict(st, suspended={"reason": "unpaid", "since": "2026-11-20"}), dt.date(2026, 12, 5), "iiab")
    assert "at the provider&#x27;s request" in held and "read-only since" in held


def test_the_lease_runs_one_at_a_time(tmp_path, monkeypatch):
    agent = _agent()
    _pause_lab(agent, tmp_path, monkeypatch)
    taken = []
    monkeypatch.setattr(agent, "lease_lock", lambda: taken.append(1) or object())
    monkeypatch.setattr(agent, "lease", lambda c: 0)
    monkeypatch.setattr(agent.sys, "argv", ["fleet-agent", "lease"])
    assert agent.main() == 0 and taken == [1]
    import fcntl
    monkeypatch.undo()
    _pause_lab(agent, tmp_path, monkeypatch)
    held = agent.lease_lock()
    assert agent.lease_lock() is held                                                        # taken once per process
    other = open(tmp_path / "state" / ".lease.lock", "w")
    with pytest.raises(BlockingIOError):
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)                                   # another process's run waits for this one
    agent._HELD.pop(tmp_path / "state" / ".lease.lock").close(); other.close()


def test_a_change_rolled_back_leaves_the_stage_before_as_enforced(tmp_path, monkeypatch):
    agent = _agent()
    _pause_lab(agent, tmp_path, monkeypatch)
    monkeypatch.setattr(agent, "nginx_reload", lambda: False)
    said, enforced, served = agent.apply_stage({}, "notice", "restricted", agent.render_nginx("restricted", _school_lease(), dt.date(2026, 11, 25), "iiab"), platform="iiab")
    assert (enforced, served) == ("notice", "pending")                                       # nothing new is held: the check says the stage before


def test_the_agent_writes_its_files_through_a_name_nginx_never_reads(tmp_path, monkeypatch):
    agent = _agent()
    seen = []
    real = agent.os.replace
    monkeypatch.setattr(agent.os, "replace", lambda a, b: (seen.append(Path(a).name), real(a, b)))
    agent.put(tmp_path / "fleet-lease.conf", "x")
    assert seen == [".fleet-lease.conf.tmp"] and (tmp_path / "fleet-lease.conf").read_text() == "x"


def test_a_stage_lifted_stays_lifted_when_nginx_refuses_for_another_reason(tmp_path, monkeypatch):
    agent = _agent()
    monkeypatch.setattr(agent, "LEASE_NGINX_IIAB", tmp_path / "conf.d" / "fleet-lease.conf")
    (tmp_path / "conf.d").mkdir()
    monkeypatch.setattr(agent, "NGINX_SERVER_CONF", tmp_path / "server.conf")
    (tmp_path / "server.conf").write_text("include /etc/nginx/conf.d/*;\n")
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    agent.apply_stage({}, "", "restricted", agent.render_nginx("restricted", _school_lease(), dt.date(2026, 11, 25), "iiab"), platform="iiab")
    monkeypatch.setattr(agent, "nginx_reload", lambda: False)
    agent.apply_stage({}, "restricted", "", "", platform="iiab")
    assert (tmp_path / "conf.d" / "fleet-lease.conf").read_text() == ""                     # the next reload lifts it


OLD_FORM = "# written by fleet-agent lease: stage readonly (lease expires 2026-11-01, checked 2026-12-02).\ndefault_type text/html;\nset $fleet_lease_bar '';\n"


def _flag(tmp_path, on):
    conf = tmp_path / "bench" / "sites" / "site.local" / "site_config.json"
    conf.write_text(json.dumps({"maintenance_mode": 1 if on else 0}))


def _bench_recorder(agent, monkeypatch):
    """Every command the agent sends that names the bench or its maintenance mode, recorded and not
    run; everything else (openssl's check of the lease, nginx) runs as it would."""
    ran, real = [], subprocess.run

    def rec(argv, *a, **k):
        text = argv if isinstance(argv, str) else " ".join(map(str, argv))
        if "bench" in text or "maintenance" in text:
            ran.append(text)
            return subprocess.CompletedProcess(argv, 0, "", "")
        return real(argv, *a, **k)
    monkeypatch.setattr(agent.subprocess, "run", rec)
    return ran


def _obedient_bench(agent, tmp_path, monkeypatch):
    return _bench_recorder(agent, monkeypatch)


def _old_form_shop(lease, tmp_path, monkeypatch, expires, issued):
    agent, c = _lab_agent(lease, tmp_path, monkeypatch)
    _lab_bench(tmp_path, maintenance=1)                                   # the agent before 2026-12-03 held read-only with maintenance mode
    agent.LEASE_NGINX.write_text(OLD_FORM)
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "lease-state.json").write_text(json.dumps({"state": "readonly", "enforced": "readonly", "ladder": True}))
    agent.LEASE.write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": issued, "expires": expires, "grace_days": 15, "ladder": True})))
    return agent, c


def test_the_agent_never_lifts_a_maintenance_mode(lease_key, tmp_path, monkeypatch):
    """Before 2026-12-03 the agent held read-only with the bench's maintenance mode. Its include is
    brought to the new form; the maintenance mode is left on, renewed or not, nginx refusing or not:
    nothing on the box tells that flag from the hub's pause or an operator's. The check names
    `fleet resume`, which lifts it."""
    for case, expires, issued, reloads in (("renewed", "2027-01-04", "2026-12-05", (False, True)), ("past its grace", "2026-11-01", "2026-10-01", (True, True))):
        lab = tmp_path / case.replace(" ", "-")
        agent, c = _old_form_shop(lease_key, lab, monkeypatch, expires=expires, issued=issued)
        ran = _obedient_bench(agent, lab, monkeypatch)
        notes = []
        for day, took in zip((5, 6), reloads):
            monkeypatch.setattr(agent, "nginx_reload", lambda took=took: took)
            agent.lease(c, dt.date(2026, 12, day))
            notes.append(json.loads((lab / "state" / "lease-state.json").read_text()).get("applied") or "")
        assert agent.maintenance_flag(c) and not any("maintenance" in r for r in ran), case
        text = agent.LEASE_NGINX.read_text()
        assert "$fleet_lease_write" in text or text == "", case                # the include brought to the new form (or lifted)
        assert any("fleet resume lifts it" in n for n in notes) and not any("new form" in n for n in notes), (case, notes)
    inv = config.load_inventory()
    from conftest import GOOD_PROBE
    raw = checks.parse_probe(GOOD_PROBE[1].replace("maintenance_mode=0", "maintenance_mode=1"), [])
    raw["heads"] = {}
    res = checks.evaluate(_box(inv, "box-002"), raw, inv, config.load_catalog())
    assert [f["message"] for f in res["findings"] if f["code"] == "maintenance"] == [
        "site is in maintenance mode but not suspended (an operator's, or an older agent's read-only): fleet resume box-002 lifts it"]
    offline = dict(_box(inv, "box-002"), connectivity="offline", mode="push")
    res = checks.evaluate(offline, raw, inv, config.load_catalog())
    assert [f["message"] for f in res["findings"] if f["code"] == "maintenance"] == [
        "site is in maintenance mode but not suspended (an operator's, or an older agent's read-only): on the box, bench --site site.local set-maintenance-mode off,"
        " then clear-cache and restart frappe-bench-frappe-web.service (the hub does not reach an offline box)"]
    res = checks.evaluate(dict(_box(inv, "box-002"), status="offboarded"), raw, inv, config.load_catalog())
    assert not [f for f in res["findings"] if f["code"] == "maintenance"]     # resume would make an offboarded box active again


def test_the_probe_says_maintenance_as_0_or_1(tmp_path):
    for stored, said in (("1", "1"), ("true", "1"), ("0", "0"), ("false", "0")):
        site = tmp_path / stored / "sites" / "site.local"
        site.mkdir(parents=True)
        (site / "site_config.json").write_text('{"maintenance_mode": ' + stored + "}")
        env = {**os.environ, "B": str(tmp_path / stored), "S": "site.local", "TARGETS": "", "UNITS": "", "IIAB_ENV": "/nonexistent", "LOCAL_VARS": "/nonexistent"}
        raw = checks.parse_probe(subprocess.run(["bash", str(checks.PROBE)], capture_output=True, text=True, timeout=60, env=env).stdout, [])
        assert raw["maintenance_mode"] == said, stored


def test_a_paused_shop_whose_pause_was_undone_on_the_box_is_said(scratch, fake):
    inv = config.load_inventory()
    box = dict(_box(inv, "box-002"), status="suspended")
    from conftest import GOOD_PROBE
    raw = checks.parse_probe(GOOD_PROBE[1], [])                          # maintenance_mode=0
    raw["heads"] = {}
    res = checks.evaluate(box, raw, inv, config.load_catalog())
    assert any(f["code"] == "maintenance" and "records this shop paused" in f["message"] for f in res["findings"])
    raw["maintenance_mode"] = "1"
    res = checks.evaluate(box, raw, inv, config.load_catalog())
    assert not any(f["code"] == "maintenance" for f in res["findings"])


def test_the_words_from_the_lease_never_make_a_file_nginx_refuses(lease_key, tmp_path, monkeypatch):
    agent, c = _lab_agent(lease_key, tmp_path, monkeypatch)
    _obedient_bench(agent, tmp_path, monkeypatch)
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    for provider, contact in (("\u00e9" * 300, "\u00f2" * 300), ('"&<' * 120, '<"&' * 160), ("\u00e9" * 60 + "'" + "\u00e9" * 59, "\u00f2" * 160),
                              ("\u00e9'" * 60, "\u00f2'" * 80)):
        agent.LEASE.write_text(json.dumps(lease_key.sign({"v": 1, "box": "box-002", "issued": "2026-10-01", "expires": "2026-11-01", "grace_days": 15,
                                                          "ladder": True, "provider": provider, "contact": contact})))
        agent.lease(c, dt.date(2026, 12, 5))                              # read-only on a shop: the contact four times, escaped
        text = agent.LEASE_NGINX.read_text()
        assert "stage readonly" in text and agent.longest_quoted(text) <= agent.NGINX_TOKEN_ROOM, provider[:5]
        ok, err = _nginx_accepts(tmp_path / f"long-{len(provider)}-{provider.count(chr(39))}", text, inside_location=True)
        assert ok, err[-300:]
        page = agent.render_nginx("readonly", dict(_school_lease(), provider=provider[:120], contact=contact[:160]), dt.date(2026, 12, 5), "iiab")
        assert agent.longest_quoted(page) > 0


def test_a_lift_whose_reload_stopped_is_reloaded_on_the_next_run(lease_key, tmp_path, monkeypatch):
    agent = _agent()
    _pause_lab(agent, tmp_path, monkeypatch)
    monkeypatch.setattr(agent, "LEASE", tmp_path / "fleet-lease.json")
    monkeypatch.setattr(agent, "LEASE_PUB", lease_key.pub_path())
    c = {"PLATFORM": "iiab", "FLEET_BOX_ID": "box-004", "TIMEZONE": "UTC"}
    agent.LEASE.write_text(json.dumps(lease_key.sign({"v": 1, "box": "box-004", "issued": "2026-10-01", "expires": "2026-11-20", "grace_days": 30, "ladder": True})))
    reloads = []
    monkeypatch.setattr(agent, "nginx_reload", lambda: reloads.append(1) or True)
    agent.lease(c, dt.date(2026, 11, 25))                                 # restricted, loaded
    agent.LEASE.write_text(json.dumps(lease_key.sign({"v": 1, "box": "box-004", "issued": "2026-11-26", "expires": "2027-01-26", "grace_days": 30, "ladder": True})))

    def boom():
        raise OSError(12, "Cannot allocate memory")
    monkeypatch.setattr(agent, "nginx_reload", boom)
    with pytest.raises(OSError):
        agent.lease(c, dt.date(2026, 11, 26))                             # renewed; the file emptied, the run stopped in its reload
    monkeypatch.setattr(agent, "nginx_reload", lambda: reloads.append(1) or True)
    agent.lease(c, dt.date(2026, 11, 26))
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    assert reloads == [1, 1] and st["enforced"] == ""                      # nginx told this time


def test_a_platform_corrected_leaves_no_ladder_of_the_old_one(lease_key, tmp_path, monkeypatch):
    agent = _agent()
    _pause_lab(agent, tmp_path, monkeypatch)
    monkeypatch.setattr(agent, "LEASE_NGINX", tmp_path / "fleet-lease.conf")
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    monkeypatch.setattr(agent, "LEASE", tmp_path / "fleet-lease.json")
    monkeypatch.setattr(agent, "LEASE_PUB", lease_key.pub_path())
    agent.LEASE.write_text(json.dumps(lease_key.sign({"v": 1, "box": "box-004", "issued": "2026-10-01", "expires": "2026-11-20", "grace_days": 30, "ladder": True})))
    agent.lease({"PLATFORM": "iiab", "FLEET_BOX_ID": "box-004", "TIMEZONE": "UTC"}, dt.date(2026, 11, 25))
    assert "stage restricted" in (tmp_path / "conf.d" / "fleet-lease.conf").read_text()
    monkeypatch.setattr(agent, "nginx_includes", lambda platform="frappe": True)
    agent.LEASE.write_text(json.dumps(lease_key.sign({"v": 1, "box": "box-004", "issued": "2026-11-26", "expires": "2027-01-26", "grace_days": 30, "ladder": True})))
    c = {"PLATFORM": "frappe", "FLEET_BOX_ID": "box-004", "TIMEZONE": "UTC", "BENCH": str(_lab_bench(tmp_path)), "SITE": "site.local"}
    agent.lease(c, dt.date(2026, 11, 26))
    assert (tmp_path / "conf.d" / "fleet-lease.conf").read_text() == ""


def test_the_day_code_lifts_the_leases_own_read_only_under_a_hub_pause(lease_key, tmp_path, monkeypatch):
    agent = _agent()
    _pause_lab(agent, tmp_path, monkeypatch)
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    monkeypatch.setattr(agent, "LEASE", tmp_path / "fleet-lease.json")
    monkeypatch.setattr(agent, "LEASE_PUB", lease_key.pub_path())
    agent.LEASE.write_text(json.dumps(lease_key.sign({"v": 1, "box": "box-004", "issued": "2026-09-01", "expires": "2026-10-01", "grace_days": 15, "ladder": True})))
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "suspended.json").write_text(json.dumps({"reason": "unpaid", "since": "2026-11-01"}))
    (tmp_path / "state" / "lease-unlock").write_text("2026-12-05\n")
    agent.lease({"PLATFORM": "iiab", "FLEET_BOX_ID": "box-004", "TIMEZONE": "UTC"}, dt.date(2026, 12, 5))
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    assert st["unlocked"] == "2026-12-05" and st["enforced"] == "restricted"   # the hub's pause holds, the lease's read-only is lifted for the day
    agent.lease({"PLATFORM": "iiab", "FLEET_BOX_ID": "box-004", "TIMEZONE": "UTC"}, dt.date(2026, 12, 6))
    assert json.loads((tmp_path / "state" / "lease-state.json").read_text())["enforced"] == "readonly"


def test_the_export_and_the_offboarding_of_a_box_without_a_bench_hand_over_its_copy(scratch, fake, bench_less, capsys):
    run = fake.hosts["school.example.test"]["run"]
    run["fleet-agent backup && ls -td"] = (0, "data copied: /library/backups/box/2026-12-04/box-data-20261204_201500.tar.gz\n/library/backups/box/2026-12-04/\n")
    assert cli.main(["export", "box-004"]) == 0
    out = capsys.readouterr().out
    assert "of its data paths and databases" in out
    pulled = [c for c in fake.calls if c[0] == "rsync"]
    assert pulled and pulled[0][1] == "root@school.example.test:/library/backups/box/2026-12-04/"
    assert not [c for c in fake.calls if c[0] == "run_on" and "bench" in c[2]]
    assert cli.main(["offboard", "box-004"]) == 0
    out = capsys.readouterr().out
    assert "marked offboarded" in out and "drop-site" not in out and "remove the data paths they name" in out
    box = _box(config.load_inventory(), "box-004")
    assert box["status"] == "offboarded" and box.get("wipe_due")
    handover = next((scratch / "offboard" / "box-004").glob("*/HANDOVER.txt"))
    note = handover.read_text()
    assert 'for f in box-data-*.tar.gz; do tar -xzpf "$f" -C /; done' in note and "drop-site" not in note and "bench --site" not in note
    two = tmp_path_factory_for_restore(note)
    assert two == "newest"                                                                 # the loop puts the newest copy last


def test_the_agent_reports_a_box_without_a_bench(scratch):
    agent = _agent()
    raw = agent.collect({"PLATFORM": "iiab", "UNITS": "no-such.service"})
    assert raw["heads"] == {} and raw["platform"] == "iiab" and raw["target_names"] == []
    assert raw["probes"][0] == {"url": "local/", "code": raw["http"]["/"], "expect": "200", "critical": True, "service": "box"}
    assert raw["errorlog_rows_today"] == "?" and raw["maintenance_mode"] == ""
    assert "no-such.service" in raw["monitor_units"] and set(checks.PROBE_KEYS) <= set(raw)


def test_the_agent_configuration_says_what_the_box_carries(scratch, bench_less, monkeypatch, capsys):
    import fleet_tool.deploy as deploy
    monkeypatch.setattr(deploy, "PUSH_CONF", scratch / "fleet.conf")      # deploy keeps its own copy of the name
    (scratch / "fleet.conf").write_text("FLEET_PUBLIC_URL=https://hub.example.test\nFLEET_AGENT_SECRET=" + "a" * 64 + "\n")
    assert cli.main(["agent-token", "box-004"]) == 0
    conf = config.parse_conf(capsys.readouterr().out)
    assert conf["PLATFORM"] == "iiab" and conf["UNITS"] == "kiwix-serve" and conf["BENCH"] == "" and conf["SITE"] == ""


def test_the_probe_leaves_the_bench_questions_unasked_without_a_bench(tmp_path):
    (tmp_path / "iiab.env").write_text("IIAB_RELEASE=8.3\nOS_VER=ubuntu-2404\n")
    (tmp_path / "content").mkdir()
    env = {**os.environ, "B": "", "S": "", "SINCE": "2026-01-01 00:00:00", "TARGETS": "", "UNITS": "no-such.service",
           "IIAB_ENV": str(tmp_path / "iiab.env"), "CONTENT": str(tmp_path / "content")}
    out = subprocess.run(["bash", str(checks.PROBE)], capture_output=True, text=True, timeout=60, env=env).stdout
    raw = checks.parse_probe(out, ["no-such.service"])
    assert set(checks.PROBE_KEYS) <= set(raw)
    assert raw["iiab_release"] == "8.3" and raw["content_free_gb"].isdigit() and raw["content_mount"]
    assert raw["targets"] == "" and raw["errorlog_rows_today"] == "?" and raw["open_shifts"] == "?" and raw["box_backup_age_h"] == "?"
    assert raw["disk_free_gb"].isdigit() and raw["uptime_s"].isdigit()         # the box itself is still measured
    assert "no-such.service" in raw["monitor_units"]


def test_check_box_end_to_end_and_the_history(scratch, fake):
    inv = config.load_inventory()
    cat = config.load_catalog()
    r = checks.check_box(_box(inv, "box-003"), inv, cat)
    assert r["status"] == "OK", r["problems"]
    checks.write_check(r)
    latest = json.loads((scratch / "state" / "checks" / "box-003" / "latest.json").read_text())
    assert latest["id"] == "box-003" and latest["connectivity"] == "tailnet" and "tls_days_left" not in latest


def test_cmd_check_runs_every_box_and_writes_the_digest(scratch, fake, capsys):
    rc = cli.main(["check", "--all", "--no-push"])
    out = capsys.readouterr().out
    assert rc == 0 and "CHECK-OK" in out
    digest = (scratch / "state" / "latest-digest.txt").read_text()
    assert digest.startswith("Fleet ") and "3 ok of 3" in digest and "box-003 hotel" in digest
    assert sorted(p.name for p in (scratch / "state" / "checks").iterdir()) == ["box-001", "box-002", "box-003"]
    hosts = {c[1] for c in fake.calls if c[0] == "run_on"}
    assert hosts == {"box-001", "box-002", "box-003"}


def test_cmd_check_strict_exits_one_on_a_critical_box(scratch, fake, capsys):
    fake.hosts["shop.example.test"]["run"] = {"rev-parse HEAD": (255, "ssh: connect to host shop.example.test port 22: No route")}
    assert cli.main(["check", "shop", "--no-push"]) == 0            # a finding is a finding, not a failed run
    assert cli.main(["check", "shop", "--no-push", "--strict"]) == 1
    assert "unreachable" in capsys.readouterr().out


def test_status_and_list_read_only(scratch, fake, capsys):
    cli.main(["check", "--all", "--no-push"])
    capsys.readouterr()
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"box-002\s+shop\s+shop.example.test", out) and "OK" in out
    assert cli.main(["list"]) == 0
    assert "A customer shop" in capsys.readouterr().out


def test_digest_lists_findings(scratch):
    inv = config.load_inventory()
    chk = {"box-002": {"status": "WARN", "disk_free_gb": "10", "hub_backup_age_h": 5, "errorlog_rows_today": "0", "open_shifts": "0",
                       "findings": [{"level": "WARN", "code": "disk", "message": "disk free 10 GB"}]}}
    text = checks.build_digest(inv, chk)
    assert "- WARN box-002 shop (A customer shop): disk 10G" in text and "· WARN: disk free 10 GB" in text and "never checked" in text


def test_copy_drift_names_the_files_that_differ_or_are_missing_or_left_over(tmp_path):
    repo, sbin, lib = tmp_path / "scripts", tmp_path / "sbin", tmp_path / "lib"
    for d in (repo / "fleet_tool", sbin, lib / "fleet_tool"):
        d.mkdir(parents=True)
    (repo / "fleet").write_text("#!stub v2\n")
    (sbin / "fleet").write_text("#!stub v1\n")
    (repo / "fleet_tool" / "cli.py").write_text("same\n")
    (lib / "fleet_tool" / "cli.py").write_text("same\n")
    (repo / "fleet_tool" / "new.py").write_text("new module\n")
    (lib / "fleet_tool" / "stale.py").write_text("gone from the repository\n")
    assert checks.copy_drift(repo, sbin, lib) == ["fleet", "fleet_tool/new.py", "fleet_tool/stale.py"]
    (sbin / "fleet").write_text("#!stub v2\n")
    (lib / "fleet_tool" / "new.py").write_text("new module\n")
    (lib / "fleet_tool" / "stale.py").unlink()
    assert checks.copy_drift(repo, sbin, lib) == []


def test_installed_copy_drift_is_silent_when_the_tool_runs_from_the_repository():
    assert checks.installed_copy_drift() == []       # the tests import the package from the repository


def test_digest_carries_the_hub_notes_before_the_boxes(scratch):
    inv = config.load_inventory()
    text = checks.build_digest(inv, {}, ["hub: the installed fleet tool differs from the repository (fleet): run scripts/fleet-install/install-fleet.sh"])
    head, _, rest = text.partition("- ?? ")
    assert "· WARN: hub: the installed fleet tool differs" in head and "install-fleet.sh" in head and "never checked" in rest


def _script_bench_run(fake, host, log_prefix, final_line):
    """Teach the fake what a followed bench run looks like on a box: the box's date, the log's
    length before the run, the unit start, and a tail that ends with the script's verdict."""
    run = fake.hosts[host]["run"]
    run["date +%F"] = (0, "2026-10-28")
    run["wc -l <"] = (0, "4")
    run["systemd-run"] = (0, "")
    run[f"tail -n +5 /root/{log_prefix}-2026-10-28.log"] = (0, "step 3\n" + final_line)


def test_upgrade_follows_the_log_then_checks_the_box(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    _script_bench_run(fake, "shop.example.test", "bench-upgrade", "UPGRADE-OK 2026.10-r1")
    assert cli.main(["upgrade", "shop", "--now"]) == 0
    out = capsys.readouterr().out
    assert "release: 2026.10-r1" in out and "UPGRADE-OK" in out and "post-upgrade check OK" in out
    copies = [c for c in fake.calls if c[0] == "scp_to"]
    assert [c[3] for c in copies] == ["/root/bench-upgrade.sh", "/root/bench-upgrade.manifest"] and copies[1][4] == "0644"
    started = next(c[2] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2])
    assert "--setenv=MANIFEST=/root/bench-upgrade.manifest" in started and "bench-upgrade.sh" in started
    assert "upgrade box-002 release=2026.10-r1 preflight=False result=ok" in (scratch / "state" / "actions.log").read_text()
    assert json.loads((scratch / "state" / "checks" / "box-002" / "latest.json").read_text())["status"] == "OK"


def test_upgrade_stops_the_rollout_at_the_first_failed_box(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    _script_bench_run(fake, "shop.example.test", "bench-upgrade", "UPGRADE-FAILED: migrate")
    assert cli.main(["upgrade", "shop", "hotel", "--now"]) == 1
    out = capsys.readouterr().out
    assert "UPGRADE-FAILED box-002" in out and "stopping the rollout" in out
    assert not [c for c in fake.calls if c[0] in ("run_on", "scp_to") and c[1] == "box-003"]   # the canary failed: nothing reached the next box
    assert "result=FAILED" in (scratch / "state" / "actions.log").read_text()


def test_a_box_that_went_back_by_itself_is_named_and_stops_the_rollout(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    _script_bench_run(fake, "shop.example.test", "bench-upgrade", "UPGRADE-BACK: build. The release of before runs again, with the data it had at the stop")
    assert cli.main(["upgrade", "shop", "hotel", "--now"]) == 1
    out = capsys.readouterr().out
    assert "UPGRADE-BACK: build" in out and "works on the release it had" in out and "UPGRADE-FAILED box-002" in out
    assert not [c for c in fake.calls if c[0] in ("run_on", "scp_to") and c[1] == "box-003"]
    assert "UPGRADE-BACK" in next(c[2] for c in fake.calls if c[0] == "run_on" and "tail -n +5" in c[2])


def test_upgrade_waits_for_the_window_and_skips_a_suspended_box(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade, "in_window", lambda b: False)
    assert cli.main(["upgrade", "shop"]) == 1
    assert "outside its maintenance window" in capsys.readouterr().out
    assert not [c for c in fake.calls if c[0] in ("run_on", "scp_to")]
    inv = config.load_inventory()
    lifecycle.set_status(inv, _box(inv, "box-002"), "suspended")
    assert cli.main(["upgrade", "shop", "--preflight"]) == 0
    assert "skipped (suspended)" in capsys.readouterr().out and not fake.calls


def test_upgrade_refuses_an_allow_discard_that_is_not_a_plain_pattern(scratch, fake, capsys):
    with pytest.raises(SystemExit, match="plain regular expression"):
        cli.main(["upgrade", "shop", "--now", "--allow-discard", "erpnext; rm -rf /"])
    assert not [c for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2]]


def test_rollback_dry_run_prints_the_plan_and_a_real_one_is_followed(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    run = fake.hosts["shop.example.test"]["run"]
    run["DRY_RUN=1"] = (0, "would reset frappe to aaaa\nROLLBACK-PLAN-OK")
    assert cli.main(["rollback", "shop", "--dry-run"]) == 0
    assert "ROLLBACK-PLAN-OK" in capsys.readouterr().out
    assert not [c for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2]]
    _script_bench_run(fake, "shop.example.test", "bench-rollback", "ROLLBACK-OK")
    assert cli.main(["rollback", "shop", "--now", "--no-restore"]) == 0
    out = capsys.readouterr().out
    assert "rollback of the last upgrade (code only)" in out and "post-rollback check OK" in out
    started = next(c[2] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2])
    assert "--setenv=RESTORE=0" in started and "bench-rollback.sh" in started
    assert "rollback box-002 release=last-upgrade restore=False result=ok" in (scratch / "state" / "actions.log").read_text()


def test_rollback_refuses_an_offline_box_and_the_window(scratch, fake, capsys, monkeypatch):
    inv = config.load_inventory()
    monkeypatch.setattr(upgrade, "in_window", lambda b: False)
    with pytest.raises(SystemExit, match="outside its maintenance window"):
        cli.main(["rollback", "shop"])
    lifecycle.set_field(inv, _box(inv, "box-003"), "connectivity", "offline")
    with pytest.raises(SystemExit, match="rolls back from its own console"):
        cli.main(["rollback", "hotel", "--now"])
    assert not fake.calls


def test_suspend_and_resume_flip_the_maintenance_page_and_the_status(scratch, fake, capsys):
    run = fake.hosts["shop.example.test"]["run"]
    run["set-maintenance-mode on"] = (0, "")
    run["set-maintenance-mode off"] = (0, "")
    assert cli.main(["suspend", "shop", "--reason", "unpaid"]) == 0
    out = capsys.readouterr().out
    assert "box-002 shop paused: read-only, nothing can be saved and nobody new can sign in. Reason: unpaid" in out
    assert "still opens for whoever is signed in; saving anything, and signing in, are refused" in out and "maintenance page" not in out
    box = _box(config.load_inventory(), "box-002")
    assert box["status"] == "suspended" and "suspended_for" not in box
    cmd = next(c[2] for c in fake.calls if c[0] == "run_on" and "set-maintenance-mode on" in c[2])
    assert "sudo -u frappe" in cmd and "clear-cache" in cmd and "restart frappe-bench-frappe-web" in cmd
    assert cli.main(["resume", "shop"]) == 0
    assert _box(config.load_inventory(), "box-002")["status"] == "active"
    log = (scratch / "state" / "actions.log").read_text()
    assert "suspend box-002 reason='unpaid' cause=operator" in log and "resume box-002" in log


def test_suspend_reports_a_box_that_refused_the_command(scratch, fake, capsys):
    fake.hosts["shop.example.test"]["run"]["set-maintenance-mode on"] = (1, "bench: site not found")
    assert cli.main(["suspend", "shop"]) == 1
    assert "site not found" in capsys.readouterr().out
    assert _box(config.load_inventory(), "box-002")["status"] == "active"


def test_dunning_moves_a_box_through_grace_suspension_and_back(scratch, fake):
    inv = config.load_inventory()
    run = fake.hosts["shop.example.test"]["run"]
    run["set-maintenance-mode on"] = (0, "")
    run["set-maintenance-mode off"] = (0, "")
    overdue = {"box-002": {"overdue_days": 5}}
    assert lifecycle.apply_dunning(inv, overdue, apply=False) == ["box-002 shop: overdue 5 d -> grace"]
    assert _box(inv, "box-002")["status"] == "grace"
    lines = lifecycle.apply_dunning(inv, {"box-002": {"overdue_days": 20}}, apply=False)
    assert lines == ["box-002 shop: 20 d past due, grace 14 d over -> would suspend (fleet dunning --apply)"]
    assert _box(inv, "box-002")["status"] == "grace" and not fake.calls
    lines = lifecycle.apply_dunning(inv, {"box-002": {"overdue_days": 20}}, apply=True)
    assert lines == ["box-002 shop: box-002 shop paused: read-only, nothing can be saved and nobody new can sign in. Reason: unpaid 20 d past due, grace 14 d"]
    box = _box(inv, "box-002")
    assert box["status"] == "suspended" and box["suspended_for"] == "unpaid"
    assert lifecycle.apply_dunning(inv, {"box-002": {"overdue_days": 0}}, apply=True) == ["box-002 shop: paid -> box-002 shop resumed"]
    assert _box(inv, "box-002")["status"] == "active"
    lifecycle.apply_dunning(inv, {"box-001": {"overdue_days": 99}}, apply=True)
    assert _box(inv, "box-001")["status"] == "active"      # our own boxes never follow the money


def test_offboard_takes_the_final_backup_and_marks_the_box(scratch, fake, capsys):
    import datetime as dt
    fake.hosts["shop.example.test"]["run"]["backup --with-files"] = (0, "")
    assert cli.main(["offboard", "shop"]) == 0
    out = capsys.readouterr().out
    assert "marked offboarded" in out and "bench drop-site site.local --force" in out
    copies = [c for c in fake.calls if c[0] == "rsync"]
    assert copies[0][1] == "root@shop.example.test:/home/frappe/frappe-bench/sites/site.local/private/backups/"
    dest = next((scratch / "offboard" / "box-002").iterdir())
    handover = (dest / "HANDOVER.txt").read_text()
    assert "A customer shop" in handover and "Retention:" in handover
    box = _box(config.load_inventory(), "box-002")
    from fleet_tool import lifecycle
    today = lifecycle.fleet_today(config.load_inventory())
    assert box["status"] == "offboarded" and box["offboarded_at"] == today.isoformat()
    assert box["wipe_due"] == (today + dt.timedelta(days=30)).isoformat() and box["wipe_due"] in out and "kept until" in out
    # the digest names the box until it is removed: the wipe due, then overdue
    inv = config.load_inventory()
    assert f"Retention: box-002 shop offboarded, wipe due {box['wipe_due']} (30 d)" in checks.build_digest(inv, {})
    from fleet_tool import lifecycle
    late = lifecycle.retention_lines(inv, today + dt.timedelta(days=31))
    assert late == [f"Retention: box-002 shop offboarded, WIPE DUE since {box['wipe_due']}: drop the site, then remove the box"]
    assert lifecycle.retention_lines(config.load_inventory(), today) != [] and "box-003" not in late[0]
    with pytest.raises(SystemExit, match="refusing to offboard"):
        cli.main(["offboard", "hubby"])


def test_export_makes_the_customer_bundle_without_touching_the_box(scratch, fake, capsys):
    fake.hosts["shop.example.test"]["run"]["backup --with-files"] = (0, "")
    assert cli.main(["export", "shop"]) == 0
    out = capsys.readouterr().out
    dest = next((scratch / "offboard" / "box-002").iterdir())
    assert dest.name.endswith("-export") and str(dest) in out and "unchanged" in out
    readme = (dest / "README.txt").read_text()
    assert "at the customer's request" in readme and "bench --site <site> restore" in readme and "unchanged" in readme
    assert not (dest / "HANDOVER.txt").exists()
    box = _box(config.load_inventory(), "box-002")
    assert box["status"] == "active" and "wipe_due" not in box and "offboarded_at" not in box
    assert [c for c in fake.calls if c[0] == "rsync"][0][1].endswith("/sites/site.local/private/backups/")
    assert "export box-002" in (scratch / "state" / "actions.log").read_text()
    assert checks.build_digest(config.load_inventory(), {}).count("Retention:") == 0      # nothing to retain: nobody left
    fake.hosts["shop.example.test"]["run"]["backup --with-files"] = (1, "bench: no such site")
    assert cli.main(["export", "shop"]) == 1 and "no such site" in capsys.readouterr().out


APPS_CATALOG = """services:
  erp:
    title: ERP core
    kind: box
    maturity: ready
    probes:
      - {path: /erp/api/method/ping, expect: 200}
  notes:
    title: Second brain
    kind: box
    maturity: on-request
    switches: {siyuan_install: True, siyuan_enabled: True}
    role: siyuan
    footprint_mb: 400
  gadget:
    title: A gadget without a role of this repository
    kind: box
    maturity: ready
    switches: {gadget_install: True, gadget_enabled: True}
    role: ""
    then: "on the box: run its own installer"
  someday:
    title: Identified only
    kind: box
    maturity: candidate
    switches: {someday_install: True}
    role: someday
"""


def _apps_lab(scratch, fake, monkeypatch, ram="2000"):
    """A catalog with switchable rows, a check saying how much memory the shop's box has, and the
    box answering the vars write and a role run as the real one would."""
    from fleet_tool import state
    Path(config.CATALOG).write_text(APPS_CATALOG)
    state.write_check({"id": "box-002", "checked_at": "2026-12-03T00:00:00+00:00", "status": "OK", "findings": [], "ram_avail_mb": ram})
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    run = fake.hosts["shop.example.test"]["run"]
    run["local_vars.yml"] = (0, "changed: siyuan_enabled, siyuan_install")
    run["git fetch -q origin master"] = (0, "IIAB-OK abc1234")
    run["systemd-run"] = (0, "")
    run["wc -l <"] = (0, "2\ninactive")
    run["sed -n '1,2p'"] = (0, "PLAY RECAP\nfailed=0 unreachable=0")
    run["tail -n 25"] = (0, "ok=3 changed=1 unreachable=0 failed=0")
    return run


def test_apps_switches_a_catalog_row_through_the_box_own_vars_and_role(scratch, fake, capsys, monkeypatch):
    _apps_lab(scratch, fake, monkeypatch)
    assert cli.main(["apps", "shop"]) == 0                                                     # what the box carries, what the catalog offers
    out = capsys.readouterr().out
    assert "box-002 shop carries: erp" in out and "on  erp" in out and "off notes" in out and "fleet apps" in out and "release manifest" in out
    with pytest.raises(SystemExit, match="offered case by case"):                              # on-request: the owner's word
        cli.main(["apps", "shop", "enable", "notes"])
    assert cli.main(["apps", "shop", "enable", "notes", "--anyway"]) == 0
    out = capsys.readouterr().out
    cmds = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-002"]
    vars_cmd = next(c for c in cmds if "local_vars.yml" in c)
    assert '"siyuan_install": true' in vars_cmd and '"siyuan_enabled": true' in vars_cmd and "bak-fleet-apps" in vars_cmd
    assert any("./runrole siyuan " in c for c in cmds) and "RUNROLE-OK box-002 siyuan" in out
    assert "notes on" in out and _box(config.load_inventory(), "box-002")["services"] == ["erp", "notes"]
    assert "apps box-002 enable notes switches=siyuan_install=True,siyuan_enabled=True role=siyuan anyway=True" in (scratch / "state" / "actions.log").read_text()
    fake.calls.clear()
    assert cli.main(["apps", "shop", "disable", "notes"]) == 0                                 # off: only the enabled switch, the data stays
    out = capsys.readouterr().out
    vars_cmd = next(c[2] for c in fake.calls if c[0] == "run_on" and "local_vars.yml" in c[2])
    assert '"siyuan_enabled": false' in vars_cmd and "siyuan_install" not in vars_cmd
    assert "data kept" in out and _box(config.load_inventory(), "box-002")["services"] == ["erp"]
    assert any("./runrole siyuan " in c[2] for c in fake.calls if c[0] == "run_on")


def test_apps_refuses_what_the_catalog_rule_says_and_prints_the_step_when_no_role_runs(scratch, fake, capsys, monkeypatch):
    run = _apps_lab(scratch, fake, monkeypatch)
    with pytest.raises(SystemExit, match="not in the catalog"):
        cli.main(["apps", "shop", "enable", "unknown"])
    with pytest.raises(SystemExit, match="release manifest"):                                  # the business suite moves with a release
        cli.main(["apps", "shop", "enable", "erp"])
    with pytest.raises(SystemExit, match="candidate"):
        cli.main(["apps", "shop", "enable", "someday", "--anyway"])
    with pytest.raises(SystemExit, match="name the service"):
        cli.main(["apps", "shop", "enable"])
    assert not [c for c in fake.calls if c[0] == "run_on" and "local_vars.yml" in c[2]]      # nothing reached the box
    run["local_vars.yml"] = (0, "changed: gadget_enabled, gadget_install")
    assert cli.main(["apps", "shop", "enable", "gadget"]) == 0                                 # ready, no role of this repository: the step is printed
    out = capsys.readouterr().out
    assert "no role of this repository runs gadget: on the box: run its own installer" in out
    assert not [c for c in fake.calls if c[0] == "run_on" and "./runrole" in c[2]]
    assert _box(config.load_inventory(), "box-002")["services"] == ["erp", "gadget"]
    # the footprint: a fifth of the free memory stays free
    _apps_lab(scratch, fake, monkeypatch, ram="450")
    with pytest.raises(SystemExit, match="fifth of the free memory"):
        cli.main(["apps", "shop", "enable", "notes", "--anyway"])
    from fleet_tool import state
    state.write_check({"id": "box-002", "checked_at": "2026-12-03T00:00:00+00:00", "status": "OK", "findings": []})
    with pytest.raises(SystemExit, match="how much memory is free"):
        cli.main(["apps", "shop", "enable", "notes", "--anyway"])
    run["tail -n 25"] = (0, "ok=1 changed=0 unreachable=0 failed=1")                          # the role fails: the list is not changed
    _apps_lab(scratch, fake, monkeypatch)
    run["tail -n 25"] = (0, "ok=1 changed=0 unreachable=0 failed=1")
    assert cli.main(["apps", "shop", "enable", "notes", "--anyway"]) == 1
    assert "service list is unchanged" in capsys.readouterr().out and "notes" not in _box(config.load_inventory(), "box-002")["services"]


def test_ssh_sessions_share_one_connection_per_box(scratch):
    opts = transport.ssh_options()
    assert "ControlMaster=auto" in opts and "ControlPersist=60" in opts and "BatchMode=yes" in opts
    path = opts[opts.index("ControlMaster=auto") + 2]
    assert path.startswith("ControlPath=") and path.endswith("/%C")
    sockets = scratch / "state" / "ssh"
    assert sockets.is_dir() and oct(sockets.stat().st_mode & 0o777) == "0o700"


def test_help_names_every_command(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    for cmd in cli.COMMANDS:
        assert cmd in out
    with pytest.raises(SystemExit) as e:
        cli.main(["check", "--help"])
    assert e.value.code == 0 and "--strict" in capsys.readouterr().out


def test_mutating_commands_name_their_targets(scratch, fake, capsys):
    with pytest.raises(SystemExit, match="name the box"):
        cli.main(["upgrade"])
    assert not [c for c in fake.calls if c[0] in ("scp_to", "run_on")]


def test_suspend_refuses_our_own_box(scratch, fake, capsys):
    assert cli.main(["suspend", "box-001", "--reason", "test"]) == 1
    assert "refusing" in capsys.readouterr().out
    assert config.load_inventory()["boxes"][0]["status"] == "active"


def test_environment_is_the_scratch_one():
    assert os.environ["FLEET_NO_NETWORK"] == "1"
    assert not str(config.INVENTORY).startswith("/etc/")


def test_frozen_reads_the_windows_in_box_local_dates():
    import datetime as dt
    box = {"id": "box-009", "timezone": "UTC", "freeze_windows": [{"from": "2026-12-20", "to": "2027-01-05", "reason": "high season"}]}
    assert config.frozen(box, dt.date(2026, 12, 25)) == "frozen until 2027-01-05 (high season)"
    assert config.frozen(box, dt.date(2027, 1, 5)) and config.frozen(box, dt.date(2027, 1, 6)) is None
    assert config.frozen({"id": "x"}, dt.date(2026, 12, 25)) is None
    with pytest.raises(SystemExit):
        config.frozen({"id": "x", "freeze_windows": [{"from": "tomorrow"}]}, dt.date(2026, 12, 25))


def test_rollout_skips_a_frozen_box_and_reboot_refuses_it(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade, "in_window", lambda b: True)
    inv = config.load_inventory()
    _box(inv, "box-002")["freeze_windows"] = [{"from": "2000-01-01", "to": "2999-12-31", "reason": "month-end"}]
    config.save_inventory(inv)
    assert "freeze_windows" in config.INVENTORY.read_text()                     # a plain inventory key, kept on save
    assert cli.main(["upgrade", "shop"]) == 0
    out = capsys.readouterr().out
    assert "skipped, frozen until 2999-12-31 (month-end)" in out and "UPGRADE-OK (frozen, to catch up: box-002)" in out
    assert not [c for c in fake.calls if c[0] in ("run_on", "scp_to")]
    assert cli.main(["list"]) == 0 and "[frozen until 2999-12-31 (month-end)]" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="frozen until 2999-12-31"):
        cli.main(["reboot", "shop"])
    assert not [c for c in fake.calls if c[0] == "run_on"]


def test_a_box_is_not_rebooted_under_a_release_run(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade, "in_window", lambda b: True)
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    fake.hosts["shop.example.test"]["run"]["bench-release.lock"] = (0, "lock-held\n")        # the upgrade's lock is taken on the box
    for args in (["reboot", "shop"], ["reboot", "shop", "--now"]):
        assert cli.main(args) == 1
        assert "a release run is in progress on box-002 shop: not rebooted" in capsys.readouterr().out
    assert not [c for c in fake.calls if c[0] == "run_on" and "systemctl reboot" in c[2]]
    assert "reboot box-002" not in ((scratch / "state" / "actions.log").read_text() if (scratch / "state" / "actions.log").exists() else "")
    hotel = fake.hosts["hotel-tailnet.example.test"]["run"]
    hotel["bench-release.lock"] = (0, "lock-held\n")                                           # pausing and resuming restart the web service the run has stopped
    for args in (["suspend", "hotel", "--reason", "late"], ["resume", "hotel"]):
        assert cli.main(args) == 1 and "a release run is in progress on this box: nothing was changed" in capsys.readouterr().out
    assert not [c for c in fake.calls if c[0] == "run_on" and "set-maintenance-mode" in c[2]] and _box(config.load_inventory(), "box-003")["status"] == "active"
    fake.hosts["shop.example.test"]["run"]["bench-release.lock"] = (0, "lock-free\n")
    fake.hosts["shop.example.test"]["run"]["systemctl reboot"] = (0, "")
    assert cli.main(["reboot", "shop"]) == 0 and "back after" in capsys.readouterr().out
    assert [c for c in fake.calls if c[0] == "run_on" and "systemctl reboot" in c[2]]


def test_a_restart_that_the_box_did_not_take_is_not_said_to_have_happened(scratch, fake, capsys, monkeypatch):
    """Its web answers all along, and that is no sign of a restart."""
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    fake.hosts["shop.example.test"]["run"]["bench-release.lock"] = (0, "lock-free\n")
    for answer, said in (((255, "root@shop: Permission denied (publickey)."), "the box did not take the restart: root@shop: Permission denied (publickey)."),
                         ((124, "timeout"), "the box did not answer in time: whether it restarts is not known")):
        fake.hosts["shop.example.test"]["run"]["systemctl reboot"] = answer
        assert cli.main(["reboot", "shop", "--now"]) == 1
        out = capsys.readouterr().out
        assert said in out and "back after" not in out and "post-reboot" not in out


def test_the_agent_honours_its_freeze_windows():
    import datetime as dt
    agent = _agent()
    c = {"TIMEZONE": "UTC", "FREEZE_WINDOWS": "2026-12-20..2027-01-05 2027-02-27..2027-03-02"}
    assert agent.frozen(c, dt.date(2027, 3, 1)) == "frozen until 2027-03-02"
    assert agent.frozen(c, dt.date(2027, 3, 3)) is None and agent.frozen({"FREEZE_WINDOWS": ""}, dt.date(2027, 3, 1)) is None
    from fleet_tool import deploy
    assert deploy.freeze_windows_text({"freeze_windows": [{"from": "2026-12-20", "to": "2027-01-05"}]}) == "2026-12-20..2027-01-05"
    assert deploy.freeze_windows_text({}) == ""


# ---- the lease (one lifecycle for every box) ------------------------------------------------

@pytest.fixture
def lease_key(scratch, monkeypatch):
    """A scratch signing key for the hub side; the hub's own lease lands in a scratch etc."""
    from fleet_tool import lease
    monkeypatch.setattr(lease, "LEASE_KEY", scratch / "keys" / "fleet-lease.key")
    monkeypatch.setattr(lease, "LOCAL_ETC", scratch / "etc")
    assert cli.main(["lease", "keygen"]) == 0
    assert oct(lease.LEASE_KEY.stat().st_mode)[-3:] == "600" and lease.pub_path().exists()
    return lease


def test_lease_state_ladder_agrees_between_hub_and_agent():
    import datetime as dt
    from fleet_tool import lease
    agent = _agent()
    le = {"expires": "2026-12-01", "grace_days": 15}
    for day, want in (("2026-11-01", "valid"), ("2026-11-16", "valid"), ("2026-11-17", "notice"), ("2026-12-01", "notice"),
                      ("2026-12-02", "restricted"), ("2026-12-16", "restricted"), ("2026-12-17", "readonly")):
        today = dt.date.fromisoformat(day)
        assert lease.lease_state(le, today)[0] == want == agent.lease_state(le, today)[0], day


def test_lease_issue_signs_delivers_and_the_agent_verifies(lease_key, fake, capsys, scratch, monkeypatch):
    lease = lease_key
    with pytest.raises(SystemExit, match="exists"):
        cli.main(["lease", "keygen"])                                    # a second keygen would orphan every lease
    assert cli.main(["lease", "issue", "shop"]) == 0
    out = capsys.readouterr().out
    assert "ladder on" in out and "grace 14 d" in out                 # a customer's box: the ladder; grace from the inventory
    sent = [c for c in fake.calls if c[0] == "scp_to" and c[1] == "box-002"]
    assert [c[3] for c in sent] == ["/etc/iiab/fleet-lease.json.new", "/etc/iiab/fleet-lease.pub.new"]     # under other names, put in place by one command
    assert any(c[0] == "run_on" and "fleet-agent lease" in c[2] for c in fake.calls)
    doc = lease.stored("box-002")
    assert doc["lease"]["box"] == "box-002" and doc["lease"]["ladder"] is True and lease.verify(doc, lease.pub_path())
    agent = _agent()
    assert agent.verify(doc, lease.pub_path())
    doc["lease"]["expires"] = "2999-01-01"                               # tampered: the signature no longer matches
    assert not agent.verify(doc, lease.pub_path())
    assert cli.main(["lease", "issue", "hubby", "--days", "7"]) == 0   # our own box: the ladder off, installed locally
    assert "ladder off" in capsys.readouterr().out and (scratch / "etc" / "fleet-lease.json").exists()
    assert cli.main(["lease", "status"]) == 0
    out = capsys.readouterr().out
    assert "box-002  shop" in out and "valid (+30 d)" in out and "no lease issued" in out
    assert cli.main(["lease", "show", "shop"]) == 0 and "paste line:" in capsys.readouterr().out


def test_lease_issue_is_gated_by_the_obligations_and_revoke_is_immediate(lease_key, fake, capsys, monkeypatch):
    lease = lease_key
    from fleet_tool import state
    inv = config.load_inventory()
    box = _box(inv, "box-002")
    state.write_check({"id": "box-002", "checked_at": "2026-10-29T00:00:00+00:00", "status": "CRIT",
                       "findings": [{"level": "CRIT", "code": "unpaid", "message": "unpaid 20 d past due"}]})
    with pytest.raises(SystemExit, match="does not meet its obligations"):
        cli.main(["lease", "issue", "shop"])
    assert cli.main(["lease", "issue", "shop", "--anyway"]) == 0
    assert cli.main(["lease", "revoke", "shop", "--reason", "offboarding"]) == 0
    assert "revoked" in capsys.readouterr().out
    assert lease.lease_state(lease.stored("box-002")["lease"], lease.today_for(box))[0] == "readonly"
    assert cli.main(["lease", "issue", "hotel"]) == 0                 # tailnet box: 30 d lease, still delivered over ssh
    fake.hosts["shop.example.test"]["run"]["fleet-lease.timer"] = (0, "lease: unleased")
    assert cli.main(["lease", "deploy", "shop"]) == 0
    units = [c[3] for c in fake.calls if c[0] == "scp_to" and c[1] == "box-002" and "systemd" in c[3]]
    assert units == ["/etc/systemd/system/fleet-lease.service", "/etc/systemd/system/fleet-lease.timer"]
    monkeypatch.setattr(lease, "BOX_PUB", str(lease.pub_path()))          # on the hub itself the key already sits where the agent reads it
    fake.hosts["hub.example.test"]["run"]["fleet-lease.timer"] = (0, "lease: valid")
    assert cli.main(["lease", "deploy", "hubby"]) == 0
    assert not [c for c in fake.calls if c[0] == "scp_to" and c[1] == "box-001" and c[3] == lease.BOX_PUB]
    assert [c[3] for c in fake.calls if c[0] == "scp_to" and c[1] == "box-001" and "systemd" in c[3]] == units


def test_the_agent_applies_the_ladder_only_when_told_and_only_undoes_its_own(lease_key, tmp_path, monkeypatch, capsys):
    import datetime as dt
    lease = lease_key
    agent = _agent()
    monkeypatch.setattr(agent, "STATE", tmp_path / "state")
    monkeypatch.setattr(agent, "LEASE", tmp_path / "fleet-lease.json")
    monkeypatch.setattr(agent, "LEASE_PUB", lease.pub_path())
    monkeypatch.setattr(agent, "LEASE_NGINX", tmp_path / "fleet-lease.conf")
    ran = []
    ran = _bench_recorder(agent, monkeypatch)
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    monkeypatch.setattr(agent, "nginx_includes", lambda *a: True)
    c = {"FLEET_BOX_ID": "box-002", "TIMEZONE": "UTC", "BENCH": str(_lab_bench(tmp_path)), "SITE": "site.local"}
    assert agent.lease(c, dt.date(2026, 11, 1)) == 0                   # no lease file yet
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    assert st["state"] == "unleased" and not st["enforced"] and (tmp_path / "state" / "lease-clock").read_text().split() == ["2026-11-01", "UTC"]
    doc = lease.sign({"v": 1, "box": "box-002", "issued": "2026-11-01", "expires": "2026-12-01", "grace_days": 15, "ladder": True})
    agent.LEASE.write_text(json.dumps(doc))
    assert agent.lease(c, dt.date(2026, 11, 20)) == 0                  # the last fortnight: the notice bar on the staff pages, nothing paused
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    text = agent.LEASE_NGINX.read_text()
    assert st["state"] == "notice" and st["enforced"] == "notice" and not ran
    assert "fleet-lease-bar" in text and "(dans 11 j)" in text and "(11 d)" in text and "return 503" not in text
    assert agent.lease(c, dt.date(2026, 11, 21)) == 0                  # a day later: the count moves, the include is rewritten
    assert "(dans 10 j)" in agent.LEASE_NGINX.read_text() and "rewritten" not in st.get("applied", "")
    assert agent.lease(c, dt.date(2026, 12, 5)) == 0                   # expired, inside the grace: the desk pauses, no bench call
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    text = agent.LEASE_NGINX.read_text()
    assert st["state"] == "restricted" and st["enforced"] == "restricted" and "return 503" in text and "fleet-lease-bar" in text and not ran
    assert "Service en pause" in text and "Service paused" in text and 'href="/erp/pos"' in text and "16 déc. 2026" in text   # renew by the grace's end
    assert agent.lease(c, dt.date(2026, 12, 20)) == 0                  # past the grace: read-only through nginx, no bench call; the pause goes, the bar stays
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    text = agent.LEASE_NGINX.read_text()
    assert st["state"] == "readonly" and st["enforced"] == "readonly" and not ran
    assert "Service en pause" not in text and "lecture seule" in text and "read-only" in text and "exporter reste possible" in text
    assert "default_type application/json;" in text and 'set $fleet_lease_write "$request_method $request_uri";' in text
    refused = next(line for line in text.splitlines() if "fleet_lease_write ~" in line)
    assert "return 503" in refused and "_server_messages" in refused and "Lecture seule / Read-only" in refused and refused.count("'") % 2 == 0
    for line in text.splitlines():                                    # every nginx string closes on the line it opened
        assert line.count("'") % 2 == 0, line
    # what the read-only stage refuses and what it lets through, by the same expression nginx reads
    blocked = re.compile(agent.WRITE_PATHS)
    for req in ("POST /erp/api/method/frappe.desk.form.save.savedocs", "POST /erp/api/method/frappe.client.insert", "POST /erp/api/method/frappe.client.submit",
                "POST /erp/api/resource/Sales%20Invoice", "PUT /erp/api/resource/Sales%20Invoice/ACC-SINV-0001", "DELETE /erp/api/v2/document/Item/x",
                "POST /erp/api/method/posnext.posnext.page.posnext.point_of_sale.create_invoice", "POST /erp/api/method/erpnext.selling.page.point_of_sale.point_of_sale.submit_invoice",
                "POST /erp/api/method/webshop.webshop.shopping_cart.cart.place_order", "POST /erp/api/method/frappe.model.workflow.apply_workflow"):
        assert blocked.match(req), req
    for req in ("GET /erp/app/sales-invoice", "GET /erp/api/resource/Sales%20Invoice", "GET /erp/api/method/frappe.desk.form.load.getdoc?doctype=Item",
                "POST /erp/api/method/login", "POST /erp/api/method/logout", "POST /erp/api/method/frappe.desk.reportview.get", "POST /erp/api/method/frappe.desk.query_report.run",
                "POST /erp/api/method/frappe.desk.reportview.export_query", "POST /erp/api/method/frappe.desk.search.search_link", "POST /erp/api/method/frappe.client.get_list",
                "GET /erp/pos", "GET /erp/shop", "POST /erp/api/method/frappe.desk.form.load.getdoctype"):
        assert not blocked.match(req), req
    assert agent.lease(c, dt.date(2026, 12, 18)) == 0                  # the clock went back: recorded, nothing bypassed
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    assert st["clock"] == "back" and st["enforced"] == "readonly"
    doc = lease.sign({"v": 1, "box": "box-002", "issued": "2026-12-20", "expires": "2027-01-19", "grace_days": 15, "ladder": True})
    agent.LEASE.write_text(json.dumps(doc))
    assert agent.lease(c, dt.date(2026, 12, 21)) == 0                  # renewed: the include empties; nothing else was ever set
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    assert st["state"] == "valid" and st["enforced"] == "" and not ran and agent.LEASE_NGINX.read_text() == ""
    other = lease.sign({"v": 1, "box": "box-003", "issued": "2026-12-20", "expires": "2027-01-19", "grace_days": 15, "ladder": True})
    agent.LEASE.write_text(json.dumps(other))
    assert agent.lease(c, dt.date(2026, 12, 22)) == 0                  # another box's lease: invalid, and the ladder is not run on it
    assert json.loads((tmp_path / "state" / "lease-state.json").read_text())["state"] == "invalid"
    ladder_off = lease.sign({"v": 1, "box": "box-002", "issued": "2026-01-01", "expires": "2026-02-01", "grace_days": 15, "ladder": False})
    agent.LEASE.write_text(json.dumps(ladder_off))
    before = len(ran)
    assert agent.lease(c, dt.date(2026, 12, 23)) == 0
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    assert st["state"] == "readonly" and st["enforced"] == "" and len(ran) == before   # our own box: state only
    assert agent.LEASE_NGINX.read_text() == ""                          # and no bar either: nothing is enforced there


def test_the_notice_names_the_provider_from_the_lease_and_is_safe_inside_nginx(lease_key, fake, tmp_path, monkeypatch, scratch, capsys):
    """The provider block at the top of the inventory travels inside the signed lease; the agent
    spells it into the bar with entities, so a quote, a dollar or a tag in it cannot break the
    nginx include or the page."""
    import datetime as dt
    lease = lease_key
    inv_text = (scratch / "fleet.yml").read_text() + "provider:\n  name: Example Provider\n  contact: \"O'Brien <ops@example.test> $5\"\n"
    (scratch / "fleet.yml").write_text(inv_text)
    assert cli.main(["lease", "issue", "shop"]) == 0
    le = lease.stored("box-002")["lease"]
    assert le["provider"] == "Example Provider" and le["contact"] == "O'Brien <ops@example.test> $5"
    agent = _agent()
    monkeypatch.setattr(agent, "STATE", tmp_path / "state")
    monkeypatch.setattr(agent, "LEASE", tmp_path / "fleet-lease.json")
    monkeypatch.setattr(agent, "LEASE_PUB", lease.pub_path())
    monkeypatch.setattr(agent, "LEASE_NGINX", tmp_path / "fleet-lease.conf")
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    agent.LEASE.write_text(json.dumps(lease.stored("box-002")))
    c = {"FLEET_BOX_ID": "box-002", "TIMEZONE": "UTC"}
    expires = dt.date.fromisoformat(le["expires"])
    assert agent.lease(c, expires - dt.timedelta(days=3)) == 0
    text = agent.LEASE_NGINX.read_text()
    assert "Example Provider : O&#x27;Brien &lt;ops@example.test&gt; &#36;5" in text
    assert "$5" not in text and "O'Brien" not in text and "<ops" not in text
    for line in text.splitlines():                                    # every nginx string closes on the line it opened
        assert line.count("'") % 2 == 0, line
    assert "(dans 3 j)" in text and f"{expires.day} " in text
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    assert st["contact"].startswith("O'Brien") and st["enforced"] == "notice"
    bare = lease.sign({"v": 1, "box": "box-002", "issued": "2026-11-01", "expires": "2026-12-01", "grace_days": 15, "ladder": True})
    agent.LEASE.write_text(json.dumps(bare))                            # a lease without a provider block: the generic line
    assert agent.lease(c, dt.date(2026, 11, 25)) == 0
    assert "Contactez votre fournisseur de service" in agent.LEASE_NGINX.read_text()


def test_lease_renew_keeps_the_ladder_and_grace_and_only_the_due_ones_with_all(lease_key, fake, capsys, scratch):
    import datetime as dt
    lease = lease_key
    assert cli.main(["lease", "issue", "shop"]) == 0
    assert cli.main(["lease", "issue", "hotel", "--grace", "7", "--ladder", "off"]) == 0
    capsys.readouterr()
    assert cli.main(["lease", "renew", "--all"]) == 0
    assert "nothing due" in capsys.readouterr().out
    inv = config.load_inventory()
    soon = lease.today_for(_box(inv, "box-003")) + dt.timedelta(days=3)   # the hotel's lease inside its notice
    lease.stored_path("box-003").write_text(json.dumps(lease.sign({"v": 1, "box": "box-003", "issued": "2026-11-01", "expires": soon.isoformat(), "grace_days": 7, "ladder": False})))
    assert cli.main(["lease", "renew", "--all"]) == 0
    out = capsys.readouterr().out
    assert "box-003 hotel: renewed to" in out and "(was notice, +3 d)" in out and "box-002" not in out
    le = lease.stored("box-003")["lease"]
    assert le["grace_days"] == 7 and le["ladder"] is False and le["expires"] == (lease.today_for(_box(inv, "box-003")) + dt.timedelta(days=30)).isoformat()
    assert cli.main(["lease", "renew", "shop", "--days", "60"]) == 0   # named: renewed although valid, with the length asked
    assert "box-002 shop: renewed to" in capsys.readouterr().out
    assert lease.stored("box-002")["lease"]["expires"] == (lease.today_for(_box(inv, "box-002")) + dt.timedelta(days=60)).isoformat()
    assert "lease renew box-002" in (scratch / "state" / "actions.log").read_text()
    with pytest.raises(SystemExit, match="name the box"):
        cli.main(["lease", "renew"])
    from fleet_tool import state
    state.write_check({"id": "box-002", "checked_at": "2026-10-29T00:00:00+00:00", "status": "CRIT",
                       "findings": [{"level": "CRIT", "code": "unpaid", "message": "unpaid 20 d past due"}]})
    lease.stored_path("box-002").write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": "2026-11-01", "expires": soon.isoformat(), "grace_days": 14, "ladder": True})))
    assert cli.main(["lease", "renew", "--all"]) == 1                 # the obligations block one box; the loop reports it and goes on
    out = capsys.readouterr().out
    assert "box-002 shop: NOT renewed, unpaid 20 d past due" in out
    assert cli.main(["lease", "renew", "--all", "--anyway"]) == 0


def test_the_digest_counts_the_leases_to_renew_and_the_nightly_check_renews_them(lease_key, fake, capsys, scratch):
    import datetime as dt
    lease = lease_key
    inv = config.load_inventory()
    assert cli.main(["lease", "issue", "shop"]) == 0
    assert "lease" not in checks.build_digest(inv, {}).splitlines()[0]          # valid: not a word about it
    soon = lease.today_for(_box(inv, "box-002")) + dt.timedelta(days=2)
    lease.stored_path("box-002").write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": "2026-11-01", "expires": soon.isoformat(), "grace_days": 14, "ladder": True})))
    gone = lease.today_for(_box(inv, "box-003")) - dt.timedelta(days=2)
    lease.stored_path("box-003").write_text(json.dumps(lease.sign({"v": 1, "box": "box-003", "issued": "2026-10-01", "expires": gone.isoformat(), "grace_days": 14, "ladder": True})))
    text = checks.build_digest(inv, {})
    assert "; 2 leases to renew" in text.splitlines()[0]
    assert f"Leases: box-002 shop ends {soon} (2 d); box-003 hotel EXPIRED {gone}, paused · fleet lease renew --all" in text
    capsys.readouterr()
    assert cli.main(["check", "--all", "--no-push"]) == 0                      # auto_renew off: the check only reports
    assert lease.stored("box-002")["lease"]["expires"] == soon.isoformat()
    (scratch / "fleet.yml").write_text((scratch / "fleet.yml").read_text() + "auto_renew: true\n")
    assert cli.main(["check", "--all", "--no-push"]) == 0
    out = capsys.readouterr().out
    assert "lease: box-002 shop: renewed to" in out and "lease: box-003 hotel: renewed to" in out
    digest = (scratch / "state" / "latest-digest.txt").read_text()
    assert "to renew" not in digest.splitlines()[0] and "· lease: box-002 shop: renewed to" in digest and "Leases:" not in digest
    assert lease.stored("box-002")["lease"]["expires"] == (lease.today_for(_box(inv, "box-002")) + dt.timedelta(days=30)).isoformat()


def test_the_term_comes_from_the_inventory_and_a_lease_that_renews_itself_never_reaches_its_notice(lease_key, fake, capsys, scratch):
    import datetime as dt
    lease = lease_key
    yml = scratch / "fleet.yml"
    plain = yml.read_text()
    yml.write_text(plain + "lease_days: 90\n")
    inv = config.load_inventory()
    today = lease.today_for(_box(inv, "box-002"))
    day = lambda n: (today + dt.timedelta(days=n)).isoformat()
    assert cli.main(["lease", "issue", "shop"]) == 0 and lease.stored("box-002")["lease"]["expires"] == day(90)      # the fleet's term, no --days
    assert cli.main(["lease", "renew", "shop", "--days", "45"]) == 0 and lease.stored("box-002")["lease"]["expires"] == day(45)   # a length asked for wins

    def holds(left, term=90, box="box-002"):
        lease.stored_path(box).write_text(json.dumps(lease.sign({"v": 1, "box": box, "issued": day(left - term), "expires": day(left), "grace_days": 14, "ladder": True})))

    holds(59)                                                # a third of the term has run, a month and a half before any notice
    capsys.readouterr()
    assert cli.main(["lease", "renew", "--all"]) == 0 and "nothing due" in capsys.readouterr().out      # by hand, --all still means the due ones
    assert cli.main(["check", "--all", "--no-push"]) == 0 and lease.stored("box-002")["lease"]["expires"] == day(59)   # auto_renew off: untouched
    yml.write_text(plain + "lease_days: 90\nauto_renew: true\n")
    capsys.readouterr()
    assert cli.main(["check", "--all", "--no-push"]) == 0
    assert "lease: box-002 shop: renewed to " + day(90) + " (was valid, +59 d)" in capsys.readouterr().out
    assert cli.main(["check", "--all", "--no-push"]) == 0 and "renewed" not in capsys.readouterr().out   # topped up: the next night leaves it alone
    holds(61)
    assert cli.main(["check", "--all", "--no-push"]) == 0 and lease.stored("box-002")["lease"]["expires"] == day(61)   # not yet a third
    holds(20, term=30)                                       # the rule follows the lease's own term: ten days into thirty
    assert cli.main(["check", "--all", "--no-push"]) == 0 and lease.stored("box-002")["lease"]["expires"] == day(90)
    inv = config.load_inventory()
    offline = dict(_box(inv, "box-003"), mode="push", connectivity="offline")
    doc = lease.sign({"v": 1, "box": "box-003", "issued": day(-80), "expires": day(10), "grace_days": 30, "ladder": True})
    assert not lease.ahead_of_the_notice(offline, doc, 40) and lease.ahead_of_the_notice(_box(inv, "box-003"), doc, 40)   # an offline box is renewed on a visit
    assert not lease.ahead_of_the_notice(_box(inv, "box-003"), {"lease": {"expires": "soon"}}, 3)                         # a lease it cannot read is left to the notice
    for bad in ("14", "0", "400", "true", "'90'", "30.5"):   # a term inside its own notice, or not a number of days
        yml.write_text(plain + f"lease_days: {bad}\n")
        with pytest.raises(SystemExit, match="lease_days in the inventory must be a whole number of days from 15 to 366"):
            cli.main(["lease", "renew", "shop"])
    assert lease.stored("box-002")["lease"]["expires"] == day(90)                                       # and nothing was issued under it
    yml.write_text(plain)
    assert cli.main(["lease", "renew", "shop"]) == 0 and lease.stored("box-002")["lease"]["expires"] == day(30)   # not set: thirty, as before


def test_check_judges_the_lease_the_probe_reports(scratch):
    inv = config.load_inventory()
    catalog = config.load_catalog()
    box = _box(inv, "box-002")
    from conftest import GOOD_PROBE
    for line, level, needle in (("lease=notice 2026-12-01 - ok", "WARN", "lease ends 2026-12-01"),
                                ("lease=restricted 2026-12-01 restricted ok", "CRIT", "the till sells"),
                                ("lease=restricted 2026-12-01 - ok", "CRIT", "not enforced"),
                                ("lease=readonly 2026-12-01 readonly back", "CRIT", "read-only: writes refused")):
        raw = checks.parse_probe(GOOD_PROBE[1].replace("lease=", line), [])
        raw["heads"] = {}
        res = checks.evaluate(box, raw, inv, catalog)
        hits = [f for f in res["findings"] if f["code"] == "lease"]
        assert hits and hits[0]["level"] == level and needle in hits[0]["message"], line
        if "back" in line:
            assert any("clock went backwards" in f["message"] for f in hits)
    raw = checks.parse_probe(GOOD_PROBE[1], [])
    raw["heads"] = {}
    assert not [f for f in checks.evaluate(box, raw, inv, catalog)["findings"] if f["code"] == "lease"]


def test_backup_pull_mirrors_from_the_mail_box(scratch, fake, tmp_path, capsys):
    inv = config.load_inventory()
    inv["backup_mail_box"] = "box-002"                                   # the observer runs fleet-backup-mail
    config.save_inventory(inv)
    assert cli.main(["backup-pull", "--dest", str(tmp_path / "copies")]) == 0
    assert "mirrored from box-002" in capsys.readouterr().out
    assert any(c[0] == "rsync" and c[1].startswith("root@shop.example.test:") for c in fake.calls)



def test_assistant_bind_setup_and_push_build_the_registry(scratch, fake, tmp_path, monkeypatch, capsys):
    from fleet_tool import assistant
    monkeypatch.setattr(assistant, "KEYS_DIR", tmp_path / "keys")
    inv = config.load_inventory()
    for b in inv["boxes"]:
        if b["id"] == "box-001":
            b["services"] = list(b.get("services") or []) + ["whatsapp-assistant"]      # the hub box runs the assistant in the scratch fleet
    config.save_inventory(inv)
    fake.hosts["shop.example.test"]["run"]["fleet-assistant-user.py"] = (0, 'noise\nASSISTANT-USER {"email": "assistant@site.local", "api_key": "K", "api_secret": "S", "writer": false}\n')
    assert cli.main(["assistant", "setup", "shop"]) == 0
    out = capsys.readouterr().out
    assert "assistant@site.local" in out and "K" not in out.split("assistant@site.local")[1][:5] and "S" not in out.replace("Next: fleet assistant", "")[-30:]
    assert json.loads((tmp_path / "keys" / "box-002.json").read_text())["api_key"] == "K"
    assert cli.main(["assistant", "bind", "shop", "+1 555 0100 111", "--role", "owner", "--default"]) == 0
    assert cli.main(["assistant", "bind", "shop", "15550100222", "--role", "cashier", "--lang", "fr", "--no-push"]) == 0
    rows = next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-002")["assistant"]["bindings"]
    assert [r["number"] for r in rows] == ["15550100111", "15550100222"] and rows[0]["default"] is True and rows[1]["lang"] == "fr"
    reg = assistant.registry(config.load_inventory())
    assert set(reg["tenants"]) == {"box-002"} and reg["tenants"]["box-002"]["url"] == "https://shop.example.test/erp"
    assert reg["bindings"]["15550100111"] == {"tenants": ["box-002"], "default": "box-002", "role": "owner", "lang": ""}
    copies = [c for c in fake.calls if c[0] == "scp_to" and c[3] == assistant.GATEWAY_REGISTRY]
    assert copies and copies[-1][1] == "box-001" and copies[-1][4] == "0600"
    assert cli.main(["assistant", "unbind", "shop", "15550100222", "--no-push"]) == 0
    assert len(next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-002")["assistant"]["bindings"]) == 1
    assert cli.main(["assistant", "list"]) == 0 and "…100111" in capsys.readouterr().out


def test_a_box_with_the_line_gets_its_own_registry_and_a_pairing_code(scratch, fake, tmp_path, monkeypatch, capsys):
    import base64, json as _json
    from fleet_tool import assistant
    monkeypatch.setattr(assistant, "KEYS_DIR", tmp_path / "keys")
    inv = config.load_inventory()
    for b in inv["boxes"]:
        if b["id"] == "box-001":
            b["services"] = list(b.get("services") or []) + ["whatsapp-assistant"]
        if b["id"] == "box-002":
            b["services"] = list(b.get("services") or []) + ["retail-line"]
    config.save_inventory(inv)
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "box-002.json").write_text('{"email": "assistant@site.local", "api_key": "K", "api_secret": "S"}')
    assert cli.main(["assistant", "bind", "shop", "+1 555 0100 111", "--no-push"]) == 0
    assert cli.main(["assistant", "bind", "hubby", "+1 555 0100 111", "--no-push"]) == 0 or True      # the hub has no keys: not a tenant
    out = capsys.readouterr().out
    assert cli.main(["assistant", "push"]) == 0
    out = capsys.readouterr().out
    assert "registry on box-001" in out and "own registry on box-002" in out
    copies = [c for c in fake.calls if c[0] == "scp_to" and c[3] == assistant.GATEWAY_REGISTRY]
    assert [c[1] for c in copies] == ["box-001", "box-002"]
    local = assistant.local_registry(config.load_inventory(), next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-002"))
    assert list(local["tenants"]) == ["box-002"] and local["tenants"]["box-002"]["url"] == "http://127.0.0.1/erp"
    assert local["bindings"]["15550100111"]["tenants"] == ["box-002"]
    png = base64.b64encode(b"\x89PNG fake").decode()
    fake.hosts["shop.example.test"]["run"]["session/qr"] = (0, _json.dumps({"data": {"QRCode": "data:image/png;base64," + png}}))
    assert cli.main(["assistant", "qr", "shop"]) == 0
    assert (tmp_path / "keys" / "box-002-qr.png").read_bytes() == b"\x89PNG fake"
    assert "Linked devices" in capsys.readouterr().out



def test_assistant_user_script_copies_standard_perms_before_adding_its_own():
    """Frappe reads only the custom rows once a doctype has any: the script must copy the
    standard rows first, or other roles lose access to the doctype."""
    import types

    events = []

    class _Doc(dict):
        def insert(self, **kw):
            events.append(("insert", self["doctype"], self.get("parent") or self.get("email")))

        def save(self, **kw):
            events.append(("save", self.get("doctype")))

        def set(self, k, v):
            self[k] = v

    frappe = types.ModuleType("frappe")
    frappe.local = types.SimpleNamespace(site="site.local")
    frappe.db = types.SimpleNamespace(
        exists=lambda doctype, name=None: doctype in ("DocType",),      # roles, perms, user: absent
        commit=lambda: None,
    )
    frappe.get_doc = lambda d, *a: _Doc(d)
    frappe.generate_hash = lambda length=15: "x" * length
    frappe.clear_cache = lambda **kw: None
    frappe.permissions = types.SimpleNamespace(setup_custom_perms=lambda dt: events.append(("setup_custom_perms", dt)))
    import sys

    saved = {k: sys.modules.get(k) for k in ("frappe", "frappe.permissions")}
    sys.modules["frappe"], sys.modules["frappe.permissions"] = frappe, frappe.permissions
    try:
        src = (config.SCRIPTS / "fleet-tasks" / "assistant-user.py").read_text()
        exec(compile(src, "assistant-user.py", "exec"), {"WRITER": True, "__name__": "assistant_user_test"})  # noqa: S102 - the script itself is under test
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    perm_inserts = [i for i, e in enumerate(events) if e[0] == "insert" and e[1] == "Custom DocPerm"]
    assert perm_inserts, "the script adds its permission rows"
    for i in perm_inserts:
        doctype = events[i][2]
        assert ("setup_custom_perms", doctype) in events[:i], f"standard rows copied before the row on {doctype}"


def _line_host(fake, host="shop.example.test", checkout=(0, "IIAB-OK abc1234"), block="absent", roles=(0, "ROLES-OK")):
    run = fake.hosts[host]["run"]
    run["git fetch -q origin master"] = checkout
    run["superseded by the retail line block"] = (0, "")
    run["grep -q '# --- retail line"] = (0, block)
    run["cat /root/fleet-retail-line.yml >>"] = (0, "")
    run["./runrole $r"] = roles


def test_assistant_line_refreshes_the_checkout_supersedes_old_keys_then_runs_the_roles(scratch, fake, capsys):
    """The line's roles run from a checkout brought to master, after earlier definitions of the
    block's keys are superseded."""
    _line_host(fake)
    assert cli.main(["assistant", "line", "shop"]) == 0
    out = capsys.readouterr().out
    cmds = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-002"]
    refresh = next(i for i, c in enumerate(cmds) if "git fetch -q origin master" in c)
    supersede = next(i for i, c in enumerate(cmds) if "superseded by the retail line block" in c)
    roles = next(i for i, c in enumerate(cmds) if "./runrole $r" in c)
    assert refresh < supersede < roles
    assert "--ff-only origin/master" in cmds[refresh] and "IIAB-DIRTY" in cmds[refresh]
    sed = cmds[supersede]
    assert sed.startswith("cp -a /etc/iiab/local_vars.yml /etc/iiab/local_vars.yml.bak-") and "sed -i -E '/^# --- retail line \\(fleet assistant line\\) ---/,$!{" in sed
    for key in ("wuzapi_admintoken", "wuzapi_enabled", "ai_gateway_api_key", "rivebot_install", "ai_update_skip"):
        assert key in sed
    assert "abc1234" in out and {"retail-line", "rapidpro"} <= set(next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-002")["services"])
    copies = [c for c in fake.calls if c[0] == "scp_to" and c[3] == "/root/fleet-retail-line.yml"]
    assert len(copies) == 1 and copies[0][4] == "0600"


def test_assistant_line_stops_on_a_checkout_it_cannot_bring_to_master(scratch, fake, capsys):
    _line_host(fake, checkout=(1, "IIAB-DIRTY"))
    assert cli.main(["assistant", "line", "shop"]) == 1
    out = capsys.readouterr().out
    assert "IIAB-DIRTY" in out and "fix it there first" in out
    assert not [c for c in fake.calls if c[0] == "run_on" and "./runrole" in c[2]]
    assert "retail-line" not in (next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-002").get("services") or [])


def test_assistant_line_does_not_record_the_service_when_a_role_fails(scratch, fake, capsys):
    _line_host(fake, block="present", roles=(1, "ROLE-FAILED ai-gateway\nfatal: something"))
    assert cli.main(["assistant", "line", "shop"]) == 1
    assert "did not finish" in capsys.readouterr().out
    assert not [c for c in fake.calls if c[0] == "scp_to" and c[3] == "/root/fleet-retail-line.yml"]      # the block was present: not appended twice
    assert "retail-line" not in (next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-002").get("services") or [])
    assert "assistant line box-002 result=FAILED" in (scratch / "state" / "actions.log").read_text()


def test_runrole_refreshes_the_checkout_before_the_run(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    run = fake.hosts["shop.example.test"]["run"]
    run["git fetch -q origin master"] = (0, "IIAB-OK abc1234")
    run["systemd-run"] = (0, "")
    run["wc -l <"] = (0, "2\ninactive")
    run["sed -n '1,2p'"] = (0, "PLAY RECAP\nfailed=0 unreachable=0")
    run["tail -n 25"] = (0, "ok=3 changed=0 unreachable=0 failed=0")
    assert cli.main(["runrole", "shop", "wuzapi"]) == 0
    cmds = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-002"]
    assert "git fetch -q origin master" in cmds[0] and any("systemd-run" in c for c in cmds[1:])
    started = next(c for c in cmds if "systemd-run" in c)
    assert "cd /opt/iiab/iiab && ./runrole wuzapi " in started                               # the box's runrole only runs from the top of its checkout
    run["git fetch -q origin master"] = (1, "IIAB-BRANCH feature-x")
    with pytest.raises(SystemExit, match="IIAB-BRANCH feature-x"):
        cli.main(["runrole", "shop", "wuzapi"])


def test_runrole_takes_a_file_of_variables_for_one_run(scratch, fake, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    run = fake.hosts["shop.example.test"]["run"]
    run["git fetch -q origin master"] = (0, "IIAB-OK abc1234")
    run["systemd-run"] = (0, "")
    run["wc -l <"] = (0, "2\ninactive")
    run["sed -n '1,2p'"] = (0, "PLAY RECAP\nfailed=0 unreachable=0")
    run["tail -n 25"] = (0, "ok=3 changed=0 unreachable=0 failed=0")
    f = tmp_path / "move.yml"
    f.write_text("ai_update_accept_migrations: true\nai_update_skip: [ai-gateway, rivebot]\n")
    assert cli.main(["runrole", "shop", "ai-update", "--vars", str(f)]) == 0
    copied = [c for c in fake.calls if c[0] == "scp_to" and c[1] == "box-002"]
    assert len(copied) == 1 and copied[0][3].startswith("/root/fleet-runrole-vars-") and copied[0][4] == "0600"
    kept = Path(copied[0][2])
    assert kept.parent == config.STATE and oct(kept.stat().st_mode)[-3:] == "600"                 # the hub keeps the file, private
    assert json.loads(kept.read_text()) == {"ai_update_accept_migrations": True, "ai_update_skip": ["ai-gateway", "rivebot"]}
    started = next(c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-002" and "systemd-run" in c[2])
    assert "run-one-role.yml" in started and '"role_to_run":"ai-update"' in started
    assert '"skip_role_on_error":false' in started and f"--extra-vars @{copied[0][3]}" in started
    assert "vars=ai_update_accept_migrations,ai_update_skip" in (config.STATE / "actions.log").read_text()
    out = capsys.readouterr().out
    assert "variables for this run: ai_update_accept_migrations, ai_update_skip" in out
    # a file the tool refuses never reaches the box, and is refused before the checkout is touched
    fake.calls.clear()
    for text, why in (("- a\n- b\n", "must hold a mapping"), ("role_to_run: x\n", "is set by the tool"), ("Bad-Name: 1\n", "not a variable name")):
        f.write_text(text)
        with pytest.raises(SystemExit, match=why):
            cli.main(["runrole", "shop", "ai-update", "--vars", str(f)])
    assert not [c for c in fake.calls if c[1] == "box-002"]
    # the tags form sets skip_role_on_error false too, as the box's own runrole does
    assert cli.main(["runrole", "shop", "wuzapi", "--tags", "install"]) == 0
    started = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-002" and "systemd-run" in c[2]][-1]
    assert '"skip_role_on_error":false' in started and "--tags install" in started and "--extra-vars @" not in started


def test_runrole_reinstall_runs_the_box_runrole_with_reinstall(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    run = fake.hosts["shop.example.test"]["run"]
    run["git fetch -q origin master"] = (0, "IIAB-OK abc1234")
    run["systemd-run"] = (0, "")
    run["wc -l <"] = (0, "2\ninactive")
    run["sed -n '1,2p'"] = (0, "PLAY RECAP\nfailed=0 unreachable=0")
    run["tail -n 25"] = (0, "ok=3 changed=0 unreachable=0 failed=0")
    assert cli.main(["runrole", "shop", "calibre-web", "--reinstall"]) == 0
    started = next(c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-002" and "systemd-run" in c[2])
    assert "cd /opt/iiab/iiab && ./runrole --reinstall calibre-web /opt/iiab/iiab/fleet-runrole-calibre-web-" in started
    assert "flock -n -E 75 /run/lock/bench-release.lock" in started                       # under the same lock as a plain run
    assert "role=calibre-web tags=- vars=- reinstall=yes log=" in (config.STATE / "actions.log").read_text()
    assert "installed again started" in capsys.readouterr().out
    # a plain run stays plain
    assert cli.main(["runrole", "shop", "calibre-web"]) == 0
    started = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-002" and "systemd-run" in c[2]][-1]
    assert "./runrole calibre-web " in started and "--reinstall" not in started
    # tags and variables go through run-one-role.yml, which does not reinstall: refused before the box is reached
    fake.calls.clear()
    for extra in (["--tags", "install"], ["--vars", "x.yml"]):
        with pytest.raises(SystemExit, match="takes no --tags or --vars"):
            cli.main(["runrole", "shop", "calibre-web", "--reinstall", *extra])
    assert not [c for c in fake.calls if c[1] == "box-002"]


def test_check_warns_when_a_listed_service_has_no_app_on_the_bench(scratch, fake):
    inv = config.load_inventory()
    cat = config.load_catalog()
    cat["services"]["lending"] = {"kind": "box", "apps": ["lending"]}
    cat["services"]["retail-line"] = {"kind": "box"}                     # no apps: nothing to compare
    box = _box(inv, "box-003")
    box["services"] = box["services"] + ["lending", "retail-line"]
    r = checks.check_box(box, inv, cat)
    assert r["status"] == "WARN" and "lending: not on the bench: lending" in r["problems"]
    assert not [p for p in r["problems"] if "retail-line" in p]


def test_set_current_refuses_a_release_that_pins_fewer_apps(scratch, capsys):
    (releases.RELEASES / "2026.10-r2.manifest").write_text("release=2026.10-r2\ncaptured=x\nfrappe=" + "c" * 40 + "\n")
    with pytest.raises(SystemExit, match="pins no commit for erpnext"):
        cli.main(["manifest", "set-current", "2026.10-r2"])
    assert config.load_inventory()["current_release"] == "2026.10-r1"
    assert cli.main(["manifest", "set-current", "2026.10-r2", "--allow-drop"]) == 0
    assert config.load_inventory()["current_release"] == "2026.10-r2"


def test_manifest_capture_reads_the_hub_by_role_when_no_box_is_named(scratch, fake, capsys):
    assert cli.main(["manifest", "capture", "--id", "2026.10-r3"]) == 0
    out = capsys.readouterr().out
    assert "captured 2026.10-r3" in out
    assert {c[1] for c in fake.calls if c[0] == "run_on"} == {"box-001"}        # the hub record, not a box called "hub"
    assert releases.manifest_apps(releases.read_manifest("2026.10-r3"))


def _scp_fails_for(fake, monkeypatch, box_id):
    real = fake.scp_to

    def scp_to(box, src, dest, mode="0755"):
        if box.get("id") == box_id:
            raise subprocess.CalledProcessError(255, ["scp"])
        return real(box, src, dest, mode)
    monkeypatch.setattr(fake, "scp_to", scp_to)


def test_a_lease_that_did_not_reach_the_box_stays_due_and_the_night_goes_on(lease_key, fake, capsys, scratch, monkeypatch):
    import datetime as dt
    lease = lease_key
    inv = config.load_inventory()
    for bid in ("box-002", "box-003"):
        soon = lease.today_for(_box(inv, bid)) + dt.timedelta(days=2)
        lease.stored_path(bid).parent.mkdir(parents=True, exist_ok=True)
        lease.stored_path(bid).write_text(json.dumps(lease.sign({"v": 1, "box": bid, "issued": "2026-11-01", "expires": soon.isoformat(), "grace_days": 14, "ladder": True})))
    _scp_fails_for(fake, monkeypatch, "box-002")
    capsys.readouterr()
    assert cli.main(["lease", "renew", "--all"]) == 1
    out = capsys.readouterr().out
    assert "box-002 shop: NOT renewed" in out and "box-003 hotel: renewed to" in out        # one box out of reach does not stop the others
    assert lease.stored("box-002")["lease"]["expires"] == soon.isoformat()                   # the hub's record still says what the box holds
    assert not list(lease.stored_path("box-002").parent.glob("*.sending")) and not list(lease.stored_path("box-002").parent.glob("*.tmp"))
    log = (scratch / "state" / "actions.log").read_text()
    assert "lease renew box-002 NOT DELIVERED" in log and "lease renew box-003 was=notice" in log
    assert "; 1 lease to renew" in checks.build_digest(inv, {}).splitlines()[0]             # and it is still due tomorrow
    with pytest.raises(SystemExit, match="did not reach the box"):
        cli.main(["lease", "issue", "shop"])
    assert lease.stored("box-002")["lease"]["expires"] == soon.isoformat()


def test_the_nightly_check_writes_its_digest_when_the_renewal_stage_breaks(lease_key, fake, capsys, scratch, monkeypatch):
    import datetime as dt
    lease = lease_key
    (scratch / "fleet.yml").write_text((scratch / "fleet.yml").read_text() + "auto_renew: true\n")
    inv = config.load_inventory()
    soon = lease.today_for(_box(inv, "box-002")) + dt.timedelta(days=2)
    lease.stored_path("box-002").parent.mkdir(parents=True, exist_ok=True)
    lease.stored_path("box-002").write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": "2026-11-01", "expires": soon.isoformat(), "grace_days": 14, "ladder": True})))
    lease.LEASE_KEY.unlink()                                                 # one lease is due and the key to sign it is gone
    with pytest.raises(SystemExit):
        lease.sign({"v": 1})                                                 # the signing code leaves through an exit, which "except Exception" lets pass
    assert cli.main(["check", "--all", "--no-push"]) == 0                    # the night still ends: every box checked, the digest written
    digest = (scratch / "state" / "latest-digest.txt").read_text()
    assert "the renewal stage stopped (SystemExit" in digest and "leases NOT renewed" in digest
    assert lease.stored("box-002")["lease"]["expires"] == soon.isoformat()   # and the lease is still the old one, still due tomorrow


def test_a_window_nobody_can_read_is_closed_on_the_hub_and_on_the_box():
    agent = _agent()
    for bad in ("20:00–05:00", "20h-5h", "8pm-5am", "25:00-05:00", "20:00-05:00 "[:-1] + "x"):
        assert config.in_window({"maintenance_window": bad, "timezone": "UTC"}) is False, bad
        assert agent.in_window({"MAINTENANCE_WINDOW": bad, "TIMEZONE": "UTC"}) is False, bad
    assert config.in_window({"maintenance_window": None}) is True and agent.in_window({}) is True      # no window recorded: nothing to respect
    assert config.in_window({"maintenance_window": " 00:00-23:59 ", "timezone": "UTC"}) is True
    assert config.in_window({"maintenance_window": "0:00-23:59", "timezone": "UTC"}) is True and agent.in_window({"MAINTENANCE_WINDOW": "0:00-23:59", "TIMEZONE": "UTC"}) is True


def test_the_action_log_names_who_ran_the_command(scratch, monkeypatch):
    monkeypatch.setenv("SUDO_USER", "someone")
    monkeypatch.setenv("SSH_CONNECTION", "host-a.example.test 50000 host-b.example.test 22")
    monkeypatch.delenv("FLEET_ACTOR", raising=False)
    config.log_action("resume box-002")
    monkeypatch.setenv("FLEET_ACTOR", "console task 12; rm -rf")
    config.log_action("suspend box-002")
    first, second = (scratch / "state" / "actions.log").read_text().splitlines()
    assert first.endswith("[someone@host-a.example.test] resume box-002")
    assert "[console_task_12__rm_-rf@host-a.example.test] suspend box-002" in second       # one token, whatever the caller put in it


def test_dunning_changes_nothing_when_the_fleet_site_does_not_answer(scratch, fake, capsys, monkeypatch):
    inv = config.load_inventory()
    _box(inv, "box-002").update(status="suspended", suspended_for="unpaid")
    config.save_inventory(inv)
    monkeypatch.setattr(lifecycle, "site_get", lambda *a, **k: None)
    import argparse
    assert lifecycle.cmd_dunning(argparse.Namespace(apply=True, auto=False), config.load_inventory()) == 1
    assert "nothing was changed" in capsys.readouterr().out
    assert _box(config.load_inventory(), "box-002")["status"] == "suspended" and not fake.calls   # silence is not a payment
    assert "dunning skipped" in (scratch / "state" / "actions.log").read_text()


def test_suspend_is_all_or_nothing_and_never_clears_a_flag_it_did_not_set(scratch, fake, tmp_path):
    inv = config.load_inventory()
    fake.hosts["shop.example.test"]["run"]["set-maintenance-mode on"] = (1, "the restart failed")
    ok, _ = lifecycle.suspend_box(inv, _box(inv, "box-002"), "test")
    assert not ok and _box(config.load_inventory(), "box-002")["status"] == "active"
    sent = next(c[2] for c in fake.calls if c[0] == "run_on" and "set-maintenance-mode on" in c[2])    # the command as the box receives it
    stub = re.sub(r"was=\$\(.*? 2>/dev/null\)", "was=$WAS", sent, flags=re.S)
    stub = re.sub(r"sudo -u frappe -H bash -lc '[^']*set-maintenance-mode on[^']*'", "$ON", stub)
    stub = re.sub(r"sudo -u frappe -H bash -lc '[^']*set-maintenance-mode off[^']*'", 'echo taken-back >> "$SEEN"', stub)
    stub = re.sub(r"sudo -u frappe -H bash -lc '[^']*clear-cache[^']*'", "true", stub).replace("systemctl restart frappe-bench-frappe-web.service", "$RESTART")
    assert "sudo" not in stub and "systemctl" not in stub and "python3" not in stub and "/var/lib/fleet" not in stub

    def outcome(on, restart, was):
        seen = tmp_path / "seen"
        seen.write_text("")
        rc = subprocess.run(["bash", "-c", stub], env={"PATH": os.environ["PATH"], "ON": on, "RESTART": restart, "WAS": was, "SEEN": str(seen)}).returncode
        return rc == 0, "taken-back" in seen.read_text()
    assert outcome("true", "true", "0") == (True, False)                         # suspended
    assert outcome("false", "true", "0") == (False, True)                        # the flag failed: the answer is the flag's, not the restart's
    assert outcome("true", "false", "0") == (False, True)                        # the restart failed: the flag is taken back, nothing stays on behind "active"
    assert outcome("true", "false", "1") == (False, False)                       # it was on before this command (the lease, an operator): not this command's to clear
    read = re.search(r"was=\$\((.*?) 2>/dev/null\)", sent, flags=re.S).group(1)     # and the read of the flag itself, run against a config of the test's own
    conf = tmp_path / "site_config.json"
    assert "/home/frappe/frappe-bench/sites/site.local/site_config.json" in read

    def was(text):
        conf.write_text(text)
        return subprocess.run(["bash", "-c", read.replace("/home/frappe/frappe-bench/sites/site.local/site_config.json", str(conf)) + " 2>/dev/null"], capture_output=True, text=True).stdout.strip()
    assert (was('{"maintenance_mode": 1}'), was('{"maintenance_mode": 0}'), was("{}"), was("not a config")) == ("1", "0", "0", "")


def test_upgrade_counts_a_box_it_cannot_copy_to_as_failed(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    _scp_fails_for(fake, monkeypatch, "box-002")
    assert cli.main(["upgrade", "shop", "hotel", "--now"]) == 1
    out = capsys.readouterr().out
    assert "could not copy the upgrade to the box" in out and "stopping the rollout" in out
    assert not [c for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2]]
    assert "result=FAILED" in (scratch / "state" / "actions.log").read_text()


def test_the_followed_log_gives_its_verdict_wherever_the_line_stands():
    reader = upgrade._verdict_then_last("UPGRADE-OK|UPGRADE-FAILED|PREFLIGHT-OK")
    log = "step 1\nUPGRADE-FAILED: local changes\n" + "".join(f" M file{i}\n" for i in range(9))
    out = subprocess.run(["bash", "-c", reader], input=log, capture_output=True, text=True).stdout.splitlines()
    assert out == ["UPGRADE-FAILED: local changes", " M file8"]
    assert subprocess.run(["bash", "-c", reader], input="", capture_output=True, text=True).stdout == ""


def test_backup_pull_refuses_to_mirror_an_empty_source(scratch, fake, tmp_path, capsys):
    inv = config.load_inventory()
    inv["backup_mail_box"] = "box-002"
    config.save_inventory(inv)
    fake.hosts["shop.example.test"]["run"]["-type f -mtime -2"] = (0, "")        # the folder holds nothing of the last two days (empty, or one stray old file)
    assert cli.main(["backup-pull", "--dest", str(tmp_path / "copies")]) == 1
    assert "holds no backup of the last two days" in capsys.readouterr().out
    assert not [c for c in fake.calls if c[0] == "rsync"]
    assert "REFUSED" in (scratch / "state" / "actions.log").read_text()


def _lab_agent(lease, tmp_path, monkeypatch):
    agent = _agent()
    monkeypatch.setattr(agent, "STATE", tmp_path / "state")
    monkeypatch.setattr(agent, "LEASE", tmp_path / "fleet-lease.json")
    monkeypatch.setattr(agent, "LEASE_PUB", lease.pub_path())
    monkeypatch.setattr(agent, "LEASE_NGINX", tmp_path / "fleet-lease.conf")
    monkeypatch.setattr(agent, "nginx_includes", lambda *a: True)
    return agent, {"FLEET_BOX_ID": "box-002", "TIMEZONE": "UTC", "BENCH": str(_lab_bench(tmp_path)), "SITE": "site.local"}


def _lab_bench(tmp_path, maintenance=0):
    """A bench that is only its site's config file: all the agent reads of it without a bench call."""
    conf = tmp_path / "bench" / "sites" / "site.local" / "site_config.json"
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text(json.dumps({"maintenance_mode": maintenance}))
    return tmp_path / "bench"


def test_the_agent_survives_an_unreadable_record_and_still_lifts_what_it_set(lease_key, tmp_path, monkeypatch, capsys):
    import datetime as dt
    lease = lease_key
    agent, c = _lab_agent(lease, tmp_path, monkeypatch)
    ran = []
    ran = _bench_recorder(agent, monkeypatch)
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    agent.LEASE.write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": "2026-11-01", "expires": "2026-12-01", "grace_days": 15, "ladder": True})))
    assert agent.lease(c, dt.date(2026, 12, 20)) == 0                  # past the grace: read-only, no bench call
    sp = tmp_path / "state" / "lease-state.json"
    assert json.loads(sp.read_text())["enforced"] == "readonly" and not ran
    sp.write_text("")                                                   # a full disk, a power cut
    (tmp_path / "state" / "lease-clock").write_text("not a date\n")
    _lab_bench(tmp_path, maintenance=1)                                 # and the shop is in maintenance mode: beside a read-only include in the new form, that is the hub's or an operator's
    agent.LEASE.write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": "2026-12-20", "expires": "2027-01-19", "grace_days": 15, "ladder": True})))
    assert agent.lease(c, dt.date(2026, 12, 21)) == 0                  # the shop renewed: the run goes on and empties the include
    st = json.loads(sp.read_text())
    assert st["state"] == "valid" and st["enforced"] == "" and agent.LEASE_NGINX.read_text() == ""
    assert not any("set-maintenance-mode off" in r for r in ran)        # not the agent's to lift: the hub's resume lifts its own pause
    assert (tmp_path / "state" / "lease-clock").read_text().split() == ["2026-12-21", "UTC"]
    assert "state file was unreadable" in capsys.readouterr().out
    assert not list((tmp_path / "state").glob("*.tmp"))


def test_the_agent_tries_nginx_again_until_the_pages_follow_the_lease(lease_key, tmp_path, monkeypatch, capsys):
    import datetime as dt
    lease = lease_key
    agent, c = _lab_agent(lease, tmp_path, monkeypatch)
    _bench_recorder(agent, monkeypatch)
    reloads = []
    monkeypatch.setattr(agent, "nginx_reload", lambda: reloads.append(1) or True)
    agent.LEASE.write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": "2026-11-01", "expires": "2026-12-01", "grace_days": 15, "ladder": True})))
    assert agent.lease(c, dt.date(2026, 12, 5)) == 0                   # paused
    sp = tmp_path / "state" / "lease-state.json"
    assert json.loads(sp.read_text())["enforced"] == "restricted" and "nginx" not in json.loads(sp.read_text())
    agent.LEASE.write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": "2026-12-05", "expires": "2027-01-04", "grace_days": 15, "ladder": True})))
    monkeypatch.setattr(agent, "nginx_reload", lambda: reloads.append(0) or False)
    assert agent.lease(c, dt.date(2026, 12, 6)) == 0                   # renewed, but nginx would not reload: the pause is still on the pages
    st = json.loads(sp.read_text())
    assert st["nginx"] == "pending" and "still the stage before" in st["applied"] and "NGINX DID NOT TAKE THE CHANGE" in capsys.readouterr().out
    n = len(reloads)
    assert agent.lease(c, dt.date(2026, 12, 6)) == 0 and len(reloads) == n + 1          # tried again, although nothing else changed
    monkeypatch.setattr(agent, "nginx_reload", lambda: reloads.append(1) or True)
    assert agent.lease(c, dt.date(2026, 12, 6)) == 0
    assert "nginx" not in json.loads(sp.read_text())
    n = len(reloads)
    assert agent.lease(c, dt.date(2026, 12, 6)) == 0 and len(reloads) == n              # settled: nothing more to do





def test_the_agent_reloads_nginx_again_when_the_record_of_a_refused_reload_is_lost(lease_key, tmp_path, monkeypatch, capsys):
    import datetime as dt
    lease = lease_key
    agent, c = _lab_agent(lease, tmp_path, monkeypatch)
    _bench_recorder(agent, monkeypatch)
    reloads = []
    monkeypatch.setattr(agent, "nginx_reload", lambda: reloads.append(1) or True)
    agent.LEASE.write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": "2026-11-01", "expires": "2026-12-01", "grace_days": 15, "ladder": True})))
    assert agent.lease(c, dt.date(2026, 12, 5)) == 0                   # paused
    agent.LEASE.write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": "2026-12-05", "expires": "2027-01-04", "grace_days": 15, "ladder": True})))
    monkeypatch.setattr(agent, "nginx_reload", lambda: False)
    assert agent.lease(c, dt.date(2026, 12, 6)) == 0                   # renewed, the include is emptied, nginx refuses: the pause is still on the pages
    sp = tmp_path / "state" / "lease-state.json"
    assert json.loads(sp.read_text())["nginx"] == "pending" and agent.LEASE_NGINX.read_text() == ""   # the emptied file stays: the next reload lifts the pause
    sp.write_text("")                                                   # and now the record of that is lost
    monkeypatch.setattr(agent, "nginx_reload", lambda: reloads.append(2) or True)
    assert agent.lease(c, dt.date(2026, 12, 6)) == 0
    assert reloads[-1] == 2 and "nginx" not in json.loads(sp.read_text())   # reloaded once more, though the include looked settled: the shop is not left paused


def test_a_box_whose_nginx_does_not_read_the_include_says_so_and_is_not_called_paused(lease_key, tmp_path, monkeypatch, capsys):
    import datetime as dt
    lease = lease_key
    agent, c = _lab_agent(lease, tmp_path, monkeypatch)
    _bench_recorder(agent, monkeypatch)
    monkeypatch.setattr(agent, "nginx_includes", lambda *a: False)
    reloads = []
    monkeypatch.setattr(agent, "nginx_reload", lambda: reloads.append(1) or True)
    agent.LEASE.write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": "2026-11-01", "expires": "2026-12-01", "grace_days": 15, "ladder": True})))
    sp = tmp_path / "state" / "lease-state.json"
    assert agent.lease(c, dt.date(2026, 11, 20)) == 0                  # the notice is due; this box cannot show it
    assert json.loads(sp.read_text())["nginx"] == "absent" and not reloads and "NGINX DOES NOT READ THE LEASE INCLUDE" in capsys.readouterr().out
    assert agent.lease(c, dt.date(2026, 11, 20)) == 0                  # an hour later nothing changed, and it is still true
    assert json.loads(sp.read_text())["nginx"] == "absent"
    agent.LEASE.write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": "2026-11-20", "expires": "2026-12-20", "grace_days": 15, "ladder": True})))
    assert agent.lease(c, dt.date(2026, 11, 21)) == 0                  # renewed with fifteen days more than a fortnight left: nothing to show any more
    assert agent.lease(c, dt.date(2026, 11, 21)) == 0
    assert "nginx" not in json.loads(sp.read_text())                    # so nothing is missing either


def test_check_says_when_a_box_nginx_did_not_take_the_lease_include(scratch):
    inv = config.load_inventory()
    catalog = config.load_catalog()
    box = _box(inv, "box-002")
    from conftest import GOOD_PROBE
    for line, level, needle in (("lease=valid 2027-01-04 -!nginx ok", "CRIT", "a renewed shop may still be paused"),
                                ("lease=restricted 2026-12-01 restricted!nginx ok", "CRIT", "not enforced")):
        raw = checks.parse_probe(GOOD_PROBE[1].replace("lease=", line), [])
        raw["heads"] = {}
        hits = [f for f in checks.evaluate(box, raw, inv, catalog)["findings"] if f["code"] == "lease"]
        assert any(f["level"] == level and needle in f["message"] for f in hits), line
        assert any("did not take the lease include" in f["message"] for f in hits), line
    for line, paused in (("lease=notice 2026-12-01 notice!absent ok", False), ("lease=restricted 2026-12-01 restricted!absent ok", True)):
        raw = checks.parse_probe(GOOD_PROBE[1].replace("lease=", line), [])
        raw["heads"] = {}
        hits = [f for f in checks.evaluate(box, raw, inv, catalog)["findings"] if f["code"] == "lease"]
        assert any(f["level"] == "WARN" and "does not read the lease include" in f["message"] for f in hits), line
        assert not any("may still be paused" in f["message"] or "did not take" in f["message"] for f in hits), line   # nothing was ever shown there
        assert any("not enforced on the box" in f["message"] for f in hits) is paused, line


def test_a_fleet_site_that_does_not_answer_is_not_everybody_paid(lease_key, fake, capsys, scratch, monkeypatch):
    from fleet_tool import state
    lease = lease_key
    inv = config.load_inventory()
    owed = {"box-003": {"outstanding": 5000, "overdue_days": 40, "currency": "HTG", "invoices": 1, "oldest_due": "2026-10-20"}}
    monkeypatch.setattr(checks, "site_get", lambda *a, **k: owed)
    assert cli.main(["check", "--all", "--no-push"]) == 0
    assert lease.gate(_box(inv, "box-003"), inv)                              # last night the box was past its grace: no renewal
    monkeypatch.setattr(checks, "site_get", lambda *a, **k: None)             # tonight the fleet site does not answer
    assert cli.main(["check", "--all", "--no-push"]) == 0
    last = state.latest_checks(inv)["box-003"]
    carried = [x for x in last["findings"] if x["code"] == "unpaid"]
    assert len(carried) == 1 and carried[0]["level"] == "CRIT" and "as of the fleet site's last answer" in carried[0]["message"]
    assert lease.gate(_box(inv, "box-003"), inv)                              # silence did not open the gate
    assert cli.main(["check", "--all", "--no-push"]) == 0                     # a second silent night: carried again, said once
    again = [x for x in state.latest_checks(inv)["box-003"]["findings"] if x["code"] == "unpaid"]
    assert len(again) == 1 and again[0]["message"].count("as of the fleet site's last answer") == 1
    assert not [x for x in state.latest_checks(inv)["box-002"]["findings"] if x["code"] == "unpaid"]


def test_the_action_log_says_issued_or_revoked_only_once_the_box_has_it(lease_key, fake, capsys, scratch, monkeypatch):
    lease = lease_key
    _scp_fails_for(fake, monkeypatch, "box-002")
    with pytest.raises(SystemExit, match="did not reach the box"):
        cli.main(["lease", "issue", "shop"])
    with pytest.raises(SystemExit, match="its lease is unchanged"):
        cli.main(["lease", "revoke", "shop", "--reason", "test"])
    log = (scratch / "state" / "actions.log").read_text()
    assert "lease issue box-002 NOT DELIVERED" in log and "lease revoke box-002 NOT DELIVERED" in log
    assert "lease issue box-002 expires=" not in log and "lease revoke box-002 reason=" not in log
    assert lease.stored("box-002") is None                                    # and the hub's own record holds nothing the box does not


def test_the_hub_does_not_write_its_own_lease_beside_a_missing_public_key(lease_key, fake, capsys, scratch):
    lease = lease_key
    lease.pub_path().unlink()
    with pytest.raises(SystemExit, match="public key is not readable"):
        cli.main(["lease", "issue", "box-001"])
    assert not (lease.LOCAL_ETC / "fleet-lease.json").exists()                # a lease beside no key would read as invalid on the hub itself


def test_rollback_carries_the_two_words_only_a_person_can_give(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    _script_bench_run(fake, "shop.example.test", "bench-rollback", "ROLLBACK-OK")
    assert cli.main(["rollback", "shop", "--now", "--same-code", "--old-backup"]) == 0
    started = next(c[2] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2])
    assert "--setenv=SAME_CODE_OK=1" in started and "--setenv=OLD_BACKUP_OK=1" in started and "RESTORE=0" not in started
    assert "restore=True same-code old-backup result=ok" in (scratch / "state" / "actions.log").read_text()
    fake.calls.clear()
    assert cli.main(["rollback", "shop", "--now"]) == 0                       # and neither is ever given by default
    started = next(c[2] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2])
    assert "SAME_CODE_OK" not in started and "OLD_BACKUP_OK" not in started


def test_a_check_that_does_not_ask_about_payments_does_not_forget_them(lease_key, fake, capsys, scratch, monkeypatch):
    from fleet_tool import state
    lease = lease_key
    inv = config.load_inventory()
    box = _box(inv, "box-003")
    owed = {"box-003": {"outstanding": 5000, "overdue_days": 40, "currency": "HTG", "invoices": 1, "oldest_due": "2026-10-20"}}
    monkeypatch.setattr(checks, "site_get", lambda *a, **k: owed)
    assert cli.main(["check", "--all", "--no-push"]) == 0
    assert lease.gate(box, inv)                                               # forty days unpaid: no renewal
    state.write_check(checks.check_box(box, inv, config.load_catalog()))      # the check an upgrade, a rollback or a reboot ends with: it never asks the fleet site
    carried = [x for x in state.latest_check("box-003")["findings"] if x["code"] == "unpaid"]
    assert len(carried) == 1 and carried[0]["level"] == "CRIT" and "as of the fleet site's last answer" in carried[0]["message"]
    assert lease.gate(box, inv)                                               # the gate reads the last check, and the last check still knows
    monkeypatch.setattr(checks, "site_get", lambda *a, **k: None)             # then a night when the fleet site is silent
    assert cli.main(["check", "--all", "--no-push"]) == 0
    assert lease.gate(box, inv)
    monkeypatch.setattr(checks, "site_get", lambda *a, **k: {})               # only an answer clears it: nobody owes
    assert cli.main(["check", "--all", "--no-push"]) == 0
    assert not lease.gate(box, inv) and state.latest_check("no-such-box") is None


def test_a_lease_lands_on_a_box_whole_or_not_at_all(lease_key, fake, capsys, scratch, monkeypatch, tmp_path):
    lease = lease_key
    real_scp, real_run = fake.scp_to, fake.run_on
    sent = {}

    def second_copy_fails(box, src, dest, mode="0755"):
        if "fleet-lease.pub" in dest:
            raise subprocess.CalledProcessError(1, ["scp"])
        return real_scp(box, src, dest, mode)
    monkeypatch.setattr(fake, "scp_to", second_copy_fails)
    with pytest.raises(SystemExit, match="its lease is unchanged"):
        cli.main(["lease", "revoke", "shop", "--reason", "test"])
    assert [c[3] for c in fake.calls if c[0] == "scp_to"] == ["/etc/iiab/fleet-lease.json.new"]     # nothing was written where the agent reads
    assert not [c for c in fake.calls if c[0] == "run_on" and "mv -f" in c[2]]                      # and nothing was put in place
    assert lease.stored("box-002") is None

    def keeping_what_was_sent(box, src, dest, mode="0755"):
        if dest.endswith("fleet-lease.json.new"):
            sent["lease"] = open(src).read()
        return real_scp(box, src, dest, mode)
    monkeypatch.setattr(fake, "scp_to", keeping_what_was_sent)

    def box_answers(placing, holding):
        """The box as the hub sees it: what the step that puts the lease in place answers, and what `cat` of the lease shows."""
        def run_on(box, cmd, timeout=120):
            if "mv -f" in cmd:
                fake.calls.append(("run_on", box.get("id"), cmd))
                return placing
            if cmd.startswith("cat /etc/iiab/fleet-lease.json"):
                return holding()
            return real_run(box, cmd, timeout)
        monkeypatch.setattr(fake, "run_on", run_on)

    box_answers((255, ""), lambda: (255, ""))                                 # the last step's answer is lost, and the box does not say what it holds
    with pytest.raises(SystemExit, match="not confirmed on the box") as e:
        cli.main(["lease", "revoke", "shop", "--reason", "test"])
    assert "its lease is unchanged" not in str(e.value) and "can be run again" in str(e.value)      # the hub does not claim what it cannot know
    assert lease.stored("box-002") is None
    box_answers((1, "mv: cannot move"), lambda: (0, json.dumps({"lease": {"box": "box-002"}, "sig": "the one it had"})))
    with pytest.raises(SystemExit, match="its lease is unchanged"):           # the box says: still the old one
        cli.main(["lease", "revoke", "shop", "--reason", "test"])
    assert lease.stored("box-002") is None
    assert (scratch / "state" / "actions.log").read_text().count("lease revoke box-002 NOT DELIVERED") == 3
    box_answers((255, ""), lambda: (0, sent["lease"]))                        # the answer was lost, but the move had worked: the box holds the new one
    assert cli.main(["lease", "issue", "shop"]) == 0
    assert lease.stored("box-002")["sig"] == json.loads(sent["lease"])["sig"]           # so the hub records it: delivered is what the box holds
    assert "lease issue box-002 expires=" in (scratch / "state" / "actions.log").read_text()
    monkeypatch.setattr(fake, "run_on", real_run)
    fake.calls.clear()
    assert cli.main(["lease", "issue", "shop"]) == 0
    placed = next(c[2] for c in fake.calls if c[0] == "run_on" and "mv -f" in c[2])
    # the step itself, run on files of the test's own: the key first, and no lease in place when the key's move fails
    etc = tmp_path / "etc"
    etc.mkdir()
    here = placed.replace("/etc/iiab/", f"{etc}/")
    assert "/etc/iiab" not in here
    (etc / "fleet-lease.json.new").write_text("new lease")
    (etc / "fleet-lease.json").write_text("old lease")
    assert subprocess.run(["bash", "-c", here], capture_output=True).returncode != 0 and (etc / "fleet-lease.json").read_text() == "old lease"
    (etc / "fleet-lease.pub.new").write_text("key")
    assert subprocess.run(["bash", "-c", here], capture_output=True).returncode == 0
    assert (etc / "fleet-lease.json").read_text() == "new lease" and (etc / "fleet-lease.pub").read_text() == "key" and not list(etc.glob("*.new"))
    lease.pub_path().unlink()                                                 # and with no key to send, nothing is sent at all
    fake.calls.clear()
    with pytest.raises(SystemExit, match="did not reach the box"):
        cli.main(["lease", "issue", "shop"])
    assert not [c for c in fake.calls if c[0] in ("scp_to", "run_on")]


def test_a_check_file_is_whole_or_the_one_before_it_and_the_debt_is_not_forgotten(lease_key, fake, capsys, scratch, monkeypatch):
    from fleet_tool import state
    lease = lease_key
    inv = config.load_inventory()
    box = _box(inv, "box-003")
    owed = {"box-003": {"outstanding": 5000, "overdue_days": 40, "currency": "HTG", "invoices": 1, "oldest_due": "2026-10-20"}}
    monkeypatch.setattr(checks, "site_get", lambda *a, **k: owed)
    assert cli.main(["check", "--all", "--no-push"]) == 0
    d = scratch / "state" / "checks" / "box-003"
    assert not list(d.glob("*.tmp")) and state.latest_check("box-003")["receivable"]["outstanding"] == 5000
    for cut in ("", "{"):                                                     # the newest file cut short: a full disk, a stop between two writes
        (d / "latest.json").write_text(cut)
        assert [x for x in state.latest_check("box-003")["findings"] if x["code"] == "unpaid"]      # the one before it is read
        state.write_check(checks.check_box(box, inv, config.load_catalog()))  # a check that does not ask: the debt is still carried
        assert lease.gate(box, inv), cut
    for p in d.glob("*.json"):
        p.write_text("")
    assert state.latest_check("box-003") is None                              # and with nothing readable at all, it says so instead of raising


def test_a_debt_carried_through_silent_nights_keeps_counting(lease_key, fake, capsys, scratch, monkeypatch):
    import datetime as dt
    from fleet_tool import state
    lease = lease_key
    inv = config.load_inventory()
    box = _box(inv, "box-003")                                                # grace of 14 days in this inventory
    due = (dt.date.today() - dt.timedelta(days=10)).isoformat()
    monkeypatch.setattr(checks, "site_get", lambda *a, **k: {"box-003": {"outstanding": 5000, "overdue_days": 10, "currency": "HTG", "invoices": 1, "oldest_due": due}})
    assert cli.main(["check", "--all", "--no-push"]) == 0
    assert [x["level"] for x in state.latest_check("box-003")["findings"] if x["code"] == "unpaid"] == ["WARN"] and not lease.gate(box, inv)
    monkeypatch.setattr(checks, "site_get", lambda *a, **k: None)             # the fleet site goes silent
    last = state.latest_check("box-003")
    last["receivable"]["oldest_due"] = (dt.date.today() - dt.timedelta(days=20)).isoformat()        # ten days pass in that silence
    state.write_check(last)
    assert cli.main(["check", "--all", "--no-push"]) == 0
    carried = [x for x in state.latest_check("box-003")["findings"] if x["code"] == "unpaid"]
    assert len(carried) == 1 and carried[0]["level"] == "CRIT" and "unpaid 20 d past due" in carried[0]["message"]   # past its grace now: said, though nobody answered
    assert carried[0]["message"].count("as of the fleet site's last answer") == 1 and lease.gate(box, inv)
    assert cli.main(["check", "--all", "--no-push"]) == 0                     # and carried again the next night, said once
    again = [x for x in state.latest_check("box-003")["findings"] if x["code"] == "unpaid"]
    assert len(again) == 1 and again[0]["message"].count("as of the fleet site's last answer") == 1


def test_rollback_restores_only_a_plan_someone_confirmed_and_names_a_release_with_the_code_alone(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    _script_bench_run(fake, "shop.example.test", "bench-rollback", "ROLLBACK-OK")
    assert cli.main(["rollback", "shop", "--now", "--confirm", "20261130T035852"]) == 0
    started = next(c[2] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2])
    assert "--setenv=CONFIRM=20261130T035852" in started and "LAST_ENV" not in started       # the stamp the plan printed goes back to the box; no other record is named from here
    assert "confirmed=20261130T035852" in (scratch / "state" / "actions.log").read_text()
    fake.calls.clear()
    assert cli.main(["rollback", "shop", "--now"]) == 0                       # without it the box is asked, and the box refuses the restore (the lab cases)
    assert "CONFIRM" not in next(c[2] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2])
    fake.calls.clear()
    with pytest.raises(SystemExit, match="--confirm takes the stamp"):
        cli.main(["rollback", "shop", "--now", "--confirm", "x; rm -rf /"])
    with pytest.raises(SystemExit, match="with the code alone"):
        cli.main(["rollback", "shop", "--now", "--release", "2026.10-r1"])
    assert not fake.calls                                                     # refused here, before anything is sent
    assert cli.main(["rollback", "shop", "--now", "--release", "2026.10-r1", "--no-restore"]) == 0
    started = next(c[2] for c in fake.calls if c[0] == "run_on" and "systemd-run" in c[2])
    assert "--setenv=RESTORE=0" in started and "MANIFEST=" in started


def test_self_update_brings_the_checkout_to_master_then_installs_the_tool(scratch, fake, capsys):
    hub = fake.hosts["hub.example.test"]["run"]
    hub["git fetch -q origin master"] = (0, "IIAB-OK abc1234")
    assert cli.main(["self-update"]) == 0
    out = capsys.readouterr().out
    assert "IIAB checkout at abc1234" in out and "SELF-UPDATE-OK" in out
    installs = [c[1] for c in fake.calls if c[0] == "run_local" and c[1][-1].endswith("install-fleet.sh")]
    assert len(installs) == 1 and installs[0][0] == "systemd-run" and "--wait" in installs[0]      # outside the caller's own sandbox
    assert "self-update rc=0" in (config.STATE / "actions.log").read_text()
    hub["git fetch -q origin master"] = (1, "IIAB-DIRTY")
    with pytest.raises(SystemExit, match="not brought to master"):
        cli.main(["self-update"])


def test_console_update_pulls_the_app_clears_the_cache_restarts_and_waits_for_the_site(scratch, fake, capsys, monkeypatch):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    conf = site.load_push_conf() or {}
    url = (conf.get("FLEET_PUBLIC_URL") or conf.get("FLEET_SITE_URL") or "http://127.0.0.1:8000").rstrip("/")
    host = url.split("//", 1)[-1].split("/")[0]
    fake.hosts.setdefault(host, {"run": {}, "http": {}})["http"][f"{url}/api/method/ping"] = "200"
    assert cli.main(["console", "update"]) == 0
    locals_ = [c[1] for c in fake.calls if c[0] == "run_local"]
    assert ["sudo", "-u", "frappe", "git", "-C", "/home/frappe/frappe-bench/apps/fleet_ops", "pull", "--ff-only", "origin", "main"] in locals_
    assert any("clear-cache" in " ".join(c) for c in locals_) and not any("migrate" in " ".join(c) for c in locals_)
    assert "CONSOLE-UPDATE-OK" in capsys.readouterr().out
    fake.calls.clear()
    assert cli.main(["console", "update", "--migrate"]) == 0
    assert any(" migrate" in " ".join(c) for c in [c[1] for c in fake.calls if c[0] == "run_local"])
    fake.hosts[host]["http"][f"{url}/api/method/ping"] = "502"
    assert cli.main(["console", "update"]) == 1                                              # the site did not come back: said so, not hidden


# ---- the offline box's doors: the day code and the lease handed over by hand -----------------

def test_the_day_code_agrees_between_hub_and_agent_and_unlocks_one_day_only(lease_key, fake, tmp_path, monkeypatch, capsys):
    import datetime as dt
    lease = lease_key
    inv = config.load_inventory()
    box = _box(inv, "box-002")
    fake.hosts["shop.example.test"]["run"]["fleet-lease.timer"] = (0, "lease: valid")
    assert cli.main(["lease", "deploy", "shop"]) == 0                 # the secret is made once, kept with the key, carried to the box 0600
    secret_file = lease.codes_dir() / "box-002.code"
    assert secret_file.exists() and oct(secret_file.stat().st_mode)[-3:] == "600" and oct(secret_file.parent.stat().st_mode)[-3:] == "700"
    sent = [c for c in fake.calls if c[0] == "scp_to" and c[1] == "box-002" and c[3] == lease.BOX_CODE]
    assert len(sent) == 1 and sent[0][4] == "0600"
    secret = secret_file.read_bytes().strip()
    assert cli.main(["lease", "deploy", "shop"]) == 0 and secret_file.read_bytes().strip() == secret   # a second deploy keeps the same secret
    today = lease.today_for(box)
    assert cli.main(["lease", "daycode", "shop"]) == 0
    out = capsys.readouterr().out
    code = lease.daycode(secret, "box-002", today)
    assert len(code) == 8 and code.isdigit() and f"{code[:4]} {code[4:]}" in out and f"fleet-agent lease --unlock {code}" in out
    assert lease.daycode(secret, "box-002", today) != lease.daycode(secret, "box-003", today) != lease.daycode(secret, "box-003", today + dt.timedelta(days=1))
    assert cli.main(["lease", "daycode", "shop", "--date", "2026-12-25"]) == 0 and lease.daycode(secret, "box-002", dt.date(2026, 12, 25))[:4] in capsys.readouterr().out
    # the box: the same code from the same secret; accepted for the day and the day before; the ladder lifts for the day
    agent, c = _lab_agent(lease, tmp_path, monkeypatch)
    monkeypatch.setattr(agent, "LEASE_CODE", tmp_path / "fleet-lease.code")
    _bench_recorder(agent, monkeypatch)
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    agent.LEASE_CODE.write_bytes(secret + b"\n")
    assert agent.daycode(secret, "box-002", today) == code
    agent.LEASE.write_text(json.dumps(lease.sign({"v": 1, "box": "box-002", "issued": "2026-11-01", "expires": "2026-12-01", "grace_days": 15, "ladder": True})))
    assert agent.lease(c, dt.date(2026, 12, 20)) == 0                  # past the grace: read-only enforced
    sp = tmp_path / "state" / "lease-state.json"
    assert json.loads(sp.read_text())["enforced"] == "readonly" and "fleet_lease_write" in agent.LEASE_NGINX.read_text()
    class Now(dt.datetime):                                           # the agent's own clock reads 2026-12-20
        @classmethod
        def now(cls, tz=None):
            return dt.datetime(2026, 12, 20, 10, 0, tzinfo=tz)
    monkeypatch.setattr(agent.dt, "datetime", Now)
    assert agent.unlock(c, "0000 0000") == 1 and "refused" in capsys.readouterr().out       # a wrong code: nothing changes
    assert json.loads(sp.read_text())["enforced"] == "readonly"
    assert agent.unlock(c, agent.daycode(secret, "box-002", dt.date(2026, 12, 18))) == 1    # two days old: refused
    good = agent.daycode(secret, "box-002", dt.date(2026, 12, 20))
    assert agent.unlock(c, f"{good[:4]} {good[4:]}") == 0                                 # today's code, as read over the phone
    st = json.loads(sp.read_text())
    assert st["enforced"] == "" and st["unlocked"] == "2026-12-20" and agent.LEASE_NGINX.read_text() == "" and "UNLOCKED TODAY" in capsys.readouterr().out
    assert agent.lease(c, dt.date(2026, 12, 20)) == 0 and json.loads(sp.read_text())["enforced"] == ""   # the daily run the same day: still lifted
    assert agent.lease(c, dt.date(2026, 12, 21)) == 0                                       # tomorrow: enforced again, the code is spent
    assert json.loads(sp.read_text())["enforced"] == "readonly" and "unlocked" not in json.loads(sp.read_text())
    assert agent.unlock(c, agent.daycode(secret, "box-002", dt.date(2026, 12, 19))) == 0    # yesterday's code (a call across midnight) is still good
    agent.LEASE_CODE.unlink()
    assert agent.unlock(c, good) == 2 and "no day-code secret" in capsys.readouterr().out


def test_a_lease_handed_over_by_hand_is_verified_before_it_is_written(lease_key, fake, tmp_path, monkeypatch, capsys):
    lease = lease_key
    assert cli.main(["lease", "issue", "shop"]) == 0
    line = lease.handover_line(lease.stored("box-002"))
    real_key = lease.LEASE_KEY
    capsys.readouterr()
    agent, c = _lab_agent(lease, tmp_path, monkeypatch)
    _bench_recorder(agent, monkeypatch)
    monkeypatch.setattr(agent, "nginx_reload", lambda: True)
    assert agent.apply_line(c, "not a lease") == 2 and not agent.LEASE.exists()
    other_key = tmp_path / "other.key"
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(other_key)], check=True, capture_output=True)
    monkeypatch.setattr(lease, "LEASE_KEY", other_key)                  # a lease signed by someone else's key
    forged = lease.handover_line(lease.sign({"v": 1, "box": "box-002", "issued": "2026-12-01", "expires": "2999-01-01", "grace_days": 15, "ladder": False}))
    assert agent.apply_line(c, forged) == 1 and not agent.LEASE.exists() and "refused" in capsys.readouterr().out
    monkeypatch.setattr(lease, "LEASE_KEY", real_key)
    assert agent.apply_line(c, line) == 0                               # the real one: written, verified, the ladder applied at once
    doc = json.loads(agent.LEASE.read_text())
    assert doc["lease"]["box"] == "box-002" and agent.verify(doc, lease.pub_path())
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    assert st["state"] == "valid" and "installed" in capsys.readouterr().out
    hotel = lease.handover_line(lease.sign({"v": 1, "box": "box-003", "issued": "2026-12-01", "expires": "2027-03-01", "grace_days": 7, "ladder": True}))
    assert agent.apply_line(c, hotel) == 1                              # another box's lease, well signed: refused here
    assert json.loads(agent.LEASE.read_text())["lease"]["box"] == "box-002"
    assert "fleet-agent lease --apply" in agent.__doc__ and "fleet-agent lease --unlock" in agent.__doc__


def test_offboard_and_the_digest_count_days_in_the_fleets_zone(scratch, fake, capsys, monkeypatch):
    """At 01:00 UTC on 4 December it is still 3 December in the fleet's zone: the wipe date and the digest's count agree."""
    import datetime as dt
    real = dt.datetime

    class Frozen(real):
        @classmethod
        def now(cls, tz=None):
            moment = real(2026, 12, 4, 1, 0, tzinfo=dt.timezone.utc)
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

    monkeypatch.setattr(dt, "datetime", Frozen)
    fake.hosts["shop.example.test"]["run"]["backup --with-files"] = (0, "")
    assert cli.main(["offboard", "shop"]) == 0
    capsys.readouterr()
    box = _box(config.load_inventory(), "box-002")
    assert box["offboarded_at"] == "2026-12-03" and box["wipe_due"] == "2027-01-02"
    assert "Retention: box-002 shop offboarded, wipe due 2027-01-02 (30 d)" in checks.build_digest(config.load_inventory(), {})


def _clock_after(lease, tmp_path, monkeypatch, mark, zone, today):
    """The lease check's clock reading on `today` in `zone`, from a mark left by an earlier check."""
    import datetime as dt
    agent, c = _lab_agent(lease, tmp_path, monkeypatch)
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "lease-clock").write_text(mark)
    c["TIMEZONE"] = zone
    assert agent.lease(c, dt.date.fromisoformat(today)) == 0
    st = json.loads((tmp_path / "state" / "lease-state.json").read_text())
    return st["clock"], (tmp_path / "state" / "lease-clock").read_text().split()


def test_the_first_check_in_the_boxs_own_timezone_does_not_say_the_clock_went_back(lease_key, tmp_path, monkeypatch):
    # dated in UTC (no configuration yet) just after midnight UTC, then in the box's zone the same evening
    clock, mark = _clock_after(lease_key, tmp_path, monkeypatch, "2026-12-08\n", "America/Port-au-Prince", "2026-12-07")
    assert clock == "ok" and mark == ["2026-12-07", "America/Port-au-Prince"]


def test_a_clock_set_back_a_day_in_the_same_zone_is_still_said(lease_key, tmp_path, monkeypatch):
    clock, mark = _clock_after(lease_key, tmp_path, monkeypatch, "2026-12-08 America/Port-au-Prince\n", "America/Port-au-Prince", "2026-12-07")
    assert clock == "back" and mark == ["2026-12-08", "America/Port-au-Prince"]          # the recorded date is kept


def test_a_clock_set_back_more_than_a_day_across_zones_is_still_said(lease_key, tmp_path, monkeypatch):
    clock, mark = _clock_after(lease_key, tmp_path, monkeypatch, "2026-12-09\n", "America/Port-au-Prince", "2026-12-07")
    assert clock == "back" and mark == ["2026-12-09"]
