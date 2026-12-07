"""Editions of the distribution (D-035): the second shape of release manifest, for the boxes that
carry the distribution without a bench.

An edition is named for the month it is cut in (`edition-2026.12`) and holds the install checkout's
commit, the base version and operating system it was cut from, the roles the box ran with their
switches, the packages it was rehearsed with, and its content set (each library file or pack with
its date and size). It lives beside the shops' manifests, in the same directory, under the same
name rules, marked `kind=edition`. Two lines: a current edition each quarter, a long one a year
(a current edition that has run a quarter, promoted and carried eighteen months). A security or
content patch lands inside an edition without renaming it; anything that changes what a box
serves waits for the next one. An edition is published to its line only after it has installed
over the edition before it on a box of the fleet's own (`fleet edition rehearse`), and every
edition says the day it stops being patched, which the nightly check reads.

On a box, scripts/edition-run.sh does the moving: preflight, upgrade, rollback."""
from __future__ import annotations

import datetime as dt
import re
import subprocess
import sys
import time

from pathlib import Path

from .config import EDITION_REACH, EDITION_SCRIPT, RELEASES, frozen, in_window, is_frappe, label, load_catalog, log_action, save_inventory, select_boxes
from .releases import manifest_path, read_manifest
from .transport import IIAB_CHECKOUT, run_local, run_on, scp_to

EDITION_RE = re.compile(r"edition-(\d{4})\.(0[1-9]|1[0-2])")
# The name editions had before they were renamed: still read from a box's stamp and from the hub's
# older files, and turned into the current name (edition_name, migrate_old_edition_names).
OLD_EDITION_RE = re.compile(r"\biiab-(\d{4}\.(?:0[1-9]|1[0-2]))\b")
LINES = ("current", "long")
CURRENT_MONTHS, LONG_MONTHS = 6, 18           # how long each line is patched: a quarter beside the next current edition; eighteen months
PROMOTE_AFTER_DAYS = 90                       # a long edition is a current one that has run a quarter
PATCH_KINDS = ("security", "content")
MARKERS = "EDITION-PREFLIGHT-OK|EDITION-OK|EDITION-ROLLBACK-OK|EDITION-AHEAD|EDITION-FAILED"
# What a cut reads of the content: the library files and the course packs, each with its date and
# size (the gigabytes are there), and a total per content root for the rest.
CONTENT_FILES = r"\( -name '*.zim' -o -path '*/content/databases/*.sqlite3' \) ! -name '*=*'"   # a name holding = is not listed; the hub reads the listing apart from the checkout's facts
CONTENT_CAP = 2000                            # library files and packs listed per content root
APT_PACKAGES = "nginx python3 'php*-fpm' kolibri mariadb-server postgresql"


def is_edition_id(rid: str | None) -> bool:
    return bool(rid) and bool(EDITION_RE.fullmatch(rid))


def edition_name(rid: str | None) -> str:
    """An edition's current name: an older iiab-YYYY.MM (a box's stamp written before the rename) becomes
    edition-YYYY.MM; anything else is returned as it is."""
    rid = rid or ""
    m = OLD_EDITION_RE.fullmatch(rid)
    return f"edition-{m.group(1)}" if m else rid


def patch_branch(eid: str) -> str:
    """The fork's branch an edition's patches land on: edition/YYYY.MM."""
    return "edition/" + edition_name(eid).removeprefix("edition-")


def migrate_old_edition_names(inv: dict) -> list[str]:
    """Rename the hub's editions from iiab-YYYY.MM to edition-YYYY.MM, once: their files in the releases
    directory (the edition's name inside them too) and the line heads in the inventory. A file whose new
    name exists already is left for a person. Returns what it renamed; nothing when there is nothing to do."""
    done: list[str] = []
    for p in sorted(RELEASES.glob("iiab-*")) if RELEASES.exists() else []:
        m = re.match(r"iiab-(\d{4}\.(?:0[1-9]|1[0-2]))(\..+)$", p.name)
        if not m or not p.is_file():
            continue
        new = p.with_name(f"edition-{m.group(1)}{m.group(2)}")
        if new.exists():
            print(f"fleet: {p.name} and {new.name} both exist; {p.name} is left for a person to look at", file=sys.stderr)
            continue
        tmp = new.with_name(new.name + ".tmp")
        tmp.write_text(OLD_EDITION_RE.sub(lambda x: f"edition-{x.group(1)}", p.read_text()))
        tmp.replace(new)
        p.unlink()
        done.append(f"{p.name} -> {new.name}")
    heads_now = inv.get("editions") or {}
    renamed = {line: edition_name(eid) for line, eid in heads_now.items()}
    if renamed != heads_now:
        inv["editions"] = renamed
        save_inventory(inv)
        done += [f"head of {line}: {heads_now[line]} -> {renamed[line]}" for line in renamed if renamed[line] != heads_now[line]]
    if done:
        log_action("editions renamed: " + "; ".join(done))
    return done


def is_edition(m: dict) -> bool:
    return m.get("kind") == "edition"


def read_edition(eid: str) -> dict[str, str]:
    if not is_edition_id(eid):
        sys.exit(f"fleet: {eid} is not an edition's name (edition-YYYY.MM)")
    m = read_manifest(eid)
    if not is_edition(m):
        sys.exit(f"fleet: {manifest_path(eid)} is not an edition's manifest (no kind=edition)")
    return m


def maybe_edition(eid: str) -> dict[str, str]:
    """An edition's manifest, or nothing when the hub does not hold it (the check must not stop on it)."""
    if not is_edition_id(eid) or not manifest_path(eid).exists():
        return {}
    m = read_manifest(eid)
    return m if is_edition(m) else {}


def patches(m: dict) -> list[tuple[int, str, str, str, str]]:
    """(n, commit or '-', date, kind, note) per patch, in their order."""
    out = []
    for k, v in m.items():
        if re.fullmatch(r"patch\.\d+", k):
            parts = v.split()
            out.append((int(k.split(".")[1]), (parts + [""])[0], (parts + ["", ""])[1], (parts + ["", "", ""])[2], " ".join(parts[3:])))
    return sorted(out)


def commit_of(m: dict, what: str) -> str:
    """An edition's target, checked: 40 hex digits, or the command stops (never an option handed to git)."""
    c = edition_target(m)
    if not re.fullmatch(r"[0-9a-f]{40}", c or ""):
        sys.exit(f"fleet: {what} names a commit that is not one ({(c or '')[:20]!r}): its manifest is to be mended first")
    return c


def edition_target(m: dict) -> str:
    """The commit an edition puts a box on: its newest patch that carries a commit, else the cut.
    edition-run.sh reads the same rule from the same file (the tests hold the two together)."""
    with_commit = [p[1] for p in patches(m) if re.fullmatch(r"[0-9a-f]{40}", p[1])]
    return with_commit[-1] if with_commit else m.get("commit", "")


def end_of_month(d: dt.date, months: int) -> dt.date:
    idx = d.month - 1 + months
    y, mo = d.year + idx // 12, idx % 12 + 1
    nxt = dt.date(y + (mo == 12), 1 if mo == 12 else mo + 1, 1)
    return nxt - dt.timedelta(days=1)


def heads(inv: dict) -> dict:
    """The newest published edition of each line: what a box following that line is moved to."""
    return inv.get("editions") or {}


def line_of(box: dict) -> str:
    return box.get("edition_line") or "current"


def edition_for(box: dict, inv: dict) -> str:
    return heads(inv).get(line_of(box)) or ""


def _today() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date()


def _write(eid: str, lines: list[str]) -> None:
    p = manifest_path(eid)
    tmp = p.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    tmp.replace(p)


def _lines(eid: str) -> list[str]:
    return manifest_path(eid).read_text().splitlines()


def _append(eid: str, line: str) -> None:
    _write(eid, _lines(eid) + [line])


def _set_keys(eid: str, values: dict[str, str]) -> None:
    out, done = [], set()
    for line in _lines(eid):
        k = line.partition("=")[0]
        if k in values and not line.startswith("#"):
            out.append(f"{k}={values[k]}")
            done.add(k)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in values.items() if k not in done]
    _write(eid, out)


def published(inv: dict, eid: str) -> bool:
    return eid in heads(inv).values()


def published_once(m: dict) -> bool:
    return bool(m.get("published"))


def rehearsal(m: dict, line: str) -> dict:
    """The last rehearsal of an edition for a line: the box, the edition it started from and the
    commit that edition put boxes on then (its patches included), the day, the outcome, and the
    commit it proved (a patch added after it is not proved by it)."""
    parts = (m.get(f"rehearsed.{line}") or "").split()
    if len(parts) < 5:
        return {}
    ok = parts[4] == "ok"
    unrun = parts[7][len("unrun="):] if ok and len(parts) > 7 and parts[7].startswith("unrun=") else None
    return {"box": parts[0], "from": parts[1], "from_commit": parts[2], "day": parts[3], "ok": ok,
            "target": parts[5] if ok and len(parts) > 5 else "", "lists": parts[6] if ok and len(parts) > 6 else "",
            "unrun": None if unrun is None else [r for r in unrun.split(",") if r and r != "-"],
            "why": " ".join(parts[5:]) if not ok else ""}


def unrun_said(r: dict) -> str:
    """What a rehearsal left unproved, in a line: the roles the edition names that the practice box never ran."""
    if r.get("unrun"):
        return (f"its rehearsal on {r['box']} did not run {', '.join(r['unrun'])}, which it names ({r['box']}'s state file does not record"
                " them, or its move did not reach them): their change reaches the boxes that run them unrehearsed")
    if r and r.get("ok") and r.get("unrun") is None:
        return f"its rehearsal on {r['box']} did not record which of the roles it names it ran"
    return ""


def lists_digest(run, again, left, off=()) -> str:
    """The lists a move runs, in twelve hex digits: what a rehearsal proved, compared when it is published
    (the units it leaves off, off=, only when it names any: a digest from before stays as it was)."""
    import hashlib
    text = f"run={' '.join(run)}\nreinstall={' '.join(again)}\nleft={' '.join(sorted(set(left)))}\n"
    if off:
        text += f"off={' '.join(sorted(set(off)))}\n"
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def rehearsed_lists(m: dict, line: str, prev: str) -> str:
    """The digest of the lists a move to this edition runs on `line`: its own (run=, reinstall=, left=),
    or before a promotion the long line's jump over every current edition since `prev`."""
    if line == m.get("line", "current") or "run.long" in m:
        s = ".long" if line == "long" and "run.long" in m else ""
        return lists_digest((m.get("run" + s) or "").split(), (m.get("reinstall" + s) or "").split(), (m.get("left" + s) or "").split(),
                            (m.get("off" + s) or "").split())
    _, run, again, left = path_lists_for_long(m.get("release") or "", prev)
    return lists_digest(run, again, left, long_off(m.get("release") or "", prev))


def proved_for(m: dict, line: str, prev: str) -> str | None:
    """None when the edition, at its current commit, has installed over `prev` (the head of `line`,
    or none) as its boxes run it, newest patch included; else why not, in a line."""
    r = rehearsal(m, line)
    if not r:
        return f"it has not been rehearsed over {prev or 'a box as installed'}"
    if not r["ok"]:
        return f"its last rehearsal failed ({r['why']})"
    if r["from"] != (prev or "none"):
        return f"it was rehearsed from {r['from']}, and the {line} line is at {prev or 'no edition'}"
    if prev and r["from_commit"] != edition_target(maybe_edition(prev)):
        return f"it was rehearsed from {prev} at {r['from_commit'][:10]}, and {prev}'s boxes now run {edition_target(maybe_edition(prev))[:10]} (a patch came since)"
    if r["target"] != edition_target(m):
        return f"it was rehearsed at {r['target'][:10] or '?'}, and it puts a box on {edition_target(m)[:10]} now (a patch came after)"
    if r["lists"] != rehearsed_lists(m, line, prev):
        return "the roles it runs (run=, reinstall=, left=) changed after its rehearsal" if r["lists"] else "it was rehearsed before its lists were recorded"
    return None


