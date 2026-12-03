"""
Tests for components.events.event_bus.EventBus (C1 coverage sprint).

Uses asyncio to test publish/subscribe, filtering, and lifecycle.
"""
from __future__ import annotations

import asyncio
import sys
import os

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from components.events.event_bus import Event, EventBus, EventPriority, EventSubscription


# ---------------------------------------------------------------------------
# Fixture — fresh EventBus per test (reset singleton)
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def reset_event_bus():
    """Reset the EventBus singleton before each test."""
    EventBus._instance = None
    yield
    EventBus._instance = None


def _make_bus() -> EventBus:
    EventBus._instance = None
    return EventBus()


# ---------------------------------------------------------------------------
# Tests: Event dataclass
# ---------------------------------------------------------------------------

class TestEvent:
    def test_event_fields(self):
        e = Event(event_type="test.event", payload={"key": "value"}, source="test_source")
        assert e.event_type == "test.event"
        assert e.payload == {"key": "value"}
        assert e.source == "test_source"

    def test_event_default_payload(self):
        e = Event(event_type="test.event")
        assert isinstance(e.payload, dict)


# ---------------------------------------------------------------------------
# Tests: EventBus singleton
# ---------------------------------------------------------------------------

class TestEventBusSingleton:
    def test_get_instance_returns_same(self):
        bus = EventBus.get_instance()
        bus2 = EventBus.get_instance()
        assert bus is bus2

    def test_direct_instantiation_after_instance_raises(self):
        EventBus.get_instance()  # creates the instance
        with pytest.raises(RuntimeError):
            EventBus()


# ---------------------------------------------------------------------------
# Tests: subscribe / unsubscribe
# ---------------------------------------------------------------------------

class TestSubscribeUnsubscribe:
    def test_subscribe_and_unsubscribe(self):
        bus = _make_bus()
        received = []

        def handler(e: Event):
            received.append(e)

        bus.subscribe("test.event", handler)
        result = bus.unsubscribe("test.event", handler)
        assert result is True

    def test_unsubscribe_unknown_returns_false(self):
        bus = _make_bus()
        result = bus.unsubscribe("test.event", lambda e: None)
        assert result is False

    def test_wildcard_subscribe(self):
        bus = _make_bus()
        received = []

        def handler(e: Event):
            received.append(e)

        bus.subscribe("*", handler)
        result = bus.unsubscribe("*", handler)
        assert result is True

    def test_wildcard_unsubscribe_unknown_returns_false(self):
        bus = _make_bus()
        result = bus.unsubscribe("*", lambda e: None)
        assert result is False

    def test_multiple_subscribers_same_type(self):
        bus = _make_bus()
        counts = [0, 0]

        bus.subscribe("test", lambda e: counts.__setitem__(0, counts[0] + 1))
        bus.subscribe("test", lambda e: counts.__setitem__(1, counts[1] + 1))
        assert "test" in bus._subscribers
        assert len(bus._subscribers["test"]) == 2


# ---------------------------------------------------------------------------
# Tests: publish
# ---------------------------------------------------------------------------

class TestPublish:
    def test_publish_notifies_subscriber(self):
        bus = _make_bus()
        received = []

        def handler(e: Event):
            received.append(e)

        bus.subscribe("test.event", handler)

        async def _run():
            await bus.publish(Event(event_type="test.event", payload={"x": 1}))

        asyncio.run(_run())
        assert len(received) == 1
        assert received[0].payload == {"x": 1}

    def test_publish_wildcard_handler(self):
        bus = _make_bus()
        received = []

        def handler(e: Event):
            received.append(e)

        bus.subscribe("*", handler)

        async def _run():
            await bus.publish(Event(event_type="any.event"))

        asyncio.run(_run())
        assert len(received) == 1

    def test_publish_no_subscribers_no_error(self):
        bus = _make_bus()

        async def _run():
            await bus.publish(Event(event_type="unknown.event"))

        asyncio.run(_run())  # should not raise

    def test_publish_async_handler(self):
        bus = _make_bus()
        received = []

        async def async_handler(e: Event):
            received.append(e)

        bus.subscribe("test.event", async_handler)

        async def _run():
            await bus.publish(Event(event_type="test.event"))

        asyncio.run(_run())
        assert len(received) == 1

    def test_publish_with_filter(self):
        bus = _make_bus()
        received = []

        def handler(e: Event):
            received.append(e)

        # Only receive events where payload.x > 5
        bus.subscribe("test.event", handler,
                      filter_func=lambda e: (e.payload or {}).get("x", 0) > 5)

        async def _run():
            await bus.publish(Event(event_type="test.event", payload={"x": 3}))
            await bus.publish(Event(event_type="test.event", payload={"x": 10}))

        asyncio.run(_run())
        assert len(received) == 1
        assert received[0].payload["x"] == 10

    def test_handler_exception_does_not_crash_bus(self):
        bus = _make_bus()

        def bad_handler(e: Event):
            raise ValueError("handler error")

        bus.subscribe("test.event", bad_handler)

        async def _run():
            await bus.publish(Event(event_type="test.event"))

        asyncio.run(_run())  # should not raise


# ---------------------------------------------------------------------------
# Tests: priority ordering
# ---------------------------------------------------------------------------

class TestPriority:
    def test_high_priority_first(self):
        bus = _make_bus()
        order = []

        bus.subscribe("test", lambda e: order.append("normal"), priority=EventPriority.NORMAL)
        bus.subscribe("test", lambda e: order.append("high"), priority=EventPriority.HIGH)

        async def _run():
            await bus.publish(Event(event_type="test"))

        asyncio.run(_run())
        assert order[0] == "high"
