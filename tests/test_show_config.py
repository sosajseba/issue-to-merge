import os
import tempfile
import unittest

from issue_to_merge import mask

from .helpers import run_itm, write
from .test_mask import KEY, TEMPLATE


class ShowConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.template = os.path.join(self.tmp.name, ".env.example")
        self.real = os.path.join(self.tmp.name, ".env")
        write(self.template, TEMPLATE)
        write(self.real, TEMPLATE)

    def test_template_and_real_file(self):
        code, out, err = run_itm("show-config", self.template, self.real)
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith(mask.HEADER))
        parts = out.split("# --- ")
        template = next(p for p in parts if p.startswith(self.template))
        real = next(p for p in parts if p.startswith(self.real + "\n"))
        self.assertIn("(template: comments in clear)", template)
        self.assertIn("the port is 5174", template)
        self.assertNotIn("the port is 5174", real)
        self.assertNotIn(KEY, out)

    def test_stdin(self):
        code, out, _ = run_itm("show-config", "-", stdin=("APP_TOKEN=%s\nDEBUG=true\n" % KEY).encode("utf-8"))
        self.assertEqual(code, 0)
        self.assertIn("# --- stdin", out)
        self.assertIn("DEBUG=true", out)
        self.assertNotIn(KEY, out)

    def test_an_unreadable_file_stops_before_the_next_one(self):
        missing = os.path.join(self.tmp.name, "missing.env")
        code, out, err = run_itm("show-config", missing, self.real)
        self.assertEqual(code, 1)
        self.assertIn("could not be read", err)
        self.assertNotIn(self.real, out)
        self.assertNotIn(KEY, out + err)


if __name__ == "__main__":
    unittest.main()
