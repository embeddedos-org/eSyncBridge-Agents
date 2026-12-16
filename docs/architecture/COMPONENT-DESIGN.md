# eSyncBridge-Agents: Component design

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

This file has one subsection per top-level subsystem of the repository (template rule 9). The subsystem list comes from `git ls-files` at c05c406: three Python packages in one distribution (`esyncbridge_agents/`, `syncbridge/`, `esyncbridge_core/`), split one level deeper where a package holds independent parts, plus the Action packaging, the connector catalog, two timesheet deliverables, the audit-ingest service, the live smoke script, the test suite, the document collection, packaging and deployment files, and the repository's CI and governance files. The coverage table at the end of the [README.md document index](README.md#subsystem-coverage) maps each subsystem to the files of this set that describe it.

## Component table

The owner column records the only owner the repository declares: [.github/CODEOWNERS](../../.github/CODEOWNERS) assigns every path to one maintainer account. No component has a separate owner or backup (open decision OD-7 asks for at least two).

| # | Subsystem | Path | Responsibility | Owner |
| --- | --- | --- | --- | --- |
| 1 | Gateway | `esyncbridge_agents/gateway/` | One FastAPI service that fronts every agent surface: REST, webhooks, nodes, MCP and the mounted SyncBridge app | CODEOWNERS (single) |
| 2 | AI core and named agents | `esyncbridge_agents/ai.py`, `esyncbridge_agents/agents.py`, `esyncbridge_agents/config.py` | The single entry point to a model; named agents with prompt, tool globs, channels, provider and model | CODEOWNERS (single) |
| 3 | AI providers | `esyncbridge_agents/providers/` | One tool-calling loop per model API, with a shared `ToolRunner` that enforces the allow-list and the call budget | CODEOWNERS (single) |
| 4 | Tool registry and tool connectors | `esyncbridge_agents/tools.py`, `esyncbridge_agents/connectors/` | Registers connector functions as tools; Jira, Salesforce and GitHub REST clients with a shared HTTP helper | CODEOWNERS (single) |
| 5 | MCP client and server | `esyncbridge_agents/mcp_client.py`, `esyncbridge_agents/mcp_server.py` | Imports tools from external MCP servers; exports agents and registry tools as an MCP server | CODEOWNERS (single) |
| 6 | Surface adapters | `esyncbridge_agents/adapters/` | Slack Socket Mode bot; Google Chat, Jira and Salesforce webhooks | CODEOWNERS (single) |
| 7 | Nodes | `esyncbridge_agents/nodes.py`, `esyncbridge_agents/node_agent.py` | Registry and task queue for operator-owned machines that run coding-agent command-line tools; the node-side agent | CODEOWNERS (single) |
| 8 | Metrics and rate limiting | `esyncbridge_agents/metrics.py`, `esyncbridge_agents/ratelimit.py` | In-process Prometheus registry; per-caller token buckets by route class | CODEOWNERS (single) |
| 9 | SyncBridge app and engine | `syncbridge/app.py`, `syncbridge/engine.py`, `syncbridge/agents.py`, `syncbridge/auth.py`, `syncbridge/config.py`, `syncbridge/models.py`, `syncbridge/logsafe.py`, `syncbridge/retry_after.py` | Webhook intake, dedup, routing, delivery with retries, channel agents, admin API | CODEOWNERS (single) |
| 10 | SyncBridge store and database layer | `syncbridge/store.py`, `syncbridge/db.py` | SQLite or PostgreSQL backend with versioned migrations, shared by SyncBridge and nodes | CODEOWNERS (single) |
| 11 | Chat and mail connectors | `syncbridge/connectors/` | One `Connector` subclass per platform: Slack, Teams, Google Chat, Zoom, Webex, Outlook, Gmail | CODEOWNERS (single) |
| 12 | Repository Sync core | `esyncbridge_core/` | Standard-library-only read-only GitHub inventory, dry-run planner, state file, reports, timesheets, CLI | CODEOWNERS (single) |
| 13 | GitHub Action packaging | `action.yml`, `examples/github-action/` | Composite action wrapping the core; mapping example and three workflow templates | CODEOWNERS (single) |
| 14 | Connector catalog | `catalog/` | JSON Schema for connector manifests and five manifests | CODEOWNERS (single) |
| 15 | Google Workspace timesheet | `google-workspace/timesheet/` | Apps Script web app with approvals, payroll export and a hash-chained audit sheet | CODEOWNERS (single) |
| 16 | Microsoft 365 timesheet | `microsoft-365/timesheet/` | PowerShell provisioning of SharePoint lists from `schema.json` | CODEOWNERS (single) |
| 17 | Audit-log ingest | `services/audit_ingest/` | Google Workspace Admin SDK Reports poller writing to BigQuery | CODEOWNERS (single) |
| 18 | Live smoke checks | `scripts/live_smoke.py` | Opt-in checks against real providers, a deployed gateway and MCP servers | CODEOWNERS (single) |
| 19 | Test suite | `tests/`, `google-workspace/timesheet/test/`, `microsoft-365/timesheet/tests/` | 32 pytest modules (609 `def test_` functions), two Node test files, one PowerShell test script | CODEOWNERS (single) |
| 20 | Document collection | `docs/`, root `README.md`, `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md` | Product, configuration, design and security documents | CODEOWNERS (single) |
| 21 | Packaging and deployment | `pyproject.toml`, `requirements.lock`, `requirements-build.lock`, `Dockerfile`, `.dockerignore`, `render.yaml`, `.env.example` | Python distribution, hash-pinned locks, container image, Render blueprint, configuration template | CODEOWNERS (single) |
| 22 | CI, release and repository governance | `.github/`, `.pre-commit-config.yaml` | Four workflows, Dependabot, CODEOWNERS, issue and PR templates, pre-commit hooks | CODEOWNERS (single) |

## Component diagram

```mermaid
flowchart TB
    subgraph GW["1 Gateway (esyncbridge_agents/gateway/app.py)"]
        REST["/v1 REST routes"]
        NR["Node routes (nodes_routes.py)"]
        MW["GatewayMiddleware + auth.py"]
    end
    subgraph AGT["Agent core"]
        AG["2 agents.py + ai.ask"]
        PR["3 providers/ + ToolRunner"]
        TR["4 tools.py registry"]
        CONN["4 connectors/ (Jira, Salesforce, GitHub)"]
        MCPC["5 mcp_client.py"]
        MCPS["5 mcp_server.py (/mcp)"]
    end
    ADP["6 adapters/ (Slack, Google Chat, Jira, Salesforce)"]
    NODES["7 nodes.py registry"]
    NA["7 node_agent.py (esyncbridge-node)"]
    OBS["8 metrics.py + ratelimit.py"]
    subgraph SB["SyncBridge (mounted at /sync)"]
        APP["9 app.py + engine.py"]
        CHA["9 agents.py (channel agents)"]
        SC["11 connectors/ (7 platforms)"]
        ST["10 store.py + db.py"]
    end
    CORE["12 esyncbridge_core (stdlib only)"]
    ACT["13 action.yml"]
    CAT["14 catalog/ manifests"]
    MW --> REST
    MW --> OBS
    REST --> AG
    AG --> PR --> TR
    TR --> CONN
    TR --> MCPC
    MCPS --> TR
    MCPS --> AG
    ADP --> AG
    NR --> NODES
    NA -->|"HTTPS long-poll"| NR
    NODES --> ST
    APP --> SC
    APP --> ST
    APP --> CHA
    CHA --> AG
    CHA --> NODES
    GW -->|"mount /sync"| APP
    ACT --> CORE
    CAT -.->|"validated by tests only"| CORE
```

