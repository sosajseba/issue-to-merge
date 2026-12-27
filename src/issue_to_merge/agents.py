"""What the autopilot needs from a coding agent, and the first adapter:
Claude Code (Codex is in codex.py, Grok Build in grok.py).

An adapter gives the autopilot five things:

  - the command of a session: a new one, and the same conversation resumed;
  - the permission gate: what the session may do without asking, decided by
    a control of the agent itself and never by the session's text;
  - the model and the effort of each type of request, from the levels of the
    base rules (small, medium, large), or from catalog/models.tsv of the work
    folder when it has one;
  - the cost of a finished session;
  - an optional usage budget, read just before launching.

It fails closed: an adapter whose permission gate cannot deny each control
in REQUIRED_DENIALS (gh, curl and wget; editing the work folder outside
repos/; the connectors) is not launched.

Claude Code: `--session-id` / `--resume`, `--model`, `--effort`,
`--permission-mode auto`, without the question tool (nobody answers it), and
`--settings` with a PermissionRequest hook, `itm autopilot permission`. The
hook allows what a manual session would ask the person, and denies what a
session must never do on its own, plus the commands the work folder lists in
catalog/autopilot-deny.tsv (EXTRA_DENIALS).
"""
import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import stops
from .base import ItmError, warn

SESSION_VARIABLE = "ITM_AUTOPILOT_SESSION"
# The line a session writes, at the start of a line, when it stops for the
# person (rules/AGENTS.md); a work folder in another language adds its own
# with ITM_PERSON_MARK.
PERSON_MARK = "FOR THE PERSON:"
SESSION_RE = re.compile(r"^(?P<repo>[A-Za-z0-9._-]+)@(?P<number>[1-9][0-9]*)$")
STATE_DIR = Path(".itm") / "autopilot"

# What every permission gate must be able to deny, or the agent is not launched.
REQUIRED_DENIALS = (
    "gh-curl-wget",   # GitHub goes through itm, localhost through itm local
    "work-folder",    # editing the work folder outside repos/: a session never changes what judges it
    "connectors",     # MCP servers are the person's, not the issue's
)

# The levels and efforts of the base rules (rules/flows/models.md), by the
# type of request a session gets. A type the table does not know is "unknown".
REQUEST_LEVELS = {
    "question": ("medium", "low"),
    "operation": ("medium", "medium"),
    "revert": ("medium", "medium"),
    "review": ("medium", "medium"),
    "bug": ("large", "medium"),
    "bounded-requirement": ("medium", "medium"),
    "requirement": ("large", "medium"),
    "document": ("medium", "medium"),
    "analysis": ("large", "medium"),
    "sweep": ("large", "medium"),
    "work-folder": ("large", "medium"),
    "unknown": ("large", "medium"),
}
LEVELS = ("small", "medium", "large")
# The efforts an agent may be given, from the least to the most.
EFFORTS = ("low", "medium", "high", "xhigh", "max")

# The optional catalog of a work folder that changes the table above
# (rules/flows/models.md): which model each level is, and which level and
# effort each type of request gets.
MODELS_CATALOG = "catalog/models.tsv"
_REQUEST_TYPE_RE = re.compile(r"^[a-z][a-z0-9-]{0,49}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,99}$")


class ModelCatalog:
    """What catalog/models.tsv says: `levels` {level: model} and `requests`
    {type: (level, effort, raise_to or None)}, the latter in the order of
    the file."""

    def __init__(self, levels=None, requests=None):
        self.levels = dict(levels or {})
        self.requests = dict(requests or {})


def _models_row(cols, where):
    """One row of catalog/models.tsv: ("level", level, model) or
    ("request", type, (level, effort, raise_to))."""
    kind = cols[0]
    if kind == "level":
        if len(cols) != 3:
            raise ItmError("%s: a level row has three columns separated by TAB: level, <level> and <model>" % where)
        _, level, model = cols
        if level not in LEVELS:
            raise ItmError("%s: %r is not a level (%s)" % (where, level, ", ".join(LEVELS)))
        if not _MODEL_RE.match(model):
            raise ItmError("%s: %r is not a model name" % (where, model))
        return kind, level, model
    if kind == "request":
        if len(cols) not in (4, 5):
            raise ItmError("%s: a request row has four or five columns separated by TAB: request, <type>, <level>, "
                           "<effort> and, optionally, the effort to raise to" % where)
        name, level, effort = cols[1:4]
        raise_to = cols[4] if len(cols) == 5 else None
        if not _REQUEST_TYPE_RE.match(name):
            raise ItmError("%s: %r is not a request type (lowercase letters, digits and -)" % (where, name))
        if level not in LEVELS:
            raise ItmError("%s: %r is not a level (%s)" % (where, level, ", ".join(LEVELS)))
        for value in (effort, raise_to):
            if value is not None and value not in EFFORTS:
                raise ItmError("%s: %r is not an effort (%s)" % (where, value, ", ".join(EFFORTS)))
        if raise_to is not None and EFFORTS.index(raise_to) < EFFORTS.index(effort):
            raise ItmError("%s: the effort to raise to (%s) is below the effort (%s)" % (where, raise_to, effort))
        return kind, name, (level, effort, raise_to)
    raise ItmError("%s: the first column is `level` or `request`, not %r" % (where, kind))


def load_models(root):
    """The catalog/models.tsv of the work folder at root, or None without the
    file. Columns separated by TAB, with comments (#) and blank lines:

        level    <small|medium|large>  <model>
        request  <type>  <level>  <effort>  [<effort to raise to>]

    Fails closed (ItmError, naming the line): a row it cannot read, or a
    level or a type twice."""
    path = Path(root) / MODELS_CATALOG
    if not os.path.lexists(str(path)):
        return None
    if not path.is_file():
        raise ItmError("%s is not a regular file" % MODELS_CATALOG)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise ItmError("%s cannot be read: %s" % (MODELS_CATALOG, error))
    catalog = ModelCatalog()
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        where = "%s, line %d" % (MODELS_CATALOG, number)
        cols = [c.strip() for c in line.split("\t")]
        if not all(cols):
            raise ItmError("%s: an empty column (the columns are separated by one TAB)" % where)
        kind, name, value = _models_row(cols, where)
        table = catalog.levels if kind == "level" else catalog.requests
        if name in table:
            raise ItmError("%s: the %s %s is already in the catalog" % (where, kind, name))
        table[name] = value
    return catalog


def current_session(environ=None):
    """(repo, number) of the autopilot session this process runs in, from
    ITM_AUTOPILOT_SESSION=<repo>@<n>; None outside a session. A value that is
    set but malformed is an error: it cannot be told whose session it is."""
    value = (os.environ if environ is None else environ).get(SESSION_VARIABLE)
    if not value:
        return None
    found = SESSION_RE.match(value)
    if not found:
        raise ItmError("%s is not <repo>@<number>: %r." % (SESSION_VARIABLE, value))
    return found.group("repo"), int(found.group("number"))


