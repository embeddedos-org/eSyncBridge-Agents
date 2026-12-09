# Audit log ingestion (Google Admin SDK Reports API): spec

Part of eSyncBridge-Agents (`services/audit_ingest/`). This is a **no-upgrade** path to the data that Google's
BigQuery audit export provides: it pulls Google Workspace **login, OAuth-token, admin, SAML and Drive** audit
events on a schedule into your own BigQuery dataset, where you can query, alert on and retain them.

Why this instead of the BigQuery export: the native export requires higher Workspace / Cloud Identity editions.
The **Admin SDK Reports API** has no such edition gate; any Workspace admin can call it. The only cost is the
compute to run the poller.

## 1. What it does

```
Google Workspace --(Reports API)--> services/audit_ingest --> BigQuery --> queries / alerts / eSyncBridge-Agents
     login / token / admin / saml / drive audit streams
```

A small scheduled job calls the Reports API once per interval, asks "what happened since my last checkpoint",
normalizes each event and writes it to BigQuery.

## 2. The API

Base: `GET https://admin.googleapis.com/admin/reports/v1/activity/users/all/applications/{applicationName}`

| Stream | applicationName | What it gives |
|---|---|---|
| Login | `login` | sign-in/out, failed logins, suspicious logins, 2SV challenges |
| OAuth tokens | `token` | app authorizations (Grant/Revoke) + scopes |
| Admin | `admin` | every Admin-console change |
| SAML | `saml` | SSO sign-in events |
| Drive | `drive` | file access/share events |
| Groups | `groups` | membership changes |

Key params: `startTime` (RFC3339 checkpoint), `maxResults` + `pageToken` (pagination), `userKey=all`. Latency is
minutes (occasionally hours), so the poller re-scans a small overlap window and dedups on each event's unique id.

## 3. Auth model (keyless)

The Cloud Run Job runs **as** a service account that has domain-wide delegation for
`admin.reports.audit.readonly`. To call the Reports API it impersonates a Workspace admin (`IMPERSONATE_ADMIN`)
by self-signing a JWT through the IAM Credentials API, which needs `roles/iam.serviceAccountTokenCreator` on
itself. No key file is ever created.

## 4. Deployment

See [services/audit_ingest/README.md](../services/audit_ingest/README.md). The pieces are a Cloud Run Job,
triggered by Cloud Scheduler every 15 minutes, writing to an `audit` BigQuery dataset. `deploy.sh` provisions the
dataset, IAM, job and schedule in one run.

## 5. Alerts

Once events are in BigQuery, alerting is just queries: a new token grant to an app that is not on your
allow-list, `suspicious_login`, or security-relevant admin changes.

## 6. Paid alternative

Higher Workspace / Cloud Identity editions unlock Google's native **BigQuery export** (Reporting → BigQuery
export): no code, but an ongoing per-seat cost. The Reports API poller gets equivalent data for free.
