"""The git side of the circuit, end to end against disposable repos and bare
remotes: catalog, clone, branch, commit, push, sync-main, update-repos and
audit. Every control has a test of its refusal. No network: the pull request
goes to a fake GitHub on 127.0.0.1."""
import contextlib
import io
import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge import cli, locks
from issue_to_merge.commands.commit import check_gofmt
from issue_to_merge.commands.mutate import lock_place
from issue_to_merge.commands.sync_main import clean_message
from issue_to_merge.github import GitHub

from .fakegithub import FakeGitHub
from .gitfixtures import EMAIL, GitCase, needs_git
from .helpers import write


class CircuitCase(GitCase):
    """A work folder with repos/demo (and its bare remote) and a way to run a
    command in it, in this process."""

    def setUp(self):
        super().setUp()
        self.cwd = os.getcwd()
        self.addCleanup(os.chdir, self.cwd)
        os.chdir(str(self.root))
        self.repo = self.new_repo("demo")
        self.remote = self.tmp / "remotes" / "demo.git"

    def itm(self, *args, stdin=None):
        """(code, stdout, stderr) of `itm <args>` run from the work folder.
        What git prints by itself is not captured."""
        out, err = io.StringIO(), io.StringIO()
        patches = [mock.patch.object(sys, "stdin", stdin)] if stdin is not None else []
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            try:
                code = cli.main([str(a) for a in args])
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def assertOk(self, result):
        code, out, err = result
        self.assertEqual(code, 0, out + err)
        return out + err

    def assertFails(self, result, *fragments):
        code, out, err = result
        self.assertNotEqual(code, 0, out + err)
        for fragment in fragments:
            self.assertIn(fragment, out + err)
        return out + err

    def head(self, repo, ref="HEAD"):
        return self.git("-C", repo, "rev-parse", ref).stdout.strip()

    def branch(self, repo):
        return self.git("-C", repo, "symbolic-ref", "--short", "HEAD").stdout.strip()

    def other_clone(self):
        """A second clone of the remote, to move main forward as someone
        else would."""
        other = self.tmp / "other"
        self.git("clone", "-q", self.remote, other)
        self.git("-C", other, "config", "user.email", EMAIL)
        self.git("-C", other, "config", "user.name", "Other")
        return other

    def advance_main(self, path="NEWS.md", content="news"):
        other = self.other_clone() if not (self.tmp / "other").exists() else self.tmp / "other"
        self.git("-C", other, "pull", "-q", "--ff-only")
        write(other / path, content + "\n")
        self.git("-C", other, "add", "--", path)
        self.git("-C", other, "commit", "-q", "-m", "chore: move main")
        self.git("-C", other, "push", "-q", "origin", "main")
        return self.head(other)

    def work_branch(self, name="feature/change"):
        self.assertOk(self.itm("branch", "demo", "--branch", name, "--task", "a change", "--offline"))


# --- catalog ----------------------------------------------------------------

@needs_git
class CatalogTest(CircuitCase):
    def setUp(self):
        super().setUp()
        write(self.root / "catalog" / "repos.tsv",
              "# name\tgroup\tdescription\ndemo\ttools\tThe demo repo\nsite\tweb\tA public site\n")

    def test_search_marks_the_cloned_ones(self):
        out = self.assertOk(self.itm("catalog", "search", "DEMO"))
        self.assertIn("* demo", out)
        self.assertNotIn("site", out)
        out = self.assertOk(self.itm("catalog", "search", "public"))
        self.assertIn("  site", out)

    def test_search_without_results_exits_with_1(self):
        self.assertFails(self.itm("catalog", "search", "nothing-like-this"), "No repo")
        self.assertFails(self.itm("catalog", "search"), "Give a text")

    def test_list_and_groups(self):
        out = self.assertOk(self.itm("catalog", "list", "web"))
        self.assertIn("site", out)
        self.assertNotIn("demo", out)
        out = self.assertOk(self.itm("catalog", "groups"))
        self.assertRegex(out, r"tools\s+1")
        self.assertRegex(out, r"web\s+1")

    def test_without_the_catalog_it_refuses(self):
        os.unlink(str(self.root / "catalog" / "repos.tsv"))
        self.assertFails(self.itm("catalog", "list"), "itm init")

    def test_a_catalog_saved_with_a_bom_reads_its_first_row(self):
        with open(str(self.root / "catalog" / "repos.tsv"), "wb") as handle:
            handle.write(b"\xef\xbb\xbfdemo\ttools\tThe demo repo\n")
        self.assertIn("* demo ", self.assertOk(self.itm("catalog", "search", "demo")))


# --- clone ------------------------------------------------------------------

