"""dependabot-merge: a pull request is merged only after a local check passes, one at a time, never a draft.

A bare repository stands in for GitHub's copy and a small Python program for `gh`: it lists the pull requests
from a table the test writes, answers the pull request's state from that table, and records every merge
call instead of performing it. Projects are npm projects with no dependency, so `npm ci` needs no network;
the uv path runs against a stand-in `uv` that passes or fails as the test says.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "roles" / "ai-gateway" / "files" / "dependabot-merge"
NPM = shutil.which("npm")

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
fake = os.environ["FAKE_DIR"]; args = sys.argv[1:]
rows = [l.rstrip("\n").split("\t") for l in open(os.path.join(fake, "prs.tsv")) if l.strip()]
# repo, number, head, base, draft, mergeable, mergeable_state
if args[:2] == ["auth", "status"]:
    sys.exit(0)
if args[:2] == ["pr", "list"]:
    repo = args[args.index("-R") + 1].split("/")[1]
    for r in sorted((r for r in rows if r[0] == repo), key=lambda r: int(r[1])):
        print("\t".join([r[1], r[2], r[3], r[4]]))
    sys.exit(0)
if args[0] == "api":
    path = next(a for a in args[1:] if a.startswith("repos/"))
    if path.endswith("/merge"):
        with open(os.path.join(fake, "merged.log"), "a") as f:
            f.write(path + "\n")
        print("{}"); sys.exit(0)
    parts = path.split("/"); repo, n = parts[2], parts[4]
    r = next(r for r in rows if r[0] == repo and r[1] == n)
    sha = subprocess.check_output(["git", "-C", os.path.join(fake, "bare", repo + ".git"), "rev-parse", r[2]], text=True).strip()
    print("\t".join(["open", r[5], r[6], sha])); sys.exit(0)
sys.exit(2)
'''

FAKE_UV = r'''#!/bin/bash
# uv stand-in: "sync" passes; "run ... pytest" passes unless the project carries a file named FAIL.
case "$1" in
  sync) exit 0 ;;
  run) d=$(for a in "$@"; do [ "$p" = "--directory" ] && echo "$a"; p=$a; done | tail -1)
       if [ -f "$d/FAIL" ]; then echo "1 failed, 2 passed in 0.03s"; exit 1; else echo "3 passed in 0.02s"; exit 0; fi ;;
esac
exit 2
'''


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.test",
               GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.test")
    return subprocess.run(["git", "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false", *args],
                          cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


def npm_project(build_exit):
    return {
        "package.json": json.dumps({"name": "t", "version": "1.0.0", "private": True,
                                    "scripts": {"build": f"node -e \"process.exit({build_exit})\""}}),
        "package-lock.json": json.dumps({"name": "t", "version": "1.0.0", "lockfileVersion": 3, "requires": True,
                                         "packages": {"": {"name": "t", "version": "1.0.0"}}}),
    }


def make_repo(fake, name, main_files, branches):
    """A bare repository with `main` holding main_files and one branch per (name, files) in branches."""
    work = fake / "work" / name
    work.mkdir(parents=True)
    git(work, "init", "-q")
    for rel, text in main_files.items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(text)
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "main")
    for branch, files in branches:
        git(work, "checkout", "-q", "-b", branch, "main")
        for rel, text in files.items():
            if text is None:
                (work / rel).unlink()
            else:
                (work / rel).parent.mkdir(parents=True, exist_ok=True)
                (work / rel).write_text(text)
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", branch)
    git(work, "checkout", "-q", "main")
    bare = fake / "bare" / f"{name}.git"
    bare.parent.mkdir(parents=True, exist_ok=True)
    git(work.parent, "clone", "-q", "--bare", str(work), str(bare))


def run(fake, *args):
    (fake / "bin").mkdir(exist_ok=True)
    for name, text in (("gh", FAKE_GH), ("uv", FAKE_UV)):
        p = fake / "bin" / name
        p.write_text(text)
        p.chmod(0o755)
    env = dict(os.environ, FAKE_DIR=str(fake), GH_BIN=str(fake / "bin" / "gh"), UV_BIN=str(fake / "bin" / "uv"),
               DEPENDABOT_MERGE_CLONE_BASE=str(fake / "bare"), DEPENDABOT_MERGE_WORK=str(fake / "w"),
               DEPENDABOT_MERGE_SETTLE="0", DEPENDABOT_MERGE_LIST=str(fake / "none.tsv"))
    r = subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=600)
    merged = (fake / "merged.log").read_text().splitlines() if (fake / "merged.log").exists() else []
    return r, merged


def table(fake, *rows):
    (fake / "prs.tsv").write_text("".join("\t".join(r) + "\n" for r in rows))


@pytest.mark.skipif(NPM is None, reason="npm is needed for the npm projects")
def test_a_passing_build_is_merged_and_a_failing_one_is_left(tmp_path):
    fake = tmp_path
    make_repo(fake, "cli", npm_project(0), [
        ("dependabot/npm_and_yarn/good", npm_project(0) | {"note.txt": "a bump that builds\n"}),
        ("dependabot/npm_and_yarn/bad", npm_project(1)),
    ])
    table(fake, ("cli", "3", "dependabot/npm_and_yarn/good", "main", "false", "true", "clean"),
          ("cli", "4", "dependabot/npm_and_yarn/bad", "main", "false", "true", "clean"))
    r, merged = run(fake, "cli")
    assert r.returncode == 0, r.stdout + r.stderr
    assert merged == ["repos/deldesir/cli/pulls/3/merge"]
    assert "cli#3: merged (PASS built)" in r.stdout
    assert "cli#4: check FAIL build:" in r.stdout and "Left open" in r.stdout


@pytest.mark.skipif(NPM is None, reason="npm is needed for the npm projects")
def test_the_same_failure_on_main_does_not_hold_the_bump(tmp_path):
    fake = tmp_path
    make_repo(fake, "cli", npm_project(1), [("dependabot/npm_and_yarn/x", npm_project(1) | {"note.txt": "bump\n"})])
    table(fake, ("cli", "5", "dependabot/npm_and_yarn/x", "main", "false", "true", "unstable"))
    r, merged = run(fake, "cli")
    assert merged == ["repos/deldesir/cli/pulls/5/merge"]
    assert "the same failure on main before and after" in r.stdout


@pytest.mark.skipif(NPM is None, reason="npm is needed for the npm projects")
def test_dry_run_drafts_and_unmergeable_ones_merge_nothing(tmp_path):
    fake = tmp_path
    make_repo(fake, "cli", npm_project(0), [("dependabot/npm_and_yarn/a", npm_project(0) | {"n.txt": "a\n"}),
                                            ("dependabot/npm_and_yarn/b", npm_project(0) | {"n.txt": "b\n"}),
                                            ("dependabot/npm_and_yarn/c", npm_project(0) | {"n.txt": "c\n"})])
    table(fake, ("cli", "1", "dependabot/npm_and_yarn/a", "main", "true", "true", "clean"),
          ("cli", "2", "dependabot/npm_and_yarn/b", "main", "false", "false", "dirty"),
          ("cli", "3", "dependabot/npm_and_yarn/c", "main", "false", "true", "clean"))
    r, merged = run(fake, "--dry-run", "cli")
    assert merged == []
    assert "cli#1: draft, left" in r.stdout
    assert "cli#2: not mergeable (dirty)" in r.stdout
    assert "cli#3: would merge (PASS built)" in r.stdout


def test_a_workflow_bump_merges_on_a_clean_state_only(tmp_path):
    fake = tmp_path
    base = {"README.md": "x\n", ".github/workflows/ci.yml": "uses: a@v1\n"}
    make_repo(fake, "docs", base, [("dependabot/github_actions/a-2", {".github/workflows/ci.yml": "uses: a@v2\n"}),
                                   ("dependabot/github_actions/a-3", {".github/workflows/ci.yml": "uses: a@v3\n"})])
    table(fake, ("docs", "7", "dependabot/github_actions/a-2", "main", "false", "true", "clean"),
          ("docs", "8", "dependabot/github_actions/a-3", "main", "false", "true", "blocked"))
    r, merged = run(fake, "docs")
    assert merged == ["repos/deldesir/docs/pulls/7/merge"]
    assert "docs#8: workflow bump, state blocked, left" in r.stdout


def test_a_uv_project_runs_its_suite_through_uv(tmp_path):
    fake = tmp_path
    proj = {"pyproject.toml": "[project]\nname='t'\nversion='0'\n", "uv.lock": "version = 1\n", "tests/test_a.py": "def test_a(): pass\n"}
    make_repo(fake, "lib", proj, [("dependabot/uv/ok", proj | {"uv.lock": "version = 2\n"}),
                                  ("dependabot/uv/ko", proj | {"uv.lock": "version = 3\n", "FAIL": "x\n"})])
    table(fake, ("lib", "1", "dependabot/uv/ok", "main", "false", "true", "clean"),
          ("lib", "2", "dependabot/uv/ko", "main", "false", "true", "clean"))
    r, merged = run(fake, "lib")
    assert merged == ["repos/deldesir/lib/pulls/1/merge"], r.stdout + r.stderr
    assert "lib#1: merged (PASS 3 passed)" in r.stdout
    assert "lib#2: check FAIL 1 failed, 2 passed; on main: PASS 3 passed. Left open" in r.stdout


def test_without_gh_or_repositories_it_does_nothing(tmp_path):
    fake = tmp_path
    (fake / "prs.tsv").write_text("")
    r, merged = run(fake)
    assert r.returncode == 0 and merged == []
    assert "nothing to do" in r.stdout
