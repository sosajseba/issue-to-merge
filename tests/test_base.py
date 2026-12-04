import io
import os
import tempfile
import unittest

from issue_to_merge.base import ItmError, read_text

from .helpers import write


class ReadTextTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def test_file_without_carriage_returns_or_bom(self):
        with open(self.path("a.txt"), "wb") as handle:
            handle.write("﻿title\r\nbody ñ\r\n".encode("utf-8"))
        self.assertEqual(read_text(self.path("a.txt")), "title\nbody ñ\n")

    def test_stdin(self):
        self.assertEqual(read_text("-", stdin=io.BytesIO(b"from stdin\r\n")), "from stdin\n")

    def test_refuses_a_missing_file(self):
        with self.assertRaisesRegex(ItmError, "does not exist"):
            read_text(self.path("missing.txt"))

    def test_refuses_a_file_that_is_not_utf8(self):
        with open(self.path("latin1.txt"), "wb") as handle:
            handle.write("caña".encode("latin-1"))
        with self.assertRaisesRegex(ItmError, "not UTF-8"):
            read_text(self.path("latin1.txt"), "the message")

    def test_refuses_a_folder(self):
        with self.assertRaisesRegex(ItmError, "does not exist"):
            read_text(self.tmp.name)

    def test_refuses_stdin_that_is_not_utf8(self):
        with self.assertRaisesRegex(ItmError, "not UTF-8"):
            read_text("-", "the message", stdin=io.BytesIO(b"\xff\xfe bad"))

    def test_refuses_empty_stdin(self):
        with self.assertRaisesRegex(ItmError, "came empty: the message"):
            read_text("-", "the message", stdin=io.BytesIO(b" \r\n\t\n"))

    def test_an_empty_file_is_read(self):
        # Only the standard input is refused when empty: an empty file is a
        # file, and the caller decides what it means.
        write(self.path("empty.txt"), "")
        self.assertEqual(read_text(self.path("empty.txt")), "")


if __name__ == "__main__":
    unittest.main()
