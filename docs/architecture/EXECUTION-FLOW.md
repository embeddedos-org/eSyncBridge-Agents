# eSyncBridge-Agents: Execution flow

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

## Entry points

| Entry point | Starts | Subsystem | Defined in |
| --- | --- | --- | --- |
| `uvicorn esyncbridge_agents.gateway.app:app` | Gateway; SyncBridge at `/sync` when `SYNCBRIDGE_ENABLED`; node routes when `NODES_ENABLED`; MCP at `/mcp` | 1 | `esyncbridge_agents/gateway/app.py`; container `CMD` in [Dockerfile](../../Dockerfile); `startCommand` in [render.yaml](../../render.yaml) |
| `esyncbridge` (also `python -m esyncbridge_core`) | Repository Sync CLI (`inventory`, `plan`, `report`) | 12 | `esyncbridge_core/cli.py`, `esyncbridge_core/__main__.py` |
| `action.yml` (composite) | `python -I esyncbridge_core/github_action.py` with inputs as `ESB_*` environment variables | 13 | [action.yml](../../action.yml) |
| `esyncbridge-slack-bot` (also `python -m esyncbridge_agents.adapters.slack_bot`) | Slack Socket Mode worker | 6 | `esyncbridge_agents/adapters/slack_bot.py`; Render worker `esyncbridge-slack` |
| `esyncbridge-node` | Node agent on an operator machine | 7 | `esyncbridge_agents/node_agent.py` |
| `python -m esyncbridge_agents.mcp_server` | MCP server over stdio | 5 | `esyncbridge_agents/mcp_server.py` |
| `syncbridge-graph-subscribe`, `syncbridge-gmail-watch` | One-shot subscription helpers for Microsoft Graph and Gmail push | 11 | `syncbridge/connectors/msgraph.py`, `syncbridge/connectors/gmail.py` |
| `services/audit_ingest/main.py` | Audit-log poll run (Cloud Run Job triggered by Cloud Scheduler, per its docstring) | 17 | [services/audit_ingest/README.md](../../services/audit_ingest/README.md), [deploy.sh](../../services/audit_ingest/deploy.sh) |
| Apps Script `doGet` and `google.script.run` calls | Timesheet web app | 15 | `google-workspace/timesheet/src/Code.js` |
| `Deploy-Timesheet.ps1` | SharePoint provisioning (interactive sign-in) | 16 | [microsoft-365/timesheet/Deploy-Timesheet.ps1](../../microsoft-365/timesheet/Deploy-Timesheet.ps1) |
| `scripts/live_smoke.py` | Opt-in live checks | 18 | [scripts/live_smoke.py](../../scripts/live_smoke.py) |

Background threads in the gateway process: `mcp-refresh` re-checks external MCP servers every `MCP_REFRESH_SECONDS` (minimum 30) when MCP servers are configured; `node-expiry` expires node tasks every 30 s when nodes are enabled (`create_app` in `esyncbridge_agents/gateway/app.py`); `syncbridge-retry` processes the retry queue every 30 s when the queue is on (`lifespan` in `syncbridge/app.py`).

```mermaid
flowchart TB
    START["uvicorn: create_app()"] --> LOAD["tools.load_all (connectors + MCP discovery)"]
    LOAD --> MCPB["build_server (MCP)"]
    MCPB --> MWI["GatewayMiddleware + RateLimits.from_env"]
    MWI --> ROUTES["/healthz, /metrics, /v1 routes"]
    ROUTES --> NQ{"NODES_ENABLED?"}
    NQ -->|"yes"| NRT["include node router"]
    NQ -->|"no"| WH
    NRT --> WH["include webhook routers"]
    WH --> SQ{"SYNCBRIDGE_ENABLED?"}
    SQ -->|"yes"| SBM["mount syncbridge.app at /sync: migrate, seed bridges, purge"]
    SQ -->|"no"| MCPM
    SBM --> MCPM["mount MCP app at / (API key)"]
    MCPM --> LIFE["lifespan: start mcp-refresh, node-expiry, syncbridge-retry threads"]
```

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

### Audit-log ingest run

```mermaid
sequenceDiagram
    participant SCH as Cloud Scheduler
    participant JOB as audit_ingest/main.py
    participant REP as Admin SDK Reports API
    participant BQ as BigQuery
    SCH->>JOB: start Cloud Run Job
    loop each stream in STREAMS
        JOB->>BQ: get_checkpoint(app)
        JOB->>REP: activities since checkpoint minus OVERLAP_MINUTES
        JOB->>BQ: insert_events (event_uid dedup)
        JOB->>BQ: set_checkpoint(app)
    end
```

## Build, test and release flow

