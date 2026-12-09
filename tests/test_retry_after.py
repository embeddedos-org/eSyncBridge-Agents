"""Retry-After / rate-limit handling: header parsing, connector error mapping, engine inline-vs-queued decisions,
jittered backoff, and the agent tool HTTP helper's single retry."""
import json
import time
from datetime import UTC, datetime
from email.utils import format_datetime

import pytest
import requests
from conftest import make_msg

from esyncbridge_agents.connectors import http
from esyncbridge_agents.connectors.http import ConnectorError
from syncbridge import engine as engine_mod
from syncbridge.connectors import slack as slack_mod
from syncbridge.connectors.base import Connector, DeliveryError, raise_for_response
from syncbridge.engine import RETRY_BASE_DELAY, RETRY_MAX_DELAY, SyncEngine
from syncbridge.models import OutboundMessage, Platform
from syncbridge.retry_after import MAX_RETRY_AFTER_SECONDS, parse_retry_after, retry_after_header

S, W = Platform.SLACK, Platform.WEBEX
NOW = 1_700_000_000.0


def http_date(ts: float) -> str:
    return format_datetime(datetime.fromtimestamp(ts, UTC), usegmt=True)


def response(status=200, body=None, headers=None, raw=None):
    r = requests.Response()
    r.status_code = status
    r._content = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    r.encoding = "utf-8"
    r.headers.update(headers or {})
    return r


# ---- parse_retry_after ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    ("120", 120.0), (" 7 ", 7.0), ("0", 0.0), ("1.5", 1.5),
    ("999999", MAX_RETRY_AFTER_SECONDS),  # huge delta is clamped, not ignored
])
def test_parse_delta_seconds(value, expected):
    assert parse_retry_after(value, now=NOW) == expected


def test_parse_http_date_future_past_and_huge():
    assert parse_retry_after(http_date(NOW + 90), now=NOW) == pytest.approx(90.0)
    assert parse_retry_after(http_date(NOW - 3600), now=NOW) == 0.0  # past date: retry now
    assert parse_retry_after(http_date(NOW + 10 * 86400), now=NOW) == MAX_RETRY_AFTER_SECONDS
    # a "-0000" zone parses as a naive datetime; it is read as UTC
    naive = datetime.fromtimestamp(NOW + 30, UTC).strftime("%a, %d %b %Y %H:%M:%S -0000")
    assert parse_retry_after(naive, now=NOW) == pytest.approx(30.0)


def test_parse_http_date_uses_wall_clock_by_default():
    assert 50 <= parse_retry_after(http_date(time.time() + 60)) <= 60


@pytest.mark.parametrize("value", [None, "", "   ", "soon", "-5", "1e3", "inf", "nan", "12abc", "1_000",
                                   "Wed, 99 Foo 2015 07:28:00 GMT"])
def test_parse_garbage_is_ignored(value):
    assert parse_retry_after(value, now=NOW) is None


@pytest.mark.parametrize("value", ["99999999999", "12345678901", "9" * 400])
def test_parse_huge_values_are_clamped_not_ignored(value):
    assert parse_retry_after(value, now=NOW) == 900.0


def test_parse_respects_custom_max():
    assert parse_retry_after("100", max_seconds=10) == 10


def test_retry_after_header_tolerates_shapes():
    assert retry_after_header(response(429, headers={"retry-after": "4"})) == 4.0  # requests headers: any case
    assert retry_after_header(type("R", (), {"headers": {"retry-after": "6"}})()) == 6.0  # plain dict, lower-case
    assert retry_after_header(type("R", (), {"headers": {"Retry-After": 6}})()) is None  # non-string value
    assert retry_after_header(object()) is None
    assert retry_after_header(response(429)) is None


# ---- raise_for_response / connectors -----------------------------------------------------------------------------

def test_raise_for_response_carries_retry_after_for_429_and_503():
    with pytest.raises(DeliveryError) as e:
        raise_for_response(response(429, {"x": 1}, {"Retry-After": "12"}), "Graph sendMail")
    assert e.value.retryable is True and e.value.retry_after == 12.0 and "HTTP 429" in str(e.value)
    with pytest.raises(DeliveryError) as e:
        raise_for_response(response(503, headers={"Retry-After": http_date(time.time() + 120)}), "Webex")
    assert e.value.retryable is True and 110 <= e.value.retry_after <= 120