`esyncbridge_core/` imports only the standard library and its own modules ([`esyncbridge_core/__init__.py`](../../esyncbridge_core/__init__.py) docstring); the Action runs it with `python -I` ([action.yml](../../action.yml)). The container image copies only `esyncbridge_agents/` and `syncbridge/` ([Dockerfile](../../Dockerfile) `COPY` lines). `syncbridge/` and `esyncbridge_agents/` import each other: the gateway mounts `syncbridge.app.create_app`, nodes use `syncbridge.db`, the engine records metrics through `esyncbridge_agents.metrics`, and channel agents call `esyncbridge_agents.ai` or a remote gateway.

## Subsystem detail

### 1. Gateway (`esyncbridge_agents/gateway/`)

- **Responsibility.** One HTTPS service that fronts every agent surface. `create_app()` in [gateway/app.py](../../esyncbridge_agents/gateway/app.py) loads tools, builds the MCP server, installs `GatewayMiddleware`, registers routes, includes the node router when `NODES_ENABLED` is set, includes the three webhook routers, mounts SyncBridge at `/sync` when `SYNCBRIDGE_ENABLED` is set, and mounts the MCP app at `/` last, wrapped in `ApiKeyASGIMiddleware`.
- **Public interface.** `GET /healthz`; `GET /metrics` (only with `METRICS_ENABLED`, optional `METRICS_TOKEN`); `GET /v1/connectors`; `GET /v1/tools`; `POST /v1/tools/{name}`; `GET /v1/agents`; `GET /v1/mcp-servers`; `POST /v1/chat` with `ChatRequest` (`messages`, `use_tools`, `system_prompt`, `agent`) and `ChatResponse` (`reply`, `model`, `agent`). Node routes in [gateway/nodes_routes.py](../../esyncbridge_agents/gateway/nodes_routes.py): `POST /v1/node/register`, `GET /v1/node/poll`, `POST /v1/node/tasks/{task_id}/result`, `GET /v1/nodes`, `POST /v1/nodes/{name}/tasks`, `GET /v1/nodes/tasks/{task_id}`, `POST /v1/nodes/{name}/approve`, `POST /v1/nodes/{name}/revoke`, `DELETE /v1/nodes/{name}`.
- **Internal structure.** [gateway/auth.py](../../esyncbridge_agents/gateway/auth.py): `key_from_headers`, `is_valid_key`, `Principal` (`full`, `agents`, `nodes`, `key_id`; `may_use_agent`, `may_use_node`), `scoped_keys`, `principal_for`, dependencies `require_principal` (alias `Caller`) and `require_api_key`, `require_shared_secret`, `ApiKeyASGIMiddleware`. [gateway/middleware.py](../../esyncbridge_agents/gateway/middleware.py): `GatewayMiddleware` resolves a route template, classifies the request (`route_class`: `ai`, `default`, `webhook`, or exempt for `GET /healthz`), derives the rate-limit identity (`identity`: key fingerprint, or client IP plus webhook endpoint), inspects MCP bodies up to `MCP_BODY_LIMIT` to count a JSON-RPC `tools/call` as an AI call (`calls_a_tool`), and records `http_requests_total`, `http_request_duration_seconds` and `rate_limited_total`. Two daemon threads run in the lifespan: `refresh_mcp_servers` (every `MCP_REFRESH_SECONDS`, minimum 30) and `expire_node_tasks` (every 30 s).
- **Dependencies.** FastAPI, Starlette and Pydantic; subsystems 2, 4, 5, 6, 7, 8 and 9.
- **Tests.** `tests/test_gateway.py`, `tests/test_scoped_keys.py`, `tests/test_ratelimit.py`, `tests/test_metrics.py`, `tests/test_security_hardening.py`; the `docker` CI job calls `/healthz` and `/v1/agents` against the built image ([.github/workflows/ci.yml](../../.github/workflows/ci.yml)).

```mermaid
flowchart LR
    REQ["HTTP request"] --> MW{"GatewayMiddleware: route_class"}
    MW -->|"exempt"| H["/healthz"]
    MW -->|"bucket empty"| R429["429 + Retry-After"]
    MW -->|"allowed"| ROUTE{"route"}
    ROUTE -->|"/v1/*"| CALLER["require_principal or require_api_key"]
    ROUTE -->|"/webhooks/*"| ADP["adapter router (own verification)"]
    ROUTE -->|"/v1/node/*"| NT["node token"]
    ROUTE -->|"/sync/*"| SB["SyncBridge app (own keys)"]
    ROUTE -->|"other paths"| MCPK["ApiKeyASGIMiddleware then MCP app"]
    CALLER --> HANDLER["chat, tools, agents, nodes"]
```

### 2. AI core and named agents (`ai.py`, `agents.py`, `config.py`)

- **Responsibility.** `ai.ask(turns, system_prompt, use_tools, tool_filter, provider, model)` in [ai.py](../../esyncbridge_agents/ai.py) is the only path to a model: it normalises turns (merges consecutive roles, returns `None` when the last turn is not from the user), selects available tools filtered by the agent's allow-list, builds a `ToolRunner` with `MAX_TOOL_CALLS` (default 5) and calls the chosen provider. [agents.py](../../esyncbridge_agents/agents.py) defines named agents.
- **Public interface.** `Agent` dataclass (`name`, `description`, `system_prompt`, `tools`, `channels`, `provider`, `model`; methods `allows_tool`, `allows_channel`, `to_dict`, `resolved_model`); `all_agents()`, `get(name)`, `ask(name, turns, use_tools, system_prompt)`. Agent definitions come from `AGENTS_JSON` or `AGENTS_FILE`; names match `NAME_RE` (`^[a-z][a-z0-9_-]{0,31}$`); a built-in `default` agent exists. `allows_tool` is a glob match in which a pattern without `__` never matches an MCP tool name. [config.py](../../esyncbridge_agents/config.py): `env`, `env_bool`, `env_list`, `env_json`, `allow_write_tools`, `api_keys`, `agent_name`, `org_name`, `system_prompt`.
- **Internal structure.** No state beyond environment configuration; agent definitions are re-read through `all_agents()`.
- **Dependencies.** Subsystems 3 and 4.
- **Tests.** `tests/test_agents_and_mcp.py`, `tests/test_hardening.py`, `tests/test_gateway.py`.

### 3. AI providers (`esyncbridge_agents/providers/`)

