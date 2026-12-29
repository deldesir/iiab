"""Root's ssh keys on each box, compared with a list in the inventory.

`root_keys:` at the top of the inventory lists the public keys expected in root's
authorized_keys on every box, each with a name; a box may list more under its own entry. An
entry whose line begins with `restrict,command="…"` is a key that may run that one command.

The hub's own key is the entry marked `hub: true`. While no entry carries that mark, every
`id_*.pub` in root's folder on the hub is taken for the hub's own, as before the mark existed.

`root_keys_leaving:` names keys on their way out, each with the boxes that may still hold it.
Such a key is known there and nowhere else, and is never put on a box.

The check compares fingerprints and what each key may run: a key that is not on the list is
CRIT, so is one that may do more than listed, and a listed key that is absent is WARN. A key of
another account that may become root is held against the same list: one that may be on the
machine may be there too, and any other is CRIT. An entry with `account: NAME` is a key that may
be on that account and nowhere else, and is never put on a box. With no list in the inventory
nothing is compared.

`apply` adds listed keys that are missing. No command here removes a key from a box."""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

from .config import SCRIPTS, is_frappe, label, log_action, require_targets, save_inventory, select_boxes
from .vm import vm_host
from .transport import run_afresh       # who gets in is asked at the door each time

HUB_PUBKEYS = Path(os.environ.get("FLEET_HUB_PUBKEYS", "/root/.ssh"))
HUB_OWN = "the hub's own"
LEAVING = "root_keys_leaving"
BOX_KEYS = "/root/.ssh/authorized_keys"
# The one command a key can be limited to, with what it hands over by the kind of box it is on.
GIVE = "/usr/local/sbin/fleet-backup-give"
_TYPE = re.compile(r"ssh-(rsa|ed25519|dss)|ecdsa-sha2-\S+|sk-\S+@openssh\.com")
_LIMIT = re.compile(r'restrict,command="[^"\\]+"')
_ACCOUNT = re.compile(r"[A-Za-z_][\w.-]*")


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
    rest, options = str(line or "").strip(" \t\r\n"), ""
    if not rest or rest.startswith("#"):
        return None
    if not _TYPE.fullmatch(re.split(r"[ \t]", rest)[0]):       # a blank or a tab and nothing else: sshd reads no other space, and a key pasted from a page may hold one
        quoted, i = False, 0
        while i < len(rest) and (quoted or rest[i] not in " \t"):
            if rest[i] == "\\" and rest[i + 1:i + 2] == '"':
                i += 1
            elif rest[i] == '"':
                quoted = not quoted
            i += 1
        options, rest = rest[:i], rest[i:].strip(" \t")
    parts = re.split(r"[ \t]+", rest, maxsplit=2)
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


def _public(path: Path) -> str:
    """The public line of a key file: the file itself, or, for a private half without one beside it, what ssh-keygen makes of it."""
    try:
        if path.suffix == ".pub":
            return path.read_text().strip()
        p = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(path)], capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)
        return p.stdout.strip() if p.returncode == 0 else ""
    except (OSError, UnicodeDecodeError):
        return ""


def hub_keys() -> dict[str, tuple[str, str]]:
    """Fingerprint to (file name, public line), for each key in root's folder on the hub. A private half alone counts: ssh offers it."""
    out = {}
    for f in sorted(HUB_PUBKEYS.glob("id_*")):
        if f.suffix != ".pub" and f.with_name(f.name + ".pub").exists():
            continue
        line = _public(f)
        if fp := fingerprint(line):
            out[fp] = (f.name, line)
    return out


def hub_files() -> dict[str, str]:
    """Fingerprint to file name, for each key in root's folder on the hub."""
    return {fp: name for fp, (name, _) in hub_keys().items()}


def hub_named(inv: dict) -> bool:
    """Whether the list says which key is the hub's."""
    return any(isinstance(e, dict) and e.get("hub") is True for e in inv.get("root_keys") or [])


def hub_ready(inv: dict) -> bool:
    """Whether the key the list names as the hub's own lies in root's folder. Which key a box takes is known at its door only (Seen.by)."""
    return any(fp in hub_files() for fp in hub_marked(inv))


def hub_marked(inv: dict) -> set[str]:
    """The fingerprint of the key the list names as the hub's."""
    return {e["fp"] for e in entries(inv) if e["hub"]}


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


