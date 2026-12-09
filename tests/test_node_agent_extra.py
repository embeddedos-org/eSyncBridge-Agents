"""node_agent: runner config edge cases, NodeClient HTTP state machine (with a fake session), result reporting
retries, and the esyncbridge-node CLI entry point. No network: every HTTP call goes to FakeSession."""
import json
import logging
import os
import runpy
import signal
import sys
from pathlib import Path
from typing import ClassVar

import pytest
import requests

from esyncbridge_agents import node_agent
from esyncbridge_agents.node_agent import NodeClient, _check_url, _detail, _kill, _read, load_runners, run_task

pytestmark = pytest.mark.filterwarnings("ignore:You should not use the 'timeout' argument")

NO_JSON = object()


class FakeResp:
    def __init__(self, status_code, body=NO_JSON, text=""):
        self.status_code = status_code
        self._body = body
        self.text = text

    def json(self):
        if self._body is NO_JSON:
            raise ValueError("not json")
        return self._body


class FakeSession:
    """Pops scripted responses (or exceptions) per method and records every call."""

    def __init__(self, get=(), post=()):
        self.get_script = list(get)
        self.post_script = list(post)
        self.calls = []

    def _next(self, script, method, url, kw):
        self.calls.append((method, url, kw))
        item = script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def get(self, url, **kw):
        return self._next(self.get_script, "GET", url, kw)

    def post(self, url, **kw):
        return self._next(self.post_script, "POST", url, kw)


class Sleeps(list):
    def __call__(self, s):
        self.append(s)


def make_client(tmp_path, session, preauth="join", token=None, **kw):
    state = tmp_path / "state" / "node.json"
    if token is not None:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"name": "box", "token": token}))
    sleeps = Sleeps()
    c = NodeClient("https://gw.example/", "box", {"echo": ["echo", "{prompt}"]}, state, preauth=preauth,
                   session=session, poll_wait=0, sleep=sleeps, **kw)
    return c, sleeps


# ---- load_runners --------------------------------------------------------------------------------------------

def test_runners_json_must_be_an_object(monkeypatch):
    monkeypatch.setenv("NODE_RUNNERS", "claude")
    monkeypatch.setenv("NODE_RUNNERS_JSON", json.dumps([["tool", "{prompt}"]]))
    with pytest.raises(ValueError, match="must be a JSON object"):
        load_runners()


@pytest.mark.parametrize("argv", [
    [],                                   # empty
    ["tool"],                             # no placeholder
    ["tool", "{prompt}", "{prompt}"],     # placeholder twice
    ["tool", 3, "{prompt}"],              # non-string argument
    "tool {prompt}",                      # not a list (would need a shell)
    ["C:/x/run.bat", "{prompt}"],         # .bat goes through cmd.exe
])
def test_invalid_custom_runner_definitions(monkeypatch, argv):
    monkeypatch.setenv("NODE_RUNNERS_JSON", json.dumps({"mine": argv}))
    with pytest.raises(ValueError):
        load_runners()


def test_custom_runner_name_must_be_safe_when_enabled(monkeypatch):
    monkeypatch.setenv("NODE_RUNNERS_JSON", json.dumps({"1bad": ["tool", "{prompt}"], "my.tool": ["t", "{prompt}"]}))
    assert load_runners() == {}  # defined but not enabled: fine
    for name in ("1bad", "my.tool"):
        monkeypatch.setenv("NODE_RUNNERS", name)
        with pytest.raises(ValueError, match="must match"):
            load_runners()


def test_runner_names_are_case_insensitive_and_blank_entries_ignored(monkeypatch):
    monkeypatch.setenv("NODE_RUNNERS_JSON", json.dumps({"Mine": ["tool", "-x", "{prompt}"]}))
    monkeypatch.setenv("NODE_RUNNERS", " MINE , ,Claude,")
    assert load_runners() == {"mine": ["tool", "-x", "{prompt}"], "claude": ["claude", "-p", "{prompt}"]}


