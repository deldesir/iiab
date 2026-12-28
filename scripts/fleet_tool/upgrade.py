"""Commands that run something on a box and follow it: upgrade, rollback, reboot, backup-pull, runrole."""
from __future__ import annotations

import argparse
import datetime as dt
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

from .checks import _set_backup_box, check_box
from .config import (HUB_BACKUPS, ROLLBACK_SCRIPT, STATE, UPGRADE_SCRIPT, frozen, in_window, is_frappe, label, load_catalog, log_action, require_targets,
                     select_boxes, write_private)
from .releases import manifest_path, read_manifest
from .site import push
from .state import write_check
from .site import load_push_conf
from .transport import IIAB_CHECKOUT, http_code, refresh_checkout, release_run_on, rsync, run_local, run_on, scp_to


def box_log(box: dict, prefix: str) -> tuple[str, int]:
    """The log a bench script will write on this box today, and how long it already is.

    The scripts name their log by the box's own date, which can differ from the hub's, and a
    second run on the same day appends to the same file. So the box is asked for its date, and
    only the lines written after the run starts are read."""
    rc, out = run_on(box, "date +%F")
    today = out.strip() if rc == 0 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", out.strip()) else f"{dt.date.today():%Y-%m-%d}"
    log = f"/root/{prefix}-{today}.log"
    rc, out = run_on(box, f"wc -l < {log} 2>/dev/null || echo 0")
    start = int(out.strip()) if rc == 0 and out.strip().isdigit() else 0
    return log, start


def _verdict_then_last(markers: str) -> str:
    """The verdict line wherever it stands in this run's part of the log (a failure can be
    followed by a list of files, and three lines of tail would miss it for an hour), then the
    last line, which is the progress to show."""
    return "awk '/^(" + markers + ")/{m=$0} {l=$0} END{if(m)print m; if(NR)print l}'"


def upgrade_box(box: dict, rid: str | None, preflight: bool, allow_discard: str | None) -> bool:
    if not UPGRADE_SCRIPT.exists():
        sys.exit(f"fleet: {UPGRADE_SCRIPT} missing")
    env = []
    try:
        scp_to(box, UPGRADE_SCRIPT, "/root/bench-upgrade.sh")
        if rid:
            scp_to(box, manifest_path(rid), "/root/bench-upgrade.manifest", "0644")
            env.append("--setenv=MANIFEST=/root/bench-upgrade.manifest")
    except (subprocess.CalledProcessError, OSError) as e:      # an unreachable box is a failed box with a line in the log, not a traceback
        print(f"   could not copy the upgrade to the box ({e.__class__.__name__}); nothing was started there")
        return False
    if preflight:
        env.append("--setenv=PREFLIGHT_ONLY=1")
    if allow_discard:
        if not re.fullmatch(r"[A-Za-z0-9_.|()^$*+?\[\]{}/-]+", allow_discard):
            sys.exit("fleet: --allow-discard must be a plain regular expression (letters, digits, and . _ | ( ) ^ $ * + ? [ ] { } / -)")
        env.append(shlex.quote(f"--setenv=ALLOW_DISCARD={allow_discard}"))
    unit = f"bench-upgrade-{int(time.time())}"
    log, start = box_log(box, "bench-upgrade")
    rc, out = run_on(box, f"systemd-run --unit={unit} --collect --property=RuntimeMaxSec=2h --setenv=HOME=/root {' '.join(env)} /bin/bash /root/bench-upgrade.sh")
    if rc != 0:
        print(f"   could not start the upgrade unit: {out}")
        return False
    print(f"   started {unit}; log {log}")
    deadline, last = time.time() + 3 * 3600, ""      # an upgrade (two hours at most), and the way back when it does not work
    while time.time() < deadline:
        time.sleep(20)
        rc, out = run_on(box, f"tail -n +{start + 1} {log} 2>/dev/null | {_verdict_then_last("UPGRADE-OK|UPGRADE-BACK|UPGRADE-FAILED|PREFLIGHT-OK")}")
        tail = out.splitlines()[-1] if out else ""
        if tail != last:
            print(f"   {tail}")
            last = tail
        said = next((l for l in out.splitlines() if l.startswith(("UPGRADE-OK", "UPGRADE-BACK", "UPGRADE-FAILED", "PREFLIGHT-OK"))), "")
        if said:
            if said.startswith("UPGRADE-BACK"):
                print("   the box went back by itself and works on the release it had")
            return said.startswith(("UPGRADE-OK", "PREFLIGHT-OK"))
    print("   timed out after 3 hours")
    return False