def test_raise_for_response_ignores_retry_after_on_other_statuses():
    with pytest.raises(DeliveryError) as e:
        raise_for_response(response(500, headers={"Retry-After": "12"}), "x")
    assert e.value.retryable is True and e.value.retry_after is None
    with pytest.raises(DeliveryError) as e:
        raise_for_response(response(429, headers={"Retry-After": "garbage"}), "x")
    assert e.value.retryable is True and e.value.retry_after is None
    raise_for_response(response(204, headers={"Retry-After": "12"}), "x")  # success: no raise


@pytest.mark.parametrize("reason,retryable", [("rateLimitExceeded", True), ("userRateLimitExceeded", True),
                                              ("insufficientPermissions", False)])
def test_google_403_rate_limit_is_retryable(reason, retryable):
    body = {"error": {"code": 403, "errors": [{"reason": reason}]}}
    with pytest.raises(DeliveryError) as e:
        raise_for_response(response(403, body), "Gmail send")
    assert e.value.retryable is retryable and e.value.retry_after is None


def test_delivery_error_retry_after_defaults_to_none():
    assert DeliveryError("x").retry_after is None


OUT = OutboundMessage(text="hi", author="Ada", source_label="Teams")


def slack_post(monkeypatch, resp):
    monkeypatch.setenv("SYNC_SLACK_BOT_TOKEN", "xoxb")
    monkeypatch.setattr(slack_mod.requests, "post", lambda url, **kw: resp)


def test_slack_http_429_ratelimited_carries_retry_after(monkeypatch):
    slack_post(monkeypatch, response(429, {"ok": False, "error": "ratelimited"}, {"Retry-After": "30"}))
    with pytest.raises(DeliveryError) as e:
        slack_mod.SlackConnector().send("C1", OUT)
    assert e.value.retryable is True and e.value.retry_after == 30.0


def test_slack_ok_false_ratelimited_reads_header(monkeypatch):
    slack_post(monkeypatch, response(200, {"ok": False, "error": "ratelimited"}, {"Retry-After": "3"}))
    with pytest.raises(DeliveryError) as e:
        slack_mod.SlackConnector().send("C1", OUT)
    assert e.value.retryable is True and e.value.retry_after == 3.0


def test_slack_other_api_errors_have_no_retry_after(monkeypatch):
    slack_post(monkeypatch, response(200, {"ok": False, "error": "internal_error"}, {"Retry-After": "3"}))
    with pytest.raises(DeliveryError) as e:
        slack_mod.SlackConnector().send("C1", OUT)
    assert e.value.retryable is True and e.value.retry_after is None


# ---- engine ------------------------------------------------------------------------------------------------------

class Scripted(Connector):
    """Raises the scripted exceptions in order, then succeeds."""

    def __init__(self, platform, *errors):
        self.platform = platform
        self.errors = list(errors)
        self.calls = 0

    def is_configured(self):
        return True

    def send(self, channel_id, out):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return f"id-{self.calls}"


def throttled(seconds):
    return DeliveryError("HTTP 429", retryable=True, retry_after=seconds)


def run(store, fakes, conn, rng=lambda: 0.0, **kw):
    store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "both")])
    fakes[W] = conn
    sleeps = []
    eng = SyncEngine(store, fakes, sleep=sleeps.append, rng=rng, **kw)
    res = eng.handle(make_msg())
    return eng, res, sleeps


def statuses(store):
    return [d["status"] for d in store.deliveries()]


def test_short_retry_after_is_waited_inline(store, fakes):
    conn = Scripted(W, throttled(2))
    _, res, sleeps = run(store, fakes, conn)
    assert res.delivered and conn.calls == 2 and sleeps == [2.0] and store.retry_count() == 0


def test_inline_jitter_never_exceeds_budget(store, fakes):
    conn = Scripted(W, throttled(4.5))
    _, res, sleeps = run(store, fakes, conn, rng=lambda: 0.999, inline_retry_max=5.0)
    assert res.delivered and sleeps == [5.0]


