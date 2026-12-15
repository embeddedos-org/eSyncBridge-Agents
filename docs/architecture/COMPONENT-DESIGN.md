# eSyncBridge-Agents: Component design

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

## Component table

The owner column records the only owner the repository declares: [.github/CODEOWNERS](../../.github/CODEOWNERS) assigns every path to one maintainer account. No component has a separate owner or backup.

| Component | Path | Responsibility | Owner |
| --- | --- | --- | --- |
| Gateway | `esyncbridge_agents/gateway/app.py` | FastAPI app: `/healthz`, `/metrics`, `/v1/connectors`, `/v1/tools`, `/v1/agents`, `/v1/mcp-servers`, `/v1/chat`; mounts webhooks, nodes, `/sync` and `/mcp` | CODEOWNERS (single) |
| Gateway auth | `esyncbridge_agents/gateway/auth.py` | Full keys (`AGENT_API_KEYS`), scoped keys (`AGENT_SCOPED_KEYS`), shared-secret webhooks, MCP key middleware | CODEOWNERS (single) |
| Gateway middleware and rate limits | `esyncbridge_agents/gateway/middleware.py`, `esyncbridge_agents/ratelimit.py` | Per-caller token buckets by route class; HTTP metrics | CODEOWNERS (single) |
| Metrics | `esyncbridge_agents/metrics.py` | In-process Prometheus registry and text exposition | CODEOWNERS (single) |
| AI core | `esyncbridge_agents/ai.py` | `ask()`: the single entry point to a model; selects allowed tools and provider | CODEOWNERS (single) |
| Providers | `esyncbridge_agents/providers/` | Tool-calling loops for Gemini, Anthropic, OpenAI and OpenAI-compatible servers; shared `ToolRunner` (allow-list and `MAX_TOOL_CALLS` budget) in `providers/base.py` | CODEOWNERS (single) |
| Agents | `esyncbridge_agents/agents.py` | Named agents from `AGENTS_JSON` or `AGENTS_FILE`: prompt, tool globs, channels, provider, model | CODEOWNERS (single) |
| Tool registry | `esyncbridge_agents/tools.py` | Registers connector tools and MCP-discovered tools; filters by configured connectors and the write opt-in | CODEOWNERS (single) |
| Agent connectors | `esyncbridge_agents/connectors/` (`jira.py`, `salesforce.py`, `github.py`, `http.py`) | Thin REST clients registered as tools; `http.py` gives timeouts and `Retry-After` handling | CODEOWNERS (single) |
| MCP client | `esyncbridge_agents/mcp_client.py` | Discovers tools on external MCP servers (HTTP or stdio), pooled sessions, periodic refresh | CODEOWNERS (single) |
| MCP server | `esyncbridge_agents/mcp_server.py` | Exposes `ask_agent`, `list_agents` and registry tools over Streamable HTTP (`/mcp`) or stdio | CODEOWNERS (single) |
| Adapters | `esyncbridge_agents/adapters/` | Slack Socket Mode bot, Google Chat webhook, Jira and Salesforce webhooks | CODEOWNERS (single) |
| Nodes (gateway side) | `esyncbridge_agents/nodes.py`, `esyncbridge_agents/gateway/nodes_routes.py` | Node registry, task queue, approval, revocation, durable chat follow-ups | CODEOWNERS (single) |
| Node agent | `esyncbridge_agents/node_agent.py` | `esyncbridge-node`: long-polls the gateway and runs configured coding-agent commands | CODEOWNERS (single) |
| SyncBridge app | `syncbridge/app.py` | Webhook intake, bridge admin API, activity, audit and retry-queue views, retry worker thread | CODEOWNERS (single) |
| Sync engine | `syncbridge/engine.py` | Dedup, optional agent answer, routing, thread mapping, delivery with retries, linking and logging | CODEOWNERS (single) |
| Store and database | `syncbridge/store.py`, `syncbridge/db.py` | SQLite or PostgreSQL backend, versioned migrations, retention purge | CODEOWNERS (single) |
| Chat connectors | `syncbridge/connectors/` | One `Connector` subclass per platform (`base.py` defines the interface) | CODEOWNERS (single) |
| Channel agents | `syncbridge/agents.py` | `!ask`, `!<agent>` and `!node` handling in allow-listed channels; local or remote agent backend | CODEOWNERS (single) |
| Repository Sync core | `esyncbridge_core/` | Read-only GitHub client, inventory, dry-run planner, state file, timesheet, reports, CLI and Action entry point | CODEOWNERS (single) |
| Connector catalog | `catalog/schema/connector-manifest.schema.json`, `catalog/connectors/*.yaml` | JSON Schema and five manifests (GitHub inventory, GitHub issues plan, GitHub, Google Workspace and Microsoft 365 timesheets) | CODEOWNERS (single) |
| Google Workspace timesheet | `google-workspace/timesheet/src/` | Apps Script web app (`Code.js`, `Logic.js`, `Index.html`) | CODEOWNERS (single) |
| Microsoft 365 timesheet | `microsoft-365/timesheet/` | `Deploy-Timesheet.ps1` driven by `schema.json` | CODEOWNERS (single) |
| Audit ingest | `services/audit_ingest/main.py` | Admin SDK Reports poller to BigQuery with checkpoints | CODEOWNERS (single) |
| Live smoke | `scripts/live_smoke.py` | Opt-in checks against real providers, a deployed gateway and MCP servers | CODEOWNERS (single) |

