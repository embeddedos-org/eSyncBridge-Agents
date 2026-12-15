# eSyncBridge-Agents: Security architecture

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

This file describes assets, trust boundaries, identities and controls. Open security findings are tracked through private security advisories (backlog item EI15); this document does not describe them. Vulnerabilities are reported privately as described in [SECURITY.md](../../SECURITY.md).

## Assets

| Asset | Where it lives |
| --- | --- |
| Platform app credentials (chat, mail, Jira, Salesforce, GitHub) | Environment variables of the operator's deployment ([.env.example](../../.env.example), [docs/CONFIGURATION.md](../CONFIGURATION.md)) |
| AI provider keys | Environment variables (`esyncbridge_agents/providers/`) |
| Gateway and SyncBridge API keys, scoped keys, webhook secrets | Environment variables (`esyncbridge_agents/gateway/auth.py`, `syncbridge/auth.py`) |
| Node pre-auth keys and node tokens | Gateway environment; token hashes in the nodes database; the node's own token in `NODE_STATE_FILE` (`esyncbridge_agents/nodes.py`, `esyncbridge_agents/node_agent.py`) |
| Message content in transit and in the retry queue; node prompts and outputs | Process memory; `retry_queue` and `tasks` tables (`syncbridge/store.py`, `esyncbridge_agents/nodes.py`) |
| Bridge mappings, delivery and audit logs | SyncBridge database (`syncbridge/store.py`) |
| Repository inventory, plans, state and timesheets | Files in the caller's workspace (`esyncbridge_core/`) |
| Workspace audit events | Customer BigQuery project (`services/audit_ingest/main.py`) |
| Release channels: PyPI project, `ghcr.io/embeddedos-org/esyncbridge-agents`, GitHub Releases, the Action tag | [.github/workflows/release.yml](../../.github/workflows/release.yml) |

## Trust boundaries and zones

ADR-207 places agents and connectors in zone Z3 (end-to-end flow, cross-stage authority table). The repository's runtime sits entirely outside the EoS device and gateway zones Z0 to Z2 and has no interface to them (see [SYSTEM-OVERVIEW.md](SYSTEM-OVERVIEW.md#out-of-scope)). Its CI and release identities are Z5.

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
    subgraph OPM["Operator-owned machines"]
        NODE["esyncbridge-node + runner"]
    end
    subgraph Z5["Z5: GitHub CI and release"]
        CI["ci.yml, codeql.yml"]
        REL["release.yml (OIDC to PyPI, ghcr.io)"]
    end
    subgraph EOS["EoS Z0 to Z2 (device, trust, local services)"]
        CTRL["Controller, HAL, policy"]
    end
    PL -->|"B1: signed webhooks"| GW
    API -->|"B2: API keys"| GW
    GW -->|"B3: outbound credentials"| TOOLS
    GW -->|"B3"| AIP
    NODE -->|"B4: node token, outbound only"| GW
    GW --- DB
    GW -.->|"no interface"| CTRL
