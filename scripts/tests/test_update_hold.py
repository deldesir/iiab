"""The update role's hold on the flow engine: the count of pending migrations, and what the role makes of it.

Local repositories stand in for the web app's origin and its checkout on a box. No network, no real box.
"""
import getpass
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "web-app-migrations-pending.sh"
HOLD = ROOT / "roles" / "ai-update" / "tasks" / "hold.yml"
MOVE_PLAN = ROOT / "roles" / "ai-update" / "tasks" / "move-plan.yml"
WRITERS = ["wuzapi", "rapidpro-courier", "rapidpro-mailroom", "rapidpro-celery", "rapidpro-gunicorn", "ai-gateway"]


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.test",
               GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.test")
    return subprocess.run(["git", "-c", "init.defaultBranch=main", *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def write(repo, rel, text="x\n"):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def web_app(tmp_path):
    """An origin with one migration; a box's checkout of it. Returns (origin's work tree, the bare origin, the checkout)."""
    work = tmp_path / "work"
    work.mkdir()
    git(work, "init", "-q")
    write(work, "temba/orgs/migrations/0001_initial.py")
    write(work, "temba/orgs/models.py")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "start")
    bare = tmp_path / "origin.git"
    git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    box = tmp_path / "box"
    git(tmp_path, "clone", "-q", str(bare), str(box))
    return work, bare, box


def move_origin(work, bare, *files, tag=None):
    for rel in files:
        write(work, rel, f"{rel} as of {git(work, 'rev-parse', 'HEAD')}\n")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "origin moves")
    git(work, "push", "-q", str(bare), "HEAD:main")
    if tag:
        git(work, "tag", tag)
        git(work, "push", "-q", str(bare), tag)
    return git(work, "rev-parse", "HEAD")


def pending(box, version):
    return subprocess.run(["bash", str(SCRIPT), str(box), version], capture_output=True, text=True)


def test_nothing_pending_when_the_checkout_is_at_the_version(web_app):
    _, _, box = web_app
    run = pending(box, "main")
    assert (run.returncode, run.stdout.strip()) == (0, "0")


def test_counts_new_migration_files_and_nothing_else(web_app):
    work, bare, box = web_app
    head = move_origin(work, bare, "temba/orgs/migrations/0002_more.py", "temba/flows/migrations/0001_initial.py",
                       "temba/flows/models.py", "temba/orgs/migrations/__init__.py", tag="v2")
    for version in ("main", "v2", head):
        run = pending(box, version)
        assert (run.returncode, run.stdout.strip()) == (0, "2"), version
    assert git(box, "status", "--porcelain") == ""                       # it only fetched
    assert git(box, "rev-parse", "HEAD") != head                         # and did not move the checkout


def test_an_edited_migration_is_not_a_new_one(web_app):
    work, bare, box = web_app
    move_origin(work, bare, "temba/orgs/migrations/0001_initial.py")
    assert pending(box, "main").stdout.strip() == "0"


def test_unknown_version_and_unreachable_origin_are_errors(web_app):
    _, bare, box = web_app
    assert pending(box, "no-such-version").returncode == 2
    shutil.rmtree(bare)
    assert pending(box, "main").returncode == 2


def hold(tmp_path, box, **extra):
    """Run the role's hold tasks alone against the stand-in checkout; return the facts it set."""
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook is not installed here")
    out = tmp_path / "facts.json"
    play = tmp_path / "play.yml"
    play.write_text(f"""- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    ansible_python_interpreter: "{{{{ ansible_playbook_python }}}}"
    rapidpro_dir: {box}
    rapidpro_version: main
    iiab_admin_user: {getpass.getuser()}
    ai_update_scripts_dir: {ROOT / 'scripts'}
    ai_update_skip: {json.dumps(extra.pop('skip', []))}
    ai_update_accept_migrations: {str(extra.pop('accept', False)).lower()}
    ai_update_stop_writers: {str(extra.pop('stop', True)).lower()}
    ai_update_writers: {json.dumps(WRITERS)}
  tasks:
    - ansible.builtin.include_tasks: {HOLD}
    - ansible.builtin.include_tasks: {MOVE_PLAN}
    - ansible.builtin.copy:
        content: "{{{{ {{'held': ai_update_held, 'skip_now': ai_update_skip_now, 'move': ai_update_move, 'stop': ai_update_stop_units, 'start': ai_update_start_units}} | to_json }}}}"
        dest: {out}
        mode: "0600"
""")
    # from the scratch folder and without the checkout's own ansible.cfg: the test must not depend on a box's setup
    cfg = tmp_path / "ansible.cfg"
    cfg.write_text("[defaults]\n")
    run = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play)], capture_output=True, text=True,
                         cwd=tmp_path, env=dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_CONFIG=str(cfg)))
    assert run.returncode == 0, run.stdout[-1500:] + run.stderr[-500:]
    return json.loads(out.read_text())


def test_the_role_holds_the_flow_engine_when_migrations_wait_and_nobody_accepted(web_app, tmp_path):
    work, bare, box = web_app
    move_origin(work, bare, "temba/orgs/migrations/0002_more.py")
    facts = hold(tmp_path, box)
    assert facts["held"] is True
    assert facts["skip_now"] == ["rapidpro", "courier", "mailroom", "wuzapi"]


def test_the_role_moves_it_when_the_run_accepts(web_app, tmp_path):
    work, bare, box = web_app
    move_origin(work, bare, "temba/orgs/migrations/0002_more.py")
    facts = hold(tmp_path, box, accept=True)
    assert (facts["held"], facts["skip_now"]) == (False, [])


def test_no_hold_without_new_migrations_and_the_callers_own_skips_are_kept(web_app, tmp_path):
    work, bare, box = web_app
    move_origin(work, bare, "temba/orgs/models.py")
    assert hold(tmp_path, box)["held"] is False
    move_origin(work, bare, "temba/orgs/migrations/0003_again.py")
    facts = hold(tmp_path, box, skip=["ai-gateway", "wuzapi"])
    assert facts["held"] is True
    assert facts["skip_now"] == ["ai-gateway", "wuzapi", "rapidpro", "courier", "mailroom"]


def test_a_move_stops_the_writers_in_order_and_starts_them_in_the_opposite_order(web_app, tmp_path):
    work, bare, box = web_app
    move_origin(work, bare, "temba/orgs/migrations/0002_more.py")
    facts = hold(tmp_path, box, accept=True)
    assert facts["move"] is True
    assert facts["stop"] == WRITERS                                   # the bridge first, the gateway last
    assert facts["start"] == list(reversed(WRITERS))                  # the gateway first, then the message handler
    assert facts["start"].index("ai-gateway") < facts["start"].index("rapidpro-mailroom")


def test_no_move_without_pending_migrations_or_without_acceptance(web_app, tmp_path):
    work, bare, box = web_app
    facts = hold(tmp_path, box, accept=True)                          # nothing pending: nothing to move
    assert (facts["move"], facts["stop"], facts["start"]) == (False, [], [])
    move_origin(work, bare, "temba/orgs/migrations/0002_more.py")
    facts = hold(tmp_path, box)                                       # pending but not accepted: held, no move
    assert (facts["held"], facts["move"], facts["stop"]) == (True, False, [])


def test_the_operator_can_keep_the_stop_to_themselves(web_app, tmp_path):
    work, bare, box = web_app
    move_origin(work, bare, "temba/orgs/migrations/0002_more.py")
    facts = hold(tmp_path, box, accept=True, stop=False)
    assert facts["move"] is True
    assert (facts["stop"], facts["start"]) == ([], [])

