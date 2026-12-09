#!/usr/bin/env python3
"""Opt-in live smoke test against real services. Costs a few API tokens; nothing runs without credentials.

  python scripts/live_smoke.py                 # every check whose credentials are set; others print SKIP

Checks:
  provider:<name>  one tiny prompt per configured AI provider (GEMINI_API_KEY, ANTHROPIC_API_KEY, OPENAI_API_KEY,
                   OPENAI_COMPAT_BASE_URL + OPENAI_COMPAT_MODEL), tools off
  gateway          SMOKE_GATEWAY_URL + SMOKE_API_KEY: /healthz, /v1/agents, /v1/chat on a deployed gateway
  mcp:<name>       MCP_SERVERS / MCP_SERVERS_FILE: connect and list tools

Exit code: 0 if nothing failed (skips are fine), 1 otherwise. Prints no secrets.
"""
from __future__ import annotations

import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROMPT = [("user", "Reply with exactly the word: pong")]
results: list[tuple[str, str, str]] = []


_URL = re.compile(r"[a-z][a-z0-9+.-]*://[^\s'\"]+", re.IGNORECASE)
_HOST = re.compile(r"host='[^']*'|\b(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?\b", re.IGNORECASE)


def describe(e: BaseException) -> str:
    """Error type and message with URLs and hostnames removed: secret endpoints must not reach CI logs."""
    return f"{type(e).__name__}: {_HOST.sub('<host>', _URL.sub('<url>', str(e)))[:200]}"


def record(name: str, status: str, detail: str = "") -> None:
    results.append((name, status, detail))
    print(f"{status:5} {name} {detail}".rstrip(), flush=True)


def check_providers() -> None:
    from esyncbridge_agents import ai, providers

    for name in providers.names():
        p = providers.get(name)
        if not p.is_configured():
            record(f"provider:{name}", "SKIP", "not configured")
            continue
        start = time.monotonic()
        try:
            reply = ai.ask(PROMPT, use_tools=False, provider=name) or ""
            ok = "pong" in reply.lower()
            record(f"provider:{name}", "PASS" if ok else "FAIL",
                   f"model={p.default_model()} {time.monotonic() - start:.1f}s reply={reply[:60]!r}")
        except Exception as e:  # noqa: BLE001 - report every failure
            record(f"provider:{name}", "FAIL", describe(e))


def check_gateway() -> None:
    url, key = os.environ.get("SMOKE_GATEWAY_URL"), os.environ.get("SMOKE_API_KEY")
    if not url or not key:
        record("gateway", "SKIP", "SMOKE_GATEWAY_URL / SMOKE_API_KEY not set")
        return
    import requests

    h = {"Authorization": f"Bearer {key}"}
    try:
        health = requests.get(f"{url.rstrip('/')}/healthz", timeout=30)
        agents = requests.get(f"{url.rstrip('/')}/v1/agents", headers=h, timeout=30)
        chat = requests.post(f"{url.rstrip('/')}/v1/chat", headers=h, timeout=120,
                             json={"messages": [{"role": "user", "content": PROMPT[0][1]}], "use_tools": False})
        ok = health.ok and agents.ok and chat.ok
        record("gateway", "PASS" if ok else "FAIL",
               f"healthz={health.status_code} agents={agents.status_code} chat={chat.status_code}")
    except Exception as e:  # noqa: BLE001
        record("gateway", "FAIL", describe(e))


def check_mcp() -> None:
    if not (os.environ.get("MCP_SERVERS") or os.environ.get("MCP_SERVERS_FILE")):
        record("mcp", "SKIP", "MCP_SERVERS not set")
        return
    from esyncbridge_agents import mcp_client

    try:
        mcp_client.load(force=True)
        for server in mcp_client.status():
            n = len(server.get("tools") or [])
            record(f"mcp:{server['name']}", "PASS" if n else "FAIL", f"tools={n}")
    except Exception as e:  # noqa: BLE001
        record("mcp", "FAIL", describe(e))


def main() -> int:
    check_providers()
    check_gateway()
    check_mcp()
    failed = [r for r in results if r[1] == "FAIL"]
    print(f"\n{sum(r[1] == 'PASS' for r in results)} passed, {len(failed)} failed, "
          f"{sum(r[1] == 'SKIP' for r in results)} skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
