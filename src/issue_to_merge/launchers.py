"""The launchers of the autopilot: how a session is started, found and cut.

A launcher opens a session, says whether it is alive and closes it; only
the command launcher can also read its screen. tmux, and the command launcher
with its send template, can also write a line to the session (`send`: the
warning before the hours cap). There are three:

  tmux      Linux and macOS, the default where tmux is installed. One window
            per session in the tmux session `itm-autopilot`: the person
            attaches with `tmux attach -t itm-autopilot` and can write to it.
  headless  Linux, macOS and Windows. The output goes to a file in .itm/
            (`itm autopilot logs <repo>@<n> [--follow]`). Off unless chosen
            with ITM_AUTOPILOT_LAUNCHER=headless in itm.env or
            .itm/config.env: a session nobody can see is a decision of the
            person.
  command   Any terminal application with a command line (an IDE with
            terminal tabs, another multiplexer), defined in the configuration
            by templates: ITM_AUTOPILOT_COMMAND_OPEN, _ALIVE, _CLOSE and,
            optionally, _READ (the screen), _SEND (write a line to the
            session) and _READY (whether the application can open windows
            now); _READY_KEY and _ALIVE_KEY,
            for an application that exits with 0 and says inside its JSON
            answer whether it is ready or the window is there. Each one is
            a JSON list of arguments, run without a shell; a template that is missing or
            fails makes the launch fail closed. A ready template that fails
            is not a failed launch: the pass neither launches nor resumes
            until it succeeds again (not_ready).

All three start the same thing, `itm autopilot _run <repo>@<n>`, which reads the
agent's command (an argument list, its environment and its folder) from
.itm/autopilot/sessions/<repo>-<n>/command.json and starts it without a
shell. What the agent needs from the environment goes in that command: a
window of tmux starts with the environment of the tmux server, not with the
one of whoever launches it. The launcher keeps the pid of `_run` and its fingerprint
(processes.fingerprint) in session.json: a pid that was given to another
process is not the session. The command launcher does not know that pid:
the wrapper writes its own (run.json), and it starts the agent only after the
launch wrote session.json, so a launch that failed midway never leaves an
agent running.

Cutting a session is Ctrl+C first (through tmux, SIGINT to the group, or
CTRL_BREAK on Windows), so whatever runs inside can finish (`itm mutate`
restores its file); after the grace period, the process tree.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config, locks, processes
from .base import ItmError, shared_file

LAUNCHERS = ("tmux", "headless", "command")
TMUX_SESSION = "itm-autopilot"
NAME_RE = re.compile(r"^([A-Za-z0-9._-]+)@([0-9]+)$")
GRACE = 30
# The command launcher: its templates, the placeholders each one takes, how
# long a template may run and how long the wrapper has to start.
TEMPLATES = ("open", "alive", "close", "read", "send", "ready")
REQUIRED_TEMPLATES = ("open", "alive", "close")
PLACEHOLDERS = {"open": ("title", "folder", "command", "argv"), "alive": ("title", "folder", "handle"),
                "close": ("title", "folder", "handle"), "read": ("title", "folder", "handle"),
                "send": ("title", "folder", "handle", "text"), "ready": ("folder",)}
PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
TEMPLATE_TIMEOUT = 60
READ_TIMEOUT = 15
READY_TIMEOUT = 20
START_LIMIT = 120
# Names of variables that are not written to command.json: a credential is
# never written to a file. The agent finds its own.
SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|PRIVATE", re.I)


# --- the session folder

def parse_name(name):
    """(repo, n) of `<repo>@<n>`, or ItmError."""
    match = NAME_RE.match(name or "")
    if not match or match.group(1).strip(".") == "":
        raise ItmError("A session is named <repo>@<n> (the repo and the issue number): %r is not." % name)
    return match.group(1), int(match.group(2))


def sessions_dir(root):
    return Path(root) / config.STATE_DIR / "autopilot" / "sessions"


def session_dir(root, name):
    repo, n = parse_name(name)
    return sessions_dir(root) / ("%s-%d" % (repo, n))


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with open(str(temporary), "w", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
        handle.write("\n")
    shared_file(os.replace, str(temporary), str(path))


def _load_json(path):
    with open(str(path), encoding="utf-8") as handle:
        return json.load(handle)


def _read_json(path, what):
    try:
        data = shared_file(_load_json, path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ItmError("%s could not be read (%s): %s" % (what, path, error))
    if not isinstance(data, dict):
        raise ItmError("%s is not understood (%s)." % (what, path))
    return data


def write_command(root, name, argv, env=None, cwd=None, wait=False):
    """Leave the agent's command where `_run` reads it. `wait`: the token of
    a launch the wrapper waits for (the command launcher), or False."""
    if not argv or not all(isinstance(a, str) for a in argv):
        raise ItmError("The agent's command is a non-empty list of texts.")
    env = dict(env or {})
    for key, value in env.items():
        if not isinstance(key, str) or not isinstance(value, str) or not key or "=" in key:
            raise ItmError("The agent's environment is a map of texts: %r is not." % (key,))
        if SECRET_NAME.search(key):
            raise ItmError("%s looks like a credential: it is not written to a file. The agent reads its own "
                           "from the store." % key)
    _write_json(session_dir(root, name) / "command.json",
                {"argv": list(argv), "env": env, "cwd": str(cwd) if cwd is not None else None, "wait": wait or False})


def read_command(root, name):
    data = _read_json(session_dir(root, name) / "command.json", "The command of %s" % name)
    if data is None:
        raise ItmError("%s has no command (%s): the session is started by the autopilot, not by hand."
                       % (name, session_dir(root, name) / "command.json"))
    argv, env, cwd, wait = data.get("argv"), data.get("env") or {}, data.get("cwd"), data.get("wait", False)
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv) \
            or not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()) \
            or not (cwd is None or isinstance(cwd, str)) or not (wait is False or (isinstance(wait, str) and wait)):
        raise ItmError("The command of %s is not understood." % name)
    return argv, env, cwd, wait


def load(root, name):
    """The session.json of `name`, or None. A session of the command launcher
    takes its pid from run.json, which the wrapper writes when it starts."""
    session = _read_json(session_dir(root, name) / "session.json", "The session %s" % name)
    if session and session.get("launcher") == "command" and not session.get("pid"):
        run = _read_json(session_dir(root, name) / "run.json", "The start of %s" % name) or {}
        if isinstance(run.get("pid"), int) and run.get("fingerprint") and run.get("launch") == session.get("launch"):
            session["pid"], session["fingerprint"] = run["pid"], run["fingerprint"]
    return session


def log_path(root, name):
    return session_dir(root, name) / "output.log"


TEMPLATE_VARIABLES = {"open": "ITM_AUTOPILOT_COMMAND_OPEN", "alive": "ITM_AUTOPILOT_COMMAND_ALIVE",
                      "close": "ITM_AUTOPILOT_COMMAND_CLOSE", "read": "ITM_AUTOPILOT_COMMAND_READ",
                      "send": "ITM_AUTOPILOT_COMMAND_SEND", "ready": "ITM_AUTOPILOT_COMMAND_READY"}
READY_KEY = "ITM_AUTOPILOT_COMMAND_READY_KEY"
ALIVE_KEY = "ITM_AUTOPILOT_COMMAND_ALIVE_KEY"


def template_variable(which):
    return TEMPLATE_VARIABLES[which]


# --- which launcher

def choose(root):
    """The launcher of the work folder: ITM_AUTOPILOT_LAUNCHER, or tmux if
    it is installed and this is not Windows. Without either, none: a
    session without a screen is never started unless the person chose it."""
    chosen = config.load(root).get("ITM_AUTOPILOT_LAUNCHER", "").strip().lower()
    if chosen:
        if chosen not in LAUNCHERS:
            raise ItmError("ITM_AUTOPILOT_LAUNCHER is %r: it can be %s." % (chosen, " or ".join(LAUNCHERS)))
        if chosen == "tmux" and (os.name == "nt" or not shutil.which("tmux")):
            raise ItmError("ITM_AUTOPILOT_LAUNCHER is tmux, and tmux is not installed here.")
        if chosen == "command":
            templates(root)
        return chosen
    if os.name != "nt" and shutil.which("tmux"):
        return "tmux"
    raise ItmError("There is no launcher: tmux is not installed%s. Install tmux, or choose sessions without a "
                   "screen with ITM_AUTOPILOT_LAUNCHER=headless in itm.env (their output goes to "
                   "`itm autopilot logs`)." % (" (and does not run on Windows)" if os.name == "nt" else ""))


def templates(root, required=REQUIRED_TEMPLATES):
    """The templates of the command launcher, {which: [arguments]}, checked:
    each one a JSON list of texts, its program a plain text, and only the
    placeholders it takes. A required one missing, or any that is not
    understood, is an error: nothing is launched on a guess. `itm sessions
    watch` requires none here and checks the read template itself."""
    cfg = config.load(root)
    found = {}
    for which in TEMPLATES:
        variable = template_variable(which)
        text = cfg.get(variable).strip()
        if not text:
            if which in required:
                raise ItmError("ITM_AUTOPILOT_LAUNCHER is command and %s is missing: the launcher needs %s "
                               "(docs/autopilot.md, launchers)." % (variable, ", ".join(
                                   template_variable(w) for w in REQUIRED_TEMPLATES)))
            continue
        try:
            words = json.loads(text)
        except ValueError:
            words = None
        if not isinstance(words, list) or not words or not all(isinstance(w, str) for w in words):
            raise ItmError("%s is not a JSON list of texts: %s" % (variable, text))
        if not words[0] or PLACEHOLDER.search(words[0]):
            raise ItmError("%s: the program (the first argument) is a plain name or path, without "
                           "placeholders." % variable)
        for word in words:
            for placeholder in PLACEHOLDER.findall(word):
                if placeholder not in PLACEHOLDERS[which]:
                    raise ItmError("%s uses {%s}: it takes %s." % (variable, placeholder, ", ".join(
                        "{%s}" % p for p in PLACEHOLDERS[which])))
            if "{argv}" in word and word != "{argv}":
                raise ItmError("%s: {argv} is a whole argument (it becomes several), not part of %r."
                               % (variable, word))
        found[which] = words
    return found


def not_ready(root, launcher=None):
    """Why the terminal application of the command launcher cannot open
    windows now, or None: with another launcher, or without the ready
    template, always None. The template must exit with 0 within
    READY_TIMEOUT seconds and, with ITM_AUTOPILOT_COMMAND_READY_KEY (keys
    separated by dots), answer JSON whose value there is true: some
    applications answer 0 and say inside whether they can. A template that
    is not understood is a reason too: it fails closed."""
    root = Path(root)
    cfg = config.load(root)
    launcher = launcher or cfg.get("ITM_AUTOPILOT_LAUNCHER", "").strip().lower()
    if launcher != "command":
        return None
    try:
        found = templates(root)
    except ItmError as error:
        return str(error)
    if "ready" not in found:
        return None
    probe = {"title": "", "folder": str(root), "templates": found}
    variable = template_variable("ready")
    try:
        completed = _run_template(probe, "ready", timeout=READY_TIMEOUT)
    except ItmError as error:
        return str(error)
    if completed.returncode != 0:
        return "%s exited with %d: %s" % (variable, completed.returncode, _said(completed))
    path = cfg.get(READY_KEY).strip()
    if not path:
        return None
    answered, value = _json_at(completed.stdout, path)
    if not answered:
        return "%s is %s and %s did not answer JSON" % (READY_KEY, path, variable)
    if value is not True:
        return "%s answered %s at %s, not true" % (variable, json.dumps(value)[:100], path)
    return None


def _json_at(output, path):
    """(answered, value): whether `output` is JSON, and its value at `path`
    (keys separated by dots), None if a key is missing."""
    try:
        value = json.loads(output.decode("utf-8", "replace"))
    except ValueError:
        return False, None
    for key in path.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    return True, value


def alive_key(root):
    """ITM_AUTOPILOT_COMMAND_ALIVE_KEY, or "": where, in the JSON answer of
    the alive template, the application says whether the window is there."""
    return config.load(root).get(ALIVE_KEY).strip()


def window_there(session, timeout=TEMPLATE_TIMEOUT):
    """True if the alive template says the window of the session is there:
    it exits with 0 and, with the session's alive_key, answers JSON whose
    value there is true (some applications answer 0 for a window already
    closed and say so inside). An answer that is not JSON, or a missing
    key, is a window that is not there. ItmError if the template could not
    run."""
    completed = _run_template(session, "alive", timeout=timeout)
    if completed.returncode != 0:
        return False
    path = session.get("alive_key") or ""
    return not path or _json_at(completed.stdout, path)[1] is True


def _fill(words, values):
    """The arguments of a template with its placeholders filled."""
    filled = []
    for word in words:
        if word == "{argv}":
            filled.extend(values["argv"])
            continue
        filled.append(PLACEHOLDER.sub(lambda match: values[match.group(1)], word))
    return filled


def _command_line(argv):
    """The wrapper as one line, for a terminal that runs it through its shell."""
    if os.name == "nt":
        return subprocess.list2cmdline(argv)
    import shlex
    return " ".join(shlex.quote(a) for a in argv)


def _run_template(session, which, timeout=TEMPLATE_TIMEOUT, text=""):
    """Run a template of the session, without a shell: the CompletedProcess,
    or ItmError if it could not run. `text` is the {text} of the send
    template."""
    from .commands.test import CMD_METACHARACTERS, find_program
    values = {"title": session["title"], "folder": session["folder"], "handle": session.get("target") or "",
              "argv": session.get("argv") or [], "command": _command_line(session.get("argv") or []),
              "text": text}
    argv = _fill(session["templates"][which], values)
    program = find_program(argv[0], session["folder"])
    if os.path.splitext(program)[1].lower() in (".cmd", ".bat"):
        bad = [a for a in argv[1:] if (CMD_METACHARACTERS | {"\n", "\r"}) & set(a)]
        if bad:
            raise ItmError("%s runs through cmd.exe, which would change %r: it is not run. Use the program it "
                           "calls directly." % (os.path.basename(program), bad[0]))
    try:
        return subprocess.run([program] + argv[1:], cwd=session["folder"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ItmError("%s did not answer in %d s." % (template_variable(which), timeout))
    except OSError as error:
        raise ItmError("%s could not run %s: %s." % (template_variable(which), argv[0], error.strerror or error))


def run_template(session, which, timeout=TEMPLATE_TIMEOUT):
    """_run_template, for `itm sessions watch`: a session there is only
    {title, folder, templates, target}."""
    return _run_template(session, which, timeout=timeout)


def _said(completed):
    text = (completed.stderr or completed.stdout or b"").decode("utf-8", "replace").strip()
    return text[-300:] or "nothing"


def _handle(root, output):
    """The handle the open template gave: its output, trimmed, or the value
    at ITM_AUTOPILOT_COMMAND_HANDLE (keys separated by dots) of its JSON."""
    text = output.decode("utf-8", "replace").strip()
    path = config.load(root).get("ITM_AUTOPILOT_COMMAND_HANDLE").strip()
    if not path:
        return _checked_handle(text)
    try:
        value = json.loads(text)
    except ValueError:
        raise ItmError("ITM_AUTOPILOT_COMMAND_HANDLE is %s and the open template did not answer JSON." % path)
    for key in path.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    if not isinstance(value, (str, int)) or isinstance(value, bool) or str(value) == "":
        raise ItmError("The answer of the open template has no %s." % path)
    return _checked_handle(str(value))


def _checked_handle(text):
    """A handle is one line, not empty, and not an option: an empty one could
    mean the person's own window to the terminal."""
    if not text or "\n" in text or "\r" in text or text.startswith("-"):
        raise ItmError("The open template did not answer a handle (one line, not empty, not starting with "
                       "'-'): %r. Set ITM_AUTOPILOT_COMMAND_HANDLE if it answers JSON." % text[:200])
    return text


