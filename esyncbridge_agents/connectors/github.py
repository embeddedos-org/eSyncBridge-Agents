"""GitHub connector. Auth: a fine-grained personal access token or GitHub App token.

Access is limited to repositories in GITHUB_ORG (required; there is no default).
"""
from __future__ import annotations

import re

from .. import config
from ..tools import register_connector, tool
from .http import ConnectorError, request

register_connector(
    "github",
    "GitHub: list and read issues and pull requests in the configured organization, create issues.",
    ("GITHUB_TOKEN", "GITHUB_ORG"),
)

API = "https://api.github.com"
_REPO = re.compile(r"^[A-Za-z0-9_.-]+$")


def _org() -> str:
    return config.env("GITHUB_ORG") or ""


def _repo_path(repo: str) -> str:
    repo = repo.split("/")[-1]
    if not _REPO.match(repo):
        raise ConnectorError("Invalid repository name")
    return f"{API}/repos/{_org()}/{repo}"


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {config.env('GITHUB_TOKEN')}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


@tool("github")
def github_list_repos(limit: int = 30) -> list[dict]:
    """List repositories in the configured GitHub organization, most recently updated first."""
    data = request(
        "GET", f"{API}/orgs/{_org()}/repos", headers=_headers(),
        params={"sort": "updated", "per_page": min(limit, 100)},
    )
    return [
        {"name": r["name"], "description": r.get("description"), "private": r["private"], "url": r["html_url"]}
        for r in data
    ]


@tool("github")
def github_list_issues(repo: str, state: str = "open", limit: int = 20) -> list[dict]:
    """List issues (not pull requests) in a repository of the configured organization. state is 'open', 'closed' or 'all'."""
    data = request(
        "GET", f"{_repo_path(repo)}/issues", headers=_headers(),
        params={"state": state, "per_page": min(limit, 100)},
    )
    return [
        {
            "number": i["number"],
            "title": i["title"],
            "state": i["state"],
            "labels": [lbl["name"] for lbl in i.get("labels", [])],
            "assignee": (i.get("assignee") or {}).get("login"),
            "url": i["html_url"],
        }
        for i in data
        if "pull_request" not in i
    ]


@tool("github")
def github_list_pull_requests(repo: str, state: str = "open", limit: int = 20) -> list[dict]:
    """List pull requests in a repository of the configured organization. state is 'open', 'closed' or 'all'."""
    data = request(
        "GET", f"{_repo_path(repo)}/pulls", headers=_headers(),
        params={"state": state, "per_page": min(limit, 100)},
    )
    return [
        {"number": p["number"], "title": p["title"], "author": p["user"]["login"], "draft": p.get("draft"),
         "url": p["html_url"]}
        for p in data
    ]


@tool("github", writes=True)
def github_create_issue(repo: str, title: str, body: str = "") -> dict:
    """Create an issue in a repository of the configured organization. Changes data in GitHub."""
    data = request("POST", f"{_repo_path(repo)}/issues", headers=_headers(), json={"title": title, "body": body})
    return {"ok": True, "number": data["number"], "url": data["html_url"]}
