"""What the hub installs on a box: the agent, a key, a hostname; the private copies of each box's local_vars."""
from __future__ import annotations

import json
import os
import re
import shlex
import sys

from .config import EDITION_REACH, EDITION_SCRIPT, ID_RE, PUSH_CONF, SCRIPTS, STATE, UPGRADE_SCRIPT, VARS_DIR, data_of, in_window, is_frappe, label, load_catalog, log_action, monitored_units, read_conf, require_targets, select_boxes, write_private
from .site import agent_token_for, push, push_token_for
from .transport import run_on, scp_to


def freeze_windows_text(box: dict) -> str:
    """The box's freeze windows as the agent reads them: `from..to` pairs joined by spaces."""
    return " ".join(f"{w['from']}..{w['to']}" for w in box.get("freeze_windows") or [])


def agent_conf_pairs(box: dict) -> list[tuple[str, object]]:
    """The agent's configuration on a box, line by line. A push-mode box reports to the fleet site, so the hub's
    public address is required for it; a box the hub reaches needs the agent for its lease and
    its backup only, and may carry no address. DATA and DBS are what `fleet-agent backup` copies,
    from the catalog rows of the services the box carries."""
    conf = read_conf(PUSH_CONF)
    hub = conf.get("FLEET_PUBLIC_URL") or ""
    if not hub and box["mode"] == "push":
        sys.exit("fleet: FLEET_PUBLIC_URL is not set in the fleet configuration")
    kuma = f"{conf['KUMA_URL'].rstrip('/')}/api/push/{push_token_for(box['id'], conf['KUMA_PUSH_TOKEN'])}" if conf.get("KUMA_URL") and conf.get("KUMA_PUSH_TOKEN") else ""
    catalog = load_catalog()
    data, dbs = data_of(box, catalog)
    return [("FLEET_BOX_ID", box["id"]), ("FLEET_HUB_URL", hub), ("FLEET_AGENT_TOKEN", agent_token_for(box["id"]) if hub else ""),
            ("KUMA_PUSH_URL", kuma), ("PLATFORM", box.get("platform", "frappe")), ("SITE", box["site"]), ("BENCH", box["bench"]),
            ("UNITS", " ".join(monitored_units(box, catalog))), ("DATA", " ".join(data)), ("DBS", " ".join(dbs)),
            ("MAINTENANCE_WINDOW", box.get("maintenance_window", "")), ("TIMEZONE", box.get("timezone", "UTC")),
            ("FREEZE_WINDOWS", freeze_windows_text(box)),
            # a box without a bench the hub cannot reach takes its editions by its agent; one the hub reaches is moved by the hub only
            ("EDITION_BY_AGENT", "1" if box["mode"] == "push" and not is_frappe(box) else "")]


AGENT_CONF_HEADER = "# fleet-agent configuration for {box_id} (0600). Reports go to the fleet site on the hub.\n"


def agent_conf_text(box: dict) -> str:
    """The agent's configuration on a box, as roles/fleet_agent/templates/fleet-agent.conf.j2 writes it
    from the box's block and its secret file (the tests hold the two together)."""
    return AGENT_CONF_HEADER.format(box_id=box["id"]) + "".join(f"{k}={v}\n" for k, v in agent_conf_pairs(box))


# The role that installs the agent on a box (roles/fleet_agent): the hub writes the box's settings in one
# marked block of its local_vars.yml and its secrets in a root-only file, then runs the role on the box.
AGENT_SECRET_KEYS = ("FLEET_AGENT_TOKEN", "KUMA_PUSH_URL")        # never in local_vars.yml, which the hub copies
AGENT_SECRET_FILE = "/etc/iiab/fleet-agent.secret"
AGENT_BLOCK_FILE = "/etc/iiab/fleet-agent.block"
BLOCK_BEGIN = "# BEGIN fleet_agent: written by the hub (fleet deploy-agent, fleet lease deploy); change it there"
BLOCK_END = "# END fleet_agent"
ROLE_PROBE = ("test -d /opt/iiab/iiab/roles/fleet_agent/tasks && echo FLEET-AGENT-ROLE; "
              "test -f /etc/iiab/fleet-lease.code && echo FLEET-AGENT-LEASE; "
              "systemctl is-enabled fleet-agent.timer >/dev/null 2>&1 && echo FLEET-AGENT-REPORT; exit 0")
