"""The helper agents and skills of the work folder's agent: what `itm init`
installs and `itm doctor` lists.

Three helper agents (readers, with read-only tools and their own effort) and
two skills ship in the package, in agent_files/<agent>/, for each agent whose adapter supports them
(`helpers` in agents.py; Claude Code first, in .claude/):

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
whose adapter has no support for helpers, is reported, never an error.

A person's edits are never overwritten. `.itm/agent-files.json` keeps the
fingerprint of what itm wrote: a file that still has it is replaced by the
version of the package; one that does not (edited, written before that
record existed, or on a copy without .itm/, such as another machine) is kept
as it is. Line endings do not count: a checkout that turns LF into CRLF is
not an edit.
"""
import hashlib
import json
import os
from pathlib import Path

from . import agents
from .base import ItmError, warn

AGENT_VARIABLE = "ITM_AGENT"
DEFAULT_AGENT = "claude"
SOURCE = Path(os.path.dirname(os.path.abspath(__file__))) / "agent_files"
MANIFEST = ".itm/agent-files.json"

MISSING, CURRENT, OUTDATED, EDITED = "missing", "current", "outdated", "edited"


def agent_name(cfg):
    return (cfg.get(AGENT_VARIABLE, DEFAULT_AGENT) if cfg is not None else DEFAULT_AGENT).strip().lower() \
        or DEFAULT_AGENT


def files_for(cfg):
    """(agent, files, reason): files is a list of (path in the work folder,
    source in the package), or None with the reason when nothing is installed
    for this agent."""
    name = agent_name(cfg)
    if name == "none":
        return name, None, "%s=none: no helper agents or skills are installed" % AGENT_VARIABLE
    adapter = agents.ADAPTERS.get(name)
    if adapter is None:
        return name, None, ("there is no adapter for the agent %r: no helper agents or skills are installed, and "
                            "its session does that work itself" % name)
    if not adapter.helpers:
        return name, None, ("the agent %r has no support for helper agents or skills: its session does that work "
                            "itself" % name)
    folder, target = adapter.helpers
    source = SOURCE / folder
    found = []
    for current, dirs, names in os.walk(str(source)):
        dirs.sort()
        for file_name in sorted(names):
            if file_name.endswith(".md"):
                path = Path(current) / file_name
                rel = path.relative_to(source).as_posix()
                found.append((target + "/" + rel, path))
    if not found:
        raise ItmError("the helper files of %s are missing from the package (%s): reinstall issue-to-merge."
                       % (name, source))
    return name, found, None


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


def install(root, cfg):
    """Install or update the helpers. (agent, [(path, what was done)], reason)."""
    name, files, reason = files_for(cfg)
    if files is None:
        return name, [], reason
    manifest = read_manifest(root)
    done = []
    for rel, source in files:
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
    _replace(Path(root) / MANIFEST, (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return name, done, None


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
