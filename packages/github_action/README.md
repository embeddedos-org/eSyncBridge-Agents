# eSyncBridge Repository Sync

Free, open-source (Apache-2.0 OR MIT) GitHub Action that reports on your repositories and plans
synchronization to other trackers. It runs entirely in **your** account:

- **Read-only.** It only makes `GET` requests to the GitHub API. There is no write code in this release.
- **No external service.** It talks only to `api.github.com` (or your GitHub Enterprise Server). There is no
  eSyncBridge server, account, telemetry or licence check.
- **No dependencies.** Python standard library only; Python itself comes from `actions/setup-python`, pinned by commit SHA.
- **Your state.** Optional checkpoints live in a JSON file you keep. It never holds credentials.

What it reads, per repository:

| Section | Contents |
|---|---|
| `issues` | Issues and bugs: title, state, labels, assignees, milestone, author and association. A bug is an issue with a bug label, or the GitHub issue type "Bug". |
| `pulls` | Pull requests: state, draft, merged, author, requested reviewers, base branch and head SHA. |
| `contributors` | GitHub account ID and login, contribution count, and kind: member, collaborator, external, bot or unknown. Emails and profiles are never read. |
| `workflows` | Recent workflow runs: name, event, branch, status and conclusion. |
| `releases` | Releases (including asset names, sizes and downloads) and tags. |

## Quick start

```yaml
name: eSyncBridge report
on:
  schedule: [{ cron: "17 6 * * 1" }]
  workflow_dispatch:
permissions:
  contents: read
  issues: read
  pull-requests: read
  actions: read
jobs:
  report:
    runs-on: ubuntu-latest
    steps:
      - uses: embeddedos-org/esyncbridge-action@v0.1.0
      - uses: actions/upload-artifact@v7
        with: { name: esyncbridge-report, path: esyncbridge-output/ }
```

The report appears in the job summary. `esyncbridge-output/` holds:
- `inventory.json`: the full data, in a stable, versioned schema;
- `report.md`: the same report as Markdown.

More starter workflows are in [`workflow-templates/`](workflow-templates/).

## Inputs

| Input | Default | Meaning |
|---|---|---|
| `token` | `${{ github.token }}` | Token for read-only API calls. See "Other repositories" below. |
| `repositories` | current repository | `owner/name` list, comma- or newline-separated. |
| `sections` | all | Any of `issues,pulls,contributors,workflows,releases`. |
| `max-items` | `300` | Items per list per repository. This bounds API usage. |
| `bug-labels` | `bug,type: bug,kind/bug` | Labels that mark a bug. |
| `state-file` | (none) | Path in the workspace to your state file. |
| `incremental` | `false` | Read only the issues updated since the checkpoint in `state-file`. |
| `mapping-file` | (none) | Mapping JSON. When set, the action also writes a dry-run `plan.json` and `plan.md`. |
| `output-dir` | `esyncbridge-output` | Where the output files go. Must be inside the workspace. |
| `step-summary` | `true` | Whether to add the report to the job summary. |

Outputs:
- file paths: `inventory-file`, `report-file`, `plan-file`;
- counts: `issues-open`, `bugs-open`, `pulls-open`, `failed-runs`, `plan-creates`.

## Dry-run sync plans

A mapping file says which issues would go to which tracker, and which fields. An example is in
[`examples/mapping.jira.json`](examples/mapping.jira.json).

```json
{
  "schema": "esyncbridge-mapping", "version": 1,
  "target": { "name": "jira-ENG", "type": "jira", "project": "ENG" },
  "source": { "states": ["open"], "bugs_only": true, "exclude_labels": ["wontfix"] },
  "fields": { "title": "summary", "state": "status", "labels": "labels", "html_url": "github_url" }
}
```

The plan lists each `create` and `update`, with a stable idempotency key.
- A mapped item that is no longer selected is reported as `orphaned`. Deletions are never planned.
- Issues carrying the `esyncbridge-synced` label are skipped, so a future two-way sync cannot echo items back.
- `write_enabled: true` is rejected. This release only plans.

## Other repositories

The default token can read only the repository the workflow runs in. To inventory other repositories:
1. Create a **private GitHub App** in your own organization.
2. Keep its private key in your Actions secrets.
3. Mint a short-lived installation token in the workflow and pass it as `token`.

The setup guide is in [docs/github-app-setup.md](https://github.com/embeddedos-org/eSyncBridge-Agents/blob/master/docs/github-app-setup.md).
eSyncBridge never holds or shares an app key.

## Cost and limits

The action is free. It still runs on your own Actions minutes:
- **Public repositories:** minutes are free on GitHub-hosted runners.
- **Private repositories:** minutes count against your plan.

A run makes roughly one API request per 100 items per section (7 requests for a small repository).
Scheduled workflows can start late, so no real-time guarantee is made.

## Security

- **Inputs:** passed to the script as environment variables, never interpolated into shell code.
- **Python:** runs with `-I`, so nothing from your workspace can be imported.
- **API calls:** go to a single origin. Pagination links to any other host are refused, and redirects are not followed, so the token cannot leak.
- **Reporting:** report vulnerabilities privately, as described in [SECURITY.md](https://github.com/embeddedos-org/eSyncBridge-Agents/blob/master/SECURITY.md).

Source, tests and the full architecture are at
[embeddedos-org/eSyncBridge-Agents](https://github.com/embeddedos-org/eSyncBridge-Agents). This repository is
generated from `packages/github_action/` there; `PROVENANCE.json` records the exact source commit.
