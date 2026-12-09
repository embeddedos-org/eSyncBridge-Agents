"""services/audit_ingest/main.py (Cloud Run job). google-cloud-bigquery and google-api-python-client are not installed,
so fake modules are put into sys.modules via monkeypatch (removed again after each test) and the script is loaded by
file path. google-auth IS installed and is used for real, except google.auth.default (no ADC lookups, no network)."""
import datetime as dt
import importlib.util
import json
import runpy
import sys
import types
from pathlib import Path

import google.auth
import pytest
from google.auth import iam
from google.oauth2 import service_account

MAIN = Path(__file__).resolve().parent.parent / "services" / "audit_ingest" / "main.py"
STUBBED = ("google.cloud", "google.cloud.bigquery", "googleapiclient", "googleapiclient.discovery")
BASE_ENV = {"GCP_PROJECT": "proj-1", "RUNTIME_SA_EMAIL": "audit-ingest@proj-1.iam.gserviceaccount.com",
            "IMPERSONATE_ADMIN": "reports-bot@example.com"}
_BEFORE = {name: sys.modules.get(name) for name in STUBBED}
OPTIONAL_ENV = ("BQ_DATASET", "BQ_EVENTS_TABLE", "BQ_CHECKPOINT_TABLE", "STREAMS", "OVERLAP_MINUTES", "LOOKBACK_HOURS")


# ---- fakes -------------------------------------------------------------------------------------------------------

class ScalarQueryParameter:
    def __init__(self, name, type_, value):
        self.name, self.type_, self.value = name, type_, value


class QueryJobConfig:
    def __init__(self, query_parameters=()):
        self.query_parameters = list(query_parameters)


class FakeJob:
    def __init__(self, rows):
        self.rows = rows
        self.waited = False

    def result(self):
        self.waited = True
        return iter(self.rows)


class FakeBQClient:
    def __init__(self, project=None):
        self.project = project
        self.queries = []   # (sql, params-dict, job)
        self.inserts = []   # (table, rows, row_ids)
        self.checkpoint_rows = []
        self.insert_results = []  # per-call error lists; default []

    def query(self, sql, job_config=None):
        params = {p.name: (p.type_, p.value) for p in job_config.query_parameters}
        job = FakeJob(self.checkpoint_rows if sql.lstrip().startswith("SELECT") else [])
        self.queries.append((sql, params, job))
        return job

    def insert_rows_json(self, table, rows, row_ids=None):
        self.inserts.append((table, list(rows), list(row_ids)))
        return self.insert_results.pop(0) if self.insert_results else []


class FakeReports:
    """svc.activities().list(**kw).execute() -> next page for that application."""

    def __init__(self, pages_by_app):
        self.pages = {app: list(pages) for app, pages in pages_by_app.items()}
        self.calls = []

    def activities(self):
        return self

    def list(self, **kw):
        self.calls.append(kw)
        page = self.pages[kw["applicationName"]].pop(0)
        return types.SimpleNamespace(execute=lambda: page if not isinstance(page, Exception) else _raise(page))


def _raise(e):
    raise e


def act(time, uq="q", email="a@example.com", name="login_success", **extra):
    return {"id": {"time": time, "uniqueQualifier": uq, "applicationName": "login"},
            "actor": {"email": email, "profileId": "p1"}, "ipAddress": "10.0.0.1",
            "events": [{"type": "login", "name": name, "parameters": [{"name": "k", "value": "v"}]}], **extra}


# ---- loader fixture ----------------------------------------------------------------------------------------------

