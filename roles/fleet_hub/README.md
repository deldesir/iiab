# fleet_hub

The machine a fleet is managed from: the `fleet` command, its nightly timers, the fleet site on the
bench and the task console. The guide is `scripts/FLEET.md`; this role puts the pieces in place from the
machine's own checkout, so a hub can be built, or built again, on any IIAB machine that has ERPNext.

## Switches

`fleet_hub_install` and `fleet_hub_enabled` are off in `vars/default_vars.yml`. The hub's profile,
`vars/local_vars_fleet_hub.yml`, switches both on.

`fleet_hub_buttons` (on) lets the fleet's page start its actions: see The page's buttons, below.

`fleet_hub_console: False` leaves out the task console and its database. On a hub that already has them, it
stops the console and takes away its unit, its root rule and its door. Its program, its settings and its
database stay, so `fleet_hub_console: True` and another run bring it back with its history.

`fleet_hub_standby_for: ADDRESS` makes the machine stand by for the hub at that address: it fetches that
one's newest records every hour and stays quiet (`scripts/FLEET.md`, "A hub that stands by").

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

## The page's buttons

The page checks, restarts, pauses or resumes one machine through `/usr/local/sbin/fleet-button`. That's the one
program its account, `frappe`, may run as root (`/etc/sudoers.d/fleet-button`). It takes one of the four actions and
one machine's name, and refuses anything else. A restart stays inside the machine's night window, and the reason
typed for a pause stays in the page's own record.

Each action runs as a service of its own, `fleet-button-NUMBER`, so it goes on when the page's web server restarts.
What it printed and how it ended are in `/var/lib/fleet/buttons`, for the last 500.

`fleet_hub_buttons: False` and another run take the program and its rule away. The page then says that it isn't
connected, and starts nothing.

## When it starts anything

The timers start on a machine that is enabled, has an inventory (`/etc/iiab/fleet.yml`) and is not quiet. A
new hub therefore checks nothing until its inventory is written; run the role again then.

A hub restored from an export is quiet: `/etc/iiab/fleet-quiet` is there, and the role leaves its timers and
its task console off however often it runs. `fleet hub act` ends that, on the machine itself. See "A hub
restored from its export" in `scripts/FLEET.md`.
