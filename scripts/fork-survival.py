#!/usr/bin/env python3
"""fork-survival.py: did the fork's own lines survive a merge of its upstream?

  fork-survival.py <clone> <fork_ref> <upstream_target_ref> [<merged_ref>=HEAD]

A merge without a conflict can still drop a customisation (upstream splits or moves the file the
fork had changed). This compares what the fork added before the merge with what the merged tree
still adds:
  D1 = the fork's additions on top of the upstream it was last synced with (merge-base .. fork_ref);
  D2 = the merged tree's additions on top of the new upstream target (target .. merged).
A line of D1 that is no longer in D2 was either ADOPTED (the new upstream carries that very line in
that file: fine) or is GONE (the merged file does not contain it at all). GONE lines are printed per
file, with the place the same line now lives when the file moved. Exit 0 = all survived, 1 = look.

Lines a conflict resolution rewrote on purpose show as GONE too: read the list, it is short.
sync-forks.sh runs this after every clean merge.
"""
import subprocess
import sys
from collections import Counter, defaultdict

clone, fork_ref, target = sys.argv[1:4]
merged = sys.argv[4] if len(sys.argv) > 4 else "HEAD"
GIT = ["git", "-c", "safe.directory=*", "-c", "core.quotepath=off", "-C", clone]


def git(*a, check=True):
    r = subprocess.run(GIT + list(a), capture_output=True, text=True, errors="replace")
    if check and r.returncode:
        sys.exit(f"git {' '.join(a)}: {r.stderr.strip()}")
    return r.stdout


def added(a, b):
    """file -> Counter of stripped added lines in diff a..b (no renames: by path)."""
    out = defaultdict(Counter)
    cur = None
    for ln in git("diff", "--no-renames", "--no-color", "-U0", a, b).splitlines():
        if ln.startswith("+++ "):
            cur = ln[6:] if ln.startswith("+++ b/") else None
        elif ln.startswith("+") and not ln.startswith("+++") and cur:
            s = ln[1:].strip()
            if len(s) >= 6:  # braces, blank lines and the like tell nothing
                out[cur][s] += 1
    return out


mb = git("merge-base", fork_ref, target).strip()
d1 = added(mb, fork_ref)
d2 = added(target, merged)
tracked = set(git("ls-tree", "-r", "--name-only", merged).splitlines())

total = sum(sum(c.values()) for c in d1.values())
gone_files = {}
adopted = 0
for path, lines in sorted(d1.items()):
    body = git("show", f"{merged}:{path}", check=False) if path in tracked else None
    present = Counter(x.strip() for x in body.splitlines()) if body is not None else Counter()
    gone = []
    for s, n in lines.items():
        if d2.get(path, Counter())[s] >= n:
            continue
        if present[s] >= 1:
            adopted += n
            continue
        gone.append(s)
    if gone:
        gone_files[path] = (body is None, gone)

print(f"merge-base {mb[:10]}  fork lines: {total} in {len(d1)} file(s); adopted upstream or unchanged context: {adopted}")
if not gone_files:
    print("SURVIVED: every line the fork added is still in the merged tree.")
    sys.exit(0)
ngone = sum(len(g) for _, g in gone_files.values())
print(f"GONE: {ngone} line(s) in {len(gone_files)} file(s):")
for path, (missing, gone) in gone_files.items():
    print(f"\n  {path}{'   [FILE ABSENT in the merged tree]' if missing else ''}  ({len(gone)} line(s))")
    for s in gone[:12]:
        hit = git("grep", "-l", "-F", "--", s, merged, check=False).splitlines()[:2]
        where = f"   -> elsewhere: {', '.join(h.split(':', 1)[1] for h in hit)}" if hit else ""
        print(f"    - {s[:150]}{where}")
    if len(gone) > 12:
        print(f"    … {len(gone) - 12} more")
sys.exit(1)
