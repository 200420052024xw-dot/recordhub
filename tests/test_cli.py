from __future__ import annotations

import unittest

from recordhub.external.cli.commands import build_parser


class CliParserTests(unittest.TestCase):
    def test_hierarchical_commands(self):
        parser = build_parser()
        self.assertEqual(parser.parse_args(["config", "check"]).command, "config")
        self.assertEqual(
            parser.parse_args(["worklog", "run", "--date", "2026-11-11"]).worklog_command,
            "run",
        )
        self.assertEqual(
            parser.parse_args(["analysis", "run", "--kind", "stage", "--date", "2026-11-11"]).kind,
            "stage",
        )

    def test_command_is_required(self):
        with self.assertRaises(SystemExit):
            build_parser().parse_args([])


if __name__ == "__main__":
    unittest.main()
