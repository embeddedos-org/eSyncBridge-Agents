# eSyncBridge-Agents: Security architecture

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

This file describes assets, trust boundaries, identities and controls. Open security findings are tracked through private security advisories (backlog item EI15); this document does not describe them. Vulnerabilities are reported privately as described in [SECURITY.md](../../SECURITY.md).

## Assets

| Asset | Where it lives | Subsystem |
| --- | --- | --- |
| Platform app credentials (chat, mail, Jira, Salesforce, GitHub) | Environment variables of the operator's deployment ([.env.example](../../.env.example), [docs/CONFIGURATION.md](../CONFIGURATION.md)) | 4, 11 |
| AI provider keys | Environment variables (`esyncbridge_agents/providers/`) | 3 |
| Gateway and SyncBridge API keys, scoped keys, webhook secrets, metrics token | Environment variables (`esyncbridge_agents/gateway/auth.py`, `syncbridge/auth.py`, `esyncbridge_agents/gateway/app.py`) | 1, 9 |
| Node pre-auth keys and node tokens | Gateway environment; token hashes in the nodes database; the node's own token in `NODE_STATE_FILE` (`esyncbridge_agents/nodes.py`, `esyncbridge_agents/node_agent.py`) | 7 |
| External MCP server credentials | Environment variables named in `headers_env` (`esyncbridge_agents/mcp_client.py`) | 5 |
| Message content in transit and in the retry queue; node prompts and outputs | Process memory; `retry_queue` and `tasks` tables (`syncbridge/store.py`, `esyncbridge_agents/nodes.py`) | 7, 9, 10 |
| Bridge mappings, delivery and audit logs | SyncBridge database (`syncbridge/store.py`) | 10 |
| Repository inventory, plans, state and timesheets | Files in the caller's workspace (`esyncbridge_core/`) | 12, 13 |
| Timesheet entries and audit chain | Customer's Google Sheet or SharePoint site (`google-workspace/timesheet/`, `microsoft-365/timesheet/`) | 15, 16 |
| Workspace audit events | Customer BigQuery project (`services/audit_ingest/main.py`) | 17 |
| Release channels: PyPI project, `ghcr.io/embeddedos-org/esyncbridge-agents`, GitHub Releases, the Action tag | [.github/workflows/release.yml](../../.github/workflows/release.yml) | 22 |

## Trust boundaries and zones

### Zones (ADR-207; diagrams 04 and 06)

