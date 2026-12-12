"""Follow the agent sessions opened in a terminal application, without the
person having to look at each one, and close the ones that finished.

  itm sessions watch <title>=<handle> ...   one line per change of state
  itm sessions finish <title> --pull-request <repo>#<n> --journal <path>
                                            how a watched session ends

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

  finished                the session recorded its end (itm sessions finish)
                          and is idle: see below

It prints "HH:MM:SS <title>: <state>" only when the state of a session
changes, and never what the screen says: the screen is external content, used
to classify and nothing else. Leave it running in the background (in Claude
Code, with the Monitor tool) from the moment a session is opened until it is
done, also while it waits for the person. --rounds N stops after N reads of
all of them (for tests).

A session that finished its request runs, as its last step:

  itm sessions finish <title> --pull-request <repo>#<n> --journal <path>

<title> is the one it is watched with (whoever launched it tells it). It
checks, failing closed, that the pull request is merged or closed on GitHub
and that the journal entry is committed and, with a journal remote, pushed,
and records the end in .itm/sessions/finished/<title>.json. It is not for an
autopilot session, which ends with itm autopilot finish.

When the watch sees that session idle in two reads with its end recorded, it
checks the pull request on GitHub again (the record says whose it is, it does
not prove it): if it is merged or closed, it closes the session's tab with the
close template (ITM_AUTOPILOT_COMMAND_CLOSE; without it, it says to close it
by hand), prints "<title>: finished", stops watching it and prints what is
left: "still watched: <title> (<state>), ..." or "none left: every session
finished", and then it ends. If the check fails, the session stays idle and
the line "<title>: finish not verified: <why>" says so once per reason. It
never gives the session another request: continuing is up to whoever
launched it.
"""
import datetime
import json
import os
import re
import time
from pathlib import Path

from .. import agents, config, github, helpers, launchers, published, session
from .. import gitutil as git
from .. import journal as jr
from ..base import ItmError, info, shared_file

INTERVAL = 15
TITLE = re.compile(r"^[A-Za-z0-9._-]+$")
NO_TERMINAL = "no terminal"
READ_ERROR = "read error"
FINISHED = "finished"
STATES = agents.WATCH_STATES + (NO_TERMINAL, READ_ERROR)
FINISHED_DIR = Path(".itm") / "sessions" / "finished"
PULL_RE = re.compile(r"^(?P<repo>[^#\s]+)#(?P<number>[0-9]+)$")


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
    finish = sub.add_parser("finish", help="the last step of a watched session: record that it finished")
    finish.add_argument("title", help="the title the session is watched with")
    finish.add_argument("--pull-request", required=True, metavar="<repo>#<n>",
                        help="the pull request of the request, merged or closed (account/repo#n for another account)")
    finish.add_argument("--journal", required=True, metavar="<path>",
                        help="the journal entry of the request, committed with itm journal commit")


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
    printed. Idle is reported only on the second read in a row. With a
    `finish(title, handle)`, a session confirmed idle is asked whether it
    finished: None (no end recorded), (True, note) when it finished and its
    tab was dealt with, (False, why) when its end could not be verified."""

    def __init__(self, sessions, finish=None):
        self.sessions = dict(sessions)
        self.finish = finish
        self.reported = {}
        self.previous = {}
        self.unverified = {}

    def round(self, read):
        """Read all of them once; [(title, line)] to print: the states that
        changed and what the end of a session says."""
        changes = []
        for title, handle in list(self.sessions.items()):
            try:
                state = read(title, handle)
            except Exception:  # noqa: BLE001 - a broken read does not stop the watch
                state = READ_ERROR
            if state not in STATES:
                state = READ_ERROR
            idle = state == agents.WATCH_IDLE
            confirmed = not idle or self.previous.get(title) == agents.WATCH_IDLE
            self.previous[title] = state
            ended = self._ended(title, handle) if idle and confirmed else None
            if ended is not None and ended[0]:
                del self.sessions[title]
                self.reported[title] = FINISHED
                changes.append((title, FINISHED))
                if ended[1]:
                    changes.append((title, ended[1]))
                continue
            if confirmed and self.reported.get(title) != state:
                self.reported[title] = state
                changes.append((title, state))
            if ended is not None and self.unverified.get(title) != ended[1]:
                self.unverified[title] = ended[1]
                changes.append((title, "finish not verified: %s" % ended[1]))
        return changes

    def _ended(self, title, handle):
        if self.finish is None:
            return None
        try:
            return self.finish(title, handle)
        except Exception as error:  # noqa: BLE001 - a broken check does not stop the watch
            return False, str(error) if isinstance(error, ItmError) else "the check failed"

    def left(self):
        """The line on what is still watched, or that none is left."""
        if not self.sessions:
            return "none left: every session finished"
        return "still watched: " + ", ".join("%s (%s)" % (title, self.reported.get(title) or "not read yet")
                                            for title in self.sessions)


def watch(sessions, read, interval, rounds=0, write=None, sleep=time.sleep, clock=None, finish=None):
    """Prints each change; when a session finishes, what is left. Ends when
    every session finished, or after `rounds` reads."""
    write = write or (lambda line: print(line, flush=True))
    clock = clock or (lambda: time.strftime("%H:%M:%S"))
    watcher = Watcher(sessions, finish)
    done = 0
    while True:
        changes = watcher.round(read)
        for title, state in changes:
            write("%s %s: %s" % (clock(), title, state))
        if any(state == FINISHED for _, state in changes):
            write("%s %s" % (clock(), watcher.left()))
            if not watcher.sessions:
                return 0
        done += 1
        if rounds and done >= rounds:
            return 0
        sleep(interval)


# --- the end of a session ---------------------------------------------------

def record_path(root, title):
    return Path(root) / FINISHED_DIR / ("%s.json" % title)


def parse_pull(text, owner):
    """(account, repo, number) of <repo>#<n> or <account>/<repo>#<n>."""
    found = PULL_RE.match((text or "").strip())
    if not found or int(found.group("number")) < 1:
        raise ItmError("The pull request goes as <repo>#<n> (or <account>/<repo>#<n>): %r is not." % text)
    account, repo = published.owner_and_repo(found.group("repo"), owner)
    return account, repo, int(found.group("number"))