def test_custom_runner_can_override_a_builtin(monkeypatch):
    monkeypatch.setenv("NODE_RUNNERS_JSON", json.dumps({"claude": ["/opt/claude", "--print", "{prompt}"]}))
    monkeypatch.setenv("NODE_RUNNERS", "claude")
    assert load_runners() == {"claude": ["/opt/claude", "--print", "{prompt}"]}


# ---- run_task / helpers ----------------------------------------------------------------------------------------

def py(code):
    return [sys.executable, "-c", code, "{prompt}"]


def test_stderr_is_appended_only_on_failure():
    noisy = "import sys; print('out'); print('warn', file=sys.stderr); sys.exit(int(sys.argv[1]))"
    ok, out, code = run_task({"runner": "r", "prompt": "3"}, {"r": py(noisy)})
    assert (ok, code) == (False, 3) and out == "out\n\n[stderr]\nwarn"
    ok, out, code = run_task({"runner": "r", "prompt": "0"}, {"r": py(noisy)})
    assert (ok, code, out) == (True, 0, "out")  # stderr chatter on success is not sent back


def test_failure_without_output_reports_placeholder_and_exit_code():
    ok, out, code = run_task({"runner": "r", "prompt": "x"}, {"r": py("import sys; sys.exit(7)")})
    assert (ok, out, code) == (False, "(no output)", 7)


def test_prompt_is_stripped_and_workdir_and_env_are_applied(monkeypatch, tmp_path):
    monkeypatch.setenv("NODE_PREAUTH_KEY", "secret")
    monkeypatch.setenv("SOME_OTHER_VAR", "visible")
    code = ("import json, os, sys; print(json.dumps({'prompt': sys.argv[1], 'cwd': os.getcwd(), "
            "'other': os.environ.get('SOME_OTHER_VAR'), 'leaked': [k for k in os.environ if k.startswith('NODE_')]}))")
    ok, out, _ = run_task({"runner": "r", "prompt": "  hello world \n"}, {"r": py(code)}, workdir=str(tmp_path))
    assert ok
    seen = json.loads(out)
    assert seen["prompt"] == "hello world" and Path(seen["cwd"]).resolve() == tmp_path.resolve()
    assert seen["other"] == "visible" and seen["leaked"] == []


def test_prompt_that_is_only_dashes_after_strip_is_refused():
    assert run_task({"runner": "r", "prompt": "   --help"}, {"r": py("print(1)")}) == (
        False, "Refused: empty prompt or prompt starting with '-'", None)
    assert run_task({"runner": "r"}, {"r": py("print(1)")})[0] is False  # missing prompt


def test_read_decodes_invalid_utf8_and_bounds_bytes(tmp_path):
    p = tmp_path / "f"
    p.write_bytes(b"ok \xff\xfe" + b"z" * 100)
    with open(p, "rb") as f:
        f.read()  # _read must rewind
        text = _read(f, limit=5)
    assert text.startswith("ok \ufffd") and len(text.encode("utf-8", "replace")) <= 5 * 4 + 1 + 4


class FakeProc:
    pid = 424242

    def __init__(self):
        self.killed = self.waited = False

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        self.waited = True


def test_kill_tolerates_already_dead_process_group(monkeypatch):
    seen = []

    def killpg(pid, sig):
        seen.append((pid, sig))
        raise ProcessLookupError

    monkeypatch.setattr(os, "killpg", killpg)
    proc = FakeProc()
    _kill(proc, posix=True)
    assert seen == [(424242, signal.SIGKILL)] and proc.waited and not proc.killed


def test_kill_non_posix_kills_direct_child(monkeypatch):
    monkeypatch.setattr(os, "killpg", lambda *a: pytest.fail("killpg must not be used off POSIX"))
    proc = FakeProc()
    _kill(proc, posix=False)
    assert proc.killed and proc.waited


# ---- state file ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("content", [None, "not json", "[1, 2]", ""])
def test_load_token_tolerates_missing_or_corrupt_state(tmp_path, content):
    state = tmp_path / "s.json"
    if content is not None:
        state.write_text(content)
    assert NodeClient("https://gw", "box", {}, state, session=FakeSession()).token is None