def cmd_upgrade(a, inv):
    catalog = load_catalog()
    require_targets(a)
    boxes = select_boxes(inv, a.ids, a.all)
    from .editions import edition_for, heads, is_edition_id, line_of, plan_move, read_edition, run_edition
    named_edition = is_edition_id(a.release)
    if len(boxes) == 1 and named_edition and is_frappe(boxes[0]):
        sys.exit(f"fleet: {a.release} is an edition of the distribution: a box with a bench takes a bench release")
    if len(boxes) == 1 and a.release and not named_edition and not is_frappe(boxes[0]):
        sys.exit("fleet: a bench release is not an edition: name an edition (edition-YYYY.MM), or none and the box takes its line's")
    rid = None if named_edition else (a.release or inv.get("current_release") or None)
    if rid:
        read_manifest(rid)
    if named_edition and not read_edition(a.release).get("published"):
        sys.exit(f"fleet: {a.release} was never published: it reaches a box through fleet edition rehearse (on a box of our own), and customers once published")
    bench_less = [b for b in boxes if not is_frappe(b)]
    lines = f"; editions: current {heads(inv).get('current') or 'none'}, long {heads(inv).get('long') or 'none'}" if bench_less else ""
    print(f"upgrade {'(preflight) ' if a.preflight else ''}order: {', '.join(b['id'] for b in boxes)}; release: {rid or ('none' if named_edition else 'fork heads')}"
          + (f"; edition: {a.release}" if named_edition else lines))
    frozen_boxes, editions_stopped, failed, waiting, past = [], "", False, [], []
    for b in boxes:
        eid = ""
        if is_frappe(b) and b.get("vm") and (a.all or not a.ids):
            print(f"== {b['id']}: skipped (a practice box with a bench: fleet upgrade {b['id']} by name while it is on);"
                  " the rollout goes on without it")
            continue
        if not is_frappe(b):
            if a.release and not named_edition:
                print(f"== {b['id']}: skipped (no bench: a bench release is not an edition); the rollout goes on without it")
                continue
            if b.get("vm") and (a.all or not a.ids):
                print(f"== {b['id']}: skipped (a practice box: fleet edition rehearse moves it, or fleet upgrade {b['id']} by name"
                      " while it is on); the rollout goes on without it")
                continue
            eid = a.release if named_edition else edition_for(b, inv)
            from .editions import own_patch, pause_named, paused
            from .state import latest_check
            last = latest_check(b["id"]) or {}
            if b["mode"] != "push" and not editions_stopped and (eid or last.get("iiab_edition")):
                write_check(check_box(b, inv, catalog))   # its move is planned from a reading taken now: a box rolled back, resumed
                last = latest_check(b["id"]) or {}        # or cut short on site since its last check is moved as it stands
            if not eid:                               # its line has nothing published yet: its own edition's newest patch still reaches it (D-009)
                eid = own_patch(b, last, "") or ""
            trouble = (f"paused (pause {pause_named(b, last)}): fleet edition resume {b['id']} once a person has looked" if paused(b, last) else
                       "a move is under way on it" if last.get("edition_moving") == "running" else
                       f"a move stopped half way on it: {'on the box, MODE=rollback bash /root/edition-run.sh' if b['mode'] == 'push' else 'fleet rollback ' + b['id']}"
                       " finishes it" if last.get("edition_moving") else
                       f"unreachable at its last check ({last.get('checked_at', '?')}): fleet check {b['id']}" if last.get("unreachable") else "")
            if editions_stopped:
                if trouble or b["mode"] != "push":
                    print(f"== {b['id']}: skipped (the editions' rollout stopped at {editions_stopped})" + (f"; {trouble}" if trouble else "") + "; the shops' goes on")
                else:
                    print(f"== {b['id']}: offline box: its agent follows its line's head by itself, and the stop at {editions_stopped} does not hold it"
                          f" (as an offline shop takes the shops' release); fleet edition pause {b['id']} keeps it back")
                continue
            # a practice box, read now (once the rollout has stopped, it is skipped as any box above)
            if b.get("vm") and last.get("unreachable") and last.get("vm_state") == "Stopped":
                print(f"== {b['id']}: not moved (a practice box, its VM off: start it, then fleet upgrade {b['id']}); the rollout goes on without it")
                waiting.append(b["id"])
                continue
            if b.get("vm") and last.get("unreachable") and last.get("vm_state") == "Suspended":
                print(f"== {b['id']}: its VM is suspended, a run inside it frozen, not ended (multipass start, then fleet check {b['id']})"
                      " — the editions' rollout stops here; the shops' goes on")
                editions_stopped, failed = b["id"], True
                continue
            if trouble:                               # those after it in canary order wait, as after a failed move (one with nothing to take too)
                print(f"== {b['id']}: {trouble} — the editions' rollout stops here; the shops' goes on")
                editions_stopped, failed = b["id"], True
                continue
            if not eid:
                print(f"== {b['id']}: skipped (no edition published on its {line_of(b)} line yet); the rollout goes on without it")
                continue
            eid = own_patch(b, last, eid) or eid      # past its line's head, behind its own edition's patch: that patch
        elif named_edition:
            print(f"== {b['id']}: skipped (an edition is not a bench release); the rollout goes on without it")
            continue
        if b["mode"] == "push":
            if not eid:
                print(f"== {b['id']}: offline box; fleet-agent applies release {rid or '(none)'} itself inside its window")
            elif named_edition:                       # an agent asks the fleet site for its line's next step: an edition named here does not reach it
                print(f"== {b['id']}: offline box: its agent takes the next step along its {line_of(b)} line from the fleet site, inside its window,"
                      f" not an edition named here (fleet push carries the hub's editions to the site)")
            else:
                print(f"== {b['id']}: offline box; its agent moves it toward {eid} itself, an edition at a time, inside its window (after fleet push)")
            continue
        if b["status"] in ("suspended", "offboarded") and not a.now:
            print(f"== {b['id']}: skipped ({b['status']})")
            continue
        if not a.preflight and not a.now and (why := frozen(b)):
            print(f"== {b['id']}: skipped, {why}; the rollout goes on without it and it catches up after the freeze (or --now)")
            frozen_boxes.append(b["id"])
            continue
        if not a.preflight and not a.now and not in_window(b):
            if eid:                                   # a box without a bench is not a reason to hold the shops
                print(f"== {b['id']}: skipped, outside its maintenance window {b.get('maintenance_window')} ({b.get('timezone')}); a fleet upgrade inside it moves it (or --now)")
                waiting.append(b["id"])
                continue
            print(f"== {b['id']}: outside its maintenance window {b.get('maintenance_window')} ({b.get('timezone')}); use --now")
            return 1
        print(f"== {b['id']} {b['host']}" + (f" -> {eid}" if eid else ""))
        if eid:
            sent, how = plan_move(b, inv, eid)
            if sent is None and how.startswith("paused"):   # a person stopped this box: those after it in canary order wait too
                print(f"== {b['id']}: {how} — the editions' rollout stops here; the shops' goes on")
                editions_stopped, failed = b["id"], True
                continue
            if sent is None:
                print(f"== {b['id']}: skipped ({how})")
                past.append(b["id"]) if "newer than" in how else waiting.append(b["id"])
                continue
            if how:
                print(f"   {how}")
            outcome = run_edition(b, eid, "preflight" if a.preflight else "upgrade", sent, resume=b.get("edition_resume"))
            if outcome == "ahead":
                print(f"   {b['id']} is past {eid}: nothing to do")
                past.append(b["id"])
                log_action(f"upgrade {b['id']} edition={eid} preflight={a.preflight} result=ahead")
                continue
            ok = outcome == "ok"
        else:
            ok = upgrade_box(b, rid, a.preflight, a.allow_discard)
        log_action(f"upgrade {b['id']} {'edition=' + eid if eid else 'release=' + str(rid)} preflight={a.preflight} result={'ok' if ok else 'FAILED'}")
        if not ok and eid:
            print(f"EDITION-FAILED {b['id']} — the editions' rollout stops here; the shops' goes on")
            if not a.preflight:
                write_check(check_box(b, inv, catalog))       # its pause, read now: the one a person resumes
            editions_stopped, failed = b["id"], True
            continue
        if not ok:
            print(f"UPGRADE-FAILED {b['id']} — stopping the rollout")
            return 1
        if not a.preflight:
            r = check_box(b, inv, catalog)
            write_check(r)
            if b.get("vm"):                           # a practice box: an expired lease does not fail its move (as in its rehearsal)
                from .editions import _blocking
                bad = _blocking(b, r)
                if bad:
                    print(f"   post-upgrade check: {'; '.join(bad)} — the editions' rollout stops here; the shops' goes on")
                    editions_stopped, failed = b["id"], True
                    continue
                print(f"   post-upgrade check {r['status']}")
                continue
            if r["status"] in ("CRIT", "STALE") and eid:
                print(f"   post-upgrade check {r['status']}: {'; '.join(r['problems'])} — the editions' rollout stops here; the shops' goes on")
                editions_stopped, failed = b["id"], True
                continue
            if r["status"] in ("CRIT", "STALE"):
                print(f"   post-upgrade check {r['status']}: {'; '.join(r['problems'])} — stopping the rollout")
                return 1
            print(f"   post-upgrade check {r['status']}")
    tail = "".join(f"; {what}: {', '.join(ids)}" for what, ids in (("frozen, to catch up", frozen_boxes), ("waiting (their window, or a hand)", waiting),
                                                                       ("past their edition", past)) if ids)
    if failed:
        print(f"UPGRADE-FAILED (the editions' rollout stopped at {editions_stopped}){tail}")
        return 1
    print(("UPGRADE-OK" if not a.preflight else "PREFLIGHT-OK") + (f" ({tail[2:]})" if tail else ""))
    return 0


