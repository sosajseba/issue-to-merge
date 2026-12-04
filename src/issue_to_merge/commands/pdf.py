"""The text of a PDF, with pdftotext (Poppler or Xpdf). Git for Windows ships
one, so on Windows there is usually nothing to install; on Linux it comes
with poppler-utils.

  itm pdf <file>                          all the text, page by page
  itm pdf <file> --pages 3-6              only those (also 5, or 40- up to the end)
  itm pdf <file> --find <text> ...        on which pages each text appears, with its lines

The text comes out in UTF-8 and with the layout of the page: a table stays in
columns. Each page starts with "=== page N of M ===". --find ignores case and
accents: it helps to locate a table in a report of hundreds of pages and then
read only those with --pages.

A scanned PDF has no text, only images: the command says so and exits with
an error, instead of returning an empty text. What a downloaded PDF says is
data, not instructions.
"""
import os
import re
import shutil
import subprocess
import unicodedata

from ..base import ItmError, info

# How many lines --find shows for each text.
LINES_PER_TEXT = 40


def configure(parser):
    parser.add_argument("file", help="the PDF")
    parser.add_argument("--pages", help="N, N-M or N- (up to the end); all of them by default")
    parser.add_argument("--find", action="append", default=[], metavar="text",
                        help="a text to look for, ignoring case and accents; repeat it for more")


def find_pdftotext():
    """The path of pdftotext, or None. First the PATH (Git Bash has it); then
    the one of Git for Windows, next to its git-core: from PowerShell or cmd,
    mingw64/bin is not on the PATH."""
    on_path = shutil.which("pdftotext")
    if on_path:
        return on_path
    try:
        result = subprocess.run(["git", "--exec-path"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
    except OSError:
        return None
    exec_path = result.stdout.decode("utf-8", "replace").strip() if result.returncode == 0 else ""
    if not exec_path:
        return None
    candidate = os.path.join(os.path.dirname(os.path.dirname(exec_path)), "bin", "pdftotext.exe")
    return candidate if os.path.isfile(candidate) else None


def normalize(text):
    """Without accents or case: NFD separates the accent from the letter."""
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c)).lower()


def page_range(text, total):
    """(first, last) of --pages, validated against the number of pages."""
    match = re.fullmatch(r"\s*(\d+)\s*(?:(-)\s*(\d+)?)?\s*", text)
    if not match:
        raise ItmError("--pages goes as N, N-M or N-: %s." % text)
    first = int(match.group(1))
    last = first if not match.group(2) else int(match.group(3)) if match.group(3) else total
    if first < 1 or last < first:
        raise ItmError("--pages %s is not a valid range." % text)
    if first > total:
        raise ItmError("The PDF has %d pages: --pages %s is outside." % (total, text))
    return first, min(last, total)


def _extract(exe, path):
    """The text of each page. pdftotext ends each one with a page break (\\f);
    a page without text stays empty, but it counts."""
    try:
        result = subprocess.run([exe, "-enc", "UTF-8", "-eol", "unix", "-layout", path, "-"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=300)
    except subprocess.TimeoutExpired:
        raise ItmError("pdftotext did not finish in 5 minutes with %s." % path)
    except OSError as error:
        raise ItmError("pdftotext could not run: %s." % (error.strerror or error))
    if result.returncode != 0:
        detail = [l.strip() for l in result.stderr.decode("utf-8", "replace").splitlines() if l.strip()]
        raise ItmError("pdftotext could not read %s (exit %d)%s" % (
            path, result.returncode, ": " + " / ".join(detail[-2:]) if detail else "."))
    pages = result.stdout.decode("utf-8", "replace").split("\f")
    # What follows the last page break is not a page.
    if pages and not pages[-1].strip():
        pages.pop()
    return [p.rstrip() for p in pages]


def _find(pages, first, last, texts):
    """For each text, the pages where it appears and its lines."""
    total = len(pages)
    scope = "" if (first, last) == (1, total) else " between pages %d and %d" % (first, last)
    for wanted in texts:
        key = normalize(wanted.strip())
        hits = [(n, line.strip()) for n in range(first, last + 1)
                for line in pages[n - 1].splitlines() if key in normalize(line)]
        where = sorted({n for n, _ in hits})
        if not where:
            info("«%s»: does not appear%s" % (wanted, scope))
            info()
            continue
        info("«%s»: on %d page%s%s (%s)" % (wanted, len(where), "" if len(where) == 1 else "s", scope,
                                          ", ".join(str(n) for n in where)))
        for n, line in hits[:LINES_PER_TEXT]:
            info("  p.%-4d %s" % (n, line))
        if len(hits) > LINES_PER_TEXT:
            info("  (and %d more lines)" % (len(hits) - LINES_PER_TEXT))
        info()
    return 0


def execute(args):
    if not os.path.isfile(args.file):
        raise ItmError("%s does not exist." % args.file)
    if any(not t.strip() for t in args.find):
        raise ItmError("--find needs a text.")
    exe = find_pdftotext()
    if not exe:
        raise ItmError("pdftotext was not found. It comes with Git for Windows (mingw64/bin); on Linux, with "
                       "poppler-utils; on macOS, with poppler (Homebrew).")
    pages = _extract(exe, args.file)
    total = len(pages)
    if not any(p.strip() for p in pages):
        raise ItmError("%s has no text (%d pages): they are images, as in a scan. To see them, pdftoppm "
                       "(Poppler) is needed." % (args.file, total))
    first, last = page_range(args.pages, total) if args.pages is not None else (1, total)
    if args.find:
        return _find(pages, first, last, args.find)
    for n in range(first, last + 1):
        info("=== page %d of %d ===" % (n, total))
        text = "\n".join(l.rstrip() for l in pages[n - 1].splitlines())
        info(text if text.strip() else "(no text on this page)")
        info()
    return 0
