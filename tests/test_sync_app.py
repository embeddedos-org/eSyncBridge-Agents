import hashlib
import hmac
import json
import time

import pytest
from conftest import SYNC_API_KEY as API_KEY
from fastapi.testclient import TestClient

from syncbridge.app import create_app
from syncbridge.connectors.slack import SlackConnector
from syncbridge.engine import SyncEngine
from syncbridge.models import Platform

AUTH = {"Authorization": f"Bearer {API_KEY}"}


@pytest.fixture
def app_client(monkeypatch, store, fakes):
    monkeypatch.setenv("SYNCBRIDGE_API_KEYS", f"other,{API_KEY}")
    monkeypatch.setenv("SYNC_SLACK_SIGNING_SECRET", "s3cret")
    monkeypatch.setenv("SYNC_SLACK_BOT_TOKEN", "xoxb-test")
    connectors = {**fakes, Platform.SLACK: SlackConnector()}
    engine = SyncEngine(store, connectors, sleep=lambda _: None)
    monkeypatch.setattr(SlackConnector, "display_name", lambda self, msg: "Ada")
    with TestClient(create_app(store=store, connectors=connectors, agent=None, engine=engine)) as c:
        yield c


def test_health_is_public(app_client):
    assert app_client.get("/healthz").json()["ok"] is True


def test_admin_routes_require_key(app_client):
    assert app_client.get("/v1/bridges").status_code == 401
    assert app_client.get("/v1/bridges", headers={"X-API-Key": "nope"}).status_code == 401
    assert app_client.get("/v1/bridges", headers=AUTH).status_code == 200


def test_bridge_crud_and_audit(app_client):
    body = {"name": "eng", "endpoints": [{"platform": "slack", "channel_id": "C1"},
                                         {"platform": "webex", "channel_id": "R1", "direction": "receive"}]}
    r = app_client.post("/v1/bridges", json=body, headers=AUTH)
    assert r.status_code == 201
    bid = r.json()["id"]
    assert app_client.patch(f"/v1/bridges/{bid}", json={"enabled": False}, headers=AUTH).json()["enabled"] is False
    assert app_client.delete(f"/v1/bridges/{bid}", headers=AUTH).status_code == 204
    assert app_client.get(f"/v1/bridges/{bid}", headers=AUTH).status_code == 404
    actions = [a["action"] for a in app_client.get("/v1/audit", headers=AUTH).json()]
    assert actions == ["bridge.delete", "bridge.disable", "bridge.create"]
    bad = {"name": "x", "endpoints": [{"platform": "myspace", "channel_id": "1"},
                                      {"platform": "slack", "channel_id": "2"}]}
    assert app_client.post("/v1/bridges", json=bad, headers=AUTH).status_code == 422


def test_signed_slack_event_is_bridged_end_to_end(app_client, fakes):
    app_client.post("/v1/bridges", headers=AUTH, json={"name": "eng", "endpoints": [
        {"platform": "slack", "channel_id": "C1"}, {"platform": "webex", "channel_id": "R1"}]})
    raw = json.dumps({"type": "event_callback", "event": {
        "type": "message", "channel": "C1", "user": "U1", "text": "ship it", "ts": "5.0"}}).encode()
    ts = str(int(time.time()))
    sig = "v0=" + hmac.new(b"s3cret", f"v0:{ts}:".encode() + raw, hashlib.sha256).hexdigest()
    headers = {"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": sig, "Content-Type": "application/json"}
    assert app_client.post("/webhooks/slack", content=raw, headers=headers).status_code == 200
    channel, out = fakes[Platform.WEBEX].sent[0]
    assert channel == "R1" and out.text == "ship it" and out.author == "Ada"
    activity = app_client.get("/v1/activity", headers=AUTH).json()
    assert activity[0]["status"] == "delivered" and "ship it" not in json.dumps(activity)


def test_unsigned_webhook_rejected_and_unknown_platform(app_client):
    assert app_client.post("/webhooks/slack", content=b"{}").status_code == 401
    assert app_client.post("/webhooks/myspace", content=b"{}").status_code == 404


