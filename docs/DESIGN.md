# eSyncBridge-Agents: product design (zero-cost, open source)

Status legend: **[built]** in this repo and covered by tests · **[planned]** designed here, not implemented yet.

## 1. Goal and constraints

One open-source product any organization can run for **$0 in license fees** that:

1. keeps conversations in sync across Slack, Microsoft Teams, Google Chat, Zoom Team Chat, Webex and Outlook;
2. gives the organization AI agents reachable from all of those places through one gateway;
3. uses the identity system the organization already has (Google Workspace or Microsoft 365) for sign-in, MFA,
   roles and directory data, instead of adding a paid identity product.

Hard constraints:

- **Open source**, Apache-2.0 OR MIT. No paid dependencies. Every external service is optional.
- **Self-hosted per organization.** Each org runs its own instance and registers its own platform apps. No central
  SaaS operator, so no shared infrastructure bill and no third party holding the org's messages.
- **Secure by default.** Everything is off until configured; least-privilege scopes; no message bodies at rest (except an opt-out retry queue for failed deliveries).

What $0 cannot honestly provide (documented so nobody is misled):

| Need | Why it is not $0 |
|---|---|
| Uptime SLA, 24/7 support | Requires paid hosting and people. |
| HIPAA BAA / formal compliance attestations | Requires paid agreements with the hosting/AI providers and audits. |
| Platform plan features | Some admin features (for example SCIM into Slack or Zoom) require paid tiers of *those* products. |
| AI inference at scale | Free AI API tiers have rate limits and may use prompts for training; private, high-volume use needs a paid tier or your own GPU/CPU for a local model. |
| A single publicly listed marketplace app for everyone | A public listing means one operator runs the backend for every customer, which is a hosted SaaS with real costs. The open-source model instead ships app manifests each org installs privately. |

## 2. Architecture

```
                           ┌──────────────────── eSyncBridge-Agents (one container) ────────────────────┐
 Slack  Teams  Google Chat │  /sync  SyncBridge                                [built]                  │
 Zoom · Webex · Outlook ──►│    connectors: verify · normalize · send                                    │
 Gmail  (each org's apps)  │    engine: dedup · loop guard · route · thread map · retry                 │
                           │    store (SQLite): bridges · message-id links · deliveries · audit         │
                           │         │ !ask (allow-listed)                                              │
                           │         ▼                                                                  │
 Slack bot, Google Chat ──►│  AI core  ai.ask() + tools registry               [built]                  │
 Jira, Salesforce hooks ──►│    connectors: Jira · Salesforce · GitHub                                  │
 apps / scripts ──────────►│  /v1/chat  /v1/tools   (API gateway)              [built]                  │
 Claude / IDEs / agents ──►│  /mcp                  (MCP server)               [built]                  │
                           │                                                                            │
 admins (browser) ────────►│  /admin  dashboard + OIDC sign-in                 [planned]                │
                           │  directory sync  (Google Admin SDK / Microsoft Graph, read-only)  [planned]│
                           └────────────────────────────────────────────────────────────────────────────┘
                                         ▲ sign-in, MFA, groups
                              Google Workspace  or  Microsoft Entra ID  (the org's existing IdP)
```

Why one container: a single process is the cheapest thing to host, the easiest to self-host, and lets SyncBridge
call the AI core in-process (`AGENT_BACKEND=local`) with no extra network hop or credential.

## 3. Flows

### 3.1 Organization setup
1. Deploy the container (section 5), set `AGENT_API_KEYS`, `SYNCBRIDGE_API_KEYS`, `SYNCBRIDGE_ENABLED=true`.
2. On each platform, create the org's own app (step-by-step in [SYNCBRIDGE.md](SYNCBRIDGE.md)); paste its secrets as env vars.
   **[planned]** ship ready-made manifests (Slack app manifest, Teams app package, Zoom/Webex app definitions) so this is upload-and-approve.
3. Declare bridges in `SYNCBRIDGE_BRIDGES_JSON` or create them via `/sync/v1/bridges`.
4. `GET /sync/v1/connectors` confirms which platforms are live.

