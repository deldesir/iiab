"""fleet — operate a fleet of Frappe/ERPNext boxes from the hub (v2).

The inventory (/etc/iiab/fleet.yml) is the source of truth: one record per box with its
role, owner, plan, status, canary rank, maintenance window, connectivity class and the
catalog services it carries (scripts/fleet-catalog.yml). Nothing here edits it except
`onboard`, `rename`, `suspend`, `resume`, `offboard`, `manifest set-current` and `edition publish|promote|follow|resume`.
Identity: every box has an id (box-NNN, given once at onboarding, never reused), an alias
(short slug the people use; may change) and a host (the customer's domain). Commands
accept id, alias or host; output shows "id alias".

  fleet list | status | tailnet         inventory; last check per box; our nodes as the tailnet sees them
  fleet check [ID...|--all] [--no-push]   OK / WARN / CRIT / STALE per box with levelled
                                          findings; feeds the per-box monitors; writes
                                          /var/lib/fleet/checks/<id>/ and the digest
  fleet updates [ID...]                   each machine's PHP build, whether php-fpm started after it came,
                                          the security updates that wait and whether a restart is needed
  fleet digest [--send]
  fleet manifest capture --id ID [--from BOX] [--notes ..] | list | show ID | set-current ID [--allow-drop]
  fleet edition cut ID --from BOX [--until DATE] [--run ROLE..] [--reinstall ROLE..] [--leave ROLE..] [--off UNIT..] | list | show ID
               | resume BOX (lift the pause a way back left: its editions move again)
               | patch ID --kind security --commit SHA [--run|--reinstall|--leave ROLE..] --note T | patch ID --kind content --from BOX --note T
               | rehearse ID --on BOX [--for long] [--now] | publish ID | promote ID | follow BOX current|long
                                          the distribution's dated editions for the boxes without a bench (D-035):
                                          cut from a box, rehearsed over the edition before on a box of our own,
                                          published to its line; a box follows the current or the long line
  fleet upgrade [ID...|--all] [--release ID] [--preflight] [--now] [--allow-discard ERE]
                                          a box without a bench is moved to its line's edition (or the edition
                                          --release names); a bench release leaves it where it is
  fleet suspend ID [--reason TEXT] | resume ID | export ID | offboard ID
  fleet dunning [--apply]                 boxes with overdue invoices in the fleet site; --apply
                                          suspends those past their grace (nightly when the
                                          inventory says auto_suspend: true)
  fleet rollback ID [--dry-run] [--confirm STAMP] [--no-restore] [--release RID] [--now] [--same-code] [--old-backup]
                                          undo the box's last upgrade: apps back to the commits
                                          that ran before it and the database/files restored
                                          from the pre-upgrade backup. --dry-run prints the
                                          plan and its stamp; a restore is carried out only
                                          with --confirm and that stamp. It refuses when unsure.
                                          --release goes to a manifest with the code alone; a box without a bench
                                          returns its checkout to where its last move started (or to an edition)
  fleet push                              mirror inventory, catalog, checks, releases
  fleet agent-token ID                    the stanza for /etc/iiab/fleet-agent.conf on an
                                          offline (push-mode) box
  fleet deploy-agent ID                   install fleet-agent + units on that box (ssh)
  fleet lease issue|revoke|show|deploy|daycode ID
                                          the signed lease a box applies itself (fleet lease status: all);
                                          daycode: the emergency code of one day, read over the phone
  fleet assistant setup|bind|unbind|rotate|line|qr ID … the retail line: the assistant user, the bindings, the line on a box, its pairing code
  fleet runrole ID ROLE [--tags T] [--vars FILE] [--reinstall]
                                          run an IIAB role on a box through its own runrole; FILE = variables for this run;
                                          --reinstall runs its install tasks again (./runrole --reinstall)
  fleet apps ID [enable|disable SERVICE] [--anyway]
                                          the catalog's services on a box: what it carries, or one switched on or off
                                          through the box's own switches and role; --anyway for a service offered case by case
  fleet self-update                       bring the hub's install checkout to master and install this tool from it
  fleet console update [--migrate]        bring the fleet site's app to main, clear its cache, restart its units
  fleet reboot ID|--all [--now]           reboot inside the window, wait, re-check
  fleet backup-pull [--dest DIR]          mirror the observer's backup copies onto this hub
  fleet vars pull|diff|show [ID...|--all] private copies of each box's local_vars.yml on the hub
  fleet onboard --host H --business B --alias A [--role customer|till|hub|observer] [--owner customer|self]
                                          [--platform frappe|iiab] [--profile P] [--plan P] [--connectivity C] [--services a,b]
                                          [--billing E] [--technical E] [--id box-NNN]   register a box
  fleet rename ID [NEW_ID] [--alias A]    rename everywhere: inventory, history, vars copy, fleet
                                          site record, monitors (+ push token)
  fleet hostname ID [--now]               set the box's OS (and tailnet) hostname to its id
  fleet keys [status [ID...]]             who can sign in on each box as root, or as an account that may
                                          become root, against the list in the inventory (root_keys):
                                          named, NOT ON THE LIST, MISSING
  fleet keys trust NAME FILE.pub [--box ID] [--hub | --backup | --account WHO]
                                          put a public key on the list, for every box or one; --hub: it is this hub's own;
                                          --backup: it may only hand over the box's backup (with --box);
                                          --account: it may be on that account alone, and no command puts it there
  fleet keys apply [ID...|--all]          add the listed keys that are missing; removes nothing
  fleet keys left NAME [ID...|--all]      a key on its way out is off these boxes: looked at, then unknown there
  fleet keys new-box                      the lines a new machine's authorized_keys gets by hand

  fleet hub [quiet|act]                   whether this machine acts as the hub; a hub restored from an
                                          export is quiet: it shows the fleet and acts on nothing

Roles: hub (runs this control plane), observer (runs the monitor and
fleet-backup-mail), till, customer.
Connectivity: public boxes are probed over https on their host; tailnet boxes over http on
their tailnet address (no TLS/domain checks); offline boxes are never polled: fleet-agent
reports to the fleet site and the hub judges freshness (STALE past the heartbeat allowance,
CRIT past twice). Exit 0 ok, 1 a box is CRIT/STALE or an upgrade failed, 2 usage/config.
"""
from __future__ import annotations

