# Architecture

## Layers

| Layer | Module | Job |
|---|---|---|
| AI core | `esyncbridge_agents/ai.py` | `ask(turns, system_prompt, use_tools, tool_filter, provider, model)`: the only entry point to a model. It picks the tools the calling agent may use (built-in connectors and external MCP servers) and hands them to the chosen provider with a shared `ToolRunner`, which enforces the allow-list and the `MAX_TOOL_CALLS` budget. |
| Providers | `esyncbridge_agents/providers/` | One tool-calling loop per API: Gemini (`google-genai`), Claude (official `anthropic` SDK, server-side fallbacks on by default), OpenAI and any OpenAI-compatible server (official `openai` SDK). |
| MCP client | `esyncbridge_agents/mcp_client.py` | Discovers external MCP servers' tools, keeps one pooled session per server, and re-checks them every `MCP_REFRESH_SECONDS`. Registry changes reach this service's own `/mcp` live. |
| Nodes | `esyncbridge_agents/nodes.py`, `gateway/nodes_routes.py`, `node_agent.py` | Machines that run coding-agent CLIs. They join with a pre-auth key, need admin approval and long-poll for tasks. See [NODES.md](NODES.md). |
| Registry | `esyncbridge_agents/tools.py` | Connectors and their tools. Decides which tools are available, based on which credentials are set and the write opt-in. |
| Connectors | `esyncbridge_agents/connectors/` | Thin, validated clients for third-party APIs (Jira, Salesforce, GitHub and more). |
| Surfaces | `esyncbridge_agents/adapters/`, `gateway/`, `mcp_server.py` | Convert a platform's input into `turns`, call the core, and send the reply back. |

Surfaces never call third-party APIs directly; they go through the core and the registry. That keeps auth, validation and the write policy in one place.

## Request flows

**Slack.** A user @mentions the bot. The Socket Mode worker reads the thread history and calls `ai.ask`. The agent's model may call tools such as `jira_search`, and the worker posts the reply in the thread.

**Google Chat.** Google sends `POST /webhooks/google-chat` with a signed JWT. The gateway verifies the token, then `ai.ask` produces a reply, and the JSON response becomes the Chat message.

**Jira.** An Automation rule sends `POST /webhooks/jira` with the issue key. The gateway checks the shared secret, fetches the issue, summarizes or triages it with the AI, and comments back on the issue.

**MCP.** An MCP client calls `tools/call jira_search` on `/mcp`. The API key is checked, the registry tool runs, and the JSON result goes back to the client.

## Adding a surface

1. Create `esyncbridge_agents/adapters/<platform>.py`.
2. Choose how it connects:
   - **Webhook platforms** (Microsoft Teams, Discord interactions, WhatsApp, Zendesk): expose an `APIRouter`, verify the platform's signature or secret first, then include the router in `gateway/app.py:create_app()`.
   - **Long-running bots** (Slack Socket Mode, Discord gateway, Telegram polling): give the adapter a `main()` and add a `worker` service to `render.yaml`.
3. Convert the platform's messages into `[(role, text)]` and call `ai.ask()`.
4. Add tests in `tests/` that mock `ai.ask`. The `fake_ai` fixture already does this.

## Scaling and hardening

Done: per-key rate limiting in the gateway (`esyncbridge_agents/ratelimit.py`, per process), scoped keys
(`AGENT_SCOPED_KEYS`), Prometheus metrics (`/metrics`), `Retry-After`-aware delivery, and a PostgreSQL backend
(`syncbridge/db.py`, `DATABASE_URL`) with versioned migrations so several instances can share state.

Next:

- **Global rate limits** shared across instances (today each process enforces its own).
- **Read-only key scopes:** for example, a key that can only use read tools.
- **Audit log** of tool calls (who, which tool, which arguments) to a database.
- **Conversation memory** across platforms, keyed by user.
- **Async job queue** for slow tools, replying later through each platform's API.
