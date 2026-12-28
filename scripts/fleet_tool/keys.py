"""Root's ssh keys on each box, compared with a list in the inventory.

`root_keys:` at the top of the inventory lists the public keys expected in root's
authorized_keys on every box, each with a name; a box may list more under its own entry. An
entry whose line begins with `restrict,command="…"` is a key that may run that one command.

The hub's own key is the entry marked `hub: true`. While no entry carries that mark, every
`id_*.pub` in root's folder on the hub is taken for the hub's own, as before the mark existed.

`root_keys_leaving:` names keys on their way out, each with the boxes that may still hold it.
Such a key is known there and nowhere else, and is never put on a box.

The check compares fingerprints and what each key may run: a key that is not on the list is
CRIT, so is one that may do more than listed, and a listed key that is absent is WARN. With no
list in the inventory nothing is compared.

`apply` adds listed keys that are missing. No command here removes a key from a box."""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import os
import re
import shlex
import sys
from pathlib import Path

from .config import is_frappe, label, log_action, require_targets, save_inventory, select_boxes
from .transport import run_afresh as run_on       # who gets in is asked at the door each time

HUB_PUBKEYS = Path(os.environ.get("FLEET_HUB_PUBKEYS", "/root/.ssh"))
HUB_OWN = "the hub's own"
LEAVING = "root_keys_leaving"
BOX_KEYS = "/root/.ssh/authorized_keys"
# The one command a key can be limited to, with what it hands over by the kind of box it is on.
GIVE = "/usr/local/sbin/fleet-backup-give"
_TYPE = re.compile(r"ssh-(rsa|ed25519|dss)|ecdsa-sha2-\S+|sk-\S+@openssh\.com")
_LIMIT = re.compile(r'restrict,command="[^"\\]+"')


def whole(blob: bytes, kind: str) -> bool:
    """Whether a decoded key is complete: its fields fill it to the last byte, and the first one repeats its type."""
    i, first = 0, None
    while i < len(blob):
        n = int.from_bytes(blob[i:i + 4], "big")
        first = blob[i + 4:i + 4 + n] if first is None else first
        i += 4 + n
    return i == len(blob) and first == kind.encode()


def split_line(line: str) -> tuple[str, str, str] | None:
    """(options, fingerprint, comment) of one line of authorized_keys; None when it holds no key.
    The options end at the first space outside quotes, as sshd reads them."""
    rest, options = str(line or "").strip(), ""
    if not rest or rest.startswith("#"):
        return None
    if not _TYPE.fullmatch(rest.split()[0]):
        quoted, i = False, 0
        while i < len(rest) and (quoted or rest[i] not in " \t"):
            if rest[i] == "\\" and rest[i + 1:i + 2] == '"':
                i += 1
            elif rest[i] == '"':
                quoted = not quoted
            i += 1
        options, rest = rest[:i], rest[i:].strip()
    parts = rest.split(None, 2)
    if len(parts) < 2 or not _TYPE.fullmatch(parts[0]):
        return None
    try:
        blob = base64.b64decode(parts[1], validate=True)
    except (ValueError, binascii.Error):
        return None
    if not whole(blob, parts[0]):
        return None
    fp = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return options, fp, parts[2].strip() if len(parts) > 2 else ""


def fingerprint(line: str) -> str | None:
    """The SHA256 fingerprint of an OpenSSH public key line, as `ssh-keygen -l` prints it; None
    when the line is not one. A line from authorized_keys may begin with options."""
    found = split_line(line)
    return found[1] if found else None


def limit_mark(options: str) -> str:
    """What the probe says of a line's options: nothing for a key that may do everything."""
    return hashlib.sha256(options.encode()).hexdigest()[:16] if options else ""


def short(fp: str) -> str:
    return fp[:19] + "…"


def hub_files() -> dict[str, str]:
    """Fingerprint to file name, for each public key in root's folder on the hub."""
    out = {}
    for f in sorted(HUB_PUBKEYS.glob("id_*.pub")):
        try:
            fp = fingerprint(f.read_text())
        except OSError:
            fp = None
        if fp:
            out[fp] = f.name
    return out


def hub_named(inv: dict) -> bool:
    """Whether the list says which key is the hub's."""
    return any(isinstance(e, dict) and e.get("hub") is True for e in inv.get("root_keys") or [])


