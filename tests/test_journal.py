"""itm journal: the journal as its own git repository, committed and pushed
path by path, with a lock for parallel sessions, confirmed commits and the
content policy. No network: the remote is a bare repository next to the work
folder and GitHub is a fake one on 127.0.0.1."""
import contextlib
import io
import os
import subprocess
import sys
import unittest
from unittest import mock

from issue_to_merge import cli, locks
from issue_to_merge import journal as jr

from .fakegithub import FakeGitHub
from .gitfixtures import EMAIL, NAME, GitCase, needs_git
from .helpers import SRC, write


def fake_token():
    # Looks like a GitHub token to the policy; built at run time so that this
    # file carries none.
    return "ghp_" + "a1B2c3D4e5" * 4


class JournalCase(GitCase):
    def setUp(self):
        super().setUp()
        self.cwd = os.getcwd()
        self.addCleanup(os.chdir, self.cwd)
        os.chdir(str(self.root))
        self.journal = self.root / "journal"
        self.remote = self.tmp / "remotes" / "journal.git"

    def itm(self, *args, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            if stdin is not None:
                stack.enter_context(mock.patch.object(sys, "stdin", stdin))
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

    def make_journal(self, remote=True):
        self.assertOk(self.itm("journal", "init"))
        self.git("-C", self.journal, "config", "core.autocrlf", "false")
        if remote:
            self.git("init", "-q", "--bare", "-b", "main", self.remote)
            write(self.journal / "README.md", "journal\n")
            self.assertOk(self.itm("journal", "commit", "README.md", "-m", "journal: start", "--no-push"))
            self.git("-C", self.journal, "remote", "add", "origin", self.remote)
            self.git("-C", self.journal, "push", "-q", "origin", "main")

    def remote_tip(self):
        return self.git("--git-dir", self.remote, "rev-parse", "main").stdout.strip()

    def local_tip(self):
        return self.git("-C", self.journal, "rev-parse", "main").stdout.strip()

    def files_of(self, sha):
        return self.git("-C", self.journal, "show", "--format=", "--name-only", sha).stdout.split()


@needs_git
class InitTest(JournalCase):
    def test_init_makes_a_repository_of_its_own_on_main(self):
        out = self.assertOk(self.itm("journal", "init"))
        self.assertIn("git repository created", out)
        self.assertTrue(jr.is_repo(self.journal))
        self.assertEqual(self.git("-C", self.journal, "symbolic-ref", "HEAD").stdout.strip(), "refs/heads/main")
        self.assertEqual(self.git("-C", self.journal, "config", "user.email").stdout.strip(), EMAIL)
        self.assertEqual(self.git("-C", self.journal, "config", "user.name").stdout.strip(), NAME)
        self.assertIn("already a git repository", self.assertOk(self.itm("journal", "init")))

    def test_init_refuses_when_the_work_folder_tracks_the_journal(self):
        self.init(self.root)
        write(self.root / "journal" / "requests" / "a.md", "a\n")
        self.git("-C", self.root, "add", "journal/requests/a.md")
        self.git("-C", self.root, "commit", "-q", "--no-verify", "-m", "journal inside")
        self.assertFails(self.itm("journal", "init"), "tracks files in journal/", "git rm -r -q --cached journal")
        self.assertFalse((self.journal / ".git").exists())

    def test_init_warns_when_the_work_folder_does_not_ignore_it(self):
        self.init(self.root)
        code, out, err = self.itm("journal", "init")
        self.assertEqual(code, 0, out + err)
        self.assertIn("does not ignore journal/", err)

    def test_the_new_gitignore_of_itm_init_ignores_the_journal(self):
        other = self.tmp / "other"
        self.assertOk(self.itm("init", other))
        self.assertIn("journal/", (other / ".gitignore").read_text(encoding="utf-8").splitlines())

    def test_commit_without_a_repository_says_how_to_create_it(self):
        (self.journal / "requests").mkdir(parents=True)
        write(self.journal / "requests" / "a.md", "a\n")
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "a"), "itm journal init")


