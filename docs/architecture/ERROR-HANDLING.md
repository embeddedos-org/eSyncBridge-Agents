# eSyncBridge-Agents: Error handling

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

## Error model and codes

The repository uses HTTP status codes on its APIs, Python exception types inside, recorded status strings in its databases, and small integer exit codes on its command-line tools. It has no namespaced error-code catalogue.

| Layer | Errors | Defined in |
| --- | --- | --- |
| SyncBridge intake | `VerificationError` gives 401; malformed payload gives 400; unknown platform gives 404; unconfigured connector gives 503 | `syncbridge/app.py`, `syncbridge/connectors/base.py` |
| SyncBridge delivery | `DeliveryError(retryable, retry_after)`; recorded delivery statuses `delivered`, `skipped`, `queued`, `failed`, `expired` | `syncbridge/connectors/base.py`, `syncbridge/engine.py` |
| Engine result | `HandleResult.status`: `duplicate`, `agent`, `routed`, `no_route` | `syncbridge/engine.py` |
| Gateway | 401 (auth), 404 (unknown or hidden tool, agent or node), 422 (bad arguments), 429 (rate limit, with `Retry-After`), 502 (AI call failed) | `esyncbridge_agents/gateway/app.py`, `esyncbridge_agents/gateway/middleware.py`, `esyncbridge_agents/gateway/auth.py` |
| Tool calls | Errors and budget refusals are returned to the model as `{"error": ...}`, not raised | `ToolRunner` in `esyncbridge_agents/providers/base.py` |
| Agent connectors | `ConnectorError` with a readable message and an optional retry hint | `esyncbridge_agents/connectors/http.py` |
| Nodes | `NodeError(status, detail)`; task final states `done`, `failed`, `expired`, `cancelled` | `esyncbridge_agents/nodes.py` |
| Database | `IntegrityError`, `DatabaseConfigError`, `SchemaVersionError` | `syncbridge/db.py` |
| Repository Sync | `GitHubError`, `MappingError`, `StateError`, `InputError`; CLI exit 0 (success), 1 (GitHub or file error), 2 (input, mapping or state error) | `esyncbridge_core/cli.py`, `esyncbridge_core/github_action.py` |
| Live smoke | Per-check `PASS`, `FAIL` or `SKIP`; exit 1 if any check fails, otherwise 0 | `scripts/live_smoke.py` |

```mermaid
flowchart TD
    S["Connector send"] --> R{"result"}
    R -->|"ok"| DL["delivered"]
    R -->|"DeliveryError retryable, or ConnectionError"| B{"attempts left and wait within inline budget?"}
    B -->|"yes"| S
    B -->|"no, retry queue on"| Q["queued"]
    B -->|"no, retry queue off"| F["failed"]
    R -->|"DeliveryError not retryable"| F
    R -->|"other exception (post may have landed)"| F
    Q -->|"due, sent"| DL
    Q -->|"past SYNCBRIDGE_RETRY_HOURS"| EX["expired"]
    Q -->|"not retryable or ambiguous"| F
    C{"connector configured?"} -->|"no"| SK["skipped"]
```

## Timeouts and retries

| Where | Behaviour | Defined in |
| --- | --- | --- |
| Inline delivery | Up to 3 attempts with jittered exponential backoff; `Retry-After` honoured up to `SYNCBRIDGE_INLINE_RETRY_MAX_SECONDS` (default 5 s), longer waits go to the retry queue | `syncbridge/engine.py` |
| Retry queue | Backoff from 60 s doubling to at most 3600 s, never shorter than a `Retry-After` hint; rows leased so one instance handles each; expire after `SYNCBRIDGE_RETRY_HOURS` (default 24) | `syncbridge/engine.py`, `syncbridge/store.py` |
| Ambiguous outcomes | A read timeout or unexpected response is not retried, so a message that may have been posted is not posted twice; it is recorded as `failed` | `syncbridge/engine.py`, `esyncbridge_agents/connectors/http.py` |
| Agent connectors | 20 s default request timeout; one retry on 429 or 503 when the `Retry-After` hint fits `RETRY_AFTER_BUDGET_SECONDS`; other request exceptions are not retried | `esyncbridge_agents/connectors/http.py` |
| External MCP servers | Per-server timeout (default 30 s); one failing server does not block others | `esyncbridge_agents/mcp_client.py` |
| Tool budget | At most `MAX_TOOL_CALLS` (default 5) tool calls per answer | `esyncbridge_agents/ai.py`, `esyncbridge_agents/providers/base.py` |
| Node runs | `NODE_TASK_TIMEOUT` (default 900 s); on timeout the runner's process group is stopped and the task is reported as not successful | `esyncbridge_agents/node_agent.py` |
| Node follow-ups | Up to 5 attempts; a lease left by a stopped instance expires after `NODE_FOLLOWUP_LEASE_SECONDS` | `esyncbridge_agents/nodes.py` |
| GitHub reads | Rate-limit reset handling in the read-only client | `esyncbridge_core/github.py` |

