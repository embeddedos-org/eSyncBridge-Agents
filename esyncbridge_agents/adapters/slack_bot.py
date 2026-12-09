"""Slack adapter: @mentions (answered in a thread) and DMs, over Socket Mode (no public URL).

Run:  python -m esyncbridge_agents.adapters.slack_bot
Env:  SLACK_BOT_TOKEN (xoxb-), SLACK_APP_TOKEN (xapp-), GEMINI_API_KEY
"""
from __future__ import annotations

import logging
import re

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

from .. import ai, config

logging.basicConfig(level=config.env("LOG_LEVEL", "INFO"))

HISTORY_LIMIT = int(config.env("HISTORY_LIMIT", "20"))
MENTION = re.compile(r"<@[A-Z0-9]+>")
SLACK_FORMAT = (
    "\n\nYou are replying in Slack. Format with Slack mrkdwn: *bold*, _italic_, `code`, ``` code blocks. "
    "No markdown tables or # headings."
)


def to_turns(messages: list[dict], bot_user_id: str) -> list[tuple[str, str]]:
    return [
        ("model" if (m.get("user") == bot_user_id or m.get("bot_id")) else "user", MENTION.sub("", m.get("text", "")))
        for m in messages[-HISTORY_LIMIT:]
    ]


def create_app() -> App:
    app = App(token=config.env("SLACK_BOT_TOKEN"))
    bot_user_id = app.client.auth_test()["user_id"]

    def reply(say, thread_ts, messages, logger):
        try:
            answer = ai.ask(to_turns(messages, bot_user_id), config.system_prompt() + SLACK_FORMAT)
        except Exception:
            logger.exception("AI call failed")
            answer = "Sorry, I hit an error. Please try again."
        if answer:
            say(text=answer.replace("**", "*"), thread_ts=thread_ts)

    @app.event("app_mention")
    def on_mention(event, client, say, logger):
        thread_ts = event.get("thread_ts", event["ts"])
        if "thread_ts" in event:
            messages = client.conversations_replies(channel=event["channel"], ts=thread_ts)["messages"]
        else:
            messages = [event]
        reply(say, thread_ts, messages, logger)

    @app.event("message")
    def on_message(event, client, say, logger):
        if event.get("channel_type") != "im" or event.get("bot_id") or event.get("subtype"):
            return
        if "thread_ts" in event:
            messages = client.conversations_replies(channel=event["channel"], ts=event["thread_ts"])["messages"]
            thread_ts = event["thread_ts"]
        else:
            messages = client.conversations_history(channel=event["channel"], limit=HISTORY_LIMIT)["messages"][::-1]
            thread_ts = None
        reply(say, thread_ts, messages, logger)

    return app


def main() -> None:
    SocketModeHandler(create_app(), config.env("SLACK_APP_TOKEN")).start()


if __name__ == "__main__":
    main()
