# eSyncBridge
## Enterprise open-source architecture V2.0
**Marketplace-native • Customer-owned • No mandatory publisher cloud**

Embedded Operating Systems Research Foundation | 14 December 2026

**Decision:** eSyncBridge is free, installable software that runs under an organization's existing accounts, permissions and approved execution environments. EmbeddedOS publishes code, packages and updates; it does not operate a shared production backend, hold customer credentials or collect customer business data.

### Product scope
| Capability | Target outcome |
|---|---|
| Engineering | Code, issues, bugs, PRs, contributors, builds and releases synchronized across approved tools. |
| Workplace | Messaging, notifications, documents, approvals and workflows within existing accounts. |
| Administration | Platform-native identity, scoped access, service catalog and audit reports. |
| AI and MCP | Optional local or customer-authorized AI tools; deterministic automation works without AI. |
| Extensibility | Open connector SDK, independent packages and platform-specific release pipelines. |

### Architecture principles
- Zero mandatory EmbeddedOS runtime, database, identity service, license server or AI subscription.
- Prefer the host platform's own execution, data storage and identity. No additional cloud account is required for supported native profiles.
- If native execution cannot meet a requirement, use an existing customer-owned runner, function, device or endpoint; otherwise disable that feature.
- Existing vendor subscriptions, compute, storage, API limits and marketplace fees remain external. Free software is not a guarantee of zero operating cost.
- Preserve the Apache-2.0 OR MIT licensing direction, subject to third-party license compatibility.

**Baseline:** The public eSyncBridge-Agents repository describes a beta, unreleased Python message bridge, AI agents, REST/MCP tooling and mocked integration tests. Its documented platform connectors are not all live-validated. [1] The architecture below is the target for implementation, not a certification of present capabilities.

<!-- PAGE -->
## 01 | Architecture and deployment profiles

### No publisher-operated data plane
```text
EmbeddedOS PUBLIC RELEASES / SOURCE / DOCS
                    |
         signed packages, pinned versions
                    v
+-------------------------------------------------+
| CUSTOMER ORGANIZATION / APPROVED PROVIDERS      |
| GitHub | Google | Microsoft | Slack | Atlassian |
| Native UI + identity + platform permissions     |
|                 |                               |
| Native runtime / customer runner (if required)  |
|                 |                               |
| Policy -> sync engine -> approved connectors    |
|                 |                               |
| Customer state, secrets, logs and AI settings   |
+-------------------------------------------------+
          No customer data path to EmbeddedOS
```

| Profile | Execution and state | Appropriate use |
|---|---|---|
| N1 Native | Host-managed extension, function or add-on; provider-native storage. | SharePoint UI, Google add-on, Atlassian Forge. |
| N2 Event job | Customer-account CI runner, scheduled or event-triggered job; approved durable state. | GitHub Actions, batch reconciliation, reports. |
| N3 Existing client | Local CLI, browser extension or desktop/edge process; local secure storage. | Manual actions, local AI, private code processing. |
| N4 Customer endpoint | Existing customer-managed service/function/runner with secret store. | Webhook callbacks, persistent connections, heavy tasks and advanced cross-platform automation. |

N1-N3 are the default release tracks. N4 is opt-in and can reuse existing customer resources, but is not a no-infrastructure promise. No profile sends production data to a publisher-owned service. An unsupported platform is a connector target, not automatically a marketplace listing.

### Portable architecture
A transport-neutral engine accepts normalized events, resolves approved mappings, evaluates policy, creates a plan, applies authorized operations and records outcomes. Host adapters supply execution, auth, storage and logging. They must implement only the capabilities their platforms can support; runtime detection fails closed rather than falling back to a hidden server.

<!-- PAGE -->
## 02 | GitHub edition: the first release

**First publication:** eSyncBridge GitHub Action and reusable workflow templates. GitHub Marketplace supports publishing Actions separately from GitHub Apps. The runner executes in the caller's account; private repository minutes and storage can be billable. [2,3]

| Release capability | Design |
|---|---|
| Repositories and code | Inventory repositories, commits, branches and tags. Git-native mirroring is opt-in, one-way by default, with an explicit destination. |
| Issues and bugs | Map IDs, titles, labels, severity, status, comments and assignees. Bugs are typed/labeled issues, not a second copy. |
| Pull requests | Sync metadata, reviews and check results; never auto-merge or imitate approvals. |
| Contributors | Import provider IDs and contribution activity; voluntary profile linking; distinguish external contributors, volunteers, members and bots. |
| CI/CD and releases | Report workflow outcomes, artifacts metadata, tags, releases and milestones. |
| Projects and access | Read approved project and organization data; permissions depend on token and plan. Writes require separate consent. |

