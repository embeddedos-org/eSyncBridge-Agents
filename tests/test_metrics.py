"""Prometheus metrics: the hand-rolled registry and GET /metrics on the gateway."""
import math
import os
import re

import pytest
from fastapi.testclient import TestClient

from esyncbridge_agents import metrics
from esyncbridge_agents.metrics import Registry

API_KEY = "test-key-123"
AUTH = {"Authorization": f"Bearer {API_KEY}"}

SAMPLE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})? (\S+)$')
LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"(,|$)')


def parse(text: str) -> dict[tuple[str, frozenset], float]:
    """Strict-enough parser for text format 0.0.4: every sample must follow a TYPE line for its metric family."""
    assert text.endswith("\n")
    samples: dict[tuple[str, frozenset], float] = {}
    types: dict[str, str] = {}
    helped: set[str] = set()
    for line in text.splitlines():
        if line.startswith("# HELP "):
            helped.add(line.split(" ")[2])
            continue
        if line.startswith("# TYPE "):
            _, _, name, kind = line.split(" ")
            assert kind in ("counter", "gauge", "histogram") and name in helped and name not in types
            types[name] = kind
            continue
        m = SAMPLE.match(line)
        assert m, f"bad sample line: {line!r}"
        name, raw_labels, value = m.groups()
        family = re.sub(r"_(bucket|sum|count)$", "", name) if name not in types else name
        assert family in types, f"sample {name} has no TYPE"
        labels = {}
        if raw_labels:
            pos = 0
            while pos < len(raw_labels):
                lm = LABEL.match(raw_labels, pos)
                assert lm, f"bad labels: {raw_labels!r}"
                labels[lm.group(1)] = lm.group(2).replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")
                pos = lm.end()
        key = (name, frozenset(labels.items()))
        assert key not in samples, f"duplicate series {key}"
        samples[key] = float(value)
    return samples


def series(samples, name, **labels):
    return {k: v for k, v in samples.items() if k[0] == name and set(labels.items()) <= k[1]}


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
        monkeypatch.setenv("AGENT_API_KEYS", f"other-key,{API_KEY}")
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        from esyncbridge_agents.gateway.app import create_app

        return TestClient(create_app())
    return make


# ---- registry ---------------------------------------------------------------------------------------------------

def test_counter_gauge_histogram_render_and_parse():
    r = Registry()
    r.inc("jobs_total", "Jobs.", kind="a")
    r.inc("jobs_total", "Jobs.", 2, kind="a")
    r.inc("jobs_total", "Jobs.", kind="b")
    r.set_gauge("temp", "Temperature.", 21.5)
    for v in (0.003, 0.2, 0.2, 100.0):
        r.observe("lat_seconds", "Latency.", v, path="/x")
    s = parse(r.render())
    assert s[("jobs_total", frozenset({("kind", "a")}))] == 3
    assert s[("jobs_total", frozenset({("kind", "b")}))] == 1
    assert s[("temp", frozenset())] == 21.5
    b = {dict(k[1])["le"]: v for k, v in series(s, "lat_seconds_bucket").items()}
    assert b["0.005"] == 1 and b["0.1"] == 1 and b["0.25"] == 3 and b["60"] == 3 and b["+Inf"] == 4
    values = [b[le] for le in sorted(b, key=lambda x: math.inf if x == "+Inf" else float(x))]
    assert values == sorted(values)  # cumulative
    assert s[("lat_seconds_count", frozenset({("path", "/x")}))] == 4
    assert s[("lat_seconds_sum", frozenset({("path", "/x")}))] == pytest.approx(100.403)


def test_text_format_details():
    r = Registry()
    r.inc("odd_total", "Help with \\ and\nnewline.", v='quote " back \\ nl \n')
    text = r.render()
    assert "# HELP odd_total Help with \\\\ and\\nnewline.\n# TYPE odd_total counter\n" in text
    assert 'odd_total{v="quote \\" back \\\\ nl \\n"} 1\n' in text
    assert parse(text)[("odd_total", frozenset({("v", 'quote " back \\ nl \n')}))] == 1
    assert Registry().render() == ""
    r.observe("h", "h", 1, buckets=[1, 0.5, math.inf])  # sorted; infinite bound dropped (+Inf is implicit)
    assert 'h_bucket{le="0.5"} 0' in r.render() and 'h_bucket{le="1"} 1' in r.render()
    r.observe("h", "h", float("nan"))  # ignored
    assert "h_count 1" in r.render()


