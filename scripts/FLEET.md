# Fleet operations from the hub

How a hub box manages a fleet of Frappe/ERPNext boxes as a service business: one
inventory, named releases, a nightly check with a digest, minute-level monitoring,
and the commands that act on a box. Everything here is generic; names, hosts, plans
and contacts live in the hub's private inventory, never in this repository.

## Pieces

| Piece | Where | What |
|---|---|---|
| Inventory | `/etc/iiab/fleet.yml` (hub, 0640, private) | one record per box: id, host, business, role (hub / till / customer), platform (frappe / iiab), owner, profile, plan, status, canary rank, maintenance window, contacts, hosting provider, extra units to watch |
| `fleet` | `scripts/fleet` (the entry point) and `scripts/fleet_tool/` (the package), installed as copies by `scripts/fleet-install/install-fleet.sh` | the command: list, status, check, digest, manifest, upgrade, suspend, resume, offboard, push; `fleet --help` and `fleet COMMAND --help` |
| Agent role | `roles/fleet_agent` (its README) | installs the agent on a box the IIAB way, from a marked block of the box's `local_vars.yml` and a root-only secret file the hub writes; `fleet deploy-agent` and `fleet lease deploy` run it where the box's checkout carries it, and move a box onto it with `--by-role` |
| Hub role | `roles/fleet_hub` (its README) | installs the hub's side on a machine with ERPNext: the command, its units, the fleet site, the task console |
| Release manifests | `/etc/iiab/fleet-releases/<id>.manifest` | `app=commit` per app; what "release 2026.01-r1" means |
| `bench-upgrade.sh` | `scripts/bench-upgrade.sh` | per-box upgrade; with `MANIFEST=` pins every app to the release |
| Editions | `/etc/iiab/fleet-releases/edition-YYYY.MM.manifest` (`kind=edition`) and `scripts/edition-run.sh` | the distribution's dated release for a box without a bench: cut, rehearsed, published to a line; the script moves a box to it, checks first, returns it |
| Nightly check | `fleet-check.timer` → `fleet check --all` → `fleet digest --send` | writes `/var/lib/fleet/checks/<id>/`, the digest, feeds the monitor's push monitors, mirrors into the fleet site, sends the digest (through the gateway where one runs, else through the fleet site's outgoing Email Account) |
| Monitor | Uptime Kuma, tailnet-bound, `scripts/fleet-kuma-seed` | per box, from its services: keyword check on the ERP API, HTTP check on the storefront, keyword check on the fleet site for the hub; TLS expiry; a push monitor per box and one for the nightly run; a status page only with `--status-page`; alerts go through the email bridge's `/send-json` |
| Fleet site | second Frappe site on the hub bench, tailnet-bound | ERPNext Customer / Subscription / Sales Invoice / Dunning plus the `fleet_ops` app (Managed Box, Fleet Check, Fleet Release, Fleet Subscription) |
| Private config | `/etc/iiab/fleet.conf` (0600) | fleet site URL and API key pair, monitor URL and push token, `DIGEST_TO` (where the digest mail goes on a hub without the gateway) |

## Levels, catalog, connectivity, runbook console

- A box is **OK / WARN / CRIT / STALE**; findings carry a level. CRIT = service down or data
  at risk (bench target down, a critical probe failing, disk < 5 GB, backup > 72 h, a
  control-plane unit down). WARN = attention this week (TLS < 14 d, domain < 30 d, behind the
  release, failed timer units, error-log rows, disk < 15 GB). STALE = an offline box past its
  reporting allowance. Only CRIT/STALE trip the monitors; `fleet check` exits 0 when it ran
  (a finding is not a failed run) and 1 on CRIT/STALE only with `--strict`.
- **Catalog** (`scripts/fleet-catalog.yml`): services a box or the hub provides, with
  probes, units, maturity (ready / beta / on-request / candidate) and a billing item. A box lists
  its `services`; probes derive from them, and a probe the catalog marks `monitor:` is also a
  minute-level monitor (`fleet-kuma-seed` plans a box's monitors from the catalog through
  `fleet_tool/monitors.py`, so the catalog is the one list of what a box is watched for). The
  distribution's own apps are rows too — `library`, `courses`, `books`, `maps`, `wiki`, `files`,
  `notebooks` — each with the role and switches `fleet apps` uses, the `data` paths a backup
  copies (and `db`, the databases dumped beside them), the `content` it serves and never backs
  up, and `CONTENT-DELIVERY` as its billing item: a content row is priced by its delivery, not by
  the month. `fleet onboard --services` refuses an id that is not in the catalog. Mirrored into
  the fleet site as Fleet Service.
- **Connectivity** per box: `public` (probed over https), `tailnet` (probed over http on
  the tailnet address, no TLS/domain checks), `offline` (never polled: `fleet deploy-agent
  <id>` installs `fleet-agent`, which reports hourly to the fleet site, feeds the box's
  push monitor and self-upgrades to the current manifest inside its window).
- **Platform** per box: `frappe` (a Frappe bench — the shops, the tills, the hub) or `iiab`
  (the distribution alone, with no bench: a school's library, a clinic's files). It is said in the
  record and never guessed; a record that says nothing means `frappe`. The check measures either
  box the same way: reachability is the probe answering, and the bench's app heads are read only
  where there is a bench (on a Frappe box a bench that does not answer is its own CRIT finding,
  not a box nothing is known about). The units held to active come from the services the box
  carries, not from the bench's three targets; the probe leaves the bench's questions unasked
  where there is none and reads instead the distribution's release (`IIAB_RELEASE` in
  `/etc/iiab/iiab.env`) and the free space of the box's content root — its own `content_base`
  where it records one, else the distribution's default — which the probe names beside the
  reading. Commands that only mean something on a bench (`upgrade`, `rollback`, `manifest capture
  --from`, `assistant`) refuse such a box and say what will serve it instead; in a rollout
  (`upgrade --all`, or several boxes named) it is skipped with a line and the shops go on. The
  pause, the export and the offboarding go through the box's own agent (below). A lease issued to such a box carries the ladder in its second meaning (the box's
  management pauses, the reading never stops; see below); a reboot waits for the box's own home page, not for an ERP it
  does not have; the agent on an offline box of this kind applies no bench release and is not
  given the bench's upgrade script.
- **Per-box push monitors** ("<id> check") plus the fleet-wide one.
- **The page's buttons** (the fleet_ops app, `/fleet`) check, restart, pause or resume one machine through
  `scripts/fleet-button`, the one program the page's account may run as root on the hub
  (`roles/fleet_hub`, "The page's buttons").
- **Semaphore UI** (on the hub only, behind NGINX on the tailnet address) runs each runbook as a template with survey questions;
  templates call `scripts/fleet-tasks/*.sh`, which run `fleet` through a sudoers rule.