def pull_state(gh, owner, repo, number):
    """"merged" or "closed", or ItmError if the pull request is open or cannot
    be read."""
    pull = gh.get("repos/%s/%s/pulls/%d" % (owner, repo, number))
    if not isinstance(pull, dict):
        raise ItmError("GitHub did not answer the pull request %s/%s#%d." % (owner, repo, number))
    if pull.get("merged"):
        return "merged"
    if pull.get("state") == "closed":
        return "closed"
    raise ItmError("the pull request %s/%s#%d is still open" % (owner, repo, number))


def journal_entry(root, path):
    """The entry relative to the journal, if it is committed and, with a
    remote, pushed. ItmError, with what is missing, otherwise."""
    from .journal import LITERAL, resolve_paths
    journal = jr.folder(root)
    jr.require_repo(journal)
    rel = resolve_paths(journal, [path])[0]
    if not (journal / rel).is_file():
        raise ItmError("%s is not a file of the journal." % rel)
    if not jr.has_commits(journal) or not git.out([LITERAL, "-C", journal, "ls-tree", "--name-only", "HEAD", "--", rel]):
        raise ItmError("%s is not committed in the journal: itm journal commit %s." % (rel, rel))
    changed = git.run([LITERAL, "-C", journal, "status", "--porcelain", "--", rel])
    if changed.returncode != 0 or changed.stdout.strip():
        raise ItmError("%s has changes not committed: itm journal commit %s." % (rel, rel))
    if jr.has_remote(journal):
        if not git.ok(["-C", journal, "rev-parse", "--verify", "--quiet", jr.REMOTE_REF]):
            raise ItmError("The journal was never pushed: itm journal push --list.")
        behind = git.run([LITERAL, "-C", journal, "log", "--format=%h", "%s..HEAD" % jr.REMOTE_REF, "--", rel])
        if behind.returncode != 0 or behind.stdout.strip():
            raise ItmError("%s has commits not pushed: itm journal push --list." % rel)
    return rel


