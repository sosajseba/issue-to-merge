"""The documentation of the autopilot names only what exists: every
`itm autopilot <subcommand>` and each of its options, and every
ITM_AUTOPILOT_* variable."""
import os
import re
import unittest

from issue_to_merge.commands.autopilot import SUBCOMMANDS

from .helpers import ROOT, SRC, run_itm

DOCS = [
    "docs/autopilot.md",
    "docs/autopilot.es.md",
    "README.md",
    "README.es.md",
    "src/issue_to_merge/rules/flows/autopilot.md",
    "src/issue_to_merge/rules/AGENTS.md",
]
SPAN = re.compile(r"`itm autopilot ([a-z_]+)([^`]*)`")
OPTION = re.compile(r"(?<![\w-])(--[a-z][a-z-]*)")
VARIABLE = re.compile(r"ITM_AUTOPILOT_[A-Z_]*[A-Z]")


def read(rel):
    with open(os.path.join(ROOT, *rel.split("/")), encoding="utf-8") as handle:
        return handle.read()


def source():
    text = []
    for folder, _, names in os.walk(SRC):
        for name in names:
            if name.endswith(".py"):
                with open(os.path.join(folder, name), encoding="utf-8") as handle:
                    text.append(handle.read())
    return "\n".join(text)


class AutopilotDocsTest(unittest.TestCase):
    def test_subcommands_and_options_exist(self):
        helps = {}
        for rel in DOCS:
            for name, rest in SPAN.findall(read(rel)):
                self.assertIn(name, SUBCOMMANDS, "%s names `itm autopilot %s`, which does not exist" % (rel, name))
                if name not in helps:
                    code, out, err = run_itm("autopilot", name, "--help")
                    self.assertEqual(code, 0, err)
                    helps[name] = out
                for option in OPTION.findall(rest):
                    self.assertIn(option, helps[name],
                                  "%s: `itm autopilot %s` has no option %s" % (rel, name, option))

    def test_variables_exist(self):
        code = source()
        # The model of each level of an agent is built from its name.
        known = set(VARIABLE.findall(code)) | {"ITM_AUTOPILOT_%s_%s" % (agent, level)
                                                for agent in ("CLAUDE", "CODEX", "GROK")
                                                for level in ("SMALL", "MEDIUM", "LARGE")}
        for rel in DOCS:
            for name in VARIABLE.findall(read(rel)):
                self.assertIn(name, known, "%s names %s, which the autopilot does not read" % (rel, name))


if __name__ == "__main__":
    unittest.main()