@needs_git
class CloneTest(CircuitCase):
    def test_clones_with_identity_and_hooks(self):
        self.git("init", "-q", "--bare", "-b", "main", self.tmp / "remotes" / "site.git")
        self.git("-C", self.repo, "push", "-q", "--no-verify", self.tmp / "remotes" / "site.git", "main")
        out = self.assertOk(self.itm("clone", "site", "--url", self.tmp / "remotes" / "site.git"))
        site = self.root / "repos" / "site"
        self.assertIn("work branches from main", out)
        self.assertEqual(self.git("-C", site, "config", "--local", "user.email").stdout.strip(), EMAIL)
        hooks = self.git("-C", site, "config", "--local", "core.hooksPath").stdout.strip()
        self.assertEqual(hooks, (self.root / ".itm" / "hooks").resolve().as_posix())
        # Again: already cloned, only put in order.
        self.git("-C", site, "config", "--local", "--unset", "core.hooksPath")
        out = self.assertOk(self.itm("clone", "site", "--url", self.tmp / "remotes" / "site.git"))
        self.assertIn("already cloned", out)
        self.assertEqual(self.git("-C", site, "config", "--local", "core.hooksPath").stdout.strip(), hooks)

    def test_names_that_are_not_repos_are_refused(self):
        for name in (".wt", "..", "a b", "../x", "bad_owner!/demo", "a/b/c"):
            self.assertFails(self.itm("clone", name), "not a")
        self.assertFalse((self.root / "x").exists())

    def test_a_folder_that_is_not_a_repo_is_not_touched(self):
        (self.root / "repos" / "plain").mkdir()
        self.assertFails(self.itm("clone", "plain", "--url", self.remote), "is not a git repo")

    def test_a_clone_of_another_repo_with_the_same_name_is_refused(self):
        self.git("-C", self.repo, "remote", "set-url", "origin", "https://github.com/octo-org/demo.git")
        self.assertFails(self.itm("clone", "other-org/demo"), "already a clone of octo-org/demo")

    def test_url_takes_one_repo_and_a_bare_name(self):
        self.assertFails(self.itm("clone", "a", "b", "--url", self.remote), "one repo")
        self.assertFails(self.itm("clone", "octo-org/a", "--url", self.remote), "only the name")

    def test_a_url_with_credentials_is_refused_without_showing_it(self):
        secret = "dummy-value-not-shown"
        for url in ("https://user:%s@example.invalid/x.git" % secret, "https://%s@example.invalid/x.git" % secret):
            out = self.assertFails(self.itm("clone", "site", "--url", url), "credentials before the host")
            self.assertNotIn(secret, out)
        self.assertFalse((self.root / "repos" / "site").exists())

    def test_without_identity_nothing_is_cloned(self):
        os.unlink(str(self.root / ".itm" / "config.env"))
        self.assertFails(self.itm("clone", "site", "--url", self.remote), "no identity")
        self.assertFalse((self.root / "repos" / "site").exists())

    def test_a_failed_clone_leaves_nothing(self):
        self.assertFails(self.itm("clone", "gone", "--url", self.tmp / "remotes" / "gone.git"))
        self.assertFalse((self.root / "repos" / "gone").exists())


# --- branch -----------------------------------------------------------------

