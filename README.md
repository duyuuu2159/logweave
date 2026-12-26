> **Development has moved.** [Open the maintained project](https://github.com/duyuuu2159/opensource-lab/tree/main/kits/logweave). This repository preserves the original versions and history.

# LogWeave

[中文说明](README.zh-CN.md) · [Examples](examples/) · [Test suite](tests/)

LogWeave is a dependency-free Python CLI and library for turning mixed service logs into a reproducible incident timeline. It reads plain text, JSON Lines, gzip files, and stdin. It understands multiline stack traces, normalizes ISO-8601 timestamps to UTC, corrects known clock skew, and performs a stable k-way merge without loading every file into memory.

## Why it exists

Incident logs often disagree by a few hundred milliseconds. Grepping each file independently can hide the real order of events. LogWeave keeps original records intact while adding a normalized timeline view, so an investigation can be repeated in a shell, a script, or a test.

## Quick start

Requires Python 3.11 or newer. No runtime dependencies are installed. Use `--lang zh-CN` for Simplified Chinese help, Markdown headers and summaries. The default is `en`; neither option translates records or changes the JSONL schema.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install .

# Slice one source; --to is exclusive.
logweave examples/worker.txt --from 2026-02-01T08:00:00Z --to 2026-02-01T08:05:00Z --level ERROR,WARN

# Merge sorted sources after correcting input 2 by -125 ms.
logweave --merge examples/worker.txt examples/queue.jsonl --shift-ms 2=-125 --format timeline

# Emit machine-readable records for a follow-up tool.
Get-Content .\examples\worker.txt | logweave --format jsonl --grep 'A17'

# A review-friendly table for a ticket or incident note.
logweave --merge examples/worker.txt examples/queue.jsonl --shift-ms 2=-125 --format markdown

# Redact a complete key=value token before sharing output.
logweave service.log --redact 'secret=[^ ]+=>[REDACTED]' --format jsonl
```

A file with the `.gz` suffix is decompressed as a stream. `-` means stdin. Text timestamps without an offset are interpreted as UTC, which makes the same command produce the same result on every machine.

## Input formats

JSON Lines records may use `timestamp`, `time`, `ts`, or `@timestamp`; levels may use `level`, `severity`, or `log_level`; messages may use `message`, `msg`, or `text`.

Plain records start with an ISO-8601 timestamp, optionally wrapped in brackets and followed by a level. Lines without a new timestamp continue the preceding record, preserving stack traces. Use `--no-multiline` when every physical line is independent.

## Safety and resource behavior

- Inputs are consumed lazily. A merge holds one look-ahead record per source.
- `--max-chars` (2,000,000 by default) rejects oversized physical lines and logical multiline records.
- Files are read as strict UTF-8 with an optional BOM. Malformed input bytes and gzip decompression failures are reported as CLI errors (exit 2).
- `--merge` validates that every source is sorted and fails with the source and line that violate ordering. `--drop-untimed` can skip records without timestamps.
- By default, JSONL preserves the original `raw` field and text output writes it back as text.
  With `--redact`, only emitted copies are transformed; source files stay untouched.
- Redaction rules are opt-in and repeatable. Use `REGEX=>REPLACEMENT` when the regex
  itself contains `=`; the original `REGEX=REPLACEMENT` form remains supported.
  All four formats redact message/raw text after filtering, before formatting. Time,
  source and line metadata stay visible, so check file names before sharing.
- `--format markdown` writes a streaming table with UTC time, level, source/line, applied shift and an escaped message. Newlines become `<br>` and pipe characters are escaped so the result can be pasted into an issue or incident note.
- No shell commands, network calls, or project code are executed by LogWeave.

## Library API

```python
import re
from logweave import events, merge, parse_time, select, shift

left = events(open("api.log", encoding="utf-8"), "api.log")
right = shift(events(open("queue.log", encoding="utf-8"), "queue.log"), -125)
window = select(
    merge(left, right, drop_untimed=True),
    start=parse_time("2026-02-01T08:00:00Z"),
    end=parse_time("2026-02-01T08:05:00Z"),
    levels=["ERROR", "WARN"],
    pattern=re.compile(r"request-42"),
)
for event in window:
    print(event.time, event.message)
```

The library exposes `Event`, `events`, `shift`, `merge`, `select`, and `parse_time`. `Event.raw` is never rewritten by clock correction; only the normalized `time` and `shift_ms` fields change.

## Development

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
python -m pip wheel --no-deps --no-build-isolation . --wheel-dir dist
```

The project uses only the Python standard library at runtime and is licensed under the MIT license.
