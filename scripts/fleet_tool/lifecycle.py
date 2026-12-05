"""Status follows the money and the operator: suspend, resume, dunning, offboard."""
from __future__ import annotations

import datetime as dt
import re
import shlex
import sys
from zoneinfo import ZoneInfo

from .checks import judge_receivables
from .config import OFFBOARD_DIR, is_frappe, label, log_action, save_inventory, select_boxes
from .site import push, site_get
from .transport import bench, release_run_on, rsync, run_on


def set_status(inv: dict, box: dict, status: str) -> None:
    for b in inv["boxes"]:
        if b["id"] == box["id"]:
            b["status"] = status
    save_inventory(inv)


def set_field(inv: dict, box: dict, key: str, value) -> None:
    for b in inv["boxes"]:
        if b["id"] == box["id"]:
            if value is None:
                b.pop(key, None)
            else:
                b[key] = value
    save_inventory(inv)


def maintenance_reload(box: dict) -> str:
    """gunicorn workers cache the site config: after flipping maintenance_mode, clear the cache
    and restart the web service (about ten seconds) or some workers keep answering the old way."""
    return "{ " + bench(box, f"--site {box['site']} clear-cache") + " >/dev/null; systemctl restart frappe-bench-frappe-web.service; }"


# Pausing and resuming restart the web service; a release run has stopped it on purpose.
BUSY = "a release run is in progress on this box: nothing was changed. Ask again when it has ended"


def suspend_box(inv: dict, box: dict, reason: str, cause: str | None = None) -> tuple[bool, str]:
    """Pause a box: its site read-only, status suspended. cause='unpaid' marks an automatic
    suspension so a payment can lift it. A pause sets the bench's maintenance mode. With Frappe's
    default for reads under maintenance the site is read-only: signed-in users can read,
    sign-ins and saves are refused."""
    if box["owner"] == "self":
        return False, "refusing to suspend one of our own boxes"
    if box["mode"] == "push":
        return False, "an offline box cannot be suspended from the hub (the agent does not apply status yet)"
    if release_run_on(box):
        return False, BUSY
    if not is_frappe(box):
        # no bench: the pause is the lease's restricted stage, applied at once by the box's own agent
        # and held until the hub lifts it — the management off, the reading on
        rc, out = run_on(box, f"/usr/local/sbin/fleet-agent lease --suspend {shlex.quote(reason or cause or 'operator')}", timeout=120)
        if rc == 127:
            return False, "the agent is not on this box: fleet lease deploy " + box["id"]
        if rc == 2 or (rc == 0 and "paused at the hub's request" not in out):
            return False, "the agent on this box predates the pause on demand: fleet lease deploy " + box["id"]
        if rc == 3:
            return False, "the box's agent says it carries a bench: its record says otherwise (platform in the inventory, then fleet lease deploy " + box["id"] + ")"
        if rc in (124, 255):
            return False, f"the box did not answer in time (or ssh failed): whether the pause took is not known; fleet check {box['id']} says what it holds"
        if rc != 0:
            # the agent wrote the pause and nginx did not take it (or nothing on the box reads the file):
            # the pages are unchanged, so the record is not changed either
            return False, "the pause did not take on the box: " + (out.strip().splitlines() or ["the agent said nothing"])[-1][-220:]
        set_status(inv, box, "suspended")
        set_field(inv, box, "suspended_for", cause)
        log_action(f"suspend {box['id']} reason={reason!r} cause={cause or 'operator'} (agent)")
        return True, f"{label(box)} paused: its management is off, the reading continues. Reason: {reason or '-'}"
    # All or nothing: a flag left on behind a failed restart would sit under status "active",
    # which nothing lifts afterwards. It is taken back, unless it was already on before this
    # command (the lease's last step, an operator's own), which is not this command's to undo.
    read_flag = "import json,sys;print(int(bool(json.load(open(sys.argv[1])).get('maintenance_mode'))))"
    conf = f"{box['bench']}/sites/{box['site']}/site_config.json"
    off = bench(box, f"--site {box['site']} set-maintenance-mode off") + " && " + maintenance_reload(box)
    rc, out = run_on(box, f"was=$(python3 -c {shlex.quote(read_flag)} {shlex.quote(conf)} 2>/dev/null); "
                     + bench(box, f"--site {box['site']} set-maintenance-mode on") + " && " + maintenance_reload(box)
                     # the hub's mark: the box's agent never lifts a maintenance mode the hub set
                     + " && mkdir -p /var/lib/fleet && touch /var/lib/fleet/hub-paused"
                     + ' || { [ "$was" = 1 ] || { ' + off + "; } >/dev/null 2>&1; false; }")
    if rc != 0:
        return False, out[-300:]
    set_status(inv, box, "suspended")
    set_field(inv, box, "suspended_for", cause)
    log_action(f"suspend {box['id']} reason={reason!r} cause={cause or 'operator'}")
    return True, f"{label(box)} paused: read-only, nothing can be saved and nobody new can sign in. Reason: {reason or '-'}"


