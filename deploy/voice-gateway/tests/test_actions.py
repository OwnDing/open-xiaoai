import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from gateway.actions import actions as a, Broker
from gateway.runtime import Turn


class Authorization(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = 1000
        self.rules = json.loads(
            Path("../hermes/profile/policy.example.json").read_text()
        )
        self.gate = a.Gate(lambda: self.rules, lambda: self.clock)
        self.sent = []
        self.broker = Broker(self.gate, self.sent.append)
        self.private = a.parse(self.rules["private"]["parent"][0])
        self.public = a.parse(self.rules["public"][0])
        self.ctx = a.Context("qq", "one", 1060, "parent")
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())

    async def test_denial_from_every_source(self):
        for source in (
            "voice",
            "provider",
            "mcp",
            "cron",
            "ha",
            "notify",
            "http",
            "event",
            "qq",
        ):
            ctx = a.Context(source, "msg", 1060, "unknown")
            self.assertEqual(
                self.gate.execute(ctx, self.private, self.sent.append).status, "denied"
            )
        self.assertEqual(
            self.gate.execute(
                self.ctx._replace(app="lesson"), self.public, self.sent.append
            ).status,
            "denied",
        )
        self.assertEqual(self.sent, [])

    async def test_two_paired_users_cannot_exchange_proof(self):
        self.rules["private"]["second"] = self.rules["private"]["parent"]

        async def ask(actor, text):
            return await self.broker.query(
                Turn("qq:" + actor, text, "qq", member=actor)
            )

        first, second = await asyncio.gather(
            *(ask(user, "申请操作 调温") for user in ("parent", "second"))
        )
        self.assertIn("climate.demo", first.text)
        self.assertNotEqual(first, second)
        proof = first.text.split()[-1]
        await ask("second", "确认操作 " + proof)
        self.assertEqual(self.sent, [])
        fresh = await ask("parent", "申请操作 调温")
        self.assertIn(
            "已受理", (await ask("parent", "确认操作 " + fresh.text.split()[-1])).text
        )
        self.assertEqual(self.sent, [self.private])

    async def test_revocation_and_rebinding(self):
        for bad in (
            self.private._replace(target="climate.other"),
            self.private._replace(params={"temperature": 30}),
        ):
            token = self.gate.execute(self.ctx, self.private, self.sent.append).value
            self.assertEqual(
                self.gate.execute(self.ctx, bad, self.sent.append, token).status,
                "denied",
            )
        self.rules["private"].clear()
        self.assertEqual(
            self.gate.execute(self.ctx, self.private, self.sent.append, token).status,
            "denied",
        )
        self.clock += 61
        self.assertEqual(
            self.gate.execute(self.ctx, self.public, self.sent.append).status, "denied"
        )
        self.assertEqual(self.sent, [])

    async def test_unknown_result_reserved_before_io(self):
        send = Mock(side_effect=TimeoutError())
        for _ in range(2):
            self.assertEqual(
                self.gate.execute(self.ctx, self.public, send).status, "unknown"
            )
        send.assert_called_once()
        self.assertEqual(
            self.gate.execute(self.ctx, a.parse(self.rules["public"][1]), send).status,
            "denied",
        )

    async def test_cron_rechecks_owner_and_deduplicates_on_restart(self):
        job = self.rules["jobs"]["night"]
        job.update(at="08:16", enabled=True)
        db = self.tmp + "/job.db"
        self.assertEqual(self.broker.run_job("night", self.clock, db).status, "denied")
        self.rules["schedule_grants"]["parent"] = [a.job_digest("night", job)]
        self.assertEqual(
            self.broker.run_job("night", self.clock, db).status, "accepted"
        )
        self.gate.receipts.clear()
        self.assertEqual(
            self.broker.run_job("night", self.clock, db).status, "duplicate"
        )
        self.rules["schedule_grants"].clear()
        self.assertEqual(self.broker.run_job("night", self.clock, db).status, "denied")
        self.assertEqual(self.sent, [a.parse(job)])

    async def test_nested_scene_static_content_and_mutation(self):
        ha = Mock()
        leaf = {"action": "light.turn_on", "target": {"entity_id": "light.demo"}}
        root = "script.xiaoqi_scene_one"
        steps = {
            "xiaoqi_scene_one": [{"action": "script.xiaoqi_scene_two"}],
            "xiaoqi_scene_two": [leaf],
        }
        ha.get_config.side_effect = lambda _, name: {"sequence": steps[name]}
        self.rules["public"].append(
            {
                "kind": "scene",
                "target": root,
                "params": {"digest": a.fingerprint([self.public])},
            }
        )
        path = Path(self.tmp) / "policy.json"
        path.write_text(json.dumps(self.rules))
        with patch.dict(os.environ, {"XIAOQI_POLICY": str(path)}):

            def check():
                a.check_ha(
                    ha, "POST", "/api/services/script/turn_on", {"entity_id": root}
                )

            check()
            for step in (
                {"action": "script.xiaoqi_scene_one"},
                {"delay": 10},
                {"action": "light.turn_off", "target": {"entity_id": "light.demo"}},
                {"action": "lock.unlock", "target": {"entity_id": "lock.demo"}},
            ):
                steps["xiaoqi_scene_two"] = [step]
                with self.assertRaises(PermissionError):
                    check()
            path.unlink()
            self.assertEqual(
                a.gate.decision(a.now_context("provider"), self.public), "denied"
            )

    async def test_private_application_cannot_dispatch_on_policy_change(self):
        # First read names the template. A later read may make this same action public.
        promoted = {"public": self.rules["private"]["parent"]}
        self.gate.load = Mock(side_effect=[self.rules, self.rules, promoted])
        await self.broker.query(Turn("qq:p", "申请操作 调温", "qq", member="parent"))
        self.assertFalse(self.sent)

    async def test_cron_revocation_during_reservation(self):
        job = self.rules["jobs"]["night"]
        job.update(at="08:16", enabled=True)
        self.rules["schedule_grants"]["parent"] = [a.job_digest("night", job)]
        self.gate.load = Mock(
            side_effect=[self.rules, self.rules, dict(self.rules, schedule_grants={})]
        )
        self.assertEqual(
            self.broker.run_job("night", self.clock, self.tmp + "/db").status, "denied"
        )
        self.assertFalse(self.sent)

    async def test_invalid_grants_and_dynamic_targets(self):
        self.rules["media"]["tv"] = "/media/other"
        self.assertEqual(
            self.gate.decision(self.ctx, a.Action("tv", "/media", {})), "denied"
        )
        for kind, target, params in [
            ("ha.script.turn_on", "script.unaudited", {}),
            ("ha.light.turn_on", "light.demo", {"area_id": "kitchen"}),
            ("ha.homeassistant.turn_off", "all", {}),
        ]:
            row = dict(kind=kind, target=target, params=params)
            self.rules["public"].append(row)
            self.assertEqual(self.gate.decision(self.ctx, a.parse(row)), "denied")
        job = self.rules["jobs"]["night"]
        job.update(at="08:16", enabled="false")
        self.rules["schedule_grants"]["parent"] = [a.job_digest("night", job)]
        self.assertEqual(
            self.broker.run_job("night", self.clock, self.tmp + "/db").status, "denied"
        )

    async def test_adb_requires_exact_approved_command(self):
        command = a.Action(
            "ha.androidtv.adb_command",
            "media_player.demo",
            {"command": "input keyevent SLEEP"},
        )
        self.rules["public"].append(command._asdict())
        self.assertEqual(self.gate.decision(self.ctx, command), "allowed")
        self.assertEqual(
            self.gate.decision(self.ctx, command._replace(params={"command": "other"})),
            "denied",
        )
