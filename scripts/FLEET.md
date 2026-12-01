# Fleet operations from the hub

How a hub box manages a fleet of Frappe/ERPNext boxes as a service business: one
inventory, named releases, a nightly check with a digest, minute-level monitoring,
and the commands that act on a box. Everything here is generic; names, hosts, plans
and contacts live in the hub's private inventory, never in this repository.

## Pieces

| Piece | Where | What |
|---|---|---|
| Inventory | `/etc/iiab/fleet.yml` (hub, 0640, private) | one record per box: id, host, business, role (hub / till / customer), owner, profile, plan, status, canary rank, maintenance window, contacts, hosting provider, extra units to watch |
| `fleet` | `scripts/fleet` (the entry point) and `scripts/fleet_tool/` (the package), installed as copies by `scripts/fleet-install/install-fleet.sh` | the command: list, status, check, digest, manifest, upgrade, suspend, resume, offboard, push; `fleet --help` and `fleet COMMAND --help` |
| Release manifests | `/etc/iiab/fleet-releases/<id>.manifest` | `app=commit` per app; what "release 2026.10-r8" means |
| `bench-upgrade.sh` | `scripts/bench-upgrade.sh` | per-box upgrade; with `MANIFEST=` pins every app to the release |
| Nightly check | `fleet-check.timer` → `fleet check --all` → `fleet digest --send` | writes `/var/lib/fleet/checks/<id>/`, the digest, feeds the monitor's push monitors, mirrors into the fleet site, sends the digest (through the gateway where one runs, else through the fleet site's outgoing Email Account) |
| Monitor | Uptime Kuma, tailnet-bound, `scripts/fleet-kuma-seed` | per box, from its services: keyword check on the ERP API, HTTP check on the storefront, keyword check on the fleet site for the hub; TLS expiry; a push monitor per box and one for the nightly run; a status page; alerts go through the email bridge's `/send-json` |
| Fleet site | second Frappe site on the hub bench, tailnet-bound | ERPNext Customer / Subscription / Sales Invoice / Dunning plus the `fleet_ops` app (Managed Box, Fleet Check, Fleet Release, Fleet Subscription) |
| Private config | `/etc/iiab/fleet.conf` (0600) | fleet site URL and API key pair, monitor URL and push token, `DIGEST_TO` (where the digest mail goes on a hub without the gateway) |

## Version 2: levels, catalog, connectivity, runbook console

- A box is **OK / WARN / CRIT / STALE**; findings carry a level. CRIT = service down or data
  at risk (bench target down, a critical probe failing, disk < 5 GB, backup > 72 h, a
  control-plane unit down). WARN = attention this week (TLS < 14 d, domain < 30 d, behind the
  release, failed timer units, error-log rows, disk < 15 GB). STALE = an offline box past its
  reporting allowance. Only CRIT/STALE trip the monitors; `fleet check` exits 0 when it ran
  (a finding is not a failed run) and 1 on CRIT/STALE only with `--strict`.
- **Catalog** (`scripts/fleet-catalog.yml`): services a box or the hub provides, with
  probes, units, maturity (ready / on-request / candidate) and a billing item. A box lists
  its `services`; probes derive from them. Mirrored into the fleet site as Fleet Service.
- **Connectivity** per box: `public` (probed over https), `tailnet` (probed over http on
  the tailnet address, no TLS/domain checks), `offline` (never polled: `fleet deploy-agent
  <id>` installs `fleet-agent`, which reports hourly to the fleet site, feeds the box's
  push monitor and self-upgrades to the current manifest inside its window).
- **Per-box push monitors** ("<id> check") plus the fleet-wide one.
- **Hub watchdog**: `fleet deploy-watchdog <box>` installs `fleet-hub-watchdog` on another
  box; after 3 failed probes it asks Contabo for the instance status and sends `start` if
  stopped (credentials in `/etc/iiab/fleet-hub-watchdog.conf` on that box).
- **Semaphore UI** (tailnet-bound) runs each runbook as a template with survey questions;
  templates call `scripts/fleet-tasks/*.sh`, which run `fleet` through a sudoers rule.
