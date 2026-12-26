"""Cut a build log down to the lines that explain a failure.

The result depends only on the input text: the same log always gives the same
excerpt, so a model can compare two runs without re-reading either log.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

LINES_BEFORE = 3
LINES_AFTER = 4
FALLBACK_LINES = 15
MAX_LINE_CHARS = 300
MAX_SCANNED_CHARS = 4000
MASK = "***"

_NOISE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ?"
)
_AGENT_ERROR = re.compile(r"##\[error\]", re.IGNORECASE)
_NO_ERRORS = re.compile(
    r"\b(?:0|no) (?:errors?|failed|failures?)\b|\b(?:errors?|failed|failures?)[:=] ?0\b",
    re.IGNORECASE,
)
_PROBLEM = re.compile(
    r"##\[error\]|\b\w*(?:error|exception)\b|"
    r"\b(?:fatal|fail(?:ed|ure)?|traceback|panic|denied|cannot|unable to|not found)\b",
    re.IGNORECASE,
)
_VARIABLE_PART = re.compile(r"\b[0-9a-f]{8,}\b|\d+", re.IGNORECASE)
_CREDENTIALS = (
    re.compile(r"(?P<keep>\b(?:bearer|basic)\s+)[\w.~+/=-]{16,}", re.IGNORECASE),
    re.compile(r"(?P<keep>://[^\s:/@]*:)[^\s@/]+(?=@)"),
    re.compile(r"(?P<keep>)\beyJ[\w-]{8,}\.[\w-]+\.[\w-]*"),
    re.compile(
        r"(?P<keep>\b\w*(?:password|passwd|pwd)[\"']?\s*[:=]\s*[\"']?)[^\s\"';,]{4,}",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?P<keep>\b\w*(?:secret|token|api_?key|accountkey|accesskey)[\"']?\s*[:=]"
        r"\s*[\"']?)[^\s\"';,]{16,}",
        re.IGNORECASE,
    ),
)


@dataclass(frozen=True)
class Excerpt:
    """Numbered log lines, and how many matching spots were left out."""

    lines: list[str]
    omitted_matches: int


def redact(text: str) -> str:
    """Mask values that look like credentials; pipelines do not catch them all."""
    for pattern in _CREDENTIALS:
        text = pattern.sub(rf"\g<keep>{MASK}", text)
    return text


def clean_line(line: str) -> str:
    """Drop timestamps and colour codes, mask credentials, and cap the length."""
    text = redact(_NOISE.sub("", line[:MAX_SCANNED_CHARS]).rstrip())
    return text if len(text) <= MAX_LINE_CHARS else f"{text[:MAX_LINE_CHARS]}…"


def signature(message: str) -> str:
    """Reduce a message to a form where only changing numbers and ids differ."""
    return _VARIABLE_PART.sub("#", message).strip().lower()


def unique_messages(messages: Iterable[str]) -> list[str]:
    """Keep the first of messages that differ only in numbers or ids."""
    first: dict[str, str] = {}
    for message in messages:
        first.setdefault(signature(message), message)
    return list(first.values())


def excerpt(log: str, *, first_line: int = 1, max_lines: int = 40) -> Excerpt:
    """Return the lines around each distinct problem in ``log``.

    The earliest problems come first because later ones tend to follow from
    them, but the last problem always gets a place. Lines are prefixed with
    their number in the full log, so a wider range can be fetched afterwards.
    """
    lines = [clean_line(line) for line in log.splitlines()]
    matches = _distinct_problems(lines)
    if not matches:
        start = max(0, len(lines) - FALLBACK_LINES)
        return Excerpt(_numbered(lines, range(start, len(lines)), first_line), 0)

    kept: set[int] = set()
    used = 0
    for index in [matches[0], matches[-1], *matches[1:-1]]:
        window = range(
            max(0, index - LINES_BEFORE), min(len(lines), index + LINES_AFTER + 1)
        )
        if kept and len(kept.union(window)) > max_lines:
            break
        kept.update(window)
        used += 1
    return Excerpt(
        _numbered(lines, sorted(kept), first_line), max(0, len(matches) - used)
    )


def _distinct_problems(lines: Sequence[str]) -> list[int]:
    seen: set[str] = set()
    found: list[int] = []
    for index, line in enumerate(lines):
        if not _PROBLEM.search(_NO_ERRORS.sub("", line)):
            continue
        key = signature(_AGENT_ERROR.sub("", line))
        if key not in seen:
            seen.add(key)
            found.append(index)
    return found


def _numbered(
    lines: Sequence[str], indexes: Iterable[int], first_line: int
) -> list[str]:
    return [f"{first_line + index}: {lines[index]}" for index in indexes]
