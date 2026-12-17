# eSyncBridge-Agents

**Open-source, self-hosted chat interoperability with AI agents.** Keep conversations in sync across **Slack,
Microsoft Teams, Google Chat, Webex, Zoom Team Chat (experimental), Outlook mail and Gmail**, run **multiple AI
agents** (HR, support, engineering, …) that answer in those places, and plug in **external MCP servers**: their
tools become available to your agents, your REST API and this service's own MCP endpoint.

[![CI](https://github.com/embeddedos-org/eSyncBridge-Agents/actions/workflows/ci.yml/badge.svg)](https://github.com/embeddedos-org/eSyncBridge-Agents/actions/workflows/ci.yml)
[![License: Apache-2.0 OR MIT](https://img.shields.io/badge/license-Apache--2.0%20OR%20MIT-blue)](#license)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Self-hosted](https://img.shields.io/badge/hosting-self--hosted-green)
![Cost](https://img.shields.io/badge/license%20cost-%240-brightgreen)

> Many organizations end up on two or three chat platforms at once (after a merger, with partners, or because
> different teams chose different tools). Hosted bridge services exist; eSyncBridge-Agents is an open-source
> option you run on your own infrastructure, with your own platform apps, so bridged messages do not pass through
> a third-party bridge service.

Formerly `eos-agents`; the old GitHub URL redirects here.

> **Status: beta, not yet released.** Version `0.1.0` is defined in `pyproject.toml` but no release or tag has been
> published yet (see [CHANGELOG.md](CHANGELOG.md)). CI runs ruff, mypy and pytest on Python 3.11–3.13 with a 90%
> coverage gate, PostgreSQL integration tests, `pip-audit` and a Docker build-and-run smoke test
> ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)). The `tests/` directory holds about 500 test functions
> across 26 files, using mocked platforms. Connectors have not all been validated against live traffic yet, and
> the Zoom connector is experimental; please report what you find.

## New: free GitHub Action (no server needed)

The first release of [Architecture V2](docs/ARCHITECTURE_V2.md) is **eSyncBridge Repository Sync**, a GitHub
Action. It runs in your own account, using the workflow's read-only token.

- **What it reports:** issues and bugs, pull requests, contributors, CI results and releases.
- **Dry-run sync plans:** it can show what a sync of selected issues to Jira, GitLab or another tracker would do.
- **Free timesheets:** people log time with `/spend 1h30m` comments on issues and PRs. The action writes `timesheet.csv` with per-person totals, so no paid timesheet tool is needed.
- **What it never does:** write anything, contact an eSyncBridge server, or need a database.

```yaml
permissions: { contents: read, issues: read, pull-requests: read, actions: read }
steps:
  - uses: embeddedos-org/eSyncBridge-Agents@v0.1.0
```

The same logic is available locally as the `esyncbridge` CLI. Details are in
[docs/github-action.md](docs/github-action.md), with starter workflows in [examples/github-action/](examples/github-action/).

**Free timesheet for the whole organization (Google Workspace):** see
[google-workspace/timesheet/](google-workspace/timesheet/). It provides weekly time entry, manager approvals, roles,
a tamper-evident audit log and payroll CSV export. It runs as an Apps Script web app on a Google Sheet under your
existing Workspace licences, with no per-user limit and no server.

**Free timesheet for the whole organization (Microsoft 365):** see
[microsoft-365/timesheet/](microsoft-365/timesheet/). It is built from SharePoint lists with item-level security,
plus a Power Automate approval flow on standard connectors, so no premium licence is needed. A script creates the
lists, columns, views, groups and permissions.

> **Status: alpha, not yet released.** The `uses:` line above works once the `v0.1.0` tag is published; the
> GitHub Marketplace listing follows when a maintainer ticks "Publish to Marketplace" on that release.

---

## Contents

- [New: free GitHub Action](#new-free-github-action-no-server-needed)
- [What you get](#what-you-get)
- [Platform support matrix](#platform-support-matrix)
- [Choosing a bridge](#choosing-a-bridge)
- [Where it fits in EoS](#where-it-fits-in-eos)
- [Agents and MCP servers](#agents-and-mcp-servers)
- [AI providers: Gemini, Claude, ChatGPT, local models](#ai-providers-gemini-claude-chatgpt-local-models)
- [Nodes: control coding agents on your machines from chat](#nodes-control-coding-agents-on-your-machines-from-chat)
- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [HTTP API](#http-api)
- [MCP](#mcp)
- [Deploy](#deploy)
- [Security defaults](#security-defaults)
- [Roadmap](#roadmap)
- [Repository layout](#repository-layout)
- [Documentation](#documentation)
- [Contributing](#contributing)
- [License](#license)

## What you get

| Part | Package | What it does |
|---|---|---|
| **SyncBridge** | `syncbridge/` | Two-way message sync between mapped channels. Signature-verified webhooks, dedup and loop prevention, thread mapping where the platform allows it, retries, delivery and audit logs. **Message bodies are not stored** (except a failed delivery waiting in the retry queue, deleted on delivery or after 24 h; this can be switched off). |
| **Agents** | `esyncbridge_agents/` | **Multiple named agents**, each with its own prompt, tool allow-list and **AI provider** (Gemini, Claude, ChatGPT or a local OpenAI-compatible model). Tools come from built-in connectors (Jira, Salesforce, GitHub) and from **external MCP servers**. Exposed as Slack and Google Chat bots, a REST gateway and an MCP server; answer `!ask` / `!<agent>` inside bridged channels. **Nodes** let allowed users send prompts from chat to Claude Code, Codex CLI or Gemini CLI on your own machines. |
| **Audit ingest** | `services/audit_ingest/` | Optional Google Workspace audit-log poller (Admin SDK Reports API to BigQuery). |

The gateway, agents and SyncBridge run as **one container** (`Dockerfile`); the audit-log poller is a separate,
optional job with its own `Dockerfile` and deploy script. Every platform, connector and feature is **off until you
configure it**.

## Platform support matrix

What the code in this repository does today (v0.1). ✅ supported · ⚠️ partial or with a platform limit · ❌ not yet.

| | Slack | Teams | Google Chat | Webex | Zoom Team Chat | Outlook mail | Gmail |
|---|---|---|---|---|---|---|---|
| Receive | ✅ Events API | ✅ Graph change notifications | ⚠️ only messages that @mention the app ¹ | ⚠️ only messages that @mention the bot ¹ | ⚠️ experimental ² | ✅ new mail (sender + subject ⁴) | ✅ new INBOX mail via Pub/Sub push (sender + subject ⁴) |
| Send | ✅ | ✅ via a Workflows webhook | ✅ | ✅ | ⚠️ experimental ² | ✅ Graph sendMail to allow-listed recipients ⁵ | ✅ Gmail API send to allow-listed recipients ⁵ |
| Thread / reply mapping | ✅ both ways | ⚠️ Teams replies → others; not into Teams ³ | ✅ | ✅ | ⚠️ experimental ² | ❌ (email replies not bridged back) | ❌ (email replies not bridged back) |
| Edits, deletes, reactions | ❌ | ❌ | ❌ | ❌ | ❌ | n/a | n/a |
| Files / attachments | ❌ (a note is added) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| AI agents in channel (`!ask`, `!<agent>`) | ✅ | ✅ | ✅ | ✅ | ⚠️ ² | n/a | n/a |
| Inbound authenticity check | HMAC + timestamp | `clientState` | Google-signed token, exact signer | HMAC | HMAC + timestamp | `clientState` | Google-signed Pub/Sub token, exact signer |

¹ A platform rule for HTTP Chat apps and Webex bots in group spaces. ² Signatures follow Zoom's documented scheme,
but the message-field mapping has not been tested against live Zoom events. ³ Teams Workflows webhooks return no
message id; Bot Framework outbound is on the roadmap. ⁴ Message previews are opt-in (`OUTLOOK_INCLUDE_PREVIEW`,
`GMAIL_INCLUDE_PREVIEW`); full bodies are never bridged. ⁵ Chat → email only goes to an explicit per-mailbox
recipient allow-list, and every outgoing email carries `X-SyncBridge: 1` so mail SyncBridge sent is never bridged
again. That makes Outlook ↔ Gmail ↔ chat bridges loop-free. Full setup and limits: **[docs/SYNCBRIDGE.md](docs/SYNCBRIDGE.md)**.

## Choosing a bridge

Hosted commercial bridges and building your own integration are the usual alternatives. A comparison with named
products, with sources and how each point was checked, is in **[docs/COMPARISON.md](docs/COMPARISON.md)**; vendor
products change often, so check each vendor's own site before you decide.

- **eSyncBridge-Agents:** you want no license fee, full control of the data path, source you can audit and
  change, and AI agents in the same service. You are fine running a small service yourself. There is no vendor
  support, SLA or compliance paperwork; your own controls apply.
- **A commercial bridge:** you need edits/files/reactions sync today (not supported here yet), vendor support,
  an SLA, or compliance documents, and you have the budget.
- **Build it yourself:** you need one narrow flow. Starting from this repo may be faster than starting from
  scratch, because webhook verification, dedup, loop prevention and thread mapping are already implemented and
  tested.

## Where it fits in EoS

In the EmbeddedOS (EoS) project, eSyncBridge-Agents is an optional enterprise integration; the EoS unified design
document proposes placing it in the domain and products tier. It acts as a connector worker for chat,
notification, CRM and agent/MCP integrations, runs outside the core OS and off its critical path, and holds only
the external credentials and allow-listed channels and tools you configure. It has no access to device controls.

## Agents and MCP servers

One service, many channels, many agents, many MCP servers:

```
  channels                     agents (AGENTS_JSON)                 tools
  Slack · Teams · Google ──►   default   (all tools)         ──►    built-in: Jira · Salesforce · GitHub
  Chat · Webex · Zoom          hr        (no tools)                 MCP server "linear":  linear__*
  REST /v1/chat {"agent"}      support   (zendesk__*)               MCP server "files":   files__*
  MCP ask_agent(agent=…)       eng       (github_*, linear__*)      … any number of MCP servers (MCP_SERVERS)
```

**Define agents** with `AGENTS_JSON` (or `AGENTS_FILE`). Each has a name, prompt, tool allow-list (glob
patterns) and, optionally, the bridged channels where it may answer:

```json
[
  {"name": "hr", "description": "HR policies", "system_prompt": "You are the HR assistant for Example Corp.",
   "tools": [], "channels": ["slack:C0HR"]},
  {"name": "eng", "description": "Engineering", "tools": ["github_*", "jira_*", "linear__*"]}
]
```

**Add MCP servers** with `MCP_SERVERS` (or `MCP_SERVERS_FILE`). Remote servers use Streamable HTTP; local ones
run over stdio. Header values come from env vars, never inline:

```json
[
  {"name": "linear", "url": "https://mcp.example.com/mcp", "headers_env": {"Authorization": "LINEAR_MCP_AUTH"},
   "tools": ["list_*", "get_*"]},
  {"name": "files", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/srv/docs"]}
]
```

Each discovered tool is registered as `<server>__<tool>`. That makes it usable by any agent whose allow-list
matches, listed at `/v1/tools`, and **re-exported through this service's own `/mcp`**, so one MCP endpoint
aggregates all your servers. Tools are treated as *write* tools (hidden until `ALLOW_WRITE_TOOLS=true`) unless the
server marks them read-only or you set `"read_only": true`.

**Use an agent from anywhere:**

| Surface | How |
|---|---|
| Bridged channel | `!ask <question>` (default agent) or `!hr <question>` (named agent) |
| REST | `POST /v1/chat {"agent": "hr", "messages": [...]}` · list: `GET /v1/agents` · MCP servers: `GET /v1/mcp-servers` |
| MCP | `ask_agent(question, agent="hr")` · `list_agents()` · every connector and MCP-server tool |
| Slack / Google Chat bots | the default agent |

Give apps and teams **scoped keys** (`AGENT_SCOPED_KEYS`) instead of full keys. A key tied to `["hr"]` sees only
the HR agent and its tools, and cannot change its system prompt or use admin routes.

## AI providers: Gemini, Claude, ChatGPT, local models

Each agent picks its provider and model; `AI_PROVIDER` sets the default.

```json
[
  {"name": "support", "provider": "claude",  "model": "claude-opus-5-5", "tools": ["zendesk__*"]},
  {"name": "eng",     "provider": "chatgpt", "tools": ["github_*"]},
  {"name": "triage",  "provider": "gemini"},
  {"name": "private", "provider": "ollama",  "tools": []}
]
```

| Provider | `provider` (aliases) | SDK | Settings |
|---|---|---|---|
| Google Gemini | `gemini` (`google`) | `google-genai` | `GEMINI_API_KEY`, `GEMINI_MODEL` |
| Anthropic Claude | `anthropic` (`claude`) | official `anthropic` | `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` (default `claude-opus-5-5`) |
| OpenAI ChatGPT models | `openai` (`chatgpt`) | official `openai` | `OPENAI_API_KEY`, `OPENAI_MODEL` |
| Any OpenAI-compatible server (Ollama, LM Studio, vLLM) | `openai_compatible` (`ollama`) | official `openai` | `OPENAI_COMPAT_BASE_URL`, `OPENAI_COMPAT_MODEL`; **$0** when self-hosted |

All providers share the same tool loop: an agent's tool allow-list and the `MAX_TOOL_CALLS` budget apply whatever
the model. For Claude, **server-side fallbacks are on by default**: if Claude's safety classifiers decline a request,
the API re-runs it on Anthropic's recommended fallback model. Set `ANTHROPIC_FALLBACKS=false` to turn this off.

Google Antigravity is an IDE with no documented headless API, so it is not a provider. Use the `gemini` provider
(API) or the Gemini CLI on a node.

## Nodes: control coding agents on your machines from chat

A **node** is a machine you own (a laptop, build box or VM) that runs `esyncbridge-node`. The gateway and allowed
chat users can send it prompts for **Claude Code** (`claude -p`), **Codex CLI** (`codex exec`), **Gemini CLI**
(`gemini -p`) or your own command. Control works like Tailscale:

| Tailscale idea | Here |
|---|---|
| Pre-auth keys | A node joins with a key from `NODE_AUTH_KEYS` and gets its own token (stored hashed) |
| Device approval | New nodes wait for an admin (`POST /v1/nodes/{name}/approve`), unless `NODE_AUTO_APPROVE=true` |
| Admin console | `GET /v1/nodes` (online / last seen / queued), approve, revoke (cancels open tasks), delete |
| ACLs | Chat: `NODE_ACL` per node (channels or users). API: scoped keys list their `"nodes"` |
| No inbound ports | Nodes long-poll the gateway over HTTPS, so they work behind NAT without a VPN |

```text
Slack #eng:  !node build-box claude why does the nightly build fail? check the last CI log
Bot:         Queued on build-box (claude), task 3f2a9c1e. I'll post the result here.
Bot:         Task 3f2a9c1e on build-box (claude) done:
             The nightly job fails because ...
```

On the node:

```bash
pip install "git+https://github.com/embeddedos-org/eSyncBridge-Agents"
NODE_GATEWAY_URL=https://agents.example.com NODE_PREAUTH_KEY=<key> NODE_RUNNERS=claude,codex esyncbridge-node
```

Prompts are passed as one argument with no shell. Runners never see the node's credentials, and the built-in
runners add no permission-bypass flags. Setup, the API, and running it over Tailscale: **[docs/NODES.md](docs/NODES.md)**.

## How it works

```
             Platforms                         eSyncBridge-Agents (one service)
 Slack ───────────┐                ┌──────────────────────────────────────────────────────┐
 Microsoft Teams ─┤   webhooks     │ /sync  SyncBridge                                    │
 Google Chat ─────┤ ─────────────► │   verify ─► normalize ─► dedup/loop-guard ─► route   │──► deliver to the other
 Zoom Team Chat ──┤   (signed)     │   bridges · message-id links · delivery + audit log  │    mapped channels
 Webex ───────────┤                │        │ "!ask ..." in allow-listed channels          │
 Outlook · Gmail ─┘                │        ▼                                             │
                                   │ AI core  ai.ask() ─► Gemini/Claude/OpenAI + tools    │
 Slack bot / Google Chat bot ────► │   connectors: Jira · Salesforce · GitHub · …         │
 Apps & scripts ─────────────────► │ /v1/chat, /v1/tools   (API gateway)                  │
 Claude, IDEs, other agents ─────► │ /mcp                  (MCP server)                   │
                                   └──────────────────────────────────────────────────────┘
```

One message, end to end:

1. A platform calls `POST /sync/webhooks/<platform>`. The request is **verified** (signature, token or `clientState`) or rejected with 401.
2. SyncBridge acknowledges immediately, then continues in the background.
3. The event is **normalized** into one `CanonicalMessage` format (fetched from the platform API when the webhook only carries an id).
4. **Dedup / loop guard:** an id already seen (a platform retry, or an echo of a copy SyncBridge posted) is dropped.
5. **Route** to every other endpoint of each enabled bridge, **map the thread**, **escape** mentions, **send** (3 attempts with backoff; still failing → the **retry queue** tries again later, for up to 24 h).
6. **Link** the new copy's id to the original and **log** the delivery: metadata only, never the text.

Design, flows and the zero-cost hosting plan: **[docs/DESIGN.md](docs/DESIGN.md)**.

## Quick start

```bash
git clone https://github.com/embeddedos-org/eSyncBridge-Agents && cd eSyncBridge-Agents
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # fill in only the platforms you use
set -a && . ./.env && set +a

pytest -q                                                   # tests, no network needed
ruff check . && mypy                                        # lint (incl. security rules) + type check, as CI runs
pytest -q --cov=esyncbridge_agents --cov=syncbridge --cov-fail-under=90   # CI's coverage gate
uvicorn esyncbridge_agents.gateway.app:app --reload         # gateway + MCP (+ /sync if SYNCBRIDGE_ENABLED=true)
python -m esyncbridge_agents.adapters.slack_bot             # optional: Slack assistant bot (Socket Mode)
```

Map channels into a bridge (admin key from `SYNCBRIDGE_API_KEYS`):

```bash
SYNC_KEY="<one of your SYNCBRIDGE_API_KEYS>"
curl -s -X POST https://<host>/sync/v1/bridges -H "Authorization: Bearer $SYNC_KEY" -H "Content-Type: application/json" \
  -d '{"name":"engineering","endpoints":[
        {"platform":"slack","channel_id":"C0123ABCD"},
        {"platform":"teams","channel_id":"<team-id>/<channel-id>"},
        {"platform":"google_chat","channel_id":"spaces/AAAA..."}]}'
```

Or declare bridges as config, which survives restarts on hosts without a disk:

```bash
SYNCBRIDGE_BRIDGES_JSON='[{"name":"engineering","endpoints":[{"platform":"slack","channel_id":"C0123ABCD"},{"platform":"webex","channel_id":"Y2lz..."}]}]'
```

Per-platform app setup (scopes, webhook URLs, subscriptions): **[docs/SYNCBRIDGE.md](docs/SYNCBRIDGE.md)**.
Every environment variable: **[docs/CONFIGURATION.md](docs/CONFIGURATION.md)**.

To let agents answer inside bridged channels, set `AGENTS_ENABLED=true` and list the channels in
`AGENT_ALLOWED_CHANNELS` (e.g. `slack:C0123ABCD,teams:<team-id>/<channel-id>`); see the
[configuration reference](docs/CONFIGURATION.md#agents-inside-bridged-channels).

## HTTP API

| Method | Path | Auth | What it does |
|---|---|---|---|
| GET | `/healthz`, `/sync/healthz` | public | Health checks (gateway, SyncBridge) |
| GET | `/metrics` | `METRICS_TOKEN` if set | Prometheus metrics; returns 404 unless `METRICS_ENABLED=true` |
| GET | `/v1/connectors`, `/v1/mcp-servers` | `AGENT_API_KEYS` | Agent connectors; external MCP servers and their tools |
| GET | `/v1/tools`, `/v1/agents` | full or scoped key | Tools and agents (a scoped key sees only its own) |
| POST | `/v1/tools/{name}` | full or scoped key | Call one tool |
| POST | `/v1/chat` | full or scoped key | Ask an agent (`"agent"` field; default `default`) |
| GET / POST | `/v1/nodes`, `/v1/nodes/{name}/tasks`, `/v1/nodes/tasks/{id}` | full or scoped key | List nodes, send a prompt to a node, read the result |
| POST / DELETE | `/v1/nodes/{name}/approve`, `/revoke`, `/v1/nodes/{name}` | `AGENT_API_KEYS` | Node admin |
| POST / GET | `/v1/node/register`, `/v1/node/poll`, `/v1/node/tasks/{id}/result` | pre-auth key / node token | Used by `esyncbridge-node` |
| ANY | `/mcp` | `AGENT_API_KEYS` | MCP server (Streamable HTTP) |
| POST | `/webhooks/google-chat`, `/webhooks/jira`, `/webhooks/salesforce` | platform-signed / shared secret | Agent bots and automations |
| POST | `/sync/webhooks/{slack,teams,google_chat,zoom,webex,outlook,gmail}` | platform signature / token | SyncBridge inbound events |
| GET/POST/PATCH/DELETE | `/sync/v1/bridges[/{id}]` | `SYNCBRIDGE_API_KEYS` | Manage channel mappings |
| GET | `/sync/v1/connectors`, `/sync/v1/activity`, `/sync/v1/audit`, `/sync/v1/retry-queue` | `SYNCBRIDGE_API_KEYS` | Status, delivery log (metadata only), audit log, queued retries |

## MCP

- **Remote:** connect any MCP client to `https://<host>/mcp` with `Authorization: Bearer <key>`.
- **Local (stdio):**

```json
{ "mcpServers": { "esyncbridge-agents": { "command": "python", "args": ["-m", "esyncbridge_agents.mcp_server"],
  "env": { "GEMINI_API_KEY": "...", "JIRA_BASE_URL": "...", "JIRA_EMAIL": "...", "JIRA_API_TOKEN": "..." } } } }
```

MCP tools exposed: `ask_agent(question, agent)`, `list_agents()`, every configured connector tool, and every tool
discovered on your external MCP servers (`<server>__<tool>`). `ask_eos_agent` remains as a deprecated alias.

## Deploy

| Option | Cost | Notes |
|---|---|---|
| Your own server, VM or home lab + Docker | $0 extra | `docker build -t esyncbridge-agents .`, mount a volume at `/data`, put HTTPS in front (Caddy, nginx, or a Cloudflare Tunnel). Recommended. |
| A cloud provider's always-free VM | $0 within free limits | Free-tier terms change; check them yourself. |
| Render (free web service) | $0 | Sleeps when idle; no disk, so use `SYNCBRIDGE_BRIDGES_JSON`. No free background worker for the Socket Mode bot. |
| Render (`render.yaml`, `starter` plan) | paid | Always on. New → Blueprint → pick this repo or your fork. |
| Several instances behind a load balancer | your infra | Set `DATABASE_URL=postgresql://...` on every instance (the image includes the driver; with pip use `esyncbridge-agents[postgres]`). Migrations run automatically and once. |

Once a release is published, use the prebuilt image `ghcr.io/embeddedos-org/esyncbridge-agents:<version>` (amd64 and
arm64, with SBOM and provenance) or `pip install esyncbridge-agents`.

Production checklist:

- HTTPS in front, and `FORWARDED_ALLOW_IPS` set to your proxy so per-IP rate limits see real clients.
- Persistent storage: a volume at `/data` for SQLite (one instance), or PostgreSQL via `DATABASE_URL` (several
  instances). Back it up.
- `METRICS_ENABLED=true` plus `METRICS_TOKEN`, and scrape `/metrics` with Prometheus; alert on
  `syncbridge_deliveries_total{status="failed"}` and `http_requests_total{status=~"5.."}`.
- Tune `RATE_LIMIT_PER_MINUTE` to your AI budget. All settings: [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## Security defaults

- Secrets only in environment variables (`.env` is gitignored). Every connector and feature is off until configured.
- Per-key rate limits on every route (strictest where the AI model is called), `429` with `Retry-After`.
- Every webhook is verified; Google tokens must come from the **exact** expected signer, not just any `*.gserviceaccount.com` account.
- Message bodies are not written to disk, except a failed delivery waiting in the retry queue (deleted on delivery or after `SYNCBRIDGE_RETRY_HOURS`; `SYNCBRIDGE_RETRY_QUEUE=false` disables it). Logs hold ids and statuses and are purged after `SYNCBRIDGE_RETENTION_DAYS`.
- Bridged text is escaped so it cannot trigger `@channel` / `@all` on the destination.
- Outlook and Gmail bridge sender + subject only unless you opt in to previews; chat → email only reaches
  allow-listed recipients, and SyncBridge's own emails are tagged so they are never re-bridged.
- Agents are off by default in bridged channels, allow-listed per channel, treat chat text as untrusted data, and
  run without tools unless you enable them; write tools need `ALLOW_WRITE_TOOLS=true`.
- Each agent can only call the tools its allow-list matches; calls to other tools are refused, not executed.
- External MCP servers: https only (http only for localhost), header secrets from env vars, optional tool
  allow-list, results size-capped. Their output is treated as untrusted input to the model.
- Legacy env names from `eos-agents` (`EOS_API_KEYS`, `EOS_AGENT_URL`, `EOS_AGENT_API_KEY`) and the
  `X-EoS-Webhook-Secret` header still work.

Threat model and operator checklist: **[SECURITY.md](SECURITY.md)**. Report vulnerabilities privately through
GitHub's "Report a vulnerability".

## Roadmap

| Next | Status |
|---|---|
| Ready-made app manifests per platform; Graph subscription auto-renewal; Teams Bot Framework outbound | planned |
| Admin dashboard with Google / Microsoft sign-in (OIDC) and group-based roles | planned |
| Directory sync and cross-platform identity mapping | planned |
| Edits, deletions, reactions and attachments | planned |
| Human approval step for write actions | planned |
| GitHub Action V0.2: review decisions, per-PR checks, contributor history (read-only) | planned |
| Customer-owned GitHub App, GitLab/Jira mappings, controlled write sync (Architecture V2, V0.3) | planned |
| Google Workspace add-on and SharePoint UI (Architecture V2, V0.4) | planned |
| GitHub Action V0.1: read-only inventory and dry-run sync plans, no server | done (unpublished) |
| PostgreSQL backend for several instances, versioned schema migrations | done |
| Per-key rate limiting, Prometheus metrics, `Retry-After` handling | done |
| Durable node results in chat (survive restarts, any instance posts them) | done |
| Local-model backend (any OpenAI-compatible server) | done |
| Nodes: chat-controlled Claude Code / Codex / Gemini CLI on your machines | done |

Details: [docs/DESIGN.md](docs/DESIGN.md#6-roadmap). Contributions are welcome.

## Repository layout

```text
esyncbridge_agents/   agent core: gateway (FastAPI), agents, AI providers, tool registry, connectors
                      (Jira, Salesforce, GitHub), adapters (Slack bot, Google Chat bot, Jira/Salesforce
                      webhooks), MCP server and client, nodes, rate limiting, metrics
esyncbridge_core/     standard-library-only inventory, dry-run sync planner and `esyncbridge` CLI (Architecture V2)
action.yml            the GitHub Action (published from this repository; entry point esyncbridge_core/github_action.py)
examples/github-action/  starter workflows and an example sync mapping for the Action
google-workspace/timesheet/  free organization timesheet for Google Workspace (Apps Script + Sheets), with Node tests
microsoft-365/timesheet/  free organization timesheet for Microsoft 365 (SharePoint lists + Power Automate), provisioning script and tests
catalog/              connector manifests and their JSON Schema
syncbridge/           message sync: engine, store (SQLite or PostgreSQL), migrations, platform connectors
                      (Slack, Teams, Google Chat, Webex, Zoom, Outlook, Gmail)
services/audit_ingest/  optional Google Workspace audit-log poller (separate job)
scripts/live_smoke.py opt-in checks against real AI providers, a deployed gateway and MCP servers
tests/                pytest suite (mocked platforms; PostgreSQL tests run when TEST_DATABASE_URL is set)
docs/                 design, architecture, configuration and setup guides
Dockerfile, render.yaml, .env.example   container image, Render blueprint, sample configuration
```

## Documentation

| Document | What it covers |
|---|---|
| [docs/ARCHITECTURE_V2.md](docs/ARCHITECTURE_V2.md) | Architecture V2: marketplace-native, customer-owned, no publisher cloud |
| [docs/github-action.md](docs/github-action.md) | The GitHub Action and `esyncbridge` CLI: formats, security, cost, releasing |
| [docs/github-app-setup.md](docs/github-app-setup.md) | Using your own private GitHub App for multi-repository reports |
| [docs/SYNCBRIDGE.md](docs/SYNCBRIDGE.md) | Per-platform app setup, webhook URLs, subscriptions and limits |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Every environment variable |
| [docs/NODES.md](docs/NODES.md) | Nodes: setup, API, running over Tailscale |
| [docs/DESIGN.md](docs/DESIGN.md) | Product design, flows, data model, hosting, roadmap |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Layers, request flows, adding a surface, scaling |
| [docs/CONNECTORS.md](docs/CONNECTORS.md) | How to add an agent connector |
| [docs/COMPARISON.md](docs/COMPARISON.md) | Comparison with other chat-bridging options, with sources |
| [docs/audit-ingest-spec.md](docs/audit-ingest-spec.md), [services/audit_ingest/README.md](services/audit_ingest/README.md) | Audit-log ingest design and deploy guide |
| [SECURITY.md](SECURITY.md) | Threat model, operator checklist, vulnerability reporting |
| [CHANGELOG.md](CHANGELOG.md) | Release notes |

## Contributing

Contributions are welcome: read [CONTRIBUTING.md](CONTRIBUTING.md) (setup and the checks CI runs) and the
[Code of Conduct](CODE_OF_CONDUCT.md). Changes are recorded in [CHANGELOG.md](CHANGELOG.md). Report security issues
privately as described in [SECURITY.md](SECURITY.md).

## License

Dual-licensed under either of [Apache License 2.0](LICENSE-APACHE) or [MIT License](LICENSE-MIT), at your option.
Unless you explicitly state otherwise, any contribution you submit is dual-licensed the same way, without
additional terms or conditions.

Copyright 2026 Embedded Operating Systems Research Foundation (see [LICENSE-APACHE](LICENSE-APACHE) and
[LICENSE-MIT](LICENSE-MIT)).

Product names (Slack, Microsoft Teams, Google Chat, Webex, Zoom, Outlook, Gmail, Jira, Salesforce, GitHub, and the
products named in [docs/COMPARISON.md](docs/COMPARISON.md)) are trademarks of their respective owners and are used
here only to describe interoperability and comparisons.
