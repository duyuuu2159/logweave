import gzip
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir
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

    def test_chinese_markdown_redacts_before_escaping_without_changing_input(self):
        source = self.home / "中文.log"
        original = "2026-01-01T00:00:00Z INFO id=abc123 fruit=apple\n"
        source.write_text(original, encoding="utf-8")
        code, out, err = invoke(
            "--lang", "zh-CN", "--format", "markdown", "--grep", "abc123",
            "--redact", "id=[a-z0-9]+=>已|隐藏", "--redact", "apple=<水果>", str(source),
        )
        self.assertEqual((code, err), (0, ""))
        self.assertIn(r"已\|隐藏", out)
        self.assertIn("fruit=&lt;水果&gt;", out)
        self.assertNotIn("abc123", out)
        self.assertNotIn("apple", out)
        self.assertIn("中文.log:1", out)
        self.assertEqual(source.read_text(encoding="utf-8"), original)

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

    def test_markdown_output_is_safe_for_tables_and_multiline_records(self):
        code, out, err = invoke(
            "--format", "markdown",
            stdin="2026-01-01T00:00:00Z INFO a|b\n  <trace>\n",
        )
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, (
            "| time (UTC) | level | source | shift (ms) | message |\n"
            "| --- | --- | --- | ---: | --- |\n"
            "| 2026-01-01T00:00:00Z | INFO | &lt;stdin&gt;:1-2 | 0 | INFO a\\|b<br>  &lt;trace&gt; |\n"
        ))

    def test_chinese_help_works_before_or_after_language(self):
        for argv in (["--lang", "zh-CN", "--help"], ["--help", "--lang=zh-CN"]):
            with self.subTest(argv=argv):
                out = io.StringIO()
                with patch("sys.stdout", out), self.assertRaises(SystemExit) as exit_info:
                    main(argv)
                self.assertEqual(exit_info.exception.code, 0)
                self.assertTrue(out.getvalue().startswith("用法：logweave"))
                self.assertIn("时钟偏差", out.getvalue())
                self.assertIn("校正", out.getvalue())
                self.assertIn("标准错误", out.getvalue())

    def test_interleaved_chinese_help_on_legacy_console(self):
        proc = subprocess.run(
            [sys.executable, "-m", "logweave", "one.txt", "--lang", "zh-CN", "two.txt", "--help"],
            capture_output=True, timeout=20, env={**os.environ, "PYTHONIOENCODING": "cp1252"},
        )
        self.assertEqual((proc.returncode, proc.stderr), (0, b""))
        help_text = proc.stdout.decode("utf-8")
        self.assertTrue(help_text.startswith("用法：logweave "))
        self.assertIn("--redact", help_text)
        self.assertIn("--shift-ms", help_text)

    def test_chinese_markdown_example_matches_published_table(self):
        root = Path(__file__).resolve().parents[1]
        args = [
            "--lang", "zh-CN", "--merge", "examples/worker.txt", "examples/queue.jsonl",
            "--shift-ms", "2=-125", "--level", "WARN,ERROR", "--format", "markdown", "--summary",
        ]
        with chdir(root):
            code, out, err = invoke(*args)
        self.assertEqual(code, 0)
        self.assertEqual(err, "摘要：共 2 条，有时间戳 2 条，无时间戳 0 条\n")
        self.assertEqual(len(out.splitlines()), 4)
        self.assertIn("时间（UTC）", out)
        self.assertIn("00.180000Z | WARN", out)
        self.assertIn("00.220000Z | ERROR", out)
        guide = (root / "README.zh-CN.md").read_text(encoding="utf-8")
        self.assertIn("python -m logweave " + " ".join(args), guide)
        self.assertIn(out.strip(), guide)
        self.assertIn(err.strip(), guide)

    def test_language_preserves_payloads_and_explicit_english_matches_default(self):
        log = "2026-01-01T00:00:01Z INFO 上线\n  detail\n"
        for mode in ("text", "jsonl", "timeline", "markdown"):
            with self.subTest(mode=mode):
                args = ["--format", mode]
                original = invoke(*args, stdin=log)
                self.assertEqual(invoke("--lang", "en", *args, stdin=log), original)
                localized = invoke(*args, "--lang=zh-CN", stdin=log)
                if mode == "markdown":
                    self.assertEqual(localized[1].splitlines()[1:], original[1].splitlines()[1:])
                else:
                    self.assertEqual(localized, original)

    def test_chinese_summary_keeps_untimed_count_separate(self):
        self.assertEqual(
            invoke("--lang", "zh-CN", "--summary", stdin="没有时间戳"),
            (0, "没有时间戳\n", "摘要：共 1 条，有时间戳 0 条，无时间戳 1 条\n"),
        )

    def test_chinese_diagnostics_retain_file_name_and_exit_code(self):
        bad = self.home / "invalid.log"
        bad.write_bytes(b"\xff")
        code, out, err = invoke(str(bad), "--lang", "zh-CN")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("转为 UTF-8", err)
        self.assertIn("invalid.log", err)
        self.assertNotIn("Traceback", err)
        code, out, err = invoke("--lang", "zh-CN", "--grep", "(")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("正则表达式", err)
        broken = self.home / "broken.gz"
        broken.write_bytes(b"not gzip")
        code, out, err = invoke("--lang", "zh-CN", str(broken))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("无法解压", err)
        self.assertIn("broken.gz", err)

    def test_chinese_option_hints_retain_original_diagnostics(self):
        for options, hint in [
            (["--from", "yesterday"], "时间格式"),
            (["--from", "2026-01-03T00:00:00Z", "--to", "2026-01-01T00:00:00Z"], "必须早于"),
            (["--shift-ms", "1:123"], "N=MS"),
            (["--shift-ms", "2=123"], "第 2 路输入"),
            (["--max-chars", "0"], "整数"),
            (["--level", "WARN,"], "空名称"),
            (["--merge", "--include-untimed"], "不能与"),
            (["--limit", "-1"], "不能为负数"),
            (["-", "-"], "只能使用一次"),
        ]:
            with self.subTest(options=options):
                code, out, err = invoke("--lang", "zh-CN", *options)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(hint, err)
                self.assertIn(invoke(*options)[2].removeprefix("logweave: "), err)

    def test_chinese_parser_errors_point_to_help_on_stderr(self):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdout", out), patch("sys.stderr", err), self.assertRaises(SystemExit) as result:
            main(["--limit", "abc", "--lang=zh-CN"])
        self.assertEqual(result.exception.code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("参数错误", err.getvalue())
        self.assertIn("--limit", err.getvalue())
        self.assertIn("--lang zh-CN --help", err.getvalue())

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