## Public interfaces

| Interface | Kind | Defined in |
| --- | --- | --- |
| Gateway REST API (`/v1/...`, `/webhooks/...`) | HTTP, JSON | `esyncbridge_agents/gateway/app.py`, `esyncbridge_agents/gateway/nodes_routes.py`, `esyncbridge_agents/adapters/` |
| SyncBridge REST API (`/sync/webhooks/{platform}`, `/sync/v1/...`) | HTTP, JSON | `syncbridge/app.py` |
| MCP server | MCP over Streamable HTTP or stdio | `esyncbridge_agents/mcp_server.py` |
| Console scripts `esyncbridge`, `esyncbridge-slack-bot`, `esyncbridge-node`, `syncbridge-graph-subscribe`, `syncbridge-gmail-watch` | CLI | `[project.scripts]` in [pyproject.toml](../../pyproject.toml) |
| GitHub Action inputs and outputs | Composite action | [action.yml](../../action.yml) |
| Inventory, plan and state JSON (`esyncbridge-inventory`, `esyncbridge-plan`, `esyncbridge-state`, each version 1) | Files | `esyncbridge_core/inventory.py`, `esyncbridge_core/plan.py`, `esyncbridge_core/state.py`; described in [docs/github-action.md](../github-action.md) |
| Connector manifest | JSON Schema 2020-12 | `catalog/schema/connector-manifest.schema.json` |
| Configuration | Environment variables | [docs/CONFIGURATION.md](../CONFIGURATION.md), [.env.example](../../.env.example) |

## Component diagram

```mermaid
flowchart TB
    subgraph Surfaces
        REST["Gateway REST (gateway/app.py)"]
        MCPS["MCP server (mcp_server.py)"]
        BOTS["Adapters: Slack, Google Chat, Jira, Salesforce"]
        SBAPP["SyncBridge app (syncbridge/app.py)"]
        NR["Node routes (gateway/nodes_routes.py)"]
    end
    subgraph AgentCore["Agent core"]
        AG["agents.py"]
        AI["ai.ask (ai.py)"]
        PR["providers/ + ToolRunner"]
        TR["tools.py registry"]
        CONN["connectors/ (Jira, Salesforce, GitHub)"]
        MCPC["mcp_client.py"]
    end
    subgraph Sync["SyncBridge"]
        ENG["engine.py"]
        CH["syncbridge/agents.py"]
        SC["syncbridge/connectors/"]
        ST["store.py + db.py"]
    end
    NODES["nodes.py registry"]
    CORE["esyncbridge_core (Action and CLI)"]
    REST --> AG --> AI --> PR --> TR
    MCPS --> TR
    BOTS --> AI
    TR --> CONN
    TR --> MCPC
    SBAPP --> SC
    SBAPP --> ENG --> ST
    ENG --> SC
    ENG --> CH
    CH --> AI
    CH --> NODES
    NR --> NODES
    CORE -.->|"no import of agent core or SyncBridge"| AI
```

