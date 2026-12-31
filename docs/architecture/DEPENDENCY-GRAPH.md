# eSyncBridge-Agents: Dependency graph

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

## Build and runtime dependencies

Version ranges are declared in [pyproject.toml](../../pyproject.toml). Exact versions with SHA-256 hashes are pinned in [requirements.lock](../../requirements.lock) (runtime, including the `postgres` extra; generated with `uv pip compile ... --generate-hashes --python-version 3.12` per the [Dockerfile](../../Dockerfile) comment) and [requirements-build.lock](../../requirements-build.lock) (build backend). The container image and the `postgres` and `live-smoke` CI jobs install from the locks with `--require-hashes` ([Dockerfile](../../Dockerfile), [.github/workflows/ci.yml](../../.github/workflows/ci.yml), [.github/workflows/live-smoke.yml](../../.github/workflows/live-smoke.yml)); the main `test` job installs from the ranges with `pip install -e ".[dev]"`.

### Python runtime (subsystems 1 to 11)

| Dependency | Range (`pyproject.toml`) | Pinned (`requirements.lock`) | Used by |
| --- | --- | --- | --- |
| `google-genai` | `>=1.0` | 3.8.0 | `esyncbridge_agents/providers/gemini.py` |
| `anthropic` | `>=2.18` | 2.19.0 | `esyncbridge_agents/providers/anthropic_claude.py` |
| `openai` | `>=1.40` | 3.66.0 | `esyncbridge_agents/providers/openai_chat.py` |
| `fastapi` | `>=0.110` | 0.166.0 | `esyncbridge_agents/gateway/`, `esyncbridge_agents/adapters/`, `syncbridge/app.py` |
| `starlette` | (transitive) | 1.10.0 | via FastAPI; `GatewayMiddleware` route matching |
| `uvicorn[standard]` | `>=0.29` | 0.56.0 | container `CMD`, Render `startCommand` |
| `mcp` | `>=2.3,<3` | 2.3.0 | `esyncbridge_agents/mcp_server.py`, `esyncbridge_agents/mcp_client.py` |
| `slack_bolt` | `>=1.21` | 1.31.1 (`slack-bolt`) | `esyncbridge_agents/adapters/slack_bot.py` |
| `requests` | `>=2.31` | 2.34.2 | chat connectors in `syncbridge/connectors/`, `syncbridge/engine.py`, `syncbridge/agents.py`, `esyncbridge_agents/connectors/http.py`, `esyncbridge_agents/node_agent.py` |
| `google-auth` | `>=2.28` | 2.63.4 | Google token verification and service-account auth (`syncbridge/connectors/google_certs.py`, `syncbridge/connectors/google_chat.py`, `syncbridge/connectors/gmail.py`, `esyncbridge_agents/adapters/google_chat.py`) |
| `httpx2` | `>=2.10` | 2.18.1 | HTTP client for remote MCP servers (`esyncbridge_agents/mcp_client.py`) |
| `pydantic` | `>=2` | 2.14.4 | request models (`ChatRequest`, `BridgeIn`, `JiraEvent`, `TaskRequest`) |
| `psycopg[binary]`, `psycopg-pool` (extra `postgres`) | `>=3.2` | 3.3.10 (`psycopg`, `psycopg-binary`), 3.3.4 | `syncbridge/db.py` (`PostgresDatabase`) |

### Build, test and tooling

| Dependency | Version | Where pinned | Used by |
| --- | --- | --- | --- |
| `setuptools` (build backend) | `>=77`; 84.2.1 locked | `pyproject.toml` `[build-system]`; `requirements-build.lock` | package build |
| `pytest`, `pytest-cov`, `httpx`, `ruff`, `mypy`, `pyyaml`, `jsonschema` | ranges only (`pytest>=8`, `ruff>=0.5`, `mypy>=1.10`, ...) | `[project.optional-dependencies] dev` in `pyproject.toml`; not locked | CI `test` job; `pyyaml` and `jsonschema` validate `catalog/` |
| `build`, `twine` | unpinned | `release.yml` `build` job (`pip install build twine`) | sdist and wheel |
| `pip-audit` | unpinned | `ci.yml` `security` job | dependency scan |
| Python | `>=3.11`; CI matrix 3.11, 3.12, 3.13; Action and image use 3.12 | `requires-python` in `pyproject.toml`; `ci.yml`; `action.yml`; `Dockerfile` | all Python subsystems |
| Node.js | 22 in CI; the package description says "Node 20+" | `ci.yml` `google-workspace-timesheet` job; [google-workspace/timesheet/package.json](../../google-workspace/timesheet/package.json) `description` | timesheet tests only (no npm dependencies) |
| PowerShell and `PnP.PowerShell` | PowerShell 7.2 or newer; module unpinned | [Deploy-Timesheet.ps1](../../microsoft-365/timesheet/Deploy-Timesheet.ps1) header comment | Microsoft 365 timesheet at run time |
| PostgreSQL service | `postgres:17` image tag | `ci.yml` `postgres` job | PostgreSQL backend tests |
| Pre-commit hooks | `pre-commit-hooks` v6.0.0, `ruff-pre-commit` v0.17.6, `gitleaks` v8.30.1 | [.pre-commit-config.yaml](../../.pre-commit-config.yaml) | local checks only |

