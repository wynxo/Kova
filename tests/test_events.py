"""Bounded event fan-out and replay for the server's background tasks."""

import asyncio

import pytest

from kova.events import EventBus
from tests.fake_model import FakeModel, text, tool


def test_publish_fans_out_to_every_subscriber():
    bus = EventBus()
    first = bus.subscribe()
    second = bus.subscribe()
    event = {"type": "run", "id": 7}

    event_id = bus.publish(event)

    frame_a = first.queue.get_nowait()
    frame_b = second.queue.get_nowait()
    assert frame_a.event == event and frame_b.event == event
    assert frame_a.event_id == event_id == frame_b.event_id

def test_subscriptions_and_events_keep_the_legacy_queue_and_dict_interfaces():
    bus = EventBus()
    subscription = bus.subscribe()
    event = {"type": "reminder", "id": 7}
    bus.publish(event)

    assert subscription.qsize() == 1
    assert subscription.get_nowait() == event
    assert subscription.empty()



def test_replay_resumes_strictly_after_last_delivered_event():
    bus = EventBus()
    first_id = bus.publish({"type": "reminder", "text": "first"})
    second_id = bus.publish({"type": "reminder", "text": "second"})
    third_id = bus.publish({"type": "conversation_state", "state": "done"})

    subscription = bus.subscribe(first_id)

    assert subscription.replay_gap is None
    assert subscription.initial_event_id == first_id
    assert [frame.event_id for frame in subscription.replay] == [second_id, third_id]
    assert [frame.event for frame in subscription.replay] == [
        {"type": "reminder", "text": "second"},
        {"type": "conversation_state", "state": "done"},
    ]


def test_new_subscriber_starts_at_current_cursor_without_old_notifications():
    bus = EventBus()
    old_id = bus.publish({"type": "reminder", "text": "already passed"})

    subscription = bus.subscribe()

    assert subscription.initial_event_id == old_id
    assert subscription.replay == ()
    assert subscription.replay_gap is None


def test_expired_replay_window_is_reported_as_a_gap():
    bus = EventBus(max_queue_size=4, replay_size=2)
    cursor = bus.publish({"number": 1})
    bus.publish({"number": 2})
    bus.publish({"number": 3})
    bus.publish({"number": 4})

    subscription = bus.subscribe(cursor)

    assert subscription.replay == ()
    assert subscription.replay_gap == "replay-window-expired"
    assert subscription.initial_event_id.endswith(":4")


def test_cursor_from_a_previous_server_instance_requests_resync():
    previous = EventBus()
    old_cursor = previous.publish({"type": "reminder", "text": "old process"})
    current = EventBus()

    subscription = current.subscribe(old_cursor)

    assert subscription.replay == ()
    assert subscription.replay_gap == "server-restarted"
    assert subscription.initial_event_id.endswith(":0")


@pytest.mark.parametrize("cursor", ["not-an-id", "instance:not-a-number", ""])
def test_invalid_cursor_is_not_used_for_replay(cursor):
    bus = EventBus()
    subscription = bus.subscribe(cursor or None)
    if cursor:
        assert subscription.replay_gap == "invalid-cursor"
    else:
        assert subscription.replay_gap is None


def test_future_cursor_is_rejected():
    bus = EventBus()
    cursor = bus._instance + ":9"

    subscription = bus.subscribe(cursor)

    assert subscription.replay_gap == "invalid-cursor"
    assert subscription.replay == ()


def test_overflow_closes_slow_subscriber_so_it_can_replay_missed_events():
    bus = EventBus(max_queue_size=2, replay_size=8)
    original = bus.subscribe()
    expected = [
        bus.publish({"number": 1}),
        bus.publish({"number": 2}),
        bus.publish({"number": 3}),
    ]

    assert original.queue.maxsize == 2
    assert original.queue.qsize() == 1
    assert original.queue.get_nowait() is None

    resumed = bus.subscribe(original.initial_event_id)

    assert resumed.replay_gap is None
    assert [frame.event_id for frame in resumed.replay] == expected


def test_overflow_after_replay_preserves_order_for_the_next_reconnect():
    bus = EventBus(max_queue_size=2, replay_size=8)
    first_id = bus.publish({"number": 1})
    second_id = bus.publish({"number": 2})
    first = bus.subscribe(first_id)
    assert [frame.event["number"] for frame in first.replay] == [2]
    bus.publish({"number": 3})
    bus.publish({"number": 4})
    bus.publish({"number": 5})

    assert first.queue.get_nowait() is None
    resumed = bus.subscribe(second_id)

    assert resumed.replay_gap is None
    assert [frame.event["number"] for frame in resumed.replay] == [3, 4, 5]


def test_event_bus_rejects_invalid_queue_and_replay_sizes():
    with pytest.raises(ValueError, match="queue size"):
        EventBus(max_queue_size=0)
    with pytest.raises(ValueError, match="replay_size"):
        EventBus(replay_size=0)


def test_unsubscribe_stops_delivery_for_legacy_and_explicit_queue_handles():
    bus = EventBus()
    legacy_handle = bus.subscribe()
    queue_handle = bus.subscribe()
    bus.unsubscribe(legacy_handle)
    bus.unsubscribe(queue_handle.queue)
    bus.unsubscribe(asyncio.Queue())
    bus.publish({"a": 1})
    assert legacy_handle.queue.empty()
    assert queue_handle.queue.empty()


