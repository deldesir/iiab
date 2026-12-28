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
HELD = {"php": f"php8.3-fpm|{OLD}|{NEW}|hold|active|enabled|{NOON}|{NOON - 9}|", "security_updates": "2", "security_left": "2"}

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
    assert [(p["package"], p["build"], p["newer"], p["stays"], p["came"]) for p in php] == [("php8.3-fpm", OLD, NEW, "hold", str(NOON))]
    assert raw["security_updates"] == "2"        # php and libexpat1, whose fix a later build outside security has overtaken; never nano
    assert raw["auto_update_h"] == "never" and raw["security_left"] == "0" and raw["security_list_h"] == "0"


def install(machine, build, state="install"):
    status = machine / "var/lib/dpkg/status"
    status.write_text(package("php8.3-fpm", build, f"Status: {state} ok installed\n") + status.read_text().split("\n\n", 1)[1])


@needs_apt
def test_an_update_is_left_behind_when_the_automatic_run_came_after_the_list_or_names_it(machine):
    stamp, kept, now = machine / "var/lib/apt/periodic/upgrade-stamp", machine / "var/lib/unattended-upgrades/kept-back", dt.datetime.now().timestamp()
    install(machine, OLD)
    stamp.write_text("")
    kept.parent.mkdir(parents=True)
    # the list was fetched again since the run, which alone would read as "came out since"
    for ran, names, left, stays in ((now - 7200, "", "0", ""), (now + 60, "", "2", "left"), (now - 7200, "nano php8.3-fpm", "1", "left"), (now - 7200, "libexpat1", "1", "")):
        kept.write_text(names)
        os.utime(stamp, (ran, ran))
        raw = probe(machine)
        assert (raw["security_left"], updates.php_of(raw)[0]["stays"]) == (left, stays)


@needs_apt
def test_a_php_that_the_distribution_does_not_offer_is_told_apart(machine):
    for build, stays in (("8.3.30-1+ubuntu24.04.1+deb.sury.org+1", "foreign"), (NEW, "")):
        install(machine, build)
        (php,) = updates.php_of(probe(machine))
        assert (php["newer"], php["stays"]) == ("", stays)


@needs_apt
def test_the_paid_list_does_not_make_an_old_one_look_fresh(machine):
    lists = machine / "var/lib/apt/lists"
    old = dt.datetime.now().timestamp() - 40 * 86400
    os.utime(lists / "test.example_ubuntu_dists_noble-security_InRelease", (old, old))
    (lists / "esm.ubuntu.com_apps_ubuntu_dists_noble-apps-security_InRelease").write_text("Origin: UbuntuESMApps\nSuite: noble-apps-security\n")
    assert probe(machine)["security_list_h"] == "960"


@needs_apt
def test_an_apt_that_cannot_be_read_is_a_warning_and_not_silence(machine):
    (machine / "etc/apt/sources.list").write_text("nonsense\n")
    raw, said = probe(machine), []
    updates.judge_updates({}, raw, lambda level, code, message: said.append((level, message)))
    assert raw["security_updates"] == "" and [level for level, _ in said] == ["WARN"] and "could not be read" in said[0][1]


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
    assert waiting[1].endswith("left 2, and /var/log/unattended-upgrades on the box says why")
    assert php[0] == "WARN" and OLD in php[1] and NEW in php[1] and "apt-mark unhold php8.3-fpm" in php[1]
    assert waiting[0] == "WARN" and waiting[1].startswith("2 security updates waiting") and "unattended-upgrades" in waiting[1]


def test_an_update_that_came_out_since_is_no_warning():
    said = findings(php=f"php8.3-fpm|{OLD}|{NEW}||active|enabled|{NOON}|{NOON}|", security_updates="1")
    assert [level for level, _ in said] == ["INFO", "INFO"] and all("the next automatic update brings" in m for _, m in said)
    assert said[1][1].startswith("1 security update waiting")


@pytest.mark.parametrize("ran, words", [("31", "for 31 hours"), ("never", "yet")])
def test_an_update_that_waits_while_no_automatic_run_ends_well_is_a_warning(ran, words):
    said = findings(php=f"php8.3-fpm|{OLD}|{NEW}||active|enabled|{NOON}|{NOON}|", security_updates="1", auto_update_h=ran)
    assert [level for level, _ in said][:2] == ["WARN", "WARN"] and all(f"no automatic update has ended well {words}" in m for _, m in said[:2])


