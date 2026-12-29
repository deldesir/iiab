# AI Gateway Role

An IIAB Ansible role for the **AI Gateway** — a stateful conversational AI backend
that sits between RapidPro (messaging) and the LLM provider (native Gemini by default).

- **Port**: `8085`
- **Source**: `https://github.com/deldesir/gateway.git`
- **API**: OpenAI-compatible (`/ai/v1/chat/completions`)
- **Network**: Integrated Nginx reverse proxy at `/ai/v1/`

## Key Variables (`defaults/main.yml`)

| Variable | Default | Description |
|----------|---------|-------------|
| `ai_gateway_install` | `True` | Install the service |
| `ai_gateway_enabled` | `True` | Start and enable service |
| `ai_gateway_dir` | `/opt/iiab/ai-gateway` | Install directory |
| `ai_gateway_repo` | `https://github.com/deldesir/gateway.git` | Source repo |
| `ai_gateway_repo_version` | `feat/b2b-content` | Branch/tag |
| `ai_gateway_port` | `8085` | Listening port |
| `ai_gateway_user` | `{{ iiab_admin_user }}` | Service user |
| `ai_gateway_openai_api_base` | `` | An OpenAI-compatible endpoint, when a box runs its model there and has no native key; empty = no model on this box (the health page says the model is absent; the retail profile stays ok) |
| `ai_gateway_openai_api_key` | `` | That endpoint's key |
| `ai_gateway_llm_model` | `openai/custom_ai` | Primary LLM model alias |
| `ai_gateway_rapidpro_host` | `http://localhost:8080` | RapidPro URL |
| `ai_gateway_rapidpro_token` | `{{ rapidpro_auth_token }}` | RapidPro API token |
| `ai_gateway_admin_phone` | `` | Optional admin phone number |
| `ai_gateway_brief_command` | `` | What root runs when the operator writes "brief me" on WhatsApp; empty = off |
| `ai_gateway_brief_titles` | `[]` | The repositories whose titles may appear in that answer |
| `ai_gateway_postgres_uri` | `` | Optional PostgreSQL URI (SQLite used if empty) |

## Usage

Override in `/etc/iiab/local_vars.yml`:

```yaml
ai_gateway_enabled: True
ai_gateway_llm_model: "openai/custom_ai"
ai_gateway_admin_phone: "+15550100000"   # your number, international format
```

Then run:

```bash
cd /opt/iiab/iiab && ./runrole ai-gateway
```

## Restoring the nightly backup

`second-brain-backup` leaves one folder a night in `/library/backups/second-brain`, and a sealed copy on another machine when
`/etc/iiab/second-brain-offsite.conf` names one. These steps put a night back on an empty Ubuntu 26.04. Last drill: 2026-12-29.

1. Switch the old machine off for good. Two bridges with the same WhatsApp data can unlink the number.

2. Give the new machine access to the private repositories, clone this repository to `/opt/iiab/iiab`, and open the sealed copy.
   `gpg` asks for the passphrase, which has to be kept somewhere else than on the lost machine.

   ```bash
   install -d -m 700 /root/restore
   gpg -d /root/second-brain-DATE.tar.gpg | tar -x -C /root/restore
   ```

3. Put the settings back.

   ```bash
   B=$(echo /root/restore/20*); [ -d "$B" ] || echo "STOP: no snapshot, or more than one, in /root/restore"
   mkdir -p /etc/iiab
   for f in "$B"/etc_iiab_*; do
       name=${f##*/etc_iiab_}
       case $name in
           *.tar.gz) tar -xzf "$f" -C /etc/iiab ;;
           *) cp -a "$f" "/etc/iiab/$name" ;;
       esac
   done
   ```

4. In `/etc/iiab/local_vars.yml`, set `wuzapi_enabled` and `email_bridge_enabled` to `False` for now. Then run
   `./scripts/ansible` and `./iiab-install`.