@needs_git
class BranchTest(CircuitCase):
    def test_from_the_up_to_date_default_branch_with_its_plan(self):
        tip = self.advance_main()
        write(self.root / "journal" / "requests" / "r.md", "the request\n")
        out = self.assertOk(self.itm("branch", "demo", "--branch", "feature/thing", "--task", "do the thing",
                                     "--ref", "journal/requests/r.md"))
        self.assertIn("Branch feature/thing created", out)
        self.assertEqual(self.branch(self.repo), "feature/thing")
        self.assertEqual(self.head(self.repo), tip)
        self.assertEqual(self.head(self.repo, "main"), tip)
        config = lambda key: self.git("-C", self.repo, "config", "branch.feature/thing." + key).stdout.strip()
        self.assertEqual(config("itmtarget"), "main")
        self.assertEqual(config("itmtask"), "do the thing")
        self.assertEqual(config("itmrefs"), "journal/requests/r.md")

    def test_names_outside_the_policy_are_refused(self):
        for name, said in (("main", "not valid"), ("develop", "not valid"), ("topic/x", "policy"),
                           ("feature/a..b", "not a valid branch name")):
            self.assertFails(self.itm("branch", "demo", "--branch", name, "--task", "t", "--offline"), said)
        self.assertFails(self.itm("branch", "demo", "--branch", "feature/x", "--task", " ", "--offline"), "--task")
        # A missing argument answers with a complete command, with what was given.
        self.assertFails(self.itm("branch", "demo"), 'itm branch demo --branch feature/<slug> --task "<what is done>"\n',
                         'itm branch demo --branch feature/<n>-<slug> --task "<what is done>" --worktree')
        self.assertFails(self.itm("branch", "demo", "--branch", "fix/7-x"), "needs --task",
                         'itm branch demo --branch fix/7-x --task "<what is done>"')
        self.assertFails(self.itm("branch", "demo", "--task", "do it", "--worktree"), "needs --branch",
                         'itm branch demo --branch feature/<slug> --task "do it" --worktree')
        self.assertFails(self.itm("branch"), "itm branch <repo> --branch")
        self.assertFails(self.itm("branch", "demo", "--branch", "feature/x", "--task", "t", "--ref", "nope.md"),
                         "does not exist")
        self.assertEqual(self.branch(self.repo), "main")

    def test_an_existing_branch_is_refused(self):
        self.work_branch("feature/x")
        self.git("-C", self.repo, "switch", "-q", "main")
        self.assertFails(self.itm("branch", "demo", "--branch", "feature/x", "--task", "t", "--offline"),
                         "already exists")

    def test_a_clone_that_may_be_of_another_session_is_not_moved(self):
        write(self.repo / "loose.txt", "x\n")
        self.assertFails(self.itm("branch", "demo", "--branch", "feature/x", "--task", "t", "--offline"),
                         "untracked", "--worktree")
        os.unlink(str(self.repo / "loose.txt"))
        write(self.repo / "README.md", "changed\n")
        self.assertFails(self.itm("branch", "demo", "--branch", "feature/x", "--task", "t", "--offline"),
                         "uncommitted changes")
        self.git("-C", self.repo, "checkout", "-q", "--", "README.md")
        self.work_branch("feature/first")
        self.assertAccepted(self.commit_file(self.repo, "a.txt", "work"))
        self.assertFails(self.itm("branch", "demo", "--branch", "feature/x", "--task", "t", "--offline"),
                         "commits that are not in origin/main")
        self.assertEqual(self.branch(self.repo), "feature/first")

    def test_a_local_main_with_its_own_commits_stops_it(self):
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "--allow-empty", "-m", "local only")
        self.assertFails(self.itm("branch", "demo", "--branch", "feature/x", "--task", "t"),
                         "has commits that are not in origin/main")

    def test_a_detached_head_with_its_own_commits_is_not_moved(self):
        self.git("-C", self.repo, "checkout", "-q", "--detach")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "--allow-empty", "-m", "detached work")
        self.assertFails(self.itm("branch", "demo", "--branch", "feature/x", "--task", "t", "--offline"),
                         "a detached HEAD")
        self.git("-C", self.repo, "checkout", "-q", "--detach", "origin/main")
        self.assertOk(self.itm("branch", "demo", "--branch", "feature/x", "--task", "t", "--offline"))

    def test_not_from_a_worktree_name(self):
        self.assertOk(self.itm("branch", "demo", "--branch", "fix/7-x", "--task", "t", "--worktree", "--offline"))
        self.assertFails(self.itm("branch", "demo@7", "--branch", "fix/8-y", "--task", "t", "--offline"),
                         "is a worktree")

    def test_a_name_left_on_origin_and_not_merged_is_refused(self):
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "main:refs/heads/feature/x")
        self.git("-C", self.repo, "fetch", "-q")
        self.assertFails(self.itm("branch", "demo", "--branch", "feature/x", "--task", "t"),
                         "already exists on origin")

    def test_worktree_from_origin_without_touching_the_clone(self):
        write(self.repo / ".gitignore", ".env\nbuild/\n")
        self.git("-C", self.repo, "add", ".gitignore")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "ignore")
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "main")
        write(self.repo / ".env", "LOCAL=1\n")
        write(self.repo / "build" / "out.bin", "built\n")
        write(self.repo / "loose.txt", "another session's\n")
        tip = self.advance_main()
        out = self.assertOk(self.itm("branch", "demo", "--branch", "fix/7-thing", "--task", "issue 7",
                                     "--worktree"))
        tree = self.root / "repos" / ".wt" / "demo-7"
        self.assertIn("demo@7", out)
        self.assertEqual(self.branch(tree), "fix/7-thing")
        self.assertEqual(self.head(tree), tip)
        self.assertEqual((tree / ".env").read_text(encoding="utf-8"), "LOCAL=1\n")
        self.assertNotIn("LOCAL=1", out)
        self.assertFalse((tree / "build").exists())
        # The clone: same branch, same main, its loose file still there.
        self.assertEqual(self.branch(self.repo), "main")
        self.assertNotEqual(self.head(self.repo, "main"), tip)
        self.assertTrue((self.repo / "loose.txt").exists())

    def test_worktree_refusals(self):
        self.assertFails(self.itm("branch", "demo", "--branch", "fix/thing", "--task", "t", "--worktree"),
                         "issue number")
        self.assertOk(self.itm("branch", "demo", "--branch", "fix/7-one", "--task", "t", "--worktree", "--offline"))
        self.assertFails(self.itm("branch", "demo", "--branch", "fix/7-two", "--task", "t", "--worktree",
                                  "--offline"), "already exists")
        shutil.rmtree(str(self.root / "repos" / ".wt" / "demo-7"))
        self.assertFails(self.itm("branch", "demo", "--branch", "feature/7-two", "--task", "t", "--worktree",
                                  "--offline"), "worktree prune")
        self.git("-C", self.repo, "worktree", "prune")
        self.assertFails(self.itm("branch", "demo", "--branch", "feature/7-two", "--task", "t", "--worktree",
                                  "--offline"), "already a branch for issue 7")
        self.assertFails(self.itm("branch", "demo@7", "--branch", "fix/8-x", "--task", "t", "--worktree"),
                         "no worktree")


# --- commit -----------------------------------------------------------------