def test_long_retry_after_goes_straight_to_queue(store, fakes):
    conn = Scripted(W, throttled(600), throttled(600), throttled(600))
    before = time.time()
    _, res, sleeps = run(store, fakes, conn)
    assert res.failed and conn.calls == 1 and sleeps == []  # no inline blocking, no repeat hammering
    item = store.due_retries(now=10**12)[0]
    assert 600 <= item["next_attempt_at"] - before <= 600 + (time.time() - before) + 1  # queued delay honoured
    assert "queued" in statuses(store)


def test_queued_delay_is_at_least_base_delay(store, fakes):
    conn = Scripted(W, throttled(10))
    before = time.time()
    run(store, fakes, conn)
    item = store.due_retries(now=10**12)[0]
    assert item["next_attempt_at"] - before >= RETRY_BASE_DELAY


def test_inline_budget_is_cumulative(store, fakes):
    conn = Scripted(W, throttled(3), throttled(3), throttled(3))
    _, res, sleeps = run(store, fakes, conn)
    assert res.failed and conn.calls == 2 and sleeps == [3.0] and store.retry_count() == 1


def test_long_retry_after_without_queue_fails(store, fakes):
    conn = Scripted(W, throttled(600))
    _, res, _ = run(store, fakes, conn, retry_queue=False)
    assert res.failed and store.retry_count() == 0 and statuses(store)[-1] == "failed"


def test_inline_budget_env(store, fakes, monkeypatch):
    monkeypatch.setenv("SYNCBRIDGE_INLINE_RETRY_MAX_SECONDS", "0")
    conn = Scripted(W, throttled(1))
    _, res, sleeps = run(store, fakes, conn)
    assert res.failed and sleeps == [] and store.retry_count() == 1


@pytest.mark.parametrize("raw,expected", [(None, 5.0), ("12.5", 12.5), ("abc", 5.0), ("-1", 5.0), ("nan", 5.0)])
def test_inline_budget_env_parsing(monkeypatch, raw, expected):
    if raw is not None:
        monkeypatch.setenv("SYNCBRIDGE_INLINE_RETRY_MAX_SECONDS", raw)
    assert engine_mod.inline_retry_max_seconds() == expected


def test_exponential_backoff_jitter_bounds(store, fakes):
    errors = [requests.ConnectionError("down")] * 4
    _, _, low = run(store, fakes, Scripted(W, *errors), rng=lambda: 0.0, max_attempts=4)
    assert low == [1.0, 2.0, 4.0]


@pytest.mark.parametrize("seed", range(5))
def test_exponential_backoff_jitter_random_within_bounds(store, fakes, seed):
    import random
    rng = random.Random(seed).random
    _, _, sleeps = run(store, fakes, Scripted(W, *[DeliveryError("503")] * 4), rng=rng, max_attempts=4)
    for got, base in zip(sleeps, [1, 2, 4], strict=True):
        assert base <= got <= base * (1 + engine_mod.JITTER_FRACTION)


def test_read_timeout_is_still_never_retried(store, fakes):
    conn = Scripted(W, requests.ReadTimeout("read timed out"))
    _, res, sleeps = run(store, fakes, conn)
    assert res.failed and conn.calls == 1 and sleeps == [] and store.retry_count() == 0


def queued(store, fakes, conn):
    """Queue one delivery (first attempt is a non-inline throttle), then swap in `conn` for the retry pass."""
    eng, _, _ = run(store, fakes, Scripted(W, throttled(600)))
    fakes[W] = conn
    return eng, store.due_retries(now=10**12)[0]


def test_process_retries_reschedules_with_retry_after(store, fakes):
    eng, item = queued(store, fakes, Scripted(W, throttled(300)))
    due = item["next_attempt_at"]
    assert eng.process_retries(now=due) == 0
    again = store.due_retries(now=10**12)[0]
    assert again["next_attempt_at"] == pytest.approx(due + 300) and again["attempts"] == 1


def test_process_retries_retry_after_zero_keeps_the_backoff(store, fakes):
    """'503, Retry-After: 0' forever must not be retried on every 30 s pass: the backoff is a floor."""
    eng, item = queued(store, fakes, Scripted(W, throttled(0.0), throttled(0.0)))
    eng.rng = lambda: 0.0
    due = item["next_attempt_at"]
    eng.process_retries(now=due)
    first = store.due_retries(now=10**12)[0]
    assert first["next_attempt_at"] - due == pytest.approx(RETRY_BASE_DELAY * 2 ** first["attempts"])
    eng.process_retries(now=first["next_attempt_at"])
    second = store.due_retries(now=10**12)[0]
    assert second["next_attempt_at"] - first["next_attempt_at"] > first["next_attempt_at"] - due  # still growing


