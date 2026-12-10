"""Instances of the local environment: the declarations, the reservations,
itm instance, itm seed and the cleanup, end to end against the example repo
of examples/instances-demo/ (its databases in a temporary folder)."""
import argparse
import contextlib
import unittest
import io
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest import mock

from issue_to_merge import cleanup, config, instances
from issue_to_merge.base import ItmError
from issue_to_merge.commands import doctor

from .gitfixtures import GitCase, needs_git
from .helpers import ROOT, SRC, run_itm, write

EXAMPLE = Path(ROOT) / "examples" / "instances-demo"


def db_url(password):
    """A database URL with a password, built here so that the source of the
    tests carries no literal one."""
    return "postgres://app" + ":" + password + "@127.0.0.1:5432/app_1"


def pem_block():
    dashes = "-" * 5
    return "%sBEGIN PRIVATE KEY%s\nMIIB\n%sEND PRIVATE KEY%s" % (dashes, dashes, dashes, dashes)


EXAMPLE_FILES = ("dev.py", "notes.py", "README.md", "tests/__init__.py", "tests/test_notes.py")


class DeclarationTest(GitCase):
    def declare(self, text):
        write(self.root / "catalog" / "instances.tsv", text)

    def test_without_the_file_no_repo_has_instances(self):
        self.assertEqual(instances.load(self.root), {})
        with self.assertRaises(ItmError) as caught:
            instances.declared(self.root, "demo")
        self.assertIn("has no instances", str(caught.exception))

    def test_a_valid_row(self):
        self.declare("# comment\n\ndemo\tscripts/dev.sh\tAPP_URL\nother\tdev.py\t-\n")
        table = instances.load(self.root)
        self.assertEqual(table["demo"].script, "scripts/dev.sh")
        self.assertEqual(table["demo"].url_variable, "APP_URL")
        self.assertIsNone(table["other"].url_variable)
        self.assertIsNone(table["demo"].seed_input)

    def test_several_apps_separated_by_commas_the_first_one_the_default(self):
        self.declare("demo\tdev.sh\tAPP_URL, CONSOLE_URL\none\tdev.sh\tAPP_URL\n")
        table = instances.load(self.root)
        self.assertEqual(table["demo"].url_variables, ("APP_URL", "CONSOLE_URL"))
        self.assertEqual(table["demo"].url_variable, "APP_URL")
        self.assertEqual(table["one"].url_variables, ("APP_URL",))

    def test_the_seed_input_is_an_optional_fourth_column(self):
        self.declare("a\tdev.sh\t-\tpsql\nb\tdev.py\t-\tother\nc\tdev.py\t-\n")
        table = instances.load(self.root)
        self.assertEqual(table["a"].seed_input, "psql")
        self.assertEqual(table["b"].seed_input, "other")
        self.assertIsNone(table["c"].seed_input)

    def test_malformed_rows_fail_closed(self):
        for row, fragment in [
            ("demo\tdev.sh\n", "three columns"),
            ("demo\tdev.sh\t\n", "three columns"),
            ("de mo\tdev.sh\t-\n", "not a repo name"),
            ("..\tdev.sh\t-\n", "not a repo name"),
            ("demo\t../dev.sh\t-\n", "relative path"),
            ("demo\t/bin/dev.sh\t-\n", "relative path"),
            ("demo\tC:/dev.sh\t-\n", "relative path"),
            ("demo\tscripts\\dev.sh\t-\n", "relative path"),
            ("demo\t-x.sh\t-\n", "relative path"),
            ("demo\tdev.sh\tAPP-URL\n", "not a variable name"),
            ("demo\tdev.sh\tAPP,\n", "not a variable name"),
            ("demo\tdev.sh\t,APP\n", "not a variable name"),
            ("demo\tdev.sh\tAPP,-\n", "not a variable name"),
            ("demo\tdev.sh\tAPP,CONSOLE,APP\n", "repeated"),
            ("demo\tdev.sh\t-\ndemo\tdev.py\t-\n", "already declared"),
            ("demo\tdev.sh\t-\tsqlite\n", "psql or other"),
            ("demo\tdev.sh\t-\tPSQL\n", "psql or other"),
            ("demo\tdev.sh\t-\tpsql\textra\n", "three columns"),
        ]:
            self.declare(row)
            with self.assertRaises(ItmError, msg=row) as caught:
                instances.load(self.root)
            self.assertIn(fragment, str(caught.exception), row)

    def test_the_number_goes_from_1_to_9(self):
        self.assertEqual(instances.number("3"), 3)
        for bad in ("0", "10", "x", "-1"):
            with self.assertRaises(argparse.ArgumentTypeError):
                instances.number(bad)

    def test_parse_env_keeps_key_value_lines_only(self):
        self.assertEqual(instances.parse_env("# c\nA=1\nnot a line\nB=x=y\n bad key=2\n"),
                         {"A": "1", "B": "x=y"})

    def test_hide_the_password_of_a_url_even_alone_and_encoded(self):
        url = db_url("p%40ss-w0rd")
        text = instances.hide("password p@ss-w0rd; encoded p%40ss-w0rd", [url])
        self.assertNotIn("ss-w0rd", text)

    def test_redact_hides_credential_lines_and_pem_blocks(self):
        text = instances.redact("ok line\nconnecting to %s\n%s=abc\n%s\nafter"
                                % (db_url("pw"), "PASS" + "WORD", pem_block()))
        lines = text.split("\n")
        self.assertEqual(lines[0], "ok line")
        self.assertEqual(lines[-1], "after")
        self.assertTrue(all(line == instances.HIDDEN_LINE for line in lines[1:-1]), lines)

    def test_hide_only_long_values(self):
        long_value = "/shared/databases/instance-1.sqlite"
        text = instances.hide("db %s and demo" % long_value, [long_value, "demo"])
        self.assertEqual(text, "db <hidden> and demo")


