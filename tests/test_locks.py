"""Locks between sessions: one holder at a time, released on errors, waits
only for a live holder, and stale ones are found but never deleted."""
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

    def _released_on_the_next_look(self, lock):
        """time.sleep of locks that releases the lock at the first look, as
        the holder does on its own: no thread, no timing."""
        looks = []

        def sleep(seconds):
            looks.append(seconds)
            if lock.is_dir():
                lock.rmdir()
            elif lock.exists():
                lock.unlink()

        return mock.patch.object(locks.time, "sleep", sleep), looks

    def test_an_empty_lock_whose_stat_fails_is_looked_at_again(self):
        # Issue #27: on Windows a lock being released reads empty and its stat
        # fails, so it looked old and its holder dead. It is released next.
        lock = locks.path(self.root, "demo", "instance")
        lock.parent.mkdir(parents=True)
        lock.write_text("", encoding="utf-8")
        patch, looks = self._released_on_the_next_look(lock)
        for wait in (0, 30):
            lock.write_text("", encoding="utf-8")
            looks.clear()
            with patch, mock.patch.object(locks, "_fresh", return_value=False):
                with locks.take(self.root, "demo", "instance", wait=wait):
                    self.assertTrue(locks.held(self.root, "demo", "instance").startswith("process %d," % os.getpid()))
            self.assertEqual(looks, [locks.FRESH_STEP])

    def test_a_half_written_lock_is_looked_at_again(self):
        # Read between the creation and the end of the write: the pid may be
        # cut, and the cut one may be dead.
        lock = locks.path(self.root, "demo", "instance")
        lock.parent.mkdir(parents=True)
        lock.write_text("process %d" % dead_pid(), encoding="utf-8")
        old = time.time() - 60
        os.utime(str(lock), (old, old))
        patch, looks = self._released_on_the_next_look(lock)
        with patch:
            with locks.take(self.root, "demo", "instance", wait=30):
                pass
        self.assertEqual(looks, [locks.FRESH_STEP])

    def test_a_lock_unreadable_while_it_is_released_is_looked_at_again(self):
        # On Windows a file being deleted cannot be read either.
        lock = locks.path(self.root, "demo", "instance")
        lock.mkdir(parents=True)
        patch, looks = self._released_on_the_next_look(lock)
        with patch:
            with locks.take(self.root, "demo", "instance"):
                pass
        self.assertEqual(looks, [locks.FRESH_STEP])

    def test_a_lock_released_and_created_again_gets_a_new_grace(self):
        # Seen empty, released, and created again by another one later than
        # FRESH: that new one has not written its process yet either.
        lock = locks.path(self.root, "demo", "instance")
        lock.parent.mkdir(parents=True)
        lock.write_text("", encoding="utf-8")
        clock = [0.0]
        texts = iter(["no data", None, "no data"])

        def sleep(seconds):
            clock[0] += locks.FRESH + 1
            if clock[0] > 2 * (locks.FRESH + 1):
                lock.unlink()

        with mock.patch.object(locks.time, "sleep", sleep), \
                mock.patch.object(locks.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(locks, "_fresh", return_value=False), \
                mock.patch.object(locks, "held", lambda *a, **k: next(texts)):
            with locks.take(self.root, "demo", "instance", wait=30):
                pass

    def test_a_holder_that_releases_and_ends_after_the_read_is_not_dead(self):
        # The text was whole, but before its process was looked at, the holder
        # released the lock and ended (CI run 44, windows-latest / 3.8).
        lock = locks.path(self.root, "demo", "instance")
        lock.parent.mkdir(parents=True)
        for wait in (0, 30):
            lock.write_text("process %d, since now" % dead_pid(), encoding="utf-8")
            reads = []
            real_held = locks.held

            def held(*args, **kwargs):
                text = real_held(*args, **kwargs)
                reads.append(text)
                if len(reads) == 1:
                    lock.unlink()  # it ends right after this read
                return text

            with mock.patch.object(locks, "held", held):
                with locks.take(self.root, "demo", "instance", wait=wait):
                    pass
            self.assertEqual(reads[1], None)

    def test_a_holder_that_ends_while_it_is_looked_at_is_not_dead(self):
        # Alive when it was asked, then it released the lock and ended (CI
        # run 47, windows-latest / 3.8): asking again would find it dead.
        lock = locks.path(self.root, "demo", "instance")
        lock.parent.mkdir(parents=True)
        lock.write_text("process %d, since now" % os.getpid(), encoding="utf-8")
        answers = []

        def alive(pid):
            answers.append(pid)
            if len(answers) == 1:
                return True
            return False  # it ended after the first answer

        def sleep(seconds):
            if lock.exists():
                lock.unlink()  # it released the lock before it ended

        with mock.patch.object(locks, "process_alive", alive), mock.patch.object(locks.time, "sleep", sleep), \
                mock.patch("issue_to_merge.locks.info"):
            with locks.take(self.root, "demo", "instance", wait=30):
                pass
        self.assertEqual(len(answers), 1)

    def test_a_lock_from_the_future_is_not_fresh(self):
        lock = locks.path(self.root, "demo", "instance")
        lock.parent.mkdir(parents=True)
        lock.write_text("", encoding="utf-8")
        later = time.time() + 3600
        os.utime(str(lock), (later, later))
        self.assertFalse(locks._fresh(lock))

    def test_an_empty_lock_is_taken_as_abandoned_only_after_the_grace(self):
        lock = locks.path(self.root, "demo", "mutate")
        lock.parent.mkdir(parents=True)
        lock.write_text("", encoding="utf-8")
        old = time.time() - 60
        os.utime(str(lock), (old, old))
        start = time.monotonic()
        with self.assertRaises(ItmError) as caught:
            with locks.take(self.root, "demo", "mutate", wait=30):
                pass
        self.assertGreaterEqual(time.monotonic() - start, locks.FRESH)
        self.assertIn("Not waiting", str(caught.exception))
        self.assertTrue(lock.exists(), "a stale lock is never deleted on its own")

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

    def test_a_release_waits_for_a_reader_that_has_the_lock_open(self):
        # On Windows a file another process has open cannot be deleted: one
        # who waits may be reading the lock right when its holder releases it.
        lock = locks.path(self.root, "demo", "instance")
        with locks.take(self.root, "demo", "instance"):
            reader = open(str(lock), encoding="utf-8")
            self.addCleanup(reader.close)
            closer = threading.Timer(0.5, reader.close)
            closer.start()
        closer.join()
        self.assertFalse(lock.exists())

    def test_takers_at_the_same_time_never_leave_the_lock_behind(self):
        # Several processes take and release the same lock while the others
        # wait reading it: on Windows a release used to fail on a reader and
        # leave the lock with a dead process (#60).
        script = ("import sys\nfrom issue_to_merge import locks\nlocks.WAIT_STEP = 0.01\n"
                  "for _ in range(25):\n"
                  "    with locks.take(sys.argv[1], 'demo', 'instance', wait=120):\n"
                  "        pass\n")
        env = dict(os.environ, PYTHONPATH=SRC)
        procs = [subprocess.Popen([sys.executable, "-c", script, str(self.root)], env=env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                 for _ in range(6)]
        for proc in procs:
            out, err = proc.communicate(timeout=300)
            self.assertEqual(proc.returncode, 0, (out + err).decode("utf-8", "replace"))
        self.assertFalse(locks.path(self.root, "demo", "instance").exists())

    def test_a_release_that_cannot_delete_the_lock_says_so(self):
        lock = locks.path(self.root, "demo", "instance")
        refused = PermissionError(13, "in use by another process")
        with mock.patch.object(locks, "RELEASE", 0.2), \
                mock.patch("pathlib.Path.unlink", side_effect=refused) as unlink, \
                mock.patch.object(locks, "warn") as warned:
            with locks.take(self.root, "demo", "instance"):
                pass
        self.assertGreater(unlink.call_count, 1)
        warned.assert_called_once()
        self.assertIn(str(lock), warned.call_args[0][0])
        self.assertIn("in use by another process", warned.call_args[0][0])

    def test_a_release_does_not_retry_an_error_that_is_not_a_sharing_violation(self):
        refused = OSError(5, "input/output error")
        with mock.patch("pathlib.Path.unlink", side_effect=refused) as unlink, \
                mock.patch.object(locks, "warn") as warned:
            with locks.take(self.root, "demo", "instance"):
                pass
        self.assertEqual(unlink.call_count, 1)
        warned.assert_called_once()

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