def entries(inv: dict, box: dict | None = None, account: str | None = "root") -> list[dict]:
    """The list's entries that apply to a box (or the fleet-wide ones), each with its fingerprint: those for root, for another
    account by its name, or all of them (None)."""
    out = []
    places = [("the inventory", inv.get("root_keys"))] + [(f"box {b.get('id')}", b.get("root_keys")) for b in same_machine(inv, box)]
    for where, rows in places:
        for e in rows or []:
            found = split_line(e.get("key") if isinstance(e, dict) else "")
            if not found or not str(e.get("name") or "").strip():
                sys.exit(f"fleet: root_keys in {where}: every entry is a name and one OpenSSH public key line (name: ..., key: ssh-... AAAA...)")
            if found[0] and not _LIMIT.fullmatch(found[0]):
                sys.exit(f"fleet: root_keys in {where}: {e['name']!r} begins with options other than restrict,command=\"…\"")
            whose = str(e.get("account", "root") or "")         # left empty, it is a mistake, and never root
            if not _ACCOUNT.fullmatch(whose) or (whose != "root" and e.get("hub")):
                sys.exit(f"fleet: root_keys in {where}: {e['name']!r}: account is the name of one account on the box, and the hub's own key has none")
            row = {"name": str(e["name"]).strip(), "key": str(e["key"]).strip(), "fp": found[1], "only": found[0], "hub": e.get("hub") is True, "account": whose}
            if account in (None, whose) and not any((r["fp"], r["only"], r["account"]) == (row["fp"], row["only"], whose) for r in out):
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
    return {**hub_own(inv), **leaving(inv, box), **mine} if entries(inv, box, None) else {}


def read_fps(text) -> set[str] | None:
    """The probe's comma-separated values; None when it did not report them."""
    have = str(text or "?")
    return None if have == "?" else set() if have == "none" else {x for x in have.split(",") if x}


def read_accounts(text) -> list[tuple[str, str, str]] | None:
    """(account, fingerprint, mark) of each key on another account that may become root; None when the probe did not report them.
    An account that ends in a question mark is one that sudo gave no answer about."""
    rows = read_fps(text)
    if rows is None:
        return None
    parts = [(who, *key.partition("=")[::2]) for who, _, key in (r.partition(":") for r in rows)]
    return sorted((who, fp, mark) for who, fp, mark in parts)


def what_it_may(who: str) -> str:
    """An account of read_accounts, with why its keys matter."""
    if who == "root":
        return "root, in a file that ssh's settings name"
    return f"{who[:-1]}, and sudo did not say whether it may become root" if who.endswith("?") else f"{who}, which may become root"


def judge_other(inv: dict, box: dict, who: str, fp: str, mark: str) -> tuple[str | None, bool]:
    """The name the list has for a key found on another account of a box, None when it has none; and whether the key may do more
    there than the one command it is listed for. A key that opens root may be there: it opens nothing more."""
    rows = [e for e in [*entries(inv, box, who.rstrip("?")), *entries(inv, box)] if e["fp"] == fp]
    fits = next((e for e in rows if not e["only"] or limit_mark(e["only"]) == mark), None)
    return (fits or rows[0])["name"] if rows else known(inv, box).get(fp), bool(rows) and not fits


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
    if not entries(inv, box, None) or fps is None:  # no list kept, or a probe that does not report keys yet
        return
    others = [(who, fp, *judge_other(inv, box, who, fp, mark)) for who, fp, mark in read_accounts(raw.get("other_root_keys")) or []]
    unknown, own = sorted(fps - set(ok)), hub_files()
    if ours := sorted({fp for fp in [*unknown, *(fp for _, fp, name, _ in others if not name)] if fp in own}):      # never "take it off": it may be what lets the hub in
        unknown = [fp for fp in unknown if fp not in own]
        f("CRIT", "rootkey-hub", f"this hub signs in with a key that the fleet's list does not name ({', '.join(own[fp] for fp in ours)}); {name_it(own[ours[0]])}")
    missing = sorted({name for fp, name in ok.items() if fp not in fps and fp in want})
    if unknown:
        n = len(unknown)
        f("CRIT", "rootkey", f"{n} root key{'s' if n > 1 else ''} not on the fleet's list ({', '.join(short(u) for u in unknown)}); fleet keys status {box['id']}")
    for who in sorted({who for who, fp, name, _ in others if not name and fp not in own}):
        fresh = sorted({fp for whose, fp, name, _ in others if whose == who and not name and fp not in own})      # the count comes first: the page reads it there
        f("CRIT", "rootkey", f"{len(fresh)} key{'s' if len(fresh) > 1 else ''} not on the fleet's list, for {what_it_may(who)}"
                             f" ({', '.join(short(u) for u in fresh)}); fleet keys status {box['id']}")
    if missing:
        f("WARN", "rootkey-missing", f"on the fleet's list and not on this box: {', '.join(missing)}; fleet keys apply {box['id']}")
    lines = read_fps(raw.get("root_key_lines"))     # one FINGERPRINT=MARK for each line, the mark empty for a key that may do everything
    wide, narrow = sorted({f"{name} (as {who.rstrip('?')})" for who, _, name, more in others if more}), []
    for fp, e in want.items() if lines is not None else ():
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