class Adapter:
    """The interface. A subclass sets `name`, `denials` (the subset of
    REQUIRED_DENIALS its gate enforces) and `models` (level -> model), and
    implements the methods."""

    name = ""
    denials = ()
    models = {}
    # The helper agents and skills `itm init` installs for this agent
    # (helpers.py): pairs of (a folder in the package's agent_files/, where it
    # goes in the work folder). None: the agent has no support for them.
    helpers = None

    def __init__(self, cfg=None):
        self.cfg = cfg

    def setting(self, key, default=""):
        return self.cfg.get(key, default) if self.cfg is not None else default

    def use_catalog(self, catalog):
        """Take the levels and request types of catalog/models.tsv (a
        ModelCatalog, or None for the table of the base rules). A model of
        the agent's own settings (ITM_AUTOPILOT_<AGENT>_<LEVEL>) still wins
        over the catalog's."""
        self.catalog = catalog
        if catalog is not None:
            self.models = dict(self.models)
            for level, model in catalog.levels.items():
                if level not in self.own_models:
                    self.models[level] = model

    catalog = None
    own_models = ()  # the levels whose model the agent's own settings set

    def request(self, request_type):
        """(level, effort, effort to raise to or None) of a type of request:
        from the catalog, else from the base rules; a type neither knows is
        "unknown"."""
        requests = self.catalog.requests if self.catalog is not None else {}
        found = requests.get(request_type)
        if found is None and request_type in REQUEST_LEVELS:
            found = REQUEST_LEVELS[request_type] + (None,)
        if found is None:
            found = requests.get("unknown") or REQUEST_LEVELS["unknown"] + (None,)
        return found

    def model_for(self, request_type):
        """(model, effort) of a type of request."""
        level, effort, _ = self.request(request_type)
        return self.models[level], effort

    def command(self, root, session_id, prompt, model, effort, resume=False):
        """The argument list that starts the session (resume: the same
        conversation goes on)."""
        raise NotImplementedError

    def prepare(self, root):
        """Write what the permission gate needs before a launch."""
        raise NotImplementedError

    def not_launchable(self, root, launcher=None):
        """Why no session of this agent can be launched from this work folder
        with this launcher (None: not chosen yet), or None. The pass asks it
        before taking any issue: a launch that would fail never takes one."""
        return None

    def classify_command(self, model, system, schema):
        """The argument list that asks the model, once and without tools,
        connectors, settings or the rules of any folder, for an answer with
        that JSON schema (classify.py): the system prompt is `system`, and
        the data goes by the standard input. An agent that cannot isolate it
        so does not classify, and itm merge gives everything to the person."""
        raise NotImplementedError

    def classify_answer(self, output):
        """(the answer as a dict, the id of the model that gave it) from the
        output of classify_command; (None, None) if it cannot be read."""
        return None, None

    def resolve_command(self, model):
        """The argument list that says, without asking any model, which model
        id answers now when classify_command asks for `model` (an alias such
        as sonnet moves to each new model). An agent that cannot say it never
        reuses a kept decision of the classifier."""
        raise NotImplementedError

    def resolve_answer(self, output):
        """The model id from the output of resolve_command, as classify_answer
        gives it; None if it cannot be read."""
        return None

    def cost(self, session_id):
        """What a finished session consumed: a dict, or None if it cannot be read."""
        raise NotImplementedError

    def catch_up(self, session_id):
        """What catching up with the default branch cost a finished session
        (see catch_up_of), or None if the agent cannot tell."""
        return None

    def agent_id(self, session_id):
        """The id the agent gave the session of session_id, once found, if
        it is not session_id itself: the pass keeps it in the record. None
        for an agent that takes the session's id up front."""
        return None

    def bind(self, session_id, agent_id):
        """The id the agent gave the session, kept in its record: the
        adapter follows that one from then on (see agent_id)."""
        return None

    def resume_blocked(self, session_id):
        """Why the session cannot be resumed now but may be later (the pass
        does not spend its one resume), or None."""
        return None

    def budget(self, state_dir=None):
        """None if there is no budget, or (allowed, reason). Without the figure
        nothing launches. state_dir: where a call may leave its files."""
        return None

    def activity(self, session_id):
        """(turn ended, time of the last activity) of a running session, or
        None if the agent cannot say: then only the hours cap ends it."""
        return None

    def turns(self, session_id):
        """The turns of a session, in order, to tell when it waited for the
        person: (start, end or None if it did not end, its last message), in
        seconds since the epoch. None if the agent cannot tell."""
        return None

    def environment(self):
        """Variables the session needs besides the marker (never a credential)."""
        return {}

    def screen(self, text):
        """What the screen of a running session says it waits for: one of
        SCREEN_STATES, or None if the agent cannot tell from its screen."""
        return None

    # Whether watch() knows the agent's screen: `itm sessions watch` refuses
    # an agent without it instead of reporting every session as idle.
    watches = False

    def watch(self, text, marks=(PERSON_MARK,)):
        """The state of a session from its screen, for `itm sessions watch`:
        one of WATCH_STATES, or None if the agent cannot tell. `marks` are the
        texts a session writes at the start of a line when it stops for the
        person (PERSON_MARK and the work folder's own, ITM_PERSON_MARK)."""
        return None

    # The permission settings of a manual session: the agent's own settings
    # file in the work folder, written by `itm init` and checked by
    # `itm doctor`. An agent without them returns None from
    # manual_settings_path: its manual sessions are unprotected, and both
    # commands say so instead of skipping it.

    # The itm command that opens a manual session of the agent with its
    # protection (Codex: `itm codex`), for an agent without a settings file.
    manual_launcher = None

    def manual_settings_path(self, root):
        """The settings file of a manual session in the work folder, or None
        if the agent has no such settings."""
        return None

    def write_manual_settings(self, root):
        """Create the settings, or add to the existing ones only what is
        missing. Returns (path, "created" | "updated" | "kept", added)."""
        raise NotImplementedError

    def manual_settings_problems(self, root):
        """What is missing or changed in the settings: a list of texts."""
        raise NotImplementedError

    def manual_notes(self):
        """What a manual session of this agent gets from the work folder and
        what it does not, beyond its permission settings: lines `itm init`
        and `itm doctor` say."""
        return []


def weekly_cap(adapter):
    """ITM_AUTOPILOT_WEEKLY_CAP as a fraction (80 -> 0.8), or None when it is
    off. A value that is not a percentage stops the autopilot."""
    text = adapter.setting("ITM_AUTOPILOT_WEEKLY_CAP").strip().rstrip("%")
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        value = -1.0
    if not 0 < value <= 100:
        raise ItmError("ITM_AUTOPILOT_WEEKLY_CAP is not a percentage between 1 and 100: %s." % text)
    return value / 100.0


def require_gate(adapter):
    """Fails closed: an adapter whose gate cannot deny every control of
    REQUIRED_DENIALS is not launched."""
    missing = [denial for denial in REQUIRED_DENIALS if denial not in (adapter.denials or ())]
    if missing:
        raise ItmError("The agent %s cannot deny %s: the autopilot does not launch it."
                       % (adapter.name or "?", ", ".join(missing)))
    return adapter


