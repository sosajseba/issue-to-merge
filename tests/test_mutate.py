"""itm mutate on a temporary folder with a Python module and its test: a
mutation the test catches, an equivalent one, one that does not compile and
one that hangs, and in every case the file comes back byte for byte. Also: a
spec that does not apply touches nothing, a test that does not pass unmutated
stops before mutating, the lock refuses a second run, and an all-red run is
recorded for itm merge only with everything committed."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from issue_to_merge.base import ItmError
from issue_to_merge.commands import mutate
from issue_to_merge.commands.mutate import (lock, classify, new_output, not_recorded_warning, read_spec, run,
                                            run_test, without_cache)

from .helpers import run_itm, write

SUM = "def add(a, b):\n    return a + b\n"
# The test exits with 1 if the sum is wrong; the message is what itm has to show.
TEST = "import calc\nassert calc.add(2, 3) == 5, 'the sum of 2 and 3 gave something else'\n"
PY = '"%s"' % sys.executable


def tests(**extra):
    return {"py": dict({"folder": ".", "command": PY + " test_calc.py"}, **extra)}


def mutation(name, original, mutated, path="calc.py"):
    return {"name": name, "file": path, "original": original, "mutated": mutated, "test": "py"}


def quiet(_message=""):
    pass


def git(*args):
    subprocess.run(["git"] + [str(a) for a in args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def init_repo(path):
    git("init", "-q", path)
    git("-C", path, "checkout", "-q", "-b", "feature/x")
    git("-C", path, "config", "user.email", "tester@example.invalid")
    git("-C", path, "config", "user.name", "Tester")
    git("-C", path, "config", "commit.gpgsign", "false")


class _Case(unittest.TestCase):
    def setUp(self):
        # Without PYTHONDONTWRITEBYTECODE, as on a machine that does not set it:
        # with it Python writes no bytecode and the stale .pyc problem hides.
        saved = os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
        if saved is not None:
            self.addCleanup(os.environ.__setitem__, "PYTHONDONTWRITEBYTECODE", saved)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = os.path.realpath(self.tmp.name)
        # The root of the "repo" is a subfolder: what is outside exists, and is not touched.
        self.root = os.path.join(self.base, "repo")
        write(os.path.join(self.root, "calc.py"), SUM)
        write(os.path.join(self.root, "test_calc.py"), TEST)
        write(os.path.join(self.base, "other.py"), "x = 1\n")
        self.before = self.read("calc.py")

    def read(self, name):
        with open(os.path.join(self.root, name), "rb") as handle:
            return handle.read()

    def put(self, name, data):
        with open(os.path.join(self.root, name), "wb") as handle:
            handle.write(data)


class ClassifyTest(_Case):
    def test_classification_and_restore(self):
        spec = {"tests": tests(), "mutations": [
            mutation("subtraction", "return a + b", "return a - b"),
            mutation("equivalent", "return a + b", "return b + a"),
            mutation("no compile", "return a + b", "return a +"),
        ]}
        lines = []
        results = run(self.root, spec, limit=60, show=lines.append)
        states = {r["name"]: r["state"] for r in results}
        self.assertEqual(states, {"subtraction": "RED", "equivalent": "GREEN", "no compile": "NO COMPILE"}, lines)
        reason = next(r["lines"] for r in results if r["name"] == "subtraction")
        self.assertTrue(any("the sum of 2 and 3 gave something else" in l for l in reason), reason)
        self.assertIn("  equivalent (GREEN)", lines)
        self.assertTrue(any("Not caught" in l for l in lines))
        self.assertEqual(self.read("calc.py"), self.before)
        self.assertEqual(lines.count("Unmutated, the test py passes."), 1)
        self.assertEqual(lines[0], "Unmutated, the test py passes.")
        # A RED takes one line, with its first reason.
        self.assertTrue(any(l.startswith("== subtraction: RED (") and "gave something else" in l for l in lines))
        self.assertFalse(any(l.startswith("      ") and "the sum of 2" in l for l in lines))

    def test_the_whole_output_goes_to_the_file_and_with_full_to_the_screen(self):
        spec = {"tests": tests(), "mutations": [mutation("subtraction", "return a + b", "return a - b"),
                                                mutation("equivalent", "return a + b", "return b + a")]}
        saved = []
        run(self.root, spec, limit=60, show=quiet, save=lambda t, s: saved.append((t, s)))
        self.assertEqual([t for t, _ in saved], ["unmutated: test py", "subtraction: RED", "equivalent: GREEN"])
        self.assertIn("Traceback", saved[1][1])
        lines = []
        run(self.root, spec, limit=60, show=lines.append, full=True)
        self.assertTrue(any(l.startswith("      | ") and "Traceback" in l for l in lines))
        self.assertIn("== subtraction: RED", lines)

    def test_output_files_are_capped(self):
        folder = os.path.join(self.base, "outputs")
        for _ in range(mutate.KEPT_OUTPUTS + 3):
            path, handle = new_output(folder)
            handle.write("x\n")
            handle.close()
        kept = [n for n in os.listdir(folder) if n.endswith(".log")]
        self.assertEqual(len(kept), mutate.KEPT_OUTPUTS)
        self.assertIn(os.path.basename(path), kept)

    def test_build_failures_are_no_compile(self):
        for message in ("Error: Process from config.webServer was not able to start. Exit code: 2",
                        "src/page.ts(12,7): error TS6133: 'x' is declared but its value is never read.",
                        "src/page.ts:12:7 - error TS6133: 'x' is declared but its value is never read."):
            self.assertEqual(classify(1, "[WebServer] > tsc -b\n" + message + "\n", False), "NO COMPILE", message)
        self.assertEqual(classify(1, "  1 failed\n    Error: expect(locator).toBeVisible() failed\n", False), "RED")
        self.assertEqual(classify(0, "[WebServer] (!) Some chunks are larger than 500 kB.\n  3 passed\n", False), "GREEN")
        self.assertEqual(classify(None, "", True), "HUNG")

    def test_no_compile_marks_of_the_spec_replace_the_default(self):
        spec = {"tests": tests(no_compile=[]), "mutations": [mutation("no compile", "return a + b", "return a +")]}
        self.assertEqual(run(self.root, spec, limit=60, show=quiet)[0]["state"], "RED")
        spec = {"tests": tests(no_compile=["gave something else"]),
                "mutations": [mutation("subtraction", "return a + b", "return a - b")]}
        self.assertEqual(run(self.root, spec, limit=60, show=quiet)[0]["state"], "NO COMPILE")

    def test_a_hung_test_is_cut_at_the_limit(self):
        spec = {"tests": tests(), "mutations": [mutation("loop", "return a + b", "while True:\n        pass")]}
        start = time.monotonic()
        self.assertEqual(run(self.root, spec, limit=3, show=quiet)[0]["state"], "HUNG")
        self.assertLess(time.monotonic() - start, 30)
        self.assertEqual(self.read("calc.py"), self.before)

    def test_a_test_not_used_by_any_mutation_does_not_run(self):
        spec = {"tests": dict(tests(), broken={"folder": ".", "command": "no-such-command-of-itm-mutate"}),
                "mutations": [mutation("subtraction", "return a + b", "return a - b")]}
        self.assertEqual(run(self.root, spec, limit=60, show=quiet)[0]["state"], "RED")


class BaselineTest(_Case):
    def test_a_test_that_does_not_pass_unmutated_stops_everything(self):
        write(os.path.join(self.root, "test_bad.py"), TEST.replace("== 5", "== 6"))
        write(os.path.join(self.root, "test_slow.py"), "import time\ntime.sleep(60)\n")
        # Failing after a few seconds: on a slow runner, starting the test can
        # take that long, and the reason still has to come out.
        write(os.path.join(self.root, "test_late_bad.py"), "import time\ntime.sleep(4)\n" + TEST.replace("== 5", "== 6"))
        # The limit is only short where it is what is checked (a test that
        # never ends); elsewhere it has ample margin.
        for name, command, reason, limit in (
            ("a command that does not start", "no-such-command-of-itm-mutate", "no-such-command-of-itm-mutate", 60),
            ("a test that was already failing", PY + " test_bad.py", "the sum of 2 and 3 gave something else", 60),
            ("a failing test slow to start", PY + " test_late_bad.py", "the sum of 2 and 3 gave something else", 60),
            ("a test that does not finish", PY + " test_slow.py", "did not finish in 3 seconds", 3),
        ):
            spec = {"tests": {"py": {"folder": ".", "command": command}},
                    "mutations": [mutation("subtraction", "return a + b", "return a - b")]}
            lines = []
            with self.assertRaises(ItmError, msg=name) as caught:
                run(self.root, spec, limit=limit, show=lines.append)
            self.assertIn("No mutation was run", str(caught.exception))
            self.assertIn(reason, str(caught.exception))
            self.assertFalse(any(l.startswith("== ") for l in lines), name)
            self.assertEqual(self.read("calc.py"), self.before, name)

    def test_python_bytecode_does_not_hide_a_mutation(self):
        """A mutation of the same size and the same second does not run with
        the .pyc of the previous run, and the repo gets no __pycache__."""
        folder = os.path.join(self.base, "pyc")
        write(os.path.join(folder, "calc.py"), SUM)
        write(os.path.join(folder, "test_calc.py"), TEST)
        command = PY + " test_calc.py"
        stamp = os.stat(os.path.join(folder, "calc.py")).st_mtime_ns
        code, out, _ = run_test(folder, command, 60)
        self.assertEqual(code, 0, out)
        write(os.path.join(folder, "calc.py"), SUM.replace("a + b", "a - b"))
        os.utime(os.path.join(folder, "calc.py"), ns=(stamp, stamp))
        code, out, _ = run_test(folder, command, 60)
        self.assertNotIn(code, (0, None))
        self.assertIn("the sum of 2 and 3", out)
        self.assertFalse(os.path.exists(os.path.join(folder, "__pycache__")))
        _, out, _ = run_test(folder, PY + ' -c "import sys; print(sys.pycache_prefix)"', 60)
        self.assertTrue(out.strip())
        self.assertFalse(os.path.exists(out.strip()))


class NewlinesTest(_Case):
    def test_crlf_file(self):
        self.put("crlf.py", b"def add(a, b):\r\n    return a + b\r\n")
        write(os.path.join(self.root, "test_crlf.py"), TEST.replace("import calc", "import crlf as calc"))
        crlf = self.read("crlf.py")
        crlf_tests = {"py": {"folder": ".", "command": PY + " test_crlf.py"}}
        spec = {"tests": crlf_tests, "mutations": [mutation("two lines", "def add(a, b):\n    return a + b",
                                                            "def add(a, b):\n    return a * b", "crlf.py")]}
        self.assertEqual(run(self.root, spec, limit=60, show=quiet)[0]["state"], "RED")
        self.assertEqual(self.read("crlf.py"), crlf)
        as_is = dict(mutation("as-is in CRLF", "a + b\r\n", "a * b\r\n", "crlf.py"), newlines="as-is")
        self.assertEqual(run(self.root, {"tests": crlf_tests, "mutations": [as_is]}, limit=60, show=quiet)[0]["state"],
                         "RED")
        without_cr = dict(mutation("as-is without CRLF", "a + b\n", "a * b\n", "crlf.py"), newlines="as-is")
        with self.assertRaisesRegex(ItmError, "appears 0 times"):
            run(self.root, {"tests": crlf_tests, "mutations": [without_cr]}, limit=60, show=quiet)

    def test_a_newline_change_in_a_lf_file(self):
        # A test that looks at line endings: it fails if lf.py has a CRLF.
        self.put("lf.py", b"import os\nx = 1\n")
        write(os.path.join(self.root, "test_lf.py"),
              "import sys\nsys.exit(1 if b'\\r\\n' in open('lf.py', 'rb').read() else 0)\n")
        lf = self.read("lf.py")
        to_crlf = mutation("to crlf", "import os\n", "import os\r\n", "lf.py")
        lf_tests = {"py": {"folder": ".", "command": PY + " test_lf.py"}}
        lines = []
        results = run(self.root, {"tests": lf_tests, "mutations": [to_crlf]}, limit=60, show=lines.append)
        self.assertEqual(results[0]["state"], "NO CHANGE")
        self.assertTrue(any("NO CHANGE" in l and "as-is" in l for l in lines), lines)
        self.assertTrue(any("1 do not change" in l for l in lines), lines)
        self.assertFalse(any(l.startswith("Unmutated") for l in lines), lines)
        results = run(self.root, {"tests": lf_tests, "mutations": [dict(to_crlf, newlines="as-is")]},
                      limit=60, show=quiet)
        self.assertEqual(results[0]["state"], "RED")
        self.assertEqual(self.read("lf.py"), lf)


class SpecTest(_Case):
    def test_a_spec_that_does_not_apply_touches_nothing(self):
        with open(os.path.join(self.base, "other.py"), "rb") as handle:
            other = handle.read()
        for name, mutations, spec_tests, reason in (
            ("an original that is not there", [mutation("absent", "return a ** b", "x")], None, "appears 0 times"),
            ("an original that is there twice", [mutation("twice", "a", "z")], None, "times in calc.py"),
            ("a file outside the repo", [mutation("outside", "x = 1", "x = 2", "../other.py")], None,
             "outside the repository"),
            ("a test folder that does not exist", [], {"py": {"folder": "missing", "command": "true"}}, "does not exist"),
        ):
            spec = {"tests": spec_tests or tests(),
                    "mutations": [mutation("subtraction", "return a + b", "return a - b")] + mutations}
            with self.assertRaises(ItmError, msg=name) as caught:
                run(self.root, spec, limit=60, show=quiet)
            self.assertIn("No mutation was run", str(caught.exception))
            self.assertIn(reason, str(caught.exception))
            self.assertEqual(self.read("calc.py"), self.before, name)
            with open(os.path.join(self.base, "other.py"), "rb") as handle:
                self.assertEqual(handle.read(), other, name)

    def test_commands_that_cmd_exe_would_split(self):
        # What happened: go test -run A|B ran "B" as another command, and the
        # unmutated run failed because of the spec, not the test.
        for name, suffix in (("a loose |", " A|B"), ("a redirection", " > out.txt"), ("a loose &", " & echo x")):
            spec = {"tests": tests(command=PY + " test_calc.py" + suffix),
                    "mutations": [mutation("subtraction", "return a + b", "return a - b")]}
            lines = []
            with self.assertRaisesRegex(ItmError, "outside double quotes", msg=name):
                run(self.root, spec, limit=60, show=lines.append)
            self.assertEqual(lines, [], name)
        for name, suffix in (("inside double quotes", ' "A|B"'), ("chained with &&", " && echo done")):
            spec = {"tests": tests(command=PY + " test_calc.py" + suffix),
                    "mutations": [mutation("subtraction", "return a + b", "return a - b")]}
            self.assertEqual(run(self.root, spec, limit=60, show=quiet)[0]["state"], "RED", name)

    def test_go_test_without_cache(self):
        for command, expected in (
            ("go test ./x/", "go test -count=1 ./x/"),
            ("cd server && go test -run X ./internal/", "cd server && go test -count=1 -run X ./internal/"),
            ("C:/go/bin/go test ./x", "C:/go/bin/go test -count=1 ./x"),
            ("go test -count=3 ./x", "go test -count=3 ./x"),
            ("npx vitest run", "npx vitest run"),
            ("mongo test", "mongo test"),
        ):
            self.assertEqual(without_cache(command)[0], expected, command)
        # A test that records its arguments: itm has to pass -count=1, unmutated
        # and mutated, and say it once.
        write(os.path.join(self.root, "test_args.py"),
              "import sys\nimport calc\nopen('args.txt', 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
              "assert calc.add(2, 3) == 5\n")
        spec = {"tests": tests(command=PY + " test_args.py go test ./x/"),
                "mutations": [mutation("subtraction", "return a + b", "return a - b")]}
        lines = []
        results = run(self.root, spec, limit=60, show=lines.append)
        with open(os.path.join(self.root, "args.txt"), encoding="utf-8") as handle:
            self.assertEqual(handle.read().splitlines(), ["go test -count=1 ./x/"] * 2)
        self.assertEqual(sum("without cache (-count=1)" in l for l in lines), 1)
        self.assertEqual(results[0]["state"], "RED")

    def test_the_spec_is_validated(self):
        path = os.path.join(self.base, "spec.json")
        for name, content in (
            ("no tests", {"mutations": [mutation("x", "a", "b")]}),
            ("no mutations", {"tests": tests()}),
            ("a test that is not defined", {"tests": tests(), "mutations": [dict(mutation("x", "a", "b"), test="other")]}),
            ("a mutation that changes nothing", {"tests": tests(), "mutations": [mutation("x", "a", "a")]}),
            ("newlines with another value", {"tests": tests(), "mutations": [dict(mutation("x", "a", "b"), newlines="crlf")]}),
            ("no_compile that is not a list of texts", {"tests": tests(no_compile=[1]), "mutations": [mutation("x", "a", "b")]}),
            ("not an object", ["x"]),
        ):
            write(path, json.dumps(content))
            with self.assertRaises(ItmError, msg=name):
                read_spec(path)
        write(path, "{ not json")
        with self.assertRaisesRegex(ItmError, "not valid JSON"):
            read_spec(path)
        write(path, json.dumps({"tests": tests(), "mutations": [mutation("ok", "return a + b", "return a - b")]}))
        self.assertEqual(read_spec(path)["mutations"][0]["name"], "ok")


class LockTest(_Case):
    """Outside a work folder the lock lives in the git folder of the copy;
    inside one it is the shared lock of .itm/locks/ (test_circuit)."""

    def path(self):
        return os.path.join(self.base, "itm", "locks", "mutate-repo.lock")

    def test_one_run_at_a_time(self):
        with lock(self.base, self.base):
            self.assertTrue(os.path.exists(self.path()))
            with self.assertRaisesRegex(ItmError, "a mutation run is changing repo"):
                with lock(self.base, self.base):
                    pass
            self.assertTrue(os.path.exists(self.path()))
        self.assertFalse(os.path.exists(self.path()))

    def test_released_after_an_error(self):
        with self.assertRaises(ItmError):
            with lock(self.base, self.base):
                raise ItmError("a failure in the middle")
        self.assertFalse(os.path.exists(self.path()))

    def test_a_stale_lock_is_reported_with_the_file_to_delete(self):
        for content in ("process 999999999, since yesterday\n", ""):
            write(self.path(), content)
            os.utime(self.path(), (1, 1))  # an empty lock that is not being taken right now
            with self.assertRaises(ItmError) as caught:
                with lock(self.base, self.base):
                    pass
            self.assertIn("no longer exists", str(caught.exception))
            self.assertIn(self.path(), str(caught.exception))
            self.assertTrue(os.path.exists(self.path()))
        os.unlink(self.path())


@unittest.skipUnless(shutil.which("git"), "no git on this machine")
class CommandTest(_Case):
    def setUp(self):
        super().setUp()
        init_repo(self.root)
        git("-C", self.root, "add", "calc.py", "test_calc.py")
        git("-C", self.root, "commit", "-q", "-m", "base")
        self.spec = os.path.join(self.base, "spec.json")
        write(self.spec, json.dumps({"tests": tests(),
                                     "mutations": [mutation("subtraction", "return a + b", "return a - b")]}))

    def recorded(self):
        result = subprocess.run(["git", "-C", self.root, "config", "--local", "branch.feature/x.itmmutated"],
                                stdout=subprocess.PIPE)
        return result.stdout.decode().strip()

    def head(self):
        return subprocess.run(["git", "-C", self.root, "rev-parse", "HEAD"],
                              stdout=subprocess.PIPE).stdout.decode().strip()

    def test_all_red_with_everything_committed_is_recorded(self):
        code, out, err = run_itm("mutate", self.spec, "--repo", self.root)
        self.assertEqual(code, 0, out + err)
        self.assertIn("== subtraction: RED", out)
        self.assertIn("recorded for itm merge", out)
        self.assertEqual(self.recorded(), self.head())
        logs = os.path.join(self.root, ".git", "itm", "outputs")
        self.assertEqual(len([n for n in os.listdir(logs) if n.endswith(".log")]), 1)
        shown = [l[len("Whole output: "):] for l in out.splitlines() if l.startswith("Whole output: ")]
        self.assertEqual(len(shown), 1, out)
        self.assertTrue(os.path.samefile(os.path.dirname(shown[0]), logs), shown)
        self.assertFalse(os.path.exists(os.path.join(self.root, ".git", "itm", "locks", "mutate-repo.lock")))

    def test_uncommitted_changes_warn_first_and_are_not_recorded(self):
        write(os.path.join(self.root, "untracked.txt"), "loose\n")
        self.assertIsNone(not_recorded_warning(self.root))
        write(os.path.join(self.root, "calc.py"), SUM.replace("a + b", "(a + b)"))
        warning = not_recorded_warning(self.root) or ""
        self.assertIn("uncommitted changes", warning)
        code, out, err = run_itm("mutate", self.spec, "--repo", self.root)
        self.assertEqual(code, 1, out + err)  # the original text is no longer there
        self.assertIn("uncommitted changes", err)
        self.assertEqual(self.recorded(), "")
        write(self.spec, json.dumps({"tests": tests(),
                                     "mutations": [mutation("subtraction", "(a + b)", "(a - b)")]}))
        code, out, err = run_itm("mutate", self.spec, "--repo", self.root)
        self.assertEqual(code, 0, out + err)
        self.assertIn("not recorded for itm merge: there are uncommitted changes", out)
        self.assertEqual(self.recorded(), "")

    def test_a_detached_head_is_not_recorded(self):
        git("-C", self.root, "checkout", "-q", "--detach")
        self.assertIn("HEAD has no branch", not_recorded_warning(self.root) or "")
        code, out, err = run_itm("mutate", self.spec, "--repo", self.root)
        self.assertEqual(code, 0, out + err)
        self.assertIn("not recorded for itm merge: HEAD has no branch", out)

    def test_a_green_mutation_exits_with_1_and_is_not_recorded(self):
        write(self.spec, json.dumps({"tests": tests(),
                                     "mutations": [mutation("equivalent", "return a + b", "return b + a")]}))
        code, out, _ = run_itm("mutate", self.spec, "--repo", self.root)
        self.assertEqual(code, 1)
        self.assertIn("equivalent (GREEN)", out)
        self.assertEqual(self.recorded(), "")

    def test_refusals(self):
        not_a_repo = os.path.join(self.base, "plain")
        os.mkdir(not_a_repo)
        code, _, err = run_itm("mutate", self.spec, "--repo", not_a_repo)
        self.assertEqual(code, 1)
        self.assertIn("not inside a git repository", err)
        code, _, err = run_itm("mutate", self.spec, "--repo", self.root, "--limit", "0")
        self.assertEqual(code, 1)
        self.assertIn("--limit", err)
        write(os.path.join(self.root, ".git", "itm", "locks", "mutate-repo.lock"), "process 999999999, since yesterday\n")
        code, out, err = run_itm("mutate", self.spec, "--repo", self.root)
        self.assertEqual(code, 1)
        self.assertIn("no longer exists", err)
        self.assertNotIn("== subtraction", out)
        self.assertEqual(self.read("calc.py"), self.before)


if __name__ == "__main__":
    unittest.main()
