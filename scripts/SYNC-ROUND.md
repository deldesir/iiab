# Sync round — whole-estate upstream sync runbook

One "round" brings every fork (RapidPro suite, wuzapi, the Frappe apps) up to
its upstream, then deploys the result across the fleet. Tools in this folder:
`sync-forks.sh`, `fork-survival.py`, `go-fork-tests.sh`, `temba-fork-tests.sh`,
`build-go-release.sh`, `install-release-binary.sh`, `render-rapidpro-settings.py`,
`bench-upgrade.sh`, `bench-rollback.sh`, `bench-smoke.sh`. Never use real
hostnames in anything committed: `<box>`.

## 1. Sync the forks (no deploy yet)

- Each fork is synced by **merge** of the upstream branch, never rebase: the
  fork's history is what the boxes run and the release tags shadow upstream's.
  The fork's own commits are its philosophy (the Postgres-only mode, the
  sub-path desk, the WhatsApp channel, the relative assets): a conflict is a
  decision, never an auto-resolution.
- `scripts/sync-forks.sh` does it for every fork of `scripts/forks.tsv`: a
  private cache clone, the upstream branch head (or the newest upstream tag
  for courier, mailroom and temba) merged `--no-ff`, conflicts aborted and
  reported, `--tests` running the fork's suite on the merged tree, and a dry
  run unless `--pr` (one PR per repo from a `sync-<date>` branch) or
  `--release` (a push, for the unprotected branches). `sync-forks.sh courier
  mailroom --tests` before a round tells what the round will be.
- Mains are ruleset-protected; the operator merges. Nothing below happens
  until the PRs are merged.
- Read the upstream changelog for settings and migrations; anything that needs
  a role change goes into an `iiab` PR of the same round (templates, version
  pins in the ai-update / wuzapi roles).
- **Upstream defaults compared at every round.** Read by hand in the merged
  tree against the deployed tree; a difference goes to the operator before the
  merge:
  - *Reads through maintenance mode.* `fleet suspend` sets maintenance mode and
    frappe serves reads through it: the default of
    `allow_reads_during_maintenance` in `frappe/app.py` (true when the key is
    absent), the body of `setup_read_only_mode()` beside it, and
    `is_read_only_mode_error()` in the MariaDB driver (the MySQLdb class), which
    turns a refused write into the read-only message.

## 2. Deploy the pipeline box (RapidPro + gateway)

Order matters; each step is safe to stop after, except on a jump of several
releases (§9).

1. `umask 077 && sudo -u postgres pg_dump -Fc temba > /library/backups/temba-<date>.dump` (a dump
   holds every contact and message: root only)
