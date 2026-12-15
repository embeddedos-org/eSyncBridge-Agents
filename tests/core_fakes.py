"""A fake GitHub REST API for esyncbridge_core tests (no network)."""
from __future__ import annotations

import json
import urllib.parse
from typing import Any

from esyncbridge_core.github import GitHubClient, Response

API = "https://api.github.com"


class FakeGitHub:
    """Routes GET requests by path. A route maps to a list (paged by per_page, with Link headers), a dict (JSON
    object), a Response, or a callable(query) -> Response."""

    def __init__(self, routes: dict[str, Any] | None = None):
        self.routes: dict[str, Any] = dict(routes or {})
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: dict[str, str], timeout: float) -> Response:
        self.calls.append((url, headers))
        parts = urllib.parse.urlsplit(url)
        path = parts.path.removeprefix("/")
        query = dict(urllib.parse.parse_qsl(parts.query))
        route = self.routes.get(path)
        if route is None:  # GitHub owner/repo names are case-insensitive
            route = {k.lower(): v for k, v in self.routes.items()}.get(path.lower())
        if route is None:
            return Response(404, {}, json.dumps({"message": "Not Found"}).encode())
        if callable(route):
            return route(query)
        if isinstance(route, Response):
            return route
        if isinstance(route, dict) and "__list__" not in route:
            return Response(200, {}, json.dumps(route).encode())
        items = route["__list__"] if isinstance(route, dict) else route
        key = route.get("__key__") if isinstance(route, dict) else None
        per_page = int(query.get("per_page", 30))
        page = int(query.get("page", 1))
        chunk = items[(page - 1) * per_page: page * per_page]
        headers_out = {}
        if page * per_page < len(items):
            nxt = dict(query, page=str(page + 1))
            headers_out["link"] = f'<{API}/{path}?{urllib.parse.urlencode(nxt)}>; rel="next"'
        body = {key: chunk, "total_count": len(items)} if key else chunk
        return Response(200, headers_out, json.dumps(body).encode())

    def paths(self) -> list[str]:
        return [urllib.parse.urlsplit(u).path for u, _ in self.calls]


def client(fake: FakeGitHub, token: str | None = "t0ken", **kw: Any) -> GitHubClient:
    kw.setdefault("sleep", lambda s: None)
    return GitHubClient(token, API, transport=fake, **kw)


def user(login: str, uid: int, kind: str = "User") -> dict[str, Any]:
    return {"login": login, "id": uid, "type": kind}


def issue(number: int, *, state: str = "open", labels: tuple[str, ...] = (), updated: str = "2026-12-01T00:00:00Z",
          author: dict | None = None, assoc: str = "MEMBER", pr: bool = False, **extra: Any) -> dict[str, Any]:
    it = {"id": 1000 + number, "number": number, "title": f"Issue {number}", "state": state,
          "labels": [{"name": lbl} for lbl in labels], "assignees": [], "user": author or user("ada", 1),
          "author_association": assoc, "comments": 0, "created_at": "2026-11-01T00:00:00Z", "updated_at": updated,
          "closed_at": None, "html_url": f"https://github.com/o/r/issues/{number}", **extra}
    if pr:
        it["pull_request"] = {"url": "x"}
    return it


def repo_routes(full: str = "o/r", rid: int = 42, **lists: Any) -> dict[str, Any]:
    base = f"repos/{full}"
    routes: dict[str, Any] = {
        base: {"full_name": full, "id": rid, "private": False, "visibility": "public", "default_branch": "main",
               "archived": False, "fork": False, "description": "d", "topics": ["x"],
               "html_url": f"https://github.com/{full}", "pushed_at": "2026-12-01T00:00:00Z"},
        f"{base}/issues": lists.get("issues", []),
        f"{base}/pulls": lists.get("pulls", []),
        f"{base}/contributors": lists.get("contributors", []),
        f"{base}/actions/runs": {"__list__": lists.get("runs", []), "__key__": "workflow_runs"},
        f"{base}/releases": lists.get("releases", []),
        f"{base}/tags": lists.get("tags", []),
    }
    return routes
