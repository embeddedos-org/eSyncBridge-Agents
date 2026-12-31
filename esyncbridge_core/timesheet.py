"""Timesheets from `/spend` comments on issues and pull requests: free, self-reported, no extra tool or server.

People log time by writing a comment line (GitLab-compatible syntax):

    /spend 1h30m                      today (the comment's date), 1 h 30 min
    /spend 2h 2026-12-10 login bug    on a given date, with a note
    /spend -30m                       correction (negative)
    /time 45m                         alias

Units: `m` minutes, `h` hours (decimals allowed, e.g. `1.5h`), `d` days (8 h). Only lines that *start* with the
command count; quoted lines (`>`) and fenced code blocks are ignored, so quoting someone's entry never counts it
twice. Editing a comment changes its entries; deleting it removes them. Time is only ever what people report: it
is never inferred from commits or activity.

Rules: by default only members, owners and collaborators can log time (outsiders on a public repository cannot
add hours to your timesheet); bots never count; a single entry above 24 h or dated in the future is rejected and
listed with the reason.
"""
from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from .github import GitHubClient

COMMANDS = ("/spend", "/time")
MAX_ENTRY_MINUTES = 24 * 60
DAY_MINUTES = 8 * 60
_TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
_DURATION = re.compile(r"^(-)?((?:\d+(?:\.\d+)?[dhm])+)$")
_PART = re.compile(r"(\d+(?:\.\d+)?)([dhm])")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISSUE_NUMBER = re.compile(r"/issues/(\d+)$")


def parse_duration(text: str) -> int | None:
    """Minutes for '1h30m', '1.5h', '2d', '-30m'; None if it is not a duration."""
    m = _DURATION.match(text.strip().lower())
    if not m:
        return None
    total = 0.0
    for value, unit in _PART.findall(m.group(2)):
        total += float(value) * {"d": DAY_MINUTES, "h": 60, "m": 1}[unit]
    minutes = round(total)
    return -minutes if m.group(1) else minutes


def parse_since(value: str | None, today: date) -> date:
    """'30d' (days back from today, inclusive of today) or 'YYYY-MM-DD'. Default: the last 30 days."""
    raw = (value or "30d").strip().lower()
    if re.fullmatch(r"\d{1,4}d", raw):  # "30d" = today and the 29 days before it
        return today - timedelta(days=max(int(raw[:-1]) - 1, 0))
    if _DATE.match(raw):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            pass
    raise ValueError(f"timesheet since must be like 30d or 2026-12-01, got {value!r}")


def parse_comment(body: str) -> list[dict[str, Any]]:
    """Entries in one comment body: [{"minutes", "date" (str|None), "note", "line"} | {"error", "line"}]."""
    out: list[dict[str, Any]] = []
    in_fence = False
    for line_no, raw in enumerate((body or "").splitlines(), 1):
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence or line.startswith(">"):
            continue
        parts = line.split(None, 1)
        if not parts or parts[0].lower() not in COMMANDS:
            continue
        rest = parts[1].split() if len(parts) > 1 else []
        if not rest:
            out.append({"error": "missing duration (example: /spend 1h30m)", "line": line_no})
            continue
        minutes = parse_duration(rest[0])
        if minutes is None:
            out.append({"error": f"not a duration: {rest[0][:20]!r} (use m, h or d, e.g. 1h30m)", "line": line_no})
            continue
        when = None
        note_words = rest[1:]
        if note_words and _DATE.match(note_words[0]):
            when, note_words = note_words[0], note_words[1:]
        out.append({"minutes": minutes, "date": when, "note": " ".join(note_words)[:120], "line": line_no})
    return out


