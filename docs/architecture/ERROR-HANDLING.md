# eSyncBridge-Agents: Error handling

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

## Error model and codes

The repository uses HTTP status codes on its APIs, Python exception types inside, recorded status strings in its databases, and small integer exit codes on its command-line tools. It has no namespaced error-code catalogue (EC17).

### Exception types

| Exception | Raised for | Becomes | Defined in |
| --- | --- | --- | --- |
| `VerificationError` | Bad webhook signature, token, timestamp or `clientState` | HTTP 401 "Verification failed" | `syncbridge/connectors/base.py` |
| `DeliveryError(message, retryable, retry_after)` | Platform refused a send; `retry_after` from `Retry-After` (capped at 900 s by `parse_retry_after`) | Retry, retry queue or `failed` delivery | `syncbridge/connectors/base.py`, `syncbridge/retry_after.py` |
| `ConnectorError` | Tool connector upstream error or bad identifier | `{"error"}` to the model, or HTTP 502 on `/v1/tools/{name}` and the Jira and Salesforce webhooks | `esyncbridge_agents/connectors/http.py` |
| `NodeError(status, detail)` | Node registry rule (see node codes below) | HTTP `status` through `_call` in `gateway/nodes_routes.py` | `esyncbridge_agents/nodes.py` |
| `IntegrityError`, `DatabaseConfigError`, `SchemaVersionError` | Unique-key conflict; bad `DATABASE_URL` or missing driver; database written by newer code | Startup failure or handled conflict | `syncbridge/db.py` |
| `GitHubError(status, message, path)` | GitHub HTTP error, refused origin, rate limit beyond the wait budget, network error after retries | CLI exit 1 | `esyncbridge_core/github.py` |
| `MappingError`, `StateError`, `InputError` | Invalid mapping (including `write_enabled: true`), invalid or newer state file, invalid Action input | CLI or Action exit 2 | `esyncbridge_core/plan.py`, `esyncbridge_core/state.py`, `esyncbridge_core/github_action.py` |

### HTTP status codes

| Code | Where | Meaning | Defined in |
| --- | --- | --- | --- |
| 400 | SyncBridge webhook; Google Chat webhook; node routes | Malformed payload; empty prompt, prompt too long or starting with `-` (`check_prompt`) | `syncbridge/app.py`, `esyncbridge_agents/adapters/google_chat.py`, `esyncbridge_agents/nodes.py` |
| 401 | All authenticated routes; `/metrics` with `METRICS_TOKEN`; node token | Missing or wrong key, token or signature | `esyncbridge_agents/gateway/auth.py`, `syncbridge/auth.py`, `esyncbridge_agents/nodes.py` |
| 403 | `POST /v1/chat`; node routes | Scoped key tried to override the system prompt; node revoked | `esyncbridge_agents/gateway/app.py`, `esyncbridge_agents/nodes.py` |
| 404 | Gateway and SyncBridge | Unknown or hidden tool, unknown agent, unknown node or task, unknown platform, `/metrics` when disabled | `esyncbridge_agents/gateway/app.py`, `syncbridge/app.py`, `esyncbridge_agents/gateway/nodes_routes.py` |
| 409 | Node routes | Node name taken, node waiting for approval, node not active, task not in the expected state | `esyncbridge_agents/nodes.py` |
| 413 | SyncBridge webhook | Body larger than `MAX_WEBHOOK_BYTES` | `read_limited_body` in `syncbridge/app.py` |
| 422 | `/v1/tools/{name}`; request validation | Bad tool arguments; Pydantic validation | `esyncbridge_agents/gateway/app.py` |
| 429 | Every rate-limited route; node submit | Rate limit (with `Retry-After`); too many queued tasks for a node (`NODE_MAX_QUEUED`) | `esyncbridge_agents/gateway/middleware.py`, `esyncbridge_agents/nodes.py` |
| 502 | `/v1/chat`, `/v1/tools/{name}`, Jira and Salesforce webhooks | AI call or tool or upstream lookup failed (message only, no stack trace) | `esyncbridge_agents/gateway/app.py`, `esyncbridge_agents/adapters/` |
| 503 | SyncBridge webhook; adapters; node register | Connector not configured; `GOOGLE_CHAT_AUDIENCE` missing; no `NODE_AUTH_KEYS` | `syncbridge/app.py`, `esyncbridge_agents/adapters/`, `esyncbridge_agents/nodes.py` |

