"""Platform-neutral message model shared by every connector."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal


class Platform(StrEnum):
    SLACK = "slack"
    TEAMS = "teams"
    GOOGLE_CHAT = "google_chat"
    ZOOM = "zoom"
    WEBEX = "webex"
    OUTLOOK = "outlook"
    GMAIL = "gmail"


LABELS = {
    Platform.SLACK: "Slack",
    Platform.TEAMS: "Teams",
    Platform.GOOGLE_CHAT: "Google Chat",
    Platform.ZOOM: "Zoom",
    Platform.WEBEX: "Webex",
    Platform.OUTLOOK: "Outlook",
    Platform.GMAIL: "Gmail",
}


@dataclass(frozen=True)
class ChannelRef:
    platform: Platform
    channel_id: str


@dataclass
class CanonicalMessage:
    """One inbound message, normalized. IDs are the source platform's own IDs."""

    platform: Platform
    channel_id: str
    message_id: str
    sender_id: str
    text: str
    sender_name: str | None = None
    thread_id: str | None = None  # source-platform id of the thread root, if this is a reply
    subject: str | None = None  # email subject (Outlook)
    timestamp: str | None = None
    kind: Literal["message", "notification"] = "message"
    has_attachments: bool = False
    aliases: tuple[str, ...] = ()  # other ids that refer to this message (e.g. its Google Chat thread name)

    @property
    def source(self) -> ChannelRef:
        return ChannelRef(self.platform, self.channel_id)


@dataclass
class OutboundMessage:
    """What the engine asks a connector to post."""

    text: str
    author: str
    source_label: str
    thread_id: str | None = None  # destination-platform thread id, already mapped
    subject: str | None = None
    extra: dict = field(default_factory=dict)
