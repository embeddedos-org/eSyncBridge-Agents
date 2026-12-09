# Nodes: control coding agents on your machines from chat

A **node** is a machine you own that runs `esyncbridge-node`. People in allowed chat channels, and apps holding
an allowed API key, can send it a prompt for one of its **runners**:

| Runner | Command it runs | Install on the node |
|---|---|---|
| `claude` | `claude -p "<prompt>"` | Claude Code |
| `codex` | `codex exec "<prompt>"` | Codex CLI |
| `gemini` | `gemini -p "<prompt>"` | Gemini CLI |
| your own | any argv with one `{prompt}` element (`NODE_RUNNERS_JSON`) | anything |

The node runs the command in `NODE_WORKDIR` and sends the output back. In chat, the result is posted in the same
thread.

## How control works (the Tailscale model)

```
 chat user ── "!node build-box claude …" ──► gateway ──(queued task)──┐
 app ──────── POST /v1/nodes/build-box/tasks ─►   │                    │  long-poll over HTTPS (outbound only)
                                                  │ ◄──────────────────┴── esyncbridge-node on build-box
 admin ────── approve / revoke / delete ─────►    │ ──── task ──► runs `claude -p …` (no shell)
                                                  │ ◄─── result ── posted back to the chat thread
```

| Step | What happens |
|---|---|
| **Join** | The node calls `POST /v1/node/register` with a **pre-auth key** (`NODE_AUTH_KEYS`). It receives its own node token, which is returned once, stored on the node with mode 600, and stored on the gateway only as a SHA-256 hash. |
| **Approve** | The node waits as `pending` until an admin calls `POST /v1/nodes/{name}/approve`, unless `NODE_AUTO_APPROVE=true`. |
| **Run** | The node long-polls `GET /v1/node/poll`. It needs no inbound port, no public IP and no VPN. |
| **ACL** | Chat: `NODE_ACL` lists the channels and users allowed per node, and only applies inside `AGENT_ALLOWED_CHANNELS`. API: a scoped key lists its `"nodes"`. Everyone else gets "unknown node". |
| **Revoke** | `POST /v1/nodes/{name}/revoke` cancels the node's open tasks on the gateway; even an open long-poll gets nothing more. The node stops on its next poll. A run already in progress on the node finishes (or hits `NODE_TASK_TIMEOUT`), but its result is rejected. |
| **Delete** | `DELETE /v1/nodes/{name}` forgets the node. A running node notices and rejoins with its pre-auth key, so it needs approval again (or comes straight back if `NODE_AUTO_APPROVE=true`). To keep a machine out, **revoke** it, or rotate `NODE_AUTH_KEYS`. |

## Set up

**1. Gateway** (environment of the service that runs `/v1`):

```bash
NODES_ENABLED=true
NODE_AUTH_KEYS=<long random string>            # e.g. python -c "import secrets; print(secrets.token_urlsafe(32))"
# chat control (needs AGENTS_ENABLED=true and the channel in AGENT_ALLOWED_CHANNELS):
NODE_ACL={"build-box": ["slack:user:U0123ABCD", "teams:user:<aad-object-id>"], "docs-vm": ["slack:C0DOCS"]}
```

**2. Node:**

```bash
pip install "git+https://github.com/embeddedos-org/eSyncBridge-Agents"
export NODE_GATEWAY_URL=https://agents.example.com
export NODE_PREAUTH_KEY=<one of NODE_AUTH_KEYS>
export NODE_NAME=build-box
export NODE_RUNNERS=claude,codex               # only these run; nothing is enabled by default
export NODE_WORKDIR=/srv/checkouts/main
esyncbridge-node
```

**3. Approve it:**

```bash
curl -s -H "Authorization: Bearer $AGENT_API_KEY" https://agents.example.com/v1/nodes
curl -s -X POST -H "Authorization: Bearer $AGENT_API_KEY" https://agents.example.com/v1/nodes/build-box/approve
```

**4. Use it:**

```text
!node                                       list the nodes you may use
!node build-box summarize the README        default runner (the node's first)
!node build-box codex run the unit tests and tell me which fail
```

Or over the API (full key, or a scoped key whose `"nodes"` includes it):

