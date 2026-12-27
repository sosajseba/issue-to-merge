"""The base rules shipped in the package: every command they name exists or
is marked as coming, their links resolve, and they ship with the package."""
import fnmatch
import os
import re
import unittest

from issue_to_merge import rulecheck
from issue_to_merge.cli import COMMANDS
from issue_to_merge.commands.init import RULES_SOURCE, rule_files

from .helpers import ROOT

# A row of the Commands table of the base AGENTS.md:
#   | `itm <name>` | what for | available |  or  | ... | coming (#<n>) |
ROW = re.compile(r"^\| `itm ([a-z][a-z-]*)` \|.*\| ([^|]+?) \|\s*$")
MENTION = re.compile(r"`itm ([a-z][a-z-]*)")
LINK = re.compile(r"\]\(([^)#\s]+)(#[^)]*)?\)")


def glob_matches(path, pattern):
    """Like the globs of setuptools: `*` never crosses a `/`."""
    parts, wanted = path.split("/"), pattern.split("/")
    return len(parts) == len(wanted) and all(
        fnmatch.fnmatchcase(part, want) for part, want in zip(parts, wanted))


def read(rel):
    with open(os.path.join(RULES_SOURCE, *rel.split("/")), encoding="utf-8") as handle:
        return handle.read()


def command_table():
    table = {}
    for line in read("AGENTS.md").splitlines():
        match = ROW.match(line)
        if match:
            table[match.group(1)] = match.group(2).strip()
    return table


