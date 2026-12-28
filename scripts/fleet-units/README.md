# Fleet control-plane units (hub)

Copies of the systemd units the hub runs; see `scripts/FLEET.md`.

- `fleet-check.timer` / `fleet-check.service`: nightly `fleet check --all`, then `fleet digest --send`:
  through `fleet-digest.service` where the gateway runs, else through the fleet site's outgoing
  Email Account to `DIGEST_TO` in `/etc/iiab/fleet.conf`. A failing box is a finding, not a unit failure.
- `fleet-digest.service`: runs as the gateway user with the gateway's environment and
  delivers `/var/lib/fleet/latest-digest.txt` through `notify_admin`.
- `fleet-backup-pull.timer` / `.service`: daily mirror of the observer's backup
  copies onto the hub (`fleet backup-pull`).
- `fleet-export.timer` / `.service`: nightly control-plane export, the hub's own
  backup; the observer's `fleet-backup-mail` pulls and mails the two files of the newest one.
- `fleet-records.timer` / `.service`: on a hub that stands by, the other hub's newest records, asked for
  every hour. The fleet_hub role starts it where `fleet_hub_standby_for` names that hub.
- `uptime-kuma.service`: Uptime Kuma 2.x bound to the tailnet address only
  (`<tailnet-ip>` placeholder), data under `/library/uptime-kuma`.

Install: copy to `/etc/systemd/system/`, `systemctl daemon-reload`,
`systemctl enable --now fleet-check.timer fleet-backup-pull.timer fleet-export.timer` (and
`uptime-kuma` where the monitor runs).

## Box-side units (installed by `fleet deploy-agent <id>`)

- `fleet-agent.timer` / `.service`: hourly report from an offline (push-mode) box to the fleet site.
  The metrics come from `scripts/fleet-probe`, installed beside the agent: the same file the hub
  sends over ssh to the boxes it polls.
- `fleet-agent-upgrade.timer` / `.service`: on a shop, and on a box without a bench that the hub cannot
  reach (its configuration says `EDITION_BY_AGENT=1`), daily: the box fetches its release (a shop's
  manifest, or the next step of its edition's line) and upgrades itself inside its maintenance window
  and outside its freeze windows (FREEZE_WINDOWS in its configuration, from the inventory's per-box
  `freeze_windows`: dates during which nothing touches the box). A box without a bench that the hub
  reaches is moved by the hub only, and deploy-agent turns the timer off there.
- `fleet-lease.timer` / `.service`: daily on every box (`fleet lease deploy ID` installs them with the
  agent and the hub's public key); the box verifies its signed lease and applies the ladder itself.

## fleet-mirror (observer)

`fleet-mirror.service` + `.timer`: nightly bare mirrors of every repository in
`/etc/iiab/fleet-forks.txt` (shape: `scripts/fleet-forks.sample.txt`) under `/library/mirrors`,
so a hosting outage or an account problem never blocks a rebuild. Install the script to
`/usr/local/sbin/fleet-mirror`, run `gh auth setup-git` once as root for the private
repositories, then `systemctl enable --now fleet-mirror.timer`. `fleet-mirror --check` reports
missing or stale mirrors for the nightly check.
- `fleet-agent-backup.timer` / `.service` (on a box without a bench, installed by `fleet deploy-agent`
  and `fleet lease deploy`): nightly `fleet-agent backup`, a dated copy of the `data` paths and the
  databases the box's catalog rows name, under `/library/backups/box/<date>/`, kept seven days; the
  observer's `fleet-backup-mail` pulls it as a `box=<host>` entry and the hub's `backup-pull` mirrors it.

