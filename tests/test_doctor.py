"""`itm doctor`: what it flags and what --fix puts in order, without network
and without ever printing the URL of a remote."""
import io
import os
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from unittest import mock

from issue_to_merge import agents, config, credstore, locks, ssh
from issue_to_merge.commands import doctor

from .gitfixtures import GitCase, needs_git
from .helpers import run_itm, write

GOOD_AGENT = {"openssh": True, "running": True, "keys": 1, "start": "AUTO_START"}


def patch(test, target, name, value):
    patcher = mock.patch.object(target, name, value)
    patcher.start()
    test.addCleanup(patcher.stop)


@needs_git
class DoctorTest(GitCase):
    def setUp(self):
        super().setUp()
        self.stored = {"github-pat"}
        patch(self, credstore, "available", lambda: True)
        patch(self, credstore, "secret_exists", lambda name, cfg: name in self.stored)
        patch(self, ssh, "agent_status", lambda: dict(GOOD_AGENT))
        patch(self, config, "require_root", lambda: self.root)
        self.use_protocol("https")
        agents.ClaudeCode().write_manual_settings(self.root)

    def use_protocol(self, protocol):
        write(self.root / ".itm" / "config.env", "ITM_GIT_EMAIL=dev@example.invalid\nITM_GIT_NAME=Dev Example\n"
              "ITM_GITHUB_OWNER=octo-org\nITM_GIT_PROTOCOL=%s\n" % protocol)

    def test_a_missing_or_invalid_account_is_flagged(self):
        for line, text in (("", "ITM_GITHUB_OWNER is missing"), ("ITM_GITHUB_OWNER=bad/owner\n", "not a valid")):
            write(self.root / ".itm" / "config.env", "ITM_GIT_EMAIL=dev@example.invalid\n" + line)
            code, out = self.doctor()
            self.assertEqual(code, 1)
            self.assertIn(text, out)

    def doctor(self, summary=False, fix=False):
        out = io.StringIO()
        with redirect_stdout(out):
            code = doctor.execute(Namespace(summary=summary, fix=fix, rules=False))
        return code, out.getvalue()

    def test_in_order(self):
        self.new_repo("demo")
        code, out = self.doctor()
        self.assertEqual(code, 0, out)
        self.assertIn("Everything in order.", out)
        self.assertIn("[OK]  demo", out)

    def test_summary_shows_one_line_per_section_in_order(self):
        self.new_repo("demo")
        code, out = self.doctor(summary=True)
        self.assertEqual(code, 0, out)
        self.assertNotIn("[OK]", out)
        self.assertIn("  in order", out)

    def test_without_identity_it_asks_the_person_to_run_setup(self):
        (self.root / ".itm" / "config.env").unlink()
        code, out = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("The person runs itm setup", out)

    def test_a_missing_credential_is_flagged(self):
        self.stored.clear()
        code, out = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("github-pat is missing", out)
        self.assertIn("itm credentials set github-pat", out)

    def test_without_a_store_it_is_flagged(self):
        patch(self, credstore, "available", lambda: False)
        code, out = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn(credstore.unavailable_reason(), out)

    def test_a_repo_without_hooks_or_identity_is_flagged_and_fixed(self):
        repo = self.new_repo("demo", hooks=False)
        self.git("-C", repo, "config", "user.email", "other@example.invalid")
        code, out = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("identity user.email=\"other@example.invalid\"", out)
        self.assertIn("hooks missing", out)
        self.assertIn("itm doctor --fix", out)
        code, out = self.doctor(fix=True)
        self.assertEqual(code, 0, out)
        self.assertIn("[fix] demo", out)
        self.assertEqual(self.doctor()[0], 0)

    def test_hooks_that_are_not_written_are_flagged_and_fixed(self):
        self.new_repo("demo")
        os.remove(str(self.root / ".itm" / "hooks" / "pre-push"))
        code, out = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("hooks are not written", out)
        self.assertEqual(self.doctor(fix=True)[0], 0)
        self.assertTrue((self.root / ".itm" / "hooks" / "pre-push").is_file())

    def test_a_github_remote_on_https_moves_to_ssh_without_printing_it(self):
        self.use_protocol("ssh")
        repo = self.new_repo("demo")
        self.git("-C", repo, "remote", "set-url", "origin", "https://user:dummy-secret@github.com/octo-org/demo.git")
        code, out = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("remote on HTTPS", out)
        code, out = self.doctor(fix=True)
        self.assertIn("[fix] demo", out)
        self.assertNotIn("dummy-secret", out)
        self.assertEqual(self.git("-C", repo, "config", "--get", "remote.origin.url").stdout.strip(),
                         "git@github.com:octo-org/demo.git")

    def test_a_remote_it_cannot_rebuild_safely_is_left_as_it_is(self):
        self.use_protocol("ssh")
        repo = self.new_repo("demo")
        url = "https://github.com/octo-org/bad%20name.git"
        self.git("-C", repo, "remote", "set-url", "origin", url)
        code, out = self.doctor(fix=True)
        self.assertEqual(code, 1)
        self.assertIn("could not be moved to SSH", out)
        self.assertEqual(self.git("-C", repo, "config", "--get", "remote.origin.url").stdout.strip(), url)

    def test_a_remote_outside_github_is_not_touched(self):
        self.use_protocol("ssh")
        repo = self.new_repo("demo")
        url = "https://git.example.invalid/octo-org/demo.git"
        self.git("-C", repo, "remote", "set-url", "origin", url)
        self.doctor(fix=True)
        self.assertEqual(self.git("-C", repo, "config", "--get", "remote.origin.url").stdout.strip(), url)

    def test_a_detached_head_is_flagged(self):
        repo = self.new_repo("demo")
        self.git("-C", repo, "checkout", "-q", "--detach")
        code, out = self.doctor(fix=True)
        self.assertEqual(code, 1)
        self.assertIn("detached HEAD", out)

    def test_worktrees_are_listed_and_strangers_flagged(self):
        repo = self.new_repo("demo")
        wt = self.root / "repos" / ".wt" / "demo-7"
        self.git("-C", repo, "worktree", "add", "-q", "-b", "fix/7-x", wt)
        write(wt / "new.txt", "x\n")
        (self.root / "repos" / ".wt" / "stranger").mkdir()
        code, out = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("demo@7 (fix/7-x, with changes)", out)
        self.assertIn("repos/.wt/stranger is not a worktree", out)

    def test_a_worktree_whose_folder_is_gone_is_flagged(self):
        repo = self.new_repo("demo")
        wt = self.root / "repos" / ".wt" / "demo-8"
        self.git("-C", repo, "worktree", "add", "-q", "-b", "fix/8-x", wt)
        import shutil
        shutil.rmtree(str(wt))
        code, out = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("worktree demo-8: its folder is gone", out)

    def test_a_held_lock_is_noted_and_one_left_behind_says_nothing(self):
        write(self.root / ".itm" / "locks" / "mutate-left.lock", "process 2147483646, since then\n")
        with locks.take(self.root, "demo", "mutate"):
            code, out = self.doctor()
        self.assertIn("mutate-demo.lock: held now (process %d," % os.getpid(), out)
        self.assertNotIn("mutate-left.lock", out)

    def test_a_malformed_models_catalog_is_flagged_with_its_line(self):
        code, out = self.doctor()
        self.assertIn("no catalog/models.tsv", out)
        write(self.root / "catalog" / "models.tsv", "level\tlarge\topus\nrequest\tbug\thuge\tlow\n")
        code, out = self.doctor(summary=True)
        self.assertEqual(code, 1, out)
        self.assertIn("catalog/models.tsv, line 2", out)
        write(self.root / "catalog" / "models.tsv", "level\tlarge\topus\nrequest\tbug\tmedium\tlow\n")
        code, out = self.doctor()
        self.assertIn("catalog/models.tsv: 1 level(s) and 1 request type(s)", out)

    def test_a_malformed_leak_phrase_list_is_flagged_with_its_line(self):
        code, out = self.doctor()
        self.assertIn("no extra leak phrases", out)
        write(self.root / "catalog" / "leak-phrases.tsv", "# extra\ncarpeta padre\tSpanish\nrepo\n")
        code, out = self.doctor(summary=True)
        self.assertEqual(code, 1, out)
        self.assertIn("catalog/leak-phrases.tsv:3:", out)
        self.assertIn("the hooks refuse every commit", out)
        write(self.root / "catalog" / "leak-phrases.tsv", "carpeta padre\tSpanish\n")
        code, out = self.doctor()
        self.assertEqual(code, 0, out)
        self.assertIn("catalog/leak-phrases.tsv: 1 extra leak phrase(s)", out)

    def test_a_malformed_config_names_list_is_flagged_with_its_line(self):
        write(self.root / "catalog" / "config-names.tsv", "# extra\ncredencial\tSpanish\nabc\tshort\n")
        code, out = self.doctor(summary=True)
        self.assertEqual(code, 1, out)
        self.assertIn("catalog/config-names.tsv:3:", out)
        self.assertIn("itm read refuses", out)
        write(self.root / "catalog" / "config-names.tsv", "credencial\tSpanish\n")
        code, out = self.doctor()
        self.assertEqual(code, 0, out)
        self.assertIn("catalog/config-names.tsv: 1 extra configuration name(s)", out)

    def test_pending_improvements_are_mentioned(self):
        write(self.root / "journal" / "improvements" / "2026-01-01-a.md", "# A\n\n- Status: proposed\n")
        write(self.root / "journal" / "improvements" / "2026-01-02-b.md", "# B\n\n- Status: discarded (no)\n")
        code, out = self.doctor(summary=True)
        self.assertEqual(code, 0, out)
        self.assertIn("1 improvement(s) proposed or accepted", out)

    def test_the_work_folder_repo_is_checked_and_its_sync_reported(self):
        self.init(self.root)
        code, out = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("work folder: hooks missing", out)
        code, out = self.doctor(fix=True)
        self.assertEqual(code, 0, out)
        self.assertIn("work folder has no remote branch", out)


