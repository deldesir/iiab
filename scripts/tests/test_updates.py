"""`fleet updates` and the probe's readings behind it: a machine held one PHP build behind is flagged, and one
that has every security update is not. The builds and dates below are written by hand, as a box shows them."""
import datetime as dt
import os
import subprocess
from pathlib import Path

import pytest
from conftest import GOOD_PROBE
from fleet_tool import checks, cli, config, updates

OLD, NEW = "8.3.6-0ubuntu0.24.04.14", "8.3.6-0ubuntu0.24.04.15"
NOON = int(dt.datetime(2026, 12, 22, 17, 0, tzinfo=dt.timezone.utc).timestamp())      # noon in Haiti
UP_TO_DATE = {"os_release": "Ubuntu 24.04.5 LTS", "php": f"php8.3-fpm|{NEW}|||active|enabled|{NOON}|{NOON - 9}|", "security_updates": "0",
              "security_left": "0", "security_list_h": "20", "auto_update_h": "9"}
HELD = {"php": f"php8.3-fpm|{OLD}|{NEW}|hold|active|enabled|{NOON}|{NOON - 9}|", "security_updates": "2", "security_left": "1"}

needs_apt = pytest.mark.skipif(subprocess.run(["/usr/bin/python3", "-c", "import apt_pkg"], capture_output=True).returncode != 0,
                               reason="the system's Python has no apt module")


def answer(**more) -> tuple[int, str]:
    return 0, GOOD_PROBE[1] + "\n" + "\n".join(f"{k}={v}" for k, v in (UP_TO_DATE | more).items())


def findings(box=None, **more) -> list[tuple[str, str]]:
    said = []
    updates.judge_updates(box or {}, checks.parse_probe(answer(**more)[1], []), lambda level, code, message: said.append((level, message)))
    return said


def package(name, build, extra=""):
    return f"Package: {name}\n{extra}Architecture: amd64\nMaintainer: x\nVersion: {build}\nDescription: x\n\n"


@pytest.fixture
def machine(tmp_path):
    """A machine's own apt folders: PHP one build behind and held, a library behind, an editor behind outside security."""
    lists, info, periodic = tmp_path / "var/lib/apt/lists", tmp_path / "var/lib/dpkg/info", tmp_path / "var/lib/apt/periodic"
    for d in (lists / "partial", info, periodic, tmp_path / "etc/apt/preferences.d", tmp_path / "var/cache/apt/archives/partial"):
        d.mkdir(parents=True)
    (tmp_path / "etc/apt/sources.list").write_text("".join(f"deb http://test.example/ubuntu {s} main\n" for s in ("noble-security", "noble-updates")))
    installed = "Status: install ok installed\n"
    (tmp_path / "var/lib/dpkg/status").write_text(
        package("php8.3-fpm", OLD, "Status: hold ok installed\n") + package("libexpat1", "2.6.1-2ubuntu0.3", installed) + package("nano", "7.2-2", installed)
        + package("curl", "8.5.0-2ubuntu10.6", installed))
    offered = {"noble-security": [("php8.3-fpm", NEW), ("libexpat1", "2.6.1-2ubuntu0.4"), ("curl", "8.5.0-2ubuntu10.6")],
               "noble-updates": [("php8.3-fpm", NEW), ("libexpat1", "2.6.1-2ubuntu0.5"), ("nano", "7.2-2ubuntu0.1")]}
    for suite, packages in offered.items():
        at = lists / f"test.example_ubuntu_dists_{suite}"
        Path(f"{at}_InRelease").write_text(f"Origin: Ubuntu\nLabel: Ubuntu\nSuite: {suite}\nCodename: noble\nArchitectures: amd64\nComponents: main\n")
        Path(f"{at}_main_binary-amd64_Packages").write_text("".join(package(n, b, f"Filename: {n}.deb\nSize: 1\nSHA256: {'0' * 64}\n") for n, b in packages))
    (info / "php8.3-fpm.list").write_text("")
    os.utime(info / "php8.3-fpm.list", (NOON, NOON))
    return tmp_path


def probe(root) -> dict:
    env = {**os.environ, "ROOT": str(root), "B": "", "TARGETS": "", "UNITS": "", "IIAB_ENV": "/nonexistent", "LOCAL_VARS": "/nonexistent"}
    return checks.parse_probe(subprocess.run(["bash", str(checks.PROBE)], capture_output=True, text=True, timeout=60, env=env).stdout, [])


@needs_apt
def test_the_probe_finds_a_php_held_one_build_behind(machine):
    raw = probe(machine)
    php = updates.php_of(raw)
    assert [(p["package"], p["build"], p["newer"], p["hold"], p["came"]) for p in php] == [("php8.3-fpm", OLD, NEW, "hold", str(NOON))]
    assert raw["security_updates"] == "2"        # php and libexpat1, whose fix a later build outside security has overtaken; never nano
    assert raw["auto_update_h"] == "never" and raw["security_left"] == "0" and raw["security_list_h"] == "0"


@needs_apt
def test_an_update_is_left_behind_only_when_the_automatic_run_came_after_the_list(machine):
    stamp, now = machine / "var/lib/apt/periodic/upgrade-stamp", dt.datetime.now().timestamp()
    stamp.write_text("")
    for ran, left in ((now - 7200, "0"), (now + 60, "1")):
        os.utime(stamp, (ran, ran))
        assert probe(machine)["security_left"] == left


