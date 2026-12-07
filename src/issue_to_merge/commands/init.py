"""Create a work folder: the place where you and your agents operate your repos.

  itm init            in the current folder
  itm init my-work    in my-work (created if missing)

The folder gets:

  itm.env                  shared defaults; marks the folder as a work folder
  AGENTS.md                your local rules, on top of the rules of the package
  catalog/repos.tsv        the repos you work on: name, group, description
  knowledge/README.md      verified facts about your domain and your repos
  journal/requests/        one file per request: what was asked and what was done
  journal/analyses/        long analyses
  journal/improvements/    proposed changes to the rules and the tools
  repos/                   your repos, cloned on demand (not versioned)
  .gitignore               keeps repos/, .itm/ (personal settings) and journal/
                           (its own private repository: itm journal) out
  .itm/rules/              the base rules and their flows (not versioned)
  .claude/settings.json    the permissions of a manual session of Claude Code:
                           what it denies, what it asks and which itm commands
                           it runs without asking

It never overwrites your files: a file that already exists is kept as it is,
so running it again only adds what is missing. If a path exists with the wrong
kind (a file where a folder goes, or the other way around), nothing is written.

.itm/rules/ is the exception: it belongs to the package. Every run writes the
base rules of the installed version there (and that version in
.itm/rules/VERSION), so after an upgrade `itm init` brings them up to date.
Your rules go in AGENTS.md, which points to them; do not edit the copy.

The agent's permission settings are written through its adapter (Claude Code:
.claude/settings.json). If the file exists, the entries you added are kept and
only the missing ones of issue-to-merge are added; a file that is not valid
JSON stops the init before anything is written. An agent without such
settings is reported as unprotected.
"""
import os

from .. import __version__, agents
from ..base import ItmError

MARKER = "itm.env"

_ITM_ENV = """\
# Shared defaults of this work folder. Versioned: never put credentials,
# tokens or anything personal here (that goes in .itm/config.env, which is
# not versioned).
#
# This file also marks the folder as an issue-to-merge work folder.
"""

_AGENTS_MD = """\
# AGENTS.md

Local rules of this work folder, for any coding agent and for you.

**Read first the base rules: `.itm/rules/AGENTS.md`**, and the flows it links
to. They come with issue-to-merge (how a request is handled, branches,
confirmations, what the hooks control) and `itm init` writes them there; if
the folder is missing, run `itm init`. What you write here adds to them, and
wins where it is more specific: your conventions, your repos, what an agent
must ask you before doing.

## Layout

| Path | What is there |
| --- | --- |
| `itm.env` | Shared defaults |
| `.itm/rules/` | The base rules, from the package (not versioned) |
| `catalog/repos.tsv` | The repos you work on |
| `knowledge/` | Verified facts about your domain and your repos |
| `journal/` | Requests, analyses and proposed improvements |
| `repos/` | Your repos, cloned on demand (not versioned here) |

## Local rules

- (add yours here)
"""

# The reference every local AGENTS.md has to carry. AGENTS.md is the only
# guide it writes: any coding agent reads it, and none needs a file of its own.
RULES_REF = ".itm/rules/AGENTS.md"

_REPOS_TSV = """\
# The repos of this work folder. Columns separated by TAB:
#   name, group, description
"""

_KNOWLEDGE_README = """\
# Knowledge

Verified facts that an agent cannot read from the code: your domain, how a
repo is deployed, the traps of your environment. One topic per file, and only
what was checked.
"""

_GITIGNORE = """\
# Your repos are independent git repositories: they are not versioned here.
repos/
# Personal settings (identity, account): never versioned.
.itm/
# The journal is its own private repository (itm journal init).
journal/
"""

# (relative path, content) for files, (relative path, None) for folders. The
# order is the order in which they are reported.
LAYOUT = (
    (MARKER, _ITM_ENV),
    ("AGENTS.md", _AGENTS_MD),
    ("catalog", None),
    ("catalog/repos.tsv", _REPOS_TSV),
    ("knowledge", None),
    ("knowledge/README.md", _KNOWLEDGE_README),
    ("journal", None),
    ("journal/requests", None),
    ("journal/analyses", None),
    ("journal/improvements", None),
    ("repos", None),
    (".gitignore", _GITIGNORE),
)


# The base rules inside the package, and where they go in the work folder.
RULES_SOURCE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "rules")
RULES_TARGET = ".itm/rules"


def rule_files():
    """The relative paths (with /) of the base rules shipped in the package.
    Without them the package is broken: refuse instead of writing a work
    folder that points to nothing."""
    found = []
    for folder, dirs, files in os.walk(RULES_SOURCE):
        dirs.sort()
        for name in sorted(files):
            if name.endswith(".md"):
                rel = os.path.relpath(os.path.join(folder, name), RULES_SOURCE)
                found.append(rel.replace(os.sep, "/"))
    if "AGENTS.md" not in found:
        raise ItmError("the base rules are missing from the package (%s): reinstall issue-to-merge."
                       % RULES_SOURCE)
    return found


