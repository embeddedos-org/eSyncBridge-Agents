"""GitHub Action entry point (action.yml at the repository root runs this file).

Turns the action's inputs (ESB_* environment variables) into esyncbridge CLI calls. It runs as
`python -I .../esyncbridge_core/github_action.py`: isolated mode ignores PYTHON* variables and does not put the
current directory or the script directory on the import path, so the only code importable from outside the
standard library is this action's own checkout (added below). Nothing from the caller's workspace can be
imported. All paths must stay inside GITHUB_WORKSPACE.
"""
from __future__ import annotations

import json
import os
import sys

if not __package__:  # run as a script by action.yml: make this checkout's esyncbridge_core importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

from esyncbridge_core.cli import main as cli_main


class InputError(ValueError):
    pass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    raise InputError(f"{name.removeprefix('ESB_').lower().replace('_', '-')} must be true or false, got {raw!r}")


def _in_workspace(workspace: str, value: str, what: str) -> str:
    path = os.path.realpath(os.path.join(workspace, value))
    root = os.path.realpath(workspace)
    if path != root and not path.startswith(root + os.sep):
        raise InputError(f"{what} must be inside the workspace, got {value!r}")
    return path


def _append(path: str | None, text: str) -> None:
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)


def run() -> int:
    workspace = os.environ.get("GITHUB_WORKSPACE") or os.getcwd()
    try:
        out_dir = _in_workspace(workspace, _env("ESB_OUTPUT_DIR") or "esyncbridge-output", "output-dir")
        state = _env("ESB_STATE_FILE")
        state_path = _in_workspace(workspace, state, "state-file") if state else None
        mapping = _env("ESB_MAPPING_FILE")
        mapping_path = _in_workspace(workspace, mapping, "mapping-file") if mapping else None
        incremental = _bool("ESB_INCREMENTAL", False)
        allow_external = _bool("ESB_TIMESHEET_ALLOW_EXTERNAL", False)
        sections = _env("ESB_SECTIONS") or "issues,pulls,contributors,workflows,releases"
        with_timesheet = "timesheet" in [p.strip() for p in sections.split(",")]
        summary = _bool("ESB_STEP_SUMMARY", True)
        max_items = _env("ESB_MAX_ITEMS") or "300"
        if not max_items.isdigit() or int(max_items) < 1:
            raise InputError(f"max-items must be a positive whole number, got {max_items!r}")
        if mapping_path and not os.path.isfile(mapping_path):
            raise InputError(f"mapping-file {mapping!r} does not exist (did you run actions/checkout first?)")
        if incremental and not state_path:
            raise InputError("incremental: true needs state-file")
    except InputError as e:
        print(f"::error::{_escape(str(e))}")
        return 2

    inventory_file = os.path.join(out_dir, "inventory.json")
    report_file = os.path.join(out_dir, "report.md")
    argv = ["inventory", "--repo", _env("ESB_REPOSITORIES"), "--out", inventory_file, "--summary", report_file,
            "--sections", sections, "--max-items", max_items]
    timesheet_file = ""
    if with_timesheet:
        timesheet_file = os.path.join(out_dir, "timesheet.csv")
        argv += ["--timesheet-csv", timesheet_file, "--timesheet-since", _env("ESB_TIMESHEET_SINCE") or "30d"]
        if allow_external:
            argv.append("--timesheet-allow-external")
    for label in (_env("ESB_BUG_LABELS") or "").split(","):
        if label.strip():
            argv += ["--bug-label", label.strip()]
    if state_path:
        argv += ["--state", state_path]
    if incremental:
        argv.append("--incremental")
    code = cli_main(argv)
    if code:
        print("::error::eSyncBridge inventory failed (see the log above)")
        return code

    with open(inventory_file, encoding="utf-8") as f:
        inv = json.load(f)
    totals = {"issues-open": 0, "bugs-open": 0, "pulls-open": 0, "failed-runs": 0}
    timesheet_minutes = 0
    for snap in inv["repositories"]:
        s = snap["summary"]
        totals["issues-open"] += s["issues_open"]
        totals["bugs-open"] += s["bugs_open"]
        totals["pulls-open"] += s["pulls_open"]
        timesheet_minutes += s.get("timesheet_minutes", 0)
        totals["failed-runs"] += sum(v for k, v in s["workflow_conclusions"].items()
                                     if k in ("failure", "timed_out", "startup_failure"))
        for section, why in sorted(snap["unavailable"].items()):
            print(f"::warning title=eSyncBridge::{_escape(snap['repository']['full_name'] or '')}: {section} "
                  f"not readable with this token ({_escape(why)})")

    plan_file = ""
    plan_creates = 0
    if mapping_path:
        plan_file = os.path.join(out_dir, "plan.json")
        argv = ["plan", "--inventory", inventory_file, "--mapping", mapping_path, "--out", plan_file,
                "--summary", os.path.join(out_dir, "plan.md")]
        if state_path:
            argv += ["--state", state_path]
        code = cli_main(argv)
        if code:
            print("::error::eSyncBridge plan failed (see the log above)")
            return code
        with open(plan_file, encoding="utf-8") as f:
            plan_creates = json.load(f)["summary"]["create"]

    outputs = {"inventory-file": inventory_file, "report-file": report_file, "plan-file": plan_file,
               **{k: str(v) for k, v in totals.items()}, "plan-creates": str(plan_creates),
               "timesheet-file": timesheet_file, "timesheet-hours": f"{timesheet_minutes / 60:.2f}"}
    _append(os.environ.get("GITHUB_OUTPUT"), "".join(f"{k}={v}\n" for k, v in outputs.items()))
    if summary:
        with open(report_file, encoding="utf-8") as f:
            text = f.read()
        if plan_file:
            with open(os.path.join(out_dir, "plan.md"), encoding="utf-8") as f:
                text += "\n" + f.read()
        # Job summaries are capped at 1 MiB per step; cut on a byte budget so multi-byte titles cannot overflow it.
        _append(os.environ.get("GITHUB_STEP_SUMMARY"), text.encode()[:1_000_000].decode(errors="ignore"))
    return 0


def _escape(text: str) -> str:
    """Escape data for a workflow command so it cannot end the message or start a new command."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A").replace("::", ": :")


if __name__ == "__main__":
    raise SystemExit(run())