# --- Claude Code ---------------------------------------------------------------

EDITORS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# A program name starts after a separator, a quote or a path (bash -c "curl x",
# /usr/bin/gh, "gh", \curl) and ends at a space, a quote or a separator. It
# denies more than it has to (a file called gh in a list): it fails closed.
_START = r"(^|[\s;&|()`$'\"/\\])"
_END = r"(\.exe)?(?=$|[\s;&|()`'\"])"
# gh, curl and wget reach GitHub without the controls of itm (an issue without
# manual, a label): a manual session asks, an autopilot session is denied.
UNCONTROLLED = re.compile(_START + r"(gh|curl|wget)" + _END, re.I)
# terraform plan and apply change the infrastructure: the person does it. Any
# command with terraform and a later word plan or apply.
INFRASTRUCTURE = re.compile(_START + r"terraform" + _END + r".*?(^|[\s'\"])(plan|apply)(?=$|[\s;&|()`'\"])",
                            re.I | re.S)

# Extra denials of the work folder: commands its autopilot sessions never run
# (a cloud command that runs a script on a remote machine, for example). Two
# columns separated by TAB, a regular expression and the reason, with comments
# (#) and blank lines. The expression is searched in the command of a Bash
# request, case ignored. It only adds: the rules of the package are checked
# first and still deny with the file present.
EXTRA_DENIALS = "catalog/autopilot-deny.tsv"


def _extra_text(root):
    """The text of the extra denials, or None if the file is not there. Fails
    closed (ItmError): only "it is not there" means there is no file."""
    source = Path(root) / EXTRA_DENIALS
    try:
        try:
            os.lstat(str(source))
        except FileNotFoundError:
            folder = str(source.parent)
            if os.path.lexists(folder) and not os.path.isdir(folder):
                raise
            return None
        return source.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise ItmError("%s cannot be read: %s" % (EXTRA_DENIALS, error))


def load_extra_denials(root):
    """[(regex, reason)] from catalog/autopilot-deny.tsv of the work folder.
    Without the file, none. Fails closed (ItmError, naming the line): a row
    without its two columns, an expression that does not compile, or one that
    matches an empty command (it would deny every command: a mistake, not a
    rule)."""
    text = _extra_text(root)
    if text is None:
        return []
    found = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        where = "%s:%d" % (EXTRA_DENIALS, number)
        cols = [c.strip() for c in line.split("\t")]
        if len(cols) != 2 or not all(cols):
            raise ItmError("%s: two columns separated by TAB are required: command pattern (a regular "
                           "expression) and reason" % where)
        try:
            pattern = re.compile(cols[0], re.I)
        except (re.error, RecursionError, OverflowError) as error:
            raise ItmError("%s: %r is not a regular expression: %s" % (where, cols[0], error))
        if pattern.search(""):
            raise ItmError("%s: %r matches an empty command: it would deny every command" % (where, cols[0]))
        found.append((pattern, cols[1]))
    return found


def check_extra_denials(root):
    """None, or why the extra denials of the work folder cannot be read: the
    pass does not launch and itm doctor shows it."""
    try:
        load_extra_denials(root)
    except ItmError as error:
        return str(error)
    return None


def _deny(message):
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                   "decision": {"behavior": "deny", "message": message}}}


def _inside(path, folder):
    path, folder = os.path.normcase(str(path)), os.path.normcase(str(folder))
    return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)


def _connectors(tool, data, request, root):
    if tool.startswith("mcp__"):
        return ("An autopilot session does not use connectors (%s): it works with its local copy; "
                "if the issue needs one, finish with --needs-person." % tool)
    return None


def _command(tool, data):
    """The command of a Bash request; "" for another tool or one that is not
    a text (the rule "unreadable" denies that one)."""
    command = data.get("command") if tool == "Bash" else ""
    return command if isinstance(command, str) else ""


def _unreadable(tool, data, request, root):
    if tool == "Bash" and not isinstance(data.get("command"), str):
        return "An autopilot session runs only a command it can read."
    if tool in EDITORS and not isinstance(data.get("file_path") or data.get("notebook_path") or "", str):
        return "An autopilot session edits only a file it can name."
    return None


def _uncontrolled(tool, data, request, root):
    if UNCONTROLLED.search(_command(tool, data) or ""):
        return ("An autopilot session does not use gh, curl or wget: GitHub goes through itm "
                "(itm issue, itm comment, itm api), and localhost through itm local.")
    return None


def _infrastructure(tool, data, request, root):
    if INFRASTRUCTURE.search(_command(tool, data) or ""):
        return ("An autopilot session does not run terraform plan or apply: the person changes the "
                "infrastructure; if the issue needs it, finish with --needs-person.")
    return None


def _work_folder(tool, data, request, root):
    """An edit tool writes only inside repos/ of the work folder, or in the
    temporary folder of the system: never the work folder's rules,
    configuration and state, nor files of the person's account (the agent's
    own settings and hooks in the home folder). A Bash command that writes
    (a redirection, sed -i) is not read here: the gate of an edit tool is what
    this rule covers."""
    target = (data.get("file_path") or data.get("notebook_path") or "") if tool in EDITORS else ""
    if not target or not isinstance(target, str):
        return None
    base = Path(root).resolve()
    cwd = request.get("cwd") if isinstance(request.get("cwd"), str) else ""
    try:
        destination = Path(cwd or str(base), target).resolve()
    except (OSError, ValueError, RuntimeError):
        return "An autopilot session edits only a file whose path can be resolved."
    if _inside(destination, base / "repos"):
        return None
    if not _inside(destination, base) and _inside(destination, Path(tempfile.gettempdir()).resolve()):
        return None
    where = destination.relative_to(base) if _inside(destination, base) else destination
    return ("An autopilot session edits only inside repos/ of the work folder or the temporary folder (%s): "
            "if the fix needs more, finish with --needs-person." % where)


def _extra(tool, data, request, root):
    """The extra denials of the work folder (EXTRA_DENIALS). A file that
    cannot be read raises: decide_permission() denies every request."""
    command = _command(tool, data)
    for pattern, reason in load_extra_denials(root):
        if command and pattern.search(command):
            return ("An autopilot session does not run this command (%s: %s); if the issue needs it, "
                    "finish with --needs-person." % (EXTRA_DENIALS, reason))
    return None


# The rules of the hook, in order: (name, check). A check returns the reason
# to deny, or None. The names cover REQUIRED_DENIALS: require_gate() checks
# the adapter against them. The extra denials of the work folder go last:
# they add to the others and never replace them.
PERMISSION_RULES = [
    ("unreadable", _unreadable),
    ("connectors", _connectors),
    ("gh-curl-wget", _uncontrolled),
    ("infrastructure", _infrastructure),
    ("work-folder", _work_folder),
    ("extra", _extra),
]


