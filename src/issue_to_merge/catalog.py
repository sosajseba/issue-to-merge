"""The catalog of repos of the work folder.

catalog/repos.tsv (versioned with the work folder): name, group and
description, separated by TAB. Lines that start with # are comments.
"""
from pathlib import Path

from .base import ItmError

CATALOG = "catalog/repos.tsv"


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
