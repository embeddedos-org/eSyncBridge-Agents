"""Salesforce connector (REST API). Auth: Connected App with the OAuth client-credentials flow.

Set SF_INSTANCE_URL to your My Domain URL (https://<domain>.my.salesforce.com).
Queries are read-only: only SOQL SELECT statements are accepted.
"""
from __future__ import annotations

import re
import time

from .. import config
from ..tools import register_connector, tool
from .http import ConnectorError, request

register_connector(
    "salesforce",
    "Salesforce CRM: read-only SOQL queries and record lookups.",
    ("SF_INSTANCE_URL", "SF_CLIENT_ID", "SF_CLIENT_SECRET"),
)

_token: dict = {"value": None, "expires": 0.0}


def _instance() -> str:
    return config.env("SF_INSTANCE_URL", "").rstrip("/")


def _version() -> str:
    return config.env("SF_API_VERSION", "v62.0")


def _access_token() -> str:
    if _token["value"] and time.time() < _token["expires"]:
        return _token["value"]
    data = request(
        "POST",
        f"{_instance()}/services/oauth2/token",
        data={
            "grant_type": "client_credentials",
            "client_id": config.env("SF_CLIENT_ID"),
            "client_secret": config.env("SF_CLIENT_SECRET"),
        },
    )
    _token["value"] = data["access_token"]
    _token["expires"] = time.time() + 50 * 60  # refresh well before the session times out
    return _token["value"]


def _headers() -> dict:
    return {"Authorization": f"Bearer {_access_token()}"}


_SELECT = re.compile(r"^\s*select\s", re.IGNORECASE)
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_ID = re.compile(r"^[A-Za-z0-9]{15,18}$")


@tool("salesforce")
def salesforce_query(soql: str, limit: int = 20) -> list[dict]:
    """Run a read-only SOQL SELECT query, e.g. "SELECT Id, Name, StageName FROM Opportunity WHERE IsClosed = false".
    A LIMIT is added if the query has none."""
    if not _SELECT.match(soql):
        raise ConnectorError("Only SOQL SELECT queries are allowed")
    if not re.search(r"\blimit\s+\d+", soql, re.IGNORECASE):
        soql = f"{soql.rstrip()} LIMIT {min(limit, 200)}"
    data = request(
        "GET", f"{_instance()}/services/data/{_version()}/query", headers=_headers(), params={"q": soql}
    )
    return [{k: v for k, v in r.items() if k != "attributes"} for r in data.get("records", [])]


@tool("salesforce")
def salesforce_get_record(object_name: str, record_id: str) -> dict:
    """Get one Salesforce record by object API name (e.g. 'Account', 'Contact', 'Opportunity') and record Id."""
    if not _NAME.match(object_name) or not _ID.match(record_id):
        raise ConnectorError("Invalid object name or record id")
    data = request(
        "GET",
        f"{_instance()}/services/data/{_version()}/sobjects/{object_name}/{record_id}",
        headers=_headers(),
    )
    return {k: v for k, v in data.items() if k != "attributes" and v is not None}
