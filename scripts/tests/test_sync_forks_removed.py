"""sync-forks.sh and the files a fork has removed on purpose (.github/fork/removed).

Two local repositories stand in for an upstream and its fork; git is told to read them where the
script asks for github.com. No network, no real repository.
"""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "sync-forks.sh"
WORKFLOW = ".github/workflows/ci.yml"


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.test",
               GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.test")
    return subprocess.run(["git", "-c", "init.defaultBranch=main", *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout


def write(repo, rel, text):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def estate(tmp_path):
    """An upstream with a workflow and a code file; a fork that removed the workflow and listed it."""
    hub = tmp_path / "hub" / "test"
    hub.mkdir(parents=True)
    up = tmp_path / "up"
    up.mkdir()
    git(up, "init", "-q")
    write(up, WORKFLOW, "name: CI\non: push\n")
    write(up, "code.txt", "one\n")
    git(up, "add", "-A")
    git(up, "commit", "-q", "-m", "start")
    git(tmp_path, "clone", "-q", "--bare", str(up), str(hub / "up.git"))
    fork = tmp_path / "fork"
    git(tmp_path, "clone", "-q", str(hub / "up.git"), str(fork))
    git(fork, "rm", "-q", WORKFLOW)
    write(fork, ".github/fork/removed", f"# removed in this fork\n{WORKFLOW}\n")
    write(fork, "fork.txt", "the fork's own\n")
    git(fork, "add", "-A")
    git(fork, "commit", "-q", "-m", "the fork's changes")
    git(tmp_path, "clone", "-q", "--bare", str(fork), str(hub / "fork.git"))
    (tmp_path / "forks.tsv").write_text("demo\tjs\ttest/fork\tmain\ttest/up\tmain\t-\tbranch\ttest\n")
    return tmp_path, up, hub


def push_upstream(up, hub, **files):
    for rel, text in files.items():
        write(up, rel, text)
    git(up, "add", "-A")
    git(up, "commit", "-q", "-m", "upstream moves")
    git(up, "push", "-q", str(hub / "up.git"), "HEAD:main")


def sync(tmp_path):
    env = dict(os.environ, GIT_USER_NAME="T", GIT_USER_EMAIL="t@example.test",
               GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.file://{tmp_path}/hub/.insteadOf",
               GIT_CONFIG_VALUE_0="https://github.com/")
    return subprocess.run(["bash", str(SCRIPT), "--cache", str(tmp_path / "cache"), "--forks", str(tmp_path / "forks.tsv"), "demo"],
                          env=env, capture_output=True, text=True)


def test_upstream_edit_to_a_removed_file_keeps_the_removal(estate):
    tmp_path, up, hub = estate
    push_upstream(up, hub, **{WORKFLOW: "name: CI\non: [push, pull_request]\n", "code.txt": "one\ntwo\n"})
    run = sync(tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "the removal is kept" in run.stdout
    clone = tmp_path / "cache" / "demo"
    assert not (clone / WORKFLOW).exists()
    assert (clone / "code.txt").read_text() == "one\ntwo\n"          # upstream's change came in
    assert (clone / "fork.txt").exists()                              # the fork's own file is still there
    assert len(git(clone, "log", "-1", "--format=%P").split()) == 2   # and it is a merge commit


def test_a_removed_file_that_is_not_listed_stays_a_conflict(estate):
    tmp_path, up, hub = estate
    fork = tmp_path / "fork"
    write(fork, ".github/fork/removed", "# nothing listed\n")
    git(fork, "commit", "-q", "-am", "list emptied")
    git(fork, "push", "-q", str(hub / "fork.git"), "HEAD:main")
    push_upstream(up, hub, **{WORKFLOW: "name: CI\non: [push, pull_request]\n"})
    run = sync(tmp_path)
    assert run.returncode != 0
    assert "MERGE CONFLICT" in run.stdout and "the removal is kept" not in run.stdout


def test_a_real_conflict_beside_a_listed_removal_stays_a_conflict(estate):
    tmp_path, up, hub = estate
    fork = tmp_path / "fork"
    write(fork, "code.txt", "the fork's line\n")
    git(fork, "commit", "-q", "-am", "the fork edits the code file")
    git(fork, "push", "-q", str(hub / "fork.git"), "HEAD:main")
    push_upstream(up, hub, **{WORKFLOW: "name: CI\non: [push, pull_request]\n", "code.txt": "upstream's line\n"})
    run = sync(tmp_path)
    assert run.returncode != 0
    assert "MERGE CONFLICT" in run.stdout and "the removal is kept" not in run.stdout
    assert git(tmp_path / "cache" / "demo", "status", "--porcelain") == ""   # left untouched: the merge was aborted


def test_a_listed_file_the_fork_still_carries_stays_a_conflict(estate):
    """Listed as removed, but the fork has put a file of that name back: both sides changed it, nothing is removed."""
    tmp_path, up, hub = estate
    fork = tmp_path / "fork"
    write(fork, WORKFLOW, "name: the fork's own\non: push\n")
    git(fork, "add", "-A")
    git(fork, "commit", "-q", "-m", "the fork puts a workflow of that name back")
    git(fork, "push", "-q", str(hub / "fork.git"), "HEAD:main")
    push_upstream(up, hub, **{WORKFLOW: "name: CI\non: [push, pull_request]\n"})
    run = sync(tmp_path)
    assert run.returncode != 0
    assert "MERGE CONFLICT" in run.stdout and "the removal is kept" not in run.stdout
    clone = tmp_path / "cache" / "demo"
    assert (clone / WORKFLOW).read_text() == "name: the fork's own\non: push\n"   # the fork's file is untouched