def hub_ready(inv: dict) -> bool:
    """Whether the hub signs in with the key the list names as its own: that key lies in root's folder."""
    return any(e["hub"] and e["fp"] in hub_files() for e in entries(inv))


def hub_own(inv: dict | None = None) -> dict[str, str]:
    """The keys taken for the hub's own without being listed: none once the list names the hub's key."""
    return {} if hub_named(inv or {}) else {fp: HUB_OWN for fp in hub_files()}


def same_machine(inv: dict, box: dict | None) -> list[dict]:
    """The box's record, and any other record of the same machine: they share one authorized_keys."""
    if not box:
        return []
    others = [b for b in inv.get("boxes") or [] if b.get("id") != box.get("id")
              and ((b.get("local") and box.get("local")) or (b.get("host") and b.get("host") == box.get("host")))]
    return [box, *others]


def entries(inv: dict, box: dict | None = None) -> list[dict]:
    """The list's entries that apply to a box (or the fleet-wide ones), each with its fingerprint."""
    out = []
    places = [("the inventory", inv.get("root_keys"))] + [(f"box {b.get('id')}", b.get("root_keys")) for b in same_machine(inv, box)]
    for where, rows in places:
        for e in rows or []:
            found = split_line(e.get("key") if isinstance(e, dict) else "")
            if not found or not str(e.get("name") or "").strip():
                sys.exit(f"fleet: root_keys in {where}: every entry is a name and one OpenSSH public key line (name: ..., key: ssh-... AAAA...)")
            if found[0] and not _LIMIT.fullmatch(found[0]):
                sys.exit(f"fleet: root_keys in {where}: {e['name']!r} begins with options other than restrict,command=\"…\"")
            row = {"name": str(e["name"]).strip(), "key": str(e["key"]).strip(), "fp": found[1], "only": found[0], "hub": e.get("hub") is True}
            if not any(r["fp"] == row["fp"] and r["only"] == row["only"] for r in out):
                out.append(row)
    return out


def leaving(inv: dict, box: dict | None = None) -> dict[str, str]:
    """Fingerprint to name, for the keys on their way out that this box may still hold."""
    ids = {b.get("id") for b in same_machine(inv, box)}
    out = {}
    for e in inv.get(LEAVING) or []:
        fp = fingerprint(e.get("key") if isinstance(e, dict) else "")
        if not fp or not str(e.get("name") or "").strip() or not isinstance(e.get("boxes"), list):
            sys.exit(f"fleet: {LEAVING} in the inventory: every entry is a name, a key line and the boxes that may still hold it")
        if box is None or ids & set(e["boxes"]):
            out[fp] = str(e["name"]).strip()
    return out


def known(inv: dict, box: dict | None = None) -> dict[str, str]:
    """Fingerprint to name, for every key that may be on this box; empty when no list is kept."""
    mine = {e["fp"]: e["name"] for e in entries(inv, box)}
    return {**hub_own(inv), **leaving(inv, box), **mine} if mine else {}


def read_fps(text) -> set[str] | None:
    """The probe's comma-separated values; None when it did not report them."""
    have = str(text or "?")
    return None if have == "?" else set() if have == "none" else {x for x in have.split(",") if x}


def name_it(file: str) -> str:
    return f"leave it on the boxes, and if it is this hub's own: fleet keys trust \"the hub\" {HUB_PUBKEYS / file} --hub"


