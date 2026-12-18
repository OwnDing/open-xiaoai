"""Short offline role plays. Text recognition is not a pronunciation test."""

import re

# Prompt, model answer, other accepted responses. Spell out numbers for speech.
SCENES = {
    "地铁": (
        (
            "有人向你问路。Which line should I take? 请用英语回答，坐二号线。",
            "Take Line Two.",
            ("You can take Line Two.", "Line Two.", "Take the number two line."),
        ),
        (
            "现在换你来问，我该坐哪条线？",
            "Which line should I take?",
            ("What line should I take?",),
        ),
        (
            "听到指路后，怎么用英语道谢？",
            "Thank you.",
            ("Thanks.", "Thank you very much."),
        ),
    ),
    "咖啡": (
        (
            "店员问，What would you like? 试着点一杯咖啡。",
            "A coffee, please.",
            ("I'd like a coffee.", "One coffee please."),
        ),
        ("For here or to go? 请说，外带。", "To go, please.", ("To go.",)),
        ("怎么用英语问多少钱？", "How much is it?", ("How much?", "How much is that?")),
    ),
}


def scene(text):
    if "地铁" in text:
        return "地铁"
    if "咖啡" in text or "点餐" in text:
        return "咖啡"
    return ""


def matches(text, target):
    def tokens(line):
        return re.findall(r"[a-z]+|[0-9]+|[一-龥]", line.lower().replace("’", "'"))

    expected, heard = tokens(target), tokens(text)
    # ASR can spell the same sound three ways. Only allow those variants
    # where the exercise actually expects a spoken line number.
    if expected[-2:] == ["line", "two"] and heard and heard[-1] in {"too", "to", "2"}:
        heard[-1] = "two"
    return heard == expected


def offer_example(text, model):
    if model == "Take Line Two." and matches(text, "Go to Line Two."):
        return "Go to Line Two 是去二号线。要说乘坐二号线，可以说 Take Line Two."
    return "我没听清。参考说法是，" + model + " 也可以说下一题。"