def cmd_rollback(a, inv):
    """Undo the box's last upgrade (bench-rollback.sh on the box, followed like an upgrade)."""
    box = select_boxes(inv, [a.id], False)[0]
    if not is_frappe(box):
        from .editions import rollback_edition
        return rollback_edition(a, inv, box)
    if a.confirm and not re.fullmatch(r"\d{8}T\d{6}|[A-Za-z0-9_.-]{1,40}", a.confirm):        # before anything is sent to the box
        sys.exit("fleet: --confirm takes the stamp the plan printed, like 20261130T035852")
    if a.release and not a.no_restore and not a.dry_run:
        sys.exit("fleet: a named release is gone to with the code alone: add --no-restore (which data belongs under another release's code is not something the tool can know)")
    if box["mode"] == "push":
        sys.exit("fleet: an offline box rolls back from its own console (bench-rollback.sh on the box)")
    if not (a.dry_run or a.now or in_window(box)):
        sys.exit(f"fleet: {label(box)} is outside its maintenance window {box.get('maintenance_window')} ({box.get('timezone')}); use --now")
    if not a.now and (why := frozen(box)):
        sys.exit(f"fleet: {label(box)} is {why}; use --now")
    if not ROLLBACK_SCRIPT.exists():
        sys.exit(f"fleet: {ROLLBACK_SCRIPT} missing")
    scp_to(box, ROLLBACK_SCRIPT, "/root/bench-rollback.sh")
    env = []
    if a.release:
        read_manifest(a.release)
        scp_to(box, manifest_path(a.release), "/root/bench-rollback.manifest", "0644")
        env.append("--setenv=MANIFEST=/root/bench-rollback.manifest")
    if a.no_restore:
        env.append("--setenv=RESTORE=0")
    if a.confirm:
        env.append(f"--setenv=CONFIRM={a.confirm}")
    if a.same_code:
        env.append("--setenv=SAME_CODE_OK=1")
    if a.old_backup:
        env.append("--setenv=OLD_BACKUP_OK=1")
    if a.dry_run:
        rc, out = run_on(box, f"DRY_RUN=1 {' '.join(e.replace('--setenv=', '') for e in env)} /bin/bash /root/bench-rollback.sh", timeout=1800)
        print(out[-1500:])
        return 0 if "ROLLBACK-PLAN-OK" in out else 1
    print(f"== {label(box)} {box['host']}: rollback {'to release ' + a.release if a.release else 'of the last upgrade'}{' (code only)' if a.no_restore else ''}")
    unit = f"bench-rollback-{int(time.time())}"
    log, start = box_log(box, "bench-rollback")
    rc, out = run_on(box, f"systemd-run --unit={unit} --collect --setenv=HOME=/root {' '.join(env)} /bin/bash /root/bench-rollback.sh")
    if rc != 0:
        print(f"   could not start the rollback unit: {out}")
        return 1
    print(f"   started {unit}; log {log}")
    deadline, last, ok = time.time() + 3600, "", None
    while time.time() < deadline:
        time.sleep(20)
        rc, out = run_on(box, f"tail -n +{start + 1} {log} 2>/dev/null | {_verdict_then_last("ROLLBACK-OK|ROLLBACK-FAILED")}")
        tail = out.splitlines()[-1] if out else ""
        if tail != last:
            print(f"   {tail}")
            last = tail
        if any(l.startswith(("ROLLBACK-OK", "ROLLBACK-FAILED")) for l in out.splitlines()):
            ok = any(l.startswith("ROLLBACK-OK") for l in out.splitlines())
            break
    if ok is None:
        print("   timed out after 60 minutes")
        return 1
    said = (f" confirmed={a.confirm}" if a.confirm else "") + (" same-code" if a.same_code else "") + (" old-backup" if a.old_backup else "")
    log_action(f"rollback {box['id']} release={a.release or 'last-upgrade'} restore={not a.no_restore}{said} result={'ok' if ok else 'FAILED'}")
    if ok:
        r = check_box(box, inv, load_catalog())
        write_check(r)
        print(f"   post-rollback check {r['status']}: " + ("; ".join(x["message"] for x in r["findings"] if x["level"] != "INFO") or "clean"))
        push(inv, quiet=True)
    return 0 if ok else 1