def itm_argv(*arguments):
    """`itm <arguments>` with this same Python and this same package, whether
    or not it is installed: the path goes as an argument, not through a shell
    or the environment. The launchers and the schedulers start it."""
    package_parent = str(Path(__file__).resolve().parent.parent)
    bootstrap = ("import sys; sys.path.insert(0, sys.argv[1]); from issue_to_merge.cli import main; "
                 "sys.exit(main(sys.argv[2:]))")
    # -I: neither the work folder nor PYTHON* variables put modules in the
    # way of the package.
    return [sys.executable, "-I", "-c", bootstrap, package_parent] + list(arguments)


def _run_argv(name):
    return itm_argv("autopilot", "_run", name)


# --- open, alive, close

def launch(root, name, argv, env=None, cwd=None, launcher=None):
    """Start the agent's command as the session `name` and return its
    session.json. A session that is still alive is not started again."""
    root = Path(root)
    launcher = launcher or choose(root)
    if launcher not in LAUNCHERS:
        raise ItmError("Unknown launcher: %s." % launcher)
    # Two passes at once do not start the same session twice.
    with locks.take(root, name, kind="session", what="itm autopilot (launch)"):
        return _launch(root, name, argv, env, cwd, launcher)


def _launch(root, name, argv, env, cwd, launcher):
    previous = load(root, name)
    if previous and alive(previous):
        raise ItmError("%s is already running (pid %s): it is not started twice." % (name, previous.get("pid")))
    folder = session_dir(root, name)
    folder.mkdir(parents=True, exist_ok=True)
    for stale in ("session.json", "exit.json", "run.json", "aborted"):
        try:
            (folder / stale).unlink()
        except FileNotFoundError:
            pass
    if launcher == "command":
        # The token of this launch: a wrapper of an earlier one, started late
        # by a slow terminal, never starts its agent on this session.
        import uuid
        token = uuid.uuid4().hex
        write_command(root, name, argv, env, cwd, wait=token)
        return _command_open(root, name, token)
    write_command(root, name, argv, env, cwd)
    if launcher == "tmux":
        pid, target = _tmux_open(root, name)
    else:
        pid, target = _headless_open(root, name), None
    mark = processes.fingerprint(pid)
    session = {"name": name, "launcher": launcher, "pid": pid, "fingerprint": mark, "target": target,
               "started": int(time.time())}
    # Without a fingerprint (it ended before it could be looked at) it is
    # never alive: what it said is in exit.json or the log.
    _write_json(folder / "session.json", session)
    return session


