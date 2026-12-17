"""Push source + subscriber example. No network, microphone or external broker."""

import asyncio
import unittest
from gateway.perception import Hub
from gateway.runtime import Observation


class Occupancy:
    name, kind, scope = "camera_demo", "vision.presence", "room/desk"
    minimum, interval = 5, 0

    async def subscribe(self, cursor):
        if cursor is None:
            yield Observation(
                "frame-1",
                self.kind,
                self.name,
                self.scope,
                10,
                10,
                30,
                {"occupied": True},
                basis="inferred",
            )
        await asyncio.Event().wait()


class PushExample(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_subscribed_room_is_visible(self):
        hub = Hub(clock=lambda: 11)
        hub.add(Occupancy())
        desk = hub.subscribe(["room/desk"], ["vision.presence"])
        hall = hub.subscribe(["room/hall"], ["vision.presence"])
        await hub.start()
        try:
            event = await asyncio.wait_for(desk.get(), 1)
            self.assertEqual(event.value, {"occupied": True})
            self.assertTrue(hall.empty())
            self.assertNotIn("member", event.value)
        finally:
            hub.unsubscribe(desk)
            hub.unsubscribe(hall)
            await hub.close()
