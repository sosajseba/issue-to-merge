"""The references of the rules that no longer resolve (`itm doctor --rules`).

The prose rules an agent reads grow with every improvement and are rarely
pruned: a rule can end up naming a command, an option, a file or a catalog
that is gone. This reads them and reports, with file and line:

  command   an `itm <command>` (or a subcommand) the installed itm does not have
  option    an option of a command the installed itm does not have
  catalog   a `catalog/<name>.tsv` neither itm nor the work folder defines
  setting   an `ITM_*` setting neither itm nor the work folder's itm.env defines
  link      a relative link between rule files whose target does not exist
  path      a path of the work folder (local rules only) that does not exist

What it reads: the code spans (`...`) of a line, and the lines of a fenced
code block that start with `itm ` (with their `\` continuations). A code span
that wraps to the next line is not read. A command is read up to the first
shell operator (`|`, `&&`, `;`, `>`), and a table row marked `coming (#<n>)`
is a command announced, not a stale one. Text in placeholders (`<n>`, `*`,
`?`, `...`) is not resolved. A path into `repos/<repo>/` is checked only when
that repo is cloned, a path git ignores in the work folder (local state that
may not exist yet) is not checked, and the paths of the base rules are not
checked at all: they describe any work folder, not this one. The catalogs
and settings that exist are the ones the package's sources name and, in a
work folder, its `catalog/*.tsv` and the keys of its itm.env.

A line that is right as it is (an example, a path made later) carries the
marker `<!-- itm-rules: ignore -->`: all its findings are left out and the
report lists the line, and says so when there is nothing left to silence.

Contradictions between rules are not checked: that is for a person to read.
"""
import argparse
import importlib
import os
import re
import shlex
import subprocess
from urllib.parse import unquote

MARKER = "<!-- itm-rules: ignore -->"

KINDS = ("command", "option", "catalog", "setting", "link", "path")

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))