def _command_open(root, name, token, start_limit=None):
    """Open the session with the open template and wait for the wrapper to
    write its pid. A failure after it opened leaves `aborted` (the wrapper
    then ends without starting the agent) and closes what it opened if it
    can."""
    folder = session_dir(root, name)
    session = {"name": name, "launcher": "command", "pid": None, "fingerprint": None, "target": None,
               "title": name, "folder": str(root), "argv": _run_argv(name), "templates": templates(root),
               "alive_key": alive_key(root), "launch": token, "started": int(time.time())}
    try:
        opened = _run_template(session, "open")
        if opened.returncode != 0:
            raise ItmError("%s exited with %d: %s" % (template_variable("open"), opened.returncode, _said(opened)))
        session["target"] = _handle(root, opened.stdout)
        # The wrapper starts the agent once it sees session.json.
        _write_json(folder / "session.json", session)
        deadline = time.monotonic() + (START_LIMIT if start_limit is None else start_limit)
        while True:
            run = _read_json(folder / "run.json", "The start of %s" % name) or {}
            if isinstance(run.get("pid"), int) and run.get("fingerprint") and run.get("launch") == token:
                break
            if time.monotonic() > deadline:
                raise ItmError("%s opened its window, and `itm autopilot _run` did not start in it in %d s: the "
                               "open template must run {command} or {argv}." % (name, START_LIMIT))
            time.sleep(0.1)
    except ItmError:
        (folder / "aborted").write_text("aborted\n", encoding="utf-8")
        try:
            (folder / "session.json").unlink()
        except FileNotFoundError:
            pass
        # A wrapper that started just now is cut: it may have seen
        # session.json before `aborted` was written.
        _kill(_read_json(folder / "run.json", "The start of %s" % name) or {})
        if session["target"] is not None:
            try:
                closed = _run_template(session, "close")
                left = None if closed.returncode == 0 else "exited with %d: %s" % (closed.returncode, _said(closed))
            except ItmError as error:
                left = str(error)
            if left:
                sys.stderr.write("warning: the window of %s may be left open (%s %s)\n"
                                 % (name, template_variable("close"), left))
        raise
    session["pid"], session["fingerprint"] = run["pid"], run["fingerprint"]
    _write_json(folder / "session.json", session)
    return session