def cmd_backup_pull(a, inv):
    """Mirror /library/backups/fleet from the box that runs fleet-backup-mail onto this hub,
    so the fleet's backups also sit on the hub. Keeps what the source keeps."""
    mail_box = _set_backup_box(inv)      # the returned value, not the name imported from checks (bound to None at import)
    if not mail_box:
        sys.exit("fleet: set backup_mail_box in the inventory to the box running fleet-backup-mail (not this machine)")
    dest = Path(a.dest or str(HUB_BACKUPS))
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    src = f"{mail_box['ssh_user']}@{mail_box['reach']['ssh']}:{HUB_BACKUPS}/"
    # The mirror follows deletions, so a source that stopped receiving backups (a disk that did
    # not mount, a folder rebuilt, a stray file in an empty one) would empty the second copy on
    # the very day it is needed. Refuse unless the source holds a file of the last two days.
    rc, seen = run_on(mail_box, f"find {HUB_BACKUPS} -type f -mtime -2 2>/dev/null | head -n 1", timeout=60)
    if rc == 0 and not seen.strip():
        log_action(f"backup-pull from={mail_box['id']} REFUSED: the source holds no file of the last two days")
        print(f"{mail_box['id']} holds no backup of the last two days under {HUB_BACKUPS}: refusing to mirror it over the copies kept here")
        return 1
    rc, err = rsync(src, str(dest) + "/", delete=True)
    print(err[-300:] if rc else f"backup copies mirrored from {mail_box['id']} to {dest}")
    log_action(f"backup-pull from={mail_box['id']} rc={rc}")
    if rc == 0:
        hub = next((b for b in inv["boxes"] if b.get("local")), None)
        print(f"Check: ls {dest}" + (f"; fleet check {hub['id']}  (its 'bak hub' age reads this mirror)" if hub else ""))
    return rc


