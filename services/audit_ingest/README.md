# EoS Audit Poller — deploy guide

Pulls Google Workspace audit logs (login, token, admin, saml, drive) into BigQuery
on a 15-minute schedule, using the service account + domain-wide delegation already
set up. No key file — keyless via IAM `signJwt`.

**Files:** `main.py` (the poller), `requirements.txt`, `Dockerfile`, `deploy.sh`.

**Already done in the console (nothing to redo):**
- Admin SDK API enabled on project `crafty-student-509000-i5`.
- Service account `audit-ingest@crafty-student-509000-i5.iam.gserviceaccount.com` (Client ID `110240415563685085344`), no key.
- Domain-wide delegation for scope `admin.reports.audit.readonly`.

---

## Fastest path — Cloud Shell (all in the browser)

1. Open **Cloud Shell** (the `>_` terminal icon, top-right of the Cloud Console). It's already authenticated as you.
2. Upload these files (Cloud Shell ⋮ menu → **Upload**), or `git clone` the repo and `cd services/audit_ingest`.
3. Run:
   ```bash
   chmod +x deploy.sh
   ./deploy.sh
   ```
   The script enables the needed APIs, creates the BigQuery `audit.events` + `audit.checkpoints` tables, grants the service account the two IAM roles it needs, builds + deploys the Cloud Run Job from source, wires the Cloud Scheduler trigger, and runs it once.
4. Verify:
   ```bash
   bq query --nouse_legacy_sql \
     'SELECT source, COUNT(*) c FROM `crafty-student-509000-i5.audit.events` GROUP BY source ORDER BY c DESC'
   ```

That's the entire deploy. From then on it runs every 15 minutes on its own.

---

## Choices baked in (change in `deploy.sh` top block)

- **Impersonated admin:** `srikanth@embeddedos.org` (works today). For least privilege, create a `reports-bot@embeddedos.org` admin that holds only the **Reports** privilege and set `IMPERSONATE_ADMIN` to it.
- **Datastore:** BigQuery (`audit` dataset) — the queryable store you originally wanted from BigQuery export, populated by the poller instead, with no edition upgrade.
- **Schedule:** every 15 min (`*/15 * * * *`).
- **Streams:** login, token, admin, saml, drive (env var `STREAMS`).

## Notes
- First run per stream looks back `LOOKBACK_HOURS` (24h); after that it resumes from each stream's checkpoint minus a 10-min overlap, and dedups on `event_uid`.
- Reports API data has mild latency (minutes, occasionally hours) — the overlap + dedup handle it.
- To add alerting, query `audit.events` (e.g. new `token`/Grant to an un-allowlisted app) — this complements the Admin-console OAuth-grant alert rule already live.
