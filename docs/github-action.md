# GitHub Action and `esyncbridge` CLI (V0.1, alpha)

This is the first release track of [Architecture V2](ARCHITECTURE_V2.md): profile **N2 (event job)** on
GitHub Actions, plus **N3 (existing client)** through the CLI.

Everything runs in the customer's own account. EmbeddedOS operates no server, holds no credentials and
receives no data.

| Piece | Where |
|---|---|
| Core logic (standard library only) | `esyncbridge_core/` |
| Action (composite) | `action.yml` at the repository root, running `esyncbridge_core/github_action.py` |
| Starter workflows and example mapping | `examples/github-action/` |
| Connector manifests | `catalog/connectors/*.yaml`, validated by `catalog/schema/connector-manifest.schema.json` |
| Release | `.github/workflows/release.yml`: one tag `vX.Y.Z` releases the Python package, the container image and the Action |

## What V0.1 does and does not do

| Does | Does not (yet) |
|---|---|
| Read issues, bugs, PRs, contributors, workflow runs, releases and tags (one or more repositories) | Write to any system: there is no write code |
| Job summary, `inventory.json`, `report.md` | Review decisions and per-PR check results (planned for V0.2) |
| Incremental issue checkpoints in a state file you own | Git mirroring (planned for V0.3) |
| Dry-run sync plans (`create`, `update`, `orphaned`) from a mapping | Apply plans, or call Jira, GitLab or other targets (planned for V0.3) |
| GitHub Enterprise Server via `GITHUB_API_URL` | Any non-GitHub platform package (planned for V0.4 and later) |

## Timesheets (free, from `/spend` comments)

Teams log time where the work happens, as a comment line on any issue or pull request. The syntax is the same as GitLab's:

```text
/spend 1h30m                      today (the comment's date)
/spend 2h 2026-12-10 login bug    a specific date, with a note
/spend -30m                       correction
/time 45m                         alias
```

Units:
- `m` is minutes, and `h` is hours (`1.5h` is allowed);
- `d` is 8 hours.

Add `timesheet` to `sections`, and set `timesheet-since` (`7d`, `30d` or `YYYY-MM-DD`; default `30d`). The action then writes:
- `timesheet.csv` with the columns `date, user, repository, issue, minutes, hours, note, url`, ready for Excel, Google Sheets or a payroll import;
- a per-person and per-issue summary in the report;
- outputs `timesheet-file` and `timesheet-hours`.

A ready-made weekly workflow is in `examples/github-action/workflow-templates/esyncbridge-timesheet.yml`.

Rules:
- Only lines that **start** with the command count. Quoted lines (`>`) and fenced code blocks are ignored.
- Editing a comment changes its entries, and deleting it removes them. Each run recomputes the window from the current comments.
- By default only owners, members and collaborators can log time, so outsiders on a public repository cannot add hours. To accept others, set `timesheet-allow-external: "true"`.
- Bots never count.
- An entry over 24 h, a future date or an unparseable line is **not counted**. It is listed in the report with the reason.
- CSV text cells that start with `=`, `+`, `-` or `@` are prefixed with `'`, so opening the file in a spreadsheet cannot run a formula.
- Time is only what people report. eSyncBridge never infers working time from commits or activity.

Limits:
- Up to 5,000 comments per repository per run, which is about 50 API requests. A run that hits the cap says so in the report.
- This covers teams who work in GitHub. For an organization-wide timesheet with approvals for everyone, see [google-workspace/timesheet/](../google-workspace/timesheet/).

## Synchronization contract (as implemented)

1. **Read.** Only `GET` requests go to one origin. Paginated `Link` URLs that point elsewhere are refused, and redirects are not followed.
2. **Normalize.** Only the fields in the inventory schema are kept. Commit emails and user profiles are never requested. Issue and PR bodies arrive in GitHub's list responses but are discarded, never stored or written out.
3. **Plan.**
   - Each source item gets a stable key: `github:<repository id>:issue:<issue id>`.
   - Each target field set gets a SHA-256 content hash.
   - Each operation gets an idempotency key, made from the target, the source key and the hash.
   - Re-running on unchanged input yields identical keys.