def read_others(box: dict) -> list[tuple[str, str, str]] | None:
    """The keys of the other accounts that may become root, as the check's own probe reads them on the box; None when it did not say."""
    _, out, _ = run_afresh(box, "KEYS_ONLY=1\n" + (SCRIPTS / "fleet-probe").read_text(), timeout=60)
    return read_accounts(next((ln.partition("=")[2] for ln in out.split("\n") if ln.startswith("other_root_keys=")), None))


class Seen(NamedTuple):
    """What a sign-in on a box found: (options, fingerprint, comment) of every line that lets root in, or None and why; the key
    that let the hub in, when that is known; a word on what is wrong with the file itself; and the machine's own number."""
    rows: list[tuple[str, str, str]] | None
    why: str = ""
    by: str | None = None
    odd: str = ""
    machine: str = ""


def read_box(box: dict) -> Seen:
    """ssh reads both files, the second under an older name. A carriage return ends no line for it, and it takes no key from a
    file that others may write."""
    _, out, by = run_afresh(box, f"for f in {BOX_KEYS} {BOX_KEYS}2; do cat $f 2>/dev/null | tr '\\r' ' '; echo; done; echo KEYS-ON $(cat /etc/machine-id); "
                                 f"find -L /root/.ssh {BOX_KEYS} -maxdepth 0 \\( -perm /002 -o -perm /020 ! -group \"$(id -gn)\" -o ! -user \"$(id -un)\" \\) -printf 'KEYS-OPEN %p\\n' 2>/dev/null; echo KEYS-READ", timeout=30)
    if "KEYS-READ" not in out:
        last = (out.strip().splitlines() or ["nothing was said"])[-1][-120:]
        return Seen(None, f"{'refused the hub' if 'Permission denied' in out else 'did not answer'} ({last})")
    lines = out.split("\n")
    said = {w: [ln.removeprefix(w).strip() for ln in lines if ln.startswith(w)] for w in ("KEYS-OPEN ", "KEYS-ON ")}
    odd = f"others may write {' and '.join(said['KEYS-OPEN '])}, or own it: sshd takes no key from there" if said["KEYS-OPEN "] else ""
    if any(len(re.findall(r"AAAA[A-Za-z0-9+/]{40,}", ln)) > 1 for ln in lines if not ln.lstrip().startswith("#")):
        odd = odd or "two keys stand on one line there, and sshd reads the first alone: give each its own line, by hand"
    return Seen([found for found in (split_line(ln) for ln in lines) if found], "", by, odd, (said["KEYS-ON "] or [""])[-1])


