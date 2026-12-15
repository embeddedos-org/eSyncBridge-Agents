"""esyncbridge_core.inventory: what is collected, classification, partial access and checkpoints."""
from datetime import UTC, datetime

import pytest
from core_fakes import FakeGitHub, client, issue, repo_routes, user

from esyncbridge_core.github import GitHubError, Response
from esyncbridge_core.inventory import (
    InventoryOptions,
    association_kind,
    build_inventory,
    collect_repository,
    next_issue_checkpoint,
    parse_repo,
)

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def opts(**kw):
    kw.setdefault("now", lambda: NOW)
    return InventoryOptions(**kw)


def full_fake():
    bot = user("dependabot[bot]", 99, "Bot")
    return FakeGitHub(repo_routes(
        issues=[
            issue(1, labels=("bug", "p1")),
            issue(2, labels=("Type: Bug",), state="closed"),
            issue(3, labels=("enhancement",), author=user("eve", 7), assoc="FIRST_TIME_CONTRIBUTOR"),
            issue(4, pr=True),  # a pull request in the issues API: must be skipped
            issue(5, type={"name": "Bug"}),
            issue(6, author=bot, assoc="NONE"),
        ],
        pulls=[
            {"id": 501, "number": 50, "title": "Fix", "state": "open", "draft": True, "merged_at": None,
             "labels": [], "user": user("col", 8), "author_association": "COLLABORATOR",
             "requested_reviewers": [{"login": "ada"}], "base": {"ref": "main"}, "head": {"sha": "abc"},
             "html_url": "https://github.com/o/r/pull/50"},
            {"id": 502, "number": 51, "title": "Done", "state": "closed", "draft": False,
             "merged_at": "2026-12-02T00:00:00Z", "labels": [{"name": "deps"}], "user": bot,
             "author_association": "NONE", "requested_reviewers": [], "base": {"ref": "main"}, "head": {"sha": "d"}},
        ],
        contributors=[{"login": "ada", "id": 1, "type": "User", "contributions": 30},
                      {"login": "col", "id": 8, "type": "User", "contributions": 5},
                      {"login": "eve", "id": 7, "type": "User", "contributions": 1},
                      {"login": "ghost", "id": 55, "type": "User", "contributions": 2},
                      {"login": "dependabot[bot]", "id": 99, "type": "Bot", "contributions": 9}],
        runs=[{"id": 1, "name": "CI", "event": "push", "status": "completed", "conclusion": "success"},
              {"id": 2, "name": "CI", "event": "push", "status": "completed", "conclusion": "failure"},
              {"id": 3, "name": "CI", "event": "push", "status": "in_progress", "conclusion": None}],
        releases=[{"id": 9, "tag_name": "v1.1.0-rc.1", "prerelease": True, "draft": False, "assets": []},
                  {"id": 8, "tag_name": "v1.0.0", "prerelease": False, "draft": False,
                   "assets": [{"name": "a.whl", "size": 10, "download_count": 3, "uploader": {"email": "x"}}]}],
        tags=[{"name": "v1.0.0", "commit": {"sha": "s1"}}],
    ))


def test_collects_every_section_with_correct_classification():
    snap = collect_repository(client(full_fake()), "o/r", opts())
    assert [i["number"] for i in snap["issues"]] == [1, 2, 3, 5, 6]
    bugs = {i["number"]: i["is_bug"] for i in snap["issues"]}
    assert bugs == {1: True, 2: True, 3: False, 5: True, 6: False}  # label match is case-insensitive; issue type counts
    assert snap["issues"][-1]["author_is_bot"] is True
    pulls = {p["number"]: p for p in snap["pulls"]}
    assert pulls[50]["draft"] and not pulls[50]["merged"] and pulls[50]["requested_reviewers"] == ["ada"]
    assert pulls[51]["merged"] and pulls[51]["author_is_bot"]
    kinds = {c["login"]: c["kind"] for c in snap["contributors"]}
    assert kinds == {"ada": "member", "col": "collaborator", "eve": "external", "ghost": "unknown",
                     "dependabot[bot]": "bot"}
    s = snap["summary"]
    assert (s["issues_open"], s["issues_closed"], s["bugs_open"]) == (4, 1, 2)
    assert (s["pulls_open"], s["pulls_draft"], s["pulls_merged"]) == (1, 1, 1)
    assert s["workflow_conclusions"] == {"success": 1, "failure": 1, "in_progress": 1}
    assert s["latest_release"] == "v1.0.0" and s["tags"] == 1
    assert snap["unavailable"] == {} and snap["truncated"] == []


