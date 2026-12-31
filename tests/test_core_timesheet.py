"""esyncbridge_core.timesheet: /spend parsing, who may log time, the reporting window, totals and safe CSV."""
import csv
import io
import json
from datetime import UTC, date, datetime

import pytest
from core_fakes import FakeGitHub, client, repo_routes

from esyncbridge_core import cli
from esyncbridge_core.github import GitHubClient, Response
from esyncbridge_core.inventory import InventoryOptions, build_inventory
from esyncbridge_core.report import render_inventory
from esyncbridge_core.timesheet import collect, parse_comment, parse_duration, parse_since, to_csv, totals

TODAY = date(2026, 12, 14)


@pytest.mark.parametrize("text,minutes", [
    ("1h", 60), ("1h30m", 90), ("90m", 90), ("1.5h", 90), ("2d", 960), ("1d2h", 600), ("-30m", -30),
    ("0.25h", 15), ("1H30M", 90),
])
def test_parse_duration(text, minutes):
    assert parse_duration(text) == minutes


@pytest.mark.parametrize("text", ["", "h", "1x", "1h 30m", "abc", "--1h", "1.h", "+1h"])
def test_parse_duration_rejects(text):
    assert parse_duration(text) is None


def test_parse_comment_dates_notes_quotes_and_code():
    body = "\n".join([  # noqa: FLY002 - one /spend line per list item reads clearly
        "Worked on this today.",
        "/spend 1h30m",
        "/time 2h 2026-12-10 fixing the login bug",
        "> /spend 8h   (quoted, ignored)",
        "```",
        "/spend 5h     (code, ignored)",
        "```",
        "  /SPEND 15m",
        "/spend",
        "/spend lots",
        "not a command: /spend 1h",
    ])
    entries = parse_comment(body)
    assert [(e.get("minutes"), e.get("date"), e.get("note")) for e in entries if "error" not in e] == [
        (90, None, ""), (120, "2026-12-10", "fixing the login bug"), (15, None, "")]
    errors = [e["error"] for e in entries if "error" in e]
    assert len(errors) == 2 and "missing duration" in errors[0] and "not a duration" in errors[1]


@pytest.mark.parametrize("value,expected", [
    (None, date(2026, 11, 15)), ("30d", date(2026, 11, 15)), ("1d", TODAY), ("0d", TODAY),
    ("7d", date(2026, 12, 8)), ("2026-12-01", date(2026, 12, 1)),
])
def test_parse_since(value, expected):
    assert parse_since(value, TODAY) == expected


@pytest.mark.parametrize("value", ["last week", "2026-13-01", "30", "-5d", "12345d"])
def test_parse_since_rejects(value):
    with pytest.raises(ValueError, match="timesheet since"):
        parse_since(value, TODAY)


def comment(cid, body, *, login="ada", assoc="MEMBER", created="2026-12-12T10:00:00Z", issue=7, kind="User"):
    return {"id": cid, "body": body, "user": {"login": login, "id": hash(login) % 1000, "type": kind},
            "author_association": assoc, "created_at": created, "updated_at": created,
            "issue_url": f"https://api.github.com/repos/o/r/issues/{issue}",
            "html_url": f"https://github.com/o/r/issues/{issue}#issuecomment-{cid}"}


def run_collect(comments, **kw):
    fake = FakeGitHub({"repos/o/r/issues/comments": comments})
    kw.setdefault("max_comments", 100)
    return collect(client(fake), "repos/o/r", date(2026, 12, 1), TODAY, **kw), fake


def test_collect_counts_trusted_entries_and_rejects_the_rest():
    sheet, fake = run_collect([
        comment(1, "/spend 2h", login="ada"),
        comment(2, "/spend 1h 2026-12-05 review", login="col", assoc="COLLABORATOR", issue=8),
        comment(3, "/spend 3h", login="stranger", assoc="NONE"),
        comment(4, "/spend 1h", login="dependabot[bot]", assoc="NONE", kind="Bot"),
        comment(5, "/spend 30h", login="ada"),
        comment(6, "/spend 1h 2026-12-20", login="ada"),
        comment(7, "/spend 1h 2026-11-01", login="ada"),  # before the window: silently outside
        comment(8, "/spend 1h 2026-02-30", login="ada"),
        comment(9, "no time here", login="ada"),
        comment(10, "/spend -30m", login="ada"),
    ])
    assert [(e["user"], e["issue"], e["date"], e["minutes"]) for e in sheet["entries"]] == [
        ("col", 8, "2026-12-05", 60), ("ada", 7, "2026-12-12", 120), ("ada", 7, "2026-12-12", -30)]
    reasons = " | ".join(r["reason"] for r in sheet["rejected"])
    assert "not a member or collaborator" in reasons and "more than 24 h" in reasons
    assert "in the future" in reasons and "invalid date" in reasons
    assert len(sheet["rejected"]) == 4  # the bot is skipped silently
    assert sheet["totals"]["minutes"] == 150 and sheet["totals"]["by_user"] == {"ada": 90, "col": 60}
    assert sheet["totals"]["by_issue"] == {"7": 90, "8": 60}
    url = fake.calls[0][0]
    assert "since=2026-12-01T00%3A00%3A00Z" in url and "direction=asc" in url


def test_collect_can_accept_external_contributors():
    sheet, _ = run_collect([comment(1, "/spend 1h", login="stranger", assoc="CONTRIBUTOR")], allow_external=True)
    assert sheet["totals"]["minutes"] == 60 and sheet["rejected"] == []


