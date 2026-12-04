"""Shared basics: the error every command raises, how output is written and
how a text is read."""
import sys
from pathlib import Path


class ItmError(Exception):
    """An expected failure: the CLI prints its message and exits with 1, with
    no traceback. Anything else is a bug and keeps its traceback."""


def info(message=""):
    print(message)


def warn(message):
    print("Warning: " + message, file=sys.stderr)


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
