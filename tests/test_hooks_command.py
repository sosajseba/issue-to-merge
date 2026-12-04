"""`itm hooks`, run as a user runs it: a separate process in a work folder."""
import os
import subprocess

from .gitfixtures import EMAIL, GitCase, needs_git
from .helpers import run_itm


@needs_git
class HooksCommandTest(GitCase):
    def setUp(self):
        super().setUp()
        self.repo = self.new_repo("demo", hooks=False)
        self.git("-C", self.repo, "config", "--unset", "user.email")
        self.git("-C", self.repo, "config", "user.name", "Somebody")

    def itm(self, *args, cwd=None):
        return run_itm("hooks", *args, cwd=str(cwd or self.root))

    def test_apply_sets_identity_and_hooks_and_the_commit_is_controlled(self):
        code, out, err = self.itm("demo")
        self.assertEqual(code, 0, err)
        self.assertIn("demo", out)
        self.assertIn("identity, hooks and SSH OK", out)
        self.assertEqual(self.git("-C", self.repo, "config", "--get", "user.email").stdout.strip(), EMAIL)
        # A commit on main is now refused, by the hooks the command wrote.
        self.assertRefused(self.commit_file(self.repo, "a.txt", "hello"), "'main'")
        self.reset(self.repo)
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/x")
        self.assertAccepted(self.commit_file(self.repo, "a.txt", "hello"))

    def test_status_reports_and_fails_until_applied(self):
        code, out, _ = self.itm("--status")
        self.assertEqual(code, 1)
        self.assertIn("hooks=missing", out)
        self.assertIn("itm hooks --all", out)
        self.assertEqual(self.itm("--all")[0], 0)
        code, out, _ = self.itm("--status", "demo")
        self.assertEqual(code, 0, out)
        self.assertIn("identity=ok", out)
        self.assertIn("hooks=ok", out)

    def test_status_sees_hooks_that_were_not_written(self):
        self.assertEqual(self.itm("demo")[0], 0)
        os.remove(str(self.root / ".itm" / "hooks" / "pre-push"))
        code, out, _ = self.itm("--status")
        self.assertEqual(code, 1)
        self.assertIn("hooks=not-written", out)

    def test_remove_gives_the_repo_back_its_own_hooks(self):
        self.git("-C", self.repo, "config", "core.hooksPath", ".husky/_")
        self.assertEqual(self.itm("demo")[0], 0)
        code, out, _ = self.itm("--remove", "demo")
        self.assertEqual(code, 0)
        self.assertEqual(self.git("-C", self.repo, "config", "--get", "core.hooksPath").stdout.strip(), ".husky/_")

    def test_apply_without_identity_is_refused(self):
        os.remove(str(self.root / ".itm" / "config.env"))
        code, _, err = self.itm("demo")
        self.assertEqual(code, 1)
        self.assertIn("no identity configured", err)
        self.assertNotEqual(self.git("-C", self.repo, "config", "--get", "core.hooksPath", check=False).returncode, 0)

    def test_errors(self):
        self.assertEqual(self.itm()[0], 1)
        code, _, err = self.itm("../demo")
        self.assertEqual(code, 1)
        self.assertIn("not a repo name", err)
        code, _, err = self.itm("missing")
        self.assertEqual(code, 1)
        code, _, err = self.itm("demo", "--all")
        self.assertEqual(code, 1)
        code, _, err = self.itm("demo", cwd=self.tmp)
        self.assertEqual(code, 1)
        self.assertIn("not a work folder", err)

    def test_all_without_repos(self):
        empty = self.tmp / "empty"
        self.make_work_folder(empty)
        code, out, _ = self.itm("--all", cwd=empty)
        self.assertEqual(code, 0)
        self.assertIn("no repos", out)

    def test_the_hooks_run_with_the_recorded_python_from_any_folder(self):
        self.assertEqual(self.itm("demo")[0], 0)
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/x")
        # git runs the hook from the repo; the command line comes from elsewhere.
        proc = subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "feat: x"], cwd=str(self.repo),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True)
        self.assertAccepted(proc)
