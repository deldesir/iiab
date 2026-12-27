"""Whether this machine acts as the hub. A hub restored from an export carries the whole fleet's records
and none of its duties: while /etc/iiab/fleet-quiet is there, the tool reads what is stored on this
machine and refuses everything else, the hub's timers and the task console do not start (their units
look for the same file), and the restored sites run no scheduled job and send no mail."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from .config import INVENTORY, PUSH_CONF, log_action, paint, read_conf, write_private
from .lease import LEASE_KEY, pub_path
from .transport import http_code, local_addresses, run_local, run_on

QUIET = Path(os.environ.get("FLEET_QUIET", "/etc/iiab/fleet-quiet"))
SITES = Path(os.environ.get("FLEET_SITES", "/home/frappe/frappe-bench/sites"))
CONSOLE_CONF = Path(os.environ.get("FLEET_CONSOLE_CONF", "/etc/semaphore/config.json"))     # there when the task console is installed
TIMERS = ["fleet-check.timer", "fleet-backup-pull.timer", "fleet-export.timer"]
SERVICES = ["fleet-check.service", "fleet-digest.service", "fleet-backup-pull.service", "fleet-export.service"]
CONSOLE = "semaphore.service"
SITE_QUIET = {"pause_scheduler": 1, "mute_emails": 1}   # Frappe's own two settings: no scheduled job, no outgoing mail
BEFORE = "before_fleet_quiet"                           # what a site had of the two before, put back when the hub acts again
RESTORED = "restored_from_export"                       # the import writes it into each site it restores
CAME = "came_with_the_hub"                              # the same, once that site is in use: an import leaves it as it is
PROC = Path("/proc")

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


def bench_sites() -> list[str]:
    return sorted(p.parent.name for p in SITES.glob("*/site_config.json"))


def hub_sites() -> list[str]:
    """The fleet site, every site an import brought here, and every site `fleet hub quiet --own-sites` paused."""
    fleet = read_conf(PUSH_CONF).get("FLEET_SITE_NAME") or "fleet.local"
    return [fleet, *(s for s in bench_sites() if s != fleet and {RESTORED, CAME, BEFORE} & set(site_conf(s)))]


def set_site_quiet(site: str, on: bool) -> None:
    """Frappe's two settings in one site's own configuration, set, or put back as they were; the file keeps its owner and mode."""
    p = SITES / site / "site_config.json"
    if not p.is_file():
        return
    st, conf = p.stat(), json.loads(p.read_text())
    if on:
        conf.setdefault(BEFORE, {k: conf[k] for k in SITE_QUIET if k in conf})
        conf.update(SITE_QUIET)
    else:
        before = conf.pop(BEFORE, {})
        for k in SITE_QUIET:
            conf.pop(k, None)
        conf.update(before)                 # a site that was muted on purpose stays muted
        if RESTORED in conf:
            conf[CAME] = conf.pop(RESTORED)
    tmp = p.with_name(p.name + ".fleet-hub.tmp")
    write_private(tmp, json.dumps(conf, indent=1) + "\n")
    os.chown(tmp, st.st_uid, st.st_gid)
    os.chmod(tmp, st.st_mode & 0o777)
    os.replace(tmp, p)


# ---- what still runs

def at_work() -> list[str]:
    """The fleet commands at work on this machine that do more than read. Some of them (a role run on a box, the
    backup mirror) hold no lock, so the processes are read."""
    out = []
    for p in sorted(PROC.glob("[0-9]*/cmdline")):
        try:
            argv = p.read_bytes().decode(errors="replace").split("\0")[:-1]
        except OSError:                     # it ended meanwhile
            continue
        if len(argv) > 2 and "python" in Path(argv[0]).name and Path(argv[1]).name == "fleet" and READS.get(argv[2], "") is not None:
            out.append(f"`fleet {' '.join(argv[2:4])}` is at work (process {p.parent.name})")
    return out


def not_quiet_yet() -> list[str]:
    """What still acts on a machine that should be quiet, read from the machine and not from what was asked of it."""
    out = [f"{u} is running" for u in [*TIMERS, *SERVICES, CONSOLE] if run_local(["systemctl", "is-active", u])[1].strip() in ("active", "activating", "reloading")]
    out += [f"{s} has no {k}: 1" for s in hub_sites() if (SITES / s / "site_config.json").is_file() for k in SITE_QUIET if not site_conf(s).get(k)]
    return out + at_work()


def restart_bench() -> None:
    """The bench's processes keep the settings they started with."""
    run_local(["systemctl", "try-restart", "frappe-bench-frappe-*.service"])


def go_quiet(reason: str, other: str | None, own_sites: bool = False) -> None:
    """The file first: from then on nothing here starts by itself, whatever happens to the steps after it. A
    machine that has the file already keeps it and is stopped again. With `own_sites`, the bench's other sites are
    paused too: for a machine whose sites another one takes over."""
    if not QUIET.exists():
        write_private(QUIET, f"{reason}\nsince={dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}\n" + (f"other={other}\n" if other else ""))
    for unit in [*TIMERS, *SERVICES, CONSOLE]:
        run_local(["systemctl", "disable", "--now", unit])      # a unit this machine lacks is already quiet
    for site in bench_sites() if own_sites else hub_sites():
        set_site_quiet(site, True)
    restart_bench()
    log_action(f"hub quiet reason={quiet_reason()!r}")


# ---- acting again

def answers(host: str) -> str:
    """How a machine shows that it is on, or ""."""
    if run_local(["ping", "-c", "2", "-W", "3", host])[0] == 0:
        return "it answers a ping"
    if run_local(["timeout", "8", "bash", "-c", 'exec 3<>"/dev/tcp/$0/22"', host])[0] == 0:
        return "its ssh port is open"
    return ""


