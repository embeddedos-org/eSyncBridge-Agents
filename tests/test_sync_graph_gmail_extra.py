"""Extra coverage for Microsoft Graph helpers, Outlook and Gmail (requests / google-auth are mocked; no network)."""
import base64
import json
import sys
import time
from datetime import UTC, datetime, timedelta

import pytest
import requests

from syncbridge.connectors import gmail as gmail_mod
from syncbridge.connectors import msgraph
from syncbridge.connectors import outlook as outlook_mod
from syncbridge.connectors.base import DeliveryError, VerificationError, WebhookRequest
from syncbridge.connectors.gmail import GmailConnector
from syncbridge.connectors.outlook import OutlookConnector
from syncbridge.models import OutboundMessage, Platform

OUT = OutboundMessage(text="Deploy finished", author="Ada", source_label="Slack")


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data = status, data if data is not None else {}
        self.text = json.dumps(self._data)

    def json(self):
        return self._data


class Recorder:
    def __init__(self, *responses):
        self.calls, self.responses = [], list(responses)

    def __call__(self, url, **kw):
        self.calls.append({"url": url, **kw})
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return r(url, **kw) if callable(r) else r


# =================================================================================================================
# Microsoft Graph helpers
# =================================================================================================================

@pytest.fixture
def ms_env(monkeypatch):
    for k, v in {"MS_TENANT_ID": "tenant-1", "MS_CLIENT_ID": "cid", "MS_CLIENT_SECRET": "csec"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(msgraph, "_token", {"value": None, "expires": 0.0})  # fresh module-level token cache


def test_app_token_client_credentials_request_and_cache(monkeypatch, ms_env):
    post = Recorder(Resp(200, {"access_token": "g-1", "expires_in": 3599}))
    monkeypatch.setattr(msgraph.requests, "post", post)
    assert msgraph.app_token() == "g-1"
    assert msgraph.app_token() == "g-1"
    assert len(post.calls) == 1
    call = post.calls[0]
    assert call["url"] == "https://login.microsoftonline.com/tenant-1/oauth2/v2.0/token"
    assert call["data"] == {"grant_type": "client_credentials", "client_id": "cid", "client_secret": "csec",
                            "scope": "https://graph.microsoft.com/.default"}
    assert msgraph._token["expires"] == pytest.approx(time.time() + 3599, abs=5)


def test_app_token_refreshes_near_expiry_and_does_not_cache_failures(monkeypatch, ms_env):
    msgraph._token.update(value="old", expires=time.time() + 30)  # inside the 60s safety margin
    post = Recorder(Resp(401, {"error": "invalid_client"}), Resp(200, {"access_token": "new"}))
    monkeypatch.setattr(msgraph.requests, "post", post)
    with pytest.raises(DeliveryError) as e:
        msgraph.app_token()
    assert e.value.retryable is False and msgraph._token["value"] == "old"
    assert msgraph.app_token() == "new" and len(post.calls) == 2
    assert msgraph._token["expires"] == pytest.approx(time.time() + 3600, abs=5)  # default expires_in


def test_graph_get_url_auth_and_errors(monkeypatch, ms_env):
    monkeypatch.setattr(msgraph, "app_token", lambda: "tok")
    get = Recorder(Resp(200, {"id": "x"}), Resp(404, {"error": "nf"}), Resp(503))
    monkeypatch.setattr(msgraph.requests, "get", get)
    assert msgraph.graph_get("/users/u1/messages/m1", params={"$select": "id"}) == {"id": "x"}
    call = get.calls[0]
    assert call["url"] == "https://graph.microsoft.com/v1.0/users/u1/messages/m1"  # leading slash not doubled
    assert call["headers"] == {"Authorization": "Bearer tok"} and call["params"] == {"$select": "id"}
    with pytest.raises(DeliveryError) as e:
        msgraph.graph_get("users/u1/messages/m2")
    assert e.value.retryable is False
    with pytest.raises(DeliveryError) as e:
        msgraph.graph_get("users/u1/messages/m3")
    assert e.value.retryable is True


@pytest.mark.parametrize("body", [
    b'[{"clientState": "cs"}]',  # top level is not an object
    b'{"value": {"clientState": "cs"}}',  # value is not a list
    b'{"value": ["cs"]}',  # items are not objects
    b"{}",  # no value at all
])
def test_handle_notifications_rejects_malformed_payloads(monkeypatch, body):
    monkeypatch.setenv("OUTLOOK_CLIENT_STATE", "cs")
    with pytest.raises(VerificationError):
        msgraph.handle_notifications(WebhookRequest({}, {}, body), "OUTLOOK_CLIENT_STATE")


def test_handle_notifications_unconfigured_secret_rejects_everything(monkeypatch):
    monkeypatch.delenv("OUTLOOK_CLIENT_STATE", raising=False)
    for state in ("", "anything"):
        body = json.dumps({"value": [{"clientState": state, "resource": "Users/u/Messages/m"}]}).encode()
        with pytest.raises(VerificationError):
            msgraph.handle_notifications(WebhookRequest({}, {}, body), "OUTLOOK_CLIENT_STATE")


def test_handle_notifications_every_item_must_match(monkeypatch):
    monkeypatch.setenv("OUTLOOK_CLIENT_STATE", "cs")
    body = json.dumps({"value": [{"clientState": "cs"}, {"clientState": "nope"}]}).encode()
    with pytest.raises(VerificationError):
        msgraph.handle_notifications(WebhookRequest({}, {}, body), "OUTLOOK_CLIENT_STATE")
    ok = json.dumps({"value": [{"clientState": "cs", "n": 1}, {"clientState": "cs", "n": 2}]}).encode()
    early, notes = msgraph.handle_notifications(WebhookRequest({}, {}, ok), "OUTLOOK_CLIENT_STATE")
    assert early is None and [n["n"] for n in notes] == [1, 2]


def test_html_to_text():
    assert msgraph.html_to_text("<div>Hi&nbsp;<b>there</b>\n\n  <i>you</i></div>") == "Hi there you"
    assert msgraph.html_to_text("") == "" and msgraph.html_to_text(None) == ""


def test_create_subscription_payload_and_expiry(monkeypatch):
    monkeypatch.setattr(msgraph, "app_token", lambda: "tok")
    post = Recorder(Resp(201, {"id": "sub-1", "resource": "r", "expirationDateTime": "e", "clientState": "cs"}))
    monkeypatch.setattr(msgraph.requests, "post", post)
    before = datetime.now(UTC)
    assert msgraph.create_subscription("users/u1/messages", "https://h/webhooks/outlook", "cs", minutes=120)["id"] == (
        "sub-1")
    call = post.calls[0]
    assert call["url"] == "https://graph.microsoft.com/v1.0/subscriptions"
    assert call["headers"] == {"Authorization": "Bearer tok"}
    body = call["json"]
    assert {k: body[k] for k in ("changeType", "notificationUrl", "resource", "clientState")} == {
        "changeType": "created", "notificationUrl": "https://h/webhooks/outlook", "resource": "users/u1/messages",
        "clientState": "cs"}
    assert body["expirationDateTime"].endswith(".0000000Z")
    expires = datetime.strptime(body["expirationDateTime"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
    assert abs((expires - (before + timedelta(minutes=120))).total_seconds()) < 5


def test_create_subscription_http_error(monkeypatch):
    monkeypatch.setattr(msgraph, "app_token", lambda: "tok")
    monkeypatch.setattr(msgraph.requests, "post", Recorder(Resp(403, {"error": "Forbidden"})))
    with pytest.raises(DeliveryError) as e:
        msgraph.create_subscription("r", "https://h", "cs")
    assert e.value.retryable is False and "Graph create subscription" in str(e.value)


def test_subscribe_cli_usage(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["syncbridge-graph-subscribe", "resource", "https://h"])
    with pytest.raises(SystemExit) as e:
        msgraph.subscribe_cli()
    assert e.value.code == 2 and "syncbridge-graph-subscribe" in capsys.readouterr().out


@pytest.mark.parametrize("extra,minutes", [([], 55), (["30"], 30)])
def test_subscribe_cli_creates_subscription_and_prints_summary(monkeypatch, capsys, extra, minutes):
    seen = {}

    def fake_create(resource, url, state, mins):
        seen.update(resource=resource, url=url, state=state, minutes=mins)
        return {"id": "s1", "resource": resource, "expirationDateTime": "2026-01-01", "clientState": "secret"}

    monkeypatch.setattr(msgraph, "create_subscription", fake_create)
    monkeypatch.setattr(sys, "argv", ["prog", "users/u/messages", "https://h/webhooks/outlook", "cs", *extra])
    msgraph.subscribe_cli()
    assert seen == {"resource": "users/u/messages", "url": "https://h/webhooks/outlook", "state": "cs",
                    "minutes": minutes}
    printed = json.loads(capsys.readouterr().out)
    assert printed == {"id": "s1", "resource": "users/u/messages", "expirationDateTime": "2026-01-01"}  # no secret


# =================================================================================================================
# Outlook
# =================================================================================================================

def outlook_req(resources, state="cs"):
    body = json.dumps({"value": [{"clientState": state, "resource": r} for r in resources]}).encode()
    return WebhookRequest({}, {}, body)


def test_outlook_validation_handshake(monkeypatch):
    monkeypatch.setenv("OUTLOOK_CLIENT_STATE", "cs")
    res = OutlookConnector().handle_webhook(WebhookRequest({}, {"validationToken": "v-1"}, b""))
    assert res.body == "v-1" and res.media_type == "text/plain" and res.loaders == []


def test_outlook_webhook_builds_loaders_only_for_mail_resources(monkeypatch):
    monkeypatch.setenv("OUTLOOK_CLIENT_STATE", "cs")
    res = OutlookConnector().handle_webhook(outlook_req([
        "Users/u1/Messages/AAMk=1",
        "Users/u1/Events/E1",  # not mail
        "Users/u1/Messages/AAMk=2/attachments",  # extra path segments are not an exact match
        "",
    ]))
    assert res.status == 202 and res.body == {"ok": True} and len(res.loaders) == 1
    assert res.loaders[0].args == ("users/u1/messages/AAMk=1",)


def test_outlook_webhook_rejects_bad_client_state(monkeypatch):
    monkeypatch.setenv("OUTLOOK_CLIENT_STATE", "cs")
    with pytest.raises(VerificationError):
        OutlookConnector().handle_webhook(outlook_req(["Users/u1/Messages/m1"], state="wrong"))


@pytest.mark.parametrize("resource,path", [
    ("/Users/u1/Messages/m1", "users/u1/messages/m1"),
    ("users/ada@example.com/messages/A-b_c=", "users/ada@example.com/messages/A-b_c="),
    ("Users/a b/Messages/x+y", "users/a%20b/messages/x%2By"),  # rebuilt path is URL-escaped
    ("Users/u1/Messages/m1?$expand=attachments", None),  # query smuggling is refused
    ("https://evil/users/u1/messages/m1", None),
    ("Users/u1/mailFolders/inbox", None),
])
def test_outlook_resource_path(resource, path):
    assert OutlookConnector.resource_path(resource) == path


def test_outlook_loader_fetches_selected_fields_via_graph(monkeypatch, ms_env):
    monkeypatch.setenv("OUTLOOK_CLIENT_STATE", "cs")
    monkeypatch.setattr(msgraph, "app_token", lambda: "tok")
    get = Recorder(Resp(200, {"id": "m1", "subject": "", "receivedDateTime": "2026-01-01T00:00:00Z",
                              "hasAttachments": True, "from": {"emailAddress": {"address": "bob@example.com"}}}))
    monkeypatch.setattr(msgraph.requests, "get", get)
    loader = OutlookConnector().handle_webhook(outlook_req(["Users/u1/Messages/m1"])).loaders[0]
    msg = loader()
    call = get.calls[0]
    assert call["url"] == "https://graph.microsoft.com/v1.0/users/u1/messages/m1"
    assert set(call["params"]["$select"].split(",")) == {
        "id", "subject", "from", "bodyPreview", "receivedDateTime", "hasAttachments", "internetMessageHeaders"}
    assert (msg.platform, msg.channel_id, msg.message_id, msg.subject) == (Platform.OUTLOOK, "u1", "m1", "(no subject)")
    assert (msg.sender_id, msg.sender_name, msg.has_attachments, msg.timestamp) == (
        "bob@example.com", "bob@example.com", True, "2026-01-01T00:00:00Z")


def test_outlook_parse_message_defaults_and_non_mail_resource():
    assert OutlookConnector.parse_message("teams/T/channels/C", {"id": "x"}) is None
    msg = OutlookConnector.parse_message("users/u1/messages/m9", {})
    assert (msg.message_id, msg.sender_id, msg.sender_name) == ("m9", "unknown", None)  # id falls back to resource


def test_outlook_private_email_tag_only_suppresses_matching_value(monkeypatch):
    monkeypatch.setenv("SYNCBRIDGE_EMAIL_TAG", "s3cr3t-tag")
    m = {"id": "E1", "from": {"emailAddress": {"address": "a@b.c"}},
         "internetMessageHeaders": [{"name": "X-SyncBridge", "value": "1"}]}  # outsider forging the header
    assert OutlookConnector.parse_message("users/u1/messages/E1", m) is not None
    m["internetMessageHeaders"] = [{"name": "X-SyncBridge", "value": "s3cr3t-tag"}]
    assert OutlookConnector.parse_message("users/u1/messages/E1", m) is None


def test_outlook_send_without_allow_list_never_posts(monkeypatch):
    post = Recorder(Resp(202))
    monkeypatch.setattr(outlook_mod.requests, "post", post)
    with pytest.raises(DeliveryError) as e:
        OutlookConnector().send("mbx1", OUT)
    assert e.value.retryable is False and post.calls == []


@pytest.mark.parametrize("status,retryable", [(403, False), (503, True)])
def test_outlook_send_http_errors(monkeypatch, status, retryable):
    monkeypatch.setenv("OUTLOOK_OUTBOUND_RECIPIENTS", json.dumps({"mbx1": ["team@example.com"]}))
    monkeypatch.setenv("SYNCBRIDGE_EMAIL_TAG", "tag-1")
    monkeypatch.setattr(outlook_mod.msgraph, "app_token", lambda: "tok")
    post = Recorder(Resp(status))
    monkeypatch.setattr(outlook_mod.requests, "post", post)
    with pytest.raises(DeliveryError) as e:
        OutlookConnector().send("mbx1", OUT)
    assert e.value.retryable is retryable
    call = post.calls[0]
    assert call["headers"] == {"Authorization": "Bearer tok"} and call["json"]["saveToSentItems"] is True
    assert call["json"]["message"]["internetMessageHeaders"] == [{"name": "X-SyncBridge", "value": "tag-1"}]


# =================================================================================================================
# Gmail
# =================================================================================================================

class FakeCreds:
    def __init__(self, token="g-token", valid=False, refresh_error=None, **kwargs):
        self.kwargs, self.valid, self.refresh_error = kwargs, valid, refresh_error
        self._after = token
        self.token = token if valid else None
        self.refreshes = 0

    def refresh(self, request):
        self.refreshes += 1
        if self.refresh_error:
            raise self.refresh_error
        self.token, self.valid = self._after, True


@pytest.fixture
def gmail_creds(monkeypatch):
    """Patch both google credential constructors; returns a dict collecting what was built."""
    from google.oauth2 import credentials as oauth_credentials
    from google.oauth2 import service_account

    for var in ("GMAIL_SERVICE_ACCOUNT_JSON", *gmail_mod.OAUTH_ENV):
        monkeypatch.delenv(var, raising=False)
    built = {"sa": [], "oauth": [], "token": "g-token", "refresh_error": None}

    def sa_factory(info, **kw):
        creds = FakeCreds(built["token"], refresh_error=built["refresh_error"])
        built["sa"].append((info, kw, creds))
        return creds

    def oauth_factory(token, **kw):
        creds = FakeCreds(built["token"], refresh_error=built["refresh_error"])
        built["oauth"].append((token, kw, creds))
        return creds

    monkeypatch.setattr(service_account.Credentials, "from_service_account_info", sa_factory)
    monkeypatch.setattr(oauth_credentials, "Credentials", oauth_factory)
    return built


def set_oauth(monkeypatch):
    for k, v in {"GMAIL_OAUTH_CLIENT_ID": "id", "GMAIL_OAUTH_CLIENT_SECRET": "secret",
                 "GMAIL_OAUTH_REFRESH_TOKEN": "refresh"}.items():
        monkeypatch.setenv(k, v)


def test_gmail_token_service_account_impersonates_mailbox_and_caches_per_scope(monkeypatch, gmail_creds):
    monkeypatch.setenv("GMAIL_SERVICE_ACCOUNT_JSON", json.dumps({"client_email": "dwd@p.iam"}))
    conn = GmailConnector()
    assert conn._token("team@example.com", gmail_mod.SCOPE_SEND) == "g-token"
    assert conn._token("team@example.com", gmail_mod.SCOPE_SEND) == "g-token"
    assert len(gmail_creds["sa"]) == 1
    info, kw, creds = gmail_creds["sa"][0]
    assert info == {"client_email": "dwd@p.iam"}
    assert kw == {"scopes": [gmail_mod.SCOPE_SEND], "subject": "team@example.com"}
    assert creds.refreshes == 1  # still valid on the second call
    conn._token("team@example.com", gmail_mod.SCOPE_METADATA)  # other scope -> separate credentials
    conn._token("ops@example.com", gmail_mod.SCOPE_SEND)  # other mailbox -> separate credentials
    assert [(k["subject"], k["scopes"]) for _, k, _ in gmail_creds["sa"]] == [
        ("team@example.com", [gmail_mod.SCOPE_SEND]), ("team@example.com", [gmail_mod.SCOPE_METADATA]),
        ("ops@example.com", [gmail_mod.SCOPE_SEND])]
    assert gmail_creds["oauth"] == []


def test_gmail_token_oauth_refresh_token_path(monkeypatch, gmail_creds):
    set_oauth(monkeypatch)
    conn = GmailConnector()
    assert conn._token("me@gmail.com", gmail_mod.SCOPE_METADATA) == "g-token"
    token, kw, creds = gmail_creds["oauth"][0]
    assert token is None and creds.refreshes == 1
    assert kw == {"refresh_token": "refresh", "client_id": "id", "client_secret": "secret",
                  "token_uri": "https://oauth2.googleapis.com/token", "scopes": [gmail_mod.SCOPE_METADATA]}
    gmail_creds["oauth"][0][2].valid = False  # access token expired -> refreshed in place, not rebuilt
    conn._token("me@gmail.com", gmail_mod.SCOPE_METADATA)
    assert len(gmail_creds["oauth"]) == 1 and creds.refreshes == 2


def test_gmail_service_account_takes_precedence_over_oauth(monkeypatch, gmail_creds):
    set_oauth(monkeypatch)
    monkeypatch.setenv("GMAIL_SERVICE_ACCOUNT_JSON", json.dumps({"client_email": "dwd@p.iam"}))
    GmailConnector()._token("team@example.com", gmail_mod.SCOPE_SEND)
    assert len(gmail_creds["sa"]) == 1 and gmail_creds["oauth"] == []


@pytest.mark.parametrize("env", [{}, {"GMAIL_SERVICE_ACCOUNT_JSON": "{broken"},
                                 {"GMAIL_OAUTH_CLIENT_ID": "id", "GMAIL_OAUTH_CLIENT_SECRET": "s"}])
def test_gmail_token_without_usable_credentials_is_permanent_failure(monkeypatch, gmail_creds, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    conn = GmailConnector()
    with pytest.raises(DeliveryError) as e:
        conn._token("team@example.com", gmail_mod.SCOPE_SEND)
    assert e.value.retryable is False and "No Gmail credentials" in str(e.value)
    assert conn._creds == {}


def test_gmail_token_missing_after_refresh_is_retryable(monkeypatch, gmail_creds):
    set_oauth(monkeypatch)
    gmail_creds["token"] = None  # refresh "succeeds" but yields no access token
    with pytest.raises(DeliveryError) as e:
        GmailConnector()._token("me@gmail.com", gmail_mod.SCOPE_SEND)
    assert e.value.retryable is True and "no access token" in str(e.value)


def test_gmail_send_with_empty_token_does_not_post(monkeypatch, gmail_creds):
    set_oauth(monkeypatch)
    monkeypatch.setenv("GMAIL_OUTBOUND_RECIPIENTS", json.dumps({"me@gmail.com": ["ops@example.com"]}))
    gmail_creds["token"] = ""
    post = Recorder(Resp(200, {"id": "x"}))
    monkeypatch.setattr(gmail_mod.requests, "post", post)
    with pytest.raises(DeliveryError) as e:
        GmailConnector().send("me@gmail.com", OUT)
    assert e.value.retryable is True and post.calls == []  # never sends "Authorization: Bearer None"


def test_gmail_token_refresh_network_failure_is_retryable(monkeypatch, gmail_creds):
    from google.auth.exceptions import TransportError

    set_oauth(monkeypatch)
    monkeypatch.setenv("GMAIL_OUTBOUND_RECIPIENTS", json.dumps({"me@gmail.com": ["ops@example.com"]}))
    gmail_creds["refresh_error"] = TransportError("connection reset")
    post = Recorder(Resp(200, {"id": "x"}))
    monkeypatch.setattr(gmail_mod.requests, "post", post)
    with pytest.raises((DeliveryError, requests.ConnectionError)) as e:
        GmailConnector().send("me@gmail.com", OUT)
    assert post.calls == [] and getattr(e.value, "retryable", True) is True


@pytest.mark.parametrize("preview,scope", [(None, gmail_mod.SCOPE_METADATA), ("true", gmail_mod.SCOPE_READONLY)])
def test_gmail_get_uses_read_scope_matching_preview_setting(monkeypatch, preview, scope):
    if preview:
        monkeypatch.setenv("GMAIL_INCLUDE_PREVIEW", preview)
    else:
        monkeypatch.delenv("GMAIL_INCLUDE_PREVIEW", raising=False)
    conn = GmailConnector()
    monkeypatch.setattr(conn, "_token", lambda mailbox, s: f"{mailbox}|{s}")
    get = Recorder(Resp(200, {"messages": []}))
    monkeypatch.setattr(gmail_mod.requests, "get", get)
    assert conn._get("team@example.com", "messages", {"maxResults": 1}) == {"messages": []}
    call = get.calls[0]
    assert call["url"] == "https://gmail.googleapis.com/gmail/v1/users/team@example.com/messages"
    assert call["headers"] == {"Authorization": f"Bearer team@example.com|{scope}"}
    assert call["params"] == {"maxResults": 1}


@pytest.mark.parametrize("status,retryable", [(401, False), (500, True)])
def test_gmail_get_http_errors(monkeypatch, status, retryable):
    conn = GmailConnector()
    monkeypatch.setattr(conn, "_token", lambda mailbox, s: "tok")
    monkeypatch.setattr(gmail_mod.requests, "get", Recorder(Resp(status)))
    with pytest.raises(DeliveryError) as e:
        conn._get("team@example.com", "messages")
    assert e.value.retryable is retryable


@pytest.fixture
def push_env(monkeypatch):
    monkeypatch.setenv("GMAIL_PUSH_AUDIENCE", "https://host/sync/webhooks/gmail")
    monkeypatch.setenv("GMAIL_PUSH_SA_EMAIL", "push@proj.iam.gserviceaccount.com")


def gmail_push(data, auth="Bearer t"):
    body = json.dumps({"message": {"data": data, "messageId": "1"}}).encode()
    return WebhookRequest({"authorization": auth}, {}, body)


def b64json(obj):
    return base64.b64encode(json.dumps(obj).encode()).decode()


@pytest.fixture
def push_claims(monkeypatch):
    from google.oauth2 import id_token

    state = {"claims": {"email": "push@proj.iam.gserviceaccount.com", "email_verified": True}, "error": None,
             "calls": []}

    def fake(token, request, audience=None):
        state["calls"].append((token, audience))
        if state["error"]:
            raise state["error"]
        return state["claims"]

    monkeypatch.setattr(id_token, "verify_oauth2_token", fake)
    return state


def test_gmail_verify_passes_audience_and_maps_errors(push_env, push_claims):
    conn = GmailConnector()
    conn.handle_webhook(gmail_push(b64json({"emailAddress": "a@b.c"}), auth="bearer  tok "))
    assert push_claims["calls"] == [("tok", "https://host/sync/webhooks/gmail")]
    push_claims["error"] = ValueError("Wrong audience")
    with pytest.raises(VerificationError) as e:
        conn.handle_webhook(gmail_push(b64json({"emailAddress": "a@b.c"})))
    assert isinstance(e.value.__cause__, ValueError)
    push_claims["error"] = None
    push_claims["claims"] = {"email": "push@proj.iam.gserviceaccount.com"}  # email_verified missing
    with pytest.raises(VerificationError):
        conn.handle_webhook(gmail_push(b64json({"emailAddress": "a@b.c"})))
    with pytest.raises(VerificationError):
        conn.handle_webhook(gmail_push(b64json({"emailAddress": "a@b.c"}), auth="Basic x"))


@pytest.mark.parametrize("data", [
    None,
    "!!!not-base64!!!",
    base64.b64encode(b"\xff\xfe").decode(),  # not UTF-8
    base64.b64encode(b"not json").decode(),
    b64json({"historyId": "1"}),  # no mailbox
])
def test_gmail_malformed_push_is_acked_and_dropped(push_env, push_claims, data):
    res = GmailConnector().handle_webhook(gmail_push(data))
    assert res.status == 200 and res.body == {"ok": True} and res.loaders == []


def test_gmail_recent_lists_inbox_and_fetches_metadata(monkeypatch):
    conn = GmailConnector()
    now_ms = str(int(time.time() * 1000))
    calls = []

    def fake_get(mailbox, path, params=None):
        calls.append((mailbox, path, params))
        if path == "messages":
            return {"messages": [{"id": "m1"}]}
        return {"id": "m1", "internalDate": now_ms, "payload": {"headers": [{"name": "From", "value": "x@y.z"}]}}

    monkeypatch.setattr(conn, "_get", fake_get)
    msgs = conn.recent("team@example.com")
    assert [m.message_id for m in msgs] == ["m1"]
    assert calls[0] == ("team@example.com", "messages", {"labelIds": "INBOX", "maxResults": 10})
    assert calls[1] == ("team@example.com", "messages/m1",
                        {"format": "metadata", "metadataHeaders": ["From", "Subject", "X-SyncBridge"]})
    monkeypatch.setattr(conn, "_get", lambda *a, **k: {})  # empty inbox: no 'messages' key
    assert conn.recent("team@example.com") == []


def test_gmail_parse_message_edge_cases(monkeypatch):
    now = time.time()
    base = {"id": "m1", "internalDate": str(int(now * 1000)), "payload": {"headers": []}}
    parse = GmailConnector.parse_message
    assert parse("mb", {**base, "internalDate": "garbage"}, now=now) is None  # unparseable date counts as old
    msg = parse("mb", base, now=now)
    assert (msg.sender_id, msg.sender_name, msg.subject) == ("unknown", "unknown", "(no subject)")
    plain = {**base, "payload": {"headers": [{"name": "from", "value": "bob@example.com"}]}}
    assert (parse("mb", plain, now=now).sender_id, parse("mb", plain, now=now).sender_name) == (
        "bob@example.com", "bob@example.com")
    old = {**base, "internalDate": str(int((now - 40 * 60) * 1000))}
    assert parse("mb", old, now=now) is None
    monkeypatch.setenv("GMAIL_MAX_AGE_MINUTES", "60")
    assert parse("mb", old, now=now) is not None


def test_gmail_private_tag_does_not_suppress_forged_header(monkeypatch):
    monkeypatch.setenv("SYNCBRIDGE_EMAIL_TAG", "tag-xyz")
    now = time.time()
    m = {"id": "m1", "internalDate": str(int(now * 1000)),
         "payload": {"headers": [{"name": "X-SyncBridge", "value": "1"}]}}
    assert GmailConnector.parse_message("mb", m, now=now) is not None
    m["payload"]["headers"][0]["value"] = "tag-xyz"
    assert GmailConnector.parse_message("mb", m, now=now) is None


def test_gmail_send_without_allow_list_never_posts(monkeypatch):
    post = Recorder(Resp(200, {"id": "x"}))
    monkeypatch.setattr(gmail_mod.requests, "post", post)
    with pytest.raises(DeliveryError) as e:
        GmailConnector().send("team@example.com", OUT)
    assert e.value.retryable is False and post.calls == []


@pytest.mark.parametrize("status,retryable", [(500, True), (400, False)])
def test_gmail_send_http_errors(monkeypatch, status, retryable):
    monkeypatch.setenv("GMAIL_OUTBOUND_RECIPIENTS", json.dumps({"team@example.com": ["ops@example.com"]}))
    conn = GmailConnector()
    monkeypatch.setattr(conn, "_token", lambda mailbox, scope: "tok")
    monkeypatch.setattr(gmail_mod.requests, "post", Recorder(Resp(status)))
    with pytest.raises(DeliveryError) as e:
        conn.send("team@example.com", OUT)
    assert e.value.retryable is retryable


def test_gmail_watch_request(monkeypatch, gmail_creds):
    set_oauth(monkeypatch)
    post = Recorder(Resp(200, {"historyId": "1", "expiration": "999"}))
    monkeypatch.setattr(gmail_mod.requests, "post", post)
    assert gmail_mod.watch("me@gmail.com", "projects/p/topics/t") == {"historyId": "1", "expiration": "999"}
    call = post.calls[0]
    assert call["url"] == "https://gmail.googleapis.com/gmail/v1/users/me@gmail.com/watch"
    assert call["headers"] == {"Authorization": "Bearer g-token"}
    assert call["json"] == {"topicName": "projects/p/topics/t", "labelIds": ["INBOX"], "labelFilterBehavior": "INCLUDE"}
    assert gmail_creds["oauth"][0][1]["scopes"] == [gmail_mod.SCOPE_METADATA]  # watch uses the read scope


def test_gmail_watch_http_error(monkeypatch, gmail_creds):
    set_oauth(monkeypatch)
    monkeypatch.setattr(gmail_mod.requests, "post", Recorder(Resp(403, {"error": "topic perms"})))
    with pytest.raises(DeliveryError) as e:
        gmail_mod.watch("me@gmail.com", "projects/p/topics/t")
    assert e.value.retryable is False and "Gmail watch" in str(e.value)


@pytest.mark.parametrize("argv", [["prog"], ["prog", "me@gmail.com"], ["prog", "a", "b", "c"]])
def test_gmail_watch_cli_usage(monkeypatch, capsys, argv):
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as e:
        gmail_mod.watch_cli()
    assert e.value.code == 2 and "usage: syncbridge-gmail-watch" in capsys.readouterr().out


def test_gmail_watch_cli_prints_watch_response(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(gmail_mod, "watch", lambda mailbox, topic: seen.append((mailbox, topic)) or {"historyId": "7"})
    monkeypatch.setattr(sys, "argv", ["prog", "me@gmail.com", "projects/p/topics/t"])
    gmail_mod.watch_cli()
    assert seen == [("me@gmail.com", "projects/p/topics/t")]
    assert json.loads(capsys.readouterr().out) == {"historyId": "7"}