def test_custom_buckets_fixed_by_first_call():
    r = Registry()
    r.observe("d_seconds", "d", 0.4, buckets=(0.5, 1))
    r.observe("d_seconds", "d", 0.7, buckets=(9, 99))
    s = parse(r.render())
    assert {dict(k[1])["le"] for k in series(s, "d_seconds_bucket")} == {"0.5", "1", "+Inf"}


@pytest.mark.parametrize("call", [
    lambda r: r.inc("bad-name", "x"),
    lambda r: r.inc("__reserved", "x"),
    lambda r: r.inc("ok_total", "x", **{"bad-label": "v"}),
    lambda r: r.inc("ok_total", "x", __x="v"),
    lambda r: r.observe("h", "x", 1, le="1"),
    lambda r: r.inc("ok_total", "x", -1),
])
def test_invalid_use_raises(call):
    with pytest.raises(ValueError):
        call(Registry())


def test_label_names_and_type_are_fixed():
    r = Registry()
    r.inc("a_total", "x", route="/")
    with pytest.raises(ValueError):
        r.inc("a_total", "x", other="/")
    with pytest.raises(ValueError):
        r.set_gauge("a_total", "x", 1, route="/")
    r.inc("a_total", "x", route="/")  # still fine
    assert "a_total{route=\"/\"} 2" in r.render()


def test_series_cap_drops_and_counts():
    r = Registry(max_series=3)
    for i in range(10):
        r.inc("hits_total", "x", user=f"u{i}")
    r.inc("hits_total", "x", user="u0")  # existing series still counts
    s = parse(r.render())
    assert len(series(s, "hits_total")) == 3
    assert s[("hits_total", frozenset({("user", "u0")}))] == 2
    assert s[("metrics_series_dropped_total", frozenset({("metric", "hits_total")}))] == 7
    for i in range(5):
        r.observe("h_seconds", "x", 1, user=f"u{i}")
    assert len(series(parse(r.render()), "h_seconds_count")) == 3


def test_long_label_values_truncated():
    r = Registry()
    r.inc("t_total", "x", v="a" * 1000)
    (key,) = series(parse(r.render()), "t_total")
    assert dict(key[1])["v"] == "a" * metrics.MAX_LABEL_VALUE


def test_module_api_uses_default_registry():
    metrics.inc("deliveries_total", "Deliveries.", platform="slack", outcome="ok")
    metrics.observe("delivery_seconds", "Delivery time.", 0.1, platform="slack")
    metrics.set_gauge("queue_depth", "Queue.", 4)
    s = parse(metrics.render())
    assert s[("deliveries_total", frozenset({("platform", "slack"), ("outcome", "ok")}))] == 1
    assert s[("queue_depth", frozenset())] == 4
    assert s[("delivery_seconds_count", frozenset({("platform", "slack")}))] == 1


def test_registry_is_thread_safe():
    import threading

    r = Registry()

    def work():
        for _ in range(1000):
            r.inc("n_total", "x", t="a")
            r.observe("o", "x", 0.01)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    s = parse(r.render())
    assert s[("n_total", frozenset({("t", "a")}))] == 8000 and s[("o_count", frozenset())] == 8000


# ---- GET /metrics -----------------------------------------------------------------------------------------------

def test_metrics_disabled_by_default_is_404(gw):
    with gw() as c:
        r = c.get("/metrics")
        assert r.status_code == 404
        assert c.get("/metrics", headers=AUTH).status_code == 404  # not the MCP mount's 401 either


def test_metrics_enabled_exposition(gw, fake_ai):
    with gw(METRICS_ENABLED="true") as c:
        c.get("/healthz")
        c.post("/v1/chat", headers=AUTH, json={"messages": [{"role": "user", "content": "hi"}]})
        r = c.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    s = parse(r.text)
    assert s[("http_requests_total", frozenset({("method", "GET"), ("route", "/healthz"), ("status", "200")}))] == 1
    assert s[("http_requests_total", frozenset({("method", "POST"), ("route", "/v1/chat"), ("status", "200")}))] == 1
    assert series(s, "http_request_duration_seconds_count", route="/v1/chat")
    assert s[("ai_requests_total", frozenset({("provider", "gemini"), ("outcome", "ok")}))] == 1
    assert 0 < s[("process_start_time_seconds", frozenset())] <= __import__("time").time()
    (build,) = series(s, "esyncbridge_build_info")
    from esyncbridge_agents import __version__

    assert dict(build[1])["version"] == __version__ and s[build] == 1
    assert API_KEY not in r.text