@pytest.fixture
def load(monkeypatch):
    """Returns a loader: load(**env_overrides) -> freshly executed main.py module with fakes installed."""
    built = []

    def fake_build(service, version, credentials=None, cache_discovery=True):
        built.append({"service": service, "version": version, "credentials": credentials,
                      "cache_discovery": cache_discovery})
        return FakeReports({})

    bigquery = types.ModuleType("google.cloud.bigquery")
    bigquery.Client, bigquery.QueryJobConfig, bigquery.ScalarQueryParameter = (
        FakeBQClient, QueryJobConfig, ScalarQueryParameter)
    cloud = types.ModuleType("google.cloud")
    cloud.__path__ = []
    cloud.bigquery = bigquery
    discovery = types.ModuleType("googleapiclient.discovery")
    discovery.build = fake_build
    apiclient = types.ModuleType("googleapiclient")
    apiclient.__path__ = []
    apiclient.discovery = discovery
    for name, mod in zip(STUBBED, (cloud, bigquery, apiclient, discovery), strict=True):
        monkeypatch.setitem(sys.modules, name, mod)

    def _load(**env):
        for k in OPTIONAL_ENV:
            monkeypatch.delenv(k, raising=False)
        for k, v in {**BASE_ENV, **env}.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, v)
        spec = importlib.util.spec_from_file_location("audit_ingest_main_under_test", MAIN)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod._built = built
        return mod

    return _load


# ---- import-time configuration -----------------------------------------------------------------------------------

def test_config_defaults(load):
    m = load()
    assert (m.PROJECT, m.RUNTIME_SA, m.SUBJECT) == ("proj-1", BASE_ENV["RUNTIME_SA_EMAIL"], "reports-bot@example.com")
    assert m.STREAMS == ["login", "token", "admin", "saml", "drive"]
    assert (m.OVERLAP, m.LOOKBACK_HOURS) == (10, 24)
    assert m.events_ref == "proj-1.audit.events" and m.ckpt_ref == "proj-1.audit.checkpoints"
    assert isinstance(m.bq, FakeBQClient) and m.bq.project == "proj-1"


def test_config_overrides_and_stream_parsing(load):
    m = load(BQ_DATASET="sec", BQ_EVENTS_TABLE="ev", BQ_CHECKPOINT_TABLE="ck", STREAMS=" login, ,drive ,,",
             OVERLAP_MINUTES="5", LOOKBACK_HOURS="2")
    assert m.STREAMS == ["login", "drive"] and (m.OVERLAP, m.LOOKBACK_HOURS) == (5, 2)
    assert m.events_ref == "proj-1.sec.ev" and m.ckpt_ref == "proj-1.sec.ck"


@pytest.mark.parametrize("missing", ["GCP_PROJECT", "RUNTIME_SA_EMAIL", "IMPERSONATE_ADMIN"])
def test_required_env_vars(load, missing):
    with pytest.raises(KeyError, match=missing):
        load(**{missing: None})


def test_non_integer_overlap_fails_fast(load):
    with pytest.raises(ValueError):
        load(OVERLAP_MINUTES="ten")


# ---- normalize ---------------------------------------------------------------------------------------------------

def test_normalize_full_activity(load):
    m = load()
    item = act("2024-05-01T10:00:00.123Z", uq="-42")
    row = m.normalize(item, "login")
    assert row["event_uid"] == "2024-05-01T10:00:00.123Z|-42|login"
    assert row["source"] == "login" and row["ts"] == "2024-05-01T10:00:00.123Z"
    assert (row["actor_email"], row["actor_profile_id"], row["ip_address"]) == ("a@example.com", "p1", "10.0.0.1")
    assert (row["event_type"], row["event_name"]) == ("login", "login_success")
    assert json.loads(row["params_json"]) == [{"name": "k", "value": "v"}]
    assert json.loads(row["raw_json"]) == item
    ingested = dt.datetime.fromisoformat(row["ingested_at"])
    assert ingested.tzinfo is not None and abs(dt.datetime.now(dt.UTC) - ingested) < dt.timedelta(seconds=5)


def test_normalize_sparse_activity(load):
    m = load()
    row = m.normalize({}, "token")
    assert row["event_uid"] == "None|None|token"
    assert all(row[k] is None for k in ("ts", "actor_email", "actor_profile_id", "ip_address", "event_type",
                                        "event_name"))
    assert row["params_json"] == "[]" and row["raw_json"] == "{}"
    empty_events = m.normalize({"id": {"time": "t"}, "events": []}, "token")
    assert empty_events["event_name"] is None and empty_events["params_json"] == "[]"