def decide_permission(request, root, session):
    """What the hook answers to a permission request of Claude Code. Outside
    an autopilot session it decides nothing ({}), and the question goes to
    the person as always. Inside, it allows what a manual session would ask,
    except what a rule of PERMISSION_RULES denies: the connectors (mcp__),
    gh/curl/wget, terraform plan/apply, and editing the work folder outside
    repos/, plus the extra denials of the work folder (EXTRA_DENIALS). If
    that file cannot be read, it denies every request."""
    if not session or not isinstance(request, dict):
        return {}
    tool = request.get("tool_name") if isinstance(request.get("tool_name"), str) else ""
    data = request.get("tool_input")
    data = data if isinstance(data, dict) else {}
    for _, check in PERMISSION_RULES:
        try:
            reason = check(tool, data, request, root)
        except ItmError as error:
            return _deny("The permission hook of the autopilot denies everything: %s." % error)
        if reason:
            return _deny(reason)
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}


def _portable(path):
    """A path with forward slashes: Windows takes them, and a shell like Git
    Bash does not eat them as escapes."""
    return str(path).replace("\\", "/") if sys.platform.startswith("win") else str(path)


def _shell_line(arguments):
    """A hook's command is run by a shell."""
    if sys.platform.startswith("win"):
        return subprocess.list2cmdline(arguments)
    return " ".join(shlex.quote(argument) for argument in arguments)


def _latest_cost(text):
    """The last totalCostUSD a transcript recorded, or None."""
    cost = None
    for line in text.splitlines():
        if "totalCostUSD" not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        value = entry.get("totalCostUSD") if isinstance(entry, dict) else None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            cost = float(value)
    return cost


def weekly_usage(text):
    """(utilization 0..1, resets at) of the last rate_limit_event with the
    seven-day window of a stream-json output, or None."""
    last = None
    for line in (text or "").splitlines():
        if '"rate_limit_event"' not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        details = event.get("rate_limit_info") if isinstance(event, dict) else None
        if not isinstance(details, dict):
            continue
        week = (details.get("unifiedWindows") or {}).get("seven_day")
        if not week and details.get("rateLimitType") == "seven_day":
            week = details
        if isinstance(week, dict) and isinstance(week.get("utilization"), (int, float)):
            last = (float(week["utilization"]), week.get("resetsAt"))
    return last


# A command line that runs `itm sync-main` or `itm merge`: at the start of one
# of its commands (also chained after a cd, by its path or with the long name
# of the command), never as the argument of another (echo itm merge).
_ITM_RUN = r"(?:^|[;&|(\n])\s*(?:\S*/)?(?:itm|issue-to-merge)\s+%s(?=\s|$|[;&|)])"
SYNC_MAIN_RE = re.compile(_ITM_RUN % "sync-main")
MERGE_RE = re.compile(_ITM_RUN % "merge")


def _message_text(content):
    """The text of a transcript message: a string, or its text blocks."""
    if isinstance(content, str):
        return content
    return "\n".join(block["text"] for block in content if isinstance(block, dict) and block.get("type") == "text"
                     and isinstance(block.get("text"), str)) if isinstance(content, list) else ""


def _bash_commands(entry):
    """(id, command) of each Bash call of a transcript line."""
    message = entry.get("message") if entry.get("type") == "assistant" else None
    content = message.get("content") if isinstance(message, dict) else None
    for block in content if isinstance(content, list) else ():
        if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "Bash":
            data = block.get("input") if isinstance(block.get("input"), dict) else {}
            if isinstance(data.get("command"), str):
                yield block.get("id"), data["command"]


def catch_up_of(main_lines, responses):
    """What catching up with the default branch cost, from the lines of the
    session's own transcript and its model responses (those of its subagents
    too): how many times it ran `itm sync-main`, and the minutes and tokens
    spent after its pull request was ready (its first `itm merge`), with the
    minutes and tokens of the whole session to give their share. Without a
    merge attempt, the minutes and tokens after it are None."""
    from .commands.usage import _local
    stamps, seen, sync_main, ready = [], set(), 0, None
    for raw in main_lines:
        try:
            entry = json.loads(raw)
        except ValueError:
            continue  # a line half written
        if not isinstance(entry, dict):
            continue
        when = _local(entry.get("timestamp")) if isinstance(entry.get("timestamp"), str) else None
        if when is not None:
            stamps.append(when)
        for key, command in _bash_commands(entry):
            if key in seen:
                continue  # the same call, copied when the session is resumed
            seen.add(key)
            if SYNC_MAIN_RE.search(command):
                sync_main += 1
            if ready is None and when is not None and MERGE_RE.search(command):
                ready = when
    total_tokens, after_tokens = 0, 0
    for response in responses:
        tokens = sum(response.tokens)
        total_tokens += tokens
        when = _local(response.stamp) if response.stamp else None
        if ready is not None and when is not None and when >= ready:
            after_tokens += tokens
    span = (max(stamps) - min(stamps)).total_seconds() / 60.0 if stamps else 0.0
    after = (max(stamps) - ready).total_seconds() / 60.0 if ready is not None else None
    return {"sync_main": sync_main,
            "minutes": round(after, 1) if after is not None else None,
            "tokens": after_tokens if ready is not None else None,
            "session_minutes": round(span, 1), "session_tokens": total_tokens}


UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
DENY_RULES = ("Bash(gh:*)", "Bash(curl:*)", "Bash(wget:*)", "Bash(terraform plan:*)", "Bash(terraform apply:*)")


def _program(*words):
    """A command with and without arguments: Bash(curl) and Bash(curl *)."""
    command = " ".join(words)
    return ("Bash(%s)" % command, "Bash(%s *)" % command)


