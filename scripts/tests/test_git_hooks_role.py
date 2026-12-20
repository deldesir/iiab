"""roles/git_hooks: the system-wide git hooks, copied one by one and pointed at by core.hooksPath, run by
the ERPNext role at install and on their own by ./runrole git_hooks. The runs below play the role on
localhost against a scratch folder and a scratch system git config."""
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "roles"
ROLE = ROLES / "git_hooks"
SHIPPED = sorted(p.name for p in (ROLE / "files").glob("*"))
PLAYBOOK = shutil.which("ansible-playbook")
HOOKS = {"pre-commit", "post-commit", "pre-push"}


def tasks(path):
    """Every task of a task file, the ones inside blocks and rescues included."""
    found = []
    for task in yaml.safe_load(path.read_text()) or []:
        found.append(task)
        for key in ("block", "rescue", "always"):
            found += task.get(key, [])
    return found


def module(task):
    return next(k for k in task if k.startswith(("ansible.builtin.", "community.general.")))


def copy_task():
    return next(t for t in tasks(ROLE / "tasks" / "install.yml") if "ansible.builtin.copy" in t)


def test_the_role_ships_the_three_hooks_and_their_readme():
    assert SHIPPED == ["README.md", "post-commit", "pre-commit", "pre-push"]
    assert not (ROLES / "erpnext" / "files" / "git-hooks").exists()


def test_every_file_the_role_ships_is_copied_and_nothing_else():
    task = copy_task()
    assert sorted(i["name"] for i in task["loop"]) == SHIPPED
    args = task["ansible.builtin.copy"]
    assert args["src"] == "{{ item.name }}" and args["dest"] == "{{ git_hooks_dir }}/{{ item.name }}"
    assert args["owner"] == "root" and args["group"] == "root" and args["mode"] == "{{ item.mode }}"
    assert {i["name"]: i["mode"] for i in task["loop"]} == {"pre-commit": "0755", "post-commit": "0755",
                                                             "pre-push": "0755", "README.md": "0644"}


def test_the_role_touches_only_its_folder_its_files_the_hooks_path_and_iiab_records():
    used = {module(t) for f in ("main.yml", "install.yml") for t in tasks(ROLE / "tasks" / f) if "block" not in t}
    assert used == {"ansible.builtin.assert", "ansible.builtin.include_tasks", "ansible.builtin.fail",
                    "ansible.builtin.file", "ansible.builtin.copy", "community.general.git_config",
                    "ansible.builtin.lineinfile", "community.general.ini_file"}
    install = tasks(ROLE / "tasks" / "install.yml")
    folder = next(t for t in install if "ansible.builtin.file" in t)["ansible.builtin.file"]
    assert folder == {"path": "{{ git_hooks_dir }}", "state": "directory", "owner": "root", "group": "root", "mode": "0755"}
    config = next(t for t in install if "community.general.git_config" in t)["community.general.git_config"]
    assert config == {"name": "core.hooksPath", "scope": "system", "value": "{{ git_hooks_dir }}"}
    assert "absent" not in (ROLE / "tasks" / "install.yml").read_text()       # the role never removes a file
    assert yaml.safe_load((ROLE / "defaults" / "main.yml").read_text()) == {"git_hooks_dir": "/etc/git-hooks"}


def test_erpnext_runs_the_role_and_copies_no_hook_itself():
    for path in (ROLES / "erpnext").rglob("*.yml"):
        text = path.read_text()
        for word in ("git-hooks/", "/etc/git-hooks", "hooksPath"):
            assert word not in text, f"{word} in {path.relative_to(REPO)}"
    include = [t for t in tasks(ROLES / "erpnext" / "tasks" / "dependencies.yml")
               if t.get("ansible.builtin.include_role", {}).get("name") == "git_hooks"]
    assert len(include) == 1
    assert include[0]["when"] == ["erpnext_enabled | bool", "git_hooks_install"]


def test_the_switches_are_on_and_checked_like_every_fork_role():
    default_vars = yaml.safe_load((REPO / "vars" / "default_vars.yml").read_text())
    assert default_vars["git_hooks_install"] is True and default_vars["git_hooks_enabled"] is True
    checklist = next(t for t in tasks(ROLES / "0-init" / "tasks" / "validate_vars.yml")
                     if "vars_checklist" in t.get("set_fact", {}))["set_fact"]["vars_checklist"]
    assert "git_hooks" in checklist
    env = yaml.safe_load((REPO / ".github" / "workflows" / "fork-checks.yml").read_text())["env"]
    assert "git_hooks" in env["FORK_ROLES"].split()
    for path in env["FORK_SH"].split():
        assert (REPO / path).is_file(), path
    assert {f"roles/git_hooks/files/{h}" for h in HOOKS} <= set(env["FORK_SH"].split())


def git_config_file_is_honoured(tmp_path):
    probe = tmp_path / "probe.gitconfig"
    probe.write_text("[probe]\n\tkey = scratch\n")
    run = subprocess.run(["git", "config", "--system", "--get", "probe.key"], capture_output=True, text=True,
                         env=dict(os.environ, GIT_CONFIG_SYSTEM=str(probe)))
    return run.stdout.strip() == "scratch"