def test_bridges_seeded_from_config_once(monkeypatch, store, fakes):
    seed = '[{"name": "eng", "endpoints": [{"platform": "slack", "channel_id": "C1"}, ' \
           '{"platform": "teams", "channel_id": "T/C", "direction": "receive"}]}]'
    monkeypatch.setenv("SYNCBRIDGE_BRIDGES_JSON", seed)
    create_app(store=store, connectors=fakes, agent=None)
    create_app(store=store, connectors=fakes, agent=None)  # restart: no duplicate
    bridges = store.list_bridges()
    assert [b["name"] for b in bridges] == ["eng"]
    assert bridges[0]["endpoints"][1] == {"platform": "teams", "channel_id": "T/C", "direction": "receive"}


def test_gateway_mounts_syncbridge_when_enabled(monkeypatch, tmp_path):
    from esyncbridge_agents.gateway.app import create_app as create_gateway

    monkeypatch.setenv("AGENT_API_KEYS", "gw-key")
    monkeypatch.setenv("SYNCBRIDGE_API_KEYS", API_KEY)
    monkeypatch.setenv("SYNCBRIDGE_DB_PATH", str(tmp_path / "sync.db"))
    with TestClient(create_gateway()) as c:
        assert c.get("/sync/healthz").status_code != 200  # off by default
    monkeypatch.setenv("SYNCBRIDGE_ENABLED", "true")
    with TestClient(create_gateway()) as c:
        assert c.get("/sync/healthz").json()["ok"] is True
        assert c.get("/sync/v1/bridges").status_code == 401
        assert c.get("/sync/v1/bridges", headers=AUTH).json() == []
        assert c.get("/healthz").json()["ok"] is True  # gateway routes unaffected


def test_gmail_push_through_app_bridges_each_new_mail(monkeypatch, store, fakes):
    import base64
    import time as _time

    from syncbridge.connectors.gmail import GmailConnector

    for k, v in {"SYNCBRIDGE_API_KEYS": API_KEY, "GMAIL_PUSH_AUDIENCE": "aud", "GMAIL_PUSH_SA_EMAIL": "push@p.iam",
                 "GMAIL_OAUTH_CLIENT_ID": "i", "GMAIL_OAUTH_CLIENT_SECRET": "s", "GMAIL_OAUTH_REFRESH_TOKEN": "r"}.items():
        monkeypatch.setenv(k, v)
    gmail = GmailConnector()
    monkeypatch.setattr(gmail, "verify", lambda req: None)
    now_ms = str(int(_time.time() * 1000))
    pages = {"messages": {"messages": [{"id": "a"}, {"id": "b"}]},
             **{f"messages/{i}": {"id": i, "internalDate": now_ms,
                                  "payload": {"headers": [{"name": "From", "value": f"{i}@x.com"},
                                                          {"name": "Subject", "value": f"S-{i}"}]}} for i in "ab"}}
    monkeypatch.setattr(gmail, "_get", lambda mailbox, path, params=None: pages[path])
    connectors = {**fakes, Platform.GMAIL: gmail}
    store.create_bridge("mail", [(Platform.GMAIL, "team@x.com", "send"), (Platform.WEBEX, "R1", "receive")])
    app = create_app(store=store, connectors=connectors, agent=None,
                     engine=SyncEngine(store, connectors, sleep=lambda _: None))
    data = base64.b64encode(json.dumps({"emailAddress": "team@x.com", "historyId": "1"}).encode()).decode()
    with TestClient(app) as c:
        r = c.post("/webhooks/gmail", json={"message": {"data": data}})
        assert r.status_code == 200
        assert [out.subject for _, out in fakes[Platform.WEBEX].sent] == ["S-a", "S-b"]
        c.post("/webhooks/gmail", json={"message": {"data": data}})  # same push again: nothing new
        assert len(fakes[Platform.WEBEX].sent) == 2
