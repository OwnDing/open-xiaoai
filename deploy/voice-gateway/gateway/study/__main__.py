"""Local text practice using the same engine, no microphone or HA required."""

import argparse
import asyncio
from pathlib import Path

from .engine import Engine


async def practice():
    cli = argparse.ArgumentParser(description="小七英语陪练")
    cli.add_argument("--db", default=str(Path.home() / ".xiaoqi-english.sqlite3"))
    cli.add_argument("--child", action="store_true")
    cli.add_argument("--name")
    cli.add_argument("--start", default="开始英语学习")
    args = cli.parse_args()
    engine = Engine(args.db)
    person = args.name or ("儿童" if args.child else "成人")
    text = args.start
    try:
        while True:
            turn = await engine.handle("cli", text, person, args.child)
            print("小七 ·", turn.text)
            if not turn.active:
                break
            try:
                text = input("你   · ").strip()
            except EOFError:
                break
    finally:
        engine.close()


if __name__ == "__main__":
    asyncio.run(practice())
