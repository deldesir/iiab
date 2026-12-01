"""Root's ssh keys on each box, compared with a list in the inventory.

`root_keys:` at the top of the inventory lists the public keys expected in root's
authorized_keys on every box, each with a name; a box may list more under its own entry. The
hub's own key (root's `id_*.pub` on the hub) is always expected.

The check compares fingerprints: a key that is not on the list is CRIT, a listed key that is
absent is WARN. With no list in the inventory nothing is compared.

`apply` adds listed keys that are missing. No command here removes a key."""
from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
import shlex
import sys
from pathlib import Path

from .config import label, log_action, require_targets, save_inventory, select_boxes
from .transport import run_on

HUB_PUBKEYS = Path(os.environ.get("FLEET_HUB_PUBKEYS", "/root/.ssh"))
HUB_OWN = "the hub's own"
BOX_KEYS = "/root/.ssh/authorized_keys"
_TYPE = re.compile(r"ssh-(rsa|ed25519|dss)|ecdsa-sha2-\S+|sk-\S+@openssh\.com")


def fingerprint(line: str) -> str | None:
    """The SHA256 fingerprint of an OpenSSH public key line, as `ssh-keygen -l` prints it; None
    when the line is not one. A line from authorized_keys may begin with options."""
    parts = str(line or "").strip().split()
    for i, part in enumerate(parts[:-1] if len(parts) > 1 else []):
        if _TYPE.fullmatch(part):
            try:
                blob = base64.b64decode(parts[i + 1], validate=True)
            except (ValueError, binascii.Error):
                return None
            return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return None


def short(fp: str) -> str:
    return fp[:19] + "…"


def hub_own() -> dict[str, str]:
    out = {}
    for f in sorted(HUB_PUBKEYS.glob("id_*.pub")):
        try:
            fp = fingerprint(f.read_text())
        except OSError:
            fp = None
        if fp:
            out[fp] = HUB_OWN
    return out


def entries(inv: dict, box: dict | None = None) -> list[dict]:
    """The list's entries that apply to a box (or the fleet-wide ones), each with its fingerprint."""
    out = []
    for where, rows in (("the inventory", inv.get("root_keys")), (f"box {(box or {}).get('id')}", (box or {}).get("root_keys"))):
        for e in rows or []:
            fp = fingerprint(e.get("key") if isinstance(e, dict) else "")
            if not fp or not str(e.get("name") or "").strip():
                sys.exit(f"fleet: root_keys in {where}: every entry is a name and one OpenSSH public key line (name: ..., key: ssh-... AAAA...)")
            out.append({"name": str(e["name"]).strip(), "key": " ".join(str(e["key"]).split()), "fp": fp})
    return out


def known(inv: dict, box: dict | None = None) -> dict[str, str]:
    """Fingerprint to name, for every key that may be on this box; empty when no list is kept."""
    mine = {e["fp"]: e["name"] for e in entries(inv, box)}
    return {**hub_own(), **mine} if mine else {}


def judge(box: dict, raw: dict, inv: dict, f) -> None:
    """The check's findings about root keys, from the fingerprints the probe reported."""
    try:
        ok = known(inv, box)
    except SystemExit as e:                         # a list nobody can read must not stop the nightly check: it is a finding
        f("WARN", "rootkey-list", str(e).removeprefix("fleet: "))
        return
    have = str(raw.get("root_keys") or "?")
    if not ok or have == "?":                       # no list kept, or a probe that does not report keys yet
        return
    fps = set() if have == "none" else {x for x in have.split(",") if x}
    unknown = sorted(fps - set(ok))
    missing = sorted({name for fp, name in ok.items() if fp not in fps and name != HUB_OWN})
    if unknown:
        n = len(unknown)
        f("CRIT", "rootkey", f"{n} root key{'s' if n > 1 else ''} not on the fleet's list ({', '.join(short(u) for u in unknown)}); fleet keys status {box['id']}")
    if missing:
        f("WARN", "rootkey-missing", f"on the fleet's list and not on this box: {', '.join(missing)}; fleet keys apply {box['id']}")


def held(box: dict, raw: dict, inv: dict) -> list[str] | None:
    """The names of the listed keys present on this box, in the list's order. None when that is
    not known: no list is kept, the list cannot be read, or the probe does not report keys."""
    try:
        want = entries(inv, box)
    except SystemExit:
        return None
    have = str(raw.get("root_keys") or "?")
    if not want or have == "?":
        return None
    fps = set() if have == "none" else {x for x in have.split(",") if x}
    return [e["name"] for e in want if e["fp"] in fps]