@needs_apt
def test_a_machine_without_a_security_source_says_so(machine):
    for f in (machine / "var/lib/apt/lists").glob("*noble-security*"):
        f.unlink()
    assert probe(machine)["security_updates"] == "no list"


def test_a_machine_that_has_everything_has_no_finding():
    assert findings() == []


def test_an_older_probe_has_no_finding():
    said, older = [], "\n".join(line for line in GOOD_PROBE[1].splitlines() if line.split("=")[0] not in UP_TO_DATE)
    updates.judge_updates({}, checks.parse_probe(older, []), lambda *a: said.append(a))
    assert said == []


def test_a_held_build_is_a_warning_with_its_way_out():
    (php, waiting) = findings(**HELD)
    assert php[0] == "WARN" and OLD in php[1] and NEW in php[1] and "apt-mark unhold php8.3-fpm" in php[1]
    assert waiting[0] == "WARN" and waiting[1].startswith("2 security updates waiting") and "unattended-upgrades" in waiting[1]


def test_an_update_that_came_out_since_is_no_warning():
    said = findings(php=f"php8.3-fpm|{OLD}|{NEW}||active|enabled|{NOON}|{NOON}|", security_updates="1")
    assert [level for level, _ in said] == ["INFO", "INFO"] and all("the next automatic update brings" in m for _, m in said)
    assert said[1][1].startswith("1 security update waiting")


@pytest.mark.parametrize("more, words", [
    ({"php": f"php8.3-fpm|{NEW}|||active|enabled|{NOON - 99}|{NOON}|php-fpm8.3,opcache.so"}, "still runs files that an update replaced (php-fpm8.3, opcache.so)"),
    ({"php": f"php8.3-fpm|{NEW}|||failed|enabled|{NOON}|{NOON}|"}, "php8.3-fpm is failed"),
    ({"security_updates": "no list", "security_list_h": ""}, "name no security updates"),
    ({"security_list_h": "200"}, "8 days old"),
    ({"auto_update_h": "97"}, "last ended well 4 days ago"),
    ({"auto_update_h": "never"}, "have never ended well")])
def test_each_fault_is_one_warning_and_only_said_on_a_practice_machine(more, words):
    for box, level in (({}, "WARN"), ({"vm": "practice"}, "INFO")):
        said = findings(box, **more)
        assert len(said) == 1 and said[0][0] == level and words in said[0][1], said


def test_a_php_fpm_that_is_switched_off_is_no_fault():
    assert findings(php=f"php8.3-fpm|{NEW}|||inactive|disabled||{NOON}|") == []


def test_the_command_prints_a_line_per_machine_and_names_the_one_behind(scratch, fake, capsys):
    fake.hosts["hub.example.test"]["run"]["targets="] = answer()
    fake.hosts["shop.example.test"]["run"]["targets="] = answer(**HELD, reboot_required="1", reboot_for="libc6,")
    fake.hosts["hotel-tailnet.example.test"]["run"] = {}
    assert cli.main(["updates"]) == 0
    out = capsys.readouterr().out
    hub, shop, hotel = (next(ln for ln in out.splitlines() if ln.startswith(b)) for b in ("box-001", "box-002", "box-003"))
    assert NEW in hub and "after it, 22 Dec" in hub and hub.endswith("no") and "BEHIND" not in hub
    assert f"{OLD} BEHIND" in shop and "after it, 22 Dec" in shop and shop.endswith("needed (libc6)")
    assert "no answer" in hotel
    assert out.splitlines()[-1] == "UPDATES-LOOK box-002 (not read: box-003)"
    assert not any("mv " in c[2] or "apt" in c[2].split("\n")[0] for c in fake.calls if c[0] == "run_on")


def test_two_records_of_one_machine_are_one_line(scratch, fake, capsys):
    text = (scratch / "fleet.yml").read_text()
    (scratch / "fleet.yml").write_text(text + text[text.index("  - id: box-001"):text.index("  - id: box-002")].replace("box-001", "box-001-erp").replace("hubby", "hubby-erp"))
    fake.hosts["hub.example.test"]["run"]["targets="] = fake.hosts["shop.example.test"]["run"]["targets="] = answer()
    fake.hosts["hotel-tailnet.example.test"]["run"]["targets="] = answer()
    cli.main(["updates"])
    out = capsys.readouterr().out
    assert out.count("box-001") == 1 and out.splitlines()[-1] == "UPDATES-OK"


def test_the_nightly_check_carries_the_same_warning(scratch):
    inv = config.load_inventory()
    box = next(b for b in inv["boxes"] if b["id"] == "box-002")
    raw = checks.parse_probe(answer(**HELD, reboot_required="1", reboot_for="libc6,linux-base,")[1], [])
    said = {f["code"]: f["message"] for f in checks.evaluate(box, raw, inv, config.load_catalog())["findings"] if f["level"] == "WARN"}
    assert NEW in said["php"] and "2 security updates" in said["updates"]
    assert said["reboot"].startswith("reboot pending (for libc6, linux-base)")