def judge(box: dict, raw: dict, inv: dict, f) -> None:
    """The check's findings about root keys, from what the probe reported."""
    try:
        ok, want = known(inv, box), {e["fp"]: e for e in entries(inv, box)}
    except SystemExit as e:                         # a list nobody can read must not stop the nightly check: it is a finding
        f("WARN", "rootkey-list", str(e).removeprefix("fleet: "))
        return
    fps = read_fps(raw.get("root_keys"))
    if not ok or fps is None:                       # no list kept, or a probe that does not report keys yet
        return
    unknown, own = sorted(fps - set(ok)), hub_files()
    if ours := [fp for fp in unknown if fp in own]:            # never "take it off": it may be what lets the hub in
        unknown = [fp for fp in unknown if fp not in own]
        f("CRIT", "rootkey-hub", f"this hub signs in with a key that the fleet's list does not name ({', '.join(own[fp] for fp in ours)}); {name_it(own[ours[0]])}")
    missing = sorted({name for fp, name in ok.items() if fp not in fps and fp in want})
    if unknown:
        n = len(unknown)
        f("CRIT", "rootkey", f"{n} root key{'s' if n > 1 else ''} not on the fleet's list ({', '.join(short(u) for u in unknown)}); fleet keys status {box['id']}")
    if missing:
        f("WARN", "rootkey-missing", f"on the fleet's list and not on this box: {', '.join(missing)}; fleet keys apply {box['id']}")
    lines = read_fps(raw.get("root_key_lines"))     # one FINGERPRINT=MARK for each line, the mark empty for a key that may do everything
    if lines is None:
        return
    wide, narrow = [], []
    for fp, e in want.items():
        marks = {ln.partition("=")[2] for ln in lines if ln.partition("=")[0] == fp}
        if marks and marks != {limit_mark(e["only"])}:
            (wide if e["only"] else narrow).append(e["name"])
    if wide:
        f("CRIT", "rootkey-wide", f"may run more here than the one command listed: {', '.join(sorted(wide))}; fleet keys status {box['id']}")
    if narrow:
        f("WARN", "rootkey-narrow", f"may not run everything here, though the list says so: {', '.join(sorted(narrow))}; fleet keys status {box['id']}")


def held(box: dict, raw: dict, inv: dict) -> list[str] | None:
    """The names of the owner's listed keys present on this box, in the list's order: neither the
    hub's nor a key limited to one command. None when that is not known: no list is kept, the
    list cannot be read, or the probe does not report keys."""
    try:
        want = entries(inv, box)
    except SystemExit:
        return None
    fps = read_fps(raw.get("root_keys"))
    if not want or fps is None:
        return None
    limited = {fp for fp, _, mark in (ln.partition("=") for ln in read_fps(raw.get("root_key_lines")) or ()) if mark}      # a line with options counts, whatever another line says: sshd takes the first
    return [e["name"] for e in want if e["fp"] in fps and not e["hub"] and not e["only"] and e["fp"] not in limited]


def read_box(box: dict) -> tuple[list[tuple[str, str, str]] | None, str]:
    """(options, fingerprint, comment) for every key that lets root in on a box, or None and why it was not read.
    ssh reads both files, the second under an older name; a carriage return ends no line for it."""
    _, out = run_on(box, f"for f in {BOX_KEYS} {BOX_KEYS}2; do cat $f 2>/dev/null | tr '\\r' ' '; echo; done; echo KEYS-READ", timeout=30)
    if "KEYS-READ" not in out:
        last = (out.strip().splitlines() or ["nothing was said"])[-1][-120:]
        return None, f"{'refused the hub' if 'Permission denied' in out else 'did not answer'} ({last})"
    return [found for found in (split_line(ln) for ln in out.split("\n")) if found], ""


def read_key_file(path: str) -> tuple[str, str, str]:
    """(key line, fingerprint, options) of a file holding exactly one public key, which may begin with the one command it may run."""
    try:
        lines = [ln.strip() for ln in Path(path).read_text().splitlines() if ln.strip() and not ln.strip().startswith("#")]
    except (OSError, UnicodeDecodeError) as e:
        sys.exit(f"fleet: the key file cannot be read ({e.__class__.__name__})")
    found = split_line(lines[0]) if len(lines) == 1 else None
    if not found:
        sys.exit("fleet: expected one OpenSSH public key line in the file (the .pub half, never the private key)")
    if found[0] and not _LIMIT.fullmatch(found[0]):
        sys.exit("fleet: a key is listed with no options, or with restrict,command=\"…\" and nothing else")
    return lines[0], found[1], found[0]


def give_line(box: dict) -> str:
    """The options of the backup job's key on a box: the one command that hands over its night's backup."""
    kind = "hub" if box.get("role") == "hub" else "shop" if is_frappe(box) else "box"
    return f'restrict,command="{GIVE} {kind}"'


