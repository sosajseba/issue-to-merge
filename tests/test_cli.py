import unittest

from issue_to_merge import __version__
from issue_to_merge.cli import COMMANDS

from .helpers import run_itm


class CliTest(unittest.TestCase):
    def test_help_lists_every_command(self):
        code, out, _ = run_itm("--help")
        self.assertEqual(code, 0)
        for name in COMMANDS:
            self.assertIn(name, out)

    def test_no_arguments_prints_usage_and_fails(self):
        code, out, _ = run_itm()
        self.assertEqual(code, 1)
        self.assertIn("Usage:", out)

    def test_version(self):
        code, out, _ = run_itm("--version")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "issue-to-merge %s" % __version__)

    def test_unknown_command_fails(self):
        code, _, err = run_itm("no-such-command")
        self.assertEqual(code, 1)
        self.assertIn("unknown command", err)

    def test_every_command_has_its_help(self):
        for name in COMMANDS:
            code, out, _ = run_itm(name, "--help")
            self.assertEqual(code, 0, name)
            self.assertIn(name, out)


if __name__ == "__main__":
    unittest.main()
