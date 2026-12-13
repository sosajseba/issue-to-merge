"""The catalog rows a repo carries for itself, in .itm/catalog/ of the repo:
facts of the repo (how to start an instance, what must be mutated, which
suites run one at a time, which paths the person merges) that every work
folder that clones it reads, instead of each one copying them by hand.

  .itm/catalog/instances.tsv       like catalog/instances.tsv
  .itm/catalog/mutations.tsv       like catalog/mutations.tsv
  .itm/catalog/serial-suites.tsv   like catalog/serial-suites.tsv
  .itm/catalog/reserved.tsv        like catalog/reserved.tsv

Each one has the columns of the work folder's file without the first one,
the repo: its rows are of the repo that carries them. Comments (#) and blank
lines as there.

The work folder's rows apply on top, only to make it stricter: a reserved
path, a required mutation or a serial suite added. They never remove what
the repo declares. An instance is declared once: a work folder row that says
something else than the repo's declaration is refused, naming both.

Where they are read from: itm merge reads mutations.tsv and reserved.tsv of
the head of the pull request on GitHub (a 404 is "the repo carries none";
anything else stops the merge), and a pull request that changes .itm/catalog/
is always merged by the person. The instances and the serial suites are read
from the clone of the repo in repos/<repo>.

itm init and itm update say which work folder rows repeat one the repo now
carries (repeated): they can be removed.
"""
import os
from pathlib import Path, PurePosixPath

from .base import ItmError
from .repos import list_repos

FOLDER = ".itm/catalog"
CATALOGS = ("instances.tsv", "mutations.tsv", "serial-suites.tsv", "reserved.tsv")


def path_in_repo(name):
    """The path, inside a repo, of its own catalog `name` (reserved.tsv or
    catalog/reserved.tsv)."""
    return "%s/%s" % (FOLDER, PurePosixPath(name).name)


def read(path, label):
    """The text of a catalog file, or None if it is not there. Fails closed
    (ItmError): only "it is not there" means there is no file; a folder that
    cannot be searched, a link loop or a parent that is a file is a
    refusal."""
    path = str(path)
    try:
        try:
            os.lstat(path)
        except FileNotFoundError:
            folder = os.path.dirname(path)
            while folder and not os.path.lexists(folder):
                parent = os.path.dirname(folder)
                folder = parent if parent != folder else ""
            if folder and not os.path.isdir(folder):
                raise
            return None
        return Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise ItmError("%s cannot be read: %s" % (label, error))


def rows(text, repo=None):
    """(line number, columns) of each row of a catalog, without comments and
    blank lines. With `repo`, the text is a repo's own catalog: the repo goes
    in front as the first column, as in the work folder's."""
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = [c.strip() for c in line.split("\t")]
        yield number, ([repo] + cols if repo is not None else cols)


def label(repo, name):
    """How a repo's own catalog is named in a message."""
    return "%s of %s" % (path_in_repo(name), repo)


def of_clones(root, name):
    """[(repo, label, text)] of the clones in repos/ that carry their own
    catalog `name`. Fails closed: one that cannot be read is an ItmError."""
    found = []
    for clone in list_repos(root):
        where = label(clone.name, name)
        text = read(clone / path_in_repo(name), where)
        if text is not None:
            found.append((clone.name, where, text))
    return found


# --- work folder rows that the repo already carries ------------------------

def _folder(folder):
    parts = PurePosixPath(os.path.normpath(folder.replace("\\", "/")).replace("\\", "/")).parts
    return "/".join(p for p in parts if p != ".").lower()


# What makes two rows say the same, by catalog (the reason does not count).
_SAME = {
    "instances.tsv": lambda cols: tuple(cols[1:]) if len(cols) in (3, 4) else None,
    "mutations.tsv": lambda cols: () if len(cols) == 2 else None,
    "serial-suites.tsv": lambda cols: _folder(cols[1]) if len(cols) == 3 else None,
    "reserved.tsv": lambda cols: (cols[1].lower(), cols[3] if len(cols) == 4 else "person")
    if len(cols) in (3, 4) else None,
}


def repeated(root):
    """Lines that say which rows of the work folder's catalog repeat one that
    the repo carries in its .itm/catalog/ (they can be removed), and which
    catalogs could not be read. Malformed rows are left to the commands that
    read them."""
    lines = []
    clones = {clone.name.lower(): clone.name for clone in list_repos(root)}
    for name in CATALOGS:
        work = "catalog/%s" % name
        try:
            text = read(Path(root) / work, work)
            own = {repo.lower(): (where, {_SAME[name](cols) for _, cols in rows(body, repo)})
                   for repo, where, body in of_clones(root, name)}
        except ItmError as error:
            lines.append(str(error))
            continue
        if text is None:
            continue
        for number, cols in rows(text):
            repo = cols[0].lower()
            if repo not in own:
                continue
            where, keys = own[repo]
            key = _SAME[name](cols)
            if key is not None and key in keys:
                lines.append("%s:%d repeats a row that %s carries (%s): it can be removed"
                             % (work, number, clones[repo], where))
    return lines
