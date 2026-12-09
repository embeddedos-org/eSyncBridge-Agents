from esyncbridge_agents import tools
from esyncbridge_agents.connectors import jira

tools.load_all()


def names(ts):
    return {t.name for t in ts}


def test_no_tools_without_credentials():
    assert names(tools.available()) == set()


def test_connector_enabled_by_env(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    assert "github_list_repos" not in names(tools.available())  # GITHUB_ORG is required too (no default org)
    monkeypatch.setenv("GITHUB_ORG", "example-org")
    avail = names(tools.available())
    assert {"github_list_repos", "github_list_issues", "github_list_pull_requests"} <= avail
    assert "github_create_issue" not in avail  # write tool is off by default


def test_write_tools_need_opt_in(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setenv("GITHUB_ORG", "example-org")
    monkeypatch.setenv("ALLOW_WRITE_TOOLS", "true")
    assert "github_create_issue" in names(tools.available())


def test_every_tool_has_description_and_connector():
    for t in tools._TOOLS.values():
        assert t.description and t.connector in {c.name for c in tools.connectors()}


def test_adf_round_trip():
    doc = jira.text_to_adf("line one\nline two")
    assert jira.adf_to_text(doc).strip().splitlines() == ["line one", "line two"]


def test_salesforce_rejects_non_select(monkeypatch):
    import pytest

    from esyncbridge_agents.connectors import salesforce
    from esyncbridge_agents.connectors.http import ConnectorError

    with pytest.raises(ConnectorError):
        salesforce.salesforce_query("DELETE FROM Account")