class CheckSshTest(unittest.TestCase):
    def report(self, status, windows):
        out = io.StringIO()
        report = doctor.Report(False)
        with mock.patch.object(ssh, "windows", lambda: windows), redirect_stdout(out):
            doctor.check_ssh(report, status)
        return report.attention, out.getvalue()

    def test_linux(self):
        self.assertEqual(self.report(GOOD_AGENT, False)[0], 0)
        flags, out = self.report({"openssh": False, "running": False, "keys": 0, "start": None}, False)
        self.assertEqual(flags, 1)
        self.assertIn("no ssh on the PATH", out)
        flags, out = self.report(dict(GOOD_AGENT, running=False), False)
        self.assertEqual(flags, 1)
        self.assertIn("no ssh-agent", out)
        # Without keys in the agent ssh may still use one from ~/.ssh: a note.
        flags, out = self.report(dict(GOOD_AGENT, keys=0), False)
        self.assertEqual(flags, 0)
        self.assertIn("[..]", out)

    def test_windows(self):
        self.assertEqual(self.report(GOOD_AGENT, True)[0], 0)
        for status, text in (({"openssh": False}, "OpenSSH is missing"),
                             (dict(GOOD_AGENT, running=False), "is not running"),
                             (dict(GOOD_AGENT, start="DEMAND_START"), "starts by hand"),
                             (dict(GOOD_AGENT, keys=0), "has no keys")):
            flags, out = self.report(status, True)
            self.assertEqual(flags, 1, status)
            self.assertIn(text, out)


class OutsideTest(unittest.TestCase):
    def test_outside_a_work_folder_it_refuses(self):
        with tempfile.TemporaryDirectory() as folder:
            code, _, err = run_itm("doctor", cwd=folder)
        self.assertEqual(code, 1)
        self.assertIn("not a work folder", err)


if __name__ == "__main__":
    unittest.main()