def test_save_token_creates_dirs_and_none_deletes(tmp_path):
    state = tmp_path / "a" / "b" / "s.json"
    c = NodeClient("https://gw", "box", {}, state, session=FakeSession())
    c._save_token("tok")
    assert json.loads(state.read_text()) == {"name": "box", "token": "tok"}
    assert oct(state.stat().st_mode & 0o777) == "0o600"
    assert NodeClient("https://gw", "box", {}, state, session=FakeSession()).token == "tok"
    c._save_token(None)
    assert not state.exists()
    c._save_token(None)  # already gone: no error


# ---- register ----------------------------------------------------------------------------------------------------

def test_register_without_preauth_makes_no_request(tmp_path, caplog):
    s = FakeSession()
    c, _ = make_client(tmp_path, s, preauth=None)
    assert c.register() is False and s.calls == []
    assert "NODE_PREAUTH_KEY is not set" in caplog.text


def test_register_rejected_keeps_no_token(tmp_path, caplog):
    s = FakeSession(post=[FakeResp(401, {"detail": "bad pre-auth key"})])
    c, _ = make_client(tmp_path, s)
    assert c.register() is False
    assert c.token is None and not c.state_file.exists()
    assert "Registration failed (401): bad pre-auth key" in caplog.text


def test_register_success_sends_expected_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(node_agent.socket, "gethostname", lambda: "box.local")
    s = FakeSession(post=[FakeResp(200, {"token": "nt-1", "name": "box", "status": "pending"})])
    c, _ = make_client(tmp_path, s)
    c.runners = {"codex": [], "claude": []}
    assert c.register() is True
    method, url, kw = s.calls[0]
    assert (method, url) == ("POST", "https://gw.example/v1/node/register")  # trailing slash trimmed
    assert kw["headers"] == {"Authorization": "Bearer join"}
    assert kw["json"] == {"name": "box", "runners": ["claude", "codex"], "hostname": "box.local"}
    assert c.token == "nt-1" and json.loads(c.state_file.read_text())["token"] == "nt-1"


# ---- step --------------------------------------------------------------------------------------------------------

def test_step_stops_when_unregistered_and_cannot_register(tmp_path):
    s = FakeSession()
    c, _ = make_client(tmp_path, s, preauth=None)
    assert c.step() is False and s.calls == []


def test_step_poll_uses_token_and_wait(tmp_path):
    s = FakeSession(get=[FakeResp(204)])
    c, sleeps = make_client(tmp_path, s, token="nt")
    c.poll_wait = 7
    assert c.step() is True and sleeps == []
    _, url, kw = s.calls[0]
    assert url == "https://gw.example/v1/node/poll" and kw["params"] == {"wait": 7}
    assert kw["headers"] == {"Authorization": "Bearer nt"} and kw["timeout"] == 22


def test_step_backs_off_exponentially_when_gateway_unreachable_and_resets(tmp_path):
    errs = [requests.ConnectionError("down")] * 8
    s = FakeSession(get=[*errs, FakeResp(204), requests.Timeout("slow")])
    c, sleeps = make_client(tmp_path, s, token="nt")
    for _ in range(8):
        assert c.step() is True
    assert sleeps == [1, 2, 4, 8, 16, 32, 60, 60]  # capped at 60s
    assert c.step() is True and c.backoff == 1.0  # success resets
    assert c.step() is True and sleeps[-1] == 1


def test_step_dispatches_task_to_handle(tmp_path, monkeypatch):
    handled = []
    s = FakeSession(get=[FakeResp(200, {"id": "t1", "runner": "echo", "prompt": "hi"})])
    c, _ = make_client(tmp_path, s, token="nt")
    monkeypatch.setattr(c, "handle", handled.append)
    assert c.step() is True and handled == [{"id": "t1", "runner": "echo", "prompt": "hi"}]