@pytest.fixture
def box(tmp_path):
    """A hooks folder that already holds a hook of another role, and a scratch system git config."""
    if not PLAYBOOK or not shutil.which("git"):
        pytest.skip("ansible-playbook and git")
    if os.geteuid() != 0:
        pytest.skip("the role gives its files to root")
    if not git_config_file_is_honoured(tmp_path):
        pytest.skip("this git ignores GIT_CONFIG_SYSTEM, so a run would write the machine's own config")
    hooks = tmp_path / "git-hooks"
    hooks.mkdir()
    (hooks / "commit-msg").write_text("#!/bin/sh\nexit 0\n")
    (hooks / "commit-msg").chmod(0o700)
    (tmp_path / "iiab_state.yml").touch()
    return {"tmp": tmp_path, "hooks": hooks, "config": tmp_path / "system.gitconfig"}


def play(box, **extra):
    values = {"git_hooks_install": True, "git_hooks_enabled": True, "git_hooks_dir": str(box["hooks"]),
              "iiab_state_file": str(box["tmp"] / "iiab_state.yml"), "iiab_ini_file": str(box["tmp"] / "iiab.ini"),
              "skip_role_on_error": False}
    values.update(extra)
    (box["tmp"] / "vars.json").write_text(json.dumps(values))
    (box["tmp"] / "play.yml").write_text("- hosts: localhost\n  gather_facts: false\n  roles: [git_hooks]\n")
    (box["tmp"] / "ansible.cfg").write_text("[defaults]\n")    # not the repository's own, which names the box's Python
    env = dict(os.environ, GIT_CONFIG_SYSTEM=str(box["config"]), ANSIBLE_CONFIG=str(box["tmp"] / "ansible.cfg"),
               ANSIBLE_ROLES_PATH=str(ROLES), ANSIBLE_PYTHON_INTERPRETER="auto_silent", ANSIBLE_NOCOLOR="1",
               ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false",
               ANSIBLE_RETRY_FILES_ENABLED="false")
    run = subprocess.run([PLAYBOOK, "-i", "localhost,", "-c", "local", "-e", f"@{box['tmp'] / 'vars.json'}",
                          str(box["tmp"] / "play.yml")], capture_output=True, text=True, env=env, timeout=300,
                         cwd=box["tmp"])
    recap = next((line for line in run.stdout.splitlines() if line.startswith("localhost")), "")
    return run.returncode, run.stdout + run.stderr, recap


def hooks_path(box):
    run = subprocess.run(["git", "config", "--system", "--get", "core.hooksPath"], capture_output=True, text=True,
                         env=dict(os.environ, GIT_CONFIG_SYSTEM=str(box["config"])))
    return run.stdout.strip()


def test_a_run_copies_every_file_sets_the_hooks_path_and_keeps_the_other_hook(box):
    rc, out, _ = play(box)
    assert rc == 0, out
    for name in SHIPPED:
        placed = box["hooks"] / name
        assert placed.read_bytes() == (ROLE / "files" / name).read_bytes(), name
        assert stat.S_IMODE(placed.stat().st_mode) == (0o644 if name == "README.md" else 0o755), name
    assert (box["hooks"] / "commit-msg").read_text() == "#!/bin/sh\nexit 0\n"
    assert stat.S_IMODE((box["hooks"] / "commit-msg").stat().st_mode) == 0o700
    assert hooks_path(box) == str(box["hooks"])
    assert "git_hooks_installed: True" in (box["tmp"] / "iiab_state.yml").read_text()


def test_a_second_run_changes_nothing(box):
    assert play(box)[0] == 0
    rc, out, recap = play(box)
    assert rc == 0 and "changed=0" in recap, out


def test_a_changed_hook_is_put_back_and_only_it_changes(box):
    assert play(box)[0] == 0
    (box["hooks"] / "pre-push").write_text("#!/bin/sh\nexit 0\n")
    rc, out, recap = play(box)
    assert rc == 0 and "changed=1" in recap, out
    assert (box["hooks"] / "pre-push").read_bytes() == (ROLE / "files" / "pre-push").read_bytes()
    assert (box["hooks"] / "commit-msg").read_text() == "#!/bin/sh\nexit 0\n"


def test_another_hooks_path_is_set_back(box):
    assert play(box)[0] == 0
    box["config"].write_text("[core]\n\thooksPath = /elsewhere\n")
    rc, out, recap = play(box)
    assert rc == 0 and "changed=1" in recap, out
    assert hooks_path(box) == str(box["hooks"])


def test_disabled_leaves_the_hooks_and_the_hooks_path_alone(box):
    assert play(box)[0] == 0
    (box["hooks"] / "pre-push").write_text("#!/bin/sh\nexit 0\n")
    box["config"].write_text("[core]\n\thooksPath = /elsewhere\n")
    rc, out, _ = play(box, git_hooks_enabled=False)
    assert rc == 0, out
    assert (box["hooks"] / "pre-push").read_text() == "#!/bin/sh\nexit 0\n"
    assert hooks_path(box) == "/elsewhere"


def test_the_install_switch_must_be_a_true_boolean(box):
    rc, out, _ = play(box, git_hooks_install="True")
    assert rc != 0 and "PLEASE SET 'git_hooks_install: True'" in out
    assert not (box["hooks"] / "pre-push").exists()
