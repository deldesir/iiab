#!/usr/bin/env python3
"""edition-reach.py CHECKOUT SINCE UNTIL — the roles a change between two commits of an IIAB
checkout reaches, one per line; a stage role whose own directory changed is printed as
`stage <name>`. Used by the hub when an edition is cut or patched, and by edition-run.sh on the box
for the move it is about to make, so the two read the same thing.

A role is reached when its directory changed; when it reads a default that changed (compared as
YAML, so a list or a folded value that changed inside counts) or a default whose value is built from
one that changed; or when it includes a role that is reached (an include_role or import_role naming it,
or a dependency in its meta; followed until nothing new is found).
The retired roles under 0-DEPRECATED-ROLES run nowhere, and the stages (0-init, which runs before
every role, and 1-prep … 9-local-addons, which include everything) are reached only through their
own directory, never through a default or an include. Exit 2 when the checkout cannot answer.

It must run on the Python of every box (3.10 at the least) with PyYAML, which Ansible brings."""
import re
import subprocess
import sys

import yaml

STAGE = re.compile(r"^[0-9]-")


def git(checkout: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.quotePath=false", "-C", checkout, *args], capture_output=True, text=True)


def role_dirs(names: str, prefix: str = "") -> set:
    """The roles of NUL-separated paths (git's -z: never quoted); `prefix` is git grep's `<commit>:`."""
    out = set()
    for path in names.split("\0"):
        if prefix and path.startswith(prefix):
            path = path[len(prefix):]
        parts = path.split("/")
        if len(parts) >= 3 and parts[0] == "roles":
            out.add(parts[1])
    return out


def defaults(checkout: str, commit: str):
    r = git(checkout, "show", f"{commit}:vars/default_vars.yml")
    if r.returncode != 0:
        return {}
    try:
        data = yaml.safe_load(r.stdout)
    except yaml.YAMLError:
        return None
    return data if isinstance(data, dict) else {}


def reach(checkout: str, since: str, until: str):
    d = git(checkout, "diff", "--name-only", "--no-renames", "-z", since, until, "--", "roles/")   # a file moved between roles: both
    if d.returncode != 0:
        return None
    changed = role_dirs(d.stdout)
    a, b = defaults(checkout, since), defaults(checkout, until)
    if a is None or b is None:
        return None
    keys = {k for k in set(a) | set(b) if a.get(k) != b.get(k)}
    texts = {k: (v if isinstance(v, str) else yaml.safe_dump(v)) for k, v in b.items()}
    for _ in range(20):                           # a default built from a changed one has changed too
        more = {k for k, t in texts.items() if k not in keys and any(re.search(r"\b" + re.escape(x) + r"\b", t) for x in keys)}
        if not more:
            break
        keys |= more
    roles = {r for r in changed if not STAGE.match(r)}
    for k in sorted(keys):
        g = git(checkout, "grep", "-l", "-z", "-w", "-e", k, until, "--", "roles/")
        roles |= {r for r in role_dirs(g.stdout, until + ":") if not STAGE.match(r)}
    frontier = set(roles)
    for _ in range(20):                           # the roles that include a reached role, until nothing new
        found = set()
        for r in sorted(frontier):
            # an include names the role: `name: r` under include_role/import_role, `role: r`, or `- r` in meta's dependencies
            # (a mention of the name elsewhere, such as include_tasks: nginx.yml, is not an include)
            named = r"^[[:space:]]*(-[[:space:]]*)?(name|role):[[:space:]]*['\"]?" + re.escape(r) + r"['\"]?[[:space:]]*$"
            bare = r"^[[:space:]]*-[[:space:]]*['\"]?" + re.escape(r) + r"['\"]?[[:space:]]*$"
            g = git(checkout, "grep", "-l", "-z", "-E", "-e", named, until, "--", "roles/*/tasks/*", "roles/*/meta/*")
            m = git(checkout, "grep", "-l", "-z", "-E", "-e", bare, until, "--", "roles/*/meta/*")
            found |= {i for i in role_dirs(g.stdout + "\0" + m.stdout, until + ":") if not STAGE.match(i)}
        found -= roles
        if not found:
            break
        roles |= found
        frontier = found
    stages = {r for r in changed if STAGE.match(r)}
    keep = lambda r: not r.startswith("0-DEPRECATED")   # noqa: E731
    return sorted(r for r in roles if keep(r)), sorted(r for r in stages if keep(r))


def main(argv: list) -> int:
    if len(argv) != 4:
        print("usage: edition-reach.py CHECKOUT SINCE UNTIL", file=sys.stderr)
        return 2
    if not all(re.fullmatch(r"[0-9a-f]{40}", c) for c in argv[2:4]):
        print("a commit is 40 hex digits", file=sys.stderr)   # never an option or a range handed to git
        return 2
    found = reach(*argv[1:4])
    if found is None:
        print("unreadable", file=sys.stderr)
        return 2
    roles, stages = found
    for r in roles:
        print(r)
    for s in stages:
        print(f"stage {s}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
