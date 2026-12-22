"""Disposable git repos for the tests: a work folder in a temporary folder,
repos with a bare remote next to them, and a git that reads no configuration
of the machine (no global or system config, no identity from the
environment)."""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge.hooks import write_hooks
from issue_to_merge.repos import install_hooks

from .helpers import write

EMAIL = "dev@example.invalid"
NAME = "Dev Example"
HAS_GIT = shutil.which("git") is not None
needs_git = unittest.skipUnless(HAS_GIT, "git is not installed in this environment")

# Variables of the machine that would change what git does in the tests.
_DROP = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_DIR",
         "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "EMAIL", "GIT_SEQUENCE_EDITOR", "GIT_EDITOR")

# After a commit or a push git leaves its maintenance running on its own, in
# the repo and in the remote: its lock appears and goes while the test deletes
# the folder, and the deletion fails (seen on macOS).
GITCONFIG = "[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n[receive]\n\tautogc = false\n"


def _remove_readonly(func, path, _):
    os.chmod(path, stat.S_IWRITE)
    func(path)


class GitCase(unittest.TestCase):
    """A test with an isolated git and a work folder at self.root, with an
    identity in .itm/config.env and the hooks written in .itm/hooks/."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-test-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), onerror=_remove_readonly)
        gitconfig = self.tmp / "gitconfig"
        write(gitconfig, GITCONFIG)
        env = {k: v for k, v in os.environ.items() if k not in _DROP}
        env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(gitconfig),
                    "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true"})
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = self.tmp / "work"
        self.make_work_folder(self.root)

    # --- the work folder ----------------------------------------------------

    def make_work_folder(self, root, email=EMAIL, name=NAME):
        write(root / "itm.env", "# shared defaults\n")
        if email:
            write(root / ".itm" / "config.env", "ITM_GIT_EMAIL=%s\nITM_GIT_NAME=%s\nITM_GIT_PROTOCOL=https\n"
                  % (email, name))
        (root / "repos").mkdir(parents=True, exist_ok=True)
        write_hooks(root)

    # --- git ----------------------------------------------------------------

    def git(self, *args, check=True, env=None, input=None):
        proc = subprocess.run(["git"] + [str(a) for a in args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              input=input, universal_newlines=True, encoding="utf-8", errors="replace",
                              env=env, **({} if input is not None else {"stdin": subprocess.DEVNULL}))
        if check and proc.returncode != 0:
            raise AssertionError("git %s failed:\n%s%s" % (" ".join(map(str, args)), proc.stdout, proc.stderr))
        return proc

    def init(self, repo, branch="main", email=EMAIL, name=NAME):
        self.git("init", "-q", "-b", branch, repo)
        self.git("-C", repo, "config", "core.autocrlf", "false")
        self.git("-C", repo, "config", "user.email", email)
        self.git("-C", repo, "config", "user.name", name)
        return Path(repo)

    def new_repo(self, name, folder=None, hooks=True):
        """repos/<name> (or folder/<name>) with a bare remote, a first commit
        on main pushed, and the hooks of the work folder."""
        repo = (folder or self.root / "repos") / name
        bare = self.tmp / "remotes" / (name + ".git")
        self.git("init", "-q", "--bare", "-b", "main", bare)
        self.init(repo)
        self.git("-C", repo, "remote", "add", "origin", bare)
        write(repo / "README.md", "base\n")
        self.git("-C", repo, "add", "README.md")
        self.git("-C", repo, "commit", "-q", "--no-verify", "-m", "chore: base")
        self.git("-C", repo, "push", "-q", "--no-verify", "-u", "origin", "main")
        if hooks:
            install_hooks(self.root, repo)
        return repo

    def commit_file(self, repo, path, content, message="feat: change", env=None):
        """Write, add and commit one file. The process of the commit."""
        write(Path(repo) / path, content + "\n")
        self.git("-C", repo, "add", "--", path)
        return self.git("-C", repo, "commit", "-q", "-m", message, check=False, env=env)

    def reset(self, repo):
        """Drop whatever a refused attempt left staged."""
        self.git("-C", repo, "reset", "-q", "--hard", "HEAD")
        self.git("-C", repo, "clean", "-qfd")

    # --- assertions ---------------------------------------------------------

    def assertAccepted(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def assertRefused(self, proc, *fragments):
        output = proc.stdout + proc.stderr
        self.assertNotEqual(proc.returncode, 0, output)
        self.assertIn("[itm]", output)
        self.assertIn("refused", output)
        for fragment in fragments:
            self.assertIn(fragment, output)
        return output


def python_script(folder, name, code):
    """A Python script that git can run as an editor: its command line, with
    forward slashes so that git's sh takes it on Windows too."""
    path = Path(folder) / name
    write(path, code)
    return '"%s" "%s"' % (Path(sys.executable).as_posix(), path.as_posix())