# The permission settings of a manual session (.claude/settings.json of the
# work folder). Claude Code applies deny before ask and ask before allow, and
# splits a compound command (&&, ;, |) and checks each part.
MANUAL_DENY = (
    # Secrets in files: configuration is read with itm show-config.
    # .env.* takes the templates too (.env.example): itm show-config reads them.
    "Read(**/.env)", "Read(**/.env.*)", "Edit(**/.env)",
    "Read(**/*.pem)", "Read(**/*.key)", "Read(**/*.p12)", "Read(**/*.pfx)",
    "Read(**/*credentials.json)", "Read(**/secrets/**)", "Read(**/secret-data/**)", "Read(**/*.secret)",
    # Keys and credential files of the account: nobody reads them.
    "Read(~/.ssh/**)", "Edit(~/.ssh/**)", "Read(~/.git-credentials)", "Read(~/.aws/**)",
    "Read(~/.config/gh/hosts.yml)", "Read(~/.config/itm/**)", "Edit(~/.config/itm/**)",
    "Read(~/.claude/.credentials.json)",
    # The environment holds tokens: it is never dumped.
) + _program("env") + _program("printenv") + (
    "Bash(gh auth token*)", "Bash(gh auth login*)", "Bash(*security find-generic-password*)", "Bash(*security dump-keychain*)",
    "Bash(*systemd-creds*)", "Bash(cmdkey *)",
    # The URL of a remote can carry a token.
    "Bash(git remote -v)", "Bash(git -C * remote -v)", "Bash(git remote get-url *)",
    "Bash(git -C * remote get-url *)", "Bash(git remote show *)", "Bash(git -C * remote show *)",
    "Bash(*remote.origin.url*)",
    # The git credential helper settings say where the credentials are kept.
    "Bash(git config *credential*)", "Bash(git -C * config *credential*)",
    # Raw Terraform state and outputs hold secrets in clear: they are read
    # with itm terraform-state, which masks them.
    "Bash(*terraform state show*)", "Bash(*terraform -chdir=* state show*)",
    "Bash(*terraform state pull*)", "Bash(*terraform -chdir=* state pull*)",
    "Bash(*terraform show*)", "Bash(*terraform -chdir=* show*)",
    "Bash(*terraform output*)", "Bash(*terraform -chdir=* output*)",
    # The git hooks are never skipped.
    "Bash(*--no-verify*)", "Bash(git commit -n)", "Bash(git commit -n *)", "Bash(git commit * -n)",
    "Bash(git commit * -n *)", "Bash(git -C * commit -n)", "Bash(git -C * commit -n *)", "Bash(*core.hooksPath*)",
    "Bash(*HUSKY=0*)",
)
MANUAL_ASK = _program("curl") + _program("wget") + _program("gh") + _program("git push") + (
    "Bash(git -C * push)", "Bash(git -C * push *)",
    # A write through itm api is confirmed each time.
    # argparse takes -XPOST and abbreviations (--meth): the patterns are wide.
    "Bash(itm api *-X*)", "Bash(itm api *--m*)",
    "Bash(issue-to-merge api *-X*)", "Bash(issue-to-merge api *--m*)",
    # Publishing a review or a comment, and cloning, are confirmed each time,
    # even if the person adds a broader allow rule (ask goes before allow).
) + tuple(rule for prefix in ("itm", "issue-to-merge") for command in ("review", "comment", "clone")
          for rule in _program(prefix, command)) + (
    # What decides the agent's permissions and the hooks.
    "Edit(./.claude/**)", "Edit(./.itm/**)",
)
# The itm commands the go-ahead to a plan (or one OK to a batch of issues)
# already covers, and those that only read. Never one that runs a command or
# a script it is given (test, mutate, verify, seed, instance): an allow rule
# would let that command through without the deny and ask lists.
MANUAL_ALLOW_COMMANDS = (
    "branch", "commit", "sync-main", "push", "ci", "merge", "issue", "journal commit", "journal push",
    "doctor", "catalog", "read", "api", "show-config", "terraform-state", "audit", "usage", "pdf", "local",
    "update-repos", "report", "autopilot status", "autopilot summary", "autopilot report",
)
MANUAL_ALLOW = tuple(rule for prefix in ("itm", "issue-to-merge") for command in MANUAL_ALLOW_COMMANDS
                     for rule in _program(prefix, command))
# The hooks of a manual session, in the same file: (event, matcher or None for
# every case, handler). The file is versioned with the work folder, so the
# command names itm by its name, never by a path of one machine, in a form
# that sh, Git Bash and PowerShell read alike. Without `if`: Grok Build skips
# a hook that has one. onFailure "continue": where itm is not on the PATH the
# session still works (Claude Code on Windows without Git Bash would block
# every command), and Claude Code shows that the hook failed.
MANUAL_HOOKS = (
    ("SessionStart", None, {"type": "command", "command": "itm agent-hook session-start", "timeout": 60}),
    ("PreToolUse", "Bash|PowerShell", {"type": "command", "command": "itm agent-hook git-branch", "timeout": 30,
                                       "onFailure": "continue"}),
)
MANUAL_PERMISSIONS = (("deny", MANUAL_DENY), ("ask", MANUAL_ASK), ("allow", MANUAL_ALLOW))


def check_settings_file(path):
    """The settings of a file, checked before anything is written: its folder
    is a real folder and the file, if it exists, is a regular file with JSON
    settings. Raises ItmError otherwise."""
    folder = Path(path).parent
    if os.path.lexists(str(folder)) and (os.path.islink(str(folder)) or not folder.is_dir()):
        raise ItmError("%s is not a folder: fix it by hand." % folder)
    return _read_settings(path)


def _read_settings(path):
    """The settings of a file: {} if it does not exist; an error if it cannot
    be read or is not a JSON object with lists of permissions (it is never
    rewritten then: fail closed, the person fixes it)."""
    if not os.path.lexists(str(path)):
        return {}
    if os.path.islink(str(path)) or not os.path.isfile(str(path)):
        raise ItmError("%s is not a regular file: fix it by hand." % path)
    try:
        # utf-8-sig: PowerShell 5.1 writes a BOM.
        settings = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise ItmError("%s cannot be read as JSON (%s): fix it by hand." % (path, error))
    permissions = settings.get("permissions", {}) if isinstance(settings, dict) else None
    if not isinstance(permissions, dict) or not all(
            isinstance(permissions.get(kind, []), list) for kind, _ in MANUAL_PERMISSIONS):
        raise ItmError("%s is not settings with lists of permissions: fix it by hand." % path)
    hooks = settings.get("hooks", {})
    if not isinstance(hooks, dict) or not all(isinstance(hooks.get(event, []), list) for event, _, _ in MANUAL_HOOKS):
        raise ItmError("%s is not settings with lists of hooks: fix it by hand." % path)
    return settings


def missing_hooks(settings):
    """The entries of MANUAL_HOOKS that the settings do not have: a hook with
    the same command, under a matcher that covers the same tools."""
    missing = []
    for event, matcher, handler in MANUAL_HOOKS:
        wanted = set(matcher.split("|")) if matcher else set()
        covered = set()
        found = False
        for group in settings.get("hooks", {}).get(event, []):
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(handlers, list) or not any(
                    isinstance(each, dict) and each.get("command") == handler["command"] for each in handlers):
                continue
            own = group.get("matcher")
            if own in (None, "", "*"):
                found = True
            elif isinstance(own, str):
                covered.update(part.strip() for part in re.split(r"[|,]", own))
        if not found and not (wanted and wanted <= covered):
            missing.append((event, matcher, handler))
    return missing


# What a screen can say (Adapter.screen).
SCREEN_PERMISSION = "waits for a permission"
SCREEN_WORKING = "working"
SCREEN_PERSON = "its turn ended: it waits for the person"
SCREEN_STATES = (SCREEN_PERMISSION, SCREEN_WORKING, SCREEN_PERSON)
# Claude Code's permission dialog: the question alone on its line, or the
# footer "Esc to cancel" at the start of its own, with the border of the box
# if it has one. Anywhere else (a diff, a file, a command's output) it is
# text, not a permission.
CLAUDE_PERMISSION = re.compile("^[ \\t\u2502]*(?:Do you want to proceed\\?[ \\t\u2502]*$|Esc to cancel\\b)",
                               re.MULTILINE)