def resume_box(inv: dict, box: dict, why: str = "") -> tuple[bool, str]:
    if release_run_on(box):
        return False, BUSY
    if is_frappe(box):
        rc, out = run_on(box, "rm -f /var/lib/fleet/hub-paused; " + bench(box, f"--site {box['site']} set-maintenance-mode off") + " && " + maintenance_reload(box))
    else:
        rc, out = run_on(box, "/usr/local/sbin/fleet-agent lease --resume", timeout=120)
        if rc in (124, 255):
            return False, f"the box did not answer in time (or ssh failed): whether the lift took is not known; fleet check {box['id']} says what it holds"
        if rc == 1:
            return False, "the lift did not take on the box: " + (out.strip().splitlines() or ["the agent said nothing"])[-1][-220:]
    if rc != 0:
        return False, out[-300:]
    set_status(inv, box, "active")
    set_field(inv, box, "suspended_for", None)
    log_action(f"resume {box['id']} {why}".rstrip())
    return True, f"{label(box)} resumed"


def cmd_suspend(a, inv):
    box = select_boxes(inv, [a.id], False)[0]
    ok, msg = suspend_box(inv, box, a.reason)
    print(msg)
    if ok:
        push(inv, quiet=True)
        print((f"Check: {box['reach']['http']}/ still opens for whoever is signed in; saving anything, and signing in, are refused" if is_frappe(box)
               else f"Check: {box['reach']['http']}/ still serves the reading; {box['reach']['http']}/admin answers with the paused page")
              + f"\nUndo:  fleet resume {box['id']}")
    return 0 if ok else 1


def cmd_resume(a, inv):
    box = select_boxes(inv, [a.id], False)[0]
    ok, msg = resume_box(inv, box)
    print(msg)
    if ok:
        push(inv, quiet=True)
        print(f"Check: fleet check {box['id']}")
    return 0 if ok else 1


def apply_dunning(inv: dict, results: dict[str, dict], apply: bool, quiet: bool = True) -> list[str]:
    """Status follows the money: active -> grace while an invoice is overdue, back to active when
    paid; past the grace, suspend when apply is on (auto_suspend in the inventory, or --apply),
    and lift an automatic suspension once paid. Returns the human lines."""
    lines = []
    for b in list(inv["boxes"]):
        r = results.get(b["id"])
        if not r or b["owner"] == "self" or b["status"] == "offboarded":
            continue
        days = int(r.get("overdue_days") or 0)
        grace = int(b.get("grace_days") or 0)
        if days > 0 and b["status"] == "active":
            set_status(inv, b, "grace"); log_action(f"dunning {b['id']} -> grace ({days} d overdue)")
            lines.append(f"{label(b)}: overdue {days} d -> grace")
        elif days == 0 and b["status"] == "grace":
            set_status(inv, b, "active"); log_action(f"dunning {b['id']} -> active (paid)")
            lines.append(f"{label(b)}: paid -> active")
        elif days == 0 and b["status"] == "suspended" and b.get("suspended_for") == "unpaid":
            if apply:
                ok, msg = resume_box(inv, b, "(paid; automatic)")
                lines.append(f"{label(b)}: paid -> {msg if ok else 'resume FAILED ' + msg}")
            else:
                lines.append(f"{label(b)}: paid; was suspended for non-payment: fleet resume {b['id']}")
        if days > grace and b["status"] in ("active", "grace"):
            if apply:
                ok, msg = suspend_box(inv, b, f"unpaid {days} d past due, grace {grace} d", cause="unpaid")
                lines.append(f"{label(b)}: {msg if ok else 'suspend FAILED ' + msg}")
            else:
                lines.append(f"{label(b)}: {days} d past due, grace {grace} d over -> would suspend (fleet dunning --apply)")
    if not quiet:
        print("\n".join(lines) if lines else "nothing overdue")
    return lines


