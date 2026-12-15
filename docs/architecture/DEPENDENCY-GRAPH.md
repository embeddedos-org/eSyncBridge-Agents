# eSyncBridge-Agents: Dependency graph

- Status: Proposed
- Last verified against: master at c05c406
- Organisation design: EoS v10.2.1 (`.github/docs/ecosystem/`)

## Build and runtime dependencies

Version ranges are declared in [pyproject.toml](../../pyproject.toml). Exact versions with SHA-256 hashes are pinned in [requirements.lock](../../requirements.lock) (runtime, including the `postgres` extra) and [requirements-build.lock](../../requirements-build.lock) (build backend). The container image and the `postgres` and `live-smoke` CI jobs install from the locks with `--require-hashes` ([Dockerfile](../../Dockerfile), [.github/workflows/ci.yml](../../.github/workflows/ci.yml), [.github/workflows/live-smoke.yml](../../.github/workflows/live-smoke.yml)); the main `test` job installs from the ranges with `pip install -e ".[dev]"`.

| Dependency | Range (`pyproject.toml`) | Pinned (`requirements.lock`) | Used by |
| --- | --- | --- | --- |
| `google-genai` | `>=1.0` | 3.8.0 | `esyncbridge_agents/providers/gemini.py` |
| `anthropic` | `>=2.18` | 2.19.0 | `esyncbridge_agents/providers/anthropic_claude.py` |
| `openai` | `>=1.40` | 3.66.0 | `esyncbridge_agents/providers/openai_chat.py` |
| `fastapi` | `>=0.110` | 0.166.0 | `esyncbridge_agents/gateway/`, `syncbridge/app.py` |
| `starlette` | (transitive) | 1.10.0 | via FastAPI |
| `uvicorn[standard]` | `>=0.29` | 0.56.0 | container `CMD`, Render `startCommand` |
| `mcp` | `>=2.3,<3` | 2.3.0 | `esyncbridge_agents/mcp_server.py`, `esyncbridge_agents/mcp_client.py` |
| `slack_bolt` | `>=1.21` | 1.31.1 (`slack-bolt`) | `esyncbridge_agents/adapters/slack_bot.py` |
| `requests` | `>=2.31` | 2.34.2 | chat connectors in `syncbridge/connectors/`, `syncbridge/engine.py`, `syncbridge/agents.py`, `esyncbridge_agents/connectors/http.py`, `esyncbridge_agents/node_agent.py` |
| `google-auth` | `>=2.28` | 2.63.4 | Google token verification and service-account auth (`syncbridge/connectors/google_certs.py`, `syncbridge/connectors/google_chat.py`, `esyncbridge_agents/adapters/google_chat.py`) |
| `httpx2` | `>=2.10` | 2.18.1 | HTTP client for remote MCP servers (`esyncbridge_agents/mcp_client.py`) |
| `pydantic` | `>=2` | 2.14.4 | request models |
| `psycopg[binary]`, `psycopg-pool` (extra `postgres`) | `>=3.2` | 3.3.10, 3.3.4 | `syncbridge/db.py` |
| `setuptools` (build) | `>=77` | 84.2.1 (`requirements-build.lock`) | build backend |
| Dev tools: `pytest`, `pytest-cov`, `httpx`, `ruff`, `mypy`, `pyyaml`, `jsonschema` | ranges in `[project.optional-dependencies] dev` | not locked | CI `test` job |
| Audit ingest: `google-api-python-client`, `google-auth`, `google-cloud-bigquery` | n/a | 2.149.0, 2.35.0, 3.26.0 in [services/audit_ingest/requirements.txt](../../services/audit_ingest/requirements.txt) | `services/audit_ingest/main.py` |
| `esyncbridge_core` | standard library only | n/a | Action and CLI |
| Google Workspace timesheet | Node 22 in CI for tests only; no npm dependencies | [google-workspace/timesheet/package.json](../../google-workspace/timesheet/package.json) | tests |
| Container base image | `python:3.12-slim` (tag, not digest) | [Dockerfile](../../Dockerfile) | image |
| GitHub Actions | `release.yml` pins third-party actions by commit SHA; `action.yml` pins `actions/setup-python` by commit SHA; other `actions/*` and `github/codeql-action` steps use major tags | workflow files, [action.yml](../../action.yml) | CI and release |

