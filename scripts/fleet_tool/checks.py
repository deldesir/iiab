"""The check: raw metrics of a box, their evaluation into levelled findings, the digest, and the read-only commands (check, digest, status, list, tailnet)."""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import shlex
import sys
import time
from fnmatch import fnmatch
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import (CATALOG, HUB_BACKUPS, INVENTORY, LEVELS, SCRIPTS, STATE, frozen, is_frappe, label, load_catalog, monitored_units, paint, parse_conf,
                     select_boxes, state, targets_of)
from .keys import held as owner_keys_held, judge as judge_root_keys
from .releases import heads_of, manifest_apps, read_manifest
from .editions import digest_lines as edition_digest_lines, judge_edition
from .site import kuma_heartbeats, latest_report, load_push_conf, push, site_get
from .state import latest_check, latest_checks, write_check
from .updates import judge_updates
from .transport import box_http_code, http_code, local_addresses, rdap_fetch, run_local, run_on, scp_to, tailscale_status, tls_days_left


def domain_info(host: str) -> dict:
    """Registrar and expiry via RDAP, cached a day (failures cache too)."""
    cache = STATE / "rdap"
    cache.mkdir(parents=True, exist_ok=True)
    f = cache / f"{host}.json"
    if f.exists() and time.time() - f.stat().st_mtime < 86400:
        return json.loads(f.read_text())
    tld = host.rsplit(".", 1)[-1]
    out = {"registrar": None, "expiry": None, "days_left": None}
    for url in (f"https://rdap.org/domain/{host}", f"https://rdap.nic.{tld}/domain/{host}"):
        j = rdap_fetch(url)
        if j is None:   # one registry server failing is normal; the next one is tried
            continue
        exp = next((e.get("eventDate") for e in j.get("events", []) if e.get("eventAction") == "expiration"), None)
        reg = None
        for ent in j.get("entities", []):
            if "registrar" in (ent.get("roles") or []):
                reg = next((v[3] for v in (ent.get("vcardArray") or [None, []])[1] if v and v[0] == "fn"), None)
                break
        if exp:
            d = dt.datetime.fromisoformat(exp.replace("Z", "+00:00"))
            out = {"registrar": reg, "expiry": d.date().isoformat(), "days_left": (d - dt.datetime.now(dt.timezone.utc)).days}
            break
    f.write_text(json.dumps(out))
    return out


_BACKUP_BOX: dict | None = None   # the box running fleet-backup-mail when it is not this machine


# What makes a night's copy of a machine, by the name of its file. The hub's own export is two files, and a copy
# only once both are there: it is as old as the older of the newest two.
COPIES = ("*-database*.sql.gz", "box-data-*.tar.gz", "control-plane-export-*.tar.gpg")
EXPORT_FILES = ("control-plane-records-*.tar.gpg", "control-plane-rest-*.tar.gpg")


def newest_copy(files: list[tuple[float, str]]) -> float | None:
    """When the newest whole copy among (time, file name) was made."""
    def newest(*patterns: str) -> float | None:
        return max((t for t, name in files if any(fnmatch(name, p) for p in patterns)), default=None)
    export = [newest(p) for p in EXPORT_FILES]
    return max((t for t in (newest(*COPIES), None if None in export else min(export)) if t is not None), default=None)