def test_collect_flags_truncation():
    sheet, _ = run_collect([comment(i, "/spend 1h") for i in range(1, 6)], max_comments=3)
    assert sheet["truncated"] is True and sheet["totals"]["entries"] == 3
    sheet, _ = run_collect([comment(i, "/spend 1h") for i in range(1, 4)], max_comments=3)
    assert sheet["truncated"] is False


def test_totals_by_date():
    t = totals([{"user": "a", "issue": 1, "date": "2026-12-02", "minutes": 30},
                {"user": "a", "issue": 1, "date": "2026-12-02", "minutes": 15}])
    assert t["by_date"] == {"2026-12-02": 45} and t["entries"] == 2


def test_csv_is_spreadsheet_safe():
    inv = {"repositories": [{"repository": {"full_name": "o/r"}, "timesheet": {"entries": [
        {"date": "2026-12-02", "user": "ada", "issue": 3, "minutes": 90, "note": "=HYPERLINK(\"http://x\")",
         "url": "https://github.com/o/r/issues/3"},
        {"date": "2026-12-03", "user": "bob", "issue": None, "minutes": -15, "note": "@cmd", "url": None},
    ]}}, {"repository": {"full_name": "o/s"}, "timesheet": None}]}
    rows = list(csv.reader(io.StringIO(to_csv(inv))))
    assert rows[0] == ["date", "user", "repository", "issue", "minutes", "hours", "note", "url"]
    assert rows[1] == ["2026-12-02", "ada", "o/r", "3", "90", "1.50", "'=HYPERLINK(\"http://x\")",
                       "https://github.com/o/r/issues/3"]
    assert rows[2][4:7] == ["-15", "-0.25", "'@cmd"]  # numbers stay numbers; text is neutralised


def test_inventory_timesheet_section_is_opt_in_and_reported():
    fake = FakeGitHub({**repo_routes(), "repos/o/r/issues/comments": [comment(1, "/spend 1h30m")]})

    def now():
        return datetime(2026, 12, 14, 9, tzinfo=UTC)

    inv = build_inventory(client(fake), ["o/r"], InventoryOptions(sections=("issues",), now=now))
    assert inv["repositories"][0]["timesheet"] is None
    assert not any("/comments" in u for u, _ in fake.calls)
    inv = build_inventory(client(fake), ["o/r"], InventoryOptions(sections=("timesheet",), now=now))
    snap = inv["repositories"][0]
    assert snap["summary"]["timesheet_minutes"] == 90 and snap["summary"]["timesheet_entries"] == 1
    md = render_inventory(inv)
    assert "### Timesheet 2026-11-15 to 2026-12-14" in md and "| ada | 1.50 |" in md


def test_inventory_rejects_bad_timesheet_options():
    with pytest.raises(ValueError, match="timesheet since"):
        InventoryOptions(sections=("timesheet",), timesheet_since="yesterday")
    with pytest.raises(ValueError, match="timesheet_max_comments"):
        InventoryOptions(timesheet_max_comments=0)


def test_forbidden_comments_are_reported_unavailable():
    fake = FakeGitHub({**repo_routes(), "repos/o/r/issues/comments": Response(403, {}, b'{"message": "nope"}')})
    inv = build_inventory(client(fake), ["o/r"], InventoryOptions(sections=("timesheet",)))
    snap = inv["repositories"][0]
    assert snap["timesheet"] is None and "timesheet" in snap["unavailable"]


def test_cli_writes_timesheet_csv(tmp_path, monkeypatch):
    fake = FakeGitHub({**repo_routes(), "repos/o/r/issues/comments": [
        comment(1, "/spend 2h", created=datetime.now(UTC).strftime("%Y-%m-%dT00:00:00Z"))]})
    monkeypatch.setattr(cli, "GitHubClient", lambda t, u, **k: GitHubClient(t, u, transport=fake, sleep=lambda s: 0))
    out = tmp_path / "ts.csv"
    assert cli.main(["inventory", "--repo", "o/r", "--out", str(tmp_path / "i.json"), "--sections", "timesheet",
                     "--timesheet-csv", str(out), "--timesheet-since", "7d"]) == 0
    assert out.read_text().splitlines()[1].split(",")[4:6] == ["120", "2.00"]
    assert json.loads((tmp_path / "i.json").read_text())["repositories"][0]["summary"]["timesheet_minutes"] == 120
    assert cli.main(["inventory", "--repo", "o/r", "--out", str(tmp_path / "i.json"),
                     "--timesheet-csv", str(out)]) == 2  # csv without the section


def test_collect_ignores_untrusted_comments_without_a_command_line():
    # "/time" and "/spend" also occur inside links and prose. Comments like these hold no time entry, so an
    # outside contributor writing them must not appear in the "not counted" list.
    sheet, _ = run_collect([
        comment(1, "See https://github.com/o/r/issues/7/timeline for the history", login="stranger", assoc="NONE"),
        comment(2, "How do I use the /spend command?", login="stranger", assoc="NONE"),
        comment(3, "> /spend 2h\nquoting the entry above", login="stranger", assoc="CONTRIBUTOR"),
        comment(4, "```\n/spend 1h\n```", login="stranger", assoc="NONE"),
    ])
    assert sheet["entries"] == [] and sheet["rejected"] == []


def test_collect_still_rejects_untrusted_command_lines():
    sheet, _ = run_collect([
        comment(1, "Thanks!\n/spend 1h", login="stranger", assoc="NONE"),
        comment(2, "/spend lots", login="stranger", assoc="NONE"),
    ])
    assert sheet["entries"] == []
    assert [r["reason"].startswith("author is not a member") for r in sheet["rejected"]] == [True, True]
