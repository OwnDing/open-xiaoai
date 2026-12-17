"""Offline text walkthrough. Uses ephemeral databases and no external adapters."""

import argparse
import asyncio
from datetime import datetime
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from .actions import actions
from .apps.catalog import build
from .perception import Hub
from .proactive import Proactive
from .runtime import Observation, Turn
from .runtime.identity import Household
from .study.engine import Tutor
from .study.service import Service


async def run(interactive=False):
    with TemporaryDirectory() as tmp:
        study = Service(":memory:", {"学生": {"devices": ["desk"], "child": True}})
        study.engine.tutor = Tutor()
        runtime = build(
            study,
            {
                "arithmetic": {
                    "enabled": True,
                    "devices": ["desk"],
                    "grants": ["storage.private"],
                    "options": {"db": tmp + "/math.db"},
                }
            },
        )
        runtime.household = study.household = Household(
            {"parent": {}, "student": {"study": "学生", "guardians": ["parent"]}}
        )
        now = datetime(
            2026, 12, 17, 7, 32, tzinfo=ZoneInfo("Asia/Shanghai")
        ).timestamp()
        hub = Hub(lambda: now)
        config = {
            "receivers": {
                "demo": {"member": "parent", "type": "mock", "private": True}
            },
            "subscriptions": [
                dict(
                    id="work",
                    enabled=True,
                    type="commute",
                    member="parent",
                    target="demo",
                    scope="member/parent/work",
                    source="traffic",
                    weather="rain",
                    area="demo",
                    arrival="08:30",
                    buffer=10,
                    normal=28,
                )
            ],
        }
        rules = Proactive(
            hub, runtime, config, gate=actions.Gate(lambda: None, hub.clock)
        )
        try:
            hub.publish(
                Observation(
                    "1",
                    "traffic.time",
                    "traffic",
                    "member/parent/work",
                    now,
                    now,
                    now + 300,
                    {"minutes": 48},
                )
            )
            hub.publish(
                Observation(
                    "2",
                    "weather.rain",
                    "rain",
                    "demo",
                    now,
                    now,
                    now + 300,
                    {"rain": True},
                )
            )
            rules.tick()
            print("模拟私聊 ·", rules.inbox[0].text)

            async def ask(text):
                response = await runtime.dispatch(Turn("demo", text, device="desk"))
                print(
                    "小七 ·",
                    response.text
                    if response
                    else "已交给模拟家庭管家，没有执行设备操作。",
                )

            if interactive:
                print("试试“开始英语学习”“退出应用”“开始口算”，输入 /quit 结束。")
                while True:
                    try:
                        text = await asyncio.to_thread(input, "你 · ")
                    except EOFError:
                        break
                    if text == "/quit":
                        break
                    await ask(text)
            else:
                for text in (
                    "开始英语学习",
                    "打开客厅灯",
                    "退出学习，开灯",
                    "开灯",
                    "开始口算",
                    "提示",
                    "退出应用",
                ):
                    print("你 ·", text)
                    await ask(text)
        finally:
            await runtime.close()
            await study.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--interactive", action="store_true")
    asyncio.run(run(parser.parse_args().interactive))