def test_ai_errors_counted(gw, monkeypatch):
    from esyncbridge_agents import ai

    def boom(*a, **k):
        raise RuntimeError("provider down")

    monkeypatch.setattr(ai, "ask", boom)
    with gw(METRICS_ENABLED="true", AI_PROVIDER="anthropic") as c:
        assert c.post("/v1/chat", headers=AUTH, json={"messages": [{"role": "user", "content": "x"}]}).status_code \
            == 502
        s = parse(c.get("/metrics").text)
    assert s[("ai_requests_total", frozenset({("provider", "anthropic"), ("outcome", "error")}))] == 1


def test_metrics_token(gw):
    with gw(METRICS_ENABLED="true", METRICS_TOKEN="scrape-secret") as c:
        assert c.get("/metrics").status_code == 401
        assert c.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert c.get("/metrics", headers=AUTH).status_code == 401  # an API key is not the metrics token
        assert c.get("/metrics", headers={"Authorization": "Bearer sécret".encode()}).status_code == 401
        ok = c.get("/metrics", headers={"Authorization": "Bearer scrape-secret"})
        assert ok.status_code == 200 and "http_requests_total" in ok.text
        assert "scrape-secret" not in ok.text


def test_path_params_collapse_to_templates(gw, monkeypatch, tmp_path):
    monkeypatch.setenv("SYNCBRIDGE_ENABLED", "true")
    monkeypatch.setenv("SYNCBRIDGE_DB_PATH", str(tmp_path / "sync.db"))
    with gw(METRICS_ENABLED="true") as c:
        for name in ("alpha", "beta", "gamma"):
            c.post(f"/v1/tools/{name}", headers=AUTH)
        for i in range(3):
            c.get(f"/no/such/path/{i}")
            c.get(f"/sync/v1/bridges/{i}")
            c.post(f"/sync/webhooks/platform{i}")
        c.request("BREW", "/v1/chat")  # any method name collapses to OTHER
        c.get("/v1/chat")  # the router hands this to the "/" (MCP) mount, which has no such route
        c.get("/sync/webhooks/slack")  # wrong method inside a mount: still the template, status 405
        c.post("/mcp", json={})
        s = parse(c.get("/metrics").text)
    routes = {dict(k[1])["route"] for k in series(s, "http_requests_total")}
    assert routes == {"/v1/tools/{name}", "unmatched", "/sync/v1/bridges/{bridge_id}", "/sync/webhooks/{platform}",
                      "/mcp"}
    assert s[("http_requests_total", frozenset({("method", "POST"), ("route", "/v1/tools/{name}"),
                                                ("status", "404")}))] == 3
    assert s[("http_requests_total", frozenset({("method", "GET"), ("route", "/sync/webhooks/{platform}"),
                                                ("status", "405")}))] == 1
    assert series(s, "http_requests_total", method="OTHER", route="unmatched")
    assert series(s, "http_requests_total", method="GET", route="unmatched", status="401")
    assert series(s, "http_requests_total", route="/mcp", status="401")


def test_sync_deliveries_are_counted_by_platform_and_status(store, fakes):
    from conftest import FakeConnector, make_msg

    from syncbridge.engine import SyncEngine
    from syncbridge.models import Platform

    def count(platform, status):
        text = metrics.render()
        return 0.0 if not text else parse(text).get(
            ("syncbridge_deliveries_total", frozenset({("platform", platform), ("status", status)})), 0.0)

    store.create_bridge("eng", [(Platform.SLACK, "C1", "both"), (Platform.WEBEX, "R1", "both"),
                                (Platform.TEAMS, "T1", "both")])
    fakes[Platform.TEAMS] = FakeConnector(Platform.TEAMS, fail_times=99, retryable=False)
    before = count("webex", "delivered"), count("teams", "failed")
    SyncEngine(store, fakes, sleep=lambda s: None).handle(make_msg(mid="m-metrics"))
    assert count("webex", "delivered") == before[0] + 1
    assert count("teams", "failed") == before[1] + 1


def test_request_duration_excludes_background_tasks():
    """Starlette runs BackgroundTasks before the ASGI call returns; latency must stop at the last body chunk."""
    import time as _time

    from fastapi import BackgroundTasks, FastAPI

    from esyncbridge_agents.gateway.middleware import GatewayMiddleware
    from esyncbridge_agents.ratelimit import RateLimits

    inner = FastAPI()

    @inner.post("/hook")
    def hook(background: BackgroundTasks) -> dict:
        background.add_task(_time.sleep, 0.5)
        return {"ok": True}

    app = GatewayMiddleware(inner, inner, RateLimits({}))
    with TestClient(app) as c:
        assert c.post("/hook").status_code == 200
    total = parse(metrics.render())[("http_request_duration_seconds_sum",
                                     frozenset({("method", "POST"), ("route", "/hook")}))]
    assert total < 0.4
