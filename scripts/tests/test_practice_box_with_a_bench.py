"""A practice box with a bench: a box of our own kept in a VM, where the shop's side of a change is
tried before any shop takes it. It is enrolled as any practice box, and a rollout across the fleet
leaves it out, as it leaves out the practice box without a bench."""
import pytest
import yaml

from fleet_tool import cli, config, upgrade
from test_fleet_tool import _script_bench_run


def _hotel_as_practice(scratch, vm="demo-hotel"):
    """box-003, a box with a bench, as a box of our own kept in a VM on the hub."""
    p = scratch / "fleet.yml"
    p.write_text(p.read_text().replace("    alias: hotel\n    host: hotel.example.test\n    business: A hotel\n    role: customer\n    owner: customer\n",
                                       f"    alias: hotel\n    host: hotel.example.test\n    business: A hotel\n    role: customer\n    owner: self\n    vm: {vm}\n"))
    assert next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-003").get("vm") == vm


def test_a_practice_box_with_a_bench_is_enrolled(scratch, fake):
    fake.hosts["vm.example.test"] = {"run": {}, "http": {}}
    assert cli.main(["onboard", "--host", "vm.example.test", "--business", "Practice shop", "--alias", "practice-shop",
                     "--vm", "practice-shop", "--owner", "self"]) == 0
    written = next(b for b in yaml.safe_load((scratch / "fleet.yml").read_text())["boxes"] if b["alias"] == "practice-shop")
    assert written["vm"] == "practice-shop" and written.get("platform", "frappe") == "frappe"
    loaded = next(b for b in config.load_inventory()["boxes"] if b["alias"] == "practice-shop")
    assert config.is_frappe(loaded) and loaded["vm"] == "practice-shop"


def test_a_customer_box_is_still_never_a_practice_box(scratch, fake):
    fake.hosts["vm.example.test"] = {"run": {}, "http": {}}
    with pytest.raises(SystemExit, match="a box of our own"):
        cli.main(["onboard", "--host", "vm.example.test", "--business", "A shop", "--alias", "a-shop", "--vm", "a-shop"])
    config.load_inventory()


def test_a_rollout_across_the_fleet_leaves_the_practice_box_with_a_bench_out(scratch, fake, monkeypatch, capsys):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    _hotel_as_practice(scratch)
    for host in ("hub.example.test", "shop.example.test"):
        _script_bench_run(fake, host, "bench-upgrade", "UPGRADE-OK 2026.10-r1")
    assert cli.main(["upgrade", "--all", "--now"]) == 0
    out = capsys.readouterr().out
    assert "== box-003: skipped (a practice box with a bench: fleet upgrade box-003 by name while it is on)" in out
    assert out.count("UPGRADE-OK 2026.10-r1") >= 2                                           # the hub and the shop went on
    assert not [c for c in fake.calls if c[0] == "run_on" and len(c) > 2 and c[1] == "box-003" and "systemd-run" in c[2]]


def test_a_practice_box_with_a_bench_named_by_itself_is_upgraded(scratch, fake, monkeypatch, capsys):
    monkeypatch.setattr(upgrade.time, "sleep", lambda s: None)
    _hotel_as_practice(scratch)
    _script_bench_run(fake, "hotel-tailnet.example.test", "bench-upgrade", "UPGRADE-OK 2026.10-r1")     # reached through its tailnet name
    assert cli.main(["upgrade", "box-003", "--now"]) == 0
    assert "skipped" not in capsys.readouterr().out
    assert [c for c in fake.calls if c[0] == "run_on" and len(c) > 2 and c[1] == "box-003" and "systemd-run" in c[2]]