### 3.2 Message sync **[built]**
See the step list in [SYNCBRIDGE.md](SYNCBRIDGE.md#how-a-message-flows): verify, then ack, then normalize, then dedup, then route, then deliver with retries, then link and log.

### 3.3 Agent in a bridged channel **[built]**
`!ask <question>` in an allow-listed channel. The question is wrapped as untrusted data and sent to the AI core
(tools off by default). The reply goes to the same channel/thread only, and the call is audited.

### 3.4 Admin sign-in with the existing IdP **[planned]**
`/admin` uses OIDC Authorization Code + PKCE against Google (`accounts.google.com`) or Entra ID
(`login.microsoftonline.com/<tenant>/v2.0`). Both are free with the org's existing Workspace/365 subscription,
and MFA is enforced by the IdP's own policy. Roles come from IdP groups:
`SYNCBRIDGE_ADMIN_GROUP` (manage bridges, connectors, agents) and `SYNCBRIDGE_VIEWER_GROUP` (read activity/audit).
Sessions: short-lived signed cookie; ID token verified (issuer, audience, `hd`/`tid` restricted to the org's domain/tenant).
API keys remain for automation.

### 3.5 Directory and identity sync **[planned]**
Read-only, scheduled:
- Google Workspace: Admin SDK Directory API (`users.list`, `groups.list`, `members.list`), scope `admin.directory.user.readonly`.
- Microsoft 365: Graph `/users`, `/groups/{id}/members`, application permissions `User.Read.All`, `GroupMember.Read.All`.
- Platform users: Slack `users.list`, Webex `/people`, Zoom `/users`, matched by verified email.

Used for: (a) showing the same person consistently across platforms, (b) agent permission scoping by department
group, (c) a **drift report**: people who left the IdP but still have platform accounts, or who are missing
expected app access.

Design decision: eSyncBridge-Agents **does not become an identity provider** and does not push accounts. SSO and
SCIM provisioning into Slack, Zoom, Webex and others are already done by Google Workspace or Entra ID (where the
target product's plan supports it). Rebuilding that would add risk without adding capability. eSyncBridge-Agents
reads the directory and reports.

### 3.6 Organization agents and MCP servers **[built, approvals planned]**
- Built: multiple named agents (`AGENTS_JSON`), each with its own system prompt, tool allow-list (glob patterns)
  and optional channel restriction, reachable from bridged channels (`!<agent>`), REST (`"agent"`) and MCP
  (`ask_agent(agent=…)`).
- Built: MCP client. External MCP servers (`MCP_SERVERS`, Streamable HTTP or stdio) are discovered at startup;
  their tools join the shared registry as `<server>__<tool>`, so agents can use them and this service's own `/mcp`
  re-exports them as an aggregator.
- Built: explicit tool-calling loop in the AI core (per-agent tool scoping, tool budget, errors returned to the
  model instead of raised).
- Planned: IdP-group audiences per agent (after directory sync), human approval for write actions (the agent
  proposes, an approver confirms in chat), and audit entries for every tool call.

## 4. Data model (SQLite, `syncbridge/store.py`) **[built]**

| Table | Holds | Never holds |
|---|---|---|
| `bridges`, `bridge_endpoints` | name, tenant, enabled, `{platform, channel_id, direction}` | |
| `message_links` | `(platform, channel, message_id) ─► group_id`, origin flag | message text |
| `deliveries` | group, source/destination, status, attempts, short error | message text |
| `audit` | actor (key fingerprint / platform user id), action, detail | API keys |

Retention: rows older than `SYNCBRIDGE_RETENTION_DAYS` are purged at startup. `tenant` exists for a future
multi-tenant mode; the self-hosted model uses `default`.

## 5. Hosting at $0

| Option | Cost | Trade-offs |
|---|---|---|
| **Your own server / home lab / existing VM** + Docker + Caddy (HTTPS) or Cloudflare Tunnel | $0 extra | You operate it. Most private. Recommended. |
| **A cloud provider's always-free VM** + Docker | $0 within the provider's free limits | Free-tier terms and capacity change; usually a card is needed to sign up. Re-check terms yourself. |
| **Render free web service** | $0 | Sleeps when idle, so the first webhook after sleep is slow and platforms may retry (dedup handles retries). No persistent disk, so use `SYNCBRIDGE_BRIDGES_JSON` for bridges. Logs and links reset on restart. Background workers (the Socket Mode Slack bot) are not free. |
| Render `starter` (current `render.yaml`) | paid | Always on. |

Free-tier limits are set by each provider and change over time; check current terms before you rely on one.

## 6. Roadmap

| Phase | Deliverable | Status |
|---|---|---|
| 0 | Rename eos-agents ─► eSyncBridge-Agents; merge SyncBridge; dual license; Dockerfile | built |
| 1 | Sync core + Slack, Teams, Google Chat, Webex, Zoom (experimental), Outlook mail and Gmail (both directions, loop-safe); agent `!ask` | built |
| 2 | App manifests per platform; Graph subscription auto-renewal; Teams Bot Framework outbound (threading + ids) | planned |
| 3 | `/admin` dashboard with Google / Entra OIDC sign-in and group roles | planned |
| 4 | Directory sync + cross-platform identity mapping + drift report | planned |
| 5 | Edits, deletions, reactions, attachments (via platform file APIs, streamed, not stored) | planned |
| 6a | Multiple agents with tool allow-lists; MCP client (external MCP servers) and MCP aggregation | built |
| 6b | Approvals for write actions, per-tool-call audit, optional local model backend (for example Ollama) | planned |
| 7 | Optional Postgres backend and queue for larger orgs | planned |