def test_step_waits_while_pending_approval(tmp_path):
    c, sleeps = make_client(tmp_path, FakeSession(get=[FakeResp(409)]), token="nt")
    assert c.step() is True and sleeps == [10]


def test_step_stops_when_revoked(tmp_path):
    c, sleeps = make_client(tmp_path, FakeSession(get=[FakeResp(403)]), token="nt")
    assert c.step() is False and sleeps == []
    assert c.state_file.exists()  # token kept; the admin decides


def test_step_reregisters_on_401(tmp_path):
    s = FakeSession(get=[FakeResp(401)], post=[FakeResp(200, {"token": "fresh", "name": "box", "status": "approved"})])
    c, _ = make_client(tmp_path, s, token="stale")
    assert c.step() is True
    assert c.token == "fresh" and json.loads(c.state_file.read_text())["token"] == "fresh"
    assert [m for m, _, _ in s.calls] == ["GET", "POST"]


def test_step_401_without_preauth_forgets_token_and_stops(tmp_path):
    c, _ = make_client(tmp_path, FakeSession(get=[FakeResp(401)]), preauth=None, token="stale")
    assert c.step() is False
    assert c.token is None and not c.state_file.exists()


def test_step_unexpected_status_backs_off(tmp_path, caplog):
    s = FakeSession(get=[FakeResp(502, text="<html>bad gateway</html>"), FakeResp(500, {"detail": "boom"})])
    c, sleeps = make_client(tmp_path, s, token="nt")
    assert c.step() is True and c.step() is True
    assert len(sleeps) == 2 and all(s >= 1 for s in sleeps)  # it does pause before polling again
    assert "Unexpected poll response 502: <html>bad gateway</html>" in caplog.text
    assert "Unexpected poll response 500: boom" in caplog.text


def test_step_backoff_grows_on_repeated_unexpected_status(tmp_path):
    c, sleeps = make_client(tmp_path, FakeSession(get=[FakeResp(500, {"detail": "down"})] * 4), token="nt")
    for _ in range(4):
        assert c.step() is True
    assert sleeps == [1, 2, 4, 8]


def test_step_survives_gateway_unreachable_while_registering(tmp_path):
    c, _ = make_client(tmp_path, FakeSession(post=[requests.ConnectionError("gateway down")]))
    assert isinstance(c.step(), bool)


# ---- handle (result reporting) -----------------------------------------------------------------------------------

@pytest.fixture
def fixed_result(monkeypatch):
    seen = []

    def fake_run_task(task, runners, workdir, timeout, limit):
        seen.append((task, runners, workdir, timeout, limit))
        return True, "done", 0

    monkeypatch.setattr(node_agent, "run_task", fake_run_task)
    return seen


def test_handle_reports_result_with_node_settings(tmp_path, fixed_result):
    s = FakeSession(post=[FakeResp(200, {})])
    c, sleeps = make_client(tmp_path, s, token="nt", workdir="/w", timeout=5, limit=10)
    c.handle({"id": "t9", "runner": "echo", "prompt": "x"})
    assert fixed_result[0][2:] == ("/w", 5, 10)
    _, url, kw = s.calls[0]
    assert url == "https://gw.example/v1/node/tasks/t9/result"
    assert kw["json"] == {"ok": True, "output": "done", "exit_code": 0}
    assert kw["headers"] == {"Authorization": "Bearer nt"} and sleeps == []


def test_handle_retries_server_errors_and_network_failures(tmp_path, fixed_result):
    s = FakeSession(post=[FakeResp(503), requests.ConnectionError("x"), FakeResp(200, {})])
    c, sleeps = make_client(tmp_path, s, token="nt")
    c.handle({"id": "t1"})
    assert len(s.calls) == 3 and sleeps == [1, 2]


def test_handle_gives_up_after_five_attempts(tmp_path, fixed_result, caplog):
    s = FakeSession(post=[FakeResp(500)] * 5)
    c, sleeps = make_client(tmp_path, s, token="nt")
    c.handle({"id": "t1"})
    assert len(s.calls) == 5 and sleeps == [1, 2, 4, 8, 16]
    assert "Gave up reporting result for t1" in caplog.text


