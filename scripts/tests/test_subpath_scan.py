"""subpath-scan.py, the sub-path's watch list, and its count in sync-forks.sh.

Local repositories only; git is told to read them where the sync script asks for github.com.
"""
import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
SCAN = SCRIPTS / "subpath-scan.py"


def load():
    spec = importlib.util.spec_from_file_location("subpath_scan", SCAN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.test",
               GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.test")
    return subprocess.run(["git", "-c", "init.defaultBranch=main", *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def write(repo, rel, text):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def commit(repo, msg, files):
    for rel, text in files.items():
        write(repo, rel, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


def scan(*args):
    return subprocess.run(["python3", "-I", str(SCAN), *map(str, args)], capture_output=True, text=True)


@pytest.mark.parametrize("line, expect", [
    ('fetch("/api/method/ping")', ["/api/"]),
    ("frappe.set_route('/app/item?x=1')", ["/app/"]),
    ("const url = `/assets/${app}/x.js`", ["/assets/"]),
    ('<a href="/login">Sign in</a>', ["/login\""]),
    ('return redirect("/desk")', ['/desk"']),
    ('// fetch("/api/x") in a comment', []),
    ("# redirect('/app/')", []),
    ("<div>text</div>", []),
    ('fetch("https://example.test/api/x")', []),
    ('fetch(base + "api/x")', []),
    ("const re = /\\d+/g", []),
])
def test_what_counts_as_an_address_from_the_root(line, expect):
    assert load().hits_in(line) == expect


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q")
    base = commit(r, "start", {"app/main.js": "fetch(prefix + '/api/a')\n"})
    return r, base


def test_the_lines_upstream_added_are_listed_and_tests_left_out(repo):
    r, base = repo
    target = commit(r, "upstream", {"app/main.js": "fetch(prefix + '/api/a')\nfetch('/api/b')\n// fetch('/api/c')\n",
                                    "app/tests/x.js": "fetch('/api/test')\n", "app/page.html": '<a href="/app/item">x</a>\n'})
    out = scan(r, base, target)
    assert out.returncode == 0, out.stderr
    assert "fetch('/api/b')" in out.stdout and '<a href="/app/item">x</a>' in out.stdout
    assert "/api/test" not in out.stdout and "/api/c" not in out.stdout
    assert out.stdout.strip().endswith("2 line(s) in 2 file(s)")
    assert scan(r, base, target, "--count").stdout.strip() == "2"


def test_what_the_fork_rewrote_in_the_merged_tree_drops_out(repo):
    r, base = repo
    target = commit(r, "upstream", {"app/main.js": "fetch(prefix + '/api/a')\nfetch('/api/b')\nfetch('/api/d')\n"})
    merged = commit(r, "the fork rewrites one", {"app/main.js": "fetch(prefix + '/api/a')\nfetch(prefix + '/api/b')\nfetch('/api/d')\n"})
    assert scan(r, base, target, merged, "--count").stdout.strip() == "1"
    assert scan(r, base, target, "--count").stdout.strip() == "2"


def test_a_path_given_replaces_the_defaults(repo):
    r, base = repo
    target = commit(r, "upstream", {"app/main.js": "fetch('/api/b')\n", "other/x.js": "fetch('/api/e')\n"})
    assert scan(r, base, target, "--count", "--path", "other").stdout.strip() == "1"


def test_a_ref_that_does_not_exist_is_an_error_not_a_zero(repo):
    r, base = repo
    out = scan(r, base, "no-such-ref", "--count")
    assert out.returncode != 0 and out.stdout.strip() == ""


# ---- the count in the weekly sync

def estate(tmp_path, kind):
    hub = tmp_path / "hub" / "test"
    hub.mkdir(parents=True)
    up = tmp_path / "up"
    up.mkdir()
    git(up, "init", "-q")
    commit(up, "start", {"app/main.js": "fetch(prefix + '/api/a')\n"})
    git(tmp_path, "clone", "-q", "--bare", str(up), str(hub / "up.git"))
    fork = tmp_path / "fork"
    git(tmp_path, "clone", "-q", str(hub / "up.git"), str(fork))
    commit(fork, "the fork's own", {"fork.txt": "ours\n"})
    git(tmp_path, "clone", "-q", "--bare", str(fork), str(hub / "fork.git"))
    commit(up, "upstream adds two", {"app/main.js": "fetch(prefix + '/api/a')\nfetch('/api/b')\n", "app/x.html": '<a href="/app/y">y</a>\n'})
    git(up, "push", "-q", str(hub / "up.git"), "HEAD:main")
    (tmp_path / "forks.tsv").write_text(f"demo\t{kind}\ttest/fork\tmain\ttest/up\tmain\t-\tbranch\ttest\n")


def sync(tmp_path):
    env = dict(os.environ, GIT_USER_NAME="T", GIT_USER_EMAIL="t@example.test",
               GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.file://{tmp_path}/hub/.insteadOf",
               GIT_CONFIG_VALUE_0="https://github.com/")
    return subprocess.run(["bash", str(SCRIPTS / "sync-forks.sh"), "--cache", str(tmp_path / "cache"),
                           "--forks", str(tmp_path / "forks.tsv"), "demo"], env=env, capture_output=True, text=True)


def test_the_sync_prints_the_count_after_a_clean_merge(tmp_path):
    estate(tmp_path, "frappe")
    run = sync(tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "root-absolute addresses upstream added: 2" in run.stdout


def test_a_go_fork_is_not_scanned(tmp_path):
    estate(tmp_path, "go")
    run = sync(tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "root-absolute addresses" not in run.stdout
