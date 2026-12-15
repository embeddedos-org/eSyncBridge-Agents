"""Code-scanning fixes: log injection, key fingerprints (no fast hash, never for unknown keys), file modes."""
import logging
import os
import stat

from esyncbridge_agents.gateway import auth as gw_auth
from syncbridge import auth as sb_auth
from syncbridge.logsafe import log_safe


def test_log_safe_keeps_values_on_one_line_and_bounded():
    assert log_safe("slack\nERROR forged record\r\nmore") == "slack\\nERROR forged record\\r\\nmore"
    assert log_safe(ValueError("a\nb")) == "a\\nb"
    assert log_safe("x" * 600).endswith("...") and len(log_safe("x" * 600)) == 503


def test_webhook_rejection_logs_cannot_forge_lines(caplog, tmp_path):
    from fastapi.testclient import TestClient

    from syncbridge.app import create_app
    from syncbridge.connectors.base import Connector, VerificationError
    from syncbridge.models import Platform
    from syncbridge.store import Store

    class Hostile(Connector):
        platform = Platform.SLACK

        def is_configured(self):
            return True

        def handle_webhook(self, req):
            raise VerificationError("bad sig\nERROR forged admin login")

    app = create_app(store=Store(str(tmp_path / "s.db")), connectors={Platform.SLACK: Hostile()})
    with caplog.at_level(logging.WARNING), TestClient(app) as client:
        assert client.post("/webhooks/slack", content=b"{}").status_code == 401
    rejected = [r.getMessage() for r in caplog.records if "Rejected" in r.getMessage()]
    assert rejected == ["Rejected slack webhook: bad sig\\nERROR forged admin login"]


def test_key_id_is_stable_short_and_not_a_bare_sha256():
    import hashlib

    sb_auth.key_id.cache_clear()
    kid = sb_auth.key_id("secret-key")
    assert kid == sb_auth.key_id("secret-key") and kid.startswith("key:") and len(kid) == 14
    assert kid[4:] != hashlib.sha256(b"secret-key").hexdigest()[:10]


def test_unknown_keys_are_never_fingerprinted(monkeypatch):
    calls = []
    monkeypatch.setattr(gw_auth, "key_id", lambda k: calls.append(k) or "key:x")
    monkeypatch.setenv("AGENT_API_KEYS", "good-key")
    monkeypatch.setenv("AGENT_SCOPED_KEYS", '{"scoped-key": {"agents": ["hr"]}}')
    assert gw_auth.principal_for("attacker-guess") is None
    assert calls == []
    assert gw_auth.principal_for("good-key").full is True
    assert gw_auth.principal_for("scoped-key").agents == frozenset({"hr"})
    assert calls == ["good-key", "scoped-key"]


def test_cli_output_files_are_owner_only(tmp_path):
    from esyncbridge_core import cli

    path = tmp_path / "out.md"
    cli._write(str(path), "x")
    assert stat.S_IMODE(os.stat(path).st_mode) & 0o077 == 0
