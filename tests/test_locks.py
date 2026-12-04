"""Locks between sessions: one holder at a time, released on errors, waits
only for a live holder, and stale ones are found but never deleted."""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge import locks
from issue_to_merge.base import ItmError


def dead_pid():
    """The pid of a process that already ended."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


class LocksTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="itm-locks-"))
        self.addCleanup(shutil.rmtree, str(self.root), True)

    def test_a_second_taker_is_refused_while_the_first_holds_it(self):
        with locks.take(self.root, "demo", "mutate"):
            text = locks.held(self.root, "demo", "mutate")
            self.assertTrue(text.startswith("process %d" % os.getpid()))
            with self.assertRaises(ItmError) as caught:
                with locks.take(self.root, "demo", "mutate", what="itm commit"):
                    pass
            self.assertIn("itm commit does not run meanwhile", str(caught.exception))
            self.assertIn(str(locks.path(self.root, "demo", "mutate")), str(caught.exception))
        self.assertIsNone(locks.held(self.root, "demo", "mutate"))

    def test_other_names_and_kinds_are_independent(self):
        with locks.take(self.root, "demo", "mutate"):
            with locks.take(self.root, "demo@3", "mutate"), locks.take(self.root, "demo", "suite"):
                pass

    def test_it_is_released_on_an_error(self):
        with self.assertRaises(RuntimeError):
            with locks.take(self.root, "demo", "suite"):
                raise RuntimeError("boom")
        self.assertIsNone(locks.held(self.root, "demo", "suite"))

    def test_names_that_could_leave_the_folder_are_refused(self):
        for name, kind in (("../x", "mutate"), ("..", "mutate"), ("a/b", "mutate"), ("demo", "Bad Kind"), ("", "suite")):
            with self.assertRaises(ItmError):
                locks.path(self.root, name, kind)

    def test_waiting_for_a_dead_holder_is_refused_at_once(self):
        lock = locks.path(self.root, "demo", "suite")
        lock.parent.mkdir(parents=True)
        lock.write_text("process %d, since then" % dead_pid(), encoding="utf-8")
        start = time.monotonic()
        with self.assertRaises(ItmError) as caught:
            with locks.take(self.root, "demo", "suite", wait=60):
                pass
        self.assertLess(time.monotonic() - start, 5)
        self.assertIn("no longer exists", str(caught.exception))
        self.assertTrue(lock.exists(), "a stale lock is never deleted on its own")

    def test_waiting_for_a_live_holder_stops_at_the_limit(self):
        lock = locks.path(self.root, "demo", "suite")
        lock.parent.mkdir(parents=True)
        lock.write_text("process %d, since now" % os.getpid(), encoding="utf-8")
        with mock.patch.object(locks, "WAIT_STEP", 0.05), mock.patch("issue_to_merge.locks.info"):
            with self.assertRaises(ItmError) as caught:
                with locks.take(self.root, "demo", "suite", wait=1):
                    pass
        self.assertIn("Waited 1 s", str(caught.exception))

    def test_waiting_takes_it_once_it_is_released(self):
        lock = locks.path(self.root, "demo", "suite")
        lock.parent.mkdir(parents=True)
        lock.write_text("process %d, since now" % os.getpid(), encoding="utf-8")
        calls = []

        def release(message):
            calls.append(message)
            lock.unlink()

        with mock.patch.object(locks, "WAIT_STEP", 0.05), mock.patch("issue_to_merge.locks.info", release):
            with locks.take(self.root, "demo", "suite", wait=30):
                self.assertTrue(locks.held(self.root, "demo", "suite").startswith("process"))
        self.assertEqual(len(calls), 1)

    def test_an_empty_old_lock_is_refused_not_waited_for(self):
        lock = locks.path(self.root, "demo", "mutate")
        lock.parent.mkdir(parents=True)
        lock.write_text("", encoding="utf-8")
        old = time.time() - 60
        os.utime(str(lock), (old, old))
        with self.assertRaises(ItmError):
            with locks.take(self.root, "demo", "mutate", wait=30):
                pass

    def test_stale_lists_dead_and_unreadable_holders_only(self):
        folder = locks.folder(self.root)
        folder.mkdir(parents=True)
        (folder / "mutate-dead.lock").write_text("process %d, since then" % dead_pid(), encoding="utf-8")
        (folder / "suite-garbage.lock").write_text("who knows", encoding="utf-8")
        (folder / "suite-live.lock").write_text("process %d, since now" % os.getpid(), encoding="utf-8")
        names = [path.name for path, _ in locks.stale(self.root)]
        self.assertEqual(names, ["mutate-dead.lock", "suite-garbage.lock"])
        self.assertTrue((folder / "mutate-dead.lock").exists())

    def test_an_unreadable_lock_counts_as_held_and_is_not_waited_for(self):
        lock = locks.path(self.root, "demo", "mutate")
        lock.mkdir(parents=True)  # a folder where the lock file goes
        self.assertIsNotNone(locks.held(self.root, "demo", "mutate"))
        for wait in (0, 30):
            with self.assertRaises(ItmError):
                with locks.take(self.root, "demo", "mutate", wait=wait):
                    pass

    def test_the_lock_of_another_holder_is_not_released(self):
        lock = locks.path(self.root, "demo", "suite")
        with locks.take(self.root, "demo", "suite"):
            # Someone deleted it as stale and another process took it.
            lock.write_text("process 1, since later", encoding="utf-8")
        self.assertEqual(lock.read_text(encoding="utf-8"), "process 1, since later")

    def test_stale_without_a_folder_is_empty(self):
        self.assertEqual(locks.stale(self.root), [])

    def test_process_alive(self):
        self.assertTrue(locks.process_alive(os.getpid()))
        self.assertFalse(locks.process_alive(dead_pid()))
        self.assertFalse(locks.process_alive(2 ** 70))

    def test_wait_seconds(self):
        self.assertEqual(locks.wait_seconds("30"), 30)
        for bad in ("0", "-1", "x", "1.5"):
            with self.assertRaises(argparse.ArgumentTypeError):
                locks.wait_seconds(bad)


if __name__ == "__main__":
    unittest.main()