# A step running: its counter, the hint to interrupt it, or the spinner line
# (a spinner character, the verb ending in an ellipsis and the counter).
CLAUDE_WORKING = re.compile("\\(\\d+[ms][^)]*tokens|esc to interrupt|ctrl\\+b to run in background"
                            "|^[ \\t]*[\u00b7\u2722*\u2736\u273b\u273d\u2733][ \\t]+\\S[^\\n]*?\u2026[ \\t]+\\(",
                            re.IGNORECASE | re.MULTILINE)

# What a screen says to `itm sessions watch` (Adapter.watch). The watcher adds
# its own two: the terminal is gone, and the read failed.
WATCH_PERMISSION = "asks for a permission"
WATCH_PERSON = "waits for the person"
WATCH_WORKING = "working"
WATCH_OWN = "waiting on something of its own"
WATCH_IDLE = "idle"
WATCH_STATES = (WATCH_PERMISSION, WATCH_PERSON, WATCH_WORKING, WATCH_OWN, WATCH_IDLE)
# Commands of its own in the background, in the footer: "2 shells still
# running", "\u00b7 1 shell", "2 monitors still running" or "\u00b7 2 monitors".
CLAUDE_BACKGROUND = re.compile(r"\b\d+ (?:shells?|monitors?) still running\b|\u00b7\s*\d+ (?:shells?|monitors?)\b",
                               re.IGNORECASE)
# Subagents in the background: "Waiting for 2 background agents to finish"
# and, in the footer, each one running with its counter
# ("\u25ef reviewer ... 21s \u00b7 \u2193 114.8k tokens").
CLAUDE_SUBAGENTS = re.compile(r"\bWaiting for \d+ background agents?\b"
                              r"|^[ \t]*\u25ef[ \t]+\S[^\n]*\d+[smh] \u00b7 \u2193 [\d.]+k? tokens",
                              re.IGNORECASE | re.MULTILINE)
# What, after the line for the person, says it was answered: the prompt with
# text (the person's answer; the empty prompt of the footer is not one) or a
# new message of the session, with its bullet at the start of the line.
CLAUDE_ANSWERED = re.compile("^[ \\t]*(?:\u276f[ \\t]*\\S|\u25cf)", re.MULTILINE)


def person_marks(cfg):
    """PERSON_MARK and, with ITM_PERSON_MARK, the work folder's own: one line,
    not empty once trimmed."""
    own = cfg.get("ITM_PERSON_MARK", "").strip() if cfg else ""
    if "\n" in own or "\r" in own:
        raise ItmError("ITM_PERSON_MARK is one line: the text a session writes at the start of a line when it "
                       "stops for the person.")
    return (PERSON_MARK,) + ((own,) if own and own != PERSON_MARK else ())


def _claude_waits_for_person(text, marks):
    """The last line for the person on the screen, at the start of a line
    (after the message bullet or the indentation; inside a sentence it does
    not count), if nothing answered it after it."""
    line = re.compile("^[ \\t\u25cf\u23bf]*(?:%s)" % "|".join(re.escape(m) for m in marks), re.MULTILINE)
    last = None
    for last in line.finditer(text):
        pass
    if last is None:
        return False
    end = text.find("\n", last.end())
    return end < 0 or not CLAUDE_ANSWERED.search(text, end + 1)


def hook_notes():
    """The note of `itm init` and `itm doctor` when the hooks cannot run."""
    if shutil.which("itm"):
        return []
    return ["itm is not on the PATH: the hooks of the session (the key rules, itm update when it opens, the branches "
            "made by hand) do not run; put it on the PATH of the agent"]


