# eSyncBridge-Agents: Data flow

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

## Data objects and formats

The contract index lists eSyncBridge-Agents as an EC14 producer, but no EC14 schema exists and no format below implements it (see [README.md](README.md#contracts-produced-and-consumed)). All formats below are repository-local.

### Runtime objects (SyncBridge, agents, nodes)

| Object | Format and fields | Defined in | Crosses repository boundary? |
| --- | --- | --- | --- |
| Inbound platform event | Platform-specific JSON or form body, wrapped in `WebhookRequest(headers, query, body)`; the connector returns `WebhookResult(status, body, media_type, loaders)` | `syncbridge/connectors/base.py`, `syncbridge/connectors/*.py` | From customer platforms only |
| `CanonicalMessage` | Dataclass: `platform`, `channel_id`, `message_id`, `sender_id`, `text`, `sender_name`, `thread_id`, `subject`, `timestamp`, `kind` (`message` or `notification`), `has_attachments`, `aliases` | `syncbridge/models.py` | No |
| `OutboundMessage` | Dataclass: `text`, `author`, `source_label`, `thread_id`, `subject`; stored as JSON `payload` in `retry_queue` | `syncbridge/models.py`, `syncbridge/store.py` | To customer platforms |
| Bridge definition | `BridgeIn` (`name`, `endpoints` of `platform`, `channel_id`, `direction` in `both`, `send`, `receive`); seed list in `SYNCBRIDGE_BRIDGES_JSON` | `syncbridge/app.py`, `syncbridge/store.py` | No |
| Chat request and response | JSON `ChatRequest` (`messages[role, content]`, `use_tools`, `system_prompt`, `agent`) and `ChatResponse` (`reply`, `model`, `agent`) | `esyncbridge_agents/gateway/app.py` | From API callers; to remote gateways (`remote_ask_factory` in `syncbridge/agents.py`) |
| Agent definition | JSON list in `AGENTS_JSON` or `AGENTS_FILE`: `name`, `description`, `system_prompt`, `tools`, `channels`, `provider`, `model` | `esyncbridge_agents/agents.py` | No |
| MCP server configuration | JSON list in `MCP_SERVERS` or `MCP_SERVERS_FILE` (fields in [COMPONENT-DESIGN.md](COMPONENT-DESIGN.md#5-mcp-client-and-server-mcp_clientpy-mcp_serverpy)) | `esyncbridge_agents/mcp_client.py` | No |
| Tool call and outcome | `ToolCall(id, name, args)`; outcome `{"result": ...}` or `{"error": ...}`; MCP results capped at 20 000 characters | `esyncbridge_agents/providers/base.py`, `esyncbridge_agents/mcp_client.py` | To third-party APIs, AI providers and MCP servers |
| Node task | `TaskRequest` (prompt, runner); rows in `tasks` (prompt, runner, status, output, exit code, `reply_to`) | `esyncbridge_agents/gateway/nodes_routes.py`, `esyncbridge_agents/nodes.py` | To operator machines over HTTPS |
| Metrics | Prometheus text format 0.0.4 | `esyncbridge_agents/metrics.py` | To the operator's scraper |

### Repository Sync files (`esyncbridge_core/`)

| Object | Format and fields | Defined in | Crosses repository boundary? |
| --- | --- | --- | --- |
| Inventory | JSON, schema `esyncbridge-inventory` version 1: `tool` (name, version), `generated_at`, `api_host`, `api_requests`, `repositories[]` with sections, `summary`, `unavailable`, `truncated`, `incremental_since` | `build_inventory` in `esyncbridge_core/inventory.py`; [docs/github-action.md](../github-action.md) "File formats" | Written into the caller's workspace |
| Mapping | JSON, schema `esyncbridge-mapping` version 1: `target` (`name`, `type` in `TARGET_TYPES`), `source` (`states`, `bugs_only`, `include_bots`), `origin_label`, `fields`; `write_enabled: true` is rejected | `load_mapping` in `esyncbridge_core/plan.py`; [examples/github-action/mapping.jira.json](../../examples/github-action/mapping.jira.json) | Read from the caller's workspace |
| Dry-run plan | JSON, schema `esyncbridge-plan` version 1: `dry_run: true`, `target`, `generated_from`, `summary` (create, update, unchanged, orphaned), `operations[]` with `source_key`, `idempotency_key`, `fields`, `changed` | `build_plan` in `esyncbridge_core/plan.py` | Written into the caller's workspace |
| State | JSON, schema `esyncbridge-state` version 1: `repositories{}` (repository id, checkpoint `issues_updated_since`, `updated_at`), `mappings{}`; secret-like keys refused | `esyncbridge_core/state.py` | Kept by the caller |
| Timesheet | CSV columns `date`, `user`, `repository`, `issue`, `minutes`, `hours`, `note`, `url`, from `/spend` and `/time` comments | `to_csv` in `esyncbridge_core/timesheet.py` | Written into the caller's workspace |
| Reports | Markdown (`render_inventory`, `render_plan`), also appended to the job summary | `esyncbridge_core/report.py`, `esyncbridge_core/github_action.py` | Caller's workspace and job summary |
| Connector manifest | YAML validated by JSON Schema 2020-12 (`connector-manifest.schema.json`, version 1) | `catalog/` | No consumer outside this repository |

### Timesheet and audit deliverables

| Object | Format and fields | Defined in | Crosses repository boundary? |
| --- | --- | --- | --- |
| Google Workspace timesheet rows | Sheets `Settings`, `Employees`, `Projects`, `Entries` (`entry_id`, `employee`, `week_start`, `date`, `project`, `hours`, `note`, `status`, `updated_at`, `approver`, `decided_at`, `reason`), `Audit` (`timestamp`, `actor`, `action`, `subject`, `details`, `hash`) | `SHEETS` in `google-workspace/timesheet/src/Code.js` | Customer's spreadsheet |
| SharePoint timesheet lists | Six lists defined in `schema.json` | `microsoft-365/timesheet/schema.json` | Customer's SharePoint site |
| Audit event row | `event_uid` (dedup key), `source`, `ts`, `actor_email`, `actor_profile_id`, `ip_address`, `event_type`, `event_name`, `params_json`, `raw_json`, `ingested_at`; checkpoint table per stream | `normalize`, `set_checkpoint` in `services/audit_ingest/main.py` | To the customer's BigQuery project |

## Flow diagram

```mermaid
flowchart LR
    P["Platform webhook"] -->|"POST /sync/webhooks/{platform}"| V["Connector verify and normalise"]
    V --> C["CanonicalMessage"]
    C --> D{"claim_origin: seen before?"}
    D -->|"yes"| X["drop (duplicate)"]
    D -->|"no"| A{"agent trigger in allow-listed channel?"}
    A -->|"yes"| AG["syncbridge/agents.py to ai.ask or remote /v1/chat"]
    A -->|"no"| R["targets_for: route to mapped endpoints"]
    R --> S["Connector send"]
    S -->|"ok"| L["link ids + record delivery (metadata)"]
    S -->|"retryable failure"| Q["retry_queue (payload until expiry)"]
    S -->|"other failure"| F["record delivery: failed"]
    Q --> S
    AG --> S
```

```mermaid
flowchart LR
    T["GITHUB_TOKEN or customer App token"] --> GH["esyncbridge_core/github.py (GET only)"]
    GH --> INV["inventory.json"]
    INV --> PL["plan.json (dry run)"]
    MAP["mapping.json"] --> PL
    STATE["state.json (checkpoints)"] <--> INV
    INV --> REP["report.md and job summary"]
    INV --> TS["timesheet.csv"]
```

```mermaid
flowchart LR
    U["API caller, MCP client, bot or channel"] --> CH["POST /v1/chat or ask_agent"]
    CH --> AI["ai.ask: allowed tools for the agent"]
    AI --> PRV["provider SDK (model call)"]
    PRV -->|"tool call"| RUN["ToolRunner: allow-list + budget"]
    RUN --> TL["connector or MCP server"]
    TL -->|"result or error"| PRV
    PRV --> RP["reply text"]
    REQ["!node or POST /v1/nodes/{name}/tasks"] --> TQ["tasks table"]
    TQ -->|"long-poll"| ND["esyncbridge-node runner"]
    ND -->|"output, exit code"| TQ
    TQ -->|"reply_to follow-up"| CHAT["asking chat channel"]
```

## Persistence

| Store | Contents | Retention | Defined in |
| --- | --- | --- | --- |
| SyncBridge database (SQLite file `SYNCBRIDGE_DB_PATH`, or PostgreSQL via `DATABASE_URL`) | `bridges`, `bridge_endpoints`, `message_links`, `deliveries`, `retry_queue` (with `claimed_by`, `claimed_until` from migration 2), `audit`, `schema_migrations` | `message_links`, `deliveries` and `audit` rows purged after `SYNCBRIDGE_RETENTION_DAYS` (`purge_older_than`, checked at most hourly by `maybe_purge`); retry rows expire after `SYNCBRIDGE_RETRY_HOURS` (default 24) | `syncbridge/store.py`, `syncbridge/db.py` |
| Nodes database (`NODES_DB_PATH`, or PostgreSQL) | `nodes` (name, token hash, status, runners, hostname, created, last seen), `tasks` (prompt, runner, status, output, exit code, requested by, timings, follow-up columns) | Tasks deleted `NODE_TASK_RETENTION_HOURS` after they finish; unposted follow-ups kept up to `FOLLOWUP_GRACE` (86 400 s) longer | `esyncbridge_agents/nodes.py` |
| Node state file (`NODE_STATE_FILE`) | The node's own token | Until revoked or deleted | `esyncbridge_agents/node_agent.py` |
| Customer state file | Checkpoints and mappings | Owned by the caller | `esyncbridge_core/state.py` |
| Google Sheet (timesheet) | Entries and hash-chained audit rows; chain head in script properties | Customer policy; `locked_until` setting freezes closed periods | `google-workspace/timesheet/src/Code.js` |
| SharePoint lists (timesheet) | Lists from `schema.json` | Customer policy | `microsoft-365/timesheet/schema.json` |
| BigQuery dataset | Audit events and checkpoints | Customer policy | `services/audit_ingest/main.py` |
| Container volume `/data` | SQLite files | Operator policy | [Dockerfile](../../Dockerfile) |
| In-process memory | Tool registry, MCP sessions, rate-limit buckets, metrics series | Process lifetime | `esyncbridge_agents/tools.py`, `mcp_client.py`, `ratelimit.py`, `metrics.py` |

Schema migrations are versioned and append-only (`Migration` entries in `syncbridge/store.py` and `esyncbridge_agents/nodes.py`; `migrate` in `syncbridge/db.py`), share one `schema_migrations` table, and the database refuses a schema newer than the code (`SchemaVersionError` in `syncbridge/db.py`).

## Provenance and evidence records produced

| Record | Fields | ADR-205 / ADR-208 status |
| --- | --- | --- |
| Inventory JSON | Schema, version, tool name and version, generation time, API host and request count (`build_inventory` in `esyncbridge_core/inventory.py`) | Partial provenance; no artifact digest or source commit |
| Plan JSON | Schema, version, `dry_run`, target, `generated_from` (the inventory's generation time); per operation a SHA-256-derived idempotency key (`build_plan` in `esyncbridge_core/plan.py`) | Partial provenance; no digest of the input inventory |
| SyncBridge audit log | Actor fingerprint, action, detail, time (`Store.audit` in `syncbridge/store.py`) | Operational audit, not an ADR-208 receipt |
| Delivery log | Group id, platforms, status, attempts, error, time (`deliveries` table) | Operational log, not an ADR-208 receipt |
| Timesheet audit sheet | Hash chained to the previous row (`audit_`, `TS.auditHash`, `verifyAudit` in `google-workspace/timesheet/src/`) | Tamper-evident application log; not an organisation evidence record |
| Container image provenance and SBOM | `docker/build-push-action` with `provenance: mode=max` and `sbom: true` in [.github/workflows/release.yml](../../.github/workflows/release.yml) | Configured; never run, because no tag exists |
| CI results | GitHub job status only ([.github/workflows/ci.yml](../../.github/workflows/ci.yml)) | No EC06 test receipt is produced (EI28) |

## Flow-matrix rows

The baseline [flow matrix](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/baseline/flow-matrix.csv) rows this repository takes part in, as Z3 agent, MCP adapter and enterprise connector (end-to-end flow authority table: F13, F26, F28, F33). Forbidden flows F28 to F34 are listed with their required controls in [SECURITY-ARCHITECTURE.md](SECURITY-ARCHITECTURE.md#forbidden-flows-to-deny).

| Flow | Source to destination | Class | Required authority or constraint | Negative acceptance | This repository today |
| --- | --- | --- | --- | --- | --- |
| flow F26 | Z3 enterprise connector to Z2 workflowd | proposal/data, scoped adapter | Specific user rights and connector consent, no device commands | Unapproved recipient, channel or data scope | Not implemented: no interface to a Z2 workflow owner (OD-9 open). Related local controls: outbound mail only to allow-listed recipients (`recipients_for` in `syncbridge/connectors/email_common.py`), agents only in allow-listed channels (`AGENT_ALLOWED_CHANNELS`), routing only along configured bridges (`targets_for`) |
| flow F13 | Z3 agent/MCP adapter to Z2 workflowd | proposal, typed restricted tool API | Task, tool schema, budgets and caller identity | Injection, undeclared tool, cancel or restart | Not implemented as a flow to Z2. Related local controls: tool JSON schemas (`Tool.json_schema`), budget (`ToolRunner`, `MAX_TOOL_CALLS`), caller identity (`Principal` in `gateway/auth.py`), undeclared tools refused (`ToolRunner`); no cancel or restart semantics |
| flow F12 | Z2 state/context to Z3 agent | data, bounded authorized view | Data scope, access check at retrieval, redaction | Cross-tenant, stale or revoked source denied | Not implemented: no EoS context source is read |
| flow F33 | Z3 model worker to arbitrary network or device node | forbidden | DENY unless explicit separate provider or accelerator contract | Sandbox negative test | The repository runs no model worker; model calls go to the configured provider SDKs (`esyncbridge_agents/providers/`) |

```mermaid
flowchart LR
    subgraph Z3["Z3 (this repository)"]
        CON["Enterprise connectors (syncbridge/connectors/)"]
        AGT["Agents and MCP adapter (esyncbridge_agents/)"]
    end
    subgraph Z2["Z2 (owner OD-9, not implemented)"]
        WFD["workflowd"]
        CTX["state/context (eDB, planned)"]
    end
    CON -.->|"flow F26 (not implemented)"| WFD
    AGT -.->|"flow F13 (not implemented)"| WFD
    CTX -.->|"flow F12 (not implemented)"| AGT
```

## Current state

- Message bodies are kept only while a failed delivery waits in the retry queue; delivery and link rows hold identifiers and statuses (`syncbridge/store.py` module docstring and table definitions; [SECURITY.md](../../SECURITY.md) "Data at rest"). `SYNCBRIDGE_RETRY_QUEUE=false` keeps bodies off disk entirely.
- Node prompts and outputs are stored until `NODE_TASK_RETENTION_HOURS` after the task finishes (`esyncbridge_agents/nodes.py` module docstring).
- Repository Sync never writes to a provider: `esyncbridge_core/github.py` defines only GET requests, `esyncbridge_core/plan.py` always emits `dry_run: true`, and a mapping with `write_enabled: true` is rejected (`load_mapping`).
- The SyncBridge and nodes stores support several gateway instances on one PostgreSQL database (`tests/test_db_backends.py`; `postgres` job in `ci.yml`).
- No data flows between this repository and any EoS zone other than Z3 (no flow F12, F13 or F26 implementation).

## Target state (v10.2.1)

- Agent context is fresh and provenanced, and agent state is durable, as EC14 minimum semantics require (contract index row EC14; EI14 acceptance "context provenance").
- Enterprise connector and agent output reaches EoS only as typed proposals to the Z2 workflow owner (flows F26 and F13), with the negative acceptance of each row tested; context arrives only as a bounded authorized view (flow F12).
- Where outputs are used as evidence, they follow ADR-208: typed receipts that separate pass, fail, blocked, not run, unsupported and cancelled, with raw artifact digests (EC06 fields; EI28).
- Durable task and event storage follows the owners named by the design: durable workflow per OD-9, host events, tasks and provenance in eDB (ADR-207 decision 3).

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| Outputs carry no artifact digest or ADR-208 receipt fields | `build_inventory` and `build_plan` emit schema, tool version and timestamps only; CI produces no EC06 receipt | EI28 ([.github#61](https://github.com/embeddedos-org/.github/issues/61)); [#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| Repository-local durable state overlaps roles the design assigns elsewhere | Retry queue, node task queue and durable chat follow-ups live in this repository's own database (`syncbridge/store.py`, `esyncbridge_agents/nodes.py`); ADR-207 assigns durable workflow to OD-9 and host events, tasks and provenance to eDB | EI14 ([eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30)); OD-9 |
| No typed proposal interface to a Z2 workflow owner for flows F26 and F13 | The flow matrix and the authority table give this repository flows F13 and F26; connectors deliver straight to customer platforms (`syncbridge/engine.py`) and agents call tools directly (`esyncbridge_agents/providers/base.py`); the consumer is undecided (OD-9) | EI14 ([eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30)); OD-9 |
| The connector manifest has no row in the contract index | `catalog/schema/connector-manifest.schema.json` declares permissions, credentials, egress and write enablement per connector, which EI14 needs to verify "scoped connector permissions"; the contract index has no connector-manifest row and EI29's list does not name one | tracked in [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
