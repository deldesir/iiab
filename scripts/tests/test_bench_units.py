"""The bench's systemd units are root's own files, a plain run puts them in place without a restart, and bench's account asks root for nothing."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from test_erpnext_role import _files_a_run_includes

ROLE = Path(__file__).resolve().parents[2] / "roles" / "erpnext"
PLACE = ROLE / "files" / "place-bench-units.sh"
BENCH = "/home/frappe/frappe-bench"
SERVICES = ["frappe-bench-frappe-web.service", "frappe-bench-frappe-schedule.service", "frappe-bench-frappe-default-worker@.service",
            "frappe-bench-frappe-short-worker@.service", "frappe-bench-frappe-long-worker@.service", "frappe-bench-node-socketio.service",
            "frappe-bench-redis-cache.service", "frappe-bench-redis-queue.service"]
TARGETS = ["frappe-bench.target", "frappe-bench-web.target", "frappe-bench-workers.target", "frappe-bench-redis.target"]
# What a shop runs, read on one that sells (Ubuntu 24.04, 29 December 2026).
RUNS = {
    "frappe-bench-frappe-web.service": (f"{BENCH}/env/bin/gunicorn -b 127.0.0.1:8000 -w 5 -t 300 --max-requests 5000 --max-requests-jitter 500 frappe.app:application --preload", f"{BENCH}/sites"),
    "frappe-bench-frappe-schedule.service": ("/home/frappe/.local/bin/bench schedule", BENCH),
    "frappe-bench-frappe-default-worker@.service": ("/home/frappe/.local/bin/bench worker --queue default", BENCH),
    "frappe-bench-frappe-short-worker@.service": ("/home/frappe/.local/bin/bench worker --queue short", BENCH),
    "frappe-bench-frappe-long-worker@.service": ("/home/frappe/.local/bin/bench worker --queue long", BENCH),
    "frappe-bench-node-socketio.service": ("/home/frappe/.local/bin/bench socketio", BENCH),
    "frappe-bench-redis-cache.service": (f"/usr/bin/redis-server {BENCH}/config/redis_cache.conf", f"{BENCH}/sites"),
    "frappe-bench-redis-queue.service": (f"/usr/bin/redis-server {BENCH}/config/redis_queue.conf", f"{BENCH}/sites"),
}
WANTS = {
    "frappe-bench.target": {"Requires": "frappe-bench-web.target frappe-bench-workers.target frappe-bench-redis.target"},
    "frappe-bench-web.target": {"Wants": "frappe-bench-frappe-web.service frappe-bench-node-socketio.service"},
    "frappe-bench-workers.target": {"Wants": "frappe-bench-frappe-default-worker@1.service frappe-bench-frappe-short-worker@1.service frappe-bench-frappe-long-worker@1.service"},
    "frappe-bench-redis.target": {"Wants": "frappe-bench-redis-cache.service frappe-bench-redis-queue.service"},
}


def _tasks(name):
    """Every task of a file, those inside a block too, each with what the block gives it."""
    def flat(tasks, tags=(), variables=None):
        for task in tasks:
            seen = {**task, "tags": [*tags, *task.get("tags", [])], "vars": {**(variables or {}), **task.get("vars", {})}}
            if "block" in task:
                for part in ("block", "rescue", "always"):
                    yield from flat(task.get(part, []), seen["tags"], seen["vars"])
            else:
                yield seen
    return list(flat(yaml.safe_load((ROLE / "tasks" / name).read_text())))


def _all_tasks():
    return [(f.name, task) for f in sorted((ROLE / "tasks").glob("*.yml")) for task in _tasks(f.name)]


@pytest.fixture(scope="module")
def written(tmp_path_factory):
    """The units as the role's own task writes them, over the role's own defaults."""
    where = tmp_path_factory.mktemp("units")
    new = where / "new"
    new.mkdir()
    task = next(t for t in _tasks("bench-units.yml") if "bench_units_new.path" in str(t.get("ansible.builtin.template", {}).get("dest")))
    play = where / "play.yml"
    play.write_text(yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False,
                                     "vars": {**yaml.safe_load((ROLE / "defaults" / "main.yml").read_text()), "bench_units_new": {"path": str(new)}},
                                     "tasks": [{k: v for k, v in task.items() if k != "tags"}]}]))
    (where / "templates").symlink_to(ROLE / "templates")
    run = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play)], capture_output=True, text=True, cwd=where)
    assert run.returncode == 0, run.stdout + run.stderr
    return new


def _read(unit):
    out = {}
    for line in unit.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            out.setdefault(key, []).append(value)
    return out


def test_the_units_run_what_a_shop_runs(written):
    assert sorted(p.name for p in written.iterdir()) == sorted(SERVICES + TARGETS)
    for name, (command, folder) in RUNS.items():
        unit = _read(written / name)
        assert (unit["ExecStart"], unit["WorkingDirectory"], unit["Restart"]) == ([command], [folder], ["always"]), name
    assert _read(written / "frappe-bench-node-socketio.service")["After"] == ["frappe-bench-frappe-web.service"]
    for name, wants in WANTS.items():
        unit = _read(written / name)
        assert {k: v[0] for k, v in unit.items() if k in ("Requires", "Wants")} == wants, name
        assert unit["WantedBy"] == ["multi-user.target"]
    part = {"frappe": "workers", "node": "web", "redis": "redis"}
    for name in SERVICES:
        kind = "web" if name.endswith("-web.service") else part[name.split("-")[2]]
        assert _read(written / name)["PartOf"] == [f"frappe-bench-{kind}.target"], name     # a target that restarts takes it along


def test_a_service_runs_as_the_account_and_root_opens_nothing_in_its_folder(written):
    for name in SERVICES:
        unit = _read(written / name)
        assert (unit["User"], unit["Group"]) == (["frappe"], ["frappe"]), name
        for key, values in unit.items():
            if key.startswith("Exec"):
                assert all(v.startswith("/") for v in values), f"{name}: {key} runs with more rights than the account's"
            if key.startswith("Standard"):     # systemd opens these as root, before it becomes the account
                assert all(re.fullmatch(r"append:/var/log/frappe-bench-[a-z-]+(\.error)?\.log", v) for v in values), f"{name}: {values}"
            assert key not in ("EnvironmentFile", "LoadCredential", "PIDFile", "RootDirectory", "BindPaths"), f"{name}: root reads {key}"
        assert len(unit["StandardOutput"]) == len(unit["StandardError"]) == 1


def test_no_two_services_but_the_workers_share_a_log_and_each_log_is_rotated(written):
    logs = {name: _read(written / name)["StandardOutput"][0].removeprefix("append:") for name in SERVICES}
    of_workers = {logs[name] for name in SERVICES if "worker@" in name}
    assert len(of_workers) == 1 and len(set(logs.values())) == len(SERVICES) - 2
    rotated = next(t["ansible.builtin.copy"] for t in _tasks("bench-units.yml") if "logrotate.d" in str(t.get("ansible.builtin.copy", {}).get("dest")))["content"]
    assert rotated.startswith("/var/log/frappe-bench-*.log {")
    assert "copytruncate" in rotated and re.search(r"maxsize \d+M", rotated)     # the services keep the file open, and the workers write 13 MB a day


def test_the_stop_during_an_upgrade_holds_every_service_that_sells(written):
    prefixes = {tuple(t["loop"]) for t in _tasks("upgrade-return.yml") if "loop" in t}
    assert prefixes == {("frappe-bench-frappe-", "frappe-bench-node-")}
    assert all(name.startswith(next(iter(prefixes))) or name.startswith("frappe-bench-redis-") for name in SERVICES)
    assert {name for name in SERVICES if not name.startswith(next(iter(prefixes)))} == {"frappe-bench-redis-cache.service", "frappe-bench-redis-queue.service"}


# ---- put in place

@pytest.fixture
def box(tmp_path, written):
    """A box as the shops are: the units are links into the account's folder. systemctl and systemd-analyze write down what they're asked."""
    units, home, new, tools = (tmp_path / n for n in ("system", "home/frappe", "new", "tools"))
    theirs = home / "frappe-bench/config/systemd"
    for d in (units / "multi-user.target.wants", theirs, tools):
        d.mkdir(parents=True)
    shutil.copytree(written, new)
    for name in SERVICES + TARGETS:
        (theirs / name).write_text(f"# {name} as bench made it\n")
        (units / name).symlink_to(theirs / name)
    for name in ("frappe-bench.target", "frappe-bench-workers.target"):
        (units / "multi-user.target.wants" / name).symlink_to(theirs / name)
    calls = tmp_path / "calls"
    calls.touch()
    for tool in ("systemctl", "systemd-analyze"):
        (tools / tool).write_text(f'#!/bin/bash\necho "{tool} $*" >> {calls}\n[ ! -e {tmp_path}/{tool}-fails ]\n')
        (tools / tool).chmod(0o755)

    class Box:
        def __init__(self):
            self.units, self.theirs, self.new, self.home, self.tmp = units, theirs, new, home, tmp_path

        def place(self):
            calls.write_text("")
            shutil.copytree(written, new, dirs_exist_ok=True)
            run = subprocess.run(["/bin/bash", str(PLACE), str(new), str(units), str(home)], capture_output=True, text=True,
                                 env={"PATH": f"{tools}:{os.environ['PATH']}"})
            self.said, self.calls, self.rc = run.stdout.splitlines(), calls.read_text().splitlines(), run.returncode
            return self
    return Box()


def _links_into(folder, home):
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_symlink() and str(p.resolve()).startswith(str(home)))


def test_links_become_files_that_the_account_cannot_write(box, written):
    before = (box.theirs / "frappe-bench.target").read_text()
    assert box.place().rc == 0
    for name in SERVICES + TARGETS:
        unit = box.units / name
        assert not unit.is_symlink() and unit.read_text() == (written / name).read_text(), name
        assert (unit.stat().st_uid, unit.stat().st_mode & 0o777) == (os.getuid(), 0o644), name
    assert _links_into(box.units, box.home) == []
    assert (box.units / "multi-user.target.wants/frappe-bench.target").resolve() == box.units / "frappe-bench.target"     # it still starts at boot
    assert (box.theirs / "frappe-bench.target").read_text() == before     # replaced, not written through
    assert {f"unit: {n}" for n in SERVICES + TARGETS} <= {line.split(" (")[0] for line in box.said}


def test_systemd_reads_the_new_units_and_nothing_restarts(box):
    box.place()
    asked = [c for c in box.calls if c.startswith("systemctl")]
    assert asked == ["systemctl daemon-reload"]


def test_a_second_run_changes_and_says_nothing(box):
    box.place()
    stamps = {p: p.lstat().st_mtime_ns for p in box.units.rglob("*")}
    assert box.place().said == [] and box.rc == 0
    assert {p: p.lstat().st_mtime_ns for p in box.units.rglob("*")} == stamps
    assert not any(c.startswith("systemctl") for c in box.calls)


def test_units_that_systemd_cannot_read_leave_the_old_ones(box):
    (box.tmp / "systemd-analyze-fails").touch()
    links = _links_into(box.units, box.home)
    assert box.place().rc != 0
    assert _links_into(box.units, box.home) == links and "systemctl daemon-reload" not in box.calls


def test_the_units_are_read_before_the_first_one_moves(box):
    box.place()
    assert box.calls[0].startswith("systemd-analyze verify") and "--recursive-errors=no" in box.calls[0]     # without it a fault still exits 0
    assert all(name in box.calls[0] for name in SERVICES + TARGETS)


def test_a_file_that_the_account_could_write_is_replaced_too(box):
    box.place()
    (box.units / "frappe-bench-frappe-web.service").chmod(0o664)
    assert box.place().said == ["unit: frappe-bench-frappe-web.service"]
    assert (box.units / "frappe-bench-frappe-web.service").stat().st_mode & 0o777 == 0o644


def test_a_link_to_one_worker_goes_and_an_unknown_one_is_named(box):
    (box.units / "frappe-bench-frappe-default-worker@1.service").symlink_to(box.theirs / "frappe-bench-frappe-default-worker@.service")
    (box.theirs / "other.service").touch()
    (box.units / "other.service").symlink_to(box.theirs / "other.service")
    box.place()
    assert not (box.units / "frappe-bench-frappe-default-worker@1.service").is_symlink()     # the template serves it
    assert (box.units / "other.service").is_symlink()                                      # nobody here knows what it is for
    assert [line for line in box.said if "other.service" in line] == [f"WARNING: {box.units}/other.service is still read from the account's folder"]


def test_a_unit_that_reaches_the_folder_by_a_detour_is_named(box):
    (box.tmp / "detour").symlink_to(box.theirs)
    (box.theirs / "other.service").touch()
    (box.units / "other.service").symlink_to(box.tmp / "detour/other.service")
    assert any("other.service" in line for line in box.place().said)
    assert any("other.service" in line for line in box.place().said)      # and again, for as long as it stands


# ---- what the account may ask of root

def _loose(rule):
    """The commands of a sudo rule that leave something open: no argument named, which lets any pass, or a pattern in one."""
    aliases = dict(re.findall(r"^Cmnd_Alias (\w+) *= *(.+)$", rule, flags=re.M))
    found = []
    for line in rule.splitlines():
        if match := re.search(r"NOPASSWD: *(.+)$", line):
            for command in re.split(r", *", aliases.get(match[1].strip(), match[1])):
                command = command.strip()
                if len(command.split()) < 2 or re.search(r"[*?\[]", command):
                    found.append(command)
    return found


@pytest.mark.parametrize("rule, loose", [
    ("frappe ALL=(ALL) NOPASSWD: /usr/sbin/nginx", ["/usr/sbin/nginx"]),
    ("frappe ALL=(ALL) NOPASSWD: /usr/sbin/nginx -t", []),
    ('frappe ALL=(ALL) NOPASSWD: /usr/bin/true ""', []),
    ("frappe ALL=(ALL) NOPASSWD: /usr/bin/systemctl * nginx", ["/usr/bin/systemctl * nginx"]),
    ("Cmnd_Alias UNITS = /usr/bin/systemctl daemon-reload, /usr/bin/supervisorctl\nfrappe ALL=(ALL) NOPASSWD: UNITS", ["/usr/bin/supervisorctl"]),
    ("frappe ALL=(ALL) NOPASSWD: ALL", ["ALL"]),
])
def test_what_counts_as_a_loose_rule(rule, loose):
    assert _loose(rule) == loose


def test_no_rule_of_the_role_leaves_an_argument_open():
    for name, task in _all_tasks():
        for module in ("ansible.builtin.copy", "ansible.builtin.template"):
            args = task.get(module, {})
            if "sudoers" in str(args.get("dest")):
                rule = args.get("content") or (ROLE / "templates" / args["src"]).read_text()
                assert _loose(rule) == [], f"{name}: {task['name']}"


def test_bench_asks_root_for_nothing_so_its_rule_goes():
    gone = [t["ansible.builtin.file"] for t in _tasks("bench-units.yml") if "sudoers" in str(t.get("ansible.builtin.file", {}).get("path"))]
    assert gone == [{"path": "/etc/sudoers.d/frappe", "state": "absent"}]


def test_supervisor_goes_unless_something_else_uses_it_and_no_service_restarts_with_it():
    removes = [(name, t) for name, t in _all_tasks() if t.get("ansible.builtin.apt", {}).get("name") == "supervisor"]
    assert [(name, t["ansible.builtin.apt"]["state"]) for name, t in removes] == [("bench-units.yml", "absent")]
    task = removes[0][1]
    assert task["environment"] == {"NEEDRESTART_SUSPEND": "1"}      # it restarts what uses a replaced library after any apt run
    assert task["when"] == ["supervisor_programs.matched == 0", "lokole_installed is undefined", "not (lokole_install | default(False) | bool)"]


@pytest.mark.parametrize("config", [{"background_workers": 1}, {"supervisor_restart_cmd": "something else", "background_workers": 1}])
def test_bench_is_told_how_its_services_restart(tmp_path, config):
    """Where supervisor stays for another program, bench would ask for it with sudo at each app it installs, and stop there."""
    (tmp_path / "sites").mkdir()
    path = tmp_path / "sites" / "common_site_config.json"
    path.write_text(json.dumps(config))
    path.chmod(0o640)
    task = next(t for t in _tasks("restart-command.yml") if "ansible.builtin.shell" in t)
    assert task["become_user"] == "{{ erpnext_user_name }}"
    said = [subprocess.run(["/bin/bash", "-c", task["ansible.builtin.shell"]], capture_output=True, text=True, cwd=tmp_path, check=True).stdout for _ in range(2)]
    after = json.loads(path.read_text())
    command = after.pop("supervisor_restart_cmd")
    assert command.startswith("echo ") and "systemctl restart frappe-bench-web.target frappe-bench-workers.target" in command
    assert subprocess.run(command.split(), capture_output=True, text=True, check=True).stdout.count("\n") == 1      # bench runs it word by word, with no shell
    assert after == {"background_workers": 1} and path.stat().st_mode & 0o777 == 0o640
    assert "SET" in said[0] and said[1] == ""


def test_bench_is_told_before_it_installs_the_first_app():
    names = [t.get("ansible.builtin.include_tasks") or t["name"] for t in _tasks("bench.yml")]
    assert names.index("Init frappe bench") < names.index("restart-command.yml") < names.index("Install ERPNext app in bench")


# ---- root and the account's folder

def test_root_runs_no_program_of_the_accounts_folder():
    """The account can change every file under its home, so a role run as root starts none of them."""
    for name, task in _all_tasks():
        text = str(task.get("ansible.builtin.command") or task.get("ansible.builtin.shell") or "")
        if task.get("become_user") != "{{ erpnext_user_name }}":
            assert not re.search(r"(/home/\{\{ erpnext_user_name \}\}|~)/\S*(bin/|\.py|\.sh)", text), f"{name}: {task['name']}"


def test_the_role_writes_its_scripts_into_the_folder_as_the_account():
    for name, task in _all_tasks():
        for module in ("ansible.builtin.copy", "ansible.builtin.template"):
            if str(task.get(module, {}).get("dest")).startswith("/home/"):
                assert task.get("become_user") == "{{ erpnext_user_name }}", f"{name}: {task['name']}"


def test_the_role_removes_files_from_the_folder_as_the_account():
    for name, task in _all_tasks():
        text = str(task.get("ansible.builtin.command") or task.get("ansible.builtin.shell") or "")
        removed = task.get("ansible.builtin.file", {})
        if (str(removed.get("path")).startswith("/home/") and removed.get("state") == "absent") or (re.search(r"\brm -", text) and "/home/" in text):
            assert task.get("become_user") == "{{ erpnext_user_name }}", f"{name}: {task['name']}"


def test_a_package_that_root_installs_comes_from_roots_own_folder():
    debs = [task["ansible.builtin.apt"]["deb"] for _, task in _all_tasks() if "deb" in task.get("ansible.builtin.apt", {})]
    assert debs and all(deb.startswith("/root/") for deb in debs)


# ---- when it runs

def test_every_run_brings_the_units_and_the_tag_runs_that_step_alone(tmp_path):
    ran = _files_a_run_includes(tmp_path / "all")
    assert ran.index("bench-units.yml") < ran.index("scheduler.yml")      # a drop-in and a start come after the unit
    assert _files_a_run_includes(tmp_path / "tagged", tags="bench-units") == ["bench-units.yml"]


def test_the_tag_reaches_every_task_of_the_step():
    for name in ("bench-units.yml", "restart-command.yml"):
        assert all("bench-units" in t["tags"] for t in _tasks(name)), name


def test_an_install_writes_the_units_before_it_starts_redis():
    names = [t.get("ansible.builtin.include_tasks") or t["name"] for t in _tasks("units.yml")]
    assert names == ["bench-units.yml", "Start Bench Redis Services (required for install-app and migrate)"]


def test_nothing_makes_the_units_anew_from_the_accounts_folder():
    scripts = ROLE.parents[1] / "scripts"
    for path in [*(ROLE / "tasks").glob("*.yml"), *(ROLE / "files").glob("*.sh"), scripts / "bench-upgrade.sh", scripts / "bench-rollback.sh"]:
        code = "\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("#"))
        assert "setup systemd" not in code and "config/systemd" not in code, path.name
