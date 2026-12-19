import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from logweave.cli import main


def invoke(*args, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    with patch("sys.stdin", io.StringIO(stdin)), patch("sys.stdout", out), patch("sys.stderr", err):
        code = main(args)
    return code, out.getvalue(), err.getvalue()


class CliTests(unittest.TestCase):
    def test_redact_changes_only_emitted_content(self):
        code, stdout, stderr = invoke(
            "--format", "jsonl", "--redact", "secret=[^ ]+=>[REDACTED]", "-",
            stdin='2026-01-01T00:00:00Z INFO secret=abc\n',
        )
        self.assertEqual((code, stderr), (0, ""))
        row = json.loads(stdout)
        self.assertIn("INFO [REDACTED]", row["message"])
        self.assertNotIn("abc", row["message"])
        self.assertNotIn("abc", row["raw"])
        self.assertEqual(row["time"], "2026-01-01T00:00:00Z")

    def test_redact_supports_equal_signs_in_pattern_and_all_text_formats(self):
        for fmt in ("text", "timeline"):
            with self.subTest(fmt=fmt):
                code, stdout, stderr = invoke(
                    "--format", fmt, "--redact", "token=[^ ]+=>[hidden]", "-",
                    stdin="2026-01-01T00:00:00Z INFO token=abc123\n",
                )
                self.assertEqual((code, stderr), (0, ""))
                self.assertIn("[hidden]", stdout)
                self.assertNotIn("abc123", stdout)

    def test_redact_requires_a_pattern_and_rejects_bad_regex(self):
        for value in ("secret", "[=x"):
            code, stdout, stderr = invoke("--redact", value, "-", stdin="x\n")
            self.assertEqual((code, stdout), (2, ""))
            self.assertIn("redact", stderr)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)

    def test_empty_stdin(self):
        self.assertEqual(invoke("--summary"), (0, "", "summary: events=0 timed=0 untimed=0\n"))

    def test_jsonl_unicode_and_summary(self):
        line = "2026-01-01T00:00:00Z INFO 队列已满\n  trace\n"
        code, out, err = invoke("--format", "jsonl", "--summary", stdin=line)
        self.assertEqual((code, err), (0, "summary: events=1 timed=1 untimed=0\n"))
        self.assertEqual(json.loads(out), {
            "time": "2026-01-01T00:00:00Z", "level": "INFO", "message": "INFO 队列已满\n  trace",
            "source": "<stdin>", "line": 1, "end_line": 2, "shift_ms": 0, "raw": line.rstrip(),
        })

    def test_mixed_gzip_file_stdin_and_filters(self):
        file = self.home / "logs.GZ"
        with gzip.open(file, "wt", encoding="utf-8") as stream:
            stream.write('{"ts":"2026-01-01T00:00:01.300Z","msg":"job 42","level":"info"}\n')
        plain = "2026-01-01 00:00:01.200 ERROR job 42\n2026-01-01 00:00:02 DEBUG job 42\n"
        code, out, err = invoke(
            "-", "--merge", str(file), "--shift-ms", "2=-200",
            "--level", "info,warn", "--level", "ERROR", "--grep", "job 42",
            "--from", "2026-01-01T00:00:01.100Z", "--to", "2026-01-01T00:00:02Z",
            "--format", "timeline", stdin=plain,
        )
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            out, f"2026-01-01T00:00:01.100000Z {file}:1 | job 42\n"
            "2026-01-01T00:00:01.200000Z <stdin>:1 | ERROR job 42\n",
        )

    def test_file_utf8_bom_and_crlf(self):
        file = self.home / "a.txt"
        file.write_bytes(b"\xef\xbb\xbf2026-02-01T17:06:01Z INFO ok\r\n")
        self.assertEqual(invoke(str(file), "--level", "info"), (0, "2026-02-01T17:06:01Z INFO ok\n", ""))

    def test_limit_stops_before_invalid_line(self):
        self.assertEqual(invoke("--limit", "0", stdin="a\nb"), (0, "", ""))
        self.assertEqual(
            invoke("--limit", "1", "--no-multiline", "--max-chars", "2", stdin="a\nbad"),
            (0, "a\n", ""),
        )

    def test_unsorted_produces_partial_output_and_failure(self):
        plain = "2026-01-01T00:00:01Z first\n2026-01-01T00:00:00Z second"
        code, out, err = invoke("--merge", stdin=plain)
        self.assertEqual((code, out), (2, "2026-01-01T00:00:01Z first\n"))
        self.assertIn("<stdin>:2: out of order", err)

    def test_drop_untimed(self):
        self.assertEqual(invoke("--merge", "--drop-untimed", stdin="header"), (0, "", ""))

    def test_invalid_options(self):
        for args in [
            ["--from", "nonsense"], ["--to", "2026-01-01T00:00:00Z", "--from", "2026-01-01T00:00:00Z"],
            ["--level", "info,"], ["--grep", "("], ["--shift-ms", "1=-2", "--shift-ms", "1=20"],
            ["--shift-ms", "0=100"], ["--shift-ms", "2=100"], ["--max-chars", "0"],
            ["-", "-"], ["--merge", "--include-untimed"], ["--limit", "-1"],
        ]:
            with self.subTest(args=args):
                code, out, err = invoke(*args)
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("logweave: "))

    def test_bad_files(self):
        for name, data in [("broken.gz", b"oops"), ("truncated.gz", gzip.compress(b"abc")[:-4]),
                           ("encoding.txt", b"\xff"), ("missing.txt", None)]:
            with self.subTest(name=name):
                path = self.home / name
                if data is not None:
                    path.write_bytes(data)
                code, _, err = invoke(str(path))
                self.assertEqual(code, 2)
                self.assertIn(name, err)
                self.assertNotIn("Traceback", err)

    def test_oversized_physical_line(self):
        code, out, err = invoke("--max-chars", "4", stdin="abcde\n")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("line exceeds 4", err)

    def test_demo_clock_order(self):
        root = Path(__file__).resolve().parents[1] / "examples"
        code, out, err = invoke(
            "--merge", str(root / "worker.txt"), str(root / "queue.jsonl"),
            "--shift-ms", "2=-125", "--format", "jsonl",
        )
        self.assertEqual((code, err), (0, ""))
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual([e["level"] for e in rows], ["INFO", "INFO", "WARN", "ERROR", "INFO"])
        self.assertIn("retry exhausted", rows[3]["message"])


if __name__ == "__main__":
    unittest.main()
