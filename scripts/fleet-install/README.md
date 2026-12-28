# Installing the fleet control plane on a hub

Recipes for building a hub. `./runrole fleet_hub` runs the second, the third and the fleet command's own
install on a machine with ERPNext; the others stay by hand. Run as root, in this order; each is
idempotent and prints no secrets (generated passwords go to /etc/iiab/fleet.conf, 0600).

1. `uptime-kuma-install.sh` — Uptime Kuma 2.x natively under /opt/uptime-kuma, data in
   /library/uptime-kuma. Then install `fleet-units/uptime-kuma.service` (tailnet bind) and
   run `fleet-kuma-seed`.
   Run it again when `VER` changes: it copies the database, brings the new release and restarts.
2. `fleet-site-create.sh` — the fleet.local site on the hub bench (DB + user via the MariaDB
   socket, `bench new-site --no-setup-db`, ERPNext). Then `bench --site fleet.local
   install-app fleet_ops`, the setup wizard (`setup_complete` with your company), the
   tailnet nginx listener, and `fleet-site-apiuser.sh` for the fleet-bot API user.
3. `semaphore-install.sh` — Semaphore UI binary, Postgres database on the IIAB cluster,
   config.json, admin user, a second administrator for the setup scripts (so the operator's
   account can take a second factor), sudoers rule for the fleet commands, a unit that
   answers on the hub only and an NGINX listener on the tailnet address as its door. Then
   `semaphore-seed.py` (project, local repository, templates; the box questions are lists
   built from the inventory, `id · alias (business)`, and `install-fleet.sh` re-runs the seed
   so they follow it); `semaphore-run.py "<template>"` runs one from the command line.
   `console-link.py --off` takes away the key that an older fleet_ops app used for those tasks.
   The app now starts its actions through `fleet-button` (`roles/fleet_hub`, "The page's buttons").
4. `restore-drill.sh <host>` — restores that box's newest hub copy onto a scratch site,
   proves ping and login, removes it, prints the timing. Run quarterly.
5. `export-control-plane.sh`: the whole control plane as two encrypted files. The records hold the inventory,
   releases, local_vars copies, fleet site, fleet_ops source, Semaphore and the tailnet listener. The rest holds
   what a hub acts with (the lease signing key, day-code secrets, passphrases) and the machine's other sites.
   `fleet-export.timer` runs it nightly: these files are the hub's own backup, which the observer's
   `fleet-backup-mail` mails (`BOXES` entry `hub=<address>`).
6. `import-control-plane.sh`: restores the records on another machine and leaves the hub quiet
   (`scripts/FLEET.md`, "A hub restored from its export").
7. `take-records.sh`: on a hub that stands by, fetches the other hub's newest records and restores them
   (`fleet-records.timer`; `scripts/FLEET.md`, "A hub that stands by").

Each script logs to /var/lib/fleet/<name>.log. The fleet command itself, the nightly units
and the seeder live in scripts/ and scripts/fleet-units/.

Demo and training: `demo-box.yml` (cloud-init for a Multipass VM; its `PROFILE` line picks
shop or hotel), `demo-seed.py` (shop: wizard + ERPNext's demo catalogue + prices, stock, POS
profile, website items; idempotent), `demo-hotel-seed.py` (hotel: wizard + a 12-room property
in the Hospitality PMS with rate plans, posting profile, guests, stays, folio lines, a bar and
restaurant menu with an order signed to a room, a Bar POS profile, housekeeping and a room
out of order; idempotent; needs the `hospitality_pms` app, see
`vars/local_vars_demo_hotel.yml`) and `demo-seed-drill.sh` (proves the shop seed on a scratch
site, then drops it). Both seeds reset Administrator's password to the documented demo value, so
they refuse any site whose config does not carry `demo: 1`; `demo-rebuild.sh` and the drill mark
the sites they build, and a demo site built another way needs `bench --site <site> set-config demo 1` once.