- `bench-upgrade.sh` handles every app in `sites/apps.txt`, follows each app's own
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
- **alias** — a short slug people type (`corner-shop`), unique at any moment but free to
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
fleet updates                   # per machine: PHP build, php-fpm started after it, security updates waiting, restart needed
fleet digest                    # the text the nightly delivery sends
fleet digest --send             # deliver it now (gateway where one runs, else the fleet site's Email Account)
```

A check records app heads, the three bench targets, failed units, Error Log rows since
local midnight, HTTP codes (login, ping, POS, storefront), disk, RAM, the age of the
newest backup on the box and of the hub's copy, TLS days left, the domain's registrar and
expiry (RDAP, cached a day), open POS shifts, and whether the heads match the current
release. Any problem makes the box FAILED and its push monitor goes down, so a failed box
alerts like an outage (the command itself exits 1 only with `--strict`).

`fleet updates` shows whether a security update really reached each machine. It reads the lists apt keeps
there and fetches nothing. A build behind the newest security one reads `BEHIND`, a php-fpm that still runs
replaced files is named with the command that restarts it, and lists older than a week are said, since they
may miss an update. The nightly check judges the same facts: it warns when an automatic update left one waiting
or when none has ended well for a day, never for one that came out since. The last line names the boxes to look
at, a pending restart included, and says OK only when every box was read.

## Releases and upgrades

```
fleet manifest capture --id 2026.01-r1 --from hub --notes "first release"
fleet manifest set-current 2026.01-r1
fleet upgrade --all --preflight         # every box: would it fast-forward cleanly?
fleet upgrade --all                     # canary order, inside each box's window
fleet upgrade box-003 --now             # one box (id, alias or host), ignore the window
fleet upgrade --all --release 2025.12-r3   # roll to an older manifest (only if still a fast-forward)
```

A copy (kind `copy` in `scripts/forks.tsv`: a fork that adds nothing to its upstream) is taken
from its upstream. `bench-upgrade.sh` moves a bench's copy off its fork's merge commit only when
the deployed files are exactly those of its merge base with the target; a change of the fork's or
the box's own (a revert included), a detached HEAD or a merge base out of reach stops the run
before anything is touched. `fleet upgrade` always passes the current release, and a release
captured before a copy came from upstream names the fork's commit, so nothing moves through it.
The round's first move is the hub's own run: by hand without `MANIFEST` (SYNC-ROUND.md, step 4),
which takes the fork heads for the forks and upstream's heads for the copies the hub carries
(lending, print_designer, insights, helpdesk, lms); or with an input manifest that names every
app (an app left out of a manifest keeps its deployed commit). The release captured afterwards
names upstream's commits for those copies. The profile copies (education on the school profile,
healthcare from marley on the clinic profile) are not on the hub, so a hub release leaves them at
their deployed commits. A push-mode box runs its own copy of the script: `fleet deploy-agent` on it
before the first release that names upstream's commits is set current.

The erpnext role installs the copies from their forks, which no longer move: a new box starts
behind every later release and its first upgrade moves it forward. The role's install or
`--reinstall` resets each app to its clone's remote branch (the remote is named `upstream` by
bench, `origin` when one exists), which for a copy is the fork: once a bench has moved to
upstream, add the upstream as a second remote and set the branch to follow it before a reinstall
there. Pointing the only remote at the upstream before the bench has moved takes away the fork
address the move needs on a shallow clone.

`upgrade` copies `bench-upgrade.sh` and the manifest to the box, runs the upgrade as a
transient systemd unit (it survives a dropped SSH session), follows the log until
`UPGRADE-OK`, `UPGRADE-BACK` or `UPGRADE-FAILED`, then runs a check; the rollout stops at the
first box that isn't `UPGRADE-OK`. Boxes are upgraded in ascending `canary_rank`.

An upgrade that doesn't work goes back by itself:

- **Before the stop**, while the shop sells, the packages of the new release are fetched and the
  running release (`apps`, `env`, the built assets) is copied whole to `frappe-bench.before`. The
  run asks for the room this takes, and for the unit below, before it touches anything.
- **From the stop on**, the file `/root/bench-upgrade.open` says that an upgrade is open. While
  it's there none of the bench's web, worker and socket services starts, Redis aside. Every site
  is dumped after the stop, so nothing sold until then is lost.
- **Before it opens**, the new release answers on a port of its own. A page that worked before
  (`/login`, `/app`, `/pos`, the front page) and still gives an error the fourth time counts as a
  failure. Once it's open, its web service has 400 seconds to answer, or the run goes back too; a
  run cut off in that wait is taken up again. A site that doesn't answer at all is refused before the stop (`DOWN_OK=1`, by hand,
  for a release that is meant to repair it).
- **When it fails**, is killed or loses power, `bench-upgrade-return.service` puts back the kept
  release, its Python, uv, `bench` and Node.js, and the data of every site if the migration had begun. It
  runs at the next boot too, and goes on where it was cut. The last line is `UPGRADE-BACK: <reason>`.
- **When it can't vouch for the result** (a dump that doesn't read to its end, a commit that isn't
  the one recorded), it changes no data, leaves the services stopped and says `UPGRADE-FAILED`
  with what it met. It tries again by itself, every quarter of an hour in the end, and
  `systemctl start bench-upgrade-return` does so at once after a repair.

The unit comes with the erpnext role: `fleet runrole ID erpnext --tags upgrade-return` on a box
that is already installed. It also tells `needrestart` to leave a running upgrade alone during
Ubuntu's own updates. A box whose agent takes the release by itself reads the upgrade's records:
a release that the box went back from isn't tried again, and one that was only cut off (the power,
a stop) gets one more night.

An upgrade also brings the bench's Python, its uv and the `bench` command to the releases named
at the top of `bench-upgrade.sh`, with every package `bench` needs in its own environment. The
release manifest doesn't name them. They're raised there by pull request, after an upgrade and a
rollback with them on a practice bench, and `roles/erpnext/defaults/main.yml` names the same
three for a new install. A bench that has a newer one keeps it.

- **Before the stop.** All of it is downloaded into a temporary folder and tried there: the new
  Python has to load every app the old one loads, and the new `bench` has to reach the site from
  a copy of its environment. When one of them doesn't, the run ends with nothing changed. Then uv
  and `bench` are replaced while the site runs on.
- **After the stop.** Python goes in from the archive already downloaded. The bench's `env` runs
  the folder of the release line, a link uv moves to the newer patch release, so `env` isn't
  rebuilt. If that fails, all three go back with the rest.
- **A run cut short** (a power cut) while uv and `bench` change, before the stop: the next upgrade
  first puts back the ones it held, and so does a rollback.
- **The preflight** does the same downloads and trials, says what would move in its last line,
  and leaves nothing behind.
- **A push-mode box** runs its own copy of the script: `fleet deploy-agent` brings it the new one.

Two more things move with a release, and nobody names their versions:

- **The Python packages of `env`** go to the newest ones the apps accept. They have to be a week old on the
  day the release was captured (`captured=` in the manifest), so a box gets what the hub has run since then, or a
  week old today when there is no manifest. Frappe asks for that week itself. A package the bench has in a newer version already stays,
  where the apps accept it. All of them are installed in an environment that is thrown away, and
  every app has to load there, before anything stops. The log lists what moves. When two apps ask for
  different versions of one package, they're installed one by one and the last one wins, as `bench` does.
- **Node.js** goes to the newest version of its line that NodeSource offers. The realtime service has
  to answer on it first, on a port of its own, and it's put in while the site runs on. The version in use
  is downloaded beside it for the way back. When it can't be had or put in place, or the service doesn't answer,
  Node.js stays and a line that starts with `WARNING` says why. Another line (`nodejs_version`) is the
  `nodejs` role's to bring.

After the build, the realtime service of the new release has to answer too, if it did before.

## Lifecycle

```
fleet suspend <id> --reason "invoice overdue 30 days"   # a pause: the site read-only
fleet resume <id>
fleet dunning [--apply]  # overdue invoices from the fleet site: grace, then suspension past grace
fleet lease …           # the signed lease every box applies itself: see Leases below
fleet rollback <id> [--dry-run] [--confirm STAMP] [--no-restore] [--release ID] [--same-code] [--old-backup]   # undo the last upgrade (code + data); refuses when unsure
fleet export <id>        # the customer's data on request: a dated bundle of the site with files pulled to the hub (<stamp>-export + README.txt); the box is unchanged
fleet offboard <id>      # final backup with files pulled to the hub + HANDOVER.txt; status offboarded, the wipe date recorded (30 days); wipe stays manual
fleet apps <id>          # what the box carries and what the catalog offers, by maturity and by how each is switched
fleet apps <id> enable|disable <service> [--anyway]   # a catalog row with switches: into the box's local vars, its role run, the box's list updated
fleet push               # mirror inventory, checks and releases into the fleet site
```

`apps` is the catalog as the one list of what a box can run (the blueprint's D-034). A row
that carries `switches` (a role's install and enabled variables, with `role` to run and an
optional `footprint_mb`) is turned on by writing the switches into the box's
`/etc/iiab/local_vars.yml` (a line replaced in place or appended, a copy kept beside it) and
running the box's own role; `disable` turns the `_enabled` switches off and runs the role, so
the units stop and the data stays. A row without switches is the business suite's, installed by
the release manifest: it moves with a release and `fleet upgrade`, not here. An enable refuses a
`candidate`, asks `--anyway` for an `on-request` or `trial` row (the owner's word), and refuses
a service whose footprint would leave less than a fifth of the box's free memory, read from the
last check. The inventory's `services` list is the record, pushed to the fleet site, and the
nightly check probes the service from the next night. A row with no `role` (the console) prints
the step its `then` names instead of running one. The console task "Fleet · app on a box"
offers the same with the box and the service as lists.

`export` is the terms' promise of the customer's data on request, made in minutes: the same
bundle as the offboarding backup, under the same folder, without any change to the box or its
status. `offboard` records the day and the wipe date (`offboarded_at`, `wipe_due`, thirty days
later) in the box's inventory record; the nightly digest carries a `Retention:` line naming
every offboarded box still in the inventory, with the wipe due or overdue, until the site is
dropped and the box removed. The hub's copy of a final backup is kept a year, then deleted by
hand; the handover file says both dates.

`rollback` reads what `upgrade` recorded on the box before changing anything (the commit
each app ran, the backup it took): apps go back to those commits, requirements and assets
are rebuilt (from no bundles, since a release can refuse to build over those of a newer one; the
ones there come back if the build fails), the database and files are restored from that backup. The uv and `bench` the upgrade
replaced go back too, from the copy held beside the backup, and so does Node.js. Each Python package goes
back to the version on the upgrade's list. Python stays at the newer patch
release, which runs the old code, and the plan and the last line both say so. With `--release`
all of them stay as they are. Like the upgrade, it adds temporary swap for the asset build when
memory is short, and one that is ended from outside starts the services again.

The rollback is interactive and refuses when a precondition is not met:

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

Status: experimental. The code is moved before the data is restored; if a run stops between
the two, run it again. A database with tables is not replaced without a held dump of it. The
test cases are in `scripts/tests/test_bench_scripts.py`.

`dunning` turns unpaid
Sales Invoices in the fleet site into findings (WARN while overdue, CRIT past the box's
`grace_days`), moves the status active/grace with the money, and with `--apply` (or
`auto_suspend: true` in the inventory, nightly) suspends past the grace and lifts automatic
suspensions once paid; when the fleet site does not answer it changes nothing and exits 1
(silence is not a payment). The backup mailer can also copy every bundle to object storage
(`RCLONE_REMOTE` in its conf).

**Pause.** `fleet suspend` sets the site's maintenance mode. With Frappe's
`allow_reads_during_maintenance` at its default (true) the site is read-only: signed-in users
can read; sign-ins and saves are refused; the storefront is shown and orders are refused. The
check reports WARN when a suspended box answers 503. The lease's stages do not use this mode
(read-only is nginx's, below), and the box's agent never turns it on or off; `fleet suspend` adds
no bar.

`suspend` and `offboard` refuse our own boxes. Every action is appended to
`/var/lib/fleet/actions.log` with who ran it: `FLEET_ACTOR` when the caller names itself (a
console task, an automation), else the login behind sudo, and where the session came from. A
`maintenance_window` that cannot be read (anything but `HH:MM-HH:MM`) counts as closed.

`tailscale_support_keys` (default off) controls whether the tailscale role installs the
upstream project's remote-support ssh keys for root. With it off, the role ensures they are
absent. Set `tailscale_support_keys: True` in a box's `local_vars.yml` to install them.

## Leases

Every box carries a small signed lease (`/etc/iiab/fleet-lease.json`, Ed25519 through the
`openssl` binary; the hub holds the key at `/etc/iiab/fleet-lease.key`, the boxes its public
half). The box's own agent reads it daily (`fleet-lease.timer`, 06:10) and applies the ladder
itself; the hub only issues, renews and revokes. Thirty days for an online box, ninety for an
offline one; the grace after expiry is the box's `grace_days` (thirty offline). The agent dates
each reading in the box's `TIMEZONE` (in UTC while the box has no agent configuration) and keeps
the latest date, with its zone, in `/var/lib/fleet/lease-clock`: a reading dated earlier says the
clock went back, and the check warns. A date kept in another zone may be a day ahead without the
clock moving, so the box's first reading once its configuration names its zone says nothing.

```
fleet lease keygen                 # once, on the hub (backed up with the control plane)
fleet lease deploy <id>            # the agent, the public key, the box's day-code secret and the daily timer onto a box
fleet lease issue <id> [--days N] [--grace N] [--ladder on|off] [--anyway]
fleet lease renew --all            # every lease inside its notice or beyond, keeping its ladder and grace
fleet lease renew <id> [--days N]  # one box now, whatever its state
fleet lease status                 # every box: issued, expires, grace, ladder, state today
fleet lease show <id>              # the lease and its paste line (an offline box takes it by hand)
fleet lease daycode <id> [--date D]    # the emergency code of one day, to read over the phone
fleet lease revoke <id> --reason "…"   # the ladder's last step at once
```

Two doors on the box itself, for a box the hub cannot reach (offline, or out of reach for a
while), both as root on the box (`fleet-agent lease` has them; the browser intake is not built):

```
fleet-agent lease --apply '<paste line>'   # a lease handed over by hand (fleet lease show, or a QR of its line):
                                          # verified against the public key and this box's id before anything is written
