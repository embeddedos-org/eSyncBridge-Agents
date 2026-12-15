# eSyncBridge-Agents: Execution flow

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

## Entry points

| Entry point | Starts | Defined in |
| --- | --- | --- |
| `uvicorn esyncbridge_agents.gateway.app:app` | Gateway; SyncBridge at `/sync` when `SYNCBRIDGE_ENABLED`; node routes when `NODES_ENABLED`; MCP at `/mcp` | `esyncbridge_agents/gateway/app.py`; container `CMD` in [Dockerfile](../../Dockerfile) |
| `esyncbridge` | Repository Sync CLI (`inventory`, `plan`, `report`) | `esyncbridge_core/cli.py` |
| `action.yml` (composite) | `python -I esyncbridge_core/github_action.py` with inputs as `ESB_*` environment variables | [action.yml](../../action.yml) |
| `esyncbridge-slack-bot` | Slack Socket Mode worker | `esyncbridge_agents/adapters/slack_bot.py` |
| `esyncbridge-node` | Node agent on an operator machine | `esyncbridge_agents/node_agent.py` |
| `python -m esyncbridge_agents.mcp_server` | MCP server over stdio | `esyncbridge_agents/mcp_server.py` |
| `syncbridge-graph-subscribe`, `syncbridge-gmail-watch` | One-shot subscription helpers for Microsoft Graph and Gmail push | `syncbridge/connectors/msgraph.py`, `syncbridge/connectors/gmail.py` |
| `services/audit_ingest/main.py` | Audit-log poll run (Cloud Run Job per its README) | [services/audit_ingest/README.md](../../services/audit_ingest/README.md) |
| `scripts/live_smoke.py` | Opt-in live checks | [scripts/live_smoke.py](../../scripts/live_smoke.py) |

Background threads: the gateway re-checks external MCP servers every `MCP_REFRESH_SECONDS` (`create_app` in `esyncbridge_agents/gateway/app.py`), and SyncBridge starts a retry worker when the retry queue is enabled (`lifespan` in `syncbridge/app.py`).

## Main sequences

### Bridged message

```mermaid
sequenceDiagram
    participant P as Platform
    participant A as syncbridge/app.py
    participant C as Connector
    participant E as SyncEngine (engine.py)
    participant S as Store (store.py)
    participant D as Destination platform
    P->>A: POST /sync/webhooks/{platform}
    A->>C: handle_webhook (in thread pool)
    alt verification fails
        A-->>P: 401
    else verified
        A-->>P: acknowledge (status from connector)
        A->>E: background: handle(CanonicalMessage)
        E->>S: claim_origin
        alt already claimed
            E-->>E: duplicate, stop
        else new
            E->>S: targets_for(source)
            E->>D: send (up to 3 attempts)
            E->>S: link ids, record delivery or enqueue retry
        end
    end
```

### Agent chat with tools

```mermaid
sequenceDiagram
    participant U as Caller (REST, MCP, bot or channel)
    participant G as Gateway (gateway/app.py)
    participant AI as ai.ask (ai.py)
    participant PR as Provider + ToolRunner
    participant T as Tool (connector or MCP server)
    U->>G: POST /v1/chat (key or scoped key)
    G->>AI: turns, agent prompt, tool filter
    AI->>PR: run(model, tools allowed for the agent)
    loop until answer or MAX_TOOL_CALLS
        PR->>T: allowed tool call
        T-->>PR: result or error
    end
    PR-->>G: reply text
    G-->>U: ChatResponse
```

### Node task

```mermaid
sequenceDiagram
    participant R as Requester (API or !node in chat)
    participant G as Gateway (nodes.py)
    participant N as esyncbridge-node
    participant X as Runner command
    N->>G: POST /v1/node/register (pre-auth key)
    Note over G: pending until approved, unless auto-approve is set
    R->>G: POST /v1/nodes/{name}/tasks
    N->>G: GET /v1/node/poll (long-poll)
    G-->>N: task
    N->>X: argv without shell, timeout NODE_TASK_TIMEOUT
    X-->>N: output, exit code
    N->>G: POST /v1/node/tasks/{id}/result
    G-->>R: result (API) or durable chat follow-up
```

### Repository Sync in a workflow

```mermaid
sequenceDiagram
    participant W as Caller workflow
    participant AC as action.yml
    participant GA as github_action.py
    participant GH as api.github.com (GET only)
    W->>AC: uses: (read-only token)
    AC->>GA: python -I with ESB_* env
    GA->>GH: inventory requests
    GA-->>W: inventory.json, report.md, plan.json (dry run), outputs
```

