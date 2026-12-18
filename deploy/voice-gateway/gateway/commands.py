"""Deterministic, whole-request matching for spoken application commands."""

import re

_LEAD = re.compile(
    r"^(?:(?:好[的了]?|嗯|那|行){1,3})?(?:现在)?(?:我们|咱们|我想要?|我要|请你?|帮我)?"
    r"(?:现在)?(?:一起来|来)?(?:一起)?"
)


def request(token: str) -> str:
    """Strip conversational framing only for command lookup, never for grading."""
    return _LEAD.sub("", token, count=1).removesuffix("吧")