4. **Authorize.** Plans are always `dry_run: true`, and a mapping with `write_enabled: true` is rejected.
5. **Checkpoint.**
   - Incremental runs read issues oldest-first from the checkpoint. The checkpoint moves to the newest `updated_at` read, and only after the inventory file has been written. This includes the pull requests that GitHub's issues API returns alongside issues, so a window made only of PRs still moves it forward.
   - If `max-items` cuts the list short, the unseen (newer) items are read next time. This applies to the first incremental run too.
   - A newest-first (non-incremental) read that was cut short never moves the checkpoint.
   - Truncation is detected by requesting one item more than `max-items`.
6. **Reconcile.**
   - `orphaned` is reported only after a complete, non-incremental, untruncated read. Deletions are never planned.
   - Issues labelled `esyncbridge-synced` (configurable as `origin_label`) are never planned, which prevents sync loops.

## File formats

All files carry `schema` and `version`. Readers refuse unknown schemas, and they refuse versions newer than they understand.

**Inventory** (`esyncbridge-inventory` v1):
- `generated_at`, `tool`, `api_host`, `api_requests`;
- `repositories[]`, where each entry has:
  - `repository`, `sections`, `incremental_since`;
  - the lists `issues`, `pulls`, `contributors`, `workflow_runs`, `releases`, `tags`;
  - `unavailable`: section → reason, for sections the token cannot read;
  - `truncated`: lists cut at `max-items`;
  - `summary`: counts.

**Mapping** (`esyncbridge-mapping` v1). See `examples/github-action/mapping.jira.json`.
- `target`:
  - `name` (required);
  - `type`: one of `jira`, `gitlab`, `github`, `linear`, `azure-boards`, `servicenow`, `generic`;
  - optional `project` and `url`.
- `source`:
  - `states`: `open`, `closed`;
  - `bugs_only`;
  - `include_labels`, `exclude_labels`: case-insensitive;
  - `include_bots`: default false.
- `fields`: source field → target field name. The allowed source fields are `title`, `state`, `labels`, `assignees`, `milestone`, `is_bug`, `html_url` and `number`.
- `origin_label`.

**Plan** (`esyncbridge-plan` v1):
- `dry_run: true`, `target`, `summary`;
- `operations[]`, where each entry has:
  - `op`: `create`, `update` or `orphaned`;
  - `source_key`, `idempotency_key`, `source`, `fields`;
  - for updates: `changed` and `target_id`.

**State** (`esyncbridge-state` v1):
- `repositories`: `owner/name` → `repository_id` and `checkpoint.issues_updated_since`;
- `mappings`: target → source key → `{target_id, hash, fields}`. This is read by the planner. V0.1 never writes mappings, because it never writes to targets.

Rules for the state file:
- Keys that look like credentials (`token`, `secret`, `password`, …) are rejected on both load and save.
- A repository whose ID changed is refused, because it was deleted and recreated. Reusing its checkpoint would skip data.
- Writes go to a temporary file and are then atomically renamed into place.

**Where to keep the state file.** The runner is ephemeral, so the file must live somewhere durable that you approve. Options:
- a private state repository, written by a separate job holding `contents: write` and serialized with `concurrency:`;
- an artifact you download at the start of the next run;
- an existing store.

Do not use a public repository. The file holds repository names and issue IDs, but never secrets.

## Security