@needs_git
class CommitTest(JournalCase):
    def test_commits_only_the_paths_named_and_pushes_them(self):
        self.make_journal()
        write(self.journal / "requests" / "mine.md", "mine\n")
        write(self.journal / "requests" / "other.md", "other\n")
        self.git("-C", self.journal, "add", "requests/other.md")  # staged by another session
        out = self.assertOk(self.itm("journal", "commit", "requests/mine.md", "-m", "journal: mine"))
        self.assertIn("pushing 1 commit(s)", out)
        self.assertEqual(self.files_of("HEAD"), ["requests/mine.md"])
        self.assertEqual(self.remote_tip(), self.local_tip())
        status = self.git("-C", self.journal, "status", "--porcelain").stdout
        self.assertIn("A  requests/other.md", status)

    def test_without_a_remote_the_commit_stays_and_says_so(self):
        self.make_journal(remote=False)
        write(self.journal / "requests" / "a.md", "a\n")
        out = self.assertOk(self.itm("journal", "commit", "journal/requests/a.md", "-m", "journal: a"))
        self.assertIn("it has no remote", out)
        self.assertIn("itm journal remote --create", out)
        self.assertIn(self.local_tip(), jr.confirmed(self.journal))

    def test_path_forms_and_paths_outside(self):
        self.make_journal(remote=False)
        write(self.journal / "requests" / "a.md", "a\n")
        write(self.journal / "requests" / "b.md", "b\n")
        self.assertOk(self.itm("journal", "commit", str(self.journal / "requests" / "a.md"), "-m", "a"))
        self.assertOk(self.itm("journal", "commit", "journal/requests/b.md", "-m", "b"))
        write(self.root / "knowledge" / "x.md", "x\n")
        self.assertFails(self.itm("journal", "commit", "../knowledge/x.md", "-m", "x"), "not inside the journal")
        self.assertFails(self.itm("journal", "commit", ".", "-m", "x"), "not the whole journal")
        self.assertFails(self.itm("journal", "commit", ".git/config", "-m", "x"), "internal to git")
        self.assertFails(self.itm("journal", "commit", "requests/none.md", "-m", "x"), "does not exist")
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "x"), "No changes")
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "  "), "empty")

    def test_a_deleted_file_commits_its_removal(self):
        self.make_journal()
        write(self.journal / "requests" / "a.md", "a\n")
        self.assertOk(self.itm("journal", "commit", "requests/a.md", "-m", "a"))
        os.remove(str(self.journal / "requests" / "a.md"))
        self.assertOk(self.itm("journal", "commit", "requests/a.md", "-m", "drop a"))
        self.assertEqual(self.git("--git-dir", self.remote, "ls-tree", "-r", "--name-only", "main").stdout.split(),
                         ["README.md"])

    def test_a_pattern_never_takes_the_files_of_another_session(self):
        self.make_journal()
        write(self.journal / "requests" / "other.md", "other\n")
        self.git("-C", self.journal, "add", "requests/other.md")
        for pattern in ("*", "requests/*", ":(glob)**"):
            self.assertFails(self.itm("journal", "commit", pattern, "-m", "x"))
        self.assertEqual(self.files_of("HEAD"), ["README.md"])
        write(self.journal / "requests" / "[a].md", "a\n")
        self.assertOk(self.itm("journal", "commit", "requests/[a].md", "-m", "brackets"))
        self.assertEqual(self.files_of("HEAD"), ["requests/[a].md"])

    def test_the_message_keeps_lf(self):
        self.make_journal(remote=False)
        write(self.journal / "requests" / "a.md", "a\n")
        self.assertOk(self.itm("journal", "commit", "requests/a.md", "-m", "title", "--no-push"))
        raw = self.git("-C", self.journal, "cat-file", "commit", "HEAD").stdout
        self.assertNotIn("\r", raw)
        self.assertFalse((self.journal / ".git" / "ITM_JOURNAL_MSG").exists())

    def test_message_from_stdin(self):
        self.make_journal(remote=False)
        write(self.journal / "requests" / "a.md", "a\n")
        stdin = io.TextIOWrapper(io.BytesIO("journal: from stdin\n\nbody\n".encode("utf-8")), encoding="utf-8")
        self.assertOk(self.itm("journal", "commit", "requests/a.md", "-F", "-", stdin=stdin))
        self.assertEqual(self.git("-C", self.journal, "log", "-1", "--format=%s").stdout.strip(),
                         "journal: from stdin")

    def test_not_on_main_nothing_is_done(self):
        self.make_journal(remote=False)
        self.git("-C", self.journal, "checkout", "-q", "-b", "other")
        write(self.journal / "requests" / "a.md", "a\n")
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "a"), "not on main")

    def test_an_autopilot_session_never_writes_the_journal(self):
        self.make_journal(remote=False)
        write(self.journal / "requests" / "a.md", "a\n")
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@3"}):
            for args in (("commit", "requests/a.md", "-m", "a"), ("push", "--list"), ("init",), ("remote",)):
                self.assertFails(self.itm("journal", *args), "autopilot session")
        self.assertEqual(self.git("-C", self.journal, "status", "--porcelain").stdout.strip(), "?? requests/")


