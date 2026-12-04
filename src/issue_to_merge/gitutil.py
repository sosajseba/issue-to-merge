"""Running git.

The arguments always go as a list: nothing goes through a shell, so there are
no quotes that split and no paths that a POSIX layer on Windows rewrites.
"""
import os
import subprocess
import sys

from .base import ItmError


def run(args, cwd=None, input=None, env=None):
    """git capturing its output. Without input, stdin is the null device: git
    never waits for an answer and never consumes the stdin of a hook."""
    return subprocess.run(
        ["git"] + [str(a) for a in args],
        cwd=None if cwd is None else str(cwd),
        input=input,
        stdin=subprocess.DEVNULL if input is None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )


def out(args, cwd=None, env=None):
    """git's output without the final newline, or None if it failed."""
    result = run(args, cwd=cwd, env=env)
    if result.returncode != 0:
        return None
    return result.stdout.rstrip("\n")


def ok(args, cwd=None, env=None):
    return run(args, cwd=cwd, env=env).returncode == 0


def must(args, cwd=None, message=None, env=None):
    """git's output; if it fails, stop with the given message or the first line
    of the error."""
    result = run(args, cwd=cwd, env=env)
    if result.returncode != 0:
        detail = (result.stderr.strip().splitlines() or ["git failed"])[0]
        raise ItmError(message or detail)
    return result.stdout.rstrip("\n")


def passthrough(args, cwd=None, env=None):
    """git with its output in view (commit, push, clone, merge). Returns the
    exit code. What was already printed comes before git's output."""
    sys.stdout.flush()
    sys.stderr.flush()
    return subprocess.run(
        ["git"] + [str(a) for a in args],
        cwd=None if cwd is None else str(cwd),
        env=env,
    ).returncode


def net_args(cfg):
    """Some antivirus programs intercept TLS and schannel cannot finish its
    revocation check; ITM_GIT_NO_REVOKE_CHECK=1 turns it off only for the
    network commands of issue-to-merge, without touching the global git
    configuration."""
    return ["-c", "http.schannelCheckRevoke=false"] if cfg.no_revoke_check else []


def quiet_env(extra=None):
    """Environment for network git that has to fail fast: no credential
    prompts in the terminal and no Git Credential Manager windows."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    if extra:
        env.update(extra)
    return env
