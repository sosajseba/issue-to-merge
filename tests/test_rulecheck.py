"""`itm doctor --rules`: the references of the rules that no longer resolve,
each with file and line, the marker that silences a line, and a report that
never fails the exit code."""
import io
import os
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from issue_to_merge import config, rulecheck
from issue_to_merge.commands import doctor

from .helpers import write

CLEAN = """# Rules

Run `itm branch demo --branch feature/<slug> --task "x" --worktree`, then
`itm autopilot pass --dry-run` and `itm journal push --list`. Repos live in
`repos/`, listed in `catalog/repos.tsv`; the knowledge in
`knowledge/notes.md` and [the notes](knowledge/notes.md#top). The
journal is `journal/requests/YYYY-MM-DD-<slug>.md`, and `ITM_AUTOPILOT_*`
and ITM_GIT_EMAIL are settings. See https://example.invalid/x and
[a site](https://example.invalid/y). `origin/main` is a ref, `src/app.py` a
path of a repo, and `repos/elsewhere/docs/x.md` a repo not cloned here.

```sh
itm commit demo -m "message"
$ itm --version
```
"""


class Fixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(str(self.root), ignore_errors=True))
        write(self.root / "itm.env", "ITM_LOCAL_THING=1\n")
        write(self.root / "catalog" / "repos.tsv", "")
        write(self.root / "catalog" / "local-only.tsv", "")
        write(self.root / "knowledge" / "notes.md", "# Notes\n")
        os.makedirs(str(self.root / "repos" / "demo"))
        os.makedirs(str(self.root / "journal"))

    def local(self, text, name="AGENTS.md"):
        write(self.root / name, text)
        return rulecheck.check_work_folder(self.root)[1]

    def kinds(self, report):
        return [(f.path, f.line, f.kind, f.text) for f in report.findings]


class LocalRulesTest(Fixture):
    def test_a_clean_file_has_no_findings(self):
        report = self.local(CLEAN)
        self.assertEqual(self.kinds(report), [])
        self.assertEqual(report.silenced, [])

    def test_a_command_that_does_not_exist(self):
        report = self.local("intro\n\nRun `itm frobnicate demo` first.\n")
        self.assertEqual(self.kinds(report), [("AGENTS.md", 3, "command", "itm frobnicate")])

    def test_a_subcommand_that_does_not_exist(self):
        report = self.local("Then `itm autopilot frobnicate`.\n")
        self.assertEqual(self.kinds(report), [("AGENTS.md", 1, "command", "itm autopilot frobnicate")])

    def test_an_option_that_does_not_exist(self):
        report = self.local("Use `itm branch demo --branch feature/x --gone=1`.\n\n"
                            "```\nitm autopilot pass --no-such\n```\n")
        self.assertEqual(self.kinds(report), [("AGENTS.md", 1, "option", "itm branch --gone"),
                                              ("AGENTS.md", 4, "option", "itm autopilot pass --no-such")])

    def test_a_catalog_that_is_not_defined(self):
        report = self.local("Rows in `catalog/local-only.tsv` and in catalog/vanished.tsv.\n")
        self.assertEqual(self.kinds(report), [("AGENTS.md", 1, "catalog", "catalog/vanished.tsv")])

    def test_a_setting_that_is_not_defined(self):
        report = self.local("ITM_LOCAL_THING and ITM_UPDATE_MINUTES exist; ITM_NOT_A_SETTING does not.\n")
        self.assertEqual(self.kinds(report), [("AGENTS.md", 1, "setting", "ITM_NOT_A_SETTING")])

    def test_a_missing_path(self):
        report = self.local("Facts in `knowledge/gone.md` and `repos/demo/missing.txt`.\n")
        self.assertEqual(self.kinds(report), [("AGENTS.md", 1, "path", "knowledge/gone.md"),
                                              ("AGENTS.md", 1, "path", "repos/demo/missing.txt")])

    def test_a_broken_link_between_rule_files(self):
        write(self.root / "knowledge" / "recipes" / "a.md", "See [b](b.md) and [notes](../notes.md).\n")
        report = rulecheck.check_work_folder(self.root)[1]
        self.assertEqual(self.kinds(report), [("knowledge/recipes/a.md", 1, "link", "b.md")])

    def test_the_marker_silences_a_line_and_is_listed(self):
        report = self.local("`itm frobnicate` is announced. %s\n`itm gone`\n" % rulecheck.MARKER)
        self.assertEqual(self.kinds(report), [("AGENTS.md", 2, "command", "itm gone")])
        self.assertEqual(report.silenced, [("AGENTS.md", 1, True)])

    def test_a_marker_with_nothing_to_silence_is_listed_too(self):
        report = self.local("All in order here. %s\n" % rulecheck.MARKER)
        self.assertEqual(report.silenced, [("AGENTS.md", 1, False)])

    def test_a_command_is_read_up_to_a_shell_operator(self):
        report = self.local("`itm ci demo --log | grep -v x` and `itm read demo && head -n 5`\n\n"
                            "```\nitm ci demo --log > out.txt 2>&1\n```\n")
        self.assertEqual(self.kinds(report), [])

    def test_a_fenced_command_continued_with_a_backslash(self):
        report = self.local("```sh\nitm branch demo --branch feature/x \\\n    --task t --gone\nls -n\n```\n")
        self.assertEqual(self.kinds(report), [("AGENTS.md", 2, "option", "itm branch --gone")])

    def test_only_a_coming_marked_row_is_an_announced_command(self):
        report = self.local("An upcoming change: `itm gone`.\n")
        self.assertEqual(self.kinds(report), [("AGENTS.md", 1, "command", "itm gone")])

    def test_a_path_with_a_fragment_or_ignored_by_git(self):
        write(self.root / ".gitignore", "state/\n")
        os.makedirs(str(self.root / "state"))
        __import__("subprocess").run(["git", "init", "-q", str(self.root)], check=True)
        report = self.local("`knowledge/notes.md#top` and `state/cache.json`, made later.\n")
        self.assertEqual(self.kinds(report), [])

    def test_links_with_a_title_encoded_or_inside_code(self):
        write(self.root / "knowledge" / "a b.md", "")
        report = self.local('[t](knowledge/notes.md "Notes"), [s](knowledge/a%20b.md), '
                            '`[x](nowhere.md)`, [r](/abs.md) and [g](knowledge/gone.md "G")\n')
        self.assertEqual(self.kinds(report), [("AGENTS.md", 1, "link", "knowledge/gone.md")])


