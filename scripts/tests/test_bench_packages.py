"""The Python packages and the Node.js that an upgrade brings, tries before the stop and puts back,
in the lab of test_bench_scripts.py. A package's line and its day stand in $LAB/index, the installed
Node.js in $LAB/node, what NodeSource offers in $LAB/node-newest."""
import pytest
import test_bench_scripts
from test_bench_scripts import Lab, Tools, named, verdict

lab, tools = test_bench_scripts.lab, test_bench_scripts.tools     # its fixtures

OLD, NEW = "26.8.1-1nodesource1", "26.15.1-1nodesource1"


def packages(lab: Lab) -> dict:
    return dict(line.split("==") for line in (lab.bench / "env" / "list").read_text().split())


def before_the_stop(lab: Lab) -> str:
    return lab.calls().split("systemctl stop")[0]


def offers(lab: Lab, node: str = OLD, newest: str = NEW) -> None:
    (lab.root / "node").write_text(node)
    (lab.root / "node-newest").write_text(newest)


def node(lab: Lab) -> str:
    return (lab.root / "node").read_text()


# ---- the packages

def test_an_upgrade_brings_the_newest_packages_and_a_rollback_the_ones_of_before(lab):
    was = packages(lab)
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK", out
    assert was == {"click": "8.2.1", "urllib3": "2.8.0"} and packages(lab) == {"click": "8.2.1", "urllib3": "2.8.1"}
    assert "Python packages that move: 1\n  urllib3 2.8.0 -> 2.8.1\n" in out
    lab.later(1)
    out = lab.rollback()
    assert verdict(out).startswith("ROLLBACK-OK") and packages(lab) == was, out
    assert "each goes back to its release before the upgrade (2 on the list)" in out


def test_the_packages_are_put_in_after_the_stop_from_what_was_fetched_before_it(lab):
    lab.upgrade(lab.B)
    pins = [i for i, line in enumerate(lab.calls().splitlines()) if line.startswith("uv pip install") and line.endswith("--no-deps -r - --python env/bin/python")]
    stop = next(i for i, line in enumerate(lab.calls().splitlines()) if line.startswith("systemctl stop"))
    assert len(pins) == 1 and pins[0] > stop
    assert "1 pip install --quiet --no-deps -r - --python env/bin/python" in (lab.root / "uv-offline").read_text().splitlines()      # without the network


def test_the_uv_that_puts_the_packages_in_is_the_one_that_fetched_them(lab, tools):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and Tools.OLD["uv"] != tools.now()["uv"] == named()["uv"]
    put_in = [line for line in (lab.root / "uv-offline").read_text().splitlines() if line.endswith("--no-deps -r - --python env/bin/python")]
    assert [line[0] for line in put_in] == ["1"] and packages(lab)["urllib3"] == "2.8.1"      # once, without the network


@pytest.mark.parametrize("of, says", [("env/bin", "could not be listed for the rollback"), ("/bench-ahead.", "could not be fetched")])
def test_a_list_of_packages_that_is_cut_short_stops_the_upgrade(lab, of, says):
    (lab.root / "fail-list").write_text(of)                                    # the first package is written, and then the disk is full
    out = lab.upgrade(lab.B)
    assert f"{says}. Nothing was stopped" in verdict(out) and "systemctl" not in lab.calls(), out


def test_packages_that_were_not_all_fetched_come_from_the_network(lab):
    lab.fail("pins-offline1")
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and packages(lab)["urllib3"] == "2.8.1"


def test_a_release_takes_the_packages_that_were_a_week_old_when_it_was_captured(lab):
    (lab.root / "index").write_text("click==8.2.1 2025\nurllib3==2.8.1 2026-10-01\nurllib3==2.9.0 2026-10-10\nurllib3==2.9.1 2026-10-28\n")
    manifest = lab.root / "manifest"
    manifest.write_text(f"release=lab\ncaptured=2026-10-15T10:00:00Z\nfrappe={lab.B}\n")
    assert verdict(lab._run("bench-upgrade.sh", MANIFEST=str(manifest))) == "UPGRADE-OK" and packages(lab)["urllib3"] == "2.8.1"
    assert "--exclude-newer 2026-10-08T10:00:00Z" in before_the_stop(lab)
    lab.later(24)                                                              # 2 November
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK" and packages(lab)["urllib3"] == "2.9.0"      # a release that names no day: a week old today


def two_apps(lab: Lab) -> None:
    other = lab.bench / "apps" / "print_designer"
    lab.git("clone", "-q", str(lab.upstream), str(other), cwd=lab.root)
    lab.git("checkout", "-q", "-B", "develop", lab.A, cwd=other)
    (lab.bench / "sites" / "apps.txt").write_text("frappe\nprint_designer\n")


