"""The Codex CLI adapter (agents.Adapter): launch, resume and follow Codex
sessions with the guarantees of a Claude Code session.

The command of a session is the interactive Codex (`codex [PROMPT]`, and
`codex resume <id> [PROMPT]`), with:

  --model and model_reasoning_effort   the level and effort of the request
  --sandbox danger-full-access         a session commits, pushes and installs
  --ask-for-approval never             like Claude Code's auto mode: nobody
                                       answers a question; what must not run is
                                       denied by the hook
  -c hooks.PreToolUse / PermissionRequest
                                       the permission hook,
                                       `itm autopilot permission --agent codex`,
                                       on every tool call: it denies with the
                                       same rules as the Claude Code hook
  --dangerously-bypass-hook-trust      the hook is itm's own, written on that
                                       command line: Codex would otherwise wait
                                       for the person to trust it
  -c projects={<root>={trust_level="trusted"}}
                                       the work folder trusted for this run:
                                       otherwise Codex asks the person
  -c mcp_servers={} and --disable apps, plugins, ...
                                       no MCP server, connector or plugin: the
                                       hook also denies any mcp__ tool
  -c agents={reviewer=..., ...}        the helper agents as roles of
                                       subagents (roles_value)

The helpers of a Claude Code session, from the same definitions
(helpers.py): the skills (development, request) in .agents/skills/ of the
work folder, where Codex reads the skills of a project, written before each
launch with the record that never overwrites an edit; and the helper agents
(explorer, output-reader, reviewer) as roles, each with its instructions,
the Codex model of its level, its effort and a read-only sandbox, in files
of .itm/autopilot/codex-agents/ written before each launch. A .agents/skills/
in another folder Codex would read as the project's (a repo's, a folder
above the work folder) refuses the launch: a repo does not bring its own
skills into a session.

Codex does not take a session id up front. itm keeps its own id (a UUID, the
record's session_id) and writes it in the first prompt as a tag; the Codex id
is the one of the rollout (~/.codex/sessions, or $CODEX_HOME/sessions) whose
first message carries that tag. Resuming, the cost and the activity go
through that rollout and those of its subagents (same session_id).

What it does not do (docs/autopilot.md): a price in USD (only tokens), the
weekly cap (ITM_AUTOPILOT_WEEKLY_CAP set stops the launches), the catch-up
figures and the classifier of itm merge (an agent that cannot classify gives
every pull request to the person).

A manual session (`itm codex`, below) is the interactive Codex the person
opens in the work folder with the same command line, except that the project
root is the work folder (project_root_markers = itm.env: it reads the
AGENTS.md of the work folder from any folder inside it) and the hook runs
with --manual: the rules of a manual session (manual_reason).
"""
import json
import os
import re
import shlex
import sys
import tempfile
from pathlib import Path

from . import agents, helpers, stops
from .base import ItmError

# The tag of the first prompt: how itm finds the rollout of the session.
TAG = "[itm session %s]"
TAG_RE = re.compile(r"\[itm session ([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\]")
# How much of a rollout is read looking for its first message.
HEAD_LINES = 400
HEAD_BYTES = 4 * 1024 * 1024

# What a session never has: connectors (apps), plugins, a browser or the
# computer. unified_exec keeps terminals open that take input later: without
# it, each shell call is one command the hook reads whole. Code mode
# (code_mode_host) stays: in Codex 0.177 every tool call, the shell and
# apply_patch included, goes through it, and without it a session has no tool.
DISABLED_FEATURES = ("apps", "plugins", "remote_plugin", "browser_use", "browser_use_external", "in_app_browser",
                     "computer_use", "unified_exec")


def codex_home(environ=None):
    environ = os.environ if environ is None else environ
    own = environ.get("CODEX_HOME")
    return Path(os.path.expanduser(own)) if own else Path(os.path.expanduser("~")) / ".codex"


def rollouts(home=None):
    """The rollout files of every session, the newest first (their names
    start with the time)."""
    folder = (home or codex_home()) / "sessions"
    if not folder.is_dir():
        return []
    return sorted(folder.rglob("rollout-*.jsonl"), key=lambda path: path.name, reverse=True)


def _lines(path, limit=None):
    """The JSON entries of a rollout, skipping a line half written."""
    read = 0
    try:
        with open(str(path), "rb") as handle:
            for number, raw in enumerate(handle):
                read += len(raw)
                if limit is not None and (number >= limit or read > HEAD_BYTES):
                    return
                try:
                    entry = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    yield entry
    except OSError:
        return


def meta(path):
    """(id, session_id) of a rollout from its first line, or None."""
    for entry in _lines(path, limit=1):
        payload = entry.get("payload") if entry.get("type") == "session_meta" else None
        if isinstance(payload, dict) and isinstance(payload.get("id"), str):
            return payload["id"], payload.get("session_id") or payload["id"]
    return None


def _user_texts(entry):
    """The texts of a user message of a rollout line."""
    payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
    if entry.get("type") == "event_msg" and payload.get("type") == "user_message":
        if isinstance(payload.get("message"), str):
            yield payload["message"]
    if entry.get("type") == "response_item" and payload.get("type") == "message" and payload.get("role") == "user":
        for block in payload.get("content") if isinstance(payload.get("content"), list) else ():
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                yield block["text"]


# The context Codex records as user messages before the task, each in its
# envelope: the instructions of AGENTS.md, and tags such as
# <environment_context> or <user_instructions>. A task that starts with
# other markup is still the task.
CONTEXT = re.compile(r"^(?:# AGENTS\.md instructions for |<(?:[a-z_]+_)?(?:context|instructions)>)")


def tagged(path, session_id):
    """Whether a session's own rollout (not a subagent's) started with the
    task of the itm session: its first user message that is not context ends
    with the tag. A later message that quotes the tag does not count."""
    found = meta(path)
    if found is None or found[0] != found[1]:
        return False
    for entry in _lines(path, limit=HEAD_LINES):
        for text in _user_texts(entry):
            if CONTEXT.match(text.lstrip()):
                continue
            return text.rstrip().endswith(TAG % session_id)
    return False