class ClaudeCode(Adapter):
    name = "claude"
    helpers = (("claude", ".claude"),)
    models = {"small": "haiku", "medium": "sonnet", "large": "opus"}

    def __init__(self, cfg=None, run=subprocess.run):
        super().__init__(cfg)
        self.run = run
        # What its hook denies, read from the rules themselves.
        self.denials = tuple(name for name, _ in PERMISSION_RULES)
        self.models = dict(self.models)
        own_models = []
        for level in LEVELS:
            own = self.setting("ITM_AUTOPILOT_CLAUDE_%s" % level.upper())
            if own:
                self.models[level] = own
                own_models.append(level)
        self.own_models = tuple(own_models)

    @property
    def executable(self):
        return self.setting("ITM_AUTOPILOT_CLAUDE_COMMAND", "claude")

    @staticmethod
    def settings_path(root):
        return Path(root) / STATE_DIR / "claude-settings.json"

    def hook_command(self, root):
        return _shell_line([_portable(sys.executable), "-m", "issue_to_merge", "autopilot", "permission",
                            "--root", _portable(Path(root).resolve())])

    def prepare(self, root):
        """The settings file that goes only in autopilot sessions (claude
        --settings): the hook that answers their permission requests."""
        path = self.settings_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        settings = {
            # A second layer: these are refused before any mode or classifier
            # could approve them. The hook is still what decides.
            "permissions": {"deny": list(DENY_RULES)},
            "hooks": {"PermissionRequest": [
                {"matcher": "*", "hooks": [{"type": "command", "command": self.hook_command(root), "timeout": 60}]}]},
        }
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        os.replace(str(temporary), str(path))
        return path

    def manual_settings_path(self, root):
        """.claude/settings.json of the work folder: Claude Code reads it in
        every session opened there (an autopilot session adds its own with
        --settings, on top)."""
        return Path(root) / ".claude" / "settings.json"

    def write_manual_settings(self, root):
        """The lists of MANUAL_PERMISSIONS and the hooks of MANUAL_HOOKS,
        added to what the file already has: an entry of the person is never
        removed or moved, and the rest of the file is kept as it is."""
        path = self.manual_settings_path(root)
        folder = path.parent
        settings = check_settings_file(path)
        existed = bool(settings) or path.exists()
        permissions = settings.setdefault("permissions", {})
        added = []
        for kind, rules in MANUAL_PERMISSIONS:
            current = permissions.setdefault(kind, [])
            for rule in rules:
                if rule not in current:
                    current.append(rule)
                    added.append("%s %s" % (kind, rule))
        for event, matcher, handler in missing_hooks(settings):
            group = dict({"matcher": matcher} if matcher else {}, hooks=[dict(handler)])
            settings.setdefault("hooks", {}).setdefault(event, []).append(group)
            added.append("hook %s" % event)
        if existed and not added:
            return path, "kept", added
        folder.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        if os.path.lexists(str(temporary)):
            os.unlink(str(temporary))  # a leftover, or a link: never write through it
        with open(str(temporary), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(settings, indent=2) + "\n")
        os.replace(str(temporary), str(path))
        return path, "updated" if existed else "created", added

    def manual_settings_problems(self, root):
        """Missing settings, an entry of deny or ask or a hook that is not
        there, hooks turned off, or a deny entry the person also allowed."""
        path = self.manual_settings_path(root)
        if not os.path.lexists(str(path)):
            return ["%s is missing: a manual session asks for everything and denies nothing" % path.name]
        try:
            settings = _read_settings(path)
        except ItmError as error:
            return [str(error)]
        permissions = settings.get("permissions", {})
        problems = []
        for kind, rules in MANUAL_PERMISSIONS[:2]:
            missing = [rule for rule in rules if rule not in permissions.get(kind, [])]
            if missing:
                problems.append("%d %s entr%s missing (%s%s)" % (
                    len(missing), kind, "y is" if len(missing) == 1 else "ies are",
                    ", ".join(missing[:3]), ", ..." if len(missing) > 3 else ""))
        allowed = [rule for rule in MANUAL_DENY if rule in permissions.get("allow", [])]
        if allowed:
            problems.append("allowed and denied at once: %s" % ", ".join(allowed))
        absent = [handler["command"] for _, _, handler in missing_hooks(settings)]
        if absent:
            problems.append("the hook%s of the session missing (%s)" % (
                " is" if len(absent) == 1 else "s are", ", ".join(absent)))
        if settings.get("disableAllHooks") is True:
            problems.append("disableAllHooks turns off the hooks: a session opens without the key rules")
        return problems

    def manual_notes(self):
        return hook_notes()

    def classify_command(self, model, system, schema):
        # --safe-mode: no CLAUDE.md, skills, plugins, hooks or MCP servers;
        # --setting-sources "": no settings of the user or of any folder;
        # --tools "": no tool at all. Each list option goes before another
        # option. The run is in a temporary folder outside the work folder.
        return self._isolated(model) + ["--system-prompt", system, "--json-schema",
                                        json.dumps(schema, sort_keys=True), "--output-format", "json"]

    def _isolated(self, model):
        if not isinstance(model, str) or not _MODEL_RE.match(model):
            raise ItmError("%r is not a model name" % (model,))
        return [self.executable, "-p", "--safe-mode", "--tools", "", "--strict-mcp-config", "--setting-sources", "",
                "--no-session-persistence", "--model", model]

    def resolve_command(self, model):
        # /context is answered by the client itself, with no request to a
        # model; the first event of the stream names the model of the session.
        # Same isolation as classify_command, so both resolve the alias alike.
        return self._isolated(model) + ["--output-format", "stream-json", "--verbose", "/context"]

    def resolve_answer(self, output):
        """The model of the init event."""
        for line in output.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("type") == "system" and event.get("subtype") == "init":
                model = event.get("model")
                return model if isinstance(model, str) and model.strip() else None
        return None

    def classify_answer(self, output):
        """structured_output of the json result, and the model of
        modelUsage when there is exactly one (else None: the approval, which
        names the model, does not match)."""
        try:
            data = json.loads(output)
        except ValueError:
            return None, None
        if not isinstance(data, dict) or data.get("is_error") or data.get("subtype") != "success":
            return None, None
        # Exactly one entry, with a name: a blank one next to another is a
        # second model, not one fewer.
        usage = data.get("modelUsage")
        used = list(usage) if isinstance(usage, dict) else []
        named = len(used) == 1 and isinstance(used[0], str) and used[0].strip()
        return data.get("structured_output"), used[0] if named else None

    def command(self, root, session_id, prompt, model, effort, resume=False):
        if not isinstance(session_id, str) or not UUID_RE.match(session_id):
            raise ItmError("The id of a session is a UUID: %r." % session_id)
        if not isinstance(prompt, str) or not prompt.strip() or prompt.lstrip().startswith("-"):
            raise ItmError("The prompt of a session is a text that does not start with '-'.")
        # --disallowedTools takes a list: it goes before another option, or it
        # would take the prompt as one more tool. --strict-mcp-config without
        # --mcp-config: no connector is loaded at all.
        return [self.executable, "--disallowedTools", "AskUserQuestion", "--strict-mcp-config",
                "--resume" if resume else "--session-id", session_id,
                "--model", model, "--effort", effort, "--permission-mode", "auto",
                "--settings", str(self.settings_path(root)), prompt]

    def transcripts(self, session_id):
        """The transcript of the session and those of its subagents."""
        from .commands.usage import project_dirs
        found = []
        for projects in project_dirs():
            for project in sorted(Path(projects).iterdir()):
                main = project / (session_id + ".jsonl")
                if main.is_file():
                    found.append(main)
                    found.extend(sorted((project / session_id / "subagents").glob("*.jsonl")))
        return found

    def cost(self, session_id):
        """Tokens per model (with what `itm usage` reads) and the last cost in
        USD the transcript recorded; None without a transcript."""
        from .commands.usage import FIELDS, Transcripts
        files = self.transcripts(session_id)
        if not files:
            return None
        transcripts = Transcripts()
        cost = None
        for path in files:
            if path.parent.name != "subagents":
                try:
                    cost = _latest_cost(path.read_text(encoding="utf-8", errors="replace"))
                except OSError as error:
                    warn("%s could not be read: %s" % (path, error.strerror or error))
            # Transcripts.read walks a folder: give it the session's own lines.
            try:
                with open(str(path), "rb") as handle:
                    for raw in handle:
                        if b'"usage"' in raw:
                            transcripts._line(raw, path.parent.name, session_id,
                                              subagent=path.parent.name == "subagents")
            except OSError as error:
                warn("%s could not be read: %s" % (path, error.strerror or error))
        models = {}
        for response in transcripts.responses.values():
            counts = models.setdefault(response.model, dict.fromkeys(FIELDS, 0))
            for field, value in zip(FIELDS, response.tokens):
                counts[field] += value
        total = sum(sum(counts.values()) for counts in models.values())
        return {"models": models, "tokens": total, "cost_usd": cost}

    def catch_up(self, session_id):
        """From the transcript (catch_up_of); None without one, or if the
        session's own transcript cannot be read."""
        from .commands.usage import Transcripts
        files = self.transcripts(session_id)
        if not files:
            return None
        transcripts = Transcripts()
        main_lines = []
        for path in files:
            subagent = path.parent.name == "subagents"
            try:
                with open(str(path), "rb") as handle:
                    for raw in handle:
                        if not subagent:
                            main_lines.append(raw)
                        if b'"usage"' in raw:
                            transcripts._line(raw, path.parent.name, session_id, subagent=subagent)
            except OSError as error:
                warn("%s could not be read: %s" % (path, error.strerror or error))
                if not subagent:
                    return None
        return catch_up_of(main_lines, transcripts.responses.values())

    def activity(self, session_id):
        """From its transcript: the turn ended when the last message of the
        conversation is the assistant's with stop_reason end_turn; the last
        activity is when the transcript was last written."""
        files = [path for path in self.transcripts(session_id) if path.parent.name != "subagents"]
        if not files:
            return None
        path = files[0]
        try:
            last = max(p.stat().st_mtime for p in self.transcripts(session_id))
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return None
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or entry.get("type") not in ("user", "assistant"):
                continue
            message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
            return entry["type"] == "assistant" and message.get("stop_reason") == "end_turn", last
        return False, last

    def turns(self, session_id):
        """From its transcript: a turn ends with the assistant's message with
        stop_reason end_turn."""
        files = [path for path in self.transcripts(session_id) if path.parent.name != "subagents"]
        if not files:
            return None
        try:
            lines = files[0].read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return None
        found, start, last_id = [], None, None
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue  # a line half written
            if not isinstance(entry, dict) or entry.get("type") not in ("user", "assistant") \
                    or entry.get("isSidechain"):
                continue
            at = stops.epoch(entry.get("timestamp"))
            if at is None:
                continue
            message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
            text = _message_text(message.get("content"))
            if entry["type"] == "assistant" and found and start is None and message.get("id") \
                    and message["id"] == last_id:
                # Another block of the message that ended the turn.
                begun, _, before = found[-1]
                found[-1] = (begun, at, "\n".join(part for part in (before, text) if part))
                continue
            if start is None:
                start = at
            if entry["type"] == "assistant" and message.get("stop_reason") == "end_turn":
                found.append((start, at, text))
                start, last_id = None, message.get("id")
        if start is not None:
            found.append((start, None, ""))
        return found

    def screen(self, text):
        if not isinstance(text, str) or not text.strip():
            return None
        if CLAUDE_PERMISSION.search(text):
            return SCREEN_PERMISSION
        if CLAUDE_WORKING.search(text):
            return SCREEN_WORKING
        return SCREEN_PERSON

    watches = True

    def watch(self, text, marks=(PERSON_MARK,)):
        """The permission dialog wins; then a step running (even after a line
        for the person: the session went on); then the line for the person,
        not answered (even with commands in the background: the wait for a
        merge runs there); then commands or subagents of its own; else idle."""
        if not isinstance(text, str):
            return None
        if CLAUDE_PERMISSION.search(text):
            return WATCH_PERMISSION
        if CLAUDE_WORKING.search(text):
            return WATCH_WORKING
        if _claude_waits_for_person(text, marks):
            return WATCH_PERSON
        if CLAUDE_BACKGROUND.search(text) or CLAUDE_SUBAGENTS.search(text):
            return WATCH_OWN
        return WATCH_IDLE

    def weekly_cap(self):
        return weekly_cap(self)

    def budget(self, state_dir=None):
        """With ITM_AUTOPILOT_WEEKLY_CAP: a minimal call to the small model,
        just before launching, reads the week's usage (every headless session
        reports it at the start). Without the figure, nothing launches."""
        cap = self.weekly_cap()
        if cap is None:
            return None
        command = [self.executable, "-p", "reply only: ok", "--model", self.models["small"],
                   "--output-format", "stream-json", "--verbose"]
        try:
            done = self.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            timeout=180, cwd=str(state_dir) if state_dir else None)
            output = done.stdout.decode("utf-8", "replace") if isinstance(done.stdout, bytes) else (done.stdout or "")
        except (OSError, subprocess.SubprocessError) as error:
            return False, "the weekly usage could not be read (%s): nothing is launched" % error
        usage = weekly_usage(output)
        if usage is None:
            return False, "the weekly usage could not be read: nothing is launched"
        used, resets = usage
        if used >= cap:
            when = ""
            if isinstance(resets, (int, float)):
                try:
                    when = ", until %s" % datetime.datetime.fromtimestamp(resets).strftime("%Y-%m-%d %H:%M")
                except (OverflowError, OSError, ValueError):
                    when = ""
            return False, "the week's usage is at %d%%, the cap is %d%%%s" % (round(used * 100), round(cap * 100), when)
        return True, "the week's usage is at %d%% of a cap of %d%%" % (round(used * 100), round(cap * 100))


