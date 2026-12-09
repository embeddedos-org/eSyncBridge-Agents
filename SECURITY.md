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
| Data at rest | Synced messages: only ids, platforms, statuses and timestamps, purged after `SYNCBRIDGE_RETENTION_DAYS` (default 30). One exception: a delivery that keeps failing waits in the retry queue with its text until it is delivered or expires (`SYNCBRIDGE_RETRY_HOURS`, default 24); `SYNCBRIDGE_RETRY_QUEUE=false` turns that off. Node tasks keep their prompt and output until `NODE_TASK_RETENTION_HOURS` (default 24) after they finish. |
| Over-broad mail access | Outlook and Gmail bridge sender + subject only by default (Gmail uses the `gmail.metadata` scope unless previews are enabled); restrict Graph `Mail.Read`/`Mail.Send` with an Exchange application access policy. |
| Chat content leaking by email | Chat → email only to an explicit per-mailbox recipient allow-list (`OUTLOOK_OUTBOUND_RECIPIENTS`, `GMAIL_OUTBOUND_RECIPIENTS`); no entry means no mail. |
| Email loops (Outlook ↔ Gmail ↔ chat) | Every email SyncBridge sends carries `X-SyncBridge: 1`; inbound mail with that header is ignored. Gmail pushes are Google-signed and must come from the exact configured service account. |
| Admin API abuse | Separate key sets: `SYNCBRIDGE_API_KEYS` (sync admin) and `AGENT_API_KEYS` (agents); constant-time comparison; admin actions audited with a key fingerprint, never the key. |
| Prompt injection via chat | Agents are off by default and allow-listed per channel; chat text is wrapped as untrusted data; tool use is off unless `AGENT_USE_TOOLS=true`; write tools need `ALLOW_WRITE_TOOLS=true`; only the question is sent, never history. This reduces risk but cannot eliminate it. |
| Agent overreach | Each agent only receives the tools its allow-list matches; a call to any other tool is refused and reported back to the model, never executed. A per-call tool budget (`MAX_TOOL_CALLS`) limits loops. |
| Untrusted external MCP servers | https only (http only for localhost); header secrets come from env vars, never config text; optional per-server tool allow-list; tools default to *write* (hidden until `ALLOW_WRITE_TOOLS=true`) unless marked read-only; results capped at 20,000 characters; one failing server never blocks the others. Tool output is still untrusted input to the model, so only connect servers you trust. Stdio servers run as subprocesses with only the env vars you pass through. |
| Over-broad API keys | `AGENT_SCOPED_KEYS` ties a key to named agents and nodes: it sees and calls only those agents' tools and cannot use admin routes, `/mcp` or a custom system prompt. Hidden agents, tools and nodes return 404, the same as missing ones. |
| Remote code execution through nodes | Nodes are off by default. Joining needs a pre-auth key and (by default) admin approval; tokens are stored hashed; admins can revoke at once, which also cancels open tasks. Each prompt is one argv element of a fixed command with no shell, and prompts starting with `-` are refused, so a prompt cannot add command-line options. Only runners the node owner enabled can run. Runners do not receive `NODE_*` variables, but they run as the node's OS user, so keep the node's token file out of the runner's reach (see docs/NODES.md). Timeouts kill the runner's whole process group. The built-in runners pass no permission-bypass flags, so each CLI keeps its own approval rules. Chat access is deny-by-default (`NODE_ACL`). A node still runs a coding agent on your machine: give it a dedicated user, workdir and credentials. |
| Cost or capacity abuse with a valid or guessed key | Per-key token-bucket rate limits on every route, strictest on routes that call the AI model, including MCP `tools/call` (60/min, burst 10 by default); requests with more than one auth header are refused, so the limiter and the route always see the same key; callers without a valid key are limited per client IP, so made-up keys don't buy fresh budgets; 429 responses carry `Retry-After` and never echo the key. Client IPs come only from uvicorn's trusted-proxy handling (`FORWARDED_ALLOW_IPS`), never from a raw `X-Forwarded-For`. |
| Metrics leaking internals | `/metrics` is off unless `METRICS_ENABLED=true`, can require a bearer token (`METRICS_TOKEN`, constant-time compare), uses route templates rather than raw paths, and caps label cardinality. |
| Platform rate limits / outages | `Retry-After` on 429/503 is honoured; long waits move the delivery to the retry queue instead of blocking a request; jittered backoff avoids retry storms. Ambiguous failures (the post may have landed) are still never retried. |
| Concurrent instances | With `DATABASE_URL` (PostgreSQL), message-id claims, retry-queue rows, node tasks and chat follow-ups are claimed with conditional updates and row locks, so two instances never deliver the same item; schema migrations run once under an advisory lock and refuse a database newer than the code. |
| Supply chain | Docker image installs from a hash-pinned `requirements.lock` as a non-root user; CI runs `pip-audit`, ruff's bandit (`S`) rules, CodeQL and gitleaks; releases publish to PyPI through Trusted Publishing (no long-lived token) and push images with SBOM and provenance attestations. |
| Secret leakage | Secrets only via environment variables; `.env` is gitignored; run `gitleaks git . --redact` before releases. |

## Operator checklist

- Serve only over HTTPS. Webhook signatures protect integrity, not confidentiality.
- Give each platform app the minimum scopes in [docs/SYNCBRIDGE.md](docs/SYNCBRIDGE.md).
- Rotate `SYNCBRIDGE_API_KEYS` / `AGENT_API_KEYS` by adding the new key, updating clients, then removing the old one.
- If you use a free AI API tier, check its data-use terms; some free tiers allow the provider to use prompts for
  training. Use a paid tier or a self-hosted model for sensitive organizations.

## Known limitations

- **Full keys reach every tool.** `AGENT_API_KEYS` holders can call any *available* tool through `/v1/tools/{name}`
  or `/mcp`. Hand out `AGENT_SCOPED_KEYS` instead to callers that should only reach certain agents.
  `/mcp` accepts full keys only, because one MCP endpoint cannot filter tools per caller.
- **SQLite means one instance.** The default SQLite files survive restarts only on a persistent disk, and only one
  gateway process should use them. Set `DATABASE_URL` to PostgreSQL to run several instances. A queued delivery is
  retried until `SYNCBRIDGE_RETRY_HOURS`; an error with an unclear outcome (the platform may have posted the message)
  is never retried, so a message is not duplicated.
- **Crash windows.** A queued retry is leased to one instance; if that instance dies mid-send, another retries it
  after `SYNCBRIDGE_RETRY_LEASE_SECONDS`, so a crash right after the platform accepted the post can duplicate it.
  Node chat follow-ups work the same way (at least once): a post that raises is retried up to 5 times, and one
  left by a crashed instance is posted by another after `NODE_FOLLOWUP_LEASE_SECONDS`, so a crash right after the
  chat accepted it can repeat the message. The result is always readable through `GET /v1/nodes/tasks/{id}`.
- **Rate limits are per process.** Several instances each enforce their own limit; use a proxy for a global one.
- **Zoom connector is experimental**; its message-field mapping has not been validated against live events.
- **Live traffic coverage.** The test suite mocks platforms and AI providers. `scripts/live_smoke.py` checks real
  providers, a deployed gateway and MCP servers when you give it credentials.
