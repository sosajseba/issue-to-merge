"""The helper agents and skills of the work folder's agent: what `itm init`
installs and `itm doctor` lists.

Three helper agents (readers, with read-only tools and their own effort) and
two skills ship in the package, in agent_files/claude/: one source for every
agent, each taking them in the form it loads (`helpers` of its adapter in
agents.py):

  Claude Code, Grok Build   .claude/agents/ and .claude/skills/, as they are
  Codex                     the skills in .agents/skills/ of the work folder
                            (where Codex reads a project's skills), as they
                            are; the helper agents as roles of subagents on
                            the command line of its session (codex.py),
                            built from the same definitions by readers()

  explorer        finds where something is in a repo and returns the paths
                  and the lines
  output-reader   reads a saved test, `itm mutate` or CI output and reports
                  each failing case
  reviewer        reviews a diff or an analysis saved in a file against the
                  code it touches
  request         the request flow, pointing to .itm/rules/
  development     the development flow, pointing to .itm/rules/

The agent of the work folder is ITM_AGENT (itm.env or .itm/config.env),
`claude` by default; `none` installs nothing. An agent without an adapter, or
whose adapter has no support for helpers, is reported, never an error. A
Codex session gets its skills also when the work folder's agent is another:
`itm codex` and the launch of an autopilot session install them first
(install_for).

A person's edits are never overwritten. `.itm/agent-files.json` keeps the
fingerprint of what itm wrote: a file that still has it is replaced by the
version of the package; one that does not (edited, written before that
record existed, or on a copy without .itm/, such as another machine) is kept
as it is. Line endings do not count: a checkout that turns LF into CRLF is
not an edit.
"""
import collections
import hashlib
import json
import os
import re
from pathlib import Path

from . import agents
from .base import ItmError, warn

AGENT_VARIABLE = "ITM_AGENT"
DEFAULT_AGENT = "claude"
SOURCE = Path(os.path.dirname(os.path.abspath(__file__))) / "agent_files"
MANIFEST = ".itm/agent-files.json"

MISSING, CURRENT, OUTDATED, EDITED = "missing", "current", "outdated", "edited"

# The definitions of the helper agents and the skills, for every agent.
READERS = SOURCE / "claude" / "agents"
SKILLS = SOURCE / "claude" / "skills"
# The level of the model each helper agent names in its definition (Claude
# Code's aliases): another agent runs it on its own model of that level.
READER_LEVELS = {"haiku": "small", "sonnet": "medium", "opus": "large"}
# The tools a helper agent may have: it reads, it never edits or runs.
READER_TOOLS = ("Read", "Grep", "Glob")

Reader = collections.namedtuple("Reader", "name description level effort instructions")


def agent_name(cfg):
    return (cfg.get(AGENT_VARIABLE, DEFAULT_AGENT) if cfg is not None else DEFAULT_AGENT).strip().lower() \
        or DEFAULT_AGENT


def files_for(cfg, name=None):
    """(agent, files, reason): files is a list of (path in the work folder,
    source in the package), or None with the reason when nothing is installed
    for this agent (name, or the work folder's)."""
    name = name or agent_name(cfg)
    if name == "none":
        return name, None, "%s=none: no helper agents or skills are installed" % AGENT_VARIABLE
    adapter = agents.ADAPTERS.get(name)
    if adapter is None:
        return name, None, ("there is no adapter for the agent %r: no helper agents or skills are installed, and "
                            "its session does that work itself" % name)
    if not adapter.helpers:
        return name, None, ("the agent %r has no support for helper agents or skills: its session does that work "
                            "itself" % name)
    found = []
    for folder, target in adapter.helpers:
        source = SOURCE / folder
        before = len(found)
        for current, dirs, names in os.walk(str(source)):
            dirs.sort()
            for file_name in sorted(names):
                if file_name.endswith(".md"):
                    path = Path(current) / file_name
                    rel = path.relative_to(source).as_posix()
                    found.append((target + "/" + rel, path))
        if len(found) == before:
            raise ItmError("the helper files of %s are missing from the package (%s): reinstall issue-to-merge."
                           % (name, source))
    return name, found, None


def frontmatter(text):
    """(keys, body) of a definition: the lines `key: value` between the
    first two `---` lines, and the text after them. ItmError if it has none."""
    found = re.match(r"\A---\n(.*?)\n---\n(.*)\Z", text.replace("\r\n", "\n"), re.DOTALL)
    if not found:
        raise ItmError("a helper definition without its frontmatter")
    keys = {}
    for line in found.group(1).splitlines():
        key, separator, value = line.partition(":")
        if not separator:
            raise ItmError("a line of a frontmatter that is not key: value (%r)" % line)
        keys[key.strip()] = value.strip()
    return keys, found.group(2).strip() + "\n"


