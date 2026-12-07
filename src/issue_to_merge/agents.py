"""What the autopilot needs from a coding agent, and the first adapter:
Claude Code.

An adapter gives the autopilot five things:

  - the command of a session: a new one, and the same conversation resumed;
  - the permission gate: what the session may do without asking, decided by
    a control of the agent itself and never by the session's text;
  - the model and the effort of each type of request, from the levels of the
    base rules (small, medium, large);
  - the cost of a finished session;
  - an optional usage budget, read just before launching.

It fails closed: an adapter whose permission gate cannot deny each control
in REQUIRED_DENIALS (gh, curl and wget; editing the work folder outside
repos/; the connectors) is not launched.

Claude Code: `--session-id` / `--resume`, `--model`, `--effort`,
`--permission-mode auto`, without the question tool (nobody answers it), and
`--settings` with a PermissionRequest hook, `itm autopilot permission`. The
hook allows what a manual session would ask the person, and denies what a
session must never do on its own.
"""
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from .base import ItmError, warn

SESSION_VARIABLE = "ITM_AUTOPILOT_SESSION"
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
    # (helpers.py): (its folder in the package's agent_files/, where it goes
    # in the work folder). None: the agent has no support for them.
    helpers = None

    def __init__(self, cfg=None):
        self.cfg = cfg

    def setting(self, key, default=""):
        return self.cfg.get(key, default) if self.cfg is not None else default

    def model_for(self, request_type):
        """(model, effort) of a type of request."""
        level, effort = REQUEST_LEVELS.get(request_type) or REQUEST_LEVELS["unknown"]
        return self.models[level], effort

    def command(self, root, session_id, prompt, model, effort, resume=False):
        """The argument list that starts the session (resume: the same
        conversation goes on)."""
        raise NotImplementedError

    def prepare(self, root):
        """Write what the permission gate needs before a launch."""
        raise NotImplementedError

    def cost(self, session_id):
        """What a finished session consumed: a dict, or None if it cannot be read."""
        raise NotImplementedError

    def budget(self, state_dir=None):
        """None if there is no budget, or (allowed, reason). Without the figure
        nothing launches. state_dir: where a call may leave its files."""
        return None

    def activity(self, session_id):
        """(turn ended, time of the last activity) of a running session, or
        None if the agent cannot say: then only the hours cap ends it."""
        return None

    def environment(self):
        """Variables the session needs besides the marker (never a credential)."""
        return {}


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


# The rules of the hook, in order: (name, check). A check returns the reason
# to deny, or None. The names cover REQUIRED_DENIALS: require_gate() checks
# the adapter against them.
PERMISSION_RULES = [
    ("unreadable", _unreadable),
    ("connectors", _connectors),
    ("gh-curl-wget", _uncontrolled),
    ("infrastructure", _infrastructure),
    ("work-folder", _work_folder),
]


def decide_permission(request, root, session):
    """What the hook answers to a permission request of Claude Code. Outside
    an autopilot session it decides nothing ({}), and the question goes to
    the person as always. Inside, it allows what a manual session would ask,
    except what a rule of PERMISSION_RULES denies: the connectors (mcp__),
    gh/curl/wget, terraform plan/apply, and editing the work folder outside
    repos/."""
    if not session or not isinstance(request, dict):
        return {}
    tool = request.get("tool_name") if isinstance(request.get("tool_name"), str) else ""
    data = request.get("tool_input")
    data = data if isinstance(data, dict) else {}
    for _, check in PERMISSION_RULES:
        reason = check(tool, data, request, root)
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


UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
DENY_RULES = ("Bash(gh:*)", "Bash(curl:*)", "Bash(wget:*)", "Bash(terraform plan:*)", "Bash(terraform apply:*)")


class ClaudeCode(Adapter):
    name = "claude"
    helpers = ("claude", ".claude")
    models = {"small": "haiku", "medium": "sonnet", "large": "opus"}

    def __init__(self, cfg=None, run=subprocess.run):
        super().__init__(cfg)
        self.run = run
        # What its hook denies, read from the rules themselves.
        self.denials = tuple(name for name, _ in PERMISSION_RULES)
        self.models = dict(self.models)
        for level in LEVELS:
            own = self.setting("ITM_AUTOPILOT_CLAUDE_%s" % level.upper())
            if own:
                self.models[level] = own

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

    def weekly_cap(self):
        """ITM_AUTOPILOT_WEEKLY_CAP as a fraction (80 -> 0.8), or None when it
        is off. A value that is not a percentage stops the autopilot."""
        text = self.setting("ITM_AUTOPILOT_WEEKLY_CAP").strip().rstrip("%")
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            value = -1.0
        if not 0 < value <= 100:
            raise ItmError("ITM_AUTOPILOT_WEEKLY_CAP is not a percentage between 1 and 100: %s." % text)
        return value / 100.0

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


def adapter(name, cfg=None):
    """The adapter of an agent, with its gate checked."""
    if name not in ADAPTERS:
        raise ItmError("There is no adapter for the agent %r: %s." % (name, ", ".join(sorted(ADAPTERS))))
    return require_gate(ADAPTERS[name](cfg))


# --- itm autopilot permission ------------------------------------------------

def configure_permission(parser):
    parser.add_argument("--root", required=True, help="the work folder of the session")


def execute_permission(args, stdin=None, stdout=None):
    """The PermissionRequest hook: reads Claude Code's request from the
    standard input and writes the decision. Outside an autopilot session it
    decides nothing ({}). Inside one, if anything fails (a request it cannot
    read, a marker that is not <repo>@<n>), it denies: an approval it cannot
    give is never left to another mode of the agent."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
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
