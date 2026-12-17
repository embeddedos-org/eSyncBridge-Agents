"""`esyncbridge` command line: read-only inventory, dry-run plans and Markdown reports.

    esyncbridge inventory --repo owner/name [--repo ...] --out inventory.json [--summary report.md]
                          [--state state.json [--incremental]] [--sections issues,pulls,...] [--max-items N]
    esyncbridge plan --inventory inventory.json --mapping mapping.json [--state state.json] --out plan.json
    esyncbridge report --inventory inventory.json | --plan plan.json

The token is read from ESYNCBRIDGE_GITHUB_TOKEN or GITHUB_TOKEN (never from the command line, where it would
show up in process listings and shell history). GITHUB_API_URL selects GitHub Enterprise Server.
Exit codes: 0 success, 1 runtime/API error, 2 invalid input.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

from . import __version__
from .github import DEFAULT_API_URL, GitHubClient, GitHubError
from .inventory import (
    ALL_SECTIONS,
    DEFAULT_BUG_LABELS,
    SECTIONS,
    InventoryOptions,
    build_inventory,
    next_issue_checkpoint,
    parse_repo,
)
from .plan import MappingError, build_plan, load_mapping
from .report import render_inventory, render_plan
from .state import StateError, load_state, record_checkpoint, repo_checkpoint, save_state
from .timesheet import to_csv


def _split(values: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or []:
        out += [p.strip() for p in v.replace("\n", ",").split(",") if p.strip()]
    return out


def _write(path: str, text: str) -> None:
    """Write a file, refusing to follow a symlink at `path` (a checked-out repository could plant
    esyncbridge-output/report.md -> /somewhere/else to make the action overwrite files outside the workspace)."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if os.path.islink(path):
        raise ValueError(f"refusing to write through a symbolic link: {path}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8") as f:  # owner-only, like the state file
        f.write(text)


def _clean(text: object) -> str:
    """One-line, command-free text for logs: GitHub Actions treats lines starting with `::` (on stdout or
    stderr) as workflow commands, and API error messages are attacker-influenced."""
    return " ".join(str(text).split()).replace("::", ": :")


def _read_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except OSError as e:
        raise ValueError(f"cannot read {path}: {e.strerror}") from e
    except ValueError as e:
        raise ValueError(f"{path} is not valid JSON: {e}") from e


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="esyncbridge", description="Read-only repository inventory and dry-run sync plans.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    inv = sub.add_parser("inventory", help="read repositories and write an inventory JSON")
    inv.add_argument("--repo", action="append", required=True, help="owner/name (repeat or comma-separate)")
    inv.add_argument("--out", required=True, help="inventory JSON path")
    inv.add_argument("--summary", help="also write a Markdown report here")
    inv.add_argument("--sections", default=",".join(SECTIONS),
                     help=f"comma list of: {', '.join(ALL_SECTIONS)} (timesheet is opt-in)")
    inv.add_argument("--max-items", type=int, default=300, help="cap per list per repository (default 300)")
    inv.add_argument("--bug-label", action="append", help="label meaning 'bug' (repeatable)")
    inv.add_argument("--state", help="customer-owned state file for incremental checkpoints")
    inv.add_argument("--incremental", action="store_true", help="only read issues updated since the checkpoint")
    inv.add_argument("--timesheet-since", help="timesheet window: 30d (default) or YYYY-MM-DD")
    inv.add_argument("--timesheet-allow-external", action="store_true",
                     help="also count /spend entries from people who are not members or collaborators")
    inv.add_argument("--timesheet-csv", help="write timesheet entries as CSV here (needs the timesheet section)")

    pl = sub.add_parser("plan", help="build a dry-run sync plan from an inventory and a mapping")
    pl.add_argument("--inventory", required=True)
    pl.add_argument("--mapping", required=True, help="mapping JSON (see docs/github-action.md)")
    pl.add_argument("--state", help="state file holding known mappings (read only)")
    pl.add_argument("--out", required=True, help="plan JSON path")
    pl.add_argument("--summary", help="also write a Markdown summary here")

    rp = sub.add_parser("report", help="print Markdown for an inventory or plan")
    g = rp.add_mutually_exclusive_group(required=True)
    g.add_argument("--inventory")
    g.add_argument("--plan")
    return p


