"""Read-only GitHub REST client using only the standard library.

Safety rules (docs/github-action.md, "Security"):
- Only GET requests exist; there is no write method.
- Requests go to one origin (api.github.com, or GITHUB_API_URL for GitHub Enterprise Server) over HTTPS.
  Pagination links pointing anywhere else are refused, so the token is never sent to another host.
- Redirects are not followed (a redirect could carry the token elsewhere); they surface as errors.
- Rate limits are honoured with bounded waits; if the wait would be too long the call fails with a clear error.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from . import TOOL_NAME, __version__

DEFAULT_API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
_NEXT_LINK = re.compile(r'<([^>]+)>\s*;\s*rel="next"')


@dataclass
class Response:
    status: int
    headers: dict[str, str]  # lower-case names
    body: bytes


Transport = Callable[[str, dict[str, str], float], Response]


class GitHubError(Exception):
    def __init__(self, status: int, message: str, path: str = ""):
        self.status = status
        self.path = path
        super().__init__(f"GitHub API {status} for {path or 'request'}: {message}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # surface 3xx as HTTPError instead of re-sending the Authorization header elsewhere


_OPENER = urllib.request.build_opener(_NoRedirect)


def urllib_transport(url: str, headers: dict[str, str], timeout: float) -> Response:
    req = urllib.request.Request(url, headers=headers, method="GET")  # noqa: S310 - https enforced by GitHubClient
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read())
    except urllib.error.HTTPError as e:
        return Response(e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read() or b"")


class GitHubClient:
    def __init__(self, token: str | None, api_url: str = DEFAULT_API_URL, *, transport: Transport = urllib_transport,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time,
                 timeout: float = 30.0, max_wait: float = 60.0, retries: int = 3):
        parsed = urllib.parse.urlsplit(api_url.rstrip("/"))
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError(f"GitHub API URL must be https://host[/path], got {api_url!r}")
        self._origin = (parsed.scheme, parsed.netloc)
        self._base = api_url.rstrip("/")
        self._token = token or None
        self._transport = transport
        self._sleep = sleep
        self._clock = clock
        self._timeout = timeout
        self._max_wait = max_wait
        self._retries = retries
        self.requests = 0

    @property
    def host(self) -> str:
        return self._origin[1]

    def _headers(self) -> dict[str, str]:
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION,
             "User-Agent": f"{TOOL_NAME}/{__version__}"}
        if self._token:
            h["Authorization"] = f"Bearer {self._token}"
        return h

    def _url(self, path: str, params: dict[str, Any] | None) -> str:
        if path.startswith(("https://", "http://")):
            url = path
        else:
            url = f"{self._base}/{path.lstrip('/')}"
        if params:
            sep = "&" if "?" in url else "?"
            url += sep + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        p = urllib.parse.urlsplit(url)
        if (p.scheme, p.netloc) != self._origin:
            raise GitHubError(0, f"refusing to send the token to {p.scheme}://{p.netloc} (allowed: {self.host})", path)
        return url

    def _wait_seconds(self, resp: Response) -> float | None:
        """Seconds to wait before retrying a rate-limited response, or None if it is not rate limiting."""
        if resp.status not in (403, 429):
            return None
        retry_after = resp.headers.get("retry-after")
        if retry_after is not None:
            try:
                return max(0.0, float(retry_after))
            except ValueError:
                return 60.0
        if resp.headers.get("x-ratelimit-remaining") == "0":
            try:
                return max(0.0, float(resp.headers.get("x-ratelimit-reset", "0")) - self._clock()) + 1
            except ValueError:
                return 60.0
        if resp.status == 429:
            return 60.0
        return None

    def _request(self, url: str, path: str) -> Response:
        attempt = 0
        while True:
            attempt += 1
            self.requests += 1
            try:
                resp = self._transport(url, self._headers(), self._timeout)
            except OSError as e:  # network error / timeout
                if attempt > self._retries:
                    raise GitHubError(0, f"network error: {e}", path) from e
                self._sleep(min(2 ** attempt, self._max_wait))
                continue
            wait = self._wait_seconds(resp)
            if wait is not None:
                if wait > self._max_wait or attempt > self._retries:
                    when = _reset_time(resp.headers.get("x-ratelimit-reset")) or f"{wait:.0f}s"
                    raise GitHubError(resp.status, f"rate limited; retry after {when}", path)
                self._sleep(wait)
                continue
            if resp.status >= 500 and attempt <= self._retries:
                self._sleep(min(2 ** attempt, self._max_wait))
                continue
            if resp.status >= 300:
                raise GitHubError(resp.status, _error_message(resp), path)
            return resp

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        resp = self._request(self._url(path, params), path)
        return json.loads(resp.body or b"null")

    def paginate(self, path: str, params: dict[str, Any] | None = None, *, limit: int,
                 key: str | None = None) -> Iterator[dict[str, Any]]:
        """Yield up to `limit` items across pages. `key` names the list inside an object response
        (e.g. "workflow_runs")."""
        if limit <= 0:
            return
        url: str | None = self._url(path, {"per_page": min(100, limit), **(params or {})})
        seen = 0
        while url:
            resp = self._request(url, path)
            if resp.status == 204 or not resp.body:  # e.g. contributors of an empty repository
                return
            data = json.loads(resp.body)
            items = data.get(key, []) if key and isinstance(data, dict) else data
            if not isinstance(items, list):
                raise GitHubError(resp.status, f"expected a list, got {type(items).__name__}", path)
            for item in items:
                yield item
                seen += 1
                if seen >= limit:
                    return
            match = _NEXT_LINK.search(resp.headers.get("link", ""))
            url = self._url(match.group(1), None) if match else None


def _reset_time(reset: str | None) -> str | None:
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(reset))) if reset else None
    except (ValueError, OverflowError, OSError):
        return None


def _error_message(resp: Response) -> str:
    try:
        data = json.loads(resp.body)
        if isinstance(data, dict) and data.get("message"):
            return str(data["message"])[:300]
    except ValueError:
        pass
    return f"HTTP {resp.status}"
