# fleet_agent

The fleet's agent on a box, installed the IIAB way. A box that belongs to a fleet reads its lease every
day and applies it; it can also report to the hub, take its nightly upgrade, and, when it carries no
Frappe bench, copy its data every night. This role puts all of that in place from the box's own
checkout, so a box rebuilt from its `local_vars.yml` and the roles comes back with its fleet pieces.

It also brings `fleet-backup-give`, the one command the backup job's key may run on the box: it hands over
the night's backup and refuses everything else. Nothing uses it until that key is on the box
(`fleet keys trust NAME FILE.pub --box ID --backup`, "The backup job's key" in `scripts/FLEET.md`).

## Switches

`fleet_agent_install` and `fleet_agent_enabled` are off in `vars/default_vars.yml`, so a machine outside
a fleet never gets the agent. The fleet's box profiles (`vars/local_vars_fleet_box*.yml`) switch them
on; IIAB's own install then runs the role from stage 6 and leaves the agent's scripts in place, with
nothing running yet.

What the box runs is set by the hub, each part by the command that sets it up today:

- `fleet_agent_report` (set by `fleet deploy-agent`): the report to the hub and the nightly upgrade,
  with the box's way to its release (`/root/bench-upgrade.sh` on a box with a bench, `/root/edition-run.sh`
  and `/root/edition-reach.py` on one without).
- `fleet_agent_lease` (set by `fleet lease deploy`): the lease's daily reading.
- On a box without a bench, either of them also brings the nightly backup.

A command sets its own part and keeps the other as the box has it, so moving a box to this role never
switches on something it did not run before.

## What the hub writes, and what it never writes

The hub writes one marked block into `/etc/iiab/local_vars.yml`, between
`# BEGIN fleet_agent` and `# END fleet_agent`: the switches above and `fleet_agent_settings`, the plain
half of the agent's configuration (the box's id, the hub's address, its platform, site and bench, the
units it watches, what its backup copies, its windows and time zone). Change the block through the
hub's commands, not by hand.

The secrets never go into a variable: `local_vars.yml` is copied to the hub and into backups. The
agent's token and the push URL of the box's monitor are in `/etc/iiab/fleet-agent.secret` (0600), and
the lease's day-code secret in `/etc/iiab/fleet-lease.code` (0600), both written by the hub. The role
reads the first to write `/etc/iiab/fleet-agent.conf` (0600), in the same order and words as the hub's
own text (`scripts/fleet_tool/deploy.py`; the tests hold the two together).

Nothing runs until the hub has spoken to the box: the report, upgrade and backup timers wait for the
block and the secret file, and the lease's timer for its day-code secret.

## Running it

The hub runs it: `fleet deploy-agent <box>` and `fleet lease deploy <box>` write the block and the
secrets, then run `./runrole fleet_agent` on the box. On a box whose checkout does not carry this role
yet, both commands copy the agent as they did before.

A box moves onto the role with `--by-role` on either command, one box at a time: its checkout is first
brought to the published master, fast-forward only, as before any `fleet runrole` (a box on an
edition stays where it stands and takes the role with its next edition), and a checkout that still
lacks the role is refused before anything is written. Without `--by-role` the checkout is left as it
is, so a lease deploy for another reason never moves a box onto the role.

The role refuses to run while a move between editions stands half done (`/etc/iiab/fleet-edition.moving`):
the box's scripts are never replaced under a running move.