def test_normalize_uses_first_event_but_keeps_all_in_raw(load):
    m = load()
    item = act("t1")
    item["events"].append({"type": "x", "name": "second"})
    row = m.normalize(item, "admin")
    assert row["event_name"] == "login_success" and "second" in row["raw_json"]


def test_event_uid_distinguishes_streams_and_qualifiers(load):
    m = load()
    a = m.normalize(act("t", uq="1"), "login")["event_uid"]
    assert a != m.normalize(act("t", uq="1"), "saml")["event_uid"]
    assert a != m.normalize(act("t", uq="2"), "login")["event_uid"]
    assert a == m.normalize(act("t", uq="1", email="other@example.com"), "login")["event_uid"]  # stable dedup key


# ---- checkpoints -------------------------------------------------------------------------------------------------

def test_get_checkpoint_subtracts_overlap_and_uses_query_parameter(load):
    m = load(OVERLAP_MINUTES="15")
    m.bq.checkpoint_rows = [{"last_ts": dt.datetime(2024, 5, 1, 12, 0, 0, 500000, tzinfo=dt.UTC)}]
    hostile = "login' OR 1=1 --"
    assert m.get_checkpoint(hostile) == "2024-05-01T11:45:00.000Z"
    sql, params, job = m.bq.queries[0]
    assert sql == "SELECT last_ts FROM `proj-1.audit.checkpoints` WHERE application=@app"
    assert hostile not in sql and params == {"app": ("STRING", hostile)} and job.waited


def test_get_checkpoint_converts_other_timezones_to_utc(load):
    m = load(OVERLAP_MINUTES="0")
    plus2 = dt.timezone(dt.timedelta(hours=2))
    m.bq.checkpoint_rows = [{"last_ts": dt.datetime(2024, 1, 1, 1, 30, tzinfo=plus2)}]
    assert m.get_checkpoint("login") == "2023-12-31T23:30:00.000Z"


@pytest.mark.parametrize("rows", [[], [{"last_ts": None}]])
def test_get_checkpoint_first_run_uses_lookback(load, rows):
    m = load(LOOKBACK_HOURS="3")
    m.bq.checkpoint_rows = rows
    before = dt.datetime.now(dt.UTC).replace(microsecond=0) - dt.timedelta(hours=3)
    start = dt.datetime.strptime(m.get_checkpoint("drive"), "%Y-%m-%dT%H:%M:%S.000Z").replace(tzinfo=dt.UTC)
    after = dt.datetime.now(dt.UTC) - dt.timedelta(hours=3)
    assert before <= start <= after


def test_set_checkpoint_merge_is_parameterized_and_awaited(load):
    m = load()
    m.set_checkpoint("saml", "2024-05-01T10:00:00.123Z")
    sql, params, job = m.bq.queries[0]
    assert "MERGE `proj-1.audit.checkpoints` T" in sql
    assert "TIMESTAMP(@ts)" in sql and "@app AS application" in sql
    assert "WHEN MATCHED THEN UPDATE SET last_ts = S.last_ts" in sql and "WHEN NOT MATCHED THEN INSERT" in sql
    assert "saml" not in sql and "2024-05-01" not in sql
    assert params == {"app": ("STRING", "saml"), "ts": ("STRING", "2024-05-01T10:00:00.123Z")}
    assert job.waited  # DML errors surface here instead of being lost


# ---- insert_events -----------------------------------------------------------------------------------------------

def test_insert_events_empty_is_noop(load):
    m = load()
    m.insert_events([])
    assert m.bq.inserts == []