5. Stop what writes, timers first. They stay enabled, so the restart of step 10 starts them again.

   ```bash
   systemctl stop cron 'ai-gateway-*' 'second-brain-*' 'fleet-*' pipeline-health-check.timer supply-check.timer \
       deps-refresh.timer dependabot-merge.timer
   systemctl stop ai-gateway rivebot 'rapidpro-*' 'organized*' 'social-code*' extenddb siyuan anki uptime-kuma wuzapi \
       email-bridge
   ```

   A service the machine doesn't have prints a line, and that's fine.

6. Put the databases back. Each one is dropped and made again. An owner that no role made yet is created without a password.

   ```bash
   B=$(echo /root/restore/20*); [ -d "$B" ] || echo "STOP: no snapshot, or more than one, in /root/restore"
   for dump in "$B"/*.pgdump "$B"/fleet/*.pgdump; do
       [ -f "$dump" ] || continue
       owner=$(pg_restore --list --create "$dump" | awk '$4 == "DATABASE" {print $NF}')
       sudo -u postgres createuser "$owner" 2>/dev/null
       sudo -u postgres pg_restore --clean --if-exists --create --exit-on-error -d postgres < "$dump" && echo "ok: ${dump##*/}"
   done
   ```

7. Put the files back. What the install made is kept beside each folder as `NAME.before-restore`.

   ```bash
   B=$(echo /root/restore/20*); [ -d "$B" ] || echo "STOP: no snapshot, or more than one, in /root/restore"
   G=/opt/iiab/ai-gateway
   put() {      # put FILE PLACE
       [ -f "$B/$1" ] || return 0
       mkdir -p "$(dirname "$2")"
       rm -f "$2-wal" "$2-shm"      # left by the new, empty database
       cp -p "$B/$1" "$2" && chown --reference="$(dirname "$2")" "$2"
   }
   unpack() {   # unpack ARCHIVE PARENT FOLDER
       [ -f "$B/$1.tar.gz" ] || return 0
       mkdir -p "$2"
       [ ! -e "$2/$3" ] || mv "$2/$3" "$2/$3.before-restore"
       tar -xzf "$B/$1.tar.gz" -C "$2" && echo "ok: $1"
   }

   put talkmaster.db            $G/talkmaster.db
   put checkpoints.sqlite       $G/checkpoints.sqlite
   put knowledge_graph.sqlite3  $G/.mempalace/knowledge_graph.sqlite3
   put jw_library.db            /library/jwlinker/jw_library.db
   put wuzapi-main.db           /opt/iiab/wuzapi/dbdata/main.db
   put wuzapi-users.db          /opt/iiab/wuzapi/dbdata/users.db
   put uptime-kuma.db           /library/uptime-kuma/kuma.db
   for f in "$B"/social-code-*.db; do
       [ -f "$f" ] || continue
       name=$(basename "$f" .db); name=${name#social-code-}
       case $name in registers|emotions) place=$name/$name.db ;; *) place=$name.db ;; esac
       put "${f##*/}" "/opt/iiab/social-code/data/$place"
   done

   put ai-gateway.env                    $G/.env
   put opt_iiab_ai-gateway_.env.local    $G/.env.local
   put talkprep_context.json             $G/state/talkprep_context.json
   for f in "$B"/*.json "$B"/*.jsonl; do
       [ "${f##*/}" = talkprep_context.json ] || put "${f##*/}" "$G/data/${f##*/}"
   done

   unpack mempalace-palace   $G/data palace
   unpack hermes-state       $G/data hermes
   unpack rapidpro-media     /opt/iiab/rapidpro media
   unpack social-code-cards  /opt/iiab/social-code/data cards
   unpack anki-sync          /library anki-sync
   unpack anki-client        /library anki-client
   unpack life               /library life
   [ ! -d "$B/recordings" ] || cp -a "$B/recordings/." /library/recordings/

   for f in fleet.yml fleet.conf; do put "fleet/$f" "/etc/iiab/$f"; done
   unpack fleet/fleet-releases  /etc/iiab fleet-releases
   unpack fleet/fleet-vars      /etc/iiab fleet-vars
   unpack fleet/fleet-state     /var/lib fleet
   put fleet/semaphore-config.json  /etc/semaphore/config.json
   ```

   The folders named in `second-brain-backup.dirs` go back to where that file says, and so does `directory-folder.tar.gz`, in
   `/opt/iiab`.

   ```bash
   tar -xzf "$B/directory-folder.tar.gz" -C /opt/iiab
   sed 's/#.*//; s/[[:space:]]*$//; /^$/d; s#/$##' /etc/iiab/second-brain-backup.dirs | while IFS= read -r path; do
       name=$(echo "${path#/}" | tr '/ ' '__')
       [ -f "$B/extra/$name.tar.gz" ] || { echo "not in this backup: $path"; continue; }
       mkdir -p "$(dirname "$path")"
       tar -xzf "$B/extra/$name.tar.gz" -C "$(dirname "$path")" && echo "ok: $path"
   done
   ```

