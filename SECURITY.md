# Security

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting ("Security" tab → "Report a vulnerability") instead of a
public issue.

## Security model

| Threat | Control |
|---|---|
| Forged webhook events | Slack v0 HMAC-SHA256 + 5-minute timestamp window; Zoom v0 HMAC-SHA256 + timestamp; Webex HMAC-SHA1 (`X-Spark-Signature`); Graph `clientState` compared in constant time; Google Chat tokens verified against Google certs **and the exact issuer/signer email** (a `*.gserviceaccount.com` suffix check is bypassable, because any GCP service account can mint Google-signed ID tokens for any audience). |
| Replay / platform retries | Message ids are claimed once (`message_links` primary key); repeats are dropped. |
| Infinite loops between platforms | Bot/app-authored messages are skipped and every delivered copy is linked to its origin. |
| Mention spoofing across platforms | Bridged text is escaped per platform (Slack `<!channel>`, Google Chat `<users/all>`); Webex receives plain text. |
| Data at rest | No message bodies are stored. Only ids, platforms, statuses and timestamps, purged after `SYNCBRIDGE_RETENTION_DAYS` (default 30). |
| Over-broad mail access | Outlook and Gmail bridge sender + subject only by default (Gmail uses the `gmail.metadata` scope unless previews are enabled); restrict Graph `Mail.Read`/`Mail.Send` with an Exchange application access policy. |
| Chat content leaking by email | Chat → email only to an explicit per-mailbox recipient allow-list (`OUTLOOK_OUTBOUND_RECIPIENTS`, `GMAIL_OUTBOUND_RECIPIENTS`); no entry means no mail. |
| Email loops (Outlook ↔ Gmail ↔ chat) | Every email SyncBridge sends carries `X-SyncBridge: 1`; inbound mail with that header is ignored. Gmail pushes are Google-signed and must come from the exact configured service account. |
| Admin API abuse | Separate key sets: `SYNCBRIDGE_API_KEYS` (sync admin) and `AGENT_API_KEYS` (agents); constant-time comparison; admin actions audited with a key fingerprint, never the key. |
| Prompt injection via chat | Agents are off by default and allow-listed per channel; chat text is wrapped as untrusted data; tool use is off unless `AGENT_USE_TOOLS=true`; write tools need `ALLOW_WRITE_TOOLS=true`; only the question is sent, never history. This reduces risk but cannot eliminate it. |
| Agent overreach | Each agent only receives the tools its allow-list matches; a call to any other tool is refused and reported back to the model, never executed. A per-call tool budget (`MAX_TOOL_CALLS`) limits loops. |
| Untrusted external MCP servers | https only (http only for localhost); header secrets come from env vars, never config text; optional per-server tool allow-list; tools default to *write* (hidden until `ALLOW_WRITE_TOOLS=true`) unless marked read-only; results capped at 20,000 characters; one failing server never blocks the others. Tool output is still untrusted input to the model, so only connect servers you trust. Stdio servers run as subprocesses with only the env vars you pass through. |
| Secret leakage | Secrets only via environment variables; `.env` is gitignored; run `gitleaks git . --redact` before releases. |

## Operator checklist

- Serve only over HTTPS. Webhook signatures protect integrity, not confidentiality.
- Give each platform app the minimum scopes in [docs/SYNCBRIDGE.md](docs/SYNCBRIDGE.md).
- Rotate `SYNCBRIDGE_API_KEYS` / `AGENT_API_KEYS` by adding the new key, updating clients, then removing the old one.
- If you use a free AI API tier, check its data-use terms; some free tiers allow the provider to use prompts for
  training. Use a paid tier or a self-hosted model for sensitive organizations.

## Known limitations

These were found in review and are documented rather than fixed yet:

- **API keys are not scoped to agents.** Any `AGENT_API_KEYS` holder can call every *available* tool directly
  through `/v1/tools/{name}` or `/mcp`; agent allow-lists only constrain what an agent's model may call.
  `ALLOW_WRITE_TOOLS` still applies on every path. Give keys only to trusted callers.
- **No durable retry queue.** Webhooks are acknowledged before delivery. If every delivery attempt for a message
  fails (after retries), that message is logged as failed and not retried later.
- **Each external MCP tool call opens a new session** (and, for stdio servers, a new subprocess). This is correct
  but slow for chatty servers; prefer HTTP servers for frequent calls.
- **This service's `/mcp` lists tools at startup.** Tools from an MCP server that became reachable later appear
  there after a restart (agents and `/v1/tools` pick them up sooner, via retry).
- **Zoom connector is experimental**; its message-field mapping has not been validated against live events.
