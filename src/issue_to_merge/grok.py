"""The Grok Build adapter (agents.Adapter): launch, resume and follow Grok
Build sessions (the `grok` CLI) with the guarantees of a Claude Code session,
with any model Grok lists (grok-..., claude-..., gpt-..., gemini-...,
muse-...: the names go to Grok as they are).

A session is the interactive Grok started in the work folder with a home of
its own, GROK_HOME=<work folder>/.itm/autopilot/grok-home (environment()),
signed in with the person's login: GROK_AUTH_PATH names the auth.json of the
person's Grok home, which itm never reads. That home is itm's: its
config.toml, its trusted folders and its sessions; the person's own Grok
configuration (its plugins, MCP servers and memory) is not loaded. The
person's user-level Claude hooks, which Grok reads through its Claude
compatibility, still run, as in a Claude Code session.

Grok's own rules, on the command line:

  --permission-mode dontAsk
  --allow Bash, Read, Grep, Task, WebFetch, WebSearch
  --allow Edit(<root>/repos/**), Edit(<temporary folder>/**)
                                       the only places a file tool edits
  --deny Bash(gh:*), curl, wget, terraform plan and apply (agents.DENY_RULES)
  --deny mcp__*                        no MCP tool
  --deny Read(<the person's auth.json>)
  --rules <the model of each helper agent>
                                       the helper agents of .claude/agents/
                                       name a Claude Code model, which a Grok
                                       plan may not include: the session
                                       spawns each with the model of its
                                       level (reader_rules)

gh, curl and wget are denied by those rules alone (by path or inside bash -c
too). The rest of the gate is the permission hook, `itm autopilot permission
--agent grok`, in the config.toml of its home, on every tool call and with
failClosed: a hook that cannot start, crashes or runs out of time denies the
call (Grok lets the call through for any other hook that fails). It denies
with the rules of agents.PERMISSION_RULES, the extra denials of the work
folder included. In a terminal, dontAsk asks before an edit no allow rule
approves instead of refusing it: the hook is what refuses an edit outside
repos/.

Before a launch or a resume, `grok inspect --json` in the work folder, with
that home, has to show no MCP server, no plugin enabled (the home's
config.toml disables every plugin Grok finds), the hook of itm, and no hook,
configuration layer or permission rule of the project that loosens the gate.
The hook stays on: the home's disabled-hooks (the hooks turned off in /hooks,
which grok inspect does not show) is deleted before every launch, and a
policy that keeps only managed hooks is refused. Every Claude settings file
Grok can read (the user's, the managed one, and the .claude/ of the work
folder and of each folder above it) has no allow rule that loosens the gate
and no defaultMode that approves by itself (bypassPermissions); no agent
definition declares MCP servers, hooks or a permission mode that loosens it;
the account's managed MCP connectors and their gateway tools are off; and
the variables of Grok that change its configuration, trust, hooks or
permissions are pinned for the check and the session alike (SESSION_ENV).

What it does not do (docs/autopilot.md): the catch-up figures, the classifier
of itm merge, and the headless launcher (the interactive Grok needs a
terminal).
"""
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import agents, codex, helpers
from .base import ItmError

HOME = agents.STATE_DIR / "grok-home"
HOOK_TIMEOUT = 60  # seconds
# The hooks of a manual session in .claude/settings.json, as grok inspect names them.
MANUAL_HOOK_COMMANDS = tuple(handler["command"] for _, _, handler in agents.MANUAL_HOOKS)
# The plugins itm turned off in the session's home, kept between launches.
DISABLED = "disabled-plugins.json"

# The tools a session is allowed without asking: everything but an edit,
# which goes by its path (edit_allows), and the MCP tools, denied.
ALLOWED_TOOLS = ("Bash", "Read", "Grep", "Task", "WebFetch", "WebSearch")
CONNECTORS_RULE = "mcp__*"
# The rule names Grok gives to file edits: an allow of one of them, or of
# every tool, loosens the gate unless it names a path inside repos/ or the
# temporary folder.
EDIT_RULES = ("edit", "write", "multiedit", "notebookedit", "editnotebook", "search_replace", "strreplace",
              "hashline_edit", "delete", "delete_file", "edit_file", "write_file")
# The kind grok inspect writes after the path of a source of permission rules.
SOURCE_KIND = re.compile(r" \([A-Za-z _-]+\)$")
# The hooks turned off in /hooks, kept in the home between launches: Grok
# skips each one it names (and every hook outside managed policy if it cannot
# read it), and grok inspect does not say so. Deleted before every launch.
DISABLED_HOOKS = "disabled-hooks"
# The Claude settings files Grok reads in each .claude/ folder.
CLAUDE_SETTINGS = ("settings.json", "settings.local.json")
MANAGED_SETTINGS = {"darwin": "/Library/Application Support/ClaudeCode/managed-settings.json",
                    "win32": "C:\\Program Files\\ClaudeCode\\managed-settings.json"}
