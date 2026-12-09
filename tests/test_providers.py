"""Claude, OpenAI and OpenAI-compatible providers: request shapes, tool loops, budgets, refusals (no network)."""
import json
from types import SimpleNamespace as NS

import pytest
from openai.types.chat import ChatCompletion

from esyncbridge_agents import agents, ai, providers, tools
from esyncbridge_agents.providers import anthropic_claude


@pytest.fixture
def echo_tool():
    seen = []
    tools.register_connector("provtest", "t", ())

    def echo_tool(text: str, times: int = 1) -> str:
        """Echo text."""
        seen.append(text)
        return text * times

    tools.register_tool(tools.Tool("echo_tool", echo_tool, "provtest", False, "Echo text."))
    yield seen
    tools.unregister_connector("provtest")


# ---- Claude ----------------------------------------------------------------------------------------------------

def claude_msg(stop, *blocks):
    return NS(stop_reason=stop, content=list(blocks))


class FakeAnthropic:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []
        self.beta = NS(messages=NS(create=self._create(beta=True)))
        self.messages = NS(create=self._create(beta=False))

    def _create(self, beta):
        def create(**params):
            self.calls.append({"beta": beta, **params, "messages": list(params["messages"])})
            return self.responses.pop(0)
        return create


def test_claude_tool_loop_with_fallbacks(monkeypatch, echo_tool):
    fake = FakeAnthropic([
        claude_msg("tool_use", NS(type="text", text="checking"),
                   NS(type="tool_use", id="tu1", name="echo_tool", input={"text": "hi", "times": 2}),
                   NS(type="tool_use", id="tu2", name="forbidden_tool", input={})),
        claude_msg("end_turn", NS(type="text", text="done: hihi")),
    ])
    monkeypatch.setattr(anthropic_claude, "client", lambda: fake)
    reply = ai.ask([("user", "echo hi twice")], provider="claude", tool_filter=lambda n: n == "echo_tool")
    assert reply == "done: hihi" and echo_tool == ["hi"]
    first = fake.calls[0]
    assert first["beta"] and first["betas"] == ["server-side-fallback-2026-07-01"] and first["fallbacks"] == "default"
    assert first["model"] == "claude-opus-5-5" and first["max_tokens"] == 16000
    assert first["tools"] == [{"name": "echo_tool", "description": "Echo text.", "input_schema": {
        "type": "object", "properties": {"text": {"type": "string"}, "times": {"type": "integer"}},
        "required": ["text"]}}]
    results = fake.calls[1]["messages"][-1]["content"]  # one user message carrying every tool_result
    assert results[0] == {"type": "tool_result", "tool_use_id": "tu1", "content": "hihi"}
    assert results[1]["tool_use_id"] == "tu2" and results[1]["is_error"] is True
    assert fake.calls[1]["messages"][-2]["role"] == "assistant"  # full assistant content echoed back


def test_claude_refusal_pause_and_fallback_switch(monkeypatch):
    fake = FakeAnthropic([claude_msg("refusal")])
    monkeypatch.setattr(anthropic_claude, "client", lambda: fake)
    assert ai.ask([("user", "x")], provider="anthropic", use_tools=False) == anthropic_claude.REFUSAL_REPLY

    fake = FakeAnthropic([claude_msg("pause_turn", NS(type="text", text="...")),
                          claude_msg("end_turn", NS(type="text", text="resumed"))])
    monkeypatch.setattr(anthropic_claude, "client", lambda: fake)
    monkeypatch.setenv("ANTHROPIC_FALLBACKS", "false")
    monkeypatch.setenv("ANTHROPIC_EFFORT", "high")
    assert ai.ask([("user", "x")], provider="anthropic", use_tools=False) == "resumed"
    assert fake.calls[0]["beta"] is False and "fallbacks" not in fake.calls[0]
    assert fake.calls[0]["output_config"] == {"effort": "high"}


