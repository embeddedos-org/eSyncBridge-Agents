"""esyncbridge_core.github: read-only client safety (single origin, no redirects), pagination and rate limits."""
import json
import urllib.error

import pytest
from core_fakes import API, FakeGitHub, client

from esyncbridge_core import github as gh
from esyncbridge_core.github import GitHubClient, GitHubError, Response


def test_sends_auth_version_and_user_agent_headers():
    fake = FakeGitHub({"repos/o/r": {"id": 1}})
    assert client(fake).get("repos/o/r") == {"id": 1}
    headers = fake.calls[0][1]
    assert headers["Authorization"] == "Bearer t0ken"
    assert headers["X-GitHub-Api-Version"] == gh.API_VERSION
    assert headers["User-Agent"].startswith("esyncbridge/")


def test_no_token_sends_no_authorization_header():
    fake = FakeGitHub({"repos/o/r": {"id": 1}})
    client(fake, token=None).get("repos/o/r")
    assert "Authorization" not in fake.calls[0][1]


@pytest.mark.parametrize("url", ["http://api.github.com", "ftp://x", "api.github.com", "https://"])
def test_rejects_non_https_api_urls(url):
    with pytest.raises(ValueError):
        GitHubClient("t", url)


def test_paginates_across_pages_and_stops_at_limit():
    fake = FakeGitHub({"repos/o/r/issues": [{"n": i} for i in range(250)]})
    c = client(fake)
    assert [i["n"] for i in c.paginate("repos/o/r/issues", limit=1000)] == list(range(250))
    assert len(fake.calls) == 3
    fake.calls.clear()
    assert len(list(c.paginate("repos/o/r/issues", limit=150))) == 150
    assert len(fake.calls) == 2  # stopped without fetching the third page
    assert list(c.paginate("repos/o/r/issues", limit=0)) == []


def test_paginates_object_responses_by_key():
    fake = FakeGitHub({"repos/o/r/actions/runs": {"__list__": [{"id": i} for i in range(5)], "__key__": "workflow_runs"}})
    assert [r["id"] for r in client(fake).paginate("repos/o/r/actions/runs", limit=10, key="workflow_runs")] == list(range(5))


def test_refuses_pagination_link_to_another_host():
    """A next link on a different origin must not receive the token."""
    def page(q):
        return Response(200, {"link": '<https://evil.example/steal?page=2>; rel="next"'}, b"[{}]")

    fake = FakeGitHub({"repos/o/r/issues": page})
    with pytest.raises(GitHubError, match="refusing to send the token to https://evil.example"):
        list(client(fake).paginate("repos/o/r/issues", limit=10))
    assert len(fake.calls) == 1


def test_refuses_absolute_path_on_another_origin_before_any_request():
    fake = FakeGitHub()
    with pytest.raises(GitHubError, match="refusing"):
        client(fake).get("https://api.github.com.evil.example/x")
    assert fake.calls == []


def test_enterprise_server_origin_is_respected():
    calls = []

    def transport(url, headers, timeout):
        calls.append(url)
        return Response(200, {}, b'{"ok": true}')

    c = GitHubClient("t", "https://ghe.example.com/api/v3", transport=transport)
    assert c.get("repos/o/r") == {"ok": True}
    assert calls == ["https://ghe.example.com/api/v3/repos/o/r"]
    assert c.host == "ghe.example.com"
    with pytest.raises(GitHubError):
        c.get("https://api.github.com/repos/o/r")


def test_waits_for_retry_after_then_succeeds():
    sleeps, seq = [], [Response(429, {"retry-after": "3"}, b""), Response(200, {}, b'{"ok":1}')]
    fake = FakeGitHub({"x": lambda q: seq.pop(0)})
    assert client(fake, sleep=sleeps.append).get("x") == {"ok": 1}
    assert sleeps == [3.0]


def test_waits_until_primary_rate_limit_reset():
    sleeps, seq = [], [Response(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1010"}, b"{}"),
                       Response(200, {}, b"{}")]
    fake = FakeGitHub({"x": lambda q: seq.pop(0)})
    client(fake, sleep=sleeps.append, clock=lambda: 1000.0).get("x")
    assert sleeps == [11.0]


def test_fails_fast_when_rate_limit_wait_is_too_long():
    fake = FakeGitHub({"x": Response(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "99999"}, b"{}")})
    sleeps: list = []
    with pytest.raises(GitHubError, match="rate limited; retry after"):
        client(fake, sleep=sleeps.append, clock=lambda: 0.0).get("x")
    assert sleeps == []


def test_gives_up_after_retries_on_repeated_rate_limit():
    fake = FakeGitHub({"x": Response(429, {"retry-after": "1"}, b"")})
    with pytest.raises(GitHubError, match="rate limited"):
        client(fake, retries=2).get("x")
    assert len(fake.calls) == 3


def test_retries_server_errors_with_backoff_then_raises():
    fake = FakeGitHub({"x": Response(502, {}, b'{"message": "bad gateway"}')})
    sleeps: list = []
    with pytest.raises(GitHubError, match="502.*bad gateway"):
        client(fake, sleep=sleeps.append).get("x")
    assert sleeps == [2, 4, 8]


def test_plain_403_is_not_retried():
    fake = FakeGitHub({"x": Response(403, {}, b'{"message": "Resource not accessible by integration"}')})
    with pytest.raises(GitHubError) as e:
        client(fake).get("x")
    assert e.value.status == 403 and "not accessible" in str(e.value)
    assert len(fake.calls) == 1


def test_network_errors_are_retried_then_reported():
    attempts = []

    def transport(url, headers, timeout):
        attempts.append(url)
        raise urllib.error.URLError("connection refused")

    with pytest.raises(GitHubError, match="network error"):
        GitHubClient("t", API, transport=transport, sleep=lambda s: None, retries=1).get("x")
    assert len(attempts) == 2


def test_redirects_are_not_followed_by_the_real_transport(monkeypatch):
    handler = gh._NoRedirect()
    assert handler.redirect_request(None, None, 301, "Moved", {}, "https://elsewhere") is None


def test_non_json_error_body_falls_back_to_status():
    fake = FakeGitHub({"x": Response(404, {}, b"<html>")})
    with pytest.raises(GitHubError, match="HTTP 404"):
        client(fake).get("x")


def test_urllib_transport_maps_http_errors(monkeypatch):
    class FakeHTTPError(urllib.error.HTTPError):
        def __init__(self):
            super().__init__("https://api.github.com/x", 404, "nf", {"X-A": "1"}, None)

        def read(self):
            return json.dumps({"message": "Not Found"}).encode()

    def boom(req, timeout):
        assert req.get_method() == "GET"
        raise FakeHTTPError()

    monkeypatch.setattr(gh._OPENER, "open", boom)
    resp = gh.urllib_transport("https://api.github.com/x", {}, 5)
    assert resp.status == 404 and resp.headers == {"x-a": "1"}


def test_non_numeric_rate_limit_reset_is_reported_as_rate_limit():
    fake = FakeGitHub({"x": Response(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "soon"}, b"{}")})
    with pytest.raises(GitHubError, match="rate limited"):
        client(fake, max_wait=10).get("x")
