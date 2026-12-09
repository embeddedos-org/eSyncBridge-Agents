"""Durable chat follow-ups for node tasks: results survive restarts and are posted exactly once across instances."""
import json
import threading
import time

import pytest
from conftest import make_msg

from esyncbridge_agents import nodes
from syncbridge.agents import AgentBridge
from syncbridge.engine import SyncEngine
from syncbridge.models import Platform

PREAUTH = "join-key"
S = Platform.SLACK


def wait_until(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


@pytest.fixture
def node_env(monkeypatch):
    monkeypatch.setenv("NODES_ENABLED", "true")
    monkeypatch.setenv("NODE_AUTO_APPROVE", "true")
    monkeypatch.setenv("NODE_AUTH_KEYS", PREAUTH)
    monkeypatch.setenv("NODE_ACL", json.dumps({"box": ["slack:user:U1"]}))


def make_engine(store, fakes):
    bridge = AgentBridge(lambda *a: "agent", {"slack:C1"})
    bridge.allow_nodes = True
    return SyncEngine(store, fakes, bridge, sleep=lambda s: None)


def open_registry(path, created):
    reg = nodes.NodeRegistry(path)
    created.append(reg)
    return reg


@pytest.fixture
def registries():
    created = []
    yield created
    for reg in created:
        reg.close()
    nodes.set_registry(None)


def results_posted(fakes, text):
    return [out for _, out in fakes[S].sent if text in out.text]


def test_result_is_posted_after_a_gateway_restart(node_env, tmp_path, store, fakes, registries):
    path = str(tmp_path / "nodes.db")
    first = open_registry(path, registries)
    first.register(PREAUTH, "box", ["claude"])
    nodes.set_registry(first)
    make_engine(store, fakes).handle(make_msg(text="!node box run the tests", mid="7"))
    assert "Queued on box" in fakes[S].sent[-1][1].text and "post the result here" in fakes[S].sent[-1][1].text
    task = first.next_task("box")

    # The gateway restarts: the old process (and every in-memory callback) is gone.
    nodes.set_followup_handler(None)
    first.close()
    second = open_registry(path, registries)
    nodes.set_registry(second)
    make_engine(store, fakes).register_followups()  # what syncbridge.app.create_app does at startup

    second.complete("box", task["id"], True, "42 passed", 0)
    assert wait_until(lambda: results_posted(fakes, "42 passed"))
    channel, out = next((c, o) for c, o in fakes[S].sent if "42 passed" in o.text)
    assert channel == "C1" and out.thread_id == "7"  # back in the asking thread


def test_two_instances_post_a_result_exactly_once(node_env, tmp_path, store, fakes, registries):
    path = str(tmp_path / "nodes.db")
    a, b = open_registry(path, registries), open_registry(path, registries)
    a.register(PREAUTH, "box", ["claude"])
    posted = []
    nodes.set_followup_handler(lambda task, reply_to: posted.append((task["id"], reply_to["channel_id"])))
    task = a.submit("box", None, "build", "slack:user:U1", reply_to={"group_id": "g", "platform": "slack",
                                                                     "channel_id": "C1", "thread_id": None})
    assert a.next_task("box")["id"] == task["id"]
    nodes.set_followup_handler(None)  # completion lands while no handler is registered anywhere
    b.complete("box", task["id"], True, "ok", 0)
    nodes.set_followup_handler(lambda task, reply_to: posted.append((task["id"], reply_to["channel_id"])))

    barrier = threading.Barrier(8)
    claims = []

    def sweep(reg):
        barrier.wait()
        claims.append(reg.deliver_followups())

    threads = [threading.Thread(target=sweep, args=(reg,)) for reg in (a, b) * 4]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(claims) == 1
    assert wait_until(lambda: posted == [(task["id"], "C1")])
    assert a.deliver_followups() == 0 and b.expire() == 0 and posted == [(task["id"], "C1")]


def test_follow_up_waits_for_an_instance_with_a_handler(node_env, tmp_path, registries):
    reg = open_registry(str(tmp_path / "nodes.db"), registries)
    reg.register(PREAUTH, "box", ["claude"])
    task = reg.submit("box", None, "x", "slack:user:U1", reply_to={"group_id": "g", "platform": "slack",
                                                                  "channel_id": "C1"})
    reg.next_task("box")
    reg.complete("box", task["id"], False, "boom", 1)
    assert reg.deliver_followups() == 0  # no handler in this process: left for one that has it
    posted = []
    nodes.set_followup_handler(lambda t, r: posted.append(t["status"]))
    reg.expire()  # the gateway's periodic sweep picks it up
    assert wait_until(lambda: posted == ["failed"])


def test_expired_tasks_also_report_back(node_env, tmp_path, registries, monkeypatch):
    clock = [1000.0]
    reg = nodes.NodeRegistry(str(tmp_path / "nodes.db"), now=lambda: clock[0])
    registries.append(reg)
    reg.register(PREAUTH, "box", ["claude"])
    posted = []
    nodes.set_followup_handler(lambda t, r: posted.append((t["status"], r["thread_id"])))
    reg.submit("box", None, "x", "slack:user:U1", reply_to={"group_id": "g", "platform": "slack",
                                                           "channel_id": "C1", "thread_id": "t1"})
    clock[0] += 10_000  # nobody picked it up
    assert reg.expire() == 1
    assert wait_until(lambda: posted == [("expired", "t1")])


def test_routing_columns_never_leave_the_registry(node_env, registries):
    reg = nodes.NodeRegistry()
    registries.append(reg)
    reg.register(PREAUTH, "box", ["claude"])
    task = reg.submit("box", None, "x", "slack:user:U1", reply_to={"group_id": "g", "platform": "slack",
                                                                  "channel_id": "C-secret"})
    for shown in (task, reg.get_task(task["id"]), reg.next_task("box")):
        assert "reply_to" not in shown and "followup" not in shown and "C-secret" not in json.dumps(shown)


def test_unreadable_reply_to_is_dropped_not_crashing(node_env, registries, caplog):
    reg = nodes.NodeRegistry()
    registries.append(reg)
    reg.register(PREAUTH, "box", ["claude"])
    task = reg.submit("box", None, "x", "slack:user:U1", reply_to={"group_id": "g"})
    reg._db.execute("UPDATE tasks SET reply_to='not json' WHERE id=?", (task["id"],))
    reg.next_task("box")
    nodes.set_followup_handler(lambda t, r: pytest.fail("must not be called"))
    reg.complete("box", task["id"], True, "ok", 0)
    assert "unreadable reply_to" in caplog.text
    assert reg.deliver_followups() == 0  # claimed once, never retried in a loop


def test_handler_errors_are_logged(node_env, registries, caplog):
    reg = nodes.NodeRegistry()
    registries.append(reg)
    reg.register(PREAUTH, "box", ["claude"])

    def broken(task, reply_to):
        raise RuntimeError("chat is down")

    nodes.set_followup_handler(broken)
    task = reg.submit("box", None, "x", "slack:user:U1", reply_to={"group_id": "g", "platform": "slack",
                                                                  "channel_id": "C1"})
    reg.next_task("box")
    reg.complete("box", task["id"], True, "ok", 0)
    assert wait_until(lambda: "Posting the chat follow-up" in caplog.text)


def test_without_nodes_enabled_the_engine_registers_nothing(store, fakes):
    make_engine(store, fakes).register_followups()
    assert nodes.followup_handler() is None


def test_in_process_callback_is_still_used_without_a_handler(node_env, registries, store, fakes):
    """Embedders that never register a handler keep the old in-memory behaviour."""
    reg = nodes.NodeRegistry()
    registries.append(reg)
    nodes.set_registry(reg)
    reg.register(PREAUTH, "box", ["claude"])
    bridge = AgentBridge(lambda *a: "agent", {"slack:C1"})
    bridge.allow_nodes = True
    got = []
    reply = bridge.answer(make_msg(text="!node box hi"), "Ada", later=got.append, reply_to=None)
    assert "post the result here" in reply
    task = reg.next_task("box")
    reg.complete("box", task["id"], True, "done!", 0)
    assert wait_until(lambda: got and "done!" in got[0])


# ---- review regressions: at-least-once delivery ----------------------------------------------------------------

def _finished_task(reg, reply_to=None):
    task = reg.submit("box", None, "x", "slack:user:U1",
                      reply_to=reply_to or {"group_id": "g", "platform": "slack", "channel_id": "C1"})
    reg.next_task("box")
    return task


def _state(reg, task_id):
    return reg._db.query_one("SELECT followup, followup_attempts FROM tasks WHERE id=?", (task_id,))


def test_a_failed_post_is_retried_until_it_succeeds(node_env, registries):
    reg = nodes.NodeRegistry()
    registries.append(reg)
    reg.register(PREAUTH, "box", ["claude"])
    calls = []

    def flaky(task, reply_to):
        calls.append(task["id"])
        if len(calls) == 1:
            raise RuntimeError("chat API 500")

    nodes.set_followup_handler(flaky)
    task = _finished_task(reg)
    reg.complete("box", task["id"], True, "ok", 0)
    assert wait_until(lambda: _state(reg, task["id"])["followup"] == "pending")  # released, not lost
    reg.expire()  # the next sweep tries again
    assert wait_until(lambda: _state(reg, task["id"])["followup"] == "sent")
    assert calls == [task["id"], task["id"]] and _state(reg, task["id"])["followup_attempts"] == 2


def test_gives_up_after_max_attempts(node_env, registries):
    reg = nodes.NodeRegistry()
    registries.append(reg)
    reg.register(PREAUTH, "box", ["claude"])

    def broken(task, reply_to):
        raise RuntimeError("channel archived")

    nodes.set_followup_handler(broken)
    task = _finished_task(reg)
    reg.complete("box", task["id"], True, "ok", 0)
    for _ in range(nodes.FOLLOWUP_MAX_ATTEMPTS + 2):
        wait_until(lambda: _state(reg, task["id"])["followup"] != "sending")
        reg.deliver_followups()
    assert wait_until(lambda: _state(reg, task["id"])["followup"] == "failed")
    assert _state(reg, task["id"])["followup_attempts"] == nodes.FOLLOWUP_MAX_ATTEMPTS


def test_a_lease_left_by_a_crashed_instance_is_taken_over(node_env, tmp_path, registries, monkeypatch):
    clock = [1000.0]
    path = str(tmp_path / "nodes.db")
    a = nodes.NodeRegistry(path, now=lambda: clock[0])
    b = nodes.NodeRegistry(path, now=lambda: clock[0])
    registries.extend([a, b])
    a.register(PREAUTH, "box", ["claude"])
    task = _finished_task(a)
    a.complete("box", task["id"], True, "ok", 0)  # no handler yet: stays pending
    a._db.execute("UPDATE tasks SET followup='sending', followup_until=? WHERE id=?", (clock[0] + 300, task["id"]))
    posted = []
    nodes.set_followup_handler(lambda t, r: posted.append(t["id"]))
    assert b.deliver_followups() == 0  # a still holds the lease ("a" crashed while posting)
    clock[0] += 301
    assert b.deliver_followups() == 1  # lease expired: b posts it
    assert wait_until(lambda: posted == [task["id"]] and _state(b, task["id"])["followup"] == "sent")


def test_purge_keeps_a_finished_task_until_its_follow_up_is_posted(node_env, tmp_path, registries, monkeypatch):
    monkeypatch.setenv("NODE_TASK_RETENTION_HOURS", "1")
    clock = [1000.0]
    reg = nodes.NodeRegistry(str(tmp_path / "nodes.db"), now=lambda: clock[0])
    registries.append(reg)
    reg.register(PREAUTH, "box", ["claude"])
    task = _finished_task(reg)
    reg.complete("box", task["id"], True, "ok", 0)  # no SyncBridge instance anywhere: nobody can post it
    plain = reg.submit("box", None, "y", "api:key")
    reg.next_task("box")
    reg.complete("box", plain["id"], True, "ok", 0)
    clock[0] += 2 * 3600  # past retention
    reg.expire()
    assert reg.get_task(plain["id"]) is None  # no follow-up: purged as before
    assert reg.get_task(task["id"]) is not None  # follow-up pending: kept
    posted = []
    nodes.set_followup_handler(lambda t, r: posted.append(t["id"]))
    reg.expire()
    assert wait_until(lambda: posted == [task["id"]])
    clock[0] += nodes.FOLLOWUP_GRACE + 3600
    nodes.set_followup_handler(None)
    reg.expire()
    assert reg.get_task(task["id"]) is None  # posted (or past the grace period): purged


def test_custom_agent_with_the_old_answer_signature_still_works(node_env, store, fakes):
    class OldAgent:
        name = "old"
        accepts_followups = True

        def should_answer(self, msg):
            return True

        def answer(self, msg, author, later=None):  # no reply_to parameter
            return "old-style answer"

    eng = SyncEngine(store, fakes, OldAgent(), sleep=lambda s: None)
    eng.handle(make_msg(text="!ask hi", mid="old-1"))
    assert fakes[S].sent[-1][1].text == "old-style answer"
    assert nodes.followup_handler() is None  # nothing durable was promised to an agent that can't use it
