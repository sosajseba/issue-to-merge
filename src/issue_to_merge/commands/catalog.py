"""The catalog of repos: where each one is and whether it is cloned.

  itm catalog search <text>     by name, group or description
  itm catalog list [<group>]    the whole catalog, or one group
  itm catalog groups            the groups and how many repos each has

The catalog is catalog/repos.tsv in the work folder: one repo per line,
with its name, group and description separated by TAB. The first column of
the listing is * if the repo is already cloned in repos/.
"""
from collections import Counter

from .. import catalog, config
from ..base import ItmError, info
from ..repos import repos_dir


def configure(parser):
    parser.add_argument("action", choices=["search", "list", "groups"])
    parser.add_argument("text", nargs="?", help="the text to search (search) or the group (list)")


def _print_rows(root, rows):
    for row in rows:
        name = catalog.field(row, 1)
        mark = "*" if (repos_dir(root) / name / ".git").exists() else " "
        info("%s %-40s %-18s %s" % (mark, name, catalog.field(row, 2), catalog.field(row, 3)))


def execute(args):
    root = config.require_root()
    path = catalog.catalog_file(root)
    if not path.is_file():
        raise ItmError("There is no %s: itm init creates it." % path)
    rows = catalog.rows(path)
    if args.action == "search":
        if not args.text:
            raise ItmError("Give a text to search.")
        term = args.text.lower()
        found = [row for row in rows if term in "\t".join(row).lower()]
        if not found:
            info("No repo of %s matches %r." % (catalog.CATALOG, args.text))
            return 1
        _print_rows(root, found)
        return 0
    if args.action == "list":
        _print_rows(root, [row for row in rows if not args.text or catalog.field(row, 2) == args.text])
        return 0
    counts = Counter(catalog.field(row, 2) for row in rows if len(row) >= 2)
    for group in sorted(counts):
        info("%-24s %d" % (group, counts[group]))
    return 0