@needs_git
class PolicyTest(JournalCase):
    def test_a_credential_in_the_content_commits_nothing_and_unstages(self):
        self.make_journal()
        before = self.local_tip()
        write(self.journal / "requests" / "a.md", "token = %s\n" % fake_token())
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "a"), "credential")
        self.assertEqual(self.local_tip(), before)
        self.assertEqual(self.git("-C", self.journal, "diff", "--cached", "--name-only").stdout.strip(), "")

    def test_a_local_path_of_the_work_folder_commits_nothing(self):
        self.make_journal(remote=False)
        write(self.journal / "requests" / "a.md", "see %s/repos/demo\n" % self.root.as_posix())
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "a"), "local path")

    def test_a_credential_in_the_message_commits_nothing(self):
        self.make_journal(remote=False)
        write(self.journal / "requests" / "a.md", "a\n")
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "token %s" % fake_token()),
                         "credential")
        self.assertFalse(jr.has_commits(self.journal))

    def test_the_first_commit_of_an_empty_journal_is_checked_too(self):
        self.assertOk(self.itm("journal", "init"))
        write(self.journal / "requests" / "a.md", "token = %s\n" % fake_token())
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "a"), "credential")
        self.assertFalse(jr.has_commits(self.journal))
        self.assertEqual(self.git("-C", self.journal, "diff", "--cached", "--name-only").stdout.strip(), "")

    def test_naming_agents_and_the_work_folder_is_fine(self):
        self.make_journal(remote=False)
        write(self.journal / "requests" / "a.md", "The agent read AGENTS.md of the work folder root.\n")
        self.assertOk(self.itm("journal", "commit", "requests/a.md", "-m", "journal: agents"))

    def test_a_commit_made_by_hand_with_a_credential_is_not_pushed_even_if_named(self):
        self.make_journal()
        write(self.journal / "requests" / "a.md", "token = %s\n" % fake_token())
        self.git("-C", self.journal, "add", "requests/a.md")
        self.git("-C", self.journal, "commit", "-q", "-m", "by hand")
        before = self.remote_tip()
        self.assertFails(self.itm("journal", "push", self.local_tip()), "credential", "nothing is pushed")
        self.assertEqual(self.remote_tip(), before)