# runrole asks on the terminal for a role already installed: without a terminal of its own (a new session)
# the question falls through, as edition-run.sh runs its roles
RUNROLE_CMD = ("cd /opt/iiab/iiab && setsid -w ./runrole fleet_agent /var/log/fleet-agent-role.log </dev/null >/dev/null 2>&1; "
               "rc=$?; tail -n 3 /var/log/fleet-agent-role.log 2>/dev/null; echo FLEET-AGENT-ROLE-RC=$rc; exit $rc")
# The box's side of the block: replace the marked block in local_vars.yml (or add it at the end), keep the
# rest and the file's mode, write it beside and rename it over, and say whether anything changed.
SPLICE_PY = r"""
import os, sys
lv, blk, begin, end = os.environ.get("FLEET_LOCAL_VARS", "/etc/iiab/local_vars.yml"), sys.argv[1], sys.argv[2], sys.argv[3]
block = open(blk).read().rstrip("\n") + "\n"
text = open(lv).read() if os.path.exists(lv) else ""
out, inside, done = [], False, False
for line in text.splitlines(keepends=True):
    s = line.rstrip("\n")
    if s == begin:
        inside = True
        if not done:
            out.append(block)
            done = True
        continue
    if inside:
        inside = s != end
        continue
    out.append(line)
if inside:
    sys.exit("local_vars.yml holds a fleet_agent block with no end line: nothing was changed")
if not done:
    if out and not out[-1].endswith("\n"):
        out[-1] += "\n"
    out.append(("\n" if out else "") + block)
new = "".join(out)
if new != text:
    tmp = lv + ".fleet-agent.tmp"
    with open(tmp, "w") as f:
        f.write(new)
    if os.path.exists(lv):
        os.chmod(tmp, os.stat(lv).st_mode & 0o7777)
    os.replace(tmp, lv)
os.remove(blk)
print("FLEET-AGENT-BLOCK " + ("changed" if new != text else "unchanged"))
"""


def agent_block_text(box: dict, report: bool, lease: bool) -> str:
    """The box's settings as the role reads them: its switches, and the plain half of its configuration."""
    lines = [BLOCK_BEGIN, "fleet_agent_install: True", "fleet_agent_enabled: True",
             f"fleet_agent_report: {report}", f"fleet_agent_lease: {lease}", "fleet_agent_settings:"]
    lines += [f"  {k}: {json.dumps(f'{v}')}" for k, v in agent_conf_pairs(box) if k not in AGENT_SECRET_KEYS]
    return "\n".join(lines + [BLOCK_END]) + "\n"


def agent_secret_text(box: dict) -> str:
    return (f"# fleet-agent secrets for {box['id']} (0600), written by the hub, read by roles/fleet_agent\n"
            + "".join(f"{k}={v}\n" for k, v in agent_conf_pairs(box) if k in AGENT_SECRET_KEYS))


def role_on_box(box: dict) -> tuple[bool, bool, bool]:
    """Whether the box's checkout carries roles/fleet_agent, whether it has a lease, whether its agent reports."""
    _rc, out = run_on(box, ROLE_PROBE, timeout=60)
    return "FLEET-AGENT-ROLE" in out, "FLEET-AGENT-LEASE" in out, "FLEET-AGENT-REPORT" in out


def role_for(box: dict, by_role: bool) -> tuple[bool, bool, bool]:
    """role_on_box, for a command. With --by-role (a box moved onto the role, one at a time) the box's
    checkout is first brought to the published master as before any role run (a box on an edition
    stays where it stands), and a checkout that still carries no role is refused before anything is
    written. Without it the checkout is left as it is, and a box whose checkout lacks the role gets
    the agent copied as before."""
    if by_role:
        from .transport import refresh_checkout
        from .upgrade import refuse_while_moving
        refuse_while_moving(box)
        ok, note = refresh_checkout(box)
        if not ok:
            sys.exit(f"fleet: {note}")
        print(f"== {box['id']}: {note}")
    found = role_on_box(box)
    if by_role and not found[0]:
        later = "" if is_frappe(box) else " (a box on an edition takes it with its next edition)"
        sys.exit(f"fleet: {label(box)}: its checkout carries no roles/fleet_agent{later}; nothing was written")
    return found