def toml_string(text):
    """A TOML basic string: backslash, quote and control characters escaped,
    every other character as it is (TOML is UTF-8; json.dumps would write a
    character outside the BMP as a surrogate pair, which TOML refuses)."""
    out = []
    for char in text:
        if char in ('"', "\\"):
            out.append("\\" + char)
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append("\\u%04X" % ord(char))
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


# The root marker of a project, fixed on the command line of every session
# (project_root_markers): the folders Codex reads as project layers are then
# the ones project_folders() names, whatever the person's configuration says.
ROOT_MARKER = ".git"


# The root marker of a manual session: the work folder is the project, so
# Codex reads its AGENTS.md from a session opened in any folder inside it (a
# clone of repos/ is a git repository of its own, and with .git as the marker
# Codex would stop at it).
MANUAL_ROOT_MARKER = "itm.env"


def project_folders(root, marker=ROOT_MARKER):
    """The folders whose .codex/ Codex reads as project layers for a session
    started in root: from the project root (the first folder up with the
    marker) down to root. Without the marker anywhere up, every folder up to
    the root of the disk: it never guesses fewer."""
    root = Path(root).resolve()
    chain = [root] + list(root.parents)
    for index, folder in enumerate(chain):
        if os.path.lexists(str(folder / marker)):
            return list(reversed(chain[:index + 1]))
    return list(reversed(chain))


# Where Codex reads the skills of a project, in each folder of the project.
SKILLS = (".agents", "skills")
# Where the roles of the helper agents are written, in the work folder.
ROLES = agents.STATE_DIR / "codex-agents"


def skill_layers(root, work_folder, marker=ROOT_MARKER):
    """The .agents/skills/ folders Codex would read as the project's for a
    session started in root, except the work folder's own (itm writes it)
    and the person's (~/.agents, Codex reads it anyway): a repo's, or one in a
    folder above the work folder. Any of them refuses the launch."""
    own = (Path(work_folder).resolve().joinpath(*SKILLS),
           Path(os.path.expanduser("~")).resolve().joinpath(*SKILLS))
    found = []
    for folder in project_folders(root, marker):
        layer = folder.joinpath(*SKILLS)
        if os.path.lexists(str(layer)) and layer not in own:
            found.append(layer)
    return found


def _skills_refusal(found):
    return ("Codex would read the skills of %s as the project's: a session gets only the skills of the work folder "
            "and the person's own; take them out" % ", ".join(map(str, found)))


def role_file(root, name):
    return Path(root).resolve() / ROLES / ("%s.toml" % name)


# Codex has no tool that only reads a file: a reader reads through the
# shell. Its instructions (written for Claude Code's Read, Grep and Glob) get
# this after them; the read-only sandbox holds whatever it runs.
READ_THROUGH_SHELL = (
    "In this Codex session you read through the shell: run only commands that read (cat, sed -n, head, tail, rg, "
    "grep, ls, find, wc, git diff, git log, git show, git status) and never one that edits, installs, runs tests or "
    "publishes. Your sandbox only reads.")


def role_text(reader, model):
    """The configuration of the role of a helper agent: its instructions
    (with READ_THROUGH_SHELL), the Codex model of its level, its effort, and
    a sandbox that only reads."""
    return "\n".join([
        "# Written by issue-to-merge before each Codex session of the work folder: any change is replaced.",
        "model = %s" % toml_string(model),
        "model_reasoning_effort = %s" % toml_string(reader.effort),
        'sandbox_mode = "read-only"',
        "developer_instructions = %s" % toml_string(reader.instructions + "\n" + READ_THROUGH_SHELL + "\n"), ""])


def write_roles(root, models):
    """Write the role of each helper agent (helpers.readers()) for a session
    of the work folder root, with models (level -> Codex model)."""
    for reader in helpers.readers():
        path = role_file(root, reader.name)
        helpers._no_links(Path(root).resolve(), path.relative_to(Path(root).resolve()).as_posix())
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        if os.path.lexists(str(temporary)):
            os.unlink(str(temporary))
        with open(str(temporary), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(role_text(reader, models[reader.level]))
        os.replace(str(temporary), str(path))


def roles_value(root):
    """The roles of the helper agents as the TOML value of agents for -c: the
    whole table, so the roles of the session are these (and Codex's own)."""
    return "{%s}" % ",".join("%s={description=%s,config_file=%s}" % (
        toml_string(reader.name), toml_string(reader.description), toml_string(str(role_file(root, reader.name))))
        for reader in helpers.readers())


def prepare_helpers(root, cfg, models):
    """Before a session opens: the skills in .agents/skills/ of the work
    folder (helpers.install_for, never over an edit) and the roles of the
    helper agents. The lines to report of the skills written. With
    ITM_AGENT=none, nothing: the work folder asked for no helpers."""
    if helpers.agent_name(cfg) == "none":
        return []
    written = helpers.install_for(root, cfg, "codex")
    try:
        write_roles(root, models)
    except OSError as error:
        raise ItmError("the roles of the helper agents could not be written in %s: %s" % (Path(root) / ROLES, error))
    return written


def project_layers(root, marker=ROOT_MARKER):
    """The .codex/ folders of the project layers of a session started in
    root, except the person's own Codex home. Any of them refuses the launch,
    without reading it: with the trust bypass Codex would run whatever hooks
    it brings, and a hook is a command with effects whatever itm decides."""
    home = codex_home().resolve()
    found = []
    for folder in project_folders(root, marker):
        layer = folder / ".codex"
        if os.path.lexists(str(layer)) and layer.resolve() != home:
            found.append(layer)
    return found


# --- the permission hook -----------------------------------------------------------

# The beginning of each file a patch of apply_patch touches.
# Codex trims each line of a patch: a header indented, or with spaces after
# its colon, still counts.
# A file header of a patch, on a line already stripped of every space.
PATCH_FILE = re.compile(r"\*\*\*\s*(?:Add File|Update File|Delete File|Move to):\s*(.+)\Z")
# What looks like one, however it is spaced or written: Codex trims any
# space around its headers, so a line like this that is not read as a header
# could still name a file.
PATCH_LIKE = re.compile(r"\*\s*\*\s*\*.*\b(?:add|update|delete|move)\b", re.IGNORECASE)


def patch_files(text):
    """The files a patch names, or [] if a line looks like a header and was
    not read as one: then nothing can be told and the edit is denied."""
    files = []
    # Only \n ends a line, as for Codex: splitlines() would cut at other
    # separators Codex keeps inside a name.
    for line in (text or "").split("\n"):
        stripped = line.strip()
        found = PATCH_FILE.match(stripped)
        if found:
            files.append(found.group(1).strip())
        elif PATCH_LIKE.match(stripped):
            return []
    return files


# The shell tools of Codex: a request of one of them is always a Bash request,
# and without a command it can read, it is denied.
SHELL_TOOLS = ("Bash", "exec_command", "shell", "shell_command", "local_shell", "container.exec", "write_stdin")
# The keys under which a tool may carry a command or input for a shell.
COMMAND_KEYS = ("command", "cmd", "chars", "script", "argv", "input")


def _text(value):
    """A command as a text: a string, or a list of strings joined; None for
    anything else (the rule "unreadable" denies it)."""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(word, str) for word in value):
        return " ".join(value)
    return None