| Threat | Control |
|---|---|
| Script injection through inputs | Inputs are passed only as environment variables. The `run:` line has no `${{ }}` expression, and a test enforces this. |
| Workspace code hijacking the action | Python runs with `-I`. `esyncbridge_core/github_action.py` puts only the action's own checkout on `sys.path`, and a test plants a fake module to prove it. |
| Token sent to another host | Single-origin check on every URL, including pagination links. Redirects are disabled. The token is never accepted on the command line. |
| Path traversal through `output-dir` / `state-file` / `mapping-file` | Paths are resolved, symlinks included, against `GITHUB_WORKSPACE`, and anything outside it is rejected. Output files are never written through a symlink, so a checked-out `esyncbridge-output/report.md -> /elsewhere` is refused. |
| Workflow-command injection from API text | Data in the action's `::warning::` lines is escaped (`%`, CR, LF, `::`). Every message the CLI prints to stdout or stderr is collapsed to one line with `::` broken up. |
| Supply chain | Standard library only. `actions/setup-python` is pinned by commit SHA, with `update-environment: false` so the job's own Python is untouched. Users can pin the Action itself to a release commit SHA. |
| Over-broad permissions | The templates grant only `read` scopes. Connector manifests must declare `read`-only permissions while `write_enabled` is false, and the schema enforces this. |
| Privacy | Emails and profiles are not requested. Issue and PR bodies are discarded on receipt. Contributors are recorded by account ID and login only. |

## Cost

The software is free. The costs that remain are your own:
- **Actions minutes:** free for public repositories on standard GitHub-hosted runners, and billed under your plan for private ones.
- **API requests:** about 1 per 100 items per section, plus 1 per repository. The repository token allows 1,000 requests per hour per repository.

Use `max-items`, `sections` and the schedule to bound usage.

## Releasing the action

The Action is published from this repository; there is no separate repository. GitHub Marketplace lists it
from the single `action.yml` at the repository root and uses this repository's README as the listing page.

1. Keep the versions in `pyproject.toml`, `esyncbridge_agents/__init__.py`, `syncbridge/__init__.py` and
   `esyncbridge_core/__init__.py` equal (release.yml checks this), and date the version's section in
   `CHANGELOG.md`.
2. Merge to `master` and push the tag `vX.Y.Z`. `release.yml`:
   - runs CI, including the job that runs the Action against this repository;
   - publishes to PyPI and GHCR;
   - creates the GitHub Release.
3. Users reference it as `uses: embeddedos-org/eSyncBridge-Agents@vX.Y.Z`, or pin the tag's commit SHA.
4. **Marketplace (manual, web UI only):** edit the release, tick **Publish this Action to the GitHub
   Marketplace**, choose categories, and click **Update release**. GitHub requires 2FA for this, and the
   first time, acceptance of the Marketplace Developer Agreement by an organization owner.

## Inputs and outputs

| Input | Default | Meaning |
|---|---|---|
| `token` | `${{ github.token }}` | Token for read-only API calls. For other repositories, see [github-app-setup.md](github-app-setup.md). |
| `repositories` | current repository | `owner/name` list, comma- or newline-separated |
| `sections` | all except `timesheet` | Any of `issues,pulls,contributors,workflows,releases,timesheet` |
| `max-items` | `300` | Items per list per repository. This bounds API usage. |
| `bug-labels` | `bug,type: bug,kind/bug` | Labels that mark a bug (the GitHub issue type "Bug" counts too) |
| `timesheet-since` | `30d` | Timesheet window: `7d`, `30d` or `YYYY-MM-DD` |
| `timesheet-allow-external` | `false` | Also count `/spend` from people who are not members or collaborators |
| `state-file` | (none) | Path in the workspace to your state file |
| `incremental` | `false` | Read only issues updated since the checkpoint in `state-file` |
| `mapping-file` | (none) | Mapping JSON. When set, the action also writes `plan.json` and `plan.md` (dry run). |
| `output-dir` | `esyncbridge-output` | Directory for the output files. Must be inside the workspace. |
| `step-summary` | `true` | Add the report to the job summary |

Outputs:
- file paths: `inventory-file`, `report-file`, `plan-file`, and `timesheet-file` (empty unless `timesheet` is selected);
- counts: `issues-open`, `bugs-open`, `pulls-open`, `failed-runs`, `plan-creates`, `timesheet-hours`.