def read_key_file(path: str) -> tuple[str, str, str]:
    """(key line, fingerprint, options) of a file holding exactly one public key, which may begin with the one command it may run."""
    try:
        lines = [ln.strip(" \t\r") for ln in Path(path).read_text().split("\n") if ln.strip() and not ln.strip().startswith("#")]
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
    before, why, *_ = read_box(box)
    if before is None:
        return False, why
    copy = f"{BOX_KEYS}.before-{stamp}"
    add = (f"install -d -m 700 /root/.ssh && {{ [ ! -e {BOX_KEYS} ] || [ -e {copy} ] || {{ cp -p {BOX_KEYS} {copy}.part && cmp {BOX_KEYS} {copy}.part && mv {copy}.part {copy}; }}"
           f" || {{ rm -f {copy}.part; false; }}; }}"
           f" && {{ [ ! -s {BOX_KEYS} ] || [ -z \"$(tail -c 1 {BOX_KEYS})\" ] || echo >> {BOX_KEYS}; }}"
           f" && printf '%s\\n' {shlex.quote(e['key'])} >> {BOX_KEYS} && chmod 600 {BOX_KEYS} && echo ADDED")
    _, out, _ = run_afresh(box, add, timeout=30)
    if "ADDED" not in out:
        return False, out[-120:]
    after, why, *_ = read_box(box)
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
    as_hub, backup, account = getattr(a, "hub", False), getattr(a, "backup", False), getattr(a, "account", None)
    account = "root" if account is None else account         # an empty one is refused: it would open root
    if not _ACCOUNT.fullmatch(account) or (account != "root" and (as_hub or backup)):
        sys.exit("fleet: --account is the name of one account on the box, for a key that opens that account alone: neither the hub's nor the backup job's does")
    if backup:
        if as_hub or not box:
            sys.exit("fleet: --backup lists the backup job's key for one box at a time: give --box ID with it")
        if only:
            sys.exit("fleet: --backup writes the one command itself: give the plain .pub file")
        only = give_line(box)
        key = f"{only} {key}"
    if as_hub and (box or only):
        sys.exit("fleet: the hub's key goes on every box and may do everything there: no --box and no command with --hub")
    if as_hub:
        if at := next((b for b in inv["boxes"] for e in entries({"boxes": inv["boxes"]}, b, None) if e["fp"] == fp), None):
            sys.exit(f"fleet: that key is already on the list for {label(at)} alone")
        if at := next((e for e in entries(inv, None, None) if e["fp"] == fp and e["account"] != "root"), None):
            sys.exit(f"fleet: that key is on the list for the account {at['account']} alone, as {at['name']!r}: take that entry out of the inventory first")
        return mark_hub(inv, key, name, fp)
    listed = [(e, where) for where, rows in [(None, entries(inv, None, None))] + [(b, entries({"boxes": inv["boxes"]}, b, None)) for b in inv["boxes"]] for e in rows]
    for e, where in listed:                         # a key means one thing everywhere: all of a box, or one command on it
        if e["fp"] == fp and (account == "root" or e["account"] in ("root", account)) and (where is None or box is None or where["id"] == box["id"] or bool(e["only"]) != bool(only)):
            sys.exit(f"fleet: that key is already on the list as {e['name']!r}" + (f" for the account {e['account']}" if e["account"] != "root" else "") + (f" for {label(where)}" if where else ""))
        if e["name"] == name and e["fp"] != fp and (where is None or box is None or where["id"] == box["id"]):
            sys.exit(f"fleet: the list already has a key named {name!r}: give this one another name")
    if fp in leaving(inv):
        sys.exit(f"fleet: that key is on its way out as {leaving(inv)[fp]!r}, so no box gets it. When it is the key of a hub that takes over again: the same command with --hub, then fleet keys apply --all")
    files = hub_files()
    if fp in files:
        sys.exit(f"fleet: that key is already on the list as {HUB_OWN!r}" if not hub_named(inv) else
                 f"fleet: that key lies in {HUB_PUBKEYS} on this hub: list it with --hub")
    row = {"name": name, "key": key, **({"account": account} if account != "root" else {})}
    (box if box else inv).setdefault("root_keys", []).append(row)
    save_inventory(inv)
    log_action(f"keys trust {name!r} {short(fp)}" + (f" box={box['id']}" if box else "") + (f" only={only!r}" if only else "") + (f" account={account}" if account != "root" else ""))
    if account != "root":
        print(f"listed as {name!r} ({short(fp)}) for the account {account}" + (f" of {label(box)}" if box else " of every box") + ": it may be there, and no command puts it there")
        return 0
    print(f"listed as {name!r} ({short(fp)})" + (f" for {label(box)} only" if box else " for every box") + (", for one command" if only else "")
          + f". Put it on the machines: fleet keys apply {box['id'] if box else '--all'}")
    return 0


