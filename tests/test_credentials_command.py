"""`itm credentials`: check, set (only from a terminal), rm, verify against a
fake GitHub on 127.0.0.1 and a fake ssh, and the refusals. The store is faked:
no real credential is touched."""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from issue_to_merge import credstore, ssh
from issue_to_merge.base import ItmError
from issue_to_merge.commands import credentials
from issue_to_merge.github import GitHub

from .helpers import run_itm, write
from .test_github import FakeServer

TOKEN = "dummy-token-for-tests"


class Cfg:
    def __init__(self, protocol="https", owner="octo-org"):
        self.credstore_prefix = "itm-test"
        self.github_owner = owner
        self.git_protocol = protocol


class FakeStore:
    """The store as a dict, patched into credstore."""

    def __init__(self, test, values=None, available=True):
        self.values = dict(values or {})
        for name, func in (("available", lambda: available),
                           ("secret_exists", lambda n, cfg: n in self.values),
                           ("write_secret", self.write),
                           ("remove_secret", lambda n, cfg: self.values.pop(n, None) is not None)):
            patcher = mock.patch.object(credstore, name, func)
            patcher.start()
            test.addCleanup(patcher.stop)

    def write(self, name, value, cfg):
        credstore.require_known(name)
        self.values[name] = value


class Tty(io.StringIO):
    def __init__(self, tty):
        super().__init__()
        self.tty = tty

    def isatty(self):
        return self.tty


def capture(func, *args, **kwargs):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = func(*args, **kwargs)
    return code, out.getvalue(), err.getvalue()


class CheckTest(unittest.TestCase):
    def test_without_a_store_it_says_why_and_fails(self):
        FakeStore(self, available=False)
        code, out, _ = capture(credentials.check, Cfg())
        self.assertEqual(code, 1)
        self.assertIn("There is no credential store", out)

    def test_a_missing_credential_fails_and_says_how_to_load_it(self):
        FakeStore(self)
        code, out, _ = capture(credentials.check, Cfg())
        self.assertEqual(code, 1)
        self.assertIn("[MISSING] github-pat", out)
        self.assertIn("itm credentials set <name>", out)

    def test_everything_loaded_never_shows_the_value(self):
        FakeStore(self, {"github-pat": TOKEN})
        code, out, err = capture(credentials.check, Cfg())
        self.assertEqual(code, 0)
        self.assertIn("[OK]      github-pat", out)
        self.assertNotIn(TOKEN, out + err)


class SetTest(unittest.TestCase):
    def test_without_a_terminal_it_refuses_before_asking(self):
        store = FakeStore(self)
        asked = []
        with self.assertRaisesRegex(ItmError, "interactive terminal"):
            credentials.set_secret(Cfg(), "github-pat", stdin=Tty(False), prompt=asked.append)
        self.assertEqual(asked, [])
        self.assertEqual(store.values, {})

    def test_stdin_from_the_null_device_is_not_a_terminal(self):
        # On Windows isatty() is true for NUL: an agent that redirects from
        # it must not get past the guard.
        store = FakeStore(self, {"github-pat": TOKEN})
        asked = []
        with open(os.devnull) as null:
            with self.assertRaisesRegex(ItmError, "set needs an interactive terminal"):
                credentials.set_secret(Cfg(), "github-pat", stdin=null, prompt=asked.append)
            with self.assertRaisesRegex(ItmError, "rm needs an interactive terminal"):
                credentials.remove(Cfg(), "github-pat", stdin=null)
        self.assertEqual(asked, [])
        self.assertEqual(store.values, {"github-pat": TOKEN})

    def test_from_a_terminal_it_stores_without_echo_or_showing_it(self):
        store = FakeStore(self)
        code, out, err = capture(credentials.set_secret, Cfg(), "github-pat", stdin=Tty(True),
                                 prompt=lambda text: " %s \n" % TOKEN)
        self.assertEqual(code, 0)
        self.assertEqual(store.values, {"github-pat": TOKEN})
        self.assertIn("stored", err)
        self.assertNotIn(TOKEN, out + err)
        self.assertNotIn(str(len(TOKEN)), out + err)

    def test_an_empty_value_is_not_stored(self):
        store = FakeStore(self)
        with self.assertRaisesRegex(ItmError, "No value"):
            capture(credentials.set_secret, Cfg(), "github-pat", stdin=Tty(True), prompt=lambda text: "  ")
        self.assertEqual(store.values, {})

    def test_a_name_outside_the_inventory_is_refused(self):
        store = FakeStore(self)
        with self.assertRaisesRegex(ItmError, "not in the inventory"):
            credentials.set_secret(Cfg(), "other", stdin=Tty(True), prompt=lambda text: TOKEN)
        self.assertEqual(store.values, {})

    def test_remove_from_a_terminal(self):
        store = FakeStore(self, {"github-pat": TOKEN})
        self.assertEqual(capture(credentials.remove, Cfg(), "github-pat", stdin=Tty(True))[0], 0)
        self.assertEqual(store.values, {})
        self.assertEqual(capture(credentials.remove, Cfg(), "github-pat", stdin=Tty(True))[0], 1)

    def test_remove_without_a_terminal_is_refused(self):
        store = FakeStore(self, {"github-pat": TOKEN})
        with self.assertRaisesRegex(ItmError, "interactive terminal"):
            credentials.remove(Cfg(), "github-pat", stdin=Tty(False))
        self.assertEqual(store.values, {"github-pat": TOKEN})