### GitHub installation sequence
1. An administrator selects repositories and installs a pinned Action/workflow template from a release. Internal templates can be distributed using the organization's existing Actions policy.
2. Initial jobs use the short-lived, repository-scoped GITHUB_TOKEN with explicitly declared read permissions. [4] A per-repository report is produced without external credentials.
3. For approved cross-repository or organization inventory, the customer registers and installs its own private GitHub App, holds its own private key in an approved secret store, and mints short-lived, narrowly scoped installation tokens. [5]
4. For Jira, GitLab, Slack or Teams, the customer authorizes only the selected target, approves field mappings and performs a dry run before enabling writes.
5. Repository events run incremental jobs; scheduled/manual jobs reconcile missed events. Scheduled jobs can be delayed; no real-time SLA is claimed. [6]

**No centralized GitHub App key.** Do not share a publisher-owned app key across organizations or place keys in workflow YAML. A public GitHub App marketplace listing is a different release track: even free listings require marketplace purchase-event webhook handling. [7] Defer it unless a compliant architecture meets the no-publisher-server rule. Publish Actions first; customer-owned private app setup is optional and separate.

<!-- PAGE -->
## 03 | Marketplace release and feasibility matrix

A free listing is not an execution platform. Each channel needs a native package, applicable review and an independently validated feature set.

| Platform / channel | Proposed package and runtime | Release constraint / route |
|---|---|---|
| GitHub Marketplace | N2 Action + reusable workflow | First release; caller usage limits. Public GitHub App deferred. [2-7] |
| Microsoft 365 / SharePoint Store | N1 SPFx web part; Teams tab/personal app via tenant catalog | SharePoint hosts client-side UI; background workers and bots require separate execution. [8,9] |
| Google Workspace Marketplace | N1 Apps Script add-on; customer-owned script for scheduled jobs | Public review/OAuth verification as applicable; quotas and trigger identity constraints. [10-12] |
| Atlassian Marketplace | N1 Forge Jira/Confluence extension; native storage | Hosted execution, but developer account can incur usage charges. Customer-owned internal deployment alternative; public listing gated. [13,14] |
| Slack | N2 outbound notifications; N4 customer-owned Bolt app | Slack-hosted Deno workflows require paid plan and are not marketplace-listable. Bolt listing requires review and hosting. [15,16] |
| Nextcloud | N1 app installed on existing instance | Validate App Store rules and server compatibility before publishing. |
| GitLab / Forgejo / Bitbucket | N2 CI template or pipeline extension | Validate runner, API scope and registry requirements. |
| Zoom / Webex / Lark / Zoho | N1 where verified; otherwise N4 | OAuth, callbacks and vendor review may be necessary; do not promise native execution. [17] |
| Salesforce / HubSpot / ServiceNow / SAP | Native extension or customer-run adapter | Verify account licenses, security review and developer costs. |
| Notion / Dropbox / Monday / Asana / Miro | Client or customer-run integration | Integration directory and app-store capabilities differ. |
| Browser / desktop / mobile | N3 signed installable client | Store reviews, fees and background limits may apply. |

Prioritize GitHub, Google and Microsoft native profiles. Use open-source CI distribution and Nextcloud as expansion candidates. For Slack and other endpoint-dependent providers, publish customer-owned setup templates first. Maintain a registry of platform policies, tested editions, required scopes, expected charges and known unsupported features.

<!-- PAGE -->
## 04 | Synchronization and data model

### Canonical records and boundaries
| Object | Identity and persistence |
|---|---|
| Organization | Provider + immutable tenant/account ID; never infer tenant from an email domain alone. |
| Connection | Approved source/destination, credentials reference, scopes, cost class and owner. |
| Resource | Provider + tenant + object type + immutable object ID. |
| Mapping | Source and destination IDs, field ownership, allowed directions and version/checkpoint. |
| Event / job | Event ID, timestamp, origin, correlation ID, attempt, idempotency key and outcome. |
| Contributor | Provider account ID; opt-in link across identities; no automatic employee/access assignment. |
| Approval / audit | Actor, scope, decision, rule version, change summary and result. |

### Synchronization contract
1. Read source events or paginated snapshots. Verify signatures when receiving webhooks and validate tenant context.
2. Normalize event shape; resolve mapping and deduplicate using stable keys. Do not send secrets or unnecessary payload fields.
3. Plan changes against current target state. Compare revisions or content hashes; assign field ownership and record conflicts.
4. Authorize operation and egress. Default to dry run/read-only; obtain approval for destructive actions, external sharing and privilege changes.
5. Apply idempotently with bounded retries, backoff, rate-limit handling and optimistic concurrency where supported. Record outcomes and update checkpoints only after durable success.
6. Reconcile periodically; quarantine conflicts and dead letters for human review. Deletes are not automatically propagated. Disable loops via origin/mapping markers and comparison.

