from conftest import make_msg

from syncbridge.engine import SyncEngine
from syncbridge.models import ChannelRef, Platform

S, W, G = Platform.SLACK, Platform.WEBEX, Platform.GOOGLE_CHAT


def engine(store, fakes, **kw):
    return SyncEngine(store, fakes, sleep=lambda _: None, **kw)


def test_routes_to_all_other_endpoints(store, fakes):
    store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "both"), (G, "spaces/A", "both")])
    res = engine(store, fakes).handle(make_msg())
    assert res.status == "routed"
    assert {d.platform for d in res.delivered} == {W, G}
    channel, out = fakes[W].sent[0]
    assert channel == "R1" and out.text == "hello" and out.author == "Ada" and out.source_label == "Slack"
    assert fakes[S].sent == []  # never echoed to source


def test_webhook_retry_is_deduplicated(store, fakes):
    store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "both")])
    e = engine(store, fakes)
    assert e.handle(make_msg()).status == "routed"
    assert e.handle(make_msg()).status == "duplicate"
    assert len(fakes[W].sent) == 1


def test_echo_of_our_own_copy_is_dropped(store, fakes):
    store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "both")])
    e = engine(store, fakes)
    e.handle(make_msg())
    echo = make_msg(platform=W, channel="R1", mid="webex-1")  # the id FakeConnector returned
    assert e.handle(echo).status == "duplicate"
    assert fakes[S].sent == []


def test_thread_replies_map_to_destination_thread(store, fakes):
    store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "both")])
    e = engine(store, fakes)
    e.handle(make_msg(mid="1.0"))
    e.handle(make_msg(mid="2.0", text="reply", thread_id="1.0"))
    assert fakes[W].sent[1][1].thread_id == "webex-1"
    # and a reply in Webex to the copy threads under the Slack original
    e.handle(make_msg(platform=W, channel="R1", mid="w9", text="back", thread_id="webex-1"))
    assert fakes[S].sent[0][1].thread_id == "1.0"


def test_directions_and_disabled_bridges(store, fakes):
    b = store.create_bridge("announce", [(S, "C1", "send"), (W, "R1", "receive")])
    e = engine(store, fakes)
    assert e.handle(make_msg(platform=W, channel="R1", mid="x")).status == "no_route"
    store.set_enabled(b, False)
    assert e.handle(make_msg(mid="y")).status == "no_route"
    store.set_enabled(b, True)
    assert e.handle(make_msg(mid="z")).status == "routed"


def test_retry_then_success_and_permanent_failure(store, fakes):
    store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "both"), (G, "spaces/A", "both")])
    fakes[W].fail_times = 2
    fakes[G].fail_times, fakes[G].retryable = 1, False
    res = engine(store, fakes).handle(make_msg())
    assert res.delivered == [ChannelRef(W, "R1")]
    assert res.failed == [ChannelRef(G, "spaces/A")]
    log = {d["platform"]: d for d in store.deliveries()}
    assert log["webex"]["status"] == "delivered" and log["webex"]["attempts"] == 3
    assert log["google_chat"]["status"] == "failed" and log["google_chat"]["attempts"] == 1


def test_receive_only_connector_is_skipped(store, fakes):
    fakes[Platform.OUTLOOK].can_send = False
    store.create_bridge("mail", [(S, "C1", "both"), (Platform.OUTLOOK, "user1", "both")])
    res = engine(store, fakes).handle(make_msg())
    assert res.failed and store.deliveries()[0]["status"] == "skipped"


def test_no_message_bodies_are_stored(store, fakes):
    store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "both")])
    engine(store, fakes).handle(make_msg(text="TOP-SECRET-PAYLOAD"))
    dump = "\n".join(store._db.iterdump())
    assert "TOP-SECRET-PAYLOAD" not in dump


class FakeAgent:
    name = "Agent"

    def should_answer(self, msg):
        return msg.text.startswith("!ask")

    def answer(self, msg, author):
        return "42"


def test_agent_replies_only_in_source_channel(store, fakes):
    store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "both")])
    res = engine(store, fakes, agent=FakeAgent()).handle(make_msg(text="!ask meaning of life"))
    assert res.status == "agent"
    assert fakes[W].sent == []
    channel, out = fakes[S].sent[0]
    assert channel == "C1" and out.text == "42" and out.thread_id == "1.0"
    assert store.audit_log()[0]["action"] == "agent.ask"
