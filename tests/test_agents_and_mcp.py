"""Multiple agents, the AI tool-calling loop, and external MCP servers (no network: in-process MCP server)."""
import json

import pytest
from google.genai import types
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from esyncbridge_agents import agents, ai, mcp_client, tools
from esyncbridge_agents.connectors.http import ConnectorError
from esyncbridge_agents.providers import gemini as gemini_provider

# ---- helpers ------------------------------------------------------------------------------------------------------


@pytest.fixture
def test_tools():
    """Two always-configured local tools for the AI loop tests."""
    calls = []
    tools.register_connector("testconn", "test", ())

    def echo_tool(text: str) -> str:
        """Echo text back."""
        calls.append(("echo_tool", text))
        return f"echo:{text}"

    def other_tool(n: int) -> int:
        """Return n + 1."""
        calls.append(("other_tool", n))
        return n + 1

    for f in (echo_tool, other_tool):
        tools.register_tool(tools.Tool(f.__name__, f, "testconn", False, f.__doc__))
    yield calls
    tools.unregister_connector("testconn")


def fn_call(name, **args):
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(
        role="model", parts=[types.Part(function_call=types.FunctionCall(name=name, args=args))]))])


def text(t):
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(
        role="model", parts=[types.Part(text=t)]))])


class FakeGemini:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.models = self

    def generate_content(self, model, contents, config):
        self.requests.append({"contents": list(contents), "config": config})
        return self.responses.pop(0)


def declared(req) -> set[str]:
    cfg_tools = req["config"].tools or []
    return {d.name for t in cfg_tools for d in (t.function_declarations or [])}


# ---- AI core tool loop --------------------------------------------------------------------------------------------

def test_tool_loop_runs_tool_and_returns_final_text(monkeypatch, test_tools):
    fake = FakeGemini([fn_call("echo_tool", text="hi"), text("done")])
    monkeypatch.setattr(gemini_provider, "client", lambda: fake)
    assert ai.ask([("user", "say hi")]) == "done"
    assert test_tools == [("echo_tool", "hi")]
    last_turn = fake.requests[1]["contents"][-1]
    assert last_turn.parts[0].function_response.response == {"result": "echo:hi"}


def test_tool_filter_limits_declarations_and_blocks_calls(monkeypatch, test_tools):
    fake = FakeGemini([fn_call("other_tool", n=1), text("ok")])
    monkeypatch.setattr(gemini_provider, "client", lambda: fake)
    ai.ask([("user", "x")], tool_filter=lambda name: name == "echo_tool")
    assert "echo_tool" in declared(fake.requests[0]) and "other_tool" not in declared(fake.requests[0])
    assert test_tools == []  # the model asked for a tool this agent may not use: refused, not executed
    response = fake.requests[1]["contents"][-1].parts[0].function_response.response
    assert "not available to this agent" in response["error"]


def test_tool_budget_forces_a_final_answer(monkeypatch, test_tools):
    monkeypatch.setenv("MAX_TOOL_CALLS", "2")
    fake = FakeGemini([fn_call("echo_tool", text="1"), fn_call("echo_tool", text="2"),
                       fn_call("echo_tool", text="3"), text("final")])
    monkeypatch.setattr(gemini_provider, "client", lambda: fake)
    assert ai.ask([("user", "loop")]) == "final"
    assert len(test_tools) == 2 and fake.requests[-1]["config"].tools is None


def test_tool_errors_are_reported_to_the_model(monkeypatch, test_tools):
    def boom(**_):
        raise RuntimeError("kaput")

    tools.register_tool(tools.Tool("boom_tool", boom, "testconn", False, "fails"))
    fake = FakeGemini([fn_call("boom_tool"), text("sorry")])
    monkeypatch.setattr(gemini_provider, "client", lambda: fake)
    assert ai.ask([("user", "x")]) == "sorry"
    assert "kaput" in fake.requests[1]["contents"][-1].parts[0].function_response.response["error"]


# ---- multiple agents ----------------------------------------------------------------------------------------------