Updates are proposed weekly by Dependabot for pip (root and `services/audit_ingest`), GitHub Actions and both Dockerfiles ([.github/dependabot.yml](../../.github/dependabot.yml)).

## Organisation repositories consumed and consuming

| Direction | Repository | Relation | Evidence |
| --- | --- | --- | --- |
| Consumed | `.github` | Organisation design package, ADR-207, CI allowlist (`governance/workflows.json`) | Adoption issue [#8](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/8); CI issue [#6](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/6) |
| Consumed | none at build or run time | No organisation repository is a code dependency | `pyproject.toml`, `requirements.lock` |
| Consuming | none recorded | No organisation repository pins or imports this one at c05c406; not verified across all 33 repositories | n/a |
| Co-owners (design) | eFlow, eVera, eSec | Co-owners of EI14 | backlog item EI14 |

## Dependency diagram

```mermaid
flowchart TB
    ESB["eSyncBridge-Agents"]
    subgraph Python["Python runtime (requirements.lock)"]
        FA["fastapi + starlette + uvicorn"]
        MCP["mcp 2.3.0"]
        SDK["google-genai, anthropic, openai"]
        SL["slack-bolt"]
        RQ["requests, httpx2, google-auth"]
        PG["psycopg + psycopg-pool (extra)"]
    end
    STD["Python standard library only"]
    CORE["esyncbridge_core (Action and CLI)"]
    ESB --> Python
    CORE --> STD
    ESB --> CORE
    subgraph Org["Organisation (design only)"]
        GH[".github (ADR-207, CI allowlist)"]
        EI14["EI14 co-owners: eFlow, eVera, eSec"]
    end
    ESB -.->|"references"| GH
    ESB -.->|"co-owns"| EI14
```

## Licence notes

- The repository is dual-licensed Apache-2.0 OR MIT ([LICENSE-APACHE](../../LICENSE-APACHE), [LICENSE-MIT](../../LICENSE-MIT); `license` in `pyproject.toml`; OCI label in `Dockerfile`).
- The repository has no third-party notices file, and the licences of locked dependencies are not recorded in the repository. Licence compatibility of the dependency set is not verified.
- Product names are used descriptively ([README.md](../../README.md) "License").

## Current state

- One Python distribution with three packages; runtime dependencies are exact-pinned with hashes for the container path; the `test` CI job resolves ranges.
- Python 3.11 or newer is required (`requires-python` in `pyproject.toml`); CI tests 3.11, 3.12 and 3.13.
- No organisation repository is a build or runtime dependency.

## Target state (v10.2.1)

- Remains an optional component: no EoS profile depends on it, and it depends on no EoS runtime component (adoption map role; ADR-207).
- If it enters a profile through EI14, its pinned dependency set and release record follow the composer and release rules for every component (ADR-207 decision 9; ADR-204 release scopes).
- A licence inventory accompanies releases; [docs/ARCHITECTURE_V2.md](../ARCHITECTURE_V2.md) "Release workflow" already lists dependency notices as a repository-local target.

## Gaps

| Gap | Evidence | Tracked by |
| --- | --- | --- |
| No dependency licence inventory or notices file | Repository root holds only `LICENSE-APACHE` and `LICENSE-MIT`; `docs/ARCHITECTURE_V2.md` lists dependency notices as a release output | [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
| The audit-ingest image is not built in CI | `services/audit_ingest/Dockerfile` exists; no job in `.github/workflows/` builds it (the `security` job runs `pip-audit` on its requirements) | [eSyncBridge-Agents#10](https://github.com/embeddedos-org/eSyncBridge-Agents/issues/10) |