@needs_git
class CommitTest(CircuitCase):
    def test_commits_with_the_diffstat_first(self):
        self.work_branch()
        write(self.repo / "a.txt", "a\n")
        out = self.assertOk(self.itm("commit", "demo", "--stage-all", "-m", "feat: add a", "-m", "The body."))
        self.assertIn("Changes to commit in demo", out)
        message = self.git("-C", self.repo, "log", "-1", "--format=%B").stdout.strip()
        self.assertEqual(message, "feat: add a\n\nThe body.")

    def test_the_message_from_the_standard_input(self):
        self.work_branch()
        write(self.repo / "a.txt", "a\n")
        stdin = mock.Mock()
        stdin.buffer = io.BytesIO("feat: from stdin\n\nWith a body.\n".encode("utf-8"))
        self.assertOk(self.itm("commit", "demo", "--stage-all", "-F", "-", stdin=stdin))
        self.assertEqual(self.git("-C", self.repo, "log", "-1", "--format=%s").stdout.strip(), "feat: from stdin")
        empty = mock.Mock()
        empty.buffer = io.BytesIO(b"  \n")
        write(self.repo / "b.txt", "b\n")
        self.assertFails(self.itm("commit", "demo", "--stage-all", "-F", "-", stdin=empty), "came empty")

    def test_refusals(self):
        write(self.repo / "a.txt", "a\n")
        self.assertFails(self.itm("commit", "demo", "--stage-all", "-m", "on main"), "Nothing is committed")
        self.git("-C", self.repo, "reset", "-q")
        self.git("-C", self.repo, "switch", "-q", "-c", "topic/x")
        self.assertFails(self.itm("commit", "demo", "--stage-all", "-m", "x"), "not an allowed work branch")
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/x")
        self.assertFails(self.itm("commit", "demo", "-m", "nothing staged"), "no staged changes")
        self.assertFails(self.itm("commit", "demo", "-F", "missing.txt"), "does not exist")
        self.assertFails(self.itm("commit", "nope", "-m", "x"), "itm clone nope")

    def test_the_hooks_still_refuse_through_the_command(self):
        self.work_branch()
        write(self.repo / "a.txt", "a\n")
        code, _, _ = self.itm("commit", "demo", "--stage-all", "-m", "chore: as the parent repo says")
        self.assertNotEqual(code, 0)
        self.assertEqual(self.git("-C", self.repo, "rev-list", "--count", "main..HEAD").stdout.strip(), "0")

    def test_drifted_identity_and_hooks_are_put_back(self):
        self.work_branch()
        self.git("-C", self.repo, "config", "--local", "core.hooksPath", ".husky")
        self.git("-C", self.repo, "config", "--local", "user.email", "someone@example.invalid")
        write(self.repo / "a.txt", "a\n")
        out = self.assertOk(self.itm("commit", "demo", "--stage-all", "-m", "feat: a"))
        self.assertIn("Identity applied", out)
        self.assertIn("hooks turned on", out)
        self.assertEqual(self.git("-C", self.repo, "log", "-1", "--format=%ae").stdout.strip(), EMAIL)

    def test_not_while_a_mutation_runs_on_that_worktree(self):
        self.assertOk(self.itm("branch", "demo", "--branch", "fix/7-x", "--task", "t", "--worktree", "--offline"))
        tree = self.root / "repos" / ".wt" / "demo-7"
        work, name, where = lock_place(str(tree), str(tree / ".git"))
        self.assertEqual((Path(work), name, where), (self.root, "demo@7", None))
        write(tree / "a.txt", "a\n")
        with locks.take(self.root, "demo@7", "mutate", what="another itm mutate"):
            self.assertFails(self.itm("commit", "demo@7", "--stage-all", "-m", "feat: a"),
                             "a mutation run is changing demo@7", "itm commit does not run meanwhile")
            # The clone is another copy: it is not held.
            self.assertIsNone(locks.held(self.root, "demo", "mutate"))
        self.assertOk(self.itm("commit", "demo@7", "--stage-all", "-m", "feat: a"))

    def test_mutate_and_commit_share_the_lock_of_the_work_folder(self):
        """itm mutate on a repo of the work folder takes .itm/locks/, the lock
        itm commit looks at: a second taker of either kind is refused."""
        work, name, where = lock_place(str(self.repo), str(self.repo / ".git"))
        self.assertEqual((Path(work), name, where), (self.root, "demo", None))
        with locks.take(work, name, "mutate"):
            self.assertIsNotNone(locks.held(self.root, "demo", "mutate"))
            self.work_branch()
            write(self.repo / "a.txt", "a\n")
            self.assertFails(self.itm("commit", "demo", "--stage-all", "-m", "feat: a"), "mutation run")
        self.assertIsNone(locks.held(self.root, "demo", "mutate"))

    def test_go_files_without_gofmt_warn_and_go_on(self):
        self.work_branch()
        write(self.repo / "main.go", "package main\n")
        self.git("-C", self.repo, "add", "main.go")
        err = io.StringIO()
        with mock.patch("shutil.which", return_value=None), contextlib.redirect_stderr(err):
            check_gofmt(self.repo)
        self.assertIn("gofmt is not installed", err.getvalue())

    @unittest.skipIf(os.name == "nt", "the fake gofmt is a sh script")
    def test_go_files_that_gofmt_lists_stop_the_commit(self):
        self.work_branch()
        fake = self.tmp / "gofmt"
        write(fake, "#!/bin/sh\ncontent=$(cat)\ncase \"$content\" in *BAD*) echo '<standard input>';; esac\n")
        os.chmod(str(fake), 0o755)
        write(self.repo / "ok.go", "package main\n")
        self.git("-C", self.repo, "add", "ok.go")
        check_gofmt(self.repo, gofmt=str(fake))
        write(self.repo / "bad.go", "package main // BAD\n")
        self.git("-C", self.repo, "add", "bad.go")
        with self.assertRaisesRegex(Exception, "bad.go"):
            check_gofmt(self.repo, gofmt=str(fake))


# --- push -------------------------------------------------------------------