def configure(parser):
    parser.add_argument("folder", nargs="?", default=".",
                        help="the work folder (default: the current folder)")


def _check(root):
    """Everything that would stop the init, before writing anything."""
    if os.path.lexists(root) and not os.path.isdir(root):
        raise ItmError("%s exists and is not a folder." % root)
    problems = []
    for rel, content in LAYOUT:
        path = os.path.join(root, *rel.split("/"))
        if not os.path.lexists(path):
            continue
        if os.path.islink(path):
            problems.append("%s is a symbolic link" % rel)
        elif content is None and not os.path.isdir(path):
            problems.append("%s exists and is not a folder" % rel)
        elif content is not None and not os.path.isfile(path):
            problems.append("%s exists and is not a file" % rel)
    # .itm/rules/ is rewritten on every run: every folder on the way has to be
    # a real folder, and every rule a regular file (never a link, which would
    # make the write land somewhere else).
    targets = [".itm", RULES_TARGET]
    for rel in rule_files():
        parts = rel.split("/")
        for depth in range(1, len(parts)):
            targets.append(RULES_TARGET + "/" + "/".join(parts[:depth]))
        targets.append(RULES_TARGET + "/" + rel)
    targets.append(RULES_TARGET + "/VERSION")
    for rel in targets:
        path = os.path.join(root, *rel.split("/"))
        if not os.path.lexists(path):
            continue
        is_file = rel.endswith(".md") or rel.endswith("/VERSION")
        if os.path.islink(path):
            problems.append("%s is a symbolic link" % rel)
        elif is_file and not os.path.isfile(path):
            problems.append("%s exists and is not a file" % rel)
        elif not is_file and not os.path.isdir(path):
            problems.append("%s exists and is not a folder" % rel)
    for _, adapter in _agents():
        path = adapter.manual_settings_path(root)
        if path is not None:
            try:
                agents.check_settings_file(path)
            except ItmError as error:
                problems.append(str(error))
    if problems:
        raise ItmError("nothing was written:\n  " + "\n  ".join(problems))


def _agents():
    """(name, adapter) of every agent issue-to-merge knows."""
    return [(name, cls()) for name, cls in sorted(agents.ADAPTERS.items())]


def execute(args):
    root = os.path.abspath(args.folder)
    _check(root)
    already = os.path.isfile(os.path.join(root, MARKER))

    os.makedirs(root, exist_ok=True)
    created, kept = [], []
    for rel, content in LAYOUT:
        path = os.path.join(root, *rel.split("/"))
        if os.path.lexists(path):
            kept.append(rel)
            continue
        if content is None:
            os.mkdir(path)
        else:
            # "x": fail instead of overwriting if it appeared in the meantime.
            with open(path, "x", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
        created.append(rel)

    _write_rules(root)
    settings = _write_settings(root)

    if already:
        print("Work folder already initialized: %s" % root)
    else:
        print("Work folder created: %s" % root)
    for rel in created:
        print("  created  %s" % rel)
    for rel in kept:
        print("  kept     %s" % rel)
    print("  rules    %s/ (issue-to-merge %s)" % (RULES_TARGET, __version__))
    for line in settings:
        print(line)
    if "AGENTS.md" in kept and not _mentions(os.path.join(root, "AGENTS.md"), RULES_REF):
        print("Warning: AGENTS.md does not point to the base rules: add a line with %s" % RULES_REF)
    if not already:
        print("\nNext: write your local rules in AGENTS.md and open the folder with your agent.")
    return 0


def _write_settings(root):
    """The permission settings of a manual session, for each agent: the lines
    to report. An agent without them is reported, never skipped in silence."""
    lines = []
    for name, adapter in _agents():
        path = adapter.manual_settings_path(root)
        if path is None:
            lines.append("Warning: the agent %s has no permission settings: its manual sessions are unprotected."
                         % name)
            continue
        path, state, added = adapter.write_manual_settings(root)
        rel = os.path.relpath(str(path), root).replace(os.sep, "/")
        if state == "updated":
            lines.append("  updated  %s (%s, %d entries added)" % (rel, name, len(added)))
        else:
            lines.append("  %-8s %s (%s)" % (state, rel, name))
    return lines


def _write_rules(root):
    """Write the package's base rules into .itm/rules/, replacing each file in
    one step (a reader never sees half a file)."""
    target = os.path.join(root, *RULES_TARGET.split("/"))
    files = [(rel, os.path.join(RULES_SOURCE, *rel.split("/"))) for rel in rule_files()]
    for rel, source in files:
        with open(source, encoding="utf-8") as handle:
            content = handle.read()
        _replace(os.path.join(target, *rel.split("/")), content)
    _replace(os.path.join(target, "VERSION"), __version__ + "\n")


def _replace(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    if os.path.lexists(temporary):
        os.unlink(temporary)  # a leftover, or a link: never write through it
    with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    os.replace(temporary, path)


def _mentions(path, needle):
    try:
        with open(path, encoding="utf-8") as handle:
            return needle in handle.read()
    except (OSError, UnicodeDecodeError):
        return False
