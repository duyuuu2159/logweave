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


class _ChineseFormatter(argparse.HelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        super().add_usage(usage, actions, groups, prefix=prefix or "用法：")


class _ChineseParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: 参数错误：{message}\n请用 --lang zh-CN --help 查看选项和示例。\n")


class _OptionError(LogError):
    def __init__(self, english: str, chinese: str) -> None:
        super().__init__(english)
        self.chinese = chinese


def build_parser(lang: str = "en") -> argparse.ArgumentParser:
    zh = lang == "zh-CN"
    parser_type = _ChineseParser if zh else argparse.ArgumentParser
    parser = parser_type(
        prog="logweave",
        add_help=False,
        formatter_class=_ChineseFormatter if zh else argparse.HelpFormatter,
        description=(
            "合并文本、JSONL 和 gzip 日志，校正各来源的时钟偏差，按 UTC 时间筛选事件。"
            if zh else "Slice mixed text and JSONL logs, correcting clock skew across sources."
        ),
        epilog=(
            "示例：logweave --lang zh-CN --merge examples/worker.txt examples/queue.jsonl "
            "--shift-ms 2=-125 --format markdown --summary"
            if zh else "Example: logweave --merge api.log db.jsonl.gz --shift-ms 2=-125 --format jsonl"
        ),
    )
    inputs = parser.add_argument_group("输入") if zh else parser
    options = parser.add_argument_group("选项") if zh else parser
    options.add_argument(
        "-h", "--help", action="help",
        help="显示帮助并退出" if zh else "show this help message and exit",
    )
    options.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}",
        help="显示版本并退出" if zh else "show program's version number and exit",
    )
    options.add_argument(
        "--lang", choices=("en", "zh-CN"), default=lang,
        help="帮助、Markdown 表头和摘要的语言（默认 en）" if zh
        else "language for help, Markdown headers and summaries (default: en)",
    )
    inputs.add_argument(
        "inputs", metavar="FILE", nargs="*",
        help="文本或 .gz 文件；省略文件或用 - 表示标准输入" if zh else "text, .gz, or - for stdin",
    )
    options.add_argument(
        "--merge", action="store_true",
        help="按时间稳定合并；各输入须已排序" if zh else "stable merge of sorted inputs",
    )
    options.add_argument(
        "--shift-ms", metavar="N=MS", action="append", default=[],
        help="给第 N 路输入加上指定毫秒数，可为负数；N 从 1 开始，每路限一次" if zh
        else "add signed milliseconds to the Nth input (1-based); repeatable",
    )
    options.add_argument("--from", dest="start", metavar="TIME",
                         help="起始时间（含，ISO 8601）" if zh else "inclusive start (ISO)")
    options.add_argument("--to", dest="end", metavar="TIME",
                         help="结束时间（不含，ISO 8601）" if zh else "exclusive end (ISO)")
    options.add_argument("--level", action="append", default=[],
                         help="筛选级别，用逗号分隔，可重复" if zh else "comma-list; repeatable")
    options.add_argument("--grep", metavar="REGEX",
                         help="用正则表达式匹配消息或原文" if zh else "match message or raw event")
    options.add_argument(
        "--redact", action="append", default=[], metavar="REGEX=REPLACEMENT",
        help=("仅对输出的正文和原文脱敏，可重复；正则含等号时用 REGEX=>REPLACEMENT"
              if zh else "replace matching text only in emitted message/raw fields; repeatable"),
    )
    options.add_argument(
        "--format", choices=["text", "jsonl", "timeline", "markdown"], default="text",
        help="输出原文、JSONL、时间线或 Markdown 表格" if zh else "output format",
    )
    options.add_argument(
        "--summary", action="store_true",
        help="将事件统计写入标准错误" if zh else "write output counts to stderr",
    )
    group = options.add_mutually_exclusive_group()
    group.add_argument(
        "--include-untimed", action="store_true",
        help="时间筛选时保留无时间戳事件，不能与 --merge 同用" if zh else "retain untimed rows in slices",
    )
    group.add_argument("--drop-untimed", action="store_true",
                       help="跳过无时间戳事件" if zh else "omit untimed rows")
    options.add_argument("--no-multiline", action="store_true",
                         help="每个物理行单独作为一条事件" if zh else "one record per physical line")
    options.add_argument("--limit", type=int, metavar="N",
                         help="最多输出 N 条匹配事件" if zh else "stop after N matching events")
    options.add_argument(
        "--max-chars", type=int, default=DEFAULT_MAX_CHARS, metavar="N",
        help=f"每行及每条事件的字符上限（默认 {DEFAULT_MAX_CHARS}）" if zh
        else f"reject larger records (default {DEFAULT_MAX_CHARS} characters)",
    )
    if zh:
        # Python 3.11's intermixed parser strips exactly seven characters
        # ("usage: ") when inferring usage. Our prefix is only three.
        parser.usage = parser.format_usage().removeprefix("用法：").rstrip()
    return parser