def put(box: dict, e: dict, stamp: str) -> tuple[bool, str]:
    """Add one key line to a box, and read the file again: every key that was there still is, and the
    new one is there too. The line before it gets its end first when it lacks one, or both would be lost.
    The file as the run found it is kept beside it, under the run's stamp: without a whole copy nothing is added."""
    before, why = read_box(box)
    if before is None:
        return False, why
    copy = f"{BOX_KEYS}.before-{stamp}"
    add = (f"install -d -m 700 /root/.ssh && {{ [ ! -e {BOX_KEYS} ] || [ -e {copy} ] || {{ cp -p {BOX_KEYS} {copy}.part && cmp {BOX_KEYS} {copy}.part && mv {copy}.part {copy}; }}"
           f" || {{ rm -f {copy}.part; false; }}; }}"
           f" && {{ [ ! -s {BOX_KEYS} ] || [ -z \"$(tail -c 1 {BOX_KEYS})\" ] || echo >> {BOX_KEYS}; }}"
           f" && printf '%s\\n' {shlex.quote(e['key'])} >> {BOX_KEYS} && chmod 600 {BOX_KEYS} && echo ADDED")
    _, out = run_on(box, add, timeout=30)
    if "ADDED" not in out:
        return False, out[-120:]
    after, why = read_box(box)
    if after is None:
        return False, f"added, and when it was read again the box {why}"
    kept = {(o, fp) for o, fp, _ in after}
    if not {(o, fp) for o, fp, _ in before} <= kept or (e["only"], e["fp"]) not in kept:
        return False, f"the file does not read as it should: compare it with {copy} on the box"
    return True, ""


def cmd_authorize_key_replaced(a, inv):
    """`fleet authorize-key` added a key to boxes without putting it on the list. One command
    adds keys now, through the list."""
    sys.exit("fleet: authorize-key is replaced. Put the key on the list, then on the machines:\n"
             "  fleet keys trust NAME FILE.pub [--box ID]\n"
             "  fleet keys apply ID... | --all\n"
             "`fleet keys` shows what each machine holds.")


def trust(a, inv) -> int:
    key, fp, only = read_key_file(a.file)
    name = " ".join(str(a.name).split())
    if not name:
        sys.exit("fleet: give the key a name you will recognise (\"phone\", \"office laptop\")")
    box = select_boxes(inv, [a.box], False)[0] if a.box else None
    as_hub, backup = getattr(a, "hub", False), getattr(a, "backup", False)
    if backup:
        if as_hub or not box:
            sys.exit("fleet: --backup lists the backup job's key for one box at a time: give --box ID with it")
        if only:
            sys.exit("fleet: --backup writes the one command itself: give the plain .pub file")
        only = give_line(box)
        key = f"{only} {key}"
    if as_hub and (box or only):
        sys.exit("fleet: the hub's key goes on every box and may do everything there: no --box and no command with --hub")
    if as_hub and (e := next((e for e in inv.get("root_keys") or [] if fingerprint(e.get("key")) == fp), None)):
        name, row = e["name"], e                    # listed under a name already (a second hub's, before it took over): the entry gets the mark
        entries(inv)
        return mark_hub(inv, row, name, fp, listed=True)
    listed = [(e, where) for where, rows in [(None, entries(inv))] + [(b, entries({"boxes": inv["boxes"]}, b)) for b in inv["boxes"]] for e in rows]
    for e, where in listed:                         # a key means one thing everywhere: all of a box, or one command on it
        if e["fp"] == fp and (where is None or box is None or where["id"] == box["id"] or bool(e["only"]) != bool(only)):
            sys.exit(f"fleet: that key is already on the list as {e['name']!r}" + (f" for {label(where)}" if where else ""))
        if e["name"] == name and e["fp"] != fp and (where is None or box is None or where["id"] == box["id"]):
            sys.exit(f"fleet: the list already has a key named {name!r}: give this one another name")
    if fp in leaving(inv):
        sys.exit(f"fleet: that key is on its way out as {leaving(inv)[fp]!r}")
    files = hub_files()
    if fp in files and not as_hub:
        sys.exit(f"fleet: that key is already on the list as {HUB_OWN!r}" if not hub_named(inv) else
                 f"fleet: that key lies in {HUB_PUBKEYS} on this hub: list it with --hub")
    row = {"name": name, "key": key}
    if as_hub:
        return mark_hub(inv, row, name, fp)
    (box if box else inv).setdefault("root_keys", []).append(row)
    save_inventory(inv)
    log_action(f"keys trust {name!r} {short(fp)}" + (f" box={box['id']}" if box else "") + (f" only={only!r}" if only else ""))
    print(f"listed as {name!r} ({short(fp)})" + (f" for {label(box)} only" if box else " for every box") + (", for one command" if only else "")
          + f". Put it on the machines: fleet keys apply {box['id'] if box else '--all'}")
    return 0