2. `git -C /opt/iiab/iiab checkout master && git pull` (the merged role PRs).
3. Cut the Go releases the roles install from:
   `build-go-release.sh courier <upstream tag> --publish`, same for `mailroom`.
   The temba (web app) release is notes-only; it deploys from git.
   The script builds with the newest patch release of the toolchain go.mod
   names and refuses a binary in which govulncheck finds standard-library
   findings; module findings are listed (a fork-local `go get` on a branch, or
   upstream's next sync). A rebuild without a source change takes the `-N`
   suffix (v26.3.120-1). **Bump `rapidpro_courier_release` and
   `rapidpro_mailroom_release` in roles/rapidpro/defaults in the same iiab PR:**
   the pins are what a fresh install and the next ai-update after a source pull
   put on disk.
   In the same step, cut the two public release mirrors a retail box installs the
   gateway and the router from (`ai_gateway_repo` and `rivebot_repo` in
   `vars/local_vars_fleet_box_retail.yml`): `scripts/release.sh <ref> <mirror clone>
   [push url]` in each of the two source repositories, once the release is approved,
   the same rule as the Go releases. A retail box's `ai-update` moves its gateway and
   its router to the mirrors' heads; a round that skips this cut moves the flow engine
   on that box and leaves both at the previous release.
4. temba — **every git command as the service user** (`sudo -u iiab-admin`).
   Root-run git leaves root-owned files; the later `chown` strips the
   `www-data` group from `run/` and gunicorn answers 502.
   - `git checkout -- pyproject.toml uv.lock` first: these are the ai-update
     role's standing patches (python constraint widening); the role re-applies
     them. `temba/settings_common.py` is tracked in the fork, so a round's
     settings changes arrive with the pull and show in `git diff` like any
     other file; only `temba/settings.py` is rendered, by the rapidpro role's
     `settings` tag (`render-rapidpro-settings.py` on `settings.py.j2` when a
     new deployment value needs a human eye first).
   - `git pull --ff-only`, then `uv sync`. On a box whose
     `temba/settings_common.py` is still an untracked rendered copy: delete it
     (`rm temba/settings_common.py`) before pulling, and render `settings.py`
     with the `settings` tag right after; the deployment values (internal
     token, bridge token, mail and account policy) are in `settings.py`.
   - `manage.py check`; `manage.py showmigrations --plan | grep '\[ \]'` to see
     what will run; `migrate`; `manage.py nanorp_indexes` (the Postgres search
     indexes, idempotent); `collectstatic --noinput` (the front-end resolves
     its URLs against the sub-path at runtime, nothing patches the bundles).
   - `chgrp www-data run && chmod 0770 run`; restart `rapidpro-gunicorn` and
     `rapidpro-celery`.
5. Install the courier/mailroom binaries (`install-release-binary.sh`) and
   restart `rapidpro-courier`, `rapidpro-mailroom`. If the round moved mailroom
   to a new goflow release (`go.mod`), re-apply `--tags mailroom-docs` so the
   flow editor's completion docs match. If the round changed how the
   bridge reaches courier (`WUZAPI_COURIER_URL`, the signing key), run
   `manage.py wuzapi_webhooks` so every WhatsApp channel is re-registered.
6. Realtime sockets (when `rapidpro_centrifugo_enabled`): if the round touched
   `roles/rapidpro/templates/centrifugo-config.json.j2` or the mailroom unit,
   re-apply `--tags centrifugo`. Then confirm a signed-in desk tab still holds
   live subscriptions — `POST http://127.0.0.1:<centrifugo port>/api` with
   `{"method":"channels","params":{}}` and `Authorization: apikey <key>` lists
   them — and that `/var/log/nginx/rapidpro-internal.log` shows the proxy
   calls answering 200. The socket contract (temba `/ti/websockets/*`,
   mailroom `/mi/socket/publish`, the socket namespaces) is where an upstream
   change would first show; read both changelogs for it.

Or `./runrole ai-update`, which pulls, installs the pinned binaries, migrates
and restarts what moved, in that order; it does not cut releases, so step 3
comes first. Use the manual path when the render/compare step needs a human
eye (new settings), and on a jump of several releases (§9).

### Zero-token end-to-end check

Inject through courier's EX channel — no WhatsApp, no LLM call:

```
curl -s -X POST "http://127.0.0.1:8080/c/ex/<channel uuid>/receive" \
     -d "from=<address>" -d "text=sync probe"
```

`from` is the bare address, NOT `mailto:<address>` (courier prefixes the
scheme itself; the double prefix creates a bogus URN). Expected, when a trigger
matches the probe's text: the gateway log shows `Unauthorized user … — silent
drop` for the probe and the outbound message count is unchanged. With no
matching trigger the message is handled without a flow (`msgs_msg.flow_id` is
null) and nothing is sent: the probe then proves courier → mailroom →
database, and the gateway leg is covered by the gateway suite and its health
endpoint, or by a keyword the probe contact is allowed to use. Then release
the probe contact in RapidPro.

## 3. wuzapi

`build-go-release.sh wuzapi vN --publish` (own version sequence), bump the
role pin (`wuzapi_release`, same PR), then `./runrole ai-update` installs it.
The service runs `{{ wuzapi_dir }}/wuzapi`; `/usr/local/bin/wuzapi` is only a
symlink on Android, so scan and back up the binary the unit names
(`systemctl show -p ExecStart --value wuzapi`). Losing the wuzapi DBs means
re-linking the number: the backup runs before this step.

## 4. Frappe benches

Per box, as root, so the run survives a dropped SSH session:

```
scp scripts/bench-upgrade.sh root@<box>:/root/
ssh root@<box> systemd-run --unit=bench-upgrade --collect --setenv=HOME=/root /bin/bash /root/bench-upgrade.sh
ssh root@<box> 'tail -f /root/bench-upgrade-$(date +%F).log'   # ends UPGRADE-OK / UPGRADE-FAILED
bench-smoke.sh <box> '<date> 00:00:00'
```

Order: canary box first; the idle boxes in parallel; the live tills one at a
time inside their closed window. `bench-smoke.sh` after each box, before the
next. `PREFLIGHT_ONLY=1` on a box first when a fork jumped far.

## 4b. Abort or roll back a bench

`bench-upgrade.sh` records the app commits and the backup it took in
`/root/bench-upgrade.last.env` before it changes anything. To undo the last upgrade on a box:

```
ssh root@<box> systemd-run --unit=bench-rollback --collect --setenv=HOME=/root /bin/bash /opt/iiab/iiab/scripts/bench-rollback.sh
ssh root@<box> 'tail -f /root/bench-rollback-$(date +%F).log'
```

Apps return to the recorded commits, requirements and assets are rebuilt, the database and
files are restored from that backup (code and data go back together). `MANIFEST=file` targets
a release manifest instead; `RESTORE=0` keeps the current database (code-only). Run
`bench-smoke.sh` afterwards, and re-run the round on that box only when the cause is known.

## 5. Frappe apps: standing notes

- `crm` (develop) hard-requires the `whatsapp` app (`required_apps`, a linked
  `@whatsapp/ui` package, patches importing `whatsapp.*`). The erpnext role
  installs it before crm; an existing bench needs a one-time
  `bench get-app whatsapp --branch develop` + `bench --site <site> install-app
  whatsapp`, and `bench-upgrade.sh` fast-forwards it from upstream like payments.
- `install-app` on a running bench leaves the web workers with the old app list:
  the site answers 500 until the `frappe-bench-*` units (minus redis) are
  restarted. `bench-upgrade.sh` restarts them itself; restart by hand after an
  install done ahead of it.
- `POS Settings` exists in both erpnext and pos_next; pos_next syncs last and
  wins, so ERPNext's own fields live in pos_next's DocType JSON (POSNext#32).
- The desk under the sub-path: upstream code keeps adding bare `/desk` and
  `/app` spellings. The fork spells the prefix at the source (frappe#11:
  `frappe.boot.subpath_prefix`, the router's `desk_path`, `subpath.js` edge
  net). After a frappe sync, drive the desk in a headless browser on one box and
  check that `location.pathname` keeps the prefix after `frappe.set_route(...)`
  (a list, a workspace, a form, a cross-shell route), that no `a[href^="/desk"]`
  is left on the page, and that no 30x hops are seen for `/api/method` or
  `/website_script.js` during a desk session. The kept check for the requests:
  `uv run --with playwright scripts/subpath-browser-check.py <box>/erp login ""`
  as a visitor, and with `SUBPATH_CHECK_USER`/`SUBPATH_CHECK_PASSWORD` set for desk
  pages (`desk`, `desk/item`, ...); it lists every request outside the prefix and
  fails when there is one. `scripts/subpath-scan.py` (printed by the sync) says
  where upstream added addresses from the root. Builder page data scripts run in
  Builder's own sandbox (no `frappe.call`); the storefront's `/store` script
  uses the sandbox helpers and lives in the storefront repo as
  `data_script.py`.
- POS Next names its location DocTypes `POS Governorate` / `POS District` (patch
  `v2_4_0.rename_locations_doctypes`, idempotent, runs at migrate).
- frappe's `mobile_nav.js` spells bare `/desk/…` routes; the fork's `subpath.js`
  edge net prefixes them at runtime, and the headless desk check above is what
  proves it.

## 6. Known noise

- With `rapidpro_centrifugo_enabled` off, courier and mailroom log one
  `centrifugo not reachable` error at startup: that port is closed by design;
  not a fault. With it on, that line means Centrifugo is down — check it.
- `bench-upgrade.sh` may retry `migrate` once (metadata-lock wait); a clean
  retry is normal.
- The Error Log count in `bench-smoke.sh` is site-local time; pass `since` in
  that zone.

## 7. Before a merge is called ready

- `sync-forks.sh` as a dry run first, `--tests` on the Go forks. A conflict is resolved in the
  cache clone: commit the merge, test, push the `sync-<date>` branch and open the pull request by
  hand. Push before the script runs on that fork again: a run resets the cache clone's branch
  to the fork's.
- A fork can remove files of upstream's on purpose and list them in `.github/fork/removed` (the
  install repository and mailroom do, for upstream's workflow files). When upstream edits one,
  `sync-forks.sh` keeps the removal and goes on; a conflict on any other path stops that fork as
  before.
- **A clean merge can drop a customisation**, for instance when upstream splits or moves the
  file it lives in. `sync-forks.sh` runs `fork-survival.py` after every clean merge: what the
  fork added before the merge against what the merged tree still adds. Lines that are gone stop
  that fork like a conflict. After a conflict resolved by hand the script has not run it: run
  `fork-survival.py <clone> origin/<branch> <target> HEAD`; lines the resolution rewrote on
  purpose show too.
- **A clean merge can stop satisfying upstream's contracts**, for instance a test harness that
  starts refusing what the fork's code returns. The fork suites are the gate: `--tests` runs
  the Go forks' on the merged tree; temba's runs by hand with `temba-fork-tests.sh`.
- **A clean merge can bring in a use of a service the fork runs without.** With DynamoDB off its
  writers are nil. `runtime/dynamo_gate_test.go` in the Go forks reads the source: a
  function that touches `rt.Dynamo.Main`, `.History` or `.Spool` must ask `Enabled()` first. In
  temba the same class is a direct table use outside the guarded helpers: after a merge,
  `grep -rnE "dynamo\.(MAIN|HISTORY)\.[a-z_]+\(" temba` (tests and migrations aside) must list
  only guarded callers.
- **A release can remove what code outside its repository reads.** Before merging temba, list what
  its migrations remove (`grep -lE "RemoveField|DeleteModel" $(git diff --name-only
  --diff-filter=A <base> <tag> -- '*/migrations/*')`) and grep for those names in the roles, the
  gateway, `/usr/local/sbin` and the forks' own SQL (mailroom's Postgres search names the web
  app's columns). The role scripts select live rows through a `live()` helper that reads
  whichever column the installed release has.
- **A conflict count is not the size of a merge.** Compare the functions each side has: `comm` on
  `grep -oE "^def [a-z_0-9]+"` of base, ours and theirs. When upstream has removed what a
  customisation lives in, there is nothing to resolve it into: that fork stays where it is for
  the round and gets a plan of its own.
- **An independent reading.** On every merge with a conflict or a schema change, before the pull
  request is called ready, a reader who did not write the merge reads the merged tree against
  the fork's mode. Test failures are counted by cause, not by number.
- **The pairing on a scratch database.** The merged temba and the merged mailroom run together:
  `createdb -O temba -T test_temba <scratch>`; the mailroom binary built from the merged tree on
  its own ports and its own Valkey database, DynamoDB, S3 and search off, Centrifugo and
  embeddings pointed at a closed port; temba's ignored `settings_local.py` pointing at both. Then
  the role scripts, a flow import, contact create, search and modify, and a flow with a webhook
  call. It is the only test of the two releases that will be deployed together. Drop the
  database and delete `settings_local.py` afterwards.
- **PostgreSQL.** The roles install 16; upstream's test dump is written by 18. `go-fork-tests.sh`
  reports a suite as NOT RUN (exit 2) when the dump is newer than the local `pg_restore`; it
  needs a newer `pg_restore` first on PATH. At each round every migration from the deployed
  release to the new one is applied on 16 (the kept `test_temba` database is that path), and
  the three services' changes since the deployed release are searched for what 16 lacks against
  18 (`uuidv7(`, `JSON_TABLE`, `MERGE … RETURNING`, `WITHOUT OVERLAPS`, virtual generated
  columns, `random(min, max)`). When something needs more, the cluster upgrade is a round of
  its own.
- Two fork suites must not run at once: `go-fork-tests.sh` drops the test roles when it ends, and
  the other run then fails with "password authentication failed for user courier_test". A
  `[build failed]` with no compiler output is the compiler killed for memory by other builds.
- A test that compares the local date with a UTC timestamp fails for part of every day: run a
  failing test under `TZ=UTC` before reading it as a regression.
- `gh auth status` at the start of a round. After a merge, look at the fork's own CI.

## 8. Releases, pins and dependencies

- The pin moves in the release's pull request: a pin left behind is a downgrade at the next
  source pull.
- `build-go-release.sh` resolves the newest patch release of the Go line the release's go.mod
  names (`GOTOOLCHAIN=auto` alone builds with exactly the one named) and gates on govulncheck.
  Compiling mailroom takes one package at a time and a tight collector (`GO_BUILD_JOBS`, `GOGC`
  in the script).
- `supply-check` (roles/ai-gateway/files, daily after the health check): govulncheck on the
  binaries the units run, pip-audit on the service venvs, npm audit on the lock files, the forks
  of `scripts/forks.tsv` against their upstreams and pins, Dependabot alerts on the account's own
  repositories. CRIT fails the unit (notify-failure mails it); the report is mailed weekly and
  kept in /var/lib/supply-check/. Tolerated advisories go in /etc/iiab/supply-check.accept.
- The account's own repositories take Dependabot's weekly grouped pull request (the `uv`
  ecosystem, npm where the lock file is npm's).
- `deps-refresh` (roles/ai-gateway/files, weekly), for the repositories whose path dependencies
  Dependabot cannot resolve: a fresh clone, `uv lock --upgrade`, the tests and pip-audit, and a
  `deps-<date>` pull request (a draft when the tests fail). It syncs every repository with
  `--all-extras`. Merging one is the usual pull + `uv sync --frozen`.
- pip-audit on a lock: `uv export --frozen --no-hashes --no-emit-project -o req.txt` (drop the
  path/editable lines) then `pip-audit --disable-pip --no-deps -r req.txt`; on a venv:
  `uv pip freeze --python <venv>/bin/python`. Go binaries: `govulncheck -mode=binary <binary>`
  (`go run golang.org/x/vuln/cmd/govulncheck@latest`).
- The gateway's lock pins its path dependencies by version. After every path-dependency sync
  (hermes, mempalace and the gateway's libraries), run `uv lock --check` in a scratch clone of
  the gateway and ship the refreshed lock in the round.
- hermes-agent: the pin moves only after the staged test (a scratch gateway copy, `uv sync`
  against a worktree of the tag, the patches applied, the gateway tests green). The gateway's
  lock moves in its own pull request; the deploy order is the hermes checkout, then the lock.
  hermes pins the Anthropic SDK in its own `anthropic` extra: when the hermes pin moves, read
  that extra and move the gateway's pin in the same lock. Its tags are `v0.x.y`; the older
  date-style tags are their ancestors.
- email-bridge ships as files inside its role: a lock refresh reaches a box only through
  `./runrole email-bridge --reinstall`; a plain `runrole` skips an installed service.
- Units start with `uv run --no-sync`: a service start must never re-resolve the lock.
- A service venv's Python is pinned in its role (`rivebot_python`); roles/uv-service recreates
  the venv when the pin changes.
- Centrifugo: after a version change, confirm the socket contract (§2.6).

## 9. Deploying: standing notes

- `showmigrations --plan` first. Backfills lock source rows: a quiet hour. A backfill whose SQL
  names another app's new table without declaring the dependency can be ordered ahead of the
  migration that creates that table: apply that one first (`manage.py migrate <app>
  <migration>`, then `migrate`). A failed RunPython is rolled back; the plan resumes cleanly.
- `users.0024_lowercase_emails` and `orgs.0193_lowercase_invitation_emails` rewrite emails in
  place: before migrating across them, look for pairs that differ only by case
  (`select lower(email), count(*) … having count(*) > 1`). The same look before any migration
  that rewrites values in place.
- When the flow spec's minor version moves, temba and mailroom go out together: the editor
  refuses revisions from an older minor spec.
- The web app's login page is `/accounts/login/`: under the sub-path, probe
  `/rp/accounts/login/`.
- organized-app deploys with `./runrole organized --reinstall`. The role's git task (force clone
  at `organized_app_version`, then `npm ci`, the Vite env, a fresh `dist`) lives in its install
  path; a plain `./runrole organized` on an installed box only re-renders and restarts.
  `ai-update` does not cover this app. Back up `dist` first
  (`tar -C /opt/iiab/organized-app -czf … dist`): the role removes it before the build.
- git in the service-user checkouts (`/opt/iiab/rapidpro`, `wuzapi`, `hermes-agent`, `mempalace`,
  `rivebot`) runs as their owner (`sudo -u iiab-admin git -C …`). Root-run git leaves root-owned
  refs, packs and index files, and the next role run or owner-run git fails with "dubious
  ownership" or permission errors: `chown -R iiab-admin:iiab-admin <repo>/.git`, and after a
  root-run pull the files of the tree as well, back to the tree's owner. For a repository the
  service user cannot fetch itself: fetch as root into a bare mirror under
  `/opt/iiab/.fork-sync/<repo>.git`, chown it to the service user, and pull from the mirror as
  the service user.

### A jump of several releases

- Upstream makes each release safe against the code of the release before it; a fork that takes
  many at once has no such promise. The Go releases are published and their pins merged before,
  or with, the temba merge: a box that updates between the two migrates to a schema its pinned
  binaries cannot read. When the new binaries write a table that a temba migration creates,
  temba migrates before they start.
- **Everything that writes stops for the migration**, not only the Go services: gunicorn, the
  Celery worker and beat, mailroom, courier and the gateway. Postgres and Valkey stay (the tally
  migrations read Valkey). New binaries on disk, stop, migrate, start the new set. `ai-update`
  stops nothing: it restarts the gateway in its first stage when the gateway's tree, libraries
  or venv moved, migrates with the other services as they are, and at the end restarts only
  what moved. A unit stopped by hand before the run is started again by it only if its tree or
  binary moved, and the gateway can be running again before the migration.
- **The role holds the flow engine unless the run accepts its move.** When new migrations of
  the web app wait and the run does not pass `"ai_update_accept_migrations":true`, `ai-update`
  leaves the web app, courier, mailroom and the bridge where they are, updates the rest and says
  so in its last task (`roles/ai-update/tasks/hold.yml`). A routine run never moves it.
- **The move: one run that accepts the migrations.** `runrole` passes no variables, so the
  playbook is called from the top of the checkout (or `fleet runrole <box> ai-update --vars FILE`
  from the hub, with the same keys in a file):
  `ansible-playbook -i ansible_hosts run-one-role.yml --connection=local --extra-vars
  '{"skip_role_on_error":false,"role_to_run":"ai-update","ai_update_accept_migrations":true}'`
  (with `"rapidpro_purge_inactive_workspaces":true` where the guard asks for it). The role then
  stops the gateway's and the flow engine's timers and, in this order, the bridge, courier,
  mailroom, the Celery unit, gunicorn and the gateway, before the binaries and the migration
  (`roles/ai-update/tasks/stop.yml`); a message that reaches WhatsApp while the bridge is stopped
  waits there. After the migration it restarts them in the opposite order, the gateway first and
  mailroom after it (mailroom asks the gateway for embeddings when it starts), then the timers
  (`start.yml`). `ai_update_stop_writers: false` leaves the stop to the operator: then it is two
  runs, the first with nothing passed (the flow engine held, the gateway and rivebot move), the
  stop by hand in the order above, the second with `"ai_update_skip":["ai-gateway","rivebot"]`
  and the migrations accepted, and the gateway, the timers and a restart of mailroom by hand.
  A run that fails with the writers stopped says which they were and does not start them: a
  migration that failed is rolled back, one that ended wants the new binaries.
- Before the first run: copies of the three running binaries and a note of the running commits.
  The way back is the role's dump (`/var/backups/temba-pre-update-<time>.dump`), the noted
  commits and the copied binaries.
- Afterwards: every unit active, the two health addresses, the login page, the probe (§2), and
  the tallies' last batch in `orgs_tallyflush` equal to `{tallies}:batch_id` in Valkey.
- **Workspaces.** The web app release that replaces `is_active` by `deleted_on` on workspaces
  purges, at its first nightly task, a workspace that was only switched off (inactive, with no
  release date). `ai-update` stops before that migration when such a workspace exists
  (`rapidpro_purge_inactive_workspaces: true` accepts the purge); its query reads columns the
  migration removes, so it answers nothing afterwards. Before any jump of the web app, read
  `orgs_org` and ask the operator about every row that is not plainly live.

## 10. Component notes

- temba `LLM_TYPES` model definitions are dicts (`{"max_output_tokens": N, "roles": "TGC"}`); a
  bare integer fails the startup assertion in `temba/ai/types/__init__.py`. The fork's
  `custom_ai` entry in `temba/settings_common.py` has that shape; the rendered `settings.py`
  does not define `LLM_TYPES`.
- mempalace records the embedder that built a palace and refuses a mismatch; a palace with no
  recorded model opens with the configured one (`MEMPALACE_EMBEDDING_MODEL`) and warns. Its test
  suite needs `hypothesis` and `scipy`, which the gateway venv does not carry, and
  `mempalace/__init__.py` strips every `PYTHONPATH` entry from `sys.path`:
  `uv pip install --python <venv python> --target <dir> hypothesis scipy` (then delete the
  `numpy*` it drags into `<dir>`, the venv's own must win), make `<dir>` readable by the service
  user, and run `sudo -u iiab-admin … python -m pytest tests -o "pythonpath=. <dir>"` from the
  worktree. Four permission-gate tests fail under root by design.
