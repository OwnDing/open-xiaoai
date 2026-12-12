"""Durable per-person checkpoints. Writes are atomic and revision checked."""

import json
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .courses import ADULT, CHILD

ZONE = ZoneInfo("Asia/Shanghai")
KINDS = ("listen", "word", "sentence", "transfer")


def today():
    return datetime.now(ZONE).date()


def schedule(repetitions, interval, ease, quality):
    if quality < 3:
        repetitions, interval = 0, 1
    else:
        interval = (1, 6)[repetitions] if repetitions < 2 else round(interval * ease)
        repetitions += 1
    miss = 5 - quality
    return repetitions, interval, max(1.3, ease + 0.1 - miss * (0.08 + miss * 0.02))


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=1)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS plans(
          person TEXT PRIMARY KEY, course TEXT, lesson INTEGER, queue TEXT,
          revision INTEGER DEFAULT 0, supported INTEGER DEFAULT 0, finished TEXT);
        CREATE TABLE IF NOT EXISTS progress(
          person TEXT, item TEXT, repetitions INTEGER, interval INTEGER,
          ease REAL, due TEXT, PRIMARY KEY(person,item));
        CREATE TABLE IF NOT EXISTS attempts(
          person TEXT, day TEXT, item TEXT, result TEXT, seconds INTEGER);
        CREATE INDEX IF NOT EXISTS daily ON attempts(person,day);
        CREATE TABLE IF NOT EXISTS words(
          person TEXT, word TEXT, meaning TEXT, PRIMARY KEY(person,word));
        """)

    def ability(self, person, kind):
        # Recent unaided retrieval, not a formal proficiency score. Exclude
        # transcription uncertainty, repetitions and requests for a hint.
        rows = self.db.execute(
            """SELECT result FROM attempts WHERE person=? AND item LIKE ?
          AND result IN ('correct','hinted','skipped','incorrect') ORDER BY rowid DESC LIMIT 8""",
            (person, "%:" + kind),
        ).fetchall()
        if len(rows) < 2:
            return "摸底中"
        ratio = sum(r[0] == "correct" for r in rows) / len(rows)
        return (
            "独立练习" if ratio >= 0.75 else "加强引导" if ratio < 0.5 else "常规练习"
        )

    def drill_index(self, person, kind):
        return self.db.execute(
            "SELECT COUNT(*) FROM attempts WHERE person=? AND item LIKE ?",
            (person, "drill:" + kind + ":%"),
        ).fetchone()[0]

    def drill(self, person, kind, result, seconds):
        with self.db as db:
            item = f"drill:{kind}:{self.drill_index(person, kind)}"
            db.execute(
                "INSERT INTO attempts VALUES(?,?,?,?,?)",
                (person, today().isoformat(), item, result, seconds),
            )

    def practice(self, person, seconds):
        with self.db as db:
            db.execute(
                "INSERT INTO attempts VALUES(?,?,?,?,?)",
                (person, today().isoformat(), "role", "spoken", seconds),
            )

    def load(self, person, child, *, generate=True):
        course = "child" if child else "adult"
        day = today().isoformat()
        with self.db as db:
            db.execute(
                "INSERT OR IGNORE INTO plans(person,course,lesson,queue) VALUES(?,?,0,'[]')",
                (person, course),
            )
            row = db.execute("SELECT * FROM plans WHERE person=?", (person,)).fetchone()
            if row["course"] != course:
                raise ValueError("档案课程不匹配，请检查配置")
            if generate and row["queue"] == "[]":
                limit = 2 if self.ability(person, "transfer") == "加强引导" else 4
                due = [
                    r[0]
                    for r in db.execute(
                        "SELECT item FROM progress WHERE person=? AND due<=? ORDER BY due,repetitions,item LIMIT ?",
                        (person, day, limit),
                    )
                ]
                lesson = row["lesson"]
                if row["finished"] != day and lesson < len(CHILD if child else ADULT):
                    kinds = KINDS
                    if self.ability(person, "transfer") == "独立练习":
                        kinds = ("word", "listen", "transfer", "sentence")
                    due += [f"{lesson}:{k}" for k in kinds]
                if due:
                    db.execute(
                        "UPDATE plans SET queue=?,revision=revision+1 WHERE person=?",
                        (json.dumps(due), person),
                    )
                    row = db.execute(
                        "SELECT * FROM plans WHERE person=?", (person,)
                    ).fetchone()
            return dict(row, queue=json.loads(row["queue"]))

    def save(self, plan, result, seconds):
        person, queue = plan["person"], plan["queue"]
        item = queue[0]
        advance = result in ("correct", "hinted", "skipped", "incorrect", "repeat")
        lesson = plan["lesson"]
        if (
            advance
            and len(queue) == 1
            and item.startswith(f"{lesson}:")
            and plan["finished"] != today().isoformat()
        ):
            lesson += 1
        day = today()
        finished = day.isoformat() if lesson != plan["lesson"] else plan["finished"]
        with self.db as db:
            changed = db.execute(
                """UPDATE plans SET lesson=?,queue=?,supported=?,finished=?,revision=revision+1
              WHERE person=? AND revision=?""",
                (
                    lesson,
                    json.dumps(queue[1:] if advance else queue),
                    int(
                        not advance
                        and (plan["supported"] or result in ("hint", "partial"))
                    ),
                    finished,
                    person,
                    plan["revision"],
                ),
            )
            if not changed.rowcount:
                return False
            db.execute(
                "INSERT INTO attempts VALUES(?,?,?,?,?)",
                (person, day.isoformat(), item, result, seconds),
            )
            if advance:
                old = db.execute(
                    "SELECT repetitions,interval,ease FROM progress WHERE person=? AND item=?",
                    (person, item),
                ).fetchone()
                quality = {
                    "correct": 5,
                    "hinted": 2,
                    "skipped": 1,
                    "incorrect": 1,
                    "repeat": 4,
                }[result]
                r, i, e = schedule(*(old or (0, 0, 2.5)), quality)
                db.execute(
                    "INSERT OR REPLACE INTO progress VALUES(?,?,?,?,?,?)",
                    (person, item, r, i, e, (day + timedelta(days=i)).isoformat()),
                )
        return True

    def import_words(self, person, lines):
        import re

        pairs = [line.strip().split(maxsplit=1) for line in lines if line.strip()]
        if not 1 <= len(pairs) <= 50 or any(
            len(p) != 2
            or not re.fullmatch("[A-Za-z][A-Za-z '-]{0,39}", p[0])
            or not re.fullmatch("[一-龥]{1,20}", p[1])
            for p in pairs
        ):
            return "每行输入一个英文单词和中文释义，如 apple 苹果。每次最多五十个。"
        with self.db as db:
            for word, meaning in pairs:
                word = word.lower()
                db.execute(
                    "INSERT OR REPLACE INTO words VALUES(?,?,?)",
                    (person, word, meaning),
                )
                db.execute(
                    "INSERT OR IGNORE INTO progress VALUES(?,?,0,0,2.5,?)",
                    (person, "custom:" + word, today().isoformat()),
                )
        return "已导入词表，下次生成计划时安排复习。"

    def report(self, person, days=1):
        since = (today() - timedelta(days=days - 1)).isoformat()
        rows = self.db.execute(
            "SELECT item,result,seconds FROM attempts WHERE person=? AND day>=?",
            (person, since),
        ).fetchall()
        results = [r["result"] for r in rows]
        weak = self.db.execute(
            "SELECT item FROM progress WHERE person=? AND repetitions=0 ORDER BY due LIMIT 3",
            (person,),
        ).fetchall()
        plan = self.db.execute(
            "SELECT course,lesson FROM plans WHERE person=?", (person,)
        ).fetchone()
        names = []
        for r in weak:
            n, k = r[0].split(":", 1)
            if n == "custom":
                names.append(k)
            elif plan:
                lesson = (CHILD if plan[0] == "child" else ADULT)[int(n)]
                names.append(
                    lesson.word if k in ("listen", "word") else lesson.topic + "句型"
                )
        period = "今天" if days == 1 else "近七天"
        return (
            f"{period}练习约{sum(r['seconds'] for r in rows)}秒，独立答对{results.count('correct')}次，"
            f"提示后完成{results.count('hinted')}次，跳过{results.count('skipped')}次，"
            f"跟读{results.count('repeat')}次，口语互动{results.count('spoken')}轮，识别待确认{results.count('uncertain')}次。累计学完{plan[1] if plan else 0}课。"
            + f"听辨{self.ability(person, 'listen')}，造句{self.ability(person, 'transfer')}。"
            + ("待巩固：" + "、".join(dict.fromkeys(names)) + "。" if names else "")
        )