- **Responsibility.** Run one tool-calling loop per model API.
- **Public interface.** `Provider` protocol (`name`, `default_model()`, `is_configured()`, `run(model, system, turns, tool_list, runner)`) and `ToolRunner(allowed, max_calls)` with `ToolCall(id, name, args)` in [providers/base.py](../../esyncbridge_agents/providers/base.py). Registry in [`providers/__init__.py`](../../esyncbridge_agents/providers/__init__.py): `names()`, `resolve_name()` with aliases (`claude` to `anthropic`, `chatgpt` to `openai`, `google` to `gemini`, `ollama` to `openai_compatible`), `get()`, `status()`.
- **Internal structure.** `GeminiProvider` ([gemini.py](../../esyncbridge_agents/providers/gemini.py), `google-genai`), `ClaudeProvider` ([anthropic_claude.py](../../esyncbridge_agents/providers/anthropic_claude.py), `anthropic`; `MAX_TOKENS` 16000, `REFUSAL_REPLY`), `OpenAIChatProvider` ([openai_chat.py](../../esyncbridge_agents/providers/openai_chat.py), `openai`, also used for OpenAI-compatible servers). `ToolRunner.__call__` refuses calls past the budget and calls to tools outside the allowed set, and returns tool exceptions to the model as `{"error": ...}` (truncated to 1000 characters) instead of raising.
- **Dependencies.** `google-genai`, `anthropic`, `openai`; subsystem 4.
- **Tests.** `tests/test_providers.py`, `tests/test_agents_and_mcp.py`.

### 4. Tool registry and tool connectors (`tools.py`, `connectors/`)

- **Responsibility.** A process-wide registry of tools offered to providers, listed at `/v1/tools`, callable at `/v1/tools/{name}` and exported on `/mcp`.
- **Public interface.** [tools.py](../../esyncbridge_agents/tools.py): `Tool` (`name`, `func`, `connector`, `writes`, `description`, `schema`; `json_schema()`, `parameters()`), `Connector` (`name`, `description`, `required_env`; `is_configured()`), `register_connector`, decorator `tool(connector, writes=False)`, `register_tool`, `unregister_connector`, `connectors`, `available(include_writes)`, `all_tools`, `get_any`, `get`, `call`, `load_all`, `add_listener`, `remove_listener`. Connector tools: `jira_search`, `jira_get_issue`, `jira_add_comment` (write) in [connectors/jira.py](../../esyncbridge_agents/connectors/jira.py); `salesforce_query`, `salesforce_get_record` in [connectors/salesforce.py](../../esyncbridge_agents/connectors/salesforce.py); `github_list_repos`, `github_list_issues`, `github_list_pull_requests`, `github_create_issue` (write) in [connectors/github.py](../../esyncbridge_agents/connectors/github.py).
- **Internal structure.** A dictionary of tools and connectors guarded by an `RLock`, with listeners notified on `added` and `removed` so the MCP export follows registry changes. `available()` keeps only tools whose connector has its required environment variables and hides write tools unless `ALLOW_WRITE_TOOLS` is on. [connectors/http.py](../../esyncbridge_agents/connectors/http.py) gives `request(method, url, ...)` with `TIMEOUT` 20 s, `ConnectorError`, and one retry on 429 or 503 within `RETRY_AFTER_BUDGET_SECONDS` (3 s). Connector modules validate identifiers before building URLs (for example `_ISSUE_KEY` in `jira.py`; `_SELECT`, `_NAME` and `_ID` in `salesforce.py`; `_REPO` in `github.py`).
- **Dependencies.** `requests`; environment credentials per connector.
- **Tests.** `tests/test_tools.py`, `tests/test_agent_connectors.py`, `tests/test_retry_after.py`.

### 5. MCP client and server (`mcp_client.py`, `mcp_server.py`)

- **Responsibility.** Make the service an MCP aggregator: import tools from external MCP servers into the registry, and export the registry plus agent access as an MCP server.
- **Public interface.** Client ([mcp_client.py](../../esyncbridge_agents/mcp_client.py)): configuration in `MCP_SERVERS` or `MCP_SERVERS_FILE` (JSON list of `name`, `url` or `command`, `args`, `headers_env`, `env_passthrough`, `tools` globs, `read_only`, `timeout`); `parse_servers`, `configured_servers`, `load(force)`, `status()`, `reset()`, `exposed_name(server, tool)` giving `<server>__<tool>`. Server ([mcp_server.py](../../esyncbridge_agents/mcp_server.py)): `build_server()` with tools `ask_agent(question, agent)` and `list_agents()` plus every registry tool (`_export`, `_follow_registry`), `http_app(server)` for Streamable HTTP at `/mcp`, `transport_security()`, and stdio through `python -m esyncbridge_agents.mcp_server`.
- **Internal structure.** `ServerConfig` dataclass; `SessionPool` keeps one long-lived session per server (`MCP_POOL=false` for a session per call); `_run` and `_with_timeout` bound every call by the server timeout (default 30 s); `result_value` caps results at `MAX_RESULT_CHARS` (20 000); `register_server` marks a discovered tool as a write tool unless the server sets `readOnlyHint` or the entry sets `read_only`; a server that is down is retried at most every `RETRY_SECONDS` (300). The exported MCP tools carry `ToolAnnotations` (`read_only_hint`, `destructive_hint`).
- **Dependencies.** `mcp` (2.3.0 locked), `httpx2`; subsystems 2 and 4.
- **Tests.** `tests/test_agents_and_mcp.py`, `tests/test_retry_and_mcp_live.py`.

### 6. Surface adapters (`esyncbridge_agents/adapters/`)

- **Responsibility.** Convert a platform's input into turns, call the AI core and return the reply. Adapters call third-party APIs only through the connector modules ([docs/ARCHITECTURE.md](../ARCHITECTURE.md) "Layers").
- **Public interface.** `POST /webhooks/google-chat` (`verify_google_token`, `extract_text`, `build_response`) in [google_chat.py](../../esyncbridge_agents/adapters/google_chat.py); `POST /webhooks/jira` with `JiraEvent` (actions `summarize`, `triage`, `reply`; optional comment back on the issue) in [jira_webhook.py](../../esyncbridge_agents/adapters/jira_webhook.py); `POST /webhooks/salesforce` with `SalesforceEvent` in [salesforce_webhook.py](../../esyncbridge_agents/adapters/salesforce_webhook.py); console script `esyncbridge-slack-bot` (`create_app`, `main`, `to_turns`) in [slack_bot.py](../../esyncbridge_agents/adapters/slack_bot.py).
- **Internal structure.** The three webhooks are `APIRouter`s included by the gateway; the Slack bot is a separate Socket Mode worker process (`render.yaml` service `esyncbridge-slack`) that reads up to `HISTORY_LIMIT` thread messages.
- **Dependencies.** `slack_bolt`, `google-auth`; subsystems 2 and 4.
- **Tests.** `tests/test_agent_adapters.py`.

### 7. Nodes (`nodes.py`, `node_agent.py`)