AGENTS = [
    {"name": "hr", "description": "HR", "system_prompt": "You are HR.", "tools": [], "channels": ["slack:CHR"]},
    {"name": "eng", "description": "Engineering", "tools": ["echo_*"]},
    {"name": "Bad Name!", "description": "skipped"},
]


def test_agents_config(monkeypatch):
    assert set(agents.all_agents()) == {"default"}
    monkeypatch.setenv("AGENTS_JSON", json.dumps(AGENTS))
    found = agents.all_agents()
    assert set(found) == {"default", "hr", "eng"}  # invalid entry skipped
    assert found["eng"].allows_tool("echo_tool") and not found["eng"].allows_tool("other_tool")
    assert found["default"].allows_tool("anything")
    assert found["hr"].allows_channel("slack:CHR") and not found["hr"].allows_channel("slack:C1")


def test_agent_ask_uses_its_prompt_and_tool_scope(monkeypatch, fake_ai):
    monkeypatch.setenv("AGENTS_JSON", json.dumps(AGENTS))
    agents.ask("hr", [("user", "leave policy?")])
    agents.ask("eng", [("user", "build status?")])
    hr, eng = fake_ai
    assert hr["system_prompt"] == "You are HR." and hr["use_tools"] is False  # tools: [] means no tools
    assert eng["use_tools"] is True and eng["tool_filter"]("echo_tool") and not eng["tool_filter"]("other_tool")
    with pytest.raises(KeyError):
        agents.ask("nope", [("user", "x")])