@needs_git
class PushTest(CircuitCase):
    PULLS = "/repos/octo-org/demo/pulls"

    def setUp(self):
        super().setUp()
        # The pull requests go to a fake GitHub, never to the credential store nor to the network.
        self.api = FakeGitHub()
        self.addCleanup(self.api.close)
        self.api.routes[("GET", self.PULLS)] = (200, [])
        patcher = mock.patch("issue_to_merge.github.client", side_effect=lambda cfg: self.api.client())
        patcher.start()
        self.addCleanup(patcher.stop)

    def committed_branch(self):
        self.work_branch("feature/change")
        self.assertAccepted(self.commit_file(self.repo, "a.txt", "a", "feat: a"))

    def github_origin(self):
        """origin reads as GitHub (fetches would go there); pushes go to the
        bare remote."""
        self.git("-C", self.repo, "remote", "set-url", "origin", "https://github.com/octo-org/demo.git")
        self.git("-C", self.repo, "remote", "set-url", "--push", "origin", self.remote)

    def test_without_commits_of_its_own_nothing_is_pushed(self):
        self.work_branch()
        self.assertFails(self.itm("push", "demo"), "nothing to push")
        self.assertFails(self.itm("push", "demo", "--dry-run"), "dry run")
        self.assertEqual(self.git("ls-remote", "--heads", self.remote, "feature/change").stdout, "")

    def test_not_from_main(self):
        self.assertFails(self.itm("push", "demo"), "Nothing is committed or pushed on main")

    def test_a_base_that_was_never_fetched_is_refused(self):
        self.committed_branch()
        for extra in ([], ["--dry-run"]):
            self.assertFails(self.itm("push", "demo", "--base", "release", *extra), "There is no origin/release")
        self.assertFails(self.itm("push", "demo", "--base", "a..b"), "not a branch name")
        self.assertEqual(self.git("ls-remote", "--heads", self.remote, "feature/change").stdout, "")

    def test_dry_run_shows_the_commits_and_pushes_nothing(self):
        self.committed_branch()
        self.github_origin()
        write(self.tmp / "body.md", "What changes.\n\nCloses #3\n")
        out = self.assertOk(self.itm("push", "demo", "--pr", "--title", "Add a", "--body-file",
                                     self.tmp / "body.md", "--dry-run"))
        self.assertIn("commits it would push", out)
        self.assertIn("feat: a", out)
        self.assertIn("no findings", out)
        self.assertEqual(self.git("ls-remote", "--heads", self.remote, "feature/change").stdout, "")

    def test_the_text_of_the_pull_request_goes_through_the_policy(self):
        self.committed_branch()
        self.assertFails(self.itm("push", "demo", "--pr", "--title", "As the parent repo says", "--body", "x",
                                  "--dry-run"), "work folder leak")
        token = "ghp_" + "Ab3d" * 9
        code, out, err = self.itm("push", "demo", "--pr", "--title", "t", "--body", "token = '%s'" % token)
        self.assertNotEqual(code, 0)
        self.assertNotIn(token, out + err)
        self.assertIn("content hidden", out + err)
        self.assertEqual(self.git("ls-remote", "--heads", self.remote, "feature/change").stdout, "")

    def test_a_closing_word_github_does_not_read_is_refused(self):
        self.committed_branch()
        self.assertFails(self.itm("push", "demo", "--pr", "--title", "t", "--body", "Cierra #4", "--dry-run"),
                         '"Cierra #4" does not close', "Closes #4")
        self.github_origin()
        self.assertOk(self.itm("push", "demo", "--pr", "--title", "t", "--body", "Cierra #4\n\nCloses #4",
                               "--dry-run"))

    def test_the_pull_request_needs_its_text(self):
        self.committed_branch()
        self.assertFails(self.itm("push", "demo", "--pr", "--body", "x"), "--title")
        self.assertFails(self.itm("push", "demo", "--pr", "--title", "t"), "--body")
        self.assertFails(self.itm("push", "demo", "--title", "t"), "go with --pr")

    def test_a_push_records_the_pushed_commit(self):
        self.committed_branch()
        out = self.assertOk(self.itm("push", "demo"))
        self.assertIn("Branch pushed", out)
        remote = self.git("ls-remote", "--heads", self.remote, "feature/change").stdout.split()[0]
        self.assertEqual(remote, self.head(self.repo))
        self.assertEqual(self.git("-C", self.repo, "config", "branch.feature/change.itmpushed").stdout.strip(),
                         remote)

    def test_a_pull_request_on_a_remote_that_is_not_github_pushes_nothing(self):
        self.committed_branch()
        self.assertFails(self.itm("push", "demo", "--pr", "--title", "t", "--body", "b"), "is not GitHub")
        self.assertFails(self.itm("push", "demo", "--pr", "--title", "t", "--body", "b", "--dry-run"),
                         "is not GitHub")
        self.assertEqual(self.git("ls-remote", "--heads", self.remote, "feature/change").stdout, "")

    def own_account(self):
        write(self.root / ".itm" / "config.env", "ITM_GIT_EMAIL=%s\nITM_GIT_NAME=Dev Example\n"
              "ITM_GIT_PROTOCOL=https\nITM_GITHUB_OWNER=octo-org\n" % EMAIL)
        self.api.routes[("GET", "/repos/octo-org/demo")] = (200, {"delete_branch_on_merge": True})

    def open_pr(self, number=5, title="Add a", body="Closes #3", state="open", merged_at=None):
        """GitHub keeps this pull request of feature/change: listed while it
        is open, and the PATCH changes it."""
        pr = {"number": number, "state": state, "merged_at": merged_at, "title": title, "body": body,
              "html_url": "https://github.com/octo-org/demo/pull/%d" % number,
              "head": {"ref": "feature/change"}, "base": {"ref": "main"}}
        self.api.routes[("GET", self.PULLS)] = lambda request: (200, [pr] if pr["state"] == "open" else [])
        path = "%s/%d" % (self.PULLS, number)

        def patch(request):
            pr.update(request.json())
            return 200, pr
        self.api.routes[("PATCH", path)] = patch
        self.api.routes[("GET", path)] = lambda request: (200, pr)
        self.api.routes[("POST", self.PULLS)] = (201, {"number": number + 1, "html_url": "https://github.com/x/y"})
        return pr

    def test_the_pull_request_is_opened_against_the_recorded_target(self):
        self.committed_branch()
        self.github_origin()
        self.own_account()
        self.api.routes[("POST", self.PULLS)] = (201, {"number": 5, "html_url": "https://github.com/octo-org/demo/pull/5"})
        out = self.assertOk(self.itm("push", "demo", "--pr", "--title", "Add a", "--body", "Closes #3"))
        self.assertIn("Pull request #5 opened against main", out)
        lookup = self.api.sent("GET", self.PULLS)
        self.assertEqual(len(lookup), 1)
        self.assertEqual(lookup[0].query, {"head": ["octo-org:feature/change"], "base": ["main"], "state": ["open"]})
        self.assertEqual([r.json() for r in self.api.sent("POST")],
                         [{"title": "Add a", "head": "feature/change", "base": "main", "body": "Closes #3",
                           "draft": False}])
        self.assertEqual(self.api.sent("PATCH"), [])
        self.assertEqual(self.git("-C", self.repo, "config", "itm.deleteBranchOnMerge").stdout.strip(), "true")

    def test_a_second_push_updates_the_open_pull_request(self):
        self.committed_branch()
        self.github_origin()
        self.own_account()
        pr = self.open_pr(body="First line.\n\nCloses #3")
        self.assertAccepted(self.commit_file(self.repo, "b.txt", "b", "feat: b"))
        out = self.assertOk(self.itm("push", "demo", "--pr", "--title", "Add a and b", "--body",
                                     "First line.\nNow b too.\n\nRefs #3"))
        self.assertIn("Pull request #5 is open against main", out)
        self.assertIn("title: 'Add a' -> 'Add a and b'", out)
        self.assertIn("-Closes #3", out)
        self.assertIn("+Refs #3", out)
        self.assertIn("Pull request #5 updated (title and body)", out)
        self.assertEqual(self.api.sent("POST"), [])
        self.assertEqual([r.json() for r in self.api.sent("PATCH")],
                         [{"title": "Add a and b", "body": "First line.\nNow b too.\n\nRefs #3"}])
        self.assertEqual(pr["title"], "Add a and b")
        # Read back after the PATCH.
        self.assertEqual(len(self.api.sent("GET", self.PULLS + "/5")), 1)
        remote = self.git("ls-remote", "--heads", self.remote, "feature/change").stdout.split()[0]
        self.assertEqual(remote, self.head(self.repo))
        self.assertEqual(self.git("-C", self.repo, "config", "branch.feature/change.itmpushed").stdout.strip(),
                         remote)

    def test_an_update_github_does_not_show_fails(self):
        self.committed_branch()
        self.github_origin()
        pr = self.open_pr()
        self.api.routes[("PATCH", self.PULLS + "/5")] = (200, pr)
        self.assertFails(self.itm("push", "demo", "--pr", "--title", "New", "--body", "Closes #3"),
                         "GitHub shows a title or a body different")

    def test_a_refused_body_stops_the_update_before_anything_leaves(self):
        self.committed_branch()
        self.github_origin()
        self.open_pr()
        token = "ghp_" + "Ab3d" * 9
        for body in ("Built in %s\n\nCloses #3" % (self.root / "repos" / "demo"), "token = '%s'" % token,
                     "Cierra #3"):
            for extra in ([], ["--dry-run"]):
                code, out, err = self.itm("push", "demo", "--pr", "--title", "t", "--body", body, *extra)
                self.assertNotEqual(code, 0, out + err)
                self.assertNotIn(token, out + err)
                self.assertIn("Nothing was pushed", out + err)
        self.assertEqual(self.git("ls-remote", "--heads", self.remote, "feature/change").stdout, "")
        self.assertEqual([r for r in self.api.requests if r.method != "GET"], [])

    def test_dry_run_shows_the_update_and_changes_nothing(self):
        self.committed_branch()
        self.github_origin()
        pr = self.open_pr(body="Old body.")
        out = self.assertOk(self.itm("push", "demo", "--pr", "--title", "New title", "--body", "New body.",
                                     "--dry-run"))
        self.assertIn("#5 is open against main; the push would update", out)
        self.assertIn("title: 'Add a' -> 'New title'", out)
        self.assertIn("-Old body.", out)
        self.assertIn("+New body.", out)
        self.assertEqual([r for r in self.api.requests if r.method != "GET"], [])
        self.assertEqual(pr["title"], "Add a")
        self.assertEqual(self.git("ls-remote", "--heads", self.remote, "feature/change").stdout, "")

    def test_dry_run_without_an_open_one_says_it_would_open_it(self):
        self.committed_branch()
        self.github_origin()
        out = self.assertOk(self.itm("push", "demo", "--pr", "--title", "t", "--body", "b", "--dry-run"))
        self.assertIn("none open against main; the push would open one", out)
        self.api.routes.pop(("GET", self.PULLS))
        out = self.assertOk(self.itm("push", "demo", "--pr", "--title", "t", "--body", "b", "--dry-run"))
        self.assertIn("could not be read whether one is already open", out)

    def test_a_closed_or_merged_pull_request_is_not_edited(self):
        for merged_at in (None, "2026-01-01T00:00:00Z"):
            with self.subTest(merged=bool(merged_at)):
                self.api.requests.clear()
                pr = self.open_pr(state="closed", merged_at=merged_at)
                if not (self.repo / "a.txt").exists():
                    self.committed_branch()
                    self.github_origin()
                out = self.assertOk(self.itm("push", "demo", "--pr", "--title", "Again", "--body", "b"))
                self.assertIn("Pull request #6 opened against main", out)
                self.assertEqual(self.api.sent("PATCH"), [])
                self.assertEqual(pr["title"], "Add a")

    def test_a_listed_pull_request_that_is_not_open_is_not_edited(self):
        """Whatever the filter of the API answers, only an open one of this
        head and base is updated."""
        self.committed_branch()
        self.github_origin()
        pr = self.open_pr()
        for change in ({"state": "closed"}, {"merged_at": "2026-01-01T00:00:00Z"}, {"base": {"ref": "release"}},
                       {"head": {"ref": "feature/other"}}):
            with self.subTest(change=change):
                self.api.requests.clear()
                listed = dict(pr, **change)
                self.api.routes[("GET", self.PULLS)] = (200, [listed])
                self.assertOk(self.itm("push", "demo", "--pr", "--title", "Again", "--body", "b"))
                self.assertEqual(self.api.sent("PATCH"), [])
                self.assertEqual(len(self.api.sent("POST", self.PULLS)), 1)

    def test_a_look_up_that_fails_pushes_nothing(self):
        self.committed_branch()
        self.github_origin()
        self.api.routes[("GET", self.PULLS)] = (500, {"message": "boom"})
        self.assertFails(self.itm("push", "demo", "--pr", "--title", "t", "--body", "b"),
                         "could not be read whether feature/change already has an open pull request")
        self.assertEqual(self.git("ls-remote", "--heads", self.remote, "feature/change").stdout, "")
        self.assertEqual(self.api.sent("POST"), [])

    def test_draft_does_not_change_an_open_pull_request(self):
        self.committed_branch()
        self.github_origin()
        self.open_pr()
        out = self.assertOk(self.itm("push", "demo", "--pr", "--draft", "--title", "Add a", "--body", "Closes #3"))
        self.assertIn("--draft does not change", out)
        self.assertIn("already say that", out)
        self.assertEqual([r.json() for r in self.api.sent("PATCH")], [{"title": "Add a", "body": "Closes #3"}])