- **Responsibility.** Let gateway callers and allowed chat users queue prompts for coding-agent command-line tools on operator-owned machines ([docs/NODES.md](../NODES.md)).
- **Public interface.** Gateway side ([nodes.py](../../esyncbridge_agents/nodes.py)): `NodeRegistry` with `register`, `authenticate`, `list_nodes`, `get_node`, `set_status`, `delete`, `submit`, `get_task`, `next_task`, `poll`, `complete`, `expire`, `deliver_followups`; `registry()`, `set_registry()`, `enabled()`, `check_prompt()`, `set_followup_handler()`, `NodeError(status, detail)`. Node side ([node_agent.py](../../esyncbridge_agents/node_agent.py)): console script `esyncbridge-node` (`main`), `NodeClient` (`register`, `step`, `handle`, `run_forever`), `load_runners`, `build_argv`, `child_env`, `run_task`, `BUILTIN_RUNNERS` (`claude`, `codex`, `gemini`).
- **Internal structure.** Two tables, `nodes` and `tasks`, created by `MIGRATIONS` version 1 (base schema) and version 2 (durable chat follow-ups: `reply_to`, `followup`, `followup_until`, `followup_attempts`) through the shared database layer (subsystem 10). Task states end in `FINAL` (`done`, `failed`, `expired`, `cancelled`). Limits: `MAX_PROMPT` 20 000 characters, `MAX_OUTPUT` 100 000, `NODE_MAX_QUEUED` per node (default 20), `NODE_TASK_TTL` (600 s), `NODE_RUNNING_TIMEOUT` (3600 s), `NODE_TASK_RETENTION_HOURS` (24). Follow-ups are leased with a conditional update and retried up to `FOLLOWUP_MAX_ATTEMPTS` (5).
- **Dependencies.** `requests` (node side); subsystem 10; subsystem 9 as the follow-up poster.
- **Tests.** `tests/test_nodes.py`, `tests/test_node_followups.py`, `tests/test_node_agent_extra.py`.

```mermaid
stateDiagram-v2
    [*] --> queued: submit
    queued --> running: next_task (one poller claims it)
    queued --> expired: NODE_TASK_TTL passed
    queued --> cancelled: node revoked
    running --> done: complete ok
    running --> failed: complete not ok or node-side timeout
    running --> expired: NODE_RUNNING_TIMEOUT passed
    running --> cancelled: node revoked
    done --> [*]
    failed --> [*]
    expired --> [*]
    cancelled --> [*]
```

### 8. Metrics and rate limiting (`metrics.py`, `ratelimit.py`)

- **Responsibility.** Expose Prometheus text metrics and refuse excess requests per caller.
- **Public interface.** [metrics.py](../../esyncbridge_agents/metrics.py): `Registry` (`inc`, `set_gauge`, `observe`, `render`, `clear`), module-level `inc`, `observe`, `set_gauge`, `render`, `REGISTRY`, `CONTENT_TYPE`. [ratelimit.py](../../esyncbridge_agents/ratelimit.py): `RateLimiter(per_minute, burst, max_buckets, clock)` with `acquire(identity)`, `RateLimits.from_env()` and `check(route_class, identity)`, `retry_after(wait)`.
- **Internal structure.** `MAX_SERIES` 1000 per metric and `MAX_LABEL_VALUE` 128 characters, with dropped series counted in `metrics_series_dropped_total`. Three route classes with per-minute and burst settings: `ai` (`RATE_LIMIT_PER_MINUTE` 60, burst 10), `default` (600, burst 100), `webhook` (1200, burst 200); `RATE_LIMIT_ENABLED=false` turns limits off; buckets are per process ([docs/ARCHITECTURE.md](../ARCHITECTURE.md) "Scaling and hardening").
- **Dependencies.** Standard library only.
- **Tests.** `tests/test_metrics.py`, `tests/test_ratelimit.py`.

### 9. SyncBridge app and engine (`syncbridge/`)

- **Responsibility.** Two-way message sync between mapped channels, with optional agent answers in allow-listed channels ([docs/SYNCBRIDGE.md](../SYNCBRIDGE.md)).
- **Public interface.** [syncbridge/app.py](../../syncbridge/app.py) `create_app(store, connectors, agent, engine)`: `GET /healthz`, `POST /webhooks/{platform}`, and admin routes `GET /v1/connectors`, `GET` and `POST /v1/bridges`, `GET`, `PATCH` and `DELETE /v1/bridges/{bridge_id}`, `GET /v1/activity`, `GET /v1/retry-queue`, `GET /v1/audit` (all under `/sync` when mounted). [syncbridge/engine.py](../../syncbridge/engine.py): `SyncEngine.handle(msg)` returning `HandleResult` (`duplicate`, `agent`, `routed`, `no_route`), `process_retries(now)`, `register_followups()`, `post_followup(task, reply_to)`. [syncbridge/agents.py](../../syncbridge/agents.py): `AgentBridge` (`from_env`, `resolve`, `should_answer`, `answer`, `node_command`), `local_ask`, `remote_ask_factory`, `node_acl`, `node_allowed`, `format_task_result`; chat commands `!ask`, `!<agent>` and `!node`. [syncbridge/models.py](../../syncbridge/models.py): `Platform`, `ChannelRef`, `CanonicalMessage`, `OutboundMessage`, `LABELS`.
- **Internal structure.** Webhook bodies are read up to `MAX_WEBHOOK_BYTES` (1 000 000) by `read_limited_body`; verification runs in a thread pool; normalised messages are processed in a background task (`process`), one failure not stopping the batch. The engine claims the origin (`Store.claim_origin`), links aliases, either answers with an agent (reply only to the asking channel) or routes to `targets_for(source)`, maps threads (`find_linked`) and delivers (`_deliver`: up to 3 attempts, jittered backoff, inline `Retry-After` budget `SYNCBRIDGE_INLINE_RETRY_MAX_SECONDS`, retry queue for longer waits). A `syncbridge-retry` daemon thread runs `process_retries` every 30 s when the retry queue is on. [syncbridge/auth.py](../../syncbridge/auth.py) checks `SYNCBRIDGE_API_KEYS` and derives an audit fingerprint with `key_id` (PBKDF2-SHA256); [syncbridge/logsafe.py](../../syncbridge/logsafe.py) `log_safe` makes values single-line and bounded; [syncbridge/retry_after.py](../../syncbridge/retry_after.py) parses `Retry-After` (`parse_retry_after`, `retry_after_header`, cap `MAX_RETRY_AFTER_SECONDS` 900); [syncbridge/config.py](../../syncbridge/config.py) gives `env`, `env_bool`, `env_int`, `env_list`, `env_json`, `api_keys`, `database_path`, `retention_days`, `max_text_chars`.
- **Dependencies.** FastAPI, `requests`; subsystems 10 and 11; subsystem 2 or a remote gateway for agent answers; subsystem 7 for `!node`.
- **Tests.** `tests/test_sync_app.py`, `tests/test_sync_engine.py`, `tests/test_sync_agents.py`, `tests/test_sync_send.py`, `tests/test_retry_after.py`, `tests/test_hardening.py`.

```mermaid
flowchart LR
    WH["POST /webhooks/{platform}"] --> V["Connector.handle_webhook (thread pool)"]
    V -->|"VerificationError"| E401["401"]
    V -->|"loaders"| BG["background process()"]
    BG --> H["SyncEngine.handle"]
    H --> CO{"claim_origin"}
    CO -->|"seen"| DUP["duplicate"]
    CO -->|"new"| AQ{"AgentBridge.should_answer?"}
    AQ -->|"yes"| ANS["answer to same channel"]
    AQ -->|"no"| TG["targets_for"]
    TG --> DLV["_deliver per target"]
    DLV --> REC["_record: deliveries + syncbridge_deliveries_total"]
    DLV -->|"retryable, long wait"| RQ["retry_queue"]
    RQ -->|"syncbridge-retry thread"| PRC["process_retries"]
```

