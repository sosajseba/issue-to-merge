"""The catalog of repos: where each one is and whether it is cloned.

  itm catalog search <text>     by name, group or description
  itm catalog list [<group>]    the whole catalog, or one group
  itm catalog groups            the groups and how many repos each has
  itm catalog refresh           download the repos of the GitHub account to a cache

The catalog is catalog/repos.tsv in the work folder: one repo per line,
with its name, group and description separated by TAB. The first column of
the listing is * if the repo is already cloned in repos/.

refresh asks GitHub for the repos of ITM_GITHUB_OWNER (name, description,
visibility, archived) and writes them to .itm/repos-cache.json: with a token
of that account, also its private repos; for another account, only the public
ones. search then lists the catalog matches first and, after them, the cache
matches that are not in the catalog, marked "not in catalog". Without a cache,
search looks only in the catalog.
"""
from collections import Counter

from .. import catalog, config, github
from ..base import ItmError, info
from ..repos import repos_dir


def configure(parser):
    parser.add_argument("action", choices=["search", "list", "groups", "refresh"])
    parser.add_argument("text", nargs="?", help="the text to search (search) or the group (list)")


def _print_rows(root, rows):
    for row in rows:
        name = catalog.field(row, 1)
        mark = "*" if (repos_dir(root) / name / ".git").exists() else " "
        info("%s %-40s %-18s %s" % (mark, name, catalog.field(row, 2), catalog.field(row, 3)))


def _print_cached(root, repos):
    for repo in repos:
        mark = "*" if (repos_dir(root) / repo["name"] / ".git").exists() else " "
        flags = repo["visibility"] + (", archived" if repo["archived"] else "")
        info("%s %-40s %-18s %s" % (mark, repo["name"], "not in catalog", "(%s) %s" % (flags, repo["description"])))


def refresh(root):
    cfg = config.load(root)
    owner = config.require_github_owner(cfg)
    gh = github.client(cfg)
    me = (gh.get("/user") or {}).get("login", "")
    if me.lower() == owner.lower():
        repos = gh.paginate("/user/repos", {"affiliation": "owner", "visibility": "all"})
    else:
        repos = gh.paginate("/users/%s/repos" % github.quote(owner), {"type": "owner"})
    count = catalog.write_cache(root, owner, repos)
    info("%d repos of %s cached in %s." % (count, owner, catalog.CACHE))
    return 0


def execute(args):
    root = config.require_root()
    if args.action == "refresh":
        return refresh(root)
    path = catalog.catalog_file(root)
    if not path.is_file():
        raise ItmError("There is no %s: itm init creates it." % path)
    rows = catalog.rows(path)
    if args.action == "search":
        if not args.text:
            raise ItmError("Give a text to search.")
        term = args.text.lower()
        found = [row for row in rows if term in "\t".join(row).lower()]
        names = {catalog.field(row, 1).lower() for row in rows}
        cached = [r for r in (catalog.read_cache(root) or [])
                  if r["name"].lower() not in names and term in (r["name"] + "\t" + r["description"]).lower()]
        if not found and not cached:
            info("No repo of %s%s matches %r." % (catalog.CATALOG, " or of the cache" if catalog.cache_file(root).is_file() else "", args.text))
            return 1
        _print_rows(root, found)
        _print_cached(root, cached)
        return 0
    if args.action == "list":
        _print_rows(root, [row for row in rows if not args.text or catalog.field(row, 2) == args.text])
        return 0
    counts = Counter(catalog.field(row, 2) for row in rows if len(row) >= 2)
    for group in sorted(counts):
        info("%-24s %d" % (group, counts[group]))
    return 0
