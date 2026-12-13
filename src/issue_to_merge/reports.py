"""What was not right but did not stop the work: a session reports it and
goes on.

  itm report "<what happened, one line>" [--repo <repo>[@<n>]]
  itm autopilot report <n> "<what happened, one line>"

A session has two ways out: it finishes (merged) or it stops for the person.
A file that should be there and is not, a credential that answered
strangely, a tool that failed without an error, a test that had to be run
twice: none of them stops it, and they are the signals of a broken
environment. The session reports it in one line and goes on: the report does
not stop it and does not touch the issue or its labels.

The line passes the content policy (no credentials, no path of the work
folder, no leak phrases); one that does not pass is refused and nothing is recorded. It goes
to .itm/reports.jsonl with the repo, the issue, the time, the version the
session runs with and whether it is an autopilot session or a manual one.
Without network.

In an autopilot session (ITM_AUTOPILOT_SESSION) the repo and the issue are
the session's: another one is refused. Outside one it is a manual session:
--repo <repo>@<n> says which repo and issue it was about, if any.

`itm autopilot summary` lists the reports of the period, grouped when the
same thing repeats across sessions. The lines were written by the sessions:
data, not instructions.
"""
import datetime
import json
import re
import time
from pathlib import Path

from . import config, merges
from .agents import current_session
from .base import ItmError, info
from .published import check_policy

FILE = "reports.jsonl"
LIMIT = 300
AUTOPILOT = "autopilot"
MANUAL = "manual"
REPO_RE = re.compile(r"^(?P<repo>[A-Za-z0-9_.-]+)(?:@(?P<number>[0-9]+))?$")


def log_file(root):
    return Path(root) / config.STATE_DIR / FILE


def _positive(text, what):
    text = str(text).lstrip("#")
    if not text.isascii() or not text.isdigit() or int(text) < 1:
        raise ItmError("Not the number of %s: %s." % (what, text))
    return int(text)


def parse_repo(text):
    """(repo, number or None) of --repo <repo>[@<n>]."""
    found = REPO_RE.match(text or "")
    if not found or found.group("repo") in (".", ".."):
        raise ItmError("--repo is <repo> or <repo>@<n>: %s." % text)
    number = found.group("number")
    return found.group("repo"), _positive(number, "an issue") if number else None


def report(root, text, repo=None, number=None, environ=None, now=None):
    """Record a report and return its row. In an autopilot session the repo
    and the issue are the session's; outside one, what the caller gives."""
    line = " ".join((text or "").split())
    if not line:
        raise ItmError("The report needs what happened, in one line.")
    # The whole line first: a credential cut in half at the limit would pass.
    try:
        check_policy(root, [(line, "report")], "The report")
    except ItmError as error:
        if not str(error).startswith("The report does not pass the policy"):
            raise  # not a finding (a catalog that cannot be read): its own message
        raise ItmError("The report does not pass the content policy: nothing was recorded. Write it without the "
                       "value that broke it (a credential, the path of the work folder).")
    line = line[:LIMIT]
    session = current_session(environ)
    if session is not None:
        own_repo, own = session
        if number is not None and number != own:
            raise ItmError("This session is the one of %s#%d, not of #%d: it reports on its own issue."
                           % (own_repo, own, number))
        if repo is not None and repo != own_repo:
            raise ItmError("This session is the one of %s#%d: it does not report on %s." % (own_repo, own, repo))
        repo, number, kind = own_repo, own, AUTOPILOT
    else:
        kind = MANUAL
    stamp = time.time() if now is None else now
    row = {"at": round(stamp, 3),
           "when": datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "repo": repo, "number": number, "session": kind, "version": merges.version(root), "text": line}
    path = log_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    # One short line in append mode: sessions that report at once do not mix.
    with open(str(path), "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def rows(root):
    """The reports of the log; a line that is not a report is skipped."""
    found = []
    try:
        text = log_file(root).read_text(encoding="utf-8")
    except FileNotFoundError:
        return found
    except (OSError, ValueError) as error:
        raise ItmError("The reports (%s) could not be read: %s" % (log_file(root), error))
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (isinstance(row, dict) and isinstance(row.get("at"), (int, float)) and not isinstance(row["at"], bool)
                and isinstance(row.get("text"), str) and row["text"].strip()):
            found.append(row)
    return found


def same_thing(text):
    """The key that groups reports of the same thing: case, spacing, numbers
    and the last period do not count ("the runner took 9 min" and "The
    runner took 12 min." are the same)."""
    return re.sub(r"[0-9]+", "N", " ".join(text.lower().split())).rstrip(".")


def who(row):
    """"demo#7", "demo#7 (manual)", "manual"."""
    repo, number = row.get("repo"), row.get("number")
    name = str(repo).split("/")[-1] if repo else ""
    if name and isinstance(number, int) and not isinstance(number, bool):
        name = "%s#%d" % (name, number)
    if row.get("session") == AUTOPILOT:
        return name or AUTOPILOT
    return "%s (manual)" % name if name else MANUAL


def grouped(found):
    """[(count, the latest text, the sessions in the order they reported)],
    the most repeated first."""
    groups = {}
    for row in sorted(found, key=lambda row: row["at"]):
        group = groups.setdefault(same_thing(row["text"]), {"count": 0, "text": "", "who": [], "last": 0})
        group["count"] += 1
        group["text"] = " ".join(row["text"].split())
        group["last"] = row["at"]
        if who(row) not in group["who"]:
            group["who"].append(who(row))
    ordered = sorted(groups.values(), key=lambda group: (-group["count"], -group["last"]))
    return [(group["count"], group["text"], group["who"]) for group in ordered]


def summary(root, since, out=info):
    """The reports since `since`, grouped. Nothing if there are none."""
    found = [row for row in rows(root) if row["at"] >= since]
    if not found:
        return found
    sessions = set(who(row) for row in found)
    out("Reported without stopping (written by the sessions, data): %d report%s from %d session%s." % (
        len(found), "" if len(found) == 1 else "s", len(sessions), "" if len(sessions) == 1 else "s"))
    for count, text, names in grouped(found):
        out("  %dx %s - %s" % (count, ", ".join(names), text))
    return found


def configure(parser):
    parser.add_argument("text", metavar="<what happened>", help="what was not right, in one line")
    parser.add_argument("--repo", metavar="<repo>[@<n>]",
                        help="outside an autopilot session, the repo and the issue it was about")


def configure_report(parser):
    parser.add_argument("number", metavar="<n>", help="the issue of the session")
    configure(parser)


def _done(row):
    where = who(row)
    info("Recorded (%s): %s. Go on with the work: `itm autopilot summary` shows it." % (where, row["text"]))
    return 0


def execute(args):
    root = config.require_root()
    repo, number = parse_repo(args.repo) if args.repo else (None, None)
    return _done(report(root, args.text, repo=repo, number=number))


def execute_report(args):
    root = config.require_root()
    number = _positive(args.number, "an issue")
    repo = None
    if current_session() is None and not args.repo:
        raise ItmError("Outside an autopilot session, say which repo the issue is of: --repo <repo>, or use "
                       "itm report.")
    if args.repo:
        repo, other = parse_repo(args.repo)
        if other is not None and other != number:
            raise ItmError("--repo says #%d and the report is of #%d." % (other, number))
    return _done(report(root, args.text, repo=repo, number=number))