### 10. SyncBridge store and database layer (`store.py`, `db.py`)

- **Responsibility.** Persist bridges, message links, deliveries, the retry queue and the audit log, and give both SyncBridge and nodes one SQLite-or-PostgreSQL abstraction with versioned migrations.
- **Public interface.** [syncbridge/store.py](../../syncbridge/store.py) `Store`: `create_bridge`, `seed_bridges`, `get_bridge`, `list_bridges`, `set_enabled`, `delete_bridge`, `targets_for`, `claim_origin`, `link`, `find_linked`, `record_delivery`, `deliveries`, `enqueue_retry`, `due_retries`, `renew_retry`, `reschedule_retry`, `delete_retry`, `retry_count`, `audit`, `audit_log`, `maybe_purge`, `purge_older_than`. [syncbridge/db.py](../../syncbridge/db.py): `connect(path)`, `Database` (`transaction`, `advisory_lock`, `table_exists`, `migrate(component, migrations, baseline_tables)`), `SqliteDatabase`, `PostgresDatabase`, `Executor` (`execute`, `query`, `query_one`, `insert`, `executemany`), `Migration`, `sqlite_add_column`, `to_postgres_sql`, errors `IntegrityError`, `DatabaseConfigError`, `SchemaVersionError`.
- **Internal structure.** `DATABASE_URL=postgresql://...` selects PostgreSQL (`psycopg` and `psycopg-pool`); otherwise SQLite at `SYNCBRIDGE_DB_PATH` or `NODES_DB_PATH`. All components share one `schema_migrations` table and one advisory lock (`MIGRATION_LOCK`). SyncBridge migrations: version 1 base schema (six tables), version 2 retry-queue claims (`claimed_by`, `claimed_until`, index `idx_retry_due`) for multi-instance processing.
- **Dependencies.** `sqlite3` (standard library), optional `psycopg[binary]` and `psycopg-pool`.
- **Tests.** `tests/test_db_backends.py` (SQLite always; PostgreSQL when `TEST_DATABASE_URL` is set, as in the `postgres` CI job), `tests/test_db_migrations.py`.

### 11. Chat and mail connectors (`syncbridge/connectors/`)

- **Responsibility.** Verify, normalise and send for each platform.
- **Public interface.** `Connector` base in [base.py](../../syncbridge/connectors/base.py) (`platform`, `can_send`, `can_receive`, `is_configured()`, `handle_webhook(WebhookRequest) -> WebhookResult`, `send(channel_id, OutboundMessage) -> str`, `display_name`, `format_text`), helpers `safe_equals`, `hmac_hex`, `check_timestamp`, `raise_for_response`, `truncate`, `ready`, errors `VerificationError` and `DeliveryError(retryable, retry_after)`, `HTTP_TIMEOUT` 15 s. `default_connectors()` in [`__init__.py`](../../syncbridge/connectors/__init__.py) builds one instance per `Platform`.
- **Internal structure.** The table lists each connector and its inbound verification.

| Connector | File | Inbound verification | Notes |
| --- | --- | --- | --- |
| Slack | `slack.py` | `v0` HMAC-SHA256 over timestamp and body, `check_timestamp` | `slack_escape`, `slack_to_plain`, cached user names |
| Microsoft Teams | `teams.py` with `msgraph.py` | Graph `clientState` on every notification (`handle_notifications`, `TEAMS_CLIENT_STATE`) | `syncbridge-graph-subscribe` creates subscriptions (`create_subscription`, `subscribe_cli`) |
| Outlook mail | `outlook.py` with `msgraph.py`, `email_common.py` | Graph `clientState` (`OUTLOOK_CLIENT_STATE`) | `X-SyncBridge` header for loop prevention; allow-listed outbound recipients (`recipients_for`) |
| Gmail | `gmail.py` with `email_common.py`, `google_certs.py` | Google-signed push token (`verify_oauth2_token`) | metadata scope by default, read-only scope only with `GMAIL_INCLUDE_PREVIEW`; `syncbridge-gmail-watch` (`watch`, `watch_cli`) |
| Google Chat | `google_chat.py` with `google_certs.py` | Google-signed token | `gchat_escape`; service-account send |
| Webex | `webex.py` | HMAC-SHA1 `X-Spark-Signature` | `bot_name()` passed to `parse_message` |
| Zoom Team Chat | `zoom.py` | `v0` HMAC-SHA256 with timestamp; `endpoint.url_validation` challenge | marked experimental in [docs/SYNCBRIDGE.md](../SYNCBRIDGE.md) |

`google_certs.py` caches Google signing certificates (`CachingRequest`, `CERT_TTL` 3600 s).

- **Dependencies.** `requests`, `google-auth`.
- **Tests.** `tests/test_sync_connectors.py`, `tests/test_sync_connectors_extra.py`, `tests/test_sync_email.py`, `tests/test_sync_graph_gmail_extra.py`, `tests/test_sync_send.py`.

### 12. Repository Sync core (`esyncbridge_core/`)

- **Responsibility.** Read-only GitHub inventory, dry-run sync plans, Markdown reports and `/spend` timesheets, with the standard library only, so it runs inside an Actions runner without installing anything ([docs/github-action.md](../github-action.md)).
- **Public interface.** CLI `esyncbridge` ([cli.py](../../esyncbridge_core/cli.py), also `python -m esyncbridge_core`): `inventory --repo --out [--summary --sections --max-items --bug-label --state --incremental --timesheet-since --timesheet-allow-external --timesheet-csv]`, `plan --inventory --mapping [--state] --out [--summary]`, `report --inventory | --plan`. Library: `GitHubClient(token, api_url)` with `get` and `paginate` and `GitHubError(status, message, path)` ([github.py](../../esyncbridge_core/github.py)); `InventoryOptions`, `collect_repository`, `build_inventory`, `summarize`, `next_issue_checkpoint` ([inventory.py](../../esyncbridge_core/inventory.py)); `load_mapping`, `build_plan`, `source_key`, `MappingError` ([plan.py](../../esyncbridge_core/plan.py)); `new_state`, `load_state`, `save_state`, `repo_checkpoint`, `record_checkpoint`, `StateError` ([state.py](../../esyncbridge_core/state.py)); `render_inventory`, `render_plan` ([report.py](../../esyncbridge_core/report.py)); `parse_duration`, `parse_comment`, `collect`, `totals`, `to_csv` ([timesheet.py](../../esyncbridge_core/timesheet.py)); `run()` and `InputError` ([github_action.py](../../esyncbridge_core/github_action.py)).
- **Internal structure.** The client sends only GET requests to one HTTPS origin, refuses pagination links to another origin, does not follow redirects (`_NoRedirect`), and honours rate limits with bounded waits (`max_wait` 60 s, 3 retries). Inventory sections are `issues`, `pulls`, `contributors`, `workflows`, `releases` and opt-in `timesheet`; a section the token cannot read goes to `unavailable` (`_collect`). The plan derives a SHA-256 digest of the mapped fields and a 32-character idempotency key per operation (`create`, `update`, `orphaned`; deletes are never planned) and always sets `dry_run: true`. Mapping targets are `jira`, `gitlab`, `github`, `linear`, `azure-boards`, `servicenow`, `generic` (`TARGET_TYPES`). The state file refuses secret-like field names (`_SECRET_HINTS`) and is replaced atomically.
- **Dependencies.** Python standard library only.
- **Tests.** `tests/test_core_github.py`, `tests/test_core_inventory.py`, `tests/test_core_plan_state.py`, `tests/test_core_timesheet.py`, `tests/test_core_cli_action.py` (with `tests/core_fakes.py`); the `action` CI job runs the Action against this repository.

