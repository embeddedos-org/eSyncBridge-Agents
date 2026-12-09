## What and why

<!-- What does this change, and why is it needed? Link the issue it fixes, e.g. "Fixes #123". -->

## How it was tested

<!-- Commands you ran and their results. New behaviour and bug fixes need tests (mocked HTTP, no network). -->

## Checklist

- [ ] `ruff check .` passes
- [ ] `mypy` passes
- [ ] `pytest -q --cov=esyncbridge_agents --cov=syncbridge --cov-fail-under=90` passes
- [ ] Tests added or updated for the change (no network access; HTTP and AI calls mocked)
- [ ] Docs updated where behaviour or configuration changed (README, `docs/`, `.env.example`, `render.yaml`)
- [ ] `CHANGELOG.md` updated under `## [Unreleased]`
- [ ] If `pyproject.toml` dependencies changed, `requirements.lock` was regenerated (see CONTRIBUTING.md)
- [ ] No secrets, `.env` files, databases or build output committed

## Security impact

<!-- New scopes, permissions, endpoints, stored data, write tools, or changes to auth/verification? Write "None" if not. -->

By submitting this pull request, I agree that my contribution is dual-licensed under Apache-2.0 OR MIT, as
described in CONTRIBUTING.md.
