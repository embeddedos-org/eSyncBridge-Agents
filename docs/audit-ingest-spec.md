# EoS Agents — Audit Log Ingestion (Google Admin SDK Reports API) — Spec

Part of `eSyncBridge-Agents` (formerly `eos-agents`) (`connectors/gworkspace/` + `services/audit_ingest/`). This is the
**no-upgrade** path to the same data BigQuery audit export would give you: it pulls Google
Workspace **login, OAuth-token, admin, SAML, Drive** (etc.) audit events on a schedule into
your own store, where the platform can query, alert, and retain them.

Why this instead of BigQuery export: the BigQuery audit export is gated to Enterprise-tier /
Cloud Identity Premium licenses, which EoS's nonprofit/Business Workspace doesn't include.
The **Admin SDK Reports API** has no such edition gate — any Workspace admin can call it. Cost
is only the compute to run the poller.

---

## Already provisioned (done in the Google consoles)

These steps are complete — the poller can authenticate today:

- **GCP project:** `crafty-student-509000-i5` — migrate to a dedicated project later if desired.
- **Admin SDK API:** Enabled on that project.
- **Service account:** `audit-ingest@crafty-student-509000-i5.iam.gserviceaccount.com`
  - **OAuth2 Client / Unique ID:** `110240415563685085344`
  - **No JSON key** was created — use workload identity for the runtime credential.
- **Domain-wide delegation:** Authorized in Admin console for Client ID `110240415563685085344` with scope `https://www.googleapis.com/auth/admin.reports.audit.readonly`.

**Still to do (code/runtime, not console):** choose the impersonated admin (any existing admin works — `srikanth@embeddedos.org` today, or a least-privilege `reports-bot@embeddedos.org` with only the Reports privilege), wire workload identity, and deploy the poller (see `services/audit_ingest/`).

---

## 1. What you're building

```
Google Workspace --(Reports API)--> services/audit_ingest --> BigQuery --> queries / alerts / eSyncBridge-Agents
     login / token / admin / saml / drive audit streams
```

A small scheduled service (the "poller") that calls the Reports API once per interval, asks
"what happened since my last checkpoint," normalizes each event, and writes it to BigQuery.
Everything downstream (dashboards, pending_actions, custom alerting) reads from that store.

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

Key params: `startTime` (RFC3339 checkpoint), `maxResults` + `pageToken` (pagination),
`userKey=all`. Latency is minutes (occasionally hours), so the poller re-scans a small
overlap window and dedups on each event's unique id.

## 3. Deployment

See `services/audit_ingest/` for the implementation (`main.py`), container, and `deploy.sh`.
Architecture: Cloud Run Job (keyless, runs AS the audit-ingest SA, impersonates an admin via
domain-wide delegation) triggered by Cloud Scheduler every 15 min, writing to the `audit`
BigQuery dataset. `deploy.sh` provisions the dataset, IAM, job, and schedule in one run.

## 4. Alerts
Once events land in BigQuery, alerting is just queries (new token Grant to an un-allowlisted
app, suspicious_login, admin security change). Complements the Admin-console OAuth-grant
activity rule already live.

## 5. Paid alternative
Cloud Identity Premium / Enterprise edition unlocks Google's native **BigQuery export**
(Reporting -> BigQuery export) — zero code but ongoing per-seat cost (not covered by the
nonprofit grant). The Reports API poller above gets the same data for free.
