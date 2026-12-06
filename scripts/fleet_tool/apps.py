"""Apps from the catalog, switched from the hub (D-034). The catalog is the one list of what a
box can run; a row that carries `switches` (the role's install and enabled variables) is turned
on or off on a box by writing those switches into the box's own local vars and running the
box's own role, with the inventory's `services` list as the record and the check following at
once. A row without switches is installed by the release manifest, not here. A disable stops
the units and keeps the data: only the `_enabled` switches turn False."""
from __future__ import annotations

import json
import shlex
import sys
from argparse import Namespace

from .config import is_frappe, label, load_catalog, log_action, select_boxes
from .lifecycle import set_field
from .site import push
from .state import latest_checks
from .transport import run_on
from .upgrade import cmd_runrole

FOOTPRINT_KEEP = 0.2      # a fifth of the box's free memory stays free after an enable

# Written into the box's /etc/iiab/local_vars.yml by the box's own python: a line per key,
# replaced where it exists and appended where it does not; comments and the other lines kept;
# a copy of the file beside it before the first change.
SET_VARS = r'''
import json, re, shutil, sys
path = "/etc/iiab/local_vars.yml"
want = json.loads(sys.argv[1])
text = open(path, encoding="utf-8").read()
def value(v):
    return "True" if v is True else "False" if v is False else json.dumps(v) if isinstance(v, str) else str(v)
out, seen = [], set()
for line in text.splitlines():
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*):", line)
    if m and m.group(1) in want:
        out.append(f"{m.group(1)}: {value(want[m.group(1)])}")
        seen.add(m.group(1))
    else:
        out.append(line)
for k in want:
    if k not in seen:
        out.append(f"{k}: {value(want[k])}")
new = "\n".join(out) + "\n"
if new == text:
    print("unchanged")
else:
    shutil.copy2(path, path + ".bak-fleet-apps")
    open(path, "w", encoding="utf-8").write(new)
    print("changed: " + ", ".join(sorted(want)))
'''


def switchable(cat: dict) -> dict:
    return {k: v for k, v in (cat.get("services") or {}).items() if v.get("switches")}


def set_local_vars(box: dict, values: dict) -> tuple[int, str]:
    cmd = f"python3 - {shlex.quote(json.dumps(values))} <<'PY'\n{SET_VARS}\nPY"
    return run_on(box, cmd, timeout=60)


def show(box: dict, cat: dict) -> int:
    carried = list(box.get("services") or [])
    rows = switchable(cat)
    print(f"{label(box)} carries: {', '.join(carried) or 'nothing listed'}")
    print(f"  {'':3} {'service':<18} {'maturity':<11} {'switched by':<16} title")
    for sid, row in sorted((cat.get("services") or {}).items()):
        if row.get("kind") != "box":
            continue
        how = "fleet apps" if sid in rows else ("release manifest" if is_frappe(box) else "needs a bench")
        print(f"  {'on ' if sid in carried else 'off'} {sid:<18} {row.get('maturity', '?'):<11} {how:<16} {row.get('title', '')}")
    return 0


def cmd_apps(a, inv):
    cat = load_catalog()
    box = select_boxes(inv, [a.id], False)[0]
    if not a.action:
        return show(box, cat)
    if not a.service:
        sys.exit("fleet: name the service: fleet apps ID enable|disable SERVICE")
    row = (cat.get("services") or {}).get(a.service)
    if not row:
        sys.exit(f"fleet: {a.service} is not in the catalog: nothing is offered that is not in it")
    if not row.get("switches") and not is_frappe(box):
        sys.exit(f"fleet: {a.service} is one of the business suite's apps and needs a bench, which {label(box)} does not carry")
    if not row.get("switches"):
        sys.exit(f"fleet: {a.service} is installed by the release manifest (the business suite's apps), not by a switch: it moves with a release and `fleet upgrade`")
    if box["mode"] == "push":
        sys.exit("fleet: offline box; set the switches on the box itself and run the role there")
    maturity = row.get("maturity", "candidate")
    if a.action == "enable":
        if maturity == "candidate":
            sys.exit(f"fleet: {a.service} is a candidate: identified, not forked or tested on the fleet's heads, so not offered")
        if maturity != "ready" and not a.anyway:
            sys.exit(f"fleet: {a.service} is {maturity}: offered case by case; --anyway with the owner's word")
        need = int(row.get("footprint_mb") or 0)
        if need:
            last = latest_checks(inv).get(box["id"]) or {}
            try:
                avail = int(last.get("ram_avail_mb"))
            except (TypeError, ValueError):
                sys.exit(f"fleet: no check of {box['id']} says how much memory is free (fleet check {box['id']} first); {a.service} needs {need} MB")
            if need > avail * (1 - FOOTPRINT_KEEP):
                sys.exit(f"fleet: {box['id']} has {avail} MB free and {a.service} needs {need} MB; a fifth of the free memory stays free, so this is refused (a larger box, or another service off)")
        values = dict(row["switches"])
    else:
        values = {k: False for k in row["switches"] if k.endswith("_enabled")} or {k: False for k in row["switches"]}
    from .upgrade import refuse_while_moving
    refuse_while_moving(box)                      # before any setting is written: a move between editions takes none
    rc, out = set_local_vars(box, values)
    if rc != 0:
        print(out)
        return 1
    print(f"== {box['id']}: local vars {out.strip()[-200:]}")
    role = row.get("role") or ""
    if role:
        if cmd_runrole(Namespace(id=box["id"], role=role, tags=None, vars=None), inv) != 0:
            print(f"fleet: the role run failed; the switches are set on {box['id']}, its service list is unchanged")
            return 1
    else:
        print(f"== {box['id']}: no role of this repository runs {a.service}: {row.get('then') or 'run the step the catalog row names'}")
    services = list(box.get("services") or [])
    if a.action == "enable" and a.service not in services:
        services.append(a.service)
    if a.action == "disable" and a.service in services:
        services.remove(a.service)
    set_field(inv, box, "services", services)
    log_action(f"apps {box['id']} {a.action} {a.service} switches={','.join(f'{k}={v}' for k, v in values.items())} role={role or '-'} anyway={a.anyway}")
    push(inv, quiet=True)
    print(f"{label(box)}: {a.service} {'on' if a.action == 'enable' else 'off (units stopped, data kept)'}; services: {', '.join(services) or 'none'}")
    return 0
