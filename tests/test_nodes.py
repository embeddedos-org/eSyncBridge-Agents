"""Nodes: Tailscale-style join/approve/revoke, outbound long-poll, ACLs, runners, chat control (!node)."""
import json
import sys
import threading
import time

import pytest
from conftest import make_msg

from esyncbridge_agents import nodes
from esyncbridge_agents.node_agent import NodeClient, build_argv, child_env, load_runners, run_task
from syncbridge.agents import AgentBridge
from syncbridge.engine import SyncEngine
from syncbridge.models import Platform

PREAUTH = "join-key-1"
SCOPED = "scoped-box-key"
pytestmark = pytest.mark.filterwarnings("ignore:You should not use the 'timeout' argument")
ECHO = [sys.executable, "-c", "import os,sys; print('ran:' + sys.argv[1], os.environ.get('NODE_PREAUTH_KEY'))",
        "{prompt}"]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def reg(monkeypatch):
    monkeypatch.setenv("NODE_AUTH_KEYS", f"other,{PREAUTH}")
    clock = Clock()
    r = nodes.NodeRegistry(now=clock)
    r.clock = clock
    nodes.set_registry(r)
    yield r
    nodes.set_registry(None)
    r.close()


def wait_until(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


# ---- registry --------------------------------------------------------------------------------------------------

def test_join_needs_preauth_and_approval(reg):
    with pytest.raises(nodes.NodeError) as e:
        reg.register("wrong", "box", ["claude"])
    assert e.value.status == 401
    joined = reg.register(PREAUTH, "Box", ["claude", "codex"], "box.local")
    assert joined["name"] == "box" and joined["status"] == "pending"
    with pytest.raises(nodes.NodeError) as e:
        reg.authenticate(joined["token"])
    assert e.value.status == 409  # waiting for approval
    with pytest.raises(nodes.NodeError) as e:
        reg.register(PREAUTH, "box", ["claude"])
    assert e.value.status == 409  # name taken
    reg.set_status("box", "approved")
    assert reg.authenticate(joined["token"]) == "box"
    assert joined["token"] not in json.dumps(reg.list_nodes())
    assert joined["token"] not in "\n".join(reg._db.iterdump())  # stored hashed only


def test_auto_approve_and_bad_input(reg, monkeypatch):
    monkeypatch.setenv("NODE_AUTO_APPROVE", "true")
    assert reg.register(PREAUTH, "box", ["claude"])["status"] == "approved"
    for name, runners in (("Bad Name!", ["claude"]), ("ok", []), ("ok", ["Bad Runner"]), ("ok", "claude")):
        with pytest.raises(nodes.NodeError) as e:
            reg.register(PREAUTH, name, runners)
        assert e.value.status == 400
    monkeypatch.delenv("NODE_AUTH_KEYS")
    with pytest.raises(nodes.NodeError) as e:
        reg.register(PREAUTH, "other", ["claude"])
    assert e.value.status == 503


def test_task_lifecycle_and_callback(reg, monkeypatch):
    monkeypatch.setenv("NODE_AUTO_APPROVE", "true")
    reg.register(PREAUTH, "box", ["claude", "codex"])
    seen = []
    task = reg.submit("box", None, "  fix the build ", "slack:user:U1", on_done=seen.append)
    assert task["runner"] == "claude" and task["prompt"] == "fix the build" and task["status"] == "queued"
    assert reg.list_nodes()[0]["queued"] == 1
    running = reg.next_task("box")
    assert running["id"] == task["id"] and running["status"] == "running"
    assert reg.next_task("box") is None
    with pytest.raises(nodes.NodeError):
        reg.complete("other-node", task["id"], True, "x", 0)  # only the assigned node may report
    done = reg.complete("box", task["id"], True, "fixed", 0)
    assert done["status"] == "done" and done["output"] == "fixed"
    assert wait_until(lambda: seen) and seen[0]["output"] == "fixed"
    with pytest.raises(nodes.NodeError) as e:
        reg.complete("box", task["id"], True, "again", 0)
    assert e.value.status == 409


def test_submit_validation(reg, monkeypatch):
    monkeypatch.setenv("NODE_AUTO_APPROVE", "true")
    monkeypatch.setenv("NODE_MAX_QUEUED", "1")
    reg.register(PREAUTH, "box", ["claude"])
    for runner, prompt, status in ((None, "--dangerously-skip-permissions", 400), (None, "   ", 400),
                                   ("gemini", "hi", 400)):
        with pytest.raises(nodes.NodeError) as e:
            reg.submit("box", runner, prompt, "t")
        assert e.value.status == status
    with pytest.raises(nodes.NodeError) as e:
        reg.submit("nope", None, "hi", "t")
    assert e.value.status == 404
    reg.submit("box", None, "one", "t")
    with pytest.raises(nodes.NodeError) as e:
        reg.submit("box", None, "two", "t")
    assert e.value.status == 429


def test_expiry_timeout_retention_and_revoke(reg, monkeypatch):
    monkeypatch.setenv("NODE_AUTO_APPROVE", "true")
    tok = reg.register(PREAUTH, "box", ["claude"])["token"]
    seen = []
    queued = reg.submit("box", None, "never picked", "t", on_done=seen.append)
    reg.clock.t += 601
    assert reg.expire() == 1 and reg.get_task(queued["id"])["status"] == "expired"
    assert wait_until(lambda: seen)

    stuck = reg.submit("box", None, "stuck", "t")
    reg.next_task("box")
    reg.clock.t += 3601
    reg.expire()
    assert reg.get_task(stuck["id"])["status"] == "failed"
    reg.clock.t += 24 * 3600 + 1
    reg.expire()
    assert reg.get_task(stuck["id"]) is None and reg.get_task(queued["id"]) is None  # prompts/outputs purged

    pending = reg.submit("box", None, "later", "t")
    reg.set_status("box", "revoked")
    assert reg.get_task(pending["id"])["status"] == "cancelled"
    with pytest.raises(nodes.NodeError) as e:
        reg.authenticate(tok)
    assert e.value.status == 403
    reg.delete("box")
    assert reg.list_nodes() == []


# ---- node-side runner ------------------------------------------------------------------------------------------

def test_runner_config(monkeypatch):
    assert load_runners() == {}
    monkeypatch.setenv("NODE_RUNNERS", "claude,codex")
    assert load_runners()["claude"] == ["claude", "-p", "{prompt}"]
    monkeypatch.setenv("NODE_RUNNERS", "mine")
    monkeypatch.setenv("NODE_RUNNERS_JSON", json.dumps({"mine": ["tool", "{prompt}"]}))
    assert load_runners() == {"mine": ["tool", "{prompt}"]}
    monkeypatch.setenv("NODE_RUNNERS_JSON", json.dumps({"mine": ["tool", "--x={prompt}"]}))
    with pytest.raises(ValueError):
        load_runners()  # placeholder must be a whole argument
    monkeypatch.setenv("NODE_RUNNERS", "nope")
    monkeypatch.delenv("NODE_RUNNERS_JSON")
    with pytest.raises(ValueError):
        load_runners()
    assert build_argv(["a", "{prompt}"], "x; rm -rf /") == ["a", "x; rm -rf /"]


def test_run_task_isolates_prompt_and_credentials(monkeypatch, tmp_path):
    monkeypatch.setenv("NODE_PREAUTH_KEY", "secret-join")
    assert "NODE_PREAUTH_KEY" not in child_env()
    ok, out, code = run_task({"runner": "echo", "prompt": "hi $(whoami); echo pwned"}, {"echo": ECHO}, str(tmp_path))
    assert ok and code == 0 and out == "ran:hi $(whoami); echo pwned None"  # no shell expansion, no key
    assert run_task({"runner": "echo", "prompt": "-rf"}, {"echo": ECHO})[0] is False
    assert run_task({"runner": "other", "prompt": "x"}, {"echo": ECHO})[0] is False
    ok, out, _ = run_task({"runner": "x", "prompt": "x"}, {"x": ["/nonexistent/bin", "{prompt}"]})
    assert not ok and "not installed" in out
    slow = [sys.executable, "-c", "import time; time.sleep(5)", "{prompt}"]
    ok, out, _ = run_task({"runner": "s", "prompt": "x"}, {"s": slow}, timeout=0.2)
    assert not ok and "Timed out" in out
    long = [sys.executable, "-c", "print('y' * 500)", "{prompt}"]
    assert "truncated" in run_task({"runner": "l", "prompt": "x"}, {"l": long}, limit=100)[1]


# ---- end to end over HTTP --------------------------------------------------------------------------------------

@pytest.fixture
def gw(monkeypatch, reg, client):
    monkeypatch.setenv("NODES_ENABLED", "true")
    monkeypatch.setenv("AGENT_SCOPED_KEYS", json.dumps({SCOPED: {"agents": [], "nodes": ["box"]}}))
    from fastapi.testclient import TestClient

    from esyncbridge_agents.gateway.app import create_app

    with TestClient(create_app()) as c:
        yield c


def test_end_to_end_join_approve_run(gw, auth, tmp_path):
    node = NodeClient("http://testserver", "box", {"echo": ECHO}, tmp_path / "state.json", preauth=PREAUTH,
                      session=gw, poll_wait=0, sleep=lambda s: None)
    assert node.step()  # registers, then polls: waiting for approval
    assert json.loads((tmp_path / "state.json").read_text())["token"] == node.token
    assert oct((tmp_path / "state.json").stat().st_mode & 0o777) == "0o600"
    scoped = {"X-API-Key": SCOPED}
    assert gw.post("/v1/nodes/box/approve", headers=scoped).status_code == 403  # admin = full keys only
    assert gw.post("/v1/nodes/box/approve", headers=auth).json()["status"] == "approved"

    listed = gw.get("/v1/nodes", headers=scoped).json()
    assert [n["name"] for n in listed] == ["box"] and listed[0]["online"] is True

    task = gw.post("/v1/nodes/box/tasks", headers=scoped, json={"prompt": "hello"}).json()
    assert task["status"] == "queued" and task["runner"] == "echo"
    assert node.step()  # picks it up, runs it, reports
    done = gw.get(f"/v1/nodes/tasks/{task['id']}", headers=scoped).json()
    assert done["status"] == "done" and done["output"] == "ran:hello None"

    assert gw.post("/v1/nodes/other/tasks", headers=scoped, json={"prompt": "x"}).status_code == 404
    assert gw.get("/v1/node/poll", params={"wait": 0}).status_code == 401
    assert gw.post("/v1/nodes/box/revoke", headers=auth).status_code == 200
    assert node.step() is False  # revoked node stops


def test_submit_and_wait(gw, auth, reg, monkeypatch):
    monkeypatch.setenv("NODE_AUTO_APPROVE", "true")
    tok = gw.post("/v1/node/register", headers={"Authorization": f"Bearer {PREAUTH}"},
                  json={"name": "box", "runners": ["claude"]}).json()["token"]
    node_auth = {"Authorization": f"Bearer {tok}"}
    assert gw.get("/v1/node/poll", params={"wait": 0}, headers=node_auth).status_code == 204

    def finish():
        assert wait_until(lambda: reg.list_nodes()[0]["queued"] == 1)
        t = gw.get("/v1/node/poll", params={"wait": 0}, headers=node_auth).json()
        gw.post(f"/v1/node/tasks/{t['id']}/result", headers=node_auth, json={"ok": False, "output": "err", "exit_code": 3})

    worker = threading.Thread(target=finish)
    worker.start()
    r = gw.post("/v1/nodes/box/tasks", headers=auth, json={"prompt": "go", "wait": 5}).json()
    worker.join()
    assert r["status"] == "failed" and r["exit_code"] == 3


def test_node_routes_absent_when_disabled(client, auth):
    assert client.get("/v1/nodes", headers=auth).status_code == 404


# ---- chat control ----------------------------------------------------------------------------------------------

def test_chat_node_command_queues_and_posts_result(monkeypatch, reg, store, fakes):
    monkeypatch.setenv("NODES_ENABLED", "true")
    monkeypatch.setenv("NODE_AUTO_APPROVE", "true")
    monkeypatch.setenv("NODE_ACL", json.dumps({"box": ["slack:user:U1"], "secret": ["slack:C9"]}))
    reg.register(PREAUTH, "box", ["claude", "codex"])
    reg.register(PREAUTH, "secret", ["claude"])
    bridge = AgentBridge(lambda *a: "agent", {"slack:C1"})
    bridge.allow_nodes = True
    eng = SyncEngine(store, fakes, bridge, sleep=lambda s: None)
    S = Platform.SLACK

    eng.handle(make_msg(text="!node", mid="1"))
    listing = fakes[S].sent[-1][1].text
    assert "box" in listing and "secret" not in listing

    eng.handle(make_msg(text="!node secret do it", mid="2"))
    assert "Unknown node 'secret'" in fakes[S].sent[-1][1].text  # not shared with this user/channel

    eng.handle(make_msg(text="!node box codex run the tests", mid="3"))
    assert "Queued on box (codex)" in fakes[S].sent[-1][1].text
    task = reg.next_task("box")
    assert task["prompt"] == "run the tests" and task["requested_by"] == "slack:user:U1"
    reg.complete("box", task["id"], True, "42 passed", 0)
    assert wait_until(lambda: "42 passed" in fakes[S].sent[-1][1].text)
    channel, out = fakes[S].sent[-1]
    assert channel == "C1" and out.thread_id == "3"

    other = make_msg(text="!node box hi", mid="4")
    other.sender_id = "U2"
    eng.handle(other)
    assert "Unknown node" in fakes[S].sent[-1][1].text


def test_chat_node_command_off_unless_enabled(monkeypatch, reg):
    bridge = AgentBridge(lambda *a: "agent", {"slack:C1"})
    bridge.allow_nodes = True
    assert not bridge.should_answer(make_msg(text="!node box hi"))
    monkeypatch.setenv("NODES_ENABLED", "true")
    assert bridge.should_answer(make_msg(text="!node box hi"))
    bridge.allow_nodes = False  # remote backend: nodes live elsewhere
    assert not bridge.should_answer(make_msg(text="!node box hi"))


# ---- review regressions ----------------------------------------------------------------------------------------

def test_deleted_nodes_open_poll_cannot_take_new_owners_tasks(gw, auth, reg, monkeypatch):
    monkeypatch.setenv("NODE_AUTO_APPROVE", "true")
    join = {"Authorization": f"Bearer {PREAUTH}"}
    old = gw.post("/v1/node/register", headers=join, json={"name": "box", "runners": ["claude"]}).json()["token"]
    got = {}

    def old_poll():
        got["r"] = gw.get("/v1/node/poll", params={"wait": 4}, headers={"Authorization": f"Bearer {old}"})

    t = threading.Thread(target=old_poll)
    t.start()
    time.sleep(0.3)
    gw.delete("/v1/nodes/box", headers=auth)
    gw.post("/v1/node/register", headers=join, json={"name": "box", "runners": ["claude"]})
    gw.post("/v1/nodes/box/tasks", headers=auth, json={"prompt": "secret for the new box"})
    t.join()
    assert got["r"].status_code == 401 and "secret" not in got["r"].text


def test_non_finite_wait_is_bounded(gw, auth, reg, monkeypatch):
    monkeypatch.setenv("NODE_AUTO_APPROVE", "true")
    tok = reg.register(PREAUTH, "box", ["claude"])["token"]
    start = time.monotonic()
    assert gw.get("/v1/node/poll", params={"wait": "nan"}, headers={"Authorization": f"Bearer {tok}"}).status_code == 204
    task = reg.submit("box", None, "x", "t")
    assert gw.get(f"/v1/nodes/tasks/{task['id']}", params={"wait": "nan"}, headers=auth).status_code == 200
    r = gw.post("/v1/nodes/box/tasks", headers={**auth, "content-type": "application/json"},
                content='{"prompt": "y", "wait": NaN}')
    assert r.status_code in (200, 422)
    assert time.monotonic() - start < 5


def test_scope_lists_must_be_lists(monkeypatch):
    from esyncbridge_agents.gateway import auth
    monkeypatch.setenv("AGENT_SCOPED_KEYS", json.dumps({"sk": {"nodes": "build-box", "agents": "hr"}}))
    p = auth.principal_for("sk")
    assert p is not None and not p.may_use_node("b") and not p.may_use_agent("h") and not p.may_use_node("build-box")


def test_huge_exit_code_is_rejected_cleanly(gw, reg, monkeypatch):
    monkeypatch.setenv("NODE_AUTO_APPROVE", "true")
    tok = reg.register(PREAUTH, "box", ["claude"])["token"]
    task = reg.submit("box", None, "x", "t")
    h = {"Authorization": f"Bearer {tok}"}
    gw.get("/v1/node/poll", params={"wait": 0}, headers=h)
    r = gw.post(f"/v1/node/tasks/{task['id']}/result", headers=h, json={"ok": True, "output": "", "exit_code": 2**70})
    assert r.status_code == 422



def test_timeout_kills_the_whole_process_group(tmp_path):
    marker = tmp_path / "grandchild-survived"
    grandchild = tmp_path / "grandchild.py"
    grandchild.write_text(f"import time\ntime.sleep(1.5)\nopen({str(marker)!r}, 'w').write('x')\n")
    parent = tmp_path / "parent.py"
    parent.write_text(f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, {str(grandchild)!r}])\n"
                      "time.sleep(10)\n")
    ok, out, _ = run_task({"runner": "s", "prompt": "x"}, {"s": [sys.executable, str(parent), "{prompt}"]},
                          timeout=0.5)
    assert not ok and "Timed out" in out
    time.sleep(2)
    assert not marker.exists()


def test_cmd_runners_refused_and_state_file_tightened(monkeypatch, tmp_path):
    monkeypatch.setenv("NODE_RUNNERS", "win")
    monkeypatch.setenv("NODE_RUNNERS_JSON", json.dumps({"win": ["C:/tools/agent.CMD", "{prompt}"]}))
    with pytest.raises(ValueError):
        load_runners()
    state = tmp_path / "state.json"
    state.write_text("{}")
    state.chmod(0o644)
    NodeClient("http://x", "box", {}, state)._save_token("t")
    assert oct(state.stat().st_mode & 0o777) == "0o600"
