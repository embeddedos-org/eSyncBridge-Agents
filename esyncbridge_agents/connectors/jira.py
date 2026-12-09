"""Jira Cloud connector (REST API v3). Auth: account email + API token."""
from __future__ import annotations

import re

from .. import config
from ..tools import register_connector, tool
from .http import ConnectorError, request

register_connector(
    "jira",
    "Atlassian Jira Cloud: search issues, read issues, add comments.",
    ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"),
)


def _base() -> str:
    return config.env("JIRA_BASE_URL", "").rstrip("/")


def _auth() -> tuple[str, str]:
    return (config.env("JIRA_EMAIL", ""), config.env("JIRA_API_TOKEN", ""))


def adf_to_text(node) -> str:
    """Flatten Atlassian Document Format into plain text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_to_text(n) for n in node)
    if node.get("type") == "hardBreak":
        return "\n"
    text = node.get("text", "")
    inner = adf_to_text(node.get("content"))
    sep = "\n" if node.get("type") in ("paragraph", "heading", "listItem", "codeBlock") else ""
    return text + inner + sep


def text_to_adf(text: str) -> dict:
    return {
        "type": "doc",
        "version": 1,
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": line}]} if line else {"type": "paragraph"}
            for line in text.split("\n")
        ],
    }


def _summary(issue: dict) -> dict:
    f = issue.get("fields", {})
    return {
        "key": issue.get("key"),
        "summary": f.get("summary"),
        "status": (f.get("status") or {}).get("name"),
        "assignee": (f.get("assignee") or {}).get("displayName"),
        "priority": (f.get("priority") or {}).get("name"),
        "url": f"{_base()}/browse/{issue.get('key')}",
    }


@tool("jira")
def jira_search(jql: str, max_results: int = 10) -> list[dict]:
    """Search Jira issues with a JQL query, e.g. 'project = ABC AND status != Done ORDER BY updated DESC'.
    Returns key, summary, status, assignee, priority and link for each issue."""
    data = request(
        "GET",
        f"{_base()}/rest/api/3/search/jql",
        auth=_auth(),
        params={"jql": jql, "maxResults": min(max_results, 50), "fields": "summary,status,assignee,priority"},
    )
    return [_summary(i) for i in data.get("issues", [])]


_ISSUE_KEY = re.compile(r"^(?:[A-Z][A-Z0-9_]+-\d+|\d+)$")


def _issue_key(issue_key: str) -> str:
    """Only real issue keys/ids reach the URL (blocks '../' path tricks from model- or webhook-supplied input)."""
    key = (issue_key or "").strip().upper()
    if not _ISSUE_KEY.match(key):
        raise ConnectorError("Invalid Jira issue key")
    return key


@tool("jira")
def jira_get_issue(issue_key: str) -> dict:
    """Get one Jira issue by key (e.g. 'ABC-123') including its description and latest comments."""
    issue = request(
        "GET",
        f"{_base()}/rest/api/3/issue/{_issue_key(issue_key)}",
        auth=_auth(),
        params={"fields": "summary,status,assignee,priority,description,comment,labels,issuetype"},
    )
    f = issue.get("fields", {})
    out = _summary(issue)
    out["type"] = (f.get("issuetype") or {}).get("name")
    out["labels"] = f.get("labels", [])
    out["description"] = adf_to_text(f.get("description")).strip()[:4000]
    comments = (f.get("comment") or {}).get("comments", [])[-5:]
    out["recent_comments"] = [
        {"author": (c.get("author") or {}).get("displayName"), "text": adf_to_text(c.get("body")).strip()[:1000]}
        for c in comments
    ]
    return out


@tool("jira", writes=True)
def jira_add_comment(issue_key: str, comment: str) -> dict:
    """Add a comment to a Jira issue. Changes data in Jira."""
    issue_key = _issue_key(issue_key)
    data = request(
        "POST",
        f"{_base()}/rest/api/3/issue/{issue_key}/comment",
        auth=_auth(),
        json={"body": text_to_adf(comment)},
    )
    return {"ok": True, "comment_id": data.get("id"), "url": f"{_base()}/browse/{issue_key}"}