def requests_of(request):
    """The Codex hook input as the requests the rules of agents.py read
    (tool_name, tool_input, cwd): a shell call is one Bash request; a patch,
    one Edit request per file it touches; an MCP call keeps its mcp__ name.
    Any other tool is checked as a command when it carries one."""
    tool = request.get("tool_name") if isinstance(request.get("tool_name"), str) else ""
    data = request.get("tool_input")
    cwd = request.get("cwd") if isinstance(request.get("cwd"), str) else ""
    base = {"cwd": cwd} if cwd else {}
    if not tool:
        # A request without a tool: the rule "unreadable" denies it.
        return [dict(base, tool_name="Bash", tool_input={"command": None})]
    if tool.startswith("mcp__"):
        return [dict(base, tool_name=tool, tool_input=data if isinstance(data, dict) else {})]
    if tool in ("apply_patch", "Edit", "Write"):
        patch = data.get("command") if isinstance(data, dict) else data
        if not isinstance(patch, str) and isinstance(data, dict):
            patch = data.get("patch") or data.get("input")
        files = patch_files(patch) if isinstance(patch, str) else []
        if not files:
            # A patch whose files cannot be named: the rule "unreadable"
            # denies an edit whose path is not a text.
            return [dict(base, tool_name="Edit", tool_input={"file_path": {"unnamed": True}})]
        return [dict(base, tool_name="Edit", tool_input={"file_path": name}) for name in files]
    if tool in SHELL_TOOLS:
        command = None
        if isinstance(data, dict):
            command = next((_text(data[key]) for key in COMMAND_KEYS if key in data), None)
        elif data is not None:
            command = _text(data)
        found = {"command": command}
        if isinstance(data, dict) and isinstance(data.get("workdir"), str):
            found["workdir"] = data["workdir"]
        return [dict(base, tool_name="Bash", tool_input=found)]
    if not isinstance(data, dict):
        data = {}
    for key in COMMAND_KEYS:
        if key in data:
            command = _text(data.get(key)) if key in data else None
            return [dict(base, tool_name="Bash", tool_input={"command": command})]
    return [dict(base, tool_name=tool, tool_input=data)]


def decide(request, root, session, manual=False):
    """The decision of the Codex hook: the event's own answer, a deny with the
    first rule of agents.PERMISSION_RULES that denies, or {} (Codex goes on as
    it would). The hook is only on the command line of an autopilot session
    or of a manual one (`itm codex`, manual=True): without the marker it
    still decides (session (`?`, 0)), it never lets a request through for
    lack of it. A manual session decides with manual_reason; with the marker
    of an autopilot session, the rules of the autopilot apply on top."""
    if not isinstance(request, dict):
        return _deny("PreToolUse", "The permission hook of itm could not read the request: denied.")
    event = request.get("hook_event_name") if request.get("hook_event_name") in ("PreToolUse", "PermissionRequest") \
        else "PreToolUse"
    for each in requests_of(request):
        if manual:
            reason = manual_reason(each, root)
            if reason:
                return _deny(event, reason)
            if not session:
                continue
        answer = agents.decide_permission(each, root, session or ("?", 0))
        decision = (answer.get("hookSpecificOutput") or {}).get("decision") or {}
        if decision.get("behavior") != "allow":
            return _deny(event, decision.get("message") or "The permission hook of the autopilot denied it.")
    if event == "PermissionRequest":
        return {"hookSpecificOutput": {"hookEventName": event, "decision": {"behavior": "allow"}}}
    return {}


def _deny(event, message):
    if event == "PermissionRequest":
        return {"hookSpecificOutput": {"hookEventName": event, "decision": {"behavior": "deny", "message": message}}}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": message}}


# --- a manual session ----------------------------------------------------------------

# What a manual session may edit with its patch tool: its repos (and their
# worktrees), the journal and the worktrees of the work folder's own repo
# (.itm/wt/, whose changes go through a pull request), and the temporary
# folder. Never the rest of the work folder: its rules, catalogs and the
# configuration of itm and of the agents.
MANUAL_EDITABLE = (("repos",), ("journal",), (".itm", "wt"))
# Folders inside those that a manual session never edits: git's own (its
# configuration and hooks decide the controls) and an agent's configuration.
MANUAL_GUARDED = (".git", ".codex", ".claude", ".agents")