def read_box(box: dict) -> list[tuple[str, str]] | None:
    """(fingerprint, comment) for every key in root's authorized_keys on a box; None when the box did not answer."""
    _, out = run_on(box, f"ssh-keygen -lf {BOX_KEYS} 2>/dev/null; echo KEYS-READ", timeout=30)
    if "KEYS-READ" not in out:
        return None
    rows = []
    for line in out.splitlines():
        m = re.match(r"^\d+ (SHA256:\S+) (.*) \(([A-Za-z0-9-]+)\)$", line.strip())
        if m:
            rows.append((m[1], m[2].strip()))
    return rows


def read_key_file(path: str) -> tuple[str, str]:
    """(key line, fingerprint) of a file holding exactly one public key."""
    try:
        lines = [ln.strip() for ln in Path(path).read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    except OSError as e:
        sys.exit(f"fleet: the key file cannot be read ({e.__class__.__name__})")
    if len(lines) != 1 or not _TYPE.fullmatch(lines[0].split()[0]) or not fingerprint(lines[0]):
        sys.exit("fleet: expected one OpenSSH public key line in the file (the .pub half, never the private key)")
    return " ".join(lines[0].split()), fingerprint(lines[0])


def cmd_authorize_key_replaced(a, inv):
    """`fleet authorize-key` added a key to boxes without putting it on the list. One command
    adds keys now, through the list."""
    sys.exit("fleet: authorize-key is replaced. Put the key on the list, then on the machines:\n"
             "  fleet keys trust NAME FILE.pub [--box ID]\n"
             "  fleet keys apply ID... | --all\n"
             "`fleet keys` shows what each machine holds.")


def cmd_keys(a, inv):
    action = getattr(a, "action", None) or "status"
    if action == "trust":
        key, fp = read_key_file(a.file)
        name = " ".join(str(a.name).split())
        if not name:
            sys.exit("fleet: give the key a name you will recognise (\"phone\", \"office laptop\")")
        box = select_boxes(inv, [a.box], False)[0] if a.box else None
        ok = known(inv, box)
        if fp in ok:
            sys.exit(f"fleet: that key is already on the list as {ok[fp]!r}")
        if any(e["name"] == name for e in entries(inv, box)):
            sys.exit(f"fleet: the list already has a key named {name!r}: give this one another name")
        (box if box else inv).setdefault("root_keys", []).append({"name": name, "key": key})
        save_inventory(inv)
        log_action(f"keys trust {name!r} {short(fp)}" + (f" box={box['id']}" if box else ""))
        print(f"listed as {name!r} ({short(fp)})" + (f" for {label(box)} only" if box else " for every box") + f". Put it on the machines: fleet keys apply {box['id'] if box else '--all'}")
        return 0
    if action == "apply":
        require_targets(a)
    rc_all = 0
    for b in select_boxes(inv, getattr(a, "ids", []) or [], getattr(a, "all", False)):
        if b["mode"] == "push":
            print(f"== {label(b)}: not reached from the hub (its keys are looked at on a visit)")
            continue
        want = entries(inv, b)
        ok = {**hub_own(), **{e["fp"]: e["name"] for e in want}}
        rows = read_box(b)
        if rows is None:
            print(f"== {label(b)}: did not answer")
            rc_all = 1
            continue
        have = {fp for fp, _ in rows}
        print(f"== {label(b)}")
        for fp, comment in rows:
            print(f"   {(ok.get(fp) or 'NOT ON THE LIST'):<22} {short(fp)}  {comment[:40]}")
        if any(fp not in ok for fp in have):
            rc_all = 1
            if action == "apply":
                print("   (a key that is not on the list is left where it is: remove it by hand, or list it with fleet keys trust)")
        for e in want:
            if e["fp"] in have:
                continue
            if action != "apply":
                print(f"   {'MISSING':<22} {short(e['fp'])}  {e['name']}")
                continue
            add = (f"install -d -m 700 /root/.ssh && printf '%s\\n' {shlex.quote(e['key'])} >> {BOX_KEYS}"
                   f" && chmod 600 {BOX_KEYS} && echo ADDED")
            _, out = run_on(b, add, timeout=30)
            done = "ADDED" in out
            log_action(f"keys apply {b['id']} {e['name']!r} {short(e['fp'])} {'added' if done else 'FAILED'}")
            print(f"   {'added' if done else 'FAILED to add':<22} {short(e['fp'])}  {e['name']}" + ("" if done else f"  ({out[-80:]})"))
            rc_all = rc_all or (0 if done else 1)
    if not inv.get("root_keys") and action == "status":
        print("No list is kept yet: nothing is judged by the nightly check. Start one with: fleet keys trust NAME FILE.pub")
    return rc_all
