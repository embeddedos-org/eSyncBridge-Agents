"""Per-caller token-bucket rate limits on the gateway."""
import json
import os
import threading

import pytest
from fastapi.testclient import TestClient

from esyncbridge_agents import metrics, tools
from esyncbridge_agents.gateway.middleware import route_class, route_template
from esyncbridge_agents.ratelimit import AI, DEFAULT, WEBHOOK, RateLimiter, RateLimits, retry_after

API_KEY = "test-key-123"
OTHER = "other-key"
SCOPED = "scoped-hr-key"
AUTH = {"Authorization": f"Bearer {API_KEY}"}
CHAT = {"messages": [{"role": "user", "content": "hi"}]}


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for var in list(os.environ):
        if var.startswith(("METRICS_", "RATE_LIMIT_")):
            monkeypatch.delenv(var)
    metrics.REGISTRY.clear()
    yield
    metrics.REGISTRY.clear()


@pytest.fixture
def gw(monkeypatch):
    def make(**env):
        monkeypatch.setenv("AGENT_API_KEYS", f"{OTHER},{API_KEY}")
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        from esyncbridge_agents.gateway.app import create_app

        return TestClient(create_app())
    return make


# ---- token bucket -----------------------------------------------------------------------------------------------

def test_burst_then_refused_with_wait():
    clock = Clock()
    lim = RateLimiter(per_minute=60, burst=3, clock=clock)
    assert [lim.acquire("a") for _ in range(3)] == [0.0, 0.0, 0.0]
    assert lim.acquire("a") == pytest.approx(1.0)  # 60/min = one token per second
    clock.now += 0.25
    assert lim.acquire("a") == pytest.approx(0.75)


def test_refill_with_injected_clock():
    clock = Clock()
    lim = RateLimiter(per_minute=6, burst=2, clock=clock)  # one token every 10 s
    assert lim.acquire("a") == 0 and lim.acquire("a") == 0
    assert lim.acquire("a") == pytest.approx(10)
    clock.now += 10
    assert lim.acquire("a") == 0
    assert lim.acquire("a") == pytest.approx(10)
    clock.now += 3600  # refill never exceeds the burst
    assert [lim.acquire("a") for _ in range(3)][:2] == [0, 0]
    assert lim.acquire("a") > 0


def test_clock_going_backwards_does_not_add_tokens():
    clock = Clock()
    lim = RateLimiter(per_minute=60, burst=1, clock=clock)
    assert lim.acquire("a") == 0
    clock.now -= 100
    assert lim.acquire("a") > 0


def test_identities_are_isolated():
    lim = RateLimiter(per_minute=1, burst=1, clock=Clock())
    assert lim.acquire("key:a") == 0
    assert lim.acquire("key:a") > 0
    assert lim.acquire("key:b") == 0
    assert lim.acquire("ip:1.2.3.4") == 0


def test_full_buckets_are_evicted():
    clock = Clock()
    lim = RateLimiter(per_minute=60, burst=5, clock=clock)
    for i in range(100):
        lim.acquire(f"c{i}")
    assert len(lim) == 100
    clock.now += 1.0  # each bucket had 4 tokens; one second later they are full again
    lim.acquire("fresh")
    assert len(lim) == 1


def test_eviction_keeps_buckets_that_still_matter():
    clock = Clock()
    lim = RateLimiter(per_minute=60, burst=2, clock=clock)
    lim.acquire("old")  # 1 token left, full again after 1 s
    clock.now += 0.5
    lim.acquire("busy")
    lim.acquire("busy")  # 0 tokens, full after 2 s
    clock.now += 0.6  # "old" is full now, "busy" is not
    lim.acquire("new")
    assert len(lim) == 2
    assert lim.acquire("busy") > 0  # its state survived


def test_max_buckets_caps_memory():
    lim = RateLimiter(per_minute=1, burst=1, max_buckets=10, clock=Clock())
    for i in range(1000):
        lim.acquire(f"c{i}")
    assert len(lim) == 10
    assert lim.acquire("c999") > 0  # most recent callers keep their state
    assert lim.acquire("c0") == 0  # the oldest was dropped and starts full


