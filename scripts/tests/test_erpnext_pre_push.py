"""The pre-push hook of the erpnext role (roles/erpnext/files/git-hooks/pre-push), run by real pushes
to a scratch bare repository. It must refuse a commit that adds a GitHub token, and check only the
commits that no remote-tracking branch holds yet, so that a branch which merged master in pushes
quickly, even from a partial clone."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[2] / "roles/erpnext/files/git-hooks/pre-push"
# Built at run time, so that no token-shaped text sits in this file.
TOKEN = "ghp" + "_" + "Ab1" * 12


def git(cwd, *args, check=True):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check)


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    for k, v in {"HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.org",
                 "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.org"}.items():
        monkeypatch.setenv(k, v)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    shutil.copy(HOOK, hooks / "pre-push")
    os.chmod(hooks / "pre-push", 0o700)
    server = tmp_path / "server.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "master", str(server))
    for k in ("uploadpack.allowFilter", "uploadpack.allowAnySHA1InWant"):
        git(server, "config", k, "true")
    return {"tmp": tmp_path, "hooks": hooks, "url": server.as_uri()}


def commit(repo, path, text, message="change"):
    (repo / path).write_text(text)
    git(repo, "add", path)
    git(repo, "commit", "-q", "-m", message)


def clone(env, name, *flags):
    repo = env["tmp"] / name
    git(env["tmp"], "clone", "-q", *flags, env["url"], str(repo))
    for k, v in (("gc.auto", "0"), ("maintenance.auto", "false")):
        git(repo, "config", k, v)
    return repo


def push(env, repo, *args):
    return git(repo, "-c", f"core.hooksPath={env['hooks']}", "push", "-q", "origin", *args, check=False)


def run_hook(env, repo, line):
    return subprocess.run([str(env["hooks"] / "pre-push"), "origin", env["url"]], cwd=repo, input=line, capture_output=True, text=True, check=False)


def seed(env, later=30, later_text=None, adds=False):
    """master with a first commit, a branch topic from it, then `later` more commits on master
    (each one also adding a file when `adds`)."""
    repo = clone(env, "seed")
    commit(repo, "notes.txt", "first\n")
    git(repo, "push", "-q", "origin", "master")
    git(repo, "checkout", "-q", "-b", "topic")
    commit(repo, "topic.txt", "topic\n")
    git(repo, "push", "-q", "origin", "topic")
    git(repo, "checkout", "-q", "master")
    for i in range(later):
        if adds:
            (repo / f"added-{i}.txt").write_text(f"added {i}\n" * 50)
            git(repo, "add", f"added-{i}.txt")
        commit(repo, "notes.txt", f"version {i}\n" * 50 + (later_text or ""))
    git(repo, "push", "-q", "origin", "master")
    return repo


def packs(repo):
    return sorted(p.name for p in (repo / ".git/objects/pack").glob("*.pack"))


def test_a_branch_that_merged_master_pushes_from_a_partial_clone_without_fetching(env):
    seed(env)
    repo = clone(env, "partial", "--filter=blob:none")
    git(repo, "checkout", "-q", "topic")
    git(repo, "merge", "-q", "--no-edit", "origin/master")
    before = packs(repo)
    result = push(env, repo, "topic")
    assert result.returncode == 0, result.stderr
    assert packs(repo) == before, "the hook fetched objects from the remote"


def test_a_merge_made_without_a_checkout_pushes_from_a_partial_clone_without_fetching(env):
    seed(env, adds=True)
    repo = clone(env, "partial", "--filter=blob:none", "--no-checkout")
    merge = git(repo, "commit-tree", "origin/master^{tree}", "-p", "origin/topic", "-p", "origin/master", "-m", "Merge master").stdout.strip()
    git(repo, "update-ref", "refs/heads/topic", merge)
    before = packs(repo)
    result = push(env, repo, "topic")
    assert result.returncode == 0, result.stderr
    assert packs(repo) == before, "the hook fetched objects from the remote"


def test_a_new_branch_from_a_partial_clone_pushes_without_fetching(env):
    seed(env)
    repo = clone(env, "partial", "--filter=blob:none")
    git(repo, "checkout", "-q", "-b", "fresh", "origin/topic")
    git(repo, "merge", "-q", "--no-edit", "origin/master")
    before = packs(repo)
    result = push(env, repo, "fresh")
    assert result.returncode == 0, result.stderr
    assert packs(repo) == before, "the hook fetched objects from the remote"


def test_a_commit_the_remote_already_holds_is_not_checked_again(env):
    seed(env, later=1, later_text=f"sample = {TOKEN}\n")
    repo = clone(env, "work")
    git(repo, "checkout", "-q", "topic")
    git(repo, "merge", "-q", "--no-edit", "origin/master")
    result = push(env, repo, "topic")
    assert result.returncode == 0, result.stderr


def test_a_new_commit_with_a_token_after_merging_master_is_refused(env):
    seed(env)
    repo = clone(env, "work")
    git(repo, "checkout", "-q", "topic")
    git(repo, "merge", "-q", "--no-edit", "origin/master")
    commit(repo, "config.txt", f"token = {TOKEN}\n")
    result = push(env, repo, "topic")
    assert result.returncode == 1
    assert "adds a GitHub PAT" in result.stdout + result.stderr


def other_remote(env, repo, name="other"):
    """A second bare repository, cloned from the first, added to `repo` as remote `name`."""
    bare = env["tmp"] / f"{name}.git"
    git(env["tmp"], "clone", "-q", "--bare", env["url"], str(bare))
    git(bare, "config", "uploadpack.allowFilter", "true")
    git(repo, "remote", "add", name, bare.as_uri())
    return bare


def test_a_token_merged_in_from_another_remote_is_refused(env):
    seed(env, later=1)
    repo = clone(env, "work")
    git(repo, "checkout", "-q", "topic")
    bare = other_remote(env, repo)
    elsewhere = env["tmp"] / "elsewhere"
    git(env["tmp"], "clone", "-q", bare.as_uri(), str(elsewhere))
    git(elsewhere, "checkout", "-q", "-b", "feature")
    commit(elsewhere, "config.txt", f"token = {TOKEN}\n")
    git(elsewhere, "push", "-q", "origin", "feature")
    git(repo, "fetch", "-q", "other")
    git(repo, "merge", "-q", "--no-edit", "other/feature")
    result = push(env, repo, "topic")
    assert result.returncode == 1
    assert "adds a GitHub PAT" in result.stdout + result.stderr


def test_a_new_branch_from_another_remote_pushes_from_a_partial_clone_without_fetching(env):
    seed(env, later=0)
    repo = clone(env, "partial", "--filter=blob:none")
    bare = other_remote(env, repo, "upstream")
    ahead = env["tmp"] / "ahead"
    git(env["tmp"], "clone", "-q", bare.as_uri(), str(ahead))
    for i in range(30):
        commit(ahead, "notes.txt", f"upstream {i}\n" * 50)
    git(ahead, "push", "-q", "origin", "master")
    git(repo, "config", "remote.upstream.promisor", "true")
    git(repo, "config", "remote.upstream.partialclonefilter", "blob:none")
    git(repo, "fetch", "-q", "upstream")
    git(repo, "checkout", "-q", "-b", "fresh", "upstream/master")
    # git push itself fetches the blobs origin lacks, so the hook is run here as git would run it
    tip = git(repo, "rev-parse", "HEAD").stdout.strip()
    before = packs(repo)
    result = run_hook(env, repo, f"refs/heads/fresh {tip} refs/heads/fresh {'0' * 40}\n")
    assert result.returncode == 0, result.stderr
    assert packs(repo) == before, "the hook fetched objects from the remote"


def test_a_file_moved_as_it_is_is_not_checked_again(env):
    seed(env, later=1, later_text=f"sample = {TOKEN}\n")
    repo = clone(env, "work")
    (repo / "moved").mkdir()
    git(repo, "mv", "notes.txt", "moved/notes.txt")
    git(repo, "commit", "-q", "-m", "move")
    result = push(env, repo, "master")
    assert result.returncode == 0, result.stderr


def test_deleting_a_branch_in_a_sha256_repository_is_not_checked(env, tmp_path):
    server = tmp_path / "server256.git"
    git(tmp_path, "init", "-q", "--bare", "--object-format=sha256", "-b", "master", str(server))
    env["url"] = server.as_uri()
    repo = clone(env, "work256")
    commit(repo, "a.txt", "a\n")
    git(repo, "push", "-q", "origin", "master", "master:gone")
    assert push(env, repo, "--delete", "gone").returncode == 0


def test_a_token_in_a_commit_message_is_refused(env):
    seed(env, later=1)
    repo = clone(env, "work")
    git(repo, "checkout", "-q", "topic")
    commit(repo, "topic.txt", "more\n", message=f"use {TOKEN}")
    result = push(env, repo, "topic")
    assert result.returncode == 1
    assert "Commit message" in result.stdout + result.stderr


def test_a_new_branch_is_checked_from_where_it_leaves_the_remote(env):
    seed(env, later=1)
    repo = clone(env, "work")
    git(repo, "checkout", "-q", "-b", "clean", "origin/master")
    assert push(env, repo, "clean").returncode == 0
    git(repo, "checkout", "-q", "-b", "leaky", "origin/master")
    commit(repo, "config.txt", f"token = {TOKEN}\n")
    assert push(env, repo, "leaky").returncode == 1


def test_a_forced_push_over_a_remote_commit_not_fetched_is_still_checked(env):
    other = seed(env, later=1)
    repo = clone(env, "work")
    git(repo, "checkout", "-q", "topic")
    git(other, "checkout", "-q", "topic")
    commit(other, "topic.txt", "from elsewhere\n")
    git(other, "push", "-q", "origin", "topic")
    commit(repo, "config.txt", f"token = {TOKEN}\n")
    result = push(env, repo, "--force", "topic")
    assert result.returncode == 1
    assert "adds a GitHub PAT" in result.stdout + result.stderr


def test_a_branch_no_remote_tracking_branch_holds_is_checked_from_its_tip_on_the_remote(env):
    seed_repo = clone(env, "seed")
    commit(seed_repo, "notes.txt", "first\n")
    git(seed_repo, "push", "-q", "origin", "master")
    git(seed_repo, "checkout", "-q", "-b", "topic")
    commit(seed_repo, "sample.txt", f"sample = {TOKEN}\n")
    git(seed_repo, "push", "-q", "origin", "topic")
    repo = clone(env, "work", "--single-branch", "-b", "master")
    git(repo, "fetch", "-q", "origin", "topic:topic")
    git(repo, "checkout", "-q", "topic")
    commit(repo, "topic.txt", "clean\n")
    result = push(env, repo, "topic")
    assert result.returncode == 0, result.stderr


def test_a_push_whose_commits_cannot_be_listed_is_refused(env):
    # git itself stops such a push before the hook, so the hook is run here as git would run it
    seed(env, later=1)
    repo = clone(env, "work")
    git(repo, "checkout", "-q", "topic")
    commit(repo, "a.txt", "a\n")
    parent = git(repo, "rev-parse", "HEAD").stdout.strip()
    commit(repo, "b.txt", "b\n")
    tip = git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / ".git/objects" / parent[:2] / parent[2:]).unlink()
    result = run_hook(env, repo, f"refs/heads/topic {tip} refs/heads/topic {'0' * 40}\n")
    assert result.returncode == 1
    assert "Could not list the commits" in result.stdout + result.stderr


def test_deleting_a_branch_is_not_checked(env):
    seed(env, later=1)
    repo = clone(env, "work")
    assert push(env, repo, "--delete", "topic").returncode == 0