def test_claude_budget_forces_final_answer(monkeypatch, echo_tool):
    monkeypatch.setenv("MAX_TOOL_CALLS", "1")
    call = lambda i: claude_msg("tool_use", NS(type="tool_use", id=f"t{i}", name="echo_tool", input={"text": str(i)}))
    fake = FakeAnthropic([call(1), call(2), claude_msg("end_turn", NS(type="text", text="final"))])
    monkeypatch.setattr(anthropic_claude, "client", lambda: fake)
    assert ai.ask([("user", "x")], provider="claude") == "final"
    assert echo_tool == ["1"]
    last = fake.calls[-1]
    assert last["tool_choice"] == {"type": "none"}
    blocks = last["messages"][-1]["content"]
    assert blocks[0]["is_error"] is True and blocks[-1]["type"] == "text"


# ---- OpenAI / OpenAI-compatible ---------------------------------------------------------------------------------

def completion(message):
    return ChatCompletion.model_validate({"id": "c", "object": "chat.completion", "created": 0, "model": "m",
                                          "choices": [{"index": 0, "finish_reason": "stop", "message": message}]})


class FakeOpenAI:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []
        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **params):
        self.calls.append({**params, "messages": list(params["messages"])})
        return self.responses.pop(0)


def test_openai_tool_loop(monkeypatch, echo_tool):
    fake = FakeOpenAI([
        completion({"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "echo_tool", "arguments": '{"text": "yo"}'}},
            {"id": "c2", "type": "function", "function": {"name": "echo_tool", "arguments": "not json"}}]}),
        completion({"role": "assistant", "content": "all done"}),
    ])
    p = providers.get("chatgpt")
    monkeypatch.setattr(p, "client", lambda: fake)
    monkeypatch.setenv("OPENAI_MODEL", "gpt-test")
    assert ai.ask([("user", "echo yo")], provider="openai", system_prompt="SYS") == "all done"
    first = fake.calls[0]
    assert first["model"] == "gpt-test" and first["messages"][0] == {"role": "system", "content": "SYS"}
    assert first["tools"][0]["function"]["name"] == "echo_tool"
    second = fake.calls[1]["messages"]
    assert second[-3]["role"] == "assistant" and len(second[-3]["tool_calls"]) == 2
    assert second[-2] == {"role": "tool", "tool_call_id": "c1", "content": "yo"}
    assert "not valid JSON" in second[-1]["content"]


def test_openai_compatible_needs_base_url_and_model(monkeypatch):
    p = providers.get("ollama")
    assert p.name == "openai_compatible" and not p.is_configured()
    with pytest.raises(RuntimeError):
        p.default_model()
    monkeypatch.setenv("OPENAI_COMPAT_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("OPENAI_COMPAT_MODEL", "qwen3-coder:30b")
    assert p.is_configured() and p.default_model() == "qwen3-coder:30b"


# ---- agents choose providers -----------------------------------------------------------------------------------

def test_agents_route_to_their_provider(monkeypatch, fake_ai):
    monkeypatch.setenv("AGENTS_JSON", json.dumps([
        {"name": "claude", "provider": "anthropic", "model": "claude-sonnet-5-5"},
        {"name": "gpt", "provider": "chatgpt"},
        {"name": "local", "provider": "ollama"},
        {"name": "bad", "provider": "antigravity"},  # not a provider: skipped
    ]))
    found = agents.all_agents()
    assert set(found) == {"default", "claude", "gpt", "local"}
    agents.ask("claude", [("user", "hi")])
    assert fake_ai[-1]["provider"] == "anthropic" and fake_ai[-1]["model"] == "claude-sonnet-5-5"
    assert found["gpt"].to_dict()["provider"] == "openai"


def test_unknown_provider_errors():
    with pytest.raises(KeyError):
        providers.get("antigravity")
    assert providers.resolve_name(None) == "gemini"
