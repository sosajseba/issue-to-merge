"""The demo of the README (docs/demo/demo.py): it runs the real circuit, the
controls stop what they have to stop, and the SVG in the repository is the
one the current tool draws."""
import importlib.util
import sys
import unittest
from pathlib import Path

from .gitfixtures import needs_git

SCRIPT = Path(__file__).resolve().parents[1] / "docs" / "demo" / "demo.py"


def load():
    spec = importlib.util.spec_from_file_location("itm_demo", str(SCRIPT))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@needs_git
class DemoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = load()
        cls.steps, cls.codes = cls.demo.record()
        cls.text = "\n".join(text for _, text in cls.steps)

    def test_each_command_ends_as_the_story_says(self):
        # branch, commit refused, commit, push, merge refused, ci, merge
        self.assertEqual(self.codes, [0, 1, 0, 0, 1, 0, 0])

    def test_the_hook_refuses_the_token_without_showing_it(self):
        self.assertIn("pre-commit refused", self.text)
        self.assertIn("content hidden", self.text)
        self.assertNotIn(self.demo.FAKE_TOKEN, self.text)

    def test_the_merge_waits_for_the_ci(self):
        self.assertIn("[NO] the run test has not finished", self.text)
        self.assertIn("[OK] every control", self.text)
        self.assertIn("pull request #8 merged into main", self.text)

    def test_nothing_of_the_machine_is_shown(self):
        self.assertNotIn(str(Path.home()), self.text)
        self.assertNotIn("itm-demo-", self.text)

    @unittest.skipIf(sys.platform == "win32", "git for Windows words a few lines differently")
    def test_the_svg_in_the_repository_is_up_to_date(self):
        with open(str(self.demo.SVG), encoding="utf-8") as f:
            committed = f.read()
        self.assertEqual(committed, self.demo.render(self.steps),
                         "the demo changed: run python docs/demo/demo.py and commit docs/demo/circuit.svg")


if __name__ == "__main__":
    unittest.main()