def _kill(run):
    """Cut the wrapper of run.json and its agent. If the wrapper leads its
    own group, the group; if not (the terminal started it in a group of its
    own), only the wrapper and the agent: the rest of that group is not
    theirs."""
    pid = run.get("pid")
    if not isinstance(pid, int) or not processes.alive(pid, run.get("fingerprint")):
        return
    leader = True
    if os.name != "nt":
        try:
            leader = os.getpgid(pid) == pid
        except OSError:
            return
    if leader:
        processes.kill_tree(pid)
        return
    agent = run.get("agent")
    for target, mark in ((agent, run.get("agent_fingerprint")), (pid, run.get("fingerprint"))):
        if isinstance(target, int) and processes.alive(target, mark):
            try:
                os.kill(target, signal.SIGKILL)
            except OSError:
                pass


def _run_record(session):
    """The run.json of a session of the command launcher."""
    folder = session_dir(Path(session["folder"]), session["name"])
    run = _read_json(folder / "run.json", "The start of %s" % session["name"]) or {}
    return run if run.get("pid") == session.get("pid") else {"pid": session.get("pid"),
                                                             "fingerprint": session.get("fingerprint")}


def _command_window(session):
    """True if the window of the session is still there (the alive template
    says so: window_there), False if not, None if the template could not
    run."""
    try:
        return window_there(session)
    except ItmError:
        return None