def changed_roles(since: str, until: str) -> list[str] | None:
    """The roles a change between two commits reaches (scripts/edition-reach.py, the same reading
    the box makes of its own move), read in the hub's checkout, fetched first: role names, and the
    stages whose own directory changed. None when the hub cannot read it."""
    run_local(["git", "-C", IIAB_CHECKOUT, "fetch", "-q", "origin", "+refs/heads/master:refs/remotes/origin/master",
               "+refs/heads/edition/*:refs/remotes/origin/edition/*"])
    if not (re.fullmatch(r"[0-9a-f]{40}", since or "") and re.fullmatch(r"[0-9a-f]{40}", until or "")):
        return None                               # a commit is 40 hex digits: anything else, from a box's report or a manifest, is never handed to git
    rc, out, _ = run_local([sys.executable, str(EDITION_REACH), IIAB_CHECKOUT, since, until])
    if rc != 0:
        return None
    return sorted({ln.split()[-1] for ln in out.splitlines() if ln.strip()})


def writes_no_installed_line(role: str, commit: str) -> bool:
    """The role, at that commit in the hub's checkout, writes no installed line in its own files: no box records it,
    so a move would run it nowhere. A stage, a role gone at that commit, or a reading that fails: False."""
    if re.match(r"\d-", role) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", role) or not re.fullmatch(r"[0-9a-f]{40}", commit or ""):
        return False
    if run_local(["git", "-C", IIAB_CHECKOUT, "cat-file", "-e", f"{commit}:roles/{role}/tasks"])[0] != 0:
        return False
    # IIAB's roles write their installed line to the state file, by its variable (iiab_state_file) or its path (iiab_state.yml):
    # a role that names neither records nothing
    return run_local(["git", "-C", IIAB_CHECKOUT, "grep", "-q", "-e", "iiab_state_file", "-e", r"iiab_state\.yml", commit, "--", f"roles/{role}/"])[0] == 1


def roles_named_or_left(changed: list[str] | None, named: set[str], left: set[str], what: str,
                        fresh: set[str] = frozenset(), until: str = "") -> None:
    """A role that changed reaches a box only when the edition names it (run=: run where the box installed it;
    reinstall=: installed again): each one is named, or left on purpose (--leave), or the command stops. A move
    never runs a stage: one that changed is left, and said. A role named now (`fresh`), or named before and
    changed here, that writes no installed line would run nowhere (no box records it): the command stops until
    the role records itself or is left."""
    if changed is None:
        sys.exit(f"fleet: the roles that changed {what} cannot be read in the hub's checkout ({IIAB_CHECKOUT}): fetch it, then try again")
    stages = [r for r in changed if re.match(r"\d-", r)]
    roles = [r for r in changed if r not in stages]
    loose = [r for r in roles if r not in set(named) | left]
    if loose:
        sys.exit(f"fleet: the roles {', '.join(loose)} changed {what} and the edition names none of them: --run ROLE (run where installed),"
                 " --reinstall ROLE (installed again), or --leave ROLE (it needs no run on a box of this line); a role nobody names never reaches a box")
    refuse_blind(sorted((set(roles) & set(named)) | set(fresh)), left, until)
    if roles:
        print(f"  roles changed {what}: {', '.join(roles)}" + (f" (left on purpose: {', '.join(sorted(left & set(roles)))})" if left & set(roles) else ""))
    if stages:
        print(f"  stages changed {what}: {', '.join(stages)} (a move never runs a stage: left; the roles in it are named when they change)")


def refuse_blind(named: list[str], left: set[str], until: str) -> None:
    """Stop when a role named writes no installed line (no box records it, so a move would run it nowhere), or when the
    commit does not carry it. The roles are read at `until` in the hub's checkout, fetched first; a commit it still
    does not hold stops the command."""
    named = [r for r in named if r not in left and not re.match(r"\d-", r)]
    if not named:
        return
    run_local(["git", "-C", IIAB_CHECKOUT, "fetch", "-q", "origin", "+refs/heads/master:refs/remotes/origin/master",
               "+refs/heads/edition/*:refs/remotes/origin/edition/*"])
    if not re.fullmatch(r"[0-9a-f]{40}", until or "") or run_local(["git", "-C", IIAB_CHECKOUT, "cat-file", "-e", f"{until}^{{commit}}"])[0] != 0:
        sys.exit(f"fleet: {(until or '?')[:10]} cannot be read in the hub's checkout ({IIAB_CHECKOUT}), so the roles named cannot be judged: fetch it, then try again")
    absent = [r for r in named if run_local(["git", "-C", IIAB_CHECKOUT, "cat-file", "-e", f"{until}:roles/{r}/tasks"])[0] != 0]
    if absent:
        sys.exit(f"fleet: {', '.join(absent)}: not in {until[:10]}, so no box can run {'it' if len(absent) == 1 else 'them'} (a role renamed: name the new"
                 " name, and --leave the old)")
    blind = [r for r in named if writes_no_installed_line(r, until)]
    if blind:
        one = len(blind) == 1
        sys.exit(f"fleet: {', '.join(blind)} write{'s' if one else ''} no installed line, so no box records {'it' if one else 'them'} and a move"
                 f" would run {'it' if one else 'them'} nowhere: the role records itself first (its line in iiab_state_file, as IIAB's roles"
                 " write it), or --leave ROLE leaves it")


def merged(lists: list[tuple[list[str], list[str]]]) -> tuple[list[str], list[str]]:
    """run= and reinstall= merged over editions, oldest first, each role once."""
    run: list[str] = []
    again: list[str] = []
    for r, g in lists:
        run += r
        again += g
    return list(dict.fromkeys(run)), list(dict.fromkeys(again))


def path_lists(eid: str, have: str) -> tuple[list[str], list[str], list[str], list[str]] | None:
    """The editions a box on `have` (or on none) passes through to reach `eid`, along the chain each
    edition records (previous=, previous.long= for the long line's jump), and the roles they name;
    None when no recorded chain leads from where it stands."""
    path, lists, left = [], [], []
    cur = eid
    while cur and cur != (have or "none"):
        m = maybe_edition(cur)
        if not m or cur in path:
            return None
        path.append(cur)
        jump_long = m.get("line") == "long" and m.get("previous.long") and m.get("previous.long") == (have or "none")
        suffix = ".long" if jump_long else ""
        lists.insert(0, ((m.get("run" + suffix) or "").split(), (m.get("reinstall" + suffix) or "").split()))
        left = (m.get("left" + suffix) or "").split() + left
        cur = m.get("previous.long") if jump_long else m.get("previous")
        if cur is None:
            return None                           # an edition never published records no edition before it
    if cur != (have or "none"):
        return None
    run, again = merged(lists)
    return path, run, again, list(dict.fromkeys(left))


def path_off(eid: str, have: str) -> list[str]:
    """The units every edition a box on `have` passes through to reach `eid` turns off (off=, off.long=
    on the long line's jump), along the chain path_lists follows; the edition's own when no chain leads there."""
    off: list[str] = []
    cur, seen = eid, set()
    while cur and cur != (have or "none") and cur not in seen:
        seen.add(cur)
        m = maybe_edition(cur)
        if not m:
            break
        jump_long = m.get("line") == "long" and m.get("previous.long") and m.get("previous.long") == (have or "none")
        off = (m.get("off.long" if jump_long else "off") or "").split() + off
        cur = m.get("previous.long") if jump_long else m.get("previous")
    if cur != (have or "none"):
        return (maybe_edition(eid).get("off") or "").split()
    return list(dict.fromkeys(off))


def long_off(eid: str, prev: str) -> list[str]:
    """The units a promotion's jump leaves off: those of every current edition published after the long head."""
    off: list[str] = []
    for p in sorted(RELEASES.glob("edition-*.manifest")):
        e = maybe_edition(p.stem)
        if e and (e.get("published") or p.stem == eid) and (not prev or p.stem > prev) and p.stem <= eid:
            off += (e.get("off") or "").split()
    return list(dict.fromkeys(off))


def path_lists_for_long(eid: str, prev: str) -> tuple | None:
    """The roles a promotion's jump would name: every current edition published after the long head."""
    lists, left = [], []
    for p in sorted(RELEASES.glob("edition-*.manifest")):
        e = maybe_edition(p.stem)
        if e and (e.get("published") or p.stem == eid) and (not prev or p.stem > prev) and p.stem <= eid:
            lists.append(((e.get("run") or "").split(), (e.get("reinstall") or "").split()))
            left += (e.get("left") or "").split()
    run, again = merged(lists)
    return [], run, again, list(dict.fromkeys(left))


def copy_for(box: dict, eid: str, have: str, run: list[str], again: list[str], left: list[str] | None = None,
             off: list[str] | None = None) -> Path:
    """A copy of the edition's manifest for one box: the edition it must stand on (from=) and the roles
    of its whole path, and the units the editions on it turn off, so that one move carries it as far as
    the steps would."""
    from .config import STATE
    lines = [ln for ln in manifest_path(eid).read_text().splitlines() if not ln.startswith(("run=", "reinstall=", "from=", "left=", "off="))]
    if left is None:
        left = (maybe_edition(eid).get("left") or "").split()
    if off is None:
        off = path_off(eid, have)
    lines += [f"from={have or 'none'}", f"run={' '.join(run)}", f"reinstall={' '.join(again)}", f"left={' '.join(dict.fromkeys(left))}",
              f"off={' '.join(dict.fromkeys(off))}"]
    p = STATE / f"edition-{box['id']}-{eid}.manifest"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n")
    return p


def plan_move(box: dict, inv: dict, eid: str) -> tuple[Path | None, str]:
    """What to send a box to move it to `eid`: the manifest itself when the edition records the move
    from where the box stands, a copy carrying its whole path when it stands further back, or None and
    why when no recorded path leads there (or its jump reaches roles no edition on the path names)."""
    from .state import latest_check
    c = latest_check(box["id"]) or {}
    have, commit = c.get("iiab_edition") or "", c.get("iiab_commit") or ""
    if commit and not re.fullmatch(r"[0-9a-f]{40}", commit):
        return None, f"its check reports a commit that is not one ({commit[:20]!r}): fleet check {box['id']}"
    if have and not is_edition_id(have):
        return None, f"its check reports an edition that is not one ({have[:20]!r}): fleet check {box['id']}"
    m = read_edition(eid)
    if "iiab_edition" not in c:
        return None, f"not checked since editions came (fleet check {box['id']} first)"
    if c.get("edition_moving"):                   # its stamp may already name the edition it was going to
        return None, ("a move is under way on it" if c.get("edition_moving") == "running" else
                      f"a move stopped half way on it: fleet rollback {box['id']} finishes it, back to where it started")
    if paused(box, c):
        return None, (f"paused (pause {pause_named(box, c)}): fleet edition resume {box['id']} once a person has looked"
                      f" (a pause lifted on the box is read again at its next check: fleet check {box['id']})")
    hm = maybe_edition(have) if have else {}
    behind_its_own = bool(have) and bool(commit) and bool(hm) and commit != edition_target(hm)
    if have and (have == eid or ((have == m.get("previous") or (m.get("line") == "long" and have == m.get("previous.long"))) and not behind_its_own)):
        return manifest_path(eid), ""
    if have and have > eid:
        return None, f"runs {have}, newer than {eid}: left as it is"
    found = path_lists(eid, have)
    if not found:
        return None, f"no recorded path from {have or 'no edition'} to {eid}: it is installed again at the edition's tag"
    path, run, again, left = found
    off = path_off(eid, have)
    if behind_its_own:                            # the patches of its own edition it never took: their roles too
        run, again = merged([((hm.get("run") or "").split(), (hm.get("reinstall") or "").split()), (run, again)])
        left = list(dict.fromkeys((hm.get("left") or "").split() + left))
        off = list(dict.fromkeys((hm.get("off") or "").split() + off))
    if not have:
        if not commit:
            return None, f"on no edition and its checkout's commit is not known yet (fleet check {box['id']})"
        changed = changed_roles(commit, edition_target(m))
        loose = ([r for r in changed if not re.match(r"\d-", r) and r not in set(run) | set(again) | set(left)]
                 if changed is not None else ["(unreadable)"])
        if loose:
            return None, f"its jump from {commit[:10]} reaches roles no edition on its path names ({', '.join(loose)}): it is installed again at the edition's tag"
    return copy_for(box, eid, have, run, again, left, off), f"from {have or 'no edition'} over {', '.join(reversed(path))}"