- `bench-upgrade.sh` now handles every app in `sites/apps.txt`, follows each app's own
  branch, keeps apps absent from the manifest at their deployed commit, and tolerates a
  remote it cannot read when the manifest pins the deployed commit.

## The package and its tests

`scripts/fleet_tool/` holds the command: `config` (paths, inventory, catalog, lock, selection),
`transport` (the one way the tool leaves the machine: ssh, scp, rsync, curl, TLS, RDAP, the tailnet
client, local programs), `releases`, `state` (the check history), `site` (the fleet site and the
monitor), `checks` (metrics, their evaluation, the digest, the read-only commands), `upgrade`,
`lifecycle`, `deploy`, `identity`, `cli`. `scripts/tests/` runs the tool against a scratch
inventory with a fake transport that answers from a script and raises on any host it was not
given; the real transport refuses to run while `FLEET_NO_NETWORK` is set, so a test that forgot
the fake cannot reach a box. `python3 -m pytest -q scripts/tests` (CI runs it on every push).

## Naming

Every box has three names with different jobs:

- **id** — `box-001`, `box-002`, …: given once by `fleet onboard`, never reused after an
  offboarding. It keys everything: the inventory record, `/var/lib/fleet/checks/<id>/`,
  `/etc/iiab/fleet-vars/<id>.local_vars.yml`, the Managed Box in the fleet site, the
  monitors, the agent and push tokens, and the machine's own hostname.
- **alias** — a short slug people type (`malianova`), unique at any moment but free to
  change when a business rebrands. Output prints `id alias`; monitors are named
  `<id> <alias> ERP api` and so on.
- **host** — the customer's domain. A field, not an identity: it changes when they
  rebrand or let it lapse.

The role (`hub`, `observer`, `till`, `customer`) is a field too, never a name. Every
command accepts an id, an alias or a host.

```
fleet onboard --host shop.example --business "Shop SA" --alias shop   # next free id
fleet rename shop --alias shop-sa                                     # alias change
fleet rename box-004 box-009                                          # id change (rare)
fleet hostname box-004                                                # machine name = id
```

`rename` updates every store in one go (inventory, check history, vars copy, the fleet
site record with its links, the monitors and the per-box push token) and logs the action.
`hostname` runs inside the box's window: `/etc/hosts`, `hostnamectl`, `iiab_hostname` in
its `local_vars.yml` (so IIAB never writes the old name back) and the tailnet hostname.

## Daily use

Output habits, borrowed from IIAB's `iiab-vpn`: states (OK / WARN / CRIT / STALE) are coloured
on a terminal only (plain in logs, Semaphore and mail; `NO_COLOR` respected), and a command that
changes something ends with a `Check:` line (how to see it took) and, where it applies, an
`Undo:` or `Next:` line.

```
fleet list                      # the inventory
fleet status                    # last check per box
fleet tailnet                   # our nodes as the tailnet sees them: which box, online or last seen
fleet check --all               # run the check now (the timer does it nightly)
fleet digest                    # the text the nightly delivery sends
fleet digest --send             # deliver it now (gateway where one runs, else the fleet site's Email Account)
```

A check records app heads, the three bench targets, failed units, Error Log rows since
local midnight, HTTP codes (login, ping, POS, storefront), disk, RAM, the age of the
newest backup on the box and of the hub's copy, TLS days left, the domain's registrar and
expiry (RDAP, cached a day), open POS shifts, and whether the heads match the current
release. Any problem makes the box FAILED and its push monitor goes down, so a failed box
alerts like an outage (the command itself exits 1 only with `--strict`).

## Releases and upgrades

```
fleet manifest capture --id 2026.10-r8 --from hub --notes "sync round 8"
fleet manifest set-current 2026.10-r8
fleet upgrade --all --preflight         # every box: would it fast-forward cleanly?
fleet upgrade --all                     # canary order, inside each box's window
fleet upgrade box-003 --now             # one box (id, alias or host), ignore the window
fleet upgrade --all --release 2026.09-r7   # roll to an older manifest (only if still a fast-forward)
```

