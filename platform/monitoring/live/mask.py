"""Mask sensitive values before display."""
import re
from typing import Any

# Keep the name and separator, but hide chained names and auth schemes.
_NAMES = r"(?:password|token|secret|api[_-]?key|authorization|bearer)"
_START = r"(?i)(?<![a-z0-9])(" + _NAMES + r"""\b(?:\\*["']?\s*[:=]\s*|\s+))"""
LINKS = re.compile(r"""(?:(?:\\*["'][\w.-]+\\*["']|[^\s,;:="'{\[]+)\s*[:=]+\s*"""  # keys, each with its : or =
                   r"""|(?:[\w-]*""" + _NAMES + r"""|basic)\b\s+)*""", re.I)
SECRET = re.compile(_START)
PREFIXED_VALUE = re.compile(r"(?<![A-Za-z0-9_])(?:sk-|ghp_|gho_|github_pat_|xoxb-|xoxp-|AKIA|eyJ)[A-Za-z0-9_.-]{16,}")
LONG_VALUE = re.compile(r"[A-Za-z0-9_]{32,}")
CLOSING = {"[": "]", "{": "}"}


def _quote_end(text: str, start: int) -> int | None:
    """Read normal quotes and quotes wrapped in backslashes in encoded logs."""
    at = start
    while at < len(text) and text[at] == "\\":
        at += 1
    if at == len(text) or text[at] not in "\"'":
        return None

    quote = text[at]
    wrapper = at - start
    slashes = 0
    for i in range(at + 1, len(text)):
        char = text[i]
        if char == "\\":
            slashes += 1
            continue
        # Each pair of encoded backslashes represents one literal backslash.
        if char == quote and (slashes - wrapper) % (2 * (wrapper + 1)) == 0:
            return i + 1
        slashes = 0
    return len(text)


def _block_end(text: str, start: int) -> int:
    stack = [CLOSING[text[start]]]
    at = start + 1
    while at < len(text):
        char = text[at]
        if char in "\"'\\":
            end = _quote_end(text, at)
            if end is None:
                return len(text)
            at = end
            continue
        if char in CLOSING:
            stack.append(CLOSING[char])
        elif char in "]}":
            if char != stack.pop():
                return len(text)
            if not stack:
                return at + 1
        at += 1
    return len(text)


def _value_end(text: str, at: int) -> int:
    while at < len(text) and text[at] in CLOSING:
        start = at
        at = _block_end(text, start)
        # A simple bracketed label can precede the value, even with a gap.
        if re.fullmatch(r"\[[\w.-]+\]", text[start:at]):
            while at < len(text) and text[at].isspace():
                at += 1
        elif at == len(text) or text[at].isspace():
            return at
        if at == len(text) or text[at] in ",;]}":
            return at
        at = LINKS.match(text, at).end()

    if (end := _quote_end(text, at)) is not None:
        at = end
        stops = ",;}]"
    else:
        stops = ",;"
    while at < len(text) and not text[at].isspace() and text[at] not in stops:
        at += 1
    return at


def mask(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    parts, at = [], 0
    while found := SECRET.search(value, at):
        end = _value_end(value, LINKS.match(value, found.end()).end())
        parts.append(value[at:found.end(1)])
        if end > found.end(1):
            parts.append("***")
        at = end
    value = "".join(parts) + value[at:]
    return LONG_VALUE.sub("***", PREFIXED_VALUE.sub("***", value))