RUN_IN_FLIGHT: dict = {}


class _RehearsalStopped(SystemExit):
    """A rehearsal ended by a terminate or a hang-up: never caught on the way, only by its cleanup."""                          # box id -> the edition run started there and not yet followed to its verdict


def run_edition(box: dict, eid: str | None, mode: str, manifest: Path | None = None, resume: str | None = None,
                said: list | None = None) -> str:
    """edition-run.sh on the box under systemd-run (a dropped ssh session does not stop it half
    way), followed in its log to its verdict, as a shop's upgrade is followed: "ok", "failed", or
    "ahead" (the box is past the edition: nothing to do). The verdict's line goes into `said`."""
    from .upgrade import _verdict_then_last, box_log     # here: upgrade imports this module
    if not EDITION_SCRIPT.exists():
        sys.exit(f"fleet: {EDITION_SCRIPT} missing")
    env = [f"--setenv=MODE={mode}"]
    if resume and re.fullmatch(r"[0-9a-f]{12}", resume):
        env.append(f"--setenv=RESUME={resume}")   # the pause a person resumed by name: the box moves past that one only
    try:
        # under new names, renamed in place as the run starts: a run reading the old ones keeps them
        scp_to(box, EDITION_SCRIPT, "/root/edition-run.sh.new")
        scp_to(box, EDITION_REACH, "/root/edition-reach.py.new")
        swap = ["/root/edition-run.sh", "/root/edition-reach.py"]
        if eid:
            scp_to(box, manifest or manifest_path(eid), "/root/edition.manifest.new", "0644")
            env.append("--setenv=MANIFEST=/root/edition.manifest")
            swap.append("/root/edition.manifest")
    except (subprocess.CalledProcessError, OSError) as e:
        print(f"   could not copy the edition's run to the box ({e.__class__.__name__}); nothing was started there")
        return "failed"
    unit = f"edition-run-{int(time.time())}"
    log, start = box_log(box, "edition-run")
    moves = " && ".join(f"mv -f {p}.new {p}" for p in swap)
    RUN_IN_FLIGHT[box["id"]] = unit               # until its verdict is read: a lost answer, a timeout or an interrupt leaves it named
    rc, out = run_on(box, f"{moves} && systemd-run --unit={unit} --collect --setenv=HOME=/root {' '.join(env)} /bin/bash /root/edition-run.sh")
    if rc != 0:
        print(f"   could not start the edition's run, or its answer was lost: {out}")
        return "failed"
    print(f"   started {unit} ({mode}{' ' + eid if eid else ''}); log {log}")
    deadline, last = time.time() + 7200, ""      # roles can take long on a small machine
    while time.time() < deadline:
        time.sleep(20)
        rc, out = run_on(box, f"tail -n +{start + 1} {log} 2>/dev/null | {_verdict_then_last(MARKERS)}")
        tail = out.splitlines()[-1] if out else ""
        if tail != last:
            print(f"   {tail}")
            last = tail
        verdicts = [ln for ln in out.splitlines() if ln.startswith(tuple(MARKERS.split("|")))]
        if verdicts:
            RUN_IN_FLIGHT.pop(box["id"], None)
            if said is not None:
                said.append(verdicts[0])
            return "failed" if verdicts[0].startswith("EDITION-FAILED") else "ahead" if verdicts[0].startswith("EDITION-AHEAD") else "ok"
    print("   timed out after 2 hours")
    return "failed"


def _read_box_for_cut(box: dict, roots: list[str]) -> dict:
    """What a cut needs from the box it is cut from, in one ssh round."""
    content = "".join(
        f"r={r}; [ -d \"$r\" ] && {{ find \"$r\" -type f {CONTENT_FILES} -printf 'content.%p=%TY-%Tm-%Td %s\\n' 2>/dev/null | head -n {CONTENT_CAP};"
        f" echo \"content_total.$r=$(du -sb \"$r\" 2>/dev/null | cut -f1) $(find \"$r\" -type f 2>/dev/null | wc -l)\"; }}; "
        for r in roots)
    cmd = (f"cd {IIAB_CHECKOUT} || {{ echo nocheckout=yes; exit 0; }}; "
           "git status --porcelain --untracked-files=no | grep -q . && echo dirty=yes; "
           "echo \"commit=$(git rev-parse HEAD)\"; echo \"branch=$(git rev-parse --abbrev-ref HEAD)\"; "
           "git fetch -q origin '+refs/heads/master:refs/remotes/origin/master' '+refs/heads/edition/*:refs/remotes/origin/edition/*' 2>/dev/null; "
           "git branch -r --contains HEAD 2>/dev/null | grep -q . && echo on_fork=yes || echo on_fork=no; "
           ". /etc/iiab/iiab.env 2>/dev/null; echo \"base=${IIAB_RELEASE:-}\"; echo \"revision=${IIAB_REVISION:-}\"; echo \"os=${OS_VER:-}\"; "
           f"dpkg-query -W -f 'apt.${{Package}}=${{Version}}\\n' {APT_PACKAGES} 2>/dev/null | grep -v '=$'; echo ==CONTENT==; " + content)
    rc, out = run_on(box, cmd, timeout=600)
    kv: dict = {"_content": [], "_apt": [], "_capped": []}
    head, _, tail = out.partition("\n==CONTENT==\n")
    for line in head.splitlines():                # the checkout's facts: the first word of each wins, a later line never rewrites one
        k, sep, v = line.partition("=")
        if not sep:
            continue
        if k.startswith("apt.") and re.fullmatch(r"apt\.[a-z0-9][a-z0-9.+-]*", k):
            kv["_apt"].append(line)
        elif re.fullmatch(r"[a-z_]+", k) and k not in kv:
            kv[k] = v.strip()
    per_root: dict = {}
    for line in tail.splitlines():                # the content: only its own two kinds of line
        k, sep, v = line.partition("=")
        if sep and k.startswith("content./") and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d+", v):
            kv["_content"].append(line)
            root = next((r for r in roots if k[len("content."):].startswith(r.rstrip("/") + "/")), "")
            per_root[root] = per_root.get(root, 0) + 1
        elif sep and k.startswith("content_total./") and re.fullmatch(r"\d+ \d+", v):
            kv["_content"].append(line)
    kv["_capped"] = [r for r, n in per_root.items() if r and n >= CONTENT_CAP]
    kv["_rc"] = rc
    return kv


def _content_roots(box: dict, catalog: dict) -> list[str]:
    roots = sorted({r for sid in box["services"] for r in (catalog["services"].get(sid) or {}).get("content") or []})
    for r in roots:
        if not re.fullmatch(r"/[\w./-]+", r):
            sys.exit(f"fleet: the catalog names a content root that is not a plain path: {r!r}")
    return roots


def cmd_edition(a, inv):
    return {"cut": cut, "list": list_editions, "show": show, "patch": patch, "rehearse": rehearse, "publish": publish, "pause": pause,
            "promote": promote, "follow": follow, "resume": resume}[a.action](a, inv)


UNIT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9@._:-]*\.(service|socket|timer)")   # as edition-run.sh reads a unit's name


def units_off(a) -> list[str]:
    """--off: the units an edition's (or a patch's) roles turn off, which a move that ends leaves off."""
    off = list(dict.fromkeys(getattr(a, "off", None) or []))
    bad = [u for u in off if not UNIT_RE.fullmatch(u) and not re.fullmatch(r"[a-z0-9_]+_enabled", u)]
    if bad:
        sys.exit(f"fleet: --off takes units' names (a .service, .socket or .timer) and the iiab.ini switches that go with them"
                 f" (X_enabled), not {', '.join(bad)}")
    units, switches = [u for u in off if UNIT_RE.fullmatch(u)], [u for u in off if u.endswith("_enabled")]
    if units and not switches:
        print("   note for the edition: a role that turns its unit off usually writes its X_enabled switch False in iiab.ini;"
              " name that switch with the unit, or a move puts it back True")
    if switches and not units:
        print("   note for the edition: a switch named without its unit leaves the unit running while iiab.ini says it is off;"
              " name the unit with it, unless its role keeps the unit on")
    return off


