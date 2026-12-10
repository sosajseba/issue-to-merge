"""tests/parallel.py, the runner of the CI: each module in its own process, and
it fails if a module fails, is cut at its limit or runs no test (#83)."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RUNNER = Path(__file__).resolve().parent / "parallel.py"

PASSES = "import unittest\nclass T(unittest.TestCase):\n    def test_one(self):\n        pass\n"
FAILS = "import unittest\nclass T(unittest.TestCase):\n    def test_broken(self):\n        self.fail('broken on purpose')\n"
CRLF = PASSES + "import sys\nsys.stdout.buffer.write(b'from the module\\r\\n')\nsys.stdout.flush()\n"
EMPTY = "import unittest\n"
HANGS = "import time, unittest\nclass T(unittest.TestCase):\n    def test_hangs(self):\n        time.sleep(120)\n"


class ParallelTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.root), ignore_errors=True)
        self.tests = self.root / "tests"
        self.tests.mkdir()
        (self.tests / "__init__.py").write_text("", encoding="utf-8")
        shutil.copy(str(RUNNER), str(self.tests / "parallel.py"))

    def module(self, name, text):
        (self.tests / (name + ".py")).write_text(text, encoding="utf-8")

    def run_it(self, *args):
        proc = subprocess.run([sys.executable, str(self.tests / "parallel.py")] + list(args), cwd=str(self.root),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=300)
        return proc.returncode, proc.stdout.decode("utf-8", "replace")

    def test_every_module_runs_and_passes(self):
        self.module("test_a", PASSES)
        self.module("test_b", CRLF)
        (self.tests / "helpers.py").write_text("raise SystemExit('not a test module')\n", encoding="utf-8")
        code, out = self.run_it("-j", "2")
        self.assertEqual(code, 0, out)
        self.assertIn("===== tests.test_a: ok", out)
        self.assertIn("===== tests.test_b: ok", out)
        self.assertNotIn("helpers", out)
        self.assertIn("from the module", out)
        self.assertNotIn("\r\r", out)
        self.assertTrue(out.rstrip().endswith("OK"), out)

    def test_a_failing_module_fails_the_run_with_its_output(self):
        self.module("test_a", PASSES)
        self.module("test_b", FAILS)
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn("===== tests.test_b: FAILED", out)
        self.assertIn("broken on purpose", out)
        self.assertIn("FAILED: tests.test_b", out)

    def test_a_module_without_tests_fails(self):
        self.module("test_a", EMPTY)
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn("tests.test_a ran no test", out)

    def test_a_hung_module_is_cut_at_its_limit(self):
        self.module("test_a", HANGS)
        self.module("test_b", PASSES)
        code, out = self.run_it("--timeout", "3")
        self.assertEqual(code, 1, out)
        self.assertIn("tests.test_a was cut after 3 s", out)
        self.assertIn("===== tests.test_b: ok", out)
        self.assertIn("FAILED: tests.test_a", out)


if __name__ == "__main__":
    unittest.main()
