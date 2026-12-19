"""Command-line adapter. All record output is stdout; diagnostics go to stderr."""

from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
import zlib
from collections.abc import Iterator, Sequence
from contextlib import ExitStack
from itertools import chain, islice
from pathlib import Path
from typing import TextIO

from . import __version__
from .core import DEFAULT_MAX_CHARS, Event, LogError, events, merge, parse_time, select, shift


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="logweave",
        description="Slice mixed text and JSONL logs, correcting clock skew across sources.",
        epilog="Example: logweave --merge api.log db.jsonl.gz --shift-ms 2=-125 --format jsonl",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("inputs", metavar="FILE", nargs="*", help="text, .gz, or - for stdin")
    parser.add_argument("--merge", action="store_true", help="stable merge of sorted inputs")
    parser.add_argument(
        "--shift-ms", metavar="N=MS", action="append", default=[],
        help="add signed milliseconds to the Nth input (1-based); repeatable",
    )
    parser.add_argument("--from", dest="start", metavar="TIME", help="inclusive start (ISO)")
    parser.add_argument("--to", dest="end", metavar="TIME", help="exclusive end (ISO)")
    parser.add_argument("--level", action="append", default=[], help="comma-list; repeatable")
    parser.add_argument("--grep", metavar="REGEX", help="match message or raw event")
    parser.add_argument(
        "--redact", action="append", default=[], metavar="REGEX=REPLACEMENT",
        help="replace matching text only in emitted message/raw fields; repeatable",
    )
    parser.add_argument("--format", choices=["text", "jsonl", "timeline"], default="text")
    parser.add_argument("--summary", action="store_true", help="write output counts to stderr")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--include-untimed", action="store_true", help="retain untimed rows in slices")
    group.add_argument("--drop-untimed", action="store_true", help="omit untimed rows")
    parser.add_argument("--no-multiline", action="store_true", help="one record per physical line")
    parser.add_argument("--limit", type=int, metavar="N", help="stop after N matching events")
    parser.add_argument(
        "--max-chars", type=int, default=DEFAULT_MAX_CHARS, metavar="N",
        help=f"reject larger records (default {DEFAULT_MAX_CHARS} characters)",
    )
    return parser


def _corrections(values: list[str], count: int) -> dict[int, int]:
    corrections: dict[int, int] = {}
    for value in values:
        if not re.fullmatch(r"[1-9][0-9]*=[+-]?[0-9]+", value):
            raise LogError("--shift-ms expects N=MS, e.g. 2=-125")
        index, ms = map(int, value.split("="))
        if index > count or index in corrections:
            raise LogError(f"--shift-ms: missing or duplicate input {index}")
        corrections[index] = ms
    return corrections


def _lines(stream: TextIO, source: str, maximum: int) -> Iterator[str]:
    number = 0
    while True:
        try:
            line = stream.readline(maximum + 2)
        except (OSError, EOFError, UnicodeError, zlib.error) as exc:
            raise LogError(f"{source}: cannot read input: {exc}") from exc
        if not line:
            return
        number += 1
        if len(line.removesuffix("\n").removesuffix("\r")) > maximum:
            raise LogError(f"{source}:{number}: line exceeds {maximum} characters")
        yield line.removeprefix("\ufeff") if number == 1 else line


def _source(
    path: str, correction: int, args: argparse.Namespace
) -> Iterator[Event]:
    source = "<stdin>" if path == "-" else path
    with ExitStack() as stack:
        if path == "-":
            stream = sys.stdin
        else:
            opener = gzip.open if Path(path).suffix.lower() == ".gz" else open
            stream = stack.enter_context(opener(path, "rt", encoding="utf-8-sig"))
        records = events(
            _lines(stream, source, args.max_chars), source,
            multiline=not args.no_multiline, max_chars=args.max_chars,
        )
        for event in shift(records, correction):
            if not args.drop_untimed or event.time is not None:
                yield event


def _redactors(values: list[str]) -> list[tuple[re.Pattern[str], str]]:
    result = []
    for value in values:
        # `=>` separates regexes that themselves contain `=` (common for
        # key=value secrets); the original `=` form stays backward-compatible.
        if "=>" in value:
            pattern, replacement = value.split("=>", 1)
            separator = True
        else:
            pattern, separator, replacement = value.partition("=")
        if not separator or not pattern:
            raise LogError("--redact expects REGEX=REPLACEMENT or REGEX=>REPLACEMENT")
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise LogError(f"--redact: invalid regex: {exc}") from exc
        result.append((compiled, replacement))
    return result


def _redact(value: str, redactors: list[tuple[re.Pattern[str], str]]) -> str:
    for pattern, replacement in redactors:
        value = pattern.sub(replacement, value)
    return value


def _format(event: Event, mode: str, redactors: list[tuple[re.Pattern[str], str]]) -> str:
    message = _redact(event.message, redactors)
    raw = _redact(event.raw, redactors)
    if mode == "jsonl":
        value = event.as_dict()
        value["message"], value["raw"] = message, raw
        return json.dumps(value, ensure_ascii=True, separators=(",", ":"))
    if mode == "timeline":
        time = event.as_dict()["time"] or "?"
        return f"{time} {event.source}:{event.line} | {message}"
    return raw


def run(args: argparse.Namespace) -> None:
    inputs = args.inputs or ["-"]
    if inputs.count("-") > 1:
        raise LogError("stdin may be used only once")
    if args.limit is not None and args.limit < 0:
        raise LogError("--limit must be nonnegative")
    if not 0 < args.max_chars <= sys.maxsize - 2:
        raise LogError("--max-chars must be a positive platform-sized integer")
    if args.include_untimed and args.merge:
        raise LogError("--include-untimed is incompatible with --merge")
    start = parse_time(args.start) if args.start is not None else None
    end = parse_time(args.end) if args.end is not None else None
    if start and end and start >= end:
        raise LogError("--from must be earlier than --to")
    levels = [level.strip() for value in args.level for level in value.split(",")]
    if "" in levels:
        raise LogError("--level cannot contain an empty name")
    pattern = re.compile(args.grep) if args.grep is not None else None
    redactors = _redactors(args.redact)
    corrections = _corrections(args.shift_ms, len(inputs))
    count = timed = 0
    with ExitStack() as opened:
        streams = []
        for index, path in enumerate(inputs, 1):
            stream = _source(path, corrections.get(index, 0), args)
            opened.callback(stream.close)
            streams.append(stream)
        combined = merge(*streams) if args.merge else chain.from_iterable(streams)
        selected = select(
            combined, start=start, end=end, levels=levels, pattern=pattern,
            include_untimed=args.include_untimed,
        )
        for event in islice(selected, args.limit):
            print(_format(event, args.format, redactors))
            count += 1
            timed += event.time is not None
    if args.summary:
        print(
            f"summary: events={count} timed={timed} untimed={count - timed}",
            file=sys.stderr,
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_intermixed_args(argv)
    try:
        run(args)
        return 0
    except BrokenPipeError:
        return 1
    except (OSError, ValueError, re.error, OverflowError) as exc:
        print(f"logweave: {exc}", file=sys.stderr)
        return 2

