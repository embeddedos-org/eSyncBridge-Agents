# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Architecture V2** design ([docs/ARCHITECTURE_V2.md](docs/ARCHITECTURE_V2.md)): marketplace-native,
  customer-owned, no publisher cloud.
- **`esyncbridge_core`**, a new package that uses only the standard library. It provides:
  - a read-only GitHub inventory of issues and bugs, pull requests, contributors, workflow runs, releases and tags;
  - a customer-owned state file with incremental checkpoints;
  - dry-run sync plans with idempotency keys;
  - Markdown reports;
  - the `esyncbridge` CLI.
- **GitHub Action "eSyncBridge Repository Sync"**, published from this repository (`action.yml` at the root).
  Starter workflows and an example mapping are in `examples/github-action/`. It is released by the same
  `vX.Y.Z` tag as the Python package.
- **Free timesheets** (opt-in `timesheet` section):
  - time is logged with `/spend 1h30m` comments on issues and PRs;
  - output is per-person and per-issue totals plus a spreadsheet-safe `timesheet.csv`;
  - only members and collaborators count by default; there are rejection reasons and a ready-made weekly workflow.
- **Google Workspace timesheet** (`google-workspace/timesheet/`): a free, organization-wide timesheet that runs
  as an Apps Script web app on a Google Sheet. It provides:
  - weekly entry, manager approvals with reasons, and roles (employee, manager, payroll, admin);
  - no self-approval;
  - pay-period locking;
  - a hash-chained, append-only audit log;
  - payroll export that flags unapproved weeks.

  Employees never get access to the sheet. 26 Node tests run against faithful fakes of the Google services; not yet
  deployed in a real domain.
- **Microsoft 365 timesheet** (`microsoft-365/timesheet/`): SharePoint lists provisioned by `Deploy-Timesheet.ps1`
  (PnP.PowerShell, driven by `schema.json`, idempotent), plus a documented Power Automate approval flow on standard
  connectors. Features:
  - employees see only their own rows;
  - payroll reads an Approved Hours list that only the flow writes;
  - no self-approval;
  - pay-period lock;
  - version history on every list.

  28 PowerShell tests run against a fake PnP site; not yet run against a real tenant, and the flow itself is untested.
- **Connector manifest schema** and manifests in `catalog/`.
- **New CI job** that runs the Action against this repository on every push.

### Security
- Third-party actions in `release.yml` are pinned by commit SHA.
- API-key fingerprints in logs use salted PBKDF2 instead of SHA-256, and are computed only for valid keys.
- Request-controlled values are made single-line before they are logged (`syncbridge/logsafe.py`).

### Fixed
- Timesheet: comments from people outside the repository that only mention `/spend` or `/time` (for
  example an `.../timeline` link, prose about the command, a quote or a code block) are no longer listed as
  rejected `/spend` lines in the report.

## [0.1.0] - TBD

First public release. Everything is off until configured; one container runs the whole service, and several
instances can share a PostgreSQL database.

### Added

- **SyncBridge two-way message sync** between mapped channels on Slack, Microsoft Teams, Google Chat, Webex,
  Zoom Team Chat (experimental), Outlook mail and Gmail: signature/token-verified webhooks, normalization to one
  canonical message format, dedup and loop prevention, thread mapping where the platform allows it, mention
  escaping, delivery and audit logs that never store message bodies, and bridges managed through
  `/sync/v1/bridges` or declared in `SYNCBRIDGE_BRIDGES_JSON`.
- **Outlook mail and Gmail in both directions**: sender and subject bridged by default (previews opt-in),
  chat → email only to allow-listed recipients, and an `X-SyncBridge` header that keeps mail bridges loop-free.
- **Durable retry queue** for failed deliveries, with backoff and expiry (`SYNCBRIDGE_RETRY_HOURS`); retries only
  when the post cannot have landed, so messages are not duplicated.
- **AI agent core** with a tool registry and a shared tool loop that enforces each agent's tool allow-list and
  the `MAX_TOOL_CALLS` budget.
- **Multiple named agents** (`AGENTS_JSON` / `AGENTS_FILE`), each with its own prompt, tool allow-list, allowed
  channels, AI provider and model; usable as `!ask` / `!<agent>` in bridged channels.
- **AI providers**: Google Gemini, Anthropic Claude (official SDK, server-side fallbacks on by default), OpenAI,
  and any OpenAI-compatible server (Ollama, LM Studio, vLLM).
