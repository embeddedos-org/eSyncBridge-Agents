# eSyncBridge-Agents: Data flow

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

## Data objects and formats

No organisation contract (EC01 to EC19) is produced or consumed by this repository today (see [README.md](README.md#contracts-produced-and-consumed)). All formats below are repository-local.

| Object | Format | Defined in | Crosses repository boundary? |
| --- | --- | --- | --- |
| Inbound platform event | Platform-specific JSON or form body, verified per connector | `syncbridge/connectors/*.py`, `syncbridge/connectors/base.py` (`WebhookRequest`, `WebhookResult`) | From customer platforms only |
| `CanonicalMessage` | Python dataclass: platform, channel, message id, sender, text, thread, subject, timestamp, kind, attachment flag, aliases | `syncbridge/models.py` | No |
| `OutboundMessage` | Python dataclass: text, author, source label, mapped thread, subject | `syncbridge/models.py` | No |
| Bridge and endpoint mapping | Rows in `bridges` and `bridge_endpoints`; also `SYNCBRIDGE_BRIDGES_JSON` | `syncbridge/store.py` | No |
| Chat request and response | JSON (`ChatRequest`, `ChatResponse`) | `esyncbridge_agents/gateway/app.py` | From API callers |
| Agent definition | JSON list in `AGENTS_JSON` or `AGENTS_FILE` | `esyncbridge_agents/agents.py` | No |
| MCP server configuration | JSON list in `MCP_SERVERS` or `MCP_SERVERS_FILE` | `esyncbridge_agents/mcp_client.py` | No |
| Tool call and outcome | `ToolCall` and `{"result"}` or `{"error"}` dicts | `esyncbridge_agents/providers/base.py` | To third-party APIs and MCP servers |
| Node task | Rows in `nodes` and `tasks` (prompt, runner, status, output, exit code) | `esyncbridge_agents/nodes.py` | To operator machines over HTTPS |
| Inventory | JSON, schema `esyncbridge-inventory` version 1, with `tool`, `generated_at`, `api_host` | `esyncbridge_core/inventory.py`; [docs/github-action.md](../github-action.md) "File formats" | Written into the caller's workspace |
| Dry-run plan | JSON, schema `esyncbridge-plan` version 1, `dry_run: true`, operations with idempotency keys | `esyncbridge_core/plan.py` | Written into the caller's workspace |
| State | JSON, schema `esyncbridge-state` version 1, checkpoints and mappings, no credentials | `esyncbridge_core/state.py` | Kept by the caller |
| Timesheet | CSV from `/spend` comments | `esyncbridge_core/timesheet.py` | Written into the caller's workspace |
| Connector manifest | YAML validated by JSON Schema 2020-12 | `catalog/schema/connector-manifest.schema.json` | No consumer outside this repository |
| Audit events | Normalised rows inserted into BigQuery, with a checkpoint table | `services/audit_ingest/main.py` | To the customer's BigQuery project |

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

## Persistence

| Store | Contents | Retention | Defined in |
| --- | --- | --- | --- |
| SyncBridge database (SQLite file `SYNCBRIDGE_DB_PATH`, or PostgreSQL via `DATABASE_URL`) | `bridges`, `bridge_endpoints`, `message_links`, `deliveries`, `retry_queue`, `audit`, `schema_migrations` | `message_links`, `deliveries` and `audit` rows purged after `SYNCBRIDGE_RETENTION_DAYS` (`purge_older_than`); retry rows expire after `SYNCBRIDGE_RETRY_HOURS` | `syncbridge/store.py`, `syncbridge/db.py` |
| Nodes database (`NODES_DB_PATH`, or PostgreSQL) | `nodes` (token hash, status, runners), `tasks` (prompt, output, status) | Tasks deleted `NODE_TASK_RETENTION_HOURS` after they finish | `esyncbridge_agents/nodes.py` |
| Node state file (`NODE_STATE_FILE`) | The node's own token | Until revoked or deleted | `esyncbridge_agents/node_agent.py` |
| Customer state file | Checkpoints and mappings | Owned by the caller | `esyncbridge_core/state.py` |
| BigQuery dataset | Audit events and checkpoints | Customer policy | `services/audit_ingest/main.py` |
| Container volume `/data` | SQLite files | Operator policy | [Dockerfile](../../Dockerfile) |

Schema migrations are versioned and append-only (`Migration` entries in `syncbridge/store.py`; `migrate` in `syncbridge/db.py`), and the database refuses a schema newer than the code (`SchemaVersionError` in `syncbridge/db.py`).

## Provenance and evidence records produced

| Record | Fields | ADR-205 / ADR-208 status |
| --- | --- | --- |
| Inventory JSON | Schema, version, tool name and version, generation time, API host and request count (`build_inventory` in `esyncbridge_core/inventory.py`) | Partial provenance; no artifact digest, source commit or receipt fields |
| Plan JSON | Schema, version, `dry_run`, target, `generated_from` (the inventory's generation time) (`build_plan` in `esyncbridge_core/plan.py`) | Partial provenance; no digest |
| SyncBridge audit log | Actor fingerprint, action, detail, time (`Store.audit` in `syncbridge/store.py`) | Operational audit, not an ADR-208 receipt |
| Delivery log | Group id, platforms, status, attempts, error, time (`deliveries` table) | Operational log, not an ADR-208 receipt |
| Container image provenance and SBOM | Produced by `docker/build-push-action` with `provenance: mode=max` and `sbom: true` in [.github/workflows/release.yml](../../.github/workflows/release.yml) | Configured; never run, because no tag exists |
| CI results | GitHub job status only ([.github/workflows/ci.yml](../../.github/workflows/ci.yml)) | No EC06 test receipt is produced |

## Current state

- Message bodies are kept only while a failed delivery waits in the retry queue; delivery and link rows hold identifiers and statuses (`syncbridge/store.py` table definitions; [SECURITY.md](../../SECURITY.md) "Data at rest").
- Repository Sync never writes to a provider: `esyncbridge_core/github.py` defines only GET requests and `esyncbridge_core/plan.py` always emits `dry_run: true`.
- The SyncBridge and nodes stores support several gateway instances on one PostgreSQL database (`tests/test_db_backends.py`; `postgres` job in `ci.yml`).

## Target state (v10.2.1)

- Agent context is fresh and provenanced, and agent state is durable, as EC14 minimum semantics require (contract index row EC14; EI14 acceptance "context provenance").
- Where outputs are used as evidence, they follow ADR-208: typed receipts that separate pass, fail, blocked, not run, unsupported and cancelled, with raw artifact digests (EC06 fields).
- Durable task and event storage follows the owners named by the design: durable workflow per OD-9, host events, tasks and provenance in eDB (ADR-207 decision 3).

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| Outputs carry no artifact digest or ADR-208 receipt fields | `build_inventory` and `build_plan` emit schema, tool version and timestamps only; CI produces no EC06 receipt | [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| Repository-local durable state overlaps roles the design assigns elsewhere | Retry queue, node task queue and durable chat follow-ups live in this repository's own database (`syncbridge/store.py`, `esyncbridge_agents/nodes.py`); ADR-207 assigns durable workflow to OD-9 and host events, tasks and provenance to eDB | EI14 ([eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30)); OD-9 |