def alive(session):
    return bool(session) and processes.alive(session.get("pid"), session.get("fingerprint"))


def close(session, grace=GRACE, window=True):
    """Cut the session: Ctrl+C, up to `grace` seconds to end, then the
    process tree. True if it ended with the Ctrl+C, False if it had to be
    cut (or had already ended: then None). With `window`, its window is
    closed too (a failure only warns: `release` says it)."""
    forget = _tmux_forget if window else (lambda session: None)
    if not alive(session):
        forget(session)
        return None
    pid = session["pid"]
    if session.get("launcher") == "tmux" and session.get("target"):
        sent = _tmux_is_session(session) and \
            _tmux(["send-keys", "-t", session["target"], "C-c"]).returncode == 0
    else:
        sent = processes.interrupt(pid)
        if not sent and session.get("launcher") == "command" and os.name != "nt":
            # The terminal may not start it leading its own group: the
            # wrapper passes a SIGTERM on to the agent.
            try:
                os.kill(pid, signal.SIGTERM)
                sent = True
            except OSError:
                sent = False
    deadline = time.monotonic() + (grace if sent else 0)
    while time.monotonic() < deadline:
        if not alive(session):
            forget(session)
            return True
        time.sleep(0.2)
    # Checked again just before: the pid could have been given to another
    # process in the meantime.
    if alive(session):
        if session.get("launcher") == "command":
            _kill(_run_record(session))
        else:
            processes.kill_tree(pid)
        deadline = time.monotonic() + 10
        while alive(session) and time.monotonic() < deadline:
            time.sleep(0.1)
    forget(session)
    if alive(session):
        raise ItmError("%s (pid %d) could not be cut." % (session.get("name"), pid))
    return False