def collect(client: GitHubClient, base: str, since: date, today: date, *, max_comments: int,
            allow_external: bool = False) -> dict[str, Any]:
    """Read issue and PR comments updated since `since` and turn /spend lines into entries."""
    params = {"sort": "updated", "direction": "asc", "since": f"{since.isoformat()}T00:00:00Z"}
    comments = list(client.paginate(f"{base}/issues/comments", params, limit=max_comments + 1))
    truncated = len(comments) > max_comments
    del comments[max_comments:]
    entries: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for c in comments:
        body = c.get("body") or ""
        if not any(cmd in body.lower() for cmd in COMMANDS):
            continue
        user = c.get("user") or {}
        login = user.get("login")
        issue_no = _issue_number(c.get("issue_url") or "")
        where = {"user": login, "issue": issue_no, "url": c.get("html_url")}
        if user.get("type") == "Bot" or (login or "").endswith("[bot]"):
            continue
        # The substring test above also matches prose and links ("/timeline", "the /spend command"),
        # quoted lines and code blocks. Only a comment with an actual command line is a time entry,
        # so parse before deciding whether an untrusted author's entry has to be reported as rejected.
        parsed = parse_comment(body)
        if not parsed:
            continue
        if not allow_external and c.get("author_association") not in _TRUSTED:
            rejected.append({**where, "reason": "author is not a member or collaborator (set "
                                                "timesheet-allow-external to accept)"})
            continue
        created = (c.get("created_at") or "")[:10]
        for e in parsed:
            if "error" in e:
                rejected.append({**where, "reason": e["error"]})
                continue
            day = e["date"] or created
            try:
                d = date.fromisoformat(day)
            except ValueError:
                rejected.append({**where, "reason": f"invalid date {day!r}"})
                continue
            if abs(e["minutes"]) > MAX_ENTRY_MINUTES:
                rejected.append({**where, "reason": f"{e['minutes']} minutes is more than 24 h in one entry"})
                continue
            if d > today:
                rejected.append({**where, "reason": f"date {day} is in the future"})
                continue
            if d < since:
                continue  # outside the reporting window
            entries.append({
                "id": f"{c.get('id')}:{e['line']}", "comment_id": c.get("id"), "line": e["line"], "date": d.isoformat(), "user": login, "user_id": user.get("id"),
                "issue": issue_no, "minutes": e["minutes"], "note": e["note"], "url": c.get("html_url"),
            })
    entries.sort(key=lambda x: (x["date"], x["user"] or "", x["issue"] or 0, x["comment_id"] or 0, x["line"]))
    return {"since": since.isoformat(), "until": today.isoformat(), "allow_external": allow_external,
            "entries": entries, "rejected": rejected, "truncated": truncated, "totals": totals(entries)}


def _issue_number(issue_url: str) -> int | None:
    m = _ISSUE_NUMBER.search(issue_url)
    return int(m.group(1)) if m else None


def totals(entries: list[dict[str, Any]]) -> dict[str, Any]:
    by_user: dict[str, int] = defaultdict(int)
    by_issue: dict[str, int] = defaultdict(int)
    by_date: dict[str, int] = defaultdict(int)
    for e in entries:
        by_user[e["user"] or "unknown"] += e["minutes"]
        by_issue[str(e["issue"])] += e["minutes"]
        by_date[e["date"]] += e["minutes"]
    return {"minutes": sum(e["minutes"] for e in entries), "entries": len(entries),
            "by_user": dict(sorted(by_user.items())), "by_issue": dict(sorted(by_issue.items())),
            "by_date": dict(sorted(by_date.items()))}


def hours(minutes: int) -> str:
    return f"{minutes / 60:.2f}"


def _cell(value: Any) -> str:
    """CSV cell safe to open in a spreadsheet: text starting with = + - @ (or tab/CR) would run as a formula."""
    s = "" if value is None else str(value)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def to_csv(inventory: dict[str, Any]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["date", "user", "repository", "issue", "minutes", "hours", "note", "url"])
    for snap in inventory["repositories"]:
        ts = snap.get("timesheet")
        if not ts:
            continue
        repo = snap["repository"]["full_name"]
        for e in ts["entries"]:
            w.writerow([e["date"], _cell(e["user"]), _cell(repo), e["issue"] if e["issue"] is not None else "",
                        e["minutes"], hours(e["minutes"]), _cell(e["note"]), _cell(e["url"])])
    return buf.getvalue()


def today_utc(now: Callable[[], datetime]) -> date:
    return now().date()
