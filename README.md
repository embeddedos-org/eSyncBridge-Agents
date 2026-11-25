# EoS Agent

EoS Agent is one AI platform for the Embedded Operating Systems Research Foundation. It has a single AI core and a set of pluggable connectors to third-party systems, and it reaches people through every place they work:

- **Bots:** Slack and Google Chat (Google Workspace)
- **Platform automations:** Jira and Salesforce
- **API gateway:** REST API for apps, scripts and services
- **MCP server:** for Claude, IDEs and other AI agents

Any connector you add (Jira, Salesforce, GitHub and more) becomes a tool on **every** surface at once.

```
                 ┌────────────── Surfaces ──────────────┐
 Slack ─────────►│ adapters/slack_bot   (Socket Mode)   │
 Google Chat ───►│ adapters/google_chat (webhook)       │
 Jira ──────────►│ adapters/jira_webhook                │──► ai.ask() ──► Gemini
 Salesforce ────►│ adapters/salesforce_webhook          │        │
 Apps / scripts ►│ gateway  /v1/chat, /v1/tools         │        ▼ function calling
 AI agents ─────►│ MCP      /mcp  (or stdio)            │   tools registry
                 └──────────────────────────────────────┘        │
                                                                  ▼
                                         connectors/  jira · salesforce · github · …
```

## Layout

```
eos_agent/
  ai.py                 shared AI core: ask(turns) with automatic tool calling
  config.py             env-based settings (no secrets in code)
  tools.py              connector + tool registry used by every surface
  connectors/           third-party integrations (jira, salesforce, github, http helper)
  adapters/             platform bots and webhooks (slack, google chat, jira, salesforce)
  gateway/              FastAPI API gateway + API-key auth, mounts MCP at /mcp
  mcp_server.py         MCP server (Streamable HTTP via gateway, or stdio)
tests/                  pytest suite (no network needed)
docs/                   architecture and how to add connectors and bots
render.yaml             Render blueprint: gateway (web) + Slack bot (worker)
```

## API gateway

All `/v1/*` routes and `/mcp` need `Authorization: Bearer <key>` or `X-API-Key: <key>`. Keys come from `EOS_API_KEYS`, a comma-separated list, so you can give each integration its own key.

| Method | Path | What it does |
|---|---|---|
| GET | `/healthz` | Health check (public) |
| GET | `/v1/connectors` | Connected systems and whether each one is configured |
| GET | `/v1/tools` | Tools the agent can use right now |
| POST | `/v1/tools/{name}` | Call one tool with a JSON arguments object |
| POST | `/v1/chat` | `{"messages":[{"role":"user","content":"..."}]}` returns `{"reply": "..."}` |
| POST | `/webhooks/google-chat` | Google Chat app endpoint (Google-signed token) |
| POST | `/webhooks/jira` | Jira Automation: summarize, triage or reply, then comment back |
| POST | `/webhooks/salesforce` | Salesforce Flow or Apex callout, returns `{"answer": "..."}` |
| ANY | `/mcp` | MCP server over Streamable HTTP |

```bash
curl -s https://<gateway>/v1/chat -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"What Jira issues are open in EOS?"}]}'
```

## MCP

- **Remote:** connect any MCP client to `https://<gateway>/mcp` with the header `Authorization: Bearer <key>`.
- **Local (stdio):** add this to an MCP client config, for example Claude Desktop:

```json
{ "mcpServers": { "eos-agent": { "command": "python", "args": ["-m", "eos_agent.mcp_server"],
  "env": { "GEMINI_API_KEY": "...", "JIRA_BASE_URL": "...", "JIRA_EMAIL": "...", "JIRA_API_TOKEN": "..." } } } }
```

## Safety defaults

- **Secrets:** set them only as environment variables (in Render: Environment). Never put them in the repo. `.env` is gitignored.
- **Tools are opt-in:** a connector's tools appear only when that connector's credentials are set.
- **Write tools** (create issue, add comment) stay off until `ALLOW_WRITE_TOOLS=true`.
- **Salesforce:** only read-only SOQL `SELECT` queries are allowed.
- **GitHub:** access is limited to `GITHUB_ORG` (default: `embeddedos-org`).
- **Webhooks:** Jira and Salesforce webhooks check a shared secret header, and Google Chat requests must carry a Google-signed token.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # fill in what you use
set -a && . ./.env && set +a

pytest -q                                            # tests (no network)
uvicorn eos_agent.gateway.app:app --reload           # gateway + MCP on :8000
python -m eos_agent.adapters.slack_bot               # Slack bot
```

## Deploy (Render)

1. In Render, click **New** → **Blueprint** and pick this repo.
2. Fill in the secrets it asks for. Leave a connector's values blank to keep that connector off.
3. You get two services: **eos-agent-gateway** (web, which includes the MCP server and webhooks) and **eos-agent-slack** (worker).

## Extend it

- Add a third-party connector: see [docs/CONNECTORS.md](docs/CONNECTORS.md).
- Add a new bot or platform: see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#adding-a-surface).