@needs_git
class PushTest(JournalCase):
    def test_a_failed_push_is_retried_by_the_next_commit(self):
        self.make_journal()
        self.git("-C", self.journal, "remote", "set-url", "origin", self.tmp / "nowhere.git")
        write(self.journal / "requests" / "a.md", "a\n")
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "a"), "stays in the journal, confirmed")
        first = self.local_tip()
        self.assertIn(first, jr.confirmed(self.journal))
        self.git("-C", self.journal, "remote", "set-url", "origin", self.remote)
        out = self.assertOk(self.itm("journal", "push", "--list"))
        self.assertIn("1 commit(s) not pushed", out)
        self.assertIn("(itm journal commit)", out)
        write(self.journal / "requests" / "b.md", "b\n")
        self.assertOk(self.itm("journal", "commit", "requests/b.md", "-m", "b"))
        self.assertEqual(self.remote_tip(), self.local_tip())
        self.git("--git-dir", self.remote, "merge-base", "--is-ancestor", first, "main")
        self.assertEqual(jr.confirmed(self.journal), set())  # pruned once on the remote

    def test_a_commit_made_by_hand_stops_the_push_until_named(self):
        self.make_journal()
        write(self.journal / "requests" / "hand.md", "hand\n")
        self.git("-C", self.journal, "add", "requests/hand.md")
        self.git("-C", self.journal, "commit", "-q", "-m", "by hand")
        hand = self.local_tip()
        write(self.journal / "requests" / "a.md", "a\n")
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "a"), "nobody confirmed", "by hand")
        self.assertNotEqual(self.remote_tip(), self.local_tip())
        out = self.assertOk(self.itm("journal", "push", "--list"))
        self.assertIn("2 commit(s) not pushed", out)
        lines = [line for line in out.splitlines() if line.startswith("  ")]
        self.assertNotIn("(itm journal commit)", lines[0])
        self.assertIn("(itm journal commit)", lines[1])
        self.assertOk(self.itm("journal", "push", hand[:9]))
        self.assertEqual(self.remote_tip(), self.local_tip())

    def test_push_arguments(self):
        self.make_journal()
        self.assertFails(self.itm("journal", "push"), "--list")
        self.assertFails(self.itm("journal", "push", "--list", "abcdef1"), "no sha")
        self.assertFails(self.itm("journal", "push", "not-a-sha"), "Not a sha")
        self.assertFails(self.itm("journal", "push", "abcdef1"), "no commit")
        self.assertIn("nothing to push", self.assertOk(self.itm("journal", "push", self.local_tip())))
        self.assertIn("up to date", self.assertOk(self.itm("journal", "push", "--list")))

    def test_a_remote_that_moved_stops_the_push(self):
        self.make_journal()
        other = self.tmp / "other"
        self.git("clone", "-q", self.remote, other)
        self.git("-C", other, "config", "user.email", EMAIL)
        self.git("-C", other, "config", "user.name", NAME)
        write(other / "x.md", "x\n")
        self.git("-C", other, "add", "x.md")
        self.git("-C", other, "commit", "-q", "-m", "from another machine")
        self.git("-C", other, "push", "-q", "origin", "main")
        write(self.journal / "requests" / "a.md", "a\n")
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "a"), "another machine",
                         "pull --ff-only")

    def test_a_remote_without_exactly_main_has_no_main(self):
        self.make_journal()
        self.git("--git-dir", self.remote, "update-ref", "refs/heads/dev/main", self.remote_tip())
        self.git("--git-dir", self.remote, "update-ref", "-d", "refs/heads/main")
        write(self.journal / "requests" / "a.md", "a\n")
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "a"), "has no main yet")

    def test_a_lock_held_by_a_live_process_makes_it_wait_and_give_up(self):
        self.make_journal(remote=False)
        lock = locks.path(self.root, jr.LOCK_NAME, jr.LOCK_KIND)
        write(lock, "process %d, since 2026-01-01 00:00:00" % os.getpid())
        write(self.journal / "requests" / "a.md", "a\n")
        self.assertFails(self.itm("journal", "commit", "requests/a.md", "-m", "a", "--wait", "1"),
                         "a commit or push of the journal is running")
        self.assertFalse(jr.has_commits(self.journal) and "requests/a.md" in self.files_of("HEAD"))