def test_gateway_lists_and_routes_agents(client, auth, fake_ai, monkeypatch):
    monkeypatch.setenv("AGENTS_JSON", json.dumps(AGENTS))
    names = [a["name"] for a in client.get("/v1/agents", headers=auth).json()]
    assert names == ["default", "hr", "eng"]
    r = client.post("/v1/chat", headers=auth, json={"agent": "hr", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200 and r.json()["agent"] == "hr"
    assert fake_ai[-1]["system_prompt"] == "You are HR."
    r = client.post("/v1/chat", headers=auth, json={"agent": "ghost", "messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 404


def test_bridged_channel_triggers_named_agents(monkeypatch, fake_ai):
    from conftest import make_msg

    from syncbridge.agents import AgentBridge, local_ask

    monkeypatch.setenv("AGENTS_JSON", json.dumps(AGENTS))
    bridge = AgentBridge(local_ask, {"slack:CHR", "slack:C1"})
    bridge._lazy_names = True
    assert bridge.resolve(make_msg(channel="CHR", text="!hr how much leave?")) == ("hr", "how much leave?")
    assert bridge.resolve(make_msg(channel="C1", text="!hr how much leave?")) is None  # hr limited to CHR
    assert bridge.resolve(make_msg(channel="C1", text="!eng is CI green?")) == ("eng", "is CI green?")
    assert bridge.resolve(make_msg(channel="C1", text="!ask hello")) == ("default", "hello")
    assert bridge.resolve(make_msg(channel="C1", text="!important meeting at 3")) is None  # not an agent
    bridge.answer(make_msg(channel="CHR", text="!hr how much leave?"), "Ada")
    assert fake_ai[-1]["system_prompt"].startswith("You are HR.")


# ---- external MCP servers -----------------------------------------------------------------------------------------

def remote_server() -> MCPServer:
    server = MCPServer("calc")

    def add(a: int, b: int) -> int:
        """Add two integers."""
        return a + b

    def delete_thing(thing_id: str) -> str:
        """Delete a thing."""
        return f"deleted {thing_id}"

    def fail() -> str:
        """Always fails."""
        raise ValueError("remote failure")

    server.add_tool(add, annotations=ToolAnnotations(read_only_hint=True))
    server.add_tool(delete_thing)
    server.add_tool(fail, annotations=ToolAnnotations(read_only_hint=True))
    return server


@pytest.fixture
def calc_server(monkeypatch):
    monkeypatch.setattr(mcp_client, "_transport", lambda cfg, http_client=None: remote_server())
    monkeypatch.setenv("MCP_SERVERS", json.dumps([{"name": "calc", "url": "https://calc.example/mcp"}]))
    mcp_client.load(force=True)
    yield
    tools.unregister_connector("mcp:calc")
    mcp_client.reset()


def test_mcp_tools_are_discovered_and_callable(calc_server, monkeypatch):
    available = {t.name: t for t in tools.available()}
    assert "calc__add" in available and "calc__fail" in available
    assert "calc__delete_thing" not in available  # no read-only hint -> write tool -> hidden by default
    assert available["calc__add"].schema["properties"].keys() == {"a", "b"}
    assert "5" in json.dumps(tools.call("calc__add", {"a": 2, "b": 3}))
    with pytest.raises(ConnectorError, match="Error executing tool fail"):  # server hides internals
        tools.call("calc__fail", {})
    monkeypatch.setenv("ALLOW_WRITE_TOOLS", "true")
    assert "deleted x1" in json.dumps(tools.call("calc__delete_thing", {"thing_id": "x1"}))


def test_mcp_allow_list_and_read_only_override(monkeypatch):
    monkeypatch.setattr(mcp_client, "_transport", lambda cfg, http_client=None: remote_server())
    monkeypatch.setenv("MCP_SERVERS", json.dumps(
        [{"name": "calc", "url": "https://calc.example/mcp", "tools": ["add", "delete_*"], "read_only": True}]))
    try:
        mcp_client.load(force=True)
        names = {t.name for t in tools.available()}
        assert {"calc__add", "calc__delete_thing"} <= names and "calc__fail" not in names
    finally:
        tools.unregister_connector("mcp:calc")
        mcp_client.reset()


def test_unreachable_mcp_server_is_skipped(monkeypatch):
    def down(cfg, http_client=None):
        raise ConnectionError("refused")

    monkeypatch.setattr(mcp_client, "_transport", down)
    monkeypatch.setenv("MCP_SERVERS", json.dumps([{"name": "down", "url": "https://down.example/mcp"}]))
    mcp_client.load(force=True)  # must not raise
    assert not [t for t in tools.all_tools() if t.connector == "mcp:down"]
    mcp_client.reset()


def test_mcp_server_config_validation():
    good = mcp_client.parse_servers([
        {"name": "a", "url": "https://x.example/mcp"},
        {"name": "b", "url": "http://localhost:3000/mcp"},
        {"name": "c", "command": "npx", "args": ["-y", "server"]},
    ])
    assert [s.name for s in good] == ["a", "b", "c"]
    bad = mcp_client.parse_servers([
        {"name": "d", "url": "http://evil.example/mcp"},          # plain http off-localhost
        {"name": "e", "url": "https://x", "command": "npx"},       # both transports
        {"name": "Bad-Name", "url": "https://x.example/mcp"},      # bad name
        {"name": "a", "url": "https://x.example/mcp"},
        {"name": "a", "url": "https://y.example/mcp"},             # duplicate
        "not-an-object",
    ])
    assert [s.name for s in bad] == ["a"]


def test_gateway_reexports_mcp_tools_with_schema(calc_server, client, auth):
    headers = {**auth, "Accept": "application/json, text/event-stream"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    assert client.post("/mcp", headers=headers, json=init).status_code == 200
    r = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert r.status_code == 200
    payload = json.loads(next(line[5:] for line in r.text.splitlines() if line.startswith("data:")))
    listed = {t["name"]: t for t in payload["result"]["tools"]}
    assert "list_agents" in listed and "calc__add" in listed
    schema = listed["calc__add"]["inputSchema"]
    assert set(schema["properties"]) == {"a", "b"} and set(schema.get("required", [])) == {"a", "b"}
    assert schema["properties"]["a"]["type"] == "integer"
    servers = client.get("/v1/mcp-servers", headers=auth).json()
    assert servers[0]["name"] == "calc" and "calc__add" in servers[0]["tools"]