def readers():
    """The helper agents, from the definitions Claude Code gets, for an
    agent that takes them in another form. A definition another agent could
    not run as it is (a model without a level, an effort it does not know, a
    tool that is not a reader's) is an ItmError: the package is broken."""
    found = []
    for path in sorted(READERS.glob("*.md")):
        keys, body = frontmatter(path.read_text(encoding="utf-8"))
        name, level = keys.get("name"), READER_LEVELS.get(keys.get("model"))
        tools = [tool.strip() for tool in keys.get("tools", "").split(",")]
        if name != path.stem or not keys.get("description") or level is None \
                or keys.get("effort") not in agents.EFFORTS or not set(tools) <= set(READER_TOOLS):
            raise ItmError("the helper agent %s of the package cannot be given to another agent: reinstall "
                           "issue-to-merge." % path)
        found.append(Reader(name, keys["description"], level, keys["effort"], body))
    if not found:
        raise ItmError("the helper agents are missing from the package (%s): reinstall issue-to-merge." % READERS)
    return found


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()


def read_manifest(root):
    """{path: fingerprint} of what itm wrote. Anything it cannot read counts
    as empty: every existing file is then kept, never overwritten."""
    path = Path(root) / MANIFEST
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        warn("%s could not be read: every helper file that exists is kept as it is" % MANIFEST)
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def _shipped(source):
    # Normalized to LF, as it is written: a checkout with CRLF ships the same.
    return source.read_bytes().replace(b"\r\n", b"\n")


def state(root, rel, source, manifest):
    path = Path(root) / rel
    if not path.is_file():
        return MISSING
    try:
        present = fingerprint(path.read_bytes().replace(b"\r\n", b"\n"))
    except OSError:
        return EDITED
    if present == fingerprint(_shipped(source)):
        return CURRENT
    if manifest.get(rel) == present:
        return OUTDATED
    return EDITED


def install(root, cfg, name=None):
    """Install or update the helpers of the agent name (the work folder's by
    default). (agent, [(path, what was done)], reason)."""
    name, files, reason = files_for(cfg, name)
    if files is None:
        return name, [], reason
    manifest = read_manifest(root)
    done = []
    for rel, source in files:
        _no_links(root, rel)
        current = state(root, rel, source, manifest)
        content = _shipped(source)
        if current in (MISSING, OUTDATED):
            _replace(Path(root) / rel, content)
            done.append((rel, "created" if current == MISSING else "updated"))
        elif current == CURRENT:
            done.append((rel, "up to date"))
        else:
            done.append((rel, "kept: edited"))
            continue
        manifest[rel] = fingerprint(content)
    _no_links(root, MANIFEST)
    _replace(Path(root) / MANIFEST, (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return name, done, None


def install_for(root, cfg, name):
    """install() for the agent of a session about to open (Codex: itm codex,
    the autopilot), whatever the work folder's agent is: the lines to report
    of what changed, or ItmError if it cannot be written."""
    try:
        _, done, _ = install(root, cfg, name)
    except OSError as error:
        raise ItmError("the helpers of %s could not be written in the work folder: %s" % (name, error))
    return ["%s (%s)" % (rel, what) for rel, what in done if what in ("created", "updated")]


def _no_links(root, rel):
    """Every folder on the way to a helper file, and the file, is not a link:
    a write through one would land outside the work folder."""
    path = Path(root)
    for part in rel.split("/"):
        path = path / part
        if os.path.islink(str(path)):
            raise ItmError("%s is a symbolic link: the helpers are not written through it" % path)


def report(root, cfg):
    """(agent, [(path, state)], reason) without writing anything."""
    name, files, reason = files_for(cfg)
    if files is None:
        return name, [], reason
    manifest = read_manifest(root)
    return name, [(rel, state(root, rel, source, manifest)) for rel, source in files], None


def targets(cfg):
    """Every path init writes for the helpers, folders first: what its check
    of links and kinds covers. [(path, is a file)]."""
    _, files, _ = files_for(cfg)
    found, seen = [], set()
    for rel, _ in files or ():
        parts = rel.split("/")
        for depth in range(1, len(parts)):
            folder = "/".join(parts[:depth])
            if folder not in seen:
                seen.add(folder)
                found.append((folder, False))
        found.append((rel, True))
    found.append((MANIFEST, True))
    return found


def _replace(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    if os.path.lexists(str(temporary)):
        os.unlink(str(temporary))  # a leftover, or a link: never write through it
    with open(str(temporary), "wb") as handle:
        handle.write(content)
    os.replace(str(temporary), str(path))