fleet-agent lease --unlock 1234 5678       # the day code: verified offline against /etc/iiab/fleet-lease.code, for the day
                                          # it was made (and the day after); the ladder lifts until the next daily run
```

The day code is eight digits from the box's own secret, the box id and the date; the hub holds
every box's secret beside the signing key (`/etc/iiab/fleet-lease-codes/`, exported with the
control plane) and `deploy` carries it to the box. A code is not a renewal: the ladder is back
the next morning unless a lease arrives.

What the shop sees, where the ladder is on (a customer's box; our own carry `ladder: off`,
status only), everything through one nginx include the agent rewrites
(`/etc/nginx/fleet-lease.conf`, read inside the site's `/erp/` location by the erpnext role):

| state | when | the desk, the login page, the till, the staff apps | the storefront |
|---|---|---|---|
| valid | more than fourteen days left | nothing | nothing |
| notice | the last fourteen days | a bar at the foot of every page, French and English: renewal due by this date, the provider's contact; closable for the day | nothing: the shop's customers are not party to the subscription |
| restricted | expired, inside the grace | the desk answers a paused page naming the date, the grace and the contact; the login page and the till keep working, with the bar | the paused page |
| readonly | past the grace | read-only, by nginx: the writes are refused with a message (the desk's save, the client and REST interfaces' writes, the till's own methods, the storefront's order); reading, reports, exports and sign-in keep working, with the bar. The bench's maintenance mode is no longer used; a box an older agent left in it has its include brought to this form, and its maintenance mode is left for `fleet resume`, or on an offline box for `bench --site … set-maintenance-mode off`, `bench --site … clear-cache` and a restart of `frappe-bench-frappe-web.service` on the box (its workers keep the old config until then), which the check names (the agent cannot tell its old flag from the hub's pause or an operator's, and the day code does not lift it either) | keeps showing; nothing can be ordered |

The contact in the bar comes from the `provider` block at the top of the inventory
(`provider: {name: …, contact: …}`), signed into every lease issued after it is set, so a
lease handed to an offline box by hand names the right person too. Without it the bar says
"contact your service provider".

The hub's side: the nightly check reports a lease inside its notice as a WARN with the days
left, an expired one as a CRIT, and the digest's first line (the mail's subject) counts the
leases to renew, with a `Leases:` line naming them. With `auto_renew: true` at the top of the
inventory the nightly check renews every lease whose obligations hold (no unpaid invoice past
the grace, the offsite copy fresh) once a third of its term has run, and writes what it did,
or why it refused, into the digest. Renewed that early, a lease does not normally reach its
notice period. Without `auto_renew`, `fleet lease renew --all` is the one command to run when the
digest says so; it renews the leases inside their notice or beyond. `fleet lease
issue`/`renew` refuse a box with those CRIT findings unless `--anyway`.

How long a lease runs when the command names no `--days`: `lease_days` at the top of the
inventory (a whole number from 15 to 366; thirty when it is not set). With `lease_days: 90`
and `auto_renew: true`, every lease is renewed to ninety days about once a month. An offline
box keeps its own term and is renewed by hand, never ahead of time.

## Root keys

`root_keys:` at the top of the inventory lists the ssh public keys expected in root's
`authorized_keys` on every box, each with a name; a box may list more under its own entry.

```
fleet keys                                # every key on every box: its name, NOT ON THE LIST, or MISSING
fleet keys trust "office laptop" key.pub  # put a public key on the list (--box ID: for one box only)
fleet keys apply --all                    # add the listed keys that are missing; removes nothing
fleet keys new-box                        # the lines a new machine's authorized_keys gets by hand
```

The nightly check compares fingerprints and what each key may do (the probe's `root_keys` and
`root_key_lines`): a key that is not on the list is CRIT, so is a key that may do more than listed,
and a listed key that is absent is WARN; with no list nothing is compared. The check records the
names of the owner's keys present on each box (`owner_keys`). `fleet keys apply` adds listed keys
that are missing and removes none. It keeps the file as it found it beside it
(`authorized_keys.before-DATE`), and reads it again to see that every key that was there still is.

The check also reads the keys of every other account that may become root (the probe's
`other_root_keys`), and holds them against the same list. A key that may be on that machine may be
there too, and any other is CRIT. An account counts when

- its number is 0, or it is in the group `sudo`, `admin`, `docker`, `lxd`, `incus-admin`, `libvirt` or `disk`;
- sudo lets it run anything as root or as one of these groups, one command included;
- sudo lets it become another account that may.

`fleet keys` shows such a key with its account, "(as ubuntu, which may become root)". `fleet keys apply`
adds none there and no command takes one off: that is done by hand, in the file of that account.
When sudo gives no answer that can be read, the account counts too, and the message says so.

These keys aren't seen:

- one that ssh takes from anywhere but a file (`AuthorizedKeysCommand`, a certificate);
- one in a place that `sshd_config` names through a file of another folder than `sshd_config.d`;
- one in a place whose name has a blank in it.

A key that belongs on one such account and not on root is listed for that account, with `--box ID` for one
machine only. Then it may be there, nobody misses it, and no command puts it on a box:

```
fleet keys trust multipass multipass.pub --box practice --account ubuntu
```

Every practice box needs that one before its next check. multipass signs in to a VM as `ubuntu`, with a key
of its own, and a rehearsal refuses a box that reads CRIT. The line to list stands in the VM, and the computer
that runs it reads it with `multipass exec NAME -- cat /home/ubuntu/.ssh/authorized_keys > multipass.pub`.
The file must hold that one line. The same key also stands in root's file of a new VM, behind
`command="echo 'Please login as the user …`: that line is taken off by hand.

### The hub's own key

The entry marked `hub: true` is this hub's own key. While no entry carries the mark, every `id_*.pub`
in root's folder on the hub is taken for the hub's own, so a key the hub shares with another
machine can't be told from it. To give the hub a key of its own:

1. Make it outside root's folder, where ssh doesn't offer it yet: `ssh-keygen -t ed25519 -N '' -C 'the hub' -f /root/new-hub-key`.
2. `fleet keys trust "the hub" /root/new-hub-key.pub --hub`. The other keys in root's folder on the
   hub go on a second list, `root_keys_leaving`, with the boxes that may still hold them. They go on
   opening what they opened, the check stays quiet about them on those boxes, and no command puts
   them on a box any more.
3. `fleet keys apply --all`, until every box has it. A practice box that is off is started for this:
   a box left out shuts the hub out at step 4. The computer that runs a practice box is on no list, so
   it gets the new key by hand. Then a sign-in on each of them with the new key alone, which must answer "opens":
   `test -r /root/new-hub-key && ssh -F /dev/null -i /root/new-hub-key -o IdentitiesOnly=yes -o IdentityAgent=none -o ControlPath=none root@HOST echo opens`.
4. The old pair is set aside in another folder, and the new pair takes the name `id_ed25519` in root's
   folder (`install -m 600` for the private half, which ssh ignores when others may read it).
5. `fleet keys`. It signs in afresh on each box, while the other commands may use a connection that is
   still open from a minute ago, and it says so when the hub came in with a key that isn't its own.

A wrong file given at step 2 is put right by the same command with the right one. To take a key off the
list, remove its entry from `root_keys` in the inventory.

The way back, until the old key is off a box: put the old pair back in root's folder. The mark
`hub: true` and the `root_keys_leaving` list may stay, since both keys are known.

### The backup job's key

The backup job on the observer (`fleet-backup-mail`) can sign in with a key that hands over the
night's backup and does nothing else. On a box, that key's line names the one command it may run,
`fleet-backup-give`, which refuses everything but one word.

1. On the observer: `ssh-keygen -t ed25519 -N '' -C 'backup job' -f /etc/iiab/fleet-backup.key`, and its `.pub` brought to the hub.
   On each shop, `ls -ld` on `public/files` and `private/files` of the site: the program refuses a folder that is itself a link.
2. The program on each box: `fleet lease deploy ID --by-role` (`./runrole fleet_agent` on the box). On the hub, `fleet self-update`.
3. For each shop and for the hub: `fleet keys trust "backup job" fleet-backup.key.pub --box ID --backup`, then `fleet keys apply ID`.
4. One try from the observer, with a configuration of its own that names the key, one box and another folder:
   `FLEET_BACKUP_CONF=/root/try.conf DRY_RUN=1 fleet-backup-mail`.