def test_thread_safe_never_over_grants():
    lim = RateLimiter(per_minute=1, burst=50, clock=Clock())
    granted = []

    def work():
        for _ in range(100):
            if lim.acquire("shared") == 0:
                granted.append(1)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(granted) == 50


@pytest.mark.parametrize("args", [(0, 1), (-5, 1), (60, 0), (60, 1, 0)])
def test_invalid_limiter_settings(args):
    with pytest.raises(ValueError):
        RateLimiter(*args)


def test_retry_after_rounds_up():
    assert retry_after(0.01) == 1 and retry_after(1.0) == 1 and retry_after(1.2) == 2 and retry_after(59.9) == 60


# ---- configuration ----------------------------------------------------------------------------------------------

def test_defaults_from_env():
    limits = RateLimits.from_env()
    ai, default, hook = (limits.limiters[k] for k in (AI, DEFAULT, WEBHOOK))
    assert ai is not None and ai.rate == 1.0 and ai.burst == 10
    assert default is not None and default.rate == 10.0 and default.burst == 100
    assert hook is not None and hook.rate == 20.0 and hook.burst == 200 and hook.max_buckets == 10_000


def test_env_overrides_zero_disables_and_bad_values_fall_back(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "120")
    monkeypatch.setenv("RATE_LIMIT_BURST", "3")
    monkeypatch.setenv("RATE_LIMIT_DEFAULT_PER_MINUTE", "0")
    monkeypatch.setenv("RATE_LIMIT_WEBHOOK_PER_MINUTE", "lots")
    monkeypatch.setenv("RATE_LIMIT_WEBHOOK_BURST", "-4")
    monkeypatch.setenv("RATE_LIMIT_MAX_BUCKETS", "nan")
    limits = RateLimits.from_env()
    ai, hook = limits.limiters[AI], limits.limiters[WEBHOOK]
    assert ai is not None and ai.rate == 2.0 and ai.burst == 3
    assert limits.limiters[DEFAULT] is None and limits.check(DEFAULT, "x") == 0
    assert hook is not None and hook.rate == 20.0 and hook.burst == 200 and hook.max_buckets == 10_000


def test_disabled(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "1")
    limits = RateLimits.from_env()
    assert limits.limiters == {} and all(limits.check(AI, "x") == 0 for _ in range(100))


# ---- routing ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("method,path,expected", [
    ("POST", "/v1/chat", AI),
    ("POST", "/v1/tools/jira_search", AI),
    ("POST", "/v1/nodes/build-box/tasks", AI),
    ("GET", "/v1/chat", DEFAULT),
    ("POST", "/v1/chat/", DEFAULT),  # the router only redirects this
    ("POST", "/v1/tools/a/b", DEFAULT),  # no route matches either
    ("GET", "/v1/tools", DEFAULT),
    ("GET", "/v1/node/poll", DEFAULT),
    ("POST", "/mcp", DEFAULT),
    ("GET", "/nothing", DEFAULT),
    ("POST", "/webhooks/jira", WEBHOOK),
    ("POST", "/sync/webhooks/slack", WEBHOOK),
    ("GET", "/healthz", None),
    ("GET", "/metrics", DEFAULT),  # limited, so a weak METRICS_TOKEN can't be brute-forced at full speed
    ("POST", "/healthz", DEFAULT),  # only GET/HEAD are exempt
    ("GET", "/sync/healthz", None),
])
def test_route_classes(method, path, expected):
    assert route_class(method, path) == expected


def test_route_template_matches_router(gw, monkeypatch):
    monkeypatch.setenv("NODES_ENABLED", "true")
    with gw() as c:
        routes = c.app.routes

        def tpl(method, path):
            return route_template(routes, {"type": "http", "method": method, "path": path, "root_path": "",
                                           "headers": []})

        assert tpl("POST", "/v1/nodes/box/tasks") == "/v1/nodes/{name}/tasks"
        assert tpl("GET", "/v1/nodes/tasks/abc") == "/v1/nodes/tasks/{task_id}"
        assert tpl("POST", "/v1/tools/x") == "/v1/tools/{name}"
        assert tpl("POST", "/mcp") == "/mcp"
        assert tpl("POST", "/webhooks/jira") == "/webhooks/jira"
        assert tpl("POST", "/v1/node/tasks/t1/result") == "/v1/node/tasks/{task_id}/result"
        assert tpl("GET", "/nothing") == "unmatched"