| Workflow | Trigger | Jobs | Allowed by org CI policy? |
| --- | --- | --- | --- |
| [.github/workflows/ci.yml](../../.github/workflows/ci.yml) | push, pull_request, workflow_dispatch, workflow_call | `test` (`ruff check .`, `mypy`, `pytest --cov-fail-under=90` on 3.11, 3.12, 3.13), `postgres` (locked install, `pytest -rs` against a `postgres:17` service), `action` (runs `./` against this repository and checks outputs and a section subset), `google-workspace-timesheet` (`node --check`, `npm test`), `microsoft-365-timesheet` (PowerShell parse and `Deploy.Tests.ps1`), `security` (`pip-audit` on the project, both locks and `services/audit_ingest/requirements.txt`), `docker` (build, start, check `/healthz`, 200 with key and 401 without on `/v1/agents`, `/data` writable, `psycopg` importable) | Yes (file name); it does not call the organisation workflow guard or approval gate |
| [.github/workflows/codeql.yml](../../.github/workflows/codeql.yml) | push and pull_request to master, weekly schedule (Monday 04:27 UTC), dispatch | CodeQL `init` and `analyze` for `python` and `actions` | Yes |
| [.github/workflows/release.yml](../../.github/workflows/release.yml) | tag `v*.*.*` | `ci` (calls `ci.yml`); `verify` (tagged commit on master; tag equals `__version__` in three `__init__.py` files and `pyproject.toml`; non-empty dated `CHANGELOG.md` section exported as release notes); `build` (`python -m build`, `twine check --strict`); `publish-pypi` (Trusted Publishing, environment `pypi`, `id-token: write`); `image` (build and smoke-test, then push amd64 and arm64 to `ghcr.io` with provenance and SBOM); `github-release` (`gh release create --verify-tag`, pre-release for tags with a hyphen) | Yes |
| [.github/workflows/live-smoke.yml](../../.github/workflows/live-smoke.yml) | workflow_dispatch with a typed "run" confirmation | Locked install, then `scripts/live_smoke.py` | No: the file name is not in `governance/workflows.json` |

```mermaid
flowchart LR
    PUSH["push or PR"] --> CI["ci.yml (7 jobs)"]
    PUSH --> CQ["codeql.yml"]
    TAG["tag vX.Y.Z (none exist)"] --> REL["release.yml"]
    REL --> CI
    REL --> V["verify: on master, tag = version, changelog"]
    V --> B["build sdist + wheel"]
    B --> PYPI["PyPI (Trusted Publishing)"]
    V --> IMG["ghcr.io image + SBOM + provenance"]
    PYPI --> GHR["GitHub Release"]
    IMG --> GHR
    DISP["manual dispatch"] --> LS["live-smoke.yml (outside allowlist)"]
```

No tag exists, so `release.yml` has never run; release behaviour is described from the file only and is not verified.

## Place in the build DAG (diagram 05)

[`diagrams/05-build-dag.mmd`](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/diagrams/05-build-dag.mmd) draws the ebuild-driven build. This repository is an independent tool (ADR-204 release scope "independent tool or component"); it is built with `python -m build` and `docker build`, not through ebuild, and uses only the right-hand part of the DAG.

| Diagram 05 node | This repository | Status |
| --- | --- | --- |
| RES, HSI, ENV, FW, OS, ML, HGG, CAD | None (no firmware, image, model or hardware) | not applicable |
| VERIFY "Declared test suites + artifact manifests" | `ci.yml` jobs; no artifact manifest | partial |
| REL "Release candidate + SBOM + provenance" | `release.yml` `build`, `image` (SBOM and provenance for the image only) | partial (never run) |
| APPROVE "Independent review and signature" | No independent reviewer step and no release signature | not implemented (EI27) |
| LOCK "Published release + exact compatibility record" | Not in an embeddedos-stack lock | not applicable (optional component) |

```mermaid
flowchart LR
    VERIFY["VERIFY: ci.yml"] --> REL["REL: release.yml build + image (SBOM, provenance)"]
    REL -.->|"not implemented"| APPROVE["APPROVE: independent review + signature"]
    APPROVE -.->|"not applicable"| LOCK["LOCK: stack compatibility record"]
```

## Place in the update and feedback loop (diagram 07)

In [`diagrams/07-update-feedback.mmd`](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/diagrams/07-update-feedback.mmd) the repository's design role sits at the ISSUE node ("Triage + issue + org ADR + change-impact analysis"): end-to-end stage 12 names it for "optional routing to customer tools". It has no role in STAGE, COMP, TRIAL, COMMIT or REC (device update and recovery).

| Diagram 07 node | This repository | Status |
| --- | --- | --- |
| INC "Operate: observed incident or new requirement" | No input of EoS incident or health records (EC12) | not implemented |
| ISSUE | Work-item routing between GitHub and other trackers as dry-run plans (`esyncbridge_core/plan.py`); agent tools that read Jira, Salesforce and GitHub and, with `ALLOW_WRITE_TOOLS`, comment or create issues (`esyncbridge_agents/connectors/`) | partial |
| TEST, APPROVE | Its own CI and release only (see diagram 05) | partial |
| STAGE to REC | None | not applicable |