import argparse

from .checks import cmd_check, cmd_digest, cmd_list, cmd_status, cmd_tailnet
from .config import MUTATING, acquire_lock, load_inventory
from .deploy import cmd_agent_token, cmd_deploy_agent, cmd_hostname, cmd_vars
from .editions import cmd_edition
from .hub import cmd_hub, refuse_when_quiet
from .identity import cmd_onboard, cmd_rename
from .lifecycle import cmd_dunning, cmd_export, cmd_offboard, cmd_resume, cmd_suspend
from .apps import cmd_apps
from .assistant import cmd_assistant
from .keys import cmd_authorize_key_replaced, cmd_keys
from .lease import cmd_lease
from .releases import cmd_manifest
from .site import cmd_push
from .updates import cmd_updates
from .upgrade import cmd_backup_pull, cmd_console_update, cmd_reboot, cmd_rollback, cmd_runrole, cmd_self_update, cmd_upgrade


_HELD: list = []   # lock handles kept open for the process's life

COMMANDS = {"list": cmd_list, "status": cmd_status, "tailnet": cmd_tailnet, "check": cmd_check, "digest": cmd_digest, "manifest": cmd_manifest,
            "upgrade": cmd_upgrade, "suspend": cmd_suspend, "resume": cmd_resume, "export": cmd_export, "offboard": cmd_offboard, "push": cmd_push,
            "agent-token": cmd_agent_token, "deploy-agent": cmd_deploy_agent,
            "runrole": cmd_runrole, "self-update": cmd_self_update, "console": cmd_console_update, "vars": cmd_vars, "reboot": cmd_reboot, "backup-pull": cmd_backup_pull,
            "onboard": cmd_onboard, "rename": cmd_rename, "hostname": cmd_hostname, "authorize-key": cmd_authorize_key_replaced,
            "rollback": cmd_rollback, "dunning": cmd_dunning, "lease": cmd_lease, "assistant": cmd_assistant, "keys": cmd_keys, "apps": cmd_apps,
            "edition": cmd_edition, "hub": cmd_hub, "updates": cmd_updates}


