#!/usr/bin/env python3
"""
eSyncBridge-Agents — Google Workspace audit-log poller.

Pulls Admin SDK Reports API activity streams (login, token, admin, saml, drive)
on each run and writes normalized events into BigQuery. Designed to run as a
Cloud Run Job triggered by Cloud Scheduler (e.g. every 15 minutes).

Auth model (NO KEY FILE):
  The Cloud Run job runs AS the service account
  audit-ingest@<project>.iam.gserviceaccount.com. That SA has
  domain-wide delegation for scope admin.reports.audit.readonly. To call the
  Reports API it must impersonate a Workspace admin (IMPERSONATE_ADMIN). We do
  that WITHOUT a key by having the SA self-sign a JWT via the IAM Credentials
  API (google.auth.iam.Signer), which requires the SA to hold
  roles/iam.serviceAccountTokenCreator on itself (granted in deploy.sh).

Env vars (all set by deploy.sh):
  GCP_PROJECT          your GCP project id
  RUNTIME_SA_EMAIL     audit-ingest@<project>.iam.gserviceaccount.com
  IMPERSONATE_ADMIN    an admin to impersonate, e.g. reports-bot@example.com
  BQ_DATASET           default: audit
  BQ_EVENTS_TABLE      default: events
  BQ_CHECKPOINT_TABLE  default: checkpoints
  STREAMS              default: login,token,admin,saml,drive
  OVERLAP_MINUTES      default: 10   (re-scan window; dedup handles the overlap)
  LOOKBACK_HOURS       default: 24   (first run, per stream)
"""

import datetime as dt
import json
import os

import google.auth
from google.auth import iam
from google.auth.transport.requests import Request
from google.cloud import bigquery
from google.oauth2 import service_account
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/admin.reports.audit.readonly"]
TOKEN_URI = "https://oauth2.googleapis.com/token"  # noqa: S105 - public endpoint URL, not a secret

PROJECT = os.environ["GCP_PROJECT"]
RUNTIME_SA = os.environ["RUNTIME_SA_EMAIL"]
SUBJECT = os.environ["IMPERSONATE_ADMIN"]
DATASET = os.environ.get("BQ_DATASET", "audit")
EVENTS_TABLE = os.environ.get("BQ_EVENTS_TABLE", "events")
CHECKPOINT_TABLE = os.environ.get("BQ_CHECKPOINT_TABLE", "checkpoints")
STREAMS = [s.strip() for s in os.environ.get(
    "STREAMS", "login,token,admin,saml,drive").split(",") if s.strip()]
OVERLAP = int(os.environ.get("OVERLAP_MINUTES", "10"))
LOOKBACK_HOURS = int(os.environ.get("LOOKBACK_HOURS", "24"))

bq = bigquery.Client(project=PROJECT)
events_ref = f"{PROJECT}.{DATASET}.{EVENTS_TABLE}"
ckpt_ref = f"{PROJECT}.{DATASET}.{CHECKPOINT_TABLE}"


def reports_client():
    """Build an Admin SDK Reports client using keyless domain-wide delegation."""
    source_creds, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/iam"])
    request = Request()
    source_creds.refresh(request)
    # SA self-signs a JWT (needs roles/iam.serviceAccountTokenCreator on itself).
    signer = iam.Signer(request, source_creds, RUNTIME_SA)
    delegated = service_account.Credentials(
        signer=signer,
        service_account_email=RUNTIME_SA,
        token_uri=TOKEN_URI,
        scopes=SCOPES,
        subject=SUBJECT,  # the admin being impersonated
    )
    return build("admin", "reports_v1", credentials=delegated,
                 cache_discovery=False)


def get_checkpoint(app: str) -> str:
    """Return RFC3339 startTime for this stream (checkpoint minus overlap)."""
    q = f"SELECT last_ts FROM `{ckpt_ref}` WHERE application=@app"  # noqa: S608 - table from deploy config; value bound
    job = bq.query(q, job_config=bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("app", "STRING", app)]))
    rows = list(job.result())
    if rows and rows[0]["last_ts"]:
        start = rows[0]["last_ts"] - dt.timedelta(minutes=OVERLAP)
    else:
        start = dt.datetime.now(dt.UTC) - dt.timedelta(hours=LOOKBACK_HOURS)
    return start.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def set_checkpoint(app: str, ts_iso: str):
    """Transactional upsert of the per-stream high-water mark (DML MERGE)."""
    merge = f"""
    MERGE `{ckpt_ref}` T
    USING (SELECT @app AS application, TIMESTAMP(@ts) AS last_ts) S
    ON T.application = S.application
    WHEN MATCHED THEN UPDATE SET last_ts = S.last_ts
    WHEN NOT MATCHED THEN INSERT (application, last_ts) VALUES (S.application, S.last_ts)
    """  # noqa: S608 - table from deploy config; values bound as @params
    bq.query(merge, job_config=bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("app", "STRING", app),
        bigquery.ScalarQueryParameter("ts", "STRING", ts_iso),
    ])).result()


def normalize(item: dict, app: str) -> dict:
    """Flatten a Reports API activity into one event row."""
    eid = item.get("id", {})
    actor = item.get("actor", {})
    events = item.get("events", [{}])
    ev = events[0] if events else {}
    unique_id = f'{eid.get("time")}|{eid.get("uniqueQualifier")}|{app}'
    return {
        "event_uid": unique_id,          # dedup key
        "source": app,
        "ts": eid.get("time"),
        "actor_email": actor.get("email"),
        "actor_profile_id": actor.get("profileId"),
        "ip_address": item.get("ipAddress"),
        "event_type": ev.get("type"),
        "event_name": ev.get("name"),
        "params_json": json.dumps(ev.get("parameters", [])),
        "raw_json": json.dumps(item),
        "ingested_at": dt.datetime.now(dt.UTC).isoformat(),
    }


def insert_events(rows: list):
    if not rows:
        return
    # insertId = event_uid gives BigQuery best-effort dedup inside its window;
    # the event_uid column lets downstream dedup definitively.
    errors = bq.insert_rows_json(
        events_ref, rows, row_ids=[r["event_uid"] for r in rows])
    if errors:
        raise RuntimeError(f"BigQuery insert errors: {errors[:3]}")


def poll_stream(svc, app: str):
    start = get_checkpoint(app)
    max_ts = start
    page = None
    count = 0
    while True:
        resp = svc.activities().list(
            userKey="all", applicationName=app,
            startTime=start, maxResults=1000, pageToken=page).execute()
        items = resp.get("items", [])
        rows = [normalize(it, app) for it in items]
        insert_events(rows)
        count += len(rows)
        for it in items:
            t = it.get("id", {}).get("time")
            if t and t > max_ts:
                max_ts = t
        page = resp.get("nextPageToken")
        if not page:
            break
    if count:
        set_checkpoint(app, max_ts)
    print(f"[{app}] ingested {count} events (startTime={start}, newHWM={max_ts})")
    return count


def main():
    svc = reports_client()
    total = 0
    for app in STREAMS:
        try:
            total += poll_stream(svc, app)
        except Exception as e:  # noqa: BLE001 - one bad stream shouldn't kill the rest
            print(f"[{app}] ERROR: {e}")
    print(f"done: {total} events across {len(STREAMS)} streams")


if __name__ == "__main__":
    main()