### Recorded statuses

| Record | Values | Defined in |
| --- | --- | --- |
| Delivery (`deliveries.status`) | `delivered`, `skipped`, `queued`, `failed`, `expired` | `_deliver`, `process_retries` in `syncbridge/engine.py` |
| Engine result (`HandleResult.status`) | `duplicate`, `agent`, `routed`, `no_route` | `syncbridge/engine.py` |
| Node task (`tasks.status`) | `queued`, `running`, then one of `done`, `failed`, `expired`, `cancelled` (`FINAL`) | `esyncbridge_agents/nodes.py` |
| Node follow-up (`tasks.followup`) | `pending`, `sending`, then sent or given up after `FOLLOWUP_MAX_ATTEMPTS` (5) | `esyncbridge_agents/nodes.py` |
| Tool outcome | `{"result": ...}` or `{"error": ...}` (budget refusal, tool not allowed, exception) | `ToolRunner` in `esyncbridge_agents/providers/base.py` |
| Inventory section | Present, or listed under `unavailable` with the reason, or under `truncated` | `_collect` in `esyncbridge_core/inventory.py` |
| Live smoke check | `PASS`, `FAIL`, `SKIP` | `record` in `scripts/live_smoke.py` |

### Exit codes

| Program | Codes | Defined in |
| --- | --- | --- |
| `esyncbridge` CLI | 0 success; 1 `GitHubError` or file error; 2 input, mapping or state error | `main` in `esyncbridge_core/cli.py` |
| Action (`github_action.py`) | 2 on `InputError`; otherwise the CLI code | `run` in `esyncbridge_core/github_action.py` |
| `esyncbridge-node` | 2 on bad configuration (`NODE_GATEWAY_URL`, `NODE_RUNNERS`, `NODE_TASK_TIMEOUT`, `NODE_OUTPUT_LIMIT`); with `--once`, 0 if a step succeeded and 1 otherwise | `main` in `esyncbridge_agents/node_agent.py` |
| `scripts/live_smoke.py` | 1 if any check is `FAIL`, otherwise 0 | `main` in `scripts/live_smoke.py` |
| `services/audit_ingest/main.py` | A stream that raises is printed as `[<stream>] ERROR` and the run continues; the process exit status does not reflect it | `main` in `services/audit_ingest/main.py` |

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
| Inline delivery | Up to 3 attempts with jittered exponential backoff (1 s, 2 s, stretched by up to 25 %); `Retry-After` honoured up to `SYNCBRIDGE_INLINE_RETRY_MAX_SECONDS` (default 5 s), longer waits go to the retry queue | `syncbridge/engine.py` |
| Retry queue | First retry after at least 60 s (`RETRY_BASE_DELAY`), then doubling to at most 3600 s (`RETRY_MAX_DELAY`), never shorter than a `Retry-After` hint; rows leased (`claimed_by`, `claimed_until`) so one instance handles each; expire after `SYNCBRIDGE_RETRY_HOURS` (default 24) | `syncbridge/engine.py`, `syncbridge/store.py` |
| Ambiguous outcomes | A read timeout or unexpected response is not retried, so a message that may have been posted is not posted twice; it is recorded as `failed` | `syncbridge/engine.py`, `esyncbridge_agents/connectors/http.py` |
| Platform HTTP calls | `HTTP_TIMEOUT` 15 s; Google certificate fetch `CERT_TIMEOUT` 10 s, cached `CERT_TTL` 3600 s | `syncbridge/connectors/base.py`, `syncbridge/connectors/google_certs.py` |
| Agent connectors | 20 s request timeout; one retry on 429 or 503 when the `Retry-After` hint fits `RETRY_AFTER_BUDGET_SECONDS` (3 s); other request exceptions are not retried | `esyncbridge_agents/connectors/http.py` |
| External MCP servers | Per-server timeout (default 30 s) enforced inside the coroutine; a server that is down is retried at most every 300 s and re-checked every `MCP_REFRESH_SECONDS`; one failing server does not block others | `esyncbridge_agents/mcp_client.py`, `esyncbridge_agents/gateway/app.py` |
| Tool budget | At most `MAX_TOOL_CALLS` (default 5) tool calls per answer; past the budget the model gets `BUDGET_NOTE` and calls are refused | `esyncbridge_agents/ai.py`, `esyncbridge_agents/providers/base.py` |
| Rate limits | Token buckets per caller and route class; refusal is 429 with `Retry-After` | `esyncbridge_agents/ratelimit.py`, `esyncbridge_agents/gateway/middleware.py` |
| Node runs | `NODE_TASK_TIMEOUT` (default 900 s); on timeout the runner's process group is stopped and the task is reported with "Timed out after ..." and `ok=False` | `run_task` in `esyncbridge_agents/node_agent.py` |
| Node queue | Unclaimed tasks expire after `NODE_TASK_TTL` (600 s), running tasks after `NODE_RUNNING_TIMEOUT` (3600 s); long-poll waits capped at `MAX_WAIT` (50 s) | `esyncbridge_agents/nodes.py`, `esyncbridge_agents/gateway/nodes_routes.py` |
| Node follow-ups | Up to 5 attempts; a lease left by a stopped instance expires after `NODE_FOLLOWUP_LEASE_SECONDS` | `esyncbridge_agents/nodes.py` |
| GitHub reads | 30 s timeout; network errors and 5xx retried up to 3 times with backoff; rate-limit waits up to 60 s, otherwise `GitHubError` | `esyncbridge_core/github.py` |
| Audit ingest | Each run re-reads `OVERLAP_MINUTES` (default 10) before the checkpoint; `event_uid` deduplicates | `services/audit_ingest/main.py` |

