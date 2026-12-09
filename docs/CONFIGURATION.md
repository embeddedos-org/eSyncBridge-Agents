# Configuration reference

Every setting is an environment variable. Secrets only ever live in the environment (`.env` locally, the host's
secret store in production). A feature or connector stays **off** until all of its required variables are set.
Copy [`.env.example`](../.env.example) to start.

## Service and agents

| Variable | Default | Purpose |
|---|---|---|
| `AGENT_API_KEYS` | — | Comma-separated full-access keys for `/v1/*` and `/mcp`. Legacy name `EOS_API_KEYS` is still read. |
| `AGENT_SCOPED_KEYS` | — | JSON `{"<key>": {"agents": ["hr"], "nodes": ["build-box"]}}`. A scoped key can chat only with those agents, list/call only the tools they may use, and use only those nodes. No admin routes, no `/mcp`, no system-prompt override. |
| `AI_PROVIDER` | `gemini` | Default provider for agents without `"provider"`: `gemini`, `anthropic` (alias `claude`), `openai` (alias `chatgpt`), `openai_compatible` (alias `ollama`). |
| `GEMINI_API_KEY` | — | Gemini API key. |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Gemini model. |
| `ANTHROPIC_API_KEY` | — | Claude, via the official `anthropic` SDK. |
| `ANTHROPIC_MODEL` | `claude-opus-5-5` | Claude model. |
| `ANTHROPIC_EFFORT` | — (model default) | Optional `low` / `medium` / `high` / `xhigh` / `max`. |
| `ANTHROPIC_FALLBACKS` | `true` | Server-side fallbacks: if Claude's safety classifiers decline a request, the API re-runs it on Anthropic's recommended fallback model. `false` turns this off. |
| `OPENAI_API_KEY`, `OPENAI_MODEL` (default `gpt-5`), `OPENAI_BASE_URL` | — | ChatGPT models, via the official `openai` SDK. Set `OPENAI_MODEL` to a model your account has. |
| `OPENAI_COMPAT_BASE_URL`, `OPENAI_COMPAT_MODEL`, `OPENAI_COMPAT_API_KEY` | — | Any OpenAI-compatible server, e.g. Ollama at `http://localhost:11434/v1` ($0, self-hosted). The model must support tool calling if the agent uses tools. |
| `ORG_NAME`, `AGENT_NAME` | `your organization`, `eSyncBridge Agent` | Used in the default system prompt. |
| `SYSTEM_PROMPT` | built from the two above | Overrides the default agent's prompt. |
| `ALLOW_WRITE_TOOLS` | `false` | Enables tools that change data (create issue, add comment, MCP write tools). |
| `MAX_TOOL_CALLS` | `5` | Tool calls allowed per answer; extra calls are refused. |
| `AGENTS_JSON` / `AGENTS_FILE` | — | Named agents: JSON list (or path to a JSON file). See README "Agents and MCP servers". |
| `MCP_SERVERS` / `MCP_SERVERS_FILE` | — | External MCP servers: JSON list (or path). Header values come from the env vars named in `headers_env`. |
| `MCP_POOL` | `true` | Reuse one long-lived session per external MCP server. `false` = a fresh session per call. |
| `MCP_REFRESH_SECONDS` | `300` (minimum 30) | How often the gateway re-checks external MCP servers. New tools appear in agents, `/v1/tools` and this service's own `/mcp` without a restart. |
| `MCP_ALLOWED_HOSTS` | Render hostname, else off | Host header allow-list for `/mcp` (DNS-rebinding protection). Set it when using a custom domain. |
| `LOG_LEVEL` | `INFO` | Python log level. |

## Database, rate limits and metrics

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | — (SQLite files) | `postgresql://user:pass@host:5432/db` stores SyncBridge and node data in PostgreSQL instead of the SQLite files, so several gateway instances can share it. Needs `pip install 'esyncbridge-agents[postgres]'` (the Docker image includes the driver). Overrides `SYNCBRIDGE_DB_PATH` / `NODES_DB_PATH`. |
| `DATABASE_POOL_SIZE` | `10` | Max PostgreSQL connections per store (two stores per process). |
| `DATABASE_CONNECT_TIMEOUT` | `30` | Seconds to wait for PostgreSQL at startup. Errors never include the URL or password. |
| `DATABASE_DISABLE_PREPARED_STATEMENTS` | `false` | `true` when connecting through a transaction-pooling proxy such as PgBouncer. |
| `SQLITE_BUSY_TIMEOUT` | `30` | Seconds SQLite waits for another writer's lock. |
| `SYNCBRIDGE_RETRY_LEASE_SECONDS` | `1800` | How long an instance holds a claimed retry-queue row before another instance may take it over. |
| `SYNCBRIDGE_INLINE_RETRY_MAX_SECONDS` | `5` | Longest total wait for immediate retries inside a request. A platform `Retry-After` longer than this sends the delivery to the retry queue instead. |
| `RATE_LIMIT_ENABLED` | `true` | `false` turns off all rate limiting. |
| `RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_BURST` | `60`, `10` | AI routes (`POST /v1/chat`, `POST /v1/tools/{name}`, `POST /v1/nodes/{name}/tasks`, and MCP `tools/call` requests on `POST /mcp`), one shared budget per API key (per client IP without a valid key). `0` = unlimited. |
| `RATE_LIMIT_DEFAULT_PER_MINUTE`, `RATE_LIMIT_DEFAULT_BURST` | `600`, `100` | Every other route, including `/metrics`, other `/mcp` traffic and `/sync/v1/*`. Only `GET`/`HEAD /healthz` is exempt. |
| `RATE_LIMIT_WEBHOOK_PER_MINUTE`, `RATE_LIMIT_WEBHOOK_BURST` | `1200`, `200` | Platform webhooks, per client IP and endpoint (junk sent to one webhook can't starve another). Platforms retry a 429, and repeated events are de-duplicated. |
| `RATE_LIMIT_MAX_BUCKETS` | `10000` | Memory cap per route class. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Uvicorn setting: proxies whose `X-Forwarded-For` is trusted. Set it to your load balancer's address so per-IP limits see real clients (`render.yaml` already trusts Render's proxy). |
| `METRICS_ENABLED` | `false` | Serve Prometheus metrics at `GET /metrics`. |
| `METRICS_TOKEN` | — | If set, `/metrics` requires `Authorization: Bearer <token>`. |

