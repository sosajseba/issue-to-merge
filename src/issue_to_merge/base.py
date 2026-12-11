"""Shared basics: the error every command raises, how output is written and
how a text is read."""
import os
import sys
import time
from pathlib import Path

# On Windows a file that another process has open for a moment (an antivirus
# that scans what was just written, the reader of another command) cannot be
# opened or replaced: PermissionError. It is tried again for a short while.
WINDOWS = os.name == "nt"
RETRY_SHARING = WINDOWS
SHARING_ATTEMPTS = 20
SHARING_PAUSE = 0.1


class ItmError(Exception):
    """An expected failure: the CLI prints its message and exits with 1, with
    no traceback. Anything else is a bug and keeps its traceback."""


def info(message=""):
    print(message)


def warn(message):
    print("Warning: " + message, file=sys.stderr)


def shared_file(action, *args):
    """action(*args): on Windows, tried again for up to about two seconds
    while the file is refused with PermissionError, then the error as it
    is. On other systems a PermissionError is not transient."""
    attempt = 1
    while True:
        try:
            return action(*args)
        except PermissionError:
            if not RETRY_SHARING or attempt >= SHARING_ATTEMPTS:
                raise
            attempt += 1
            time.sleep(SHARING_PAUSE)


def is_terminal(stream):
    """True if the stream is a terminal where a person can answer: the check
    that tells a person at a terminal from an automated run. On Windows
    isatty() is also true for the NUL device (stdin from `< NUL`, or
    subprocess.DEVNULL from a parent process), so there the stream also has to
    be a console. A stream without a file descriptor (a fake in the tests) is
    taken at its isatty()."""
    try:
        if not stream.isatty():
            return False
    except (AttributeError, ValueError):
        return False
    if not WINDOWS:
        return True
    try:
        descriptor = stream.fileno()
    except (AttributeError, OSError, ValueError):
        return True
    return windows_console(descriptor)


def windows_console(descriptor):
    """True if the file descriptor is a Windows console: GetConsoleMode
    answers only for a console, not for NUL or another character device. If
    it cannot be asked, it is not one."""
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes
        handle = msvcrt.get_osfhandle(descriptor)
        mode = wintypes.DWORD()
        get_mode = ctypes.WinDLL("kernel32", use_last_error=True).GetConsoleMode
        get_mode.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        get_mode.restype = wintypes.BOOL
        return bool(get_mode(handle, ctypes.byref(mode)))
    except (ImportError, AttributeError, OSError, ValueError):
        return False


def prepare_output():
    """Output to a pipe (an agent, a redirect) goes in UTF-8; a console already
    gets Unicode. A character that cannot be encoded is replaced instead of
    stopping the command."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream.isatty():
                stream.reconfigure(errors="replace")
            else:
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def read_text(path, what="the text", stdin=None):
    """The content of a file, or of the standard input when the path is "-"
    (as in git): UTF-8, without carriage returns. Fails closed when the file
    does not exist or is not UTF-8, and when the standard input is not UTF-8
    or comes empty. `stdin` (a binary stream) is for the tests."""
    if path == "-":
        stream = stdin if stdin is not None else sys.stdin.buffer
        try:
            text = stream.read().decode("utf-8")
        except UnicodeDecodeError:
            raise ItmError("The standard input is not UTF-8: %s was not read." % what)
        text = text.lstrip("﻿").replace("\r", "")
        if not text.strip():
            raise ItmError("The standard input came empty: %s is missing." % what)
        return text
    if not Path(path).is_file():
        raise ItmError("%s does not exist." % path)
    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ItmError("%s is not UTF-8: %s was not read." % (path, what))
    except OSError as error:
        raise ItmError("%s could not be read: %s." % (path, error.strerror))
    return text.lstrip("﻿").replace("\r", "")
