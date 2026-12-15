# Changelog: eSyncBridge Repository Sync (GitHub Action)

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The action is versioned
independently of the `esyncbridge-agents` Python package.

## [0.1.0] - TBD

First public release (alpha). Read-only.

### Added
- Inventory of issues and bugs, pull requests, contributors (with member, collaborator, external or bot
  kind), workflow runs, releases and tags, for one or more repositories.
- Job-summary report, plus `inventory.json` (versioned schema) and `report.md` in `output-dir`.
- Optional customer-owned state file with incremental issue checkpoints.
- Dry-run sync plans from a mapping file:
  - `create`, `update` and `orphaned` operations with idempotency keys;
  - deletions are never planned;
  - loop-prevention label.
- Starter workflow templates for a weekly report and an issue-sync dry run.
- Hardening:
  - standard library only;
  - Python pinned by commit SHA and run isolated (`-I`);
  - inputs passed as environment variables only;
  - single-origin API calls with no redirects.
