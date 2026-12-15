"""Read-only repository inventory: issues and bugs, pull requests, contributors, workflow runs and releases.

Each repository becomes one snapshot dict (schema documented in docs/github-action.md). A section the token
cannot read (Actions disabled, missing permission) is recorded under "unavailable" instead of failing the run,
so a partial report still states exactly what is missing. Commit author emails and profile details are never
requested; contributors are identified by their GitHub account ID and login only.
"""
from __future__ import annotations

import dataclasses
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from . import TOOL_NAME, __version__, timesheet
from .github import GitHubClient, GitHubError

SCHEMA = "esyncbridge-inventory"
SCHEMA_VERSION = 1
SECTIONS = ("issues", "pulls", "contributors", "workflows", "releases")  # the default selection
OPTIONAL_SECTIONS = ("timesheet",)  # opt-in: reads issue/PR comments for /spend entries
ALL_SECTIONS = SECTIONS + OPTIONAL_SECTIONS
DEFAULT_BUG_LABELS = ("bug", "type: bug", "kind/bug")
_MEMBER = {"OWNER", "MEMBER"}
_COLLABORATOR = {"COLLABORATOR"}
_EXTERNAL = {"CONTRIBUTOR", "FIRST_TIMER", "FIRST_TIME_CONTRIBUTOR", "NONE", "MANNEQUIN"}
_KIND_RANK = {"member": 3, "collaborator": 2, "external": 1, "unknown": 0}


@dataclass
class InventoryOptions:
    sections: tuple[str, ...] = SECTIONS
    max_items: int = 300
    bug_labels: tuple[str, ...] = DEFAULT_BUG_LABELS
    issues_since: str | None = None  # incremental: only issues updated at/after this ISO time
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    # Incremental runs read issues oldest-first, including the first run (no checkpoint yet), so that when
    # max_items cuts the list short the unread issues are all newer than the checkpoint that gets saved.
    incremental: bool = False
    timesheet_since: str | None = None  # "30d" (default) or "YYYY-MM-DD"
    timesheet_allow_external: bool = False
    timesheet_max_comments: int = 5000

    def __post_init__(self) -> None:
        unknown = set(self.sections) - set(ALL_SECTIONS)
        if unknown:
            raise ValueError(f"unknown section(s) {sorted(unknown)}; choose from {', '.join(ALL_SECTIONS)}")
        if "timesheet" in self.sections:
            timesheet.parse_since(self.timesheet_since, self.now().date())  # fail early on a bad value
        if self.timesheet_max_comments < 1:
            raise ValueError("timesheet_max_comments must be at least 1")
        if self.max_items < 1:
            raise ValueError("max_items must be at least 1")


def parse_repo(full_name: str) -> tuple[str, str]:
    owner, sep, name = full_name.strip().partition("/")
    if not sep or not owner or not name or "/" in name or any(c.isspace() for c in full_name.strip()):
        raise ValueError(f"repository must look like owner/name, got {full_name!r}")
    return owner, name


def _login(user: dict[str, Any] | None) -> str | None:
    return user.get("login") if user else None


def _labels(item: dict[str, Any]) -> list[str]:
    return [lbl["name"] if isinstance(lbl, dict) else str(lbl) for lbl in item.get("labels") or []]


def _is_bot(login: str | None, user_type: str | None) -> bool:
    return user_type == "Bot" or bool(login and login.endswith("[bot]"))


def association_kind(association: str | None) -> str:
    if association in _MEMBER:
        return "member"
    if association in _COLLABORATOR:
        return "collaborator"
    if association in _EXTERNAL:
        return "external"
    return "unknown"


