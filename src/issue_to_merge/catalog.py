"""The catalog of repos of the work folder.

catalog/repos.tsv (versioned with the work folder): name, group and
description, separated by TAB. Lines that start with # are comments.

The cache of the account's repos (.itm/repos-cache.json, not versioned) is
written by `itm catalog refresh` and read by `itm catalog search`.
"""
import json
import os
from pathlib import Path

from .base import ItmError

CATALOG = "catalog/repos.tsv"
CACHE = ".itm/repos-cache.json"


def catalog_file(root):
    return Path(root) / CATALOG


def rows(path):
    """The TSV rows of a file, without comments or blank lines. A file that
    exists but cannot be read is an error, never an empty catalog."""
    path = Path(path)
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise ItmError("%s could not be read: %s" % (path, error))
    result = []
    for line in text.splitlines():
        line = line.rstrip("\r")
        if not line.strip() or line.startswith("#"):
            continue
        result.append(line.split("\t"))
    return result


def entry(root, name):
    """The row of the catalog for a repo, or None."""
    for row in rows(catalog_file(root)):
        if row and row[0] == name:
            return row
    return None


def field(row, index):
    """A 1-based field of a row (as in awk), or "" if it is not there."""
    return row[index - 1] if row and len(row) >= index else ""


def cache_file(root):
    return Path(root) / CACHE


def cache_entry(repo):
    """What the cache keeps of a repo of the API's listing."""
    return {
        "name": str(repo.get("name") or ""),
        "description": " ".join(str(repo.get("description") or "").split()),
        "visibility": str(repo.get("visibility") or ("private" if repo.get("private") else "public")),
        "archived": bool(repo.get("archived")),
    }


def write_cache(root, owner, repos):
    """Write the cache next to its final name and rename it, so a reader
    never sees it half written."""
    path = cache_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"owner": owner, "repos": sorted((cache_entry(r) for r in repos), key=lambda r: r["name"].lower())}
    temporary = path.with_name(path.name + ".tmp")
    if os.path.lexists(str(temporary)):
        os.unlink(str(temporary))
    with open(str(temporary), "w", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, indent=1)
        handle.write("\n")
    os.replace(str(temporary), str(path))
    return len(data["repos"])


def read_cache(root):
    """The cached repos (a list of dicts), or None without a cache. A cache
    that exists but cannot be read is an error, never an empty one."""
    path = cache_file(root)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        repos = data["repos"]
        if not isinstance(repos, list) or not all(isinstance(r, dict) and r.get("name") for r in repos):
            raise ValueError("repos is not a list of repos")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ItmError("%s could not be read (%s): run itm catalog refresh to write it again." % (path, error))
    return repos
