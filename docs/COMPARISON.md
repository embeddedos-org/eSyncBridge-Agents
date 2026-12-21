# Comparison with other chat-bridging options

This page compares eSyncBridge-Agents with commercial bridges and with building your own. It aims to be
**accurate rather than flattering**: every claim about another product has a source and a verification status,
and anything not verified is marked **—** instead of guessed. Vendor products change often; check each vendor's
site before you decide. Corrections are welcome through a pull request.

Status legend: **Verified (code)** = checked against this repository's code and tests · **Vendor text** = taken
from vendor page text quoted in search results, not independently re-checked · **Page exists** = only the
existence and title of the page/announcement is confirmed · **—** = not verified.

## 1. The options

| Option | What it is | Source | Status |
|---|---|---|---|
| **eSyncBridge-Agents** | Open-source (Apache-2.0 OR MIT), self-hosted bridge for Slack, Teams, Google Chat, Webex, Zoom (experimental), Outlook mail and Gmail, plus an AI agent gateway with REST and MCP | this repository | Verified (code) |
| **SyncRivo** | Commercial messaging-interoperability platform for Slack, Microsoft Teams, Google Chat, Zoom Team Chat and Webex | [syncrivo.ai](https://syncrivo.ai/en/integrations/slack-teams-google-chat), [pricing](https://syncrivo.ai/pricing) | Vendor text |
| **Mio** | Commercial chat-interoperability product; Google announced Google Chat ↔ Slack interoperability with Mio in August 2023 | [m.io](https://www.m.io/), [Google Workspace Updates](https://workspaceupdates.googleblog.com/2023/08/google-chat-slack-interoperability-mio.html) | Page exists |
| **Conclude Connect** | Commercial product; its page is the target of a "slack to teams" search ad, so it presumably connects Slack and Teams (not checked on the page) | [conclude.io/product/connect](https://conclude.io/product/connect/) | Page exists |
| **convly** | Commercial hosted service that connects Slack with Microsoft Teams, Google Chat and WhatsApp (direct messages, group chats, meeting chats, Google Chat spaces), acting with each user's own account through delegated OAuth | [convly.com](https://convly.com/), [Slack ↔ Teams](https://convly.com/use-cases/slack-teams-internal/), [Slack ↔ Google Chat](https://convly.com/use-cases/slack-google-chat-internal/), [Slack ↔ WhatsApp](https://convly.com/use-cases/slack-whatsapp/), [security](https://convly.com/security/) | Vendor text |
| **Build it yourself** | Your own bots/webhooks per platform pair | — | n/a |

The need is real and recurring. Community threads such as
[r/gsuite: "Bridge between Google Chat and Slack"](https://www.reddit.com/r/gsuite/comments/1ffe327/bridge_between_google_chat_and_slack/)
and [r/Slack: "So Slack is cool but Google Chat and Microsoft…"](https://www.reddit.com/r/Slack/comments/1g5vccn/so_slack_is_cool_but_google_chat_and_microsoft/)
show organizations looking for a way to connect these platforms. (Titles shown here are taken from the thread URLs.)

## 2. Model, cost and control

| | eSyncBridge-Agents | SyncRivo | Mio | Conclude Connect | convly |
|---|---|---|---|---|---|
| Delivery model | Self-hosted, one container | Hosted SaaS; "US hosting on Google Cloud" | — | — | Hosted SaaS; "All customer data is processed and stored in AWS US East (Ohio)" |
| Source code available | Yes | No | No | No | No |
| Pricing | $0 license; you pay only for your own hosting (can be $0) | "Enterprise plan with custom, sales-led pricing… No public price list and no free tier" | — | — | Solo free (1 account, up to 10 conversations); Pro per seat with a 7-day free trial; Enterprise custom pricing |
| Data path | Platform → **your server** → platform | Via vendor | Via vendor | Via vendor | Via vendor |
| Message bodies at rest | Not stored (ids and statuses only; failed deliveries wait in an opt-out retry queue for up to 24 h) | — | — | — | Only in transit, encrypted (TLS, plus AES-256 between internal services): content and files are deleted on delivery, and any copy left behind is removed within 48 h; ids and timestamps kept up to 12 months |
| Sign-in to admin | API keys today; Google/Microsoft OIDC planned | "Google sign-in + MFA" | — | — | Inside Slack: admin settings for Slack workspace admins and the subscription owner |
| Roles and activity logging | Audit log of admin and agent actions; roles planned | "Roles & activity logging" | — | — | Per-platform admin settings; audit trail kept 13 months, exportable per workspace under NDA |
| Compliance documents | None (you operate it; your controls apply) | "BAA available (HIPAA)" | — | — | Penetration test (2026) summary and DPA under NDA (Enterprise); SOC 2 and ISO 27001 on the roadmap |
| Support | Community (GitHub issues) | "Customer success contact" | — | — | Email (Solo), Slack (Pro), priority Slack and account manager (Enterprise) |
| Lock-in | None: your apps, your data, open code | Vendor contract | Vendor | Vendor | Vendor |

Sources: SyncRivo cells quote its pricing/plan page text as it appeared in search results; convly cells come from its
[pricing](https://convly.com/pricing/), [security](https://convly.com/security/) and
[admin settings](https://convly.com/help/admin-settings/) pages; all other vendor cells are unverified.

## 3. Platform coverage

| Platform | eSyncBridge-Agents | SyncRivo | Mio | Conclude Connect | convly |
|---|---|---|---|---|---|
| Slack | ✅ | ✅ | ✅ (Google Chat ↔ Slack announced by Google) | ✅ ² | ✅ |
| Microsoft Teams | ✅ | ✅ | — | ✅ ² | ✅ direct messages, group chats and meeting chats |
| Google Chat | ⚠️ messages that @mention the app ¹ | ✅ | ✅ | — | ✅ |
| WhatsApp | ❌ | — | — | — | ✅ |
| Webex | ⚠️ messages that @mention the bot ¹ | ✅ | — | — | — |
| Zoom Team Chat | ⚠️ experimental | ✅ | — | — | — |
| Outlook mail | ✅ email ↔ chat (chat → email to allow-listed recipients) | — | — | — | — |
| Gmail | ✅ email ↔ chat (chat → email to allow-listed recipients) | — | — | — | — |

¹ A platform rule for HTTP Google Chat apps and Webex bots in group spaces, not a SyncBridge choice. Receiving every
Google Chat space message needs the Workspace Events API (roadmap).

² Inferred from the "slack to teams" search ad that links to the page; not checked on the page.

## 4. Features (eSyncBridge-Agents, verified in code)

| Feature | Status | Where |
|---|---|---|
| Two-way channel ↔ channel sync, many endpoints per bridge | ✅ | `syncbridge/engine.py`, `store.py` |
| One-way bridges (`send` / `receive` endpoints) | ✅ | `store.targets_for` |
| Webhook authenticity checks per platform | ✅ | `syncbridge/connectors/*` |
| Dedup of platform retries | ✅ | `store.claim_origin` |
| Loop prevention (bot-message skip + id linking) | ✅ | connectors + `store.link` |
| Thread mapping | ✅ Slack, Webex, Google Chat; ⚠️ Teams (no id from Workflows) | `store.find_linked` |
| Retries with backoff; permanent vs retryable errors | ✅ | `engine._deliver` |
| Delivery log and audit log (metadata only), retention purge | ✅ | `store.py` |
| Mention escaping (`@channel`, `@all`) | ✅ | `slack_escape`, `gchat_escape` |
| Bridges as config (`SYNCBRIDGE_BRIDGES_JSON`) | ✅ | `store.seed_bridges` |
| `!ask` AI agent in allow-listed channels | ✅ | `syncbridge/agents.py` |
| Agent REST API, MCP server, Slack and Google Chat bots | ✅ | `esyncbridge_agents/` |
| Multiple named agents with per-agent prompt, tool allow-list and channel scope | ✅ | `esyncbridge_agents/agents.py` |
| MCP client: use tools from any number of external MCP servers (HTTP or stdio), re-exported via `/mcp` | ✅ | `esyncbridge_agents/mcp_client.py` |
| Edits, deletions, reactions | ❌ planned | — |
| Files / attachments | ❌ planned | — |
| Cross-platform identity mapping | ❌ planned | — |
| Admin UI with SSO | ❌ planned | — |

## 5. Choosing

| If you need… | Consider |
|---|---|
| $0 license cost, data only on your servers, auditable code | eSyncBridge-Agents |
| AI agents and an MCP server in the same service as the bridge | eSyncBridge-Agents |
| Edits, files and reactions synced today | A commercial bridge (confirm feature support with the vendor) |
| A signed BAA, vendor support or an SLA | A commercial bridge (SyncRivo states a BAA is available) |
| No servers to run at all | A commercial bridge |
| One narrow flow between two platforms | Build it yourself, or start from this repository |

## 6. Keeping this page honest

- Fill a **—** cell only with a link to a public source, and update the status column.
- Re-check vendor rows when their pricing or feature pages change.
- Don't describe competitors' limitations unless a public source states them.
