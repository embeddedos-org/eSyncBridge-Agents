"""Extra coverage for the chat connectors: Google Chat, Zoom, Slack, Webex (requests is mocked; no network)."""
import base64
import hashlib
import hmac
import json
import time

import pytest
import requests

from syncbridge.connectors import google_chat as gchat_mod
from syncbridge.connectors import slack as slack_mod
from syncbridge.connectors import webex as webex_mod
from syncbridge.connectors import zoom as zoom_mod
from syncbridge.connectors.base import DeliveryError, VerificationError, WebhookRequest
from syncbridge.models import OutboundMessage, Platform

OUT = OutboundMessage(text="hello", author="Ada", source_label="Slack")


class Resp:
    def __init__(self, status=200, data=None, raise_json=False):
        self.status_code, self._data, self._raise = status, data if data is not None else {}, raise_json
        self.text = json.dumps(self._data)

    def json(self):
        if self._raise:
            raise ValueError("not json")
        return self._data


class Recorder:
    """Stands in for requests.get/post: records every call and answers from a list (or a callable)."""

    def __init__(self, *responses):
        self.calls = []
        self.responses = list(responses)

    def __call__(self, url, **kw):
        self.calls.append({"url": url, **kw})
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, Exception):
            raise r
        return r(url, **kw) if callable(r) else r


def v0_signed(secret, body: bytes, ts=None):
    ts = str(ts if ts is not None else int(time.time()))
    sig = "v0=" + hmac.new(secret.encode(), f"v0:{ts}:".encode() + body, hashlib.sha256).hexdigest()
    return ts, sig


# =================================================================================================================
# Google Chat
# =================================================================================================================

GCHAT_EVENT = {"type": "MESSAGE", "message": {
    "name": "spaces/A/messages/1", "text": "hi", "sender": {"name": "users/1", "displayName": "Ada", "type": "HUMAN"},
    "space": {"name": "spaces/A"}, "createTime": "2026-01-01T00:00:00Z"}}


def gchat_req(event=GCHAT_EVENT, auth="Bearer good-token"):
    return WebhookRequest({"authorization": auth} if auth else {}, {}, json.dumps(event).encode())


@pytest.fixture
def id_token_calls(monkeypatch):
    """Replace google-auth's verifiers. Tests set calls['claims'] (dict) or calls['error'] (Exception)."""
    from google.oauth2 import id_token

    calls = {"verify_token": [], "verify_oauth2_token": [], "claims": {}, "error": None}

    def make(kind):
        def fake(token, request, audience=None, **kw):
            calls[kind].append({"token": token, "request": request, "audience": audience, **kw})
            if calls["error"]:
                raise calls["error"]
            return calls["claims"]
        return fake

    monkeypatch.setattr(id_token, "verify_token", make("verify_token"))
    monkeypatch.setattr(id_token, "verify_oauth2_token", make("verify_oauth2_token"))
    return calls


def test_gchat_project_number_audience_checks_chat_certs_and_issuer(monkeypatch, id_token_calls):
    from syncbridge.connectors import google_certs

    monkeypatch.setenv("SYNC_GOOGLE_CHAT_AUDIENCE", "1234")
    id_token_calls["claims"] = {"iss": gchat_mod.CHAT_ISSUER}
    res = gchat_mod.GoogleChatConnector().handle_webhook(gchat_req(auth="bearer   good-token  "))
    assert res.body == {} and len(res.loaders) == 1
    assert res.loaders[0]().message_id == "spaces/A/messages/1"
    call = id_token_calls["verify_token"][0]
    assert call["token"] == "good-token"  # scheme is case-insensitive and whitespace is stripped
    assert call["audience"] == "1234" and call["certs_url"] == gchat_mod.CHAT_CERTS
    assert isinstance(call["request"], google_certs.CachingRequest)  # cert fetches go through the shared cache
    assert id_token_calls["verify_oauth2_token"] == []


@pytest.mark.parametrize("claims", [{"iss": "accounts.google.com"}, {"iss": "attacker@x.iam.gserviceaccount.com"}, {}])
def test_gchat_project_number_audience_rejects_other_issuers(monkeypatch, id_token_calls, claims):
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_AUDIENCE", "1234")
    id_token_calls["claims"] = claims
    with pytest.raises(VerificationError):
        gchat_mod.GoogleChatConnector().handle_webhook(gchat_req())


