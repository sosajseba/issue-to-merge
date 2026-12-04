"""Where a repo is, its identity, its hooks path and the branch policy; and
the git helpers."""
import os
import unittest
from unittest import mock

from issue_to_merge import config, gitutil, repos
from issue_to_merge.base import ItmError

from .gitfixtures import EMAIL, GitCase, needs_git
from .helpers import write


class BranchPolicyTest(unittest.TestCase):
    def test_work_branches(self):
        for branch in ("feature/x", "fix/12-y", "hotfix/z"):
            self.assertTrue(repos.branch_is_allowed_work(branch), branch)
        for branch in ("main", "feature/", "feature/a b", "release/1.0", "features/x", "", None):
            self.assertFalse(repos.branch_is_allowed_work(branch), branch)

    def test_protected_branches(self):
        for branch in ("main", "master", "develop"):
            self.assertTrue(repos.branch_is_protected(branch))
        self.assertFalse(repos.branch_is_protected("feature/x"))

    def test_email_matches(self):
        self.assertTrue(repos.email_matches("Dev@Example.invalid", EMAIL))
        self.assertFalse(repos.email_matches("", ""))
        self.assertFalse(repos.email_matches("a@example.invalid", None))


@needs_git
class GitUtilTest(GitCase):
    def test_out_ok_and_must(self):
        repo = self.new_repo("demo")
        self.assertEqual(gitutil.out(["-C", repo, "rev-parse", "--abbrev-ref", "HEAD"]), "main")
        self.assertIsNone(gitutil.out(["-C", repo, "rev-parse", "--verify", "nothing"]))
        self.assertFalse(gitutil.ok(["-C", repo, "rev-parse", "--verify", "nothing"]))
        with self.assertRaises(ItmError) as caught:
            gitutil.must(["-C", repo, "rev-parse", "--verify", "nothing"])
        self.assertNotIn("\n", str(caught.exception))
        with self.assertRaises(ItmError) as caught:
            gitutil.must(["-C", repo, "rev-parse", "--verify", "nothing"], message="custom")
        self.assertEqual(str(caught.exception), "custom")

    def test_arguments_never_go_through_a_shell(self):
        repo = self.new_repo("demo")
        name = "feature/a;echo pwned"
        self.assertFalse(gitutil.ok(["-C", repo, "check-ref-format", "--branch", "x y"]))
        self.assertIsNone(gitutil.out(["-C", repo, "rev-parse", "--verify", name]))

    def test_quiet_env_and_net_args(self):
        env = gitutil.quiet_env({"EXTRA": "1"})
        self.assertEqual((env["GIT_TERMINAL_PROMPT"], env["GCM_INTERACTIVE"], env["EXTRA"]), ("0", "never", "1"))
        self.assertEqual(gitutil.net_args(config.load(self.root)), [])
        write(self.root / "itm.env", "ITM_GIT_NO_REVOKE_CHECK=1\n")
        self.assertEqual(gitutil.net_args(config.load(self.root)), ["-c", "http.schannelCheckRevoke=false"])


@needs_git
class WhereTest(GitCase):
    def test_child_and_worktree(self):
        repo = self.new_repo("demo")
        wt = self.root / "repos" / ".wt" / "demo-4"
        self.git("-C", repo, "worktree", "add", "-q", "-b", "fix/4-x", wt, "HEAD")
        self.assertEqual(repos.child_of(self.root, repo), "demo")
        self.assertEqual(repos.worktree_of(self.root, wt), ("demo", "4"))
        self.assertEqual(repos.child_of(self.root, wt), "demo")
        self.assertEqual(repos.display_name(self.root, wt), "demo@4")
        self.assertEqual(repos.display_name(self.root, repo), "demo")
        self.assertEqual([w["branch"] for w in repos.worktrees(repo)], ["fix/4-x"])
        self.assertIsNone(repos.child_of(self.root, self.tmp))
        self.assertIsNone(repos.child_of(self.root, None))

    def test_a_folder_named_like_a_worktree_is_not_one(self):
        other = self.new_repo("other")
        fake = self.root / "repos" / ".wt" / "demo-9"
        self.git("-C", other, "worktree", "add", "-q", "-b", "fix/9-x", fake, "HEAD")
        self.assertIsNone(repos.worktree_of(self.root, fake))
        self.assertIsNone(repos.worktree_of(self.root, self.root / "repos" / ".wt" / "not-a-number"))

    def test_the_work_folder_is_recognized_on_disk_not_by_environment(self):
        self.init(self.root)
        write(self.root / "a.txt", "a\n")
        self.git("-C", self.root, "add", "a.txt")
        self.git("-C", self.root, "commit", "-q", "--no-verify", "-m", "start")
        outside = self.tmp / "elsewhere" / "wt"
        self.git("-C", self.root, "worktree", "add", "-q", "-b", "feature/wt", outside, "HEAD")
        self.assertTrue(repos.is_work_folder(self.root, self.root))
        self.assertTrue(repos.is_work_folder(self.root, outside))
        child = self.new_repo("demo")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.root / ".git"),
                                          "GIT_COMMON_DIR": str(self.root / ".git")}):
            self.assertFalse(repos.is_work_folder(self.root, child))
        self.assertFalse(repos.is_work_folder(self.root, None))

    def test_resolve_repo(self):
        repo = self.new_repo("demo")
        self.assertTrue(repos.same_path(repos.resolve_repo(self.root, "demo"), repo))
        for bad in ("..", ".", "../demo", "a/b", "", "demo@x"):
            with self.assertRaises(ItmError, msg=bad):
                repos.resolve_repo(self.root, bad)
        with self.assertRaises(ItmError):
            repos.resolve_repo(self.root, "missing")
        with self.assertRaises(ItmError):
            repos.resolve_repo(self.root, "demo@4")
        (self.root / "repos" / "plain").mkdir()
        with self.assertRaises(ItmError):
            repos.resolve_repo(self.root, "plain")
        wt = self.root / "repos" / ".wt" / "demo-4"
        self.git("-C", repo, "worktree", "add", "-q", "-b", "fix/4-x", wt, "HEAD")
        self.assertTrue(repos.same_path(repos.resolve_repo(self.root, "demo@4"), wt))
        self.assertEqual([p.name for p in repos.list_repos(self.root)], ["demo"])