```mermaid
flowchart LR
    CLI["cli.main or github_action.run"] --> GH["GitHubClient (GET only, one origin)"]
    GH --> INV["build_inventory"]
    ST["load_state (checkpoints)"] --> INV
    INV --> OUT1["inventory.json"]
    INV --> TS["timesheet.collect + to_csv"]
    MAP["load_mapping"] --> PL["build_plan (dry_run: true)"]
    OUT1 --> PL
    PL --> OUT2["plan.json"]
    OUT1 --> REP["render_inventory"]
    OUT2 --> REP2["render_plan"]
    INV --> SAVE["save_state (atomic)"]
```

### 13. GitHub Action packaging (`action.yml`, `examples/github-action/`)

- **Responsibility.** Package subsystem 12 as the composite action "eSyncBridge Repository Sync".
- **Public interface.** Inputs `token`, `repositories`, `sections`, `max-items`, `bug-labels`, `timesheet-since`, `timesheet-allow-external`, `state-file`, `incremental`, `mapping-file`, `output-dir`, `step-summary`; outputs `inventory-file`, `report-file`, `plan-file`, `timesheet-file`, `timesheet-hours`, `issues-open`, `bugs-open`, `pulls-open`, `failed-runs`, `plan-creates` ([action.yml](../../action.yml)). Example mapping [examples/github-action/mapping.jira.json](../../examples/github-action/mapping.jira.json); organisation workflow templates `esyncbridge-plan.yml`, `esyncbridge-report.yml` and `esyncbridge-timesheet.yml` with their `.properties.json` files in `examples/github-action/workflow-templates/`.
- **Internal structure.** Two steps: `actions/setup-python` pinned by commit SHA with `update-environment: false`, then a bash step that passes inputs only as `ESB_*` environment variables and runs `github_action.py` with `python -I`.
- **Dependencies.** Subsystem 12; the GitHub Actions runner.
- **Tests.** `action` job in [.github/workflows/ci.yml](../../.github/workflows/ci.yml); `tests/test_core_cli_action.py`.

### 14. Connector catalog (`catalog/`)

- **Responsibility.** Declare what a connector can do, where it may run, what it needs and what it costs.
- **Public interface.** [catalog/schema/connector-manifest.schema.json](../../catalog/schema/connector-manifest.schema.json) (JSON Schema 2020-12, version 1) with required fields `id`, `version`, `status`, `execution`, `permissions`, `credentials`, `state`, `capabilities`, `write_enabled`, `allowed_egress`, `cost_class`, `telemetry`. Manifests in `catalog/connectors/`: `github-inventory.yaml`, [github-issues-plan.yaml](../../catalog/connectors/github-issues-plan.yaml), `github-timesheet.yaml`, `google-workspace-timesheet.yaml`, `microsoft-365-timesheet.yaml`.
- **Internal structure.** Data only; nothing in the Python packages reads `catalog/` at run time.
- **Dependencies.** None at run time; `pyyaml` and `jsonschema` (dev extra) for validation.
- **Tests.** Manifest validation in `tests/test_core_cli_action.py` (section "connector catalog").

### 15. Google Workspace timesheet (`google-workspace/timesheet/`)

- **Responsibility.** A container-bound Apps Script web app on a Google Sheet: weekly time entry, submit, manager approval, reopen, payroll export ([README](../../google-workspace/timesheet/README.md)).
- **Public interface.** Client-callable functions in [src/Code.js](../../google-workspace/timesheet/src/Code.js): `doGet`, `getBootstrap`, `getWeek`, `saveWeek`, `submitWeek`, `listPending`, `decide`, `reopenWeek`, `exportPayroll`, `onOpen`, `setup`, `verifyAudit`. Pure rules in `TS` in [src/Logic.js](../../google-workspace/timesheet/src/Logic.js) (including `auditHash` and `verifyAuditChain`); UI in `src/Index.html`; manifest [src/appsscript.json](../../google-workspace/timesheet/src/appsscript.json) (V8 runtime, four OAuth scopes, web app `executeAs: USER_DEPLOYING`, `access: DOMAIN`).
- **Internal structure.** Sheets `Settings`, `Employees`, `Projects`, `Entries`, `Audit`; mutations take a script lock (`withLock_`); every change appends an audit row whose `hash` chains to the previous row (`audit_`, `sha256Hex_`), with the chain head kept in script properties.
- **Dependencies.** Google Apps Script services; Node 22 in CI for tests only ([package.json](../../google-workspace/timesheet/package.json) has no dependencies).
- **Tests.** `google-workspace/timesheet/test/logic.test.js` and `flows.test.js` against fakes in `harness.js`; `google-workspace-timesheet` CI job.

### 16. Microsoft 365 timesheet (`microsoft-365/timesheet/`)

- **Responsibility.** Provision SharePoint lists, groups and views for a timesheet ([README](../../microsoft-365/timesheet/README.md)).
- **Public interface.** [Deploy-Timesheet.ps1](../../microsoft-365/timesheet/Deploy-Timesheet.ps1) with functions `Read-TimesheetSchema`, `Resolve-Principals`, `Install-TimesheetList`, `Invoke-TimesheetDeployment` (PnP PowerShell `Connect-PnPOnline -Interactive`); [schema.json](../../microsoft-365/timesheet/schema.json) with keys `schema`, `version`, `groups`, `lists`, `principals` and six lists (Timesheet Settings, Timesheet Employees, Timesheet Projects, Time Entries, Approved Hours, Timesheet Audit).
- **Internal structure.** Schema-driven: field XML is generated from `schema.json` (`ConvertTo-FieldXml`).
- **Dependencies.** PnP PowerShell at run time; none in CI (a fake PnP site).
- **Tests.** [tests/Deploy.Tests.ps1](../../microsoft-365/timesheet/tests/Deploy.Tests.ps1); `microsoft-365-timesheet` CI job.

### 17. Audit-log ingest (`services/audit_ingest/`)