Requests carrying more than one `Authorization` or `X-API-Key` header are refused with 400.

Schema migrations run automatically at startup, under a lock, so instances starting together apply each one once.
Existing SQLite files upgrade in place. A database written by a newer release stops startup with a clear error
instead of being modified. Rate limits are kept per process: with several instances, each enforces its own limit
(put a rate-limiting proxy in front for one global limit).

Metrics: `http_requests_total{method,route,status}`, `http_request_duration_seconds`, `rate_limited_total{route}`,
`ai_requests_total{provider,outcome}`, `syncbridge_deliveries_total{platform,status}`, `esyncbridge_build_info`,
`process_start_time_seconds`, `metrics_series_dropped_total`.

## Agent bots and automations

| Variable | Purpose |
|---|---|
| `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN` | Slack assistant bot (Socket Mode). `HISTORY_LIMIT` (default 20): thread messages sent as context. |
| `GOOGLE_CHAT_AUDIENCE` | Google Chat assistant app audience (project number or endpoint URL). With a URL audience, `GOOGLE_CHAT_TOKEN_EMAIL` is the exact signer email (default `chat@system.gserviceaccount.com`). |
| `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `JIRA_WEBHOOK_SECRET` | Jira connector and `/webhooks/jira`. |
| `SF_INSTANCE_URL`, `SF_CLIENT_ID`, `SF_CLIENT_SECRET`, `SF_API_VERSION` (default `v62.0`), `SALESFORCE_WEBHOOK_SECRET` | Salesforce connector and `/webhooks/salesforce`. |
| `GITHUB_TOKEN`, `GITHUB_ORG` | GitHub connector; both required, and access is limited to `GITHUB_ORG`. |

Webhook callers send the shared secret in `X-Webhook-Secret` (legacy `X-EoS-Webhook-Secret` also accepted).

## SyncBridge (message sync at `/sync`)

| Variable | Default | Purpose |
|---|---|---|
| `SYNCBRIDGE_ENABLED` | `false` | Mount SyncBridge at `/sync`. |
| `SYNCBRIDGE_API_KEYS` | — | Admin keys for `/sync/v1/*`. |
| `SYNCBRIDGE_DB_PATH` | `syncbridge.db` (`/data/syncbridge.db` in Docker) | SQLite file (ignored when `DATABASE_URL` is set). |
| `SYNCBRIDGE_BRIDGES_JSON` | — | Bridges as config, created at startup if missing. |
| `SYNCBRIDGE_RETENTION_DAYS` | `30` (minimum 1) | Age at which ids, delivery log and audit rows are purged (hourly). |
| `SYNCBRIDGE_RETRY_QUEUE` | `true` | Keep deliveries that still fail after the immediate retries, and retry them with exponential backoff (1 min doubling, up to 1 h). The queued copy holds the message text until it is delivered or expires. `false` = never store text. |
| `SYNCBRIDGE_RETRY_HOURS` | `24` | How long a queued delivery is retried before it expires. |
| `SYNCBRIDGE_MAX_TEXT_CHARS` | `4000` | Max characters per bridged message. |
| `SYNCBRIDGE_EMAIL_TAG` | `1` | Value of the `X-SyncBridge` loop-guard header. Set a private random string so outsiders can't suppress their own mail. |
| `EMAIL_SUBJECT_PREFIX` | `[SyncBridge]` | Subject prefix for chat → email. |

Platform connectors (details and app setup in [SYNCBRIDGE.md](SYNCBRIDGE.md)):

| Platform | Variables |
|---|---|
| Slack | `SYNC_SLACK_SIGNING_SECRET`, `SYNC_SLACK_BOT_TOKEN` |
| Teams | `MS_TENANT_ID`, `MS_CLIENT_ID`, `MS_CLIENT_SECRET`, `TEAMS_CLIENT_STATE`, `TEAMS_OUTBOUND_WEBHOOKS` |
| Outlook mail | `MS_*`, `OUTLOOK_CLIENT_STATE`, `OUTLOOK_INCLUDE_PREVIEW`, `OUTLOOK_OUTBOUND_RECIPIENTS` |
| Gmail | `GMAIL_PUSH_AUDIENCE`, `GMAIL_PUSH_SA_EMAIL`, `GMAIL_SERVICE_ACCOUNT_JSON` or `GMAIL_OAUTH_CLIENT_ID` + `GMAIL_OAUTH_CLIENT_SECRET` + `GMAIL_OAUTH_REFRESH_TOKEN`, `GMAIL_INCLUDE_PREVIEW`, `GMAIL_MAX_AGE_MINUTES`, `GMAIL_OUTBOUND_RECIPIENTS` |
| Google Chat | `SYNC_GOOGLE_CHAT_AUDIENCE`, `SYNC_GOOGLE_CHAT_SERVICE_ACCOUNT_JSON`, `SYNC_GOOGLE_CHAT_TOKEN_EMAIL` |
| Webex | `WEBEX_BOT_TOKEN`, `WEBEX_WEBHOOK_SECRET`, `WEBEX_BOT_EMAIL` |
| Zoom (experimental) | `ZOOM_WEBHOOK_SECRET`, `ZOOM_CLIENT_ID`, `ZOOM_CLIENT_SECRET`, `ZOOM_BOT_JID`, `ZOOM_ACCOUNT_ID` |

## Agents inside bridged channels

| Variable | Default | Purpose |
|---|---|---|
| `AGENTS_ENABLED` | `false` | Turn on `!ask` / `!<agent>` in bridged channels. |
| `AGENT_ALLOWED_CHANNELS` | — (none) | Comma-separated `platform:channel_id` list where agents may answer, e.g. `slack:C0123,webex:Y2lz...`. |
| `AGENT_TRIGGER` | `!ask` | Trigger word for the default agent. Named agents use `!<name>`. |
| `AGENT_USE_TOOLS` | `false` | Let in-channel agents use their tools. |
| `AGENT_BACKEND` | `local` | `local` = in-process AI core; `remote` = another gateway's `/v1/chat`. |
| `AGENT_REMOTE_URL`, `AGENT_REMOTE_API_KEY` | — | Remote backend (https only; http only for localhost). Legacy `EOS_AGENT_URL` / `EOS_AGENT_API_KEY` still read. |
| `AGENT_NAMES` | — | Remote backend only: comma-separated agent names that exist on the remote gateway. |

## Nodes (your machines running Claude Code, Codex CLI or Gemini CLI)

Full guide: [NODES.md](NODES.md).

Gateway side:

| Variable | Default | Purpose |
|---|---|---|
| `NODES_ENABLED` | `false` | Mount the node routes and the `!node` chat command. |
| `NODE_AUTH_KEYS` | — | Comma-separated pre-auth keys that nodes use to join. |
| `NODE_AUTO_APPROVE` | `false` | Approve new nodes without an admin. |
| `NODE_FOLLOWUP_LEASE_SECONDS` | `300` | How long an instance holds a node result it is posting to chat before another instance may post it instead (covers crashes mid-post). |
| `NODES_DB_PATH` | `nodes.db` (`/data/nodes.db` in Docker) | SQLite file for nodes and tasks (ignored when `DATABASE_URL` is set). |
| `NODE_ACL` | — (nobody) | Chat access: JSON `{"<node>": ["slack:C0ENG", "slack:user:U123"]}`. Only applies in `AGENT_ALLOWED_CHANNELS`. |
| `NODE_TASK_TTL` | `600` | Seconds a task waits for its node before it expires. |
| `NODE_RUNNING_TIMEOUT` | `3600` | Seconds a node has to report a result. |
| `NODE_MAX_QUEUED` | `20` | Queued tasks allowed per node. |
| `NODE_TASK_RETENTION_HOURS` | `24` | Finished tasks (prompt and output) are deleted after this. |

Node side (`esyncbridge-node`):

| Variable | Default | Purpose |
|---|---|---|
| `NODE_GATEWAY_URL` | — | Gateway URL (https; http only for localhost). |
| `NODE_PREAUTH_KEY` | — | One of the gateway's `NODE_AUTH_KEYS`; needed only to join. Never passed to runners. |
| `NODE_NAME` | hostname | Node name, `[a-z0-9-]`. |
| `NODE_RUNNERS` | — (nothing runs) | Runners to enable: `claude`, `codex`, `gemini`, or custom names. |
| `NODE_RUNNERS_JSON` | — | Custom runners `{"name": ["/path/cmd", "{prompt}"]}`. |
| `NODE_WORKDIR` | current directory | Working directory for runs. |
| `NODE_TASK_TIMEOUT` | `900` | Seconds per run. |
| `NODE_OUTPUT_LIMIT` | `20000` | Characters of output sent back. |
| `NODE_STATE_FILE` | `~/.config/esyncbridge-node/<name>.json` | Node token (mode 600). |