```

| Boundary | Crossing | Control present (path) |
| --- | --- | --- |
| B1 platform to SyncBridge | Inbound webhooks | Per-connector signature, token or `clientState` verification before processing (`syncbridge/connectors/*.py`; helpers `hmac_hex`, `check_timestamp`, `safe_equals` in `syncbridge/connectors/base.py`; Google signer checks in `syncbridge/connectors/google_certs.py` and `esyncbridge_agents/adapters/google_chat.py`); request body size limit (`read_limited_body` in `syncbridge/app.py`) |
| B2 caller to gateway | REST, MCP, webhooks | Full and scoped keys compared in constant time (`esyncbridge_agents/gateway/auth.py`); separate SyncBridge admin keys (`syncbridge/auth.py`); shared-secret webhooks (`require_shared_secret`); per-caller rate limits by route class (`esyncbridge_agents/gateway/middleware.py`, `esyncbridge_agents/ratelimit.py`) |
| B3 gateway to third parties | Tool calls, model calls, deliveries | Per-agent tool allow-lists and call budget (`Agent.allows_tool` in `esyncbridge_agents/agents.py`; `ToolRunner` in `esyncbridge_agents/providers/base.py`); write tools offered only with `ALLOW_WRITE_TOOLS` (`tools.available` in `esyncbridge_agents/tools.py`); external MCP URLs restricted to https or localhost (`parse_servers` in `esyncbridge_agents/mcp_client.py`); outbound email only to allow-listed recipients ([docs/SYNCBRIDGE.md](../SYNCBRIDGE.md)) |
| B4 node to gateway | Long-poll and results | Pre-auth key, admin approval by default, token stored as a hash, revocation (`esyncbridge_agents/nodes.py`); runner gets a fixed argv with no shell and an environment without `NODE_*` variables (`build_argv`, `child_env`, `run_task` in `esyncbridge_agents/node_agent.py`); chat access per node through `NODE_ACL` (`syncbridge/agents.py`) |
| Chat text to model | Untrusted text reaching an agent | Agents off by default, per-channel allow-list, chat text wrapped and labelled as data, tools off unless enabled (`syncbridge/agents.py`) |
| Action runner to GitHub | Repository Sync reads | GET-only client to one API origin (`esyncbridge_core/github.py`); inputs passed only as environment variables and run with `python -I` ([action.yml](../../action.yml), `esyncbridge_core/github_action.py`); output paths kept inside the workspace (`_in_workspace` in `esyncbridge_core/github_action.py`) |

## Identities, keys and signing (ADR-205)

| Identity | Holder | Scope |
| --- | --- | --- |
| Gateway full key | API callers trusted by the operator | All `/v1` routes and `/mcp` (`esyncbridge_agents/gateway/auth.py`) |
| Gateway scoped key | Apps and teams | Named agents and nodes only (`AGENT_SCOPED_KEYS`) |
| SyncBridge admin key | Bridge administrators | `/sync/v1/*` (`syncbridge/auth.py`) |
| Node token | One node | Poll and report for that node (`esyncbridge_agents/nodes.py`) |
| Platform and provider credentials | The deployment | Each platform's own scopes, set by the operator ([docs/SYNCBRIDGE.md](../SYNCBRIDGE.md)) |
| `GITHUB_TOKEN` or a customer-owned GitHub App token | Caller's workflow | Read scopes declared by the caller ([docs/github-app-setup.md](../github-app-setup.md)) |
| PyPI publishing identity | `publish-pypi` job, OIDC Trusted Publishing in the `pypi` environment | No stored API token (`release.yml`) |
| Container registry identity | `image` job with `packages: write` | `ghcr.io/embeddedos-org/esyncbridge-agents` (`release.yml`) |

ADR-205 separates release signing from every engineering and agent identity. No agent, node or connector identity in this repository has release, signing or device-programming authority, and the repository holds no EoS signing keys.

## Supply-chain controls

| Control | Path |
| --- | --- |
| Hash-pinned runtime and build dependencies for the image | [requirements.lock](../../requirements.lock), [requirements-build.lock](../../requirements-build.lock), [Dockerfile](../../Dockerfile) |
| Container runs as a non-root user | [Dockerfile](../../Dockerfile) (`USER app`) |
| Dependency vulnerability scan | `security` job (`pip-audit`) in [.github/workflows/ci.yml](../../.github/workflows/ci.yml) |
| Static analysis | ruff with flake8-bandit rules (`[tool.ruff.lint]` in [pyproject.toml](../../pyproject.toml)); CodeQL for Python and Actions ([.github/workflows/codeql.yml](../../.github/workflows/codeql.yml)) |
| Secret scanning before commit | gitleaks and `detect-private-key` hooks in [.pre-commit-config.yaml](../../.pre-commit-config.yaml) (local, not a CI job) |
| Least-privilege workflow tokens | `permissions: contents: read` defaults and `persist-credentials: false` on checkouts in `ci.yml`, `codeql.yml`, `release.yml` |
| Third-party actions pinned by commit SHA | `release.yml`; `actions/setup-python` in `action.yml` |
| Release gate | Tagged commit must be on master; tag must equal the package version; changelog section must exist (`verify` job in `release.yml`) |
| Release attestations | Image provenance (`mode=max`) and SBOM; PyPI Trusted Publishing (`release.yml`); never exercised, as no tag exists |
| Dependency update flow | [.github/dependabot.yml](../../.github/dependabot.yml) |
| Code review routing | [.github/CODEOWNERS](../../.github/CODEOWNERS) |

## Controls present today

The boundary table above lists the runtime controls with their paths. In addition:

- Every platform, connector and feature is off until configured (`config.env_bool` checks in `esyncbridge_agents/gateway/app.py`, `syncbridge/agents.py`, `esyncbridge_agents/nodes.py`).
- Request-controlled values are made single-line before logging (`syncbridge/logsafe.py`), and admin actions are audited with a PBKDF2 key fingerprint (`syncbridge/auth.py`, `syncbridge/store.py`).
- Bridged text is escaped per platform so it cannot trigger channel-wide mentions (for example the escape function in `syncbridge/connectors/slack.py`).
- Message metadata, delivery logs and audit rows are purged after a retention period; node tasks are deleted after a retention period (`purge_older_than` in `syncbridge/store.py`; `expire` in `esyncbridge_agents/nodes.py`).
- `/metrics` is disabled unless enabled and can require a bearer token (`esyncbridge_agents/gateway/app.py`).
- Tests for these controls exist in `tests/test_security_hardening.py`, `tests/test_hardening.py`, `tests/test_scoped_keys.py` and `tests/test_ratelimit.py`; whether they pass on master was not verified for this document.

## Controls the design requires

These are design requirements from the organisation package, stated generically. They are not statements about the current code.

| Requirement | Source |
| --- | --- |
| Agents and connectors hold Z3 authority only: they propose typed requests within budgets and allowlists and never reach HAL or actuators, enlarge delegated authority, sign or program | ADR-207 decision 2; end-to-end flow cross-stage authority table |
| Z3 admission criteria before any profile: separate identity, tool allowlist, no ambient credentials, budgets and boundary tests | EI14 acceptance criteria |
| Scoped connector permissions, context provenance, durable execution, resource budgets and unknown-outcome handling are verified | EI14 acceptance criteria |
| Approval is bound to the arguments of a side-effecting call; context is fresh and provenanced; negative tests cover prompt injection, tool authority escalation, blind replay and stale context | EC14 minimum semantics and negative test |
| Connectors are self-hosted or customer-run; no shared all-tenant credentials and no mandatory central hosted server | architecture.md, ownership table and profile S paragraph |
| GitHub issue and PR sync uses scoped permissions and explicit review and cannot modify production hardware, signing or unapproved code | architecture.md, profile S paragraph |
| Release signing stays with an independent release signer, separate from CI, agent and developer identities | ADR-205 decision 1; end-to-end flow cross-stage authority table |
| No component enters a profile while private P0 or P1 findings are open, unless fixed or owner-accepted | ADR-207 decision 9; EI15 |
| Isolation claims need enforcement plus tests; names, containers and process boundaries alone are not isolation evidence | ADR-207 decision 10 |

## Current state

The repository documents a threat model and operator checklist in [SECURITY.md](../../SECURITY.md) and implements the controls listed above. It has no ADR-207 reference record and no EI14 Z3 admission record. No compliance or certification claim is made here, and none is supported by evidence in the repository.

## Target state (v10.2.1)

- A `decisions/RATIFY-ADR-207.md` reference record that states Z3 as the zone of every runtime component and records current home versus target owner (ADR-207 ratification table).
- An EI14 admission record showing the Z3 criteria above, with boundary tests, before the repository enters any profile (EI14, G9).
- A security-clearance attestation recorded by a maintainer with advisory access before profile admission, with no finding details in the public record (ADR-207 verification table; EI15).

## Gaps that are not security findings

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| No ADR-207 reference record with zone and current-home versus target-owner mapping | No `decisions/` directory at c05c406; ADR-207 ratification table lists `decisions/RATIFY-ADR-207.md` (ref) for this repository | [#8](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8) |
| No EI14 Z3 admission record | No document or test in the repository maps the EI14 acceptance criteria to code or tests | EI14 ([eFlow#30](https://github.com/embeddedos-org/eFlow/issues/30)) |