@needs_git
class ParallelTest(JournalCase):
    def test_two_sessions_at_once_each_commit_only_their_own_and_both_reach_the_remote(self):
        self.make_journal()
        names = ["requests/session-%d.md" % n for n in range(2)]
        for name in names:
            write(self.journal / name, name + "\n")
        env = dict(os.environ, PYTHONPATH=SRC)
        procs = [subprocess.Popen([sys.executable, "-m", "issue_to_merge", "journal", "commit", name,
                                   "-m", "journal: " + name], cwd=str(self.root), env=env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                 for name in names]
        outputs = [proc.communicate(timeout=180)[0].decode("utf-8", "replace") for proc in procs]
        for proc, output in zip(procs, outputs):
            self.assertEqual(proc.returncode, 0, output)
        self.assertEqual(self.remote_tip(), self.local_tip())
        log = self.git("-C", self.journal, "log", "--format=%H %s", "-2").stdout.splitlines()
        for line in log:
            sha, subject = line.split(" ", 1)
            self.assertEqual(self.files_of(sha), [subject[len("journal: "):]])
        self.assertEqual(self.git("-C", self.journal, "status", "--porcelain").stdout.strip(), "")


@needs_git
class RemoteTest(JournalCase):
    OWNER = "octo-dev"

    def setUp(self):
        super().setUp()
        write(self.root / ".itm" / "config.env", "ITM_GIT_EMAIL=%s\nITM_GIT_NAME=%s\nITM_GIT_PROTOCOL=https\n"
              "ITM_GITHUB_OWNER=%s\n" % (EMAIL, NAME, self.OWNER))
        self.gh = FakeGitHub()
        self.addCleanup(self.gh.close)
        for target, value in (("issue_to_merge.github.client", mock.Mock(side_effect=lambda cfg: self.gh.client())),
                              ("issue_to_merge.commands.journal.clone_url",
                               mock.Mock(side_effect=lambda owner, name, protocol: str(self.remote)))):
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.git("init", "-q", "--bare", "-b", "main", self.remote)
        self.assertOk(self.itm("journal", "init"))
        write(self.journal / "requests" / "a.md", "a\n")
        self.assertOk(self.itm("journal", "commit", "requests/a.md", "-m", "journal: a"))

    def route_repo(self, private=True, owner=None, name="my-journal"):
        self.gh.routes[("GET", "/repos/%s/%s" % (owner or self.OWNER, name))] = (200, {"private": private})

    def test_without_a_remote_it_says_so_and_proposes_one(self):
        out = self.assertOk(self.itm("journal", "remote"))
        self.assertIn("no remote", out)
        self.assertIn("--create", out)

    def test_create_makes_a_private_repository_audits_and_pushes(self):
        self.gh.routes[("GET", "/user")] = (200, {"login": self.OWNER})
        self.gh.routes[("POST", "/user/repos")] = (201, {"private": True})
        self.route_repo()
        out = self.assertOk(self.itm("journal", "remote", "--create", "my-journal"))
        self.assertIn("No findings", out)
        body = self.gh.sent("POST", "/user/repos")[0].json()
        self.assertEqual((body["name"], body["private"]), ("my-journal", True))
        self.assertEqual(self.remote_tip(), self.local_tip())
        self.assertEqual(jr.confirmed(self.journal), set())
        self.assertIn("origin is", self.assertOk(self.itm("journal", "remote")))
        # From now on a commit pushes at once.
        write(self.journal / "requests" / "b.md", "b\n")
        self.assertOk(self.itm("journal", "commit", "requests/b.md", "-m", "journal: b"))
        self.assertEqual(self.remote_tip(), self.local_tip())

    def test_create_in_an_organization(self):
        self.gh.routes[("GET", "/user")] = (200, {"login": "someone-else"})
        self.gh.routes[("POST", "/orgs/%s/repos" % self.OWNER)] = (201, {"private": True})
        self.route_repo()
        self.assertOk(self.itm("journal", "remote", "--create", "my-journal"))
        self.assertTrue(self.gh.sent("POST", "/orgs/%s/repos" % self.OWNER))
        self.assertFails(self.itm("journal", "remote", "--create", "x/y"), "only the name")

    def test_connect_refuses_a_public_repository(self):
        self.route_repo(private=False)
        self.assertFails(self.itm("journal", "remote", "--connect", "my-journal"), "not private")
        self.assertFalse(jr.has_remote(self.journal))

    def test_connect_refuses_a_repository_that_is_not_empty(self):
        self.route_repo()
        other = self.tmp / "seed"
        self.init(other)
        write(other / "x.md", "x\n")
        self.git("-C", other, "add", "x.md")
        self.git("-C", other, "commit", "-q", "-m", "x")
        self.git("-C", other, "push", "-q", self.remote, "main")
        self.assertFails(self.itm("journal", "remote", "--connect", "my-journal"), "not the first push")

    def test_the_audit_of_the_history_stops_the_first_push(self):
        self.route_repo()
        write(self.journal / "requests" / "old.md", "token = %s\n" % fake_token())
        self.git("-C", self.journal, "add", "requests/old.md")
        self.git("-C", self.journal, "commit", "-q", "-m", "old, by hand")
        self.git("-C", self.journal, "rm", "-q", "requests/old.md")
        self.git("-C", self.journal, "commit", "-q", "-m", "removed, by hand")
        hand = self.git("-C", self.journal, "rev-list", "-2", "main").stdout.split()
        self.assertFails(self.itm("journal", "remote", "--connect", "my-journal", "--include", hand[0],
                                  "--include", hand[1]), "credential", "nothing is pushed")
        self.assertEqual(self.git("--git-dir", self.remote, "for-each-ref").stdout.strip(), "")

    def test_the_first_push_does_not_take_a_commit_made_by_hand_until_named(self):
        self.route_repo()
        write(self.journal / "requests" / "hand.md", "hand\n")
        self.git("-C", self.journal, "add", "requests/hand.md")
        self.git("-C", self.journal, "commit", "-q", "-m", "by hand")
        hand = self.local_tip()
        self.assertFails(self.itm("journal", "remote", "--connect", "my-journal"), "nobody confirmed", "--include")
        self.assertEqual(self.git("--git-dir", self.remote, "for-each-ref").stdout.strip(), "")
        self.assertOk(self.itm("journal", "remote", "--connect", "my-journal", "--include", hand[:10]))
        self.assertEqual(self.remote_tip(), hand)

    def test_a_remote_with_another_branch_is_not_empty(self):
        self.route_repo()
        other = self.tmp / "seed"
        self.init(other, branch="master")
        write(other / "x.md", "x\n")
        self.git("-C", other, "add", "x.md")
        self.git("-C", other, "commit", "-q", "-m", "x")
        self.git("-C", other, "push", "-q", self.remote, "master")
        self.assertFails(self.itm("journal", "remote", "--connect", "my-journal"), "not empty")

    def test_create_again_after_a_failure_goes_on_with_the_same_repository(self):
        url = "https://github.com/%s/my-journal.git" % self.OWNER
        self.git("-C", self.journal, "remote", "add", "origin", url)
        self.git("-C", self.journal, "config", "url.%s.insteadOf" % self.remote.as_posix(), url)
        self.route_repo()
        self.assertOk(self.itm("journal", "remote", "--create", "my-journal"))
        self.assertEqual(self.gh.sent("POST"), [])
        self.assertEqual(self.remote_tip(), self.local_tip())

    def test_an_origin_off_github_with_the_same_name_is_another_remote(self):
        self.git("-C", self.journal, "remote", "add", "origin", "https://gitlab.com/%s/my-journal.git" % self.OWNER)
        self.route_repo()
        self.assertFails(self.itm("journal", "remote", "--connect", "my-journal"), "another remote")

    def test_another_remote_is_not_replaced(self):
        self.git("-C", self.journal, "remote", "add", "origin", "https://github.com/someone/else.git")
        self.route_repo()
        self.assertFails(self.itm("journal", "remote", "--connect", "my-journal"), "another remote")
        self.assertEqual(self.gh.requests, [])


if __name__ == "__main__":
    unittest.main()
