"""Behavioural tests for the agent connectors (http helper, Salesforce, GitHub, Jira).

All HTTP goes through a fake `requests.request`; nothing touches the network.
"""
import json

import pytest
import requests

from esyncbridge_agents import tools
from esyncbridge_agents.connectors import github, http, jira, salesforce
from esyncbridge_agents.connectors.http import ConnectorError


def make_response(status=200, body=None, raw=None):
    r = requests.Response()
    r.status_code = status
    if raw is not None:
        r._content = raw
    elif body is not None:
        r._content = json.dumps(body).encode()
    else:
        r._content = b""
    r.encoding = "utf-8"
    return r


class FakeHTTP:
    """Stands in for requests.request: records every call and replays queued responses in order."""

    def __init__(self):
        self.calls = []
        self.responses = []

    def queue(self, *items):
        self.responses.extend(items)
        return self

    def __call__(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        if not self.responses:
            pytest.fail(f"unexpected HTTP call: {method} {url}")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def fake_http(monkeypatch):
    fake = FakeHTTP()
    monkeypatch.setattr(requests, "request", fake)
    return fake


# ---- http.request -------------------------------------------------------------------------------------------------

def test_http_applies_default_timeout_and_returns_json(fake_http):
    fake_http.queue(make_response(200, {"a": 1}))
    assert http.request("GET", "https://x.example/a", params={"q": 1}) == {"a": 1}
    call = fake_http.calls[0]
    assert call["method"] == "GET" and call["url"] == "https://x.example/a"
    assert call["timeout"] == http.TIMEOUT == 20
    assert call["params"] == {"q": 1}


def test_http_keeps_explicit_timeout(fake_http):
    fake_http.queue(make_response(200, [1, 2]))
    assert http.request("GET", "https://x.example", timeout=3) == [1, 2]
    assert fake_http.calls[0]["timeout"] == 3


def test_http_empty_body_returns_none(fake_http):
    fake_http.queue(make_response(204))
    assert http.request("DELETE", "https://x.example/thing") is None


def test_http_non_json_body_returns_text(fake_http):
    fake_http.queue(make_response(200, raw=b"plain <b>text</b>"))
    assert http.request("GET", "https://x.example") == "plain <b>text</b>"


def test_http_redirect_status_below_400_is_not_an_error(fake_http):
    fake_http.queue(make_response(304))
    assert http.request("GET", "https://x.example") is None


@pytest.mark.parametrize("status", [400, 401, 404, 500, 503])
def test_http_error_status_raises_with_status_and_truncated_body(fake_http, status):
    fake_http.queue(make_response(status, raw=b"E" * 1000))
    with pytest.raises(ConnectorError) as e:
        http.request("POST", "https://x.example/p")
    msg = str(e.value)
    assert msg.startswith(f"POST https://x.example/p -> HTTP {status}: ")
    assert msg.count("E") == 300  # body is truncated so huge error pages never flood logs or the model


def test_http_transport_failure_is_wrapped(fake_http):
    boom = requests.ConnectionError("dns failure")
    fake_http.queue(boom)
    with pytest.raises(ConnectorError) as e:
        http.request("GET", "https://x.example")
    assert "GET https://x.example failed: dns failure" in str(e.value)
    assert e.value.__cause__ is boom


def test_http_timeout_is_wrapped(fake_http):
    fake_http.queue(requests.Timeout("read timed out"))
    with pytest.raises(ConnectorError, match="read timed out"):
        http.request("GET", "https://x.example")


# ---- Salesforce ---------------------------------------------------------------------------------------------------

@pytest.fixture
def sf(monkeypatch, fake_http):
    monkeypatch.setenv("SF_INSTANCE_URL", "https://acme.my.salesforce.com/")
    monkeypatch.setenv("SF_CLIENT_ID", "cid")
    monkeypatch.setenv("SF_CLIENT_SECRET", "csecret")
    monkeypatch.setattr(salesforce, "_token", {"value": None, "expires": 0.0})
    return fake_http


def token_response(value="tok-1"):
    return make_response(200, {"access_token": value})


def test_salesforce_query_fetches_token_then_queries(sf):
    sf.queue(token_response(), make_response(200, {"records": [
        {"attributes": {"type": "Account"}, "Id": "001", "Name": "Acme"},
        {"attributes": {"type": "Account"}, "Id": "002", "Name": None},
    ]}))
    rows = salesforce.salesforce_query("SELECT Id, Name FROM Account")
    assert rows == [{"Id": "001", "Name": "Acme"}, {"Id": "002", "Name": None}]  # only 'attributes' is dropped

    token_call, query_call = sf.calls
    assert token_call["method"] == "POST"
    assert token_call["url"] == "https://acme.my.salesforce.com/services/oauth2/token"  # trailing '/' stripped
    assert token_call["data"] == {"grant_type": "client_credentials", "client_id": "cid", "client_secret": "csecret"}

    assert query_call["method"] == "GET"
    assert query_call["url"] == "https://acme.my.salesforce.com/services/data/v62.0/query"
    assert query_call["headers"] == {"Authorization": "Bearer tok-1"}
    assert query_call["params"] == {"q": "SELECT Id, Name FROM Account LIMIT 20"}


def test_salesforce_token_is_cached_until_expiry(sf, monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(salesforce.time, "time", lambda: now[0])
    sf.queue(token_response("t1"), make_response(200, {"records": []}), make_response(200, {"records": []}))
    salesforce.salesforce_query("SELECT Id FROM Account")
    now[0] += 49 * 60
    salesforce.salesforce_query("SELECT Id FROM Account")
    assert [c["method"] for c in sf.calls] == ["POST", "GET", "GET"]  # one token fetch for both queries

    now[0] += 2 * 60  # past the 50-minute refresh mark
    sf.queue(token_response("t2"), make_response(200, {"records": []}))
    salesforce.salesforce_query("SELECT Id FROM Account")
    assert [c["method"] for c in sf.calls[3:]] == ["POST", "GET"]
    assert sf.calls[-1]["headers"] == {"Authorization": "Bearer t2"}


def test_salesforce_failed_token_fetch_raises_and_is_not_cached(sf):
    sf.queue(make_response(400, {"error": "invalid_client"}))
    with pytest.raises(ConnectorError, match="HTTP 400"):
        salesforce.salesforce_query("SELECT Id FROM Account")
    assert salesforce._token["value"] is None
    assert len(sf.calls) == 1  # the query itself never ran


def test_salesforce_query_respects_existing_limit_and_caps_added_limit(sf, monkeypatch):
    monkeypatch.setenv("SF_API_VERSION", "v59.0")
    sf.queue(token_response(), make_response(200, {"records": []}), make_response(200, {"records": []}))
    salesforce.salesforce_query("  select Id from Contact limit 5", limit=999)
    salesforce.salesforce_query("SELECT Id FROM Contact   ", limit=999)
    assert sf.calls[1]["params"]["q"] == "  select Id from Contact limit 5"  # untouched
    assert sf.calls[2]["params"]["q"] == "SELECT Id FROM Contact LIMIT 200"  # capped, trailing space trimmed
    assert sf.calls[1]["url"].endswith("/services/data/v59.0/query")


def test_salesforce_query_without_records_key_returns_empty(sf):
    sf.queue(token_response(), make_response(200, {"totalSize": 0, "done": True}))
    assert salesforce.salesforce_query("SELECT Id FROM Lead") == []


@pytest.mark.parametrize("soql", [
    "DELETE FROM Account", "update Account set Name='x'", "selector", "", "  SELECTId FROM Account",
    "-- SELECT\nDELETE FROM Account",
])
def test_salesforce_non_select_is_rejected_before_any_http(sf, soql):
    with pytest.raises(ConnectorError, match="Only SOQL SELECT"):
        salesforce.salesforce_query(soql)
    assert sf.calls == []


def test_salesforce_query_http_error_surfaces(sf):
    sf.queue(token_response(), make_response(400, [{"errorCode": "MALFORMED_QUERY"}]))
    with pytest.raises(ConnectorError, match="MALFORMED_QUERY"):
        salesforce.salesforce_query("SELECT Nope FROM Account")


def test_salesforce_get_record_builds_url_and_drops_nulls(sf):
    sf.queue(token_response(), make_response(200, {
        "attributes": {"type": "Opportunity"}, "Id": "0065g00000ABCDE", "Name": "Deal", "Amount": None,
        "IsClosed": False, "Probability": 0,
    }))
    rec = salesforce.salesforce_get_record("Opportunity", "0065g00000ABCDE")
    assert rec == {"Id": "0065g00000ABCDE", "Name": "Deal", "IsClosed": False, "Probability": 0}  # falsy kept
    call = sf.calls[1]
    assert call["url"] == "https://acme.my.salesforce.com/services/data/v62.0/sobjects/Opportunity/0065g00000ABCDE"
    assert call["headers"] == {"Authorization": "Bearer tok-1"}


@pytest.mark.parametrize("obj,rid", [
    ("Account/../User", "001000000000001"),
    ("1Account", "001000000000001"),
    ("Account", "00100000000001"),        # 14 chars: too short
    ("Account", "0010000000000012345"),   # 19 chars: too long
    ("Account", "001000000../../x"),
    ("", "001000000000001"),
])
def test_salesforce_get_record_validates_inputs_before_any_http(sf, obj, rid):
    with pytest.raises(ConnectorError, match="Invalid object name or record id"):
        salesforce.salesforce_get_record(obj, rid)
    assert sf.calls == []


def test_salesforce_accepts_15_and_18_char_ids(sf):
    sf.queue(token_response(), make_response(200, {"Id": "a"}), make_response(200, {"Id": "b"}))
    salesforce.salesforce_get_record("Custom_Object__c", "001000000000001")
    salesforce.salesforce_get_record("Account", "001000000000001AAA")
    assert sf.calls[1]["url"].endswith("/sobjects/Custom_Object__c/001000000000001")
    assert sf.calls[2]["url"].endswith("/sobjects/Account/001000000000001AAA")


# ---- GitHub -------------------------------------------------------------------------------------------------------

@pytest.fixture
def gh(monkeypatch, fake_http):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_fake")
    monkeypatch.setenv("GITHUB_ORG", "example-org")
    return fake_http


GH_HEADERS = {
    "Authorization": "Bearer ghp_fake",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


def test_github_list_repos(gh):
    gh.queue(make_response(200, [
        {"name": "api", "description": "API", "private": True, "html_url": "https://github.com/example-org/api",
         "extra": "ignored"},
        {"name": "web", "private": False, "html_url": "https://github.com/example-org/web"},
    ]))
    out = github.github_list_repos(limit=500)
    assert out == [
        {"name": "api", "description": "API", "private": True, "url": "https://github.com/example-org/api"},
        {"name": "web", "description": None, "private": False, "url": "https://github.com/example-org/web"},
    ]
    call = gh.calls[0]
    assert call["method"] == "GET" and call["url"] == "https://api.github.com/orgs/example-org/repos"
    assert call["headers"] == GH_HEADERS
    assert call["params"] == {"sort": "updated", "per_page": 100}  # capped at GitHub's page max


def test_github_list_issues_filters_out_pull_requests(gh):
    gh.queue(make_response(200, [
        {"number": 1, "title": "Bug", "state": "open", "labels": [{"name": "bug"}, {"name": "p1"}],
         "assignee": {"login": "ada"}, "html_url": "u1"},
        {"number": 2, "title": "A PR", "state": "open", "pull_request": {"url": "x"}, "html_url": "u2"},
        {"number": 3, "title": "Unassigned", "state": "open", "assignee": None, "html_url": "u3"},
    ]))
    out = github.github_list_issues("api", state="all", limit=5)
    assert out == [
        {"number": 1, "title": "Bug", "state": "open", "labels": ["bug", "p1"], "assignee": "ada", "url": "u1"},
        {"number": 3, "title": "Unassigned", "state": "open", "labels": [], "assignee": None, "url": "u3"},
    ]
    call = gh.calls[0]
    assert call["url"] == "https://api.github.com/repos/example-org/api/issues"
    assert call["params"] == {"state": "all", "per_page": 5}
    assert call["headers"] == GH_HEADERS


def test_github_owner_prefix_cannot_escape_configured_org(gh):
    gh.queue(make_response(200, []))
    github.github_list_issues("someone-else/secret-repo")
    assert gh.calls[0]["url"] == "https://api.github.com/repos/example-org/secret-repo/issues"


@pytest.mark.parametrize("repo", ["", "bad repo", "a;b", "repo?x=1", "repo#frag", "org/"])
def test_github_invalid_repo_rejected_before_any_http(gh, repo):
    with pytest.raises(ConnectorError, match="Invalid repository name"):
        github.github_list_pull_requests(repo)
    assert gh.calls == []


def test_github_list_pull_requests(gh):
    gh.queue(make_response(200, [
        {"number": 7, "title": "Feature", "user": {"login": "lin"}, "draft": True, "html_url": "p7"},
        {"number": 8, "title": "Fix", "user": {"login": "bo"}, "html_url": "p8"},
    ]))
    out = github.github_list_pull_requests("web.site", state="closed")
    assert out == [
        {"number": 7, "title": "Feature", "author": "lin", "draft": True, "url": "p7"},
        {"number": 8, "title": "Fix", "author": "bo", "draft": None, "url": "p8"},
    ]
    assert gh.calls[0]["url"] == "https://api.github.com/repos/example-org/web.site/pulls"
    assert gh.calls[0]["params"] == {"state": "closed", "per_page": 20}


def test_github_create_issue_posts_payload(gh):
    gh.queue(make_response(201, {"number": 42, "html_url": "https://github.com/example-org/api/issues/42"}))
    out = github.github_create_issue("api", "Crash on save", "Steps...")
    assert out == {"ok": True, "number": 42, "url": "https://github.com/example-org/api/issues/42"}
    call = gh.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.github.com/repos/example-org/api/issues"
    assert call["json"] == {"title": "Crash on save", "body": "Steps..."}
    assert call["headers"] == GH_HEADERS


def test_github_http_error_surfaces_as_connector_error(gh):
    gh.queue(make_response(404, {"message": "Not Found"}))
    with pytest.raises(ConnectorError, match="HTTP 404"):
        github.github_list_issues("missing")


def test_github_create_issue_via_registry_needs_write_opt_in(gh, monkeypatch):
    with pytest.raises(KeyError):
        tools.call("github_create_issue", {"repo": "api", "title": "t"})
    assert gh.calls == []
    monkeypatch.setenv("ALLOW_WRITE_TOOLS", "true")
    gh.queue(make_response(201, {"number": 1, "html_url": "u"}))
    assert tools.call("github_create_issue", {"repo": "api", "title": "t"})["number"] == 1
    assert gh.calls[0]["json"] == {"title": "t", "body": ""}


# ---- Jira ---------------------------------------------------------------------------------------------------------

@pytest.fixture
def jr(monkeypatch, fake_http):
    monkeypatch.setenv("JIRA_BASE_URL", "https://acme.atlassian.net/")
    monkeypatch.setenv("JIRA_EMAIL", "bot@acme.example")
    monkeypatch.setenv("JIRA_API_TOKEN", "jira-fake")
    return fake_http


def adf(*paragraphs):
    return jira.text_to_adf("\n".join(paragraphs))


def test_jira_search_request_and_mapping(jr):
    jr.queue(make_response(200, {"issues": [
        {"key": "ABC-1", "fields": {"summary": "Login broken", "status": {"name": "In Progress"},
                                    "assignee": {"displayName": "Ada"}, "priority": {"name": "High"}}},
        {"key": "ABC-2", "fields": {"summary": "No owner", "status": None, "assignee": None}},
    ]}))
    out = jira.jira_search("project = ABC", max_results=500)
    assert out == [
        {"key": "ABC-1", "summary": "Login broken", "status": "In Progress", "assignee": "Ada",
         "priority": "High", "url": "https://acme.atlassian.net/browse/ABC-1"},
        {"key": "ABC-2", "summary": "No owner", "status": None, "assignee": None, "priority": None,
         "url": "https://acme.atlassian.net/browse/ABC-2"},
    ]
    call = jr.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "https://acme.atlassian.net/rest/api/3/search/jql"
    assert call["auth"] == ("bot@acme.example", "jira-fake")
    assert call["params"] == {"jql": "project = ABC", "maxResults": 50, "fields": "summary,status,assignee,priority"}


def test_jira_search_no_issues(jr):
    jr.queue(make_response(200, {}))
    assert jira.jira_search("project = NONE") == []


def test_jira_get_issue_full(jr):
    comments = [{"author": {"displayName": f"user{i}"}, "body": adf(f"comment {i}")} for i in range(7)]
    comments.append({"author": None, "body": adf("x" * 1500)})
    jr.queue(make_response(200, {"key": "ABC-9", "fields": {
        "summary": "Crash", "status": {"name": "Open"}, "assignee": None, "priority": {"name": "Low"},
        "issuetype": {"name": "Bug"}, "labels": ["ui", "crash"],
        "description": adf("Steps:", "", "1. open app"), "comment": {"comments": comments},
    }}))
    out = jira.jira_get_issue(" abc-9 ")
    call = jr.calls[0]
    assert call["url"] == "https://acme.atlassian.net/rest/api/3/issue/ABC-9"  # normalised key
    assert call["auth"] == ("bot@acme.example", "jira-fake")
    assert call["params"] == {"fields": "summary,status,assignee,priority,description,comment,labels,issuetype"}

    assert out["key"] == "ABC-9" and out["type"] == "Bug" and out["labels"] == ["ui", "crash"]
    assert out["status"] == "Open" and out["assignee"] is None and out["priority"] == "Low"
    assert out["description"] == "Steps:\n\n1. open app"
    assert len(out["recent_comments"]) == 5  # only the latest five
    assert [c["author"] for c in out["recent_comments"]] == ["user3", "user4", "user5", "user6", None]
    assert out["recent_comments"][0] == {"author": "user3", "text": "comment 3"}
    assert out["recent_comments"][-1]["text"] == "x" * 1000  # long comment truncated


def test_jira_get_issue_with_sparse_fields(jr):
    jr.queue(make_response(200, {"key": "10001", "fields": {}}))
    out = jira.jira_get_issue("10001")  # numeric ids are valid too
    assert jr.calls[0]["url"].endswith("/rest/api/3/issue/10001")
    assert out["description"] == "" and out["recent_comments"] == [] and out["labels"] == []
    assert out["type"] is None


def test_jira_get_issue_truncates_description(jr):
    jr.queue(make_response(200, {"key": "AB-1", "fields": {"description": adf("d" * 5000)}}))
    assert jira.jira_get_issue("AB-1")["description"] == "d" * 4000


def test_jira_add_comment_posts_adf(jr):
    jr.queue(make_response(201, {"id": "10050"}))
    out = jira.jira_add_comment("abc-3", "Hello\n\nWorld")
    assert out == {"ok": True, "comment_id": "10050", "url": "https://acme.atlassian.net/browse/ABC-3"}
    call = jr.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://acme.atlassian.net/rest/api/3/issue/ABC-3/comment"
    assert call["auth"] == ("bot@acme.example", "jira-fake")
    assert call["json"] == {"body": {"type": "doc", "version": 1, "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": "Hello"}]},
        {"type": "paragraph"},
        {"type": "paragraph", "content": [{"type": "text", "text": "World"}]},
    ]}}


