"""MCP server (MCP Python SDK 2.x) exposing every available connector tool plus `ask_agent`.

Two ways to run it:
  * Remote (Streamable HTTP): mounted by the gateway at https://<gateway>/mcp, protected by AGENT_API_KEYS.
  * Local (stdio), e.g. for Claude Desktop or other MCP clients:  python -m esyncbridge_agents.mcp_server
"""
from __future__ import annotations

import contextlib
import logging
import weakref

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from . import __version__, agents, config, tools

log = logging.getLogger(__name__)


def build_server() -> MCPServer:
    tools.load_all()
    server = MCPServer(
        "esyncbridge-agents",
        version=__version__,
        instructions="Tools for Jira, Salesforce, GitHub and other connected systems, plus the organization's AI assistant.",
    )
    for t in tools.available():
        _export(server, t)
    _follow_registry(server)

    def ask_agent(question: str, agent: str = "default") -> str:
        """Ask one of the organization's AI agents a question (see list_agents). It can use its allowed tools."""
        if agents.get(agent) is None:
            return f"Unknown agent '{agent}'. Available: {', '.join(agents.all_agents())}"
        return agents.ask(agent, [("user", question)]) or ""

    def list_agents() -> list[dict]:
        """List the AI agents available through ask_agent, with their descriptions and tool scopes."""
        return [a.to_dict() for a in agents.all_agents().values()]

    server.add_tool(ask_agent, name="ask_agent", description=ask_agent.__doc__)
    server.add_tool(list_agents, name="list_agents", description=list_agents.__doc__,
                    annotations=ToolAnnotations(read_only_hint=True))
    # Deprecated alias kept so MCP clients configured before the rename keep working.
    server.add_tool(ask_agent, name="ask_eos_agent", description="Deprecated alias of ask_agent.")
    return server


def _export(server: MCPServer, t: tools.Tool) -> None:
    try:
        server.add_tool(
            t.func,
            name=t.name,
            description=t.description,
            annotations=ToolAnnotations(read_only_hint=not t.writes, destructive_hint=t.writes, open_world_hint=True),
        )
    except Exception as e:  # noqa: BLE001 - a third-party tool definition must never stop the gateway
        log.error("Not exporting tool %s over MCP: %s: %s", t.name, type(e).__name__, e)


def _follow_registry(server: MCPServer) -> None:
    """Keep this server's tool list in sync with the registry (tools from MCP servers that come and go)."""
    ref = weakref.ref(server)

    def on_change(event: str, t: tools.Tool) -> None:
        srv = ref()
        if srv is None:  # server gone (e.g. a test app): stop listening
            tools.remove_listener(on_change)
            return
        if event == "removed":
            with contextlib.suppress(Exception):  # it may never have been exported
                srv.remove_tool(t.name)
        elif event == "added" and t in tools.available():
            _export(srv, t)

    tools.add_listener(on_change)


def transport_security() -> TransportSecuritySettings:
    """Host-header checks: MCP_ALLOWED_HOSTS, else Render's public hostname. Without either, rely on API keys."""
    hosts = config.env_list("MCP_ALLOWED_HOSTS")
    render_host = config.env("RENDER_EXTERNAL_HOSTNAME")
    if not hosts and render_host:
        hosts = [render_host]
    if not hosts:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts)


def http_app(server: MCPServer):
    return server.streamable_http_app(stateless_http=True, transport_security=transport_security())


if __name__ == "__main__":
    build_server().run()  # stdio transport
