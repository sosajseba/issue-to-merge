"""How an autopilot session ends, for any agent:

  itm autopilot finish <n> --merged <pr>
  itm autopilot finish <n> --needs-person "<reason>" --cause <cause>

The session runs it as its last step. It only records the claim, in
.itm/autopilot/finished/<repo>@<n>.json, without network: it is refused
outside an autopilot session (ITM_AUTOPILOT_SESSION) and for an issue that
is not the session's.

The marker is set by the launcher, not by a person: it says whose session
it is, it does not prove it. So the claim is not taken on its word: the autopilot verifies it on GitHub
(verify()): a merge counts only if the pull request is merged into the
default branch and the issue is closed; otherwise it becomes needs-person,
with what failed.

The cause of a stop, for `itm autopilot summary` (the first that fits):

%s

A session that stopped and, answered in its terminal, went on records its end
again when it is done: the stops before it stay in the record.
"""
import datetime
import json
import os
from pathlib import Path

from . import config, stops
from .agents import STATE_DIR, current_session
from .base import ItmError, info, shared_file

MERGED = "merged"
NEEDS_PERSON = "needs-person"
REASON_LIMIT = 500
if __doc__:
    __doc__ %= "\n".join("  %-9s %s" % (name, when) for name, _, when in stops.CAUSES)


def _positive(text):
    if not text.isascii() or not text.isdigit() or int(text) < 1:
        raise ItmError("Not a number of an issue or pull request: %s." % text)
    return int(text)


def record_path(root, repo, number):
    return Path(root) / STATE_DIR / "finished" / ("%s@%d.json" % (repo, number))


def configure_finish(parser):
    parser.add_argument("number", metavar="<n>", help="the issue of the session")
    end = parser.add_mutually_exclusive_group(required=True)
    end.add_argument("--merged", metavar="<pr>", help="the pull request that closes the issue was merged")
    end.add_argument("--needs-person", metavar="<reason>",
                     help="what the session cannot decide or do on its own, in one line")
    parser.add_argument("--cause", metavar="<cause>",
                        help="with --needs-person, required: %s" % ", ".join(stops.NAMES))


def finish(root, number, merged=None, needs_person=None, cause=None, environ=None, now=None):
    """Record the end of the session, with the stops it already had. Returns
    the record."""
    session = current_session(environ)
    if session is None:
        raise ItmError("itm autopilot finish is only for an autopilot session (%s is not set)."
                       % "ITM_AUTOPILOT_SESSION")
    repo, own = session
    if number != own:
        raise ItmError("This session is the one of %s#%d, not of #%d: it finishes only its own issue."
                       % (repo, own, number))
    stamp = now or datetime.datetime.now(datetime.timezone.utc)
    at = stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
    stopped = stops.recorded(read_record(root, repo, number))
    if merged is not None:
        if cause is not None:
            raise ItmError("--cause goes with --needs-person: a merge has none.")
        record = {"end": MERGED, "pull_request": merged}
    else:
        reason = " ".join((needs_person or "").split())
        if not reason:
            raise ItmError("--needs-person needs the reason, in one line.")
        if cause not in stops.NAMES:
            raise ItmError("--needs-person needs its --cause, the first that fits:\n%s" % "\n".join(
                "  %-9s %s" % (name, when) for name, _, when in stops.CAUSES))
        record = {"end": NEEDS_PERSON, "reason": reason[:REASON_LIMIT], "cause": cause}
        stopped.append({"at": at, "cause": cause})
    record = dict({"repo": repo, "issue": number}, at=at, **record)
    if stopped:
        record["stops"] = stopped
    path = record_path(root, repo, number)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    shared_file(os.replace, str(temporary), str(path))
    return record


def read_record(root, repo, number):
    """The record a session left, or None. One that cannot be read, or that
    is not of that issue, is a needs-person record with the reason."""
    path = record_path(root, repo, number)
    if not path.exists():
        return None
    try:
        record = json.loads(shared_file(path.read_text, "utf-8"))
    except (OSError, ValueError) as error:
        # Without the path: the reason goes to the issue, and a local path
        # does not pass the content policy.
        detail = error.strerror if isinstance(error, OSError) and error.strerror else error
        return {"end": NEEDS_PERSON, "reason": "the end of the session could not be read: %s" % detail}
    if (not isinstance(record, dict) or record.get("repo") != repo or record.get("issue") != number
            or record.get("end") not in (MERGED, NEEDS_PERSON)):
        return {"end": NEEDS_PERSON, "reason": "the end the session recorded is not valid"}
    return record


def verify(gh, owner, repo, number, record):
    """(end, reason, pull request) of a record, checked on GitHub. A claimed
    merge that is not one becomes needs-person, with what failed."""
    if record.get("end") != MERGED:
        return NEEDS_PERSON, record.get("reason") or "the session asked for the person", None
    pr = record.get("pull_request")
    if not isinstance(pr, int) or isinstance(pr, bool) or pr < 1:
        return NEEDS_PERSON, "the session claimed a merge without a valid pull request", None
    base = "repos/%s/%s" % (owner, repo)
    try:
        default = gh.get(base).get("default_branch")
        pull = gh.get("%s/pulls/%d" % (base, pr))
        issue = gh.get("%s/issues/%d" % (base, number))
    except ItmError as error:
        return NEEDS_PERSON, "the claimed merge of #%d could not be checked on GitHub: %s" % (pr, error), pr
    problems = []
    if not pull.get("merged"):
        problems.append("the pull request #%d is not merged" % pr)
    elif (pull.get("base") or {}).get("ref") != default:
        problems.append("the pull request #%d was merged into %s, not into %s"
                        % (pr, (pull.get("base") or {}).get("ref"), default))
    if issue.get("state") != "closed":
        problems.append("the issue #%d is still open" % number)
    elif issue.get("state_reason") not in (None, "completed"):
        problems.append("the issue #%d was closed as %s" % (number, issue.get("state_reason")))
    if problems:
        return NEEDS_PERSON, "the session claimed a merge, but %s" % " and ".join(problems), pr
    return MERGED, "pull request #%d merged" % pr, pr


def execute_finish(args):
    root = config.require_root()
    number = _positive(args.number)
    merged = _positive(args.merged.lstrip("#")) if args.merged is not None else None
    record = finish(root, number, merged=merged, needs_person=args.needs_person, cause=args.cause)
    if record["end"] == MERGED:
        info("Recorded: %s#%d finished with the pull request #%d merged. The autopilot checks it on GitHub."
             % (record["repo"], number, merged))
    else:
        info("Recorded: %s#%d needs the person (%s): %s" % (record["repo"], number, record["cause"], record["reason"]))
    return 0