- **Responsibility.** Poll Google Workspace Admin SDK Reports activity streams and write normalised events to BigQuery, as a Cloud Run Job ([docs/audit-ingest-spec.md](../audit-ingest-spec.md), [README](../../services/audit_ingest/README.md)).
- **Public interface.** [main.py](../../services/audit_ingest/main.py) `main()` configured by `GCP_PROJECT`, `RUNTIME_SA_EMAIL`, `IMPERSONATE_ADMIN`, `BQ_DATASET`, `BQ_EVENTS_TABLE`, `BQ_CHECKPOINT_TABLE`, `STREAMS` (default `login,token,admin,saml,drive`), `OVERLAP_MINUTES`, `LOOKBACK_HOURS`; [deploy.sh](../../services/audit_ingest/deploy.sh); separate [Dockerfile](../../services/audit_ingest/Dockerfile).
- **Internal structure.** `reports_client` (keyless domain-wide delegation through the IAM Credentials signer), `get_checkpoint`, `set_checkpoint`, `normalize`, `insert_events`, `poll_stream`; read-only scope `admin.reports.audit.readonly`.
- **Dependencies.** Pinned in [requirements.txt](../../services/audit_ingest/requirements.txt): `google-api-python-client` 2.149.0, `google-auth` 2.35.0, `google-cloud-bigquery` 3.26.0.
- **Tests.** `tests/test_audit_ingest.py` (module loaded with fakes).

### 18. Live smoke checks (`scripts/live_smoke.py`)

- **Responsibility.** Opt-in checks against real AI providers, a deployed gateway and MCP servers.
- **Public interface.** `check_providers`, `check_gateway`, `check_mcp`, `main()`; per-check `PASS`, `FAIL` or `SKIP`; run by [.github/workflows/live-smoke.yml](../../.github/workflows/live-smoke.yml) on manual dispatch with a typed confirmation.
- **Internal structure.** `describe` removes URLs and host names from error text before printing.
- **Dependencies.** Subsystems 2, 3 and 5; real credentials.
- **Tests.** None (it is itself a check).

### 19. Test suite (`tests/` and the timesheet test folders)

- **Responsibility.** Unit and integration tests with mocked platforms and providers.
- **Public interface.** Fixtures in [tests/conftest.py](../../tests/conftest.py) (`client`, `auth`, `fake_ai`, `store`, `fakes`, `FakeConnector`, `make_msg`) and fakes in [tests/core_fakes.py](../../tests/core_fakes.py) (`FakeGitHub`, `client`, `issue`, `repo_routes`); pytest configuration in `[tool.pytest.ini_options]` of [pyproject.toml](../../pyproject.toml).
- **Internal structure.** 32 `test_*.py` modules with 609 `def test_` functions (counted with `grep` at c05c406); PostgreSQL cases skip unless `TEST_DATABASE_URL` is set; Node tests (`node --test`) and a PowerShell test script for the timesheets.
- **Dependencies.** `pytest`, `pytest-cov`, `httpx` (dev extra).
- **Tests.** Run by the `test`, `postgres`, `google-workspace-timesheet` and `microsoft-365-timesheet` CI jobs. Pass status on master was not verified for this document.

### 20. Document collection (`docs/` and root documents)

