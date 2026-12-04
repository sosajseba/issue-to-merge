"""git over SSH with the agent: Windows' ssh-agent or, elsewhere, the one of
the session (SSH_AUTH_SOCK). `itm doctor` asks for the state of the agent
(without network) and `itm credentials verify` asks GitHub which account the
key authenticates as.

It never reads a key nor the configuration in ~/.ssh: it asks the agent how
many keys it holds (ssh-add -l, without showing the fingerprints) and asks
GitHub to say which account the key belongs to.
"""
import os
import re
import shutil
import subprocess

from .repos import SSH_OPTIONS, system_ssh

GITHUB = "git@github.com"


def windows():
    return os.name == "nt"


def terminal():
    return "PowerShell" if windows() else "your terminal"


def _run(command, timeout=40):
    """(exit code, stdout + stderr); the code is None if it did not run or
    did not finish."""
    try:
        result = subprocess.run([str(c) for c in command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, universal_newlines=True, encoding="utf-8",
                                errors="replace", timeout=timeout)
        return result.returncode, result.stdout + result.stderr
    except subprocess.TimeoutExpired:
        return None, ""
    except OSError as error:
        return None, str(error)


def _ssh_add(exe):
    if windows():
        return exe.parent / "ssh-add.exe"
    found = shutil.which("ssh-add")
    return found or (exe.parent / "ssh-add")


def agent_status():
    """The state of the agent: {"openssh", "running", "keys", "start"}. On
    Windows, start is AUTO_START, DEMAND_START, DISABLED or None if it could
    not be read; elsewhere it is always None (the agent belongs to the
    session)."""
    exe = system_ssh()
    status = {"openssh": bool(exe), "running": False, "keys": 0, "start": None}
    if not exe:
        return status
    # ssh-add -l: 0 with keys, 1 without keys, 2 when the agent is not there.
    code, output = _run([_ssh_add(exe), "-l"], timeout=15)
    status["running"] = code in (0, 1)
    if code == 0:
        status["keys"] = len([line for line in output.splitlines() if line.strip()])
    if windows():
        # The labels of sc.exe come translated; the values do not.
        _, text = _run(["sc.exe", "qc", "ssh-agent"], timeout=15)
        match = re.search(r"\b(AUTO_START|DEMAND_START|DISABLED|BOOT_START|SYSTEM_START)\b", text)
        status["start"] = match.group(1) if match else None
    return status


def github_auth():
    """(account, problem): the account GitHub recognizes the agent's key as,
    or None and why not."""
    exe = system_ssh()
    if not exe:
        return None, ("Windows' OpenSSH is not installed" if windows()
                      else "there is no ssh on the PATH (package openssh-client)")
    code, output = _run([exe, "-T"] + SSH_OPTIONS.split() + [GITHUB])
    if code is None:
        return None, "no answer from github.com over SSH (network, proxy or port 22 blocked)"
    return parse_github_answer(code, output)


def parse_github_answer(code, output):
    """(account, problem) from what `ssh -T git@github.com` printed."""
    match = re.search(r"Hi ([A-Za-z0-9-]+)!", output)
    if match:
        return match.group(1), None
    if "Bad permissions" in output or "Bad owner or permissions" in output or "UNPROTECTED PRIVATE KEY" in output:
        return None, ("ssh refuses the permissions of a file in ~/.ssh (the config or the key): the person "
                      "fixes them so only their user can read them")
    if "Host key verification failed" in output:
        return None, ("github.com is not in known_hosts: the person runs ssh -T git@github.com once in %s and "
                      "accepts the fingerprint after comparing it with the one GitHub publishes" % terminal())
    if "Permission denied" in output:
        return None, ("GitHub accepts no key: it is not loaded in the agent (ssh-add in %s) or it is not "
                      "registered in the account" % terminal())
    first = (output.strip().splitlines() or ["no detail"])[0]
    return None, "ssh exited with %s: %s" % (code, first[:200])
