"""itm update: the work folder (its rules) and the journal brought up to date
from their remotes, fast-forward only, asking the remote at most once per
interval, and the merged branches of the work folder cleaned up. No network:
the remotes are bare repositories next to the work folder."""
import contextlib
import io
import os
import shutil
import time
import unittest
from unittest import mock

from issue_to_merge import cli
from issue_to_merge.commands import update

from .gitfixtures import GitCase, _remove_readonly, needs_git
from .helpers import write


class UpdateCase(GitCase):
    def setUp(self):
        super().setUp()
        self.cwd = os.getcwd()
        self.addCleanup(os.chdir, self.cwd)
        os.chdir(str(self.root))
        self.work_remote = self.tmp / "remotes" / "work.git"
        self.journal = self.root / "journal"
        self.journal_remote = self.tmp / "remotes" / "journal.git"
        self.make_versioned_work_folder()

    def itm(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main([str(a) for a in args])
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue() + err.getvalue()

    def assertOk(self, result):
        code, out = result
        self.assertEqual(code, 0, out)
        return out

    def assertFails(self, result, *fragments):
        code, out = result
        self.assertNotEqual(code, 0, out)
        for fragment in fragments:
            self.assertIn(fragment, out)
        return out

    # --- the fixtures -------------------------------------------------------

    def make_versioned_work_folder(self):
        """The work folder as a git repository on main with a bare remote, as
        itm init leaves it once the person versions it."""
        write(self.root / ".gitignore", "repos/\n.itm/\njournal/\n")
        write(self.root / "AGENTS.md", "rules\n")
        self.git("init", "-q", "--bare", "-b", "main", self.work_remote)
        self.init(self.root)
        self.git("-C", self.root, "remote", "add", "origin", self.work_remote)
        self.git("-C", self.root, "add", "-A")
        self.git("-C", self.root, "commit", "-q", "--no-verify", "-m", "chore: work folder")
        self.git("-C", self.root, "push", "-q", "-u", "origin", "main")

    def make_journal(self):
        self.git("init", "-q", "--bare", "-b", "main", self.journal_remote)
        self.init(self.journal)
        self.git("-C", self.journal, "remote", "add", "origin", self.journal_remote)
        write(self.journal / "README.md", "journal\n")
        self.git("-C", self.journal, "add", "-A")
        self.git("-C", self.journal, "commit", "-q", "-m", "journal: start")
        self.git("-C", self.journal, "push", "-q", "-u", "origin", "main")

    def push_from_elsewhere(self, remote, path, content, name="other"):
        """A commit pushed to main from another machine."""
        other = self.tmp / name
        if not other.exists():
            self.git("clone", "-q", remote, other)
            self.git("-C", other, "config", "user.email", "dev@example.invalid")
            self.git("-C", other, "config", "user.name", "Dev Example")
            self.git("-C", other, "config", "core.autocrlf", "false")
        else:
            self.git("-C", other, "pull", "-q", "--ff-only")
        write(other / path, content)
        self.git("-C", other, "add", "-A")
        self.git("-C", other, "commit", "-q", "--no-verify", "-m", "change " + path)
        self.git("-C", other, "push", "-q", "origin", "HEAD:main")
        return self.git("-C", other, "rev-parse", "HEAD").stdout.strip()

    def merge_on_remote(self, name):
        """main moves on the remote to the tip of the branch, as a merged pull
        request does, without the local origin/main knowing."""
        self.git("--git-dir", self.work_remote, "update-ref", "refs/heads/main", self.tip(self.root, name))

    def tip(self, repo, ref="main"):
        return self.git("-C", repo, "rev-parse", ref).stdout.strip()

    def current(self, repo):
        return self.git("-C", repo, "symbolic-ref", "--short", "HEAD").stdout.strip()

    def branches(self, repo):
        return self.git("-C", repo, "branch", "--format=%(refname:short)").stdout.split()

    def age_stamp(self, repo, minutes):
        """Pretend the last fetch was `minutes` ago."""
        write(repo / ".git" / update.STAMP, "%d\n" % (int(time.time()) - minutes * 60))


@needs_git
class FastForwardTest(UpdateCase):
    def test_brings_the_work_folder_and_the_journal(self):
        self.make_journal()
        rules = self.push_from_elsewhere(self.work_remote, "AGENTS.md", "new rules\n")
        entry = self.push_from_elsewhere(self.journal_remote, "requests/a.md", "entry\n", name="other-journal")
        out = self.assertOk(self.itm("update"))
        self.assertEqual(self.tip(self.root), rules)
        self.assertEqual(self.tip(self.journal), entry)
        self.assertEqual((self.root / "AGENTS.md").read_text(encoding="utf-8"), "new rules\n")
        self.assertIn("work folder: main fast-forwarded 1 commit(s)", out)
        self.assertIn("journal: main fast-forwarded 1 commit(s)", out)
        self.assertIn("AGENTS.md changed: read it again", out)
        self.assertIn("changed: requests/ (1)", out)

    def test_up_to_date_says_so_and_when(self):
        out = self.assertOk(self.itm("update"))
        self.assertIn("work folder: main up to date", out)
        self.assertIn("remote asked now", out)

    def test_never_prints_the_remote(self):
        shutil.rmtree(str(self.work_remote), onerror=_remove_readonly)
        out = self.assertFails(self.itm("update"), "the remote could not be asked")
        self.assertNotIn(str(self.work_remote), out)
        self.assertNotIn(self.work_remote.as_posix(), out)


@needs_git
class IntervalTest(UpdateCase):
    def test_within_the_interval_it_does_not_reach_the_network(self):
        self.assertOk(self.itm("update"))
        self.push_from_elsewhere(self.work_remote, "AGENTS.md", "new rules\n")
        before = self.tip(self.root)
        # The remote is gone: if it were asked, the fetch would fail.
        shutil.move(str(self.work_remote), str(self.tmp / "away.git"))
        out = self.assertOk(self.itm("update"))
        self.assertIn("remote asked 0 min ago; --force to ask now", out)
        self.assertEqual(self.tip(self.root), before)

    def test_force_asks_now(self):
        self.assertOk(self.itm("update"))
        new = self.push_from_elsewhere(self.work_remote, "AGENTS.md", "new rules\n")
        self.assertOk(self.itm("update", "--force"))
        self.assertEqual(self.tip(self.root), new)

    def test_after_the_interval_it_asks_again(self):
        self.assertOk(self.itm("update"))
        new = self.push_from_elsewhere(self.work_remote, "AGENTS.md", "new rules\n")
        self.age_stamp(self.root, 31)
        out = self.assertOk(self.itm("update"))
        self.assertIn("remote asked now", out)
        self.assertEqual(self.tip(self.root), new)

    def test_the_interval_is_configurable(self):
        write(self.root / ".itm" / "config.env",
              (self.root / ".itm" / "config.env").read_text(encoding="utf-8") + "ITM_UPDATE_MINUTES=5\n")
        self.assertOk(self.itm("update"))
        new = self.push_from_elsewhere(self.work_remote, "AGENTS.md", "new rules\n")
        self.age_stamp(self.root, 6)
        self.assertOk(self.itm("update"))
        self.assertEqual(self.tip(self.root), new)

    def test_an_interval_that_is_not_minutes_is_an_error(self):
        write(self.root / ".itm" / "config.env",
              (self.root / ".itm" / "config.env").read_text(encoding="utf-8") + "ITM_UPDATE_MINUTES=soon\n")
        self.assertFails(self.itm("update"), "ITM_UPDATE_MINUTES has to be a number")

    def test_on_a_branch_with_own_commits_it_asks_anyway(self):
        self.git("-C", self.root, "switch", "-q", "-c", "feature/x")
        write(self.root / "notes.md", "x\n")
        self.git("-C", self.root, "add", "notes.md")
        self.git("-C", self.root, "commit", "-q", "--no-verify", "-m", "notes")
        self.git("-C", self.root, "push", "-q", "-u", "origin", "feature/x")
        self.assertOk(self.itm("update"))
        self.merge_on_remote("feature/x")
        out = self.assertOk(self.itm("update"))
        self.assertIn("remote asked now", out)
        self.assertEqual(self.current(self.root), "main")
        self.assertNotIn("feature/x", self.branches(self.root))


@needs_git
class LeftAsItIsTest(UpdateCase):
    def test_local_changes_that_collide_are_reported_and_kept(self):
        self.push_from_elsewhere(self.work_remote, "AGENTS.md", "new rules\n")
        write(self.root / "AGENTS.md", "my edit\n")
        before = self.tip(self.root)
        self.assertFails(self.itm("update"), "could not be fast-forwarded", "local changes that collide",
                         "AGENTS.md", "need attention")
        self.assertEqual(self.tip(self.root), before)
        self.assertEqual((self.root / "AGENTS.md").read_text(encoding="utf-8"), "my edit\n")

    def test_a_divergence_is_reported_and_kept(self):
        self.push_from_elsewhere(self.work_remote, "AGENTS.md", "new rules\n")
        write(self.root / "local.md", "local\n")
        self.git("-C", self.root, "add", "local.md")
        self.git("-C", self.root, "commit", "-q", "--no-verify", "-m", "local")
        before = self.tip(self.root)
        self.assertFails(self.itm("update"), "diverged", "not touched")
        self.assertEqual(self.tip(self.root), before)

    def test_a_journal_ahead_is_left_for_itm_journal(self):
        self.make_journal()
        write(self.journal / "requests" / "b.md", "b\n")
        self.git("-C", self.journal, "add", "-A")
        self.git("-C", self.journal, "commit", "-q", "-m", "journal: b")
        before = self.tip(self.journal)
        out = self.assertOk(self.itm("update"))
        self.assertIn("journal: main has 1 commit(s) not pushed", out)
        self.assertIn("itm journal push --list", out)
        self.assertEqual(self.tip(self.journal), before)

    def test_without_network_it_goes_on_with_what_is_local(self):
        self.make_journal()
        shutil.rmtree(str(self.work_remote), onerror=_remove_readonly)
        out = self.assertFails(self.itm("update"), "the remote could not be asked")
        self.assertIn("journal: main up to date", out)


@needs_git
class BranchesTest(UpdateCase):
    def work_branch(self, name, push=True):
        self.git("-C", self.root, "switch", "-q", "-c", name, "main")
        write(self.root / (name.replace("/", "-") + ".md"), name + "\n")
        self.git("-C", self.root, "add", "-A")
        self.git("-C", self.root, "commit", "-q", "--no-verify", "-m", name)
        if push:
            self.git("-C", self.root, "push", "-q", "-u", "origin", name)

    def test_the_merged_branch_in_use_goes_back_to_main_and_is_deleted(self):
        self.work_branch("feature/done")
        self.merge_on_remote("feature/done")
        out = self.assertOk(self.itm("update", "--force"))
        self.assertEqual(self.current(self.root), "main")
        self.assertNotIn("feature/done", self.branches(self.root))
        self.assertEqual(self.tip(self.root), self.tip(self.root, "origin/main"))
        self.assertIn("merged branches, deleted: feature/done", out)

    def test_a_branch_never_pushed_is_not_touched(self):
        self.work_branch("feature/local", push=False)
        self.assertOk(self.itm("update", "--force"))
        self.assertEqual(self.current(self.root), "feature/local")

    def test_a_branch_with_commits_not_on_main_is_not_touched(self):
        self.work_branch("feature/more")
        self.merge_on_remote("feature/more")
        write(self.root / "later.md", "later\n")
        self.git("-C", self.root, "add", "later.md")
        self.git("-C", self.root, "commit", "-q", "--no-verify", "-m", "later")
        self.git("-C", self.root, "push", "-q")
        out = self.assertOk(self.itm("update", "--force"))
        self.assertEqual(self.current(self.root), "feature/more")
        self.assertIn("the work folder is on feature/more, with 1 commit(s) not yet on main", out)

    def test_the_branch_in_use_with_uncommitted_changes_is_not_touched(self):
        self.work_branch("feature/busy")
        self.merge_on_remote("feature/busy")
        write(self.root / "AGENTS.md", "editing\n")
        self.assertOk(self.itm("update", "--force"))
        self.assertEqual(self.current(self.root), "feature/busy")
        self.assertIn("feature/busy", self.branches(self.root))
        self.assertEqual((self.root / "AGENTS.md").read_text(encoding="utf-8"), "editing\n")

    def test_a_merged_branch_not_in_use_is_deleted_too(self):
        self.work_branch("fix/old")
        self.merge_on_remote("fix/old")
        self.git("-C", self.root, "switch", "-q", "main")
        self.assertOk(self.itm("update", "--force"))
        self.assertNotIn("fix/old", self.branches(self.root))


@needs_git
class ScopeTest(UpdateCase):
    def test_it_does_not_touch_the_repos(self):
        repo = self.new_repo("demo")
        before = self.tip(repo)
        self.push_from_elsewhere(self.tmp / "remotes" / "demo.git", "x.md", "x\n", name="other-demo")
        self.assertOk(self.itm("update"))
        self.assertEqual(self.tip(repo), before)
        self.assertEqual(self.tip(repo, "origin/main"), before)

    def test_a_work_folder_that_is_not_a_repository_is_skipped(self):
        shutil.rmtree(str(self.root / ".git"), onerror=_remove_readonly)
        out = self.assertOk(self.itm("update"))
        self.assertIn("work folder: not a git repository", out)

    def test_it_says_which_catalog_rows_the_repo_now_carries(self):
        self.new_repo("demo")
        write(self.root / "repos" / "demo" / ".itm" / "catalog" / "serial-suites.tsv", "server\troles\n")
        write(self.root / "catalog" / "serial-suites.tsv", "demo\tserver\troles\n")
        out = self.assertOk(self.itm("update"))
        self.assertIn("catalog: catalog/serial-suites.tsv:1 repeats a row that demo carries", out)

    def test_without_a_remote_there_is_nothing_to_bring(self):
        self.git("-C", self.root, "remote", "remove", "origin")
        out = self.assertOk(self.itm("update"))
        self.assertIn("work folder: no origin remote", out)

    def test_an_autopilot_session_updates_nothing(self):
        new = self.push_from_elsewhere(self.work_remote, "AGENTS.md", "new rules\n")
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@7"}):
            out = self.assertOk(self.itm("update"))
        self.assertIn("autopilot session", out)
        self.assertNotEqual(self.tip(self.root), new)
        self.assertFalse((self.root / ".git" / update.STAMP).exists())


class SanitizeTest(unittest.TestCase):
    def test_urls_and_scp_remotes_are_hidden(self):
        self.assertEqual(update.sanitize("fatal: unable to access 'https://example.invalid/a.git/': x"),
                         "fatal: unable to access '<remote>': x")
        self.assertEqual(update.sanitize("git@example.invalid:octo-org/demo.git refused"), "<remote> refused")


if __name__ == "__main__":
    unittest.main()