def cut(a, inv):
    eid = a.id
    if not is_edition_id(eid):
        sys.exit("fleet: an edition is named edition-YYYY.MM, for the month it is cut in")
    today = _today()
    if eid != f"edition-{today:%Y.%m}":
        sys.exit(f"fleet: an edition is named for the month it is cut in: edition-{today:%Y.%m} today (the date is the name)")
    box = select_boxes(inv, [a.from_box], False)[0]
    if is_frappe(box):
        sys.exit(f"fleet: an edition is cut from a box without a bench, and {label(box)} carries one")
    if box["mode"] == "push":
        sys.exit(f"fleet: {label(box)} is offline: an edition is cut from a box the hub reaches")
    p = manifest_path(eid)
    if p.exists():
        if published(inv, eid):
            sys.exit(f"fleet: {eid} is published: an edition never changes once published; patch it (fleet edition patch) or cut the next")
        if not a.force:
            sys.exit(f"fleet: {p} exists (use --force to cut it again; it is not published yet)")
    line = "current"                              # a long edition is a current one that ran a quarter, promoted (D-035)
    until = a.until or end_of_month(today, CURRENT_MONTHS).isoformat()
    try:
        if dt.date.fromisoformat(until) <= today:
            sys.exit("fleet: --until is the day the edition stops being patched: a day to come")
    except ValueError:
        sys.exit("fleet: --until takes a date, YYYY-MM-DD")
    catalog = load_catalog()
    rows = {sid: catalog["services"][sid] for sid in box["services"] if (catalog["services"].get(sid) or {}).get("role")}
    roots = _content_roots(box, catalog)
    reinstall = sorted(set(a.reinstall or []))
    run_also = list(dict.fromkeys(getattr(a, "run", None) or []))
    left = set(getattr(a, "leave", None) or [])
    if any(not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", r) for r in [*run_also, *left]):
        sys.exit("fleet: --run and --leave take role names")
    if [r for r in reinstall + run_also if re.match(r"\d-", r)]:
        sys.exit("fleet: a move never runs a stage: a stage that changed is left (the roles in it are named when they change)")
    known = {row["role"] for row in rows.values()}
    if set(reinstall) - known:
        sys.exit(f"fleet: --reinstall names a role {label(box)} does not carry from the catalog: {', '.join(sorted(set(reinstall) - known))}")
    kv = _read_box_for_cut(box, roots)
    if kv.get("nocheckout"):
        sys.exit(f"fleet: {label(box)} has no install checkout at {IIAB_CHECKOUT}")
    if not re.fullmatch(r"[0-9a-f]{40}", kv.get("commit", "")):
        sys.exit(f"fleet: could not read {label(box)}'s checkout (rc={kv['_rc']})")
    if kv.get("dirty"):
        sys.exit(f"fleet: {label(box)}'s checkout has local changes: an edition is a commit anyone can install, not a box's hand-made state")
    if kv.get("on_fork") != "yes":
        sys.exit(f"fleet: {label(box)} runs {kv['commit'][:10]}, which the fork does not hold (neither master nor an edition branch): push it first")
    if not kv.get("os") or not kv.get("base"):
        sys.exit(f"fleet: {label(box)} records no release or operating system in /etc/iiab/iiab.env")
    head = heads(inv).get(line) or ""
    if head:
        roles_named_or_left(changed_roles(edition_target(maybe_edition(head)), kv["commit"]), set(run_also) | set(reinstall), left, f"since {head}",
                            fresh=set(run_also) | set(reinstall), until=kv["commit"])
    else:                                         # the line's first edition: no change to read; the roles it names are judged all the same
        refuse_blind(list(dict.fromkeys(run_also + reinstall)), left, kv["commit"])
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [f"# fleet edition {eid} — cut {stamp} from {box['id']}",
             "# kind=edition: edition-run.sh moves a box without a bench to `commit` (or its newest patch) and runs the roles the edition names",
             f"release={eid}", "kind=edition", f"line={line}", f"captured={stamp}", f"cut_from={box['id']}", f"commit={kv['commit']}",
             f"base={kv['base']}", f"revision={kv.get('revision', '')}", f"os={kv['os']}", f"until={until}", f"reinstall={' '.join(reinstall)}",
             f"run={' '.join(run_also)}", f"left={' '.join(sorted(left))}", f"off={' '.join(units_off(a))}"]
    if a.notes:
        lines.append(f"notes={a.notes}")
    for _sid, row in sorted(rows.items()):
        lines.append(f"role.{row['role']}={' '.join(sorted(row.get('switches') or {}))}")
    lines += sorted(kv["_apt"]) + kv["_content"]
    RELEASES.mkdir(parents=True, exist_ok=True)
    _write(eid, lines)
    files = [c for c in kv["_content"] if c.startswith("content.")]
    gb = sum(int(c.rsplit(" ", 1)[-1]) for c in files if c.rsplit(" ", 1)[-1].isdigit()) / 1024 ** 3
    print(f"cut {eid} -> {p}")
    print(f"  {line} line, patched until {until}; {kv['commit'][:10]} on {kv['os']}, base {kv['base']}; roles {', '.join(r['role'] for r in rows.values()) or 'none'}")
    print(f"  content: {len(files)} library file(s) or pack(s), {gb:.1f} GB; {len(kv['_apt'])} package(s) recorded")
    for r in kv["_capped"]:
        print(f"  note: {r} holds more than {CONTENT_CAP} library files or packs; the first {CONTENT_CAP} are listed, its total covers the rest")
    log_action(f"edition cut {eid} from={box['id']} commit={kv['commit'][:12]} line={line} until={until}")
    print(f"Next: fleet edition rehearse {eid} --on <a box of our own at {heads(inv).get(line) or 'no edition'}>, then fleet edition publish {eid}")
    return 0


def list_editions(a, inv):
    h = heads(inv)
    rows = []
    for p in sorted(RELEASES.glob("edition-*.manifest")):
        m = maybe_edition(p.stem)
        if not m:
            continue
        head = [ln for ln, e in h.items() if e == p.stem]
        said = [f"rehearsed for {ln} {'ok' if r['ok'] else 'FAILED'} on {r['box']} from {r['from']}"
                + (f" (did not run {', '.join(r['unrun'])})" if r.get("unrun") else " (which roles it ran not recorded)" if r["ok"] and r.get("unrun") is None
                   else "") for ln in LINES if (r := rehearsal(m, ln))]
        rows.append(f"{p.stem:<14} {m.get('line', '?'):<8} cut {m.get('captured', '?')[:10]}  patched to {m.get('until', '?')}  "
                    f"{len(patches(m))} patch(es)  " + ("; ".join(said) or "not rehearsed")
                    + (f"  (head of {' and '.join(head)})" if head else ""))
    print("\n".join(rows) if rows else "no edition cut yet: fleet edition cut edition-YYYY.MM --from <a box without a bench>")
    print(f"lines: current {h.get('current') or 'none'}, long {h.get('long') or 'none'}")
    return 0


def show(a, inv):
    read_edition(a.id)
    print(manifest_path(a.id).read_text(), end="")
    return 0


def patch(a, inv):
    m = read_edition(a.id)
    if a.kind == "content" and getattr(a, "off", None):
        sys.exit("fleet: a content patch runs no role, so it turns no unit off: --off goes with --kind security")
    if a.kind not in PATCH_KINDS:
        sys.exit(f"fleet: --kind is one of {', '.join(PATCH_KINDS)}")
    note = " ".join((a.note or "").split())
    if not note:
        sys.exit("fleet: --note says what the patch closes or brings, in a line")
    if _today() > dt.date.fromisoformat(m["until"]):
        sys.exit(f"fleet: {a.id} stopped being patched on {m['until']}: move its boxes to a newer edition")
    commit = "-"
    if a.kind == "security":
        if not a.commit or not re.fullmatch(r"[0-9a-f]{40}", a.commit):
            sys.exit("fleet: a security patch names its full commit (--commit, 40 hex digits): the fix on the edition's branch of the fork")
        cur = edition_target(m)
        run_local(["git", "-C", IIAB_CHECKOUT, "fetch", "-q", "origin", "+refs/heads/master:refs/remotes/origin/master",
                   "+refs/heads/edition/*:refs/remotes/origin/edition/*"])
        rc, held, _ = run_local(["git", "-C", IIAB_CHECKOUT, "branch", "-r", "--contains", a.commit])
        if rc != 0 or not any(b.strip().startswith(("origin/master", "origin/edition/")) for b in held.splitlines()):
            sys.exit(f"fleet: {a.commit[:10]} is not on the fork's master or an edition branch: a box fetches from the fork, so it could not take it")
        if a.commit == cur:                       # a patch is a commit: lists changed without one would reach boxes unproved
            sys.exit(f"fleet: {a.id} already puts a box on {a.commit[:10]}: a patch carries a new commit")
        rc, _, _ = run_local(["git", "-C", IIAB_CHECKOUT, "merge-base", "--is-ancestor", commit_of(m, a.id), a.commit])
        if rc != 0:
            sys.exit(f"fleet: {a.commit[:10]} does not descend from {a.id}'s {cur[:10]}: a box on the edition could not fast-forward to it"
                     f" (a patch is a commit on the edition's own branch, {patch_branch(a.id)}, on top of what it carries)")
        later = [p.stem for p in sorted(RELEASES.glob("edition-*.manifest")) if (s := maybe_edition(p.stem)).get("published")
                 and a.id in (s.get("previous"), s.get("previous.long"))]
        for nxt in later:
            rc, _, _ = run_local(["git", "-C", IIAB_CHECKOUT, "merge-base", "--is-ancestor", a.commit, commit_of(maybe_edition(nxt), nxt)])
            if rc != 0:
                sys.exit(f"fleet: {nxt} is published after {a.id} and does not carry {a.commit[:10]}: the boxes that took the patch could not move on to it."
                         f" Merge the fix into {nxt} first and patch {nxt} with that merge, then patch {a.id}")
        add_off = units_off(a)
        add_run = list(dict.fromkeys(getattr(a, "run", None) or []))
        add_again = list(dict.fromkeys(getattr(a, "reinstall", None) or []))
        left = set(getattr(a, "leave", None) or [])
        if any(not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", r) for r in [*add_run, *add_again, *left]):
            sys.exit("fleet: --run, --reinstall and --leave take role names")
        if [r for r in add_again + add_run if re.match(r"\d-", r)]:
            sys.exit("fleet: a move never runs a stage: a stage that changed is left (the roles in it are named when they change)")
        named = set((m.get("run") or "").split()) | set((m.get("reinstall") or "").split()) | set(add_run) | set(add_again)
        roles_named_or_left(changed_roles(cur, a.commit), named, left, "in this patch", fresh=set(add_run) | set(add_again), until=a.commit)
        values = {}
        new_run, new_again = merged([((m.get("run") or "").split(), (m.get("reinstall") or "").split()), (add_run, add_again)])
        if new_run != (m.get("run") or "").split() or new_again != (m.get("reinstall") or "").split():
            values["run"], values["reinstall"] = " ".join(new_run), " ".join(new_again)
        if left:
            values["left"] = " ".join(sorted(set((m.get("left") or "").split()) | left))
        if add_off:
            values["off"] = " ".join(dict.fromkeys((m.get("off") or "").split() + add_off))
            if "run.long" in m:
                values["off.long"] = " ".join(dict.fromkeys((m.get("off.long") or "").split() + add_off))
        if "run.long" in m:                       # promoted: the long line's jump carries the patch's roles as well
            long_run, long_again = merged([((m.get("run.long") or "").split(), (m.get("reinstall.long") or "").split()), (add_run, add_again)])
            values["run.long"], values["reinstall.long"] = " ".join(long_run), " ".join(long_again)
            if left:
                values["left.long"] = " ".join(sorted(set((m.get("left.long") or "").split()) | left))
        if values:
            _set_keys(a.id, values)
        print("  (a change to what a box serves waits for the next edition)")
        commit = a.commit
    else:
        if not a.from_box:
            sys.exit("fleet: a content patch re-reads the content set from a box (--from)")
        box = select_boxes(inv, [a.from_box], False)[0]
        if is_frappe(box) or box["mode"] == "push":
            sys.exit(f"fleet: a content set is read from a box without a bench the hub reaches, not {label(box)}")
        roots = _content_roots(box, load_catalog())
        kv = _read_box_for_cut(box, roots)
        if not kv["_content"]:
            sys.exit(f"fleet: {label(box)} gave no content set (rc={kv['_rc']})")
        kept = [ln for ln in _lines(a.id) if not ln.startswith(("content.", "content_total."))]
        _write(a.id, kept + kv["_content"])
        print(f"  content set re-read from {box['id']}: {sum(1 for c in kv['_content'] if c.startswith('content.'))} file(s)")
    n = (patches(m)[-1][0] if patches(m) else 0) + 1
    _append(a.id, f"patch.{n}={commit} {_today()} {a.kind} {note}")
    log_action(f"edition patch {a.id} n={n} kind={a.kind} commit={commit[:12]}")
    print(f"patch {n} of {a.id}: {a.kind}{' ' + commit[:10] if commit != '-' else ''} — {note}")
    print(f"Next: the boxes on {a.id} take it at their next upgrade (fleet upgrade --all; offline boxes after fleet push)")
    return 0


def _data_listing(box: dict, catalog: dict) -> dict[str, str] | None:
    """Each data path and content root of the box's catalog rows: present (with its size) or absent."""
    paths = sorted({p for sid in box["services"] for k in ("data", "content") for p in (catalog["services"].get(sid) or {}).get(k) or []})
    paths = [p for p in paths if re.fullmatch(r"/[\w./-]+", p)]
    if not paths:
        return {}
    rc, out = run_on(box, "for p in " + " ".join(paths) + "; do if [ -e \"$p\" ]; then echo \"$p present $(du -sb \"$p\" 2>/dev/null | cut -f1)\";"
                     " else echo \"$p absent\"; fi; done", timeout=600)
    if rc != 0:
        return None                               # not read: never taken for a box whose data is all in place
    seen = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in paths:
            seen[parts[0]] = " ".join(parts[1:])
    return seen


def rehearse(a, inv):
    """The compatibility rule proved on a box of the fleet's own: from the head of the line rehearsed
    for, as its boxes run it (its newest patch included), or from no edition for the first; up,
    checked, its data in place, back, checked, and up again. A failure puts the box back where the
    rehearsal found it. The result, with the commits it started from and proved, goes into the
    manifest, and publish and promote read it."""
    m = read_edition(a.id)
    box = select_boxes(inv, [a.on], False)[0]
    if is_frappe(box) or box["mode"] == "push":
        sys.exit(f"fleet: a rehearsal runs on a box without a bench the hub reaches, not {label(box)}")
    if box["owner"] != "self":
        sys.exit(f"fleet: a rehearsal moves a box up, back and up again: on a box of the fleet's own (owner: self), never on {label(box)}")
    if not (a.now or in_window(box)):
        sys.exit(f"fleet: {label(box)} is outside its maintenance window {box.get('maintenance_window')} ({box.get('timezone')}); use --now")
    import signal
    power = {"started": False, "keep_on": "", "touched": False, "done": False}

    def _ended_by(signum, frame):                 # a terminate or a hang-up ends the rehearsal as an exit does: the VM is seen to
        for s in before:                          # a dropped session sends a second hang-up right after the first
            signal.signal(s, signal.SIG_IGN)
        raise _RehearsalStopped(f"fleet: the rehearsal was stopped by signal {signum}")
    before = {s: signal.signal(s, _ended_by) for s in (signal.SIGTERM, signal.SIGHUP) if signal.getsignal(s) != signal.SIG_IGN}
    RUN_IN_FLIGHT.pop(box["id"], None)
    try:
        _start_practice_box(box, power)
        if box.get("vm") and inv.get("auto_renew"):   # a practice box off at night is renewed while it is on
            from .lease import renew_due
            try:
                for line in renew_due(inv, [box], ahead=True):
                    print(f"   lease: {line}")
            except (Exception, SystemExit) as e:
                if isinstance(e, _RehearsalStopped):
                    raise
                print(f"   lease: not renewed ({e.__class__.__name__}: {str(e)[:120]}): fleet lease renew {box['id']} while it is on")
        return _rehearse(a, inv, m, box, power)
    finally:
        for s in before:                          # the cleanup is not cut short by a signal of its own, nor by a second Ctrl-C
            signal.signal(s, signal.SIG_IGN)
        interrupt = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            if box.get("vm"):                     # a VM this run started may be stopped; one found on is only recorded
                _stop_practice_box(box, power, may_stop=power["started"])
        finally:
            signal.signal(signal.SIGINT, interrupt)
            for s, h in before.items():
                signal.signal(s, h)


def _start_practice_box(box: dict, power: dict) -> None:
    """A practice box kept in a VM, started for its rehearsal when it is off; power["started"] says this run started it."""
    if not box.get("vm"):
        return
    from .vm import OFF_STATES, vm_host, vm_of, vm_power, vm_state, where
    state = vm_state(box)
    if state == "Running":
        return
    if state == "Suspended":                      # a run inside may be frozen: resumed and looked at by a person first
        sys.exit(f"fleet: {label(box)}'s VM {vm_of(box)} {where(box)} is suspended: a run inside it may be frozen, not ended;"
                 f" multipass start {vm_of(box)}, fleet check {box['id']}, then rehearse")
    if state not in OFF_STATES:                   # not known to be off: a box that answers is rehearsed as it stands
        if run_on(box, "true", timeout=20)[0] == 0:
            return
        if not state and vm_host(box):
            sys.exit(f"fleet: {label(box)} does not answer and its VM host {vm_host(box)} could not be asked over ssh: start {vm_of(box)}"
                     " on its host first, then rehearse")
        sys.exit(f"fleet: {label(box)}'s VM {vm_of(box)} {where(box)} is {state or 'in a state the hub cannot read'} and the box does not"
                 " answer: nothing was started")
    print(f"-- starting {label(box)} (its VM {vm_of(box)} {where(box)})")
    power["started"] = True                       # set first: a start cut short, or one that failed half way, is stopped again
    if not vm_power(box, True):
        sys.exit(f"fleet: {label(box)}'s VM {vm_of(box)} {where(box)} would not start: nothing moved")
    deadline = time.monotonic() + 180             # three minutes for it to answer over ssh
    for _ in range(60):
        if run_on(box, "true", timeout=20)[0] == 0:
            run_on(box, "timeout 120 systemctl is-system-running --wait >/dev/null 2>&1; true", timeout=150)   # its units settled
            return
        if time.monotonic() > deadline:
            break
        time.sleep(5)
    sys.exit(f"fleet: {label(box)} did not answer over ssh within 3 minutes of its VM starting: stopped again, nothing moved")


def _say(line: str) -> None:
    """A line of the cleanup, which must run whatever became of the terminal (a session that hung up)."""
    try:
        print(line, flush=True)
    except OSError:
        pass


def left_on_mark(box: dict) -> Path:
    """Where the hub records why a rehearsal left a practice box's VM on (read by the check while it runs)."""
    from .config import STATE
    return STATE / f"practice-{box['id']}.left-on"


def _stop_practice_box(box: dict, power: dict, may_stop: bool = True) -> None:
    """One rule: the VM is stopped when the rehearsal changed nothing on the box yet, or ran to its end with
    nothing still running there and nothing to hold it on; otherwise it is left on, the hub records why, and
    the check says so while it runs, so whoever looks next finds the box reachable."""
    from .vm import vm_of, vm_power, where
    stop = f"multipass stop {vm_of(box)} {where(box)}"
    why = ""
    if RUN_IN_FLIGHT.get(box["id"]):
        why = f"an edition run ({RUN_IN_FLIGHT[box['id']]}) may still be going on it"
    elif power.get("keep_on"):
        why = power["keep_on"]
    elif power.get("touched") and not power.get("done"):
        why = "the rehearsal did not finish after it began to move the box, so where the box stands is not known"
    if not why:
        if not may_stop:                          # it was on when the rehearsal began: left as found
            if power.get("done"):                 # ran to its end with nothing to hold it: an older reason no longer holds
                left_on_mark(box).unlink(missing_ok=True)
            return
        stopped = vm_power(box, False)            # first: a terminal that hung up must not keep the VM on
        if stopped:
            left_on_mark(box).unlink(missing_ok=True)
        _say(f"-- {label(box)}'s VM stopped again" if stopped else f"-- {label(box)}'s VM would not stop: {stop}")
        return
    try:                                          # recorded first: whatever cuts the rest short, the hub knows why it is on
        mark = left_on_mark(box)
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(why + "\n")
    except OSError:
        pass
    from .vm import OFF_STATES, vm_state
    state = vm_state(box)
    if state in OFF_STATES or state == "Suspended":   # it went down on its own: nothing is left running, the box is still to be looked at
        _say(f"-- {label(box)}: its VM is {state.lower()} already ({why}); start it and look at it (fleet check {box['id']})"
             " before its next rehearsal")
        return
    _say(f"-- {label(box)} left running: {why}. fleet check {box['id']} says where it stands and what it needs (its edition,"
         f" its pause, a move stopped half way); then {stop}")


def _and(held: str | None, more: str) -> str:
    """A further reason the VM stays on, kept with the ones before it."""
    return f"{held}; {more}" if held else more


def _half_way(box: dict, inv: dict, catalog: dict) -> str:
    """After an upgrade that failed: why the box must stay on (a move stopped half way on it, or it cannot be read), or ""."""
    from .checks import check_box
    from .state import write_check
    r = check_box(box, inv, catalog)
    write_check(r)
    if r.get("unreachable"):
        return "the box could not be read after its move failed"
    if r.get("edition_moving"):
        return f"a move between editions stopped half way on it, and fleet rollback {box['id']} needs it on"
    if _blocking(box, r):
        return f"after its move failed it reads {'; '.join(_blocking(box, r))}"
    return ""


def _blocking(box: dict, r: dict) -> list[str]:
    """Why a check stops a rehearsal (it reads CRIT), or nothing; a practice box's lease does not stop it (the box is
    ours, and its lease is renewed while it is on)."""
    if r.get("unreachable"):                      # off, or gone: a rehearsal reads a box that answers, whatever its VM says
        return ["the box does not answer"]
    if r.get("status") != "CRIT":
        return []
    if box.get("vm"):
        return [x["message"] for x in r.get("findings") or [] if x.get("level") == "CRIT"
                and not (x.get("code") == "lease" and re.match(r"lease (?:expired|past its grace)", x.get("message", "")))]
    return list(r.get("problems") or []) or ["CRIT"]


def _rehearse(a, inv, m: dict, box: dict, power: dict | None = None) -> int:
    from .checks import check_box
    from .state import write_check
    line = a.for_line or m.get("line", "current")
    if line not in LINES:
        sys.exit(f"fleet: --for is one of {', '.join(LINES)}")
    prev = heads(inv).get(line) or ""
    if prev == a.id:
        sys.exit(f"fleet: {a.id} is already the head of the {line} line")
    from_commit = edition_target(maybe_edition(prev)) if prev else ""
    catalog = load_catalog()
    r = check_box(box, inv, catalog)
    write_check(r)
    for _ in range(12 if power and power.get("started") else 0):    # just started: a box still booting is given two minutes
        if not _blocking(box, r):
            break
        time.sleep(10)
        r = check_box(box, inv, catalog)
        write_check(r)
    if _blocking(box, r):
        sys.exit(f"fleet: {label(box)} is CRIT before anything moved ({'; '.join(_blocking(box, r))}): mend it first")
    have, have_commit, at = r.get("iiab_edition") or "", r.get("edition_commit") or "", r.get("iiab_commit") or ""
    if r.get("edition_moving"):                   # a move under way or stopped half way: never started over, and the VM stays on
        if power is not None:
            power["keep_on"] = "a move between editions is under way or stopped half way on it"
        sys.exit(f"fleet: a move between editions is under way or stopped half way on {label(box)}: fleet check {box['id']} says"
                 " what it needs; nothing moved")
    if paused(box, r):
        sys.exit(f"fleet: {label(box)}'s editions are paused (pause {pause_named(box, r)}): fleet edition resume {box['id']} once a person has looked, then rehearse")
    word = box.get("edition_resume") if pause_of(r) else None     # resumed by name: its first moves go past that pause
    if have != prev or (prev and have_commit != from_commit):
        sys.exit(f"fleet: {label(box)} runs {have or 'no edition'}{' at ' + have_commit[:10] if have else ''}; a rehearsal of {a.id} starts from the head of"
                 f" the {line} line as its boxes run it: {prev + ' at ' + from_commit[:10] if prev else 'no edition (a box as installed)'}")
    if prev and at and at != from_commit:         # its stamp says the head, its checkout stands elsewhere: the move would start from there
        sys.exit(f"fleet: {label(box)}'s checkout stands at {at[:10]}, not at {prev}'s {from_commit[:10]}, which its stamp names (moved by hand since its"
                 f" last move): a rehearsal from there proves nothing about the boxes on {prev}. Put it back at {from_commit[:10]} first")
    if not at or at == edition_target(m):
        sys.exit(f"fleet: {label(box)}'s checkout is {'unknown' if not at else 'at ' + a.id + ' already'}: a rehearsal that moves nothing proves nothing."
                 f" Rehearse on a box at {prev or 'an older commit'} (a box installed before the cut, not the one it was cut from)")
    if line == m.get("line", "current"):
        named = (m.get("run") or "").split() + (m.get("reinstall") or "").split()
        sent = copy_for(box, a.id, prev, (m.get("run") or "").split(), (m.get("reinstall") or "").split())
    else:                                         # before a promotion: the long line's jump, with what every edition since its head names
        _, run_long, again_long, left_long = path_lists_for_long(a.id, prev)
        named = run_long + again_long
        sent = copy_for(box, a.id, prev, run_long, again_long, left_long, long_off(a.id, prev))
    named = list(dict.fromkeys(named))
    proved = rehearsed_lists(m, line, prev)       # the lists sent, as they are now: a patch during the rehearsal is not proved by it
    before = _data_listing(box, catalog)
    if before is None:
        sys.exit(f"fleet: {label(box)}'s data could not be read before the rehearsal (its data paths): nothing moved")
    record = f"{box['id']} {prev or 'none'} {from_commit or '-'} {_today()}"

    def checked(step: str) -> str | None:
        r = check_box(box, inv, catalog)
        write_check(r)
        print(f"   check after {step}: " + ("the box does not answer" if r.get("unreachable") else r["status"])
              + (f" ({'; '.join(r['problems'])})" if r["problems"] and not r.get("unreachable") else ""))
        bad = _blocking(box, r)
        if bad and power is not None and box.get("vm"):   # a box read CRIT, or not read, after a step: its VM stays on unless a step back mends it
            power["keep_on"] = f"after {step} it reads {'; '.join(bad)}"
        return f"CRIT after {step}" if bad else None

    print(f"== rehearsal of {a.id} on {label(box)}, from {prev or 'no edition'}")
    why, on_new, said = None, False, []
    print("-- preflight")
    if run_edition(box, a.id, "preflight", sent, resume=word) != "ok":
        why = "preflight failed"
    if not why:
        print("-- upgrade")
        if power is not None:
            power["touched"] = True               # from here an unfinished rehearsal leaves the VM on
        if run_edition(box, a.id, "upgrade", sent, resume=word, said=said) == "ok":
            on_new = True
        else:
            why = "upgrade failed"
            if power is not None and box.get("vm"):
                power["keep_on"] = _half_way(box, inv, catalog)
    why = why or checked("the upgrade")
    if not why:
        after = _data_listing(box, catalog)
        gone = [p for p, v in before.items() if v.startswith("present") and not (after or {}).get(p, "").startswith("present")]
        if after is None:
            why = "its data could not be read after the upgrade"
        elif gone:
            why = f"data gone after the upgrade: {', '.join(gone)}"
    if not why:
        print("-- rollback")
        if run_edition(box, None, "rollback") == "ok":
            on_new = False
            why = checked("the rollback")
        else:
            why = "rollback failed"
    if not why:
        print("-- upgrade again")
        rc, own = run_on(box, "sed -n 's/^ID=\\([0-9a-f]\\{12\\}\\)$/\\1/p' /etc/iiab/fleet-edition.hold 2>/dev/null")
        own = own.strip() if rc == 0 and re.fullmatch(r"[0-9a-f]{12}", own.strip()) else None   # the pause its own way back wrote
        if run_edition(box, a.id, "upgrade", sent, resume=own) == "ok":
            on_new = True
            why = checked("the second upgrade")
        else:
            why = "the second upgrade failed"
            if power is not None and box.get("vm"):
                power["keep_on"] = _half_way(box, inv, catalog)
    back = True
    if why and on_new:                            # the practice box is put back where the rehearsal found it, and says so
        print("-- back to where the rehearsal began")
        back = run_edition(box, None, "rollback") == "ok"
        print("   " + ("back" if back else f"NOT back: {label(box)} needs a hand (fleet rollback {box['id']})"))
        if not back and power is not None:
            power["keep_on"] = f"it is not back where the rehearsal found it, and fleet rollback {box['id']} needs it on"
        if back:                                  # read again: the way back's verdict alone does not say the box is well
            rb = check_box(box, inv, catalog)
            write_check(rb)
            print("   check after the step back: " + ("the box does not answer" if rb.get("unreachable") else rb["status"]))
            if power is not None and box.get("vm"):   # read well after the step back: what held it on is mended
                power["keep_on"] = f"after the step back it reads {'; '.join(_blocking(box, rb))}" if _blocking(box, rb) else ""
    if why and back:                              # the pause its own moves wrote is lifted: a rehearsal holds no customer's patch back
        # no pause file is no pause (rc 0); only a read that did not happen (ssh, a timeout) is a reason to keep the VM on
        rc, own = run_on(box, "if [ -e /etc/iiab/fleet-edition.hold ]; then"
                              " sed -n 's/^ID=\\([0-9a-f]\\{12\\}\\)$/\\1/p' /etc/iiab/fleet-edition.hold 2>/dev/null; fi")
        if rc != 0 and power is not None and box.get("vm"):   # not read: its own pause may stand, for a person to look at
            power["keep_on"] = _and(power.get("keep_on"), f"the rehearsal's own pause could not be read (rc={rc})")
        own = own.strip() if rc == 0 and re.fullmatch(r"[0-9a-f]{12}", own.strip()) else ""
        if own and own != (word or ""):
            run_on(box, f"[ \"$(sed -n 's/^ID=//p' /etc/iiab/fleet-edition.hold)\" = {own} ] && rm -f /etc/iiab/fleet-edition.hold")
            rc2, still = run_on(box, "sed -n 's/^ID=\\([0-9a-f]\\{12\\}\\)$/\\1/p' /etc/iiab/fleet-edition.hold 2>/dev/null")
            if rc2 == 0 and still.strip() != own:
                print(f"   the pause its own moves wrote ({own}) is lifted: the practice box is as the rehearsal found it")
            else:
                print(f"   the pause its own moves wrote ({own}) could not be lifted: fleet edition resume {box['id']}")
                if power is not None:
                    power["keep_on"] = _and(power.get("keep_on"), f"the rehearsal's own pause ({own}) is still on it, for fleet edition resume {box['id']}")
    ran = said[0].rsplit("roles run: ", 1)[-1].split() if said and "roles run: " in said[0] else []
    unrun = [r for r in named if r not in ran]    # named, and not run: the practice box does not record them
    if power is not None:
        power["done"] = True                      # it ran to its end: where the box stands is the rehearsal's own word
    _append(a.id, f"rehearsed.{line}={record} " + (f"ok {edition_target(m)} {proved} unrun={','.join(unrun) or '-'}" if not why
                                                    else "failed " + why.replace("\n", " ")[:120]))
    log_action(f"edition rehearse {a.id} on={box['id']} from={prev or 'none'} result={'ok' if not why else 'FAILED ' + why}")
    if why:
        print(f"REHEARSAL-FAILED {a.id}: {why} — not publishable (D-035: an edition that does not install over the one before is not cut)")
        return 1
    print(f"REHEARSAL-OK {a.id}: installed over {prev or 'a box as installed'}, data in place, back and up again. "
          f"Next: fleet edition {'promote' if line == 'long' and m.get('line') != 'long' else 'publish'} {a.id}")
    if unrun:
        print(f"   not run on {box['id']}, which does not record them: {', '.join(unrun)} (their change is not proved by this rehearsal)")
    return 0


def _notes(eid: str, m: dict, prev: str) -> str:
    pm = maybe_edition(prev) if prev else {}
    roles = sorted(k.split(".", 1)[1] for k in m if k.startswith("role."))
    gone = sorted(set(k.split(".", 1)[1] for k in pm if k.startswith("role.")) - set(roles))
    files = [k for k in m if k.startswith("content.")]
    gb = sum(int(v.rsplit(" ", 1)[-1]) for k, v in m.items() if k.startswith("content.") and v.rsplit(" ", 1)[-1].isdigit()) / 1024 ** 3
    changed, unread = [], False
    if pm.get("commit"):
        found = changed_roles(edition_target(pm), edition_target(m))
        changed, unread = found or [], found is None
    cut = m.get("captured", "")[:10]
    reached = [r for r in changed if not re.match(r"\d-", r)]           # a stage changed is left: a move runs none
    stages = [r for r in changed if re.match(r"\d-", r)]
    p1 = (f"{eid} is the {m.get('line')} edition of the distribution cut on {cut}, from release {m.get('base')} for {m.get('os')}, and patched"
          f" until {m.get('until')}. It was cut from a box carrying {', '.join(roles) or 'the distribution alone'}"
          + ((f"; what changed in the roles since {prev} could not be read on the hub" if unread
              else (f"; since {prev}, the change reaches the roles {', '.join(reached) or 'none'}"
                    + (f" (the stages {', '.join(stages)} changed too: a move runs none)" if stages else ""))
              if changed else f"; nothing in the roles changed since {prev}") if prev else "")
          + (f"; it no longer carries {', '.join(gone)}" if gone else "") + ".")
    p2 = ("Nothing needs doing by hand. The box checks that the move applies, moves its checkout forward and runs the roles the"
          " edition names. If a role fails, the box returns to where it started and waits until someone resumes it. Its people's data"
          " stays in place and is copied nightly."
          + (f" The roles {m['reinstall']} are installed again." if m.get("reinstall") else "")
          + (f" Its roles turn off {', '.join(m['off'].split())}, which the move leaves off." if m.get("off") else "")
          + f" The content set is {len(files)} library file(s), {gb:.1f} GB; a box makes room only for newer versions of what it holds.")
    return f"# {eid}\n\n{p1}\n\n{p2}\n"


def publish(a, inv):
    m = read_edition(a.id)
    line = m.get("line", "current")
    h = inv.setdefault("editions", {})
    prev = h.get(line) or ""
    if prev == a.id:
        print(f"{a.id} is already the head of the {line} line")
        return 0
    if _today() > dt.date.fromisoformat(m["until"]):
        sys.exit(f"fleet: {a.id} stopped being patched on {m['until']}: an edition past its end is not published")
    if prev and prev > a.id:
        sys.exit(f"fleet: the {line} line is at {prev}, newer than {a.id}")
    if prev:
        rc, _, _ = run_local(["git", "-C", IIAB_CHECKOUT, "merge-base", "--is-ancestor", commit_of(maybe_edition(prev), prev), commit_of(m, m.get("release") or "the edition")])
        if rc != 0:
            sys.exit(f"fleet: {a.id} does not carry what {prev}'s boxes run (its newest patch): they could not move forward to it."
                     f" Merge {patch_branch(prev)} into master, cut again and rehearse")
    why = proved_for(m, line, prev)
    if why:
        sys.exit(f"fleet: {a.id} is not published: {why}. fleet edition rehearse {a.id} --on <a box of our own at {prev or 'no edition'}>;"
                 " an edition that has not installed over the one before is not published (D-035)")
    if (unproved := unrun_said(rehearsal(m, line))):
        print(f"   {unproved}")
    h[line] = a.id
    save_inventory(inv)
    _set_keys(a.id, {"previous": prev or "none"})        # the edition its boxes move from: the chain a box further behind is moved along
    _append(a.id, f"published={_today()} {line}")
    notes = RELEASES / f"{a.id}.notes.md"
    notes.write_text(_notes(a.id, m, prev))
    log_action(f"edition publish {a.id} line={line} previous={prev or 'none'}")
    print(f"{a.id} is the head of the {line} line (was {prev or 'none'}); the boxes that follow it take it at their next fleet upgrade,"
          " the offline ones from their agent inside their window after fleet push")
    print(f"notes for the fork's release page: {notes}")
    print("The cut on the fork, by the person who publishes it (a release is the owner's word):")
    print(f"  git -C {IIAB_CHECKOUT} tag -s {a.id} {edition_target(m)} -m '{a.id}' && git -C {IIAB_CHECKOUT} push origin {a.id}")
    print(f"  env -C {IIAB_CHECKOUT} gh release create {a.id} --title {a.id} --notes-file {notes}")
    return 0


def promote(a, inv):
    m = read_edition(a.id)
    if m.get("line") == "long":
        sys.exit(f"fleet: {a.id} is on the long line already")
    if not m.get("published"):
        sys.exit(f"fleet: {a.id} was never published on the current line: a long edition is a current one that has run")
    ran = (_today() - dt.date.fromisoformat(m.get("captured", "")[:10])).days
    if ran < PROMOTE_AFTER_DAYS:
        sys.exit(f"fleet: {a.id} has run {ran} days; a long edition is a current one that has run a quarter ({PROMOTE_AFTER_DAYS} days) with no finding")
    h = inv.setdefault("editions", {})
    prev = h.get("long") or ""
    if prev and prev > a.id:
        sys.exit(f"fleet: the long line is at {prev}, newer than {a.id}")
    why = proved_for(m, "long", prev)
    if why:
        sys.exit(f"fleet: {a.id} is not promoted: {why}. fleet edition rehearse {a.id} --for long --on <a box of our own at {prev or 'no edition'}>:"
                 " the boxes on the long line jump from its head to this edition, and that jump is proved first")
    if (unproved := unrun_said(rehearsal(m, "long"))):
        print(f"   {unproved}")
    if prev:
        rc, _, _ = run_local(["git", "-C", IIAB_CHECKOUT, "merge-base", "--is-ancestor", commit_of(maybe_edition(prev), prev), commit_of(m, m.get("release") or "the edition")])
        if rc != 0:
            sys.exit(f"fleet: {a.id} does not carry what the long line's boxes run ({prev}, its newest patch): merge {patch_branch(prev)} into master first")
    # the long line's boxes jump from its head over every current edition published since: what each named runs
    _, run_long, again_long, left_long = path_lists_for_long(a.id, prev)       # the jump the long rehearsal proved
    until = end_of_month(_today(), LONG_MONTHS).isoformat()
    _set_keys(a.id, {"line": "long", "until": until, "promoted": _today().isoformat(), "previous.long": prev or "none",
                     "run.long": " ".join(run_long), "reinstall.long": " ".join(again_long), "left.long": " ".join(sorted(set(left_long))),
                     "off.long": " ".join(long_off(a.id, prev))})
    h["long"] = a.id
    save_inventory(inv)
    log_action(f"edition promote {a.id} until={until}")
    print(f"{a.id} is the head of the long line, patched until {until}; the boxes that follow the long line take it at their next upgrade")
    return 0


def follow(a, inv):
    box = select_boxes(inv, [a.id], False)[0]
    if is_frappe(box):
        sys.exit(f"fleet: {label(box)} carries a bench: it takes the shops' release, not an edition")
    if a.line not in LINES:
        sys.exit(f"fleet: a box follows one of {', '.join(LINES)}")
    box["edition_line"] = a.line
    save_inventory(inv)
    log_action(f"edition follow {box['id']} line={a.line}")
    print(f"{label(box)} follows the {a.line} line ({heads(inv).get(a.line) or 'no edition published on it yet'})")
    return 0


def _check_again(box: dict, inv: dict) -> None:
    """The box read again after a resume: the planner and the check see the pause the word names."""
    from .checks import check_box
    from .state import write_check
    try:
        write_check(check_box(box, inv, load_catalog()))
    except Exception as e:                        # the word is kept all the same; the next check reads the box
        print(f"   (the box could not be read again now: {e.__class__.__name__}; its next check will)")


HUB_PAUSE_WHY = "paused from the hub"


def pause(a, inv):
    """`fleet edition pause ID`: a box without a bench takes no edition until `fleet edition resume`
    lifts this pause. The hub keeps it (`edition_pause`), so nothing done on the box lifts it; on a box
    the hub reaches it is also written on the box, under the release lock (a move under way would end
    by removing it), and an offline box's agent writes it when the fleet site carries it."""
    import os
    import shlex
    box = select_boxes(inv, [a.id], False)[0]
    if is_frappe(box):
        sys.exit(f"fleet: {label(box)} carries a bench: it takes the shops' release, not an edition (fleet freeze holds a shop back)")
    pid = os.urandom(6).hex()
    if hub_pause(box):
        print(f"{label(box)} is paused from the hub already (pause {hub_pause(box)}): fleet edition resume {box['id']} lifts it")
        return 0
    resumed = str(box.get("edition_resume") or "")
    resumed = resumed if re.fullmatch(r"[0-9a-f]{12}", resumed) else "-"
    if box["mode"] != "push":
        # a pause that stands and is not resumed is said; one a person resumed already (its move would lift it) is replaced
        inner = (f"h=/etc/iiab/fleet-edition.hold; if [ -e $h ] && [ \"$(sed -n 's/^ID=//p' $h | head -n 1)\" != '{resumed}' ]; then"
                 " echo \"already=$(sed -n 's/^ID=//p' $h | head -n 1)\"; "
                 f"else printf 'ID=%s\\nSINCE=%s\\nWHY=%s\\n' {pid} \"$(date -u +%FT%TZ)\" '{HUB_PAUSE_WHY}' > $h.new && mv -f $h.new $h && echo written=yes; fi")
        rc, out = run_on(box, f"flock -n -E 75 /run/lock/bench-release.lock /bin/sh -c {shlex.quote(inner)}; rc=$?; [ $rc -ne 75 ] || echo locked=yes; exit $rc")
        if "locked=yes" in (out or ""):
            sys.exit(f"fleet: a move or an upgrade is running on {label(box)}: nothing was changed; pause it once it ends")
        found = re.search(r"already=(\S*)", out or "")
        if rc == 0 and found:                     # a pause of the box's own stands: the hub's is kept on the hub, and holds once that one is lifted
            box["edition_pause"] = pid
            save_inventory(inv)
            log_action(f"edition pause {box['id']} pause={pid} (behind the box's own {found.group(1) or 'pause without an ID'})")
            from .site import push
            push(inv, quiet=True)
            print(f"{label(box)} holds a pause of its own ({found.group(1) or 'without an ID'}); the hub's pause ({pid}) is kept on the hub and"
                  f" holds the box once that one is lifted, until fleet edition resume {box['id']} lifts it too")
            return 0
        if rc != 0 or "written=yes" not in (out or ""):
            sys.exit(f"fleet: {label(box)}'s pause could not be written (rc={rc}): {(out or '')[-200:]}")
        if resumed != "-":                        # the word for the pause it replaced names no pause now
            box.pop("edition_resume", None)
        box["edition_pause"] = pid                # kept on the hub: a pause written over it on the box, or lifted there, does not lift it
        save_inventory(inv)
        _check_again(box, inv)
        log_action(f"edition pause {box['id']} pause={pid}")
        from .site import push
        push(inv, quiet=True)                     # the fleet site carries it too, for the day the box goes offline
        print(f"{label(box)} paused (pause {pid}): it takes no edition until fleet edition resume {box['id']} lifts it")
        return 0
    box["edition_pause"] = pid
    save_inventory(inv)
    log_action(f"edition pause {box['id']} pause={pid}")
    from .site import push
    if push(inv, quiet=True) != 0:
        sys.exit(f"fleet: the fleet site could not be told; fleet push carries the pause to {label(box)} when it can")
    print(f"{label(box)}: the hub moves it no further, and the fleet site carries the pause ({pid}) to its agent, which writes it on the box"
          f" at its next run and takes no edition until fleet edition resume {box['id']} names it (an agent deployed before fleet edition pause"
          f" came does not read it); fleet check says once the box holds it")
    return 0


def resume(a, inv):
    """`fleet edition resume ID`: the pause a way back (or a failed move) left on a box without a bench,
    resumed by its own ID, so a word given for one pause never lifts a later one. On a box the hub
    reaches, the pause is read on the box and its next move carries the ID (RESUME=), which removes the
    pause when it ends; an offline box's agent is told through the fleet site, from its newest report."""
    box = select_boxes(inv, [a.id], False)[0]
    if is_frappe(box):
        sys.exit(f"fleet: {label(box)} carries a bench: it takes the shops' release, not an edition")
    from .state import latest_check
    from .site import latest_report, push
    hp = hub_pause(box)
    if hp:                                        # the hub's own pause first; a resume given for the box's own pause is kept
        if box["mode"] != "push":                 # removed on the box when it holds it (a pause written over it there is the box's own)
            rc, out = run_on(box, f"[ \"$(sed -n 's/^ID=//p' /etc/iiab/fleet-edition.hold 2>/dev/null)\" = {hp} ] && rm -f /etc/iiab/fleet-edition.hold; true")
            if rc != 0:
                sys.exit(f"fleet: {label(box)} could not be reached to lift the hub's pause there (rc={rc}): nothing was changed")
        box.pop("edition_pause")
        save_inventory(inv)
        log_action(f"edition resume {box['id']} pause={hp} (the hub's)")
        if push(inv, quiet=True) != 0 and box["mode"] == "push":
            sys.exit(f"fleet: the fleet site could not be told; fleet push carries the word to {label(box)} when it can")
        if box["mode"] != "push":
            _check_again(box, inv)
        print(f"{label(box)}'s pause from the hub ({hp}) is lifted" + (" at its agent's next run" if box["mode"] == "push" else "")
              + f"; a pause the box holds of its own (a way back's) is lifted by its own ID: fleet edition resume {box['id']} again once a person has looked")
        return 0
    if box["mode"] != "push":                     # read on the box now: the pause a person looks at is the one named
        rc, out = run_on(box, "if [ -e /etc/iiab/fleet-edition.hold ]; then id=$(sed -n 's/^ID=\\([0-9a-f]\\{12\\}\\)$/\\1/p' /etc/iiab/fleet-edition.hold);"
                              " echo \"pause=${id:-held}\"; else echo pause=; fi")
        found = re.search(r"pause=(\S*)", out or "") if rc == 0 else None
        if found is None:
            sys.exit(f"fleet: {label(box)}'s pause could not be read: {(out or '')[-200:]}")
        pause = found.group(1)
        if not pause:
            sys.exit(f"fleet: {label(box)} has no pause")
        if pause == "held":
            sys.exit(f"fleet: {label(box)} has a pause without an ID, which no word from the hub can name: fleet-agent resume on the box lifts it")
        if not re.fullmatch(r"[0-9a-f]{12}", pause):
            sys.exit(f"fleet: {label(box)} reports a pause that is not one ({pause[:20]!r})")
        box["edition_resume"] = pause             # carried by its next move (RESUME=), which removes the pause when it ends
        save_inventory(inv)
        _check_again(box, inv)
        log_action(f"edition resume {box['id']} pause={pause}")
        print(f"{label(box)} resumed (pause {pause}): fleet upgrade {box['id']} moves it past that pause")
        return 0
    rep = latest_report(box)                      # the box's own newest report first: a later pause has a new ID
    raw = (rep or {}).get("raw") if isinstance(rep, dict) and not rep.get("error") and rep.get("raw") else (latest_check(box["id"]) or {})
    pause = str((raw or {}).get("edition_hold") or "")
    if not pause:
        sys.exit(f"fleet: {label(box)} reports no pause in its last report (fleet check {box['id']} once it has reported again)")
    if pause == "held":
        sys.exit(f"fleet: {label(box)} has a pause without an ID, which no word from the hub can name: fleet-agent resume on the box lifts it")
    if not re.fullmatch(r"[0-9a-f]{12}", pause):
        sys.exit(f"fleet: {label(box)} reports a pause that is not one ({pause[:20]!r})")
    box["edition_resume"] = pause
    save_inventory(inv)
    _check_again(box, inv)
    log_action(f"edition resume {box['id']} pause={pause}")
    if push(inv, quiet=True) != 0:
        sys.exit(f"fleet: the fleet site could not be told; fleet push carries the word to {label(box)} when it can")
    print(f"{label(box)} resumes at its agent's next run, inside its window (pause {pause}, carried by the fleet site)")
    return 0


def rollback_edition(a, inv, box: dict) -> int:
    """`fleet rollback` for a box without a bench: its checkout returned to where its last move
    started and the roles that move ran run again, one move at a time. Its data is not restored."""
    from .checks import check_box
    from .site import push
    from .state import write_check
    if a.release:
        sys.exit("fleet: a box without a bench goes back one move at a time (fleet rollback, again for the one before), never to a release by name")
    if a.dry_run or a.confirm or a.same_code or a.old_backup:
        sys.exit("fleet: --dry-run, --confirm, --same-code and --old-backup belong to a bench's rollback; a box without a bench returns its code"
                 " alone (its people's data stays, and fleet-agent backup keeps a copy of it)")
    if box["mode"] == "push":
        sys.exit("fleet: an offline box rolls back on site: MODE=rollback bash /root/edition-run.sh")
    if not (a.now or in_window(box)):
        sys.exit(f"fleet: {label(box)} is outside its maintenance window {box.get('maintenance_window')} ({box.get('timezone')}); use --now")
    if not a.now and (why := frozen(box)):
        sys.exit(f"fleet: {label(box)} is {why}; use --now")
    print(f"== {label(box)} {box['host']}: back from its last move (code only; its data stays)")
    ok = run_edition(box, None, "rollback") == "ok"
    log_action(f"rollback {box['id']} edition=last-move result={'ok' if ok else 'FAILED'}")
    if ok:
        r = check_box(box, inv, load_catalog())
        write_check(r)
        print(f"   post-rollback check {r['status']}: " + ("; ".join(x["message"] for x in r["findings"] if x["level"] != "INFO") or "clean"))
        push(inv, quiet=True)
    return 0 if ok else 1


def pause_of(raw: dict) -> str:
    """The pause a box reports (its ID; "held" for one without), or ""."""
    p = str(raw.get("edition_hold") or "")
    return p if re.fullmatch(r"[0-9a-f]{12}|held", p) else ("held" if p else "")


def hub_pause(box: dict) -> str:
    """The pause the hub put on the box (fleet edition pause, kept in the inventory for an offline box), or ""."""
    p = str(box.get("edition_pause") or "")
    return p if re.fullmatch(r"[0-9a-f]{12}", p) else ""


def pause_named(box: dict, raw: dict) -> str:
    """The pause that holds the box: its own (reported), unless resumed by name; else the hub's (kept on
    the hub until fleet edition resume lifts it); else ""."""
    p = pause_of(raw)
    if p and (p == "held" or box.get("edition_resume") != p):
        return p
    return hub_pause(box)


def paused(box: dict, raw: dict) -> bool:
    """Paused, and not resumed by name since: a resume names the pause's own ID. The hub's own pause holds
    the box whether or not its agent wrote it on the box yet, reached by the hub or not."""
    return bool(pause_named(box, raw))


def own_patch(box: dict, raw: dict, eid: str) -> str | None:
    """The box's own edition, when it runs one newer than `eid` (its line's head) and has not taken that
    edition's newest patch: a security patch reaches it whatever its line (D-009)."""
    have, commit = str(raw.get("iiab_edition") or ""), str(raw.get("edition_commit") or "")
    m = maybe_edition(have) if is_edition_id(have) and have > (eid or "") else {}
    if not (m and m.get("published") and re.fullmatch(r"[0-9a-f]{40}", commit)):
        return None
    return have if edition_target(m) != commit else None


def edition_commits() -> set[str]:
    """Every commit an edition was cut at or patched to: where a box on no edition can take one."""
    out = set()
    for p in RELEASES.glob("edition-*.manifest"):
        m = maybe_edition(p.stem)
        if m:
            out |= {m.get("commit") or ""} | {c for _, c, *_ in patches(m)}
    return {c for c in out if re.fullmatch(r"[0-9a-f]{40}", c)}


STALE_FIX = "if it was installed again over a kept /etc/iiab, remove /etc/iiab/fleet-edition, /etc/iiab/fleet-edition.history and /etc/iiab/fleet-edition.hold on the box: it then takes editions as a box on no edition"


def stale_stamp(raw: dict) -> bool:
    """The stamp's commit and the checkout's differ while no move is under way: the checkout was moved by
    hand since its last move (kept by hand further on master, which the next edition moves from; or a box
    installed again over a kept /etc/iiab, whose stamp then no longer says where it stands)."""
    stamped, here = raw.get("edition_commit") or "", raw.get("iiab_commit") or ""
    return (not raw.get("edition_moving") and bool(raw.get("iiab_edition")) and re.fullmatch(r"[0-9a-f]{40}", stamped) is not None
            and re.fullmatch(r"[0-9a-f]{40}", here) is not None and stamped != here)


def hardening_advice(box: dict, raw: dict) -> str:
    """What writes the hardening line on a box that applied the role before it recorded itself: running the role once,
    from a commit whose hardening writes the line; a box on no edition, or at an older commit, takes an edition first
    (a role run moves a box on master to master's head, past the edition)."""
    run = "on the box, ./runrole hardening in /opt/iiab/iiab" if box["mode"] == "push" else f"fleet runrole {box['id']} hardening"
    if stale_stamp(raw):                          # its checkout moved by hand: an agent sees its stamp, not where it stands
        move = "its checkout put back where its stamp says, or installed again at the edition's tag"
    elif box["mode"] == "push":
        at_tag = not raw.get("iiab_edition") and str(raw.get("iiab_commit") or "") in edition_commits()
        move = ("its agent moves it" if raw.get("iiab_edition") or at_tag else
                "installed again at an edition's tag, as its agent takes editions only there")
    else:
        move = f"fleet upgrade {box['id']}, or installed again at the edition's tag if it is past it"
    at = str(raw.get("iiab_commit") or "")
    said = "hardening is applied but its state file does not record it, so an edition's hardening fix skips this box: "
    readable = re.fullmatch(r"[0-9a-f]{40}", at) is not None and run_local(["git", "-C", IIAB_CHECKOUT, "cat-file", "-e", f"{at}^{{commit}}"])[0] == 0
    if raw.get("iiab_edition") and not stale_stamp(raw) and readable \
            and run_local(["git", "-C", IIAB_CHECKOUT, "cat-file", "-e", f"{at}:roles/hardening/tasks"])[0] == 0 \
            and not writes_no_installed_line("hardening", at):
        return said + f"{run}, once"
    return said + f"once it stands on an edition whose hardening writes the line ({move}), {run}, once"


def judge_edition(box: dict, raw: dict, inv: dict, today: dt.date, f) -> None:
    """The check's reading of a box without a bench: the edition it runs (its stamp, read by the
    probe), whether that edition is still patched (the hub's manifest first: a promotion moves the
    end), and whether the box is behind the line it follows."""
    if is_frappe(box) or raw.get("unreachable") or "iiab_edition" not in raw:
        return
    line = line_of(box)
    head = heads(inv).get(line) or ""
    have, commit = raw.get("iiab_edition") or "", raw.get("edition_commit") or ""
    if raw.get("edition_moving") == "running":
        f("INFO", "edition", "a move between editions is under way on the box")
        return
    if raw.get("edition_moving"):
        how = "on the box, MODE=rollback bash /root/edition-run.sh" if box["mode"] == "push" else f"fleet rollback {box['id']}"
        f("WARN", "edition", f"a move between editions stopped half way on the box: {how} finishes it, back to where it started")
        return
    if raw.get("hardening") == "unrecorded":      # applied before the role recorded itself: an edition's hardening fix skips the box
        f("WARN", "edition", hardening_advice(box, raw))
    if stale_stamp(raw):                          # said, and the reading goes on: the next edition moves the box from where it stands
        f("INFO", "edition", f"its checkout ({raw['iiab_commit'][:7]}) has moved by hand since its last move ({have} at {raw['edition_commit'][:7]}):"
                             f" the next edition moves it from there, or finds it past; {STALE_FIX}")
    hp, own = hub_pause(box), pause_of(raw)
    if hp:
        if own == hp:
            f("WARN", "edition", f"its editions are paused from the hub (pause {hp}), on {have or 'no edition'}: fleet edition resume {box['id']} lifts it")
        elif box["mode"] == "push" and own and (own == "held" or box.get("edition_resume") != own):
            f("WARN", "edition", f"the hub paused it (pause {hp}); its own pause ({own}) stands first, and its agent writes the hub's once that one is lifted")
        elif box["mode"] == "push":
            f("WARN", "edition", f"the hub paused it (pause {hp}) and its last report does not hold that pause yet: its agent writes it at its next run"
                                 " (an agent deployed before fleet edition pause came does not, and still takes its line's editions: fleet deploy-agent"
                                 f" once the hub reaches it); fleet edition resume {box['id']} lifts it")
        else:
            f("WARN", "edition", f"its editions are paused from the hub (pause {hp}, kept on the hub): the hub moves it no further until fleet edition"
                                 f" resume {box['id']}")
        if not own or own == hp or box.get("edition_resume") == own:   # the end of patching is still said; the box's own pause below
            m = maybe_edition(have) if have else {}
            until = m.get("until") or raw.get("edition_until") or ""
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", until) and today > dt.date.fromisoformat(until):
                f("WARN", "edition", f"edition {have} stopped being patched on {until}")
            return
    p = pause_of(raw)
    if p:
        if p == "held":
            how = "a pause without an ID: fleet-agent resume on the box lifts it"
        elif box.get("edition_resume") == p:
            how = None
        elif not have and str(raw.get("iiab_commit") or "") not in edition_commits():
            how = (f"fleet edition resume {box['id']} lifts it; it stands on no edition, at a commit no edition carries, so it then takes one from the"
                   " hub when the hub reaches it (fleet upgrade), or once installed again at an edition's tag")
        else:
            how = f"fleet edition resume {box['id']} lifts it, once a person has looked" + ("" if box["mode"] == "push" else f", then fleet upgrade {box['id']}")
        if how:
            f("WARN", "edition", f"its editions are paused (pause {p}), on {have or 'no edition'}: {how}"
                                 + (f" (the hub's pause {hp} stands too: the first resume lifts the hub's, the next this one)" if hp else ""))
        else:
            f("INFO", "edition", f"its pause ({p}) is resumed: " + ("its agent moves it at its next run, inside its window" if box["mode"] == "push" else f"fleet upgrade {box['id']}"))
        m = maybe_edition(have) if have else {}
        until = m.get("until") or raw.get("edition_until") or ""
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", until) and today > dt.date.fromisoformat(until):
            f("WARN", "edition", f"edition {have} stopped being patched on {until}")
        return
    move = "its agent moves it, an edition at a time, inside its window" if box["mode"] == "push" else f"fleet upgrade {box['id']}"
    if not have:
        if head:
            f("INFO", "edition", "on no edition (its checkout is kept by hand, or as installed); " + (
                "its agent takes an edition only when the box stands at that edition's tag or one of its patches" if box["mode"] == "push" else
                f"fleet upgrade {box['id']} moves it to {head} unless its checkout is past it (then it is installed again at the edition's tag)"))
        return
    m = maybe_edition(have)
    until = m.get("until") or raw.get("edition_until") or ""
    try:
        end = dt.date.fromisoformat(until)
    except ValueError:
        end = None
    if end and today > end:                       # said first, wherever the box stands against its line
        f("WARN", "edition", f"edition {have} stopped being patched on {until}: " + (f"{move} to {head}" if head and head > have else
                                                                                    "follow the current line, or wait for a newer edition"))
        return
    if not head or have > head:
        where = f"newer than the head of its {line} line ({head})" if head else f"on the {line} line, where nothing is published yet"
        if own_patch(box, raw, head):
            f("WARN", "edition", f"runs {have}, {where}, without its own edition's newest patch: {move}")
        elif head:
            f("INFO", "edition", f"runs {have}, {where}: it stays there until that line reaches it")
        return
    hm = maybe_edition(head) if head else {}
    if head and have != head and head > have:
        f("WARN", "edition", f"behind its line: runs {have}, the {line} line is at {head}: {move}")
    elif head and have == head and hm and commit and commit != edition_target(hm):
        n = len([p for p in patches(hm) if re.fullmatch(r"[0-9a-f]{40}", p[1])])
        f("WARN", "edition", f"{have} without its newest patch ({n} on the line): {move}")


def digest_lines(inv: dict, checks: dict[str, dict], today: dt.date) -> list[str]:
    """The digest's editions: the heads of the two lines, and the boxes on an edition whose patches
    stop within four months (named while there is time to move them)."""
    h = heads(inv)
    boxes = [b for b in inv["boxes"] if not is_frappe(b)]
    if not h and not any((checks.get(b["id"]) or {}).get("iiab_edition") for b in boxes):
        return []
    def said(eid: str) -> str:
        m = maybe_edition(eid)
        return f"{eid} (patched to {m['until']})" if m.get("until") else eid
    lines = [f"Editions: current {said(h['current']) if h.get('current') else 'none'}, long {said(h['long']) if h.get('long') else 'none'}"]
    ending: dict[str, list[str]] = {}
    for b in boxes:
        c = checks.get(b["id"]) or {}
        eid = c.get("iiab_edition") or ""
        until = maybe_edition(eid).get("until") or c.get("edition_until") or ""
        try:
            end = dt.date.fromisoformat(until)
        except ValueError:
            continue
        if end < today:
            ending.setdefault(f"{eid}, which stopped being patched on {end:%d %B %Y}", []).append(b["id"])
        elif end <= today + dt.timedelta(days=120):
            ending.setdefault(f"{eid}, which stops being patched on {end:%d %B %Y}", []).append(b["id"])
    for what, ids in sorted(ending.items()):
        lines.append(f"    · {len(ids)} box{'es' if len(ids) > 1 else ''} on {what}: {', '.join(sorted(ids))}")
    return lines