def _manual_work_folder(tool, data, request, root):
    """The rule work-folder of a manual session: an edit inside
    MANUAL_EDITABLE of the work folder, or in the temporary folder."""
    target = (data.get("file_path") or data.get("notebook_path") or "") if tool in agents.EDITORS else ""
    if not target or not isinstance(target, str):
        return None
    base = Path(root).resolve()
    cwd = request.get("cwd") if isinstance(request.get("cwd"), str) else ""
    try:
        destination = Path(cwd or str(base), os.path.expanduser(target)).resolve()
    except (OSError, ValueError, RuntimeError):
        return "A manual session edits only a file whose path can be resolved."
    if any(agents._inside(destination, base.joinpath(*parts)) for parts in MANUAL_EDITABLE):
        inner = destination.relative_to(base).parts if agents._inside(destination, base) else ()
        guarded = [part for part in inner if part.lower() in MANUAL_GUARDED]
        if guarded:
            return ("A manual session does not edit %s/ of a repo (%s): its git configuration and hooks, and an "
                    "agent's configuration, the person changes." % (guarded[0], destination.relative_to(base)))
        return None
    if not agents._inside(destination, base) and agents._inside(destination, Path(tempfile.gettempdir()).resolve()):
        return None
    where = destination.relative_to(base) if agents._inside(destination, base) else destination
    return ("A manual session of the work folder edits only inside repos/, journal/ and .itm/wt/ or the "
            "temporary folder (%s): what decides the session (rules, catalogs, configuration) the person "
            "changes, or a branch of the work folder (itm branch work-folder --worktree)." % where)


_CASELESS = sys.platform.startswith("win") or sys.platform == "darwin"


def _glob_regex(pattern):
    """A path pattern of the deny list of .claude/settings.json as a regular
    expression: ** crosses folders, * does not, ~ is the home folder."""
    if pattern.startswith("~/"):
        pattern = Path(os.path.expanduser("~")).as_posix().rstrip("/") + pattern[1:]
    out, index = [], 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append("[^/]*")
            index += 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(out) + r"\Z", re.IGNORECASE if _CASELESS else 0)


def _manual_lists():
    """(command patterns, read patterns, edit patterns) of the deny list of a
    manual Claude Code session (agents.MANUAL_DENY), as regular expressions,
    plus the environment of a process read as a file."""
    commands, reads, edits = [], [], []
    for rule in agents.MANUAL_DENY:
        kind, _, rest = rule.partition("(")
        body = rest[:-1]
        if kind == "Bash":
            commands.append((re.compile("".join(".*" if part == "*" else re.escape(part)
                                                for part in re.split(r"(\*)", body)) + r"\Z", re.S), rule))
        elif kind == "Read":
            reads.append((_glob_regex(body), rule))
        elif kind == "Edit":
            edits.append((_glob_regex(body), rule))
    reads.append((_glob_regex("/proc/*/environ"), "the environment of a process"))
    return commands, reads, edits


MANUAL_COMMANDS, MANUAL_READS, MANUAL_EDITS = _manual_lists()
# Where a command is cut into simple commands: the separators of the shell,
# a subshell, a substitution and a redirection ({ of a group is a prefix).
_PARTS = re.compile(r"&&|\|\||[;|&\n()`<>]|\$\(")
# Words before the program that do not change which program it is.
_PREFIXES = ("time", "nohup", "sudo", "doas", "exec", "command", "builtin", "nice", "then", "do", "else", "!", "{")
# Options whose value is the text of a message, not a command.
_MESSAGE_OPTIONS = ("-m", "--message", "--title", "--body", "--task")
# Programs that run a text as a command.
_SHELLS = ("bash", "sh", "zsh", "dash", "ksh", "fish", "eval", "source", ".")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Text that a shell may run as a command of its own (bash -c "...", eval "...").
_NESTED = re.compile(r"[\s;&|<>()`]")
# The bare programs of issue-to-merge and the subcommands that read
# configuration with their own mask (itm show-config .env).
_ITM = re.compile(r"^(?:itm|issue-to-merge)(?:\.exe)?$", re.IGNORECASE)
_ITM_MASKED = ("show-config", "terraform-state")
_DEPTH = 3


def _parts(command):
    """The simple commands of a command: cut at the separators outside
    quotes; a command whose quotes do not close is cut at every separator."""
    parts, current, quote, index = [], [], None, 0
    while index < len(command):
        char = command[index]
        if quote:
            if char == "\\" and quote == '"' and index + 1 < len(command):
                current.append(command[index:index + 2])
                index += 2
                continue
            if char == quote:
                quote = None
            current.append(char)
            index += 1
            continue
        if char == "\\" and index + 1 < len(command):
            current.append(command[index:index + 2])
            index += 2
            continue
        if char in "'\"":
            quote = char
            current.append(char)
            index += 1
            continue
        found = _PARTS.match(command, index)
        if found:
            parts.append("".join(current))
            current = []
            index = found.end()
            continue
        current.append(char)
        index += 1
    if quote:
        return _PARTS.split(command)
    return parts + ["".join(current)]


def _split(text):
    """The words of a text as the shell would give them; a text whose quotes
    do not close is cut at spaces, without its quotes."""
    try:
        if sys.platform.startswith("win"):
            # Not posix: a backslash is a folder separator; quotes are kept in
            # the word, and taken out here (e''nv is env).
            return [re.sub("[\"']", "", word) for word in shlex.split(text, posix=False)]
        return shlex.split(text, posix=True)
    except ValueError:
        return [word.strip("\"'") for word in text.split()]


def _simple(part):
    """(program, the words of a simple command from its program on, the
    program as written): the assignments and prefixes before it dropped, and
    the program without its folder, quotes or backslashes."""
    words = _split(part)
    while words and (_ASSIGNMENT.match(words[0]) or words[0] in _PREFIXES):
        words = words[1:]
    if not words:
        return "", [], ""
    program = re.sub(r"\.exe$", "", words[0].replace("\\", "/").rsplit("/", 1)[-1].replace("\\", ""), flags=re.I)
    return program, [program] + words[1:], words[0]