# ---- gateway ----------------------------------------------------------------------------------------------------

def test_chat_limited_with_retry_after(gw, fake_ai):
    with gw(RATE_LIMIT_PER_MINUTE="1", RATE_LIMIT_BURST="2", METRICS_ENABLED="true") as c:
        assert c.post("/v1/chat", headers=AUTH, json=CHAT).status_code == 200
        assert c.post("/v1/chat", headers=AUTH, json=CHAT).status_code == 200
        r = c.post("/v1/chat", headers=AUTH, json=CHAT)
        assert r.status_code == 429
        assert r.headers["retry-after"] == "60"
        assert r.json() == {"detail": "Rate limit exceeded. Retry in 60 seconds."}
        assert API_KEY not in r.text and "key:" not in r.text
        assert len(fake_ai) == 2  # the refused call never reached the model
        text = c.get("/metrics").text
        assert 'rate_limited_total{route="/v1/chat"} 1' in text
        assert 'http_requests_total{method="POST",route="/v1/chat",status="429"} 1' in text
        assert API_KEY not in text


def test_bucket_refills_through_the_gateway(gw, fake_ai):
    with gw(RATE_LIMIT_PER_MINUTE="2", RATE_LIMIT_BURST="1") as c:
        clock = Clock()
        limiter = c.app.state.rate_limits.limiters[AI]
        limiter.clock = clock
        assert c.post("/v1/chat", headers=AUTH, json=CHAT).status_code == 200
        r = c.post("/v1/chat", headers=AUTH, json=CHAT)
        assert r.status_code == 429 and r.headers["retry-after"] == "30"
        clock.now += 29
        assert c.post("/v1/chat", headers=AUTH, json=CHAT).headers["retry-after"] == "1"
        clock.now += 1
        assert c.post("/v1/chat", headers=AUTH, json=CHAT).status_code == 200


def test_keys_have_separate_buckets_and_ai_routes_share_one(gw, fake_ai):
    tools.register_connector("rltest", "t", ())
    tools.register_tool(tools.Tool("rl_echo", lambda: "ok", "rltest", False, "echo"))
    try:
        with gw(RATE_LIMIT_PER_MINUTE="1", RATE_LIMIT_BURST="2") as c:
            assert c.post("/v1/chat", headers=AUTH, json=CHAT).status_code == 200
            assert c.post("/v1/tools/rl_echo", headers=AUTH).json() == {"result": "ok"}
            assert c.post("/v1/tools/rl_echo", headers=AUTH).status_code == 429  # same budget for all AI routes
            other = {"X-API-Key": OTHER}
            assert c.post("/v1/tools/rl_echo", headers=other).status_code == 200
            assert c.post("/v1/chat", headers=other, json=CHAT).status_code == 200
            assert c.post("/v1/chat", headers=other, json=CHAT).status_code == 429
            assert c.get("/v1/tools", headers=AUTH).status_code == 200  # cheap routes use their own budget
    finally:
        tools.unregister_connector("rltest")


def test_scoped_keys_limited_separately(gw, fake_ai, monkeypatch):
    monkeypatch.setenv("AGENT_SCOPED_KEYS", json.dumps({SCOPED: {"agents": ["hr"]}, "scoped-2": {"agents": ["hr"]}}))
    monkeypatch.setenv("AGENTS_JSON", json.dumps([{"name": "hr", "tools": []}]))
    body = {**CHAT, "agent": "hr"}
    with gw(RATE_LIMIT_PER_MINUTE="1", RATE_LIMIT_BURST="1") as c:
        scoped = {"Authorization": f"Bearer {SCOPED}"}
        assert c.post("/v1/chat", headers=scoped, json=body).status_code == 200
        assert c.post("/v1/chat", headers=scoped, json=body).status_code == 429
        assert c.post("/v1/chat", headers={"X-API-Key": "scoped-2"}, json=body).status_code == 200
        assert c.post("/v1/chat", headers=AUTH, json=body).status_code == 200


