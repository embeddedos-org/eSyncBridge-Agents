# Configuration reference

Every setting is an environment variable. Secrets only ever live in the environment (`.env` locally, the host's
secret store in production). A feature or connector stays **off** until all of its required variables are set.
Copy [`.env.example`](../.env.example) to start.

## Service and agents

| Variable | Default | Purpose |
|---|---|---|
| `AGENT_API_KEYS` | — | Comma-separated keys for `/v1/*` and `/mcp`. Legacy name `EOS_API_KEYS` is still read. |
| `GEMINI_API_KEY` | — | Gemini API key for the AI core. |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Model name. |
| `ORG_NAME`, `AGENT_NAME` | `your organization`, `eSyncBridge Agent` | Used in the default system prompt. |
| `SYSTEM_PROMPT` | built from the two above | Overrides the default agent's prompt. |
| `ALLOW_WRITE_TOOLS` | `false` | Enables tools that change data (create issue, add comment, MCP write tools). |
| `MAX_TOOL_CALLS` | `5` | Tool calls allowed per answer; extra calls are refused. |
| `AGENTS_JSON` / `AGENTS_FILE` | — | Named agents: JSON list (or path to a JSON file). See README "Agents and MCP servers". |
| `MCP_SERVERS` / `MCP_SERVERS_FILE` | — | External MCP servers: JSON list (or path). Header values come from the env vars named in `headers_env`. |
| `MCP_ALLOWED_HOSTS` | Render hostname, else off | Host header allow-list for `/mcp` (DNS-rebinding protection). Set it when using a custom domain. |
| `LOG_LEVEL` | `INFO` | Python log level. |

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
| `SYNCBRIDGE_DB_PATH` | `syncbridge.db` (`/data/syncbridge.db` in Docker) | SQLite file. |
| `SYNCBRIDGE_BRIDGES_JSON` | — | Bridges as config, created at startup if missing. |
| `SYNCBRIDGE_RETENTION_DAYS` | `30` (minimum 1) | Age at which ids, delivery log and audit rows are purged (hourly). |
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
