"""The cleanup of merged work branches, against a local bare remote. GitHub
is never reached: whether a pull request was merged is patched in."""
from unittest import mock

from issue_to_merge import cleanup, config, images, locks

from .gitfixtures import GitCase, needs_git
from .helpers import write


@needs_git
class CleanupTest(GitCase):
    def setUp(self):
        super().setUp()
        self.repo = self.new_repo("demo")
        self.cfg = config.load(self.root)

    def branch(self, name, push=True, files=("a.txt",)):
        self.git("-C", self.repo, "switch", "-q", "-c", name, "main")
        for path in files:
            self.assertAccepted(self.commit_file(self.repo, path, "content of " + name))
        if push:
            self.git("-C", self.repo, "push", "-q", "-u", "origin", name)
        return self.git("-C", self.repo, "rev-parse", "HEAD").stdout.strip()

    def merge_into_main(self, name):
        """Fast-forward main on the remote, as a merged pull request does."""
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "%s:main" % name)
        self.git("-C", self.repo, "fetch", "-q", "origin")

    def local_branches(self):
        return self.git("-C", self.repo, "branch", "--format=%(refname:short)").stdout.split()

    def remote_branches(self):
        return [line.split("refs/heads/")[1] for line in
                self.git("-C", self.repo, "ls-remote", "--heads", "origin").stdout.splitlines()]

    def clean(self, **kwargs):
        return cleanup.clean_merged(self.root, self.repo, self.cfg, "main", **kwargs)

    def test_a_merged_branch_is_deleted_locally(self):
        self.branch("feature/done")
        self.merge_into_main("feature/done")
        self.git("-C", self.repo, "switch", "-q", "main")
        self.assertEqual(self.clean(), ["feature/done"])
        self.assertNotIn("feature/done", self.local_branches())

    def test_on_a_remote_of_another_owner_the_remote_branch_stays(self):
        self.branch("feature/done")
        self.merge_into_main("feature/done")
        self.git("-C", self.repo, "switch", "-q", "main")
        self.clean()
        self.assertIn("feature/done", self.remote_branches())

    def test_on_an_own_remote_the_remote_branch_goes_too(self):
        self.branch("feature/done")
        self.merge_into_main("feature/done")
        self.git("-C", self.repo, "switch", "-q", "main")
        with mock.patch.object(cleanup, "own_remote", return_value=True):
            self.assertEqual(self.clean(), ["feature/done"])
        self.assertNotIn("feature/done", self.remote_branches())

    def test_a_remote_branch_that_moved_since_the_fetch_stays(self):
        self.branch("feature/done")
        self.merge_into_main("feature/done")
        # Someone else pushes to the branch after our fetch.
        other = self.tmp / "other-clone"
        self.git("clone", "-q", self.tmp / "remotes" / "demo.git", other)
        self.git("-C", other, "switch", "-q", "feature/done")
        self.git("-C", other, "-c", "user.email=x@example.invalid", "-c", "user.name=X", "commit", "-q",
                 "--allow-empty", "-m", "more")
        self.git("-C", other, "push", "-q", "origin", "feature/done")
        self.git("-C", self.repo, "switch", "-q", "main")
        with mock.patch.object(cleanup, "own_remote", return_value=True):
            self.assertEqual(self.clean(), [])
        self.assertIn("feature/done", self.local_branches())

    def test_a_branch_never_pushed_is_kept(self):
        self.branch("feature/new", push=False)
        self.git("-C", self.repo, "switch", "-q", "main")
        self.assertEqual(self.clean(), [])
        self.assertIn("feature/new", self.local_branches())

    def test_a_branch_with_commits_not_on_main_is_kept(self):
        self.branch("feature/open")
        self.git("-C", self.repo, "switch", "-q", "main")
        self.assertEqual(self.clean(), [])

    def test_a_squash_merged_branch_counts_only_if_github_says_so_with_its_tip(self):
        tip = self.branch("feature/squashed")
        self.git("-C", self.repo, "push", "-q", "origin", "--delete", "feature/squashed")
        self.git("-C", self.repo, "fetch", "-q", "--prune", "origin")
        self.git("-C", self.repo, "switch", "-q", "main")
        with mock.patch.object(cleanup, "merged_on_github", return_value=False):
            self.assertEqual(self.clean(), [])
        with mock.patch.object(cleanup, "merged_on_github", return_value=True) as merged:
            self.assertEqual(self.clean(), ["feature/squashed"])
        self.assertEqual(merged.call_args[0][2:], ("feature/squashed", tip))

    def test_the_current_branch_switches_to_main_only_when_allowed_and_clean(self):
        self.branch("feature/done")
        self.merge_into_main("feature/done")
        self.assertEqual(self.clean(), [])
        write(self.repo / "a.txt", "uncommitted\n")
        self.assertEqual(self.clean(allow_switch=True), [])
        self.git("-C", self.repo, "checkout", "-q", "--", "a.txt")
        self.assertTrue(cleanup.current_is_merged(self.repo, self.cfg, "main"))
        self.assertEqual(self.clean(allow_switch=True), ["feature/done"])
        self.assertEqual(self.git("-C", self.repo, "branch", "--show-current").stdout.strip(), "main")

    def test_current_is_merged_is_false_for_an_open_branch(self):
        self.branch("feature/open")
        self.assertFalse(cleanup.current_is_merged(self.repo, self.cfg, "main"))

    def worktree(self, n, name):
        path = self.root / "repos" / ".wt" / ("demo-%d" % n)
        self.git("-C", self.repo, "worktree", "add", "-q", "-b", name, path, "main")
        self.assertAccepted(self.commit_file(path, "w.txt", "worktree work"))
        self.git("-C", path, "push", "-q", "-u", "origin", name)
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "%s:main" % name)
        self.git("-C", self.repo, "fetch", "-q", "origin")
        return path

    def test_a_clean_worktree_of_a_merged_branch_is_removed_with_its_branch(self):
        path = self.worktree(5, "fix/5-done")
        self.assertEqual(self.clean(only_worktrees=True), ["fix/5-done"])
        self.assertFalse(path.exists())

    def test_the_images_of_the_issue_go_with_its_worktree(self):
        self.worktree(7, "feature/7-work")
        for number in (7, 8):
            write(images.folder(self.root, "demo", number) / "1-abc.png", "image")
        self.assertEqual(self.clean(), ["feature/7-work"])
        self.assertFalse(images.folder(self.root, "demo", 7).exists())
        self.assertTrue(images.folder(self.root, "demo", 8).exists())

    def test_the_images_of_a_worktree_that_is_kept_stay(self):
        path = self.worktree(7, "feature/7-work")
        write(path / "w.txt", "uncommitted\n")
        write(images.folder(self.root, "demo", 7) / "1-abc.png", "image")
        self.assertEqual(self.clean(), [])
        self.assertTrue(images.folder(self.root, "demo", 7).exists())

    def test_a_dirty_worktree_is_kept(self):
        path = self.worktree(6, "fix/6-done")
        write(path / "notes.txt", "untracked notes\n")
        self.assertEqual(self.clean(), [])
        self.assertTrue((path / "notes.txt").exists())

    def test_a_worktree_with_a_mutate_lock_is_kept(self):
        path = self.worktree(7, "fix/7-done")
        with locks.take(self.root, "demo@7", "mutate"):
            self.assertEqual(self.clean(), [])
        self.assertTrue(path.exists())

    def test_only_worktrees_leaves_the_rest_of_the_clone(self):
        self.branch("feature/done")
        self.merge_into_main("feature/done")
        self.git("-C", self.repo, "switch", "-q", "main")
        self.assertEqual(self.clean(only_worktrees=True), [])
        self.assertIn("feature/done", self.local_branches())

    def test_a_branch_that_tracks_another_branch_never_deletes_it_on_the_remote(self):
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "main:develop")
        self.git("-C", self.repo, "fetch", "-q", "origin")
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/follows-develop", "--track", "origin/develop")
        self.git("-C", self.repo, "switch", "-q", "main")
        with mock.patch.object(cleanup, "own_remote", return_value=True):
            self.assertEqual(self.clean(), ["feature/follows-develop"])
        self.assertIn("develop", self.remote_branches())

    def test_a_worktree_with_ignored_files_is_kept(self):
        path = self.worktree(8, "fix/8-done")
        exclude = self.git("-C", path, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude")
        write(exclude.stdout.strip(), "local.env\n")
        write(path / "local.env", "SETTING=1\n")
        self.assertEqual(self.clean(), [])
        self.assertTrue((path / "local.env").exists())

    def ignore(self, *patterns):
        exclude = self.git("-C", self.repo, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude")
        write(exclude.stdout.strip(), "".join(p + "\n" for p in patterns))

    def worktree_with_copies(self, n):
        """A merged worktree with what itm branch and a repo with instances
        leave in it: the clone's dev.env copied, an instance's state and
        installed packages."""
        self.ignore("*.env", ".dev/", "node_modules/", "build/")
        write(self.repo / "dev.env", "SETTING=1\n")
        path = self.worktree(n, "fix/%d-done" % n)
        write(path / "dev.env", "SETTING=1\n")
        write(path / ".dev" / "instancia", "3\n")
        write(path / "node_modules" / "pkg" / "index.js", "module.exports = 1\n")
        write(path / "node_modules" / "pkg" / "test.env", "SHIPPED=1\n")
        write(path / "build" / "out.js", "built\n")
        return path

    def test_a_worktree_whose_ignored_files_are_copies_and_regenerable_is_removed(self):
        path = self.worktree_with_copies(9)
        self.assertEqual(self.clean(only_worktrees=True), ["fix/9-done"])
        self.assertFalse(path.exists())
        self.assertTrue((self.repo / "dev.env").exists())

    def test_a_worktree_whose_copy_differs_from_the_clone_is_kept(self):
        path = self.worktree_with_copies(10)
        write(path / "dev.env", "SETTING=2\n")
        self.assertEqual(self.clean(), [])
        self.assertEqual((path / "dev.env").read_text(), "SETTING=2\n")

    def test_a_worktree_with_a_configuration_file_the_clone_lacks_is_kept(self):
        path = self.worktree_with_copies(11)
        write(path / "own.env", "MINE=1\n")
        self.assertEqual(self.clean(), [])
        self.assertTrue((path / "own.env").exists())

    def test_a_configuration_file_inside_an_ignored_folder_counts_too(self):
        path = self.worktree_with_copies(12)
        write(path / "build" / "settings.local", "MINE=1\n")
        self.assertEqual(self.clean(), [])
        self.assertTrue((path / "build" / "settings.local").exists())

    def test_a_worktree_with_untracked_files_is_kept_even_with_only_copies(self):
        path = self.worktree_with_copies(13)
        write(path / "notes.txt", "untracked notes\n")
        self.assertEqual(self.clean(), [])
        self.assertTrue(path.exists())

    def test_if_the_ignored_files_cannot_be_listed_the_worktree_is_kept(self):
        path = self.worktree_with_copies(14)
        real = cleanup.git.run

        def failing(args, **kwargs):
            if "ls-files" in args:
                return real(["-C", str(path), "ls-files", "--no-such-option"], **kwargs)
            return real(args, **kwargs)

        with mock.patch.object(cleanup.git, "run", side_effect=failing):
            self.assertEqual(self.clean(), [])
        self.assertTrue(path.exists())

    def test_if_an_ignored_folder_cannot_be_read_the_worktree_is_kept(self):
        path = self.worktree_with_copies(15)
        with mock.patch.object(cleanup.os, "walk", side_effect=PermissionError("denied")):
            self.assertEqual(self.clean(), [])
        self.assertTrue(path.exists())

    def test_without_origin_main_nothing_happens(self):
        self.assertEqual(cleanup.clean_merged(self.root, self.repo, self.cfg, "trunk"), [])

    def test_remote_only_branches_go_only_on_an_own_remote_and_when_github_says_merged(self):
        self.branch("feature/remote-only")
        self.git("-C", self.repo, "switch", "-q", "main")
        self.git("-C", self.repo, "branch", "-q", "-D", "feature/remote-only")
        self.assertEqual(cleanup.clean_merged_remote(self.repo, self.cfg), [])
        with mock.patch.object(cleanup, "own_remote", return_value=True):
            with mock.patch.object(cleanup, "merged_on_github", return_value=False):
                self.assertEqual(cleanup.clean_merged_remote(self.repo, self.cfg), [])
            with mock.patch.object(cleanup, "merged_on_github", return_value=True):
                self.assertEqual(cleanup.clean_merged_remote(self.repo, self.cfg, only="feature/other"), [])
                self.assertEqual(cleanup.clean_merged_remote(self.repo, self.cfg), ["feature/remote-only"])
        self.assertNotIn("feature/remote-only", self.remote_branches())

    def test_own_remote(self):
        self.git("-C", self.repo, "remote", "set-url", "origin", "git@github.com:octo-org/demo.git")
        self.assertFalse(cleanup.own_remote(self.repo, self.cfg), "no account configured")
        write(self.root / ".itm" / "config.env", "ITM_GIT_EMAIL=dev@example.invalid\nITM_GITHUB_OWNER=Octo-Org\n")
        cfg = config.load(self.root)
        self.assertTrue(cleanup.own_remote(self.repo, cfg))
        self.git("-C", self.repo, "remote", "set-url", "origin", "git@github.com:someone-else/demo.git")
        self.assertFalse(cleanup.own_remote(self.repo, cfg))
        self.git("-C", self.repo, "remote", "set-url", "origin", str(self.tmp / "octo-org" / "demo.git"))
        self.assertFalse(cleanup.own_remote(self.repo, cfg), "not GitHub")

    def test_merged_on_github_needs_a_merged_pull_request_with_that_tip(self):
        self.git("-C", self.repo, "remote", "set-url", "origin", "git@github.com:octo-org/demo.git")

        class Fake:
            def __init__(self, pulls):
                self.pulls, self.asked = pulls, []

            def get(self, path, params=None):
                self.asked.append((path, params))
                return self.pulls

        merged = Fake([{"merged_at": "2026-01-01T00:00:00Z", "head": {"sha": "abc"}}])
        with mock.patch("issue_to_merge.github.client", return_value=merged):
            self.assertTrue(cleanup.merged_on_github(self.repo, self.cfg, "feature/x", "abc"))
            self.assertFalse(cleanup.merged_on_github(self.repo, self.cfg, "feature/x", "def"))
        self.assertEqual(merged.asked[0][1]["head"], "octo-org:feature/x")
        closed = Fake([{"merged_at": None, "head": {"sha": "abc"}}])
        with mock.patch("issue_to_merge.github.client", return_value=closed):
            self.assertFalse(cleanup.merged_on_github(self.repo, self.cfg, "feature/x", "abc"))
        from issue_to_merge.base import ItmError
        with mock.patch("issue_to_merge.github.client", side_effect=ItmError("no token")):
            self.assertFalse(cleanup.merged_on_github(self.repo, self.cfg, "feature/x", "abc"))