5. `SSH_KEY=/etc/iiab/fleet-backup.key` in `/etc/iiab/fleet-backup.conf`.

The way back is that one setting: empty, the job signs in with root's own key and runs its commands
on the box, as before. That works for as long as root's own key on the observer opens the boxes.

A machine that turns the job away fails the run, and so does a shop that doesn't answer. A hub or a box
without a bench that doesn't answer is only "not refreshed". A backup still being written is left for the
next night, and the one before it goes out, marked STALE when it is old. A dump that is cut short fails
the run. When a database of the box doesn't answer, the rest is mailed and the run fails with its name.
With the key, one box has two hours to hand over its backup (`TAKE_LIMIT`), and what it sends is unpacked
beside the kept copies, so that disk needs room for one more copy of the uploaded files.

### A backup run that a restart cut short

The backup job on the observer starts again by itself after a restart or a power cut that ended it
halfway, within about five minutes of the machine's start. It takes every machine again, so a copy that
had gone out before the cut arrives twice. The afternoon run for the hub does the same. A run
started by hand is left as it is.

A systemd timer counts a day as done when its job starts. `fleet-backup-again` runs the job and notes in
`/var/lib/fleet-backup-mail` when it came to its end. At boot, before the timers, it sets back the stamp of a
run that never did, and the timer then starts the job as for a day it missed. A run that fails has come to
its end. One that was stopped by hand, by its time limit or for lack of memory has not: it runs again after
the next restart, unless another run has ended by then.

After three runs cut short in a row the next one is refused, with the mail of a failed unit, in case the job is
what brings the machine down. It runs again the next day.

### Taking the old key off a box

Whatever else signs in with the old key stops working on that box, so it gets a key of its own first.
On the observer that is the backup job (`fleet-backup-mail`, above), the nightly off-box copy
(`second-brain-backup`, which only warns when its copy fails), and anybody's work by hand.

One box at a time, with a sign-in open on that box from the owner's laptop until the end.

1. `fleet keys left "the hub's former key (id_rsa)" ID` on the hub. It signs in afresh. When the hub came
   in with its own key and every listed key is on the box, the owner's among them, it prints the one
   command that takes the old key off. Otherwise it says what is wrong, and the old key stays.
2. That command, on the box. It works on that machine only, and answers "taken off" with the name of the
   copy it kept.
3. The same `fleet keys left` again, which then says that the key is gone. From then on the check calls
   that key unknown there. Once it is off every box, it is off the list too.

The way back is on the box, from the sign-in that is still open: `cp -p COPY /root/.ssh/authorized_keys`
with the copy that step 2 named, and the same with `authorized_keys2` when it named one too. The copies
named `authorized_keys.before-DATE` are older, and the first of them doesn't have the hub's new key.

## Adding a box