def cmd_inventory(a: argparse.Namespace) -> dict[str, Any]:
    repos = _split(a.repo)
    if not repos:
        raise ValueError("at least one --repo is required")
    seen: set[str] = set()
    for r in repos:
        parse_repo(r)
        if r.lower() in seen:
            raise ValueError(f"repository {r} listed twice")
        seen.add(r.lower())
    if a.incremental and not a.state:
        raise ValueError("--incremental needs --state (the checkpoint has to be kept somewhere you own)")
    sections = tuple(_split([a.sections]))
    if a.timesheet_csv and "timesheet" not in sections:
        raise ValueError("--timesheet-csv needs the timesheet section (add it to --sections)")
    opts = InventoryOptions(sections=sections, max_items=a.max_items,
                            bug_labels=tuple(_split(a.bug_label)) or DEFAULT_BUG_LABELS,
                            timesheet_since=a.timesheet_since, timesheet_allow_external=a.timesheet_allow_external)
    state = load_state(a.state)
    since = {r.lower(): repo_checkpoint(state, r) for r in repos} if a.incremental else None
    token = os.environ.get("ESYNCBRIDGE_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")
    client = GitHubClient(token, os.environ.get("GITHUB_API_URL") or DEFAULT_API_URL)
    inventory = build_inventory(client, repos, opts, since)
    _write(a.out, json.dumps(inventory, indent=2, sort_keys=True) + "\n")
    if a.summary:
        _write(a.summary, render_inventory(inventory))
    if a.timesheet_csv:
        _write(a.timesheet_csv, to_csv(inventory))
    if a.state:  # checkpoints move only after the inventory has been written successfully
        for snap in inventory["repositories"]:
            name = snap["repository"]["full_name"] or ""
            prev = repo_checkpoint(state, name)
            record_checkpoint(state, name, snap["repository"]["id"], next_issue_checkpoint(snap, prev))
        save_state(a.state, state)
    return inventory


def cmd_plan(a: argparse.Namespace) -> dict[str, Any]:
    mapping = load_mapping(_read_json(a.mapping), a.mapping)
    plan = build_plan(_read_json(a.inventory), mapping, load_state(a.state))
    _write(a.out, json.dumps(plan, indent=2, sort_keys=True) + "\n")
    if a.summary:
        _write(a.summary, render_plan(plan))
    return plan


def main(argv: Sequence[str] | None = None) -> int:
    a = _parser().parse_args(argv)
    try:
        if a.command == "inventory":
            inv = cmd_inventory(a)
            for snap in inv["repositories"]:
                s = snap["summary"]
                print(f"{_clean(snap['repository']['full_name'])}: {s['issues_open']} open issues ({s['bugs_open']} bugs), "
                      f"{s['pulls_open']} open PRs, {s['contributors']} contributors, {s['workflow_runs']} runs")
                for section, why in sorted(snap["unavailable"].items()):
                    print(f"warning: {_clean(snap['repository']['full_name'])}: {section} unavailable: {_clean(why)}",
                          file=sys.stderr)
        elif a.command == "plan":
            s = cmd_plan(a)["summary"]
            print(f"dry-run plan: {s['create']} create, {s['update']} update, {s['unchanged']} unchanged, "
                  f"{s['orphaned']} orphaned")
        else:
            if a.inventory:
                sys.stdout.write(render_inventory(_read_json(a.inventory)))
            else:
                sys.stdout.write(render_plan(_read_json(a.plan)))
    except GitHubError as e:
        print(f"error: {_clean(e)}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"error: {_clean(e)}", file=sys.stderr)
        return 1
    except (ValueError, MappingError, StateError, KeyError, TypeError, AttributeError) as e:
        print(f"error: {_clean(e)}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