`esyncbridge_core/` imports only the standard library and its own modules ([esyncbridge_core/__init__.py](../../esyncbridge_core/__init__.py) docstring); the Action runs it with `python -I` (`action.yml`, `esyncbridge_core/github_action.py`).

## Extension points

| Extension | How | Reference |
| --- | --- | --- |
| New agent tool connector | Add a module under `esyncbridge_agents/connectors/`, call `register_connector`, decorate functions with `@tool(...)` (`writes=True` for write tools) | [docs/CONNECTORS.md](../CONNECTORS.md), `esyncbridge_agents/tools.py` |
| New chat platform | Subclass `Connector` in `syncbridge/connectors/base.py` and add it to `syncbridge/connectors/__init__.py` and `syncbridge/models.py` `Platform` | `syncbridge/connectors/base.py` |
| New surface | Add an adapter with an `APIRouter` or a `main()` worker | [docs/ARCHITECTURE.md](../ARCHITECTURE.md) "Adding a surface" |
| New AI provider | Implement the `Provider` protocol and register it in `providers/__init__.py` | `esyncbridge_agents/providers/base.py` |
| External tools | Configure `MCP_SERVERS`; tools appear as `<server>__<tool>` | `esyncbridge_agents/mcp_client.py` |
| Node runners | `NODE_RUNNERS` on the node selects built-in or custom command templates | `esyncbridge_agents/node_agent.py`, [docs/NODES.md](../NODES.md) |
| Connector manifest | Add a YAML file under `catalog/connectors/` that validates against the schema (checked in `tests/test_core_cli_action.py`) | `catalog/` |

## Current state

- Three Python packages share one distribution (`[tool.setuptools.packages.find]` in [pyproject.toml](../../pyproject.toml)): `esyncbridge_agents`, `syncbridge` and `esyncbridge_core`. The container image installs only the first two ([Dockerfile](../../Dockerfile) `COPY` lines).
- Agent definitions carry name, description, system prompt, tool globs, channels, provider and model (`Agent` dataclass in `esyncbridge_agents/agents.py`).
- Write tools exist in two connectors (`jira_add_comment` in `connectors/jira.py`, `github_create_issue` in `connectors/github.py`) and are offered only when `ALLOW_WRITE_TOOLS` is on (`tools.available` in `esyncbridge_agents/tools.py`).
- The catalog holds manifests for the Action and timesheet connectors only; nothing in the Python packages reads `catalog/` at runtime (only `tests/test_core_cli_action.py` refers to it).

## Target state (v10.2.1)

- Each agent definition maps to the EC14 agent manifest semantics: version, owner, model, tools, access rights, fresh and provenanced context, approval bound to arguments and durable state (contract index row EC14; EI14).
- Every connector declares scoped permissions and credentials, so that "scoped connector permissions" in the EI14 acceptance criteria can be verified; the adoption map lists connector credential scoping as not verified.
- Durable execution of agent tasks follows the owner chosen in open decision OD-9 (eFlow or a new gateway workflow owner); this repository does not become a second workflow authority (ADR-207 decision 3).
- Components keep current home versus target owner recorded in `decisions/RATIFY-ADR-207.md` (ADR-207 ratification table).

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| Agent definitions do not carry the EC14 minimum semantics | `Agent` in `esyncbridge_agents/agents.py` has no version, owner, context-provenance or durable-state fields; EC14 minimum semantics list them | EI14 ([eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30)) |
| Connector manifests cover only the Action and timesheet connectors | `catalog/connectors/` has five YAML files; the seven chat connectors in `syncbridge/connectors/` and three tool connectors in `esyncbridge_agents/connectors/` have no manifest; adoption map: "connector credential scoping not verified" | EI14 ([eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30)) |
| The contract index does not name this repository for EC14 | `contract-index.csv` row EC14 lists producers eFlow, eVera, eDB and consumers eSec and gateway units; EI14 (`contract_refs: EC14`) names eSyncBridge-Agents as co-owner | fixed in embeddedos-org/.github#44 (EC14 producers) |