def _corrections(values: list[str], count: int) -> dict[int, int]:
    corrections: dict[int, int] = {}
    for value in values:
        if not re.fullmatch(r"[1-9][0-9]*=[+-]?[0-9]+", value):
            raise _OptionError("--shift-ms expects N=MS, e.g. 2=-125",
                               "--shift-ms 应写成 N=MS，例如 2=-125。输入编号从 1 开始。")
        index, ms = map(int, value.split("="))
        if index > count or index in corrections:
            raise _OptionError(f"--shift-ms: missing or duplicate input {index}",
                               f"--shift-ms：第 {index} 路输入不存在或重复指定了校正量。")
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
    if mode == "text":
        return _redact(event.raw, redactors)
    message = _redact(event.message, redactors)
    if mode == "jsonl":
        value = event.as_dict()
        value["message"], value["raw"] = message, _redact(event.raw, redactors)
        return json.dumps(value, ensure_ascii=True, separators=(",", ":"))
    if mode == "timeline":
        time = event.as_dict()["time"] or "?"
        return f"{time} {event.source}:{event.line} | {message}"
    if mode == "markdown":
        data = event.as_dict()
        def cell(value: object) -> str:
            text = str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            text = text.replace("\\", "\\\\").replace("|", "\\|").replace("\r", "")
            return text.replace("\n", "<br>")
        stamp = data["time"] or "?"
        source = f"{data['source']}:{data['line']}"
        if data["end_line"] != data["line"]:
            source += f"-{data['end_line']}"
        return "| " + " | ".join((
            cell(stamp), cell(data["level"] or ""), cell(source),
            cell(data["shift_ms"]), cell(message),
        )) + " |"
    raise LogError("unknown output format")


def run(args: argparse.Namespace) -> None:
    zh = args.lang == "zh-CN"
    inputs = args.inputs or ["-"]
    if inputs.count("-") > 1:
        raise _OptionError("stdin may be used only once", "标准输入（-）只能使用一次。")
    if args.limit is not None and args.limit < 0:
        raise _OptionError("--limit must be nonnegative", "--limit 不能为负数。")
    if not 0 < args.max_chars <= sys.maxsize - 2:
        raise _OptionError("--max-chars must be a positive platform-sized integer",
                           f"--max-chars 须为 1 到 {sys.maxsize - 2} 之间的整数。")
    if args.include_untimed and args.merge:
        raise _OptionError("--include-untimed is incompatible with --merge",
                           "--include-untimed 不能与 --merge 同用；如可忽略无时间戳事件，请用 --drop-untimed。")
    try:
        start = parse_time(args.start) if args.start is not None else None
        end = parse_time(args.end) if args.end is not None else None
    except LogError as exc:
        raise _OptionError(str(exc), "请检查 --from 或 --to 的时间格式，例如 2026-02-01T08:00:00Z。") from exc
    if start and end and start >= end:
        raise _OptionError("--from must be earlier than --to", "--from 必须早于 --to。")
    levels = [level.strip() for value in args.level for level in value.split(",")]
    if "" in levels:
        raise _OptionError("--level cannot contain an empty name", "--level 不能包含空名称，例如请写 WARN,ERROR。")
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
        if args.format == "markdown":
            print(
                "| 时间（UTC） | 级别 | 来源与行号 | 校正（毫秒） | 消息 |" if zh
                else "| time (UTC) | level | source | shift (ms) | message |"
            )
            print("| --- | --- | --- | ---: | --- |")
        for event in islice(selected, args.limit):
            print(_format(event, args.format, redactors))
            count += 1
            timed += event.time is not None
    if args.summary:
        print(
            f"摘要：共 {count} 条，有时间戳 {timed} 条，无时间戳 {count - timed} 条" if zh
            else f"summary: events={count} timed={timed} untimed={count - timed}",
            file=sys.stderr,
        )


def _chinese_hint(exc: Exception) -> str:
    if isinstance(exc, _OptionError):
        return exc.chinese
    if isinstance(exc, LogError) and str(exc).startswith("--redact"):
        return "请检查 --redact 的正则和替换文本；正则含等号时请用 => 分隔。"
    if isinstance(exc.__cause__, UnicodeDecodeError):
        return "无法按 UTF-8 读取，请先将日志转为 UTF-8。"
    if isinstance(exc.__cause__, (gzip.BadGzipFile, EOFError, zlib.error)):
        return "无法解压，请检查 gzip 文件格式和完整性。"
    if isinstance(exc, re.error):
        return "请检查 --grep 的正则表达式。"
    if isinstance(exc, OSError):
        return "请检查文件路径与读取权限。"
    return "请检查输入及参数，使用 --lang zh-CN --help 查看帮助。"


def main(argv: Sequence[str] | None = None) -> int:
    # Help exits during parsing, even when --lang follows --help.
    language = argparse.ArgumentParser(prog="logweave", add_help=False, allow_abbrev=False)
    language.add_argument("--lang", default="en")
    settings, _ = language.parse_known_args(argv)
    if settings.lang == "zh-CN":
        for stream in (sys.stdout, sys.stderr):
            if getattr(stream, "encoding", None) and hasattr(stream, "reconfigure"):
                try:
                    "用法：".encode(stream.encoding)
                except UnicodeEncodeError:
                    stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    args = build_parser("zh-CN" if settings.lang == "zh-CN" else "en").parse_intermixed_args(argv)
    try:
        run(args)
        return 0
    except BrokenPipeError:
        return 1
    except (OSError, ValueError, re.error, OverflowError) as exc:
        hint = f"{_chinese_hint(exc)} " if args.lang == "zh-CN" else ""
        print(f"logweave: {hint}{exc}", file=sys.stderr)
        return 2
