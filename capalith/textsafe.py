"""Text for a person or an agent that may hold a path: control and direction characters never reach it as themselves."""
from __future__ import annotations

import unicodedata
import shlex

# Control, direction, separator, surrogate, private-use and unassigned characters can't be allowed to end a line
# or reorder text inside an answer, an error or advice a person copies.
_UNSAFE = {"Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn"}
_QUOTATION_MARKS = '"“”„‟″＂'


def is_safe(text: object) -> bool:
    return all(unicodedata.category(char) not in _UNSAFE for char in str(text))


def _code_point(char: str) -> str:
    return f"\\x{ord(char):02x}" if ord(char) < 256 else f"\\u{ord(char):04x}" if ord(char) < 0x10000 else f"\\U{ord(char):08x}"


def visible(text: object) -> str:
    """Show an unsafe character as its code point; any record that holds the value keeps the raw text."""
    return "".join(
        char if unicodedata.category(char) not in _UNSAFE else _code_point(char) for char in str(text)
    )


def quoted(text: object, limit: int) -> str:
    """Somebody else's text as data inside a sentence: in quotation marks it cannot close, and at most `limit`
    characters between them. The middle is cut, since a path is known by its beginning and its end."""
    shown = "".join(_code_point(char) if char in _QUOTATION_MARKS else char for char in visible(text))
    if len(shown) > limit:
        tail = limit // 2
        shown = f"{shown[:limit - 1 - tail]}…{shown[-tail:]}"
    return f'"{shown}"'


class LeftOut(str):
    """The full line about a skill, file or folder that was left out, for `config_show` and the scan.

    A search answer needs its two halves apart: `path` is somebody else's text, `reason` is Capalith's or the system's.
    """

    path = ""
    reason = ""

    @classmethod
    def of(cls, path: object, reason: str, line: str | None = None) -> LeftOut:
        left_out = cls(visible(f"cannot use {path}: {reason}" if line is None else line))
        left_out.path, left_out.reason = visible(path), reason
        return left_out


def untrusted_path_message(code: str, kind: str, path: object, why: str,
                           fix: str | None, fallback: str) -> str:
    """One escaped path and shell-safe repair format for settings and storage."""
    if fix and not is_safe(path):
        hint = "The path holds control characters, so no command is offered: rename it, then repeat."
    elif fix:
        hint = f"Fix: {fix.format(path=shlex.quote(str(path)))}"
    else:
        hint = fallback
    return f"{code}: {kind}: {visible(path)} {why}. {hint}"