## Place in the qualification lanes (diagram 08)

| Diagram 08 node | Relevance | Status |
| --- | --- | --- |
| E0 "G0: inventory, contracts, ownership, security track EI15, claims EI16" | Inventory entry (EI01), owners (EI33, OD-7), claims in README (EI16), architecture set (EI17), typed results (EI28) | not implemented (gaps in [README.md](README.md#gaps)) |
| E2 "G3-G4" | Release-lane conformance (EI27, G4); zone placement of the nodes surface (EI30, G3) | not implemented |
| E5 "G9: profile expansion" | Entry into any profile only through EI14 containment | not implemented (no admission record) |
| REL "EI06: independent tools release" | EI06 covers ebuild-lane tools; this repository's release lane is EI27 | not applicable |

## Place in the end-to-end flow

| Stage | Role of this repository | Status | Source |
| --- | --- | --- | --- |
| Stage 10: Operate | Optional enterprise connectors among the owning repositories; Z3 actor ("inference workers, agents, MCP adapters and connectors"); outputs should be request-bound outcomes including "outcome unknown" | partial: connectors, agents and MCP exist; no flow F13 or F26 interface; no "outcome unknown" state ([ERROR-HANDLING.md](ERROR-HANDLING.md#gaps)) | [end-to-end flow](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/end-to-end-flow.md#stage-10-operate-local-control-authority-trust-zones-observability) |
| Stage 12: Feedback and change | "Optional routing to customer tools" among the owning repositories; `architecture.md` (feedback paragraph) adds that eSyncBridge-Agents "may route authorized incident and work items to customer tools"; AI may draft issues and pull requests only | partial: Repository Sync plans and agent tools route work items; no EC12 incident or support-record input | [end-to-end flow](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/end-to-end-flow.md#stage-12-feedback-and-change-issue-to-adr-to-plan) |
| Stages 1, 2, 4, 5, 7 (own release) | Independent-tool scope: native fixtures in `ci.yml`, one tag-triggered `release.yml` with tag equals version, dry run, checksums, SBOM, provenance and signature | partial: tag-equals-version, SBOM and provenance exist; dry run, checksums and signature do not | [end-to-end flow](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/end-to-end-flow.md#minimum-path-per-release-scope) |
| Stages 3, 6, 8, 9, 11 | None | not applicable | end-to-end flow |

The Repository Sync Action and its `/spend` timesheets read GitHub issues and pull requests, which is the material of stage 12, but the end-to-end flow does not name them.

## Current state

- Every runtime feature is off until configured (`config.env_bool` checks in `esyncbridge_agents/gateway/app.py`, `syncbridge/agents.py`, `esyncbridge_agents/nodes.py`).
- CI jobs exist for every deliverable in the tree except the audit-ingest image; their pass status on master was not verified for this document.
- No release has been published (no tags or GitHub releases; `CHANGELOG.md` `## [0.1.0] - TBD`, which the `verify` job would reject until a date is set).

## Target state (v10.2.1)

- Workflows limited to the organisation allowlist, with the workflow guard called from `ci.yml` and pull-request CI held until an approving review (`governance/workflows.json` in `.github`; issue [#6](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/6)).
- A first tagged release through `release.yml` (adoption map: "No tags yet") that meets EI27: one tag-triggered release path, tag equals the single version source, checksums, SBOM, provenance and an EC07 component manifest.
- Releases carry the independent-tool release evidence of the end-to-end flow: tag equals version, dry run, checksums, SBOM, provenance and signature (ADR-204, ADR-205).
- In stage 10, agent and connector output reaches EoS only as typed proposals to the Z2 workflow owner (flows F13 and F26); in stage 12, routing starts from authorised incident and work items (EC12) and AI only drafts issues and pull requests.
- Agents propose and humans decide; no agent path signs, releases or programs (ADR-205, ADR-207).

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| A workflow file outside the organisation allowlist, and no guard or approval gate | `.github/workflows/live-smoke.yml`; `ci.yml` has no `reusable-workflow-guard.yml` or `reusable-approval-gate.yml` call | [#6](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/6) |
| No tag and no release | GitHub API returns no tags or releases; `CHANGELOG.md` `## [0.1.0] - TBD` | [#8](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8) (adoption map key action) |
| Release outputs do not cover the full independent-tool evidence list | `release.yml` produces image SBOM and provenance and PyPI Trusted Publishing; it has no checksum file, dry-run, release-signature or EC07 manifest step | EI27 ([.github#60](https://github.com/embeddedos-org/.github/issues/60)); [#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| Stage 12 routing has no input of authorised incident or support records | End-to-end stage 12 names this repository for "optional routing to customer tools" and lists EC12 among the stage contracts; `architecture.md` (feedback paragraph) says it "may route authorized incident and work items to customer tools" next to the EC12 support ledger; no subsystem reads an EC12 record or any EoS incident record (`esyncbridge_core/`, `esyncbridge_agents/connectors/`) | tracked in [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
