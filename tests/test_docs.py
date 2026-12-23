import re
import unittest
from pathlib import Path

from logweave import __all__
from logweave.cli import build_parser


ROOT = Path(__file__).resolve().parents[1]


class DocumentationTests(unittest.TestCase):
    def test_chinese_guide_covers_cli_switches_and_public_api(self):
        guide = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        cli_flags = set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", build_parser().format_help()))
        documented_flags = set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", guide))
        self.assertFalse(
            cli_flags - documented_flags,
            f"Chinese guide is missing CLI switches: {sorted(cli_flags - documented_flags)}",
        )
        self.assertTrue(
            all(name in guide for name in __all__),
            "Chinese guide must name every public library symbol",
        )

    def test_readmes_link_to_each_other(self):
        english = (ROOT / "README.md").read_text(encoding="utf-8")
        chinese = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        self.assertIn("[中文说明](README.zh-CN.md)", english)
        self.assertIn("[English](README.md)", chinese)


if __name__ == "__main__":
    unittest.main()
