"""An issue whose whole `## Zone` is reserved for the person.

The reserved paths are the ones `itm merge` leaves to the person: its
built-in list, the rows of the repo in catalog/reserved.tsv of the work
folder and those the repo carries on its default branch
(.itm/catalog/reserved.tsv). A row marked kind does not count: a session may
merge it.

When every path of the zone is one of them, a session would have nothing to
do on its own, so the autopilot does not take the issue. It says why in one
comment and waits: an approver adds manual, or gives the go-ahead with a
comment whose first line is

  /itm go-ahead

The comment counts only if an approver wrote it and nobody else edited it
since. No autopilot session writes it (`itm comment` and `itm api` refuse).
With the go-ahead the session does the work and the person still merges.

A zone with one path that is not reserved is taken as any other, and so is an
issue without a zone. A path of a zone counts as reserved when everything
inside it would be, or when it is a reserved file: only the first with a / at
its end (`src/app/`), and by its folder when a wildcard cuts a name
(`src/deploy*` is something in src). In doubt (a folder where only some files
are reserved, or a name without an extension that only has "secret" in it),
it does not count.

The refusals look at the mark of the session (ITM_AUTOPILOT_SESSION): they
stop a session that follows its rules, not one that removes its own mark.
"""
import re

from ..base import ItmError

GO_AHEAD = "/itm go-ahead"
MARKER = "<!-- itm-autopilot-reserved -->"

_CATALOG = "reserved.tsv"
# Two files that no pattern names, of two kinds of code: a folder whose rows
# reserve only some names or extensions does not match both.
_INSIDE = ("zone-probe-a.ts", "zone_probe_b.py")
# The built-in rule that goes by a word in the name of a file.
_BY_NAME = "secrets or credentials"
# The reason of a row ends with the text the person wrote in the catalog.
_ROW = re.compile(r"^(a path reserved in \S+) \(.*$", re.S)
_CUT = re.compile(r"[*?\[{]")


def is_go_ahead(body):
    """True if the first line of a comment is the go-ahead."""
    lines = (body or "").strip().splitlines()
    return bool(lines) and " ".join(lines[0].split()).lower() == GO_AHEAD


def is_notice(body):
    return MARKER in (body or "")


class Reserved:
    """The reserved paths of a repo, read once and only when asked."""

    def __init__(self, gh, root, owner, repo):
        self.gh, self.root, self.owner, self.repo = gh, root, owner, repo
        self._extra = None

    def extra(self):
        """[(pattern, reason)] on top of the built-in list. Fails closed
        (ItmError), as itm merge does with the same files."""
        # Imported here: the merge is not needed to read an issue without a zone.
        from ..commands import merge
        if self._extra is None:
            own = merge.repo_catalog(self.gh, "repos/%s/%s" % (self.owner, self.repo), "HEAD", _CATALOG)
            listed = merge.load_reserved(self.root, (self.repo,), with_mode=True, own=own)
            self._extra = [(pattern, reason) for pattern, reason, mode in listed if mode == merge.BY_PERSON]
        return self._extra

    def reason(self, path, written=None):
        """Why the person merges everything under a path of a zone, or None.
        written: the path as the issue has it, with its / or wildcard."""
        from ..commands import merge
        written = (written or path).strip().replace("\\", "/")
        before = _CUT.split(written, 1)[0]
        folder = before.endswith("/")
        if before != written and not folder:
            # A name cut by a wildcard: what is known is its folder.
            path, folder = path.rpartition("/")[0], True
            if not path:
                return None

        def why(name):
            found = merge.reserved_paths([{"filename": name}], self.extra())
            return found[0][1] if found else None

        inside = [why("%s/%s" % (path, name)) for name in _INSIDE]
        if all(inside):
            return inside[0]
        if folder:
            return None
        alone = why(path)
        if alone == _BY_NAME and "." not in path.rpartition("/")[2]:
            return None  # src/secrets-view: more likely a folder of code
        return alone

    def whole(self, zone, written=None):
        """[(path, reason)] of a zone if all its paths are reserved; [] if one
        is not, or without a zone. written: {path: as the issue has it}."""
        found = []
        for path in zone:
            reason = self.reason(path, (written or {}).get(path))
            if reason is None:
                return []
            found.append((path, reason))
        return found


def describe(found):
    return "; ".join("`%s`: %s" % pair for pair in found)


def waiting_reason(found, manual):
    return ("its whole zone is reserved for the person (%s): an approver comments `%s` or adds %s"
            % (describe(found), GO_AHEAD, manual))


def notice(found, manual):
    """The one comment that says why the issue is not taken. Without the text
    of the rows: the catalog is of the work folder, and the repo may be
    public."""
    public = [(path, _ROW.sub(r"\1", reason)) for path, reason in found]
    return ("%s\nThe autopilot does not take this issue: its whole zone is reserved for the person.\n\n%s\n\n"
            "An approver decides:\n\n"
            "- to have the autopilot do it, comment `%s` (the first line of the comment, alone). It goes up to the "
            "pull request, and a person merges it;\n"
            "- to do it by hand, add the label `%s`."
            % (MARKER, "\n".join("- `%s`: %s" % pair for pair in public), GO_AHEAD, manual))


def refuse_from_session(name, body):
    """Stop an autopilot session that would write the go-ahead: it publishes
    with the account of the person, and would approve itself."""
    if name and is_go_ahead(body):
        raise ItmError("An autopilot session (%s) does not write `%s`: it is the go-ahead of a person." % (
            name, GO_AHEAD))
