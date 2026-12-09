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
| outlook | mailbox user id (inbound only: email ─► chat notifications) |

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

### Outlook (`MS_*`, `OUTLOOK_CLIENT_STATE`, optional `OUTLOOK_INCLUDE_PREVIEW`)
Application permission `Mail.Read`. **Restrict it to the mailboxes you intend** with an Exchange Online
application access policy. Subscribe to `users/<user-id>/mailFolders('inbox')/messages` (renew within ~7 days).
By default only sender and subject are bridged; `OUTLOOK_INCLUDE_PREVIEW=true` adds Graph's short `bodyPreview`.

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
