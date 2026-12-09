# SyncBridge: setup and behaviour

SyncBridge is mounted at `/sync` in the gateway when `SYNCBRIDGE_ENABLED=true`. Each organization runs its own
instance and registers its **own** apps on each platform (that is what keeps it free and keeps data in the org).

## How a message flows

```
platform event ─► POST /sync/webhooks/<platform>
                   1. verify authenticity (signature / token / clientState)   ─ fail ─► 401
                   2. answer handshakes (Slack challenge, Zoom url_validation, Graph validationToken)
                   3. respond 200/202 immediately; continue in background:
                   4. load + normalize to CanonicalMessage (fetch from API if the webhook carries only an id)
                   5. claim_origin(platform, channel, message_id)  ─ already seen ─► drop (retry or our own echo)
                   6. "!ask ..." in an allow-listed channel? ─► agent answers in the same channel only
                   7. targets = enabled bridges where source can send and destination can receive
                   8. per target: map thread id ─► format + escape ─► send (3 attempts, backoff on 429/5xx/network)
                   9. link(destination message id ─► same group)  and  record delivery (metadata only)
```

Loop prevention has two layers: connectors drop messages authored by bots/apps (including SyncBridge), and every
delivered copy's id is linked to the original, so an echo is recognized as "already seen".

## Bridges

A bridge is a named set of endpoints `{platform, channel_id, direction}`; `direction` is `both` (default),
`send` (source only) or `receive` (destination only). Manage them with `/sync/v1/bridges`, or declare them in
`SYNCBRIDGE_BRIDGES_JSON` (created at startup if no bridge with that name exists). Config-declared bridges survive
restarts on hosts without a persistent disk.

| Platform | `channel_id` format |
|---|---|
| slack | channel id, e.g. `C0123ABCD` |
| teams | `<team-id>/<channel-id>` |
| google_chat | `spaces/AAAA...` |
| zoom | channel JID used by the chatbot API |
| webex | room id |
| outlook | mailbox user id or UPN (email ─► chat, and chat ─► email to allow-listed recipients) |
| gmail | mailbox address, e.g. `team@example.com` (email ─► chat, and chat ─► email to allow-listed recipients) |

## Platform setup

Every connector is off until all of its required env vars are set (`GET /sync/v1/connectors` shows status).

### Slack (`SYNC_SLACK_SIGNING_SECRET`, `SYNC_SLACK_BOT_TOKEN`)
Create a **separate** Slack app from the Socket Mode assistant bot (a Socket Mode app does not deliver HTTP events).
Event Subscriptions → Request URL `https://<host>/sync/webhooks/slack`; bot events `message.channels`
(+ `message.groups`). Scopes: `channels:history`, `groups:history`, `chat:write`, `users:read`. Invite the app to
each bridged channel.

### Microsoft Teams (`MS_TENANT_ID`, `MS_CLIENT_ID`, `MS_CLIENT_SECRET`, `TEAMS_CLIENT_STATE`, `TEAMS_OUTBOUND_WEBHOOKS`)
- Inbound: Entra app with application permission `ChannelMessage.Read.All` (admin consent; a protected API that
  Microsoft may ask you to request access to). Subscribe:
  `syncbridge-graph-subscribe "/teams/<team-id>/channels/<channel-id>/messages" https://<host>/sync/webhooks/teams <TEAMS_CLIENT_STATE> 55`
  Channel-message subscriptions last about an hour, so **renew on a schedule** (cron, or a scheduled CI job).
- Outbound: in each channel create a Workflows flow "Post to a channel when a webhook request is received" and
  put its URL in `TEAMS_OUTBOUND_WEBHOOKS` as `{"<team-id>/<channel-id>": "<url>"}`.
- Limits: Workflows returns no message id, so replies made in Teams to a bridged copy are not threaded back to the
  origin. A Bot Framework outbound path is on the roadmap.

### Outlook mail (`MS_*`, `OUTLOOK_CLIENT_STATE`, optional `OUTLOOK_INCLUDE_PREVIEW`, `OUTLOOK_OUTBOUND_RECIPIENTS`)
- Email → chat: application permission `Mail.Read`. **Restrict it to the mailboxes you intend** with an Exchange
  Online application access policy. Subscribe (mail subscriptions can last up to ~7 days; renew before expiry):
  `syncbridge-graph-subscribe "users/<user-id>/mailFolders('inbox')/messages" https://<host>/sync/webhooks/outlook <OUTLOOK_CLIENT_STATE> 10000`. By default only sender and subject are bridged; `OUTLOOK_INCLUDE_PREVIEW=true` adds Graph's short `bodyPreview`.