class CommandTest(unittest.TestCase):
    """The command as a user runs it, in a work folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        write(self.root / "itm.env", "")

    def test_there_is_no_get(self):
        code, out, err = run_itm("credentials", "get", "github-pat", cwd=str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("no reading from the command line", err)
        self.assertEqual(out, "")

    def test_set_and_rm_without_a_terminal_are_refused(self):
        for action in ("set", "rm"):
            code, _, err = run_itm("credentials", action, "github-pat", cwd=str(self.root), stdin=TOKEN.encode())
            self.assertEqual(code, 1, action)
            self.assertIn("interactive terminal", err)

    def test_set_and_rm_with_stdin_from_the_null_device_are_refused(self):
        # run_itm without stdin gives the process the null device (NUL on
        # Windows). The timeout stops a set that would wait at its prompt.
        for action in ("set", "rm"):
            code, _, err = run_itm("credentials", action, "github-pat", cwd=str(self.root), timeout=60)
            self.assertEqual(code, 1, action)
            self.assertIn("%s needs an interactive terminal" % action, err)

    def test_set_and_rm_need_a_name_and_check_takes_none(self):
        for args, message in ((("set",), "name is missing"), (("rm",), "name is missing"),
                              (("check", "github-pat"), "takes no name")):
            code, _, err = run_itm("credentials", *args, cwd=str(self.root))
            self.assertEqual(code, 1, args)
            self.assertIn(message, err)

    def test_outside_a_work_folder_it_refuses(self):
        with tempfile.TemporaryDirectory() as other:
            code, _, err = run_itm("credentials", "check", cwd=other)
        self.assertEqual(code, 1)
        self.assertIn("not a work folder", err)


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeServer()
        self.addCleanup(self.api.close)
        self.store = FakeStore(self, {"github-pat": TOKEN})

    def client(self, cfg):
        return GitHub(TOKEN, api=self.api.url(""))

    def verify(self, cfg, auth=lambda: ("octo-org", None)):
        return capture(credentials.verify, cfg, make_client=self.client, github_auth=auth)

    def answer(self, status, scopes=None):
        headers = {"Content-Type": "application/json"}
        if scopes is not None:
            headers["X-OAuth-Scopes"] = scopes
        for path in ("/user", "/user/repos?per_page=1"):
            self.api.routes[path] = (status, headers, b'{"message": "x"}' if status != 200 else b"{}")

    def test_a_token_that_authenticates(self):
        self.answer(200)
        code, out, _ = self.verify(Cfg())
        self.assertEqual(code, 0, out)
        self.assertIn("Every credential authenticates", out)
        self.assertEqual(self.api.auth("/user"), ["Bearer " + TOKEN])
        self.assertNotIn(TOKEN, out)

    def test_a_rejected_token_fails_with_the_hint(self):
        self.answer(401)
        code, out, _ = self.verify(Cfg())
        self.assertEqual(code, 1)
        self.assertIn("[FAILED] GitHub", out)
        self.assertIn("HTTP 401/403", out)

    def test_scopes_it_does_not_use_are_reported(self):
        self.answer(200, scopes="repo, delete_repo")
        code, out, _ = self.verify(Cfg())
        self.assertEqual(code, 0)
        self.assertIn("scopes of the classic token: delete_repo, repo", out)
        self.assertIn("does not use: delete_repo", out)

    def test_without_the_token_it_fails_and_asks_nothing(self):
        self.store.values.clear()
        code, out, _ = self.verify(Cfg())
        self.assertEqual(code, 1)
        self.assertIn("[MISSING] github-pat", out)
        self.assertEqual(self.api.requests, [])

    def test_a_stored_token_that_cannot_be_used_fails(self):
        def broken(cfg):
            raise ItmError("the stored github-pat is empty")
        code, out, _ = capture(credentials.verify, Cfg(), make_client=broken, github_auth=lambda: (None, None))
        self.assertEqual(code, 1)
        self.assertIn("[FAILED] GitHub", out)

    def test_ssh_with_the_right_account(self):
        self.answer(200)
        code, out, _ = self.verify(Cfg("ssh"), auth=lambda: ("Octo-Org", None))
        self.assertEqual(code, 0, out)
        self.assertIn("authenticates as Octo-Org", out)

    def test_ssh_with_another_account_fails(self):
        self.answer(200)
        self.api.routes["/user"] = (200, {"Content-Type": "application/json"}, b'{"login": "dev-user"}')
        code, out, _ = self.verify(Cfg("ssh"), auth=lambda: ("someone-else", None))
        self.assertEqual(code, 1)
        self.assertIn("authenticates as someone-else, not as octo-org nor dev-user", out)
        self.assertNotIn("HTTP 401/403", out)

    def test_ssh_as_the_user_of_the_token_when_the_owner_is_an_organization(self):
        self.answer(200)
        self.api.routes["/user"] = (200, {"Content-Type": "application/json"}, b'{"login": "dev-user"}')
        code, out, _ = self.verify(Cfg("ssh"), auth=lambda: ("Dev-User", None))
        self.assertEqual(code, 0, out)
        self.assertIn("authenticates as Dev-User", out)

    def test_ssh_without_an_answer_fails_with_the_reason(self):
        self.answer(200)
        code, out, _ = self.verify(Cfg("ssh"), auth=lambda: (None, "no answer from github.com over SSH"))
        self.assertEqual(code, 1)
        self.assertIn("no answer from github.com over SSH", out)

    def test_https_does_not_try_ssh(self):
        self.answer(200)
        called = []
        code, _, _ = self.verify(Cfg("https"), auth=lambda: called.append(1) or (None, "x"))
        self.assertEqual(code, 0)
        self.assertEqual(called, [])


class SshAnswerTest(unittest.TestCase):
    def test_what_github_says(self):
        self.assertEqual(ssh.parse_github_answer(1, "Hi octo-org! You've successfully authenticated, but..."),
                         ("octo-org", None))
        for text, reason in (("git@github.com: Permission denied (publickey).", "accepts no key"),
                             ("Host key verification failed.", "known_hosts"),
                             ("Bad owner or permissions on /dev/null/config", "permissions"),
                             ("WARNING: UNPROTECTED PRIVATE KEY FILE!", "permissions"),
                             ("something else\nmore", "exited with 255: something else"),
                             ("", "no detail")):
            user, problem = ssh.parse_github_answer(255, text)
            self.assertIsNone(user, text)
            self.assertIn(reason, problem)

    def test_without_ssh_it_says_so(self):
        with mock.patch.object(ssh, "system_ssh", lambda: None):
            user, problem = ssh.github_auth()
        self.assertIsNone(user)
        self.assertIn("OpenSSH" if os.name == "nt" else "no ssh on the PATH", problem)

    def test_the_agent_without_ssh(self):
        with mock.patch.object(ssh, "system_ssh", lambda: None):
            self.assertEqual(ssh.agent_status(), {"openssh": False, "running": False, "keys": 0, "start": None})


if __name__ == "__main__":
    unittest.main()