8. Put the notes back, on the real machine only. A drill leaves this archive closed.

   ```
   mv /library/siyuan /library/siyuan.before-restore
   tar -xzf "$B/siyuan-workspace.tar.gz" -C /library
   ```

9. Start the gateway and look at its answer. `db` must say `ok`. Without internet `llm` says `unreachable` and the whole
   answer `degraded`, and both must say `ok` once the machine is online.

   ```
   systemctl start valkey-server nginx rapidpro-gunicorn rivebot ai-gateway
   curl -s localhost:8086/health
   curl -s localhost:8087/health
   ```

10. Only when the old machine is off for good, set `wuzapi_enabled` and `email_bridge_enabled` back to `True`, run
    `./runrole wuzapi` and `./runrole email-bridge`, and restart the machine. The bridge can read its stored webhook keys
    only with `/etc/iiab/wuzapi_global_encryption_key` of the old machine, which isn't in the backup yet
    ([#633](https://github.com/deldesir/iiab/issues/633) keeps it there).

The site of the fleet's own Frappe bench comes back with `bench --site SITE restore`, from the `.sql.gz` file in `fleet/`.

A drill runs the same steps in a VM that is cut from the network before any data goes in. There wuzapi, courier, mailroom, the
mail services and every timer stay masked, step 8 is left out, and the VM is deleted with its disk at the end.

## Copies on other machines

`second-brain-copies` keeps sealed copies of the assistant's memory, its rules and its saved conversations on other
machines, so that the work goes on there when this server is lost. It does nothing until
`/etc/iiab/second-brain-copies.toml` exists; the top of `files/second-brain-copies` shows that file.

- The memory goes every six hours, a conversation only when it changed. A machine that was off gets its copies within ten
  minutes of coming on, and an upload that was cut goes on where it stopped.
- Every file is sealed with `/etc/iiab/fleet-backup.passphrase` before it leaves, and opens with `gpg -d FILE | tar x`.
- `second-brain-copies --check` names a machine whose newest copy is older than three days. `pipeline-health-check` asks it
  every day.

On such a machine, `sudo ./go-on` in the folder of the copies puts them in place and starts a session. It refuses while
the server still answers. `sudo ./go-on --practice` starts one while the server is alive, in memory only, and leaves nothing.

Once the server is back, `sudo ./go-on --back` seals what was written there in one file, `back-STAMP.tar.gpg`. A session on
the server fetches it, compares and merges, and nothing is overwritten by itself.

## The weekly list of people to visit

On Saturday morning the gateway writes who has had no visit lately to `data/visits/list.txt`, and its email says only that
the list is ready. `visits` shows it, to root and to the gateway's user. The nightly backup and the copies on other
machines leave it out, since the next Saturday writes it again.

## Logs

```bash
journalctl -u ai-gateway -f
```

## Health Check

```bash
curl http://localhost:8085/health
```
