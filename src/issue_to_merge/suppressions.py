"""The check suppressions a pull request adds, for itm merge.

Agents extend the patterns they read: a suppression left in a file
(eslint-disable, @ts-ignore, # noqa...) is copied by the next agent that reads
it, and one exception spreads without anyone deciding it. itm merge lists the
ones a pull request adds, and one without its reason goes to the person.

What counts: a line the pull request adds (a + line of the diff GitHub gives)
with a marker of MARKERS, or of catalog/suppressions.tsv of the work folder.
Lines that were already there do not count: the context lines, the removed
ones, and an added line whose text (without the indentation) is the same as
a removed one of the same pull request, which was only moved.

The reason: on the same line, after the marker, a separator (--, or a further
comment # or //, for the tools that read what follows the marker, as mypy
and golangci-lint) and the reason, at least REASON_WORDS words:

    // eslint-disable-next-line no-console -- the CLI writes to the console
    x = f()  # type: ignore[attr-defined]  # the stub lacks it, upstream #12
    //nolint:errcheck // closing a read-only file never fails here

Known limits: a marker inside a string closed on the same line ("# noqa" as a
value) is not a suppression and does not count; a marker in a string of
several lines (a fixture in a test) does count, and goes to the person with
the rest. A file whose diff GitHub does not give (binary, too large) cannot be
read, unless it is provably empty or a pure rename: it counts as not seen,
and the person merges it.
"""
import re
from pathlib import Path

from .base import ItmError

# The extra markers of a work folder: two columns separated by TAB, the
# marker (its literal text, case ignored) and why it is one.
CATALOG = "catalog/suppressions.tsv"
MARKER_MIN = 3
# The reason after the separator: at least this many words.
REASON_WORDS = 2

_I = re.IGNORECASE
# (pattern, name): the built-in markers. A pattern is searched in the added
# line; its end is where the reason may start.
MARKERS = [
    (re.compile(r"eslint-disable(-next-line|-line)?\b", _I), "eslint-disable"),
    (re.compile(r"@ts-ignore\b", _I), "@ts-ignore"),
    (re.compile(r"@ts-expect-error\b", _I), "@ts-expect-error"),
    (re.compile(r"@ts-nocheck\b", _I), "@ts-nocheck"),
    (re.compile(r"#\s*noqa\b(:\s*[\w, ]*\w)?", _I), "# noqa"),
    (re.compile(r"#\s*type:\s*ignore\b(\[[^\]]*\])?", _I), "# type: ignore"),
    (re.compile(r"#\s*pragma:\s*no\s*cover\b", _I), "# pragma: no cover"),
    (re.compile(r"#\s*pylint:\s*disable\b", _I), "# pylint: disable"),
    (re.compile(r"#\s*nosec\b", _I), "# nosec"),
    (re.compile(r"#!?\[\s*(allow|expect)\s*\(", _I), "#[allow(...)]"),
    # clang-tidy's, in capitals, before golangci-lint's.
    (re.compile(r"\bNOLINT(NEXTLINE|BEGIN)?\b"), "NOLINT"),
    (re.compile(r"//\s*nolint\b(:[\w,-]+)?", _I), "//nolint"),
    (re.compile(r"@SuppressWarnings\s*\(", _I), "@SuppressWarnings"),
    (re.compile(r"#\s*pragma\s+warning\s+disable\b", _I), "#pragma warning disable"),
    (re.compile(r"\brubocop:\s*disable\b", _I), "rubocop:disable"),
    (re.compile(r"\bbiome-ignore\b", _I), "biome-ignore"),
    (re.compile(r"\b(istanbul|c8)\s+ignore\b", _I), "istanbul/c8 ignore"),
    (re.compile(r"@phpstan-ignore", _I), "@phpstan-ignore"),
    (re.compile(r"\bswiftlint:\s*disable\b", _I), "swiftlint:disable"),
]