def finish(root, cfg, gh, title, pull, journal, now=None):
    """Check the end of a session and record it. Returns the record."""
    if session.current():
        raise ItmError("This is an autopilot session (%s): it ends with itm autopilot finish." % session.current())
    if not TITLE.match(title or ""):
        raise ItmError("The title %r can only have letters, digits, dot, hyphen and underscore." % title)
    owner, repo, number = parse_pull(pull, config.require_github_owner(cfg))
    rel = journal_entry(root, journal)
    try:
        state = pull_state(gh, owner, repo, number)
    except ItmError as error:
        raise ItmError("It is not finished: %s." % str(error).rstrip("."))
    stamp = now or datetime.datetime.now(datetime.timezone.utc)
    record = {"title": title, "owner": owner, "repo": repo, "pull_request": number, "state": state,
              "journal": rel, "at": stamp.strftime("%Y-%m-%dT%H:%M:%SZ")}
    path = record_path(root, title)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    shared_file(os.replace, str(temporary), str(path))
    return record


def read_record(root, title):
    """The end a session recorded, or None. ItmError if it is not valid."""
    path = record_path(root, title)
    if not path.exists():
        return None
    try:
        record = json.loads(shared_file(path.read_text, "utf-8"))
    except (OSError, ValueError):
        raise ItmError("its recorded end could not be read")
    number = record.get("pull_request") if isinstance(record, dict) else None
    if (not isinstance(record, dict) or record.get("title") != title or not isinstance(number, int)
            or isinstance(number, bool) or number < 1
            or not all(isinstance(record.get(k), str) and published.REPO_RE.match(record[k])
                       for k in ("owner", "repo"))):
        raise ItmError("its recorded end is not valid")
    return record


def close_tab(root, found, key, title, handle):
    """Close the tab of a finished session with the close template: None when
    it is closed (or was not there), or what the person has to do."""
    if "close" not in found:
        return "%s is not set: close its tab by hand" % launchers.template_variable("close")
    tab = {"title": title, "folder": str(root), "templates": found, "target": handle, "alive_key": key}
    try:
        if "alive" in found and not launchers.window_there(tab, timeout=launchers.READ_TIMEOUT):
            return None
        closed = launchers.run_template(tab, "close")
    except ItmError as error:
        return "its tab was not closed (%s): close it by hand" % str(error).rstrip(".")
    if closed.returncode != 0:
        return "its tab was not closed (%s exited with %d): close it by hand" % (
            launchers.template_variable("close"), closed.returncode)
    return None


def finisher(root, found, client):
    """finish(title, handle) for the Watcher: the recorded end, checked again
    on GitHub, and the tab closed. `client()` gives the GitHub client."""
    key = launchers.alive_key(root)
    clients = []

    def check(title, handle):
        record = read_record(root, title)
        if record is None:
            return None
        if not clients:
            clients.append(client())
        state = pull_state(clients[0], record["owner"], record["repo"], record["pull_request"])
        note = close_tab(root, found, key, title, handle)
        try:
            record_path(root, title).unlink()
        except OSError:
            pass
        said = "pull request %s/%s#%d %s" % (record["owner"], record["repo"], record["pull_request"], state)
        return True, said + ("; " + note if note else "; tab closed")
    return check


def _adapter(cfg, name):
    name = (name or helpers.agent_name(cfg)).strip().lower()
    cls = agents.ADAPTERS.get(name)
    if cls is None or not cls.watches:
        raise ItmError("There are no screen patterns for the agent %r (ITM_AGENT, or --agent): it can be %s."
                       % (name, ", ".join(sorted(n for n, c in agents.ADAPTERS.items() if c.watches))))
    return cls(cfg)


def execute(args):
    root = Path(config.require_root())
    if args.action == "finish":
        cfg = config.load(root)
        record = finish(root, cfg, github.client(cfg), args.title, args.pull_request, args.journal)
        info("Recorded: %s finished (pull request %s/%s#%d %s, journal %s). The watch checks it, closes its tab "
             "and tells whoever launched it: nothing else to do." % (
                 record["title"], record["owner"], record["repo"], record["pull_request"], record["state"],
                 record["journal"]))
        return 0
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
    return watch(sessions, reader(root, found, adapter, marks), args.interval, args.rounds,
                 finish=finisher(root, found, lambda: github.client(cfg)))