def upgrade_of_two_that_disagree(lab: Lab, uv_says: str = "No solution found when resolving dependencies") -> str:
    (lab.root / "apps-disagree").write_text(uv_says + "\n")
    two_apps(lab)
    manifest = lab.root / "manifest"
    manifest.write_text(f"release=lab\nfrappe={lab.B}\nprint_designer={lab.A}\n")
    return lab._run("bench-upgrade.sh", MANIFEST=str(manifest))


def chosen_in(lab: Lab) -> list:
    return [line.split()[0] for line in (lab.root / "uv-folders").read_text().splitlines() if "--exclude-newer" in line]


def test_packages_are_chosen_in_frappes_folder_where_uv_reads_its_exceptions(lab):
    lab.upgrade(lab.B)
    assert chosen_in(lab) == ["frappe"]


def test_an_app_that_asks_for_a_younger_package_gets_it(lab):
    (lab.root / "too-old").write_text("2026-10-26")                            # no answer from an index of before this day
    (lab.root / "index").write_text("click==8.2.1 2025\nurllib3==2.8.1 2026-10-01\nurllib3==2.9.1 2026-10-28\n")
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and packages(lab)["urllib3"] == "2.9.1" and "less than a week old: the newest ones of 2026-11-01T" in out, out


@pytest.mark.parametrize("times", [1, 2])
def test_a_line_that_drops_leaves_the_week_of_waiting_as_it_is(lab, times):
    (lab.root / "index").write_text("click==8.2.1 2025\nurllib3==2.8.1 2026-10-01\nurllib3==2.9.1 2026-10-28\n")
    (lab.root / "line-drops").write_text("once\n" * times)
    out = lab.upgrade(lab.B)
    assert "could not be fetched. Nothing was stopped" in verdict(out) and "Failed to fetch" in out and "systemctl" not in lab.calls(), out
    assert "less than a week old" not in out and "do not agree" not in out
    (lab.root / "line-drops").write_text("")
    lab.later(1)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and packages(lab)["urllib3"] == "2.8.1"


def test_an_upgrade_of_one_app_asks_what_the_others_accept_too(lab):
    two_apps(lab)
    manifest = lab.root / "manifest"
    manifest.write_text(f"release=lab\nprint_designer={lab.A}\n")
    out = lab._run("bench-upgrade.sh", MANIFEST=str(manifest), APPS="print_designer")
    assert verdict(out) == "UPGRADE-OK" and packages(lab)["urllib3"] == "2.8.1" and lab.head() == lab.A, out
    asked = next(line for line in before_the_stop(lab).splitlines() if "--exclude-newer" in line)
    assert "/frappe " in asked and "/print_designer " in asked and chosen_in(lab) == ["frappe"]


def test_an_app_that_no_packages_fit_leaves_the_site_open_on_its_old_release(lab):
    (lab.root / "none-for").write_text("print_designer")                       # frappe's are there by then: half a list
    out = upgrade_of_two_that_disagree(lab)
    assert verdict(out).startswith("UPGRADE-FAILED: the packages of the new release could not be fetched. Nothing was stopped"), out
    assert "systemctl" not in lab.calls() and packages(lab)["urllib3"] == "2.8.0" and lab.head() == lab.A


@pytest.mark.parametrize("accepted", [True, False])
def test_a_package_that_is_newer_already_stays_where_the_apps_accept_it(lab, accepted):
    (lab.bench / "env" / "list").write_text("click==9.0.0\nurllib3==2.8.0\n")
    (lab.root / "not-accepted").write_text("" if accepted else "click==9.0.0\n")
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and packages(lab) == {"click": "9.0.0" if accepted else "8.2.1", "urllib3": "2.8.1"}, out
    assert ("click 9.0.0: kept, newer than the release's 8.2.1" in out) == accepted


# python-barcode, 26 December 2026: frappe asks for 0.16 and print_designer for 0.15. The second is what uv says of two git links.
@pytest.mark.parametrize("uv_says", ["No solution found when resolving dependencies", "Requirements contain conflicting URLs for package `pypika`"])
def test_apps_that_ask_for_different_releases_are_installed_one_by_one(lab, uv_says):
    out = upgrade_of_two_that_disagree(lab, uv_says)
    assert verdict(out) == "UPGRADE-OK" and "the apps do not agree on every package: one by one, as bench does" in out, out
    calls = [line for line in before_the_stop(lab).splitlines() if line.startswith("uv pip install")]
    together, bare, first, last = calls
    assert together.count(" -e ") == bare.count(" -e ") == 2 and "--no-deps" in bare          # every app is there before one of them asks for another
    assert first.count(" -e ") == 1 and "/frappe " in first and "/print_designer " in last    # in the bench's own order: the last one wins
    assert chosen_in(lab) == ["frappe"] * 4