def test_handle_does_not_retry_client_errors(tmp_path, fixed_result, caplog):
    s = FakeSession(post=[FakeResp(409, {"detail": "task already finished"})])
    c, sleeps = make_client(tmp_path, s, token="nt")
    c.handle({"id": "t1"})
    assert len(s.calls) == 1 and sleeps == []
    assert "Result for t1 rejected (409): task already finished" in caplog.text


def test_run_forever_loops_until_step_says_stop(tmp_path, monkeypatch):
    c, _ = make_client(tmp_path, FakeSession(), token="nt")
    results = iter([True, True, False])
    monkeypatch.setattr(c, "step", lambda: next(results))
    assert c.run_forever() == 1
    assert next(results, "exhausted") == "exhausted"


# ---- small helpers -----------------------------------------------------------------------------------------------

def test_detail_extraction():
    assert _detail(FakeResp(400, {"detail": "nope"})) == "nope"
    assert _detail(FakeResp(400, {"other": 1})) == "None"
    assert _detail(FakeResp(400, ["a list"], text="raw")) == "raw"
    assert _detail(FakeResp(400, text="x" * 500)) == "x" * 200
    assert _detail(object()) == ""


@pytest.mark.parametrize("url,ok", [
    ("https://gw.example", True),
    ("https://gw.example:8443/base", True),
    ("http://localhost:8080", True),
    ("http://127.0.0.1", True),
    ("http://gw.example", False),
    ("http://localhost.evil.com", False),
    ("https://", False),
    ("ftp://gw.example", False),
    ("gw.example", False),
    ("", False),
])
def test_check_url(url, ok):
    assert _check_url(url) is ok


# ---- CLI main() --------------------------------------------------------------------------------------------------

@pytest.fixture
def cli_env(monkeypatch, tmp_path):
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.setenv("NODE_GATEWAY_URL", "https://gw.example")
    monkeypatch.setenv("NODE_RUNNERS", "claude")
    monkeypatch.setenv("NODE_STATE_FILE", str(tmp_path / "state" / "n.json"))
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("NODE_WORKDIR", str(work))
    return tmp_path


class RecordingClient:
    instances: ClassVar[list] = []
    step_result = True

    def __init__(self, gateway, name, runners, state, **kw):
        self.args = {"gateway": gateway, "name": name, "runners": runners, "state": state, **kw}
        RecordingClient.instances.append(self)

    def step(self):
        return RecordingClient.step_result

    def run_forever(self):
        raise KeyboardInterrupt


@pytest.fixture
def recorder(monkeypatch):
    RecordingClient.instances = []
    RecordingClient.step_result = True
    monkeypatch.setattr(node_agent, "NodeClient", RecordingClient)
    return RecordingClient


@pytest.mark.parametrize("url", [None, "http://gw.example", "not a url"])
def test_main_rejects_missing_or_insecure_gateway(cli_env, monkeypatch, recorder, caplog, url):
    if url is None:
        monkeypatch.delenv("NODE_GATEWAY_URL")
    else:
        monkeypatch.setenv("NODE_GATEWAY_URL", url)
    assert node_agent.main([]) == 2 and recorder.instances == []
    assert "NODE_GATEWAY_URL must be https://" in caplog.text


def test_main_rejects_bad_runner_config(cli_env, monkeypatch, recorder, caplog):
    monkeypatch.setenv("NODE_RUNNERS", "nope")
    assert node_agent.main([]) == 2 and "Unknown runner 'nope'" in caplog.text
    monkeypatch.delenv("NODE_RUNNERS")
    assert node_agent.main([]) == 2 and "NODE_RUNNERS is empty" in caplog.text
    assert recorder.instances == []