def install_by_role(box: dict, report: bool, lease: bool) -> tuple[int, str]:
    """Write the box's secrets and its block, then run roles/fleet_agent on it."""
    sec, blk = STATE / f"agent-{box['id']}.secret", STATE / f"agent-{box['id']}.block"
    write_private(sec, agent_secret_text(box))
    write_private(blk, agent_block_text(box, report, lease))
    try:
        scp_to(box, sec, AGENT_SECRET_FILE, "0600")
        scp_to(box, blk, AGENT_BLOCK_FILE, "0600")
    finally:
        sec.unlink(missing_ok=True)
        blk.unlink(missing_ok=True)
    splice = (f"python3 - {shlex.quote(AGENT_BLOCK_FILE)} {shlex.quote(BLOCK_BEGIN)} {shlex.quote(BLOCK_END)}"
              f" <<'FLEET_AGENT_PY'\n{SPLICE_PY}\nFLEET_AGENT_PY")
    rc, out = run_on(box, splice, timeout=60)
    if rc != 0 or "FLEET-AGENT-BLOCK" not in out:
        return rc or 1, f"the box's local_vars.yml did not take its fleet_agent block: {out.strip()[-300:]}"
    rc, ran = run_on(box, RUNROLE_CMD, timeout=1800)
    return rc, out.strip() + "\n" + ran.strip()


def cmd_agent_token(a, inv):
    box = select_boxes(inv, [a.id], False)[0]
    print(agent_conf_text(box), end="")
    return 0


def cmd_deploy_agent(a, inv):
    box = select_boxes(inv, [a.id], False)[0]
    has_role, has_lease, _reports = role_for(box, getattr(a, "by_role", False))
    if has_role:                                  # the IIAB way: the box's role installs what this command sets
        rc, out = install_by_role(box, True, has_lease)
        if rc == 0:
            rc, said = run_on(box, "/usr/local/sbin/fleet-agent report")
            out += "\n" + said
        print(out[-800:])
        log_action(f"deploy-agent {box['id']} by=role rc={rc}")
        push(inv, quiet=True)
        if rc == 0:
            print(f"Check: fleet status  ({label(box)} reports within the hour; its push monitor in Uptime Kuma turns up)")
        return 0 if rc == 0 else 1
    print(f"{label(box)}: its checkout carries no roles/fleet_agent yet, so the agent is copied as before")
    units = SCRIPTS / "fleet-units"
    tmp = STATE / f"agent-{box['id']}.conf"
    write_private(tmp, agent_conf_text(box))
    scp_to(box, SCRIPTS / "fleet-agent", "/usr/local/sbin/fleet-agent")
    scp_to(box, SCRIPTS / "fleet-probe", "/usr/local/sbin/fleet-probe")
    # the box's own way to its release: the bench's upgrade, or the distribution's edition (D-035)
    # a box without a bench: the scripts under a new name, renamed in place below, so a run that is
    # reading /root/edition-run.sh keeps its own copy (bash reads a script as it goes)
    scp_to(box, UPGRADE_SCRIPT if is_frappe(box) else EDITION_SCRIPT, "/root/bench-upgrade.sh" if is_frappe(box) else "/root/edition-run.sh.new")
    if not is_frappe(box):
        scp_to(box, EDITION_REACH, "/root/edition-reach.py.new")
    scp_to(box, tmp, "/etc/iiab/fleet-agent.conf", "0600")
    # every box has the upgrade timer: a shop takes its release by its agent; a box without a bench asks the fleet
    # site each night, which answers that the hub moves it while the hub reaches it, and its next step once offline
    wanted = ("fleet-agent.service", "fleet-agent.timer", "fleet-agent-upgrade.service", "fleet-agent-upgrade.timer") + \
        (() if is_frappe(box) else ("fleet-agent-backup.service", "fleet-agent-backup.timer"))
    for u in wanted:
        scp_to(box, units / u, f"/etc/systemd/system/{u}", "0644")
    timers = "fleet-agent.timer fleet-agent-upgrade.timer" + ("" if is_frappe(box) else " fleet-agent-backup.timer")
    swap = "" if is_frappe(box) else "mv -f /root/edition-run.sh.new /root/edition-run.sh && mv -f /root/edition-reach.py.new /root/edition-reach.py && "
    rc, out = run_on(box, f"{swap}systemctl daemon-reload && systemctl enable --now {timers} && /usr/local/sbin/fleet-agent report")
    tmp.unlink(missing_ok=True)
    print(out[-800:])
    log_action(f"deploy-agent {box['id']} rc={rc}")
    push(inv, quiet=True)
    if rc == 0:
        print(f"Check: fleet status  ({label(box)} reports within the hour; its push monitor in Uptime Kuma turns up)")
    return 0 if rc == 0 else 1