# The modes a settings file or an agent may set: the command line's dontAsk
# overrides them. Any other (bypassPermissions adds an allow rule for every
# tool; acceptEdits approves edits) or a value that is not one of these is
# refused.
SAFE_MODES = ("default", "dontAsk", "plan", "auto")
# What an agent definition may not declare: its own MCP servers or hooks.
AGENT_KEYS = ("mcpservers", "hooks")
# The variables of Grok that change its configuration, its trust, its hooks,
# its permissions or its connectors: the session gets these values whatever
# the launcher's terminal has, and the check runs with them and without any
# other GROK_ variable of the pass. Empty is "not set" for Grok.
SESSION_ENV = {
    "GROK_CONFIG": "", "GROK_CONFIG_PATH": "",           # configuration overlays
    "GROK_FOLDER_TRUST": "", "GROK_AGENT": "",
    "GROK_WORKFLOWS": "0", "GROK_MEMORY": "0",           # their code could call any tool
    "GROK_CLAUDE_MCPS_ENABLED": "0", "GROK_CURSOR_MCPS_ENABLED": "0", "GROK_CODEX_MCPS_ENABLED": "0",
    "GROK_MANAGED_MCPS_ENABLED": "0", "GROK_MANAGED_MCP_GATEWAY_TOOLS_ENABLED": "0",
    "GROK_MANAGED_MCP_ALLOW_EXTERNAL_AUTH": "0",
    "GROK_CURSOR_HOOK_ENTRIES": "0", "GROK_CURSOR_PROJECT_POLICY": "0",
    "GROK_REMEMBER_TOOL_APPROVALS": "0", "GROK_WORKTREE_INHERITS_MAIN_APPROVALS": "0",
    "GROK_REMOTE_CONTROL_ALWAYS_APPROVE": "0", "GROK_AUTO_PERMISSION_MODE": "0",
    "GROK_DEFAULT_SELECTED_PERMISSION": "allow_once", "GROK_WORKFLOWS_RUNTIME": "",
}


def person_home(environ=None):
    """The person's Grok home: GROK_HOME of the environment the pass runs
    in, or ~/.grok."""
    environ = os.environ if environ is None else environ
    own = environ.get("GROK_HOME")
    return Path(os.path.expanduser(own)) if own else Path(os.path.expanduser("~")) / ".grok"


def auth_path(environ=None):
    """Where the person's login is: GROK_AUTH_PATH, or the auth.json of the
    person's Grok home. Only the path goes to the session; itm never opens
    the file."""
    environ = os.environ if environ is None else environ
    own = environ.get("GROK_AUTH_PATH")
    return Path(os.path.expanduser(own)) if own else person_home(environ) / "auth.json"


def reader_rules(models):
    """The rule, appended to the system prompt of a session, that names the
    model of each helper agent: the Grok model of the level its definition
    names (helpers.readers())."""
    return ("The helper agents of the work folder (.claude/agents/) name a Claude Code model in their definition: "
            "when you spawn one, pass the model of its level instead: %s."
            % ", ".join("%s with model %s" % (reader.name, models[reader.level]) for reader in helpers.readers()))


def _pairs(argv):
    """(option, value) of each option of a command line that takes one."""
    found = []
    for index, word in enumerate(argv[:-1]):
        if word in ("--permission-mode", "--allow", "--deny"):
            found.append((word, argv[index + 1]))
    return found


def _rule_tool(rule):
    """(tool, pattern or None) of a permission rule."""
    found = re.match(r"^\s*([^()\s]+)\s*(?:\((.*)\))?\s*$", rule or "", re.S)
    if not found:
        return rule, None
    return found.group(1), found.group(2)


def _real(path):
    """A path Grok reports, resolved like the work folder (a link, /var on
    macOS): anything else as it is."""
    return os.path.realpath(path) if isinstance(path, str) and path else path


def claude_settings_files(root, listed=(), managed=None, environ=None):
    """Every Claude settings file Grok can read for a session in the work
    folder, whatever grok inspect lists (one "(settings)" source stands for
    several files): those listed and their neighbours in the same .claude/,
    the user's (CLAUDE_CONFIG_DIR, or ~/.claude), the managed one, and the
    .claude/ of the work folder and of each folder above it. Only the ones
    that exist."""
    environ = os.environ if environ is None else environ
    folders = []
    for path in listed:
        folders.append(Path(path).parent)
    # Both: ~/.claude, and CLAUDE_CONFIG_DIR if it is set (whether Grok reads
    # it or not).
    folders.append(Path(os.path.expanduser("~")) / ".claude")
    own = environ.get("CLAUDE_CONFIG_DIR")
    if own:
        folders.append(Path(os.path.expanduser(own)))
    folder = Path(root).resolve()
    while True:
        folders.append(folder / ".claude")
        if folder.parent == folder:
            break
        folder = folder.parent
    found = [str(path) for path in listed]
    for folder in folders:
        found += [str(folder / name) for name in CLAUDE_SETTINGS]
    # The managed one grok inspect names, and the platform's: both.
    if isinstance(managed, str) and managed:
        found.append(managed)
    found.append(MANAGED_SETTINGS.get(sys.platform, "/etc/claude-code/managed-settings.json"))
    return [path for path in dict.fromkeys(_real(path) for path in found) if os.path.lexists(path)]


def frontmatter(text):
    """The top-level keys of the YAML frontmatter of an agent definition, as
    {key in lower case without - or _: its value as written}, or None if the
    frontmatter does not close."""
    lines = text.lstrip("\ufeff").splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines or lines[0].strip() != "---":
        return {}
    keys = {}
    for line in lines[1:]:
        # Only an unindented --- closes it: an indented one is inside a block.
        if line.rstrip() == "---":
            return keys
        found = re.match(r"^([^\s:#][^:]*):(.*)$", line)
        if found:
            name = re.sub(r"[-_\s]", "", found.group(1)).strip("\"'").lower()
            keys[name] = found.group(2).strip().strip("\"'")
    return None