BY_ROLE_HELP = ("move the box onto the agent's IIAB role: its checkout brought to master first (a box on an edition "
                "stays where it stands), then the role run; refused, with nothing written, when the checkout still lacks it")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="fleet", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")
    sub.add_parser("list", help="the inventory, in canary order")
    sub.add_parser("status", help="the last check of every box")
    sub.add_parser("tailnet", help="our nodes as the tailnet sees them from this hub")
    p = sub.add_parser("hub", help="whether this machine acts as the hub; quiet stops it, act starts it when no other hub acts")
    p.add_argument("action", nargs="?", choices=["quiet", "act"]); p.add_argument("--reason", default="put quiet by hand")
    p.add_argument("--own-sites", action="store_true", help="quiet: pause the other sites of this bench too, when another machine takes them over; act: wake those that wait")
    p.add_argument("--other-hub", choices=["off", "quiet", "none"], help="act: where the other hub stands, which is checked (two hubs never act at once)")
    p.add_argument("--other-url", metavar="URL", help="where the other hub's console answers, http://ADDRESS:8931 (an import writes it down, and so does quiet with this option)")
    p = sub.add_parser("check", help="check boxes: OK / WARN / CRIT / STALE with findings; feeds the monitors and the digest")
    p.add_argument("ids", nargs="*", help="box ids, aliases or hosts (none = every box)")
    p.add_argument("--all", action="store_true", help="every box (also sends the fleet-wide heartbeat)")
    p.add_argument("--no-push", action="store_true", help="do not mirror the results into the fleet site")
    p.add_argument("--strict", action="store_true", help="exit 1 when a box is CRIT or STALE")
    p = sub.add_parser("updates", help="each machine's PHP build, whether php-fpm started after it, the security updates that wait, and whether a restart is needed")
    p.add_argument("ids", nargs="*", help="box ids, aliases or hosts (none = every machine)")
    p = sub.add_parser("digest", help="print the last digest; --send delivers it")
    p.add_argument("--send", action="store_true", help="deliver it (the gateway here, else the fleet site, else the observer)")
    p = sub.add_parser("manifest", help="release manifests: capture, list, show, set-current")
    ps = p.add_subparsers(dest="action", required=True, metavar="ACTION")
    c = ps.add_parser("capture", help="record the app commits a box runs as a release")
    c.add_argument("--id", required=True, help="the release id, e.g. 2026.10-r14")
    c.add_argument("--from", dest="from_box", help="the box to read (default: the hub)")
    c.add_argument("--notes"); c.add_argument("--force", action="store_true", help="overwrite an existing manifest")
    ps.add_parser("list", help="every release, the current one marked")
    c = ps.add_parser("show", help="the commits of a release"); c.add_argument("id")
    c = ps.add_parser("set-current", help="make a release the one the fleet is judged against"); c.add_argument("id")
    c.add_argument("--allow-drop", action="store_true", help="accept a release that pins fewer apps than the current one")
    p = sub.add_parser("assistant", help="the retail line: the assistant user on a box and the numbers bound to it")
    p.add_argument("action", choices=["setup", "bind", "unbind", "list", "push", "rotate", "qr", "line"])
    p.add_argument("id", nargs="?"); p.add_argument("number", nargs="?")
    p.add_argument("--role", default="owner"); p.add_argument("--lang", default=""); p.add_argument("--default", action="store_true")
    p.add_argument("--writer", action="store_true"); p.add_argument("--no-push", action="store_true")
    p = sub.add_parser("lease", help="the signed lease every box applies itself: keygen, issue, renew, revoke, show, status, deploy, daycode")
    ps = p.add_subparsers(dest="action", required=True, metavar="ACTION")
    ps.add_parser("keygen", help="create the hub's signing key once")
    ps.add_parser("status", help="every box's issued lease and its state today")
    c = ps.add_parser("issue", help="sign a lease for a box and deliver it (ssh), or print the handover for an offline box"); c.add_argument("id")
    c.add_argument("--days", type=int, help="lease length (default 30; 90 for an offline box)"); c.add_argument("--grace", type=int, help="grace after expiry (default the box's grace_days; 30 offline)")
    c.add_argument("--ladder", choices=["on", "off"], help="whether the box applies the ladder (default: on for a customer's box, off for our own)")
    c.add_argument("--anyway", action="store_true", help="renew although the last check shows unpaid or offsite CRIT findings")
    c = ps.add_parser("renew", help="renew leases with the ladder and grace they hold: the named boxes now, or --all for every lease inside its notice or beyond")
    c.add_argument("ids", nargs="*"); c.add_argument("--all", action="store_true"); c.add_argument("--days", type=int, help="lease length (default 30; 90 for an offline box)")
    c.add_argument("--anyway", action="store_true", help="renew although the last check shows unpaid or offsite CRIT findings")
    c = ps.add_parser("revoke", help="the ladder's last step at once: an already-expired lease, past its grace"); c.add_argument("id"); c.add_argument("--reason", default="")
    c = ps.add_parser("show", help="the lease issued to a box and its paste line"); c.add_argument("id")
    c = ps.add_parser("daycode", help="the emergency code of a box for one day, to read over the phone (on the box: fleet-agent lease --unlock CODE)"); c.add_argument("id")
    c.add_argument("--date", help="the day the code is for (default: today in the box's time zone)")
    c = ps.add_parser("deploy", help="install the agent, the public key, the box's day-code secret and the daily lease timer on a reachable box"); c.add_argument("id")
    c.add_argument("--by-role", action="store_true", help=BY_ROLE_HELP)
    p = sub.add_parser("edition", help="the distribution's dated editions for the boxes without a bench: cut, rehearse, publish, patch, promote, follow")
    ps = p.add_subparsers(dest="action", required=True, metavar="ACTION")
    c = ps.add_parser("cut", help="record what a box without a bench runs as the edition of this month"); c.add_argument("id", help="edition-YYYY.MM, this month")
    c.add_argument("--from", dest="from_box", required=True, help="the box to read: a box without a bench the hub reaches")
    c.add_argument("--until", help="the day it stops being patched (default: six months; a long edition is a current one promoted)")
    c.add_argument("--reinstall", nargs="*", metavar="ROLE", help="roles a box installs again when it moves to this edition (default: none)")
    c.add_argument("--run", nargs="*", metavar="ROLE", help="roles run on every move to it, on the boxes that installed them (a stage never: a stage that changed is left) (default: none)")
    c.add_argument("--leave", nargs="*", metavar="ROLE", help="roles that changed since the line's head and need no run on its boxes")
    c.add_argument("--off", nargs="*", metavar="UNIT", help="units its roles turn off and their iiab.ini switches (X_enabled), which a move to it leaves off (a move keeps the others on)")
    c.add_argument("--notes"); c.add_argument("--force", action="store_true", help="cut again an edition that is not published yet")
    ps.add_parser("list", help="every edition, the heads of the two lines marked")
    c = ps.add_parser("show", help="an edition's manifest"); c.add_argument("id")
    c = ps.add_parser("patch", help="a security or content patch inside an edition, without renaming it"); c.add_argument("id")
    c.add_argument("--kind", required=True, choices=["security", "content"]); c.add_argument("--commit", help="security: the fix's full commit on the edition's branch")
    c.add_argument("--from", dest="from_box", help="content: the box whose content set is read again"); c.add_argument("--note", required=True)
    c.add_argument("--run", nargs="*", metavar="ROLE", help="security: roles the patch changes, run on the move on the boxes that installed them")
    c.add_argument("--reinstall", nargs="*", metavar="ROLE", help="security: roles the patch changes, installed again on the move")
    c.add_argument("--leave", nargs="*", metavar="ROLE", help="security: roles the patch changes that need no run")
    c.add_argument("--off", nargs="*", metavar="UNIT", help="security: units the patch's roles turn off and their iiab.ini switches (X_enabled), which the move leaves off")
    c = ps.add_parser("rehearse", help="the edition installed over the one before on a box of our own: up, back, up again, checked"); c.add_argument("id")
    c.add_argument("--on", required=True, help="a box without a bench, owner self, at the head of the line rehearsed for"); c.add_argument("--now", action="store_true")
    c.add_argument("--for", dest="for_line", choices=["current", "long"], help="the line whose head it installs over (default: its own; long before a promotion)")
    c = ps.add_parser("publish", help="make a rehearsed edition the head of its line, and write its notes"); c.add_argument("id")
    c = ps.add_parser("promote", help="a current edition that has run a quarter becomes the long one, patched eighteen months"); c.add_argument("id")
    c = ps.add_parser("follow", help="which line a box without a bench follows"); c.add_argument("id"); c.add_argument("line", choices=["current", "long"])
    c = ps.add_parser("pause", help="a box without a bench takes no edition until resumed (an offline box through the fleet site)"); c.add_argument("id")
    c = ps.add_parser("resume", help="lift the pause a rollback, or fleet edition pause, left on a box without a bench"); c.add_argument("id")
    p = sub.add_parser("upgrade", help="upgrade boxes in canary order, each followed and checked; stops at the first failure")
    p.add_argument("ids", nargs="*"); p.add_argument("--all", action="store_true")
    p.add_argument("--release", help="a manifest to pin every app to (default: the current release); an edition (edition-YYYY.MM) for the boxes without a bench")
    p.add_argument("--preflight", action="store_true", help="only the checks bench-upgrade.sh runs before touching anything")
    p.add_argument("--now", action="store_true", help="outside the maintenance window, or a suspended box")
    p.add_argument("--allow-discard", metavar="ERE", help="apps whose local modifications may be discarded")
    p = sub.add_parser("suspend", help="pause a customer's box: read-only (nothing can be saved, nobody new signs in), status suspended"); p.add_argument("id"); p.add_argument("--reason", default="")
    p = sub.add_parser("resume", help="lift the pause: status active"); p.add_argument("id")
    p = sub.add_parser("export", help="the customer's data on request: a dated bundle of the site with files, pulled to the hub; the box is unchanged"); p.add_argument("id")
    p = sub.add_parser("offboard", help="final backup with files, status offboarded with the wipe date recorded (the wipe stays manual; the digest names the box until it is removed)"); p.add_argument("id")
    p = sub.add_parser("apps", help="the catalog's services on a box: what it carries, or enable|disable one through the box's own switches and role; the inventory's service list is the record")
    p.add_argument("id"); p.add_argument("action", nargs="?", choices=["enable", "disable"]); p.add_argument("service", nargs="?", help="a catalog service id whose row carries switches")
    p.add_argument("--anyway", action="store_true", help="a service offered case by case (on-request, trial), with the owner's word")
    sub.add_parser("push", help="mirror inventory, catalog, checks and releases into the fleet site")
    p = sub.add_parser("agent-token", help="the fleet-agent configuration stanza for an offline box"); p.add_argument("id")
    p = sub.add_parser("deploy-agent", help="install fleet-agent and its units on a box over ssh"); p.add_argument("id")
    p.add_argument("--by-role", action="store_true", help=BY_ROLE_HELP)
    p = sub.add_parser("runrole", help="run an IIAB role on a box through its own runrole, following the log")
    p.add_argument("id"); p.add_argument("role"); p.add_argument("--tags")
    p.add_argument("--vars", help="a JSON or YAML file of variables for this run (a mapping of plain names; kept with the run's record)")
    p.add_argument("--reinstall", action="store_true", help="install the role again through the box's ./runrole --reinstall, for what a plain run skips once it is installed")
    sub.add_parser("self-update", help="bring the hub's install checkout to master and install this tool from it")
    p = sub.add_parser("console", help="the fleet site's console: update brings its app to main, clears the cache and restarts the site")
    p.add_argument("what", choices=["update"]); p.add_argument("--migrate", action="store_true", help="run the site's migrations too")
    p = sub.add_parser("reboot", help="reboot a box inside its window, wait for it, re-check")
    p.add_argument("id", nargs="?"); p.add_argument("--all", action="store_true", help="every remote pull-mode box, canary order"); p.add_argument("--now", action="store_true")
    p = sub.add_parser("backup-pull", help="mirror the observer's backup copies onto this hub"); p.add_argument("--dest")
    p = sub.add_parser("rollback", help="undo a box's last upgrade: apps back, database and files restored")
    p.add_argument("id"); p.add_argument("--release", help="go to this manifest instead of the pre-upgrade state")
    p.add_argument("--no-restore", action="store_true", help="code only, keep the database"); p.add_argument("--dry-run", action="store_true"); p.add_argument("--now", action="store_true")
    p.add_argument("--confirm", help="carry out the plan --dry-run printed: the stamp it gave")
    p.add_argument("--same-code", action="store_true", help="put the backup back although no app changes commit")
    p.add_argument("--old-backup", action="store_true", help="put the backup back although it is more than three days old (everything entered since goes)")
    p = sub.add_parser("dunning", help="boxes with overdue invoices; --apply suspends those past their grace")
    p.add_argument("--apply", action="store_true"); p.add_argument("--auto", action="store_true", help="apply only when the inventory's auto_suspend is on (the nightly timer)")
    p = sub.add_parser("vars", help="private copies of each box's local_vars.yml on the hub: pull, diff, show")
    p.add_argument("action", choices=["pull", "diff", "show"]); p.add_argument("ids", nargs="*"); p.add_argument("--all", action="store_true")
    p = sub.add_parser("onboard", help="register a box: id, alias, host, business, role, owner; monitors and vars copy follow")
    p.add_argument("--host", required=True); p.add_argument("--business", required=True); p.add_argument("--alias", required=True)
    p.add_argument("--role", default="customer", choices=["customer", "till", "hub", "observer"]); p.add_argument("--owner", default="customer", choices=["customer", "self"])
    p.add_argument("--platform", default="frappe", choices=["frappe", "iiab"], help="frappe: a bench (the shops, the hub); iiab: the distribution without a bench")
    p.add_argument("--profile", help="the box's preset (default: retail for a box with a bench, none without)"); p.add_argument("--plan"); p.add_argument("--connectivity", choices=["public", "tailnet", "offline"])
    p.add_argument("--services", help="catalog service ids, comma-separated"); p.add_argument("--billing"); p.add_argument("--technical"); p.add_argument("--timezone"); p.add_argument("--window")
    p.add_argument("--rank", type=int, help="canary rank (default: last)"); p.add_argument("--id", help="box-NNN (default: the next free number)")
    p.add_argument("--vm", help="a practice box kept as this multipass VM, stopped between rehearsals (owner self; with or without a bench)")
    p.add_argument("--vm-host", help="the machine that VM runs on, as the hub reaches it over ssh ([user@]host; default: the hub)")
    p = sub.add_parser("rename", help="rename a box everywhere: inventory, history, vars copy, fleet site, monitors")
    p.add_argument("id"); p.add_argument("new_id", nargs="?"); p.add_argument("--alias")
    p = sub.add_parser("hostname", help="set the box's OS and tailnet hostname to its id"); p.add_argument("id"); p.add_argument("--now", action="store_true")
    p = sub.add_parser("authorize-key", help="replaced by `fleet keys trust` and `fleet keys apply`")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p = sub.add_parser("keys", help="who can sign in as root on each box, against the list in the inventory: status, trust, apply, left, new-box")
    ps = p.add_subparsers(dest="action", metavar="ACTION")
    c = ps.add_parser("status", help="every key on every box: named, NOT ON THE LIST, or MISSING"); c.add_argument("ids", nargs="*")
    c = ps.add_parser("trust", help="put one public key on the list"); c.add_argument("name"); c.add_argument("file"); c.add_argument("--box", help="for this box only")
    g = c.add_mutually_exclusive_group()
    g.add_argument("--hub", action="store_true", help="this hub's own key; the other keys in root's folder on it are on their way out from then on")
    g.add_argument("--backup", action="store_true", help="the backup job's key: on this box it runs fleet-backup-give and nothing else")
    g.add_argument("--account", metavar="WHO", help="a key that may be on this account and not on root; it is never put on a box")
    c = ps.add_parser("apply", help="add the listed keys that are missing on the boxes; removes nothing"); c.add_argument("ids", nargs="*"); c.add_argument("--all", action="store_true")
    c = ps.add_parser("left", help="a key on its way out is off these boxes: each is looked at, and the check calls it unknown there from then on")
    c.add_argument("name"); c.add_argument("ids", nargs="*"); c.add_argument("--all", action="store_true")
    ps.add_parser("new-box", help="the lines a new machine's authorized_keys gets by hand, before the hub reaches it")
    return ap


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    refuse_when_quiet(a)              # a hub restored from an export reads its own files and acts on nothing
    if a.cmd == "hub":                # answers on a machine that has no inventory too
        return cmd_hub(a)
    if a.cmd in MUTATING:
        _HELD.append(acquire_lock())   # held until exit: the nightly check and a console command never interleave their writes
    inv = load_inventory()
    if a.cmd in MUTATING:                 # under the lock: the hub's editions take their current name once
        from .editions import migrate_old_edition_names
        migrate_old_edition_names(inv)
    return COMMANDS[a.cmd](a, inv)