def mark_hub(inv: dict, key: str, name: str, fp: str) -> int:
    """One key becomes the hub's own. It may be on the list under a name already (a second hub's, before it took over). Every
    other key that passed for the hub's own is on its way out from here, the one marked before it and those in root's folder:
    each is named, or every box would report it, and no command puts it on a box."""
    entries(inv)
    leaving(inv)
    rows, files, today = inv.setdefault("root_keys", []), hub_keys(), dt.date.today().isoformat()
    row = next((e for e in rows if fingerprint(e["key"]) == fp), None)                            # none for one account alone: trust refuses that
    if row is None and any(e["name"] == name and not e.get("hub") for e in rows):
        sys.exit(f"fleet: the list already has a key named {name!r}: give this one another name")
    if clash := next((e for e in rows if fingerprint(e["key"]) in files and fingerprint(e["key"]) != fp and not e.get("hub")), None):
        sys.exit(f"fleet: {clash['name']!r} is on the list, and its private half lies in {HUB_PUBKEYS} on this hub too ({files[fingerprint(clash['key'])][0]}): it would stay on every box.\n"
                 "Take that entry out of root_keys in the inventory first, then give this command again")
    inv[LEAVING] = [e for e in inv.get(LEAVING) or [] if fingerprint(e["key"]) != fp]      # a hub that comes back takes its key back

    def goes(was: str, line: str) -> None:
        taken = {str(e["name"]) for e in [*rows, *inv[LEAVING]]} | {name}
        new = next(n for n in (was, *(f"{was} ({i})" for i in range(2, 99))) if n not in taken)
        inv[LEAVING].append({"name": new, "key": line, "boxes": [b["id"] for b in inv["boxes"]]})
        log_action(f"keys leaving {new!r} {short(fingerprint(line))}")
    stays = []
    for e in [e for e in rows if e.get("hub") and e is not row]:
        del e["hub"]
        if e.pop("listed_before", False):           # it was somebody's key before it was given the mark, and is again
            stays.append(e["name"])
        else:
            rows.remove(e)
            goes(f"{e['name']}, until {today}", e["key"])
    out = {fingerprint(e["key"]) for e in inv[LEAVING]} | {fingerprint(e["key"]) for e in rows}
    for other, (file, line) in files.items():
        if other != fp and other not in out:
            goes(f"the hub's former key ({file.removesuffix('.pub')})", line)
    if row is None:
        rows.append({"name": name, "key": key, "hub": True})
    elif not row.get("hub"):
        name, row["hub"], row["listed_before"] = row["name"], True, True
    else:
        name = row["name"]
    if not inv[LEAVING]:
        del inv[LEAVING]
    save_inventory(inv)
    log_action(f"keys trust {name!r} {short(fp)} hub")
    print(f"listed as {name!r} ({short(fp)}) for every box, as this hub's own. Put it on the machines: fleet keys apply --all")
    for n in stays:
        print(f"{n!r} no longer counts as the hub's, and stays on the list")
    for gone, n in leaving(inv).items():
        print(f"{n!r} ({short(gone)}) is on its way out: it still opens what it opened, and no command puts it on a box any more")
    if fp not in files:
        print(f"Next, once every box has it: the new pair goes in {HUB_PUBKEYS}, and only then does the old key come off a box (scripts/FLEET.md, \"The hub's own key\")")
    return 0


def came_in_otherwise(inv: dict, box: dict, by: str | None) -> str:
    """Why the old key must stay on a box for now: the hub came in with it, or with some other key that is not its own. Empty
    when it came in with its own, and for this machine itself, which nobody signs in to."""
    if box.get("local") or by in hub_marked(inv):
        return ""
    names = {**hub_files(), **known(inv, box)}
    return ("which key let the hub in is not known" if by is None else f"the hub came in with {names.get(by, 'another key')!r} ({short(by)}), not with its own key") + \
        f": see that the new private half is in {HUB_PUBKEYS} with mode 600, that the old pair is not, and that no IdentityFile in {HUB_PUBKEYS}/config names another"


def off_command(blob: str, fp: str, machine: str) -> str:
    """What the owner gives on a box to take a key off. It looks at the machine first, since a command pasted in the wrong window
    could take the last key of the hub off a box that has not got the new one. It may be given twice."""
    copy = "before-leaving-" + re.sub(r"[^A-Za-z0-9]", "", fp.removeprefix("SHA256:"))[:8]      # one for each key: the second to go must not write over the first one's
    return (f"for f in {BOX_KEYS} {BOX_KEYS}2; do if [ \"$(id -u) $(cat /etc/machine-id)\" != '0 {machine}' ]; then echo \"nothing done: this is $(id -un) on $(hostname), not the machine meant\"; "
            f"elif ! grep -qF '{blob}' $f 2>/dev/null; then echo \"not in $f\"; "
            f"else cp -pL $f $f.{copy} && sed -i --follow-symlinks '\\#{blob}#d' $f && echo \"taken off $f on $(hostname). The file as it was: $f.{copy}\"; fi; done")


