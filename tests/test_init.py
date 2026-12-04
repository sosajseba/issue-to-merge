import os
import shutil
import tempfile
import unittest

from issue_to_merge.commands.init import LAYOUT, MARKER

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

    def test_defaults_to_the_current_folder(self):
        os.mkdir(self.folder)
        code, _, err = run_itm("init", cwd=self.folder)
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.isfile(self.path(MARKER)))

    def test_never_overwrites_and_fills_what_is_missing(self):
        run_itm("init", self.folder)
        with open(self.path("AGENTS.md"), "w", encoding="utf-8") as handle:
            handle.write("mine\n")
        os.remove(self.path("CLAUDE.md"))
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertIn("already initialized", out)
        self.assertIn("created  CLAUDE.md", out)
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

    def test_layout_has_no_personal_or_absolute_paths(self):
        for rel, content in LAYOUT:
            self.assertFalse(os.path.isabs(rel), rel)
            self.assertNotIn("..", rel.split("/"), rel)


if __name__ == "__main__":
    unittest.main()