def test_insert_events_uses_event_uid_as_insert_id(load):
    m = load()
    rows = [m.normalize(act("t1", uq="a"), "login"), m.normalize(act("t2", uq="b"), "login")]
    m.insert_events(rows)
    table, sent, ids = m.bq.inserts[0]
    assert table == "proj-1.audit.events" and sent == rows and ids == ["t1|a|login", "t2|b|login"]


def test_insert_events_raises_with_first_three_errors(load):
    m = load()
    m.bq.insert_results = [[{"index": i, "errors": [f"e{i}"]} for i in range(5)]]
    with pytest.raises(RuntimeError) as e:
        m.insert_events([m.normalize(act("t"), "login")])
    msg = str(e.value)
    assert msg.startswith("BigQuery insert errors:") and "e2" in msg and "e3" not in msg


# ---- poll_stream -------------------------------------------------------------------------------------------------

def test_poll_stream_paginates_and_advances_hwm(load, capsys):
    m = load()
    m.bq.checkpoint_rows = [{"last_ts": dt.datetime(2024, 5, 1, 10, 10, tzinfo=dt.UTC)}]
    svc = FakeReports({"login": [
        {"items": [act("2024-05-01T10:05:00.000Z", "1"), act("2024-05-01T10:30:00.250Z", "2")], "nextPageToken": "p2"},
        {"items": [act("2024-05-01T10:20:00.000Z", "3")], "nextPageToken": "p3"},
        {"items": [act("2024-05-01T10:15:00.000Z", "4")]},
    ]})
    assert m.poll_stream(svc, "login") == 4
    assert [c["pageToken"] for c in svc.calls] == [None, "p2", "p3"]
    for c in svc.calls:  # same window for every page
        assert c == {**c, "userKey": "all", "applicationName": "login", "startTime": "2024-05-01T10:00:00.000Z",
                     "maxResults": 1000}
    assert [len(rows) for _, rows, _ in m.bq.inserts] == [2, 1, 1]  # one insert per page
    merges = [(sql, p) for sql, p, _ in m.bq.queries if "MERGE" in sql]
    assert len(merges) == 1 and merges[0][1]["ts"] == ("STRING", "2024-05-01T10:30:00.250Z")  # max, not last
    assert "[login] ingested 4 events (startTime=2024-05-01T10:00:00.000Z, newHWM=2024-05-01T10:30:00.250Z)" in (
        capsys.readouterr().out)


def test_poll_stream_no_events_leaves_checkpoint_alone(load):
    m = load()
    svc = FakeReports({"token": [{}]})  # Reports API omits "items" when empty
    assert m.poll_stream(svc, "token") == 0
    assert m.bq.inserts == [] and not any("MERGE" in sql for sql, _, _ in m.bq.queries)


def test_poll_stream_hwm_ignores_items_without_time_and_never_drops_below_start(load):
    m = load(OVERLAP_MINUTES="10")
    m.bq.checkpoint_rows = [{"last_ts": dt.datetime(2024, 5, 1, 12, 0, tzinfo=dt.UTC)}]
    svc = FakeReports({"admin": [{"items": [{"id": {"uniqueQualifier": "x"}}, act("2024-05-01T11:50:00.000Z")]}]})
    assert m.poll_stream(svc, "admin") == 2
    ts = [p["ts"][1] for sql, p, _ in m.bq.queries if "MERGE" in sql]
    assert ts == ["2024-05-01T11:50:00.000Z"]  # == startTime; nothing newer seen


def test_poll_stream_insert_failure_mid_pagination_does_not_advance_checkpoint(load):
    m = load()
    m.bq.insert_results = [[], [{"index": 0, "errors": ["quota"]}]]
    svc = FakeReports({"drive": [{"items": [act("2024-05-01T10:00:00.000Z")], "nextPageToken": "p2"},
                                 {"items": [act("2024-05-01T11:00:00.000Z")], "nextPageToken": "p3"}]})
    with pytest.raises(RuntimeError, match="quota"):
        m.poll_stream(svc, "drive")
    assert len(svc.calls) == 2  # stopped; page 3 never requested
    assert not any("MERGE" in sql for sql, _, _ in m.bq.queries)  # next run re-reads; insertId/event_uid dedup