@needs_git
class ReservationTest(GitCase):
    def setUp(self):
        super().setUp()
        self.repo = self.new_repo("demo")

    def worktree(self, n):
        path = self.root / "repos" / ".wt" / ("demo-%d" % n)
        self.git("-C", self.repo, "worktree", "add", "-q", "-b", "fix/%d-x" % n, path, "main")
        return path

    def test_the_lowest_free_number_and_the_same_one_again(self):
        self.worktree(11)
        self.worktree(12)
        self.assertEqual(instances.reserve(self.root, "demo", "demo@11"), (1, "reserved"))
        self.assertEqual(instances.reserve(self.root, "demo", "demo@12"), (2, "reserved"))
        self.assertEqual(instances.reserve(self.root, "demo", "demo@11"), (1, "reserved"))

    def test_a_reservation_whose_worktree_is_gone_frees_its_number(self):
        self.worktree(11)
        write(instances.folder(self.root) / "demo-1", "copy demo@99\nstate prepared\n")
        self.assertEqual(instances.reserve(self.root, "demo", "demo@11"), (1, "reserved"))

    def test_a_reservation_that_makes_no_sense_reserves_nothing(self):
        self.worktree(11)
        write(instances.folder(self.root) / "demo-1", "garbage\n")
        write(instances.folder(self.root) / "demo-2", "copy other@3\nstate prepared\n")
        self.assertEqual(instances.reserve(self.root, "demo", "demo@11"), (1, "reserved"))

    def test_all_taken_is_refused(self):
        for n in range(1, 10):
            self.worktree(20 + n)
            instances.reserve(self.root, "demo", "demo@%d" % (20 + n))
        self.worktree(40)
        with self.assertRaises(ItmError) as caught:
            instances.reserve(self.root, "demo", "demo@40")
        self.assertIn("are taken", str(caught.exception))

    def test_choose(self):
        self.worktree(11)
        self.assertEqual(instances.choose(self.root, "demo"), 0)
        with self.assertRaises(ItmError) as caught:
            instances.choose(self.root, "demo@11")  # never the default environment
        self.assertIn("has no instance", str(caught.exception))
        with self.assertRaises(ItmError):
            instances.choose(self.root, "demo", 1)  # the clone keeps the default one
        instances.reserve(self.root, "demo", "demo@11")
        with self.assertRaises(ItmError) as caught:
            instances.choose(self.root, "demo@11")
        self.assertIn("not prepared", str(caught.exception))
        instances.mark_prepared(self.root, "demo", 1, "demo@11")
        self.assertEqual(instances.choose(self.root, "demo@11"), 1)
        self.assertEqual(instances.choose(self.root, "demo@11", 1), 1)
        with self.assertRaises(ItmError) as caught:
            instances.choose(self.root, "demo@11", 2)
        self.assertIn("belongs to 1", str(caught.exception))

    def test_mark_prepared_does_not_bring_back_a_released_reservation(self):
        self.worktree(11)
        instances.reserve(self.root, "demo", "demo@11")
        instances.release(self.root, "demo@11")
        with self.assertRaises(ItmError):
            instances.mark_prepared(self.root, "demo", 1, "demo@11")
        self.assertEqual(instances.reservations(self.root, "demo"), [])

    def test_a_call_that_hangs_is_stopped(self):
        path = self.worktree(11)
        write(path / "slow.py", "import time\ntime.sleep(30)\n")
        declaration = instances.Declaration("demo", "slow.py", None)
        with self.assertRaises(ItmError) as caught:
            instances.run(path, declaration, 1, "--env", timeout=1)
        self.assertIn("was stopped", str(caught.exception))

    @unittest.skipIf(os.name == "nt", "symbolic links need a privilege on Windows")
    def test_a_script_that_links_outside_the_repo_is_not_run(self):
        path = self.worktree(11)
        outside = self.tmp / "outside.py"
        write(outside, "print('A=1')\n")
        os.symlink(str(outside), str(path / "dev.py"))
        with self.assertRaises(ItmError) as caught:
            instances.command(path, instances.Declaration("demo", "dev.py", None))
        self.assertIn("points outside", str(caught.exception))

    def test_a_sh_script_runs_with_bash(self):
        try:
            instances.find_bash()
        except ItmError:
            self.skipTest("no bash here")
        path = self.worktree(11)
        write(path / "dev.sh", 'while [ $# -gt 0 ]; do case "$1" in --instance) n=$2; shift;; esac; shift; done\n'
                               'echo "DEMO_INSTANCE=$n"\n')
        values = instances.env(path, "demo@11", instances.Declaration("demo", "dev.sh", None), 4)
        self.assertEqual(values, {"DEMO_INSTANCE": "4"})

    def test_an_env_error_never_shows_a_value(self):
        path = self.worktree(11)
        write(path / "dev.py", "import sys\nsys.stderr.write('cannot reach %s\\n"
                               "the server is down\\n')\nsys.exit(3)\n" % db_url("pw-secret"))
        with self.assertRaises(ItmError) as caught:
            instances.env(path, "demo@11", instances.Declaration("demo", "dev.py", None), 1)
        self.assertNotIn("pw-secret", str(caught.exception))
        self.assertIn("the server is down", str(caught.exception))

    def test_a_script_that_does_not_answer_env_says_so_with_its_first_lines(self):
        """A copy branched before its repo adopted the contract: its script
        prints its own usage text and exits 1."""
        path = self.worktree(11)
        write(path / "dev.py", "import sys\nprint('usage: dev.py [--banco] [--reset]')\nprint('APP_URL=%s')\n"
                               "print('  --banco   start the bench')\nsys.exit(1)\n" % db_url("pw-secret"))
        with self.assertRaises(ItmError) as caught:
            instances.env(path, "demo@11", instances.Declaration("demo", "dev.py", None), 1)
        message = str(caught.exception)
        self.assertIn("dev.py --instance 1 --env failed in demo@11 (exit 1)", message)
        self.assertIn("did not answer the instance contract (docs/instances.md)", message)
        self.assertIn("Its first lines:\n  usage: dev.py [--banco] [--reset]\n    --banco   start the bench", message)
        self.assertNotIn("APP_URL", message)
        self.assertNotIn("pw-secret", message)

    def test_a_script_that_fails_on_env_without_a_word_says_it_printed_nothing(self):
        path = self.worktree(11)
        write(path / "dev.py", "import sys\nsys.exit(2)\n")
        with self.assertRaises(ItmError) as caught:
            instances.env(path, "demo@11", instances.Declaration("demo", "dev.py", None), 1)
        self.assertIn("did not answer the instance contract", str(caught.exception))
        self.assertIn("It printed nothing.", str(caught.exception))

    def test_reservations_at_the_same_time_never_share_a_number(self):
        write(self.root / "catalog" / "instances.tsv", "demo\tdev.py\t-\n")
        numbers = list(range(31, 37))
        for n in numbers:
            self.worktree(n)
        env = dict(os.environ, PYTHONPATH=SRC)
        procs = [subprocess.Popen([sys.executable, "-m", "issue_to_merge", "instance", "demo@%d" % n,
                                   "--no-prepare"], cwd=str(self.root), env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for n in numbers]
        for proc in procs:
            out, err = proc.communicate(timeout=120)
            self.assertEqual(proc.returncode, 0, (out + err).decode("utf-8", "replace"))
        taken = sorted(n for _, n, _, _, _ in instances.reservations(self.root, "demo"))
        self.assertEqual(taken, list(range(1, len(numbers) + 1)))


@needs_git
class EndToEndTest(GitCase):
    """The example repo in a work folder, with two worktrees."""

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
        self.git("-C", self.repo, "add", "-A")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "feat: demo app")
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "main")
        write(self.root / "catalog" / "instances.tsv", "demo\tdev.py\tDEMO_URL\tother\n")

    def worktree(self, n):
        path = self.root / "repos" / ".wt" / ("demo-%d" % n)
        self.git("-C", self.repo, "worktree", "add", "-q", "-b", "fix/%d-x" % n, path, "main")
        return path

    def itm(self, *args, stdin=None):
        return run_itm(*args, cwd=str(self.root), stdin=stdin, extra_env=self.env)

    def notes(self, n):
        with contextlib.closing(sqlite3.connect(str(self.home / ("instance-%d.sqlite" % n)))) as db:
            return [row[0] for row in db.execute("SELECT text FROM notes ORDER BY id")]

    def test_two_worktrees_prepare_and_run_their_tests_at_the_same_time(self):
        first, second = self.worktree(11), self.worktree(12)
        code, out, err = self.itm("instance", "demo@11")
        self.assertEqual(code, 0, out + err)
        self.assertIn("instance 1 ready in demo@11", out)
        code, out, err = self.itm("instance", "demo@12")
        self.assertEqual(code, 0, out + err)
        self.assertIn("instance 2 ready in demo@12", out)
        self.assertEqual(self.notes(1), ["welcome to instance 1"])
        self.assertEqual(self.notes(2), ["welcome to instance 2"])
        # The worktrees stay clean: the data lives outside.
        for path in (first, second):
            self.assertEqual(self.git("-C", path, "status", "--porcelain", "--ignored").stdout.strip(), "")
        # Again: already prepared, nothing runs.
        code, out, _ = self.itm("instance", "demo@11")
        self.assertEqual(code, 0)
        self.assertIn("already has instance 1", out)

        # The example's tests, in both worktrees at once, each on its own.
        procs = []
        for path, n in ((first, 1), (second, 2)):
            values = instances.env(path, "demo@%d" % n, instances.declared(self.root, "demo"), n)
            procs.append(subprocess.Popen([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
                                          cwd=str(path), env=dict(os.environ, **values), stdin=subprocess.DEVNULL,
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT))
        for proc in procs:
            out, _ = proc.communicate(timeout=120)
            text = out.decode("utf-8", "replace")
            self.assertEqual(proc.returncode, 0, text)
            self.assertNotIn("skipped", text)
        self.assertEqual(self.notes(1), ["welcome to instance 1", "written by a test"])
        self.assertEqual(self.notes(2), ["welcome to instance 2", "written by a test"])

    def test_seed_goes_to_the_copys_instance_only_and_hides_its_values(self):
        self.worktree(11)
        self.worktree(12)
        for copy in ("demo@11", "demo@12"):
            self.assertEqual(self.itm("instance", copy)[0], 0)
        sql = self.tmp / "seed.sql"
        write(sql, "INSERT INTO notes (text) VALUES ('seeded note');\n")
        code, out, err = self.itm("seed", "demo@11", str(sql))
        self.assertEqual(code, 0, out + err)
        self.assertIn("Seeded", out)
        self.assertNotIn(str(self.home), out + err)  # the database path is a value of --env
        self.assertIn("<hidden>", out)
        self.assertEqual(self.notes(1), ["welcome to instance 1", "seeded note"])
        self.assertEqual(self.notes(2), ["welcome to instance 2"])
        code, out, err = self.itm("seed", "demo@11", str(sql), "--instance", "2")
        self.assertNotEqual(code, 0)
        self.assertIn("belongs to 1", err)
        empty = self.tmp / "empty.sql"
        write(empty, "\n")
        self.assertNotEqual(self.itm("seed", "demo@11", str(empty))[0], 0)

    def test_seed_in_a_worktree_without_its_instance_is_refused(self):
        self.worktree(11)
        sql = self.tmp / "seed.sql"
        write(sql, "INSERT INTO notes (text) VALUES ('x');\n")
        code, _, err = self.itm("seed", "demo@11", str(sql))
        self.assertNotEqual(code, 0)
        self.assertIn("has no instance", err)
        self.assertFalse((self.home / "default.sqlite").exists())

    def test_seed_without_a_declared_seed_input_is_refused(self):
        write(self.root / "catalog" / "instances.tsv", "demo\tdev.py\tDEMO_URL\n")
        self.worktree(11)
        self.assertEqual(self.itm("instance", "demo@11")[0], 0)  # the other commands take the row as it is
        sql = self.tmp / "seed.sql"
        write(sql, "INSERT INTO notes (text) VALUES ('x');\n")
        code, out, err = self.itm("seed", "demo@11", str(sql))
        self.assertNotEqual(code, 0)
        self.assertIn("fourth column", err)
        self.assertNotIn("seeding", out)
        self.assertEqual(self.notes(1), ["welcome to instance 1"])

    def test_seed_for_psql_refuses_what_runs_a_system_command(self):
        write(self.root / "catalog" / "instances.tsv", "demo\tdev.py\tDEMO_URL\tpsql\n")
        self.worktree(11)
        self.assertEqual(self.itm("instance", "demo@11")[0], 0)
        sql = self.tmp / "shell.sql"
        write(sql, "BEGIN;\nINSERT INTO notes (text) VALUES ('x');\n\\! id\nCOMMIT;\n")
        code, out, err = self.itm("seed", "demo@11", str(sql))
        self.assertNotEqual(code, 0)
        self.assertIn("Line 3", err)
        self.assertIn("\\! runs a system command", err)
        self.assertNotIn("seeding", out)
        self.assertEqual(self.notes(1), ["welcome to instance 1"])
        write(sql, "INSERT INTO notes (text) VALUES ('a \\! b: in a string');\n")
        code, out, err = self.itm("seed", "demo@11", str(sql))
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.notes(1), ["welcome to instance 1", "a \\! b: in a string"])

    def test_seed_fails_with_the_script(self):
        self.worktree(11)
        self.assertEqual(self.itm("instance", "demo@11")[0], 0)
        sql = self.tmp / "bad.sql"
        write(sql, "INSERT INTO nowhere VALUES (1);\n")
        code, out, _ = self.itm("seed", "demo@11", str(sql))
        self.assertNotEqual(code, 0)
        self.assertIn("Not seeded", out)

    def test_refusals(self):
        self.worktree(11)
        code, _, err = self.itm("instance", "demo")
        self.assertNotEqual(code, 0)
        self.assertIn("worktree per issue", err)
        write(self.root / "catalog" / "instances.tsv", "other\tdev.py\t-\n")
        code, _, err = self.itm("instance", "demo@11")
        self.assertNotEqual(code, 0)
        self.assertIn("has no instances", err)
        write(self.root / "catalog" / "instances.tsv", "demo\tmissing.py\t-\n")
        code, _, err = self.itm("instance", "demo@11")
        self.assertNotEqual(code, 0)
        self.assertIn("has no missing.py", err)
        write(self.root / "catalog" / "instances.tsv", "demo\tdev.py\n")
        code, _, err = self.itm("instance", "demo@11")
        self.assertNotEqual(code, 0)
        self.assertIn("three columns", err)

    def test_a_failing_prepare_keeps_the_reservation_and_says_why(self):
        path = self.worktree(11)
        write(path / "dev.py", "import sys\nprint('connecting to %s')\n"
                               "sys.exit('the database server is down')\n" % db_url("pw-secret"))
        code, _, err = self.itm("instance", "demo@11")
        self.assertNotEqual(code, 0)
        self.assertIn("failed in demo@11", err)
        self.assertIn("the database server is down", err)
        self.assertNotIn("pw-secret", err)
        self.assertEqual(instances.of_copy(self.root, "demo@11"), (1, "reserved"))
        with self.assertRaises(ItmError):
            instances.choose(self.root, "demo@11")
        self.git("-C", path, "checkout", "--", "dev.py")
        code, out, err = self.itm("instance", "demo@11")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(instances.of_copy(self.root, "demo@11"), (1, "prepared"))

    def test_a_script_that_does_not_answer_prepare_says_so_with_its_first_lines(self):
        """An older script that knows --remove but not --prepare: it prints a
        long usage text and exits 1."""
        path = self.worktree(11)
        write(path / "dev.py", "import sys\nif '--remove' in sys.argv:\n    sys.exit(0)\n"
                               "print('usage: dev.py [--banco]')\nprint('connecting to %s')\n"
                               "for i in range(40):\n    print('option %%d' %% i)\nsys.exit(1)\n"
                               % db_url("pw-secret"))
        code, _, err = self.itm("instance", "demo@11")
        self.assertNotEqual(code, 0)
        self.assertIn("dev.py --instance 1 --prepare failed in demo@11 (exit 1)", err)
        self.assertIn("did not answer the instance contract (docs/instances.md)", err)
        self.assertIn("Its first lines:\n  usage: dev.py [--banco]\n  " + instances.HIDDEN_LINE, err)
        self.assertIn("option 7\n  ...\nThe end:\n  option 25\n", err)
        self.assertIn("option 39\nThe whole output: ", err)
        self.assertNotIn("option 8\n", err)
        self.assertNotIn("pw-secret", err)
        self.assertEqual(instances.of_copy(self.root, "demo@11"), (1, "reserved"))

    def test_prepare_starts_by_removing_what_an_earlier_copy_left(self):
        self.home.mkdir()
        with contextlib.closing(sqlite3.connect(str(self.home / "instance-1.sqlite"))) as db, db:
            db.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL)")
            db.execute("INSERT INTO notes (text) VALUES ('left by another copy')")
        self.worktree(11)
        self.assertEqual(self.itm("instance", "demo@11")[0], 0)
        self.assertEqual(self.notes(1), ["welcome to instance 1"])

    def test_a_second_itm_instance_on_the_same_copy_is_refused_while_one_prepares(self):
        from issue_to_merge import locks
        self.worktree(11)
        with locks.take(self.root, "demo@11", instances.PREPARING_LOCK):
            code, _, err = self.itm("instance", "demo@11")
        self.assertNotEqual(code, 0)
        self.assertIn("being prepared or removed", err)

    def test_remove_drops_the_instance_and_its_reservation(self):
        self.worktree(11)
        self.assertEqual(self.itm("instance", "demo@11")[0], 0)
        code, out, err = self.itm("instance", "demo@11", "--remove")
        self.assertEqual(code, 0, out + err)
        self.assertFalse((self.home / "instance-1.sqlite").exists())
        self.assertEqual(instances.reservations(self.root, "demo"), [])
        code, out, _ = self.itm("instance", "--list")
        self.assertEqual(code, 0)
        self.assertIn("no instances reserved", out)

    def test_the_cleanup_removes_the_instance_with_the_merged_worktree(self):
        path = self.worktree(11)
        self.assertEqual(self.itm("instance", "demo@11")[0], 0)
        self.assertAccepted(self.commit_file(path, "w.txt", "worktree work"))
        self.git("-C", path, "push", "-q", "-u", "origin", "fix/11-x")
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "fix/11-x:main")
        self.git("-C", self.repo, "fetch", "-q", "origin")
        with contextlib.redirect_stdout(io.StringIO()) as said:
            removed = cleanup.clean_merged(self.root, self.repo, config.load(self.root), "main", only_worktrees=True)
        self.assertIn("instance 1 of demo@11 removed", said.getvalue())
        self.assertEqual(removed, ["fix/11-x"])
        self.assertFalse(path.exists())
        self.assertFalse((self.home / "instance-1.sqlite").exists())
        self.assertEqual(instances.reservations(self.root, "demo"), [])

    def test_update_repos_removes_a_merged_worktree_with_its_copies_and_its_instance(self):
        """What itm branch --worktree copies (dev.env, unchanged) and what an
        instance and an install leave (.dev/, node_modules/) do not keep a
        merged worktree: update-repos removes it, then its instance."""
        write(self.repo / ".gitignore", "*.env\n.dev/\nnode_modules/\n")
        self.git("-C", self.repo, "add", ".gitignore")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "chore: ignore local files")
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "main")
        write(self.repo / "dev.env", "SETTING=1\n")
        code, out, err = self.itm("branch", "demo", "--branch", "fix/11-x", "--task", "t", "--worktree", "--offline")
        self.assertEqual(code, 0, out + err)
        path = self.root / "repos" / ".wt" / "demo-11"
        self.assertEqual((path / "dev.env").read_text(), "SETTING=1\n")
        self.assertEqual(self.itm("instance", "demo@11")[0], 0)
        write(path / ".dev" / "instancia", "1\n")
        write(path / "node_modules" / "pkg" / "index.js", "module.exports = 1\n")
        self.assertAccepted(self.commit_file(path, "w.txt", "worktree work"))
        self.git("-C", path, "push", "-q", "-u", "origin", "fix/11-x")
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "fix/11-x:main")
        code, out, err = self.itm("update-repos", "demo")
        self.assertEqual(code, 0, out + err)
        self.assertIn("instance 1 of demo@11 removed", out)
        self.assertFalse(path.exists())
        self.assertFalse((self.home / "instance-1.sqlite").exists())
        self.assertEqual(instances.reservations(self.root, "demo"), [])
        self.assertTrue((self.repo / "dev.env").exists())

    def merged_worktree_with_instance(self):
        path = self.worktree(11)
        self.assertEqual(self.itm("instance", "demo@11")[0], 0)
        self.assertAccepted(self.commit_file(path, "w.txt", "worktree work"))
        self.git("-C", path, "push", "-q", "-u", "origin", "fix/11-x")
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "fix/11-x:main")
        self.git("-C", self.repo, "fetch", "-q", "origin")
        return path

    def clean(self):
        with contextlib.redirect_stdout(io.StringIO()) as said:
            removed = cleanup.clean_merged(self.root, self.repo, config.load(self.root), "main", only_worktrees=True)
        return removed, said.getvalue()

    def test_a_worktree_that_stays_keeps_its_instance(self):
        path = self.merged_worktree_with_instance()
        self.git("-C", self.repo, "worktree", "lock", path)
        removed, _ = self.clean()
        self.assertEqual(removed, [])
        self.assertTrue(path.exists())
        self.assertTrue((self.home / "instance-1.sqlite").exists())
        self.assertEqual(instances.of_copy(self.root, "demo@11"), (1, "prepared"))

    def test_a_failing_remove_in_the_cleanup_keeps_the_reservation(self):
        path = self.merged_worktree_with_instance()
        write(self.root / "catalog" / "instances.tsv", "demo\tmissing.py\tDEMO_URL\n")
        removed, said = self.clean()
        self.assertEqual(removed, ["fix/11-x"])
        self.assertFalse(path.exists())
        self.assertIn("could not be removed", said)
        self.assertEqual(instances.of_copy(self.root, "demo@11"), (1, "prepared"))

    def test_the_cleanup_never_runs_remove_without_a_reservation(self):
        path = self.worktree(11)
        write(path / "dev.py", "raise SystemExit('must not run')\n")
        self.git("-C", path, "commit", "-q", "--no-verify", "-am", "chore: script that must not run")
        self.git("-C", path, "push", "-q", "-u", "origin", "fix/11-x")
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "fix/11-x:main")
        self.git("-C", self.repo, "fetch", "-q", "origin")
        with mock.patch.object(instances, "run", side_effect=AssertionError("ran")), \
                contextlib.redirect_stdout(io.StringIO()):
            removed = cleanup.clean_merged(self.root, self.repo, config.load(self.root), "main", only_worktrees=True)
        self.assertEqual(removed, ["fix/11-x"])

    def test_doctor_lists_and_flags(self):
        self.worktree(11)
        self.assertEqual(self.itm("instance", "demo@11")[0], 0)
        write(instances.folder(self.root) / "demo-2", "copy demo@99\nstate prepared\n")
        write(instances.folder(self.root) / "demo-3", "nonsense\n")
        report = doctor.Report(False)
        with contextlib.redirect_stdout(io.StringIO()):
            doctor.check_instances(report, self.root)
        self.assertEqual(report.attention, 2)
        write(self.root / "catalog" / "instances.tsv", "demo\n")
        report = doctor.Report(False)
        with contextlib.redirect_stdout(io.StringIO()):
            doctor.check_instances(report, self.root)
        self.assertEqual(report.attention, 3)
        write(self.root / "catalog" / "instances.tsv", "demo\tdev.py\tDEMO_URL,DEMO_URL\n")
        report = doctor.Report(False)
        with contextlib.redirect_stdout(io.StringIO()):
            doctor.check_instances(report, self.root)
        self.assertEqual(report.attention, 3)
