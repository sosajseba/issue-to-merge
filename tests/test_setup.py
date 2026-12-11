"""`itm setup`: writes .itm/config.env (with a backup), the hooks, and applies
identity, hooks and SSH to the repos; refuses invalid values before writing
anything; outside a work folder it refuses."""
import io
import os
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from unittest import mock

from issue_to_merge import config, credstore
from issue_to_merge.base import ItmError
from issue_to_merge.commands import setup

from .gitfixtures import GitCase, needs_git
from .helpers import run_itm

ARGS = ["--email", "new@example.invalid", "--name", "New Example", "--github", "octo-org", "--protocol", "https",
        "--yes"]


class Tty(io.StringIO):
    def isatty(self):
        return True


@needs_git
class SetupTest(GitCase):
    def setUp(self):
        super().setUp()
        # The store is not touched: setup only checks what is there.
        for name, func in (("available", lambda: True), ("secret_exists", lambda n, cfg: False)):
            patcher = mock.patch.object(credstore, name, func)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.config_file = self.root / ".itm" / "config.env"
        self.config_file.unlink()

    def args(self, **values):
        base = {"email": None, "name": None, "github": None, "protocol": None, "prefix": None,
                "no_revoke_check": False, "yes": False}
        base.update(values)
        return Namespace(**base)

    def run_setup(self, args, stdin=None, answers=()):
        answers = list(answers)
        out = io.StringIO()
        with mock.patch.object(config, "require_root", lambda: self.root), redirect_stdout(out):
            code = setup.execute(args, stdin=stdin or io.StringIO(), ask_input=lambda q: answers.pop(0))
        return code, out.getvalue()

    def test_writes_the_configuration_and_applies_it_to_the_repos(self):
        repo = self.new_repo("demo", hooks=False)
        code, out, err = run_itm("setup", *ARGS, cwd=str(self.root))
        self.assertEqual(code, 0, err)
        cfg = config.load(self.root)
        self.assertEqual((cfg.git_email, cfg.git_name, cfg.github_owner, cfg.git_protocol, cfg.credstore_prefix),
                         ("new@example.invalid", "New Example", "octo-org", "https", "itm"))
        self.assertEqual(self.git("-C", repo, "config", "--get", "user.email").stdout.strip(), "new@example.invalid")
        self.assertTrue(self.git("-C", repo, "config", "--get", "core.hooksPath").stdout.strip().endswith(
            ".itm/hooks"))
        self.assertTrue((self.root / ".itm" / "hooks" / "pre-commit").is_file())
        self.assertIn("1 repo(s) in repos/", out)
        self.assertIn("itm credentials set github-pat", out)

    def test_running_it_again_keeps_a_backup(self):
        self.assertEqual(run_itm("setup", *ARGS, cwd=str(self.root))[0], 0)
        first = self.config_file.read_text(encoding="utf-8")
        args = ARGS[:]
        args[args.index("octo-org")] = "octo-other"
        self.assertEqual(run_itm("setup", *args, cwd=str(self.root))[0], 0)
        backups = list(self.config_file.parent.glob("config.env.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), first)
        self.assertEqual(config.load(self.root).github_owner, "octo-other")

    def test_the_work_folder_repo_gets_identity_and_hooks(self):
        self.init(self.root)
        code, out = self.run_setup(self.args(email="new@example.invalid", github="octo-org", protocol="https",
                                             yes=True))
        self.assertEqual(code, 0)
        self.assertIn("applied to the work folder", out)
        self.assertEqual(self.git("-C", self.root, "config", "--get", "user.email").stdout.strip(),
                         "new@example.invalid")

    def test_invalid_values_write_nothing(self):
        for values, message in (({"email": "not-an-email"}, "Invalid e-mail"),
                                ({"email": "a@b.example\nITM_GITHUB_OWNER=x"}, "Invalid e-mail"),
                                ({"name": "Two\nLines"}, "Invalid name"),
                                ({"name": "Dev\x0bITM_GITHUB_OWNER=other"}, "Invalid name"),
                                ({"name": "Dev\x85ITM_GIT_PROTOCOL=ssh"}, "Invalid name"),
                                ({"name": "Dev ITM_CREDSTORE_PREFIX=x"}, "Invalid name"),
                                ({"name": "Dev\x1cITM_GIT_NO_REVOKE_CHECK=1"}, "Invalid name"),
                                ({"email": "a@b.example\x0bITM_GITHUB_OWNER=x"}, "Invalid e-mail"),
                                ({"email": "a@b.example ITM_GITHUB_OWNER=x"}, "Invalid e-mail"),
                                ({"name": '"quoted"'}, "Invalid name"),
                                ({"github": "bad/owner"}, "Invalid GitHub account"),
                                ({"github": None}, "Invalid GitHub account"),
                                ({"prefix": "../outside"}, "Invalid prefix"),
                                ({"prefix": ".."}, "Invalid prefix")):
            args = {"email": "new@example.invalid", "name": "New", "github": "octo-org", "protocol": "https",
                    "yes": True}
            args.update(values)
            with self.assertRaisesRegex(ItmError, message, msg=str(values)):
                self.run_setup(self.args(**args))
            self.assertFalse(self.config_file.exists(), values)

    def test_a_protocol_from_the_prompt_that_is_not_known_is_refused(self):
        with self.assertRaisesRegex(ItmError, "Invalid protocol"):
            self.run_setup(self.args(email="new@example.invalid", name="New", github="octo-org", prefix="itm"),
                           stdin=Tty(), answers=["ftp"])
        self.assertFalse(self.config_file.exists())

    def test_answering_no_writes_nothing(self):
        with self.assertRaisesRegex(ItmError, "Cancelled"):
            self.run_setup(self.args(email="new@example.invalid", name="New", github="octo-org", protocol="ssh",
                                     prefix="itm"), stdin=Tty(), answers=["n"])
        self.assertFalse(self.config_file.exists())

    def test_interactive_answers_and_confirmation(self):
        code, _ = self.run_setup(self.args(), stdin=Tty(),
                                 answers=["new@example.invalid", "New", "octo-org", "https", "", "y"])
        self.assertEqual(code, 0)
        cfg = config.load(self.root)
        self.assertEqual((cfg.git_email, cfg.github_owner, cfg.credstore_prefix),
                         ("new@example.invalid", "octo-org", "itm"))

    def test_stdin_from_the_null_device_does_not_ask(self):
        # On Windows isatty() is true for NUL: it asked "Confirm?" and
        # stopped with EOFError instead of going on without a terminal.
        args = self.args(email="new@example.invalid", name="New", github="octo-org", protocol="https", prefix="itm")
        with open(os.devnull) as null:
            code, out = self.run_setup(args, stdin=null)
        self.assertEqual(code, 0)
        self.assertNotIn("Confirm?", out)
        self.assertEqual(config.load(self.root).git_email, "new@example.invalid")

    def test_from_the_cli_with_stdin_from_the_null_device(self):
        args = [a for a in ARGS if a != "--yes"]
        code, out, err = run_itm("setup", *args, cwd=str(self.root), timeout=120)
        self.assertEqual(code, 0, err)
        self.assertNotIn("Confirm?", out)
        self.assertNotIn("Traceback", err)
        self.assertEqual(config.load(self.root).git_email, "new@example.invalid")

    def test_a_file_that_does_not_read_back_as_written_is_not_applied(self):
        repo = self.new_repo("demo", hooks=False)
        real_load = config.load

        def tampered(root):
            cfg = real_load(root)
            cfg.values["ITM_GITHUB_OWNER"] = "someone-else"
            return cfg
        with mock.patch.object(config, "load", tampered):
            with self.assertRaisesRegex(ItmError, "does not read back"):
                self.run_setup(self.args(email="new@example.invalid", name="New", github="octo-org",
                                         protocol="https", yes=True))
        self.assertEqual(self.git("-C", repo, "config", "--get", "core.hooksPath", check=False).stdout, "")

    def test_a_name_with_an_apostrophe_inside_is_kept(self):
        code, _ = self.run_setup(self.args(email="new@example.invalid", name="Ann O'Example", github="octo-org",
                                           protocol="https", yes=True))
        self.assertEqual(code, 0)
        self.assertEqual(config.load(self.root).git_name, "Ann O'Example")


class OutsideTest(unittest.TestCase):
    def test_outside_a_work_folder_it_refuses(self):
        with tempfile.TemporaryDirectory() as folder:
            code, _, err = run_itm("setup", *ARGS, cwd=folder)
        self.assertEqual(code, 1)
        self.assertIn("not a work folder", err)


if __name__ == "__main__":
    unittest.main()
