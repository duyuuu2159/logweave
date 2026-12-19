import json
import random
import re
import unittest
from datetime import datetime, timedelta, timezone

from logweave import LogError, events, merge, parse_time, select, shift


class TimeTests(unittest.TestCase):
    def test_equivalent_offsets_fraction_and_naive(self):
        reference = datetime(2026, 1, 1, 0, 30, 0, 123000, tzinfo=timezone.utc)
        for value in [
            "2026-01-01T00:30:00.123Z",
            "2026-01-01 00:30:00,123",
            "2025-12-31T19:30:00.123-0500",
            "2026-01-01t01:30:00.123000+01:00",
            "2026-01-01T00:30:00.123z",
        ]:
            with self.subTest(value=value):
                self.assertEqual(parse_time(value), reference)

    def test_reject_invalid_and_excess_precision(self):
        for value in [
            "2025-02-29T02:00:00Z", "2026-01-01", "yesterday", "2026-10-05T02:14",
            "2026-01-01T00:30:00+00:61", "2026-01-01T00:00:00.1234567Z",
            "0001-01-01T00:00:00+10:00",
        ]:
            with self.subTest(value=value), self.assertRaises(LogError):
                parse_time(value)


class ParseTests(unittest.TestCase):
    def test_keeps_trace_together_and_ignores_embedded_dates(self):
        stream = [
            "[2026-01-01T01:00:00Z] [error] crash\r\n",
            "  at worker(2026-01-01T01:00:01Z)\r\n",
            "\r\n",
            "2026-01-01 01:00:02 | WARN retry",
        ]
        first, second = events(stream, "worker")
        self.assertEqual(first.raw, "[2026-01-01T01:00:00Z] [error] crash\n  at worker(2026-01-01T01:00:01Z)\n")
        self.assertEqual((first.line, first.end_line), (1, 3))
        self.assertEqual((second.line, second.level), (4, "WARN"))
        self.assertEqual(first.level, "ERROR")

    def test_json_timestamp_alias_fallback_and_empty_message(self):
        row = json.dumps({"timestamp": "bad", "ts": "2020-11-23T15:00:00Z", "severity": "info", "msg": ""})
        event, = events([row])
        self.assertEqual(event.time, parse_time("2020-11-23T15:00:00Z"))
        self.assertEqual(event.message, "")
        self.assertEqual(event.level, "INFO")

    def test_json_never_swallows_following_trace(self):
        rows = ['{"message":"first"}', "other", "  more", '{"text":"end"}']
        first, middle, last = events(rows)
        self.assertEqual([e.message for e in (first, middle, last)], ["first", "other\n  more", "end"])
        self.assertEqual((middle.line, middle.end_line), (2, 3))

    def test_no_multiline_handles_empty_lines_and_malformed_json(self):
        rows = ["{bad", "", "[]", "level=warning sample"]
        result = list(events(rows, multiline=False))
        self.assertEqual([e.raw for e in result], rows)
        self.assertEqual(result[-1].level, "WARNING")
        self.assertTrue(all(e.time is None for e in result))

    def test_invalid_calendar_date_does_not_abort(self):
        item, = events(["2026-13-22T11:02:00Z Failure"])
        self.assertIsNone(item.time)
        self.assertIn("2026-13", item.raw)

    def test_record_budget_includes_newlines(self):
        self.assertEqual(next(events(["a", "b"], max_chars=3)).raw, "a\nb")
        with self.assertRaisesRegex(LogError, "record exceeds"):
            list(events(["a", "b"], max_chars=2))
        with self.assertRaisesRegex(LogError, "line exceeds"):
            list(events(["abcd"], max_chars=3))
        with self.assertRaises(LogError):
            list(events([], max_chars=0))

    def test_laziness(self):
        def source():
            yield "2026-01-01T00:00:00Z INFO first"
            yield "2026-01-01T00:00:01Z INFO second"
            raise AssertionError("eager reading")
        self.assertEqual(next(events(source())).message, "INFO first")
        self.assertEqual(list(events([])), [])


class TransformTests(unittest.TestCase):
    def setUp(self):
        self.rows = list(events([
            "preamble",
            "2026-01-01T01:00:01Z INFO job",
            "2026-01-01T01:00:02Z WARN job",
            "2026-01-01T01:00:03Z ERROR other",
        ], "source"))

    def test_window_is_half_open(self):
        result = list(select(self.rows, start=self.rows[1].time, end=self.rows[3].time))
        self.assertEqual(result, self.rows[1:3])
        self.assertEqual(
            list(select(self.rows, end=self.rows[1].time, include_untimed=True)),
            self.rows[:1],
        )

    def test_combined_filters_and_raw_search(self):
        result = select(self.rows, levels=["warn", "error"], pattern=re.compile("job"))
        self.assertEqual(list(result), [self.rows[2]])
        self.assertEqual(list(select(self.rows, pattern=re.compile("01:00:03"))), self.rows[3:])

    def test_invalid_bounds(self):
        with self.assertRaises(LogError):
            list(select([], start=datetime(2026, 1, 1)))
        with self.assertRaises(LogError):
            list(select([], start=self.rows[1].time, end=self.rows[1].time))

    def test_shift_composes_without_touching_source(self):
        result = list(shift(shift(self.rows, 700), -450))
        self.assertIs(result[0], self.rows[0])
        self.assertEqual(result[1].time, self.rows[1].time + timedelta(milliseconds=250))
        self.assertEqual(result[1].as_dict()["shift_ms"], 250)
        self.assertEqual(result[1].raw, self.rows[1].raw)
        self.assertEqual(self.rows[1].shift_ms, 0)

    def test_clock_overflow(self):
        with self.assertRaises(LogError):
            list(shift(events(["9999-12-31T23:59:59Z latest"]), 1000))
        with self.assertRaises(LogError):
            list(shift(self.rows, 10**100))

    def test_merge_rejects_unsorted_even_behind_filter(self):
        with self.assertRaisesRegex(LogError, "source:2: out of order"):
            list(select(merge(reversed(self.rows[1:3])), levels=["ERROR"]))

    def test_merge_rejects_or_drops_untimed(self):
        with self.assertRaisesRegex(LogError, "source:1: missing timestamp"):
            list(merge(self.rows))
        self.assertEqual(list(merge(self.rows, drop_untimed=True)), self.rows[1:])

    def test_merge_randomized_matches_stable_reference_sort(self):
        rng = random.Random(4281)
        sources = []
        for i in range(12):
            stamps = sorted(rng.randrange(60) for _ in range(130))
            rows = (f"2026-01-01T00:00:{second:02}Z INFO sample" for second in stamps)
            sources.append(list(shift(events(rows, f"input-{i}"), (i % 3 - 1) * 1000)))
        expected = sorted((e for source in sources for e in source), key=lambda e: e.time)
        self.assertEqual(list(merge(*sources)), expected)


if __name__ == "__main__":
    unittest.main()