def test_poll_stream_api_error_propagates_without_checkpoint(load):
    m = load()
    svc = FakeReports({"saml": [{"items": [act("t")], "nextPageToken": "p2"}, RuntimeError("HttpError 403")]})
    with pytest.raises(RuntimeError, match="403"):
        m.poll_stream(svc, "saml")
    assert not any("MERGE" in sql for sql, _, _ in m.bq.queries)


# ---- main / reports_client ---------------------------------------------------------------------------------------

def test_main_isolates_failing_streams(load, monkeypatch, capsys):
    m = load(STREAMS="login,token,drive")
    svc = FakeReports({"login": [{"items": [act("2024-05-01T10:00:00.000Z", "1"), act("2024-05-01T10:01:00.000Z")]}],
                       "token": [RuntimeError("token API exploded")],
                       "drive": [{"items": [act("2024-05-01T10:02:00.000Z")]}]})
    monkeypatch.setattr(m, "reports_client", lambda: svc)
    m.main()
    out = capsys.readouterr().out
    assert "[token] ERROR: token API exploded" in out
    assert "[drive] ingested 1 events" in out
    assert out.rstrip().endswith("done: 3 events across 3 streams")
    assert [c["applicationName"] for c in svc.calls] == ["login", "token", "drive"]


def test_main_fails_if_credentials_cannot_be_built(load, monkeypatch):
    m = load()
    monkeypatch.setattr(m, "reports_client", lambda: _raise(RuntimeError("no ADC")))
    with pytest.raises(RuntimeError, match="no ADC"):
        m.main()


class FakeSourceCreds:
    def __init__(self):
        self.refreshed_with = None

    def refresh(self, request):
        self.refreshed_with = request


def test_reports_client_uses_keyless_domain_wide_delegation(load, monkeypatch):
    m = load()
    src = FakeSourceCreds()
    asked = []
    monkeypatch.setattr(google.auth, "default", lambda scopes=None: asked.append(scopes) or (src, "proj-1"))
    m.reports_client()
    assert asked == [["https://www.googleapis.com/auth/iam"]]
    assert src.refreshed_with is not None  # source token fetched before signing
    b = m._built[0]
    assert (b["service"], b["version"], b["cache_discovery"]) == ("admin", "reports_v1", False)
    creds = b["credentials"]
    assert isinstance(creds, service_account.Credentials)
    assert creds.service_account_email == BASE_ENV["RUNTIME_SA_EMAIL"]
    assert creds._subject == "reports-bot@example.com"
    assert creds._scopes == ["https://www.googleapis.com/auth/admin.reports.audit.readonly"]
    assert creds._token_uri == "https://oauth2.googleapis.com/token"
    assert isinstance(creds.signer, iam.Signer)  # IAM signBlob, no private key file
    assert creds.signer._service_account_email == BASE_ENV["RUNTIME_SA_EMAIL"]
    assert creds.signer._credentials is src


def test_script_entry_point_runs_main(load, monkeypatch, capsys):
    load(STREAMS="login")  # installs fakes + env
    src = FakeSourceCreds()
    monkeypatch.setattr(google.auth, "default", lambda scopes=None: (src, "proj-1"))
    svc = FakeReports({"login": [{}]})
    monkeypatch.setattr(sys.modules["googleapiclient.discovery"], "build", lambda *a, **k: svc)
    runpy.run_path(str(MAIN), run_name="__main__")
    out = capsys.readouterr().out
    assert "[login] ingested 0 events" in out and "done: 0 events across 1 streams" in out


def test_stubs_do_not_leak_between_tests():
    """Runs after the tests above (file order): monkeypatch must have removed every fake module."""
    import google

    assert {name: sys.modules.get(name) for name in STUBBED} == _BEFORE
    assert getattr(google, "cloud", None) is _BEFORE["google.cloud"]
