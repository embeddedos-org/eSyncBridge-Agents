# eSyncBridge-Agents: Architecture document set

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

This directory holds the architecture of eSyncBridge-Agents in the eight-file layout of the organisation [architecture template](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/architecture-template.md). The adoption map gives this repository the **standard set**: all eight files, written from the repository's own code and scaled to its size (22 subsystems, see the [coverage table](#subsystem-coverage)). Nothing in this set is ratified; it is a proposal for the maintainers.

## Role in the ecosystem

| Field | Value | Source |
| --- | --- | --- |
| Role | Optional external agent and connector bridge | [adoption map](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/adoption-map.md) |
| Runtime layer | L8 agentic workflows, as "optional eSyncBridge-Agents" | [architecture.md §1.2](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/architecture.md#12-stable-runtime-layers); [hardware-engineering-reference.md](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/baseline/hardware-engineering-reference.md) layer table |
| Product family | EoS Enterprise (self-hosted workplace integrations) | [architecture.md §1.1](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/architecture.md#11-product-families-and-responsibility) |
| Service family | K enterprise, "optional eSyncBridge/eOffice" | [component catalog](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/baseline/component-catalog.md) "Mapping the 12 service families" |
| Trust zone | Z3 (agents, connectors) in the cross-stage authority table | [end-to-end flow](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/end-to-end-flow.md#cross-stage-authority-and-credential-separation); ADR-207 |
| End-to-end stages | Stage 10 (operate; optional enterprise connectors) and stage 12 (feedback; optional routing to customer tools); its own releases follow the independent-tool scope (stages 1, 2, 4, 5, 7, 12) | [end-to-end flow](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/end-to-end-flow.md) |
| Gate | G9 profile expansion, through backlog item EI14 | [glossary](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/glossary.md); backlog EI14 |

```mermaid
flowchart LR
    ORG[".github (org design, ADR register)"] -->|"ADR-207 (reference)"| ESB["eSyncBridge-Agents (L8 optional, Z3)"]
    EI14["EI14 containment (G9)"] --> ESB
    ESB -->|"stage 12: routes work items"| TOOLS["Customer tools (chat, Jira, GitHub)"]
    ESB -.->|"target: flow F26 proposal"| WF["Z2 durable workflow (owner OD-9)"]
    ESB -.->|"no path (flows F28, F30)"| DEV["EoS device control and maintenance (Z0, Z4)"]
```

## Audited maturity

**Alpha** (Phase 1 audit of 2026-12-15, as printed in the adoption map). The adoption map's key adoption actions for this repository are: "No tags yet; connector credential scoping not verified; containment under EI14". This set does not change the audited level. The repository's own README states two different statuses (see [Gaps](#gaps)).

## Document index

| File | What it covers |
| --- | --- |
| [SYSTEM-OVERVIEW.md](SYSTEM-OVERVIEW.md) | Purpose, scope, context diagram, deployment targets, the five deliverables and where the design places each |
| [COMPONENT-DESIGN.md](COMPONENT-DESIGN.md) | One subsection per subsystem (22): path, responsibility, public interface, internal structure, dependencies, tests |
| [DATA-FLOW.md](DATA-FLOW.md) | Data objects, formats, persistence, provenance, flow-matrix rows with authority and negative acceptance |
| [DEPENDENCY-GRAPH.md](DEPENDENCY-GRAPH.md) | Build and runtime dependencies with pins and where they are pinned, vendored components, organisation neighbours, licences |
| [EXECUTION-FLOW.md](EXECUTION-FLOW.md) | Entry points, sequences, CI and release jobs, place in diagrams 05, 07 and 08 and in the end-to-end stages |
| [ERROR-HANDLING.md](ERROR-HANDLING.md) | Error types and codes per subsystem, retries, pass/fail/not-run semantics, recovery, logging |
| [SECURITY-ARCHITECTURE.md](SECURITY-ARCHITECTURE.md) | Assets, trust boundaries and zones, identities, controls present and required, forbidden flows to deny |

### Subsystem coverage

| # | Subsystem | Path | Where described | Status |
| --- | --- | --- | --- | --- |
| 1 | Gateway | `esyncbridge_agents/gateway/` | COMPONENT-DESIGN §1; EXECUTION-FLOW; ERROR-HANDLING; SECURITY-ARCHITECTURE B2 | Described |
| 2 | AI core and named agents | `esyncbridge_agents/ai.py`, `agents.py`, `config.py` | COMPONENT-DESIGN §2; DATA-FLOW | Described; design placement gap (register J10) |
| 3 | AI providers | `esyncbridge_agents/providers/` | COMPONENT-DESIGN §3; DEPENDENCY-GRAPH | Described |
| 4 | Tool registry and tool connectors | `esyncbridge_agents/tools.py`, `esyncbridge_agents/connectors/` | COMPONENT-DESIGN §4; ERROR-HANDLING | Described |
| 5 | MCP client and server | `esyncbridge_agents/mcp_client.py`, `mcp_server.py` | COMPONENT-DESIGN §5; DATA-FLOW | Described; AO07 gap |
| 6 | Surface adapters | `esyncbridge_agents/adapters/` | COMPONENT-DESIGN §6; EXECUTION-FLOW | Described |
| 7 | Nodes | `esyncbridge_agents/nodes.py`, `node_agent.py` | COMPONENT-DESIGN §7; EXECUTION-FLOW; DATA-FLOW | Described; no zone in the design (EI30, #9) |
| 8 | Metrics and rate limiting | `esyncbridge_agents/metrics.py`, `ratelimit.py` | COMPONENT-DESIGN §8; ERROR-HANDLING | Described |
| 9 | SyncBridge app and engine | `syncbridge/` (app, engine, agents, auth, config, models, logsafe, retry_after) | COMPONENT-DESIGN §9; DATA-FLOW; ERROR-HANDLING | Described |
| 10 | SyncBridge store and database layer | `syncbridge/store.py`, `syncbridge/db.py` | COMPONENT-DESIGN §10; DATA-FLOW persistence | Described |
| 11 | Chat and mail connectors | `syncbridge/connectors/` | COMPONENT-DESIGN §11; SECURITY-ARCHITECTURE B1 | Described |
| 12 | Repository Sync core | `esyncbridge_core/` | COMPONENT-DESIGN §12; DATA-FLOW; EXECUTION-FLOW | Described |
| 13 | GitHub Action packaging | `action.yml`, `examples/github-action/` | COMPONENT-DESIGN §13; EXECUTION-FLOW | Described |
| 14 | Connector catalog | `catalog/` | COMPONENT-DESIGN §14; DATA-FLOW | Described; contract-index gap |
| 15 | Google Workspace timesheet | `google-workspace/timesheet/` | COMPONENT-DESIGN §15; DATA-FLOW | Described; no owner in the design (EI33) |
| 16 | Microsoft 365 timesheet | `microsoft-365/timesheet/` | COMPONENT-DESIGN §16 | Described; no owner in the design (EI33) |
| 17 | Audit-log ingest | `services/audit_ingest/` | COMPONENT-DESIGN §17; DATA-FLOW; DEPENDENCY-GRAPH | Described; no owner in the design (EI33) |
| 18 | Live smoke checks | `scripts/live_smoke.py` | COMPONENT-DESIGN §18; ERROR-HANDLING | Described |
| 19 | Test suite | `tests/`, timesheet test folders | COMPONENT-DESIGN §19; EXECUTION-FLOW | Described |
| 20 | Document collection | `docs/`, root documents | COMPONENT-DESIGN §20; [reconciliation below](#in-repository-design-documents-and-local-adrs) | Described |
| 21 | Packaging and deployment | `pyproject.toml`, locks, `Dockerfile`, `render.yaml`, `.env.example` | COMPONENT-DESIGN §21; DEPENDENCY-GRAPH; SYSTEM-OVERVIEW | Described |
| 22 | CI, release and repository governance | `.github/`, `.pre-commit-config.yaml` | COMPONENT-DESIGN §22; EXECUTION-FLOW; SECURITY-ARCHITECTURE | Described |

## Design-flow traceability

This table traces the repository to the v10.2.1 design flow material (template rule 8). "flow Fnn" is a row of the baseline [flow matrix](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/baseline/flow-matrix.csv); register IDs come from the [capability register](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/baseline/capability-register.md); clusters from the [component catalog](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/baseline/component-catalog.md). Status values: implemented, partial, not implemented, not applicable.

| Kind | Design item | Role of this repository | Status | Evidence or reason |
| --- | --- | --- | --- | --- |
| Catalog cluster | Enterprise ("approved connector auth -> scoped workflow/data"; acceptance "allowlist, consent, no physical command path") | Named home, with eOffice | partial | Connectors with operator-held credentials (`syncbridge/connectors/`, `esyncbridge_agents/connectors/`); allow-lists: channel (`AGENT_ALLOWED_CHANNELS` in `syncbridge/agents.py`), tool globs (`Agent.allows_tool`), outbound mail recipients (`recipients_for` in `syncbridge/connectors/email_common.py`), write opt-in (`tools.available`); no physical command path (no MQTT, eIPC, serial or HAL code in any `*.py` file). Not present: output to a scoped Z2 workflow, a consent record |
| Catalog cluster | Agent/MCP ("approved context/tool registry -> proposal"; "explicit budgets, isolation, read-only first") | Not the named home (eVera/eFlow); implements an agent runtime anyway | partial | Budgets `MAX_TOOL_CALLS` (`esyncbridge_agents/ai.py`); write tools hidden by default (`esyncbridge_agents/tools.py`, `mcp_client.register_server`); no approved-context input. Placement gap below |
| Catalog cluster | Durable workflow (eFlow) | Not the home; keeps its own durable queues | not applicable (as owner) | Retry queue (`syncbridge/store.py`), node tasks and follow-ups (`esyncbridge_agents/nodes.py`); owner question is OD-9 (EI14) |
| Catalog cluster | Context fabric (eDB/eSec/eFlow) | Expected consumer through EC14 context | not implemented | Agents read only third-party tools and MCP servers (`esyncbridge_agents/tools.py`) |
| Catalog cluster | Build/SDK/CI (ebuild/.github/EoStudio) | Consumer of organisation CI policy | partial | `.github/workflows/`; `live-smoke.yml` outside the allowlist ([#6](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/6)) |
| Catalog cluster | Operator UX (gateway UI/eApps) | None | not applicable | No UI; `/admin` is "planned" in [docs/DESIGN.md](../DESIGN.md) §3.4 |
| Register | K08 eNotify, owner "eFlow + eSyncBridge-Agents/notification adapters" (G9) | Co-owner (adapters) | partial | Dedup (`Store.claim_origin`), loop prevention (`X-SyncBridge` header in `email_common.py`; origin links), outage handling (retry queue in `syncbridge/engine.py`), log redaction (`syncbridge/logsafe.py`); tests `tests/test_sync_engine.py`, `tests/test_retry_after.py`. Not present: an "approved notification" input from eFlow; push or SMS channels |
| Register | S2-43 eNotify (canonical K08) | Co-owner (adapters) | partial | As K08 |
| Register | S2-41 eChat, owner "eOffice/eApps; eSyncBridge-Agents adapter" | Adapter | partial | Retention (`SYNCBRIDGE_RETENTION_DAYS`, `purge_older_than`), scoped channels (bridges, `AGENT_ALLOWED_CHANNELS`), loop prevention; identities not mapped (directory sync "planned" in [docs/DESIGN.md](../DESIGN.md) §3.5) |
| Register | S2-45 eCRM, owner "eApps enterprise integration; eSyncBridge-Agents connector" | Connector | partial | `salesforce_query` (SELECT only) and `salesforce_get_record` (`esyncbridge_agents/connectors/salesforce.py`), `POST /webhooks/salesforce`; credentials from the operator's environment; per-tool-call audit is "planned" ([docs/DESIGN.md](../DESIGN.md) §3.6) |
| Register | AO07 Versioned MCP and external agent adapters, owner "eFlow/eSyncBridge-Agents" | Co-owner | partial | `esyncbridge_agents/mcp_client.py`, `esyncbridge_agents/mcp_server.py`; no adapter version, no task or cancellation semantics (gap in [COMPONENT-DESIGN.md](COMPONENT-DESIGN.md#gaps)) |
| Register | J10 Agent runtime, owner "eFlow task runtime; eAI/eVera" | Not an owner; overlapping implementation | not applicable (as owner) | `esyncbridge_agents/agents.py`, `ai.py`, `providers/`; placement gap below |
| Register | K09 Workflow engine, owner "eFlow; enterprise adapters" | Unnamed "enterprise adapters" | not applicable | No workflow engine; the register names no repository for the adapters |
| Flow | flow F26: Z3 enterprise connector to Z2 workflowd (proposal/data) | Producer | not implemented | No interface to a Z2 workflow owner (OD-9 open); recipient and channel allow-lists exist ([DATA-FLOW.md](DATA-FLOW.md#flow-matrix-rows)) |
| Flow | flow F13: Z3 agent/MCP adapter to Z2 workflowd (proposal) | Producer | not implemented | Tool schemas, budgets and caller identity exist inside the repository; no Z2 target |
| Flow | flow F12: Z2 state/context to Z3 agent | Consumer | not implemented | No EoS context source is read |
| Flow | flows F28, F29, F30, F31, F33 (forbidden) | Must deny | partial | No interface to Z0, Z1 keys or audit, Z4 or signing keys exists; no boundary negative test ([SECURITY-ARCHITECTURE.md](SECURITY-ARCHITECTURE.md#forbidden-flows-to-deny)) |
| Flow | flows F32, F34 (forbidden) | None | not applicable | No Z6 role and no MQTT client |
| Diagram | `diagrams/00-end-to-end-flow.mmd` nodes S10, S12 (runtime role) and S5, S7 (own release) | Optional actor | partial | Stage roles below |
| Diagram | `diagrams/01-ecosystem.mmd` nodes OPS, TRI | Optional actor | partial | Stage 10 and 12 roles |
| Diagram | `diagrams/02-ownership-and-dependencies.mmd` | Not drawn | not applicable (not placed) | The AI group lists eAI, eLLM, eDB, eFlow, eVera only; diagram gap below |
| Diagram | `diagrams/05-build-dag.mmd` nodes VERIFY, REL, APPROVE | Own build | partial | `ci.yml` (VERIFY), `release.yml` (REL, never run); no independent signature (APPROVE) ([EXECUTION-FLOW.md](EXECUTION-FLOW.md#place-in-the-build-dag-diagram-05)) |
| Diagram | `diagrams/06-runtime.mmd` node AGT "eVera or MCP optional scoped agent Z3" | Closest node; repository not named | partial | MCP server and agents; no enterprise-connector node for flow F26 |
| Diagram | `diagrams/07-update-feedback.mmd` node ISSUE | Optional routing | partial | Repository Sync dry-run plans (`esyncbridge_core/plan.py`); Jira and GitHub tools |
| Diagram | `diagrams/08-qualification-lanes.mmd` nodes E0 (G0) and E5 (G9) | Admission lane | not implemented | No EI14 admission record |
| Diagram | `baseline/diagrams/01-system.mmd` node A "Scoped agent Z3"; `baseline/diagrams/04-daemon-readiness.mmd` nodes C "Optional MCP adapter", AG "Optional agent worker" | Closest nodes | partial | Both depend on a Z2 workflow node (W) that has no implementation in any repository yet |
| Diagram | `diagrams/03`, `04`, `09`; `baseline/diagrams/02`, `03`, `05`, `06`, `07`, `08` | None | not applicable | Adoption journeys, hardware authorization, storage and silicon, boot, update, control authority, engineering and gates do not involve this repository |
| Stage | Stage 10 Operate | Optional enterprise connectors (Z3) | partial | [EXECUTION-FLOW.md](EXECUTION-FLOW.md#place-in-the-end-to-end-flow) |
| Stage | Stage 12 Feedback and change | "Optional routing to customer tools" (end-to-end stage 12); "may route authorized incident and work items" (`architecture.md` feedback paragraph) | partial | Work-item routing exists as dry-run plans and tools; no EC12 incident input |
| Stage | Stages 5 and 7 (own independent-tool release) | Producer of its own release | partial | `ci.yml`, `release.yml`; no tag exists |
| Stage | Stages 1 to 4, 6, 8, 9, 11 | None | not applicable | No hardware, composition, factory, deployment or update role |
| Contract | EC14 Agent and context | Listed producer (contract index row EC14) | partial | `Agent` has name, prompt, tools, provider and model; no version, owner, provenance or durable-state fields |
| Contract | EC17 Status/error ("all runtime components") | Producer | not implemented | HTTP statuses, exception names, exit codes ([ERROR-HANDLING.md](ERROR-HANDLING.md)); tracked in [#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| Contract | EC06 Test receipt | Producer of CI evidence (EI28) | not implemented | Job status only (`ci.yml`) |
| Contract | EC07 Component manifest | Release attachment (EI27) | not implemented | `release.yml` attaches no EC07 manifest |
| Contract | EC12 Maintenance and support record (stage 12 input) | Expected consumer for incident routing | not implemented | No incident or support-record input |
| Contract | EC10, EC11, EC15, EC16, EC18 | None | not applicable | No device envelopes, model adapter, boot or image format, time contract |

## Organisation ADRs

| ADR | Relation | Ratification status in this repository |
| --- | --- | --- |
| [ADR-207](https://github.com/embeddedos-org/.github/blob/master/decisions/ADR-207-runtime-domains-trust-zones-and-local-control-authority.md) (domains, trust zones, local control authority) | Reference ("ref: 207" in the adoption map). Consequence for this repository: record current home versus target owner for each role | Not started: `decisions/RATIFY-ADR-207.md` does not exist at c05c406 |
| [ADR-205](https://github.com/embeddedos-org/.github/blob/master/decisions/ADR-205-separate-draft-evidence-generation-signing-and-field-authority.md), [ADR-208](https://github.com/embeddedos-org/.github/blob/master/decisions/ADR-208-typed-evidence-per-target-operation-and-artifact.md), ADR-204 | Cited for signing, evidence and release scopes (EI27, EI28); not listed for this repository in the adoption map | Not applicable (no record required) |

ADR-207 is Proposed in the organisation register; nothing here makes it Accepted.

## Contracts produced and consumed

| Contract | Relation | Evidence |
| --- | --- | --- |
| EC14 Agent and context | Producer: the [contract index](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/contracts/contract-index.csv) row EC14 lists "eFlow; eVera; eDB; eSyncBridge-Agents" as producers and eSec and gateway units as consumers. No EC14 schema exists (`current_schema_ref` none) | `Agent` in `esyncbridge_agents/agents.py` is the closest local artefact |
| EC17, EC06, EC07, EC12 | Expected by the design; not produced or consumed today | See the traceability table |

The repository has its own, repository-local formats (inventory, plan, state and mapping JSON; connector manifest schema; agent and MCP server configuration). They are described in [DATA-FLOW.md](DATA-FLOW.md) and are not organisation contracts.

## Backlog items owned

| Item | Title | Issue | Role |
| --- | --- | --- | --- |
| EI14 | Optional agent/site/enterprise profile containment (P2, G9) | [eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30) | Co-owner with eFlow, eVera and eSec |
| EI27 | Component release-lane conformance (P1, G4) | [.github#60](https://github.com/embeddedos-org/.github/issues/60) | Co-owner |
| EI28 | Typed results and not-run reporting in component repositories (P1, G0 and G1) | [.github#61](https://github.com/embeddedos-org/.github/issues/61) | Co-owner |
| EI30 | Trust-zone and plane placement for unplaced components (P1, G3) | [.github#62](https://github.com/embeddedos-org/.github/issues/62) | Co-owner (nodes surface) |
| EI33 | Owners for unassigned components and tracks (P1, G0) | [.github#63](https://github.com/embeddedos-org/.github/issues/63) | Co-owner (timesheet and audit-ingest deliverables) |

Related open issues in this repository: [#8 adoption issue](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8), [#9 nodes surface](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/9), [#10 gap checklist](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10), [#12 architecture set](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/12) and [#6 CI workflow consolidation](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/6).

## In-repository design documents and local ADRs

The repository has no `decisions/` or `docs/adr/` directory and no local ADR at c05c406. Its design documents are reconciled here.

| Document | Content | Relation to this set |
| --- | --- | --- |
| [docs/ARCHITECTURE.md](../ARCHITECTURE.md) | Layers of the agent core, request flows, adding a surface, scaling and hardening ("Done" and "Next") | Agrees: its layer table matches subsystems 2 to 7 and its "Done" list matches the code (`ratelimit.py`, `AGENT_SCOPED_KEYS`, `/metrics`, `syncbridge/db.py`). Superseded as the architecture entry point by this set; its "Next" items remain open intentions |
| [docs/ARCHITECTURE_V2.md](../ARCHITECTURE_V2.md) and `docs/ARCHITECTURE_V2.docx` | Repository-local target "Architecture V2.0": no publisher-operated data plane, profiles N1 to N4, target tree with `core/`, `sdk/`, `adapters/`, `packages/`, connector manifest requirements, release plan V0.1 to V1.0 | Partly agrees: "no publisher-operated data plane" matches architecture.md (no mandatory central hosted server); the connector manifest requirements match `catalog/schema/`. Conflict: profiles N1 to N4 have no organisation counterpart and the target tree does not exist (tracked in [#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10)). The `.docx` has the same eight section headings (checked by extracting `word/document.xml`); full text equivalence not verified |
| [docs/DESIGN.md](../DESIGN.md) | Product design: one container, flows with built or planned status, SQLite data model, hosting, roadmap | Partly stale: roadmap phase 7 lists "Optional Postgres backend" as planned while `syncbridge/db.py` implements it, and the data model omits `retry_queue`. Conflict: planned admin sign-in through the customer's identity provider (Google Workspace or Entra ID), directory sync and cross-platform identity mapping (§3.4, §3.5, phase 4). §3.5 records that the repository "does not become an identity provider", but ADR-207 decision 8 delegates identity in an EoS profile to eSec, and neither DESIGN.md nor the organisation design says how customer-IdP sign-in and identity mapping relate to eSec. Both are gaps below |
| [docs/audit-ingest-spec.md](../audit-ingest-spec.md) | Audit-log ingest specification | Agrees with `services/audit_ingest/main.py`; the deliverable has no owner in the design (EI33) |
| [docs/NODES.md](../NODES.md) | Nodes control model, setup, runner rules, security properties, limits | Agrees with subsystem 7; the surface has no zone in the design (EI30, [#9](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/9)) |
| [docs/SYNCBRIDGE.md](../SYNCBRIDGE.md), [docs/CONNECTORS.md](../CONNECTORS.md), [docs/github-action.md](../github-action.md), [docs/github-app-setup.md](../github-app-setup.md), [docs/CONFIGURATION.md](../CONFIGURATION.md) | Setup and reference documents with design content (message flow, connector rules, synchronization contract, file formats) | Agree with subsystems 9, 4, 12 and 13 as read at c05c406 |
| [docs/COMPARISON.md](../COMPARISON.md) | Comparison with other chat-bridging options | Not a design document; no conflict with this set found |

## How to keep the set current

1. When a pull request changes a cited path, update the file that cites it in the same pull request; a new top-level directory gets a COMPONENT-DESIGN subsection and a row in the coverage table.
2. After each update, change "Last verified against" in every touched file to the new default-branch commit.
3. Keep "Current state" limited to what the default branch contains; put intentions in "Target state (v10.2.1)" with an ADR, EC, backlog item or open decision.
4. When the organisation design changes a register entry, flow or diagram that names this repository, update the [traceability table](#design-flow-traceability).
5. Run `npx -y markdownlint-cli2 "docs/architecture/*.md"` with the organisation `.markdownlint.json` before merging.
6. Never add security findings to any file in this directory; they go through private advisories (EI15).

## Organisation design

- Package: <https://github.com/embeddedos-org/.github/tree/master/docs/ecosystem>
- End-to-end flow: <https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/end-to-end-flow.md>
- Adoption issue: <https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8>
- Backlog issues: EI14 <https://github.com/embeddedos-org/eFlow/issues/30>, EI27 <https://github.com/embeddedos-org/.github/issues/60>, EI28 <https://github.com/embeddedos-org/.github/issues/61>, EI30 <https://github.com/embeddedos-org/.github/issues/62>, EI33 <https://github.com/embeddedos-org/.github/issues/63>

## Gap tracking

The gaps from the first pass that no existing backlog item covered are tracked in [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) (one checklist; P1 gaps have their own linked issues). Organisation-level gaps found in the same pass became backlog items EI27 to EI35 in the [ecosystem backlog](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/backlog/ecosystem-backlog.yaml). Gaps found in the second pass (2026-12-16, design-flow traceability) are in the "Second pass" section of [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10); those whose fix belongs in the organisation design are tracked there by EI36 to EI40 in the [ecosystem backlog](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/backlog/ecosystem-backlog.yaml) or by open decisions OD-13 to OD-16 ([open decisions](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/open-decisions.md)).

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| No ADR directory and no ADR-207 reference record | No `decisions/` or `docs/adr/` at c05c406; ADR-207 ratification table lists `decisions/RATIFY-ADR-207.md` (ref) for this repository | [#8](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8) |
| README status and test-count statements disagree with each other and with the tree | [README.md](../../README.md) says "Status: beta, not yet released" in the top status note and "Status: alpha, not yet released" in the GitHub Action section; it says "about 500 test functions across 26 files" while `tests/` holds 32 `test_*.py` files with 609 `def test_` functions at c05c406; audited maturity is Alpha | [#8](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8) |
| Repository absent from the organisation inventory | `.github` `governance/repositories.json` has no eSyncBridge-Agents entry; open decision OD-1 lists it among repositories to add | EI01 ([embeddedos-stack#66](https://github.com/embeddedos-org/embeddedos-stack/issues/66)) |
| One code owner, no backup | [.github/CODEOWNERS](../../.github/CODEOWNERS) names one account for every path; OD-7 recommends at least two CODEOWNERS for each repository in a profile | [#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| The agent runtime in this repository has no place in the design | Register J10 and catalog cluster Agent/MCP place the agent runtime in eFlow, eAI and eVera; subsystems 2 to 5 implement one here; the Enterprise cluster names "eSyncBridge-Agents/eOffice" without a split | tracked in [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| The repository and flow F26 appear in no ecosystem diagram | No node in `diagrams/02-ownership-and-dependencies.mmd`, `diagrams/06-runtime.mmd` or `baseline/diagrams/01-system.mmd` names eSyncBridge-Agents or a Z3 enterprise connector, although the flow matrix defines flow F26 and the authority table names the repository | tracked in [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| docs/DESIGN.md plans customer-IdP sign-in and identity mapping without relating them to eSec (ADR-207 decision 8) | [docs/DESIGN.md](../DESIGN.md) §3.4 (admin OIDC sign-in with Google or Entra ID), §3.5 (directory and identity sync; "does not become an identity provider") and roadmap phase 4; ADR-207 decision 8; register S2-41 asks for identities; EI21 does not list this repository | tracked in [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| docs/DESIGN.md is partly stale | Roadmap phase 7 "Optional Postgres backend ... planned" while `syncbridge/db.py` implements it; data model table omits `retry_queue` (`syncbridge/store.py`) | tracked in [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