def window_open(session):
    """True if the window of the session is still there, False if not, None
    if it cannot be told (the alive template did not run). A headless
    session has no window."""
    if not session:
        return False
    if session.get("launcher") == "command":
        return _command_window(session)
    if session.get("launcher") == "tmux" and session.get("target"):
        return _tmux_is_session(session)
    return False


def release(session, grace=GRACE):
    """Cut a session that was kept open for the person (Ctrl+C first) and
    close its window: None when both are done, or why its window is left,
    for the next pass to try again. ItmError if it could not be cut."""
    close(session, grace, window=False)
    return _tmux_forget(session)


# --- headless

def _headless_open(root, name):
    path = log_path(root, name)
    # Each run starts its own output.
    with open(str(path), "wb") as output:
        try:
            # Apart from whoever launches it, and out of its job on Windows: a
            # session outlives the pass that started it (and its scheduler).
            process = subprocess.Popen(_run_argv(name), cwd=str(root), stdin=subprocess.DEVNULL, stdout=output,
                                       stderr=subprocess.STDOUT, **processes.apart(outlive=True))
        except OSError as error:
            raise ItmError("%s could not be started: %s." % (name, error.strerror or error))
    # Whoever launched it reaps it when it ends, without waiting for it: a
    # loop that launches for hours does not pile up finished processes.
    reaper = threading.Thread(target=process.wait, name="itm-reap-%d" % process.pid, daemon=True)
    reaper.start()
    return process.pid


# --- tmux

def _tmux(arguments):
    env = dict(os.environ)
    # From inside tmux, the commands would go to the session of the person.
    env.pop("TMUX", None)
    try:
        return subprocess.run(["tmux"] + list(arguments), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env, timeout=30)
    except (OSError, subprocess.SubprocessError) as error:
        raise ItmError("tmux could not run: %s." % error)


def _tmux_open(root, name):
    window = name.replace(".", "_").replace(":", "_")
    common = ["-P", "-F", "#{pane_pid} #{window_id}", "-c", str(root)]
    new_session = ["new-session", "-d", "-s", TMUX_SESSION, "-n", window] + common + ["--"] + _run_argv(name)
    new_window = ["new-window", "-d", "-t", "=" + TMUX_SESSION + ":", "-n", window] + common + ["--"] \
        + _run_argv(name)
    # The session of tmux may be created by another launch, or end with its
    # last window, between one call and the next: each one is tried twice.
    created = None
    for _ in range(2):
        exists = _tmux(["has-session", "-t", "=" + TMUX_SESSION]).returncode == 0
        created = _tmux(new_window if exists else new_session)
        if created.returncode == 0:
            break
    if created.returncode != 0:
        raise ItmError("tmux did not open %s: %s" % (name, created.stderr.decode("utf-8", "replace").strip()))
    words = created.stdout.decode("ascii", "replace").split()
    if len(words) != 2 or not words[0].isdigit() or not words[1].startswith("@"):
        raise ItmError("tmux opened %s and its answer is not understood: %r." % (name, created.stdout))
    return int(words[0]), words[1]


