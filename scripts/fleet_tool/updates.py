"""`fleet updates`: whether each machine really has the security updates of its distribution. One line per
machine: the PHP build it runs, whether php-fpm started after that build came, the security updates that wait
and whether a restart is needed. The probe reads it from the lists apt keeps on the machine, so the nightly
check judges the same facts with the same words."""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
from zoneinfo import ZoneInfo

from .config import label, paint, select_boxes
from .transport import run_on

LIST_DAYS = 7      # the distribution writes its security list again most days: an older one was not fetched
UPDATE_DAYS = 3    # the automatic updates run every night
NIGHT_H = 30       # a night and its margin: after that, "the next one brings it" is no longer a promise
PHP = ("package", "build", "newer", "stays", "state", "at_boot", "started", "came", "replaced")


def php_of(raw: dict) -> list[dict]:
    """The probe's php= entries, one for each php-fpm on the machine (or its php command)."""
    return [dict(zip(PHP, entry.split("|"), strict=False)) for entry in (raw.get("php") or "").split() if entry.count("|") == len(PHP) - 1]


def hours(value) -> int | None:
    return int(value) if str(value).isdigit() else None


def judge_updates(box: dict, raw: dict, f) -> None:
    """The findings of the check. An update that came out since the last automatic run is no fault: tonight's
    brings it. One that the last run left behind is. A practice machine that was off has nothing to answer for."""
    level = "INFO" if box.get("vm") else "WARN"
    if not raw.get("security_updates"):
        if raw.get("os_release"):              # a probe from before these readings sends neither
            f(level, "updates", "apt could not be read on this box, so nothing says which security updates wait: apt-get check on the box says why")
        return
    age, ran, left = hours(raw.get("security_list_h")), hours(raw.get("auto_update_h")), hours(raw.get("security_left")) or 0
    late = "" if ran is not None and ran <= NIGHT_H else "no automatic update has ended well " + ("yet" if ran is None else f"for {ran} hours")
    for php in php_of(raw):
        if php["newer"]:
            why = {"hold": f"apt is told to keep it (on the box: apt-mark unhold {php['package']})", "left": "the last automatic update left it"}.get(php["stays"]) or late
            f(level if why else "INFO", "php", f"{php['package']} {php['build']} is behind the security build {php['newer']}: {why or 'the next automatic update brings it'}")
        elif php["stays"] == "foreign":
            f(level, "php", f"{php['package']} {php['build']} comes from no source of the distribution, so its security updates do not reach it")
        if php["replaced"]:
            files = sorted(php["replaced"].split(","), key=lambda name: not name.startswith("php-fpm"))      # the program itself first
            some = ", ".join(files[:3]) + (f" and {len(files) - 3} more" if len(files) > 3 else "")
            f(level, "php", f"{php['package']} still runs files that an update replaced ({some}): on the box, systemctl restart {php['package']}")
        if php["at_boot"] == "enabled" and php["state"] != "active":
            f(level, "php", f"{php['package']} is {php['state'] or 'in no state systemd knows'}")
    if raw["security_updates"] == "no list":
        f(level, "updates", "apt on this box has no list of security updates, so none come: its sources name none, or the list was never fetched")
        return
    waiting = hours(raw["security_updates"])
    if waiting:
        f(level if left or late else "INFO", "updates", f"{waiting} security update{'s' if waiting > 1 else ''} waiting: "
          + (f"the last automatic update left {left}, and /var/log/unattended-upgrades on the box says why" if left else late or "the next automatic update brings what is new"))
    unreleased = "development branch" in (raw.get("os_release") or "")       # its security list is not written until it is out
    if age is not None and age > LIST_DAYS * 24 and not unreleased:
        f(level, "updates", f"the list of security updates on this box is {age // 24} days old, so a newer one may be missed: apt update on the box says why")
    if ran is None or ran > UPDATE_DAYS * 24:
        f(level, "updates", "the automatic updates " + ("have never ended well" if ran is None else f"last ended well {ran // 24} days ago")
          + ": systemctl status apt-daily-upgrade on the box says why")


