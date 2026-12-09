# Workspace audit poller: deploy guide

Pulls Google Workspace audit logs (login, token, admin, saml, drive) into BigQuery on a 15-minute schedule.
Keyless: the Cloud Run job runs as a service account that signs its own domain-wide-delegation JWT through the
IAM Credentials API, so no JSON key file exists.

**Files:** `main.py` (the poller), `requirements.txt`, `Dockerfile`, `deploy.sh`.
Background and design: [docs/audit-ingest-spec.md](../../docs/audit-ingest-spec.md).

## One-time console setup (per organization)

1. Pick (or create) a GCP project and enable the **Admin SDK API**.
2. Create a service account, e.g. `audit-ingest@<project>.iam.gserviceaccount.com`. Do **not** create a key.
3. In the Google Admin console → Security → API controls → **Domain-wide delegation**, authorize the service
   account's client ID for the scope `https://www.googleapis.com/auth/admin.reports.audit.readonly`.
4. Choose the admin to impersonate. For least privilege, create a dedicated admin (e.g. `reports-bot@<your-domain>`)
   whose role holds only the **Reports** privilege.

## Deploy (Cloud Shell or any machine with gcloud + bq)

```bash
cd services/audit_ingest
PROJECT=<your-project-id> IMPERSONATE_ADMIN=reports-bot@<your-domain> ./deploy.sh
```

The script is idempotent. It enables the needed APIs, creates the BigQuery `audit.events` and
`audit.checkpoints` tables, grants the service account the IAM roles it needs, deploys the Cloud Run Job from
source, creates the Cloud Scheduler trigger and runs it once. Optional overrides: `REGION`, `RUNTIME_SA`, `JOB`,
`SCHEDULE`, `DATASET`.

Verify:

```bash
bq query --nouse_legacy_sql \
  'SELECT source, COUNT(*) c FROM `<your-project-id>.audit.events` GROUP BY source ORDER BY c DESC'
```

## Notes

- The first run per stream looks back `LOOKBACK_HOURS` (24h). After that each stream resumes from its checkpoint
  minus a 10-minute overlap, and rows are deduplicated on `event_uid`.
- Reports API data can lag by minutes (occasionally hours); the overlap and dedup handle that.
- Alerting is just queries on `audit.events`, e.g. a new `token` grant to an app that is not on your allow-list.
- Cost: Cloud Run Jobs, Cloud Scheduler and BigQuery all have free usage tiers. Check the current limits for your
  volume.