def test_invalid_keys_are_limited_by_ip_not_by_key(gw, fake_ai):
    with gw(RATE_LIMIT_PER_MINUTE="1", RATE_LIMIT_BURST="1") as c:
        assert c.post("/v1/chat", headers={"Authorization": "Bearer guess-1"}, json=CHAT).status_code == 401
        # rotating made-up keys does not buy a fresh bucket
        assert c.post("/v1/chat", headers={"Authorization": "Bearer guess-2"}, json=CHAT).status_code == 429
        assert c.post("/v1/chat", json=CHAT).status_code == 429
        assert c.post("/v1/chat", headers=AUTH, json=CHAT).status_code == 200  # a valid key is unaffected


def test_health_exempt_but_metrics_and_other_methods_limited(gw):
    with gw(RATE_LIMIT_DEFAULT_PER_MINUTE="1", RATE_LIMIT_DEFAULT_BURST="1", METRICS_ENABLED="true",
            METRICS_TOKEN="m") as c:
        assert all(c.get("/healthz").status_code == 200 for _ in range(20))
        assert c.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert c.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 429  # no brute force
        assert c.post("/healthz").status_code == 429  # POST /healthz is no unlimited key-validity oracle


def test_webhooks_limited_per_ip_with_own_budget(gw, monkeypatch):
    monkeypatch.setenv("JIRA_WEBHOOK_SECRET", "s")
    with gw(RATE_LIMIT_WEBHOOK_PER_MINUTE="1", RATE_LIMIT_WEBHOOK_BURST="2", RATE_LIMIT_PER_MINUTE="1",
            RATE_LIMIT_BURST="1") as c:
        assert c.post("/webhooks/jira", headers={"X-Webhook-Secret": "bad"}, json={}).status_code != 429
        # a valid gateway key does not move a webhook out of the per-IP bucket
        assert c.post("/webhooks/jira", headers={**AUTH, "X-Webhook-Secret": "bad"}, json={}).status_code != 429
        r = c.post("/webhooks/jira", headers={"X-Webhook-Secret": "bad"}, json={})
        assert r.status_code == 429 and r.headers["retry-after"] == "60"
        # each endpoint has its own bucket: junk sent to Jira's webhook cannot starve Salesforce's
        assert c.post("/webhooks/salesforce", json={}).status_code != 429
        assert c.post("/v1/tools/none", headers=AUTH).status_code == 404  # AI budget untouched by webhooks


def test_rate_limit_disabled_on_gateway(gw, fake_ai):
    with gw(RATE_LIMIT_ENABLED="false", RATE_LIMIT_PER_MINUTE="1", RATE_LIMIT_BURST="1") as c:
        assert all(c.post("/v1/chat", headers=AUTH, json=CHAT).status_code == 200 for _ in range(15))


def test_client_ip_comes_from_scope_not_forwarded_header(gw):
    with gw(RATE_LIMIT_DEFAULT_PER_MINUTE="1", RATE_LIMIT_DEFAULT_BURST="1") as c:
        assert c.get("/nothing", headers={"X-Forwarded-For": "1.1.1.1"}).status_code != 429
        assert c.get("/nothing", headers={"X-Forwarded-For": "2.2.2.2"}).status_code == 429


def test_unhandled_error_still_recorded(gw, monkeypatch):
    from esyncbridge_agents import mcp_client

    def boom():
        raise RuntimeError("x")

    monkeypatch.setattr(mcp_client, "status", boom)
    with gw(METRICS_ENABLED="true") as c:
        c2 = TestClient(c.app, raise_server_exceptions=False)
        assert c2.get("/v1/mcp-servers", headers=AUTH).status_code == 500
        assert 'http_requests_total{method="GET",route="/v1/mcp-servers",status="500"} 1' in c.get("/metrics").text


