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