# --- sync-main --------------------------------------------------------------

@needs_git
class SyncMainTest(CircuitCase):
    def test_up_to_date_does_nothing(self):
        self.work_branch()
        self.assertIn("already contains", self.assertOk(self.itm("sync-main", "demo")))

    def test_brings_main_into_the_branch(self):
        self.work_branch()
        self.assertAccepted(self.commit_file(self.repo, "a.txt", "a", "feat: a"))
        tip = self.advance_main()
        self.assertOk(self.itm("sync-main", "demo"))
        self.git("-C", self.repo, "merge-base", "--is-ancestor", tip, "HEAD")
        self.assertEqual(self.branch(self.repo), "feature/change")

    def test_uncommitted_changes_stop_it_unless_asked(self):
        self.work_branch()
        self.advance_main()
        write(self.repo / "README.md", "mine\n")
        write(self.repo / "new.txt", "new\n")
        self.assertFails(self.itm("sync-main", "demo"), "--with-changes")
        self.assertOk(self.itm("sync-main", "demo", "--with-changes"))
        self.assertTrue((self.repo / "NEWS.md").exists())
        self.assertEqual((self.repo / "README.md").read_text(encoding="utf-8"), "mine\n")
        self.assertTrue((self.repo / "new.txt").exists())
        self.assertEqual(self.git("-C", self.repo, "stash", "list").stdout, "")

    def test_only_its_own_stash_entry_is_applied(self):
        """The stash list is shared by every worktree: an older entry of
        someone else is neither applied nor dropped."""
        self.work_branch()
        write(self.repo / "theirs.txt", "of another session\n")
        self.git("-C", self.repo, "stash", "push", "-u", "-q", "-m", "another session")
        self.advance_main()
        write(self.repo / "README.md", "mine\n")
        self.assertOk(self.itm("sync-main", "demo", "--with-changes"))
        self.assertFalse((self.repo / "theirs.txt").exists())
        self.assertIn("another session", self.git("-C", self.repo, "stash", "list").stdout)

    def test_conflicts_are_listed_and_the_message_is_cleaned(self):
        self.work_branch()
        self.assertAccepted(self.commit_file(self.repo, "README.md", "branch side", "feat: readme"))
        self.advance_main("README.md", "main side")
        code, out, err = self.itm("sync-main", "demo")
        self.assertEqual(code, 1)
        self.assertIn("Conflicts to resolve", err)
        self.assertIn("README.md", err)
        git_dir = self.git("-C", self.repo, "rev-parse", "--absolute-git-dir").stdout.strip()
        message = Path(git_dir, "MERGE_MSG").read_text(encoding="utf-8")
        self.assertNotIn("#", message)
        self.assertIn("Merge", message)

    def test_repeated_numbers_warn(self):
        self.work_branch()
        self.assertAccepted(self.commit_file(self.repo, "db/0007_mine.sql", "select 1;", "feat: migration"))
        self.advance_main("db/0007_theirs.sql", "select 2;")
        out = self.assertOk(self.itm("sync-main", "demo"))
        self.assertIn("db/0007_mine.sql (of the branch) and db/0007_theirs.sql", out)

    def test_clean_message(self):
        text = "Merge branch 'x'\n\n# Conflicts:\n#\ta.txt\n#\n# It looks like...\n"
        self.assertEqual(clean_message(text), "Merge branch 'x'\n")