CODE_SPAN = re.compile(r"`([^`\n]+)`")
FENCE = re.compile(r"^\s*(```|~~~)")
LINK = re.compile(r"\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
COMING = re.compile(r"\bcoming \(#\d+\)")
SHELL_OPERATORS = ("|", "||", "&&", ";", ">", ">>", "2>", "<", "&")
CATALOG = re.compile(r"(?<![\w./-])catalog/([A-Za-z0-9_-]+\.tsv)\b")
SETTING = re.compile(r"\bITM_[A-Z0-9_]*[A-Z0-9](?![A-Za-z0-9_*])")
COMMAND_NAME = re.compile(r"^[a-z][a-z-]*$")
SUBCOMMAND_NAME = re.compile(r"^[a-z_][a-z-]*$")
OPTION = re.compile(r"^--?[A-Za-z][A-Za-z0-9-]*$")
# A placeholder or a pattern: what it names is not one thing to look for.
PLACEHOLDER = re.compile(r"[<>*?{}\[\]$|]|\.\.\.")
# The local files of a work folder that are its rules.
LOCAL_FILES = ("AGENTS.md", "CLAUDE.md")
LOCAL_DIRS = ("knowledge",)


class Finding:
    def __init__(self, path, line, kind, text):
        self.path, self.line, self.kind, self.text = path, line, kind, text

    def __repr__(self):
        return "%s:%d: %s %s" % (self.path, self.line, self.kind, self.text)

    def __eq__(self, other):
        return isinstance(other, Finding) and repr(self) == repr(other)

    def __hash__(self):
        return hash(repr(self))


class Report:
    def __init__(self):
        self.findings = []
        self.silenced = []   # (path, line, whether it silenced something)


class Known:
    """What exists for the installed itm and the work folder: commands and
    their parsers, catalogs and settings. Read once per check."""

    def __init__(self, root=None):
        from .cli import COMMANDS
        self.commands = COMMANDS
        self.parsers = {}
        sources = package_text()
        self.catalogs = set(CATALOG.findall(sources))
        self.settings = set(SETTING.findall(sources))
        if root is not None:
            catalog_dir = os.path.join(str(root), "catalog")
            if os.path.isdir(catalog_dir):
                self.catalogs.update(name for name in os.listdir(catalog_dir) if name.endswith(".tsv"))
            from .config import MARKER as ENV_FILE, read_env_file
            self.settings.update(read_env_file(os.path.join(str(root), ENV_FILE)))

    def parser(self, name):
        if name not in self.parsers:
            module = importlib.import_module(".commands." + self.commands[name][0], __package__)
            parser = argparse.ArgumentParser(prog="itm " + name, add_help=True)
            module.configure(parser)
            self.parsers[name] = parser
        return self.parsers[name]


def package_text():
    """The text of the package's own Python sources: the catalogs and the
    settings it names are the ones it defines."""
    parts = []
    for folder, dirs, files in os.walk(PACKAGE_DIR):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            if name.endswith(".py"):
                with open(os.path.join(folder, name), encoding="utf-8") as handle:
                    parts.append(handle.read())
    return "\n".join(parts)


def options_of(parser):
    found = set()
    for action in parser._actions:  # noqa: SLF001 - argparse has no public listing
        found.update(action.option_strings)
    return found


def subparsers_of(parser):
    for action in parser._actions:  # noqa: SLF001
        if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
            return action.choices
    return None


def split_command(text):
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def check_command(text, known):
    """The findings of one `itm ...` reference: (kind, what)."""
    words = []
    for word in split_command(text)[1:]:
        if word in SHELL_OPERATORS or word.startswith(("$(", "2>")):
            break
        words.append(word)
    if not words:
        return []
    if words[0].startswith("-"):
        return [("option", "itm %s" % word) for word in words
                if OPTION.match(word.split("=", 1)[0]) and word.split("=", 1)[0] not in ("--version", "-h", "--help")]
    name = words[0]
    if not COMMAND_NAME.match(name):
        return []
    if name not in known.commands:
        return [("command", "itm %s" % name)]
    parser, label, rest = known.parser(name), "itm " + name, words[1:]
    allowed = options_of(parser)
    choices = subparsers_of(parser)
    if choices is not None and rest and not rest[0].startswith("-"):
        sub = rest[0]
        if sub in choices:
            parser, label, rest = choices[sub], "%s %s" % (label, sub), rest[1:]
            allowed = allowed | options_of(parser)
        elif SUBCOMMAND_NAME.match(sub):
            return [("command", "%s %s" % (label, sub))]
    found = []
    for word in rest:
        option = word.split("=", 1)[0]
        if OPTION.match(option) and option not in allowed:
            found.append(("option", "%s %s" % (label, option)))
    return found


def is_placeholder(text):
    return bool(PLACEHOLDER.search(text))


def git_ignores(root, rel):
    try:
        return subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "--", rel],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except OSError:
        return False


def check_path(text, root):
    """Whether a code span is a path of the work folder that does not exist.
    Only spans whose first part is at the root of the work folder count: the
    rest (a path of a repo, a git ref) is not a path of the work folder."""
    text = text.split("#", 1)[0]
    if (" " in text or "/" not in text or "://" in text or text.startswith(("-", "/", "~"))
            or is_placeholder(text) or ":" in text):
        return False
    parts = [part for part in text.split("/") if part]
    if not parts or parts[0] in (".", "..", ".git") or not os.path.exists(os.path.join(str(root), parts[0])):
        return False
    if parts[0] == "catalog" and text.endswith(".tsv"):
        return False   # a catalog: checked as such
    if parts[0] == "repos" and (len(parts) < 2 or not os.path.isdir(os.path.join(str(root), "repos", parts[1]))):
        return False   # a repo that is not cloned here
    return not os.path.exists(os.path.join(str(root), *parts)) and not git_ignores(root, "/".join(parts))