## Pass, fail and not run (ADR-208)

ADR-208 says a timeout, missing tool, unavailable, skipped or stub result is never a pass. Today:

- A node run that times out returns a failure message (`run_task` in `esyncbridge_agents/node_agent.py`), so a timeout is not reported as success.
- A repository section the token cannot read is recorded under `unavailable` in the inventory instead of being presented as empty (`_collect` in `esyncbridge_core/inventory.py`); the run still exits 0, and the report states what is missing.
- `scripts/live_smoke.py` exits 0 when every configured check passes and the rest are `SKIP`; with no credentials at all it exits 0 with every check skipped. Its output is not an ADR-208 receipt.
- CI pass or fail is the GitHub job status of [.github/workflows/ci.yml](../../.github/workflows/ci.yml); no typed receipt separates pass, fail, blocked, not run, unsupported or cancelled.

## Recovery and rollback

- Schema migrations are append-only and run once under an advisory lock; a database written by newer code is refused (`migrate` and `SchemaVersionError` in `syncbridge/db.py`).
- The Repository Sync state file is written to a temporary file and swapped in, and a state file from a newer release is refused (`save_state` and `load_state` in `esyncbridge_core/state.py`).
- Repository Sync never applies a plan and never plans deletions (`esyncbridge_core/plan.py`), so there is nothing to roll back in a target.
- Node revocation cancels open tasks (`set_status` in `esyncbridge_agents/nodes.py`).
- Bridges can be disabled without deletion (`PATCH /sync/v1/bridges/{id}` in `syncbridge/app.py`).

## Logging

- Python `logging` throughout; level from `LOG_LEVEL` (`esyncbridge_agents/gateway/app.py`).
- Request-controlled values are reduced to a single bounded line before logging (`log_safe` in `syncbridge/logsafe.py`).
- Admin actions are audited with a key fingerprint derived by PBKDF2, not the key (`key_id` in `syncbridge/auth.py`; `Store.audit` in `syncbridge/store.py`).
- Delivery outcomes are counted in `syncbridge_deliveries_total` and exposed on `/metrics` when `METRICS_ENABLED` is set (`_record` in `syncbridge/engine.py`; `esyncbridge_agents/metrics.py`).

## Current state

The error model is per-layer and documented in code. Delivery outcomes, node task states and CLI exit codes are explicit. An outcome that may or may not have happened is recorded with the same `failed` status as a definite failure, with the exception text kept in the delivery log `error` column.

## Target state (v10.2.1)

- Request-bound outcomes distinguish received, authorised, accepted, executing, completed, rejected, expired and outcome unknown (end-to-end flow stage 10, "Outputs and artifacts"; EI14 acceptance "unknown outcomes").
- Stable, namespaced status and error codes with unknown-code handling, retryability and side effects (contract EC17, minimum semantics).
- Evidence produced by this repository follows ADR-208: skipped, unavailable and timed-out checks are never reported as a pass.
- No blind replay of side-effecting operations (EC14 negative tests; end-to-end flow stage 10 "Do not").

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| "Outcome unknown" is not a separate state | `_deliver` and `process_retries` in `syncbridge/engine.py` record ambiguous send results as `failed`; stage 10 and EI14 ask for a distinct unknown outcome | EI14 ([eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30)) |
| No EC17 namespaced status and error codes | Errors are HTTP statuses with free text, Python exception names and CLI exit codes 0, 1, 2 (`esyncbridge_core/cli.py`) | [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| An all-skipped live smoke run exits 0 | `main` in `scripts/live_smoke.py` returns 1 only when a check is `FAIL`; ADR-208 says skipped is never a pass | [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
