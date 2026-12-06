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


CREATE_BREAKAWAY_FROM_JOB = 0x01000000
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


def apart(outlive=False):
    """The Popen options that start a process leading its own group: its tree
    can be interrupted and cut without touching itm.

    With `outlive` (an autopilot session), it must also outlive whoever
    starts it. On Linux and macOS a session of its own is enough: neither the
    end of the pass nor the scheduler cutting the pass's group reaches it.
    On Windows a scheduled task runs in a job object that ends with the task,
    so the process is started out of it (CREATE_BREAKAWAY_FROM_JOB). A job
    that does not let it out and ends its processes when it closes would end
    the session with the pass: that start is refused (fails closed)."""
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP
        if outlive:
            flags |= _breakaway()
        return {"creationflags": flags}
    return {"start_new_session": True}


def _job_limits():
    """The limit flags of the job this process runs in, or None if it runs in
    none (Windows only). ItmError if they cannot be read."""
    import ctypes
    from ctypes import wintypes
    from .base import ItmError

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    kernel.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                                 ctypes.POINTER(wintypes.DWORD)]
    inside = wintypes.BOOL()
    if not kernel.IsProcessInJob(kernel.GetCurrentProcess(), None, ctypes.byref(inside)):
        raise ItmError("Whether this process runs in a job could not be read (error %d): the session is not "
                       "started." % ctypes.get_last_error())
    if not inside.value:
        return None
    info = Extended()
    # 9: JobObjectExtendedLimitInformation; a null handle is the job of this process.
    if not kernel.QueryInformationJobObject(None, 9, ctypes.byref(info), ctypes.sizeof(info), None):
        raise ItmError("The limits of the job this process runs in could not be read (error %d): the session is "
                       "not started." % ctypes.get_last_error())
    return info.BasicLimitInformation.LimitFlags


def _breakaway():
    """The creation flag that starts a process out of the job of this one, if
    it runs in one (Windows only)."""
    from .base import ItmError
    limits = _job_limits()
    if limits is None or limits & JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK:
        return 0
    if limits & JOB_OBJECT_LIMIT_BREAKAWAY_OK:
        return CREATE_BREAKAWAY_FROM_JOB
    if limits & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE:
        raise ItmError("This process runs in a job that ends its processes when it closes and does not let them "
                       "out: a session started from here would end with it. Run the pass from a scheduled task of "
                       "`itm autopilot install`, from `itm autopilot loop` or by hand.")
    return 0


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