@needs_git
class IdentityAndHooksTest(GitCase):
    def test_identity_state_and_apply(self):
        cfg = config.load(self.root)
        repo = self.init(self.root / "repos" / "demo", email="someone@example.invalid")
        self.assertEqual(repos.identity_state(repo, cfg), 'user.email="someone@example.invalid"')
        repos.apply_identity(repo, cfg)
        self.assertEqual(repos.identity_state(repo, cfg), "ok")
        self.git("-C", repo, "config", "user.name", "Other")
        self.assertEqual(repos.identity_state(repo, cfg), 'user.name="Other"')

    def test_apply_identity_needs_a_configuration(self):
        os.remove(str(self.root / ".itm" / "config.env"))
        repo = self.init(self.root / "repos" / "demo")
        with self.assertRaises(ItmError):
            repos.apply_identity(repo, config.load(self.root))

    def test_install_keeps_and_uninstall_restores_the_own_hooks_path(self):
        repo = self.init(self.root / "repos" / "demo")
        self.assertEqual(repos.hooks_state(self.root, repo), "missing")
        self.git("-C", repo, "config", "core.hooksPath", ".husky/_")
        self.assertEqual(repos.hooks_state(self.root, repo), "other:.husky/_")
        repos.install_hooks(self.root, repo)
        repos.install_hooks(self.root, repo)
        self.assertEqual(repos.hooks_state(self.root, repo), "ok")
        self.assertEqual(self.git("-C", repo, "config", "--get", repos.NATIVE_HOOKS_KEY).stdout.strip(), ".husky/_")
        repos.uninstall_hooks(self.root, repo)
        self.assertEqual(self.git("-C", repo, "config", "--get", "core.hooksPath").stdout.strip(), ".husky/_")
        self.assertNotEqual(self.git("-C", repo, "config", "--get", repos.NATIVE_HOOKS_KEY, check=False).returncode, 0)
        plain = self.init(self.root / "repos" / "plain")
        repos.install_hooks(self.root, plain)
        repos.uninstall_hooks(self.root, plain)
        self.assertEqual(repos.hooks_state(self.root, plain), "missing")

    def test_uninstall_leaves_a_hooks_path_that_is_not_ours(self):
        repo = self.init(self.root / "repos" / "demo")
        self.git("-C", repo, "config", "core.hooksPath", ".husky/_")
        repos.uninstall_hooks(self.root, repo)
        self.assertEqual(self.git("-C", repo, "config", "--get", "core.hooksPath").stdout.strip(), ".husky/_")

    def test_a_link_in_repos_is_not_a_repo(self):
        elsewhere = self.init(self.tmp / "elsewhere")
        try:
            os.symlink(str(elsewhere), str(self.root / "repos" / "linked"), target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("this machine cannot create a symbolic link")
        self.assertEqual(repos.list_repos(self.root), [])

    def test_ssh(self):
        repo = self.init(self.root / "repos" / "demo")
        cfg = config.load(self.root)
        self.assertEqual(repos.ssh_state(repo, cfg), "n/a", "https does not use ssh")
        write(self.root / ".itm" / "config.env", "ITM_GIT_EMAIL=%s\nITM_GIT_PROTOCOL=ssh\n" % EMAIL)
        cfg = config.load(self.root)
        with mock.patch.object(repos, "ssh_command", return_value="/usr/bin/ssh -o BatchMode=yes"):
            self.assertEqual(repos.ssh_state(repo, cfg), "missing")
            repos.apply_ssh(repo, cfg)
            self.assertEqual(repos.ssh_state(repo, cfg), "ok")
            self.git("-C", repo, "config", "core.sshCommand", "ssh -i other")
            self.assertEqual(repos.ssh_state(repo, cfg), "own:ssh -i other")
            repos.apply_ssh(repo, cfg)
            self.assertEqual(repos.ssh_state(repo, cfg), "own:ssh -i other", "an own value is respected")
        with mock.patch.object(repos, "ssh_command", return_value=None):
            self.assertEqual(repos.ssh_state(repo, cfg), "n/a")

    def test_tracked_changes_ignore_untracked_files(self):
        repo = self.new_repo("demo")
        write(repo / "new.txt", "untracked\n")
        self.assertEqual(repos.tracked_changes(repo), "")
        write(repo / "README.md", "changed\n")
        self.assertIn("README.md", repos.tracked_changes(repo))


if __name__ == "__main__":
    unittest.main()
