"""The mark of a session launched by itm autopilot.

The autopilot launches each session with ITM_AUTOPILOT_SESSION=<repo>@<n> in
its environment. It is not configuration (config.py reads no variable): it
says who is running, and with it the commands refuse what a session must not
do. itm branch, commit, sync-main, push and merge run only on the session's
repo; itm issue always adds the manual label, so that the autopilot does not
feed itself; itm api does not create or reopen issues and does not touch
labels.

The mark also signs what the session does: itm commit adds the trailer
Autopilot-Session: <repo>@<n> to every commit message (the identity stays the
person's), and itm push --pr puts at the foot of the pull request body who
opened it and the same trailer. That tells a change that went from issue to
merge without a person apart from one a person directed.

A variable that is set but is not <repo>@<n> is still a session, one that owns
no repo: it fails closed.
"""
import os

from .base import ItmError
from .repos import WORKTREE_NAME_RE

MARKER = "ITM_AUTOPILOT_SESSION"
TRAILER = "Autopilot-Session"


def current():
    """The mark of the autopilot session this process runs in, or "" outside
    one."""
    return os.environ.get(MARKER, "")


def require_repo(name, command):
    """Refuse when an autopilot session points `command` at a repo other than
    its own. `name` is the repo as the command receives it: <repo> or
    <repo>@<n>."""
    mark = current()
    if not mark:
        return
    own = WORKTREE_NAME_RE.match(mark)
    if not own:
        raise ItmError("%s is %r, which is not <repo>@<n>: %s does not run." % (MARKER, mark, command))
    if (name or "").split("@", 1)[0] != own.group("repo"):
        raise ItmError("This autopilot session is of %s: %s does not run on %s." % (mark, command, name))


def trailer():
    """The attribution trailer of a commit, or "" outside a session."""
    mark = current()
    return "%s: %s" % (TRAILER, mark) if mark else ""


def pr_footer():
    """The footer of the body of a pull request opened by a session, or ""."""
    mark = current()
    if not mark:
        return ""
    return ("Opened by the autopilot session `%s`: the plan was approved by whoever opened the issue, not by a "
            "person in the session.\n\n%s" % (mark, trailer()))


def mark_body(body):
    """The body of a pull request with the footer of the session, if it runs
    in one; as it came otherwise."""
    footer = pr_footer()
    if not footer:
        return body
    return (body or "").rstrip() + "\n\n---\n" + footer + "\n"
