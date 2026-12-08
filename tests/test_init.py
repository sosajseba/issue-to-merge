import os
import shutil
import tempfile
import unittest

from issue_to_merge import __version__
from issue_to_merge.commands.init import LAYOUT, MARKER, RULES_REF, RULES_SOURCE, rule_files

from .helpers import run_itm


class InitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = os.path.join(self.tmp, "work")

    def path(self, rel):
        return os.path.join(self.folder, *rel.split("/"))

    def test_creates_the_whole_layout(self):
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertIn("Work folder created", out)
        for rel, content in LAYOUT:
            if content is None:
                self.assertTrue(os.path.isdir(self.path(rel)), rel)
            else:
                with open(self.path(rel), encoding="utf-8", newline="") as handle:
                    self.assertEqual(handle.read(), content, rel)

    def test_writes_the_issue_template_and_keeps_an_edited_one(self):
        run_itm("init", self.folder)
        template = self.read("knowledge/issue-template.md")
        for heading in ("## What happens today", "## What should happen", "## Acceptance criteria",
                        "## Out of scope", "## Depends on", "## Zone"):
            self.assertIn(heading, template)
        with open(self.path("knowledge/issue-template.md"), "w", encoding="utf-8", newline="") as handle:
            handle.write("my template\n")
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read("knowledge/issue-template.md"), "my template\n")
        self.assertIn("kept     knowledge/issue-template.md", out)

    def test_issue_template_headings_are_the_ones_the_autopilot_reads(self):
        from issue_to_merge.autopilot import settings as autopilot_settings
        from issue_to_merge.commands.issue import CRITERIA, has_criteria
        template = dict(LAYOUT)["knowledge/issue-template.md"]
        block = template.split("```markdown\n")[1].split("```")[0]
        self.assertTrue(has_criteria(block))
        self.assertIn("## " + CRITERIA[0], block)
        self.assertIn("## " + autopilot_settings.DEPENDS_HEADING, block)
        self.assertIn("## " + autopilot_settings.ZONE_HEADING, block)

    def test_flow_points_to_the_issue_template(self):
        with open(os.path.join(RULES_SOURCE, "flows", "improvements.md"), encoding="utf-8") as handle:
            flow = handle.read()
        self.assertIn("knowledge/issue-template.md", flow)
        self.assertIn("`manual` and why", flow)

    def test_defaults_to_the_current_folder(self):
        os.mkdir(self.folder)
        code, _, err = run_itm("init", cwd=self.folder)
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.isfile(self.path(MARKER)))

    def test_never_overwrites_and_fills_what_is_missing(self):
        run_itm("init", self.folder)
        with open(self.path("AGENTS.md"), "w", encoding="utf-8") as handle:
            handle.write("mine\n")
        os.remove(self.path("catalog/repos.tsv"))
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertIn("already initialized", out)
        self.assertIn("created  catalog/repos.tsv", out)
        with open(self.path("AGENTS.md"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "mine\n")

    def test_wrong_kind_stops_before_writing(self):
        os.mkdir(self.folder)
        with open(self.path("catalog"), "w", encoding="utf-8") as handle:
            handle.write("a file where a folder goes\n")
        code, _, err = run_itm("init", self.folder)
        self.assertEqual(code, 1)
        self.assertIn("catalog exists and is not a folder", err)
        self.assertEqual(os.listdir(self.folder), ["catalog"])

    def test_target_that_is_a_file_fails(self):
        with open(self.folder, "w", encoding="utf-8") as handle:
            handle.write("x\n")
        code, _, err = run_itm("init", self.folder)
        self.assertEqual(code, 1)
        self.assertIn("is not a folder", err)

    def read(self, rel):
        with open(self.path(rel), encoding="utf-8", newline="") as handle:
            return handle.read()

    def test_copies_the_base_rules(self):
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertIn("rules    .itm/rules/", out)
        for rel in rule_files():
            with open(os.path.join(RULES_SOURCE, *rel.split("/")), encoding="utf-8") as handle:
                self.assertEqual(self.read(".itm/rules/" + rel), handle.read(), rel)
        self.assertEqual(self.read(".itm/rules/VERSION"), __version__ + "\n")

    def test_local_files_point_to_the_base_rules(self):
        run_itm("init", self.folder)
        self.assertIn(RULES_REF, self.read("AGENTS.md"))
        # AGENTS.md is the only guide: no file for one agent.
        self.assertFalse(os.path.exists(self.path("CLAUDE.md")))
        self.assertTrue(os.path.isfile(self.path(RULES_REF)))
        self.assertIn(".itm/", self.read(".gitignore").splitlines())

    def test_refreshes_the_rules_and_keeps_local_files(self):
        run_itm("init", self.folder)
        with open(self.path(".itm/rules/AGENTS.md"), "w", encoding="utf-8") as handle:
            handle.write("an old version\n")
        with open(self.path(".itm/rules/VERSION"), "w", encoding="utf-8") as handle:
            handle.write("0.0.0\n")
        local = self.read("AGENTS.md") + "- my rule\n"
        with open(self.path("AGENTS.md"), "w", encoding="utf-8", newline="") as handle:
            handle.write(local)
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertNotIn("an old version", self.read(".itm/rules/AGENTS.md"))
        self.assertEqual(self.read(".itm/rules/VERSION"), __version__ + "\n")
        self.assertEqual(self.read("AGENTS.md"), local)
        self.assertNotIn("Warning", out)

    def test_warns_when_kept_files_do_not_point_to_the_rules(self):
        os.makedirs(self.folder)
        for rel in ("AGENTS.md", "CLAUDE.md"):
            with open(self.path(rel), "w", encoding="utf-8", newline="") as handle:
                handle.write("mine\n")
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertIn("Warning: AGENTS.md does not point to the base rules", out)
        # A CLAUDE.md the person has is theirs: kept, and not warned about.
        self.assertNotIn("CLAUDE.md", out)
        self.assertEqual(self.read("CLAUDE.md"), "mine\n")
        self.assertEqual(self.read("AGENTS.md"), "mine\n")

    def test_itm_that_is_a_file_stops_before_writing(self):
        os.makedirs(self.folder)
        with open(self.path(".itm"), "w", encoding="utf-8") as handle:
            handle.write("x\n")
        code, _, err = run_itm("init", self.folder)
        self.assertEqual(code, 1)
        self.assertIn(".itm exists and is not a folder", err)
        self.assertEqual(os.listdir(self.folder), [".itm"])

    def test_rule_that_is_a_folder_stops_before_writing(self):
        os.makedirs(self.path(".itm/rules/AGENTS.md"))
        code, _, err = run_itm("init", self.folder)
        self.assertEqual(code, 1)
        self.assertIn(".itm/rules/AGENTS.md exists and is not a file", err)
        self.assertEqual(sorted(os.listdir(self.folder)), [".itm"])

    def test_rules_folder_that_is_a_link_stops_before_writing(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        os.makedirs(self.path(".itm"))
        try:
            os.symlink(elsewhere, self.path(".itm/rules"), target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are not available here")
        code, _, err = run_itm("init", self.folder)
        self.assertEqual(code, 1)
        self.assertIn(".itm/rules is a symbolic link", err)
        self.assertEqual(os.listdir(elsewhere), [])

    def test_layout_has_no_personal_or_absolute_paths(self):
        for rel, content in LAYOUT:
            self.assertFalse(os.path.isabs(rel), rel)
            self.assertNotIn("..", rel.split("/"), rel)


if __name__ == "__main__":
    unittest.main()