def edit_folders(root):
    """The folders a session edits: repos/ of the work folder and the
    temporary folder, unless the temporary folder holds the work folder (or
    the other way round): then allowing it would allow the whole work
    folder, and only repos/ is allowed."""
    root = Path(root).resolve()
    temporary = Path(tempfile.gettempdir()).resolve()
    if agents._inside(str(root), temporary) or agents._inside(str(temporary), root):
        return (root / "repos",)
    return (root / "repos", temporary)


def _inside_allowed(pattern, root):
    """Whether an edit allow names only paths inside repos/ of the work folder
    or the temporary folder: an absolute pattern whose folder ahead of the
    first wildcard is one of them, or inside one."""
    if not pattern or not os.path.isabs(pattern):
        return False
    parts = re.split(r"[*?\[{]", pattern, maxsplit=1)
    fixed = parts[0]
    if len(parts) > 1 and not fixed.endswith(("/", "\\")):
        # repos*/** names repos-old/ too: only the folder before it counts.
        fixed = os.path.dirname(fixed)
    fixed = fixed.rstrip("/\\") or "/"
    if ".." in Path(fixed).parts:
        return False
    return any(agents._inside(fixed, folder) for folder in edit_folders(root))


def loosens(rule, root):
    """Whether an allow rule would let a session edit outside repos/ and the
    temporary folder, or call an MCP tool: every tool, an edit rule without a
    path inside them, or an MCP rule."""
    tool, pattern = _rule_tool(rule)
    if tool == "*" or tool.lower().startswith("mcp") or tool == "MCPTool":
        return True
    if tool.lower() in EDIT_RULES:
        return not _inside_allowed(pattern, root)
    return False


def enforced(argv, handler, root):
    """The rules of agents.PERMISSION_RULES the command line and the hook
    handler enforce, in their order. Grok itself enforces gh/curl/wget and
    terraform (deny rules) and the connectors (the mcp__* deny rule), the
    last two together with the hook; the hook with failClosed enforces the
    work folder (in a terminal, dontAsk asks before an edit outside the allow rules instead of refusing it, so
    the hook refuses it, as long as no allow rule opens it) and the rest:
    if the hook cannot start, Grok refuses the call."""
    pairs = _pairs(argv)
    modes = [value for option, value in pairs if option == "--permission-mode"]
    denies = {value for option, value in pairs if option == "--deny"}
    allows = [value for option, value in pairs if option == "--allow"]
    hook = isinstance(handler, dict) and handler.get("failClosed") is True and bool(handler.get("command"))
    found = set()
    if {"Bash(gh:*)", "Bash(curl:*)", "Bash(wget:*)"} <= denies:
        found.add("gh-curl-wget")
    if hook:
        found.update(("unreadable", "extra"))
        # Grok's rules deny the plain terraform plan/apply and the mcp__
        # tools; the hook also reads terraform -chdir=... and the MCP
        # dispatchers: both are needed.
        if {"Bash(terraform plan:*)", "Bash(terraform apply:*)"} <= denies:
            found.add("infrastructure")
        if CONNECTORS_RULE in denies:
            found.add("connectors")
        if modes == ["dontAsk"] and not any(loosens(rule, root) for rule in allows):
            found.add("work-folder")
    return tuple(name for name, _ in agents.PERMISSION_RULES if name in found)


# --- the permission hook -----------------------------------------------------------

# The shell tools of Grok (its own names, the daemon route's and Claude's).
SHELL_TOOLS = ("run_terminal_command", "run_terminal_cmd", "Shell", "Bash", "terminal", "bg_terminal")
# The file tools that write: each names its file under one of FILE_KEYS.
EDIT_TOOLS = ("write", "search_replace", "hashline_edit", "StrReplace", "Write", "Edit", "MultiEdit",
              "EditNotebook", "NotebookEdit", "Delete", "delete_file", "edit", "edit_file", "write_file")
FILE_KEYS = ("file_path", "path", "target_file", "target_notebook", "notebook_path", "filePath")
# The tools that reach MCP servers through a dispatcher, and those that run
# code which could call any tool: denied.
MCP_TOOLS = ("use_tool", "search_tool", "CallMcpTool", "GetMcpTools", "FetchMcpResource", "ListMcpResources")
CODE_TOOLS = ("Execute", "execute", "workflow")
COMMAND_KEYS = ("command", "cmd", "script", "argv", "input", "chars")
# The tools that only read: any other tool that names a path is taken as an
# edit of each path it names.
READ_TOOLS = ("read_file", "list_dir", "grep", "glob", "Read", "Grep", "Glob", "LS", "ReadFile", "view_image",
              "codebase_search", "file_search")
PATH_KEYS = FILE_KEYS + ("paths", "files", "source", "destination", "new_path", "old_path", "target", "targets")


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(word, str) for word in value):
        return " ".join(value)
    return None


def _field(request, snake, camel):
    return request[snake] if snake in request else request.get(camel)


def _paths(data, keys):
    """Every path a tool input names under those keys, lists included."""
    paths = []
    for key in keys if isinstance(data, dict) else ():
        if key in data:
            value = data[key]
            paths.extend(value if isinstance(value, list) else [value])
    return paths