def _paths(word, cwd):
    """A word of a command as the paths it may name: as written, with the
    home folder and the variables expanded, resolved from the folder of the
    session, and each one as a folder too (cd ~/.ssh)."""
    found = []
    for text in (word, os.path.expandvars(os.path.expanduser(word))):
        found.append(text.replace("\\", "/"))
        try:
            found.append(Path(cwd or ".", text).resolve().as_posix())
        except (OSError, ValueError, RuntimeError):
            pass
    return found + [path.rstrip("/") + "/" for path in found]


def _read_reason(word, cwd):
    for value in (word, word.split("=", 1)[1] if "=" in word else None):
        if not value:
            continue
        for path in _paths(value, cwd):
            for pattern, rule in MANUAL_READS:
                if pattern.match(path):
                    return ("A manual session does not read this file (%s): configuration is read with "
                            "itm show-config, which masks it." % rule)
    return None


def _command_reason(command, cwd, depth=0):
    """Why a shell command breaks the deny list, looking also into what it
    may run as a command of its own (a quoted text: bash -c, eval)."""
    if depth > _DEPTH:
        return "A manual session runs only a command it can read (nested too deep)."
    previous = ""
    for word in _split(command):
        word = word.strip()
        # A word with a separator and text besides it (a quoted command), not
        # an operator alone (&&), the whole command again, or the text of a
        # message (itm commit -m "...", --title, --body, --task).
        nested = word != command.strip() and _NESTED.search(word) and _PARTS.sub("", word).strip()
        message, previous = previous in _MESSAGE_OPTIONS, word
        if nested and not message:
            reason = _command_reason(word, cwd, depth + 1)
            if reason:
                return reason
    for part in _parts(command):
        if not part.strip():
            continue
        program, words, written = _simple(part)
        if program in _SHELLS:
            # What a shell or eval runs: each word after the program that is
            # not an option, and for eval all of them together.
            for text in [word for word in words[1:] if not word.startswith("-")] + [" ".join(words[1:])]:
                reason = _command_reason(text, cwd, depth + 1) if text.strip() and text != command else None
                if reason:
                    return reason
        for text in (" ".join(words), " ".join(part.split())):
            for pattern, rule in MANUAL_COMMANDS:
                if text and pattern.match(text):
                    return ("A manual session does not run this command (%s): it can show a credential or skip a "
                            "control." % rule)
        if _ITM.match(written) and len(words) > 1 and words[1] in _ITM_MASKED:
            continue
        for word in words + _split(part)[:1]:
            reason = _read_reason(word, cwd)
            if reason:
                return reason
    return None


def _manual_deny_list(tool, data, request, root):
    """The deny list of a manual Claude Code session (.claude/settings.json):
    a command entry denies a simple command it matches (as Claude Code reads
    each part of a compound command, and also after the assignments and
    prefixes before the program, and inside a quoted text the shell may run);
    a file entry denies an edit of that file, and a command or another tool
    that names it (Codex reads files through the shell). It reads the words of
    a command: a path built while it runs is not seen."""
    cwd = request.get("cwd") if isinstance(request.get("cwd"), str) else ""
    if tool in agents.EDITORS:
        target = data.get("file_path") or data.get("notebook_path") or ""
        if isinstance(target, str) and target:
            for path in _paths(target, cwd):
                for pattern, rule in MANUAL_EDITS + MANUAL_READS:
                    if pattern.match(path):
                        return "A manual session does not edit this file (%s)." % rule
        return None
    if tool == "Bash":
        command = agents._command(tool, data)
        return _command_reason(command, cwd) if command else None
    # Another tool: any path it is given.
    for key in ("path", "paths", "file", "file_path", "filename"):
        values = data.get(key)
        for value in values if isinstance(values, list) else [values]:
            if isinstance(value, str) and value:
                reason = _read_reason(value, cwd)
                if reason:
                    return reason
    return None


# Where a reason of the autopilot's rules tells the session to finish: a
# manual session leaves that to the person instead.
_NEEDS_PERSON = re.compile(r"[;:] if the (?:issue|fix) needs (?:it|one|more), finish with --needs-person\.")


def _manual_git_branch(tool, data, request, root):
    """A branch created with git by hand, as in a manual Claude Code session."""
    command = agents._command(tool, data)
    if not command:
        return None
    from . import branchguard
    cwd = request.get("cwd") if isinstance(request.get("cwd"), str) else os.getcwd()
    cwd = os.path.join(cwd, data.get("workdir") or "")
    # Codex runs its commands in PowerShell on Windows.
    return branchguard.refusal(command, root, cwd, powershell=sys.platform.startswith("win"))


def manual_reason(request, root):
    """Why a manual session may not do a request (one of requests_of), or
    None. The rules of the autopilot (agents.PERMISSION_RULES), with the rule
    work-folder of a manual session, and then the deny list of a manual
    Claude Code session. A rule that cannot decide denies."""
    tool = request.get("tool_name") if isinstance(request.get("tool_name"), str) else ""
    data = request.get("tool_input") if isinstance(request.get("tool_input"), dict) else {}
    rules = [(name, _manual_work_folder if name == "work-folder" else check)
             for name, check in agents.PERMISSION_RULES] + [("manual-deny", _manual_deny_list),
                                                           ("git-branch", _manual_git_branch)]
    for _, check in rules:
        try:
            reason = check(tool, data, request, root)
        except Exception as error:  # noqa: BLE001 - a rule that cannot decide denies
            return "The permission hook of itm denies everything: %s." % error
        if reason:
            reason = reason.replace("An autopilot session", "A manual session of the work folder")
            return _NEEDS_PERSON.sub("; if it is needed, the person does it.", reason)
    return None