### Code and contributor rules
Git mirrors use normal Git transport to preserve history. Never mirror private source to public repositories, copy credentials, or overwrite protected branches. Do not force-push by default; keep source-of-truth and recovery rules explicit. Synchronize PR metadata instead of attempting to reproduce native approvals or review authorship. Preserve contributor attribution; private emails and personal profiles are not exported by default.

### Storage without a central database
Use customer-controlled durable state: an approved private state repository with serialized writes and branch controls, native extension storage, restricted SharePoint/Drive state for nonsecret metadata, or an existing customer database. Ephemeral runners cannot be the sole durable store. Logs/artifacts have retention limits; do not use public repositories, spreadsheets or artifacts as secret stores. Export state and support uninstall cleanup.

<!-- PAGE -->
## 05 | Enterprise security, identity and cost controls

| Control | Required behavior |
|---|---|
| Identity | Use existing platform identities, SSO and permission checks. Avoid mandatory Keycloak or central employee credential storage. |
| Secret ownership | Tenant-specific keys and tokens in supported secret stores; no credentials in manifests, browser bundles, logs or artifacts. Rotate/revoke on uninstall. |
| Authorization | Least privilege; separate read/write scopes; explicit connection and resource allowlists; approval for admin operations. |
| Data isolation | Partition state by tenant; prohibit cross-tenant data flow by default; prevent leakage through logs, shared caches and notifications. |
| Supply chain | Pin immutable SHAs and dependency versions; review updates, publish SBOMs and checksums, scan dependencies and sign releases. |
| Workflow trust | No privileged execution of untrusted PR code, unsafe shell interpolation or secrets passed to arbitrary plugins; validate webhook signatures. |
| AI / MCP | Off by default. Customer-approved local model or own provider account; redact sensitive content; treat tool inputs as untrusted; no autonomous privileged actions. |
| Audit | Customer-owned records of actor, permission, operation, destination, status and time; avoid storing full content unnecessarily. |
| Recovery | Bounded retries, disable switch, backup/export, reconciliation, rollback for reversible actions, documented incident response. |

### Cost policy
No eSyncBridge subscription, per-user fee, connector fee or license server. Organizations set their own limits for job frequency, request volume, storage and optional AI use. Preflight capabilities and budgets; pause known billable operations under free-only mode. Where pricing is unknown, require admin approval. Provider-level budget controls are authoritative; the app cannot guarantee prevention of every external charge.

### Ownership and operation
| EmbeddedOS maintains | Organization maintains |
|---|---|
| Public source, signed artifacts, reproducible build instructions, connector catalog and documentation. | Installation, provider subscriptions, credentials, approvals, state, logs and runtime configuration. |
| Security advisories, release notes, compatibility tests and community support. | Monitoring, quotas, backups, identity lifecycle, policy, incident response and upgrades. |

Public release infrastructure is acceptable; it is not a production customer service. No phone-home, mandatory telemetry, centralized tenant directory or shared operational database. Optional diagnostic export is explicit, redacted and user-controlled.

<!-- PAGE -->
## 06 | Code organization and connector contract

Keep the existing Python packages; extract pure logic before refactoring long-running services. The legacy bridge and FastAPI/MCP gateway remain optional N4 execution, not mandatory dependencies for native packages.

```text
 eSyncBridge-Agents/               # canonical source
   syncbridge/                     # existing engine
   esyncbridge_agents/             # existing AI/MCP
   services/audit_ingest/          # optional legacy worker
   core/                           # normalized objects, rules
     policy/  sync/  mapping/  audit/  costs/
   sdk/                            # contracts + test fixtures
   adapters/                       # host runtime implementations
     github_actions/  apps_script/  spfx/  forge/
     local_cli/  customer_worker/
   connectors/                     # provider operations
     github/  gitlab/  jira/  google/  microsoft/  slack/
   packages/                       # independent release units
     github_action/  google_addon/  microsoft_spfx/
     atlassian_forge/  slack_template/  nextcloud_app/
   catalog/                        # manifest + capability registry
   examples/  tests/  docs/  distribution/  .github/
```

A generated, minimal public Action distribution repository is recommended for GitHub Marketplace packaging; preserve the monorepo as canonical source, automate generation and pin its provenance. [2]

### Connector manifest requirements
```yaml
id: github-issues
version: 1.0.0                 # proposed schema example
execution: [github_actions, customer_worker]
permissions: {issues: read}
credentials: customer_owned
state: customer_owned
capabilities: [issues.list, issues.plan_sync]
write_enabled: false
allowed_egress: [api.github.com]
cost_class: provider_dependent
telemetry: disabled
```