class RulesTest(unittest.TestCase):
    def test_ships_agents_and_the_flows(self):
        self.assertEqual(rule_files(), [
            "AGENTS.md",
            "key-rules.md",
            "flows/autopilot.md",
            "flows/branches.md",
            "flows/development.md",
            "flows/improvements.md",
            "flows/models.md",
            "flows/request.md",
        ])

    def test_command_table_matches_the_cli(self):
        table = command_table()
        self.assertIn("init", table)
        for name, status in table.items():
            if name in COMMANDS:
                self.assertEqual(
                    status, "available",
                    "itm %s is available now: mark it `available` in the Commands "
                    "table of src/issue_to_merge/rules/AGENTS.md" % name)
            else:
                self.assertRegex(
                    status, r"^coming \(#\d+\)$",
                    "itm %s is not in the package: its status has to be "
                    "`coming (#<issue>)`" % name)
        for name in COMMANDS:
            self.assertIn(name, table,
                          "itm %s is missing from the Commands table of the base rules" % name)

    def test_every_command_named_is_in_the_table(self):
        table = command_table()
        for rel in rule_files():
            for name in MENTION.findall(read(rel)):
                self.assertIn(name, table, "%s names `itm %s`, which is not in the "
                                           "Commands table" % (rel, name))

    def test_relative_links_resolve(self):
        for rel in rule_files():
            base = os.path.dirname(os.path.join(RULES_SOURCE, *rel.split("/")))
            for target, _ in LINK.findall(read(rel)):
                if "://" in target:
                    continue
                path = os.path.normpath(os.path.join(base, *target.split("/")))
                self.assertTrue(os.path.isfile(path), "%s links to %s" % (rel, target))
                self.assertTrue(path.startswith(RULES_SOURCE + os.sep),
                                "%s links outside the rules: %s" % (rel, target))

    def test_no_stale_references(self):
        # What `itm doctor --rules` reports in a work folder, here it fails
        # the CI: a base rule that names a command, an option, a catalog, a
        # setting or a link that is gone.
        report = rulecheck.check_base(RULES_SOURCE)
        self.assertEqual(report.findings, [], "the base rules name what no longer exists")
        self.assertIn("`itm doctor --rules`", read("AGENTS.md").split("## The work folder learns", 1)[1])

    def test_no_leftovers_of_the_original_workspace(self):
        # The rules were ported from a workspace whose tool was `ws` and whose
        # folders had other names: none of that applies in a work folder.
        for rel in rule_files():
            text = read(rel)
            for old in ("`ws ", "./ws", "registro/", "flujos/", "catalogo/", "conocimiento/"):
                self.assertNotIn(old, text, "%s: %s" % (rel, old))

    def test_a_defect_that_escaped_to_a_merge_gets_a_retro(self):
        improvements = read("flows/improvements.md")
        self.assertIn("Five signals:", improvements)
        self.assertIn("| **Defect that escaped to a merge** |", improvements)
        self.assertIn("### The retro of a defect that escaped", improvements)
        for part in ("**The origin pull request:**", "**Why it got through:**",
                     "**The control that would have stopped it:**"):
            self.assertIn(part, improvements)
        self.assertIn("| escaped defect", improvements)
        self.assertIn("**Retro, if it came from a merge.**", read("flows/request.md"))
        revert = read("flows/autopilot.md").split("## A revert", 1)[1].split("\n## ", 1)[0]
        self.assertIn("`## Retro`", revert)
        self.assertIn("five signals", read("AGENTS.md"))

    def test_a_correction_goes_to_the_strongest_level_that_fits(self):
        improvements = read("flows/improvements.md")
        levels = improvements.split("### Where a correction goes", 1)[1].split("\n## ", 1)[0]
        order = [levels.index(name) for name in
                 ("**Code:**", "**Check:**", "**Verification:**", "**Prose:**", "**Review:**")]
        self.assertEqual(order, sorted(order), "from the strongest to the weakest")
        self.assertIn("A proposal at prose or review says why", levels)
        self.assertIn("the agent copied the mistake from", " ".join(levels.split()))
        self.assertIn("- Level: code | check | verification | prose | review", improvements)
        self.assertIn("with its level\n   (\"Where a correction goes\", below)", improvements)
        revert = read("flows/autopilot.md").split("## A revert", 1)[1].split("\n## ", 1)[0]
        self.assertIn("with its level ([improvements](improvements.md), \"Where a\n   correction goes\"",
                      revert)

    def test_gaps_found_porting_the_flows_are_covered(self):
        development = read("flows/development.md")
        branches = read("flows/branches.md")
        request = read("flows/request.md")
        # Documentation-only pull requests skip mutations and CI.
        self.assertIn("only changes documentation (`.md` or `docs/`)", development)
        # A test never writes a token-shaped literal; commit and push go apart.
        self.assertIn("builds it by concatenation", development)
        self.assertIn("`itm commit` and `itm push` go in separate calls", development)
        self.assertIn("`itm sync-main <repo> --with-changes`", development)
        self.assertIn("`itm sync-main <repo> --with-changes`", branches)
        # What collides although the issues differ.
        for part in ("Migrations with the same number", "Generated files",
                     "Infrastructure changes"):
            self.assertIn("**%s:**" % part, branches)
        # Review of a large pull request, and the second round.
        self.assertIn("worktree add --detach", request)
        self.assertIn("itm read <repo> --pr <n> --since <sha>", request)
        # Controls that act on save: in the flow and in the reviewer agent.
        self.assertIn("controls that act when something is saved", request)
        reviewer = os.path.join(ROOT, "src", "issue_to_merge", "agent_files", "claude",
                                "agents", "reviewer.md")
        with open(reviewer, encoding="utf-8") as handle:
            self.assertIn("controls that act\nwhen something is saved", handle.read())

    def test_package_data_covers_every_rule(self):
        with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as handle:
            text = handle.read()
        section = text.split("[tool.setuptools.package-data]", 1)
        self.assertEqual(len(section), 2, "pyproject.toml has no package-data section")
        patterns = re.findall(r'"(rules/[^"]+)"', section[1].split("\n[", 1)[0])
        for rel in rule_files():
            self.assertTrue(any(glob_matches("rules/" + rel, pattern) for pattern in patterns),
                            "rules/%s is not in package-data: it would not ship" % rel)


if __name__ == "__main__":
    unittest.main()