def test_never_exports_emails_or_profile_fields():
    snap = collect_repository(client(full_fake()), "o/r", opts())
    assert "email" not in repr(snap)  # asset uploader email in the API response is dropped


def test_issue_listing_parameters_full_vs_incremental():
    fake = full_fake()
    collect_repository(client(fake), "o/r", opts(sections=("issues",)))
    url = next(u for u, _ in fake.calls if "/issues" in u)
    assert "state=all" in url and "direction=desc" in url and "since" not in url
    fake.calls.clear()
    collect_repository(client(fake), "o/r", opts(sections=("issues",), issues_since="2026-12-01T00:00:00Z"))
    url = next(u for u, _ in fake.calls if "/issues" in u)
    assert "direction=asc" in url and "since=2026-12-01T00%3A00%3A00Z" in url


def test_only_selected_sections_are_requested():
    fake = full_fake()
    snap = collect_repository(client(fake), "o/r", opts(sections=("pulls",)))
    assert fake.paths() == ["/repos/o/r", "/repos/o/r/pulls"]
    assert snap["issues"] == [] and snap["sections"] == ["pulls"]


def test_forbidden_section_is_reported_not_fatal():
    fake = full_fake()
    fake.routes["repos/o/r/actions/runs"] = Response(403, {}, b'{"message": "Resource not accessible by integration"}')
    snap = collect_repository(client(fake), "o/r", opts())
    assert "workflows" in snap["unavailable"] and "not accessible" in snap["unavailable"]["workflows"]
    assert snap["workflow_runs"] == [] and snap["issues"]


def test_bad_credentials_abort_the_run():
    fake = full_fake()
    fake.routes["repos/o/r/issues"] = Response(401, {}, b'{"message": "Bad credentials"}')
    with pytest.raises(GitHubError, match="Bad credentials"):
        collect_repository(client(fake), "o/r", opts())


def test_missing_repository_aborts_the_run():
    with pytest.raises(GitHubError) as e:
        collect_repository(client(FakeGitHub()), "o/missing", opts())
    assert e.value.status == 404


def test_truncation_is_recorded():
    fake = FakeGitHub(repo_routes(issues=[issue(i) for i in range(1, 8)]))
    snap = collect_repository(client(fake), "o/r", opts(sections=("issues",), max_items=5))
    assert len(snap["issues"]) == 5 and snap["truncated"] == ["issues"]


def test_build_inventory_envelope_and_per_repo_since():
    fake = FakeGitHub({**repo_routes("o/a", 1), **repo_routes("o/b", 2)})
    inv = build_inventory(client(fake), ["o/a", "O/B"], opts(sections=("issues",)), {"o/b": "2026-12-01T00:00:00Z"})
    assert inv["schema"] == "esyncbridge-inventory" and inv["version"] == 1
    assert inv["generated_at"] == "2026-12-14T12:00:00Z" and inv["api_host"] == "api.github.com"
    assert [s["incremental_since"] for s in inv["repositories"]] == [None, "2026-12-01T00:00:00Z"]
    assert inv["api_requests"] == len(fake.calls)


@pytest.mark.parametrize("bad", ["", "o", "o/", "/r", "o/r/x", "o r/x", " o/r x"])
def test_parse_repo_rejects_malformed(bad):
    with pytest.raises(ValueError):
        parse_repo(bad)


def test_options_validation():
    with pytest.raises(ValueError, match="unknown section"):
        InventoryOptions(sections=("issues", "wiki"))
    with pytest.raises(ValueError, match="max_items"):
        InventoryOptions(max_items=0)


@pytest.mark.parametrize("assoc,kind", [("OWNER", "member"), ("MEMBER", "member"), ("COLLABORATOR", "collaborator"),
                                        ("CONTRIBUTOR", "external"), ("NONE", "external"), (None, "unknown")])
def test_association_kind(assoc, kind):
    assert association_kind(assoc) == kind


def test_checkpoint_moves_forward_only_and_holds_when_issues_unavailable():
    snap = {"issues": [{"updated_at": "2026-12-03T00:00:00Z"}, {"updated_at": "2026-12-05T00:00:00Z"}],
            "unavailable": {}}
    assert next_issue_checkpoint(snap, None) == "2026-12-05T00:00:00Z"
    assert next_issue_checkpoint(snap, "2026-12-09T00:00:00Z") == "2026-12-09T00:00:00Z"
    assert next_issue_checkpoint({"issues": [], "unavailable": {}}, "2026-12-01T00:00:00Z") == "2026-12-01T00:00:00Z"
    assert next_issue_checkpoint({"issues": [], "unavailable": {"issues": "403"}}, "p") == "p"