def requests_of(request):
    """The Grok hook input (it carries both the snake_case and the camelCase
    fields) as the requests the rules of agents.py read: a shell call is one
    Bash request; a file edit, one Edit request per path it names (its
    resolvedPath too); an MCP tool an mcp__ one. A tool that runs code, an
    input Grok cut short, and a request without a tool are denied as
    unreadable."""
    tool = _field(request, "tool_name", "toolName")
    tool = tool if isinstance(tool, str) else ""
    data = _field(request, "tool_input", "toolInput")
    cwd = request.get("cwd") if isinstance(request.get("cwd"), str) else ""
    base = {"cwd": cwd} if cwd else {}
    unreadable = [dict(base, tool_name="Bash", tool_input={"command": None})]
    if not tool or tool in CODE_TOOLS or _field(request, "tool_input_truncated", "toolInputTruncated"):
        return unreadable
    if tool.startswith("mcp__") or "__" in tool or tool in MCP_TOOLS:
        return [dict(base, tool_name=tool if tool.startswith("mcp__") else "mcp__" + tool,
                     tool_input=data if isinstance(data, dict) else {})]
    if tool in EDIT_TOOLS:
        paths = _paths(data, PATH_KEYS)
        resolved = _field(request, "resolved_path", "resolvedPath")
        if resolved is not None:
            paths.append(resolved)
        if not paths or not all(isinstance(path, str) and path for path in paths):
            return [dict(base, tool_name="Edit", tool_input={"file_path": {"unnamed": True}})]
        return [dict(base, tool_name="Edit", tool_input={"file_path": path}) for path in dict.fromkeys(paths)]
    if tool in SHELL_TOOLS:
        command = None
        if isinstance(data, dict):
            command = next((_text(data[key]) for key in COMMAND_KEYS if key in data), None)
        return [dict(base, tool_name="Bash", tool_input={"command": command})]
    data = data if isinstance(data, dict) else {}
    for key in COMMAND_KEYS:
        if key in data:
            return [dict(base, tool_name="Bash", tool_input={"command": _text(data[key])})]
    if tool not in READ_TOOLS:
        # Another tool that names a path (a move, a copy, a patch): an edit of
        # each one.
        paths = _paths(data, PATH_KEYS)
        if paths:
            if not all(isinstance(path, str) and path for path in paths):
                return [dict(base, tool_name="Edit", tool_input={"file_path": {"unnamed": True}})]
            return [dict(base, tool_name="Edit", tool_input={"file_path": path}) for path in dict.fromkeys(paths)]
    return [dict(base, tool_name=tool, tool_input=data)]


def decide(request, root, session):
    """The decision of the Grok hook: a deny with the first rule of
    agents.PERMISSION_RULES that denies, or {} (no opinion: Grok's own rules
    still decide). The hook is only in the home of an autopilot session:
    without the marker it still decides (session (`?`, 0))."""
    if not isinstance(request, dict):
        return _deny("The permission hook of the autopilot could not read the request: denied.")
    for each in requests_of(request):
        answer = agents.decide_permission(each, root, session or ("?", 0))
        decision = (answer.get("hookSpecificOutput") or {}).get("decision") or {}
        if decision.get("behavior") != "allow":
            return _deny(decision.get("message") or "The permission hook of the autopilot denied it.")
    return {}


def _deny(message):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": message}}


# --- the screen --------------------------------------------------------------------

# The approval card: its numbered options, or its footer.
GROK_PERMISSION = re.compile(
    "^[ \\t\u2503\u2502]*\\d+[ \\t]+\\([\u25cb\u25cf]\\)[ \\t]+(?:Yes, proceed|No, reject)\\b"
    "|^[ \\t]*\\d+/\\d+:select\\b", re.MULTILINE)
# A card that asks the person something else (a model the plan does not
# include, a question): its footer, or numbered options.
GROK_QUESTION = re.compile("^[ \\t]*Tab:next answer\\b|Enter:submit[ \\t]*$"
                           "|^[ \\t\u2503\u2502]*\\d+[ \\t]+\\([\u25cb\u25cf]\\)[ \\t]+\\S", re.MULTILINE)
# A turn running: the status row with its spinner, the step and its counter,
# or the [stop] button at its end.
GROK_WORKING = re.compile(
    "\\[stop\\][ \\t]*$"
    "|^[ \\t]*[\u2800-\u28ff\u25c6][ \\t]+\\S[^\\n]*\u2026[ \\t]+\\d+(?:\\.\\d+)?[smh]\\b",
    re.MULTILINE)
# Work of its own in the background: "◎  1 command · 2 monitors still running".
GROK_BACKGROUND = re.compile(r"\b\d+ (?:commands?|monitors?|loops?|subagents?)\b[^\n]*\bstill running\b",
                             re.IGNORECASE)
# What answers the line for the person: a message of the person (the prompt
# row in the conversation; the composer's starts with the border of its box)
# or a new step of the session.
GROK_ANSWERED = re.compile("^[ \\t]*(?:\u276f[ \\t]*\\S|[\u25c6\u25c8])", re.MULTILINE)


def _waits_for_person(text, marks):
    line = re.compile("^[ \\t]*(?:%s)" % "|".join(re.escape(m) for m in marks), re.MULTILINE)
    last = None
    for last in line.finditer(text):
        pass
    if last is None:
        return False
    end = text.find("\n", last.end())
    return end < 0 or not GROK_ANSWERED.search(text, end + 1)


