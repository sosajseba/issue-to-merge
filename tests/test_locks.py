"""Locks between sessions: one holder at a time, released on errors and when
its process ends, never deleted, and a waiter that reads who holds it."""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge import locks
from issue_to_merge.base import ItmError

from .helpers import SRC

HOLD = ("import sys, time\nfrom issue_to_merge import locks\n"
        "with locks.take(sys.argv[1], 'demo', 'suite'):\n"
        "    print('taken', flush=True)\n"
        "    time.sleep(120)\n")


class LocksTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="itm-locks-"))
        self.addCleanup(shutil.rmtree, str(self.root), True)

    def holder(self):
        """Another process that holds the suite lock of demo until it is
        killed."""
        proc = subprocess.Popen([sys.executable, "-c", HOLD, str(self.root)], env=dict(os.environ, PYTHONPATH=SRC),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def end():
            if proc.poll() is None:
                proc.kill()
            proc.communicate()

        self.addCleanup(end)
        self.assertEqual(proc.stdout.readline().strip(), b"taken")
        return proc

    def test_a_second_taker_is_refused_while_the_first_holds_it(self):
        with locks.take(self.root, "demo", "mutate"):
            text = locks.held(self.root, "demo", "mutate")
            self.assertTrue(text.startswith("process %d, since " % os.getpid()), text)
            with self.assertRaises(ItmError) as caught:
                with locks.take(self.root, "demo", "mutate", what="itm commit"):
                    pass
            self.assertIn("itm commit does not run meanwhile", str(caught.exception))
            self.assertIn("process %d" % os.getpid(), str(caught.exception))
            self.assertIn(str(locks.path(self.root, "demo", "mutate")), str(caught.exception))
        self.assertIsNone(locks.held(self.root, "demo", "mutate"))

    def test_other_names_and_kinds_are_independent(self):
        with locks.take(self.root, "demo", "mutate"):
            with locks.take(self.root, "demo@3", "mutate"), locks.take(self.root, "demo", "suite"):
                pass

    def test_it_is_released_on_an_error_and_the_file_stays(self):
        with self.assertRaises(RuntimeError):
            with locks.take(self.root, "demo", "suite"):
                raise RuntimeError("boom")
        self.assertIsNone(locks.held(self.root, "demo", "suite"))
        self.assertTrue(locks.path(self.root, "demo", "suite").is_file(), "a lock is never deleted")
        with locks.take(self.root, "demo", "suite"):
            pass

    def test_names_that_could_leave_the_folder_are_refused(self):
        for name, kind in (("../x", "mutate"), ("..", "mutate"), ("a/b", "mutate"), ("demo", "Bad Kind"), ("", "suite")):
            with self.assertRaises(ItmError):
                locks.path(self.root, name, kind)

    def test_another_process_holds_it_until_it_ends_however_it_ends(self):
        proc = self.holder()
        text = locks.held(self.root, "demo", "suite")
        self.assertTrue(text.startswith("process %d, since " % proc.pid), text)
        with self.assertRaises(ItmError):
            with locks.take(self.root, "demo", "suite"):
                pass
        proc.kill()  # no release of its own: the system releases it
        proc.communicate()
        # Windows may take a moment to release the locks of a killed process.
        with mock.patch.object(locks, "WAIT_STEP", 0.05), mock.patch("issue_to_merge.locks.info"):
            with locks.take(self.root, "demo", "suite", wait=30):
                pass
        self.assertIsNone(locks.held(self.root, "demo", "suite"))

    def test_a_file_left_with_text_and_no_holder_is_free(self):
        lock = locks.path(self.root, "demo", "suite")
        lock.parent.mkdir(parents=True)
        lock.write_text("process 999999999, since yesterday", encoding="utf-8")
        self.assertIsNone(locks.held(self.root, "demo", "suite"))
        with locks.take(self.root, "demo", "suite"):
            self.assertTrue(locks.held(self.root, "demo", "suite").startswith("process %d," % os.getpid()))

    def test_waiting_for_a_holder_stops_at_the_limit(self):
        with locks.take(self.root, "demo", "suite"):
            with mock.patch.object(locks, "WAIT_STEP", 0.05), mock.patch("issue_to_merge.locks.info") as told:
                with self.assertRaises(ItmError) as caught:
                    with locks.take(self.root, "demo", "suite", wait=1):
                        pass
        self.assertIn("Waited 1 s", str(caught.exception))
        told.assert_called_once()
        self.assertIn("process %d" % os.getpid(), told.call_args[0][0])

    def test_waiting_takes_it_once_it_is_released(self):
        first = locks.take(self.root, "demo", "suite")
        first.__enter__()
        calls = []

        def release(message):
            calls.append(message)
            first.__exit__(None, None, None)

        with mock.patch.object(locks, "WAIT_STEP", 0.05), mock.patch("issue_to_merge.locks.info", release):
            with locks.take(self.root, "demo", "suite", wait=30):
                self.assertTrue(locks.held(self.root, "demo", "suite").startswith("process"))
        self.assertEqual(len(calls), 1)

    def test_a_taker_looks_again_before_refusing(self):
        # held() holds the lock for an instant to see whether it is free: a
        # taker that comes right then is not refused for it.
        real = locks._try
        answers = []

        def busy_once(fd):
            answers.append(len(answers))
            return False if len(answers) == 1 else real(fd)

        with mock.patch.object(locks, "_try", busy_once):
            with locks.take(self.root, "demo", "mutate"):
                pass
        self.assertEqual(len(answers), 2)

    def test_held_looks_again_before_saying_it_is_held(self):
        # Another held() may be holding it for an instant right then.
        real = locks._try
        answers = []

        def busy_once(fd):
            answers.append(len(answers))
            return False if len(answers) == 1 else real(fd)

        locks.folder(self.root).mkdir(parents=True)
        locks.path(self.root, "demo", "mutate").write_text("", encoding="utf-8")
        with mock.patch.object(locks, "_try", busy_once):
            self.assertIsNone(locks.held(self.root, "demo", "mutate"))
        self.assertEqual(len(answers), 2)

    def test_a_lock_that_cannot_be_written_is_released_and_said(self):
        with mock.patch.object(locks, "_write", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(ItmError) as caught:
                with locks.take(self.root, "demo", "mutate"):
                    self.fail("the block does not run")
        self.assertIn("could not be written: No space left on device", str(caught.exception))
        self.assertIsNone(locks.held(self.root, "demo", "mutate"))

    def test_a_lock_that_cannot_be_opened_counts_as_held_and_is_not_waited_for(self):
        lock = locks.path(self.root, "demo", "mutate")
        lock.mkdir(parents=True)  # a folder where the lock file goes
        self.assertTrue(locks.held(self.root, "demo", "mutate").startswith("unreadable"))
        for wait in (0, 30):
            start = time.monotonic()
            with self.assertRaises(ItmError) as caught:
                with locks.take(self.root, "demo", "mutate", wait=wait):
                    pass
            self.assertLess(time.monotonic() - start, 5)
            self.assertIn("could not be opened", str(caught.exception))

    def test_a_reader_that_has_the_lock_open_does_not_keep_it(self):
        # On Windows a file another process has open could not be deleted, and
        # the lock stayed behind (#60): one who waits reads it while it is held.
        lock = locks.path(self.root, "demo", "instance")
        with locks.take(self.root, "demo", "instance"):
            reader = open(str(lock), encoding="utf-8")
            self.addCleanup(reader.close)
            self.assertTrue(reader.read().startswith("process %d" % os.getpid()))
            closer = threading.Timer(0.5, reader.close)
            closer.start()
        self.assertIsNone(locks.held(self.root, "demo", "instance"))
        closer.join()
        with locks.take(self.root, "demo", "instance"):
            pass

    def test_takers_at_the_same_time_never_leave_the_lock_behind(self):
        # Several processes take and release the same lock while the others
        # wait reading it: on Windows a release used to fail on a reader and
        # leave the lock with a dead process (#60), and a taker found the lock
        # being deleted and took it for a folder it could not write. held()
        # on its own lock looks again for PROBE seconds: at 0.5 s, the 150
        # turns took more than a minute (#83).
        script = ("import sys\nfrom issue_to_merge import locks\nlocks.WAIT_STEP = 0.01\nlocks.PROBE = 0.05\n"
                  "for _ in range(25):\n"
                  "    with locks.take(sys.argv[1], 'demo', 'instance', wait=120):\n"
                  "        locks.held(sys.argv[1], 'demo', 'instance')\n")
        env = dict(os.environ, PYTHONPATH=SRC)
        procs = [subprocess.Popen([sys.executable, "-c", script, str(self.root)], env=env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                 for _ in range(6)]
        for proc in procs:
            out, err = proc.communicate(timeout=300)
            self.assertEqual(proc.returncode, 0, (out + err).decode("utf-8", "replace"))
        self.assertIsNone(locks.held(self.root, "demo", "instance"))

    def test_taken_lists_the_locks_held_now_only(self):
        folder = locks.folder(self.root)
        folder.mkdir(parents=True)
        (folder / "mutate-left.lock").write_text("process 999999999, since then", encoding="utf-8")
        with locks.take(self.root, "demo", "suite"):
            found = locks.taken(self.root)
        self.assertEqual([path.name for path, _ in found], ["suite-demo.lock"])
        self.assertTrue(found[0][1].startswith("process %d," % os.getpid()))
        self.assertEqual(locks.taken(self.root), [])

    def test_taken_without_a_folder_is_empty(self):
        self.assertEqual(locks.taken(self.root), [])

    def test_wait_seconds(self):
        self.assertEqual(locks.wait_seconds("30"), 30)
        for bad in ("0", "-1", "x", "1.5"):
            with self.assertRaises(argparse.ArgumentTypeError):
                locks.wait_seconds(bad)


if __name__ == "__main__":
    unittest.main()
