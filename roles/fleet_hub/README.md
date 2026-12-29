# fleet_hub

The machine a fleet is managed from: the `fleet` command, its nightly timers, the fleet site on the
bench and the task console. The guide is `scripts/FLEET.md`; this role puts the pieces in place from the
machine's own checkout, so a hub can be built, or built again, on any IIAB machine that has ERPNext.

## Switches

`fleet_hub_install` and `fleet_hub_enabled` are off in `vars/default_vars.yml`. The hub's profile,
`vars/local_vars_fleet_hub.yml`, switches both on. `fleet_hub_console: False` leaves out the task
console and its database. `fleet_hub_standby_for: ADDRESS` makes the machine stand by for the hub at that
address: it fetches that one's newest records every hour and stays quiet (`scripts/FLEET.md`, "A hub that
stands by").

ERPNext comes first (`erpnext_install: True`, then `./runrole erpnext`): the fleet site is a second site on
its bench, and the role stops and says so when there is no bench. It stops too on a machine with an inventory
whose `local_vars.yml` has no `fleet_hub_enabled`, and when the fleet site is there and doesn't answer.

## What it installs

- the `fleet` command, its package and the monitor's seeder, as copies (`install-fleet.sh`), so the
  running hub never depends on the branch of the checkout;
- the units of the nightly check, digest, backup mirror and export, and of the hourly fetch of a hub that stands by;
- the fleet site, `fleet.local`, when the bench has none;
- Semaphore, on IIAB's PostgreSQL. Its door is on the VPN address; a machine that has not joined the VPN
  gets none, and `./runrole --reinstall fleet_hub` adds it later, with the VPN address in its settings.

The monitor and the address list of the VPN are not part of it: the monitor runs on another machine
(`scripts/fleet-install/README.md`), and `tailscale_web_admit` belongs to the tailscale role.

## When it starts anything

The timers start on a machine that is enabled, has an inventory (`/etc/iiab/fleet.yml`) and is not quiet. A
new hub therefore checks nothing until its inventory is written; run the role again then.

A hub restored from an export is quiet: `/etc/iiab/fleet-quiet` is there, and the role leaves its timers and
its task console off however often it runs. `fleet hub act` ends that, on the machine itself. See "A hub
restored from its export" in `scripts/FLEET.md`.