def _tmux_is_session(session):
    """True if the window kept is still the one of the session: a window id
    (@N) is only unique while its tmux server lives, and a new server gives
    the same ids again."""
    answer = _tmux(["display-message", "-p", "-t", session["target"], "#{session_name} #{pane_pid}"])
    words = answer.stdout.decode("ascii", "replace").split()
    return answer.returncode == 0 and words == [TMUX_SESSION, str(session.get("pid"))]


def _tmux_forget(session):
    """Close the window of a session that ended (with remain-on-exit, it would
    stay), only if it is still its window. With the command launcher, the
    close template, if the alive template says the window is there. None if
    the window is closed (or was not there), or why it is left."""
    if session and session.get("launcher") == "command":
        there = _command_window(session)
        failure = None
        if there is None:
            failure = "%s could not say whether it is still there" % template_variable("alive")
            sys.stderr.write("warning: %s could not say whether the window of %s is still there: it is not "
                             "closed\n" % (template_variable("alive"), session.get("name")))
        if there:
            try:
                closed = _run_template(session, "close")
                failure = None if closed.returncode == 0 else "%s exited with %d: %s" % (
                    template_variable("close"), closed.returncode, _said(closed))
            except ItmError as error:
                failure = str(error)
            if failure:
                sys.stderr.write("warning: the window of %s was not closed: %s\n" % (session.get("name"), failure))
        return failure
    if session and session.get("launcher") == "tmux" and session.get("target") and _tmux_is_session(session):
        killed = _tmux(["kill-window", "-t", session["target"]])
        if killed.returncode != 0:
            return "tmux did not close its window: %s" % (killed.stderr.decode("utf-8", "replace").strip()
                                                          or "exit %d" % killed.returncode)
    return None


def read_screen(session):
    """The text on the screen of a session of the command launcher, or None
    if it has no read template. ItmError if the template fails."""
    if not session or session.get("launcher") != "command" or "read" not in (session.get("templates") or {}):
        return None
    completed = _run_template(session, "read", timeout=READ_TIMEOUT)
    if completed.returncode != 0:
        raise ItmError("%s exited with %d: %s" % (template_variable("read"), completed.returncode, _said(completed)))
    # A terminal on Windows may end its lines with \r\n.
    return completed.stdout.decode("utf-8", "replace").replace("\r\n", "\n")


def send(session, text):
    """Write one line to the session, as if typed, and Enter: through tmux,
    or the send template of the command launcher. True if it was written,
    False if this session cannot be written to (headless, a command launcher
    without the send template, or a session that is not alive). ItmError if
    the launcher failed, or tmux does not find its window now: whoever sends
    may try again."""
    text = " ".join((text or "").split())
    if not text or not alive(session):
        return False
    if session.get("launcher") == "tmux" and session.get("target"):
        if not _tmux_is_session(session):
            raise ItmError("tmux does not find the window of %s" % session.get("name"))
        for keys in (["-l", text], ["Enter"]):
            sent = _tmux(["send-keys", "-t", session["target"]] + keys)
            if sent.returncode != 0:
                raise ItmError("tmux did not write to %s: %s" % (session.get("name"), sent.stderr.decode(
                    "utf-8", "replace").strip() or "exit %d" % sent.returncode))
        return True
    if session.get("launcher") == "command" and "send" in (session.get("templates") or {}):
        completed = _run_template(session, "send", text=text)
        if completed.returncode != 0:
            raise ItmError("%s exited with %d: %s" % (template_variable("send"), completed.returncode,
                                                      _said(completed)))
        return True
    return False


# --- `itm autopilot _run`