`upgrade` copies `bench-upgrade.sh` and the manifest to the box, runs the upgrade as a
transient systemd unit (it survives a dropped SSH session), follows the log until
`UPGRADE-OK` / `UPGRADE-FAILED`, then runs a check; the rollout stops at the first failure.
Boxes are ordered by `canary_rank`: hub first, our own till second, customer ERP boxes,
the customer till last.

## Lifecycle

```
fleet suspend <id> --reason "invoice overdue 30 days"   # a pause: the site read-only
fleet resume <id>
fleet dunning [--apply]  # overdue invoices from the fleet site: grace, then suspension past grace
fleet lease …           # the signed lease every box applies itself: see Leases below
fleet rollback <id> [--dry-run] [--confirm STAMP] [--no-restore] [--release ID] [--same-code] [--old-backup]   # undo the last upgrade (code + data); refuses when unsure
fleet offboard <id>      # final backup with files pulled to the hub + HANDOVER.txt; wipe stays manual
fleet push               # mirror inventory, checks and releases into the fleet site
```

`rollback` reads what `upgrade` recorded on the box before changing anything (the commit
each app ran, the backup it took): apps go back to those commits, requirements and assets
are rebuilt, the database and files are restored from that backup.

The rollback is a tool for a person at the keyboard, and it is built to refuse. The design
that replaces it is decided separately (a release as one transaction, the previous release
kept whole). Until then:

- **Plan, then confirm.** `--dry-run` prints the plan: the commits, the backup, when it was
  taken, how many hours of entries go with it, and the record's stamp. A restore is carried
  out only with `--confirm <stamp>`: by someone who has read that plan.
- **The last run only.** It returns the box to where its last upgrade started. An earlier run
  is put back by a person, by hand, from the sets held under `/var/backups/bench-upgrade/`
  (each holds its `record.env` and the backup it names). A named release (`--release`) is gone
  to with the code alone (`--no-restore`).
- **One record per run.** Every upgrade writes its record once, beside the backup it names;
  `/root/bench-upgrade.last.env` is a link to the newest. No run rewrites an earlier record.
  History is pruned only behind an upgrade that ended well from a whole start.
- **A record says whether its run started on a whole box.** It did not if the run before it
  changed the box and neither finished nor was rolled back, or went back with the code alone.
  To such a record the rollback does not return with a restore. An upgrade does not start at
  all over a rollback with a restore that began and did not end: that rollback is run again
  first.
- **It decides from the machine, not from notes.** Whether the site has a database is whether
  that database holds tables. A database with tables is dumped and held before it is replaced,
  always, after the services are stopped; when the site cannot back itself up, the server's
  own dump is taken and the files are copied as they are.
- **It takes up nothing by itself.** A second run after one that stopped is a new run and is
  asked everything again.
- **Two more words it asks of a person:** a backup older than seventy-two hours over a
  database that holds tables (`--old-backup`); a restore with no commit to move
  (`--same-code`). What no word opens: a record whose backup has already gone back; a bench
  that carries other sites (the upgrade migrates them all and this returns one); a backup that
  does not read to its end.
- **One run at a time.** An upgrade and a rollback do not run together on a bench.
- **When it refuses it changes nothing** and lists the runs on record.

Its limits, known and not corrected: it moves the code before the data, so a run that stops
between the two leaves old code over the migrated database until it is run again; and the
"started on a whole box" mark is a note, read from the record before. Four independent
readings found defects in four versions of this script. Treat it as a convenience with a net
under it (nothing with tables is replaced without a held dump), not as a proven mechanism.

None of this has run on a real bench. The cases are in `scripts/tests/test_bench_scripts.py`,
against a lab bench.

`dunning` turns unpaid
Sales Invoices in the fleet site into findings (WARN while overdue, CRIT past the box's
`grace_days`), moves the status active/grace with the money, and with `--apply` (or
`auto_suspend: true` in the inventory, nightly) suspends past the grace and lifts automatic
suspensions once paid; when the fleet site does not answer it changes nothing and exits 1
(silence is not a payment). The backup mailer can also copy every bundle to object storage
(`RCLONE_REMOTE` in its conf).