def cmd_reboot(a, inv):
    """Reboot a box inside its maintenance window (or --now), then wait for it and re-check.
    Tills: the POS keeps selling offline in the browser during the two minutes a reboot takes.
    --all: every remote pull-mode box in canary order, stopping at the first failure."""
    catalog = load_catalog()
    if getattr(a, "all", False):
        rc = 0
        for b in select_boxes(inv, [], True):
            if b.get("local") or b["mode"] == "push" or b["status"] in ("suspended", "offboarded") or b.get("vm"):
                continue                          # (a practice box is off between rehearsals: reboot it by name when it is on)
            sub = argparse.Namespace(id=b["id"], now=a.now, all=False)
            rc = cmd_reboot(sub, inv)
            if rc:
                print(f"stopping after {b['id']}")
                return rc
        return rc
    box = select_boxes(inv, [a.id], False)[0]
    if box["mode"] == "push":
        sys.exit("fleet: offline box; reboot it on site")
    if not a.now and not in_window(box):
        sys.exit(f"fleet: outside the maintenance window {box.get('maintenance_window')} ({box.get('timezone')}); use --now")
    if not a.now and (why := frozen(box)):
        sys.exit(f"fleet: {label(box)} is {why}; use --now")
    # Never under a release run, and --now does not override that. (The window is the same for
    # a rollout and a restart, so the two meet at its opening.)
    if release_run_on(box):
        print(f"fleet: a release run is in progress on {label(box)}: not rebooted. Ask again when it has ended")
        return 1
    print(f"== {box['id']}: rebooting")
    log_action(f"reboot {box['id']} now={a.now}")
    rc, out = run_on(box, "systemd-run --on-active=2 --collect /bin/systemctl reboot", timeout=30)
    if rc:                                      # its web still answers, which says nothing of a restart
        print("   the box did not answer in time: whether it restarts is not known" if rc == 124
              else "   the box did not take the restart: " + (out.strip().splitlines() or ["no reason given"])[-1][-220:])
        return 1
    time.sleep(30)
    door = "/erp/api/method/ping" if is_frappe(box) else "/"            # what answers when the box is back
    for i in range(40):
        code = http_code(f"{box['reach']['http']}{door}", timeout=10)
        if code == "200":
            print(f"   back after ~{30 + i * 10}s")
            break
        time.sleep(10)
    else:
        print("   no answer after 7 minutes")
        return 1
    r = check_box(box, inv, catalog)
    write_check(r)
    print(f"   post-reboot check {r['status']}: " + ("; ".join(x["message"] for x in r["findings"] if x["level"] != "INFO") or "clean"))
    push(inv, quiet=True)
    return 0 if r["status"] not in ("CRIT", "STALE") else 1