SEPARATOR = re.compile(r"(?:^|\s)(--|#|//)\s+(.*)$")
WORD = re.compile(r"[^\W\d_]{2,}")
QUOTES = "\"'`"
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def load_markers(root):
    """[(pattern, name)] of catalog/suppressions.tsv of the work folder.
    Without the file, none. Fails closed (ItmError, naming the line): a row
    without its two columns, a marker shorter than MARKER_MIN characters or
    repeated, or a file that cannot be read."""
    path = Path(root) / CATALOG
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise ItmError("%s cannot be read: %s" % (CATALOG, error))
    found, seen = [], set()
    for line_number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = [c.strip() for c in line.split("\t")]
        if len(cols) != 2 or not all(cols):
            raise ItmError("%s:%d: two columns separated by TAB are required: marker and reason"
                           % (CATALOG, line_number))
        marker = cols[0]
        if len(marker) < MARKER_MIN:
            raise ItmError("%s:%d: %r is too short: a marker has at least %d characters"
                           % (CATALOG, line_number, marker, MARKER_MIN))
        if marker.lower() in seen:
            raise ItmError("%s:%d: %r is already above" % (CATALOG, line_number, marker))
        seen.add(marker.lower())
        found.append((re.compile(re.escape(marker), _I), marker))
    return found


def _in_string(line, start):
    """Whether the marker at `start` is inside a string closed on the same
    line: an odd number of one kind of quote before it, and that quote again
    after it."""
    before, after = line[:start], line[start:]
    for quote in QUOTES:
        count = len(re.findall(r"(?<!\\)" + re.escape(quote), before))
        if count % 2 and re.search(r"(?<!\\)" + re.escape(quote), after):
            return True
    return False


def reason_of(line, end):
    """The reason written after the marker that ends at `end`, or None."""
    match = SEPARATOR.search(line[end:])
    if not match:
        return None
    reason = re.sub(r"\s*(\*/|-->|\*\)|#\})\s*$", "", match.group(2)).strip()
    return reason if len(WORD.findall(reason)) >= REASON_WORDS else None


def find(line, markers):
    """(name, reason) of the first suppression in `line`, or None."""
    for pattern, name in markers:
        for match in pattern.finditer(line):
            if _in_string(line, match.start()):
                continue
            return name, reason_of(line, match.end())
    return None


def _lines(patch):
    """(kind, line number in the new file or None, text) of each line of a
    patch: kind + added, - removed, space context."""
    new = None
    for raw in patch.splitlines():
        hunk = HUNK.match(raw)
        if hunk:
            new = int(hunk.group(1))
            continue
        if new is None or raw.startswith("\\"):
            continue
        kind, text = raw[:1], raw[1:]
        if kind == "+":
            yield kind, new, text
            new += 1
        elif kind == "-":
            yield kind, None, text
        else:
            new += 1


def added(files, markers=()):
    """(found, unseen): found, [(path, line, name, reason or None)], the
    suppressions the pull request adds; unseen, [why] of each file whose diff
    cannot be read. `files` as GitHub lists them (pulls/<n>/files), with
    their patch; `markers` on top of MARKERS."""
    from .classify import unseen as why_unseen
    every = list(MARKERS) + list(markers)
    removed, candidates, unseen = {}, [], []
    for item in files:
        patch = item.get("patch")
        if patch is None:
            problem = why_unseen(item)
            if problem:
                unseen.append(problem)
            continue
        path = item.get("filename") or "?"
        for kind, number, text in _lines(patch):
            hit = find(text, every)
            if not hit:
                continue
            if kind == "-":
                key = text.strip()
                removed[key] = removed.get(key, 0) + 1
            else:
                candidates.append((path, number, text.strip(), hit))
    found = []
    for path, number, key, (name, reason) in candidates:
        if removed.get(key):
            removed[key] -= 1
            continue
        found.append((path, number, name, reason))
    return found, unseen