The machine's `/root/.ssh/authorized_keys` comes first, before the hub can reach it: `fleet keys
new-box`, on the hub, prints the lines to add there, which are the hub's own key and the owner's. Add
them to the file's end, and keep the line that opens it today. It prints no line while the hub doesn't
sign in with a key of its own (see The hub's own key, above), because the only one it could give is
then the one the hub shares with the observer. Copy no key from another box: a line that is on none of
the lists is CRIT at the first check.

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
   lines for the box's `local_vars.yml`. Then `fleet-install/semaphore-seed.py` (or the task
   console's "Fleet · update tool"), so the box lists in the console's forms show the new box.
2. Add its host to `BOXES` in `/etc/iiab/fleet-backup.conf` on the box that runs
   `fleet-backup-mail`, so its backup is pulled and mailed (a hub goes in as `hub=<address>`:
   its nightly control-plane export is mailed instead of a site backup). Once the job signs in with a key
   of its own, that key goes on the box too: The backup job's key, above.
3. `fleet check <id>`; in the fleet site, link the Managed Box to its Customer and start
   its Subscription; add its VPS and domain as Fleet Subscription rows.
4. Inside its window: `fleet hostname <id>`.

### When the customer brings their own domain

The host is a field of the box, not its identity, so the box is added as above with their
domain as `--host`. Before step 0: they create (or point) the domain's `A` record at the box's
address, the TLS address of step 0 is under their domain, and the day of the switch is agreed
for a quiet hour. The domain stays registered to them and renewed by them: the nightly check
reads its registrar expiry (WARN under thirty days) and that line in the digest is theirs to act
on; the terms say so. No Fleet Subscription row for a domain. A domain they later move or let
lapse is a line edit here and a conversation there, never a loss of data.

### When the customer brings their own machine

A rented machine of their own, or any machine with the supported Ubuntu and root over ssh
reachable from the hub: the one-line installer of step 0 runs on it as on a machine ordered for
them, and steps 1 to 4 are the same. What differs is in the terms and in the inventory: the
machine's uptime, size and renewal are theirs (no Fleet Subscription row for a VPS; the check's
disk and memory findings are theirs to act on), the hub's root key is on the list like on every
box (`root_keys`, `fleet keys new-box`), and the box's `connectivity` says how the hub reaches it (`public` for an
address on the internet, `tailnet` for a machine reachable through the VPN only, `offline` for
one that reports when it can). A machine at the shop behind its router is the site box of the
blueprint's pilot, not yet an offer; it joins the VPN at install and is managed through it.

### A box that carries the distribution without a bench

`fleet onboard … --platform iiab --services library,courses` (without `--services` it carries none, the
inventory's defaults naming a bench's), and the record carries it from then
on (`fleet list`, `fleet status`, the push payload, the Managed Box, every check). Its monitors are
its home page and one per service it carries, from the catalog; a record that declares no services
is watched at its home page alone. What serves such a box the day it joins: the
nightly check (disk, memory, failed units, the units of the services it carries, its own HTTP
probes, the certificate and the domain, the reboot and kernel lines, the root keys, its lease
reading, the distribution's release and its content partition), its digest line, its monitors,
`fleet runrole`, `fleet reboot`, `fleet keys`, `fleet vars`, `fleet hostname`, and its record on
the fleet site. Its backup is the agent's: `fleet lease deploy` (or `deploy-agent`) installs
`fleet-agent-backup.timer`, which copies nightly, under `/library/backups/box/<date>/`, the `data`
paths and the `db` databases the catalog rows of its services name — what its people made, never
the content it serves — and keeps seven days; the observer's `fleet-backup-mail` pulls that copy as
a `box=<host>` entry in its `BOXES`, bundles and mails it like a shop's, and the hub's `backup-pull`
mirrors it, so the check reads the copy off the box as it reads a shop's. Until a copy is off the
box, the check says so: INFO before the first copy, WARN while the only copy is on the box, CRIT when
even that one is old. Restore: stop the services the rows name, `for f in box-data-*.tar.gz; do tar -xzpf "$f" -C /;
done` (oldest first, newest last), `zcat <db>.sql.gz | mysql <db>` for each dump, start the services,
`fleet check <id>` — the
`RESTORE.txt` in every mailed bundle says the same. Its lease is the same signed lease every box applies itself
(`fleet lease issue`, the ladder on for a customer's box), with the second meaning of the three
stages: the agent writes its file at `/etc/nginx/conf.d/fleet-lease.conf`, which the
distribution's `server.conf` reads at server level, so no role has to include it. `notice` puts
the bar on every page the box's nginx serves itself (the home page; a page an app serves
compressed through its proxy cannot carry it, and the file store's own page policy keeps the bar
from being dismissed there); `restricted` pauses the institution's half — the admin console and its
command interface, the statistics pages (Matomo, AWStats, Munin), the facility, device and coach pages, the file store's
settings, the notebooks' admin, the book library's administration, upload and registration, the
wiki's account creation, upload, rights and blocks — behind a page that leads back to the reading,
which goes on, and refuses the USB upload (the USB library itself stays readable, its form shows and
does not take); `readonly` keeps all of that paused and refuses the writes — uploads, new accounts,
wiki edits and forms, files and their folders, notebook saves, kernels, terminals and extensions,
running ones included — while every sign-in still works and searching the book library is reading,
since reading behind a login is still reading (the notebooks' sign-in makes the account on first
use, so a newcomer at read-only gets a server where nothing can be saved or run). A course's
progress is still kept at read-only: Kolibri opens no video, document or exercise until it has
started a progress session, so refusing it would stop the reading. The wiki's sign-out from its
menu posts through the wiki's API, which also carries its edits, and is refused with them; its
sign-out page's own form works. The book library's reader keeps its place at read-only, as a course
keeps its progress. Paths are
matched on the path nginx has already normalised; the refused request is rewritten to an internal
location of the file, with its own type, so nothing else the box serves changes type and an app's
own 503 stays its own; the bar is kept out of people's own files (the USB library under both its names, the file
store's WebDAV and shares) and out of the USB upload form those pages pull in; a text nginx will not take is never
left on disk, and the stage before stays; a box whose platform is corrected has the other platform's
file emptied on its next run.
The reading is never stopped by the clock; the day code lifts a lease's stage for the day as on a
shop, never a pause the hub asked for; the check says what is enforced. **The ladder is leverage,
not a lock, and its enforcement is nginx's**: on the box's own network the apps also answer on their
own ports (Kolibri's, for one), which it does not cover, and nginx cannot read a request's body, so
a form crafted to name a login page in its address (or a parameter spelt in percent-codes) and an
edit in its body still reaches the wiki. The wiki's special pages are matched by their English
names and MediaWiki's English aliases, in the spellings its titles take (a leading colon, blanks
around the colon); a name with a percent-coded letter in a query is not; a wiki whose content language was changed answers to localised names the ladder does not
know. The file store's text editor writes through a session it opens even to show a note, so at
read-only a note is read from the file list or downloaded, not opened in the editor. Its pause on demand (`fleet suspend`, and the nightly dunning past
the grace) is at least the restricted stage — a box already read-only past its grace stays
read-only — applied at once by the box's own agent and held until `fleet resume` lifts it, whatever
the lease's own date says: the management off, the reading on, the bar saying it is at the
provider's request. The hub records a pause, or its lifting, only when nginx took it; a pause that
did not take leaves nothing pending on the box. `fleet export` and `fleet offboard` hand over the agent's
copy of its data paths and databases, made on the spot and pulled to the hub, with a handover note
that says how it is put back (each copy of the day in turn, newest last); the wipe, when its day comes, is the data paths the rows name. Its
release is an edition of the distribution, not a bench manifest (next section). An offline box of this kind
reports through `fleet-agent` with `PLATFORM=iiab` in its configuration, which `fleet
agent-token` and `fleet deploy-agent` write, along with the units its services declare.

### Editions: the distribution's release for a box without a bench

```
fleet edition cut edition-2026.12 --from box-905          # this month's name; read off a box without a bench the hub reaches
fleet edition rehearse edition-2026.12 --on box-905 --now # a box of our own at the line's head: up, checked, back, up again
fleet edition publish edition-2026.12                     # the head of the current line; prints the tag and the notes for the fork
fleet upgrade --all                                    # each box without a bench moves to its line's edition, in canary order
fleet edition patch edition-2026.12 --kind security --commit <sha> --note "..."   # inside the edition, without renaming it
fleet edition rehearse edition-2026.12 --for long --on box-905   # before a promotion: over the long line's head
fleet edition promote edition-2026.12                     # after a quarter: the long edition, patched eighteen months
fleet edition follow box-004 long                      # which line a box follows (current by default)
fleet edition pause box-004                            # it takes no edition until resumed (an offline box: through the fleet site)
fleet edition resume box-004                           # lift the pause a rollback, or fleet edition pause, left (an offline box: through the fleet site)
fleet rollback box-004 --now                           # one move back; again for the one before (never to an edition by name)
```

An edition (D-035) is named for the month it is cut in, always on the current line, and never
changes once published except for its patches and a promotion. Its manifest sits beside the shops'
in `/etc/iiab/fleet-releases`, marked `kind=edition`: the install checkout's `commit`, the `base`
release and `os` it was cut from, the `until` day it stops being patched, the roles the box it was
cut from carried with their switches, the packages it was rehearsed with (recorded, not enforced:
security updates keep arriving), the content set (each library file and course pack with its date
and size, the first 2000 per content root, and a total per root), `run=` (the roles a move to it
runs, on the boxes that installed them), `reinstall=` (those it installs again) and
`left=` (those left on purpose), its patches (`patch.N=<commit or -> <date> <security|content>
<note>`), the record of each rehearsal (`rehearsed.<line>=<box> <from> <from commit> <date> ok
<commit> <digest of the lists it ran> unrun=<named roles the practice box did not run, or ->`), of its publication, and of the edition its boxes move from
(`previous=`; at a promotion, `previous.long=` with the lists of the long line's jump, `run.long=`,
`reinstall.long=` and `left.long=`, gathered
from every current edition published since the long head). Two lines: a current edition each
quarter, patched six months by default (a quarter beside the next), and a long one, a current
edition that has run a quarter and is promoted, patched eighteen months. A box follows one line;
the inventory's `editions:` names the head of each.

What a change reaches is read the same way on the hub and on the box, by `scripts/edition-reach.py`:
the role directories that changed; the roles that read a default that changed (compared as YAML, so
a list or a folded value changed inside counts) or a default built from one; the roles that include
a reached role (an `include_role` or `import_role` naming it, or a dependency in its meta, not a mere
mention of the name), followed until nothing new turns up; and, by their own directory only, the
stages. It runs under a Python with PyYAML: the hub's own, and on the box the system's `python3` or
the distribution's Ansible environment.
The retired roles under `0-DEPRECATED-ROLES` run nowhere and are never reached; `0-init`, which runs
before every role, counts as a stage. A
file moved between two roles reaches both, and a file name git would quote is read as it is. How a reached role is run is the edition's word: `cut` and `patch` stop until
each role a change reaches since the line's head (or in the patch) is named (`--run`, `--reinstall`)
or left on purpose (`--leave`). A named role runs on the boxes whose state file records it installed,
so a move installs nothing new; every role a move runs records itself so, the fork's `hardening`
included (`hardening_installed: True`, written by its own last task). A box that applied hardening
before the role wrote that line is skipped by an edition's hardening fix until it records it: `fleet
check` warns of it (the probe reads the state file and the role's sshd drop-in), and `fleet runrole
<box> hardening`, once (on site for an offline box), writes the line from a commit whose hardening
writes it: a box at an older commit, or on no edition, takes an edition first (a role run moves a box
on master to master's head, past the edition). `fleet runrole` refuses while a move between editions
is under way or stopped half way, and runs under the release lock moves take. `cut` and `patch` refuse to name a
role that writes no installed line (it would run nowhere), read by whether its files name the state
file (`iiab_state_file`, or its path `iiab_state.yml`); only the hub reads that, a box never does. A move never runs a stage: a stage includes roles by conditions a box
cannot all foresee, and writes its own number as the install's `STAGE`; a stage that changed is left,
and the roles in it are named one by one when they change (a fix confined to a stage's own tasks
reaches a box through a reinstall, or a run of the distribution's play by hand). A promotion writes the long line's jump its rehearsal proved. A role the commit does not carry cannot
be named; on the
box, a named role its target does not carry is said and not run, and a way back to a commit that does
not carry a role runs nothing of it (a role renamed between two commits runs under its own name at
each, so a way back over the rename runs nothing for it). A change outside the roles (a script, a
playbook) is printed for the record.

On the box, `scripts/edition-run.sh` does the moving, copied with the manifest by the hub (or run
by the agent of an offline box) under a transient unit, its verdict in
`/root/edition-run-<date>.log` (an agent's move: `/root/edition-run-<date>T<time>-<pid>.log`, one per move) (`EDITION-PREFLIGHT-OK`, `EDITION-OK`, `EDITION-ROLLBACK-OK`,
`EDITION-AHEAD`, `EDITION-FAILED: <why>`). Every value it takes from a manifest is checked before it
is used. A box moves only from where its edition records: a patch of its own edition, the edition
the manifest names as `previous` (or `previous.long` on the long line), or, in the copy the hub
makes for one box, the edition it names in `from=` with the roles of every edition the box passes
on its way. A box past the edition (its checkout, or an edition newer by name) answers
`EDITION-AHEAD` and is left as it is. The preflight refuses, before anything moves: a move from
anywhere else; an edition cut for another operating system; a checkout with local changes or on
another branch; a commit the fork does not hold; an edition that does not carry what the box runs
(diverged); and, unless the box is at the edition's commit already, less than 2 GB on `/`, and newer
versions of the box's own library it could not hold on the partition where they would go (the run
does not fetch content). The content set is the cut box's library, so a file counts only when the
box holds a version of it (the file at another size, or the same name at another date in the same
directory, as ZIM files are named); one it holds no version of is not part of its library and is
left, and a patch of the box's own edition weighs no content at all.
The box reads what its own move reaches, from the commit it stands at to the edition's: every
reached role it installed must be named by the manifest it was given
or left on purpose, or the move stops before anything is touched, so a list short of the box's own
move never lets a role be skipped; a stage that changed is said, never run. The upgrade then moves
the checkout, fast-forward only, onto the branch `fleet-edition`, and runs through the distribution's
own `runrole` the named roles this move reaches, of those the box installed (a
named role this move does not
reach, or the box never installed, is said and not run, so a move installs nothing new and installs
nothing again that it did not change; a role to install again whose lines a failed reinstall took
out of the state file gets a plain run, which installs it); each runs in a session of its own, so `runrole`'s question on a terminal
never holds a run started at a console. It prints the roles and files that changed since the box's
commit, for the record. A role that fails sends the box back to the commit it started from, with
those roles run again, and says so.

A move never leaves off a unit (a service, a socket, a timer) that was enabled and running when it
started (a socket or a timer: active), nor disabled one that was enabled. A role run on its
own is not the full install: the distribution turns some services on by a fact another role sets
while it installs, written down nowhere (`mysql_enabled` is set by the install of matomo, mediawiki,
nextcloud, wordpress, pbx or forgejo, and `postgresql_enabled` by moodle's), so `runrole mysql` alone
stops and disables MariaDB on a box whose matomo needs it, at any commit. The move records the units
that were enabled and running, and those enabled but not running (a service that had failed, or was
stopped by hand), before its first role (in `.moving`, so a rollback that finishes a stopped move
knows them too, and in the move's history slot) and, after each list of roles, forward or back, and
after a role that fails, turns back on any its roles turned off and enables again any they disabled
(without starting one that was not running), saying so. Every one is tried; those that will not
start fail the move like a role that fails. An `X_enabled = True` line of `/etc/iiab/iiab.ini` that
the roles turned to `False` is put back too: the record says what the move kept on. A move changes
nothing that was on, so a setting turned off in `local_vars.yml` and not yet applied takes effect by
running its role by hand (`runrole`), not through an edition. A
plain rollback keeps on the units, and puts back the `iiab.ini` lines, that were on both before the
move it undoes and when it begins,
so a unit that move turned on is left as the older roles leave it. A unit started by a timer or by
`systemd-run` is not enabled and is left as it is; a unit's name reaches `systemctl` only after
`--`. An edition whose roles turn a unit off on purpose (a service the distribution retires) names
it (`fleet edition cut --off UNIT`, or a security patch's `--off`; `off=` in the manifest, `off.long=`
for the long line's jump, gathered at a promotion, and the hub's copy for a box further back carries
those of every edition on its path): a move to it that ends leaves that unit off when its roles turned
it off, says so, and records it in the move's history slot (`RETIRED=`), so a rollback turns it back on
when it was on before the move. The `iiab.ini` switches that go with those units (`X_enabled`) are
named in `off=` too (the hub reminds the cutter when only units are named): a move that ends leaves
those `False`, records them with the units, and a rollback puts them back with them; every other
switch the roles turned `False` is put back `True`, as for any move. Every record of a move, its way
back and a rollback carries the switches it keeps, so a rollback that finishes one stopped half way
puts them back too. A unit whose file the move's roles removed is
recorded the same way, so a rollback that brings the file back turns it on again when it was on. A move
that fails, and its way back, bring back every unit that was on. A unit the roles leave on stays on; a
unit not named is kept on as ever.

The hub plans each box's move from a reading of the box taken just before it (a box it reaches,
when its line has an edition or the box stands on one; an offline box is moved by its agent), which
reports the edition the box runs and the commit its checkout stands at, its pause and any move under
way, so a box rolled back, resumed or cut short on site since its last check is moved as it stands: a box on the edition before is sent the manifest; a box further back
is sent a copy carrying its whole path, in one move; a box on no edition is moved only when the
roles its jump from its own commit reaches are named, or left, by the editions on its path; a box
with no recorded path, or never checked since editions came, waits and is named. Without the hub's
copy (an offline box, by its agent), a box on no edition takes an edition only when it was
installed at that edition's tag (`git clone --branch edition-2026.12`, a detached checkout) or at one of
its patches, whichever edition came before it on its line; its first upgrade stamps it. An offline box's agent tells the fleet site the edition and
commit it stands at, and is answered the next step along its line: its own edition's newest patch
first, then the edition right after its own on the recorded path to its line's head, so a box that
missed a quarter steps forward an edition at a time, inside its window.

Every move is recorded: the edition the box runs in `/etc/iiab/fleet-edition`, which the probe
reads; where it stood before each move (its commit and branch, whatever its stamp said), with the
roles the move ran, in `/etc/iiab/fleet-edition.history`, so `fleet rollback` goes back one move at
a time, running those roles again (installed again where the move installed them again), to no
edition at last; a move under way, in either direction, in `/etc/iiab/fleet-edition.moving`, so a
run that stopped anywhere (a failed role on the way back, a power cut, its very last line) is
finished by the next `fleet rollback`, its record put right, and nothing moves forward over it (a cut
in git's own checkout leaves files half written, new files untracked, and git's lock: the move's,
which the way back puts back by force and removes); a record that cannot be written (a full disk) ends the move the same way, never with
an OK the way back could not follow; a
way back to a box that was on master puts master where the box stood (its next refresh fetches it
forward again). An
offline box rolls back on site: `MODE=rollback bash /root/edition-run.sh`. The people's data stays
where it is: an edition installs over the one before, not under it, and the agent's nightly copy is
the way back for the data.

The box that rehearses is the fleet's practice box: a box of its own without a bench, kept as a
multipass VM and stopped between rehearsals (`fleet onboard … --owner self --platform iiab --vm NAME`;
`vm: NAME` in its record for a VM on the hub). The VM can live on another machine the hub reaches
over ssh (`--vm-host [user@]HOST`; `vm: {name: NAME, host: HOST}`): a Windows host with nothing of
the distribution on it does, given the OpenSSH server with the hub's key, multipass, and the VM itself
on the tailnet (multipass hides it behind the host's NAT otherwise). The hub runs the same multipass
commands there, each bounded in time. `rehearse` starts the VM when it is off, waits up to three
minutes for the box to answer over ssh and up to two more for it to stop reading CRIT while it boots,
renews its lease when the fleet renews leases by itself. When it ends, one rule decides the VM: it is
stopped when the rehearsal had not yet begun to move the box (still starting it, or its preflight), or
ran to its end with no edition run still going there and nothing to hold it on (a move stopped half
way, a box not back where it began, a box read CRIT or not answering after any of its steps unless a
step back then reads it well, its own pause not lifted or not read);
otherwise it is left on, the hub records why (before anything else in the cleanup), and the check warns
while it runs, so whoever looks next finds the box reachable and the check says what it needs; the
record goes when the VM is stopped. A VM found on when the rehearsal began is never stopped by it, and
an unfinished end is recorded all the same, while a clean end clears an older record. A suspended VM is not off: a run inside it is frozen, so
the check warns, and a rehearsal refuses it, as it refuses a box that reports a move under way (and
leaves that VM on). The VM
is stopped first and said after, so a terminal that hung up does not keep it on, and once a terminate
or a hang-up has ended the rehearsal the next one is ignored until the cleanup is done (a dropped
session sends two; a hang-up `nohup` ignores stays ignored). A box that stops answering during the
rehearsal fails it, whatever its VM reads. A box that answers is rehearsed as it stands, whatever its VM's host says; one that does not, on a
host that cannot be asked, is refused with the advice to start the VM there first. A practice box holds
a rehearsal's data, so no backup is owed (the check says so instead of judging a backup's age), and an
expired lease never holds its rehearsal back: leases, their renewal (`fleet lease renew --all`, the
night's) and the digest pass over it unless it is named, and its rehearsal renews it while it is on. While the
VM is off, the check says so instead of calling the box unreachable; when its host cannot be asked
either, the check warns that whether it runs is not known (a VM that runs and does not answer is
unreachable as any box). The monitors leave it out but for its nightly check's own (which reads OK while
it is off; the seed prunes the rest), `fleet reboot --all` passes over it, and a rollout over every box
skips it. Named (by its id, alias or host), `fleet upgrade` moves it while it is on, onto its line's
newest patch before its next rehearsal, which starts from there; the check after that move sets an
expired lease aside, as the rehearsal does; named while its VM is off, it is skipped with a line and
the boxes after it are moved; it is listed with the boxes waiting. A suspended one stops the editions'
rollout there, as a box with a move under way does. `fleet onboard --vm` refuses a
record that is not a box of our own the hub reaches before writing anything. It carries every
role the editions name, hardening included, so that a rehearsal runs each one; a rehearsal records any
named role its box did not run (`unrun=`). Its agent, hardening and roles are kept up by hand while it
is on (`multipass start NAME`, then `fleet deploy-agent`, `fleet runrole`).

A practice box can also carry a bench (`fleet onboard … --owner self --vm NAME`, the platform left at
frappe): a box of our own in a VM where the shop's side of a change is tried before any shop takes it,
the agent installed through its role for one. No rehearsal runs on it. What is said above of a practice
box's check, monitors, backup, reboots and leases holds for it too, and a rollout over every box skips
it: named, `fleet upgrade` moves it while it is on. No rehearsal renews its lease, so
`fleet lease renew ID` does, by name, while it is on.

`fleet edition rehearse` is the compatibility rule proved rather than asserted: on a box of the
fleet's own (`owner: self`) at the head of the line rehearsed for as its boxes run it, its newest
patch included, its checkout where its stamp says (one moved by hand since is refused) (or, for the
first edition, at a commit before the cut: a box the edition was cut
from moves nothing, proves nothing, and is refused), it runs the preflight and the upgrade, checks
the box and its data paths, rolls back, checks, upgrades again and checks, and puts the box back
where it began if a step fails; the manifest records the result, the commit it started from and the
commit it proved. `publish` refuses an edition that does not carry what the head's boxes run (its
patches: merge `edition/<head>` into master before the cut), and one whose last rehearsal over the
head failed, started elsewhere or before the head's newest patch, or proved a commit older than the
one it now puts boxes on (a patch added after it); `promote` refuses one not rehearsed over the long
line's head, not run a quarter, older than that head, or not carrying it. A patch to a published
edition reaches its boxes at their next upgrade without a new rehearsal (a security fix is due
within days, D-009); its commit must be on the fork's master or an edition branch, descend from what
the edition carries, and be carried by every edition already published after it (merged there first,
or its boxes could not move on), and the roles it reaches are named as at the cut (they join the
edition's lists). A patch reaches a box on its edition whatever its line: one on the long line
before its first promotion (nothing published there yet) takes its own edition's patches from the
rollout, and the check warns while it lacks one. `fleet upgrade --release` takes a published edition
only.

In a rollout, a box without a bench that fails its move, or whose check after it is CRIT, stops the
editions' rollout and never the shops'; one outside its window, or with no move planned, waits; the
last line names the boxes that waited or were past their edition. A box without a bench on an
edition, or installed at an edition's tag, runs its roles from where it stands (a shop's detached
checkout is refused as before): `fleet runrole` and `fleet apps` leave its checkout where it is, and
the distribution's own `iiab-update` stops there rather than pull master. The check reads the
edition off the box: a WARN for one past its end, for a box behind its line or without the line's
newest patch, and for a move stopped half way (with `fleet rollback`, or on an offline box the
script's own rollback, as the thing to do); an INFO for a move under way, for a box on none while
its line has one, and for a box past its line's head (whose edition's end of patching is still said
first); the digest names the heads of both lines and the boxes on an
edition that stops within four months or has stopped. The cut on the fork, a signed tag at the commit published and
a release page with the two paragraphs `publish` writes, is made by whoever publishes it. An offline
box takes its edition from its agent inside its window, as a shop takes its release, once the fleet
site serves editions (`fleet push` sends them); only a box the hub cannot reach does. Every box has
the agent's upgrade timer, and the fleet site says who moves it (`moved_by`, from the box's
connectivity in the inventory, which `fleet push` carries): a box the hub reaches is moved by the hub
alone, so a `fleet rollback` is never undone by the box's own timer, and a box marked offline is
taken over by its agent with no new deploy (a site that does not say yet leaves it to the
configuration the deploy wrote, `EDITION_BY_AGENT=1` for an offline box). A box deployed before the
timer came everywhere needs `fleet deploy-agent` once, while the hub still reaches it. The agent says
where the box stands (its edition and commit, or on no edition its checkout's commit); the fleet site
answers the edition right after it on the recorded path to its line's head (its own edition's newest
patch first; for a box on no edition standing at an edition's tag or patch, that edition), the same
walk as the hub's, and names the head. A way back that ends (`fleet rollback`, or `MODE=rollback` on
the box, including the one that finishes a move stopped half way), and a move that fails and returns
the box to where it started, leave `/etc/iiab/fleet-edition.hold`: a pause with its own ID (and why),
which a move forward that ends removes. If the pause cannot be written, the record of the move stays,
so the box takes nothing until the way back is run again. The box itself refuses to move while it is
paused, unless the move names that pause's ID (`RESUME=`), so no stale reading on the hub moves it; a
paused box takes no edition by its agent, whatever its line publishes, and the hub moves it no
further, and stops the editions' rollout there whatever its window or freeze (the boxes the hub moves
after it in canary order wait; an offline box's agent follows its line's head by itself, as an
offline shop takes the shops' release, and `fleet edition pause` keeps it back), until a
person resumes it: `fleet edition resume ID` reads the pause's ID (on a box the hub reaches, on the
box at that moment; an offline box's from its newest report, through the fleet site) and keeps it in
the inventory, and the box's next move carries it (from the hub as `RESUME=`; to an offline box's
agent through the fleet site); a word given for one pause never lifts a later one. `fleet-agent resume` on the box lifts it too, and is
the only way to lift a pause without an ID, or one on a box whose fleet site predates resumes (the
fleet site is updated before the agents). Only a person knows why a box was moved back; a security
patch waits while it is paused. The check warns of a paused box, with the command, every night until
it is resumed, says when the resume is given, and still says when its edition stopped being patched.
A box whose reading finds a move stopped half way (or under way), or finds it unreachable, stops
the editions' rollout the same way, as does a paused one: a canary in worse trouble than a failed move
never lets the boxes after it pass. `fleet-agent pause` pauses a box by hand, with its own ID.
`fleet edition pause ID` pauses it from the hub, with an ID of its own, which the hub keeps
(`edition_pause`): nothing done on the box lifts it, neither a way back that writes its own pause
over it nor `fleet-agent resume`, and the hub moves the box no further until `fleet edition resume`
lifts it. On a box the hub reaches it is also written on the box, under the release lock (refused
while a move or an upgrade runs, which would end by removing it), over a pause a person resumed
already but never over one that still holds; the fleet site carries it, and an offline box's agent
writes it on the box where no pause stands or the one that stands was resumed. The check says whether
an offline box holds it yet: an agent deployed before `fleet edition pause` came does not read it, and
still takes its line's editions until `fleet deploy-agent` replaces it while the hub reaches the box.
`fleet edition resume` lifts the hub's pause first: on a box the hub reaches it removes it there, and an
offline box's agent lifts it once the fleet site no longer carries it; a resume already given for the
box's own pause is kept, and that pause, if it stands, is resumed by its own ID. A box
that runs an edition newer than its line's head (it follows the long line from a newer current one)
is still moved to its own edition's newest patch, and the check says when it lacks it. After a failed
move, and after a resume, the hub reads the box again, so the pause a person resumes is the one the
planner sees. A rehearsal refuses a box that is paused and not resumed, moves a practice box resumed
by name past that pause, and past the pause its own way back writes; it refuses to start when the
box's data cannot be read, and fails when it cannot be read after the upgrade; a rehearsal that fails
with its practice box back where it began lifts the pause its own moves wrote, so it never holds back
a customer's patch; it records the lists it ran (run=, reinstall=, left=, in a digest), and `publish` and
`promote` refuse an edition whose lists changed after its rehearsal; a patch carries a new commit.
A move runs a role only where the box's state file records it, so a rehearsal proves only the roles
its practice box records: it compares the roles the box ran (its verdict's `roles run:`) with those
the edition names, records the ones not run (`unrun=`), and `rehearse`, `list`, `publish` and
`promote` name them.
Each run of `edition-run.sh` reads a copy of its manifest of its own, and the agent gives each run a
log of its own, so neither a manifest put in place by a later run nor an earlier run's verdict is
read.
A box with a move stopped half way takes nothing until the rollback that finishes it; a move under
way is told apart from one that stopped by the release lock it holds. The agent runs a move in a unit
of its own (`systemd-run`), as the hub does, so the limit on the agent's own unit never stops a move
half way, and reads the move's verdict from its log. The hub and `deploy-agent` copy the box's scripts
and manifest under a new name and rename them in place, so a run reading the old ones keeps them. A
check that finds the checkout moved by hand since the box's last move (the stamp's commit is not the
checkout's) says so: the next edition moves it from there, or finds it past; a box installed again
over a kept `/etc/iiab` has its stamp files removed on the box, and then takes editions as a box on
no edition.

`scripts/tests/test_edition_model.py` drives all of this as sequences. It builds a simulated fleet
of boxes without a bench, each running the real `edition-run.sh` on a git checkout of its own,
reached by the hub's real code through a transport that answers from the boxes' true state. It then
takes random steps: editions published and patched, rollouts, checks, rollbacks from the hub and on
site, resumes, pauses by hand, failures one way or both, power cuts, units turned off, boxes out of
reach. After every step it holds the rules a fleet keeps:
- a paused box never moves forward unless its move names that pause;
- every unit that was on stays on;
- a stamp names the commit its checkout stands at;
- no box stands on a commit that is not an edition's;
- every way back and every failed move that returns leaves a pause, and a move forward removes it;
- every rollback returns a box exactly to where its last move found it;
- no box after a canary in trouble is moved;
- an offline box's agent lifts a pause only by its own ID;
- a move runs every role the box carries that changed on the way, and installs nothing it never had,
  and leaves the install's `STAGE` as it was;
- after a rollout, every box with no fault and nothing ahead of it in trouble is on its target;
- an agent never moves a box the hub reaches, and moves it on once it is offline;
- a way back with no fault in it ends.

The boxes differ as real ones do: all carry `hardening`, a role that writes no installed line comes
later and runs nowhere, one's settings ask for a
role it never installed, one follows the long line where nothing is published, and the editions
carry a content set no box holds. With `FLEET_OPS_CHECKOUT` set to a checkout of the fleet site app,
the last box starts reachable and goes offline on the way: its real agent asks the real fleet site
for its steps. `EDITION_MODEL_SEEDS` and `EDITION_MODEL_STEPS` run it longer than the suite's short
default.

### The distribution's administration console, on request

Off in every preset (the catalog's `admin-console` row says why). For one box, on request and
with its conditions accepted: `iiab-config set admin_console_install True` and
`admin_console_enabled True` on the box, then the console's own installer
(`/opt/iiab/iiab-admin-console/install`, the step the distribution's installer runs when the
switch is on; it is not a role of this repository); it answers under `/admin`. Its nginx file
does not restrict who may reach it; the next pass of the distribution's play (its ninth stage,
`9-local-addons`) fences the console's own locations to loopback and the VPN and leaves the
rest of the file alone, so a pass follows the installer before the console is shown to anyone.
One hand step remains, until the piece exists: the nightly check does not yet read what a person
changes in the console, so a box with the console on is compared with its inventory record by
hand after each use. To take it back: the two switches to `False` and the installer again.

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

On a machine with ERPNext, `./runrole fleet_hub` installs the fleet command, its units, the fleet site and
the task console (`roles/fleet_hub`). The list below says what each piece is, and covers the ones the role leaves out.

It needs two lines in `/etc/iiab/local_vars.yml`: `fleet_hub_install: True` and `fleet_hub_enabled: True`. The second one
keeps the nightly timers and the task console on. On a machine that has an inventory, the role stops before it changes
anything when the second line is missing; `fleet_hub_enabled: False` switches them off.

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
- Who the hub's web server answers over the VPN: `tailscale_web_admit` in the hub's
  `local_vars.yml` lists the addresses (the operator's devices, the observer), then
  `./runrole tailscale`. Every console on the hub is behind that web server.
- `fleet self-update` brings the hub's install checkout to master and installs the tool from it;
  `fleet console update [--migrate]` brings the fleet site's app to main, clears the site's
  cache (so a changed hook is read), restarts its units and waits for the site to answer. Both
  are task-console templates ("Fleet · update tool", "Fleet · update console"). A session on
  the observer starts them with `fleet-task`, a program and a narrow key that
  `sessions-link.py` hands over: a task runner in the Fleet project and nothing else.
- `fleet runrole ID ROLE [--tags T] [--vars FILE] [--reinstall]`: the role runs on the box through its own
  `runrole` (or `run-one-role.yml` when tags or variables are given, with
  `skip_role_on_error` false either way). `--vars` is a JSON or YAML file, a mapping of plain
  variable names for this one run; the hub keeps a copy under `/var/lib/fleet` and the names
  go in the action log. The task console's "IIAB · run role" takes the same as `VARS`.
  `--reinstall` runs the box's `./runrole --reinstall ROLE`: once a role is installed, a plain run
  skips its install tasks, so a checkout the role pulls at install, or a script it copies, changes
  only this way. It takes no `--tags` or `--vars`.
- Semaphore UI 2.x: binary from its releases to `/usr/local/bin`, a `semaphore` user, a
  Postgres database, `/etc/semaphore/config.json` (dialect, interface = loopback,
  port, tmp_path, web_host, the three keys), an NGINX listener on the tailnet address as its
  door, a second administrator `fleet-scripts` whose password is in `fleet.conf`
  (`SEMAPHORE_SCRIPTS_USER`, `SEMAPHORE_SCRIPTS_PASSWORD`) and whom the setup scripts sign in
  as, so the operator's own account can take a second factor, `semaphore user add --admin`, a sudoers rule
  for `/usr/local/sbin/fleet*`, then seed project, local repository (this repo's path),
  inventory and templates through its API (`semaphore-seed.py`). The questions that name a
  box are lists built from the inventory, each entry `id · alias (business)`, so a box is
  told apart by whichever of the three one knows; `install-fleet.sh` re-runs the seed, so
  the lists follow the inventory at every update of the tool.

## A hub restored from its export

`fleet-export.timer` writes the hub's own state each night as two encrypted files in `/library/backups`, with the
same stamp in their names:

- `control-plane-records-STAMP.tar.gpg` is what a hub shows: the inventory, the releases, the boxes' settings, the
  leases, the checks, the fleet site and the task console;
- `control-plane-rest-STAMP.tar.gpg` is what a hub needs to act, and what else stands on that machine: the lease
  signing key, the day-code secrets, the backup passphrases, the assistants' keys for the shops, the other sites of
  the bench, the asset register, the monitor, this machine's own settings.

`import-control-plane.sh` restores the records on another machine, to have a second hub at hand or to move the hub. It
needs the rest only for `--own-sites` and `--lease-secrets`, and finds it by its name in the same folder. An export in
one file, `control-plane-export-STAMP.tar.gpg`, is restored the same way. Two hubs never act at once, so the restored
one is quiet: it shows the fleet and acts on nothing.

On the other machine, with this repository's checkout:

1. `./runrole erpnext`, then `./runrole fleet_hub`. Everything that needs the Internet happens here.
2. The fleet passphrase in `/etc/iiab/fleet-backup.passphrase` (0600), and the newest records.
3. `bash scripts/fleet-install/import-control-plane.sh RECORDS.tar.gpg`. It says what came back and what did not.

The records still hold the passwords of the hub's own consoles, the settings of every box and the fleet site's
database, so the disk of a machine that has them should be encrypted. Whoever reads them and reaches the first hub's
consoles can act through that hub. Its consoles answer the addresses in `tailscale_web_admit` alone, so a second machine
with an address of its own stays out of that list. A machine that stands by gets the records without the passphrase (below).

The same command with a newer export brings a quiet hub up to date. It refuses on a machine that acts as a hub, and
refuses an export made before the records that are there, unless `--older` is given.
`--own-sites` also restores the other sites of the bench the export came from, for a machine that replaces that
one for good. They then exist twice: here they wait, paused, until `fleet hub act --own-sites`, and on the other
machine they go on until `fleet hub quiet --own-sites` pauses them there. A site already in use on this machine is
left as it is.

What quiet means, for as long as `/etc/iiab/fleet-quiet` is there:

- `fleet` answers what it reads on this machine (`list`, `status`, `digest`, `lease status|show`,
  `manifest list|show`, `edition list|show`, `vars show`) and refuses every other command;
- the nightly units and the task console look for the file and do not start, after a restart too;
- the restored sites run no scheduled job and send no mail (Frappe's `pause_scheduler` and `mute_emails`);
- an import brings no lease signing key, no day-code secrets, no backup passphrases and no assistants' keys. They stay in
  the rest of the export. A machine that had them before keeps them.

`fleet hub` says whether a machine acts or is quiet, since when, and from which export. It reads the units, the
sites and the running fleet commands, and names whatever still acts.

### A hub that stands by

A second hub can bring itself up to date. Every hour it asks the hub that acts for the stamp of its newest records, and
fetches and restores them when they are new (`take-records.sh`, `fleet-records.timer`). A machine that was off catches up
when it is back.

The other machines come first: `fleet-backup-mail` on the observer (`./runrole ai-gateway`), since an older one takes no
export in two files, then the hub that acts (`fleet self-update`, and `systemctl start fleet-export.service` for a first
export in two files). The second hub needs `./runrole erpnext` and `./runrole fleet_hub`, and neither the passphrase nor
an import by hand. On it:

1. `fleet_hub_standby_for: ADDRESS` in `/etc/iiab/local_vars.yml`, with the address of the hub that acts, then `./runrole
   fleet_hub`. The role makes a key, `/etc/iiab/fleet-records.key`, and writes the line to list for it in
   `/etc/iiab/fleet-records.line`.
2. The other hub's host key in `/root/.ssh/known_hosts`: `ssh-keyscan -t ed25519 ADDRESS >> /root/.ssh/known_hosts`. Its
   fingerprint (`ssh-keygen -lF ADDRESS`) is the one `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` prints on that
   hub. A host key that is not known is refused.

On the hub that acts, with a copy of that line: `fleet keys trust "records for the second hub" LINE --box ID`, where ID is
that hub's own record, then `fleet keys apply ID`. The line lets the key run one command, `fleet-backup-give records`. It
opens the records there and hands them over, so neither the passphrase nor the rest of an export goes to the second hub.
It takes no other request.

`bash scripts/fleet-install/take-records.sh` on the second hub tries it at once, and `journalctl -u fleet-records` shows
the hours before. When one ended with warnings and what they ask for is done, `take-records.sh --now` restores the
same records once more. The hub that acts notes what the second one has, and its digest speaks of it when that is older
than two days or was restored with warnings. The timer does nothing on a machine that acts.

To let it act, `systemctl disable --now fleet-records.timer` and then `systemctl stop fleet-records.service` on it, so no
newer records arrive meanwhile. The rest of the export is brought there by hand, with the passphrase and the records of
the same stamp. They are on the first hub, and in the backup mail when that hub is lost.

Nothing older than what is there is restored, and nothing at all on a machine that acted and was put quiet by hand, since
its records may be the newer ones. To make it follow again, once the hub that acts has everything it knew:

1. On the hub that acts, `systemctl start fleet-export.service`.
2. On the other one, `bash scripts/fleet-install/take-records.sh --now`, then `systemctl enable --now fleet-records.timer`.
3. What it held to act goes: `rm -r /etc/iiab/fleet-lease.key /etc/iiab/fleet-lease-codes
   /etc/iiab/fleet-backup.passphrase* /var/lib/fleet/assistant`. The script names what is left of these each time. The
   other sites it took over stay on it, paused, with their data.

### To let the restored hub act

When the first hub still runs, these come first, on it, since a quiet hub does none of them:

1. The new machine in the inventory (`fleet onboard`), and its root key on every box: `fleet keys trust "second hub"
   KEY.pub`, then `fleet keys apply --all`.
2. A last export, `systemctl start fleet-export.service`, then `fleet hub quiet --other-url http://ADDRESS:8931` with
   the new machine's address (and `--own-sites` when it takes those over too). The address is what this machine asks
   before it ever acts again.