- **Responsibility.** Product, setup, configuration, design and security documentation.
- **Public interface.** Design documents [docs/ARCHITECTURE.md](../ARCHITECTURE.md), [docs/ARCHITECTURE_V2.md](../ARCHITECTURE_V2.md) (and its Word rendering `docs/ARCHITECTURE_V2.docx`), [docs/DESIGN.md](../DESIGN.md), [docs/audit-ingest-spec.md](../audit-ingest-spec.md); setup and reference documents [docs/SYNCBRIDGE.md](../SYNCBRIDGE.md), [docs/NODES.md](../NODES.md), [docs/CONNECTORS.md](../CONNECTORS.md), [docs/CONFIGURATION.md](../CONFIGURATION.md), [docs/github-action.md](../github-action.md), [docs/github-app-setup.md](../github-app-setup.md), [docs/COMPARISON.md](../COMPARISON.md); root [README.md](../../README.md), [SECURITY.md](../../SECURITY.md), [CONTRIBUTING.md](../../CONTRIBUTING.md), [CHANGELOG.md](../../CHANGELOG.md); this set in `docs/architecture/`.
- **Internal structure.** Each design document is reconciled with this set in [README.md](README.md#in-repository-design-documents-and-local-adrs).
- **Dependencies.** None.
- **Tests.** None; markdownlint runs on this set only as a manual step ([README.md](README.md#how-to-keep-the-set-current)).

### 21. Packaging and deployment

- **Responsibility.** Build the Python distribution and the container image and describe deployments.
- **Public interface.** Distribution `esyncbridge-agents` 0.1.0 with five console scripts (`esyncbridge`, `esyncbridge-slack-bot`, `esyncbridge-node`, `syncbridge-graph-subscribe`, `syncbridge-gmail-watch`) and extras `dev` and `postgres` ([pyproject.toml](../../pyproject.toml)); image based on `python:3.12-slim`, user `app` (UID 10001), port 8000, data directory `/data` for the SQLite databases (the file header asks for a volume mount there), health check on `/healthz` ([Dockerfile](../../Dockerfile)); Render web service `esyncbridge-gateway` and worker `esyncbridge-slack` ([render.yaml](../../render.yaml)); configuration template [.env.example](../../.env.example).
- **Internal structure.** The image installs from `requirements.lock` and `requirements-build.lock` with `--require-hashes`, then installs the package with `--no-deps`.
- **Dependencies.** See [DEPENDENCY-GRAPH.md](DEPENDENCY-GRAPH.md).
- **Tests.** `docker` CI job builds and starts the image.

### 22. CI, release and repository governance (`.github/`, `.pre-commit-config.yaml`)

- **Responsibility.** Build, test, scan, release and route review.
- **Public interface.** Workflows `ci.yml`, `codeql.yml`, `release.yml`, `live-smoke.yml` (jobs in [EXECUTION-FLOW.md](EXECUTION-FLOW.md#build-test-and-release-flow)); [.github/dependabot.yml](../../.github/dependabot.yml); [.github/CODEOWNERS](../../.github/CODEOWNERS); issue templates and [PULL_REQUEST_TEMPLATE.md](../../.github/PULL_REQUEST_TEMPLATE.md); pre-commit hooks from `pre-commit-hooks` v6.0.0, `ruff-pre-commit` v0.17.6 and `gitleaks` v8.30.1 ([.pre-commit-config.yaml](../../.pre-commit-config.yaml)).
- **Internal structure.** `release.yml` calls `ci.yml` (`workflow_call`) before publishing.
- **Dependencies.** GitHub Actions; organisation CI policy in `.github` `governance/workflows.json`.
- **Tests.** Not applicable.

## Public interfaces

| Interface | Kind | Subsystem | Defined in |
| --- | --- | --- | --- |
| Gateway REST API (`/v1/...`, `/webhooks/...`, `/healthz`, `/metrics`) | HTTP, JSON | 1, 6 | `esyncbridge_agents/gateway/app.py`, `esyncbridge_agents/gateway/nodes_routes.py`, `esyncbridge_agents/adapters/` |
| SyncBridge REST API (`/sync/webhooks/{platform}`, `/sync/v1/...`) | HTTP, JSON | 9 | `syncbridge/app.py` |
| MCP server (`ask_agent`, `list_agents`, registry tools) | MCP over Streamable HTTP or stdio | 5 | `esyncbridge_agents/mcp_server.py` |
| MCP client configuration (`MCP_SERVERS`) | JSON | 5 | `esyncbridge_agents/mcp_client.py` |
| Console scripts | CLI | 6, 7, 11, 12 | `[project.scripts]` in [pyproject.toml](../../pyproject.toml) |
| GitHub Action inputs and outputs | Composite action | 13 | [action.yml](../../action.yml) |
| Inventory, plan, state and mapping JSON; timesheet CSV | Files | 12 | `esyncbridge_core/`; [docs/github-action.md](../github-action.md) "File formats" |
| Connector manifest | JSON Schema 2020-12 | 14 | `catalog/schema/connector-manifest.schema.json` |
| Agent definitions (`AGENTS_JSON`, `AGENTS_FILE`) | JSON | 2 | `esyncbridge_agents/agents.py` |
| Timesheet web app functions | Apps Script `google.script.run` | 15 | `google-workspace/timesheet/src/Code.js` |
| SharePoint provisioning | PowerShell script and JSON schema | 16 | `microsoft-365/timesheet/` |
| Configuration | Environment variables | all | [docs/CONFIGURATION.md](../CONFIGURATION.md), [.env.example](../../.env.example) |

No interface above is published as an organisation contract (EC01 to EC19) today; see [README.md](README.md#contracts-produced-and-consumed) for EC14.

## Extension points

| Extension | How | Reference |
| --- | --- | --- |
| New agent tool connector | Add a module under `esyncbridge_agents/connectors/`, call `register_connector`, decorate functions with `@tool(...)` (`writes=True` for write tools) | [docs/CONNECTORS.md](../CONNECTORS.md), `esyncbridge_agents/tools.py` |
| New chat platform | Subclass `Connector` in `syncbridge/connectors/base.py`, add the platform to `Platform` in `syncbridge/models.py` and to `default_connectors()` | `syncbridge/connectors/__init__.py` |
| New surface | Add an adapter with an `APIRouter` included in `create_app()`, or a `main()` worker added to `render.yaml` | [docs/ARCHITECTURE.md](../ARCHITECTURE.md) "Adding a surface" |
| New AI provider | Implement the `Provider` protocol and add it to `_PROVIDERS` in `providers/__init__.py` | `esyncbridge_agents/providers/base.py` |
| External tools | Configure `MCP_SERVERS`; tools appear as `<server>__<tool>` | `esyncbridge_agents/mcp_client.py` |
| Node runners | `NODE_RUNNERS` and `NODE_RUNNERS_JSON` on the node select built-in or custom argv templates containing `{prompt}` | `esyncbridge_agents/node_agent.py`, [docs/NODES.md](../NODES.md) |
| Custom channel agent | An object with `should_answer` and `answer(msg, author, later, reply_to)`; the engine detects the older signature (`_accepts_reply_to`) | `syncbridge/engine.py` |
| Database component | A module with `COMPONENT`, `TABLES` and `MIGRATIONS` calling `Database.migrate` | `syncbridge/db.py`, `esyncbridge_agents/nodes.py` |
| Connector manifest | Add a YAML file under `catalog/connectors/` that validates against the schema | `catalog/` |

## Current state

- Three Python packages share one distribution (`[tool.setuptools.packages.find]` in [pyproject.toml](../../pyproject.toml)); the container image installs only `esyncbridge_agents` and `syncbridge` ([Dockerfile](../../Dockerfile)).
- Every runtime surface is off until configured: SyncBridge (`SYNCBRIDGE_ENABLED`), nodes (`NODES_ENABLED`), channel agents (`AGENTS_ENABLED`), metrics (`METRICS_ENABLED`), write tools (`ALLOW_WRITE_TOOLS`) (`esyncbridge_agents/gateway/app.py`, `syncbridge/agents.py`, `esyncbridge_agents/tools.py`).
- Write tools exist in two connectors (`jira_add_comment`, `github_create_issue`); MCP-discovered tools count as write tools unless marked read-only (`register_server` in `esyncbridge_agents/mcp_client.py`).
- The agent runtime (named agents, multi-provider AI core, tool registry and MCP aggregation) is implemented here, not in eFlow, eAI or eVera, which the design names as agent-runtime homes (register J10; catalog cluster Agent/MCP). See Gaps.
- The catalog holds manifests for the Action and timesheet connectors only; the seven chat connectors and three tool connectors have no manifest (`catalog/connectors/`).

## Target state (v10.2.1)

- Each agent definition maps to the EC14 agent-manifest semantics: version, owner, model, tools, access rights, fresh and provenanced context, approval bound to arguments, durable state (contract index row EC14, where eSyncBridge-Agents is a listed producer; EI14).
- MCP and external agent adapters are versioned, preserve cancellation and task semantics, and never expand authority (register AO07, owner "eFlow/eSyncBridge-Agents").
- Notification and chat adapters deliver approved notifications without duplicates or loops, redact data and handle external outage (register K08 and S2-43); chat integration covers identities, retention, scoped channels and loop prevention (S2-41); the CRM connector uses scoped credentials and audit (S2-45).
- Every connector declares scoped permissions and credentials so that "scoped connector permissions" in the EI14 acceptance criteria can be verified (adoption map: "connector credential scoping not verified").
- Agents and connectors send proposals to the Z2 durable-workflow owner chosen in open decision OD-9 (flows F13 and F26) instead of acting as a second workflow authority (ADR-207 decisions 2 and 3).
- Components keep current home versus target owner recorded in `decisions/RATIFY-ADR-207.md` (ADR-207 ratification table).

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| Agent definitions do not carry the EC14 minimum semantics | `Agent` in `esyncbridge_agents/agents.py` has no version, owner, context-provenance or durable-state fields | EI14 ([eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30)) |
| Connector manifests cover only the Action and timesheet connectors | Five files in `catalog/connectors/`; no manifest for `syncbridge/connectors/` or `esyncbridge_agents/connectors/`; adoption map: "connector credential scoping not verified" | EI14 ([eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30)) |
| The agent runtime in this repository has no place in the design | Subsystems 2 to 5 implement named agents, a multi-provider AI core, a tool registry and MCP aggregation; register J10 (agent runtime) names "eFlow task runtime; eAI/eVera", the catalog cluster Agent/MCP names eVera/eFlow, and the Enterprise cluster names "eSyncBridge-Agents/eOffice" without a split | tracked in [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| MCP adapters are not versioned and carry no task or cancellation semantics | `ServerConfig` in `esyncbridge_agents/mcp_client.py` has no version field; calls are bounded by a timeout only (`_with_timeout`); register AO07 asks for versioned adapters that preserve cancellation and task semantics | tracked in [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| The nodes surface has no place in the design | `esyncbridge_agents/nodes.py`, `esyncbridge_agents/node_agent.py`, `esyncbridge_agents/gateway/nodes_routes.py` | [#9](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/9); EI30 ([.github#62](https://github.com/embeddedos-org/.github/issues/62)) |
| Timesheet and audit-ingest subsystems have no owner in the design | Subsystems 15, 16, 17 and `esyncbridge_core/timesheet.py` | EI33 ([.github#63](https://github.com/embeddedos-org/.github/issues/63)); [#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