- Chat → email: application permission `Mail.Send` (restrict it the same way) and
  `OUTLOOK_OUTBOUND_RECIPIENTS='{"<mailbox>": ["team@example.com"]}'`. Without an entry, sending to that mailbox
  endpoint fails permanently and is logged as failed.

### Gmail (`GMAIL_PUSH_AUDIENCE`, `GMAIL_PUSH_SA_EMAIL`, credentials, optional `GMAIL_INCLUDE_PREVIEW`, `GMAIL_OUTBOUND_RECIPIENTS`)
- Credentials, one of:
  - **Google Workspace:** `GMAIL_SERVICE_ACCOUNT_JSON`, a service account with domain-wide delegation for
    `gmail.metadata` (or `gmail.readonly` with previews) and `gmail.send` if you send. SyncBridge impersonates each mailbox.
  - **Personal Gmail / one mailbox:** `GMAIL_OAUTH_CLIENT_ID`, `GMAIL_OAUTH_CLIENT_SECRET`, `GMAIL_OAUTH_REFRESH_TOKEN`.
- Email → chat: create a Pub/Sub topic and grant `gmail-api-push@system.gserviceaccount.com` the Publisher role.
  Create a **push** subscription to `https://<host>/sync/webhooks/gmail` with authentication on; set
  `GMAIL_PUSH_SA_EMAIL` to its service account and `GMAIL_PUSH_AUDIENCE` to its audience. Then start the watch and
  **renew it at least every 7 days**: `syncbridge-gmail-watch team@example.com projects/<project>/topics/<topic>`.
  Each push bridges INBOX mail received in the last `GMAIL_MAX_AGE_MINUTES` (default 15). Ids already seen are dropped.
- Chat → email: `GMAIL_OUTBOUND_RECIPIENTS='{"team@example.com": ["ops@example.com"]}'`.
- Cost: Gmail API and Pub/Sub usage for a typical mailbox fits in free quotas; check current limits for your volume.

### Email loop prevention and limits
Every email SyncBridge sends carries `X-SyncBridge: 1`; inbound mail with that header is ignored, so you can bridge
Outlook ↔ Gmail ↔ chat in any combination. Replies to a bridged email are not threaded back into chat (yet), and
attachments and HTML bodies are not bridged.

### Google Chat (`SYNC_GOOGLE_CHAT_AUDIENCE`, `SYNC_GOOGLE_CHAT_SERVICE_ACCOUNT_JSON`)
Chat API → Configuration → HTTP endpoint `https://<host>/sync/webhooks/google_chat`; audience = project number
(recommended) or the URL (then also set `SYNC_GOOGLE_CHAT_TOKEN_EMAIL` to the exact signer email). Posting uses a
service account with the `chat.bot` scope. Limit: an HTTP Chat app only receives space messages that @mention it;
receiving every message needs the Workspace Events API (roadmap).

### Webex (`WEBEX_BOT_TOKEN`, `WEBEX_WEBHOOK_SECRET`, `WEBEX_BOT_EMAIL`)
Create a bot and a webhook (`resource=messages`, `event=created`, `secret=<WEBEX_WEBHOOK_SECRET>`, target
`https://<host>/sync/webhooks/webex`). Limit: in group spaces a bot only receives messages that @mention it.

### Zoom Team Chat (experimental: `ZOOM_WEBHOOK_SECRET`, `ZOOM_CLIENT_ID`, `ZOOM_CLIENT_SECRET`, `ZOOM_BOT_JID`, `ZOOM_ACCOUNT_ID`)
Signature and URL validation follow Zoom's documented scheme. The message-event field mapping has **not** been
validated against live Zoom events yet; check it with your app before relying on it.

## What is not synced yet

Edits, deletions, reactions, files/attachments (a "[attachment not synced]" note is added), rich formatting,
and user-identity mapping across platforms (messages show "Name (Platform): text"). See the roadmap in
[DESIGN.md](DESIGN.md).