def sign_of_life(url: str) -> str:
    """How the other hub shows that it is on, or "". Its timers run without its web server, so the machine is asked too."""
    code = http_code(f"{url}/api/method/ping", timeout=10)
    return f"its web server says {code}" if code != "000" else answers(urlsplit(url).hostname or "")     # a refusal or an error page is an answer too


def ssh_address(box: dict) -> str:
    return (box.get("reach") or {}).get("ssh") or box.get("host") or ""


def refuse_unless_the_other_is(state: str, other: str, inv: dict) -> None:
    """The word of whoever types is not enough: the other hub is asked, and silence counts only when this machine
    hears the rest of the fleet. `other` is where the other hub's console answers, or ""."""
    host = urlsplit(other).hostname or ""
    if other and (urlsplit(other).scheme not in ("http", "https") or not host):
        sys.exit(f"fleet: {other} is no address of a console: --other-url http://ADDRESS:8931")
    here = local_addresses()
    if state == "none":
        if host and host not in here:
            sys.exit(f"fleet: this hub was restored from the one at {other}, so there is another: say --other-hub quiet or --other-hub off")
        return
    if not other:
        sys.exit("fleet: nothing here says where the other hub answers, so nothing can say how it stands: add --other-url http://ADDRESS:8931")
    if state == "quiet":
        user = (inv.get("defaults") or {}).get("ssh_user") or "root"
        rc, out = run_on({"id": host, "ssh_user": user, "reach": {"ssh": host}}, "/usr/local/sbin/fleet hub", timeout=60)
        if rc != 0 or "QUIET: " not in out:
            said = (out.splitlines() or ["nothing"])[0][:160]
            sys.exit(f"fleet: the hub at {host} does not say that it is quiet (`fleet hub` there: {said}). Two hubs never act at once. "
                     "Run `fleet hub quiet` there, with this machine's key among its root keys, or switch it off and say --other-hub off.")
        return
    if sign := sign_of_life(other):
        sys.exit(f"fleet: the other hub answers at {other} ({sign}): it is not off. Two hubs never act at once. "
                 "Run `fleet hub quiet` there first, then `fleet hub act --other-hub quiet` here.")
    rest = sorted({ssh_address(b) for b in inv.get("boxes") or [] if b.get("status") != "offboarded"} - here - {"", host})
    if rest:
        with ThreadPoolExecutor(len(rest)) as pool:
            if not any(pool.map(answers, rest)):
                sys.exit("fleet: the other hub is silent, and so is every box of the inventory: this machine may be the one without a network. Try again when a box answers.")


def refuse_to_act(a) -> None:
    """Everything that has to hold before this machine acts. Nothing is changed until all of it does."""
    if quiet_note("unfinished"):
        sys.exit("fleet: the last import on this machine did not end: run it again first (scripts/fleet-install/import-control-plane.sh)")
    if not INVENTORY.exists():
        sys.exit(f"fleet: no inventory at {INVENTORY}: this machine has no fleet to act on")
    import yaml
    inv = yaml.safe_load(INVENTORY.read_text()) or {}
    boxes = inv.get("boxes") or []
    here = local_addresses() - {"localhost", "127.0.0.1"}
    mine = [b for b in boxes if b.get("local")]         # one, or several when this machine carries more than the hub
    others = [b["id"] for b in mine if not {b.get("host"), (b.get("reach") or {}).get("ssh")} & here]
    if others or not mine:
        sys.exit(f"fleet: `local: true` is on {', '.join(others) or 'no record'}, and that is not this machine: what is meant for it would run here. "
                 f"In {INVENTORY}, take it off each record of the other machine and put it on this machine's own, with its address as `host`.")
    named = next((b for b in boxes if b.get("role") == "hub"), {})
    if not any(b is named for b in mine):
        sys.exit(f"fleet: this machine is {mine[0]['id']} and the inventory's hub is {named.get('id', 'nowhere')}: in {INVENTORY}, `role: hub` goes to this machine's record and leaves the other one")
    if not LEASE_KEY.is_file():
        sys.exit(f"fleet: no lease signing key at {LEASE_KEY}: this hub could renew no lease. `import-control-plane.sh BUNDLE --lease-secrets` brings it from the export")
    if run_local(["openssl", "pkey", "-in", str(LEASE_KEY), "-pubout"])[1].split() != (pub_path().read_text().split() if pub_path().is_file() else None):
        sys.exit(f"fleet: {LEASE_KEY} is not the pair of {pub_path()}: the boxes would refuse its leases")
    if not a.other_hub:
        sys.exit("fleet: two hubs never act at once. Say where the other one stands: --other-hub quiet (`fleet hub quiet` was run there), "
                 "--other-hub off (lost, or switched off), or --other-hub none (there is no other)")
    refuse_unless_the_other_is(a.other_hub, (a.other_url or quiet_note("other")).rstrip("/"), inv)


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
        go_quiet(a.reason, a.other_url, a.own_sites)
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
    if own := [s for s in bench_sites() if s not in hub_sites()]:
        print(f"  Not the hub's, so they go on with their jobs and their mail: {', '.join(own)} (`fleet hub quiet --own-sites` pauses them too)")
    if left:
        print("`fleet hub quiet` stops the units and sets the sites; a command at work ends by itself.")
        return 1
    print("No check, no renewal, no mail, no task. It answers from its own files: list, status, digest, lease status|show, manifest list|show, edition list|show, vars show.\n"
          "It acts once `fleet hub act` is run here, when no other hub does.")
    return 0