# --- update-repos -----------------------------------------------------------

@needs_git
class UpdateReposTest(CircuitCase):
    def test_fast_forwards_a_clone_behind(self):
        tip = self.advance_main()
        out = self.assertOk(self.itm("update-repos"))
        self.assertIn("UPDATED: +1", out)
        self.assertEqual(self.head(self.repo), tip)

    def test_dry_run_only_reports(self):
        self.advance_main()
        before = self.head(self.repo)
        out = self.assertOk(self.itm("update-repos", "--dry-run"))
        self.assertIn("pending: 1 commit(s) behind", out)
        self.assertEqual(self.head(self.repo), before)

    def test_a_merged_branch_in_use_goes_back_to_main_and_is_deleted(self):
        self.work_branch()
        self.assertAccepted(self.commit_file(self.repo, "a.txt", "a", "feat: a"))
        self.git("-C", self.repo, "push", "-q", "-u", "origin", "feature/change")
        other = self.other_clone()
        self.git("-C", other, "merge", "-q", "--no-ff", "-m", "Merge feature/change", "origin/feature/change")
        self.git("-C", other, "push", "-q", "origin", "main")
        out = self.assertOk(self.itm("update-repos", "demo"))
        self.assertIn("feature/change merged: now on main", out)
        self.assertEqual(self.branch(self.repo), "main")
        self.assertEqual(self.head(self.repo), self.head(other))
        self.assertEqual(self.git("-C", self.repo, "branch", "--list", "feature/change").stdout, "")

    def test_changes_and_unpushed_commits_are_skipped(self):
        write(self.repo / "README.md", "changed\n")
        self.advance_main()
        out = self.assertOk(self.itm("update-repos"))
        self.assertIn("SKIPPED: uncommitted changes", out)
        self.git("-C", self.repo, "checkout", "-q", "--", "README.md")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "--allow-empty", "-m", "local")
        out = self.assertOk(self.itm("update-repos", "demo"))
        self.assertIn("SKIPPED: 1 commit(s) not pushed, 1 behind", out)

    def test_a_remote_that_cannot_be_fetched_fails(self):
        self.git("-C", self.repo, "remote", "set-url", "origin", self.tmp / "remotes" / "gone.git")
        self.assertFails(self.itm("update-repos"), "FAILED")


