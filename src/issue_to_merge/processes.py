"""Processes started by itm: a fingerprint of their start time, whether one
is still alive, the interrupt (Ctrl+C) and the cut of its whole tree.

A pid alone does not name a process for long: once it ends, the system can
give the same number to another one. Whoever keeps a pid to look at it later
(the sessions of the autopilot) keeps its fingerprint too, and a process with
that pid and another start time is not the one it started:

  Linux    the start time of /proc/<pid>/stat, in ticks since boot, with the
           boot id (/proc/sys/kernel/random/boot_id)
  macOS    `ps -o lstart=` (and the BSDs, by the same ps)
  Windows  the creation time of GetProcessTimes

A process that cannot be looked at, or whose answer is not understood, has no
fingerprint: it is not taken as alive.

The tree is cut as `itm test` and `itm mutate` cut theirs: on Linux and macOS
a SIGKILL to the process group (the process was started in a session of its
own), on Windows `taskkill /T /F`. Before the cut comes the interrupt, so that
what runs inside (`itm mutate`, restoring a file) can finish: SIGINT to the
group, or CTRL_BREAK on Windows to the process group the process leads.
"""
import os
import signal
import subprocess
import sys
from contextlib import contextmanager

STILL_ACTIVE = 259


def apart():
    """The Popen options that start a process leading its own group: its tree
    can be interrupted and cut without touching itm."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def kill_tree(pid):
    """Cut the process `pid` and everything in its group (on Windows, its
    tree). A process that no longer exists is not an error."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        return
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def interrupt(pid):
    """Ctrl+C to the group that `pid` leads: SIGINT on Linux and macOS,
    CTRL_BREAK on Windows (a process group started apart does not receive
    CTRL_C). False if it could not be sent: on Windows, CTRL_BREAK reaches
    only a group on the console of the sender."""
    try:
        if os.name == "nt":
            os.kill(pid, signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(pid, signal.SIGINT)
    except (OSError, ValueError):
        return False
    return True


def wait(process, step=0.2):
    """process.wait() in short slices: on Windows a CTRL_BREAK (SIGBREAK) is
    only handled when the main thread runs Python again, never inside one
    long wait."""
    while True:
        try:
            return process.wait(timeout=step)
        except subprocess.TimeoutExpired:
            continue


@contextmanager
def interrupts_raise():
    """While inside, a SIGTERM (Linux, macOS) or a CTRL_BREAK (Windows) raises
    KeyboardInterrupt in the main thread, as Ctrl+C does: whoever cuts the
    command (an agent, the autopilot) goes through its finally blocks, and a
    mutated file is restored. Outside the main thread it changes nothing."""
    import threading
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    wanted = [signal.SIGBREAK] if os.name == "nt" else [signal.SIGTERM]

    def raised(signum, frame):
        raise KeyboardInterrupt()

    previous = [(s, signal.signal(s, raised)) for s in wanted]
    try:
        yield
    finally:
        for s, handler in previous:
            signal.signal(s, handler)


# --- the fingerprint

def fingerprint(pid):
    """A text that changes if `pid` is given to another process, or None if
    there is no live process with that pid (a zombie is not alive)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if os.name == "nt":
        return _windows(pid)
    if sys.platform.startswith("linux"):
        return _linux(pid)
    return _ps(pid)


def alive(pid, expected):
    """True only if `pid` is alive and is still the process of `expected`."""
    if not expected:
        return False
    current = fingerprint(pid)
    return current is not None and current == expected


def _linux(pid):
    try:
        with open("/proc/%d/stat" % pid, "rb") as handle:
            stat = handle.read().decode("ascii", "replace")
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as handle:
            boot = handle.read().strip()
    except OSError:
        return None
    # The name, between parentheses, can hold spaces and parentheses: the
    # fields start after the last ")". The state is field 3, the start
    # time field 22.
    fields = stat.rpartition(")")[2].split()
    if len(fields) < 20 or not fields[19].isdigit() or not boot:
        return None
    if fields[0] in ("Z", "X", "x"):
        return None
    return "linux:%s:%s" % (boot, fields[19])


def _ps(pid):
    # The start time is shown in the local time: the same zone always.
    env = dict(os.environ, LC_ALL="C", LANG="C", TZ="UTC")
    try:
        out = subprocess.run(["ps", "-o", "stat=", "-o", "lstart=", "-p", str(pid)], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=env, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    words = out.stdout.decode("ascii", "replace").split()
    # The state, then the start: "Ss Sun Dec  6 10:00:00 2026".
    if out.returncode != 0 or len(words) < 6:
        return None
    if words[0].startswith("Z"):
        return None
    return "ps:%s" % " ".join(words[1:])


def _windows(pid):
    import ctypes
    from ctypes import wintypes
    if not 0 < pid < 2 ** 32:
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != STILL_ACTIVE:
            return None
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
            return None
        created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        return "windows:%d" % created
    finally:
        kernel.CloseHandle(handle)