### Audit-log ingest (subsystem 17)

| Dependency | Version | Where pinned |
| --- | --- | --- |
| `google-api-python-client` | 2.149.0 | [services/audit_ingest/requirements.txt](../../services/audit_ingest/requirements.txt) (exact, no hashes) |
| `google-auth` | 2.35.0 (the root lock pins 2.63.4 for the gateway image) | same |
| `google-cloud-bigquery` | 3.26.0 | same |
| Base image | `python:3.12-slim` (tag, not digest) | [services/audit_ingest/Dockerfile](../../services/audit_ingest/Dockerfile) |

### Standard-library-only and non-Python parts

| Part | Dependencies |
| --- | --- |
| `esyncbridge_core/` (Repository Sync) | Python standard library only ([`esyncbridge_core/__init__.py`](../../esyncbridge_core/__init__.py)); run with `python -I` by the Action |
| `esyncbridge_agents/metrics.py`, `esyncbridge_agents/ratelimit.py` | Standard library only |
| `google-workspace/timesheet/src/` | Google Apps Script V8 runtime and services; OAuth scopes in `src/appsscript.json` |

### Container and workflow actions

| Item | Version | Where pinned |
| --- | --- | --- |
| Container base image | `python:3.12-slim` (tag, not digest) | [Dockerfile](../../Dockerfile) |
| `actions/setup-python` in the composite Action | commit `6d4fd22b...` (v7.1.0) | [action.yml](../../action.yml) |
| Third-party actions in `release.yml` | commit SHAs: `pypa/gh-action-pypi-publish` (v1.14.3), `docker/setup-qemu-action` (v4.4.0), `docker/setup-buildx-action` (v4.4.1), `docker/build-push-action` (v7.4.0), `docker/login-action` (v4.8.0), `docker/metadata-action` (v6.2.0) | [.github/workflows/release.yml](../../.github/workflows/release.yml) |
| `actions/checkout`, `actions/setup-python`, `actions/setup-node`, `actions/upload-artifact`, `actions/download-artifact` | major tags (`@v7`, `@v8`) | `ci.yml`, `codeql.yml`, `release.yml`, `live-smoke.yml` |
| `github/codeql-action/init`, `analyze` | major tag `@v4` | [.github/workflows/codeql.yml](../../.github/workflows/codeql.yml) |

Updates are proposed weekly by Dependabot for pip (root and `services/audit_ingest`), GitHub Actions and both Dockerfiles ([.github/dependabot.yml](../../.github/dependabot.yml)).

### Vendored components

None. `git ls-files` at c05c406 shows no vendored third-party source, no submodule and no `node_modules`; `requirements.lock` and `requirements-build.lock` are lockfiles, and `docs/ARCHITECTURE_V2.docx` is a document.

## Internal package dependencies

```mermaid
flowchart LR
    GWY["esyncbridge_agents.gateway"] --> AGC["esyncbridge_agents (ai, agents, tools, providers, mcp_*)"]
    GWY --> NDS["esyncbridge_agents.nodes"]
    GWY -->|"mount /sync when enabled"| SBA["syncbridge.app"]
    GWY --> LGS["syncbridge.logsafe"]
    NDS --> DBL["syncbridge.db"]
    SBA --> ENG["syncbridge.engine"]
    ENG --> STO["syncbridge.store"]
    STO --> DBL
    ENG -->|"metrics, follow-ups"| AGC
    ENG --> NDS
    SBA --> CHA["syncbridge.agents"]
    CHA -->|"AGENT_BACKEND=local"| AGC
    CHA -->|"AGENT_BACKEND=remote: HTTPS /v1/chat"| RGW["another gateway"]
    CORE["esyncbridge_core"] --> STD["standard library only"]
```