ADAPTERS = {"claude": ClaudeCode}

# The Codex and Grok Build adapters live in codex.py and grok.py, on top of
# this module, and register themselves in ADAPTERS.
from . import codex, grok  # noqa: E402,F401


def adapter(name, cfg=None):
    """The adapter of an agent, with its gate checked."""
    if name not in ADAPTERS:
        raise ItmError("There is no adapter for the agent %r: %s." % (name, ", ".join(sorted(ADAPTERS))))
    return require_gate(ADAPTERS[name](cfg))


# --- itm autopilot permission ------------------------------------------------

def configure_permission(parser):
    parser.add_argument("--root", required=True, help="the work folder of the session")
    parser.add_argument("--agent", choices=("claude", "codex", "grok"), default="claude",
                        help="the agent whose request it reads and answers (default: claude)")
    parser.add_argument("--manual", action="store_true",
                        help="the hook of a manual Codex session (itm codex): the rules of a manual session")


def _execute_hook(module, args, stdin, stdout):
    """The hook of a Codex session (codex.py) or a Grok Build one (grok.py):
    it is only in an autopilot session (its command line, its home), so it
    always decides, and if anything fails it denies."""
    try:
        try:
            session = current_session()
        except ItmError:
            session = None
        request = json.loads(stdin.read() or "{}")
        if getattr(args, "manual", False) and module is codex:
            answer = module.decide(request, args.root, session, manual=True)
        else:
            answer = module.decide(request, args.root, session)
    except Exception as error:  # noqa: BLE001 - the hook never breaks the session
        # Exit code 2 blocks the call (for either event of Codex), with the
        # reason on the standard error: no answer of the wrong event's shape.
        sys.stderr.write("The permission hook of the autopilot could not decide (%s): denied.\n" % error)
        return 2
    stdout.write(json.dumps(answer) + "\n")
    return 0


def execute_permission(args, stdin=None, stdout=None):
    """The permission hook: reads the agent's request from the standard
    input and writes the decision. Claude Code (PermissionRequest): outside
    an autopilot session it decides nothing ({}). Inside one, if anything
    fails (a request it cannot read, a marker that is not <repo>@<n>), it
    denies: an approval it cannot give is never left to another mode of the
    agent. Codex (--agent codex) and Grok Build (--agent grok), PreToolUse:
    see codex.decide and grok.decide."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    agent = getattr(args, "agent", "claude")
    if getattr(args, "manual", False) and agent != "codex":
        # Only Codex has a manual hook: never the "decides nothing" of another agent.
        sys.stderr.write("--manual is only for --agent codex: denied.\n")
        return 2
    if agent in ("codex", "grok"):
        return _execute_hook(codex if agent == "codex" else grok, args, stdin, stdout)
    if not os.environ.get(SESSION_VARIABLE):
        answer = {}
    else:
        try:
            answer = decide_permission(json.loads(stdin.read() or "{}"), args.root, current_session())
            if not answer:
                answer = _deny("The permission hook of the autopilot could not read the request: denied.")
        except Exception as error:  # noqa: BLE001 - the hook never breaks the session
            warn("the permission hook of the autopilot did not decide: %s" % error)
            answer = _deny("The permission hook of the autopilot could not decide (%s): denied." % error)
    stdout.write(json.dumps(answer) + "\n")
    return 0