def fpm_words(php: dict, tz: ZoneInfo) -> str:
    """Whether php-fpm started after its build came."""
    if not php["package"].endswith("-fpm"):
        return "no php-fpm"
    if php["state"] != "active":
        return "off" if php["at_boot"] != "enabled" else php["state"] or "?"
    started, came = hours(php["started"]), hours(php["came"])
    if not started or not came:
        return "?"
    day = f"{dt.datetime.fromtimestamp(started, tz):%-d %b}"
    if started >= came:
        return f"after it, {day}"
    return f"BEFORE it, {day}" if php["replaced"] else f"reloaded after it, up since {day}"


def read(box: dict) -> tuple[dict | None, str]:
    """(what the machine says, "") or (None, why it was not read)."""
    from .checks import latest_report, parse_probe, probe_command
    if box["mode"] == "push":
        report = latest_report(box) or {}
        raw = report.get("raw") or {}
        if report.get("error"):
            return None, f"the fleet site did not answer: {str(report['error'])[:80]}"
        if not raw.get("os_release"):
            return None, "its last report does not say (its agent is older, or it never reported)"
        when = dt.datetime.fromisoformat(str(report.get("checked_at") or "1970-01-01T00:00:00Z").replace("Z", "+00:00"))
        old = (dt.datetime.now(dt.timezone.utc) - when.replace(tzinfo=when.tzinfo or dt.timezone.utc)).total_seconds() / 3600
        return (raw, "") if old < float(box.get("heartbeat_sla_hours") or 30) else (None, f"its last report is {old:.0f} hours old")
    if box.get("vm"):
        from .vm import OFF_STATES, vm_state
        if vm_state(box) in OFF_STATES:
            return None, "off, a practice machine"
    rc, out = run_on(box, probe_command("", "", "1970-01-01 00:00:00", [], []), timeout=100)
    raw = parse_probe(out, [])
    if "uptime_s=" not in out:
        return None, "no answer: " + ((out.strip().splitlines() or [f"ssh exit {rc}"])[-1]).strip()[:120]
    return raw, ""


def cmd_updates(a, inv) -> int:
    machines: dict[str, dict] = {}        # two records can be one machine, as the hub's own and its shop's
    for box in select_boxes(inv, a.ids, not a.ids):
        machines.setdefault("local" if box.get("local") else box["reach"]["ssh"], box)
    boxes = list(machines.values())
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(read, boxes))
    rows, notes, look, unread = [], [], [], []
    for box, (raw, why) in zip(boxes, answers, strict=True):
        name = label(box)
        if raw is None:
            rows.append((name, why))
            unread += [] if why.startswith("off,") else [box["id"]]
            continue
        findings: list[tuple[str, str]] = []
        judge_updates(box, raw, lambda level, _code, message, to=findings: to.append((level, message)))
        notes += [f"  {paint(f'{level:<5}', 'yellow' if level == 'WARN' else 'dim')} {name}: {message}" for level, message in findings]
        php, tz = php_of(raw), ZoneInfo(box.get("timezone") or "UTC")
        why = (raw.get("reboot_for") or "").strip(",")
        runs, newest = raw.get("kernel_running"), raw.get("kernel_newest")
        restart = f"needed{f' ({why})' if why else ''}" if raw.get("reboot_required") == "1" or (runs and newest and runs != newest) else "no"
        if restart != "no" or any(level == "WARN" for level, _ in findings) or any(p["newer"] for p in php):
            look.append(box["id"])
        elif not raw.get("security_updates"):       # a practice machine: said, and no warning
            unread.append(box["id"])
        rows.append((name, raw.get("os_release") or "?", " + ".join(p["build"] + (" BEHIND" if p["newer"] else "") for p in php) or ("none" if raw.get("php") else "?"),
                     " + ".join(fpm_words(p, tz) for p in php) or "-", raw.get("security_updates") or "not read", restart))
    head = ("box", "system", "PHP build", "php-fpm started", "security updates waiting", "restart")
    wide = [max(len(r[i]) for r in [head, *(r for r in rows if len(r) == len(head))]) for i in range(len(head))]
    wide[0] = max(len(r[0]) for r in [head, *rows])
    for row in (head, *rows):
        print("  ".join(cell.ljust(width) for cell, width in zip(row, wide, strict=False)).rstrip())
    print(*(["", *notes] if notes else []), sep="\n")
    said = f"UPDATES-LOOK {','.join(look)}" if look else f"UPDATES-UNREAD {','.join(unread)}" if unread else "UPDATES-OK"
    print(paint(said, "green" if said == "UPDATES-OK" else "red") + (f" (not read: {','.join(unread)})" if look and unread else ""))
    return 0
