import io
import os
import tempfile
import unittest
from unittest import mock

from issue_to_merge import base
from issue_to_merge.base import ItmError, is_terminal, read_text, shared_file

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


class SharedFileTest(unittest.TestCase):
    """On Windows a file another process has open for a moment is refused
    with PermissionError: it is tried again, for a while (#148)."""

    def refused(self, times):
        calls = []

        def action(value):
            calls.append(value)
            if len(calls) <= times:
                raise PermissionError(13, "Permission denied")
            return value
        return action, calls

    def windows(self, on=True):
        patchers = [mock.patch.object(base, "RETRY_SHARING", on), mock.patch.object(base, "SHARING_PAUSE", 0)]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_on_windows_a_moment_refused_is_tried_again(self):
        self.windows()
        action, calls = self.refused(2)
        self.assertEqual(shared_file(action, "x"), "x")
        self.assertEqual(len(calls), 3)

    def test_on_windows_it_gives_up_with_the_error(self):
        self.windows()
        action, calls = self.refused(base.SHARING_ATTEMPTS)
        with self.assertRaises(PermissionError):
            shared_file(action, "x")
        self.assertEqual(len(calls), base.SHARING_ATTEMPTS)

    def test_elsewhere_it_is_not_tried_again(self):
        self.windows(False)
        action, calls = self.refused(1)
        with self.assertRaises(PermissionError):
            shared_file(action, "x")
        self.assertEqual(len(calls), 1)

    def test_another_error_is_not_tried_again(self):
        self.windows()
        calls = []

        def missing():
            calls.append(1)
            raise FileNotFoundError(2, "No such file")
        with self.assertRaises(FileNotFoundError):
            shared_file(missing)
        self.assertEqual(len(calls), 1)


class IsTerminalTest(unittest.TestCase):
    """Whether a person can answer at the standard input."""

    class Fake:
        def __init__(self, tty):
            self.tty = tty

        def isatty(self):
            return self.tty

    def test_the_null_device_is_not_a_terminal(self):
        # On Windows isatty() is true for NUL: stdin from `< NUL` or
        # subprocess.DEVNULL would pass for a person.
        with open(os.devnull) as null:
            self.assertFalse(is_terminal(null))

    def test_a_stream_that_says_it_is_one_without_a_descriptor(self):
        self.assertTrue(is_terminal(self.Fake(True)))
        self.assertFalse(is_terminal(self.Fake(False)))

    def test_on_windows_a_stream_that_says_so_has_to_be_a_console(self):
        asked = []

        def console(answer):
            def check(descriptor):
                asked.append(descriptor)
                return answer
            return check

        class WithDescriptor(self.Fake):
            def fileno(self):
                return 7
        with mock.patch.object(base, "WINDOWS", True):
            with mock.patch.object(base, "windows_console", console(False)):
                self.assertFalse(is_terminal(WithDescriptor(True)))
            with mock.patch.object(base, "windows_console", console(True)):
                self.assertTrue(is_terminal(WithDescriptor(True)))
                self.assertFalse(is_terminal(WithDescriptor(False)))
                self.assertTrue(is_terminal(self.Fake(True)))
        self.assertEqual(asked, [7, 7])

    def test_elsewhere_isatty_decides(self):
        class WithDescriptor(self.Fake):
            def fileno(self):
                raise AssertionError("the descriptor is not asked for")
        with mock.patch.object(base, "WINDOWS", False):
            self.assertTrue(is_terminal(WithDescriptor(True)))

    def test_without_windows_the_console_check_says_no(self):
        if os.name == "nt":
            self.skipTest("on Windows the check can run")
        self.assertFalse(base.windows_console(0))

    def test_no_stream_or_a_closed_one_is_not_a_terminal(self):
        self.assertFalse(is_terminal(None))
        closed = io.StringIO()
        closed.close()
        self.assertFalse(is_terminal(closed))
