# eSyncBridge-Agents

Open-source workplace interoperability: **keep conversations in sync across Slack, Microsoft Teams, Google Chat,
Zoom Team Chat, Webex and Outlook**, and give your organization **AI agents** that work in every one of those places.
Free to use, self-hostable, dual-licensed **Apache-2.0 OR MIT**.

Anyone can use it: fork or clone, set the env vars for the platforms you use, and run it. Nothing in the code is
tied to a specific organization. (Formerly `eos-agents`; the old GitHub URL redirects here.)

```
             Platforms                         eSyncBridge-Agents (one service)
 Slack ───────────┐                ┌──────────────────────────────────────────────────────┐
 Microsoft Teams ─┤   webhooks     │ /sync  SyncBridge                                    │
 Google Chat ─────┤ ─────────────► │   verify ─► normalize ─► dedup/loop-guard ─► route   │──► deliver to the other
 Zoom Team Chat ──┤   (signed)     │   bridges · message-id links · delivery + audit log  │    mapped channels
 Webex ───────────┤                │        │ "!ask ..." in allow-listed channels          │
 Outlook mail ────┘                │        ▼                                             │
                                   │ AI core  ai.ask() ─► Gemini + tools registry         │
 Slack bot / Google Chat bot ────► │   connectors: Jira · Salesforce · GitHub · …         │
 Apps & scripts ─────────────────► │ /v1/chat, /v1/tools   (API gateway)                  │
 Claude, IDEs, other agents ─────► │ /mcp                  (MCP server)                   │
                                   └──────────────────────────────────────────────────────┘
```

| Part | Package | What it does |
|---|---|---|
| **SyncBridge** | `syncbridge/` | Two-way message sync between mapped channels on 6 platforms. Signature-verified webhooks, dedup and loop prevention, thread mapping where the platform allows it, retries, delivery and audit log. No message bodies stored. |
| **Agents** | `esyncbridge_agents/` | One AI core with pluggable connectors (Jira, Salesforce, GitHub, …) exposed as Slack and Google Chat bots, a REST gateway and an MCP server. Also answers `!ask` questions inside bridged channels. |
| Audit ingest | `services/audit_ingest/` | Google Workspace audit-log poller (Reports API to BigQuery). |

Product design, zero-cost hosting plan and roadmap: **[docs/DESIGN.md](docs/DESIGN.md)**.
SyncBridge setup per platform: **[docs/SYNCBRIDGE.md](docs/SYNCBRIDGE.md)**. Security model: **[SECURITY.md](SECURITY.md)**.

## Quick start (local)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # fill in only what you use
set -a && . ./.env && set +a

pytest -q                                                   # tests (no network)
uvicorn esyncbridge_agents.gateway.app:app --reload         # gateway + MCP (+ /sync if SYNCBRIDGE_ENABLED=true)
python -m esyncbridge_agents.adapters.slack_bot             # Slack assistant bot (Socket Mode)
```

Create a bridge (SyncBridge admin key from `SYNCBRIDGE_API_KEYS`):

```bash
curl -s -X POST https://<host>/sync/v1/bridges -H "Authorization: Bearer $SYNC_KEY" -H "Content-Type: application/json" \
  -d '{"name":"engineering","endpoints":[
        {"platform":"slack","channel_id":"C0123ABCD"},
        {"platform":"teams","channel_id":"<team-id>/<channel-id>"},
        {"platform":"webex","channel_id":"Y2lzY29zcGFyazovL..."}]}'
```

## HTTP surface

| Method | Path | Auth | What it does |
|---|---|---|---|
| GET | `/healthz` | public | Health check |
| GET | `/v1/connectors`, `/v1/tools` | `AGENT_API_KEYS` | Agent connectors and tools |
| POST | `/v1/tools/{name}` | `AGENT_API_KEYS` | Call one tool |
| POST | `/v1/chat` | `AGENT_API_KEYS` | Ask the agent |
| ANY | `/mcp` | `AGENT_API_KEYS` | MCP server (Streamable HTTP) |
| POST | `/webhooks/google-chat`, `/webhooks/jira`, `/webhooks/salesforce` | platform-signed / shared secret | Agent bots and automations |
| POST | `/sync/webhooks/{slack,teams,google_chat,zoom,webex,outlook}` | platform signature / token | SyncBridge inbound events |
| GET/POST/PATCH/DELETE | `/sync/v1/bridges[/{id}]` | `SYNCBRIDGE_API_KEYS` | Manage channel mappings |
| GET | `/sync/v1/connectors`, `/sync/v1/activity`, `/sync/v1/audit` | `SYNCBRIDGE_API_KEYS` | Status, delivery log (metadata only), audit log |

## MCP

- **Remote:** connect any MCP client to `https://<host>/mcp` with `Authorization: Bearer <key>`.
- **Local (stdio):**

```json
{ "mcpServers": { "esyncbridge-agents": { "command": "python", "args": ["-m", "esyncbridge_agents.mcp_server"],
  "env": { "GEMINI_API_KEY": "...", "JIRA_BASE_URL": "...", "JIRA_EMAIL": "...", "JIRA_API_TOKEN": "..." } } } }
```

The assistant is exposed as the MCP tool `ask_agent` (`ask_eos_agent` remains as a deprecated alias).

## Deploy

- **Self-host at $0** (any server, free-tier VM or home lab): `docker build -t esyncbridge-agents .` and run it with
  a volume for `/data` (see the `Dockerfile` header). Put it behind HTTPS (for example Caddy or a Cloudflare Tunnel).
- **Render:** New → Blueprint → pick this repo. The blueprint uses the `starter` plan (paid); see
  [docs/DESIGN.md](docs/DESIGN.md#hosting-at-0) for the free options and their trade-offs.

## Safety defaults

- Secrets only in environment variables; `.env` is gitignored. Every connector and feature is off until configured.
- Agent write tools stay off until `ALLOW_WRITE_TOOLS=true`. Salesforce is read-only SOQL. GitHub access is limited to the
  required `GITHUB_ORG`. Set `ORG_NAME` (and optionally `AGENT_NAME` / `SYSTEM_PROMPT`) to brand the assistant.
- Legacy env names from `eos-agents` (`EOS_API_KEYS`, `EOS_AGENT_URL`, `EOS_AGENT_API_KEY`) and the
  `X-EoS-Webhook-Secret` header still work, so existing deployments keep running.
- SyncBridge verifies every webhook (HMAC signatures, Google-signed tokens with exact issuer, Graph `clientState`),
  stores IDs only (never message bodies), escapes bridged text so it cannot trigger `@channel`/`@all`, and purges
  logs after `SYNCBRIDGE_RETENTION_DAYS`.
- Agents in bridged channels are off by default, allow-listed per channel, and treat chat text as untrusted data.

## License

Dual-licensed under either of [Apache License 2.0](LICENSE-APACHE) or [MIT License](LICENSE-MIT), at your option.
Unless you explicitly state otherwise, any contribution you submit is dual-licensed the same way, without
additional terms or conditions.