def test_a_package_that_breaks_an_app_is_found_before_the_stop(lab):
    (lab.root / "breaks").write_text("urllib3==2.8.1\n")
    out = lab.upgrade(lab.B)
    assert verdict(out).startswith("UPGRADE-FAILED: the new release does not load with its packages. Nothing was stopped") and "cannot load frappe ImportError" in out, out
    assert "systemctl" not in lab.calls() and packages(lab)["urllib3"] == "2.8.0" and lab.head() == lab.A


def test_an_environment_that_cannot_be_tried_stops_the_upgrade(lab):
    (lab.root / "env-python").write_text("#!/bin/bash\nexit 1\n")
    out = lab.upgrade(lab.B)
    assert "could not be tried with its packages. Nothing was stopped" in verdict(out) and "systemctl" not in lab.calls(), out


def test_a_list_of_packages_that_is_empty_stops_the_upgrade(lab):
    (lab.bench / "env" / "list").write_text("")
    out = lab.upgrade(lab.B)
    assert "could not be listed for the rollback. Nothing was stopped" in verdict(out) and "systemctl" not in lab.calls(), out


def test_a_failed_upgrade_has_its_old_packages_again(lab):
    was = packages(lab)
    lab.fail("build")
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-BACK") and packages(lab) == was


def test_a_rollback_without_the_old_packages_goes_on_and_says_so(lab):
    lab.upgrade(lab.B)
    lab.later(1)
    lab.fail("pins-offline")                                                   # what was fetched is gone, and there is no network
    lab.fail("pins-offline1")
    out = lab.rollback()
    assert verdict(out).startswith("ROLLBACK-OK") and "some Python packages stay at a newer release" in verdict(out) and lab.head() == lab.A, out


def test_a_rollback_whose_list_is_gone_says_so_in_the_plan(lab):
    lab.upgrade(lab.B)
    next(lab.hold.glob("*/packages.before")).unlink()
    lab.later(1)
    assert "the list the upgrade held is gone" in lab.rollback(DRY_RUN="1")
    out = verdict(lab.rollback())
    assert "the list the upgrade held is gone" in out and "could not be fetched" not in out     # said once, and not tried


# ---- Node.js

def test_an_upgrade_brings_the_newest_node_of_its_line_and_a_rollback_puts_the_old_one_back(lab):
    offers(lab)
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and node(lab) == NEW, out
    assert "Node.js 26.8.1 -> 26.15.1" not in verdict(out) and f"Node.js {NEW}" in out
    calls = before_the_stop(lab)
    assert calls.index(f"node {NEW} apps/frappe/socketio.js port 8099") < calls.index(f"nodejs_{NEW}_")     # tried first, then put in, all while the site runs on
    assert "NEEDRESTART_SUSPEND=1" in next(line for line in calls.splitlines() if "--allow-downgrades" in line)
    assert [p.name.split("_")[1] for p in lab.hold.glob("*/nodejs_*.deb")] == [OLD]                          # the old one alone is held
    lab.later(1)
    out = lab.rollback()
    assert verdict(out).startswith("ROLLBACK-OK") and node(lab) == OLD and f"Node.js {NEW} -> {OLD}" in out, out


def test_a_preflight_says_that_node_would_move_and_leaves_it(lab):
    offers(lab)
    out = lab.upgrade(lab.B, PREFLIGHT_ONLY="1")
    assert verdict(out).startswith("PREFLIGHT-OK") and "Node.js 26.8.1 -> 26.15.1" in verdict(out) and node(lab) == OLD, out
    assert " install " not in lab.calls().replace("uv pip install", "").replace("python install", "") and not list((lab.root / "stage").iterdir())


@pytest.mark.parametrize("have, newest", [(NEW, NEW), (NEW, OLD), (OLD, "28.0.0-1nodesource1"), ("26.4.0+dfsg-1ubuntu1", NEW)])
def test_node_stays_where_its_line_has_nothing_newer_or_another_source_brought_it(lab, have, newest):
    offers(lab, have, newest)
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and node(lab) == have and f"Node.js {have}: kept" in out and " download " not in lab.calls(), out


@pytest.mark.parametrize("what, code, says", [("node-gone", 100, "could not both be downloaded"), ("node-gone", 0, "could not both be downloaded"),
                                              (f"silent-on-{NEW}", 0, f"the realtime service does not answer on {NEW}")])
def test_a_node_that_cannot_go_back_or_does_not_work_is_left_out_of_the_upgrade(lab, what, code, says):
    offers(lab)
    (lab.root / what).write_text(str(code))
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and node(lab) == OLD and says in out and "WARNING: " in out, out
    assert "PREV_NODE" not in lab.record() and not list((lab.root / "stage").iterdir())