When it is lost, the newest export is last night's, and a machine that already has a key on the boxes puts the new one
there. An export carries no root key. The new machine's record is written into the inventory by hand, at step 4, since the
import brings the inventory of the export.

Then on the new machine:

3. The newest export once more, both its files in one folder: `import-control-plane.sh RECORDS.tar.gpg` (with
   `--own-sites` when this machine takes those over), then `import-control-plane.sh RECORDS.tar.gpg --lease-secrets`.
   A machine that stood by may hold newer records than the last export anyone has in full. Then the second command alone
   is enough, with that older export: it brings the keys and leaves the records as they are. The other sites come with
   `--own-sites --older`, which takes the records back to that night too. When its last import did not end, `fleet hub
   act` refuses, and an older export then needs `--older`.
4. In `/etc/iiab/fleet.yml`, `role: hub` and `local: true` go from the other hub's record to this machine's own,
   which has its address as `host`. The other record takes `role: customer`. A record of the other machine's own ERP
   site loses `local: true` too, or keeps it and gets this machine's address when the site moves here. `fleet hub
   act` refuses until then.
5. `fleet hub act --other-hub quiet`, or `off` (with `--own-sites` when the other sites start here now). With `quiet` it asks the other hub over ssh and takes only its own
   answer. With `off` it tries the other hub's web address, a ping and its ssh port, refuses on any answer, and
   refuses too when no box of the inventory answers, since this machine may then be the one without a network.
   Silence is still no proof that the other machine is off. It may only have lost its network, and its timers go
   on without one, so look at the machine.
6. `fleet check --all --no-push`, then what still names the other hub: each box's agent (`fleet deploy-agent`), the
   observer's list for the backup mail (`BOXES`, `hub=`), and the monitor (`fleet-kuma-seed`).
7. Root's keys. `fleet keys trust "the new hub" /root/.ssh/id_ed25519.pub --hub` says which key is this hub's own, whether
   the list names it already or not. Until then the check reports it on every box, and it must stay there: it is what
   lets this hub in. The other hub's key still opens every box and goes on the list of keys on their way out. When that
   hub is lost, `fleet keys left` takes its key off box by box. When it comes back, the same `trust` on it gives it its place again.

The console's app comes as plain files. `fleet console update` works again once its repository is cloned in its
place. A clone that was there keeps its history.

### When the first hub comes back

It still has its timers, and they catch up on what they missed as soon as it starts. So, before it is connected
again, create `/etc/iiab/fleet-quiet` on it, then run `fleet hub quiet --other-url http://ADDRESS:8931` with the
address of the hub that acts, which it asks before it acts again. The file does nothing on a hub whose tool is older than it, so a first hub gets this
version while it still acts.

To make it the acting hub again, the same steps run the other way round, with a last export of the hub that acted
meanwhile. Its key is on the list of keys on their way out by then, and a box added meanwhile doesn't have it. So the first of
those steps is `fleet keys trust "the hub" KEY.pub --hub` with its key, then `fleet keys apply --all`, on the hub that acts. Its bench is brought up to date first: a database does not go back to an older version of its apps. The
other sites of the bench do not come back by the import, which leaves the first hub's own copies as they are. The import
asks for `--older` when the first hub's timers made a check as it started, since it then looks like the hub that acted last. When
people worked in them on the other machine, a backup of each is restored here by hand before `--own-sites`.

## Manifest format

```
# fleet release 2026.01-r1 — captured <UTC timestamp> from hub
release=2026.01-r1
captured=<UTC timestamp>
notes=first release
frappe=<40-hex commit>
erpnext=<40-hex commit>
...
```

`bench-upgrade.sh` with `MANIFEST=/root/bench-upgrade.manifest` pins each app to its
line; a commit that is not a fast-forward of the deployed one stops the run (rolling back
is `fleet rollback`, a deliberate act, never an automatic one).
