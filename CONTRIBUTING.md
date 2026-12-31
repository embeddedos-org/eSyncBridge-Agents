# Contributing to eSyncBridge-Agents

Thanks for helping. Bug reports, fixes, new connectors and documentation improvements are all welcome.
By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

**Security issues:** do not open a public issue. Use the repository's **Security** tab → **Report a
vulnerability** (see [SECURITY.md](SECURITY.md)).

## Development setup

Python 3.11, 3.12 and 3.13 are supported and tested in CI.

```bash
git clone https://github.com/embeddedos-org/eSyncBridge-Agents && cd eSyncBridge-Agents
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]" pip-audit
pre-commit install            # optional: runs ruff, gitleaks and hygiene hooks on every commit (pip install pre-commit)
```

You do not need any platform or AI-provider credentials to develop or run the tests. Copy `.env.example` to
`.env` only when you want to run the service against real platforms.

## Checks CI runs

Every push to `master` runs `.github/workflows/ci.yml`. On a pull request only the workflow guard runs until a
maintainer (or a trusted review bot) approves it; the approval starts the CI checks, and later pushes to the pull
request run them again. Run the same commands locally before you open a pull request:

```bash
ruff check .                  # lint, including flake8-bandit security rules (S)
mypy                          # type check (files listed in pyproject.toml)
pytest -q --cov=esyncbridge_agents --cov=syncbridge --cov-report=term-missing --cov-fail-under=90
pip-audit .                   # known-vulnerability scan of the package's dependencies
pip-audit -r services/audit_ingest/requirements.txt
```

CI runs the test job on Python 3.11, 3.12 and 3.13, and also builds the Docker image and checks that
`/healthz` and API-key auth work in the running container. **Coverage must stay at or above 90%.**

## Test conventions

- **No network.** Tests must pass offline. Never call a real platform, AI provider or MCP server from a test.
- **Mock HTTP.** Connectors call `requests`; tests replace `requests.request` (or the specific function) with
  `monkeypatch` and a fake that records calls and returns canned `requests.Response` objects. See
  `tests/test_agent_connectors.py` for the pattern.
- **Mock AI.** Use the `fake_ai` fixture from `tests/conftest.py` instead of calling a provider SDK.
- **No real secrets.** `tests/conftest.py` strips the developer's credential env vars before tests run. Set the
  variables a test needs with `monkeypatch.setenv` and obviously fake values. Fake secrets are allowed in
  `tests/` (ruff's `S` rules are disabled there), but never commit a real one.
- **Temporary state.** Use `tmp_path` for SQLite databases and files; do not write into the repository.
- **One behaviour per test**, named after what it checks (`test_slack_rejects_stale_timestamp`). Every bug fix
  should come with a regression test that fails without the fix.

Live checks against real services are opt-in and separate from the test suite: `python scripts/live_smoke.py`
(see the `smoke` job in the "Scheduled" workflow, `.github/workflows/scheduled.yml`, which a maintainer runs
manually).

## Adding a connector

There are two kinds:

**Agent tool connectors** (Jira, Salesforce, GitHub, …) give agents tools. Follow
[docs/CONNECTORS.md](docs/CONNECTORS.md):

1. Create `esyncbridge_agents/connectors/<name>.py`, call `register_connector(...)` with the env vars that
   enable it, and decorate each tool function with `@tool("<name>")`. Mark anything that changes data with
   `writes=True`.
2. Add the module to the import line in `esyncbridge_agents/connectors/__init__.py`.
3. Use the shared `http.request()` helper so the connector gets timeouts and readable errors. Validate any
   input that ends up in a URL or query.
4. Add the env vars to `.env.example`, `render.yaml` (`sync: false`) and
   [docs/CONFIGURATION.md](docs/CONFIGURATION.md).
5. Add tests with mocked HTTP, including the "not configured" path and input validation.

**SyncBridge platform connectors** (Slack, Teams, Webex, …) bridge messages. Subclass `Connector` in
`syncbridge/connectors/base.py`, implement inbound verification (reject anything unsigned with
`VerificationError`), parsing to `CanonicalMessage`, and sending (raise `DeliveryError` with the right
`retryable` flag), then register it in `syncbridge/connectors/__init__.py`. Add the platform to the support
matrix in the README and to [docs/SYNCBRIDGE.md](docs/SYNCBRIDGE.md). Tests must cover signature failures, replay
handling and loop prevention, not only the happy path.

Every connector is **off until configured**: it must do nothing when its env vars are missing.

## Commits and pull requests

- Branch from `master`; keep each pull request to one logical change.
- Write commit subjects in the imperative mood ("Add Notion connector", "Fix Webex retry on 429"), with a body
  that says why when it is not obvious.
- Fill in the pull request template: what changed, why, and how you tested it.
- Update docs (README, `docs/`, `.env.example`) when behaviour or configuration changes, and add a line under
  `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md).
- All CI checks must pass. A maintainer reviews every pull request before it is merged.
- Do not commit secrets, `.env` files, databases or build output. The pre-commit hooks include gitleaks.
- Do not add GitHub Actions workflow files. This repository may only have the workflow files listed in governance/workflows.json in embeddedos-org/.github (ci.yml, pr-policy.yml, codeql.yml, scorecard.yml, scheduled.yml, release.yml, docs.yml). Add a job to one of those files; CI's workflow-guard job fails on any other file.

## Licensing of contributions

This project is dual-licensed under [Apache-2.0](LICENSE-APACHE) or [MIT](LICENSE-MIT), at your option.
Contributions follow the *inbound = outbound* rule: unless you explicitly state otherwise, any contribution you
intentionally submit for inclusion is dual-licensed the same way, without any additional terms or conditions.
There is no CLA and no DCO sign-off requirement.

## Dependencies

- Runtime dependencies are declared in `pyproject.toml`. The Docker image installs from `requirements.lock`, a
  fully pinned, hash-checked lock of those dependencies.
- After changing `dependencies` in `pyproject.toml`, regenerate the lock and commit it in the same pull request:

  ```bash
  uv pip compile pyproject.toml --extra postgres --universal --generate-hashes -o requirements.lock --python-version 3.12
  ```

- Dependabot opens weekly pull requests for Python packages, GitHub Actions and the Docker base image.

## Release process (maintainers)

1. Move the `## [Unreleased]` entries in `CHANGELOG.md` under a new `## [X.Y.Z] - YYYY-MM-DD` heading and add the
   compare link at the bottom.
2. Set the version to `X.Y.Z` in all three places: `version` in `pyproject.toml`, and `__version__` in
   `esyncbridge_agents/__init__.py` and `syncbridge/__init__.py`. Merge to `master`.
3. Tag the merge commit and push the tag:

   ```bash
   git tag -s vX.Y.Z -m "vX.Y.Z" && git push origin vX.Y.Z
   ```

4. `.github/workflows/release.yml` then runs the CI checks, verifies the tag matches the `pyproject.toml`
   version, builds the sdist and wheel, publishes them to PyPI with Trusted Publishing, pushes a multi-arch
   (amd64, arm64) image with provenance and SBOM to `ghcr.io/embeddedos-org/esyncbridge-agents` tagged `X.Y.Z`
   and `latest`, and creates a GitHub Release with the notes from `CHANGELOG.md`.
5. Before tagging, run `gitleaks git . --redact`, and optionally the live smoke checks (the "Scheduled" workflow)
   against a staging deployment.
