"""Connector registry."""
from __future__ import annotations

from ..models import Platform
from .base import Connector
from .gmail import GmailConnector
from .google_chat import GoogleChatConnector
from .outlook import OutlookConnector
from .slack import SlackConnector
from .teams import TeamsConnector
from .webex import WebexConnector
from .zoom import ZoomConnector


def default_connectors() -> dict[Platform, Connector]:
    return {c.platform: c for c in (
        SlackConnector(), TeamsConnector(), GoogleChatConnector(), ZoomConnector(), WebexConnector(),
        OutlookConnector(), GmailConnector(),
    )}