def mark_hub(inv: dict, row: dict, name: str, fp: str, listed: bool = False) -> int:
    """One entry becomes the hub's own key. Every other key in root's folder that passed for the hub's own, listed as such or
    not at all, is on its way out from here: it is named, or every box would report it, and no command puts it on a box."""
    row["hub"] = True
    rows = inv.setdefault("root_keys", [])
    if not listed:
        rows.append(row)
    goes = []
    for other, file in hub_files().items():
        e = next((e for e in rows if fingerprint(e["key"]) == other), None)
        if other == fp or other in leaving(inv) or (e and not e.get("hub")):
            continue
        goes.append({"name": e["name"] if e else f"the hub's former key ({file.removesuffix('.pub')})", "key": (HUB_PUBKEYS / file).read_text().strip(),
                     "boxes": [b["id"] for b in inv["boxes"]]})
        if e:
            rows.remove(e)
    if goes:
        inv.setdefault(LEAVING, []).extend(goes)
    save_inventory(inv)
    log_action(f"keys trust {name!r} {short(fp)} hub")
    print(f"listed as {name!r} ({short(fp)}) for every box, as this hub's own. Put it on the machines: fleet keys apply --all")
    for g in goes:
        log_action(f"keys leaving {g['name']!r} {short(fingerprint(g['key']))}")
        print(f"{g['name']!r} ({short(fingerprint(g['key']))}) is on its way out: it still opens what it opened, and no command puts it on a box any more")
    if not goes:
        print(f"No other key is in {HUB_PUBKEYS}, so none is on its way out")
    if fp not in hub_files():
        print(f"Next, once every box has it: the new pair goes in {HUB_PUBKEYS}, and only then does the old key come off a box (scripts/FLEET.md, \"The hub's own key\")")
    return 0


def left(a, inv) -> int:
    """A key on its way out is off these boxes: each is asked with a sign-in of its own, and from then on the key is
    unknown there. A box that lost another key with it is not let go: nobody might be able to open it."""
    require_targets(a)
    row = next((e for e in inv.get(LEAVING) or [] if str(e.get("name")) == " ".join(str(a.name).split())), None)
    if row is None:
        names = ", ".join(repr(n) for n in leaving(inv).values())
        sys.exit(f"fleet: no key named {a.name!r} is on its way out" + (f" (there is {names})" if names else ""))
    leaving(inv)                                    # an entry nobody can read stops here
    if not hub_ready(inv):
        sys.exit(f"fleet: the hub does not sign in with its own key yet (that key is not in {HUB_PUBKEYS}): a box that loses {row['name']!r} now shuts the hub out.\n"
                 "Put the new pair there first (scripts/FLEET.md, \"The hub's own key\")")
    fp, rc = fingerprint(row["key"]), 0
    blob = row["key"].split()[1]
    row["boxes"] = [i for i in row["boxes"] if any(b["id"] == i for b in inv["boxes"])]      # a box that left the fleet took its lines along
    for b in select_boxes(inv, a.ids, a.all):
        if b["id"] not in row["boxes"]:
            continue
        rows, why = (None, "is not reached from the hub") if b["mode"] == "push" else read_box(b)
        gone = [] if rows is None else [e["name"] for e in entries(inv, b) if (e["only"], e["fp"]) not in {(o, have) for o, have, _ in rows}]
        if rows is None:
            print(f"{label(b)}: {why}, so it stays on the key's list")
            rc = 1
        elif gone:
            print(f"{label(b)}: not everything listed is there ({', '.join(gone)} missing), so it stays on the key's list. First: fleet keys apply {b['id']}")
            rc = 1
        elif any(have == fp for _, have, _ in rows):
            print(f"{label(b)}: still holds it. On the box, this takes that line off and keeps the file as it was in authorized_keys.before-leaving:\n"
                  f"  sed -i.before-leaving --follow-symlinks '\\#{blob}#d' {BOX_KEYS}")
            rc = 1
        else:
            here = {m["id"] for m in same_machine(inv, b)}
            row["boxes"] = [i for i in row["boxes"] if i not in here]
            log_action(f"keys left {b['id']} {row['name']!r} {short(fp)}")
            print(f"{label(b)}: it is gone, and the check calls it unknown there from now on")
    if not row["boxes"]:
        inv[LEAVING].remove(row)
        if not inv[LEAVING]:
            del inv[LEAVING]
        print(f"{row['name']} is gone everywhere, and off the list")
    save_inventory(inv)
    return rc


