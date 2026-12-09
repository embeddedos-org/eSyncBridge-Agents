"""Salesforce adapter: a Flow (HTTP Callout action) or Apex calls the agent and gets an answer back.

Salesforce Setup -> Named Credentials / External Credentials:
  URL:    https://<gateway>
  Header: X-Webhook-Secret: <SALESFORCE_WEBHOOK_SECRET>
Flow HTTP Callout: POST /webhooks/salesforce with {"object_name": "Opportunity", "record_id": "{!$Record.Id}",
                                                  "question": "Summarize next steps"}
Response: {"answer": "..."} which the Flow can write to a field or a Chatter post.
"""
from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from .. import ai, config
from ..connectors import salesforce
from ..connectors.http import ConnectorError
from ..gateway.auth import require_shared_secret

router = APIRouter()


class SalesforceEvent(BaseModel):
    question: str
    object_name: str | None = None
    record_id: str | None = None


@router.post("/webhooks/salesforce")
def salesforce_event(event: SalesforceEvent, x_webhook_secret: str | None = Header(default=None),
    x_eos_webhook_secret: str | None = Header(default=None)) -> dict:
    require_shared_secret("SALESFORCE_WEBHOOK_SECRET", x_webhook_secret or x_eos_webhook_secret)  # legacy header
    prompt = event.question
    if event.object_name and event.record_id:
        if not all(config.env(v) for v in ("SF_INSTANCE_URL", "SF_CLIENT_ID", "SF_CLIENT_SECRET")):
            raise HTTPException(503, "Salesforce connector is not configured")
        try:
            record = salesforce.salesforce_get_record(event.object_name, event.record_id)
        except ConnectorError as e:  # bad id / upstream error -> 502, like /v1/tools
            raise HTTPException(502, f"Salesforce lookup failed: {e}") from e
        prompt = f"{event.question}\n\nSalesforce {event.object_name} record:\n{record}"
    answer = ai.ask([("user", prompt)], use_tools=False) or ""
    return {"answer": answer}