def cmd_vars(a, inv):
    """Keep a private copy of every box's /etc/iiab/local_vars.yml on the hub (pull), show drift
    (diff). Pushing is deliberate and manual: `fleet vars show <id>` prints the path to copy."""
    store = VARS_DIR
    store.mkdir(mode=0o700, exist_ok=True)
    require_targets(a)
    boxes = select_boxes(inv, a.ids, a.all)
    rc_all = 0
    for b in boxes:
        f = store / f"{b['id']}.local_vars.yml"
        if a.action == "pull":
            rc, out = run_on(b, "cat /etc/iiab/local_vars.yml")
            if rc != 0 or not out:
                print(f"{b['id']}: could not read local_vars.yml")
                rc_all = 1
                continue
            changed = (not f.exists()) or f.read_text() != out + "\n"
            f.write_text(out + "\n")
            os.chmod(f, 0o600)
            print(f"{b['id']}: {'updated' if changed else 'unchanged'} -> {f}")
        elif a.action == "diff":
            if not f.exists():
                print(f"{b['id']}: no copy yet (fleet vars pull {b['id']})")
                continue
            rc, out = run_on(b, "cat /etc/iiab/local_vars.yml")
            import difflib
            d = list(difflib.unified_diff(f.read_text().splitlines(), (out + "\n").splitlines(), f"hub copy {b['id']}", f"box {b['id']}", lineterm=""))
            d = [l for l in d if not re.search(r"(password|secret|token|key)\s*:", l, re.I) or l.startswith(("---", "+++", "@@"))]
            print(f"== {b['id']}: {'in sync' if not d else str(len(d)) + ' diff lines (secret lines hidden)'}")
            for l in d[:60]:
                print("   " + l)
        elif a.action == "show":
            print(f"{b['id']}: {f if f.exists() else 'no copy yet'}")
    return rc_all


HOSTNAME_SCRIPT = r"""set -e
new="$1"; old=$(hostnamectl --static 2>/dev/null || hostname)
python3 - "$new" <<'PY'
import re, sys
new = sys.argv[1]
lines, out, seen = open("/etc/hosts").read().splitlines(), [], set()
for l in lines:                      # IIAB appends its line on every run: collapse duplicates
    k = " ".join(l.split())
    if k and not l.startswith("#") and k in seen:
        continue
    seen.add(k); out.append(l)
hosts = "\n".join(out).rstrip("\n") + "\n"
want = f"127.0.0.1 box.lan localhost.localdomain localhost box {new} {new}.lan"
m = re.search(r"^127\.0\.0\.1\s+.*\bbox\.lan\b.*$", hosts, re.M)
hosts = hosts.replace(m.group(0), want, 1) if m else hosts + want + "\n"
open("/etc/hosts", "w").write(hosts)
PY
hostnamectl set-hostname "$new"
grep -q '^iiab_hostname:' /etc/iiab/local_vars.yml && sed -i "s/^iiab_hostname:.*/iiab_hostname: $new/" /etc/iiab/local_vars.yml || true
if command -v tailscale >/dev/null; then tailscale set --hostname "$new" 2>&1 | head -1 || true; fi
echo "HOSTNAME-OK $(hostname) (was $old)"
"""


def cmd_hostname(a, inv):
    """Make the machine's own name match its id: /etc/hosts, hostnamectl, iiab_hostname in
    local_vars (so IIAB never writes the old name back), and the tailnet hostname."""
    box = select_boxes(inv, [a.id], False)[0]
    if not ID_RE.match(box["id"]):
        sys.exit(f"fleet: {box['id']} is not a box-NNN id yet (fleet rename first)")
    if not (a.now or box.get("local") or in_window(box)):
        sys.exit(f"fleet: {label(box)} is outside its maintenance window {box.get('maintenance_window')} ({box.get('timezone')}); use --now")
    tmp = STATE / f"hostname-{box['id']}.sh"
    tmp.write_text(HOSTNAME_SCRIPT)
    scp_to(box, tmp, "/root/fleet-hostname.sh", "0700")
    rc, out = run_on(box, f"bash /root/fleet-hostname.sh {shlex.quote(box['id'])}; r=$?; rm -f /root/fleet-hostname.sh; exit $r", timeout=120)
    tmp.unlink(missing_ok=True)
    print(out[-600:])
    log_action(f"hostname {box['id']} rc={rc}")
    if rc == 0:
        print(f"Check: ssh {box['ssh_user']}@{box['reach']['ssh']} hostname   # {box['id']}; fleet tailnet shows the node's name once its admins rename it")
    return 0 if rc == 0 else 1
