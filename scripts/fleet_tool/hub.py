"""Whether this machine acts as the hub. A hub restored from an export carries the whole fleet's records
and none of its duties: while /etc/iiab/fleet-quiet is there, the tool reads what is stored on this
machine and refuses everything else, the hub's timers and the task console do not start (their units
look for the same file), and the restored sites run no scheduled job and send no mail."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from .config import INVENTORY, PUSH_CONF, STATE, log_action, paint, read_conf, write_private
from .lease import LEASE_KEY, pub_path
from .transport import http_code, local_addresses, run_local

QUIET = Path(os.environ.get("FLEET_QUIET", "/etc/iiab/fleet-quiet"))
SITES = Path(os.environ.get("FLEET_SITES", "/home/frappe/frappe-bench/sites"))
CONSOLE_CONF = Path(os.environ.get("FLEET_CONSOLE_CONF", "/etc/semaphore/config.json"))     # there when the task console is installed
TIMERS = ["fleet-check.timer", "fleet-backup-pull.timer", "fleet-export.timer"]
SERVICES = ["fleet-check.service", "fleet-digest.service", "fleet-backup-pull.service", "fleet-export.service"]
CONSOLE = "semaphore.service"
SITE_QUIET = {"pause_scheduler": 1, "mute_emails": 1}   # Frappe's own two settings: no scheduled job, no outgoing mail
RESTORED = "restored_from_export"                       # the import writes it into each site it restores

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


def quiet_note(key: str) -> str:
    """One `key=value` line of the quiet file (where the other hub answers, an import that did not end)."""
    try:
        return next((ln.partition("=")[2].strip() for ln in QUIET.read_text().splitlines() if ln.startswith(f"{key}=")), "")
    except OSError:
        return ""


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


# ---- the sites

def site_conf(site: str) -> dict:
    try:
        return json.loads((SITES / site / "site_config.json").read_text())
    except (OSError, ValueError):
        return {}


def hub_sites() -> list[str]:
    """The fleet site, and every site an import brought here."""
    fleet = read_conf(PUSH_CONF).get("FLEET_SITE_NAME") or "fleet.local"
    return [fleet, *sorted(p.parent.name for p in SITES.glob("*/site_config.json") if p.parent.name != fleet and site_conf(p.parent.name).get(RESTORED))]


def set_site_quiet(site: str, on: bool) -> None:
    """Frappe's two settings in one site's own configuration, set or taken out; the file keeps its owner and mode."""
    p = SITES / site / "site_config.json"
    if not p.is_file():
        return
    st, conf = p.stat(), json.loads(p.read_text())
    for k, v in SITE_QUIET.items():
        if on:
            conf[k] = v
        else:
            conf.pop(k, None)
    if not on:
        conf.pop(RESTORED, None)            # in use from here on: a later import leaves it as it is
    tmp = p.with_name(p.name + ".fleet-hub.tmp")
    write_private(tmp, json.dumps(conf, indent=1) + "\n")
    os.chown(tmp, st.st_uid, st.st_gid)
    os.chmod(tmp, st.st_mode & 0o777)
    os.replace(tmp, p)


# ---- what still runs

def held() -> bool:
    """Whether another fleet command that writes is at work (it holds the inventory's lock)."""
    try:
        with open(STATE / ".lock") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def not_quiet_yet() -> list[str]:
    """What still acts on a machine that should be quiet, read from the machine and not from what was asked of it."""
    out = [f"{u} is running" for u in [*TIMERS, *SERVICES, CONSOLE] if run_local(["systemctl", "is-active", u])[1].strip() in ("active", "activating", "reloading")]
    out += [f"{s} has no {k}: 1" for s in hub_sites() if (SITES / s / "site_config.json").is_file() for k in SITE_QUIET if not site_conf(s).get(k)]
    if held():
        out.append("a fleet command started earlier is still at work (`fuser -v /var/lib/fleet/.lock` names it)")
    return out


def restart_bench() -> None:
    """The bench's processes keep the settings they started with."""
    run_local(["systemctl", "try-restart", "frappe-bench-frappe-*.service"])


def go_quiet(reason: str, other: str | None) -> None:
    """The file first: from then on nothing here starts by itself, whatever happens to the steps after it. A
    machine that has the file already keeps it and is stopped again."""
    if not QUIET.exists():
        write_private(QUIET, f"{reason}\nsince={dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}\n" + (f"other={other}\n" if other else ""))
    for unit in [*TIMERS, *SERVICES, CONSOLE]:
        run_local(["systemctl", "disable", "--now", unit])      # a unit this machine lacks is already quiet
    for site in hub_sites():
        set_site_quiet(site, True)
    restart_bench()
    log_action(f"hub quiet reason={quiet_reason()!r}")


# ---- acting again

def sign_of_life(url: str) -> str:
    """How the other hub shows that it is on, or "". Its timers run without its web server, so the machine is asked too."""
    code = http_code(f"{url}/api/method/ping", timeout=10)
    if code != "000":                                   # a refusal or an error page is an answer too
        return f"its web server says {code}"
    host = urlsplit(url).hostname or ""
    if run_local(["ping", "-c", "2", "-W", "3", host])[0] == 0:
        return "it answers a ping"
    if run_local(["timeout", "8", "bash", "-c", 'exec 3<>"/dev/tcp/$0/22"', host])[0] == 0:
        return "its ssh port is open"
    return ""


def refuse_to_act(a) -> None:
    """Everything that has to hold before this machine acts. Nothing is changed until all of it does."""
    if quiet_note("unfinished"):
        sys.exit("fleet: the last import on this machine did not end: run it again first (scripts/fleet-install/import-control-plane.sh)")
    if not INVENTORY.exists():
        sys.exit(f"fleet: no inventory at {INVENTORY}: this machine has no fleet to act on")
    import yaml
    boxes = (yaml.safe_load(INVENTORY.read_text()) or {}).get("boxes") or []
    here = local_addresses() - {"localhost", "127.0.0.1"}
    mine = [b for b in boxes if b.get("local")]
    if len(mine) != 1 or not {mine[0].get("host"), (mine[0].get("reach") or {}).get("ssh")} & here:
        sys.exit(f"fleet: the inventory's own machine (`local: true`) is {', '.join(b['id'] for b in mine) or 'nowhere'}, and it is not this one: what is meant for it would run here. "
                 f"In {INVENTORY}, take `local: true` off that record and put it on this machine's own, with its address as `host`.")
    if not LEASE_KEY.is_file():
        sys.exit(f"fleet: no lease signing key at {LEASE_KEY}: this hub could renew no lease. `import-control-plane.sh BUNDLE --lease-secrets` brings it from the export")
    if run_local(["openssl", "pkey", "-in", str(LEASE_KEY), "-pubout"])[1].split() != (pub_path().read_text().split() if pub_path().is_file() else None):
        sys.exit(f"fleet: {LEASE_KEY} is not the pair of {pub_path()}: the boxes would refuse its leases")
    if not a.other_hub:
        sys.exit("fleet: two hubs never act at once. Say where the other one stands: --other-hub quiet (`fleet hub quiet` was run there), "
                 "--other-hub off (lost, or switched off), or --other-hub none (there is no other)")
    if a.other_hub == "off":
        other = (a.other_url or quiet_note("other")).rstrip("/")
        if not other:
            sys.exit("fleet: nothing here says where the other hub answers, so nothing can say that it is off: add --other-url http://ADDRESS:8931")
        if sign := sign_of_life(other):
            sys.exit(f"fleet: the other hub answers at {other} ({sign}): it is not off. Two hubs never act at once. "
                     "Run `fleet hub quiet` there first, then `fleet hub act --other-hub quiet` here.")


def act(a) -> int:
    refuse_to_act(a)
    for site in hub_sites():
        set_site_quiet(site, False)
    QUIET.unlink()                                      # before the units: each looks for it when it starts
    restart_bench()
    units = [*([CONSOLE] if CONSOLE_CONF.exists() else []), *TIMERS]
    failed = [u for u in units if run_local(["systemctl", "enable", "--now", u])[0] != 0]
    log_action(f"hub act other={a.other_hub}")
    print("This hub acts from now on: its timers run and its commands reach the boxes.")
    if failed:
        print(f"NOT STARTED: {', '.join(failed)}")
    print("Next: fleet check --all --no-push, then the steps after it in scripts/FLEET.md (\"A hub restored from its export\")\nUndo: fleet hub quiet")
    return 1 if failed else 0


def cmd_hub(a, inv=None) -> int:
    why = quiet_reason()
    if a.action == "act" and why:
        return act(a)
    if a.action == "quiet":
        go_quiet(a.reason, a.other_url)
        why = quiet_reason()
    if not why:
        print("this machine acts as the hub" if INVENTORY.exists() else "no fleet inventory here: this machine is not a hub")
        return 0
    left = not_quiet_yet()
    print(paint(f"QUIET: {why}", "yellow") if not left else paint(f"NOT QUIET YET: {why}", "red"))
    try:
        print("\n".join(f"  {ln}" for ln in QUIET.read_text().splitlines()[1:]))
    except OSError:
        pass
    for line in left:
        print(f"  STILL: {line}")
    if left:
        print("`fleet hub quiet` stops the units and sets the sites; a command at work ends by itself.")
        return 1
    print("No check, no renewal, no mail, no task. It answers from its own files: list, status, digest, lease status|show, manifest list|show, edition list|show, vars show.\n"
          "It acts once `fleet hub act` is run here, when no other hub does.")
    return 0