Use JSON Schema for contracts; adapters must declare supported triggers, operations, auth modes, quotas, required scopes, storage and cost class. Add contract tests with fake provider responses and live tests against approved test tenants. TypeScript/JavaScript runtimes can implement the same versioned contract without embedding Python or a FastAPI server. Keep platform-specific UI and authentication outside the shared logic.

<!-- PAGE -->
## 07 | Release plan and enterprise acceptance

| Milestone | Deliverable and gate |
|---|---|
| V0.1 alpha | Inventory legacy code, split pure sync/policy functions, publish CLI and dry-run GitHub Action. Unit tests and reproducible build. |
| V0.2 beta | GitHub repository inventory, issue/bug reports, contributor history, PR and CI status; read-only by default. Pilot in consenting repositories. |
| V0.3 | Optional customer-owned GitHub App, cross-repo inventory, GitLab/Jira mappings and controlled write sync. Test conflicts, retries, quotas and recovery. |
| V0.4 | Google Workspace add-on and SharePoint-native UI; independent builds, OAuth/security review and tenant testing. |
| V0.5 | Forge, Nextcloud and Slack templates subject to feasibility/cost; marketplace listing submissions where compliant. |
| V1.0 LTS | Supported feature matrix, upgrade/uninstall paths, security review, enterprise acceptance and documented maintenance period. |

### Release workflow
Build and test from tagged source; produce signed packages, checksums, SBOMs, dependency notices, versioned schemas and migration notes. Separate pre-release and stable channels; require review before publishing. Provide install guides, consent screens, screenshots, privacy policy, support/security contacts, accessibility checks and platform-specific submission evidence. A release is not a marketplace approval: track submitted, approved, rejected and withdrawn states separately.

### Required acceptance tests
- Install with outbound access to EmbeddedOS blocked after artifact retrieval; core approved workflows still operate.
- Inspect network traces: only approved provider endpoints receive production data; no unexpected publisher telemetry.
- Demonstrate read-only token behavior, repository isolation, revocation, secret redaction and denial of unauthorized writes.
- Replay duplicate, reordered and failed events; demonstrate no duplicate tickets, no lost checkpoint and visible conflict handling.
- Simulate API quota/rate limits, exhausted compute budget, credential expiration and unavailable connectors; fail closed or pause.
- Verify private-to-public transfer denial, untrusted PR isolation, uninstall, state export, rollback and reproducible artifacts.

**First release definition:** a free GitHub Marketplace Action plus installable reusable workflow templates, customer-owned state and an optional private app registration guide. No hosted GitHub App listing, central database, always-on server or paid AI service is required for that profile.

<!-- PAGE -->
## 08 | Technical references and decision register

Official references checked 14 December 2026. Marketplace terms, quotas and review requirements may change; recheck before each submission.

[1] Existing source and documented status — https://github.com/embeddedos-org/eSyncBridge-Agents

[2] Publishing Actions — https://docs.github.com/en/actions/how-tos/create-and-publish-actions/publish-in-github-marketplace

[3] Actions billing — https://docs.github.com/en/actions/concepts/billing-and-usage

[4] Repository token — https://docs.github.com/en/actions/concepts/security/github_token

[5] GitHub App credential security — https://docs.github.com/en/apps/creating-github-apps/about-creating-github-apps/best-practices-for-creating-a-github-app

[6] Workflow troubleshooting — https://docs.github.com/en/actions/how-tos/troubleshoot-workflows

[7] GitHub App listing requirements — https://docs.github.com/en/apps/github-marketplace/creating-apps-for-github-marketplace/requirements-for-listing-an-app

[8] SharePoint store publishing — https://learn.microsoft.com/sharepoint/dev/spfx/publish-to-marketplace-overview

[9] SPFx runtime limits — https://learn.microsoft.com/en-us/sharepoint/dev/spfx/build-for-teams-considerations

[10] Google publishing — https://developers.google.com/workspace/marketplace/how-to-publish

[11] Apps Script quotas — https://developers.google.com/apps-script/guides/services/quotas

[12] Trigger identity — https://developers.google.com/apps-script/guides/triggers/installable

[13] Forge pricing — https://developer.atlassian.com/platform/forge/forge-platform-pricing/

[14] Forge distribution — https://developer.atlassian.com/platform/forge/distribute-your-apps/

[15] Slack execution and listing comparison — https://docs.slack.dev/workflows/comparing-workflows-apps

[16] Slack Deno SDK limitations — https://docs.slack.dev/tools/deno-slack-sdk/

[17] Zoom security review — https://developers.zoom.us/docs/distribute/security-requirements/

### Decisions requiring implementation validation
Customer-owned app registration and native UI packages are preferred; public listings with publisher webhooks or recurring vendor compute charges are gated. Other marketplaces in the feasibility matrix are candidates pending platform-specific proof. No compliance certification or marketplace approval is claimed.
