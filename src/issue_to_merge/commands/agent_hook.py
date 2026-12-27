"""The hooks of a manual session of the coding agent: what the agent itself
runs, never a person.

`itm init` writes them in .claude/settings.json of the work folder, next to
the permissions, and Claude Code runs them:

  itm agent-hook session-start    when a session opens (startup, resume,
                                  clear, fork) and after each compaction
  itm agent-hook git-branch       before each shell command, in Bash and in
                                  PowerShell

session-start puts the key rules (rules/key-rules.md of the package) in the
context of the session. Claude Code reads AGENTS.md again after a compaction,
but not a file the agent had read: without this, the base rules are left in
the summary of the conversation. When the session opens, not after a
compaction, it also runs `itm update` and adds what it said. The session
always opens: an update that fails, or that has no network, is told to the
person and to the agent, and one that takes more than 30 seconds is left to
finish on its own.

git-branch refuses a branch created with git by hand in a repo of the work
folder (git switch -c, git checkout -b, git branch <new>...) and names the
`itm branch` to use (branchguard.py). A request it cannot read is refused.

Both read the agent's JSON from the standard input and answer with JSON. In
an autopilot session they do nothing: it has its own flow and its own gate.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .. import config, session

KEY_RULES = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) / "rules" / "key-rules.md"
# Less than the timeout of the hook (agents.MANUAL_HOOKS): past that, Claude
# Code drops everything the hook said, the rules included.
UPDATE_SECONDS = 30
# Claude Code gives the model up to 10,000 characters of what a hook adds, and
# above that only a preview: the key rules and the update fit together
# (tests/test_agent_hook.py).
CONTEXT_LIMIT = 10000
UPDATE_LIMIT = 1500
# `itm update` in this same Python, without the current folder among the places
# modules come from: a json.py in the work folder is not the library's.
UPDATE = ("import sys; sys.path[:] = [each for each in sys.path if each]; "
          "from issue_to_merge.cli import main; sys.exit(main(['update']))")


def configure(parser):
    parser.add_argument("hook", choices=("session-start", "git-branch"))


def _root(request):
    """The work folder of the session: the folder it was opened in
    (CLAUDE_PROJECT_DIR), or where it is now. From a worktree of the work
    folder (.itm/wt/<slug>), the work folder it comes from. None outside one."""
    cwd = request.get("cwd")
    for start in (os.environ.get("CLAUDE_PROJECT_DIR"), cwd if isinstance(cwd, str) else None, os.getcwd()):
        root = config.find_root(start) if start else None
        if root is not None:
            if root.parent.name == "wt" and root.parent.parent.name == config.STATE_DIR:
                return config.find_root(root.parent) or root
            return root
    return None


def _shorten(text, limit):
    """The start and the end of a long text: what needs attention goes last."""
    half = (limit - 5) // 2
    return text if len(text) <= limit else text[:half] + "\n...\n" + text[-half:]


def update(root, seconds=None, command=None):
    """Run `itm update` in the work folder: (what it said, whether the person
    has to know). It never raises, and never waits more than `seconds`."""
    seconds = UPDATE_SECONDS if seconds is None else seconds
    command = command or [sys.executable, "-c", UPDATE]
    try:
        # A file, not a pipe: what is still running after the limit does not
        # hold this process, and it can finish writing.
        with tempfile.TemporaryFile() as output:
            process = subprocess.Popen(command, cwd=str(root), stdin=subprocess.DEVNULL, stdout=output,
                                       stderr=subprocess.STDOUT)
            try:
                code = process.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                # Not killed: cut in the middle, git could leave a lock behind.
                process.returncode = 0  # no "still running" warning when it is collected
                return ("itm update did not finish in %d seconds (a slow network?) and goes on by itself: the work "
                        "folder may not be up to date yet. Run itm update again before changing anything."
                        % seconds), True
            output.seek(0)
            said = output.read().decode("utf-8", "replace").replace("\r\n", "\n").strip()
    except (OSError, subprocess.SubprocessError) as error:
        return "itm update could not run (%s): the work folder may not be up to date." % error, True
    if code and not said:
        said = "itm update failed (exit code %d): the work folder may not be up to date." % code
    return _shorten(said, UPDATE_LIMIT), bool(code)


def session_start(request, root):
    """What the hook answers when a session opens or was compacted."""
    context = KEY_RULES.read_text(encoding="utf-8").strip()
    answer = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
    if request.get("source") == "compact":
        return answer
    said, attention = update(root)
    if said:
        answer["hookSpecificOutput"]["additionalContext"] = (
            context + "\n\n## The work folder now\n\n`itm update` already ran when this session opened:\n\n" + said)
    if attention:
        answer["systemMessage"] = "issue-to-merge, when the session opened: " + said
    return answer


def git_branch(request, root):
    """What the hook answers before a shell command: a denial, or nothing."""
    from .. import branchguard
    data = request.get("tool_input")
    command = data.get("command") if isinstance(data, dict) else None
    if not isinstance(command, str):
        return None
    cwd = request.get("cwd")
    reason = branchguard.refusal(command, root, cwd if isinstance(cwd, str) else None,
                                 powershell=request.get("tool_name") == "PowerShell")
    if not reason:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def execute(args, stdin=None):
    if session.current():
        return 0
    try:
        # Bytes: on Windows the standard input is not UTF-8 by default.
        raw = (stdin or sys.stdin.buffer).read()
        request = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(request, dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError) as error:
        if args.hook == "git-branch":
            # Exit code 2 refuses the command, with the reason in stderr.
            sys.stderr.write("The itm hook could not read the request (%s): refused.\n" % error)
            return 2
        request = {}  # the rules do not depend on it
    root = _root(request)
    if root is None:
        return 0
    if args.hook == "session-start":
        answer = session_start(request, root)
    else:
        try:
            answer = git_branch(request, root)
        except Exception as error:  # noqa: BLE001 -- a check that fails refuses, it never lets the command through
            sys.stderr.write("The itm hook could not check the command (%s): refused.\n" % error)
            return 2
    if answer:
        print(json.dumps(answer))
    return 0
