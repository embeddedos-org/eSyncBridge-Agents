#!/usr/bin/env bash
# One-shot deploy for the eSyncBridge-Agents Workspace audit poller.
# Run from this folder in Cloud Shell (or any machine with gcloud + bq).
# It is idempotent — safe to re-run.
set -euo pipefail

# ---- CONFIG (set via environment) -------------------------------------------
#   PROJECT=my-gcp-project IMPERSONATE_ADMIN=reports-bot@example.com ./deploy.sh
PROJECT="${PROJECT:?set PROJECT to your GCP project id}"
IMPERSONATE_ADMIN="${IMPERSONATE_ADMIN:?set IMPERSONATE_ADMIN to a Workspace admin with the Reports privilege}"
REGION="${REGION:-us-central1}"                          # Cloud Run + Scheduler region
RUNTIME_SA="${RUNTIME_SA:-audit-ingest@${PROJECT}.iam.gserviceaccount.com}"  # create it first (see README)
JOB="${JOB:-audit-poller}"
SCHEDULE="${SCHEDULE:-*/15 * * * *}"                     # every 15 minutes
DATASET="${DATASET:-audit}"
# ----------------------------------------------------------------------------

gcloud config set project "$PROJECT"

echo "==> Enabling required APIs"
gcloud services enable \
  run.googleapis.com cloudbuild.googleapis.com cloudscheduler.googleapis.com \
  bigquery.googleapis.com iamcredentials.googleapis.com

echo "==> Creating BigQuery dataset + tables"
bq --location="$REGION" mk --dataset --force "${PROJECT}:${DATASET}" || true
bq mk --table --force "${PROJECT}:${DATASET}.events" \
  event_uid:STRING,source:STRING,ts:TIMESTAMP,actor_email:STRING,actor_profile_id:STRING,ip_address:STRING,event_type:STRING,event_name:STRING,params_json:STRING,raw_json:STRING,ingested_at:TIMESTAMP
bq mk --table --force "${PROJECT}:${DATASET}.checkpoints" \
  application:STRING,last_ts:TIMESTAMP

echo "==> Granting the runtime SA permission to self-sign JWTs (keyless DWD)"
gcloud iam service-accounts add-iam-policy-binding "$RUNTIME_SA" \
  --member="serviceAccount:${RUNTIME_SA}" \
  --role="roles/iam.serviceAccountTokenCreator"

echo "==> Granting the runtime SA write access to BigQuery"
gcloud projects add-iam-policy-binding "$PROJECT" \
  --member="serviceAccount:${RUNTIME_SA}" \
  --role="roles/bigquery.dataEditor" --condition=None
gcloud projects add-iam-policy-binding "$PROJECT" \
  --member="serviceAccount:${RUNTIME_SA}" \
  --role="roles/bigquery.jobUser" --condition=None

echo "==> Building + deploying the Cloud Run Job (from source)"
gcloud run jobs deploy "$JOB" \
  --source . \
  --region "$REGION" \
  --service-account "$RUNTIME_SA" \
  --set-env-vars "GCP_PROJECT=${PROJECT},RUNTIME_SA_EMAIL=${RUNTIME_SA},IMPERSONATE_ADMIN=${IMPERSONATE_ADMIN},BQ_DATASET=${DATASET}"

echo "==> Letting the runtime SA invoke the job (for Scheduler)"
gcloud run jobs add-iam-policy-binding "$JOB" --region "$REGION" \
  --member="serviceAccount:${RUNTIME_SA}" --role="roles/run.invoker"

echo "==> Creating the Cloud Scheduler trigger (every 15 min)"
JOB_URL="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT}/jobs/${JOB}:run"
gcloud scheduler jobs create http "${JOB}-trigger" \
  --location "$REGION" \
  --schedule "$SCHEDULE" \
  --uri "$JOB_URL" \
  --http-method POST \
  --oauth-service-account-email "$RUNTIME_SA" \
  || gcloud scheduler jobs update http "${JOB}-trigger" \
     --location "$REGION" --schedule "$SCHEDULE" --uri "$JOB_URL" \
     --http-method POST --oauth-service-account-email "$RUNTIME_SA"

echo "==> Kicking off one run now to verify"
gcloud run jobs execute "$JOB" --region "$REGION"

echo "Done. Check results:  bq query --nouse_legacy_sql 'SELECT source, COUNT(*) FROM \`${PROJECT}.${DATASET}.events\` GROUP BY source'"