## Build, test and release flow

| Workflow | Trigger | Jobs | Allowed by org CI policy? |
| --- | --- | --- | --- |
| [.github/workflows/ci.yml](../../.github/workflows/ci.yml) | push, pull_request, workflow_dispatch, workflow_call | `test` (ruff, mypy, pytest with 90 % coverage floor on 3.11 to 3.13), `postgres`, `action`, `google-workspace-timesheet`, `microsoft-365-timesheet`, `security` (`pip-audit`), `docker` (build and smoke test) | Yes (file name); it does not call the organisation workflow guard or approval gate |
| [.github/workflows/codeql.yml](../../.github/workflows/codeql.yml) | push and pull_request to master, weekly schedule, dispatch | CodeQL for Python and Actions | Yes |
| [.github/workflows/release.yml](../../.github/workflows/release.yml) | tag `v*.*.*` | Calls `ci.yml`; verifies tag on master, tag equals version in three `__init__.py` files and `pyproject.toml`, changelog section; builds sdist and wheel; publishes to PyPI by Trusted Publishing; builds and smoke-tests the image, pushes amd64 and arm64 with provenance and SBOM; creates the GitHub Release | Yes |
| [.github/workflows/live-smoke.yml](../../.github/workflows/live-smoke.yml) | workflow_dispatch with confirmation input | Runs `scripts/live_smoke.py` | No: the file name is not in `governance/workflows.json` |

```mermaid
flowchart LR
    PUSH["push or PR"] --> CI["ci.yml"]
    PUSH --> CQ["codeql.yml"]
    TAG["tag vX.Y.Z (none exist)"] --> REL["release.yml"]
    REL --> CI
    REL --> V["verify tag, version, changelog"]
    V --> B["build sdist + wheel"]
    B --> PYPI["PyPI (Trusted Publishing)"]
    V --> IMG["ghcr.io image + SBOM + provenance"]
    PYPI --> GHR["GitHub Release"]
    IMG --> GHR
    DISP["manual dispatch"] --> LS["live-smoke.yml (outside allowlist)"]
```

No tag exists, so `release.yml` has never run; release behaviour is described from the file only and is not verified.

## Place in the end-to-end flow

| Stage | Role of this repository | Source |
| --- | --- | --- |
| Stage 10: Operate | Optional enterprise connectors among the owning repositories; Z3 actor ("inference workers, agents, MCP adapters and connectors") | [end-to-end flow](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/end-to-end-flow.md#stage-10-operate-local-control-authority-trust-zones-observability) |
| Stage 12: Feedback and change | Optional routing of authorised incident and work items to customer tools; AI may draft issues and pull requests only | [end-to-end flow](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/end-to-end-flow.md#stage-12-feedback-and-change-issue-to-adr-to-plan) |
| Other stages | None | end-to-end flow |

The Repository Sync Action and its `/spend` timesheets read GitHub issues and pull requests, which is the material of stage 12, but the end-to-end flow does not name them.

## Current state

- Every runtime feature is off until configured (`config.env_bool` checks in `esyncbridge_agents/gateway/app.py`, `syncbridge/agents.py`, `esyncbridge_agents/nodes.py`).
- CI jobs exist for every deliverable in the tree except the audit-ingest image; their pass status on master was not verified for this document.
- No release has been published (no tags or GitHub releases; `CHANGELOG.md` `## [0.1.0] - TBD`).

## Target state (v10.2.1)

- Workflows limited to the organisation allowlist, with the workflow guard called from `ci.yml` and pull-request CI held until an approving review (`governance/workflows.json` in `.github`; issue [#6](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/6)).
- A first tagged release through `release.yml` (adoption map: "No tags yet").
- Releases carry the independent-tool release evidence of ADR-204: tag equals version, dry run, checksums, SBOM, provenance and signature (end-to-end flow, "Minimum path per release scope").
- In stage 10 and 12 flows, agents propose and humans decide; no agent path signs, releases or programs (ADR-205, ADR-207).

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| A workflow file outside the organisation allowlist, and no guard or approval gate | `.github/workflows/live-smoke.yml`; `ci.yml` has no `reusable-workflow-guard.yml` or `reusable-approval-gate.yml` call | [#6](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/6) |
| No tag and no release | GitHub API returns no tags or releases; `CHANGELOG.md` `## [0.1.0] - TBD` | [#8](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8) (adoption map key action) |
| Release outputs do not cover the full independent-tool evidence list | `release.yml` produces image SBOM and provenance and PyPI Trusted Publishing; it has no checksum file, dry-run or release-signature step, which the end-to-end flow lists for independent tool releases | [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