**What a pause is** (decided 2026-12-01). `fleet suspend` sets the site's maintenance mode. On
the Frappe the fleet runs that makes the site read-only, not shut: whoever is signed in keeps
reading, nobody else can sign in (signing in writes a session), nothing can be saved, and each
attempt to save answers that the site is in read-only mode. The storefront keeps showing;
nothing can be ordered. That is what a pause is meant to be: a paused shop can still read its
own books. It was read in Frappe's source and is still to be seen once on the demo machine. It
rests on a default of Frappe's (`allow_reads_during_maintenance`, true when unset): a sync
that changed it would change what a pause is, so the check warns when a paused box answers
503. The lease's last step is the same state with the bar on every staff page, naming the date
and the contact; a pause by hand shows no bar, so the shop is to be told by other means.

`suspend` and `offboard` refuse our own boxes. Every action is appended to
`/var/lib/fleet/actions.log` with who ran it: `FLEET_ACTOR` when the caller names itself (a
console task, an automation), else the login behind sudo, and where the session came from. A
`maintenance_window` that cannot be read (anything but `HH:MM-HH:MM`) counts as closed.

Who can sign in as root: the upstream project's tailscale role adds its maintainers'
remote-support ssh keys to root. In this fork they are opt-in (`tailscale_support_keys: True`
in the box's `local_vars.yml`). Without it, a run of the role (`fleet runrole <id> tailscale`,
or `./runrole tailscale` on the box) takes them off a box that was installed before the change.

## Leases

Every box carries a small signed lease (`/etc/iiab/fleet-lease.json`, Ed25519 through the
`openssl` binary; the hub holds the key at `/etc/iiab/fleet-lease.key`, the boxes its public
half). The box's own agent reads it daily (`fleet-lease.timer`, 06:10) and applies the ladder
itself; the hub only issues, renews and revokes. Thirty days for an online box, ninety for an
offline one; the grace after expiry is the box's `grace_days` (thirty offline).

```
fleet lease keygen                 # once, on the hub (backed up with the control plane)
fleet lease deploy <id>            # the agent, the public key and the daily timer onto a box
fleet lease issue <id> [--days N] [--grace N] [--ladder on|off] [--anyway]
fleet lease renew --all            # every lease inside its notice or beyond, keeping its ladder and grace
fleet lease renew <id> [--days N]  # one box now, whatever its state
fleet lease status                 # every box: issued, expires, grace, ladder, state today
fleet lease show <id>              # the lease and its paste line (an offline box takes it by hand)
fleet lease revoke <id> --reason "…"   # the ladder's last step at once
```

