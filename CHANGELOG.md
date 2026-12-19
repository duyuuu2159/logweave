# Changelog

## Refinement follow-up · 2026-12-19

- Added the unambiguous `REGEX=>REPLACEMENT` separator so patterns can match full
  `key=value` tokens, and expanded redaction coverage across text, timeline and JSONL.

## 0.1.0 - 2026-12-19

- Initial release: streaming text/JSONL/gzip parsing.
- UTC normalization, multiline records, stable k-way merge, clock correction.
- CLI slicing by time, level, regular expression, and output format.
- Resource caps, concise error handling, and a standard-library-only API.
