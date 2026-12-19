"""Streaming transformations for mixed text and JSON Lines logs."""

from __future__ import annotations

import heapq
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone


class LogError(ValueError):
    """A malformed bound, invalid record, or ordering problem."""


_CLOCK = (
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ][0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:[.,][0-9]{1,6})?(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])?"
)
_TIME = re.compile(_CLOCK)
_HEAD = re.compile(
    r"^\s*\[?(?P<stamp>" + _CLOCK + r")(?=$|\s|[]|])\]?\s*(?:\|\s*)?"
)
_LEVEL = re.compile(
    r"^\s*\[?(?:level\s*[:=]\s*)?"
    r"(TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|CRITICAL|FATAL)\b",
    re.IGNORECASE,
)
_TIME_KEYS = ("timestamp", "time", "ts", "@timestamp")
_LEVEL_KEYS = ("level", "severity", "log_level")
_MESSAGE_KEYS = ("message", "msg", "text")
DEFAULT_MAX_CHARS = 2_000_000


def parse_time(value: str) -> datetime:
    """Parse a full timestamp. Missing offsets imply UTC, not machine-local time."""
    text = value.strip()
    if _TIME.fullmatch(text):
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            date = datetime.fromisoformat(text.replace(",", "."))
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return date.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    raise LogError(f"invalid timestamp: {value!r}")


def _iso(stamp: datetime | None) -> str | None:
    return stamp.isoformat().replace("+00:00", "Z") if stamp is not None else None


@dataclass(frozen=True, slots=True)
class Event:
    """One logical event; time is an aware UTC instant, or None for untimed rows."""

    source: str
    line: int
    end_line: int
    time: datetime | None
    level: str | None
    message: str
    raw: str
    shift_ms: int = 0

    def as_dict(self) -> dict[str, object]:
        return {
            "time": _iso(self.time),
            "level": self.level,
            "message": self.message,
            "source": self.source,
            "line": self.line,
            "end_line": self.end_line,
            "shift_ms": self.shift_ms,
            "raw": self.raw,
        }


def _field(obj: dict, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        if isinstance(obj.get(key), str):
            return obj[key]
    return None


def _json_event(raw: str, source: str, line: int) -> Event | None:
    if not raw.lstrip().startswith("{"):
        return None
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(obj, dict):
        return None
    time = None
    for key in _TIME_KEYS:
        if isinstance(obj.get(key), str):
            try:
                time = parse_time(obj[key])
                break
            except LogError:
                continue
    level = _field(obj, _LEVEL_KEYS)
    message = _field(obj, _MESSAGE_KEYS)
    return Event(
        source, line, line, time, level.strip().upper() if level else None,
        message if message is not None else raw, raw,
    )


def _text_event(parts: list[str], source: str, line: int) -> Event:
    raw = "\n".join(parts)
    head = _HEAD.match(parts[0])
    time = None
    if head:
        try:
            time = parse_time(head["stamp"])
        except LogError:
            pass
    message = raw[head.end():] if head else raw
    level = _LEVEL.match(message)
    return Event(
        source, line, line + len(parts) - 1, time,
        level[1].upper() if level else None, message, raw,
    )


def events(
    lines: Iterable[str],
    source: str = "<stream>",
    *,
    multiline: bool = True,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> Iterator[Event]:
    """Parse one source lazily. A JSON object always occupies exactly one line."""
    if max_chars <= 0:
        raise LogError("max_chars must be positive")
    parts: list[str] = []
    start = size = 0
    for number, raw in enumerate(lines, 1):
        text = raw.removesuffix("\n").removesuffix("\r")
        if len(text) > max_chars:
            raise LogError(f"{source}:{number}: line exceeds {max_chars} characters")
        obj = _json_event(text, source, number)
        if parts and (not multiline or obj is not None or _HEAD.match(text)):
            yield _text_event(parts, source, start)
            parts = []
        if obj is not None:
            yield obj
        elif not multiline:
            yield _text_event([text], source, number)
        else:
            if not parts:
                start = number
                size = 0
            size += len(text) + bool(parts)
            if size > max_chars:
                raise LogError(f"{source}:{start}: record exceeds {max_chars} characters")
            parts.append(text)
    if parts:
        yield _text_event(parts, source, start)


def shift(stream: Iterable[Event], milliseconds: int) -> Iterator[Event]:
    """Adjust source-clock skew before filtering or merging; raw text is unchanged."""
    try:
        delta = timedelta(milliseconds=milliseconds)
    except OverflowError as exc:
        raise LogError("clock correction outside supported range") from exc
    for event in stream:
        if event.time is None or not milliseconds:
            yield event
            continue
        try:
            time = event.time + delta
        except OverflowError as exc:
            raise LogError(f"{event.source}:{event.line}: clock correction overflow") from exc
        yield replace(event, time=time, shift_ms=event.shift_ms + milliseconds)


def _ordered(stream: Iterable[Event], drop_untimed: bool) -> Iterator[Event]:
    previous = None
    for event in stream:
        if event.time is None:
            if drop_untimed:
                continue
            raise LogError(
                f"{event.source}:{event.line}: missing timestamp in merge; "
                "use --drop-untimed to skip these events"
            )
        if previous is not None and event.time < previous:
            raise LogError(
                f"{event.source}:{event.line}: out of order "
                f"({_iso(event.time)} precedes {_iso(previous)})"
            )
        previous = event.time
        yield event


def merge(*streams: Iterable[Event], drop_untimed: bool = False) -> Iterator[Event]:
    """Merge sorted sources stably: time, input position, then physical line."""
    checked = (_ordered(stream, drop_untimed) for stream in streams)
    yield from heapq.merge(*checked, key=lambda event: event.time)


def select(
    stream: Iterable[Event],
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    levels: Iterable[str] = (),
    pattern: re.Pattern[str] | None = None,
    include_untimed: bool = False,
) -> Iterator[Event]:
    """Return records in [start, end), intersected with level and regex filters."""
    if any(t is not None and t.utcoffset() is None for t in (start, end)):
        raise LogError("time bounds must be timezone-aware")
    if start is not None and end is not None and start >= end:
        raise LogError("start must be earlier than end")
    wanted = {level.strip().upper() for level in levels}
    for event in stream:
        if event.time is None:
            if (start or end) and not include_untimed:
                continue
        elif (start and event.time < start) or (end and event.time >= end):
            continue
        if wanted and event.level not in wanted:
            continue
        if pattern and not (pattern.search(event.message) or pattern.search(event.raw)):
            continue
        yield event