# --- audit ------------------------------------------------------------------

@needs_git
class AuditTest(CircuitCase):
    def test_a_clean_repo_has_no_findings(self):
        self.assertIn("No findings", self.assertOk(self.itm("audit", "demo")))

    def test_findings_in_the_content(self):
        write(self.repo / "notes.md", "from the parent repo\n")
        token = "ghp_" + "Zx9y" * 9
        write(self.repo / "config.py", "token = '%s'\n" % token)
        write(self.repo / "AGENTS.md", "rules\n")
        out = self.assertFails(self.itm("audit", "demo"), "work folder leak | notes.md:1 [uncommitted]",
                               "credential | config.py:1", "uncommitted path | AGENTS.md")
        self.assertNotIn(token, out)

    def test_lines_of_another_person_are_for_information(self):
        write(self.repo / "notes.md", "from the parent repo\n")
        self.git("-C", self.repo, "add", "notes.md")
        env = dict(os.environ, GIT_AUTHOR_EMAIL="other@example.invalid", GIT_AUTHOR_NAME="Other")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "notes", env=env)
        out = self.assertOk(self.itm("audit", "demo"))
        self.assertIn("(for information) work folder leak", out)

    def test_a_form_feed_does_not_move_the_blame_to_another_line(self):
        """git blame counts only \\n: a line after a form feed is still
        attributed to the person who wrote it."""
        env = dict(os.environ, GIT_AUTHOR_EMAIL="other@example.invalid", GIT_AUTHOR_NAME="Other")
        write(self.repo / "page.txt", "one\fstill one\nfrom another person\n")
        self.git("-C", self.repo, "add", "page.txt")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "page", env=env)
        with open(str(self.repo / "page.txt"), "a", encoding="utf-8", newline="\n") as handle:
            handle.write("mine, about the parent repo\n")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-am", "mine")
        self.assertFails(self.itm("audit", "demo"), "work folder leak | page.txt:3 [yours]")

    def test_a_leak_line_with_a_credential_hides_it(self):
        token = "ghp_" + "Mn4b" * 9
        write(self.repo / "notes.md", "from the parent repo: token = '%s'\n" % token)
        out = self.assertFails(self.itm("audit", "demo"), "work folder leak | notes.md:1")
        self.assertNotIn(token, out)

    def test_a_history_that_cannot_be_read_is_not_clean(self):
        from issue_to_merge import gitutil
        real = gitutil.out

        def failing(args, cwd=None, env=None):
            return None if "--format=ITMMSG %H%n%B" in args else real(args, cwd=cwd, env=env)

        with mock.patch.object(gitutil, "out", side_effect=failing):
            self.assertFails(self.itm("audit", "--history", "demo"), "could not be read")

    def test_the_agents_profile_may_version_agent_configuration(self):
        write(self.repo / "AGENTS.md", "rules\n")
        self.assertFails(self.itm("audit", "demo"), "AGENTS.md")
        write(self.root / "catalog" / "profiles.tsv", "demo\tagents\ta tool for agents\n")
        self.assertOk(self.itm("audit", "demo"))
        write(self.root / "catalog" / "profiles.tsv", "demo\tnot-a-profile\twhy\n")
        self.assertFails(self.itm("audit", "demo"))

    def test_history_finds_what_was_removed(self):
        token = "ghp_" + "Qw7e" * 9
        write(self.repo / "old.py", "token = '%s'\n" % token)
        self.git("-C", self.repo, "add", "old.py")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "add old")
        self.git("-C", self.repo, "rm", "-q", "old.py")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "chore: as the parent repo says")
        self.assertOk(self.itm("audit", "demo"))
        out = self.assertFails(self.itm("audit", "--history", "demo"), "credential", "commit message")
        self.assertNotIn(token, out)

    def test_any_git_repo_by_its_path_and_refusals(self):
        other = self.init(self.tmp / "elsewhere")
        write(other / "x.md", "parent workspace\n")
        self.assertFails(self.itm("audit", str(other)), "work folder leak")
        self.assertFails(self.itm("audit", str(self.tmp / "missing" / "x")), "does not exist")
        (self.tmp / "plain").mkdir()
        self.assertFails(self.itm("audit", str(self.tmp / "plain")), "is not a git repo")
        self.assertFails(self.itm("audit"), "--all")
        self.assertIn("No findings", self.assertOk(self.itm("audit", "--all")))


if __name__ == "__main__":
    unittest.main()
