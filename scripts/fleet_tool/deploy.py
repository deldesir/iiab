"""What the hub installs on a box: the agent, a key, a hostname; the private copies of each box's local_vars."""
from __future__ import annotations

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


def agent_conf_text(box: dict) -> str:
    """The agent's configuration on a box. A push-mode box reports to the fleet site, so the hub's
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
    return (f"# fleet-agent configuration for {box['id']} (0600). Reports go to the fleet site on the hub.\n"
            f"FLEET_BOX_ID={box['id']}\nFLEET_HUB_URL={hub}\nFLEET_AGENT_TOKEN={agent_token_for(box['id']) if hub else ''}\n"
            f"KUMA_PUSH_URL={kuma}\nPLATFORM={box.get('platform', 'frappe')}\nSITE={box['site']}\nBENCH={box['bench']}\n"
            f"UNITS={' '.join(monitored_units(box, catalog))}\nDATA={' '.join(data)}\nDBS={' '.join(dbs)}\n"
            f"MAINTENANCE_WINDOW={box.get('maintenance_window', '')}\nTIMEZONE={box.get('timezone', 'UTC')}\n"
            f"FREEZE_WINDOWS={freeze_windows_text(box)}\n"
            # a box without a bench the hub cannot reach takes its editions by its agent; one the hub reaches is moved by the hub only
            f"EDITION_BY_AGENT={'1' if box['mode'] == 'push' and not is_frappe(box) else ''}\n")


def cmd_agent_token(a, inv):
    box = select_boxes(inv, [a.id], False)[0]
    print(agent_conf_text(box), end="")
    return 0


def cmd_deploy_agent(a, inv):
    box = select_boxes(inv, [a.id], False)[0]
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
    by_agent = is_frappe(box) or box["mode"] == "push"     # its release taken by its agent: a shop, or a box without a bench offline
    wanted = ("fleet-agent.service", "fleet-agent.timer") + (("fleet-agent-upgrade.service", "fleet-agent-upgrade.timer") if by_agent else ()) + \
        (() if is_frappe(box) else ("fleet-agent-backup.service", "fleet-agent-backup.timer"))
    for u in wanted:
        scp_to(box, units / u, f"/etc/systemd/system/{u}", "0644")
    timers = "fleet-agent.timer" + (" fleet-agent-upgrade.timer" if by_agent else "") + ("" if is_frappe(box) else " fleet-agent-backup.timer")
    off = "" if by_agent else "{ systemctl disable --now fleet-agent-upgrade.timer 2>/dev/null; true; } && "   # one an earlier deploy left
    swap = "" if is_frappe(box) else "mv -f /root/edition-run.sh.new /root/edition-run.sh && mv -f /root/edition-reach.py.new /root/edition-reach.py && "
    rc, out = run_on(box, f"{swap}systemctl daemon-reload && {off}systemctl enable --now {timers} && /usr/local/sbin/fleet-agent report")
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