What the shop sees, where the ladder is on (a customer's box; our own carry `ladder: off`,
status only), everything through one nginx include the agent rewrites
(`/etc/nginx/fleet-lease.conf`, read inside the site's `/erp/` location by the erpnext role):

| state | when | the desk, the login page, the till, the staff apps | the storefront |
|---|---|---|---|
| valid | more than fourteen days left | nothing | nothing |
| notice | the last fourteen days | a bar at the foot of every page, French and English: renewal due by this date, the provider's contact; closable for the day | nothing: the shop's customers are not party to the subscription |
| restricted | expired, inside the grace | the desk answers a paused page naming the date, the grace and the contact; the login page and the till keep working, with the bar | the paused page |
| readonly | past the grace | read-only (the bench's maintenance mode): whoever is signed in keeps reading, with the bar; nothing can be saved, nobody else can sign in | keeps showing; nothing can be ordered |

The contact in the bar comes from the `provider` block at the top of the inventory
(`provider: {name: …, contact: …}`), signed into every lease issued after it is set, so a
lease handed to an offline box by hand names the right person too. Without it the bar says
"contact your service provider".

The hub's side: the nightly check reports a lease inside its notice as a WARN with the days
left, an expired one as a CRIT, and the digest's first line (the mail's subject) counts the
leases to renew, with a `Leases:` line naming them. With `auto_renew: true` at the top of the
inventory the nightly check renews every lease whose obligations hold (no unpaid invoice past
the grace, the offsite copy fresh) once a third of its term has run, and writes what it did,
or why it refused, into the digest. Renewed that early, a lease never reaches its notice
while the hub is switched on now and then: the staff of a shop in good standing never see
the bar. Without `auto_renew`, `fleet lease renew --all` is the one command to run when the
digest says so; it renews the leases inside their notice or beyond. `fleet lease
issue`/`renew` refuse a box with those CRIT findings unless `--anyway`.

How long a lease runs when the command names no `--days`: `lease_days` at the top of the
inventory (a whole number from 15 to 366; thirty when it is not set). With `lease_days: 90`
and `auto_renew: true`, every lease is topped up to ninety days about once a month, and a hub
that stays switched off for six weeks still pauses nobody. An offline box keeps its own
ninety days and is renewed on a visit, never ahead of time: a lease written on the hub is one
its machine does not hold until someone carries it there.

A full expiry was run on the live fleet once (2026-11), without renewing: the ladder's
restricted stage arrived on the morning after expiry exactly as designed (desk and storefront
503, login, API and the till 200), and the renewal lifted it within a minute of `fleet lease
issue`. What was missing was the notice: the two weeks before expiry had produced only a
WARN line in the digest and a journal line on each box, nothing the shops could see. The bar,
the paused page's wording, `renew` and `auto_renew` are what that test added.

## Who can sign in as root

The inventory keeps the list: `root_keys:` at the top, a name and the public key line for each
key that may open every box (the owner's phone, his laptop); a box may add its own under its
entry. The hub's own key is on the list without being written there.

```
fleet keys                                # every key on every box: its name, NOT ON THE LIST, or MISSING
fleet keys trust "office laptop" key.pub  # put a public key on the list (--box ID: for one box only)
fleet keys apply --all                    # add the listed keys that are missing; removes nothing
```

The nightly check reads the fingerprints in root's `authorized_keys` on each box (the probe's
`root_keys` line). A key that is not on the list is CRIT: somebody can get in whom the owner
does not know about. A listed key that is missing is WARN: he cannot get in with it, which he
would otherwise learn on the day he needs to. With no list in the inventory nothing is judged.
The check also records, by name, which of the listed keys each box holds (`owner_keys`), so the
console can say on a machine's page which of his keys open it.

Nothing takes a key off a machine: that is a decision, made by hand, after `fleet keys` has
named the key. A new laptop is two commands, `trust` then `apply --all`.

## Adding a box

0. On the new machine, the one-line installer (`curl …/iiab-factory/master/install.txt | bash`)
   key (b) prepares a customer box (it asks shop or hotel, the box id, the business name, the
   domain and the certificate address, and generates the passwords) from
   `vars/local_vars_fleet_box.yml` or `vars/local_vars_fleet_box_hotel.yml`; key (h) does the
   same for a hub from `vars/local_vars_fleet_hub.yml`. A hotel box lists `hospitality` among
   its services: the check then watches the PMS and its business date (night audit).
1. `fleet onboard --host <domain> --business "<name>" --alias <slug> [--role till]
   [--billing <email>] [--technical <email>]`: takes the next free id (inventory and the
   fleet site's registry are both consulted), writes the inventory record, mirrors it to
   the fleet site, creates its monitors, pulls its `local_vars.yml` if the box already
   accepts this machine's key, and prints the `iiab_hostname` / `erpnext_business_name`
   lines for the box's `local_vars.yml`.
2. Add its host to `BOXES` in `/etc/iiab/fleet-backup.conf` on the box that runs
   `fleet-backup-mail`, so its backup is pulled and mailed (a hub goes in as `hub=<address>`:
   its nightly control-plane export is mailed instead of a site backup).
3. `fleet check <id>`; in the fleet site, link the Managed Box to its Customer and start
   its Subscription; add its VPS and domain as Fleet Subscription rows.
4. Inside its window: `fleet hostname <id>`.

## Demo box

`scripts/fleet-install/demo-box.yml` is a cloud-init file: `multipass launch 24.04 -c 2 -m 4G
-d 40G -n demo --cloud-init demo-box.yml` builds a throwaway box in a VM on any laptop
(Linux, Windows, macOS). Its `PROFILE` line picks what it becomes: `shop` (ERPNext, POS,
storefront, seeded with ERPNext's demo catalogue by `demo-seed.py`: wizard done, items,
prices, stock, customers, a POS profile, website items) or `hotel` (the same plus the
Hospitality PMS, `vars/local_vars_demo_hotel.yml`, seeded by `demo-hotel-seed.py`: a 12-room
property, room types, rate plans, the posting profile, guests, guests in house with folio
lines, a bar and restaurant menu with an order signed to a room and a Bar POS profile,
today's arrivals, future and tentative bookings, housekeeping and a room out of order). Snapshot it once, restore before each demo. It never joins the fleet.
`demo-seed-drill.sh` proves the shop seed on a scratch site of any bench. `sudo iiab` → key
`x` offers the same two profiles on real hardware.

## Installing the control plane on a hub

To rebuild or move an existing control plane, use `scripts/fleet-install/export-control-plane.sh`
on the old hub and `import-control-plane.sh` on the new one (the private operations manual
has the runbook). The list below is what those scripts install, for a first build by hand.

- `bash scripts/fleet-install/install-fleet.sh`: the entry point to `/usr/local/sbin/fleet`, the
  package to `/usr/local/lib/fleet_tool`, `fleet-kuma-seed` beside the entry point (copies, not
  symlinks, so the running hub never depends on which branch the repo is on; re-run after a pull
  that touches them: the nightly check compares the copies with the repository and the digest
  says so when they drifted; `fleet upgrade` reads `bench-upgrade.sh` from the repo, or `FLEET_UPGRADE_SCRIPT`)
  (it runs on a small venv: `uv venv /var/lib/fleet/venv && uv pip install --python
  /var/lib/fleet/venv/bin/python "python-socketio[client]" requests pyyaml websocket-client`).
- Units (`scripts/fleet-units/`): `fleet-check.timer` → `fleet-check.service` → `fleet-digest.service`
  (the digest unit runs as the gateway user with the gateway's environment and calls
  `notify_admin`); `fleet-backup-pull.timer` mirrors the observer's backup copies daily (and refuses a
  source that holds no file of the last two days, since the mirror follows deletions);
  `fleet-export.timer` writes the nightly control-plane export, which is the hub's own backup:
  the observer's `fleet-backup-mail` pulls and mails it (`BOXES` entry `hub=<hub address>`).
- Uptime Kuma 2.x: `git clone -b <tag> https://github.com/louislam/uptime-kuma /opt/uptime-kuma`,
  `npm ci --omit=dev && npm run download-dist`, a dedicated system user, `DATA_DIR` under
  `/library`, bind the tailnet address only, then `fleet-kuma-seed`.
- The fleet site: a second site on the bench with ERPNext and `fleet_ops`, served by a
  tailnet-only nginx listener; a `fleet-bot` user with the Fleet Manager role whose API key
  pair goes into `/etc/iiab/fleet.conf`.
- The email bridge needs `/send-json` for the monitor's alerts.
- Semaphore UI 2.x: binary from its releases to `/usr/local/bin`, a `semaphore` user, a
  Postgres database, `/etc/semaphore/config.json` (dialect, interface = tailnet address,
  port, tmp_path, web_host, the three keys), `semaphore user add --admin`, a sudoers rule
  for `/usr/local/sbin/fleet*`, then seed project, local repository (this repo's path),
  inventory and templates through its API (see the private operations manual).

## Manifest format

```
# fleet release 2026.10-r8 — captured 2026-10-18T08:04:16Z from hub
release=2026.10-r8
captured=2026-10-18T08:04:16Z
notes=sync round 8
frappe=<40-hex commit>
erpnext=<40-hex commit>
...
```

`bench-upgrade.sh` with `MANIFEST=/root/bench-upgrade.manifest` pins each app to its
line; a commit that is not a fast-forward of the deployed one stops the run (rolling back
is `fleet rollback`, a deliberate act, never an automatic one).