def test_process_retries_without_hint_uses_jittered_exponential(store, fakes):
    eng, item = queued(store, fakes, Scripted(W, requests.ConnectionError("down")))
    eng.rng = lambda: 0.999
    due = item["next_attempt_at"]
    eng.process_retries(now=due)
    delay = store.due_retries(now=10**12)[0]["next_attempt_at"] - due
    base = min(RETRY_BASE_DELAY * 2, RETRY_MAX_DELAY)
    assert base <= delay <= base * (1 + engine_mod.JITTER_FRACTION)


# ---- agent tool connectors: esyncbridge_agents.connectors.http ---------------------------------------------------

class FakeHTTP:
    def __init__(self, *items):
        self.items = list(items)
        self.calls = []

    def __call__(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def wire(monkeypatch):
    sleeps = []
    monkeypatch.setattr(http, "_sleep", sleeps.append)

    def install(*items):
        fake = FakeHTTP(*items)
        monkeypatch.setattr(requests, "request", fake)
        return fake

    return install, sleeps


@pytest.mark.parametrize("status", [429, 503])
def test_http_short_retry_after_retries_once(wire, status):
    install, sleeps = wire
    fake = install(response(status, headers={"Retry-After": "2"}), response(200, {"ok": 1}))
    assert http.request("POST", "https://x.example/issue", json={"a": 1}) == {"ok": 1}
    assert sleeps == [2.0] and len(fake.calls) == 2
    assert fake.calls[1][2]["json"] == {"a": 1} and fake.calls[1][2]["timeout"] == http.TIMEOUT


def test_http_retries_only_once(wire):
    install, sleeps = wire
    fake = install(response(429, headers={"Retry-After": "1"}), response(429, headers={"Retry-After": "2"}))
    with pytest.raises(ConnectorError, match=r"HTTP 429.*retry after 2s"):
        http.request("GET", "https://x.example")
    assert len(fake.calls) == 2 and sleeps == [1.0]


def test_http_long_retry_after_is_reported_not_waited(wire):
    install, sleeps = wire
    fake = install(response(503, headers={"Retry-After": "60"}))
    with pytest.raises(ConnectorError, match=r"HTTP 503.*retry after 60s"):
        http.request("GET", "https://x.example")
    assert len(fake.calls) == 1 and sleeps == []


def test_http_fractional_retry_after_rounds_up_in_message(wire):
    install, _ = wire
    install(response(429, headers={"Retry-After": "3.5"}))
    with pytest.raises(ConnectorError, match=r"retry after 4s"):
        http.request("GET", "https://x.example")


def test_http_throttle_without_header_says_retry_later(wire):
    install, sleeps = wire
    fake = install(response(429))
    with pytest.raises(ConnectorError, match=r"retry later"):
        http.request("GET", "https://x.example")
    assert len(fake.calls) == 1 and sleeps == []


def test_http_500_with_retry_after_is_not_retried(wire):
    install, sleeps = wire
    fake = install(response(500, headers={"Retry-After": "1"}))
    with pytest.raises(ConnectorError) as e:
        http.request("POST", "https://x.example")
    assert "retry" not in str(e.value) and len(fake.calls) == 1 and sleeps == []


def test_http_read_timeout_is_never_retried(wire):
    install, sleeps = wire
    fake = install(requests.ReadTimeout("read timed out"), response(200, {"ok": 1}))
    with pytest.raises(ConnectorError, match="read timed out"):
        http.request("POST", "https://x.example")
    assert len(fake.calls) == 1 and sleeps == []


def test_http_transport_error_on_retry_is_wrapped(wire):
    install, sleeps = wire
    install(response(429, headers={"Retry-After": "0"}), requests.ConnectionError("reset"))
    with pytest.raises(ConnectorError, match="failed: reset"):
        http.request("GET", "https://x.example")
    assert sleeps == [0.0]
