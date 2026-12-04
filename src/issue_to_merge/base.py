"""Shared basics: the error every command raises and how output is written."""
import sys


class ItmError(Exception):
    """An expected failure: the CLI prints its message and exits with 1, with
    no traceback. Anything else is a bug and keeps its traceback."""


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