def cmd_dunning(a, inv):
    rec = site_get("fleet_ops.api.receivables")
    if rec is None:
        # "no answer" is not "everybody paid": lifting a grace or a suspension on silence would
        # undo the ledger for a night. Change nothing and say so.
        print("the fleet site did not answer: nothing is known about payments tonight, nothing was changed")
        log_action("dunning skipped: the fleet site did not answer")
        return 1
    catalog = {"_receivables": rec}
    if not rec:
        print("no receivables (no invoices)")
    results = {}
    for b in inv["boxes"]:
        res = {"findings": []}
        judge_receivables(b, res, catalog, lambda level, code, msg, _r=res: _r["findings"].append({"level": level, "code": code, "message": msg}))
        results[b["id"]] = res
        if res["findings"]:
            print(f"{label(b)}: {res['findings'][0]['message']}")
    apply = a.apply or (a.auto and bool(inv.get("auto_suspend")))   # --auto: the timer's run, bound by the inventory's switch
    lines = apply_dunning(inv, results, apply=apply, quiet=True)
    print("\n".join(lines) if lines else "nothing to change")
    if lines and (a.apply or a.auto):
        push(inv, quiet=True)
    return 0


WIPE_DAYS = 30          # after offboarding: the site is dropped from the box once this many days have run
COPY_KEPT_DAYS = 365    # the hub's copy of the final backup is kept this long, then deleted

RESTORE_NOTE = ("Contents: the newest *-database.sql.gz, *-files.tar, *-private-files.tar and the site_config backup.\n"
                "Restore on any Frappe bench with the same app set:\n"
                "  bench new-site <site> ; bench --site <site> restore <db>.sql.gz --with-public-files <files.tar> --with-private-files <private.tar>\n")

RESTORE_NOTE_IIAB = ("Restore, on a box that carries the distribution without a bench: stop the services the box's catalog rows name,\n"
                     "  for f in box-data-*.tar.gz; do tar -xzpf \"$f\" -C /; done   (oldest first, newest last: the data paths go back\n"
                     "  where they were, as the newest copy left them), then for each <db>.sql.gz:\n"
                     "  zcat <db>.sql.gz | mysql <db>; start the services again. The content the box serves (library files,\n"
                     "  courses, tiles) is downloaded again, not restored from here.\n")


def box_bundle(box: dict, dest, what: str) -> tuple[int, str]:
    """A dated bundle of a box without a bench, pulled to the hub: the agent's copy of the data
    paths and databases its rows name, made now, then today's copy folder pulled under `dest`."""
    dest.mkdir(parents=True, exist_ok=True)
    print(f"== {box['id']}: {what} of its data paths and databases")
    rc, out = run_on(box, "/usr/local/sbin/fleet-agent backup && ls -td /library/backups/box/20*/ | head -1", timeout=3600)
    if rc != 0:
        return rc, ("the agent is not on this box: fleet lease deploy " + box["id"]) if rc == 127 else out[-300:]
    newest = out.strip().splitlines()[-1] if out.strip() else ""
    if not re.fullmatch(r"/library/backups/box/20\d\d-\d\d-\d\d/?", newest):
        return 1, f"no dated copy on the box after the backup: {out.strip()[-200:]}"
    src = newest.rstrip("/") + "/" if box.get("local") else f"{box['ssh_user']}@{box['reach']['ssh']}:{newest.rstrip('/')}/"
    rc, err = rsync(src, str(dest))
    if rc:
        sys.exit(f"fleet: rsync of the {what} failed: {err[-200:]}")
    return 0, ""


def site_bundle(box: dict, dest, what: str) -> tuple[int, str]:
    """A dated bundle of the box's site, pulled to the hub: a fresh backup with files on the box,
    then its backup folder copied under `dest`. The same bundle serves a customer's export and the
    offboarding; `what` names it in the messages. A box without a bench hands over its agent's copy."""
    if not is_frappe(box):
        return box_bundle(box, dest, what)
    dest.mkdir(parents=True, exist_ok=True)
    print(f"== {box['id']}: {what} with files")
    rc, out = run_on(box, bench(box, f"--site {box['site']} backup --with-files"), timeout=1800)
    if rc != 0:
        return rc, out
    bdir = f"{box['bench']}/sites/{box['site']}/private/backups/"
    src = bdir if box.get("local") else f"{box['ssh_user']}@{box['reach']['ssh']}:{bdir}"
    rc, err = rsync(src, str(dest))
    if rc:
        sys.exit(f"fleet: rsync of the {what} failed: {err[-200:]}")
    return 0, ""