def test_main_builds_client_from_env(cli_env, monkeypatch, recorder):
    monkeypatch.setenv("NODE_NAME", "Build-Box")
    monkeypatch.setenv("NODE_PREAUTH_KEY", "join")
    monkeypatch.setenv("NODE_TASK_TIMEOUT", "12.5")
    monkeypatch.setenv("NODE_OUTPUT_LIMIT", "300")
    assert node_agent.main(["--once"]) == 0
    a = recorder.instances[0].args
    assert a["gateway"] == "https://gw.example" and a["name"] == "build-box"
    assert a["runners"] == {"claude": ["claude", "-p", "{prompt}"]}
    assert a["state"] == cli_env / "state" / "n.json" and a["preauth"] == "join"
    assert a["workdir"] == str(cli_env / "work") and a["timeout"] == 12.5 and a["limit"] == 300


@pytest.mark.parametrize("var,value", [
    ("NODE_TASK_TIMEOUT", "fifteen"), ("NODE_OUTPUT_LIMIT", "1e3"), ("NODE_TASK_TIMEOUT", "0"),
    ("NODE_OUTPUT_LIMIT", "-5"),
])
def test_main_rejects_bad_numeric_config_instead_of_crashing(cli_env, monkeypatch, recorder, caplog, var, value):
    monkeypatch.setenv(var, value)
    assert node_agent.main(["--once"]) == 2 and recorder.instances == []
    assert "NODE_TASK_TIMEOUT" in caplog.text


def test_main_expands_tilde_in_state_file(cli_env, monkeypatch, recorder):
    monkeypatch.setenv("HOME", str(cli_env / "home"))
    monkeypatch.setenv("NODE_STATE_FILE", "~/node/state.json")
    assert node_agent.main(["--once"]) == 0
    assert recorder.instances[0].args["state"] == cli_env / "home" / "node" / "state.json"


def test_main_defaults_name_and_state_file(cli_env, monkeypatch, recorder):
    monkeypatch.delenv("NODE_STATE_FILE")
    monkeypatch.setenv("HOME", str(cli_env / "home"))
    monkeypatch.setattr(node_agent.socket, "gethostname", lambda: "MyLaptop.corp.example")
    assert node_agent.main(["--once"]) == 0
    a = recorder.instances[0].args
    assert a["name"] == "mylaptop"
    assert a["state"] == cli_env / "home" / ".config" / "esyncbridge-node" / "mylaptop.json"
    assert a["timeout"] == 900.0 and a["limit"] == 20000 and a["preauth"] is None


def test_main_once_exit_code_follows_step(cli_env, recorder):
    recorder.step_result = False
    assert node_agent.main(["--once"]) == 1


def test_main_run_forever_ctrl_c_exits_cleanly(cli_env, recorder):
    assert node_agent.main([]) == 0


def test_main_warns_when_state_file_is_inside_workdir(cli_env, monkeypatch, recorder, caplog):
    caplog.set_level(logging.WARNING, logger="esyncbridge_agents.node")
    monkeypatch.setenv("NODE_STATE_FILE", str(cli_env / "work" / ".node.json"))
    node_agent.main(["--once"])
    assert "NODE_STATE_FILE is inside the runners' working directory" in caplog.text
    caplog.clear()
    monkeypatch.setenv("NODE_STATE_FILE", str(cli_env / "elsewhere.json"))
    node_agent.main(["--once"])
    assert "inside the runners' working directory" not in caplog.text


def test_main_end_to_end_once_with_real_client(cli_env, monkeypatch):
    """--once through the real NodeClient: unregistered, no pre-auth key -> cannot register -> exit 1, no HTTP."""
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: pytest.fail("no HTTP expected"))
    assert node_agent.main(["--once"]) == 1


@pytest.mark.filterwarnings("ignore::RuntimeWarning")  # runpy: module already imported
def test_module_entry_point_exits_with_main_status(monkeypatch):
    monkeypatch.delenv("NODE_GATEWAY_URL", raising=False)
    monkeypatch.setattr(sys, "argv", ["esyncbridge-node"])
    with pytest.raises(SystemExit) as e:
        runpy.run_module("esyncbridge_agents.node_agent", run_name="__main__")
    assert e.value.code == 2