## Pass, fail and not run (ADR-208)

ADR-208 says a timeout, missing tool, unavailable, skipped or stub result is never a pass. Today:

- A node run that times out returns a failure (`ok=False` from `run_task` in `esyncbridge_agents/node_agent.py`), so a timeout is not reported as success; a runner that is not enabled or not installed also returns a failure.
- A repository section the token cannot read is recorded under `unavailable` in the inventory instead of being presented as empty (`_collect` in `esyncbridge_core/inventory.py`); the run still exits 0, and the report and stderr state what is missing. The plan skips repositories whose issues are unavailable and plans `orphaned` operations only after a complete read (`build_plan`).
- `scripts/live_smoke.py` exits 0 when every configured check passes and the rest are `SKIP`; with no credentials at all it exits 0 with every check skipped. Its output is not an ADR-208 receipt.
- `services/audit_ingest/main.py` continues after a failed stream and does not set a failing exit status for it.
- CI pass or fail is the GitHub job status of [.github/workflows/ci.yml](../../.github/workflows/ci.yml); PostgreSQL tests are skipped (`pytest -rs` reports them) when `TEST_DATABASE_URL` is unset, which is the case in the `test` job; no typed receipt separates pass, fail, blocked, not run, unsupported or cancelled.

## Recovery and rollback