def run_session(root, name):
    """Start the agent of `name` and wait for it: the wrapper the launcher
    starts. The Ctrl+C reaches the agent (same group, same terminal); the
    wrapper does not end before it, so the launcher's pid stays the session
    until the agent ends. Returns the agent's exit code."""
    argv, env, cwd, wait = read_command(root, name)
    folder = session_dir(root, name)
    if wait:
        # Started by a terminal: its pid goes where the launcher finds it,
        # and the agent starts only once the launch is written.
        run = {"pid": os.getpid(), "fingerprint": processes.fingerprint(os.getpid()), "launch": wait}
        _write_json(folder / "run.json", run)
        deadline = time.monotonic() + START_LIMIT
        while True:
            if (folder / "aborted").exists() or time.monotonic() > deadline:
                raise ItmError("The launch of %s did not finish: the agent is not started." % name)
            session = _read_json(folder / "session.json", "The session %s" % name)
            if session and session.get("launch") == wait:
                break
            time.sleep(0.1)
    from .commands.test import CMD_METACHARACTERS, find_program
    os.environ.update(env)
    os.environ["ITM_AUTOPILOT_SESSION"] = name
    where = cwd or str(root)
    program = find_program(argv[0], where)
    if os.path.splitext(program)[1].lower() in (".cmd", ".bat"):
        bad = [a for a in argv[1:] if (CMD_METACHARACTERS | {"\n", "\r"}) & set(a)]
        if bad:
            raise ItmError("%s runs through cmd.exe, which would change %r: it is not run. Use the program it "
                           "calls (node, python...) directly." % (os.path.basename(program), bad[0]))
    started = []
    # The Ctrl+C reaches the agent by itself (same group, same terminal): a
    # handler that does nothing, not SIG_IGN, which the agent would inherit
    # across exec. A SIGTERM or SIGHUP to the wrapper alone is passed on to
    # the agent, so it is not left without its wrapper.
    for s in [signal.SIGINT] + ([signal.SIGBREAK] if os.name == "nt" else []):
        signal.signal(s, lambda signum, frame: None)
    for s in ([] if os.name == "nt" else [signal.SIGTERM, signal.SIGHUP]):
        signal.signal(s, lambda signum, frame: [p.send_signal(signum) for p in started])
    try:
        process = subprocess.Popen([program] + argv[1:], cwd=where, env=dict(os.environ))
    except OSError as error:
        raise ItmError("%s could not start %s: %s." % (name, argv[0], error.strerror or error))
    started.append(process)
    if wait:
        run.update(agent=process.pid, agent_fingerprint=processes.fingerprint(process.pid))
        _write_json(folder / "run.json", run)
    while True:
        try:
            code = process.wait()
            break
        except KeyboardInterrupt:
            continue
    _write_json(session_dir(root, name) / "exit.json", {"code": code, "ended": int(time.time())})
    return code


def follow(root, name, write, follow=False, poll=0.5):
    """Give the output of a headless session to `write`; with `follow`, keep
    giving it until the session ends."""
    import codecs
    session = load(root, name)
    if session and session.get("launcher") == "tmux":
        raise ItmError("%s runs in tmux, where its output is: tmux attach -t %s" % (name, TMUX_SESSION))
    if session and session.get("launcher") == "command":
        raise ItmError("%s runs in its window of the terminal (%s), where its output is." % (
            name, session.get("target") or session.get("title")))
    path = log_path(root, name)
    if not path.is_file():
        raise ItmError("%s has no output (%s)." % (name, path))
    # A character cut between two reads is joined, not replaced.
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    with open(str(path), "rb") as handle:
        while True:
            chunk = handle.read()
            if chunk:
                write(decoder.decode(chunk))
                continue
            if follow:
                # Read again: a launch may be writing it right now.
                session = load(root, name) or session
            if not follow or not alive(session):
                rest = decoder.decode(handle.read(), final=True)
                if rest:
                    write(rest)
                return
            time.sleep(poll)


# --- the actions of `itm autopilot`

def configure_logs(parser):
    parser.add_argument("session", metavar="<repo>@<n>",
                        help="the session: the repo and the issue number (<n> alone, if only one repo has it)")
    parser.add_argument("--follow", action="store_true", help="keep showing it until the session ends")


def execute_logs(args):
    root = config.require_root()
    name = args.session
    if "@" not in name:
        found = sorted(p.name for p in sessions_dir(root).glob("*-%s" % name)
                       if p.name.rsplit("-", 1)[-1] == name) if name.isdigit() else []
        if len(found) != 1:
            raise ItmError("Name the session as <repo>@<n>%s." % (
                ": there is more than one with %s (%s)" % (name, ", ".join(found)) if found else ""))
        repo, n = found[0].rsplit("-", 1)
        name = "%s@%s" % (repo, n)
    parse_name(name)

    def write(text):
        sys.stdout.write(text)
        sys.stdout.flush()

    follow(root, name, write, follow=args.follow)
    return 0


def configure__run(parser):
    parser.add_argument("session", metavar="<repo>@<n>")


def execute__run(args):
    root = config.require_root()
    parse_name(args.session)
    return run_session(root, args.session)
