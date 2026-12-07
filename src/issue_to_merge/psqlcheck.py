"""The check of a file that a repo hands to psql (itm seed, with the seed
input `psql` declared in catalog/instances.tsv): psql runs a system command
with some of its meta-commands, and a seed file is data for an instance, not a
way to run commands on the machine.

The file is read as psql reads it: strings ('...', E'...', $tag$...$tag$),
quoted identifiers and comments do not count; a backslash outside them starts
a meta-command, which runs to the end of the line; and :name outside them is a
variable, whose value psql reads again as if it were in the file (and \\gset
can build that value at run time). Where the reading could differ from psql's
(an xe'...', an x$a$, nested comments, an unclosed string in a meta-command),
the text is taken as code: the check fails closed.

Refused: \\!, an output to a pipe (\\o, \\g, \\gx, \\w with |), backticks in a
meta-command, \\copy ... program, the editor (\\e, \\ef, \\ev), \\i and \\ir
(another file nobody checked) and an unquoted variable. Quoted variables
(:'value', :"identifier"), \\set, \\gset, \\echo, \\if and \\pset keep working.
"""
import re

from .base import ItmError

# The meta-commands of psql that start with e and do not open the editor.
NOT_EDITOR = ("echo", "encoding", "errverbose", "elif", "else", "endif")
DOLLAR_TAG = re.compile(r"\$([A-Za-z_\x80-￿][A-Za-z0-9_\x80-￿]*)?\$")


def _name_char(c):
    """Whether c can follow an identifier of psql (letter, digit, _, $ or not ASCII)."""
    return c.isalnum() or c in "_$" or ord(c) > 127


def _variable_char(c):
    """Whether c can be part of the name of a psql variable."""
    return c.isalnum() or c == "_" or ord(c) > 127


def _unquoted_variable(text, at):
    """Whether an unquoted variable starts at text[at] (a ':' that is not part
    of a '::' already skipped)."""
    following = text[at + 1] if at + 1 < len(text) else ""
    return bool(following) and _variable_char(following)


def _first_unquoted_variable(text):
    """The position of the first unquoted variable of text, or -1. '::' is a
    cast: it is skipped whole, as psql does."""
    i = text.find(":")
    while i >= 0:
        if text.startswith("::", i):
            i = text.find(":", i + 2)
            continue
        if _unquoted_variable(text, i):
            return i
        i = text.find(":", i + 1)
    return -1


def _meta_command(line):
    """Why a meta-command line (what follows the backslash, up to the end of
    the line) can run a system command, or None. It checks every backslash of
    the line (\\\\ separates two) without looking at quotes: it fails
    closed."""
    if "`" in line:
        return "backticks in a meta-command (psql runs them as a command)"
    if _first_unquoted_variable(line) >= 0:
        return "an unquoted variable in a meta-command (:name; quote it, :'name')"
    for part in line.split("\\"):
        name = re.match(r"[^\s]*", part).group(0)
        if name.startswith("!"):
            return "\\! runs a system command"
        if name.startswith("e") and name not in NOT_EDITOR:
            return "\\%s opens an editor" % name
        if name.startswith("i") and name != "if":
            return "\\%s includes another file, which was not checked" % name
        if name[:1] in ("o", "g", "w") and "|" in part:
            return "\\%s with | sends the output to a system command" % name
        if name.lower().startswith("copy") and "program" in part.lower():
            return "\\copy ... program runs a system command"
    return None


def check(sql):
    """ItmError if the text carries anything with which psql runs a system
    command, naming the line; None otherwise."""
    n, size, line = 0, len(sql), 1

    def refuse(reason):
        raise ItmError("Line %d has %s: nothing is seeded. A seed file for psql is SQL with the meta-commands "
                       "that stay inside psql (\\set, \\gset, :'variable')." % (line, reason))

    def past(end, start):
        """The index after the first end from start, or the end of the text."""
        i = sql.find(end, start)
        return size if i < 0 else i + len(end)

    while n < size:
        c = sql[n]
        previous = sql[n - 1] if n else ""
        if c == "\n":
            line += 1
            n += 1
        elif c == "\\":
            end = sql.find("\n", n)
            end = size if end < 0 else end
            reason = _meta_command(sql[n + 1:end])
            if reason:
                refuse(reason)
            n = end
        elif sql.startswith("--", n):
            end = sql.find("\n", n)
            n = size if end < 0 else end
        elif sql.startswith("/*", n):
            end = past("*/", n + 2)
            line += sql.count("\n", n, end)
            n = end
        elif c == ":":
            if not sql.startswith("::", n) and _unquoted_variable(sql, n):
                name = re.match(r"[^\s;,)]*", sql[n + 1:]).group(0)[:40]
                refuse("an unquoted variable (:%s; quote it, :'%s' or :\"%s\")" % (name, name, name))
            n += 2 if sql.startswith("::", n) else 1
        elif c == "'":
            escapes = previous != "" and previous in "eE" and not (n > 1 and _name_char(sql[n - 2]))
            i = n + 1
            while i < size:
                if escapes and sql[i] == "\\":
                    i += 2
                    continue
                if sql[i] == "'":
                    if sql.startswith("''", i):
                        i += 2
                        continue
                    break
                i += 1
            line += sql.count("\n", n, min(i + 1, size))
            n = i + 1
        elif c == '"':
            end = past('"', n + 1)
            line += sql.count("\n", n, end)
            n = end
        elif c == "$" and not (previous and _name_char(previous)):
            tag = DOLLAR_TAG.match(sql, n)
            if tag:
                start = n + len(tag.group(0))
                end = past(tag.group(0), start)
                line += sql.count("\n", n, end)
                n = end
            else:
                n += 1
        else:
            n += 1
    return None


def check_bytes(content):
    """check() on a file's bytes: one that is not UTF-8 is refused, since it
    cannot be read as psql would."""
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        raise ItmError("The file is not UTF-8: it cannot be checked as psql reads it, and nothing is seeded.")
    if text.startswith("﻿"):
        text = text[1:]
    return check(text)
