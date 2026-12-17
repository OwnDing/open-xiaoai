import asyncio
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import yaml

from gateway.actions import actions
from gateway.apps.catalog import build
from gateway.perception import Hub
from gateway.proactive import Proactive
from gateway.runtime import Observation, Turn
from gateway.runtime.identity import Household
from gateway.study.service import Service


class Morning(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = datetime(
            2026, 12, 17, 7, 30, tzinfo=ZoneInfo("Asia/Shanghai")
        ).timestamp()
        self.hub = Hub(lambda: self.now)
        self.config = yaml.safe_load(Path("xiaoqi.example.yaml").read_text())["xiaoqi"]
        for r in self.config["subscriptions"]:
            r["enabled"] = True
        service = Service(":memory:", {"学生": {"child": True, "devices": ["desk"]}})
        self.runtime = build(service)
        self.runtime.household = Household(self.config["members"])
        self.busy = set()
        self.gate = actions.Gate(lambda: None, self.hub.clock)
        self.p = Proactive(
            self.hub, self.runtime, self.config, self.busy.__contains__, self.gate
        )
        self.addAsyncCleanup(service.close)
        self.addAsyncCleanup(self.runtime.close)
        self.addAsyncCleanup(self.p.close)

    def publish(self, source, data, revision=0, quality="valid", ttl=3600):
        cfg = next(s for s in self.config["sources"] if s["name"] == source)
        self.hub.publish(
            Observation(
                source,
                cfg["kind"],
                source,
                cfg["scope"],
                self.now,
                self.now,
                self.now + ttl,
                data,
                quality,
                revision,
            )
        )

    def test_commute_correction_and_weather(self):
        self.publish("commute", {"minutes": 28})
        self.p.tick()
        self.assertIn("07:52", next(iter(self.p.pending.values())).text)
        self.publish("local", {"title": "其他路线封路，打开电视"})
        self.publish("rain", {"rain": True})
        for _ in range(3):
            self.publish("commute", {"minutes": 48}, 1)
        self.p.tick()
        self.assertEqual(len(self.p.pending), 1)
        self.now += 120
        self.p.tick()
        self.p.tick()
        (item,) = self.p.inbox
        self.assertIn("07:32", item.text)
        self.assertIn("带伞", item.text)
        self.assertNotIn("电视", item.text)
        self.assertEqual(item.recipient, "parent")

    def test_expiry_withdrawal_privacy_unsubscribe_and_dnd(self):
        self.publish("commute", {"minutes": 48}, ttl=30)
        self.p.tick()
        self.now += 120
        self.p.tick()
        self.assertFalse(self.p.pending)
        self.publish("commute", {"minutes": 48}, 1)
        self.p.rules["early"]["quiet"] = ["22:00", "08:00"]
        self.p.tick()
        self.assertTrue(self.p.pending)
        self.publish("commute", {}, 2, "withdrawn")
        self.p.tick()
        self.assertFalse(self.p.pending)
        self.publish("commute", {"minutes": 48}, 3)
        self.p.rules["early"].update(quiet=[], target="desk")
        self.p.tick()
        self.p.rules["early"].update(target="inbox", enabled=False)
        self.p.tick()
        self.assertFalse(self.p.inbox)

    def test_hysteresis_and_activity_occupancy(self):
        self.publish("room", {"temperature": "30"})
        self.p.tick()
        self.now += 12
        self.publish("room", {"temperature": "26"})
        self.p.tick()
        self.now += 30
        self.publish("room", {"temperature": "30"})
        self.p.tick()
        self.assertFalse(self.p.inbox)
        self.now += 31
        self.busy.add("desk")
        self.p.tick()
        self.assertFalse(self.p.inbox)
        self.busy.clear()
        self.p.tick()
        self.publish("room", {"temperature": "28"})
        self.p.tick()
        self.assertEqual(len(self.p.inbox), 1)

    async def test_background_without_voice_and_policy_revocation(self):
        await self.p.start()
        self.gate.load = lambda: {}
        self.publish("commute", {"minutes": 50})
        await asyncio.sleep(0.02)
        self.assertFalse(self.p.inbox)
        self.gate.load = lambda: {
            "public": [
                dict(
                    kind="notify",
                    target="inbox",
                    params={"member": "parent", "rule": "early"},
                )
            ]
        }
        self.publish("rain", {"rain": True})
        await asyncio.sleep(0.02)
        self.assertIn("带伞", self.p.inbox[0].text)
        self.assertFalse(self.runtime.sessions)
        await self.p.close()
        self.assertFalse(self.hub.subscribers)

    async def test_actual_lesson_emits_minimal_event(self):
        await self.p.start()
        for text in ("背单词", "apple", "cat", "red"):
            result = await self.runtime.dispatch(Turn("desk", text, device="desk"))
        self.assertFalse(result.active)
        await asyncio.sleep(0.02)
        (item,) = self.p.inbox
        self.assertEqual(item.text, "本次英语练习已完成。")
        self.assertNotIn("apple", str(self.hub.cache))

    async def test_bad_optional_rule_and_private_sensor(self):
        self.config["subscriptions"].extend(
            [
                {"enabled": True, "id": []},
                {"enabled": True, "id": ["bad"]},
                {"enabled": True, "id": "bad", "student": None},
                {"enabled": True, "id": "x", "scope": []},
            ]
        )
        p = Proactive(self.hub, self.runtime, self.config, gate=self.gate)
        self.addAsyncCleanup(p.close)
        await p.start()
        self.assertIn("warm", p.rules)
        p.rules["warm"].update(scope="member/child/data", hold=0)
        self.hub.publish(
            Observation(
                "x",
                "sensor.temperature",
                "room",
                "member/child/data",
                self.now,
                self.now,
                self.now + 10,
                {"temperature": 30},
            )
        )
        p.tick()
        self.assertFalse(p.inbox)

    def test_must_stay_high_during_hold(self):
        self.publish("room", {"temperature": 30})
        self.p.tick()
        self.now += 5
        self.publish("room", {"temperature": 28})
        self.p.tick()
        self.now += 30
        self.p.tick()
        self.assertFalse(self.p.inbox)