def test_duplicate_auth_headers_are_refused(gw, fake_ai):
    """The limiter and FastAPI's Header() must never see different keys (last vs first value)."""
    with gw(RATE_LIMIT_PER_MINUTE="1", RATE_LIMIT_BURST="1") as c:
        dup = [("X-API-Key", API_KEY), ("X-API-Key", "junk")]
        r = c.post("/v1/chat", headers=dup, json=CHAT)
        assert r.status_code == 400 and "single" in r.json()["detail"]
        both = [("Authorization", f"Bearer {API_KEY}"), ("Authorization", "Bearer junk")]
        assert c.post("/v1/chat", headers=both, json=CHAT).status_code == 400
        assert fake_ai == []
        assert c.post("/v1/chat", headers=AUTH, json=CHAT).status_code == 200
        assert c.post("/v1/chat", headers=AUTH, json=CHAT).status_code == 429


def _rpc(method, rid=1, **params):
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}


@pytest.mark.parametrize("body,klass", [
    (_rpc("tools/call", name="ask_agent", arguments={}), AI),
    ([_rpc("tools/list"), _rpc("tools/call", 2, name="x")], AI),  # batch containing a call
    (_rpc("initialize"), DEFAULT),
    (_rpc("tools/list"), DEFAULT),
])
def test_mcp_tool_calls_use_the_ai_budget(body, klass):
    from esyncbridge_agents.gateway.middleware import calls_a_tool

    assert calls_a_tool(json.dumps(body).encode()) is (klass == AI)
    assert calls_a_tool(b"not json") is True  # unparseable counts as a call (conservative)


def test_mcp_tool_calls_are_limited_like_v1_tools(gw):
    with gw(RATE_LIMIT_PER_MINUTE="1", RATE_LIMIT_BURST="1") as c:
        hdrs = {**AUTH, "Accept": "application/json, text/event-stream"}
        listing = [c.post("/mcp", headers=hdrs, json=_rpc("tools/list")).status_code for _ in range(3)]
        assert 429 not in listing  # protocol chatter stays on the default budget
        first = c.post("/mcp", headers=hdrs, json=_rpc("tools/call", name="nope", arguments={}))
        assert first.status_code != 429
        second = c.post("/mcp", headers=hdrs, json=_rpc("tools/call", name="nope", arguments={}))
        assert second.status_code == 429 and second.headers["retry-after"]
        assert c.post("/v1/tools/none", headers=AUTH).status_code == 429  # one AI budget across /mcp and /v1


def test_mcp_body_is_replayed_intact_to_the_app(gw):
    """Buffering the body for classification must not change what the MCP server receives."""
    with gw() as c:
        hdrs = {**AUTH, "Accept": "application/json, text/event-stream"}
        r = c.post("/mcp", headers=hdrs, json=_rpc("initialize", protocolVersion="2025-06-18", capabilities={},
                                                   clientInfo={"name": "t", "version": "1"}))
        assert r.status_code == 200 and "protocolVersion" in r.text


def test_render_proxy_setting_ignores_a_forged_left_most_forwarded_for():
    """render.yaml trusts only private proxy ranges, so a client-supplied X-Forwarded-For entry can't pick the IP."""
    import asyncio
    import pathlib
    import re as _re

    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    start = pathlib.Path(__file__).resolve().parents[1].joinpath("render.yaml").read_text()
    trusted = _re.search(r"--forwarded-allow-ips '([^']+)'", start).group(1)
    assert trusted != "*"
    seen = {}

    async def app(scope, receive, send):
        seen["client"] = scope["client"][0]

    async def run(xff):
        scope = {"type": "http", "client": ("10.1.2.3", 1234), "scheme": "http",
                 "headers": [(b"x-forwarded-for", xff.encode())]}
        await ProxyHeadersMiddleware(app, trusted_hosts=trusted)(scope, None, None)
        return seen["client"]

    assert asyncio.run(run("203.0.113.9")) == "203.0.113.9"
    assert asyncio.run(run("185.166.143.1, 203.0.113.9")) == "203.0.113.9"  # forged left entry ignored
