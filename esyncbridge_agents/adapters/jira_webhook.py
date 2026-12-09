"""Jira adapter: Jira Automation calls the agent, and the agent comments back on the issue.

Jira -> Project settings -> Automation -> rule (e.g. "Issue created") -> action "Send web request":
  URL:     https://<gateway>/webhooks/jira
  Method:  POST
  Headers: X-Webhook-Secret: <JIRA_WEBHOOK_SECRET>
  Body:    {"issue_key": "{{issue.key}}", "action": "triage"}

Actions: summarize | triage | reply (reply uses "question" from the body).
Requires the Jira connector env vars (JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN).
"""
from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from .. import ai, config
from ..connectors import jira
from ..connectors.http import ConnectorError
from ..gateway.auth import require_shared_secret

log = logging.getLogger(__name__)
router = APIRouter()

PROMPTS = {
    "summarize": "Summarize this Jira issue in 3-5 bullet points for the team.",
    "triage": (
        "Triage this Jira issue: suggest a priority (Highest/High/Medium/Low) with a one-line reason, "
        "likely component, any missing information to ask the reporter for, and a first next step."
    ),
    "reply": "Draft a helpful reply to the question below about this Jira issue.",
}


class JiraEvent(BaseModel):
    issue_key: str
    action: Literal["summarize", "triage", "reply"] = "summarize"
    question: str | None = None
    post_comment: bool = True


@router.post("/webhooks/jira")
def jira_event(event: JiraEvent, x_webhook_secret: str | None = Header(default=None),
    x_eos_webhook_secret: str | None = Header(default=None)) -> dict:
    require_shared_secret("JIRA_WEBHOOK_SECRET", x_webhook_secret or x_eos_webhook_secret)  # legacy header
    if not all(config.env(v) for v in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN")):
        raise HTTPException(503, "Jira connector is not configured")
    try:
        issue = jira.jira_get_issue(event.issue_key)
    except ConnectorError as e:  # bad id / upstream error -> 502, like /v1/tools
        raise HTTPException(502, f"Jira lookup failed: {e}") from e
    prompt = f"{PROMPTS[event.action]}\n\nIssue:\n{issue}"
    if event.action == "reply" and event.question:
        prompt += f"\n\nQuestion:\n{event.question}"
    answer = ai.ask([("user", prompt)], use_tools=False) or ""
    result: dict[str, Any] = {"issue_key": event.issue_key, "action": event.action, "text": answer}
    if event.post_comment and answer:
        jira.jira_add_comment(event.issue_key, f"[{config.agent_name()} - {event.action}]\n{answer}")
        result["commented"] = True
    return result