- **Connectors** for Jira, Salesforce and GitHub; write tools hidden unless `ALLOW_WRITE_TOOLS=true`.
- **Adapters**: Slack assistant bot (Socket Mode), Google Chat bot, and Jira and Salesforce webhooks.
- **API gateway** (FastAPI) with API-key auth, `/v1/chat`, `/v1/tools`, `/v1/agents`, and a mounted MCP server
  at `/mcp`; a stdio MCP server (`python -m esyncbridge_agents.mcp_server`).
- **MCP client**: any number of external MCP servers (`MCP_SERVERS`), their tools registered as
  `<server>__<tool>` and re-exported through the service's own `/mcp`.
- **Scoped API keys** (`AGENT_SCOPED_KEYS`) that tie a key to named agents and nodes.
- **Nodes** (`esyncbridge-node`): send prompts from chat or the API to Claude Code, Codex CLI, Gemini CLI or a
  custom command on your own machines, with pre-auth join, hashed node tokens, admin approval and revocation,
  outbound-only long polling and deny-by-default chat ACLs (`NODE_ACL`).
- **Google Workspace audit-log ingest** service (`services/audit_ingest/`, Reports API to BigQuery).
- `scripts/live_smoke.py` for opt-in checks against real providers, a deployed gateway and MCP servers.
- **PostgreSQL backend** (`DATABASE_URL`, `[postgres]` extra) so several gateway instances share state: message-id
  claims, retry-queue rows (leased), node tasks and chat follow-ups are claimed atomically.
- **Versioned schema migrations** for both stores, run once at startup under a lock; existing SQLite files upgrade
  in place, and a database from a newer release is refused rather than modified.
- **Per-API-key rate limiting** in the gateway (token buckets; separate budgets for AI routes, other routes and
  webhooks; `429` with `Retry-After`).
- **Prometheus metrics** at `/metrics` (off by default, optional bearer token): HTTP requests and latency, rate
  limiting, AI requests and SyncBridge deliveries.
- **`Retry-After` support** for platform 429/503 responses, jittered backoff, and long waits moved to the retry
  queue instead of blocking requests; agent tool connectors retry once on a short `Retry-After`.
- **Durable node results in chat**: the reply target is stored with the task, so results are posted after a
  gateway restart and by whichever instance is running.
- Docker image (non-root user, hash-pinned `requirements.lock`, health check, PostgreSQL driver included, SQLite
  data in `/data`) and a Render blueprint (`render.yaml`).
- Release automation: PyPI via Trusted Publishing, multi-arch image on GHCR with SBOM and provenance, GitHub
  Release notes from this file. CodeQL, Dependabot, pre-commit hooks and an opt-in live smoke workflow.
- CONTRIBUTING, Code of Conduct (Contributor Covenant 2.1), issue and pull request templates, CODEOWNERS.
- CI: ruff (with flake8-bandit security rules), mypy, pytest on Python 3.11–3.13 with a 90% coverage gate,
  PostgreSQL integration tests, pip-audit, and a Docker build-and-run smoke test.

### Changed

- Renamed from `eos-agents` to eSyncBridge-Agents. Legacy names (`EOS_API_KEYS`, `EOS_AGENT_URL`,
  `EOS_AGENT_API_KEY`, the `X-EoS-Webhook-Secret` header and the `ask_eos_agent` MCP tool) still work.

### Fixed

- Network failures while refreshing Gmail / Google Chat tokens are retried instead of dropping the message.
- Node agent: backoff no longer resets on every response, an unreachable gateway during registration no longer
  crashes the node, bad numeric settings exit cleanly, and `~` in `NODE_STATE_FILE` is expanded.
- Salesforce and Jira webhooks return 502 instead of 500 for unknown records/issues; Jira line breaks are kept;
  a temporary Webex error no longer disables bot-mention stripping.

### Security

- Google Chat and Gmail push tokens must come from the exact expected signer, not any `*.gserviceaccount.com`
  account.
- Webhook bodies are size-capped before buffering, malformed payloads return 400, signatures and keys are
  compared in constant time, Jira issue keys are validated against path traversal, and Graph resources must
  match exactly.

[Unreleased]: https://github.com/embeddedos-org/eSyncBridge-Agents/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/embeddedos-org/eSyncBridge-Agents/releases/tag/v0.1.0
