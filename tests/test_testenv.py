"""itm test, the test environment, the suite locks and itm mutate with an
instance, end to end against the example repo of examples/instances-demo/."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import contextlib
from pathlib import Path
from unittest import mock

from issue_to_merge import locks, testenv
from issue_to_merge.base import ItmError

from .gitfixtures import GitCase, needs_git
from .helpers import SRC, run_itm, write
from .test_instances import EXAMPLE, EXAMPLE_FILES


class ReadTest(GitCase):
    def test_without_the_file_it_is_none(self):
        self.assertIsNone(testenv.read(self.root, "demo"))

    def test_key_value_lines(self):
        write(testenv.path(self.root, "demo"), "# c\n\nexport A=1\nB = 'two words'\nC=\"x\"\nD=\n")
        self.assertEqual(testenv.read(self.root, "demo"), {"A": "1", "B": "two words", "C": "x", "D": ""})

    def test_a_bad_line_is_an_error_that_does_not_show_it(self):
        write(testenv.path(self.root, "demo"), "A=1\nnot a line with-a-value\n")
        with self.assertRaises(ItmError) as caught:
            testenv.read(self.root, "demo")
        self.assertIn("Line 2", str(caught.exception))
        self.assertNotIn("with-a-value", str(caught.exception))


class SerialTest(GitCase):
    def serial(self, text):
        write(self.root / "catalog" / "serial-suites.tsv", text)

    def test_malformed_rows_fail_closed(self):
        for row in ("demo\tserver\n", "de mo\tserver\twhy\n", "demo\t../x\twhy\n", "demo\t/abs\twhy\n"):
            self.serial(row)
            with self.assertRaises(ItmError, msg=row):
                testenv.load_serial(self.root)

    def test_single_test_filters(self):
        for command in ("go test -run TestA ./x/", "go test -run=TestA ./...", "go test -run A ./a && go test -run B ./b",
                        "pytest -k test_a", "python -m pytest tests/test_a.py::test_b", "npx jest -t 'adds'",
                        "npx vitest --testNamePattern=adds", ["go", "test", "-run", "A|B", "./..."]):
            self.assertTrue(testenv.single_test(command), command)
        for command in ("go test ./...", "go test -run A ./a; go test ./b", "pytest", "npm test",
                        "python -m unittest discover", "go test -run 'A", ["go", "test", "./..."], "",
                        "pytest --deselect tests/a.py::test_b", "pytest --ignore x::y", "go test -run '' ./...", "go test -run . ./...", "pytest -k ''",
                        "npx jest -t ''", "go test -run A ./a && `go test ./b`", "go test -run A $(echo ./...)"):
            self.assertFalse(testenv.single_test(command), command)

    def test_the_folder_is_compared_as_it_really_is(self):
        self.serial("demo\tserver\tshared roles\n")
        copy = self.root / "repos" / "demo"
        (copy / "server" / "store").mkdir(parents=True)
        (copy / "web").mkdir()
        for given in ("server", "./server", "web/../server", "server/store/..", "Server" if os.name == "nt" else "server"):
            folder = testenv.relative_folder(copy, given)
            self.assertEqual(testenv.serial_reason(self.root, "demo", folder, "go test ./..."), "shared roles", given)
        self.assertEqual(testenv.serial_reason(self.root, "demo", "SERVER", "go test ./..."), "shared roles")
        with self.assertRaises(ItmError):
            testenv.relative_folder(copy, "../other")
        if os.name != "nt":
            os.symlink(str(copy / "server"), str(copy / "link"))
            self.assertEqual(testenv.relative_folder(copy, "link"), "server")

    def test_sensitive_names_are_hidden_whatever_their_length(self):
        hidden = testenv.always_hidden({"DB_PASSWORD": "abc12", "API_KEY": "k9x", "PORT": "5432", "MODE": "a"})
        self.assertEqual(sorted(hidden), ["abc12", "k9x"])

    def test_the_reason_counts_in_the_folder_inside_and_above(self):
        self.serial("demo\tserver\troles of the database server are shared\n")
        reason = "roles of the database server are shared"
        self.assertEqual(testenv.serial_reason(self.root, "demo", "server", "go test ./..."), reason)
        self.assertEqual(testenv.serial_reason(self.root, "demo", "server/store", "go test ./..."), reason)
        self.assertEqual(testenv.serial_reason(self.root, "demo", ".", "go test ./..."), reason)
        self.assertIsNone(testenv.serial_reason(self.root, "demo", "web", "npm test"))
        self.assertIsNone(testenv.serial_reason(self.root, "demo", "server", "go test -run TestA ./..."))
        self.assertIsNone(testenv.serial_reason(self.root, "other", "server", "go test ./..."))


@needs_git
class EndToEndTest(GitCase):
    def setUp(self):
        super().setUp()
        self.home = self.tmp / "shared-databases"
        self.env = {"INSTANCES_DEMO_HOME": str(self.home)}
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = self.new_repo("demo")
        for rel in EXAMPLE_FILES:
            target = self.repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(EXAMPLE / rel), str(target))
        write(self.repo / "show_token.py", "import os\nprint('value is ' + os.environ['DEMO_TOKEN'])\n")
        self.git("-C", self.repo, "add", "-A")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "feat: demo app")
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "main")
        write(self.root / "catalog" / "instances.tsv", "demo\tdev.py\tDEMO_URL\n")
        self.token = "token-" + "x9" * 12
        write(testenv.path(self.root, "demo"), "DEMO_TOKEN=%s\nDEMO_DB=%s\n"
              % (self.token, (self.home / "default.sqlite").as_posix()))

    def worktree(self, n, prepare=True):
        path = self.root / "repos" / ".wt" / ("demo-%d" % n)
        self.git("-C", self.repo, "worktree", "add", "-q", "-b", "fix/%d-x" % n, path, "main")
        if prepare:
            code, out, err = self.itm("instance", "demo@%d" % n)
            self.assertEqual(code, 0, out + err)
        return path

    def itm(self, *args):
        return run_itm(*args, cwd=str(self.root), extra_env=self.env)

    def notes(self, n):
        with contextlib.closing(sqlite3.connect(str(self.home / ("instance-%d.sqlite" % n)))) as db:
            return [row[0] for row in db.execute("SELECT text FROM notes ORDER BY id")]

    def unit(self):
        return [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."]

    def test_without_the_test_environment_it_does_not_run(self):
        self.worktree(11)
        testenv.path(self.root, "demo").unlink()
        code, _, err = self.itm("test", "demo@11", "--", *self.unit())
        self.assertNotEqual(code, 0)
        self.assertIn("skipping is not passing", err)

    def test_two_worktrees_run_their_tests_at_the_same_time_each_on_its_instance(self):
        self.worktree(11)
        self.worktree(12)
        env = dict(os.environ, PYTHONPATH=SRC, **self.env)
        procs = [subprocess.Popen([sys.executable, "-m", "issue_to_merge", "test", copy, "--"] + self.unit(),
                                  cwd=str(self.root), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT) for copy in ("demo@11", "demo@12")]
        for proc in procs:
            out, _ = proc.communicate(timeout=120)
            text = out.decode("utf-8", "replace")
            self.assertEqual(proc.returncode, 0, text)
            self.assertIn("Passed (exit 0)", text)
            self.assertNotIn("skipped", text)
        self.assertEqual(self.notes(1), ["welcome to instance 1", "written by a test"])
        self.assertEqual(self.notes(2), ["welcome to instance 2", "written by a test"])
        self.assertFalse((self.home / "default.sqlite").exists())

    def test_values_never_show_on_screen_nor_in_the_file(self):
        self.worktree(11)
        code, out, err = self.itm("test", "demo@11", "--", sys.executable, "show_token.py")
        self.assertEqual(code, 0, out + err)
        self.assertNotIn(self.token, out + err)
        self.assertIn("value is <hidden>", out)
        logs = list((self.root / ".itm" / "outputs").glob("test-demo-11-*.log"))
        self.assertEqual(len(logs), 1)
        self.assertNotIn(self.token, logs[0].read_text(encoding="utf-8"))

    def test_a_failure_shows_what_leads_to_it(self):
        self.worktree(11)
        write(self.root / "repos" / ".wt" / "demo-11" / "fails.py",
              "print('setting up')\nraise AssertionError('expected 2 notes')\n")
        code, out, _ = self.itm("test", "demo@11", "--", sys.executable, "fails.py")
        self.assertNotEqual(code, 0)
        self.assertIn("What leads to the error:", out)
        self.assertIn("AssertionError: expected 2 notes", out)

    def test_a_worktree_without_its_instance_and_another_instance_are_refused(self):
        self.worktree(11, prepare=False)
        code, _, err = self.itm("test", "demo@11", "--", *self.unit())
        self.assertNotEqual(code, 0)
        self.assertIn("has no instance", err)
        self.worktree(12)
        code, _, err = self.itm("test", "demo@12", "--instance", "3", "--", *self.unit())
        self.assertNotEqual(code, 0)
        self.assertIn("belongs to", err)

    def test_the_clone_runs_with_the_default_environment(self):
        self.home.mkdir()
        subprocess.run([sys.executable, "dev.py", "--instance", "0", "--prepare"], cwd=str(self.repo),
                       env=dict(os.environ, **self.env), stdout=subprocess.DEVNULL, check=True)
        code, out, err = self.itm("test", "demo", "--", *self.unit())
        self.assertEqual(code, 0, out + err)
        code, _, err = self.itm("test", "demo", "--instance", "1", "--", *self.unit())
        self.assertNotEqual(code, 0)
        self.assertIn("default environment", err)

    def test_one_run_per_instance(self):
        self.worktree(11)
        self.worktree(12)
        with locks.take(self.root, "demo@instance1", "suite"):
            code, _, err = self.itm("test", "demo@11", "--wait", "1", "--", *self.unit())
            self.assertNotEqual(code, 0)
            self.assertIn("Waited 1 s", err)
            code, out, err = self.itm("test", "demo@12", "--", *self.unit())
            self.assertEqual(code, 0, out + err)

    def test_a_serial_suite_refuses_a_second_whole_run_and_says_why(self):
        write(self.root / "catalog" / "serial-suites.tsv", "demo\t.\troles of the server are shared\n")
        self.worktree(11)
        with locks.take(self.root, "demo", testenv.WHOLE_KIND, reason="roles of the server are shared"):
            code, _, err = self.itm("test", "demo@11", "--", *self.unit())
        self.assertNotEqual(code, 0)
        self.assertIn("roles of the server are shared", err)
        code, out, err = self.itm("test", "demo@11", "--", *self.unit())
        self.assertEqual(code, 0, out + err)

    def test_a_short_sensitive_value_is_hidden_too(self):
        self.worktree(11)
        write(testenv.path(self.root, "demo"), "DEMO_TOKEN=zq7\nDEMO_DB=x\n")
        write(self.root / "repos" / ".wt" / "demo-11" / "show.py", "import os\nprint('value is ' + os.environ['DEMO_TOKEN'])\n")
        code, out, err = self.itm("test", "demo@11", "--", sys.executable, "show.py")
        self.assertEqual(code, 0, out + err)
        self.assertIn("value is <hidden>", out)

    def test_a_hung_command_is_stopped_at_its_limit(self):
        self.worktree(11)
        write(self.root / "repos" / ".wt" / "demo-11" / "hang.py", "import time\nprint('started', flush=True)\n"
                                                                    "time.sleep(60)\n")
        code, out, _ = self.itm("test", "demo@11", "--timeout", "2", "--", sys.executable, "hang.py")
        self.assertEqual(code, 124, out)
        self.assertIn("Stopped", out)
        self.assertIsNone(locks.held(self.root, "demo@instance1", "suite"))

    def test_a_program_in_the_work_folder_is_not_run(self):
        self.worktree(11)
        write(self.root / "notes-tool.py", "print('wrong one')\n")
        code, out, err = self.itm("test", "demo@11", "--", "notes-tool.py")
        self.assertNotIn("wrong one", out + err)
        self.assertNotEqual(code, 0)

    def test_the_folder_stays_inside_the_copy(self):
        self.worktree(11)
        code, _, err = self.itm("test", "demo@11", "--folder", "../..", "--", *self.unit())
        self.assertNotEqual(code, 0)
        self.assertIn("is not a folder inside", err)

    def test_mutate_runs_against_the_copys_instance(self):
        path = self.worktree(11)
        spec = self.tmp / "spec.json"
        write(spec, json.dumps({
            "tests": {"notes": {"command": " ".join(['"%s"' % Path(sys.executable).as_posix(), "-m", "unittest",
                                                     "discover", "-s", "tests", "-t", "."])}},
            "mutations": [{"name": "the note is not saved", "file": "notes.py", "test": "notes",
                           "original": "(text,))", "mutated": "('other',))"}],
        }))
        code, out, err = run_itm("mutate", str(spec), "--repo", str(path), cwd=str(self.root), extra_env=self.env)
        self.assertEqual(code, 0, out + err)
        self.assertIn("against instance 1 of demo@11", out)
        self.assertIn("RED", out)
        self.assertEqual(self.notes(1)[:2], ["welcome to instance 1", "written by a test"])
        self.assertFalse((self.home / "default.sqlite").exists())

    def test_mutate_hides_the_values_in_its_output(self):
        path = self.worktree(11)
        write(path / "show_and_test.py", "import os, sys\nprint('value is ' + os.environ['DEMO_TOKEN'])\n"
                                         "import notes\nnotes.add('x')\nsys.exit(0 if notes.all_notes()[-1] == 'x' else 1)\n")
        spec = self.tmp / "spec.json"
        write(spec, json.dumps({
            "tests": {"t": {"command": '"%s" show_and_test.py' % Path(sys.executable).as_posix()}},
            "mutations": [{"name": "m", "file": "notes.py", "test": "t", "original": "(text,))",
                           "mutated": "('other',))"}]}))
        code, out, err = run_itm("mutate", str(spec), "--repo", str(path), "--full", cwd=str(self.root),
                                 extra_env=self.env)
        self.assertEqual(code, 0, out + err)
        self.assertNotIn(self.token, out + err)
        self.assertIn("value is <hidden>", out)

    def test_mutate_in_a_worktree_without_its_instance_is_refused(self):
        path = self.worktree(11, prepare=False)
        spec = self.tmp / "spec.json"
        write(spec, json.dumps({"tests": {"t": {"command": "echo ok"}},
                                "mutations": [{"name": "m", "file": "notes.py", "test": "t",
                                               "original": "(text,))", "mutated": "('other',))"}]}))
        code, _, err = run_itm("mutate", str(spec), "--repo", str(path), cwd=str(self.root), extra_env=self.env)
        self.assertNotEqual(code, 0)
        self.assertIn("has no instance", err)