ADR-207 keeps seven trust zones Z0 to Z6. The end-to-end flow authority table places "eFlow, eVera, MCP adapters, eSyncBridge-Agents" in "Z2 (workflow), Z3 (agents, connectors)"; this repository holds no workflow role, so every runtime subsystem is Z3. [`diagrams/06-runtime.mmd`](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/diagrams/06-runtime.mmd) draws the closest node, AGT "eVera or MCP optional scoped agent Z3", whose only outgoing edge is "proposal only" to the Z2 durable workflow. [`diagrams/04-hardware-authorization.mmd`](https://github.com/embeddedos-org/.github/blob/master/docs/ecosystem/diagrams/04-hardware-authorization.mmd) (HardwareGenerationGate) gives this repository no role.

| Subsystem | Zone | Basis |
| --- | --- | --- |
| Gateway, agents, providers, tools, MCP, adapters, SyncBridge, store (1 to 6, 8 to 11) | Z3 | Authority table row "Workflow and agents"; component catalog cluster Enterprise |
| Nodes (7) | None assigned | The end-to-end flow lists "the eSyncBridge-Agents nodes surface" among components with no zone (EI30, [#9](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/9)) |
| Repository Sync and Action (12, 13) | Runs in the caller's CI runner; not placed | Its stage 12 role sits with the change-control plane; no zone named |
| Timesheets and audit ingest (15 to 17) | Outside every EoS zone; no owner | EI33 |
| CI and release (22) | Z5 | Authority table rows "Pull-request CI identity" and "Release signing" |

```mermaid
flowchart LR
    subgraph EXT["Internet and customer SaaS (untrusted input)"]
        PL["Chat and mail platforms"]
        API["API callers and MCP clients"]
        TOOLS["Jira, Salesforce, GitHub, external MCP servers"]
        AIP["AI providers"]
    end
    subgraph Z3["Z3: eSyncBridge-Agents deployment (operator-run)"]
        GW["Gateway and SyncBridge"]
        DB["SQLite or PostgreSQL"]
    end
    subgraph OPM["Operator-owned machines (no zone assigned)"]
        NODE["esyncbridge-node + runner"]
    end
    subgraph Z5["Z5: GitHub CI and release"]
        CI["ci.yml, codeql.yml"]
        REL["release.yml (OIDC to PyPI, ghcr.io)"]
    end
    subgraph EOS["EoS Z0, Z1, Z2, Z4 (device, trust, local services, maintenance)"]
        CTRL["Controller, HAL, trustd, auditd, workflowd, updated"]
    end
    PL -->|"B1: signed webhooks"| GW
    API -->|"B2: API keys"| GW
    GW -->|"B3: outbound credentials"| TOOLS
    GW -->|"B3"| AIP
    NODE -->|"B4: node token, outbound only"| GW
    GW --- DB
    GW -.->|"no interface"| CTRL
```

### Boundaries and the controls present at each

| Boundary | Crossing | Control present (path) |
| --- | --- | --- |
| B1 platform to SyncBridge | Inbound webhooks | Per-connector signature, token or `clientState` verification before processing (`syncbridge/connectors/*.py`; helpers `hmac_hex`, `check_timestamp`, `safe_equals` in `syncbridge/connectors/base.py`; Google signer checks in `syncbridge/connectors/google_certs.py` and `esyncbridge_agents/adapters/google_chat.py`); request body size limit (`read_limited_body` in `syncbridge/app.py`) |
| B2 caller to gateway | REST, MCP, webhooks | Full and scoped keys compared in constant time (`esyncbridge_agents/gateway/auth.py`); separate SyncBridge admin keys (`syncbridge/auth.py`); shared-secret webhooks (`require_shared_secret`); per-caller rate limits by route class (`esyncbridge_agents/gateway/middleware.py`, `esyncbridge_agents/ratelimit.py`) |
| B3 gateway to third parties | Tool calls, model calls, deliveries | Per-agent tool allow-lists and call budget (`Agent.allows_tool` in `esyncbridge_agents/agents.py`; `ToolRunner` in `esyncbridge_agents/providers/base.py`); write tools offered only with `ALLOW_WRITE_TOOLS` (`tools.available` in `esyncbridge_agents/tools.py`); external MCP URLs restricted to https or localhost and secrets read from named environment variables (`parse_servers` in `esyncbridge_agents/mcp_client.py`); outbound email only to allow-listed recipients (`recipients_for` in `syncbridge/connectors/email_common.py`; [docs/SYNCBRIDGE.md](../SYNCBRIDGE.md)) |
| B4 node to gateway | Long-poll and results | Pre-auth key, admin approval by default, token stored as a hash, revocation (`esyncbridge_agents/nodes.py`); runner gets a fixed argv with no shell and an environment without `NODE_*` variables (`build_argv`, `child_env`, `run_task` in `esyncbridge_agents/node_agent.py`); chat access per node through `NODE_ACL` (`syncbridge/agents.py`) |
| Chat text to model | Untrusted text reaching an agent | Agents off by default, per-channel allow-list, chat text wrapped and labelled as data (`GUARD`), tools off unless `AGENT_USE_TOOLS` (`syncbridge/agents.py`) |
| Action runner to GitHub | Repository Sync reads | GET-only client to one API origin, no redirects (`esyncbridge_core/github.py`); inputs passed only as environment variables and run with `python -I` ([action.yml](../../action.yml), `esyncbridge_core/github_action.py`); output paths kept inside the workspace (`_in_workspace` in `esyncbridge_core/github_action.py`) |

## Identities, keys and signing (ADR-205)

| Identity | Holder | Scope |
| --- | --- | --- |
| Gateway full key | API callers trusted by the operator | All `/v1` routes and `/mcp` (`esyncbridge_agents/gateway/auth.py`) |
| Gateway scoped key | Apps and teams | Named agents and nodes only (`AGENT_SCOPED_KEYS`) |
| SyncBridge admin key | Bridge administrators | `/sync/v1/*` (`syncbridge/auth.py`) |
| Node token | One node | Poll and report for that node (`esyncbridge_agents/nodes.py`) |
| Platform and provider credentials | The deployment | Each platform's own scopes, set by the operator ([docs/SYNCBRIDGE.md](../SYNCBRIDGE.md)); Gmail uses the metadata scope unless previews are enabled (`gmail.py`) |
| `GITHUB_TOKEN` or a customer-owned GitHub App token | Caller's workflow | Read scopes declared by the caller ([docs/github-app-setup.md](../github-app-setup.md)); the `action` CI job grants `contents`, `issues`, `pull-requests` and `actions` read |
| Audit-ingest service account | Customer GCP project | `admin.reports.audit.readonly` through keyless domain-wide delegation (`services/audit_ingest/main.py`, `deploy.sh`) |
| PyPI publishing identity | `publish-pypi` job, OIDC Trusted Publishing in the `pypi` environment | No stored API token (`release.yml`) |
| Container registry identity | `image` job with `packages: write` | `ghcr.io/embeddedos-org/esyncbridge-agents` (`release.yml`) |

ADR-205 separates release signing from every engineering and agent identity. No agent, node or connector identity in this repository has release, signing or device-programming authority, and the repository holds no EoS signing keys.

## Forbidden flows to deny

The flow matrix marks flows F28 to F34 as forbidden. The authority table lists F28 and F33 as the negative tests for "Workflow and agents"; F29 and F30 also start from "Z3 any", and F31 applies to this repository's CI and to coding-agent identities. Each row below is a required control (ADR-207 decision 2 and its verification table; end-to-end flow stage 10 "Evidence and CI lane"; EI14 "boundary tests").

| Flow | Rule (flow matrix) | Applies here because | Control present today | Required control |
| --- | --- | --- | --- | --- |
| flow F28 | Z3 any to Z0 output or driver: DENY; direct access negative test | All runtime subsystems are Z3 | No Z0 interface exists (no MQTT, eIPC, serial, HAL or actuator code in tracked `*.py` files) | Negative test that no agent, tool, MCP or connector path reaches a device output; integration fixture per ADR-207 verification (EI09, EI14, EC14) |
| flow F29 | Z3 any to Z1 key export or audit delete: DENY | Z3 | The repository holds no EoS keys and has no Z1 interface | Negative test once any Z1 interface exists (EI14) |
| flow F30 | Z2 ordinary or Z3 any to Z4 activation or slot write: DENY | Z3 | No Z4 or update interface exists | Negative test that no agent or connector path can activate maintenance (EI14) |
| flow F31 | Z5 coding agent or CI identity to Z5 production signing key: DENY | `ci.yml` and `release.yml` are Z5 identities; nodes run coding agents | No signing key is held; PyPI publishing uses OIDC without a stored token (`release.yml`); workflow tokens default to `contents: read` | Independent release signer per ADR-205 decision 1 and OD-11; release-lane conformance (EI27) |
| flow F33 | Z3 model worker to arbitrary network or device node: DENY unless explicit separate provider contract | Listed for "Workflow and agents" | The repository runs no model worker; model calls go only through the configured provider SDKs (`esyncbridge_agents/providers/`) | Sandbox negative test if a model worker is ever added; provider egress declared (EI14) |
| flow F32 | Z6 cloud or fleet to Z0 actuator: DENY | No Z6 role | Not applicable | None |
| flow F34 | MQTT any topic to Z0 raw actuation: DENY | No MQTT client | Not applicable | None |

```mermaid
flowchart LR
    Z3N["Z3: eSyncBridge-Agents"] -.->|"flow F28 DENY"| Z0["Z0 output or driver"]
    Z3N -.->|"flow F29 DENY"| Z1["Z1 key export or audit delete"]
    Z3N -.->|"flow F30 DENY"| Z4["Z4 activation or slot write"]
    Z5N["Z5: this repository's CI and node coding agents"] -.->|"flow F31 DENY"| SK["Z5 production signing key"]
    Z3N -->|"allowed: flows F13, F26 (not implemented)"| Z2["Z2 workflowd"]
```

## Supply-chain controls

| Control | Path |
| --- | --- |
| Hash-pinned runtime and build dependencies for the image | [requirements.lock](../../requirements.lock), [requirements-build.lock](../../requirements-build.lock), [Dockerfile](../../Dockerfile) |
| Container runs as a non-root user | [Dockerfile](../../Dockerfile) (`USER app`) |
| Dependency vulnerability scan | `security` job (`pip-audit`) in [.github/workflows/ci.yml](../../.github/workflows/ci.yml) |
| Static analysis | ruff with flake8-bandit rules (`[tool.ruff.lint]` in [pyproject.toml](../../pyproject.toml)); `mypy`; CodeQL for Python and Actions ([.github/workflows/codeql.yml](../../.github/workflows/codeql.yml)) |
| Secret scanning before commit | gitleaks and `detect-private-key` hooks in [.pre-commit-config.yaml](../../.pre-commit-config.yaml) (local, not a CI job) |
| Least-privilege workflow tokens | `permissions: contents: read` defaults and `persist-credentials: false` on checkouts in `ci.yml`, `codeql.yml`, `release.yml` |
| Third-party actions pinned by commit SHA | `release.yml`; `actions/setup-python` in `action.yml` |
| Release gate | Tagged commit must be on master; tag must equal the package version in four files; dated changelog section must exist (`verify` job in `release.yml`) |
| Release attestations | Image provenance (`mode=max`) and SBOM; PyPI Trusted Publishing (`release.yml`); never exercised, as no tag exists |
| Dependency update flow | [.github/dependabot.yml](../../.github/dependabot.yml) |
| Code review routing | [.github/CODEOWNERS](../../.github/CODEOWNERS) |

## Controls present today

The boundary table above lists the runtime controls with their paths. In addition:

- Every platform, connector and feature is off until configured (`config.env_bool` checks in `esyncbridge_agents/gateway/app.py`, `syncbridge/agents.py`, `esyncbridge_agents/nodes.py`).
- Request-controlled values are made single-line before logging (`syncbridge/logsafe.py`), and admin actions are audited with a PBKDF2 key fingerprint (`syncbridge/auth.py`, `syncbridge/store.py`).
- Bridged text is escaped per platform so it cannot trigger channel-wide mentions (for example `slack_escape` in `syncbridge/connectors/slack.py`, `gchat_escape` in `syncbridge/connectors/google_chat.py`).
- Message metadata, delivery logs and audit rows are purged after a retention period; node tasks are deleted after a retention period (`purge_older_than` in `syncbridge/store.py`; `expire` in `esyncbridge_agents/nodes.py`).
- `/metrics` is disabled unless enabled and can require a bearer token (`esyncbridge_agents/gateway/app.py`).
- Repository Sync plans are dry-run only and a mapping that asks for writes is rejected (`esyncbridge_core/plan.py`); the state file refuses secret-like keys (`esyncbridge_core/state.py`).
- The Google Workspace timesheet checks the caller in every client-callable function, locks mutations and hash-chains its audit sheet (`google-workspace/timesheet/src/Code.js`).
- Tests for these controls exist in `tests/test_security_hardening.py`, `tests/test_hardening.py`, `tests/test_scoped_keys.py` and `tests/test_ratelimit.py`; whether they pass on master was not verified for this document.

## Controls the design requires

These are design requirements from the organisation package, stated generically. They are not statements about the current code.

| Requirement | Source |
| --- | --- |
| Agents and connectors hold Z3 authority only: they propose typed requests within budgets and allowlists and never reach HAL or actuators, enlarge delegated authority, sign or program | ADR-207 decision 2; end-to-end flow cross-stage authority table |
| Forbidden flows F28 to F34 have negative tests in the owning repositories' CI | End-to-end flow stage 10 "Evidence and CI lane"; flow matrix |
| Enterprise connector proposals carry specific user rights and connector consent and are refused for unapproved recipients, channels or data scopes | Flow matrix row F26; catalog cluster Enterprise ("allowlist, consent, no physical command path") |
| Z3 admission criteria before any profile: separate identity, tool allowlist, no ambient credentials, budgets and boundary tests | EI14 acceptance criteria |
| Scoped connector permissions, context provenance, durable execution, resource budgets and unknown-outcome handling are verified | EI14 acceptance criteria |
| Approval is bound to the arguments of a side-effecting call; context is fresh and provenanced; negative tests cover prompt injection, tool authority escalation, blind replay and stale context | EC14 minimum semantics and negative test |
| MCP and external agent adapters do not expand authority | Register AO07 |
| Connectors are self-hosted or customer-run; no shared all-tenant credentials and no mandatory central hosted server | architecture.md, ownership table and profile S paragraph |
| GitHub issue and PR sync uses scoped permissions and explicit review and cannot modify production hardware, signing or unapproved code | architecture.md, profile S paragraph |
| No repository-local identity authority in an EoS profile; identity is delegated to eSec | ADR-207 decision 8 |
| Release signing stays with an independent release signer, separate from CI, agent and developer identities | ADR-205 decision 1; flow F31; end-to-end flow cross-stage authority table |
| No component enters a profile while private P0 or P1 findings are open, unless fixed or owner-accepted | ADR-207 decision 9; EI15 |
| Isolation claims need enforcement plus tests; names, containers and process boundaries alone are not isolation evidence | ADR-207 decision 10 |

## Current state

The repository documents a threat model and operator checklist in [SECURITY.md](../../SECURITY.md) and implements the controls listed above. It has no ADR-207 reference record, no EI14 Z3 admission record and no negative test for the forbidden flows. No compliance or certification claim is made here, and none is supported by evidence in the repository.

## Target state (v10.2.1)

- A `decisions/RATIFY-ADR-207.md` reference record that states Z3 as the zone of every runtime component and records current home versus target owner (ADR-207 ratification table).
- A zone for the nodes surface, or a statement that it is outside every profile (EI30).
- An EI14 admission record showing the Z3 criteria above, with boundary tests for flows F28, F29, F30 and F33, before the repository enters any profile (EI14, G9).
- A security-clearance attestation recorded by a maintainer with advisory access before profile admission, with no finding details in the public record (ADR-207 verification table; EI15).

## Gaps that are not security findings

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| No ADR-207 reference record with zone and current-home versus target-owner mapping | No `decisions/` directory at c05c406; ADR-207 ratification table lists `decisions/RATIFY-ADR-207.md` (ref) for this repository | [#8](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8) |
| No EI14 Z3 admission record and no forbidden-flow negative tests | No document or test in the repository maps the EI14 acceptance criteria or flows F28 to F33 to code or tests (`tests/`) | EI14 ([eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30)) |
| The nodes surface has no zone | End-to-end flow "Where the flow breaks today" item 28 | EI30 ([.github#62](https://github.com/embeddedos-org/.github/issues/62)); [#9](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/9) |