def test_gchat_rejects_token_google_auth_cannot_verify(monkeypatch, id_token_calls):
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_AUDIENCE", "1234")
    id_token_calls["error"] = ValueError("Token expired")
    with pytest.raises(VerificationError) as e:
        gchat_mod.GoogleChatConnector().handle_webhook(gchat_req())
    assert isinstance(e.value.__cause__, ValueError)


def test_gchat_rejects_non_bearer_scheme(monkeypatch, id_token_calls):
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_AUDIENCE", "1234")
    with pytest.raises(VerificationError):
        gchat_mod.GoogleChatConnector().handle_webhook(gchat_req(auth="Basic abc"))
    assert id_token_calls["verify_token"] == []  # rejected before any cert lookup


def test_gchat_endpoint_url_audience_requires_exact_verified_email(monkeypatch, id_token_calls):
    url = "https://host/webhooks/google_chat"
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_AUDIENCE", url)
    conn = gchat_mod.GoogleChatConnector()

    id_token_calls["claims"] = {"email": gchat_mod.CHAT_ISSUER, "email_verified": True}  # default expected email
    assert len(conn.handle_webhook(gchat_req()).loaders) == 1
    assert id_token_calls["verify_oauth2_token"][0]["audience"] == url
    assert id_token_calls["verify_token"] == []

    id_token_calls["claims"] = {"email": gchat_mod.CHAT_ISSUER, "email_verified": False}
    with pytest.raises(VerificationError):
        conn.handle_webhook(gchat_req())
    id_token_calls["claims"] = {"email": gchat_mod.CHAT_ISSUER}  # email_verified missing
    with pytest.raises(VerificationError):
        conn.handle_webhook(gchat_req())

    app_sa = "service-1234@gcp-sa-gsuiteaddons.iam.gserviceaccount.com"
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_TOKEN_EMAIL", app_sa)
    id_token_calls["claims"] = {"email": gchat_mod.CHAT_ISSUER, "email_verified": True}  # no longer the expected one
    with pytest.raises(VerificationError):
        conn.handle_webhook(gchat_req())
    id_token_calls["claims"] = {"email": app_sa, "email_verified": True}
    assert len(conn.handle_webhook(gchat_req()).loaders) == 1


def test_gchat_non_message_events_are_acked_without_loaders(monkeypatch, id_token_calls):
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_AUDIENCE", "1234")
    id_token_calls["claims"] = {"iss": gchat_mod.CHAT_ISSUER}
    res = gchat_mod.GoogleChatConnector().handle_webhook(gchat_req({"type": "ADDED_TO_SPACE", "space": {"name": "s"}}))
    assert res.status == 200 and res.body == {} and res.loaders == []


def test_gchat_parse_event_fallbacks_thread_reply_and_aliases():
    ev = {"type": "MESSAGE", "user": {"name": "users/9", "displayName": "Bob"}, "space": {"name": "spaces/B"},
          "message": {"name": "spaces/B/messages/2", "text": "  yo  ", "threadReply": True,
                      "thread": {"name": "spaces/B/threads/t"}, "attachment": [{"name": "a"}],
                      "createTime": "2026-01-01T00:00:00Z"}}
    msg = gchat_mod.GoogleChatConnector.parse_event(ev)
    assert (msg.platform, msg.channel_id, msg.sender_id, msg.sender_name) == (
        Platform.GOOGLE_CHAT, "spaces/B", "users/9", "Bob")  # sender/space fall back to the event level
    assert msg.text == "yo" and msg.thread_id == "spaces/B/threads/t" and msg.aliases == ("spaces/B/threads/t",)
    assert msg.has_attachments is True and msg.timestamp == "2026-01-01T00:00:00Z"


@pytest.mark.parametrize("drop", ["space", "name"])
def test_gchat_parse_event_requires_space_and_message_name(drop):
    m = {"name": "spaces/A/messages/1", "text": "x", "space": {"name": "spaces/A"}, "sender": {"type": "HUMAN"}}
    m.pop(drop)
    assert gchat_mod.GoogleChatConnector.parse_event({"type": "MESSAGE", "message": m}) is None


class FakeCreds:
    def __init__(self, token="sa-token", valid=False, refresh_error=None):
        self.token_after_refresh, self.valid, self.refresh_error = token, valid, refresh_error
        self.token = token if valid else None
        self.refreshes = []

    def refresh(self, request):
        self.refreshes.append(request)
        if self.refresh_error:
            raise self.refresh_error
        self.token, self.valid = self.token_after_refresh, True