def manual_command(executable, root, cwd, model=None, effort=None, resume=None, prompt=None):
    """The command line of a manual session opened in cwd, inside the work
    folder root: the options of an autopilot session (the hook, with
    --manual, on every tool call; nobody is asked; no connector), with the
    work folder as the project, and the roles of the helper agents. Refuses
    what Codex would run unreviewed, a .codex/ in a project layer, and the
    skills a repo brings (a .agents/skills/ below the work folder)."""
    root, cwd = Path(root).resolve(), Path(cwd).resolve()
    if not agents._inside(cwd, root):
        raise ItmError("%s is not inside the work folder %s." % (cwd, root))
    found = project_layers(cwd, MANUAL_ROOT_MARKER)
    if found:
        raise ItmError("Codex would read the project configuration of %s, and with the trust bypassed for the hook "
                       "of itm it would run any hook it brings: take it out, or open the session elsewhere."
                       % ", ".join(map(str, found)))
    found = skill_layers(cwd, root, MANUAL_ROOT_MARKER)
    if found:
        raise ItmError("%s, or open the session elsewhere." % _skills_refusal(found))
    if model is not None and not agents._MODEL_RE.match(model):
        raise ItmError("%r is not a model name" % (model,))
    if effort is not None and effort not in agents.EFFORTS:
        raise ItmError("%r is not an effort (%s)" % (effort, ", ".join(agents.EFFORTS)))
    if prompt is not None and (not prompt.strip() or prompt.lstrip().startswith("-")):
        raise ItmError("The prompt is a text that does not start with '-'.")
    if resume is not None and (resume.startswith("-") or not resume.strip()):
        raise ItmError("%r is not the id or the name of a Codex session" % (resume,))
    hooks = '[{hooks=[{type="command",command=%s,timeout=60}]}]' % toml_string(
        Codex.hook_line(root, manual=True))
    argv = []
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["-c", 'model_reasoning_effort="%s"' % effort]
    argv += ["--sandbox", "danger-full-access", "--ask-for-approval", "never",
             "--dangerously-bypass-hook-trust", "--enable", "hooks",
             "-c", "hooks.PreToolUse=%s" % hooks, "-c", "hooks.PermissionRequest=%s" % hooks,
             "-c", "mcp_servers={}", "-c", "agents=%s" % roles_value(root),
             "-c", "project_root_markers=[%s]" % toml_string(MANUAL_ROOT_MARKER),
             "-c", "projects={%s={trust_level=\"trusted\"}}" % toml_string(str(root))]
    for feature in DISABLED_FEATURES:
        argv += ["--disable", feature]
    if resume is not None:
        return [executable, "resume"] + argv + [resume] + ([prompt] if prompt else [])
    return [executable] + argv + ([prompt] if prompt else [])


# --- the screen --------------------------------------------------------------------

# The approval dialog: its question alone at the start of a line (with the
# border of the box), or its footer. Anywhere else it is text.
CODEX_PERMISSION = re.compile(
    "^[ \\t\u2502\u258c]*(?:Would you like to (?:run the following command|make the following edits)\\?"
    "|Press enter to confirm or esc to cancel)", re.MULTILINE)
# A turn running: the status line "Working (12s \u2022 esc to interrupt)", whatever
# its header says.
CODEX_WORKING = re.compile(r"\(\d+[smh][^)\n]*esc to interrupt\)", re.IGNORECASE)
# Terminals or subagents of its own in the background.
CODEX_BACKGROUND = re.compile(r"\b\d+ background (?:terminals?|agents?) running\b|\bWaiting for \d+ (?:background )?agents?\b",
                              re.IGNORECASE)
# The composer and the person's messages start with \u203a; the session's own
# messages with the bullet \u2022.
CODEX_BULLET = re.compile("^[ \\t]*\u2022", re.MULTILINE)
CODEX_PROMPT = re.compile("^[ \\t\u258c]*\u203a[ \\t]*\\S", re.MULTILINE)


def _waits_for_person(text, marks):
    """The last line for the person, at the start of a line (after the
    bullet), if nothing answered it: a new message of the session, or a
    message of the person (a prompt line with text that is not the last one:
    the last one is the composer, with its placeholder)."""
    line = re.compile("^[ \\t\u2022]*(?:%s)" % "|".join(re.escape(m) for m in marks), re.MULTILINE)
    last = None
    for last in line.finditer(text):
        pass
    if last is None:
        return False
    end = text.find("\n", last.end())
    if end < 0:
        return True
    if CODEX_BULLET.search(text, end + 1):
        return False
    prompts = list(CODEX_PROMPT.finditer(text, end + 1))
    return len(prompts) < 2


