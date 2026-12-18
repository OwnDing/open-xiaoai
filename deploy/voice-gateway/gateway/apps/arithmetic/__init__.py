"""Three questions, isolated checkpoints per configured endpoint. No network."""

import json
import random
import re
import sqlite3
from contextlib import closing

from ...commands import request
from ...runtime import InteractionProfile, Reply, plain


def number(text):
    digits = "零一二三四五六七八九"
    text = re.sub(r"\s+", "", text).rstrip("。！？!?，,").removesuffix(".")
    text = text.removeprefix("答案是").replace("两", "二")
    if re.fullmatch(r"[0-9]{1,3}", text):
        return int(text)
    if len(text) == 1 and text in digits:
        return digits.index(text)
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", text):
        left, right = text.split("十")
        return 10 * digits.index(left or "一") + digits.index(right or "零")


class Arithmetic:
    def __init__(self, options):
        self.path = options["db"]
        if not self.path or self.path == ":memory:":
            raise ValueError("checkpoint database must be persistent")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS drills(endpoint TEXT PRIMARY KEY, progress TEXT)"
            )

    async def close(self, key, reason):
        pass

    async def handle(self, turn, state):
        endpoint = json.dumps([turn.source, turn.member or turn.device])
        cmd = request(plain(turn.text))
        with closing(sqlite3.connect(self.path, timeout=0.05)) as db, db:
            row = db.execute(
                "SELECT progress FROM drills WHERE endpoint=?", (endpoint,)
            ).fetchone()
            if state and not row:
                return Reply("本轮已经结束，请重新开始口算。")
            if not state:
                if row and cmd == "继续口算":
                    progress = json.loads(row[0])
                else:
                    pairs = [
                        sorted(random.sample(range(1, 10), 2), reverse=True)
                        for _ in range(3)
                    ]
                    progress = [pairs, 0, 0, False]
            else:
                progress = json.loads(row[0])
            pairs, index, score, hinted = progress
            a, b = pairs[index]
            answer = a - b if index == 1 else a + b
            prefix = ""
            if cmd.startswith(("退出口算", "结束口算", "暂停口算", "退出数学")):
                return Reply("已暂停，下次说继续口算。")
            if cmd == "提示":
                hinted = True
                prefix = f"从{a}开始，往{'前' if index == 1 else '后'}数{b}个数。"
            elif (
                state
                and row
                and state == row[0]
                and cmd not in ("再说一遍", "继续口算")
            ):
                value = number(turn.text)
                if value is None:
                    prefix = "请说一个数字。"
                else:
                    if value == answer:
                        score += int(not hinted)
                        prefix = "答对了。"
                    else:
                        prefix = f"答案是{answer}。"
                    index += 1
                    hinted = False
                    if index == 3:
                        db.execute("DELETE FROM drills WHERE endpoint=?", (endpoint,))
                        return Reply(prefix + f"三题完成，独立答对{score}题。")
            a, b = pairs[index]
            state = json.dumps([pairs, index, score, hinted])
            db.execute("INSERT OR REPLACE INTO drills VALUES (?,?)", (endpoint, state))
            card = f"{a} {'-' if index == 1 else '+'} {b} = ?"
            return Reply(
                prefix
                + f"第{index + 1}题，{a}{'减' if index == 1 else '加'}{b}等于几？",
                True,
                state,
                card,
                profile=InteractionProfile(silence_ms=750, idle_timeout_s=40),
            )


def build(options):
    return Arithmetic(options)