class Grok(agents.Adapter):
    name = "grok"
    # Grok reads the agents and skills of .claude/: the helpers of Claude Code.
    helpers = (("claude", ".claude"),)
    # The default models of each level, overridable by ITM_AUTOPILOT_GROK_<LEVEL>
    # and by the levels of catalog/models.tsv; any model `grok models` lists.
    # Full ids on purpose: Grok takes the alias `opus`, but it stayed on the
    # previous Opus after a release (checked with grok 2.0.21).
    models = {"small": "grok-4.6", "medium": "grok-4.7", "large": "claude-opus-5-6"}
    watches = True

    def __init__(self, cfg=None, run=subprocess.run):
        super().__init__(cfg)
        self.run = run
        # The work folder: from the configuration, or from the first prepare()
        # or command(). The session's home is inside it.
        root = getattr(cfg, "root", None)
        self.root = Path(root).resolve() if root is not None else None
        self.models = dict(self.models)
        own_models = []
        for level in agents.LEVELS:
            own = self.setting("ITM_AUTOPILOT_GROK_%s" % level.upper())
            if own:
                self.models[level] = own
                own_models.append(level)
        self.own_models = tuple(own_models)
        # What its gate denies, read from the command line and the hook it
        # builds (for a sample work folder: only the paths change).
        sample = Path(tempfile.gettempdir()).resolve() / "itm-work-folder"
        self.denials = enforced(self.options(sample, "grok-4.7", "medium"), self.hook_handler(sample), sample)

    @property
    def executable(self):
        return self.setting("ITM_AUTOPILOT_GROK_COMMAND", "grok")

    @staticmethod
    def home_folder(root):
        return Path(root) / HOME

    def hook_handler(self, root):
        """The hook as one program with its arguments (no shell), failClosed:
        this same Python, isolated (-I), so a module the session leaves in
        the work folder does not take the place of the package."""
        from . import launchers
        argv = launchers.itm_argv("autopilot", "permission", "--agent", "grok", "--root",
                                  agents._portable(Path(root).resolve()))
        return {"type": "command", "command": agents._portable(argv[0]), "args": argv[1:],
                "failClosed": True, "timeout": HOOK_TIMEOUT}

    def config_text(self, root, disabled=()):
        """The config.toml of the session's home."""
        handler = self.hook_handler(root)
        fields = ", ".join([
            "type = %s" % codex.toml_string(handler["type"]),
            "command = %s" % codex.toml_string(handler["command"]),
            "args = [%s]" % ", ".join(codex.toml_string(arg) for arg in handler["args"]),
            "failClosed = true", "timeout = %d" % handler["timeout"]])
        return "\n".join([
            "# Written by issue-to-merge before each launch of a Grok Build session of the autopilot:",
            "# any change here is replaced.",
            "[cli]", "auto_update = false", "",
            "[compat.claude]", "mcps = false", "",
            "[compat.cursor]", "mcps = false", "",
            "[managed_mcps]", "enabled = false", "gateway_tools_enabled = false", "allow_external_auth = false", "",
            "[plugins]", "disabled = [%s]" % ", ".join(codex.toml_string(name) for name in disabled), "",
            "[[hooks.PreToolUse]]", "hooks = [{ %s }]" % fields, ""])

    def environment(self):
        """The home of the session and the person's login (a path), and the
        variables of SESSION_ENV pinned: no configuration overlay, no
        background workflows (their code could call any tool), no memory, no
        MCP servers of the compatibility nor of the account, no Cursor hook
        entries or project policy, no remembered approvals. Any other GROK_
        variable of the pass goes empty: the session sees what the check saw."""
        if self.root is None:
            raise ItmError("the Grok session has no work folder yet: prepare() first")
        env = {key: "" for key in os.environ if key.upper().startswith("GROK_")}
        env.update(SESSION_ENV)
        env.update(GROK_HOME=str(self.home_folder(self.root).resolve()), GROK_AUTH_PATH=str(auth_path()))
        return env

    def _env(self):
        """The environment of a grok the pass runs: the pass's, with the
        session's GROK_ variables (environment()) over it."""
        # environment() covers every GROK_ variable of the pass.
        return dict(os.environ, **self.environment())

    def _write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        if os.path.lexists(str(temporary)):
            os.unlink(str(temporary))
        with open(str(temporary), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(str(temporary), str(path))

    def _inspect(self, root):
        """`grok inspect --json` in the work folder with the session's home."""
        env = self._env()
        try:
            done = self.run([self.executable, "inspect", "--json"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, timeout=120, cwd=str(root), env=env)
        except (OSError, subprocess.SubprocessError) as error:
            raise ItmError("grok inspect could not run (%s)" % error)
        output = done.stdout.decode("utf-8", "replace") if isinstance(done.stdout, bytes) else (done.stdout or "")
        try:
            data = json.loads(output)
        except ValueError:
            data = None
        if done.returncode != 0 or not isinstance(data, dict):
            raise ItmError("grok inspect did not answer what it finds in the work folder (exit code %s)"
                           % done.returncode)
        return data

    def check(self, root):
        """Write the session's home and check what Grok loads with it, failing
        closed: None, or why no session is launched."""
        root = Path(root).resolve()
        self.root = root
        home = self.home_folder(root)
        try:
            # A hook turned off in /hooks (or by a session through the shell)
            # stays off for every later session: deleted before each one.
            self._forget_disabled_hooks(home)
            self._write(home / "trusted_folders.toml", "[folders.%s]\ntrusted = true\ndecided_at = %d\n"
                        % (codex.toml_string(str(root)), int(time.time())))
            # The plugins turned off before stay off: sessions that run share
            # this home, and never see them on between two writes.
            disabled = self._disabled(home)
            self._write(home / "config.toml", self.config_text(root, disabled))
            data = self._inspect(root)
            plugins = [plugin.get("name") for plugin in data.get("plugins") or ()
                       if isinstance(plugin, dict) and plugin.get("enabled") is not False]
            if plugins:
                if not all(isinstance(name, str) and name for name in plugins):
                    return "grok inspect lists a plugin without a name: it cannot be turned off"
                disabled = sorted(set(disabled) | set(plugins))
                self._write(home / DISABLED, json.dumps(disabled) + "\n")
                self._write(home / "config.toml", self.config_text(root, disabled))
                data = self._inspect(root)
            if os.path.lexists(str(home / DISABLED_HOOKS)):
                return ("a Grok session turned hooks off in the session's home while it was checked (%s): nothing "
                        "is launched while one runs" % (home / DISABLED_HOOKS))
        except (OSError, ItmError) as error:
            return "what a Grok session loads cannot be checked: %s" % error
        return self.loaded_problem(root, data)

    @staticmethod
    def _forget_disabled_hooks(home):
        path = home / DISABLED_HOOKS
        if os.path.isdir(str(path)) and not os.path.islink(str(path)):
            shutil.rmtree(str(path))
        elif os.path.lexists(str(path)):
            os.unlink(str(path))

    @staticmethod
    def _disabled(home):
        try:
            names = json.loads((home / DISABLED).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return sorted(name for name in names if isinstance(name, str) and name) if isinstance(names, list) else []

    def loaded_problem(self, root, data):
        """Why what `grok inspect --json` says a session loads loosens the
        gate, or None."""
        home = self.home_folder(root).resolve()
        if data.get("projectTrusted") is not True:
            return "Grok does not take the work folder as trusted with the session's home, so the hook of itm would wait"
        plugins = [p.get("name") for p in data.get("plugins") or () if not isinstance(p, dict)
                   or p.get("enabled") is not False]
        if plugins:
            return "Grok would load the plugins %s; turn them off in Grok" % ", ".join(map(str, plugins))
        servers = data.get("mcpServers") or []
        if servers:
            names = [s.get("name") if isinstance(s, dict) else s for s in servers]
            return ("Grok would start the MCP servers %s: a session starts with none; take them out of the work "
                    "folder or turn them off" % ", ".join(map(str, names)))
        ours = 0
        command = self.hook_handler(root)["command"]
        for hook in data.get("hooks") or ():
            source = hook.get("source") if isinstance(hook, dict) else None
            kind = source.get("type") if isinstance(source, dict) else None
            where = _real(source.get("path")) if isinstance(source, dict) else None
            if isinstance(where, str) and agents._inside(where, home):
                # Only the hook itm writes: any other in the home (one a
                # session could leave there) is refused.
                if hook.get("event") != "pre_tool_use" or _real(hook.get("target")) != _real(command):
                    return ("Grok would run a hook in the session's home that itm did not write (%s): delete %s"
                            % (hook.get("target"), home))
                ours += 1
            elif hook.get("target") in MANUAL_HOOK_COMMANDS and where == _real(str(Path(root) / ".claude")):
                # The hooks itm init writes for a manual session: in one of
                # the autopilot they do nothing (commands/agent_hook.py).
                continue
            elif kind == "project" or (isinstance(where, str) and agents._inside(where, root)):
                return ("Grok would run a hook of the project (%s): take it out of the work folder"
                        % (where or hook.get("target")))
        if ours != 1:
            return "grok inspect does not show the permission hook of itm, once, in the session's home"
        permissions = data.get("permissions") or {}
        if not isinstance(permissions, dict):
            return "grok inspect does not say which permission rules and policies it loads"
        enforced = permissions.get("enforced") or []
        if not isinstance(enforced, list):
            return "grok inspect does not say which policies it enforces"
        for pin in enforced:
            if not isinstance(pin, dict) or not isinstance(pin.get("setting"), str):
                return "grok inspect lists a policy it does not name"
            if pin["setting"] == "nonManagedHooks" and pin.get("enabled") is not True:
                return ("a policy keeps only managed hooks (%s): Grok would skip the permission hook of itm; take "
                        "allow_managed_hooks_only out of it" % pin.get("source"))
        layers = (data.get("configSources") or {}).get("layers") or []
        for layer in layers:
            where = _real(layer.get("path") if isinstance(layer, dict) else layer)
            if isinstance(where, str) and agents._inside(where, root) and not agents._inside(where, home):
                return "Grok would read the configuration of the project (%s): take it out of the work folder" % where
        listed = []
        for source in permissions.get("sources") or ():
            where = source.get("path") if isinstance(source, dict) else source
            if not isinstance(where, str):
                return "grok inspect lists a source of permission rules it does not name"
            # Grok names each source with its kind after it: "<path> (settings)".
            path = _real(SOURCE_KIND.sub("", where))
            if not path.endswith(".json"):
                return self.rules_problem(path, root)
            listed.append(path)
        for path in claude_settings_files(root, listed, permissions.get("managedSettingsPath")):
            reason = self.rules_problem(path, root)
            if reason:
                return reason
        return self.agents_problem(data.get("agents"))

    @staticmethod
    def agents_problem(found):
        """An agent definition Grok loads that declares MCP servers, hooks or
        a permission mode that loosens the gate, or one it cannot read: why,
        or None. A subagent's calls still go through the hook; this keeps the
        rest of the gate (the dontAsk backstop) on them too."""
        if not isinstance(found, list):
            return "grok inspect does not list the agents a session loads"
        for agent in found:
            source = agent.get("source") if isinstance(agent, dict) else None
            if not isinstance(source, dict):
                return "grok inspect lists an agent without its source"
            if source.get("type") == "builtin":
                continue
            name, path = agent.get("name"), source.get("path")
            if not isinstance(path, str) or not path:
                return "grok inspect lists the agent %s without its file: it cannot be checked" % name
            try:
                keys = frontmatter(Path(path).read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                return "the definition of the agent %s cannot be read (%s)" % (name, error)
            if keys is None:
                return "the definition of the agent %s (%s) has a frontmatter that does not close" % (name, path)
            declared = [key for key in AGENT_KEYS if key in keys]
            mode = keys.get("permissionmode")
            if declared or (mode is not None and mode not in SAFE_MODES):
                what = ", ".join(declared + (["permissionMode: %s" % mode] if mode is not None
                                             and mode not in SAFE_MODES else []))
                return ("the agent %s (%s) declares %s, which would loosen the gate of a Grok session: take it out "
                        "of the definition" % (name, path, what))
        return None

    def rules_problem(self, path, root):
        """An allow rule of a Claude settings file Grok reads that loosens the
        gate (loosens()), a defaultMode that is not one of SAFE_MODES, or a
        file it cannot read: why, or None."""
        if not path.endswith(".json"):
            return "Grok would read permission rules from %s: take them out of the work folder" % path
        try:
            settings = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            permissions = settings.get("permissions") or {}
            allows = permissions.get("allow") or []
            modes = [permissions.get("defaultMode"), settings.get("defaultMode")]
        except (OSError, ValueError, AttributeError) as error:
            return "the permission rules of %s cannot be read (%s)" % (path, error)
        loose_modes = [mode for mode in modes if mode is not None and mode not in SAFE_MODES]
        if loose_modes:
            return ("%s sets defaultMode %s, which would let a Grok session approve calls by itself (only %s)"
                    % (path, ", ".join(map(str, loose_modes)), ", ".join(SAFE_MODES)))
        if not isinstance(allows, list):
            return "the allow rules of %s are not a list" % path
        loose = [rule for rule in allows if not isinstance(rule, str) or loosens(rule, root)]
        if loose:
            return ("%s allows %s, which would let a Grok session edit outside repos/ or use a connector without the "
                    "hook" % (path, ", ".join(map(str, loose))))
        return None

    def not_launchable(self, root, launcher=None):
        """The headless launcher (the interactive Grok needs a terminal), and
        what check() refuses."""
        if launcher == "headless":
            return ("the interactive Grok needs a terminal and the headless launcher gives it none; use tmux or "
                    "command (ITM_AUTOPILOT_LAUNCHER)")
        return self.check(root)

    def prepare(self, root):
        """The session's home, checked (a resume goes through here too)."""
        reason = self.check(root)
        if reason:
            raise ItmError("%s: nothing is launched." % reason)
        return self.home_folder(root)

    def options(self, root, model, effort):
        if not isinstance(model, str) or not agents._MODEL_RE.match(model):
            raise ItmError("%r is not a model name" % (model,))
        if effort not in agents.EFFORTS:
            raise ItmError("%r is not an effort (%s)" % (effort, ", ".join(agents.EFFORTS)))
        root = Path(root).resolve()
        argv = ["-m", model, "--reasoning-effort", effort, "--permission-mode", "dontAsk", "--trust",
                "--no-memory"]
        for tool in ALLOWED_TOOLS:
            argv += ["--allow", tool]
        for folder in edit_folders(root):
            argv += ["--allow", "Edit(%s/**)" % agents._portable(folder)]
        for rule in agents.DENY_RULES + (CONNECTORS_RULE,):
            argv += ["--deny", rule]
        # The person's login: the session has its path, not its content.
        argv += ["--deny", "Read(%s)" % agents._portable(auth_path())]
        argv += ["--rules", reader_rules(self.models)]
        return argv

    def command(self, root, session_id, prompt, model, effort, resume=False):
        if not isinstance(session_id, str) or not agents.UUID_RE.match(session_id):
            raise ItmError("The id of a session is a UUID: %r." % session_id)
        if not isinstance(prompt, str) or not prompt.strip() or prompt.lstrip().startswith("-"):
            raise ItmError("The prompt of a session is a text that does not start with '-'.")
        self.root = Path(root).resolve()
        return [self.executable, "--resume" if resume else "--session-id", session_id] \
            + self.options(root, model, effort) + [prompt]

    def _home(self):
        if self.root is None:
            return None
        return self.home_folder(self.root)

    def transcript(self, session_id):
        """The transcript of the session in its home, or None."""
        home = self._home()
        if home is None or not agents.UUID_RE.match(session_id or ""):
            return None
        projects = home / "agent-host" / "projects"
        if not projects.is_dir():
            return None
        for path in sorted(projects.glob("*/agent-transcripts/%s/%s.jsonl" % (session_id, session_id))):
            if path.is_file():
                return path
        return None

    def cost(self, session_id):
        """Tokens per model and, if Grok records it, the price, from Grok's
        own record of the session: `grok usage <id>` with the session's home.
        Grok counts the cached tokens inside the input ones."""
        home = self._home()
        if home is None or not agents.UUID_RE.match(session_id or ""):
            return None
        env = self._env()
        try:
            done = self.run([self.executable, "usage", session_id], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=120, env=env)
            output = done.stdout.decode("utf-8", "replace") if isinstance(done.stdout, bytes) else (done.stdout or "")
            data = json.loads(output)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        session = data.get("session") if isinstance(data, dict) else None
        usage = session.get("modelUsage") if isinstance(session, dict) else None
        if not isinstance(usage, dict):
            return None

        def number(counts, key):
            value = counts.get(key) if isinstance(counts, dict) else None
            return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0

        models = {}
        for model, counts in usage.items():
            cached, written = number(counts, "cachedReadTokens"), number(counts, "cacheCreationTokens")
            models[str(model)] = {
                "input_tokens": max(0, number(counts, "inputTokens") - cached - written),
                "cache_creation_input_tokens": written, "cache_read_input_tokens": cached,
                "output_tokens": number(counts, "outputTokens")}
        total = sum(sum(counts.values()) for counts in models.values())
        ticks = session.get("costUsdTicks")
        cost = ticks / 1e10 if isinstance(ticks, (int, float)) and not isinstance(ticks, bool) else None
        return {"models": models, "tokens": total, "cost_usd": cost}

    def activity(self, session_id):
        """From its transcript: the turn ended when the last message is the
        assistant's without a tool call; the last activity is when the
        transcript was last written."""
        path = self.transcript(session_id)
        if path is None:
            return None
        try:
            last = path.stat().st_mtime
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return None
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except ValueError:
                continue  # a line half written
            if not isinstance(entry, dict) or entry.get("role") not in ("user", "assistant"):
                continue
            message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
            content = message.get("content") if isinstance(message.get("content"), list) else []
            calls = any(isinstance(block, dict) and block.get("type") == "tool_use" for block in content)
            return entry["role"] == "assistant" and not calls, last
        return False, last

    def budget(self, state_dir=None):
        """With ITM_AUTOPILOT_WEEKLY_CAP: the plan's weekly usage, from
        `grok usage --json`, just before launching. Without the figure,
        nothing launches."""
        cap = agents.weekly_cap(self)
        if cap is None:
            return None
        try:
            done = self.run([self.executable, "usage", "--json"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, timeout=120, cwd=str(state_dir) if state_dir else None)
            output = done.stdout.decode("utf-8", "replace") if isinstance(done.stdout, bytes) else (done.stdout or "")
        except (OSError, subprocess.SubprocessError) as error:
            return False, "the weekly usage could not be read (%s): nothing is launched" % error
        try:
            data = json.loads(output)
        except ValueError:
            data = None
        used = data.get("usedPercent") if isinstance(data, dict) and data.get("status") == "ok" else None
        if not isinstance(used, (int, float)) or isinstance(used, bool) or data.get("period") != "weekly":
            return False, "the weekly usage could not be read: nothing is launched"
        used = float(used) / 100.0
        if used >= cap:
            when = ""
            resets = data.get("resetsAt")
            if isinstance(resets, str):
                try:
                    stamp = datetime.datetime.strptime(resets[:19], "%Y-%m-%dT%H:%M:%S")
                    stamp = stamp.replace(tzinfo=datetime.timezone.utc).astimezone()
                    when = ", until %s" % stamp.strftime("%Y-%m-%d %H:%M")
                except ValueError:
                    when = ""
            return False, "the week's usage is at %d%%, the cap is %d%%%s" % (round(used * 100), round(cap * 100), when)
        return True, "the week's usage is at %d%% of a cap of %d%%" % (round(used * 100), round(cap * 100))

    def screen(self, text):
        if not isinstance(text, str) or not text.strip():
            return None
        if GROK_PERMISSION.search(text):
            return agents.SCREEN_PERMISSION
        if GROK_QUESTION.search(text):
            return agents.SCREEN_PERSON
        if GROK_WORKING.search(text):
            return agents.SCREEN_WORKING
        return agents.SCREEN_PERSON

    def watch(self, text, marks=(agents.PERSON_MARK,)):
        """The same order as Claude Code: the approval card (another card
        that asks the person, such as a model the plan does not include,
        waits for the person), a turn running, the line for the person not
        answered, work of its own in the background, idle."""
        if not isinstance(text, str):
            return None
        if GROK_PERMISSION.search(text):
            return agents.WATCH_PERMISSION
        if GROK_QUESTION.search(text):
            return agents.WATCH_PERSON
        if GROK_WORKING.search(text):
            return agents.WATCH_WORKING
        if _waits_for_person(text, marks):
            return agents.WATCH_PERSON
        if GROK_BACKGROUND.search(text):
            return agents.WATCH_OWN
        return agents.WATCH_IDLE

    # A manual Grok session reads .claude/settings.json of the work folder:
    # the same permission settings as Claude Code's.

    def manual_settings_path(self, root):
        return agents.ClaudeCode().manual_settings_path(root)

    def write_manual_settings(self, root):
        return agents.ClaudeCode().write_manual_settings(root)

    def manual_settings_problems(self, root):
        return agents.ClaudeCode().manual_settings_problems(root)

    def manual_notes(self):
        return agents.hook_notes() + [
            "a manual Grok Build session reads .claude/settings.json (its deny, ask and allow rules), AGENTS.md, "
            "CLAUDE.md and the helper agents and skills of .claude/; a helper agent names a Claude Code model "
            "(haiku, sonnet), and with a plan that does not include it the session has to spawn it with a Grok "
            "model",
            "its hooks run too (itm update when it opens, no branch created with git by hand), but the key rules do "
            "not reach the model: it reads .itm/rules/AGENTS.md when it opens and after a compaction",
            "it does not get Claude Code's auto mode: what no rule decides goes to Grok's own mode (auto-review by "
            "default), and in always-approve an ask rule asks only for a shell command",
        ]


# Registered here, so importing either module first works (agents.py imports
# this one at its end).
agents.ADAPTERS["grok"] = Grok