class BaseRulesTest(Fixture):
    def test_base_rules_are_read_without_paths(self):
        write(self.root / ".itm" / "rules" / "AGENTS.md",
              "`journal/nowhere/` is any work folder's. `itm gone` and [x](flows/none.md) are not.\n")
        base, _ = rulecheck.check_work_folder(self.root)
        self.assertEqual(self.kinds(base), [(".itm/rules/AGENTS.md", 1, "command", "itm gone"),
                                            (".itm/rules/AGENTS.md", 1, "link", "flows/none.md")])

    def test_a_base_rule_links_only_inside_the_rules(self):
        folder = self.root / "rules"
        write(folder / "AGENTS.md", "[out](../outside.md)\n")
        write(self.root / "outside.md", "")
        report = rulecheck.check_base(str(folder))
        self.assertEqual(self.kinds(report), [("AGENTS.md", 1, "link", "../outside.md")])

    def test_a_coming_command_is_not_a_finding(self):
        folder = self.root / "rules"
        write(folder / "AGENTS.md", "| `itm someday` | later | coming (#1) |\n")
        self.assertEqual(self.kinds(rulecheck.check_base(str(folder))), [])


class DoctorRulesTest(Fixture):
    def doctor(self, **flags):
        out = io.StringIO()
        with mock.patch.object(config, "require_root", lambda: self.root), redirect_stdout(out):
            code = doctor.execute(Namespace(summary=False, fix=False, rules=True, **flags))
        return code, out.getvalue()

    def test_findings_are_a_report_that_does_not_fail(self):
        write(self.root / "AGENTS.md", "`itm gone`\n`itm frobnicate` %s\n" % rulecheck.MARKER)
        code, out = self.doctor()
        self.assertEqual(code, 0, out)
        self.assertIn("AGENTS.md:1: command not found: itm gone", out)
        self.assertIn("AGENTS.md:2: silenced with %s" % rulecheck.MARKER, out)
        self.assertIn("1 reference(s) no longer resolve", out)

    def test_in_order(self):
        write(self.root / "AGENTS.md", CLEAN)
        code, out = self.doctor()
        self.assertEqual(code, 0, out)
        self.assertIn("Every reference resolves.", out)

    def test_the_full_report_counts_them_in_one_line(self):
        write(self.root / "AGENTS.md", "`itm gone`\n")
        report = doctor.Report(summary=True)
        with redirect_stdout(io.StringIO()) as out:
            doctor.check_rules(report, self.root)
        self.assertEqual(report.attention, 0)
        self.assertIn("1 reference(s) in the rules no longer resolve: itm doctor --rules", out.getvalue())
        self.assertNotIn("in order", out.getvalue())


if __name__ == "__main__":
    unittest.main()
