"""sync-forks.sh --tests and a fork that carries its own tests (.github/fork/tests).

Two local repositories stand in for an upstream and its fork; git is told to read them where the
script asks for github.com. No network, no real repository.
"""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "sync-forks.sh"


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.test",
               GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.test")
    return subprocess.run(["git", "-c", "init.defaultBranch=main", *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout


def write(repo, rel, text):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def make_estate(tmp_path, fork_tests):
    """An upstream with one file; a fork with a file of its own and, when given, a .github/fork/tests."""
    hub = tmp_path / "hub" / "test"
    hub.mkdir(parents=True)
    up = tmp_path / "up"
    up.mkdir()
    git(up, "init", "-q")
    write(up, "code.txt", "one\n")
    git(up, "add", "-A")
    git(up, "commit", "-q", "-m", "start")
    git(tmp_path, "clone", "-q", "--bare", str(up), str(hub / "up.git"))
    fork = tmp_path / "fork"
    git(tmp_path, "clone", "-q", str(hub / "up.git"), str(fork))
    write(fork, "fork.txt", "the fork's own\n")
    if fork_tests is not None:
        write(fork, ".github/fork/tests", fork_tests)
    git(fork, "add", "-A")
    git(fork, "commit", "-q", "-m", "the fork's changes")
    git(tmp_path, "clone", "-q", "--bare", str(fork), str(hub / "fork.git"))
    write(up, "code.txt", "one\ntwo\n")
    git(up, "commit", "-q", "-am", "upstream moves")
    git(up, "push", "-q", str(hub / "up.git"), "HEAD:main")
    (tmp_path / "forks.tsv").write_text("demo\tjs\ttest/fork\tmain\ttest/up\tmain\t-\tbranch\ttest\n")


def sync(tmp_path, *flags):
    env = dict(os.environ, GIT_USER_NAME="T", GIT_USER_EMAIL="t@example.test",
               GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.file://{tmp_path}/hub/.insteadOf",
               GIT_CONFIG_VALUE_0="https://github.com/")
    return subprocess.run(["bash", str(SCRIPT), *flags, "--cache", str(tmp_path / "cache"),
                           "--forks", str(tmp_path / "forks.tsv"), "demo"],
                          env=env, capture_output=True, text=True)


# The script records where it ran and what it saw: the merged tree, upstream's change included.
PASSING = 'pwd > "$FORK_TESTS_LOG"; cat code.txt >> "$FORK_TESTS_LOG"\n'


@pytest.fixture
def log(tmp_path, monkeypatch):
    path = tmp_path / "ran.log"
    monkeypatch.setenv("FORK_TESTS_LOG", str(path))
    return path


def test_the_fork_tests_run_on_the_merged_tree(tmp_path, log):
    make_estate(tmp_path, PASSING)
    run = sync(tmp_path, "--tests")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "the fork's own .github/fork/tests" in run.stdout
    ran = log.read_text().splitlines()
    assert ran[0] == str(tmp_path / "cache" / "demo")   # from the clone's root
    assert ran[1:] == ["one", "two"]                     # after the merge


def test_a_failing_fork_test_stops_that_fork(tmp_path, log):
    make_estate(tmp_path, PASSING + "exit 3\n")
    run = sync(tmp_path, "--tests")
    assert run.returncode != 0
    assert "tests FAILED" in run.stdout
    assert log.exists()


def test_without_tests_flag_the_fork_tests_do_not_run(tmp_path, log):
    make_estate(tmp_path, PASSING)
    run = sync(tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    assert not log.exists()


def test_a_fork_without_the_file_is_skipped_as_before(tmp_path, log):
    make_estate(tmp_path, None)
    run = sync(tmp_path, "--tests")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "no suite wired for demo" in run.stdout


def test_a_copy_is_left_alone_by_the_sync(tmp_path, log):
    make_estate(tmp_path, PASSING)
    (tmp_path / "forks.tsv").write_text("demo\tcopy\ttest/fork\tmain\ttest/up\tmain\t-\tbranch\ttest\n")
    env = dict(os.environ, GIT_USER_NAME="T", GIT_USER_EMAIL="t@example.test",
               GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.file://{tmp_path}/hub/.insteadOf",
               GIT_CONFIG_VALUE_0="https://github.com/")
    run = subprocess.run(["bash", str(SCRIPT), "--tests", "--cache", str(tmp_path / "cache"),
                          "--forks", str(tmp_path / "forks.tsv")], env=env, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "== demo" not in run.stdout and not (tmp_path / "cache" / "demo").exists()
    assert not log.exists()