- Schema migrations are append-only and run once under an advisory lock shared by all components; a database written by newer code is refused (`migrate` and `SchemaVersionError` in `syncbridge/db.py`).
- The Repository Sync state file is written to a temporary file and swapped in, a state file from a newer release is refused, and a repository whose id changed is refused instead of reusing its checkpoint (`save_state`, `load_state`, `record_checkpoint` in `esyncbridge_core/state.py`). Checkpoints move only after the inventory has been written (`cmd_inventory` in `esyncbridge_core/cli.py`).
- Repository Sync never applies a plan and never plans deletions (`esyncbridge_core/plan.py`), so there is nothing to roll back in a target.
- Node revocation cancels open tasks (`set_status` in `esyncbridge_agents/nodes.py`); state changes are conditional on the current status, so expiry, completion and revocation from different instances cannot overwrite each other.
- Bridges can be disabled without deletion (`PATCH /sync/v1/bridges/{id}` in `syncbridge/app.py`); an invalid `SYNCBRIDGE_BRIDGES_JSON` seeds nothing and is logged (`create_app` in `syncbridge/app.py`).
- The Google Workspace timesheet takes a script lock for every mutation, refuses changes on or before `locked_until`, and `verifyAudit` re-checks the audit hash chain (`google-workspace/timesheet/src/Code.js`).

## Logging

- Python `logging` throughout; level from `LOG_LEVEL` (`esyncbridge_agents/gateway/app.py`, `esyncbridge_agents/node_agent.py`).
- Request-controlled values are reduced to a single bounded line before logging (`log_safe` in `syncbridge/logsafe.py`); `scripts/live_smoke.py` removes URLs and host names from error text (`describe`).
- Admin actions are audited with a key fingerprint derived by PBKDF2, not the key (`key_id` in `syncbridge/auth.py`; `Store.audit` in `syncbridge/store.py`); agent answers in channels are audited as `agent.ask` (`_answer_with_agent` in `syncbridge/engine.py`).
- Delivery outcomes are counted in `syncbridge_deliveries_total`, AI calls in `ai_requests_total`, HTTP requests in `http_requests_total` and `http_request_duration_seconds`, refusals in `rate_limited_total`, all exposed on `/metrics` when `METRICS_ENABLED` is set (`syncbridge/engine.py`, `esyncbridge_agents/gateway/app.py`, `esyncbridge_agents/gateway/middleware.py`, `esyncbridge_agents/metrics.py`).
- The Apps Script manifest sends exceptions to Stackdriver (`exceptionLogging` in `google-workspace/timesheet/src/appsscript.json`).

## Current state

The error model is per-subsystem and documented in code. Delivery outcomes, node task states and CLI exit codes are explicit. An outcome that may or may not have happened is recorded with the same `failed` status as a definite failure, with the exception text kept in the delivery log `error` column. No error crosses into an EoS zone, because no EoS interface exists.

## Target state (v10.2.1)

- Request-bound outcomes distinguish received, authorised, accepted, executing, completed, rejected, expired and outcome unknown (end-to-end flow stage 10, "Outputs and artifacts"; EI14 acceptance "unknown outcomes").
- Stable, namespaced status and error codes with unknown-code handling, retryability and side effects (contract EC17, minimum semantics; negative test "success code on failure path").
- Evidence produced by this repository follows ADR-208: skipped, unavailable and timed-out checks are never reported as a pass (EI28).
- No blind replay of side-effecting operations (EC14 negative tests; end-to-end flow stage 10 "Do not"; register AO02 and K09 "replay-safe external operations").

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| "Outcome unknown" is not a separate state | `_deliver` and `process_retries` in `syncbridge/engine.py` record ambiguous send results as `failed`; stage 10 and EI14 ask for a distinct unknown outcome | EI14 ([eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30)) |
| No EC17 namespaced status and error codes | Errors are HTTP statuses with free text, Python exception names and exit codes 0, 1, 2 (`esyncbridge_core/cli.py`, `esyncbridge_agents/node_agent.py`) | [#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| An all-skipped live smoke run exits 0 | `main` in `scripts/live_smoke.py` returns 1 only when a check is `FAIL`; ADR-208 says skipped is never a pass | EI28 ([.github#61](https://github.com/embeddedos-org/.github/issues/61)); [#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| A failed audit-ingest stream does not fail the run | `main` in `services/audit_ingest/main.py` prints the error and continues; the job's status does not separate a partial run from a complete one | EI28 ([.github#61](https://github.com/embeddedos-org/.github/issues/61)) (related acceptance: no path returns success without doing the work) |
