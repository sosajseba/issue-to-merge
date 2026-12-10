"""Follow the agent sessions opened in a terminal application, without the
person having to look at each one.

  itm sessions watch <title>=<handle> ...   one line per change of state

For sessions opened by hand (by the person or by a main session) through the
same launcher the autopilot uses, the command launcher: <handle> is what its
open template answered (ITM_AUTOPILOT_COMMAND_OPEN, ITM_AUTOPILOT_COMMAND_HANDLE)
and <title> is a name of your own for the line it prints. Every --interval
seconds it asks each one whether its terminal is still there
(ITM_AUTOPILOT_COMMAND_ALIVE, when it is set, with ITM_AUTOPILOT_COMMAND_ALIVE_KEY
if the application says it inside its JSON answer), reads its screen
(ITM_AUTOPILOT_COMMAND_READ, required) and classifies it with the screen
patterns of the work folder's agent (ITM_AGENT, or --agent):

  asks for a permission   the agent waits for the person to approve something
  waits for the person    the session wrote, at the start of a line,
                          "FOR THE PERSON: <what to do>" (or the work folder's
                          own text, ITM_PERSON_MARK) and nothing answered it
                          after it: neither a prompt line with text nor a new
                          message of the session. Even with commands in the
                          background (the wait for a merge runs there)
  working                 a step is running: the spinner with its counter
  waiting on something of its own
                          no step running, but commands, monitors or
                          subagents of its own still running in the background
  idle                    none of the above, seen in two reads in a row:
                          between two steps a screen looks idle for a moment
  no terminal             the alive template says the terminal is not there,
                          or, without that template, the read failed
  read error              the read hung or failed

It prints "HH:MM:SS <title>: <state>" only when the state of a session
changes, and never what the screen says: the screen is external content, used
to classify and nothing else. It does not end by itself: leave it running in
the background (in Claude Code, with the Monitor tool) from the moment a
session is opened until it is done, also while it waits for the person.
--rounds N stops after N reads of all of them (for tests).
"""
import re
import time
from pathlib import Path

from .. import agents, config, helpers, launchers
from ..base import ItmError

INTERVAL = 15
TITLE = re.compile(r"^[A-Za-z0-9._-]+$")
NO_TERMINAL = "no terminal"
READ_ERROR = "read error"
STATES = agents.WATCH_STATES + (NO_TERMINAL, READ_ERROR)


def configure(parser):
    sub = parser.add_subparsers(dest="action", metavar="action")
    sub.required = True
    watch = sub.add_parser("watch", help="one line per change of state of the sessions; it does not end by itself")
    watch.add_argument("sessions", nargs="+", metavar="title=handle",
                       help="a name for the session and the handle of its terminal")
    watch.add_argument("--interval", type=int, default=INTERVAL,
                       help="seconds between reads (default %d)" % INTERVAL)
    watch.add_argument("--rounds", type=int, default=0,
                       help="stop after N reads of all of them (0, the default: never)")
    watch.add_argument("--agent", default=None,
                       help="the agent of the sessions, for its screen patterns (default: ITM_AGENT)")


def parse(pairs):
    """{title: handle}, in the order given. Fails closed: without "=", an
    empty title or handle, a title with other characters, or a repeated one."""
    sessions = {}
    for pair in pairs:
        title, equal, handle = pair.partition("=")
        title, handle = title.strip(), handle.strip()
        if not equal or not title or not handle:
            raise ItmError("Each session goes as <title>=<handle>: %r is not." % pair)
        if not TITLE.match(title):
            raise ItmError("The title %r can only have letters, digits, dot, hyphen and underscore." % title)
        if title in sessions:
            raise ItmError("The title %s is repeated." % title)
        if "\n" in handle or "\r" in handle or handle.startswith("-"):
            raise ItmError("The handle of %s is one line and does not start with '-'." % title)
        sessions[title] = handle
    return sessions


def reader(root, found, adapter, marks):
    """read(title, handle) -> the state of the terminal with that handle, through the
    launcher's templates."""
    key = launchers.alive_key(root)

    def read(title, handle):
        session = {"title": title, "folder": str(root), "templates": found, "target": handle, "alive_key": key}
        if "alive" in found:
            try:
                there = launchers.window_there(session, timeout=launchers.READ_TIMEOUT)
            except ItmError:
                return READ_ERROR
            if not there:
                return NO_TERMINAL
        try:
            completed = launchers.run_template(session, "read", timeout=launchers.READ_TIMEOUT)
        except ItmError:
            return READ_ERROR
        if completed.returncode != 0:
            return READ_ERROR if "alive" in found else NO_TERMINAL
        text = completed.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
        return adapter.watch(text, marks) or READ_ERROR
    return read


class Watcher:
    """Remembers the last state reported of each session and decides what is
    printed. Idle is reported only on the second read in a row."""

    def __init__(self, sessions):
        self.sessions = sessions
        self.reported = {}
        self.previous = {}

    def round(self, read):
        """Read all of them once; [(title, state)] of those that changed."""
        changes = []
        for title, handle in self.sessions.items():
            try:
                state = read(title, handle)
            except Exception:  # noqa: BLE001 - a broken read does not stop the watch
                state = READ_ERROR
            if state not in STATES:
                state = READ_ERROR
            confirmed = state != agents.WATCH_IDLE or self.previous.get(title) == agents.WATCH_IDLE
            self.previous[title] = state
            if confirmed and self.reported.get(title) != state:
                self.reported[title] = state
                changes.append((title, state))
        return changes


def watch(sessions, read, interval, rounds=0, write=None, sleep=time.sleep, clock=None):
    write = write or (lambda line: print(line, flush=True))
    clock = clock or (lambda: time.strftime("%H:%M:%S"))
    watcher = Watcher(sessions)
    done = 0
    while True:
        for title, state in watcher.round(read):
            write("%s %s: %s" % (clock(), title, state))
        done += 1
        if rounds and done >= rounds:
            return 0
        sleep(interval)


def _adapter(cfg, name):
    name = (name or helpers.agent_name(cfg)).strip().lower()
    cls = agents.ADAPTERS.get(name)
    if cls is None or not cls.watches:
        raise ItmError("There are no screen patterns for the agent %r (ITM_AGENT, or --agent): it can be %s."
                       % (name, ", ".join(sorted(n for n, c in agents.ADAPTERS.items() if c.watches))))
    return cls(cfg)


def execute(args):
    root = Path(config.require_root())
    sessions = parse(args.sessions)
    if args.interval < 1:
        raise ItmError("--interval is 1 second or more.")
    if args.rounds < 0:
        raise ItmError("--rounds cannot be negative.")
    cfg = config.load(root)
    adapter = _adapter(cfg, args.agent)
    marks = agents.person_marks(cfg)
    found = launchers.templates(root, required=())
    if "read" not in found:
        raise ItmError("%s is missing: the watch reads each screen with it, the read template of the command "
                       "launcher (docs/autopilot.md, launchers)." % launchers.template_variable("read"))
    return watch(sessions, reader(root, found, adapter, marks), args.interval, args.rounds)