@pytest.mark.parametrize("more, words", [
    ({"php": f"php8.3-fpm|{NEW}|||active|enabled|{NOON - 99}|{NOON}|php-fpm8.3,opcache.so"}, "still runs files that an update replaced (php-fpm8.3, opcache.so)"),
    ({"php": f"php8.3-fpm|{NEW}|||failed|enabled|{NOON}|{NOON}|"}, "php8.3-fpm is failed"),
    ({"security_updates": "no list", "security_list_h": ""}, "has no list of security updates"),
    ({"php": f"php8.3-fpm|8.3.30-1+sury|||active|enabled|{NOON}|{NOON}|".replace("|||", "||foreign|")}, "comes from no source of the distribution"),
    ({"php": "", "security_updates": "", "security_left": ""}, "apt could not be read"),
    ({"security_list_h": "200"}, "8 days old"),
    ({"auto_update_h": "97"}, "last ended well 4 days ago"),
    ({"auto_update_h": "never"}, "have never ended well")])
def test_each_fault_is_one_warning_and_only_said_on_a_practice_machine(more, words):
    for box, level in (({}, "WARN"), ({"vm": "practice"}, "INFO")):
        said = findings(box, **more)
        assert len(said) == 1 and said[0][0] == level and words in said[0][1], said


def test_a_whole_php_replaced_names_the_program_and_a_few_files():
    ((_, said),) = findings(php=f"php8.3-fpm|{NEW}|||active|enabled|{NOON - 99}|{NOON}|calendar.so,ctype.so,exif.so,ffi.so,php-fpm8.3")
    assert "(php-fpm8.3, calendar.so, ctype.so and 2 more)" in said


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


def test_the_last_line_is_never_ok_when_a_machine_was_not_read(scratch, fake, capsys, monkeypatch):
    for host in ("hub", "shop"):
        fake.hosts[f"{host}.example.test"]["run"]["targets="] = answer(kernel_newest="")
    fake.hosts["hotel-tailnet.example.test"]["run"] = {}
    cli.main(["updates"])
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == "UPDATES-UNREAD box-003" and "needed" not in out      # and an unknown kernel asks for no restart
    fake.hosts["hotel-tailnet.example.test"]["run"]["targets="] = answer(php="", security_updates="")
    cli.main(["updates"])
    assert capsys.readouterr().out.splitlines()[-1] == "UPDATES-LOOK box-003"
    monkeypatch.setattr(updates, "judge_updates", lambda box, raw, f: f("INFO", "updates", "as on a practice machine"))
    cli.main(["updates"])
    assert capsys.readouterr().out.splitlines()[-1] == "UPDATES-UNREAD box-003"


@pytest.mark.parametrize("more", [{"reboot_required": "1"}, {"kernel_running": "6.8.0-1", "kernel_newest": "6.8.0-2"}])
def test_a_machine_that_only_needs_a_restart_is_named_in_the_last_line(scratch, fake, capsys, more):
    for host in ("hub.example.test", "shop.example.test", "hotel-tailnet.example.test"):
        fake.hosts[host]["run"]["targets="] = answer(**(more if "shop" in host else {}))
    cli.main(["updates"])
    assert capsys.readouterr().out.splitlines()[-1] == "UPDATES-LOOK box-002"


def test_an_ubuntu_not_yet_released_is_not_blamed_for_its_old_list():
    assert findings(security_list_h="1750", os_release="Ubuntu Test Release (development branch)") == []
    assert len(findings(security_list_h="1750")) == 1


def test_an_offline_machine_answers_only_while_its_report_is_fresh(scratch, monkeypatch):
    box, raw = {"id": "box-003", "mode": "push"}, checks.parse_probe(answer()[1], [])
    for hours, read in ((2, True), (60 * 24, False)):
        when = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
        monkeypatch.setattr(checks, "latest_report", lambda _box, when=when: {"checked_at": when.isoformat(timespec="seconds"), "raw": raw})
        got, why = updates.read(box)
        assert (got is not None) == read and (read or "1440 hours old" in why)
    monkeypatch.setattr(checks, "latest_report", lambda _box: {"error": "connection refused"})
    assert updates.read(box) == (None, "the fleet site did not answer: connection refused")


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
