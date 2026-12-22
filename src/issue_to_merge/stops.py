"""The stops of the autopilot sessions: each time one waited for a person,
with its cause, and how many the issue could have avoided.

A session says the cause when it stops (`itm autopilot finish <n>
--needs-person "<reason>" --cause <cause>`), from the fixed list below: the
one of the rules (flows/autopilot.md, "When to stop") is the same, and a test
compares them. The pass writes the stops of a session in its history row:

  - the ones it recorded with finish, also when a person answered it in its
    terminal and it went on to the merge;
  - the ones it only asked in its terminal: a turn that ended with the line for
    the person (FOR THE PERSON:, or ITM_PERSON_MARK), in a session that
    recorded no stop. It counts once, and its cause is not known;
  - the end the pass decided (cut, dead, quiet without asking, a claimed merge
    that is not one), as `session`.

A stop without a cause is unknown: it is never guessed from the text.
"""
import calendar
import datetime
import re

# (cause, whether the issue could have avoided it, when to use it).
CAUSES = (
    ("reserved", True, "the issue touches infrastructure, permissions, secrets, `.github/` or a reserved path, also "
                       "when its pull request is green and only waits for the person because of that"),
    ("too-big", True, "it does not fit in one session or in one pull request"),
    ("decision", True, "a decision the issue leaves open, criteria that are missing or cannot be met, or something "
                       "it needs from outside the repo"),
    ("ci", False, "the CI or a test stays red"),
    ("tool", False, "a tool, a hook or a policy of itm refuses something and it is not a mistake of yours"),
    ("merge", False, "only the merge is missing, and no reserved path is why: the repo is in mode `pr`, or the "
                     "classifier gives the pull request to the person"),
    ("other", False, "none of the above"),
)
NAMES = tuple(name for name, _, _ in CAUSES)
AVOIDABLE = frozenset(name for name, avoidable, _ in CAUSES if avoidable)
# Only the pass writes it: the session did not stop, it was cut, died, went
# quiet without finishing or claimed a merge that is not one.
SESSION = "session"
UNKNOWN = "unknown"


def epoch(text):
    """A moment in UTC (2026-12-06T10:00:00Z, with or without fractions) as
    seconds since the epoch, or None."""
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    fraction = re.match(r"\.\d+", text[19:])
    return calendar.timegm(moment.timetuple()) + (float(fraction.group(0)) if fraction else 0.0)


def cause_of(value):
    return value if value in NAMES or value == SESSION else UNKNOWN


def recorded(record):
    """The stops of the end a session recorded with finish, in order: [{"at":
    text, "cause": ...}]. A record from before the causes has one, without."""
    if not isinstance(record, dict):
        return []
    found = record.get("stops")
    if isinstance(found, list):
        return [stop for stop in found if isinstance(stop, dict) and epoch(stop.get("at")) is not None]
    if record.get("end") == "needs-person" and epoch(record.get("at")) is not None:
        return [{"at": record["at"], "cause": None}]
    return []


def _asks(text, marks):
    """Whether the last message of a turn has the line for the person."""
    return bool(re.search(r"^[ \t>*_-]*(?:%s)" % "|".join(re.escape(mark) for mark in marks), text or "",
                          re.MULTILINE))


def of_session(record, turns, marks, since=0):
    """The stops of a session after `since` (0: it has no row yet), and
    whether it waits for the person now, its last turn being one of them:
    ([{"at": seconds, "cause": ...}], waiting). `record`: the end it recorded;
    `turns`: Adapter.turns, or None if the agent cannot tell."""
    found = [(epoch(stop["at"]), cause_of(stop.get("cause"))) for stop in recorded(record)]
    merged = epoch(record.get("at")) if record and record.get("end") == "merged" else None
    asked, waiting = None, False
    for start, end, text in turns or ():
        # finish writes whole seconds.
        own = [stop for stop in found if int(start) <= stop[0] and (end is None or stop[0] <= end)]
        for stop in own[:-1]:
            found.remove(stop)  # the same stop, recorded again in the same turn
        ask = end is not None and (merged is None or end < merged) and _asks(text, marks)
        waiting = bool(own) or ask
        if ask and not own and asked is None:
            asked = end
    # What it asks around a stop it recorded is the talk about that stop, and
    # one it never recorded counts once, however long the talk was.
    if asked is not None and not found and not since:
        found = [(asked, UNKNOWN)]
    return [{"at": round(at, 3), "cause": cause} for at, cause in found if at > since], waiting


def of_row(row):
    """The causes of the stops of a history row. One from before the stops
    were kept has one, unknown, if it ended needing a person."""
    found = row.get("stops")
    if isinstance(found, list):
        return [cause_of(stop.get("cause")) if isinstance(stop, dict) else UNKNOWN for stop in found]
    return [UNKNOWN] if row.get("end") == "needs-person" else []


def sessions(rows):
    """The history rows by session, in order: one that stopped, went on in its
    window and merged has two. A row without the id of its session is one."""
    found = {}
    for index, row in enumerate(rows):
        found.setdefault(row.get("session_id") or index, []).append(row)
    return list(found.values())


def _plural(count, what):
    return "%d %s%s" % (count, what, "" if count == 1 else "s")


class Tally:
    """The stops of the sessions of a period."""

    def __init__(self, rows):
        self.causes = {}
        self.sessions = self.stopped = self.avoidable = 0
        for own in sessions(rows):
            causes = [cause for row in own for cause in of_row(row)]
            self.sessions += 1
            self.stopped += bool(causes)
            self.avoidable += any(cause in AVOIDABLE for cause in causes)
            for cause in causes:
                self.causes[cause] = self.causes.get(cause, 0) + 1

    def share(self):
        return "%d of %s (%d%%)" % (self.avoidable, _plural(self.sessions, "session"),
                                    round(100.0 * self.avoidable / self.sessions))


def report(rows, before, days, out=print):
    """The stops by cause and the share the issue could have avoided, of the
    rows of a period, next to those of the period before."""
    now, was = Tally(rows), Tally(before)
    if not now.sessions:
        return
    total = sum(now.causes.values())
    if total:
        out("Stops for the person: %d, in %d of %s, by cause:" % (
            total, now.stopped, _plural(now.sessions, "session")))
    else:
        out("Stops for the person: none in %s." % _plural(now.sessions, "session"))
    for cause, count in sorted(now.causes.items(), key=lambda pair: (-pair[1], pair[0])):
        out("  %dx %s%s" % (count, cause, " (avoidable from the issue)" if cause in AVOIDABLE else ""))
    unknown = now.causes.get(UNKNOWN, 0), was.causes.get(UNKNOWN, 0)
    out("  Avoidable from the issue: %s, against %s in the %s before%s." % (
        now.share(), was.share() if was.sessions else "no session", _plural(days, "day"),
        "; unknown causes are not counted as avoidable: %d now, %d before" % unknown if any(unknown) else ""))


def last_rows(rows):
    """The last row of each session, where a figure of the whole session (its
    catching up) is complete."""
    return [own[-1] for own in sessions(rows)]