def check_link(target, source, root, top):
    """Whether a relative link of a rule file points to nothing."""
    if "://" in target or target.startswith(("mailto:", "#", "/")):
        return False
    target = unquote(target.split("#", 1)[0])
    if not target or is_placeholder(target):
        return False
    path = os.path.normpath(os.path.join(os.path.dirname(source), *target.split("/")))
    if root is not None:
        rel = os.path.relpath(path, str(root)).replace(os.sep, "/").split("/")
        if rel[0] == "repos" and (len(rel) < 2 or not os.path.isdir(os.path.join(str(root), "repos", rel[1]))):
            return False
    elif not path.startswith(top + os.sep):
        return True   # base rules link only to each other
    return not os.path.exists(path)


def check_file(path, label, known, report, root=None, top=None, paths=False):
    """Add to `report` the findings of one rule file, shown as `label`."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except (OSError, UnicodeDecodeError) as error:
        report.findings.append(Finding(label, 0, "file", "could not be read: %s" % error))
        return
    fenced = False
    command = None   # an itm command of a fenced block, while it continues with \\
    for number, line in enumerate(lines, 1):
        if FENCE.match(line):
            fenced, command = not fenced, None
            continue
        found, at = [], number
        if fenced:
            text = line.strip()
            if command is None:
                if text.startswith("$ "):
                    text = text[2:]
                if text.startswith("itm "):
                    command = (number, "")
            if command is not None:
                start, joined = command
                joined += " " + text.rstrip("\\").split(" #", 1)[0]
                if text.endswith("\\"):
                    command = (start, joined)
                    continue
                command, at = None, start
                found += check_command(joined.strip(), known)
        else:
            for span in CODE_SPAN.findall(line):
                if span.startswith("itm ") or span == "itm":
                    if not COMING.search(line):
                        found += check_command(span, known)
                elif paths and root is not None and check_path(span, root):
                    found.append(("path", span))
            for target in LINK.findall(CODE_SPAN.sub("", line)):
                if check_link(target, path, root, top or os.path.dirname(path)):
                    found.append(("link", target))
        for name in CATALOG.findall(line):
            if name not in known.catalogs:
                found.append(("catalog", "catalog/" + name))
        for name in SETTING.findall(line):
            if name not in known.settings:
                found.append(("setting", name))
        if MARKER in line:
            report.silenced.append((label, at, bool(found)))
            continue
        if not found:
            continue
        for kind, text in found:
            finding = Finding(label, at, kind, text)
            if finding not in report.findings:
                report.findings.append(finding)


def markdown_files(folder):
    found = []
    for current, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            if name.endswith(".md"):
                found.append(os.path.join(current, name))
    return found


def check_base(rules_dir, known=None):
    """The base rules (the package's, or the copy in .itm/rules/): commands,
    options, catalogs, settings and links between them."""
    known = known or Known()
    report = Report()
    for path in markdown_files(rules_dir):
        label = os.path.relpath(path, rules_dir).replace(os.sep, "/")
        check_file(path, label, known, report, top=os.path.normpath(rules_dir))
    return report


def check_work_folder(root):
    """The base rules of the work folder and its local ones (AGENTS.md,
    CLAUDE.md, knowledge/): two reports, base and local. Paths are checked
    only in the local ones."""
    root = str(root)
    known = Known(root)
    rules_dir = os.path.join(root, ".itm", "rules")
    base = Report()
    if os.path.isdir(rules_dir):
        for path in markdown_files(rules_dir):
            label = os.path.relpath(path, root).replace(os.sep, "/")
            check_file(path, label, known, base, root=root, top=os.path.normpath(rules_dir))
    local = Report()
    files = [os.path.join(root, name) for name in LOCAL_FILES if os.path.isfile(os.path.join(root, name))]
    for folder in LOCAL_DIRS:
        files += markdown_files(os.path.join(root, folder))
    for path in files:
        label = os.path.relpath(path, root).replace(os.sep, "/")
        check_file(path, label, known, local, root=root, paths=True)
    return base, local


def print_report(title, report):
    print(title)
    if not report.findings and not report.silenced:
        print("  in order")
    for finding in report.findings:
        print("  %s:%d: %s not found: %s" % (finding.path, finding.line, finding.kind, finding.text))
    for label, number, used in report.silenced:
        print("  %s:%d: silenced with %s%s" % (label, number, MARKER,
                                              "" if used else " (nothing to silence: remove it)"))