class Codex(agents.Adapter):
    name = "codex"
    # The default models of each level, overridable by ITM_AUTOPILOT_CODEX_<LEVEL>
    # and by the levels of catalog/models.tsv.
    models = {"small": "gpt-6-luna", "medium": "gpt-6.2-sol", "large": "gpt-6.3-astra"}
    watches = True
    # Its manual sessions open with this command, not with a settings file.
    manual_launcher = "itm codex"
    # The skills of Claude Code, where Codex reads a project's; the helper
    # agents go as roles on the command line (roles_value).
    helpers = (("claude/skills", ".agents/skills"),)

    def __init__(self, cfg=None, home=None):
        super().__init__(cfg)
        self.home = home
        # Its hook runs the same rules as Claude Code's.
        self.denials = tuple(name for name, _ in agents.PERMISSION_RULES)
        self.models = dict(self.models)
        own_models = []
        for level in agents.LEVELS:
            own = self.setting("ITM_AUTOPILOT_CODEX_%s" % level.upper())
            if own:
                self.models[level] = own
                own_models.append(level)
        self.own_models = tuple(own_models)
        self._ids, self._meta, self._bound = {}, {}, {}

    @property
    def executable(self):
        return self.setting("ITM_AUTOPILOT_CODEX_COMMAND", "codex")

    def hook_command(self, root):
        return self.hook_line(root)

    @staticmethod
    def hook_line(root, manual=False):
        """The hook, and exit code 2 with a reason if it fails to run at all
        (the interpreter, the package, a crash): Codex blocks the call on 2,
        so a hook that breaks denies instead of letting the call through."""
        line = agents._shell_line([agents._portable(sys.executable), "-m", "issue_to_merge", "autopilot",
                                   "permission", "--agent", "codex", "--root",
                                   agents._portable(Path(root).resolve())] + (["--manual"] if manual else []))
        if sys.platform.startswith("win"):
            return line + " || (echo the permission hook of the autopilot failed: denied 1>&2 & exit /b 2)"
        return line + " || { echo 'the permission hook of the autopilot failed: denied' >&2; exit 2; }"

    def hooks_value(self, root):
        """The hook as a TOML value for -c: one handler with no matcher, so it
        runs on every tool call."""
        return '[{hooks=[{type="command",command=%s,timeout=60}]}]' % toml_string(self.hook_command(root))

    def not_launchable(self, root, launcher=None):
        """A work folder with a project layer (.codex/) of Codex: the trust
        bypass would run any hook it brings, unreviewed. The headless
        launcher: the interactive Codex needs a terminal."""
        found = project_layers(root)
        if found:
            return ("Codex would read the project configuration of %s, and with the trust bypassed for the hook of "
                    "itm it would run any hook it brings; take it out of the work folder and the folders above it up "
                    "to the one with .git" % ", ".join(map(str, found)))
        found = skill_layers(root, root)
        if found:
            return "%s of the folders above the work folder up to the one with .git" % _skills_refusal(found)
        if launcher == "headless":
            return ("the interactive Codex needs a terminal and the headless launcher gives it none; use tmux or "
                    "command (ITM_AUTOPILOT_LAUNCHER)")
        return None

    def prepare(self, root):
        """The hook goes on the command line; the helpers are written: the
        skills in .agents/skills/ of the work folder and the roles of the
        helper agents (prepare_helpers). It refuses what not_launchable
        refuses (a resume goes through here too)."""
        reason = self.not_launchable(root)
        if reason:
            raise ItmError("%s: nothing is launched." % reason)
        prepare_helpers(root, self.cfg, self.models)
        return None

    def options(self, root, model, effort):
        if not isinstance(model, str) or not agents._MODEL_RE.match(model):
            raise ItmError("%r is not a model name" % (model,))
        if effort not in agents.EFFORTS:
            raise ItmError("%r is not an effort (%s)" % (effort, ", ".join(agents.EFFORTS)))
        hooks = self.hooks_value(root)
        argv = ["--model", model, "-c", 'model_reasoning_effort="%s"' % effort,
                "--sandbox", "danger-full-access", "--ask-for-approval", "never",
                "--dangerously-bypass-hook-trust",
                # The hooks on even if the person's configuration turns them
                # off (features.hooks=false): without them there is no gate.
                "--enable", "hooks",
                "-c", "hooks.PreToolUse=%s" % hooks, "-c", "hooks.PermissionRequest=%s" % hooks,
                "-c", "mcp_servers={}",
                # The helper agents, written by prepare().
                "-c", "agents=%s" % roles_value(root),
                # The project layers are the ones prepare() checked.
                "-c", "project_root_markers=[%s]" % toml_string(ROOT_MARKER),
                # The work folder trusted for this run only: the interactive
                # Codex would otherwise stop asking the person.
                "-c", "projects={%s={trust_level=\"trusted\"}}" % toml_string(str(Path(root).resolve()))]
        for feature in DISABLED_FEATURES:
            argv += ["--disable", feature]
        return argv

    def command(self, root, session_id, prompt, model, effort, resume=False):
        if not isinstance(session_id, str) or not agents.UUID_RE.match(session_id):
            raise ItmError("The id of a session is a UUID: %r." % session_id)
        if not isinstance(prompt, str) or not prompt.strip() or prompt.lstrip().startswith("-"):
            raise ItmError("The prompt of a session is a text that does not start with '-'.")
        options = self.options(root, model, effort)
        if resume:
            codex_id = self.codex_id(session_id)
            if codex_id is None:
                raise ItmError("the Codex session of %s is not among its rollouts (%s): it cannot be resumed"
                               % (session_id, self.home_folder() / "sessions"))
            return [self.executable, "resume"] + options + [codex_id, prompt]
        # The tag goes last: the prompt is still the task.
        return [self.executable] + options + [prompt + "\n\n" + TAG % session_id]

    def home_folder(self):
        return self.home or codex_home()

    def meta(self, path):
        """meta(path), read once: the first line of a rollout never changes."""
        key = str(path)
        if key in self._meta:
            return self._meta[key]
        found = meta(path)
        if found is not None:
            # A rollout just created may not have its first line yet: read again next time.
            self._meta[key] = found
        return found

    def agent_id(self, session_id):
        found = self._ids.get(session_id)
        return found[0] if found else None

    def bind(self, session_id, agent_id):
        if self._bound.get(session_id) != agent_id:
            self._bound[session_id] = agent_id
            self._ids.pop(session_id, None)

    def resume_blocked(self, session_id):
        """Which session is the one launched is not known (a fork, before
        the session was bound): asked before the resume is spent, so a pass
        after the person removes the fork can still resume it."""
        try:
            self.codex_id(session_id)
        except ItmError as error:
            return str(error)
        return None

    def codex_id(self, session_id):
        """The id Codex gave the session with the tag of session_id, or None.

        Bound (bind(), from the record): that id, and no other. Not bound yet:
        the one rollout of a session of its own whose first task carries the
        tag. A fork copies the first task into a session with another id:
        with more than one, the session is not taken for any of them (an
        ItmError, failing closed), and once bound a later fork is never
        followed, costed or resumed."""
        if session_id in self._ids:
            return self._ids[session_id][0]
        bound = self._bound.get(session_id)
        found, first = set(), {}
        for path in rollouts(self.home_folder()):
            ids = self.meta(path)
            if ids is None:
                continue
            if bound is None and ids[0] == ids[1] and tagged(path, session_id):
                found.add(ids[0])
            # A resume may copy the first task into a rollout of its own: the
            # session starts at the oldest rollout with its id, read once (its
            # first line only) and then the bound of files().
            for one in set(ids):
                first[one] = path.name
        if bound is not None:
            found = {bound} if bound in first else set()
        if len(found) > 1:
            raise ItmError("%d Codex sessions carry the tag of %s (%s): one is a fork, and itm does not tell which "
                           "is the session it launched" % (len(found), session_id, ", ".join(sorted(found))))
        if not found:
            return None
        codex_id = found.pop()
        self._ids[session_id] = (codex_id, first[codex_id])
        return codex_id

    def files(self, session_id):
        """The rollouts of the session: its own and its subagents'; a resumed
        one may add another with the same id. Only those named from its own
        on (the name starts with the time): an older one is never opened."""
        codex_id = self.codex_id(session_id)
        if codex_id is None:
            return []
        first = self._ids[session_id][1]
        found = []
        for path in rollouts(self.home_folder()):
            if path.name < first:
                break  # newest first: the rest are older than the session
            ids = self.meta(path)
            if ids is not None and codex_id in ids:
                found.append(path)
        return found

    def cost(self, session_id):
        """Tokens per model, from the token_usage_record lines (each response
        once, even if a resume copied it). Codex records no price: cost_usd is
        None, and the history and the summary show only the tokens."""
        files = self.files(session_id)
        if not files:
            return None
        models, seen = {}, set()
        for path in files:
            for entry in _lines(path):
                payload = entry.get("payload") if entry.get("type") == "token_usage_record" else None
                if not isinstance(payload, dict) or not isinstance(payload.get("usage"), dict):
                    continue
                # A copied line keeps its response id, or its turn and time.
                key = payload.get("response_id") or (payload.get("turn_id"), entry.get("timestamp"),
                                                     json.dumps(payload["usage"], sort_keys=True))
                if key in seen:
                    continue
                seen.add(key)
                usage = payload["usage"]
                number = {name: value if isinstance(value, int) and not isinstance(value, bool) else 0
                          for name, value in usage.items()}
                cached = number.get("cached_input_tokens", 0)
                written = number.get("cache_write_input_tokens", 0)
                counts = models.setdefault(payload.get("model") or "?", {
                    "input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
                    "output_tokens": 0})
                counts["input_tokens"] += max(0, number.get("input_tokens", 0) - cached - written)
                counts["cache_creation_input_tokens"] += written
                counts["cache_read_input_tokens"] += cached
                counts["output_tokens"] += number.get("output_tokens", 0)
        total = sum(sum(counts.values()) for counts in models.values())
        return {"models": models, "tokens": total, "cost_usd": None}

    def activity(self, session_id):
        """The turn ended when the last turn event of its own rollout is
        task_complete (not task_started); the last activity is when a rollout
        of the session was last written."""
        files = self.files(session_id)
        own = [path for path in files if self.meta(path) == (self.codex_id(session_id),) * 2]
        if not own:
            return None
        try:
            last = max(path.stat().st_mtime for path in files)
        except OSError:
            return None
        ended = False
        for entry in _lines(sorted(own, key=lambda path: path.name)[-1]):
            payload = entry.get("payload") if entry.get("type") == "event_msg" else None
            kind = payload.get("type") if isinstance(payload, dict) else None
            if kind == "task_started":
                ended = False
            elif kind in ("task_complete", "turn_aborted"):
                ended = kind == "task_complete"
        return ended, last

    def turns(self, session_id):
        """From its own rollouts: task_started and task_complete, which
        carries the last message."""
        own = [path for path in self.files(session_id) if self.meta(path) == (self.codex_id(session_id),) * 2]
        if not own:
            return None
        found, start = {}, None
        for path in sorted(own, key=lambda path: path.name):
            for entry in _lines(path):
                payload = entry.get("payload") if entry.get("type") == "event_msg" else None
                kind = payload.get("type") if isinstance(payload, dict) else None
                at = stops.epoch(entry.get("timestamp"))
                if at is None:
                    continue
                if kind == "task_started":
                    start = at
                    found[start] = (start, None, "")
                elif kind == "task_complete" and start is not None:
                    # By its start: a resumed rollout may copy the turns before it.
                    found[start] = (start, at, payload.get("last_agent_message") or "")
                    start = None
        return [found[key] for key in sorted(found)]

    def budget(self, state_dir=None):
        """Codex has no call that reads the week's usage before launching: with
        ITM_AUTOPILOT_WEEKLY_CAP set, nothing launches (fail closed)."""
        if not self.setting("ITM_AUTOPILOT_WEEKLY_CAP").strip():
            return None
        return False, ("ITM_AUTOPILOT_WEEKLY_CAP is not read for Codex: nothing is launched; take it out of the "
                       "configuration to launch Codex sessions without a weekly cap")

    def screen(self, text):
        if not isinstance(text, str) or not text.strip():
            return None
        if CODEX_PERMISSION.search(text):
            return agents.SCREEN_PERMISSION
        if CODEX_WORKING.search(text):
            return agents.SCREEN_WORKING
        return agents.SCREEN_PERSON

    def manual_notes(self):
        return [
            "a manual Codex session is protected only when it is opened with `itm codex` (in the work folder or "
            "any folder inside it): the itm hook on every tool call, no approvals, no connectors, the AGENTS.md "
            "of the work folder, the skills of .agents/skills/ and the helper agents as roles of subagents; a bare "
            "`codex` gets none of that",
        ]

    def watch(self, text, marks=(agents.PERSON_MARK,)):
        """The same order as Claude Code: the approval dialog, a turn running,
        the line for the person not answered, terminals or agents of its own,
        idle."""
        if not isinstance(text, str):
            return None
        if CODEX_PERMISSION.search(text):
            return agents.WATCH_PERMISSION
        if CODEX_WORKING.search(text):
            return agents.WATCH_WORKING
        if _waits_for_person(text, marks):
            return agents.WATCH_PERSON
        if CODEX_BACKGROUND.search(text):
            return agents.WATCH_OWN
        return agents.WATCH_IDLE


# Registered here, so importing either module first works (agents.py imports
# this one at its end).
agents.ADAPTERS["codex"] = Codex