def cmd_export(a, inv):
    """A customer's data, on request, without touching the box: the terms promise the bundle
    within days of the request; this makes it in minutes."""
    box = select_boxes(inv, [a.id], False)[0]
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = OFFBOARD_DIR / box["id"] / f"{stamp}-export"
    rc, out = site_bundle(box, dest, "export")
    if rc != 0:
        print(out)
        return 1
    (dest / "README.txt").write_text(
        f"Export for {box['business']} ({box['host']}) taken {stamp}, at the customer's request.\n"
        + RESTORE_NOTE
        + "Hand this folder to the customer on the medium the terms name; the box and its subscription are unchanged.\n")
    log_action(f"export {box['id']} bundle={dest}")
    print(f"export at {dest}\n{box['id']} unchanged: the bundle is the customer's copy, not a step of any lifecycle.")
    return 0


def fleet_today(inv: dict) -> dt.date:
    """Today in the fleet's zone (inventory defaults): the date the digest counts from."""
    return dt.datetime.now(ZoneInfo(inv["defaults"].get("timezone") or "UTC")).date()


def cmd_offboard(a, inv):
    box = select_boxes(inv, [a.id], False)[0]
    if box["owner"] == "self":
        sys.exit("fleet: refusing to offboard one of our own boxes")
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = OFFBOARD_DIR / box["id"] / stamp
    rc, out = site_bundle(box, dest, "final backup")
    if rc != 0:
        print(out)
        return 1
    today = fleet_today(inv)
    wipe_due, copy_kept_until = today + dt.timedelta(days=WIPE_DAYS), today + dt.timedelta(days=COPY_KEPT_DAYS)
    (dest / "HANDOVER.txt").write_text(
        f"Offboarding backup for {box['business']} ({box['host']}) taken {stamp}.\n"
        + (RESTORE_NOTE if is_frappe(box) else RESTORE_NOTE_IIAB)
        + "Hand this folder to the customer on the medium agreed in the contract.\n"
        f"Retention: the site is dropped from the box on {wipe_due} ({WIPE_DAYS} days after offboarding); this copy is kept until {copy_kept_until}, then deleted.\n")
    set_status(inv, box, "offboarded")
    set_field(inv, box, "offboarded_at", today.isoformat())
    set_field(inv, box, "wipe_due", wipe_due.isoformat())
    log_action(f"offboard {box['id']} backup={dest} wipe_due={wipe_due}")
    print(f"backup at {dest}\n{box['id']} marked offboarded in the inventory; wipe due {wipe_due}, the hub's copy kept until {copy_kept_until}.")
    wipe = (f"  ssh {box['ssh_user']}@{box['reach']['ssh']} \"sudo -u frappe -H bash -lc 'cd {box['bench']} && bench drop-site {box['site']} --force'\"\n" if is_frappe(box)
            else f"  on the box: stop the services its rows name, remove the data paths they name (fleet apps {box['id']} lists the rows) and /library/backups/box\n")
    print(f"Wipe is a manual step, on or after {wipe_due}, once the customer has confirmed receipt in writing:\n" + wipe
          + "  then remove the box from /etc/iiab/fleet.yml and /etc/iiab/fleet-backup.conf, and its monitors.\n"
          "  The digest names this box every night until it is removed.")
    push(inv, quiet=True)
    return 0


def retention_lines(inv: dict, today: dt.date | None = None) -> list[str]:
    """What the digest says about offboarded boxes still in the inventory: the wipe due, or
    overdue, until the box is removed. Nothing for a fleet with no such box."""
    today = today or fleet_today(inv)
    rows = []
    for b in sorted(inv["boxes"], key=lambda b: (b["canary_rank"], b["id"])):
        if b.get("status") != "offboarded":
            continue
        due = b.get("wipe_due")
        if not due:
            rows.append(f"{label(b)} offboarded, wipe date not recorded: drop the site when the customer has confirmed receipt, then remove the box")
            continue
        d = dt.date.fromisoformat(due)
        if today < d:
            rows.append(f"{label(b)} offboarded, wipe due {due} ({(d - today).days} d)")
        else:
            rows.append(f"{label(b)} offboarded, WIPE DUE since {due}: drop the site, then remove the box")
    return [f"Retention: {'; '.join(rows)}"] if rows else []
