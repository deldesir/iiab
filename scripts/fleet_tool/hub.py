"""Whether this machine acts as the hub. A hub restored from an export carries the whole fleet's records
and none of its duties: while /etc/iiab/fleet-quiet is there, the tool reads what is stored on this
machine and refuses everything else, the hub's timers and the task console do not start (their units
look for the same file), and the fleet site runs no scheduled job and sends no mail."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

from .config import INVENTORY, PUSH_CONF, log_action, paint, read_conf, write_private
from .transport import http_code, run_local

QUIET = Path(os.environ.get("FLEET_QUIET", "/etc/iiab/fleet-quiet"))
SITES = Path(os.environ.get("FLEET_SITES", "/home/frappe/frappe-bench/sites"))
LEASE_KEY = Path(os.environ.get("FLEET_LEASE_KEY", "/etc/iiab/fleet-lease.key"))
TIMERS = ["fleet-check.timer", "fleet-backup-pull.timer", "fleet-export.timer"]
CONSOLE = "semaphore.service"
SITE_QUIET = {"pause_scheduler": 1, "mute_emails": 1}   # Frappe's own two settings: no scheduled job, no outgoing mail

# What a quiet hub still answers: the commands, or their actions, that only read this machine's files.
# A command that is not here is refused, so a new one is refused until someone has thought about it.
READS = {"list": None, "status": None, "digest": None, "hub": None, "lease": {"status", "show"}, "manifest": {"list", "show"},
         "edition": {"list", "show"}, "vars": {"show"}}


def quiet_reason() -> str | None:
    """Why this machine is quiet, or None when it acts. A file nobody can read counts as quiet."""
    try:
        return QUIET.read_text().strip().splitlines()[0] or "no reason recorded"
    except FileNotFoundError:
        return None
    except (OSError, IndexError):
        return "no reason recorded"


def only_reads(a) -> bool:
    if a.cmd not in READS or (a.cmd == "digest" and a.send):
        return False
    actions = READS[a.cmd]
    return actions is None or getattr(a, "action", None) in actions


def refuse_when_quiet(a) -> None:
    """The one gate every command passes before it reads the inventory or takes the lock."""
    why = quiet_reason()
    if why and not only_reads(a):
        sys.exit(f"fleet: this hub is quiet ({why}): it shows the fleet and acts on nothing. `fleet hub` says what that means.")


def set_site_quiet(site: str, on: bool) -> bool:
    """Frappe's two settings in one site's own configuration, set or taken out; the file keeps its owner and mode."""
    p = SITES / site / "site_config.json"
    if not p.is_file():
        return False
    st, conf = p.stat(), json.loads(p.read_text())
    for k, v in SITE_QUIET.items():
        if on:
            conf[k] = v
        else:
            conf.pop(k, None)
    tmp = p.with_name(p.name + ".fleet-hub.tmp")
    write_private(tmp, json.dumps(conf, indent=1) + "\n")
    os.chown(tmp, st.st_uid, st.st_gid)
    os.chmod(tmp, st.st_mode & 0o777)
    os.replace(tmp, p)
    return True


def fleet_site() -> str:
    return read_conf(PUSH_CONF).get("FLEET_SITE_NAME") or "fleet.local"


def go_quiet(reason: str) -> None:
    """The file first: from then on nothing here starts by itself, whatever happens to the steps after it. A
    machine that has the file already keeps it and is stopped again."""
    if not QUIET.exists():
        write_private(QUIET, f"{reason}\nsince={dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}\n")
    set_site_quiet(fleet_site(), True)
    for unit in [*TIMERS, *(t.replace(".timer", ".service") for t in TIMERS), CONSOLE]:
        run_local(["systemctl", "disable", "--now", unit])      # a unit this machine lacks is already quiet
    log_action(f"hub quiet reason={quiet_reason()!r}")


def still_running() -> list[str]:
    return [u for u in [*TIMERS, CONSOLE] if run_local(["systemctl", "is-active", u])[1].strip() in ("active", "activating", "reloading")]


def cmd_hub(a, inv=None) -> int:
    why = quiet_reason()
    if a.action == "quiet":
        go_quiet(a.reason)
        left = still_running()
        print(f"STILL RUNNING: {', '.join(left)}" if left else "This hub is quiet: no check, no renewal, no mail, no task; the fleet's records stay readable.")
        print("Undo: fleet hub act --other-hub off")
        return 1 if left else 0
    if a.action == "act":
        if not why:
            print("this hub acts already")
            return 0
        if not a.other_hub:
            sys.exit("fleet: two hubs never act at once. Say where the other one stands: --other-hub off (lost, or switched off) or --other-hub quiet (`fleet hub quiet` was run there)")
        if not LEASE_KEY.is_file():
            sys.exit(f"fleet: no lease signing key at {LEASE_KEY}: this hub could renew no lease. It stays in the export until it is asked for (scripts/FLEET.md, \"A hub restored from its export\")")
        other = next((ln.partition("=")[2] for ln in QUIET.read_text().splitlines() if ln.startswith("other=")), "")
        if a.other_hub == "off" and other and http_code(f"{other.rstrip('/')}/api/method/ping", timeout=10) == "200":
            sys.exit(f"fleet: the hub this one was restored from answers at {other}: it is not off. Two hubs never act at once. "
                     "Run `fleet hub quiet` there first, then `fleet hub act --other-hub quiet` here.")
        set_site_quiet(fleet_site(), False)
        QUIET.unlink()                                          # before the units: each looks for it when it starts
        failed = [u for u in [CONSOLE, *TIMERS] if run_local(["systemctl", "enable", "--now", u])[0] != 0]
        log_action(f"hub act other={a.other_hub}")
        print("This hub acts from now on: its timers run and its commands reach the boxes.")
        if failed:
            print(f"NOT STARTED: {', '.join(failed)}")
        print("Next: fleet list (the `local: true` box must be this machine), then fleet check --all --no-push\nUndo: fleet hub quiet")
        return 1 if failed else 0
    if not why:
        print("this machine acts as the hub" if INVENTORY.exists() else "no fleet inventory here: this machine is not a hub")
        return 0
    print(paint(f"QUIET: {why}", "yellow"))
    print("\n".join(f"  {ln}" for ln in QUIET.read_text().splitlines()[1:]))
    left = still_running()
    if left:
        print(f"STILL RUNNING: {', '.join(left)} (fleet hub quiet stops them)")
    print("It answers from its own files: list, status, digest, lease status|show, manifest list|show, edition list|show, vars show.\n"
          "It acts once `fleet hub act` is run, when no other hub does.")
    return 1 if left else 0