def test_first_incremental_run_reads_oldest_first_even_without_checkpoint():
    """Regression: the first incremental run (no checkpoint) read newest-first; when max_items truncated the list
    the checkpoint jumped to the newest issue and every older issue was skipped for good."""
    fake = FakeGitHub(repo_routes())
    build_inventory(client(fake), ["o/r"], opts(sections=("issues",)), {"o/r": None})
    url = next(u for u, _ in fake.calls if "/issues" in u)
    assert "direction=asc" in url and "since" not in url


def test_incremental_catch_up_reads_every_issue_once_across_truncated_runs():
    """End to end over a fake that honours since/direction: 7 issues, max_items 3, the checkpoint walks forward
    and every issue is seen."""
    all_issues = [issue(i, updated=f"2026-12-0{i}T00:00:00Z") for i in range(1, 8)]

    def issues_route(q):
        items = sorted(all_issues, key=lambda it: it["updated_at"], reverse=q.get("direction") != "asc")
        if q.get("since"):
            items = [it for it in items if it["updated_at"] >= q["since"]]
        per = int(q.get("per_page", 30))
        import json as _json

        return Response(200, {}, _json.dumps(items[:per]).encode())

    fake = FakeGitHub({**repo_routes(), "repos/o/r/issues": issues_route})
    seen, checkpoint = set(), None
    for _ in range(5):
        inv = build_inventory(client(fake), ["o/r"], opts(sections=("issues",), max_items=3), {"o/r": checkpoint})
        snap = inv["repositories"][0]
        seen |= {i["number"] for i in snap["issues"]}
        checkpoint = next_issue_checkpoint(snap, checkpoint)
    assert seen == set(range(1, 8))
    assert checkpoint == "2026-12-07T00:00:00Z"


def test_truncated_full_read_does_not_move_the_checkpoint():
    snap = {"issues": [{"updated_at": "2026-12-09T00:00:00Z"}], "unavailable": {}, "sections": ["issues"],
            "incremental": False, "truncated": ["issues"]}
    assert next_issue_checkpoint(snap, "2026-12-01T00:00:00Z") == "2026-12-01T00:00:00Z"
    assert next_issue_checkpoint(dict(snap, truncated=[]), "2026-12-01T00:00:00Z") == "2026-12-09T00:00:00Z"
    assert next_issue_checkpoint(dict(snap, sections=["pulls"]), "p") == "p"


def test_window_of_only_pull_requests_still_advances_the_checkpoint():
    """Regression: the issues API returns PRs too; a read window holding only PRs left the checkpoint unchanged,
    so every run re-read the same PRs and never reached newer issues."""
    items = [issue(i, pr=True, updated=f"2026-12-0{i}T00:00:00Z") for i in range(1, 6)]
    items.append(issue(50, updated="2026-12-09T00:00:00Z"))

    def issues_route(q):
        rows = sorted(items, key=lambda it: it["updated_at"], reverse=q.get("direction") != "asc")
        if q.get("since"):
            rows = [it for it in rows if it["updated_at"] >= q["since"]]
        import json as _json

        return Response(200, {}, _json.dumps(rows[: int(q.get("per_page", 30))]).encode())

    fake = FakeGitHub({**repo_routes(), "repos/o/r/issues": issues_route})
    checkpoint, seen = None, set()
    for _ in range(4):
        snap = build_inventory(client(fake), ["o/r"], opts(sections=("issues",), max_items=3),
                               {"o/r": checkpoint})["repositories"][0]
        seen |= {i["number"] for i in snap["issues"]}
        checkpoint = next_issue_checkpoint(snap, checkpoint)
    assert 50 in seen and checkpoint == "2026-12-09T00:00:00Z"


def test_exactly_max_items_is_not_truncation():
    fake = FakeGitHub(repo_routes(issues=[issue(1), issue(2)]))
    snap = collect_repository(client(fake), "o/r", opts(sections=("issues",), max_items=2))
    assert snap["truncated"] == [] and len(snap["issues"]) == 2
    fake = FakeGitHub(repo_routes(issues=[issue(1), issue(2), issue(3)]))
    snap = collect_repository(client(fake), "o/r", opts(sections=("issues",), max_items=2))
    assert snap["truncated"] == ["issues"] and len(snap["issues"]) == 2


def test_empty_repository_contributors_204_is_an_empty_list():
    fake = FakeGitHub(repo_routes())
    fake.routes["repos/o/r/contributors"] = Response(204, {}, b"")
    snap = collect_repository(client(fake), "o/r", opts(sections=("contributors",)))
    assert snap["contributors"] == [] and snap["unavailable"] == {}