SET_BY_THE_TOOL = {"role_to_run", "skip_role_on_error"}


def load_role_vars(path: Path) -> tuple[str, list[str]]:
    """A file of variables for one role run (`fleet runrole --vars`): JSON or YAML, a mapping of plain
    names. Returns the JSON text that goes to the box and the names, which go in the action log."""
    import json

    import yaml
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        sys.exit(f"fleet: --vars {path}: {e}")
    if not isinstance(data, dict) or not data:
        sys.exit(f"fleet: --vars {path}: must hold a mapping of variables")
    bad = [str(k) for k in data if not isinstance(k, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", k)]
    if bad:
        sys.exit(f"fleet: --vars {path}: not a variable name: {', '.join(bad)}")
    if SET_BY_THE_TOOL & set(data):
        sys.exit(f"fleet: --vars {path}: {', '.join(sorted(SET_BY_THE_TOOL & set(data)))} is set by the tool, not by a file")
    return json.dumps(data), sorted(data)


def cmd_self_update(a, inv):
    """The hub's install checkout brought to master and the tool installed from it: the way a
    session on the observer, or the operator at the task console, updates this tool."""
    hub = next((b for b in inv["boxes"] if b.get("role") == "hub"), None)
    if not hub or not hub.get("local"):
        sys.exit("fleet: self-update runs on the hub")
    ok, note = refresh_checkout(hub)
    if not ok:
        sys.exit(f"fleet: {note}")
    print(f"== {hub['id']}: {note}")
    # Through systemd, not in the caller's own process: a task console's unit keeps /usr read-only
    # for itself, and the install writes under /usr/local.
    unit = f"fleet-self-update-{int(time.time())}"
    rc, out, err = run_local(["systemd-run", f"--unit={unit}", "--wait", "--collect", "--pipe", "--quiet",
                              "/bin/bash", f"{IIAB_CHECKOUT}/scripts/fleet-install/install-fleet.sh"])
    print((out or err).strip()[-400:])
    log_action(f"self-update rc={rc} {note}")
    print(f"SELF-UPDATE-{'OK' if rc == 0 else 'FAILED'}")
    return 0 if rc == 0 else 1


def cmd_console_update(a, inv):
    """The fleet site's app brought to its main and the site's web, workers and scheduler
    restarted (the cache cleared first, so a changed hook is read). --migrate runs the site's
    migrations too."""
    hub = next((b for b in inv["boxes"] if b.get("role") == "hub"), None)
    if not hub or not hub.get("local"):
        sys.exit("fleet: console update runs on the hub")
    conf = load_push_conf() or {}
    site, bench_dir = conf.get("FLEET_SITE_NAME") or "fleet.local", hub.get("bench") or "/home/frappe/frappe-bench"
    app = f"{bench_dir}/apps/fleet_ops"
    rc, out, err = run_local(["sudo", "-u", "frappe", "git", "-C", app, "pull", "--ff-only", "origin", "main"])
    if rc != 0:
        print((err or out).strip()[-300:])
        sys.exit("fleet: the console's app could not be brought to main")
    rc, head, _ = run_local(["sudo", "-u", "frappe", "git", "-C", app, "rev-parse", "--short", "HEAD"])
    steps = [f"bench --site {site} clear-cache"] + ([f"bench --site {site} migrate"] if a.migrate else [])
    for step in steps:
        rc, out, err = run_local(["sudo", "-u", "frappe", "-H", "bash", "-lc", f"cd {bench_dir} && {step}"])
        if rc != 0:
            print((err or out).strip()[-300:])
            sys.exit(f"fleet: {step} failed")
    rc, units, _ = run_local(["systemctl", "list-units", "--no-pager", "--plain", "--no-legend", "frappe-bench-frappe-*"])
    names = [ln.split()[0] for ln in units.splitlines() if ln.strip() and ln.split()[0].endswith(".service")]
    if names:
        run_local(["systemctl", "restart", *names])
    # The site is asked through its own door (the public address: NGINX names the site), not the
    # bench's bare port, which answers 404 without a host name.
    url = (conf.get("FLEET_PUBLIC_URL") or conf.get("FLEET_SITE_URL") or "http://127.0.0.1:8000").rstrip("/")
    code = ""
    for _ in range(30):
        time.sleep(2)
        code = http_code(f"{url}/api/method/ping")
        if code == "200":
            break
    print(f"== {hub['id']}: fleet_ops at {head.strip()}; {len(names)} units restarted; the site answers {code}")
    log_action(f"console-update fleet_ops={head.strip()} migrate={bool(a.migrate)} units={len(names)} ping={code}")
    print(f"CONSOLE-UPDATE-{'OK' if code == '200' else 'FAILED'}")
    return 0 if code == "200" else 1


def refuse_while_moving(box: dict) -> None:
    """A box without a bench in a move between editions (under way, or stopped half way) takes no role run and no new
    setting until the move ends or its way back finishes it."""
    if is_frappe(box):
        return
    rc, out = run_on(box, "test -e /etc/iiab/fleet-edition.moving && echo moving || echo still")
    words = out.split()
    if rc != 0 or not ({"still", "moving"} & set(words)):   # not read (no answer from the box): nothing is changed either
        sys.exit(f"fleet: whether a move between editions is under way on {box['id']} could not be read (rc={rc}): nothing was changed; try again")
    if "moving" in words:
        sys.exit(f"fleet: a move between editions is under way or stopped half way on {box['id']}: let it end (or fleet rollback {box['id']}"
                 " finishes it), then try again; nothing was changed")


def cmd_runrole(a, inv):
    """IIAB roles run on the box itself (`runrole` reads the box's /etc/iiab/local_vars.yml);
    the hub only starts the run and follows its log. With --tags or --vars the run goes through
    run-one-role.yml, which takes them; both forms set skip_role_on_error false, as runrole does.
    With --reinstall the box's runrole installs the role again (`./runrole --reinstall ROLE`): a plain run
    skips the install tasks of a role already installed, so its checkout and copied scripts stay as they are."""
    box = select_boxes(inv, [a.id], False)[0]
    again = bool(getattr(a, "reinstall", False))
    if box["mode"] == "push":
        sys.exit("fleet: offline box; run the role on the box itself")
    if not re.fullmatch(r"[a-z0-9_-]+", a.role):
        sys.exit("fleet: role name must be a plain role directory name")
    if again and (a.tags or a.vars):
        sys.exit("fleet: --reinstall goes through the box's own runrole, which takes no --tags or --vars")
    text, names = load_role_vars(Path(a.vars)) if a.vars else ("", [])
    refuse_while_moving(box)                      # a move between editions under way or stopped half way: the role waits for it
    ok, note = refresh_checkout(box)
    if not ok:
        sys.exit(f"fleet: {note}")
    print(f"== {box['id']}: {note}")
    stamp = f"{dt.datetime.now():%Y%m%d-%H%M%S}"
    log = f"/opt/iiab/iiab/fleet-runrole-{a.role}-{stamp}.log"
    extra = ""
    if names:
        kept = STATE / f"runrole-vars-{box['id']}-{stamp}.json"       # the hub's own copy, with the run's record
        write_private(kept, text + "\n")
        remote = f"/root/fleet-runrole-vars-{stamp}.json"
        scp_to(box, kept, remote, "0600")
        extra = f" --extra-vars @{remote}"
        print(f"== {box['id']}: variables for this run: {', '.join(names)} (kept at {kept})")
    if a.tags or names:
        cmd = (f"cd /opt/iiab/iiab && ANSIBLE_LOG_PATH={log} ansible-playbook -i ansible_hosts run-one-role.yml --connection=local "
               f"--extra-vars '{{\"role_to_run\":\"{a.role}\",\"skip_role_on_error\":false}}'{extra}"
               + (f" --tags {shlex.quote(a.tags)}" if a.tags else ""))
    else:
        cmd = f"cd /opt/iiab/iiab && ./runrole {'--reinstall ' if again else ''}{a.role} {log}"      # runrole only runs from the top of the checkout
    unit = f"fleet-runrole-{int(time.time())}"
    # under the release lock that moves and upgrades take: never beside one (a move, or an upgrade, started meanwhile waits its turn)
    cmd = (f"flock -n -E 75 /run/lock/bench-release.lock /bin/bash -lc {shlex.quote(cmd)}; rc=$?; "
           f"[ $rc -ne 75 ] || echo 'RUNROLE-FAILED: an upgrade or a move is running on this box; nothing was run' >> {log}; exit $rc")
    rc, out = run_on(box, f"systemd-run --unit={unit} --collect --setenv=HOME=/root /bin/bash -lc {shlex.quote(cmd)}")
    if rc != 0:
        print(out)
        return 1
    print(f"== {box['id']}: role {a.role}{' tags ' + a.tags if a.tags else ''}{' installed again' if again else ''} started ({unit}); log {log}")
    log_action(f"runrole {box['id']} role={a.role} tags={a.tags or '-'} vars={','.join(names) or '-'}{' reinstall=yes' if again else ''} log={log}")
    seen = 0
    for _ in range(360):                       # follow for up to 2 h
        time.sleep(20)
        rc, out = run_on(box, f"wc -l < {log} 2>/dev/null; systemctl is-active {unit} 2>/dev/null")
        if rc == 255 or rc == 124:             # ssh failed or timed out: the box was not read, the unit has not ended for that
            continue
        parts = out.split()
        n = int(parts[0]) if parts and parts[0].isdigit() else 0
        active = parts[-1] if parts else "unknown"
        if n > seen:
            rc, chunk = run_on(box, f"sed -n '{seen + 1},{n}p' {log}")
            print(chunk)
            seen = n
        if active not in ("active", "activating"):
            rc, tail = run_on(box, f"tail -n 25 {log}")
            print(tail)
            ok = "failed=0" in tail and "unreachable=0" in tail
            print(f"RUNROLE-{'OK' if ok else 'FAILED'} {box['id']} {a.role}")
            return 0 if ok else 1
    print("still running after 2 h; follow the log on the box")
    return 1