def test_a_node_that_cannot_be_put_in_place_is_left_out_of_the_upgrade(lab):
    offers(lab)
    (lab.root / f"fail-node-{NEW}").touch()
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and node(lab) == OLD and f"WARNING: Node.js {OLD}: kept, as {NEW} could not be put in place" in out, out
    assert "NODE_HELD" not in lab.record() and not list(lab.hold.glob("*/nodejs_*.deb"))


def test_a_node_that_is_gone_after_a_failed_install_stops_the_upgrade(lab):
    offers(lab)
    for v in (OLD, NEW):
        (lab.root / f"fail-node-{v}").touch()
    (lab.root / "node-lost").touch()                                           # an install that ends with neither
    out = lab.upgrade(lab.B)
    assert "nor the one in use put back" in verdict(out) and "Nothing was stopped" in verdict(out) and "systemctl" not in lab.calls(), out


def cut_short_after_node(lab: Lab) -> dict:
    offers(lab)
    (lab.root / "KILL-in-put-node").touch()
    assert verdict(lab.upgrade(lab.B)) == "" and node(lab) == NEW and "systemctl" not in lab.calls()     # a power cut leaves no verdict
    lab.later(24)
    return lab.record()


def test_an_upgrade_cut_short_once_node_is_in_is_put_right_by_the_next_one(lab):
    first = cut_short_after_node(lab)
    out = lab.upgrade(lab.B, PREFLIGHT_ONLY="1")
    assert verdict(out).startswith("PREFLIGHT-OK") and f"the upgrade begun {first['STAMP']} was cut short" in out and node(lab) == NEW
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and f"Node.js {OLD} is back" in out and node(lab) == NEW and lab.record()["PREV_NODE"] == OLD, out
    lab.later(1)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and node(lab) == OLD


def test_a_node_that_cannot_go_back_after_a_cut_holds_nothing_up(lab):
    cut_short_after_node(lab)
    next(lab.hold.glob(f"*/nodejs_{OLD}_*.deb")).unlink()
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and "WARNING: " in out and f"Node.js stays at {NEW}" in out and node(lab) == NEW, out


def test_an_apt_that_is_busy_is_waited_for_less_long_once_the_shop_is_closed(lab):
    offers(lab)
    lab.fail("build")
    lab.upgrade(lab.B)
    waits = [line.split("DPkg::Lock::Timeout=")[1].split()[0] for line in lab.calls().splitlines() if "--allow-downgrades" in line]
    assert waits == ["300", "60"]
    lab.mend("build")
    lab.later(1)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(1)
    lab.rollback()
    waits = [line.split("DPkg::Lock::Timeout=")[1].split()[0] for line in lab.calls().splitlines() if "--allow-downgrades" in line]
    assert waits[-1] == "60"


@pytest.mark.parametrize("step", ["dump", "build", "migrate"])
def test_a_failed_upgrade_has_its_old_node_again(lab, step):
    offers(lab)
    lab.fail(step)
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-BACK") and node(lab) == OLD


def test_an_apt_that_is_broken_gives_way_to_dpkg(lab):
    offers(lab)
    lab.fail("apt")
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and node(lab) == NEW and "dpkg --configure -a" in lab.calls()


def test_an_old_node_that_cannot_come_back_does_not_keep_the_shop_closed(lab):
    offers(lab)
    lab.fail("build")
    (lab.root / f"fail-node-{OLD}").touch()
    out = lab.upgrade(lab.B)
    assert verdict(out).startswith("UPGRADE-BACK") and f"Node.js stays at {NEW}" in verdict(out) and lab.head() == lab.A, out


def test_a_new_release_whose_realtime_service_is_silent_goes_back(lab):
    (lab.root / "realtime-silent-at").write_text(lab.B)
    out = lab.upgrade(lab.B)
    assert verdict(out).startswith("UPGRADE-BACK: the realtime service of the new release does not answer") and lab.head() == lab.A, out


def test_a_realtime_service_that_was_silent_before_holds_nothing_up(lab):
    (lab.root / "realtime").write_text("000")
    (lab.root / "realtime-silent-at").write_text(lab.B)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"


def test_a_named_release_leaves_the_packages_and_node_alone_on_the_way_back(lab):
    offers(lab)
    lab.upgrade(lab.B)
    lab.later(1)
    manifest = lab.root / "older"
    manifest.write_text(f"release=older\nfrappe={lab.A}\n")
    out = lab.rollback(MANIFEST=str(manifest), RESTORE="0")
    assert verdict(out).startswith("ROLLBACK-OK") and node(lab) == NEW and packages(lab)["urllib3"] == "2.8.1", out