## Organisation repositories consumed and consuming

| Direction | Repository | Relation | Evidence |
| --- | --- | --- | --- |
| Consumed | `.github` | Organisation design package, ADR-207, CI allowlist (`governance/workflows.json`) | Adoption issue [#8](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8); CI issue [#6](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/6) |
| Consumed | none at build or run time | No organisation repository is a code dependency | `pyproject.toml`, `requirements.lock` |
| Consuming | none recorded | No organisation repository pins or imports this one at c05c406; not verified across all 33 repositories | not applicable |
| Design neighbours | eFlow, eVera, eSec | Co-owners of EI14; eFlow co-owns K08 and AO07; eFlow or a new owner is the flow F13 and F26 consumer (OD-9) | backlog item EI14; capability register |
| Design neighbours | eOffice, eApps | Co-homes of the Enterprise cluster; owners of S2-41 and S2-45 with this repository as adapter or connector | component catalog; capability register |
| Design neighbours | eDB | EC14 co-producer; planned governed context (flow F12) | contract index row EC14; diagram 06 node CTX |

## Dependency diagram

```mermaid
flowchart TB
    ESB["eSyncBridge-Agents"]
    subgraph Python["Python runtime (requirements.lock)"]
        FA["fastapi 0.166.0 + starlette 1.10.0 + uvicorn 0.56.0"]
        MCP["mcp 2.3.0 + httpx2 2.18.1"]
        SDK["google-genai 3.8.0, anthropic 2.19.0, openai 3.66.0"]
        SL["slack-bolt 1.31.1"]
        RQ["requests 2.34.2, google-auth 2.63.4, pydantic 2.14.4"]
        PG["psycopg 3.3.10 + psycopg-pool 3.3.4 (extra)"]
    end
    STD["Python standard library only"]
    CORE["esyncbridge_core (Action and CLI)"]
    AUD["services/audit_ingest (own requirements.txt)"]
    ESB --> Python
    CORE --> STD
    ESB --> CORE
    ESB --> AUD
    subgraph Org["Organisation (design only)"]
        GH[".github (ADR-207, CI allowlist)"]
        EI14["EI14 co-owners: eFlow, eVera, eSec"]
        ENT["Enterprise cluster co-home: eOffice"]
    end
    ESB -.->|"references"| GH
    ESB -.->|"co-owns"| EI14
    ESB -.->|"shares cluster"| ENT
```

## Licence notes

- The repository is dual-licensed Apache-2.0 OR MIT ([LICENSE-APACHE](../../LICENSE-APACHE), [LICENSE-MIT](../../LICENSE-MIT); `license` and `license-files` in `pyproject.toml`; OCI label in `Dockerfile`; `license` in `google-workspace/timesheet/package.json`).
- The repository has no third-party notices file, and the licences of locked dependencies are not recorded in the repository. Licence compatibility of the dependency set is not verified.
- Product names are used descriptively ([README.md](../../README.md) "License").

## Current state

- One Python distribution with three packages; runtime dependencies are exact-pinned with hashes for the container path; the `test` CI job resolves ranges, and dev tools are not locked.
- The audit-ingest service pins its own dependencies separately (exact versions, no hashes) and is not part of the container image.
- No organisation repository is a build or runtime dependency.

## Target state (v10.2.1)

- Remains an optional component: no EoS profile depends on it, and it depends on no EoS runtime component (adoption map role; ADR-207).
- If it enters a profile through EI14, its pinned dependency set and release record follow the composer and release rules for every component (ADR-207 decision 9; ADR-204 release scopes; EI27 requires checksums, SBOM, provenance and an EC07 component manifest with each release).
- When flows F13 and F26 are implemented, the only new organisation dependency is the Z2 workflow owner chosen in OD-9, through a contract-index interface.
- A licence inventory accompanies releases; [docs/ARCHITECTURE_V2.md](../ARCHITECTURE_V2.md) "Release workflow" already lists dependency notices as a repository-local target.

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| No dependency licence inventory or notices file | Repository root holds only `LICENSE-APACHE` and `LICENSE-MIT`; `docs/ARCHITECTURE_V2.md` lists dependency notices as a release output | [#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) (related EI35) |
| The audit-ingest image is not built in CI | `services/audit_ingest/Dockerfile` exists; no job in `.github/workflows/` builds it (the `security` job runs `pip-audit` on its requirements) | [#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
