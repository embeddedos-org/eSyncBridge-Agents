# eSyncBridge-Agents: System overview

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

## Purpose and scope

eSyncBridge-Agents is a self-hosted Python service and tool set for workplace integration. At c05c406 it contains five deliverables, built from 22 subsystems ([COMPONENT-DESIGN.md](COMPONENT-DESIGN.md#component-table)):

| Deliverable | What it does | Where | Subsystems |
| --- | --- | --- | --- |
| SyncBridge | Two-way message sync between mapped channels on Slack, Microsoft Teams, Google Chat, Webex, Zoom Team Chat, Outlook and Gmail | `syncbridge/`, `syncbridge/connectors/` | 9, 10, 11 |
| Agent core and gateway | Named AI agents with per-agent tool allow-lists and AI providers (Gemini, Claude, OpenAI, OpenAI-compatible), exposed through a FastAPI gateway, an MCP server, Slack and Google Chat bots, Jira and Salesforce webhooks, and "nodes" that run coding-agent command-line tools on operator-owned machines | `esyncbridge_agents/` | 1 to 8 |
| Repository Sync (GitHub Action and CLI) | Read-only GitHub inventory, dry-run sync plans, Markdown reports and `/spend` timesheets, using only the Python standard library | `esyncbridge_core/`, `action.yml`, `examples/github-action/`, `catalog/` | 12, 13, 14 |
| Organisation timesheets | A Google Workspace Apps Script timesheet and a Microsoft 365 SharePoint provisioning script | `google-workspace/timesheet/`, `microsoft-365/timesheet/` | 15, 16 |
| Audit-log ingest | Optional Google Workspace Admin SDK Reports poller writing to BigQuery | `services/audit_ingest/` | 17 |

In the EoS v10.2.1 design the repository is the optional external agent and connector bridge (adoption map), placed at layer L8 as "optional eSyncBridge-Agents" and in zone Z3 for agents and connectors (end-to-end flow, cross-stage authority table). Its design roles in the end-to-end flow are optional enterprise connectors in stage 10 and optional routing of authorised incidents and work items to customer tools in stage 12. The capability register names it as co-owner of K08 and S2-43 (notification adapters), S2-41 (chat adapter), S2-45 (CRM connector) and AO07 (versioned MCP and external agent adapters); the contract index names it as an EC14 producer ([README.md](README.md#design-flow-traceability)).

### Where the design places each deliverable

| Deliverable | Design placement | Status of the placement |
| --- | --- | --- |
| SyncBridge | Enterprise cluster; K08, S2-41, S2-43; stage 10; flow F26 producer | Placed; flow F26 interface not implemented |
| Agent core, MCP and adapters | L8 optional; AO07; EC14 producer; stage 10 | Partly placed: the agent runtime overlaps register J10 and the Agent/MCP cluster homes (gap in [COMPONENT-DESIGN.md](COMPONENT-DESIGN.md#gaps)) |
| Nodes | None | Not placed: EI30, [#9](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/9) |
| Repository Sync | Stage 12 "routing of authorised work items to customer tools" (closest role) | Partly placed: the end-to-end flow does not name the Action |
| Timesheets and audit ingest | None | Not placed: EI33 |

## Out of scope

- Any path to EoS device control, HAL, actuators, boot, update or signing. The repository has no MQTT, eIPC, serial-port, HAL or actuator code (a case-insensitive search of tracked `*.py` files for these terms at c05c406 matches only database "serialize" and `BIGSERIAL` text), and the design forbids such a path for Z3 (ADR-207 decision 2; flows F28 and F30).
- A publisher-operated hosted service. [docs/ARCHITECTURE_V2.md](../ARCHITECTURE_V2.md) states that EmbeddedOS does not operate a shared production backend; [architecture.md](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/architecture.md) lists "shared all-tenant credentials" and "mandatory central hosted server" as not owned by this repository.
- Release review or signing of EoS components, and automated installs (end-to-end flow stage 12: "Humans decide; AI may draft issues and pull requests only").
- Durable gateway workflow: the owner is open decision OD-9 (eFlow or a new owner), not this repository (ADR-207 decision 3).

## Context diagram

```mermaid
flowchart LR
    subgraph Customer["Customer organisation (outside EoS zones)"]
        CHAT["Chat and mail platforms (Slack, Teams, Google Chat, Webex, Zoom, Outlook, Gmail)"]
        SAAS["Work tools (Jira, Salesforce, GitHub)"]
        AI["AI providers or local OpenAI-compatible server"]
        MCPX["External MCP servers and MCP clients"]
        NODE["Operator machines running esyncbridge-node"]
        GHA["GitHub Actions runner"]
        GWS["Google Workspace, BigQuery, SharePoint"]
    end
    subgraph ESB["eSyncBridge-Agents (L8 optional, Z3)"]
        GW["Gateway: esyncbridge_agents/gateway/app.py"]
        SB["SyncBridge: syncbridge/app.py"]
        CORE["Repository Sync: esyncbridge_core/"]
        TSH["Timesheets and audit ingest"]
    end
    CHAT -->|"signed webhooks"| SB
    SB -->|"deliver copies"| CHAT
    GW -->|"tool calls"| SAAS
    GW -->|"model calls"| AI
    GW <-->|"MCP client and server"| MCPX
    NODE -->|"outbound long-poll"| GW
    GHA -->|"runs action.yml"| CORE
    CORE -->|"read-only REST"| SAAS
    TSH --> GWS
    subgraph EOS["EoS zones"]
        WF["Z2 durable workflow (owner OD-9, not implemented)"]
        CTRL["Z0 to Z1 device, trust, audit"]
    end
    GW -.->|"target: flows F13, F26"| WF
    ESB -.->|"no interface"| CTRL
```

## Deployment or build targets

| Target | Artifact | Defined in |
| --- | --- | --- |
| Container image (gateway, agents, SyncBridge) | `python:3.12-slim` based image, non-root user, port 8000, `/data` volume | [Dockerfile](../../Dockerfile) |
| Python package `esyncbridge-agents` 0.1.0 | sdist and wheel with five console scripts | [pyproject.toml](../../pyproject.toml) |
| GitHub Action "eSyncBridge Repository Sync" | Composite action at the repository root | [action.yml](../../action.yml) |
| Organisation workflow templates | Three templates for the Action | [examples/github-action/workflow-templates/](../../examples/github-action/workflow-templates/esyncbridge-report.yml) |
| Render blueprint | Web service `esyncbridge-gateway` and worker `esyncbridge-slack` | [render.yaml](../../render.yaml) |
| Audit-ingest job | Separate container image and deploy script (Cloud Run Job) | [services/audit_ingest/Dockerfile](../../services/audit_ingest/Dockerfile), [services/audit_ingest/deploy.sh](../../services/audit_ingest/deploy.sh) |
| Google Workspace timesheet | Apps Script project (clasp) | [google-workspace/timesheet/](../../google-workspace/timesheet/README.md) |
| Microsoft 365 timesheet | PowerShell provisioning script | [microsoft-365/timesheet/Deploy-Timesheet.ps1](../../microsoft-365/timesheet/Deploy-Timesheet.ps1) |

No target has been published: the repository has no tags and no GitHub releases (checked with the GitHub API on 2026-12-15), and [CHANGELOG.md](../../CHANGELOG.md) lists `## [0.1.0] - TBD`.

## Current state

- The gateway mounts SyncBridge at `/sync` only when `SYNCBRIDGE_ENABLED` is set and the node routes only when `NODES_ENABLED` is set (`esyncbridge_agents/gateway/app.py`, `esyncbridge_agents/nodes.py`).
- CI runs lint, type checks and pytest on Python 3.11 to 3.13 with `--cov-fail-under=90`, PostgreSQL tests, the Action against this repository, Node and PowerShell timesheet tests, `pip-audit` and a container smoke test ([.github/workflows/ci.yml](../../.github/workflows/ci.yml)). Whether these jobs pass on the default branch was not verified for this document.
- Tests use mocked platforms and providers (`tests/conftest.py`, `tests/core_fakes.py`); live checks are opt-in through [scripts/live_smoke.py](../../scripts/live_smoke.py). Live validation of connectors is not verified.
- Nothing connects the repository to an EoS zone other than Z3: no EoS context source is read (flow F12), and no proposal goes to a Z2 workflow (flows F13 and F26).
- Audited maturity is Alpha (adoption map).

## Target state (v10.2.1)

- Remains optional: no EoS profile requires it, and it enters a profile only through EI14 containment at G9 (adoption map; [EI14](https://github.com/embeddedos-org/eFlow/issues/30)).
- Holds Z3 authority only: may propose typed requests within budgets and allowlists; must never reach HAL or actuators, enlarge delegated authority, or sign or program (end-to-end flow, cross-stage authority table; ADR-207).
- Connectors are self-hosted or customer-run; GitHub issue and PR sync uses scoped permissions and explicit review and cannot modify production hardware, signing or unapproved code ([architecture.md](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/architecture.md), profile S paragraph).
- Enterprise connector output reaches EoS only as flow F26 proposals to the Z2 workflow owner, with user rights and connector consent, and is refused for unapproved recipients, channels or data scopes (flow matrix row F26).
- Every deliverable has a design placement: the nodes surface a zone (EI30), the timesheet and audit-ingest deliverables an owner or "retire" (EI33).
- Records current home versus target owner for each role in a `decisions/RATIFY-ADR-207.md` reference record (ADR-207 ratification table).

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| The design does not place the nodes surface | `esyncbridge_agents/nodes.py`, `esyncbridge_agents/node_agent.py` and `esyncbridge_agents/gateway/nodes_routes.py` let gateway callers and allowed chat users queue prompts for coding-agent tools on operator-owned machines; the end-to-end flow names "the eSyncBridge-Agents nodes surface" among components with no zone | [#9](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/9); EI30 ([.github#62](https://github.com/embeddedos-org/.github/issues/62)) |
| The timesheet and audit-ingest deliverables have no place in the v10.2.1 role | `google-workspace/timesheet/`, `microsoft-365/timesheet/`, `esyncbridge_core/timesheet.py` and `services/audit_ingest/`; EI33 acceptance names "the eSyncBridge-Agents timesheet and audit-ingest deliverables" | EI33 ([.github#63](https://github.com/embeddedos-org/.github/issues/63)); [#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| README positioning predates v10.2.1 | [README.md](../../README.md) section "Where it fits in EoS" places the repository in "the domain and products tier" of "the EoS unified design document"; v10.2.1 places it at L8 (optional) and zone Z3 | [#8](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8) |
| Repository-local Architecture V2 is not mapped to the organisation design | [docs/ARCHITECTURE_V2.md](../ARCHITECTURE_V2.md) defines profiles N1 to N4 and a target tree with root-level `core/`, `sdk/`, `adapters/` and `packages/` directories that do not exist at c05c406; the organisation design has no counterpart for marketplace or native profiles | [#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
