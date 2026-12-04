"""Create a work folder: the place where you and your agents operate your repos.

  itm init            in the current folder
  itm init my-work    in my-work (created if missing)

The folder gets:

  itm.env                  shared defaults; marks the folder as a work folder
  AGENTS.md                your local rules, on top of the rules of the package
  CLAUDE.md                points to AGENTS.md, for agents that read CLAUDE.md
  catalog/repos.tsv        the repos you work on: name, group, description
  knowledge/README.md      verified facts about your domain and your repos
  journal/requests/        one file per request: what was asked and what was done
  journal/analyses/        long analyses
  journal/improvements/    proposed changes to the rules and the tools
  repos/                   your repos, cloned on demand (not versioned)
  .gitignore               keeps repos/ and .itm/ (personal settings) out

It never overwrites: a file that already exists is kept as it is, so running
it again only adds what is missing. If a path exists with the wrong kind (a
file where a folder goes, or the other way around), nothing is written.
"""
import os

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

The base rules (how a request is handled, branches, confirmations, what the
hooks control) come with issue-to-merge. What you write here adds to them:
your conventions, your repos, what an agent must ask you before doing.

## Layout

| Path | What is there |
| --- | --- |
| `itm.env` | Shared defaults |
| `catalog/repos.tsv` | The repos you work on |
| `knowledge/` | Verified facts about your domain and your repos |
| `journal/` | Requests, analyses and proposed improvements |
| `repos/` | Your repos, cloned on demand (not versioned here) |

## Local rules

- (add yours here)
"""

_CLAUDE_MD = "@AGENTS.md\n"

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
"""

# (relative path, content) for files, (relative path, None) for folders. The
# order is the order in which they are reported.
LAYOUT = (
    (MARKER, _ITM_ENV),
    ("AGENTS.md", _AGENTS_MD),
    ("CLAUDE.md", _CLAUDE_MD),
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
    if problems:
        raise ItmError("nothing was written:\n  " + "\n  ".join(problems))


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

    if already:
        print("Work folder already initialized: %s" % root)
    else:
        print("Work folder created: %s" % root)
    for rel in created:
        print("  created  %s" % rel)
    for rel in kept:
        print("  kept     %s" % rel)
    if not already:
        print("\nNext: write your local rules in AGENTS.md and open the folder with your agent.")
    return 0