@pytest.mark.parametrize("key", ["../../myself", "ABC-1/comment", "abc", "", None, "A-1", "ABC-1 OR 1=1"])
def test_jira_add_comment_rejects_bad_keys_before_any_http(jr, key):
    with pytest.raises(ConnectorError, match="Invalid Jira issue key"):
        jira.jira_add_comment(key, "hi")
    assert jr.calls == []


def test_jira_http_error_surfaces(jr):
    jr.queue(make_response(401, raw=b"Unauthorized"))
    with pytest.raises(ConnectorError, match="HTTP 401: Unauthorized"):
        jira.jira_search("project = ABC")


def test_adf_to_text_shapes():
    assert jira.adf_to_text(None) == ""
    assert jira.adf_to_text("raw") == "raw"
    doc = {"type": "doc", "content": [
        {"type": "heading", "content": [{"type": "text", "text": "Title"}]},
        {"type": "bulletList", "content": [
            {"type": "listItem", "content": [{"type": "text", "text": "one"}]},
            {"type": "listItem", "content": [{"type": "text", "text": "two"}]},
        ]},
        {"type": "codeBlock", "content": [{"type": "text", "text": "print(1)"}]},
        {"type": "paragraph", "content": [
            {"type": "text", "text": "plain "}, {"type": "text", "text": "bold", "marks": [{"type": "strong"}]},
        ]},
    ]}
    assert jira.adf_to_text(doc) == "Title\none\ntwo\nprint(1)\nplain bold\n"


def test_text_to_adf_empty_text_is_one_empty_paragraph():
    assert jira.text_to_adf("") == {"type": "doc", "version": 1, "content": [{"type": "paragraph"}]}


def test_adf_hard_break_becomes_newline():
    doc = {"type": "doc", "content": [{"type": "paragraph", "content": [
        {"type": "text", "text": "Line one"}, {"type": "hardBreak"}, {"type": "text", "text": "Line two"},
    ]}]}
    assert jira.adf_to_text(doc).strip().splitlines() == ["Line one", "Line two"]