def left(a, inv) -> int:
    """A key on its way out is off these boxes: each is asked with a sign-in of its own, and from then on the key is
    unknown there. A box that lost another key with it is not let go, since nobody might be able to open it, and the command that takes
    the key off is not given while the hub itself comes in with it."""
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
        rows, why, by, odd, machine = Seen(None, "is not reached from the hub") if b["mode"] == "push" else read_box(b)
        first = {}
        for options, have, _ in rows or []:         # a key that stands twice may do what its first line says
            first.setdefault(have, options)
        gone = [e["name"] for e in entries(inv, b) if first.get(e["fp"]) != e["only"]]
        if rows is None:
            print(f"{label(b)}: {why}, so it stays on the key's list")
        elif gone or odd:
            print(f"{label(b)}: " + (f"{odd}. It stays on the key's list" if odd else f"not everything listed is there as listed ({', '.join(gone)} missing), so it stays on the key's list. First: fleet keys apply {b['id']}"))
        elif why := came_in_otherwise(inv, b, by):
            print(f"{label(b)}: {why}. It stays on the key's list")
        elif not any(not e["hub"] and not e["only"] for e in entries(inv, b)):
            print(f"{label(b)}: the list has no key but the hub's own, so nobody could open the box without the hub. List the owner's first: fleet keys trust NAME FILE.pub, then fleet keys apply {b['id']}")
        elif fp in first and not re.fullmatch(r"[0-9a-f]{32}", machine):
            print(f"{label(b)}: still holds it, and the machine did not say its number (/etc/machine-id), which the command that takes it off looks at")
        elif fp in first:
            print(f"{label(b)}: still holds it. On that machine, as root, this takes it off. It says so, and does nothing on any other:\n  {off_command(blob, fp, machine)}")
        elif (others := read_others(b)) is None:
            print(f"{label(b)}: it is not among root's keys, and the other accounts that may become root could not be looked at, so it stays on the key's list")
        elif held_by := sorted({who.rstrip("?") for who, have, _ in others if have == fp}):
            print(f"{label(b)}: it is out of root's usual files, and still in a file of {' and '.join(held_by)}: take it off there by hand. It stays on the key's list")
        else:
            here = {m["id"] for m in same_machine(inv, b)}
            row["boxes"] = [i for i in row["boxes"] if i not in here]
            log_action(f"keys left {b['id']} {row['name']!r} {short(fp)}")
            print(f"{label(b)}: it is gone from root and from every account that may become root, and the check calls it unknown there from now on")
            continue
        rc = 1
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
        rows, why, by, odd, _ = read_box(b)
        if rows is None:
            print(f"== {label(b)}: {why}")
            rc_all = 1
            continue
        have = {fp for _, fp, _ in rows}
        print(f"== {label(b)}")
        if action == "apply" and vm_host(b) and hub_marked(inv):
            print(f"   ({vm_host(b)}, the computer that runs it, is no box of this list: the hub's own key goes there by hand)")
        for options, fp, comment in rows:
            e = listed.get(fp)
            wrong = "" if e is None or e["only"] == options else ("  MAY RUN MORE than the one command listed" if e["only"] else "  MAY NOT RUN EVERYTHING, though the list says so")
            print(f"   {(ok.get(fp) or 'NOT ON THE LIST'):<22} {short(fp)}  {comment[:40]}" + ("  (one command)" if options and not wrong else "") + wrong)
            if wrong:
                rc_all = 1
                if action == "apply":
                    print("   (that line is left as it is: take it off by hand, from a sign-in with another key, then apply again)")
        others, unnamed = read_others(b), {fp for fp in have if fp not in ok}
        for who, fp, mark in others or []:
            named, more = judge_other(inv, b, who, fp, mark)
            unnamed |= set() if named else {fp}
            print(f"   {(ok.get(fp) or named or 'NOT ON THE LIST'):<22} {short(fp)}  (as {what_it_may(who)})" + ("  MAY RUN MORE than the one command listed" if more else "  (with limits)" if mark else ""))
            rc_all = 1 if more else rc_all
        if others is None:
            rc_all = 1
            print("   (the other accounts that may become root could not be looked at)")
        if odd or (hub_ready(inv) and (odd := came_in_otherwise(inv, b, by))):
            rc_all = 1
            print(f"   ({odd})")
        if ours := sorted(unnamed & set(hub_files())):
            rc_all = 1
            print(f"   ({hub_files()[ours[0]]} is a key this hub signs in with: {name_it(hub_files()[ours[0]])})")
        if unnamed - set(hub_files()):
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
                _, there, _ = run_afresh(b, f"test -x {shlex.quote(program[1])} && echo PROGRAM-THERE", timeout=30)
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
