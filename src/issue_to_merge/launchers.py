"""The launchers of the autopilot: how a session is started, found and cut.

A launcher does four things and nothing else: open a session, say whether it
is alive, and close it. It never reads the screen. There are two:

  tmux      Linux and macOS, the default where tmux is installed. One window
            per session in the tmux session `itm-autopilot`: the person
            attaches with `tmux attach -t itm-autopilot` and can write to it.
  headless  Linux, macOS and Windows. The output goes to a file in .itm/
            (`itm autopilot logs <repo>@<n> [--follow]`). Off unless chosen
            with ITM_AUTOPILOT_LAUNCHER=headless in itm.env or
            .itm/config.env: a session nobody can see is a decision of the
            person.

Both start the same thing, `itm autopilot _run <repo>@<n>`, which reads the
agent's command (an argument list, its environment and its folder) from
.itm/autopilot/sessions/<repo>-<n>/command.json and starts it without a
shell. What the agent needs from the environment goes in that command: a
window of tmux starts with the environment of the tmux server, not with the
one of whoever launches it. The launcher keeps the pid of `_run` and its fingerprint
(processes.fingerprint) in session.json: a pid that was given to another
process is not the session.

Cutting a session is Ctrl+C first (through tmux, SIGINT to the group, or
CTRL_BREAK on Windows), so whatever runs inside can finish (`itm mutate`
restores its file); after the grace period, the process tree.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config, locks, processes
from .base import ItmError

LAUNCHERS = ("tmux", "headless")
TMUX_SESSION = "itm-autopilot"
NAME_RE = re.compile(r"^([A-Za-z0-9._-]+)@([0-9]+)$")
GRACE = 30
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
    os.replace(str(temporary), str(path))


def _read_json(path, what):
    try:
        with open(str(path), encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ItmError("%s could not be read (%s): %s" % (what, path, error))
    if not isinstance(data, dict):
        raise ItmError("%s is not understood (%s)." % (what, path))
    return data


def write_command(root, name, argv, env=None, cwd=None):
    """Leave the agent's command where `_run` reads it."""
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
                {"argv": list(argv), "env": env, "cwd": str(cwd) if cwd is not None else None})


def read_command(root, name):
    data = _read_json(session_dir(root, name) / "command.json", "The command of %s" % name)
    if data is None:
        raise ItmError("%s has no command (%s): the session is started by the autopilot, not by hand."
                       % (name, session_dir(root, name) / "command.json"))
    argv, env, cwd = data.get("argv"), data.get("env") or {}, data.get("cwd")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv) \
            or not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()) \
            or not (cwd is None or isinstance(cwd, str)):
        raise ItmError("The command of %s is not understood." % name)
    return argv, env, cwd


def load(root, name):
    """The session.json of `name`, or None."""
    return _read_json(session_dir(root, name) / "session.json", "The session %s" % name)


def log_path(root, name):
    return session_dir(root, name) / "output.log"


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
        return chosen
    if os.name != "nt" and shutil.which("tmux"):
        return "tmux"
    raise ItmError("There is no launcher: tmux is not installed%s. Install tmux, or choose sessions without a "
                   "screen with ITM_AUTOPILOT_LAUNCHER=headless in itm.env (their output goes to "
                   "`itm autopilot logs`)." % (" (and does not run on Windows)" if os.name == "nt" else ""))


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
    for stale in ("session.json", "exit.json"):
        try:
            (folder / stale).unlink()
        except FileNotFoundError:
            pass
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


def alive(session):
    return bool(session) and processes.alive(session.get("pid"), session.get("fingerprint"))


def close(session, grace=GRACE):
    """Cut the session: Ctrl+C, up to `grace` seconds to end, then the
    process tree. True if it ended with the Ctrl+C, False if it had to be
    cut (or had already ended: then None)."""
    if not alive(session):
        _tmux_forget(session)
        return None
    pid = session["pid"]
    if session.get("launcher") == "tmux" and session.get("target"):
        sent = _tmux_is_session(session) and \
            _tmux(["send-keys", "-t", session["target"], "C-c"]).returncode == 0
    else:
        sent = processes.interrupt(pid)
    deadline = time.monotonic() + (grace if sent else 0)
    while time.monotonic() < deadline:
        if not alive(session):
            _tmux_forget(session)
            return True
        time.sleep(0.2)
    # Checked again just before: the pid could have been given to another
    # process in the meantime.
    if alive(session):
        processes.kill_tree(pid)
        deadline = time.monotonic() + 10
        while alive(session) and time.monotonic() < deadline:
            time.sleep(0.1)
    _tmux_forget(session)
    if alive(session):
        raise ItmError("%s (pid %d) could not be cut." % (session.get("name"), pid))
    return False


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
    stay), only if it is still its window."""
    if session and session.get("launcher") == "tmux" and session.get("target") and _tmux_is_session(session):
        _tmux(["kill-window", "-t", session["target"]])


# --- `itm autopilot _run`

def run_session(root, name):
    """Start the agent of `name` and wait for it: the wrapper the launcher
    starts. The Ctrl+C reaches the agent (same group, same terminal); the
    wrapper does not end before it, so the launcher's pid stays the session
    until the agent ends. Returns the agent's exit code."""
    argv, env, cwd = read_command(root, name)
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
    import signal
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