```bash
curl -s -X POST https://agents.example.com/v1/nodes/build-box/tasks -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"runner": "claude", "prompt": "summarize the README", "wait": 45}'
curl -s https://agents.example.com/v1/nodes/tasks/<id>?wait=30 -H "Authorization: Bearer $KEY"
```

Task states: `queued` → `running` → `done` / `failed`. A task can also end `expired` (no node picked it up within
`NODE_TASK_TTL`) or `cancelled` (its node was revoked or deleted).

## What runners may do

The built-in runners pass **no permission-bypass flags**, so each CLI keeps its own rules for non-interactive use.
For example, Claude Code in `-p` mode can only use the tools your Claude Code settings allow. To let a runner edit
files or run commands, grant that in the CLI's own configuration on the node, scoped to `NODE_WORKDIR`. Do not use
blanket "skip permissions" flags on a machine with sensitive access.

Run the node as a dedicated OS user with only the checkouts and credentials it needs.

## Security properties

- The prompt is passed as **one argv element** of a fixed command, with **no shell**: `$(…)`, `;` and pipes stay
  literal text.
- Prompts starting with `-` are refused on both the gateway and the node, so a prompt cannot add command-line options.
- Runners do not inherit `NODE_*` variables, so the pre-auth key is not in their environment. **But a runner runs
  as the same OS user as `esyncbridge-node`.** A runner allowed to read files outside `NODE_WORKDIR` could read the
  node token in `NODE_STATE_FILE` and act as the node. Keep `NODE_STATE_FILE` outside `NODE_WORKDIR`, limit each
  CLI's file access to the workdir, and for strong isolation start the runner as a different OS user through a
  custom runner.
- On timeout the runner's whole process group is killed (POSIX), not just the direct child.
- Output is spooled to temporary files and capped (`NODE_OUTPUT_LIMIT`, default 20,000 characters). Finished tasks, prompt and output included,
  are deleted after `NODE_TASK_RETENTION_HOURS` (default 24).
- Hidden nodes and tasks answer 404, the same as missing ones.
- Treat chat text as untrusted. Anyone in a channel listed in `NODE_ACL` can drive that node, so prefer
  `platform:user:<id>` entries for powerful nodes.

## Running it over Tailscale (optional)

Nodes only need outbound HTTPS to the gateway, so Tailscale is optional. It helps when you want the gateway and
its admin routes off the public internet:

| Goal | How |
|---|---|
| Gateway reachable only inside your tailnet | Run the gateway on a tailnet machine and publish it with `tailscale serve` (HTTPS on its `*.ts.net` name). Point `NODE_GATEWAY_URL` at that name. Nodes on the tailnet reach it; nothing is public. |
| Platform webhooks must still reach `/sync/webhooks/*` | Slack, Teams, Google Chat and others need a public URL. Either expose the gateway with `tailscale funnel`, or put a separate public reverse proxy or tunnel in front of only `/sync/webhooks/` and `/webhooks/`. |
| Tailscale ACLs as a second layer | Allow only node machines (by tag) to reach the gateway's port. Node approval, revoke and `NODE_ACL` still apply on top. |
| Fully self-hosted control plane | Headscale is an open-source Tailscale-compatible control server. |

Check `tailscale serve --help` and `tailscale funnel --help` for your version's exact flags, and Tailscale's
current plan terms for your organization's size. These commands and plans were not tested as part of this project.

## Limits

- Results posted to chat come from the gateway process that queued the task. If the gateway restarts mid-task, the
  result is still stored and readable through `GET /v1/nodes/tasks/{id}`, but the chat follow-up is lost.
- Run the gateway as **one worker process** (the default for `uvicorn` and the Docker image). A task is never handed
  out twice, but chat follow-ups and long-polls are tied to the process that holds them.
- Windows nodes are untested. `.cmd`/`.bat` runners are refused because Windows runs them through `cmd.exe`.
- `!node` works with the local agent backend (`AGENT_BACKEND=local`), where nodes live in the same process.
- Without a persistent disk (for example Render's free tier), `nodes.db` resets on restart. Nodes notice the
  unknown token, rejoin with their pre-auth key, and need approval again unless `NODE_AUTO_APPROVE=true`.
