# eSyncBridge-Agents: Architecture document set

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

This directory holds the architecture of eSyncBridge-Agents in the eight-file layout of the organisation [architecture template](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/architecture-template.md). The adoption map gives this repository the **standard set**: all eight files, written from the repository's own code and scaled to its size. Nothing in this set is ratified; it is a proposal for the maintainers.

## Role in the ecosystem

| Field | Value | Source |
| --- | --- | --- |
| Role | Optional external agent and connector bridge | [adoption map](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/adoption-map.md) |
| Runtime layer | L8 agentic workflows, as "optional eSyncBridge-Agents" | [architecture.md §1.2](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/architecture.md#12-stable-runtime-layers) |
| Product family | EoS Enterprise (self-hosted workplace integrations) | [architecture.md §1.1](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/architecture.md#11-product-families-and-responsibility) |
| Trust zone | Z3 (agents, connectors) in the cross-stage authority table | [end-to-end flow](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/end-to-end-flow.md#cross-stage-authority-and-credential-separation) |
| End-to-end stages | Stage 10 (operate; optional enterprise connectors) and stage 12 (feedback; optional routing to customer tools) | [end-to-end flow](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/end-to-end-flow.md) |
| Gate | G9 expansion, through backlog item EI14 | [glossary](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/glossary.md) |

```mermaid
flowchart LR
    ORG[".github (org design, ADR register)"] -->|"ADR-207 (reference)"| ESB["eSyncBridge-Agents (L8 optional, Z3)"]
    EI14["EI14 containment (G9)"] --> ESB
    ESB -->|"stage 12: routes work items"| TOOLS["Customer tools (chat, Jira, GitHub)"]
    ESB -.->|"no path"| DEV["EoS device control (Z0)"]
```

## Audited maturity

**Alpha** (Phase 1 audit of 2026-12-15, as printed in the adoption map). The adoption map's key adoption actions for this repository are: "No tags yet; connector credential scoping not verified; containment under EI14". This set does not change the audited level. The repository's own README states two different statuses (see [Gaps](#gaps)).

## Document index

| File | What it covers |
| --- | --- |
| [SYSTEM-OVERVIEW.md](SYSTEM-OVERVIEW.md) | Purpose, scope, context diagram, deployment targets |
| [COMPONENT-DESIGN.md](COMPONENT-DESIGN.md) | Packages, components, public interfaces, extension points |
| [DATA-FLOW.md](DATA-FLOW.md) | Data objects, formats, persistence, provenance |
| [DEPENDENCY-GRAPH.md](DEPENDENCY-GRAPH.md) | Build and runtime dependencies, pins, organisation neighbours, licences |
| [EXECUTION-FLOW.md](EXECUTION-FLOW.md) | Entry points, sequences, CI and release flow, end-to-end stages |
| [ERROR-HANDLING.md](ERROR-HANDLING.md) | Error model, retries, pass/fail/not-run semantics, logging |
| [SECURITY-ARCHITECTURE.md](SECURITY-ARCHITECTURE.md) | Assets, trust boundaries, controls present and required |

## Organisation ADRs

| ADR | Relation | Ratification status in this repository |
| --- | --- | --- |
| [ADR-207](https://github.com/embeddedos-org/.github/blob/master/decisions/ADR-207-runtime-domains-trust-zones-and-local-control-authority.md) (domains, trust zones, local control authority) | Reference ("ref: 207" in the adoption map). Consequence for this repository: record current home versus target owner for each role | Not started: `decisions/RATIFY-ADR-207.md` does not exist at c05c406 |
| [ADR-205](https://github.com/embeddedos-org/.github/blob/master/decisions/ADR-205-separate-draft-evidence-generation-signing-and-field-authority.md), [ADR-208](https://github.com/embeddedos-org/.github/blob/master/decisions/ADR-208-typed-evidence-per-target-operation-and-artifact.md) | Cited by the template for provenance, signing and evidence; not listed for this repository in the adoption map | Not applicable (no record required) |

ADR-207 is Proposed in the organisation register; nothing here makes it Accepted.

## Contracts produced and consumed

| Contract | Relation | Evidence |
| --- | --- | --- |
| EC14 Agent and context | Referenced by EI14, which this repository co-owns. The [contract index](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/contracts/contract-index.csv) does not list eSyncBridge-Agents as producer or consumer | Contract index row EC14 (producers eFlow, eVera, eDB; consumers eSec, gateway units) |
| None other | The contract index has no row where eSyncBridge-Agents is producer or consumer | `contract-index.csv` at the organisation design package |

The repository has its own, repository-local formats (inventory, plan and state JSON; connector manifest schema). They are described in [DATA-FLOW.md](DATA-FLOW.md) and are not organisation contracts.

## Backlog items owned

| Item | Title | Issue | Role |
| --- | --- | --- | --- |
| EI14 | Optional agent/site/enterprise profile containment (P2, G9) | [embeddedos-org/eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30) | Co-owner with eFlow, eVera and eSec |

Related open issues in this repository: [#8 adoption issue](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8) and [#6 CI workflow consolidation](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/6).

## Repository-local ADRs

None. The repository has no `decisions/` or `docs/adr/` directory at c05c406. Two repository-local design documents exist and are not ADRs: [docs/ARCHITECTURE.md](../ARCHITECTURE.md) (layers and request flows of the agent core) and [docs/ARCHITECTURE_V2.md](../ARCHITECTURE_V2.md) (the repository's "Architecture V2" target: customer-owned, marketplace-native profiles N1 to N4). [docs/DESIGN.md](../DESIGN.md) holds the SyncBridge product design.

## How to keep the set current

1. When a pull request changes a cited path, update the file that cites it in the same pull request.
2. After each update, change "Last verified against" in every touched file to the new default-branch commit.
3. Keep "Current state" limited to what the default branch contains; put intentions in "Target state (v10.2.1)" with an ADR, EC, backlog item or open decision.
4. Run `npx -y markdownlint-cli2 "docs/architecture/*.md"` with the organisation `.markdownlint.json` before merging.
5. Never add security findings to any file in this directory; they go through private advisories (EI15).

## Organisation design

- Package: <https://github.com/embeddedos-org/.github/tree/master/docs/ecosystem>
- End-to-end flow: <https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/end-to-end-flow.md>
- Adoption issue: <https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8>
- Backlog issues: EI14 <https://github.com/embeddedos-org/eFlow/issues/30>

## Gap tracking

The gaps in this set that no existing backlog item covered are tracked in [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) (one checklist; P1 gaps have their own linked issues). Organisation-level gaps found in the same pass became backlog items EI27 to EI35 in the [ecosystem backlog](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/backlog/ecosystem-backlog.yaml).

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| No ADR directory and no ADR-207 reference record | No `decisions/` or `docs/adr/` at c05c406; ADR-207 ratification table lists `decisions/RATIFY-ADR-207.md` (ref) for this repository | [#8](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8) |
| README status and test-count statements disagree with each other and with the tree | [README.md](../../README.md) says "Status: beta, not yet released" in the top status note and "Status: alpha, not yet released" in the GitHub Action section; it says "about 500 test functions across 26 files" while `tests/` holds 32 `test_*.py` files with 609 `def test_` functions at c05c406; audited maturity is Alpha | [#8](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8) |
| Repository absent from the organisation inventory | `.github` `governance/repositories.json` has no eSyncBridge-Agents entry; open decision OD-1 lists it among repositories to add | EI01 ([embeddedos-stack#66](https://github.com/embeddedos-org/embeddedos-stack/issues/66)) |
| One code owner, no backup | [.github/CODEOWNERS](../../.github/CODEOWNERS) names one account for every path; OD-7 recommends at least two CODEOWNERS for each repository in a profile | [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
