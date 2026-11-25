"""EoS Gemini for Slack: @mentions (threaded) and DMs, via Socket Mode (no public URL)."""
import logging
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))  # repo root -> import core

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

from core.ai import ask

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))

HISTORY_LIMIT = int(os.environ.get("HISTORY_LIMIT", "20"))
SLACK_PROMPT = (
    "You are EoS Gemini, the assistant for the EoS team in Slack. Be concise. "
    "Format for Slack mrkdwn: *bold*, _italic_, `code`, ``` code blocks. No tables or # headings."
)

app = App(token=os.environ["SLACK_BOT_TOKEN"])
BOT_USER_ID = app.client.auth_test()["user_id"]
MENTION = re.compile(r"<@[A-Z0-9]+>")


def to_turns(messages):
    return [
        ("model" if (m.get("user") == BOT_USER_ID or m.get("bot_id")) else "user",
         MENTION.sub("", m.get("text", "")))
        for m in messages[-HISTORY_LIMIT:]
    ]


def reply(say, thread_ts, messages, logger):
    try:
        answer = ask(to_turns(messages), SLACK_PROMPT)
    except Exception:
        logger.exception("Gemini call failed")
        answer = "Sorry, I hit an error talking to Gemini. Please try again."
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


if __name__ == "__main__":
    SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start()