@pytest.fixture
def sa_factory(monkeypatch):
    """Patch service_account.Credentials.from_service_account_info; returns the list of (info, kwargs, creds)."""
    from google.oauth2 import service_account

    made = []
    template = {"creds": None}

    def factory(info, **kw):
        creds = template["creds"] or FakeCreds()
        made.append((info, kw, creds))
        return creds

    monkeypatch.setattr(service_account.Credentials, "from_service_account_info", factory)
    return made, template


def test_gchat_token_rejects_invalid_service_account_json(monkeypatch):
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_SERVICE_ACCOUNT_JSON", "{not json")
    with pytest.raises(DeliveryError) as e:
        gchat_mod.GoogleChatConnector()._token()
    assert e.value.retryable is False


def test_gchat_token_uses_chat_bot_scope_caches_creds_and_refreshes_only_when_invalid(monkeypatch, sa_factory):
    made, _ = sa_factory
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_SERVICE_ACCOUNT_JSON", json.dumps({"client_email": "bot@p.iam"}))
    conn = gchat_mod.GoogleChatConnector()
    assert conn._token() == "sa-token"
    assert conn._token() == "sa-token"
    assert len(made) == 1  # credentials are built once per connector
    info, kw, creds = made[0]
    assert info == {"client_email": "bot@p.iam"} and kw == {"scopes": ["https://www.googleapis.com/auth/chat.bot"]}
    assert len(creds.refreshes) == 1  # second call reused the still-valid token
    creds.valid = False  # expired
    conn._token()
    assert len(creds.refreshes) == 2


def test_gchat_send_posts_with_service_account_token(monkeypatch, sa_factory):
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_SERVICE_ACCOUNT_JSON", json.dumps({"client_email": "bot@p.iam"}))
    post = Recorder(Resp(200, {"name": "spaces/A/messages/m1"}))
    monkeypatch.setattr(gchat_mod.requests, "post", post)
    assert gchat_mod.GoogleChatConnector().send("spaces/A", OUT) == "spaces/A/messages/m1"  # no thread -> msg name
    call = post.calls[0]
    assert call["url"] == "https://chat.googleapis.com/v1/spaces/A/messages"
    assert call["headers"] == {"Authorization": "Bearer sa-token"}
    assert call["json"] == {"text": "Ada (Slack): hello"} and call["params"] == {}
    assert call["timeout"] == 15


@pytest.mark.parametrize("status,retryable", [(500, True), (429, True), (403, False), (404, False)])
def test_gchat_send_error_classification(monkeypatch, status, retryable):
    conn = gchat_mod.GoogleChatConnector()
    monkeypatch.setattr(conn, "_token", lambda: "tok")
    monkeypatch.setattr(gchat_mod.requests, "post", Recorder(Resp(status, {"error": "x"})))
    with pytest.raises(DeliveryError) as e:
        conn.send("spaces/A", OUT)
    assert e.value.retryable is retryable and f"HTTP {status}" in str(e.value)


def test_gchat_token_refresh_network_failure_is_retryable(monkeypatch, sa_factory):
    from google.auth.exceptions import TransportError

    _, template = sa_factory
    template["creds"] = FakeCreds(refresh_error=TransportError("connection reset"))
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_SERVICE_ACCOUNT_JSON", json.dumps({"client_email": "bot@p.iam"}))
    post = Recorder(Resp(200, {"name": "n"}))
    monkeypatch.setattr(gchat_mod.requests, "post", post)
    with pytest.raises((DeliveryError, requests.ConnectionError)) as e:
        gchat_mod.GoogleChatConnector().send("spaces/A", OUT)
    assert post.calls == []
    assert getattr(e.value, "retryable", True) is True


def test_gchat_token_refresh_failure_is_queued_for_retry_in_engine(monkeypatch, sa_factory, store):
    """A token-refresh network failure posted nothing, so the engine queues the delivery for retry."""
    from google.auth.exceptions import TransportError

    from syncbridge.engine import SyncEngine
    from syncbridge.models import ChannelRef

    _, template = sa_factory
    template["creds"] = FakeCreds(refresh_error=TransportError("connection reset"))
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_AUDIENCE", "1234")
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_SERVICE_ACCOUNT_JSON", json.dumps({"client_email": "bot@p.iam"}))
    engine = SyncEngine(store, {Platform.GOOGLE_CHAT: gchat_mod.GoogleChatConnector()}, sleep=lambda _: None,
                        retry_queue=True)
    ok = engine._deliver("g1", Platform.SLACK, ChannelRef(Platform.GOOGLE_CHAT, "spaces/A"), OUT)
    assert ok is False
    row = store.deliveries()[0]
    assert row["status"] == "queued" and "token refresh failed" in row["error"] and store.retry_count() == 1


# =================================================================================================================
# Zoom
# =================================================================================================================

def zoom_req(payload, secret="zsec", ts=None, sig=None, headers=None):
    raw = json.dumps(payload).encode()
    t, s = v0_signed(secret, raw, ts)
    h = {"x-zm-request-timestamp": t, "x-zm-signature": sig or s} if headers is None else headers
    return WebhookRequest(h, {}, raw)


ZOOM_MSG = {"event": "chat_message.sent", "payload": {
    "operator": "ada@example.com",
    "object": {"id": 12345, "channel_jid": "chan@conference.xmpp.zoom.us", "message": "hi zoom",
               "sender_display_name": "Ada", "reply_main_message_id": "root-1", "date_time": "2026-01-01T00:00:00Z"}}}


@pytest.fixture
def zoom_env(monkeypatch):
    for k, v in {"ZOOM_WEBHOOK_SECRET": "zsec", "ZOOM_CLIENT_ID": "cid", "ZOOM_CLIENT_SECRET": "csec",
                 "ZOOM_BOT_JID": "bot@xmpp.zoom.us", "ZOOM_ACCOUNT_ID": "acc"}.items():
        monkeypatch.setenv(k, v)


def test_zoom_verification_failures(zoom_env):
    conn = zoom_mod.ZoomConnector()
    with pytest.raises(VerificationError):  # no timestamp
        conn.handle_webhook(zoom_req(ZOOM_MSG, headers={"x-zm-signature": "v0=00"}))
    with pytest.raises(VerificationError):  # stale timestamp, even if correctly signed
        conn.handle_webhook(zoom_req(ZOOM_MSG, ts=int(time.time()) - 600))
    with pytest.raises(VerificationError):  # signed with the wrong secret
        conn.handle_webhook(zoom_req(ZOOM_MSG, secret="other"))
    with pytest.raises(VerificationError):  # no signature header
        conn.handle_webhook(zoom_req(ZOOM_MSG, headers={"x-zm-request-timestamp": str(int(time.time()))}))


def test_zoom_url_validation_requires_valid_signature(zoom_env):
    payload = {"event": "endpoint.url_validation", "payload": {"plainToken": "pt"}}
    with pytest.raises(VerificationError):  # an attacker can't get an encryptedToken oracle without the secret
        zoom_mod.ZoomConnector().handle_webhook(zoom_req(payload, secret="guess"))


def test_zoom_parses_chat_message(zoom_env):
    res = zoom_mod.ZoomConnector().handle_webhook(zoom_req(ZOOM_MSG))
    assert res.body == {"ok": True} and len(res.loaders) == 1
    msg = res.loaders[0]()
    assert (msg.platform, msg.channel_id, msg.message_id, msg.sender_id, msg.sender_name) == (
        Platform.ZOOM, "chan@conference.xmpp.zoom.us", "12345", "ada@example.com", "Ada")
    assert (msg.text, msg.thread_id, msg.timestamp) == ("hi zoom", "root-1", "2026-01-01T00:00:00Z")


def test_zoom_skips_bot_own_messages_other_events_and_incomplete_payloads(zoom_env):
    conn = zoom_mod.ZoomConnector()
    own = {**ZOOM_MSG, "payload": {**ZOOM_MSG["payload"], "operator": "bot@xmpp.zoom.us"}}
    assert conn.handle_webhook(zoom_req(own)).loaders == []
    other = {**ZOOM_MSG, "event": "chat_message.updated"}
    res = conn.handle_webhook(zoom_req(other))
    assert res.body == {"ok": True} and res.loaders == []
    no_channel = {"event": "chat_message.sent", "payload": {"object": {"id": 1, "message": "x"}}}
    assert zoom_mod.ZoomConnector.parse_event(no_channel) is None
    no_id = {"event": "chat_message.sent", "payload": {"object": {"channel_jid": "c", "message": "x"}}}
    assert zoom_mod.ZoomConnector.parse_event(no_id) is None


def test_zoom_parse_event_field_fallbacks(zoom_env):
    ev = {"event": "chat_message.sent", "payload": {"object": {
        "id": "m2", "to_jid": "c2@conference.xmpp.zoom.us", "sender": "bob@example.com", "timestamp": 1700000000}}}
    msg = zoom_mod.ZoomConnector.parse_event(ev)
    assert (msg.channel_id, msg.sender_id, msg.text, msg.timestamp, msg.thread_id) == (
        "c2@conference.xmpp.zoom.us", "bob@example.com", "", "1700000000", None)
    anon = {"event": "chat_message.sent", "payload": {"object": {"id": "m3", "channel_id": "c3"}}}
    assert zoom_mod.ZoomConnector.parse_event(anon).sender_id == "unknown"


def test_zoom_access_token_uses_basic_client_credentials_and_caches(monkeypatch, zoom_env):
    post = Recorder(Resp(200, {"access_token": "at-1", "expires_in": 3600}))
    monkeypatch.setattr(zoom_mod.requests, "post", post)
    conn = zoom_mod.ZoomConnector()
    assert conn._access_token() == "at-1"
    assert conn._access_token() == "at-1"
    assert len(post.calls) == 1  # cached
    call = post.calls[0]
    assert call["url"] == "https://zoom.us/oauth/token" and call["params"] == {"grant_type": "client_credentials"}
    assert call["headers"]["Authorization"] == "Basic " + base64.b64encode(b"cid:csec").decode()
    assert conn._token[1] == pytest.approx(time.time() + 3600, abs=5)


def test_zoom_access_token_refreshes_within_60s_of_expiry(monkeypatch, zoom_env):
    post = Recorder(Resp(200, {"access_token": "fresh"}))  # no expires_in -> default 3600
    monkeypatch.setattr(zoom_mod.requests, "post", post)
    conn = zoom_mod.ZoomConnector()
    conn._token = ("still-good", time.time() + 120)
    assert conn._access_token() == "still-good" and post.calls == []
    conn._token = ("nearly-expired", time.time() + 30)
    assert conn._access_token() == "fresh" and len(post.calls) == 1
    assert conn._token[1] == pytest.approx(time.time() + 3600, abs=5)


def test_zoom_access_token_failure_is_not_cached(monkeypatch, zoom_env):
    post = Recorder(Resp(401, {"reason": "invalid client"}), Resp(200, {"access_token": "ok"}))
    monkeypatch.setattr(zoom_mod.requests, "post", post)
    conn = zoom_mod.ZoomConnector()
    with pytest.raises(DeliveryError) as e:
        conn._access_token()
    assert e.value.retryable is False and conn._token is None
    assert conn._access_token() == "ok"


def test_zoom_send_full_flow_and_error_mapping(monkeypatch, zoom_env):
    def route(url, **kw):
        if url.endswith("/oauth/token"):
            return Resp(200, {"access_token": "at"})
        return Resp(201, None)  # body 'null' -> no message id

    post = Recorder(route)
    monkeypatch.setattr(zoom_mod.requests, "post", post)
    conn = zoom_mod.ZoomConnector()
    assert conn.send("chan@conference.xmpp.zoom.us", OUT) == ""
    send_call = post.calls[-1]
    assert send_call["url"] == "https://api.zoom.us/v2/im/chat/messages"
    assert send_call["headers"] == {"Authorization": "Bearer at"}
    assert send_call["json"]["account_id"] == "acc"
    assert send_call["json"]["content"]["body"] == [{"type": "message", "text": "hello"}]

    monkeypatch.setattr(zoom_mod.requests, "post", Recorder(Resp(429)))
    with pytest.raises(DeliveryError) as e:
        conn.send("chan", OUT)  # token is cached, so the 429 comes from the send itself
    assert e.value.retryable is True


# =================================================================================================================
# Slack
# =================================================================================================================

def slack_req(body: dict, secret="s3cret"):
    raw = json.dumps(body).encode()
    t, s = v0_signed(secret, raw)
    return WebhookRequest({"x-slack-request-timestamp": t, "x-slack-signature": s}, {}, raw)


@pytest.fixture
def slack_env(monkeypatch):
    monkeypatch.setenv("SYNC_SLACK_SIGNING_SECRET", "s3cret")
    monkeypatch.setenv("SYNC_SLACK_BOT_TOKEN", "xoxb-test")
    monkeypatch.setattr(slack_mod, "_name_cache", {})


def test_slack_ignores_non_event_callbacks(slack_env):
    res = slack_mod.SlackConnector().handle_webhook(slack_req({"type": "app_rate_limited"}))
    assert res.body == {"ok": True} and res.loaders == []


def test_slack_missing_timestamp_header_is_rejected(slack_env):
    raw = b'{"type": "event_callback"}'
    with pytest.raises(VerificationError):
        slack_mod.SlackConnector().handle_webhook(WebhookRequest({"x-slack-signature": "v0=1"}, {}, raw))


def test_slack_parse_event_rules():
    base = {"type": "message", "channel": "C1", "user": "U1", "text": "hi", "ts": "5.0"}
    parse = slack_mod.SlackConnector.parse_event
    assert parse({**base, "app_id": "A1"}) is None  # app posts
    assert parse({k: v for k, v in base.items() if k != "ts"}) is None
    assert parse({k: v for k, v in base.items() if k != "channel"}) is None
    assert parse({**base, "type": "reaction_added"}) is None
    shared = parse({**base, "subtype": "file_share", "files": [{"id": "F1"}]})
    assert shared.has_attachments is True
    root = parse({**base, "subtype": "thread_broadcast", "thread_ts": "5.0"})
    assert root.thread_id is None  # thread_ts == ts is the root itself, not a reply
    anon = parse({k: v for k, v in base.items() if k != "user"})
    assert anon.sender_id == "unknown"


@pytest.mark.parametrize("raw,plain", [
    ("<@U1> hi", "@U1 hi"),
    ("<@U1|ada> hi", "@ada hi"),
    ("<#C1|eng> and <#C2>", "#eng and #C2"),
    ("<!here> <!channel>", "@here @channel"),
    ("<!subteam^S1>", "@subteam"),
    ("see <https://x.io|docs>", "see docs (https://x.io)"),
    ("<https://x.io>", "https://x.io"),
    ("<https://x.io|https://x.io>", "https://x.io"),
    ("a &amp; b &lt;c&gt;", "a & b <c>"),
    ("", ""),
])
def test_slack_to_plain(raw, plain):
    assert slack_mod.slack_to_plain(raw) == plain


def test_slack_display_name_lookup_prefers_display_name_and_caches(monkeypatch, slack_env):
    get = Recorder(Resp(200, {"ok": True, "user": {"name": "ada.l", "profile": {"display_name": "Ada",
                                                                               "real_name": "Ada Lovelace"}}}))
    monkeypatch.setattr(slack_mod.requests, "get", get)
    conn = slack_mod.SlackConnector()
    msg = slack_mod.SlackConnector.parse_event({"type": "message", "channel": "C1", "user": "U1", "ts": "1"})
    assert conn.display_name(msg) == "Ada"
    assert conn.display_name(msg) == "Ada"
    assert len(get.calls) == 1  # second lookup served from the cache
    call = get.calls[0]
    assert call["url"] == "https://slack.com/api/users.info" and call["params"] == {"user": "U1"}
    assert call["headers"] == {"Authorization": "Bearer xoxb-test"}


@pytest.mark.parametrize("user,name", [
    ({"name": "h", "profile": {"display_name": "", "real_name": "Real"}}, "Real"),
    ({"name": "handle", "profile": {}}, "handle"),
])
def test_slack_display_name_fallback_order(monkeypatch, slack_env, user, name):
    monkeypatch.setattr(slack_mod.requests, "get", Recorder(Resp(200, {"ok": True, "user": user})))
    assert slack_mod._user_name("U7") == name


@pytest.mark.parametrize("failure", [requests.ConnectionError("down"), Resp(200, raise_json=True)])
def test_slack_name_lookup_failures_fall_back_to_id_and_are_not_cached(monkeypatch, slack_env, failure):
    ok = Resp(200, {"ok": True, "user": {"profile": {"display_name": "Ada"}}})
    get = Recorder(failure, ok)
    monkeypatch.setattr(slack_mod.requests, "get", get)
    conn = slack_mod.SlackConnector()
    msg = slack_mod.SlackConnector.parse_event({"type": "message", "channel": "C1", "user": "U1", "ts": "1"})
    assert conn.display_name(msg) == "U1"
    assert conn.display_name(msg) == "Ada"  # the transient failure did not stick
    assert len(get.calls) == 2


def test_slack_unknown_user_is_not_cached(monkeypatch, slack_env):
    get = Recorder(Resp(200, {"ok": False, "error": "user_not_found"}))
    monkeypatch.setattr(slack_mod.requests, "get", get)
    assert slack_mod._user_name("U404") is None
    assert slack_mod._user_name("U404") is None
    assert len(get.calls) == 2 and slack_mod._name_cache == {}


def test_slack_name_cache_expires_and_is_bounded(monkeypatch, slack_env):
    get = Recorder(Resp(200, {"ok": True, "user": {"profile": {"display_name": "New"}}}))
    monkeypatch.setattr(slack_mod.requests, "get", get)
    slack_mod._name_cache["U1"] = (time.time() - 1, "Old")  # expired entry
    assert slack_mod._user_name("U1") == "New" and len(get.calls) == 1
    slack_mod._name_cache.clear()
    slack_mod._name_cache.update({f"X{i}": (time.time() + 999, "x") for i in range(5001)})
    assert slack_mod._user_name("U2") == "New"
    assert slack_mod._name_cache == {"U2": (pytest.approx(time.time() + slack_mod._NAME_TTL, abs=5), "New")}


def test_slack_send_auth_header_and_no_thread(monkeypatch, slack_env):
    post = Recorder(Resp(200, {"ok": True, "ts": "1.1"}))
    monkeypatch.setattr(slack_mod.requests, "post", post)
    assert slack_mod.SlackConnector().send("C9", OUT) == "1.1"
    call = post.calls[0]
    assert call["url"] == "https://slack.com/api/chat.postMessage"
    assert call["headers"] == {"Authorization": "Bearer xoxb-test"}
    assert "thread_ts" not in call["json"] and call["json"]["unfurl_media"] is False


@pytest.mark.parametrize("resp,retryable", [
    (Resp(500), True),
    (Resp(429), True),
    (Resp(401), False),
    (Resp(200, {"ok": False, "error": "internal_error"}), True),
    (Resp(200, {"ok": False}), False),  # missing error code -> 'unknown', permanent
])
def test_slack_send_error_classification(monkeypatch, slack_env, resp, retryable):
    monkeypatch.setattr(slack_mod.requests, "post", Recorder(resp))
    with pytest.raises(DeliveryError) as e:
        slack_mod.SlackConnector().send("C1", OUT)
    assert e.value.retryable is retryable


# =================================================================================================================
# Webex
# =================================================================================================================

@pytest.fixture
def webex_env(monkeypatch):
    for k, v in {"WEBEX_BOT_TOKEN": "wt", "WEBEX_WEBHOOK_SECRET": "wsec", "WEBEX_BOT_EMAIL": "bot@webex.bot"}.items():
        monkeypatch.setenv(k, v)


def webex_req(payload, secret="wsec"):
    raw = json.dumps(payload).encode()
    return WebhookRequest({"x-spark-signature": hmac.new(secret.encode(), raw, hashlib.sha1).hexdigest()}, {}, raw)


@pytest.mark.parametrize("payload", [
    {"resource": "memberships", "event": "created", "data": {"id": "M1"}},
    {"resource": "messages", "event": "deleted", "data": {"id": "M1"}},
    {"resource": "messages", "event": "created", "data": {"personEmail": "ada@example.com"}},  # no id
])
def test_webex_acks_irrelevant_events_without_loaders(webex_env, payload):
    res = webex_mod.WebexConnector().handle_webhook(webex_req(payload))
    assert res.body == {"ok": True} and res.loaders == []


def test_webex_rejects_missing_signature(webex_env):
    raw = b'{"resource": "messages"}'
    with pytest.raises(VerificationError):
        webex_mod.WebexConnector().handle_webhook(WebhookRequest({}, {}, raw))


def webex_router(message, me=None, me_status=200):
    def route(url, **kw):
        if url.endswith("/people/me"):
            if isinstance(me, Exception):
                raise me
            return Resp(me_status, me or {})
        return Resp(200, message) if isinstance(message, dict) else message
    return Recorder(route)


def test_webex_loader_fetches_message_strips_bot_mention_in_groups(monkeypatch, webex_env):
    m = {"id": "Y2lz/MSG", "roomId": "R1", "roomType": "group", "personId": "P1", "personEmail": "ada@example.com",
         "text": "SyncBot, deploy now", "parentId": "Y2lz/ROOT", "created": "2026-01-01T00:00:00Z", "files": ["f"]}
    get = webex_router(m, me={"displayName": "SyncBot"})
    monkeypatch.setattr(webex_mod.requests, "get", get)
    conn = webex_mod.WebexConnector()
    res = conn.handle_webhook(webex_req({"resource": "messages", "event": "created",
                                         "data": {"id": "Y2lz/MSG", "personEmail": "ada@example.com"}}))
    msg = res.loaders[0]()
    assert get.calls[0]["url"] == "https://webexapis.com/v1/messages/Y2lz%2FMSG"  # id is path-escaped
    assert all(c["headers"] == {"Authorization": "Bearer wt"} for c in get.calls)
    assert (msg.platform, msg.channel_id, msg.message_id, msg.sender_id, msg.sender_name) == (
        Platform.WEBEX, "R1", "Y2lz/MSG", "P1", "ada@example.com")
    assert (msg.text, msg.thread_id, msg.has_attachments) == ("deploy now", "Y2lz/ROOT", True)
    conn.fetch("Y2lz/MSG")
    assert [c["url"].rsplit("/", 1)[-1] for c in get.calls].count("me") == 1  # bot name is cached


def test_webex_bot_mention_is_only_stripped_in_group_rooms():
    m = {"id": "M", "roomId": "R", "roomType": "direct", "text": "SyncBot hello", "personEmail": "a@b.c"}
    assert webex_mod.WebexConnector.parse_message(m, "SyncBot").text == "SyncBot hello"
    m["roomType"] = "group"
    m["text"] = "hello SyncBot"
    assert webex_mod.WebexConnector.parse_message(m, "SyncBot").text == "hello SyncBot"
    assert webex_mod.WebexConnector.parse_message(m, None).text == "hello SyncBot"


def test_webex_parse_message_skips_bot_case_insensitively(webex_env):
    m = {"id": "M", "roomId": "R", "text": "x", "personEmail": "Bot@Webex.Bot"}
    assert webex_mod.WebexConnector.parse_message(m) is None


def test_webex_bot_name_temporary_errors_not_cached_client_error_cached(monkeypatch, webex_env):
    conn = webex_mod.WebexConnector()
    get = webex_router({}, me=requests.ConnectionError("down"))
    monkeypatch.setattr(webex_mod.requests, "get", get)
    assert conn.bot_name() is None and conn._bot_name is None  # retried on the next call
    for status in (503, 429):  # temporary server errors are not cached either
        get2 = webex_router({}, me={"displayName": "Bot"}, me_status=status)
        monkeypatch.setattr(webex_mod.requests, "get", get2)
        assert conn.bot_name() is None and conn._bot_name is None
    get3 = webex_router({}, me={"displayName": "Bot"})
    monkeypatch.setattr(webex_mod.requests, "get", get3)
    assert conn.bot_name() == "Bot"  # recovers once Webex is back
    conn2 = webex_mod.WebexConnector()
    get4 = webex_router({}, me={"displayName": "Bot"}, me_status=403)
    monkeypatch.setattr(webex_mod.requests, "get", get4)
    assert conn2.bot_name() is None and conn2._bot_name == ""  # a client error is remembered as "no name"
    assert conn2.bot_name() is None and len(get4.calls) == 1


@pytest.mark.parametrize("status,retryable", [(404, False), (502, True)])
def test_webex_fetch_errors_raise_delivery_error(monkeypatch, webex_env, status, retryable):
    monkeypatch.setattr(webex_mod.requests, "get", webex_router(Resp(status)))
    with pytest.raises(DeliveryError) as e:
        webex_mod.WebexConnector().fetch("M1")
    assert e.value.retryable is retryable


def test_webex_send_without_thread_truncates_to_7000(monkeypatch, webex_env):
    post = Recorder(Resp(200, {"id": "W9"}))
    monkeypatch.setattr(webex_mod.requests, "post", post)
    long = OutboundMessage(text="x" * 9000, author="Ada", source_label="Slack")
    assert webex_mod.WebexConnector().send("R1", long) == "W9"
    call = post.calls[0]
    assert call["url"] == "https://webexapis.com/v1/messages" and call["headers"] == {"Authorization": "Bearer wt"}
    assert "parentId" not in call["json"] and len(call["json"]["text"]) == 7000 and call["json"]["text"][-1] == "…"