def test_shutdown_sentinel_closes_subscribers_without_entering_replay_history():
    bus = EventBus(max_queue_size=2, replay_size=4)
    subscription = bus.subscribe()
    event_id = bus.publish({"type": "reminder", "text": "last event"})

    result = bus.publish(None)

    assert result is None
    assert subscription.queue.qsize() == 1
    assert subscription.queue.get_nowait() is None
    resumed = bus.subscribe(event_id)
    assert resumed.replay == ()
    assert resumed.replay_gap is None
    assert resumed.initial_event_id == event_id


def test_shutdown_sentinel_supersedes_a_full_subscriber_queue():
    bus = EventBus(max_queue_size=1, replay_size=4)
    subscription = bus.subscribe()
    event_id = bus.publish({"type": "reminder", "text": "queued"})
    assert subscription.queue.full()

    bus.publish(None)

    assert subscription.queue.qsize() == 1
    assert subscription.queue.get_nowait() is None
    assert bus._sequence == 1
    assert bus.subscribe(event_id).replay == ()


def test_publish_with_no_subscribers_is_a_noop_for_delivery():
    bus = EventBus()
    event_id = bus.publish({"a": 1})
    assert event_id.endswith(":1")


async def test_publish_delivers_to_a_running_consumer():
    bus = EventBus()
    subscription = bus.subscribe()

    async def consumer():
        return await subscription.queue.get()

    task = asyncio.create_task(consumer())
    bus.publish({"k": "v"})
    frame = await task
    assert frame.event == {"k": "v"}


def test_duplicate_subscribe_delivers_to_both():
    bus = EventBus()
    first = bus.subscribe()
    second = bus.subscribe()
    bus.publish({"n": 1})
    assert first.queue.get_nowait().event == {"n": 1}
    assert second.queue.get_nowait().event == {"n": 1}


def test_conversation_lifecycle_is_scoped_and_broadcast():
    from kova.events import ConversationStates

    bus = EventBus()
    subscription = bus.subscribe()
    states = ConversationStates(bus)
    for event, expected in [('turn_start', 'working'), ('approval', 'blocked-on-approval'),
                            ('approval_resolved', 'working'), ('turn_end', 'done')]:
        states.transition('chat-a', event)
        assert states.get('chat-a') == expected
        frame = subscription.queue.get_nowait()
        assert frame.event == {'type': 'conversation_state', 'chat_id': 'chat-a', 'state': expected}
    assert states.get('chat-b') == 'done'


# ------------------------------------------------------- bot authors (task 1.4)
def _agent(tmp_path, fake):
    from datetime import datetime

    from kova.agent import Agent
    from kova.config import load_config
    from kova.memory import Memory
    from kova.store import Store
    from kova.tools import ToolContext, build_tools

    cfg = load_config(tmp_path)
    cfg.files_path = tmp_path / "Kova Files"
    cfg.files_path.mkdir()
    store = Store(tmp_path / "db.sqlite")
    memory = Memory(cfg.memory_path)
    tools = build_tools(ToolContext(cfg, store, memory, lambda: datetime.now().astimezone()))
    agent = Agent(cfg, store, memory, tools, transport=fake.transport)
    return cfg, store, agent, store.create_chat()["id"]


def _bot():
    from kova.bots import BotDefinition, BotModel, BotPermissions

    return BotDefinition(id="researcher", name="Researcher", handle="researcher",
                         persona="You research.",
                         model=BotModel(name=""),
                         permissions=BotPermissions(tools=("memory_*",)))


async def test_a_bot_turn_tags_every_event_and_every_row_with_its_author(tmp_path):
    from kova.actors import Actor

    fake = FakeModel([tool("memory_search", {"query": "x"}), text("Found it.")])
    cfg, store, agent, chat_id = _agent(tmp_path, fake)
    actor = Actor.for_chat(store.get_chat(chat_id), _bot(), files_path=cfg.files_path)
    events = [event async for event in agent.run_turn(chat_id, "hello", actor=actor)]
    assert events and all(event.get("author") == "researcher" for event in events)
    turn_ids = {event.get("bot_turn_id") for event in events}
    assert len(turn_ids) == 1 and None not in turn_ids
    assert {event["type"] for event in events} >= {"text", "tool_call", "tool_result", "done"}
    # A retry or a second answer gets its own bot_turn_id.
    turn_id = turn_ids.pop()
    saved = store.get_messages(chat_id, include_message_meta=True)
    assert saved[0].get("author") is None, "the user's row is never the bot's"
    for row in saved[1:]:
        assert row["author"] == "researcher" and row["author_name"] == "Researcher"
        assert row["bot_turn_id"] == turn_id
    assert {row["role"] for row in saved[1:]} == {"assistant", "tool"}


async def test_a_default_turn_carries_no_author_at_all(tmp_path):
    fake = FakeModel([text("Hi")])
    cfg, store, agent, chat_id = _agent(tmp_path, fake)
    events = [event async for event in agent.run_turn(chat_id, "hello")]
    assert events and all("author" not in event and "bot_turn_id" not in event for event in events)
    assert store.get_messages(chat_id, include_message_meta=True)[-1].get("author") is None


async def test_a_hand_off_hop_is_stored_with_the_bot_rows(tmp_path):
    from kova.actors import Actor

    fake = FakeModel([text("Done.")])
    cfg, store, agent, chat_id = _agent(tmp_path, fake)
    actor = Actor.for_chat(store.get_chat(chat_id), _bot(), files_path=cfg.files_path)
    [event async for event in agent.run_turn(chat_id, "hello", actor=actor, hop=2)]
    reply = store.get_messages(chat_id, include_message_meta=True)[-1]
    assert reply["hop"] == 2