def _collect(section: str, unavailable: dict[str, str], fn: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
    try:
        return fn()
    except GitHubError as e:
        if e.status in (401, 0):  # bad credentials / refused egress: the whole run is untrustworthy
            raise
        unavailable[section] = str(e)
        return []


def collect_repository(client: GitHubClient, full_name: str, opts: InventoryOptions) -> dict[str, Any]:
    owner, name = parse_repo(full_name)
    base = f"repos/{owner}/{name}"
    repo = client.get(base)  # a missing/forbidden repository fails the run: there is nothing to report
    limit = opts.max_items
    bug_labels = {b.lower() for b in opts.bug_labels}
    unavailable: dict[str, str] = {}
    truncated: list[str] = []

    def fetch(path: str, params: dict[str, Any] | None = None, key: str | None = None) -> list[dict[str, Any]]:
        # Ask for one extra item: exactly `limit` items means complete, more means the list was cut short.
        items = list(client.paginate(f"{base}/{path}", params, limit=limit + 1, key=key))
        if len(items) > limit:
            truncated.append(path)
            del items[limit:]
        return items

    issues: list[dict[str, Any]] = []
    issues_read_through: str | None = None
    if "issues" in opts.sections:
        params = {"state": "all", "sort": "updated",
                  "direction": "asc" if opts.incremental or opts.issues_since else "desc",
                  "since": opts.issues_since}
        raw = _collect("issues", unavailable, lambda: fetch("issues", params))
        # The issues API also returns pull requests, and they count toward max_items. The checkpoint must
        # advance past them too, or a window made only of pull requests would be re-read forever.
        issues_read_through = max((it["updated_at"] for it in raw if it.get("updated_at")), default=None)
        for it in raw:
            if "pull_request" in it:  # the issues API also returns pull requests
                continue
            labels = _labels(it)
            issues.append({
                "id": it["id"], "number": it["number"], "title": it.get("title") or "",
                "state": it.get("state"), "state_reason": it.get("state_reason"), "labels": labels,
                "is_bug": any(lbl.lower() in bug_labels for lbl in labels)
                or ((it.get("type") or {}).get("name", "").lower() == "bug"),
                "assignees": [a["login"] for a in it.get("assignees") or []],
                "milestone": (it.get("milestone") or {}).get("title"),
                "author": _login(it.get("user")), "author_id": (it.get("user") or {}).get("id"),
                "author_association": it.get("author_association"),
                "author_is_bot": _is_bot(_login(it.get("user")), (it.get("user") or {}).get("type")),
                "comments": it.get("comments", 0), "created_at": it.get("created_at"),
                "updated_at": it.get("updated_at"), "closed_at": it.get("closed_at"), "html_url": it.get("html_url"),
            })

    pulls: list[dict[str, Any]] = []
    if "pulls" in opts.sections:
        raw = _collect("pulls", unavailable,
                       lambda: fetch("pulls", {"state": "all", "sort": "updated", "direction": "desc"}))
        for pr in raw:
            pulls.append({
                "id": pr["id"], "number": pr["number"], "title": pr.get("title") or "", "state": pr.get("state"),
                "draft": bool(pr.get("draft")), "merged": pr.get("merged_at") is not None,
                "labels": _labels(pr), "author": _login(pr.get("user")), "author_id": (pr.get("user") or {}).get("id"),
                "author_association": pr.get("author_association"),
                "author_is_bot": _is_bot(_login(pr.get("user")), (pr.get("user") or {}).get("type")),
                "requested_reviewers": [r["login"] for r in pr.get("requested_reviewers") or []],
                "base": (pr.get("base") or {}).get("ref"), "head_sha": (pr.get("head") or {}).get("sha"),
                "created_at": pr.get("created_at"), "updated_at": pr.get("updated_at"),
                "closed_at": pr.get("closed_at"), "merged_at": pr.get("merged_at"), "html_url": pr.get("html_url"),
            })

    contributors: list[dict[str, Any]] = []
    if "contributors" in opts.sections:
        raw = _collect("contributors", unavailable, lambda: fetch("contributors"))
        assoc = _best_associations([*issues, *pulls])
        for c in raw:
            login = c.get("login")
            if _is_bot(login, c.get("type")):
                kind = "bot"
            else:
                kind = assoc.get(c.get("id"), "unknown")
            contributors.append({"login": login, "id": c.get("id"), "type": c.get("type"),
                                 "contributions": c.get("contributions", 0), "kind": kind})

    runs: list[dict[str, Any]] = []
    if "workflows" in opts.sections:
        raw = _collect("workflows", unavailable, lambda: fetch("actions/runs", key="workflow_runs"))
        for r in raw:
            runs.append({
                "id": r["id"], "name": r.get("name"), "event": r.get("event"), "status": r.get("status"),
                "conclusion": r.get("conclusion"), "head_branch": r.get("head_branch"),
                "head_sha": r.get("head_sha"), "run_number": r.get("run_number"),
                "created_at": r.get("created_at"), "html_url": r.get("html_url"),
            })

    releases: list[dict[str, Any]] = []
    tags: list[dict[str, Any]] = []
    if "releases" in opts.sections:
        raw = _collect("releases", unavailable, lambda: fetch("releases"))
        for rel in raw:
            releases.append({
                "id": rel["id"], "tag_name": rel.get("tag_name"), "name": rel.get("name"),
                "draft": bool(rel.get("draft")), "prerelease": bool(rel.get("prerelease")),
                "created_at": rel.get("created_at"), "published_at": rel.get("published_at"),
                "html_url": rel.get("html_url"),
                "assets": [{"name": a.get("name"), "size": a.get("size"), "download_count": a.get("download_count")}
                           for a in rel.get("assets") or []],
            })
        raw_tags = _collect("tags", unavailable, lambda: fetch("tags"))
        tags = [{"name": t.get("name"), "sha": (t.get("commit") or {}).get("sha")} for t in raw_tags]

    sheet: dict[str, Any] | None = None
    if "timesheet" in opts.sections:
        today = opts.now().date()
        since = timesheet.parse_since(opts.timesheet_since, today)
        got = _collect("timesheet", unavailable, lambda: [timesheet.collect(
            client, base, since, today, max_comments=opts.timesheet_max_comments,
            allow_external=opts.timesheet_allow_external)])
        sheet = got[0] if got else None
        if sheet and sheet["truncated"]:
            truncated.append("issues/comments")

    snapshot = {
        "repository": {
            "full_name": repo.get("full_name"), "id": repo.get("id"), "private": repo.get("private"),
            "visibility": repo.get("visibility"), "default_branch": repo.get("default_branch"),
            "archived": repo.get("archived"), "fork": repo.get("fork"), "description": repo.get("description"),
            "topics": repo.get("topics") or [], "html_url": repo.get("html_url"), "pushed_at": repo.get("pushed_at"),
        },
        "sections": list(opts.sections),
        "incremental": opts.incremental or opts.issues_since is not None,
        "incremental_since": opts.issues_since,
        "issues_read_through": issues_read_through,
        "issues": issues, "pulls": pulls, "contributors": contributors, "workflow_runs": runs,
        "releases": releases, "tags": tags, "timesheet": sheet,
        "unavailable": unavailable, "truncated": truncated,
    }
    snapshot["summary"] = summarize(snapshot)
    return snapshot


def _best_associations(items: Iterable[dict[str, Any]]) -> dict[Any, str]:
    best: dict[Any, str] = {}
    for it in items:
        uid = it.get("author_id")
        if uid is None:
            continue
        kind = association_kind(it.get("author_association"))
        if _KIND_RANK[kind] > _KIND_RANK[best.get(uid, "unknown")]:
            best[uid] = kind
    return best


def summarize(s: dict[str, Any]) -> dict[str, Any]:
    issues, pulls, runs = s["issues"], s["pulls"], s["workflow_runs"]
    return {
        "issues_open": sum(1 for i in issues if i["state"] == "open"),
        "issues_closed": sum(1 for i in issues if i["state"] == "closed"),
        "bugs_open": sum(1 for i in issues if i["state"] == "open" and i["is_bug"]),
        "pulls_open": sum(1 for p in pulls if p["state"] == "open"),
        "pulls_draft": sum(1 for p in pulls if p["state"] == "open" and p["draft"]),
        "pulls_merged": sum(1 for p in pulls if p["merged"]),
        "contributors": len(s["contributors"]),
        "contributors_by_kind": dict(Counter(c["kind"] for c in s["contributors"])),
        "workflow_runs": len(runs),
        "workflow_conclusions": dict(Counter(r["conclusion"] or r["status"] or "unknown" for r in runs)),
        "releases": len(s["releases"]),
        "latest_release": next((r["tag_name"] for r in s["releases"] if not r["draft"] and not r["prerelease"]), None),
        "tags": len(s["tags"]),
        "timesheet_minutes": (s.get("timesheet") or {}).get("totals", {}).get("minutes", 0),
        "timesheet_entries": (s.get("timesheet") or {}).get("totals", {}).get("entries", 0),
    }


def build_inventory(client: GitHubClient, repositories: list[str], opts: InventoryOptions,
                    since_by_repo: dict[str, str | None] | None = None) -> dict[str, Any]:
    started = opts.now()
    snapshots = []
    for full_name in repositories:
        incremental = since_by_repo is not None or opts.incremental
        since = (since_by_repo or {}).get(full_name.lower(), opts.issues_since)
        per_repo = dataclasses.replace(opts, issues_since=since, incremental=incremental)
        snapshots.append(collect_repository(client, full_name, per_repo))
    return {
        "schema": SCHEMA, "version": SCHEMA_VERSION,
        "tool": {"name": TOOL_NAME, "version": __version__},
        "generated_at": started.isoformat().replace("+00:00", "Z"),
        "api_host": client.host,
        "api_requests": client.requests,
        "repositories": snapshots,
    }


def next_issue_checkpoint(snapshot: dict[str, Any], previous: str | None) -> str | None:
    """Checkpoint for the next incremental run: the newest `updated_at` read (issues and the pull requests the
    issues API returns alongside them), never moving backwards.

    Incremental runs read oldest-first, so when `max_items` cuts the list short the unseen items are all newer
    than the checkpoint and the next run picks them up. The boundary issue is read again next time (GitHub's
    `since` is inclusive); plans are idempotent so that only costs one request.
    """
    if "issues" in snapshot.get("unavailable", {}) or "issues" not in snapshot.get("sections", SECTIONS):
        return previous
    if not snapshot.get("incremental") and "issues" in snapshot.get("truncated", []):
        # A newest-first read cut short skipped older issues; moving the checkpoint would skip them for good.
        return previous
    newest = snapshot.get("issues_read_through") or max(
        (i["updated_at"] for i in snapshot["issues"] if i.get("updated_at")), default=None)
    if newest is None:
        return previous
    return max(newest, previous) if previous else newest