def new_box(inv) -> int:
    """The lines a new machine's authorized_keys gets by hand, before the hub can reach it."""
    if not hub_named(inv):
        sys.exit("fleet: the list does not say which key is the hub's, so a new machine would get the one the hub shares with the observer.\n"
                 "Give the hub a key of its own first: fleet keys trust \"the hub\" KEY.pub --hub, then fleet keys apply --all")
    if not hub_ready(inv):
        sys.exit(f"fleet: the hub does not sign in with the key the list names as its own (it is not in {HUB_PUBKEYS}), so a new machine would shut it out.\n"
                 "See \"The hub's own key\" in scripts/FLEET.md")
    for e in entries(inv):
        if not e["only"]:
            print(e["key"])
    return 0


def cmd_keys(a, inv):
    action = getattr(a, "action", None) or "status"
    if action == "trust":
        return trust(a, inv)
    if action == "left":
        return left(a, inv)
    if action == "new-box":
        return new_box(inv)
    if action == "apply":
        require_targets(a)
    rc_all, stamp = 0, dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    for b in select_boxes(inv, getattr(a, "ids", []) or [], getattr(a, "all", False)):
        if b["mode"] == "push":
            print(f"== {label(b)}: not reached from the hub (its keys are looked at on a visit)")
            continue
        want, goes = entries(inv, b), leaving(inv, b)
        listed = {e["fp"]: e for e in want}
        ok = {**hub_own(inv), **{fp: f"leaving: {n}" for fp, n in goes.items()}, **{e["fp"]: e["name"] for e in want}}
        rows, why = read_box(b)
        if rows is None:
            print(f"== {label(b)}: {why}")
            rc_all = 1
            continue
        have = {fp for _, fp, _ in rows}
        print(f"== {label(b)}")
        for options, fp, comment in rows:
            e = listed.get(fp)
            wrong = "" if e is None or e["only"] == options else ("  MAY RUN MORE than the one command listed" if e["only"] else "  MAY NOT RUN EVERYTHING, though the list says so")
            print(f"   {(ok.get(fp) or 'NOT ON THE LIST'):<22} {short(fp)}  {comment[:40]}" + ("  (one command)" if options and not wrong else "") + wrong)
            if wrong:
                rc_all = 1
                if action == "apply":
                    print("   (that line is left as it is: take it off by hand, from a sign-in with another key, then apply again)")
        if ours := [fp for fp in have if fp not in ok and fp in hub_files()]:
            rc_all = 1
            print(f"   ({hub_files()[ours[0]]} is a key this hub signs in with: {name_it(hub_files()[ours[0]])})")
        if any(fp not in ok and fp not in hub_files() for fp in have):
            rc_all = 1
            if action == "apply":
                print("   (a key that is not on the list is left where it is: remove it by hand, or list it with fleet keys trust)")
        for e in want:
            if e["fp"] in have:
                continue
            if action != "apply":
                print(f"   {'MISSING':<22} {short(e['fp'])}  {e['name']}")
                continue
            program = re.match(r'restrict,command="([^"\s]+)', e["only"])
            if program:
                _, there = run_on(b, f"test -x {shlex.quote(program[1])} && echo PROGRAM-THERE", timeout=30)
                if "PROGRAM-THERE" not in there:
                    print(f"   {'NOT ADDED':<22} {short(e['fp'])}  {e['name']}  ({program[1]} is not on the box: "
                          + ("fleet self-update" if b.get("local") else f"fleet lease deploy {b['id']} --by-role") + " brings it)")
                    rc_all = 1
                    continue
            done, why = put(b, e, stamp)
            log_action(f"keys apply {b['id']} {e['name']!r} {short(e['fp'])} {'added' if done else 'FAILED'}")
            print(f"   {'added' if done else 'FAILED to add':<22} {short(e['fp'])}  {e['name']}" + ("" if done else f"  ({why})"))
            rc_all = rc_all or (0 if done else 1)
    if not inv.get("root_keys") and action == "status":
        print("No list is kept yet: nothing is judged by the nightly check. Start one with: fleet keys trust NAME FILE.pub")
    return rc_all