def hub_backup_age_hours(host: str) -> float | None:
    d, now = HUB_BACKUPS / host, time.time()
    if d.is_dir():
        files = [(f.stat().st_mtime, f.name) for sub in d.iterdir() if sub.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", sub.name) for f in sub.iterdir()]
    elif _BACKUP_BOX:
        _, out = run_on(_BACKUP_BOX, f"find {d} -mindepth 2 -maxdepth 2 -type f -printf '%T@ %f\\n' 2>/dev/null; echo NOW $(date +%s)")
        rows = [ln.split(" ", 1) for ln in out.splitlines() if re.match(r"(\d+(\.\d+)?|NOW) \S", ln)]
        now = next((float(r[1]) for r in rows if r[0] == "NOW"), 0)         # by its own clock
        files = [(float(t), name) for t, name in rows if t != "NOW"] if now else []
    else:
        return None
    newest = newest_copy(files)
    return None if newest is None else round((now - newest) / 3600, 1)


# What the hub that stands by last restored, as it said itself (fleet-backup-give records): the export's stamp, how it went, when.
STANDBY_HAS = "standby-has"
STANDBY_HOURS = 50      # two nights, and the time an export and its import take


def standby_notes() -> list[str]:
    """What the digest says of the hub that stands by: nothing while it holds the records of last night or the one before, or when there
    is none. It is off its owner's mind until the day it is needed, so its own word is the only sign that it still follows."""
    try:
        stamp, how, _ = (STATE / STANDBY_HAS).read_text().split()
        made = dt.datetime.strptime(stamp, "%Y%m%d-%H%M%S").astimezone()        # the export's name carries this machine's own time
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return [f"the second hub: {STATE / STANDBY_HAS} cannot be read"]
    hours = (dt.datetime.now().astimezone() - made).total_seconds() / 3600
    if hours < -24:
        return [f"the second hub says it has records of {made:%a %d %b %Y}, a day still to come: look at both machines' clocks"]
    if hours > STANDBY_HOURS:
        return [f"the second hub has the records of {made:%a %d %b}, {fmt_age(hours)} old: on it, journalctl -u fleet-records (when there is no second hub any more: rm {STATE / STANDBY_HAS})"]
    return [f"the second hub restored the records of {made:%a %d %b} with warnings: on it, journalctl -u fleet-records"] if how != "whole" else []


PROBE = SCRIPTS / "fleet-probe"   # the box-side probe, one file for the hub's check and fleet-agent
PROBE_KEYS = ("targets", "failed_units", "failed_list", "errorlog_rows_today", "open_shifts", "hotel_business_date", "disk_free_gb",
              "ram_avail_mb", "load1", "box_backup_age_h", "maintenance_mode", "uptime_s", "reboot_required", "kernel_running", "kernel_newest", "lease", "root_keys", "root_key_lines", "other_root_keys",
              "iiab_release", "content_root", "content_mount", "content_free_gb", "iiab_edition", "edition_line", "edition_until", "edition_commit",
              "edition_moving", "edition_hold", "iiab_commit", "python_version", "hardening",
              "reboot_for", "os_release", "php", "security_updates", "security_left", "security_list_h", "auto_update_h")
PROBE_DEFAULTS = {"lease": "", "targets": "", "failed_list": "", "hotel_business_date": "", "reboot_required": "0", "kernel_running": "", "kernel_newest": "",
                  "iiab_release": "", "content_root": "", "content_mount": "", "content_free_gb": "", "iiab_edition": "", "edition_line": "",
                  "edition_until": "", "edition_commit": "", "edition_moving": "", "edition_hold": "", "iiab_commit": "", "python_version": "", "hardening": "",
                  "reboot_for": "", "os_release": "", "php": "", "security_updates": "", "security_left": "", "security_list_h": "", "auto_update_h": ""}


def probe_command(bench: str, site: str, since: str, units: list[str], targets: list[str]) -> str:
    """The probe's text with its parameters set in front of it: one command for run_on. A box
    without a bench is sent an empty B, and the probe then leaves the bench's questions unasked."""
    params = {"B": bench, "S": site, "SINCE": since, "TARGETS": " ".join(targets), "UNITS": " ".join(units)}
    return "; ".join(f"{k}={shlex.quote(v)}" for k, v in params.items()) + "\n" + PROBE.read_text()


def parse_probe(out: str, units: list[str]) -> dict:
    """The probe's key=value lines as the check's raw metrics; a missing line reads as unknown."""
    kv = {}
    for line in out.splitlines():
        k, _, v = line.partition("=")
        kv[k.strip()] = v.strip()
    raw = {k: kv.get(k, PROBE_DEFAULTS.get(k, "?")) or PROBE_DEFAULTS.get(k, "?") for k in PROBE_KEYS}
    raw["monitor_units"] = dict(zip(units, [u for u in kv.get("units", "").split(",") if u])) if units else {}
    from .editions import edition_name           # a box stamped before the rename reports iiab-YYYY.MM: read under its current name
    raw["iiab_edition"] = edition_name(raw["iiab_edition"])
    return raw


def collect_pull(box: dict, catalog: dict) -> dict:
    """Raw metrics of a box the hub can reach. Severity is decided in evaluate().

    The probe is also the reachability step: it answers on any box the hub can ssh into, bench or
    no bench, and a box that cannot answer it is unreachable whatever it carries. The bench's app
    heads are read after it, and only where there is a bench; a bench that does not answer on a
    Frappe box is a finding of its own, not a box nothing is known about."""
    tz = ZoneInfo(box.get("timezone") or "UTC")
    since = dt.datetime.now(tz).strftime("%Y-%m-%d 00:00:00")
    units, targets = monitored_units(box, catalog), targets_of(box)
    raw: dict = {"platform": box.get("platform") or "frappe", "target_names": targets}
    rc, out = run_on(box, probe_command(box.get("bench") or "", box.get("site") or "", since, units, targets))
    if "uptime_s=" not in out:
        raw["unreachable"] = True
        raw["unreachable_why"] = ((out.strip().splitlines() or [f"ssh exit {rc}"])[-1]).strip()[:160]
        if box.get("vm"):
            from .editions import left_on_mark
            from .vm import OFF_STATES, vm_state
            raw["vm_state"] = vm_state(box)
            if raw["vm_state"] in OFF_STATES:     # stopped since: the record of why it was left on has served
                left_on_mark(box).unlink(missing_ok=True)
            elif left_on_mark(box).exists():      # suspended, or not to be read: the record still says why it was left
                raw["practice_left_on"] = left_on_mark(box).read_text().strip()[:300]
        return raw
    raw.update(parse_probe(out, units))
    if box.get("vm"):                             # a rehearsal that did not finish left it on: said while it runs
        from .editions import left_on_mark
        mark = left_on_mark(box)
        if mark.exists():
            raw["practice_left_on"] = mark.read_text().strip()[:300]
    if is_frappe(box):
        raw["heads"] = heads_of(box)
        if not raw["heads"]:
            raw["bench_unreadable"] = True
    # the pipeline's off-box snapshot copy: second-brain-offsite.conf (OFFSITE_HOST, OFFSITE_DIR) lives on
    # the box that runs the assistant; the copy may sit on this machine or on another box
    if "whatsapp-assistant" in box["services"]:
        rc, out = run_on(box, "cat /etc/iiab/second-brain-offsite.conf 2>/dev/null")
        oc = parse_conf(out) if rc == 0 else {}
        if oc.get("OFFSITE_HOST"):
            # values read from a box's file: validated and quoted before they become a command elsewhere
            host, odir = oc["OFFSITE_HOST"], oc.get("OFFSITE_DIR", "/library/backups/hub-offsite")
            if not re.fullmatch(r"[A-Za-z0-9.:-]+", host) or not re.fullmatch(r"/[\w./-]+", odir):
                raw["offsite_copy_age_h"] = "invalid offsite configuration"
                raw["offsite_host"] = host[:40]
            else:
                target = {"ssh_user": "root", "reach": {"ssh": host}, "local": host in local_addresses()}
                rc, out = run_on(target,
                                 f"f=$(ls -t {shlex.quote(odir)}/second-brain-*.tar.gpg 2>/dev/null | head -1); [ -n \"$f\" ] && echo $(( ($(date +%s) - $(stat -c %Y \"$f\")) / 3600 )) || echo none")
                raw["offsite_copy_age_h"] = out.strip() if rc == 0 else "unreachable"
                raw["offsite_host"] = host
    # HTTP probes from the catalog
    base = box["reach"]["http"].rstrip("/")
    probes = []
    for sid in box["services"]:
        svc = catalog["services"].get(sid) or {}
        if svc.get("kind") == "box":
            probes += [dict(p, service=sid) for p in (svc.get("probes") or [])]
        if svc.get("kind") == "hub":
            probes += [dict(p, service=sid, hub=True) for p in (svc.get("hub_probes") or [])]
    seen, raw["http"], raw["probes"] = set(), {}, []
    for p in probes:
        url = p.get("url") or f"{base}{p['path']}"
        if url in seen:
            continue
        seen.add(url)
        code = box_http_code(box, url) if p.get("hub") else http_code(url)
        raw["http"][p.get("path") or url] = code
        raw["probes"].append({"url": url, "code": code, "expect": str(p.get("expect", 200)), "critical": bool(p.get("critical", True)), "service": p["service"]})
    if box["connectivity"] == "public":
        raw["tls_days_left"] = tls_days_left(box["host"])
        dom = domain_info(box["host"])
        raw["domain_registrar"], raw["domain_expiry"], raw["domain_days_left"] = dom["registrar"], dom["expiry"], dom["days_left"]
    raw["hub_backup_age_h"] = hub_backup_age_hours(box["host"])
    return raw


def evaluate(box: dict, raw: dict, inv: dict, catalog: dict) -> dict:
    """Turn raw metrics into levelled findings and a status. Shared by pull and push modes."""
    F: list[dict] = []

    def f(level, code, msg):
        F.append({"level": level, "code": code, "message": msg})

    res = {"id": box["id"], "host": box["host"], "role": box["role"], "connectivity": box["connectivity"], "mode": box["mode"],
           "platform": box.get("platform") or "frappe", "status_inventory": box["status"], "services": box["services"],
           "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "release_current": inv.get("current_release") or ""}
    res.update({k: v for k, v in raw.items() if k != "findings"})
    suspended = box["status"] == "suspended"
    judge_lease(dict(raw, id=box["id"]), f, suspended)
    judge_root_keys(box, raw, inv, f)
    mine = owner_keys_held(box, raw, inv)
    if mine is not None:
        res["owner_keys"] = mine                     # names only, for the console
    from .vm import vm_host, vm_of, where
    if raw.get("unreachable") and box.get("vm") and raw.get("vm_state") == "Stopped":
        f("INFO", "practice", f"a practice box, off between rehearsals (its VM {vm_of(box)} is {raw['vm_state'].lower()} {where(box)}):"
                              " fleet edition rehearse starts it")
    elif raw.get("unreachable") and box.get("vm") and raw.get("vm_state") == "Suspended":
        f("WARN", "practice", f"a practice box whose VM {vm_of(box)} is suspended {where(box)}: a run inside it is frozen, not ended;"
                              f" multipass start {vm_of(box)} and look at it (fleet check {box['id']}) before a rehearsal")
    elif raw.get("unreachable") and box.get("vm") and vm_host(box) and not raw.get("vm_state"):
        f("WARN", "practice", f"a practice box that does not answer, and its VM's host {vm_host(box)} could not be asked either (asleep, off,"
                              " or out of reach): whether its VM runs is not known; start it on its host before a rehearsal")
    elif raw.get("unreachable"):
        f("CRIT", "unreachable", "unreachable: " + (raw.get("unreachable_why") or "the box did not answer the probe over ssh")
          + (f" (its VM {vm_of(box)} {where(box)} is {raw.get('vm_state') or 'in a state the hub cannot read'})" if box.get("vm") else ""))
    if raw.get("practice_left_on"):
        from .vm import vm_of, where
        f("WARN", "practice", f"left on by a rehearsal that did not finish ({raw['practice_left_on']}): look at it, then"
                              f" multipass stop {vm_of(box)} {where(box)}" if not raw.get("unreachable") else
          f"left on by a rehearsal that did not finish ({raw['practice_left_on']}), and not answering now: start it and look at it")
    if raw.get("bench_unreadable"):
        f("CRIT", "bench", "the bench did not answer: sites/apps.txt could not be read over ssh")
    if box["mode"] == "push" and raw.get("checked_at") and not raw.get("platform") and not is_frappe(box):
        f("WARN", "agent", "the agent on this box predates its platform and reports as a bench: fleet deploy-agent " + box["id"])
    if raw.get("stale_h") is not None:
        sla = float(box.get("heartbeat_sla_hours") or 30)
        if raw["stale_h"] >= 2 * sla:
            f("CRIT", "no-report", f"no report for {raw['stale_h']:.0f} h (allowance {sla:.0f} h)")
        elif raw["stale_h"] >= sla:
            f("STALE", "stale", f"last report {raw['stale_h']:.0f} h ago (allowance {sla:.0f} h)")
    if raw.get("report_error"):
        f("STALE", "report-unavailable", raw["report_error"])
    for t, s in zip(raw.get("target_names") or targets_of(box), (raw.get("targets") or "").split()):
        if s != "active":
            f("CRIT", "target", f"{t} is {s}")
    fu = raw.get("failed_units", "?")
    if fu not in ("0", "?", ""):
        f("WARN", "failed-units", f"{fu} failed systemd unit(s): {raw.get('failed_list', '').strip(',')}")
    disk = raw.get("disk_free_gb", "?")
    if str(disk).isdigit():
        if int(disk) < 5:
            f("CRIT", "disk", f"disk free {disk} GB")
        elif int(disk) < 15:
            f("WARN", "disk", f"disk free {disk} GB")
    cmount, cfree = raw.get("content_mount") or "", raw.get("content_free_gb", "")
    if cmount and cmount != "/" and str(cfree).isdigit():
        # a partition of its own for the content: the root disk finding above says nothing about it
        root = raw.get("content_root") or cmount
        where = root if root == cmount else f"{root} on {cmount}"
        if int(cfree) < 2:
            f("CRIT", "content", f"content partition {where}: free {cfree} GB")
        elif int(cfree) < 10:
            f("WARN", "content", f"content partition {where}: free {cfree} GB")
    for u, st in (raw.get("monitor_units") or {}).items():
        if st != "active":
            f("CRIT", "unit", f"{u} is {st}")
    # a service the record lists is only real when its apps sit on the bench: the heads the probe read
    # are every app in sites/apps.txt, so an app missing there was never installed (or was removed)
    heads = raw.get("heads") or {}
    if heads:
        for sid in box.get("services") or []:
            svc = catalog["services"].get(sid) or {}
            if svc.get("kind") != "box":
                continue
            missing = [x for x in (svc.get("apps") or []) if x not in heads]
            if missing:
                f("WARN", "apps", f"{sid}: not on the bench: {', '.join(missing)}")
    if "hospitality" in (box.get("services") or []):
        # the PMS's business date advances only when the night audit runs: a date that lags
        # means no room charges are being posted and the front desk is working on yesterday
        bd = raw.get("hotel_business_date") or ""
        today = dt.datetime.now(ZoneInfo(box.get("timezone") or "UTC")).date()
        try:
            lag = (today - dt.date.fromisoformat(bd[:10])).days if bd and bd != "NULL" else None
        except ValueError:
            lag = None
        if lag is None:
            f("WARN", "night-audit", "no active property with a business date (PMS not set up?)")
        elif lag >= 7:
            f("CRIT", "night-audit", f"night audit not run: business date {bd[:10]} is {lag} days behind")
        elif lag >= 2:
            f("WARN", "night-audit", f"night audit not run: business date {bd[:10]} is {lag} days behind")
    for p in raw.get("probes") or []:
        if p["code"] == p["expect"]:
            continue
        if suspended and p["code"] == "503":
            # A pause is read-only: a paused box keeps answering. One that answers 503 is shut,
            # which is not what a pause is meant to be (and is what a change of Frappe's default
            # for reads under maintenance mode would look like after a sync).
            f("WARN", "suspended", f"{p['url']} answers 503 while paused: a paused box is meant to stay readable ({p['service']})")
            continue
        f("CRIT" if p["critical"] else "WARN", "http", f"HTTP {p['code']} on {p['url']} ({p['service']})")
    if box["connectivity"] == "public" and "tls_days_left" in raw:
        d = raw.get("tls_days_left")
        if d is None:
            f("WARN", "tls", "TLS certificate unreadable")
        elif d < 7:
            f("CRIT", "tls", f"TLS certificate expires in {d} days")
        elif d < 14:
            f("WARN", "tls", f"TLS certificate expires in {d} days")
        dd = raw.get("domain_days_left")
        if dd is not None:
            if dd < 7:
                f("CRIT", "domain", f"domain registration expires in {dd} days")
            elif dd < 30:
                f("WARN", "domain", f"domain registration expires in {dd} days")
    age = raw.get("hub_backup_age_h") if box["mode"] == "pull" else None
    if box.get("vm"):                               # a practice box: what it holds is a rehearsal's, and it is off between them
        f("INFO", "backup", "a practice box: what it holds is a rehearsal's, kept by no backup")
    elif box["mode"] == "pull" and age is None and not is_frappe(box):
        # no copy off the box: judge the box's own nightly copy, and say that it is the only one
        ba = raw.get("box_backup_age_h", "?")
        if not str(ba).isdigit():
            f("INFO", "backup", "no backup yet: fleet lease deploy (or deploy-agent) installs the nightly copy of its data; the first runs at 01:30")
        elif int(ba) > 72:
            f("CRIT", "backup", f"box backup {ba} h old, and no copy off the box")
        else:
            f("WARN", "backup", f"box backup {ba} h old on the box only: add box={box['host']} to BOXES in fleet-backup-mail's configuration for a copy off it")
    elif box["mode"] == "pull":
        if age is None or age > 72:
            f("CRIT" if box["status"] in ("active", "grace") else "WARN", "backup", f"hub backup copy stale ({age} h)")
        elif age > 36:
            f("WARN", "backup", f"hub backup copy {age} h old")
    else:
        ba = raw.get("box_backup_age_h", "?")
        if str(ba).isdigit() and int(ba) > 72:
            f("CRIT", "backup", f"box backup {ba} h old")
        elif str(ba).isdigit() and int(ba) > 36:
            f("WARN", "backup", f"box backup {ba} h old")
    el = raw.get("errorlog_rows_today", "?")
    if str(el).isdigit() and int(el) > 50:
        f("WARN", "errorlog", f"{el} Error Log rows today")
    if str(raw.get("maintenance_mode")) == "1" and not suspended and box["status"] != "offboarded":
        how = (f"on the box, bench --site {box.get('site') or 'site.local'} set-maintenance-mode off, then clear-cache and restart"
               " frappe-bench-frappe-web.service (the hub does not reach an offline box)"
               if box["mode"] == "push" else f"fleet resume {box['id']} lifts it")
        f("WARN", "maintenance", f"site is in maintenance mode but not suspended (an operator's, or an older agent's read-only): {how}")
    elif suspended and is_frappe(box) and str(raw.get("maintenance_mode")) == "0":
        f("WARN", "maintenance", f"the fleet records this shop paused, and its site is not in maintenance mode: fleet suspend {box['id']} again, or fleet resume to clear the record")
    up = raw.get("uptime_s", "?")
    if str(up).isdigit() and int(up) < 86400:
        f("INFO", "rebooted", f"booted {int(up) // 3600} h ago")
    kr, kn = raw.get("kernel_running") or "", raw.get("kernel_newest") or ""
    if raw.get("reboot_required") == "1" or (kr and kn and kr != kn):
        asks = (raw.get("reboot_for") or "").strip(",").replace(",", ", ")
        f("WARN", "reboot", f"reboot pending ({f'for {asks}' if asks and kr == kn else f'running {kr or "?"}, installed {kn or "?"}'}); fleet reboot {box['id']} inside its window")
    judge_updates(box, raw, f)
    oa = raw.get("offsite_copy_age_h")
    if oa is not None:
        if oa in ("none", "unreachable"):
            f("WARN", "offsite", f"pipeline off-box copy on {raw.get('offsite_host')}: {oa}")
        elif str(oa).isdigit() and int(oa) > 72:
            f("CRIT", "offsite", f"pipeline off-box copy is {oa} h old")
        elif str(oa).isdigit() and int(oa) > 36:
            f("WARN", "offsite", f"pipeline off-box copy is {oa} h old")
    pv = re.match(r"(\d+)\.(\d+)", raw.get("python_version") or "")
    if pv and (int(pv[1]), int(pv[2])) < (3, 10):
        f("WARN", "python", f"Python {raw['python_version']} on this box: the fleet agent needs 3.10 or newer (its lease, report and backup cannot run)")
    judge_edition(box, raw, inv, dt.datetime.now(ZoneInfo(box.get("timezone") or "UTC")).date(), f)
    cur = inv.get("current_release") or ""
    if cur and raw.get("heads"):
        want = manifest_apps(read_manifest(cur))
        behind = [a for a in want if a in raw["heads"] and raw["heads"][a] != want[a]]
        res["behind_release"] = behind
        if behind:
            f("WARN", "release", f"behind {cur}: {', '.join(behind)}")
    worst = max((LEVELS[x["level"]] for x in F), default=-1)
    judge_receivables(box, res, catalog, f)
    res["status"] = {3: "CRIT", 2: "STALE", 1: "WARN"}.get(worst, "OK")
    res["findings"] = F
    res["problems"] = [x["message"] for x in F if x["level"] in ("CRIT", "STALE", "WARN")]
    return res


def judge_lease(raw: dict, f, suspended: bool = False) -> None:
    """The box's own reading of its lease (the probe prints `lease=<state> <expires> <enforced> <clock>`
    from the agent's state file); a box without one says nothing. `suspended` is the inventory's
    word: a stage held on a box the hub paused is said as that, and one held on a box nobody paused
    is a warning."""
    parts = (raw.get("lease") or "").split()
    if not parts or parts[0] == "?":
        return
    state, expires = parts[0], parts[1] if len(parts) > 1 else "?"
    enforced, clock = (parts[2] if len(parts) > 2 else "-"), (parts[3] if len(parts) > 3 else "ok")
    enforced, _, lagging = enforced.partition("!")      # "!nginx": the agent wrote its include and nginx did not take it
    held_beyond = enforced in ("restricted", "readonly") and state in ("unleased", "valid", "notice")
    if held_beyond and suspended:
        f("INFO", "lease", "paused at the hub's request: " + ("the box's management paused, the reading continues" if (raw.get("platform") or "frappe") != "frappe" else "read-only, nothing is saved"))
    elif held_beyond:
        f("WARN", "lease", f"the box holds the {enforced} stage while its lease is {state} and the fleet has not paused it: fleet resume {raw.get('id') or ''} lifts a pause nobody lifted".rstrip())
    elif suspended and (raw.get("platform") or "frappe") != "frappe" and enforced not in ("restricted", "readonly"):
        f("WARN", "lease", f"the fleet records this box paused, and nothing is held on it: fleet suspend {raw.get('id') or ''} again, or fleet resume to clear the record".rstrip())
    if state == "unleased":
        return
    if state == "notice":
        try:
            left = f" ({(dt.date.fromisoformat(expires) - dt.date.today()).days} d)"
        except ValueError:
            left = ""
        f("WARN", "lease", f"lease ends {expires}{left}: renew (fleet lease renew) or the ladder starts")
    elif state == "restricted" and (raw.get("platform") or "frappe") != "frappe":
        f("CRIT", "lease", f"lease expired {expires}; the box's management paused, the reading continues" + ("" if enforced == "restricted" and not lagging else " (not enforced on the box)"))
    elif state == "restricted":
        f("CRIT", "lease", f"lease expired {expires}; desk and storefront paused, the till sells" + ("" if enforced == "restricted" and not lagging else " (not enforced on the box)"))
    elif state == "readonly" and (raw.get("platform") or "frappe") != "frappe":
        f("CRIT", "lease", f"lease past its grace (expired {expires}); read-only: uploads, accounts and edits refused, the reading continues" + ("" if enforced == "readonly" and not lagging else " (not enforced on the box)"))
    elif state == "readonly":
        f("CRIT", "lease", f"lease past its grace (expired {expires}); read-only: writes refused" + ("" if enforced == "readonly" and not lagging else " (not enforced on the box)"))
    elif state == "invalid":
        f("WARN", "lease", "the box's lease does not verify (wrong key, tampered, or another box's)")
    if lagging == "absent" and (raw.get("platform") or "frappe") != "frappe":
        f("WARN", "lease", "the box's nginx does not read /etc/nginx/conf.d (the distribution's server.conf includes it; nginx -t on the box): the notice and the pause are not shown on this box")
    elif lagging == "absent":
        f("WARN", "lease", "the box's nginx does not read the lease include (run the erpnext role there): the notice and the pause are not shown on this box")
    elif lagging:
        f("CRIT" if state in ("valid", "notice") else "WARN", "lease",
          "the box's nginx did not take the lease include (nginx -t on the box): its pages still show the stage before"
          + (", so a renewed shop may still be paused" if state in ("valid", "notice") else ""))
    if clock == "back":
        f("WARN", "lease", "the box's clock went backwards since the last lease check")


def judge_receivables(box: dict, res: dict, catalog: dict, f) -> None:
    """Overdue invoices in the fleet site: WARN while overdue, CRIT once past the box's grace.
    A check that has no answer from the fleet site (it did not answer tonight, or this check
    never asked: the one after an upgrade, a rollback, a reboot) carries what the last check
    held, and says so."""
    carried = ""
    if "_receivables" not in catalog:
        if box["owner"] == "self":
            return
        last = latest_check(box["id"]) or {}
        r = last.get("receivable")
        if not r:                               # a check written before the row itself was kept: its finding is carried as it reads
            for x in last.get("findings", []):
                if x.get("code") == "unpaid":
                    f(x["level"], "unpaid", x["message"].split(" [as of ", 1)[0] + " [as of the fleet site's last answer]")
            return
        # The row the fleet site last gave, judged at today's date: nobody has said it was
        # paid, so the days keep counting and a box that passes its grace in the silence says so.
        r = dict(r)
        try:
            r["overdue_days"] = max(int(r.get("overdue_days") or 0), (dt.date.today() - dt.date.fromisoformat(str(r.get("oldest_due"))[:10])).days)
        except ValueError:
            pass
        carried = " [as of the fleet site's last answer]"
    else:
        r = (catalog.get("_receivables") or {}).get(box["id"])
    if not r or box["owner"] == "self":
        return
    res["receivable"] = r                       # kept with the check, so the next one can carry it
    res["outstanding"], res["overdue_days"], res["oldest_due"] = r.get("outstanding", 0), int(r.get("overdue_days") or 0), r.get("oldest_due")
    if res["overdue_days"] <= 0:
        return
    amount = f"{float(r.get('outstanding') or 0):,.0f} {r.get('currency') or ''}".strip()
    grace = int(box.get("grace_days") or 0)
    if res["overdue_days"] > grace:
        f("CRIT", "unpaid", f"unpaid {res['overdue_days']} d past due ({amount}, {r.get('invoices', 0)} invoice(s)); grace of {grace} d is over: fleet dunning --apply" + carried)
    else:
        f("WARN", "unpaid", f"invoice overdue {res['overdue_days']} d ({amount}); grace ends in {grace - res['overdue_days']} d" + carried)


def check_box(box: dict, inv: dict, catalog: dict) -> dict:
    if box["mode"] == "push":
        rep = latest_report(box)
        raw: dict = {}
        if rep is None:
            raw["report_error"] = "fleet site not configured on the hub (no /etc/iiab/fleet.conf)"
        elif rep.get("error"):
            raw["report_error"] = f"fleet site unreachable: {rep['error'][:80]}"
        elif not rep.get("checked_at"):
            raw["stale_h"] = 10 ** 6
        else:
            raw = dict(rep.get("raw") or {})
            when = dt.datetime.fromisoformat(str(rep["checked_at"]).replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt.timezone.utc)
            raw["stale_h"] = (dt.datetime.now(dt.timezone.utc) - when).total_seconds() / 3600
            raw["report_checked_at"] = rep["checked_at"]
        return evaluate(box, raw, inv, catalog)
    return evaluate(box, collect_pull(box, catalog), inv, catalog)


INSTALLED_BIN = Path("/usr/local/sbin")
INSTALLED_LIB = Path("/usr/local/lib")


def copy_drift(repo: Path, installed_bin: Path, installed_lib: Path) -> list[str]:
    """The files of the fleet tool whose installed copy differs from the repository's, is missing,
    or is left over (a module the repository no longer has): empty when the copies agree.
    `install-fleet.sh` writes the copies; a pull that touched the tool without that script
    afterwards is what this finds."""
    pairs = [("fleet", repo / "fleet", installed_bin / "fleet")]
    for extra in ("fleet-kuma-seed", "fleet-backup-give"):
        if (repo / extra).exists():
            pairs.append((extra, repo / extra, installed_bin / extra))
    names = {p.name for p in (repo / "fleet_tool").glob("*.py")} | {p.name for p in (installed_lib / "fleet_tool").glob("*.py")}
    for n in sorted(names):
        pairs.append((f"fleet_tool/{n}", repo / "fleet_tool" / n, installed_lib / "fleet_tool" / n))
    return [name for name, a, b in pairs if not (a.exists() and b.exists() and a.read_bytes() == b.read_bytes())]


def installed_copy_drift() -> list[str]:
    """copy_drift for the hub: the installed copies against the repository at SCRIPTS. Nothing
    to report when the tool runs from the repository itself (a worktree, the tests) or when
    there is no repository beside the copies to compare with."""
    running = Path(__file__).resolve().parent.parent
    if running == SCRIPTS.resolve() or not (SCRIPTS / "fleet_tool" / "cli.py").exists():
        return []
    return copy_drift(SCRIPTS, INSTALLED_BIN, INSTALLED_LIB)


def fmt_days(v) -> str:
    return "?" if v is None else f"{v}d"


def fmt_age(h) -> str:
    if h in (None, "?", ""):
        return "?"
    h = float(h)
    return f"{h:.0f}h" if h < 48 else f"{h / 24:.1f}d"


def build_digest(inv: dict, checks: dict[str, dict], hub_notes: list[str] | None = None, lease_notes: list[str] | None = None) -> str:
    """The digest text: the counts, the release, the leases that need attention, one line per box
    with its findings. hub_notes are lines about the hub itself (the tool's copies drifted),
    lease_notes what the nightly renewal did; both printed before the boxes. A lease inside its
    notice or expired is also counted in the first line, the mail's subject."""
    from .lease import digest_lines
    from .lifecycle import retention_lines     # here, not at the top: lifecycle imports this module
    tz = ZoneInfo(inv["defaults"].get("timezone") or "UTC")
    now = dt.datetime.now(tz).strftime("%a %d %b %H:%M")
    counts = {s: sum(1 for c in checks.values() if c.get("status") == s) for s in ("OK", "WARN", "STALE", "CRIT")}
    leases = digest_lines(inv)
    n_due = leases[0].count("; ") + 1 if leases else 0
    lines = [f"Fleet {now}: " + ", ".join(f"{v} {k.lower()}" for k, v in counts.items() if v) + f" of {len(inv['boxes'])}"
             + (f"; {n_due} lease{'s' if n_due > 1 else ''} to renew" if n_due else ""),
             f"Release: {inv.get('current_release') or 'none'}"]
    lines += edition_digest_lines(inv, checks, dt.datetime.now(tz).date())   # nothing on a fleet that carries no edition
    lines += leases
    lines += retention_lines(inv, dt.datetime.now(tz).date())     # offboarded boxes still here: the wipe due, until they are removed
    lines += [f"    · {n}" for n in (lease_notes or [])]
    lines += [f"    · WARN: {n}" for n in (hub_notes or [])]
    for b in sorted(inv["boxes"], key=lambda b: (b["canary_rank"], b["id"])):
        c = checks.get(b["id"])
        if not c:
            lines.append(f"- ?? {label(b)}: never checked")
            continue
        mark = {"OK": "OK  ", "WARN": "WARN", "STALE": "STAL", "CRIT": "CRIT"}[c["status"]]
        bits = [f"disk {c.get('disk_free_gb', '?')}G"]
        if is_frappe(b):
            bits += [f"bak {fmt_age(c.get('hub_backup_age_h') if b['mode'] == 'pull' else c.get('box_backup_age_h'))}", f"err {c.get('errorlog_rows_today', '?')}"]
        else:
            if c.get("iiab_edition"):
                bits.append(f"edition {c['iiab_edition']}")
            bits.append(f"release {c.get('iiab_release') or '?'}")
            if c.get("content_free_gb"):
                bits.append(f"content {c['content_free_gb']}G")
        if b["role"] == "till" and c.get("open_shifts") not in ("?", None):
            bits.append(f"shifts {c['open_shifts']}")
        if "hospitality" in (b.get("services") or []) and c.get("hotel_business_date"):
            bits.append(f"day {str(c['hotel_business_date'])[:10]}")
        if c.get("tls_days_left") is not None:
            bits.append(f"tls {c['tls_days_left']}d")
        if c.get("domain_days_left") is not None and c["domain_days_left"] < 90:
            bits.append(f"domain {c['domain_days_left']}d")
        if b["mode"] == "push":
            bits.append(f"reported {fmt_age(c.get('stale_h'))} ago")
        if b["status"] != "active":
            bits.append(b["status"].upper())
        lines.append(f"- {mark} {label(b)} ({b['business']}): " + ", ".join(bits))
        for x in c.get("findings", []):
            if x["level"] != "INFO" or x["code"] == "rebooted":
                lines.append(f"    · {x['level']}: {x['message']}")
    return "\n".join(lines)


def _set_backup_box(inv: dict) -> dict | None:
    """Remember (and return) the box running fleet-backup-mail when it is not this machine. The
    return value matters: a module that imported the name bound None at import time."""
    global _BACKUP_BOX
    bid = inv.get("backup_mail_box")
    _BACKUP_BOX = next((b for b in inv["boxes"] if b["id"] == bid and not b.get("local")), None) if bid else None
    return _BACKUP_BOX


def cmd_check(a, inv):
    catalog = load_catalog()
    _set_backup_box(inv)
    rec = site_get("fleet_ops.api.receivables")
    if rec is not None:
        catalog["_receivables"] = rec       # an answer, even an empty one. No answer is not "everybody paid": the key stays out, and each box carries what its last check held
    boxes = select_boxes(inv, a.ids, a.all)
    results = {}
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(check_box, b, inv, catalog): b for b in boxes}
        for fu in cf.as_completed(futs):
            b = futs[fu]
            try:
                r = fu.result()
            except BaseException as e:   # SystemExit included: a worker must not take the whole check down
                r = evaluate(b, {"unreachable": True, "check_error": f"{e.__class__.__name__}: {str(e)[:160]}"}, inv, catalog)
                r["findings"].append({"level": "CRIT", "code": "exception", "message": f"check failed: {e.__class__.__name__}: {str(e)[:120]}"})
                r["status"] = "CRIT"
            results[r["id"]] = r
            write_check(r)
    for b in boxes:
        r = results[b["id"]]
        print(f"== {label(b)} {b['host']} [{b['connectivity']}/{b['mode']}] {state(r['status'])}")
        if r.get("heads"):
            print("   " + " ".join(f"{k}={v[:7]}" for k, v in sorted(r["heads"].items())))
        if r.get("http"):
            print("   " + " ".join(f"{p}={c}" for p, c in r["http"].items()))
        if is_frappe(b):
            print(f"   disk {r.get('disk_free_gb', '?')}G ram {r.get('ram_avail_mb', '?')}M err {r.get('errorlog_rows_today', '?')} shifts {r.get('open_shifts', '?')}"
                  f" bak hub {fmt_age(r.get('hub_backup_age_h'))} box {fmt_age(r.get('box_backup_age_h'))} tls {fmt_days(r.get('tls_days_left'))}"
                  f" domain {fmt_days(r.get('domain_days_left'))} ({r.get('domain_registrar') or '?'})")
        else:
            print(f"   disk {r.get('disk_free_gb', '?')}G ram {r.get('ram_avail_mb', '?')}M content {r.get('content_free_gb') or '?'}G"
                  f" release {r.get('iiab_release') or '?'} edition {r.get('iiab_edition') or 'none'}"
                  f" bak hub {fmt_age(r.get('hub_backup_age_h'))} box {fmt_age(r.get('box_backup_age_h'))} tls {fmt_days(r.get('tls_days_left'))}"
                  f" domain {fmt_days(r.get('domain_days_left'))} ({r.get('domain_registrar') or '?'})")
        for x in r.get("findings", []):
            print(f"   {state(x['level'], 5)} {x['message']}")
    hub_notes = []
    drift = installed_copy_drift()
    if drift:
        hub_notes.append("hub: the installed fleet tool differs from the repository (" + ", ".join(drift[:4])
                         + (", …" if len(drift) > 4 else "") + "): run scripts/fleet-install/install-fleet.sh")
        print(f"   {state('WARN', 5)} {hub_notes[-1]}")
    for note in standby_notes():
        hub_notes.append(note)
        print(f"   {state('WARN', 5)} {note}")
    lease_notes = []
    if inv.get("auto_renew"):                       # the leases renew themselves while the obligations hold; a refusal is a digest line
        from .lease import renew_due
        try:
            on = [b for b in boxes if not b.get("vm")]   # a practice box off at night is renewed by its rehearsal
            lease_notes = [f"lease: {line}" for line in renew_due(inv, on, ahead=True)] if on else []
        except (Exception, SystemExit) as e:        # an exit too (a missing signing key leaves that way): the digest and the heartbeats still have to go out
            lease_notes = [f"lease: the renewal stage stopped ({e.__class__.__name__}: {str(e)[:120]}); leases NOT renewed, run fleet lease renew --all"]
        for line in lease_notes:
            print(f"   {state('WARN' if 'NOT renewed' in line else 'INFO', 5)} {line}")
    all_checks = latest_checks(inv)
    (STATE / "latest-digest.txt").write_text(build_digest(inv, all_checks, hub_notes, lease_notes) + "\n")
    os.chmod(STATE / "latest-digest.txt", 0o644)
    if not a.no_push:
        push(inv, quiet=True)
    kuma_heartbeats(results, all_checks, whole_fleet=a.all)
    bad = [r["id"] for r in results.values() if r["status"] in ("CRIT", "STALE")]
    warn = [r["id"] for r in results.values() if r["status"] == "WARN"]
    print(paint(f"CHECK-{'FAILED ' + ','.join(bad) if bad else 'OK'}", "red" if bad else "green")
          + ((" (warnings: " + ",".join(warn) + ")") if warn else ""))
    return 1 if (bad and a.strict) else 0   # the check ran: a finding is a finding, not a failed run (--strict for scripts)


def cmd_digest(a, inv):
    p = STATE / "latest-digest.txt"
    if not p.exists():
        sys.exit("fleet: no digest yet (run `fleet check --all`)")
    print(p.read_text(), end="")
    if a.send:
        text = p.read_text().strip()
        if Path("/etc/systemd/system/fleet-digest.service").exists() and Path("/opt/iiab/ai-gateway/.venv").exists():
            run_local(["systemctl", "start", "fleet-digest.service"])
            print("(handed to fleet-digest.service: the gateway's admin notification)")
        else:
            conf = load_push_conf()
            sent = False
            if conf:
                import requests
                try:
                    r = requests.post(f"{conf['FLEET_SITE_URL'].rstrip('/')}/api/method/fleet_ops.api.notify",
                                      json={"subject": "Fleet digest: " + text.splitlines()[0], "text": text, **({"to": conf["DIGEST_TO"]} if conf.get("DIGEST_TO") else {})},
                                      headers={"Authorization": f"token {conf['FLEET_API_KEY']}:{conf['FLEET_API_SECRET']}", "Host": conf["FLEET_SITE_NAME"],
                                               "X-Frappe-Site-Name": conf["FLEET_SITE_NAME"]}, timeout=60)
                    r.raise_for_status()
                    print(f"(sent through the fleet site: {r.json().get('message')})")
                    sent = True
                except Exception as e:
                    print(f"(fleet site mail failed: {e})")
            if not sent:
                sent = digest_via_observer(inv, text)
            if not sent:
                print("(no delivery path worked: no gateway here, the fleet site could not mail, no observer with the digest unit)")
                return 1
    return 0


def digest_via_observer(inv: dict, text: str) -> bool:
    """Hand the digest to the observer's gateway notification path (fleet-digest.service there),
    the delivery that works without any mail account on the hub. False when there is no such box
    or the unit did not deliver."""
    obs = next((b for b in inv["boxes"] if b.get("role") == "observer" and not b.get("local") and b.get("status") != "offboarded"), None)
    if not obs:
        return False
    rc, out = run_on(obs, "test -f /etc/systemd/system/fleet-digest.service && echo unit || echo none")
    if rc != 0 or "unit" not in out:
        print(f"({label(obs)} has no digest unit)")
        return False
    tmp = STATE / "digest-handoff.txt"
    tmp.write_text(text + "\n")
    scp_to(obs, tmp, "/var/lib/fleet/latest-digest.txt", "0644")
    rc, out = run_on(obs, "systemctl start fleet-digest.service && systemctl is-failed fleet-digest.service", timeout=120)
    ok = "inactive" in out and "failed" not in out.replace("is-failed", "")
    print(f"(handed to {label(obs)}'s fleet-digest.service: {'delivered' if ok else 'FAILED ' + out[-80:]})")
    return ok


def cmd_status(a, inv):
    checks = latest_checks(inv)
    print(f"release: {inv.get('current_release') or 'none'}   inventory: {INVENTORY}   catalog: {CATALOG}")
    print(f"{'id':<8} {'alias':<17} {'host':<22} {'role':<9} {'platform':<8} {'conn':<8} {'status':<10} {'check':<6} {'when':<17} findings")
    for b in sorted(inv["boxes"], key=lambda b: (b["canary_rank"], b["id"])):
        c = checks.get(b["id"], {})
        when = c.get("checked_at", "-")[:16].replace("T", " ")
        fx = "; ".join(f"{x['level']} {x['message']}" for x in c.get("findings", []) if x["level"] != "INFO") or "-"
        print(f"{b['id']:<8} {b['alias']:<17} {b['host']:<22} {b['role']:<9} {b.get('platform', 'frappe'):<8} {b['connectivity']:<8} {b['status']:<10} {state(c.get('status', '-'), 6)} {when:<17} {fx}")
    return 0


def cmd_tailnet(a, inv):
    """Our machines as the tailnet sees them from this hub: which inventory box each node is,
    online or last seen, OS, relay, tag. The iiab-vpn peer table, keyed by box."""
    rc, out, err = tailscale_status()
    if rc != 0:
        sys.exit("fleet: tailscale status failed: " + (err.strip() or out.strip())[-200:])
    d = json.loads(out)
    nodes = [d["Self"]] + list((d.get("Peer") or {}).values())
    by_ip, by_name = {}, {b["id"]: b for b in inv["boxes"]}
    for b in inv["boxes"]:
        for addr in (b["host"], (b.get("reach") or {}).get("ssh", ""), (b.get("reach") or {}).get("http", "")):
            addr = re.sub(r"^https?://", "", addr or "").split("/")[0].split(":")[0]
            if addr:
                by_ip[addr] = b

    def root(tag: str) -> str:            # tag:acme-ephem -> acme
        return tag.split(":", 1)[-1].split("-")[0]
    rows, ours = [], {root(t) for t in d["Self"].get("Tags") or []}
    for n in nodes:
        ips = n.get("TailscaleIPs") or []
        box = by_name.get(n.get("HostName")) or next((by_ip[i] for i in ips if i in by_ip), None)
        if box:
            ours |= {root(t) for t in n.get("Tags") or []}
        rows.append((n, box))
    mine = [(n, b) for n, b in rows if b or ({root(t) for t in n.get("Tags") or []} & ours)]
    print(f"{'node':<20} {'address':<13} {'box':<24} {'state':<8} {'last seen':<17} {'os':<8} {'relay':<6} tag")
    for n, b in sorted(mine, key=lambda t: (t[1] is None, (t[1] or {}).get("id", ""), t[0].get("HostName", ""))):
        online = bool(n.get("Online"))
        last = "" if online else (n.get("LastSeen") or "")[:16].replace("T", " ")
        tag = ",".join(t.replace("tag:", "") for t in n.get("Tags") or []) or "-"
        print(f"{n.get('HostName', '?'):<20} {(n.get('TailscaleIPs') or ['?'])[0]:<13} {(label(b) if b else '-'):<24} "
              f"{paint(f'{'online' if online else 'offline':<8}', 'green' if online else 'red')} {last:<17} {n.get('OS', '?'):<8} {n.get('Relay') or '-':<6} {tag}")
    seen = {b["id"] for _, b in mine if b}
    missing = [b for b in inv["boxes"] if b["id"] not in seen and b.get("connectivity") == "tailnet"]
    if missing:
        print(paint("not on the tailnet: " + ", ".join(label(b) for b in missing), "red"))
    unnamed = [n.get("HostName") for n, b in mine if not b and (n.get("OS") == "linux")]
    others = len(rows) - len(mine)
    print(f"\n{others} other members' nodes not shown." + (f"  Linux nodes under our tag without a box record: {', '.join(unnamed)} (fleet hostname <id> names a box's node; tailscale logout retires a stray one)" if unnamed else ""))
    print("Check a node: tailscale ping <address>   tailscale whois <address>   Undo a join: tailscale logout (on that machine)")
    return 0


def cmd_list(a, inv):
    print(f"{'rank':<4} {'id':<8} {'alias':<17} {'host':<22} {'business':<24} {'role':<9} {'owner':<9} {'platform':<8} {'conn':<8} {'plan':<10} {'status':<10} services")
    for b in sorted(inv["boxes"], key=lambda b: (b["canary_rank"], b["id"])):
        why = frozen(b)
        print(f"{b['canary_rank']:<4} {b['id']:<8} {b['alias']:<17} {b['host']:<22} {b['business']:<24} {b['role']:<9} {b['owner']:<9} {b.get('platform', 'frappe'):<8} {b['connectivity']:<8} {b.get('plan', ''):<10} {b['status']:<10} {','.join(b['services'])}" + (f"  [{why}]" if why else ""))
    return 0
