"""Compare an ASR transcript to a known spoken target, never to a user command."""

import re

# Whole tokens only. Do not use edit distance: e.g. meat and meet sound
# identical, but met, meeting and meatball carry different information.
_GROUPS = (
    ("meet", "meat"),
    ("two", "to", "too", "2"),
    ("one", "won", "1"),
    ("three", "3"),
    ("four", "for", "4"),
    ("eight", "ate", "8"),
    ("see", "sea"),
    ("which", "witch"),
    ("right", "write"),
    ("here", "hear"),
    ("know", "no"),
    ("nose", "knows"),
    ("blue", "blew"),
    ("buy", "by", "bye"),
    ("where", "wear"),
    ("your", "you're"),
    ("i", "eye"),
    ("you", "u"),
    ("please", "pleas"),
    ("there", "their", "they're"),
)
_SOUNDS = {word: group[0] for group in _GROUPS for word in group}
_TOKEN = re.compile(r"[a-z]+(?:'[a-z]+)*|[0-9]+|[^\s.,!?，。！？、;；:：\"“”]")


def same_sounds(text, target):
    def sounds(value):
        tokens = _TOKEN.findall(value.lower().replace("’", "'"))
        return [_SOUNDS.get(word, word) for word in tokens]

    return bool(target) and sounds(text) == sounds(target)
