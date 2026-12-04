"""itm pdf with PDFs built here, in a temporary folder: the text page by page,
the columns, the accents, --pages, --find, a PDF without text, a file that is
not a PDF and a machine without pdftotext. The parts that need pdftotext are
skipped where there is none."""
import os
import re
import subprocess
import tempfile
import unittest

from issue_to_merge.base import ItmError
from issue_to_merge.commands.pdf import find_pdftotext, normalize, page_range

from .helpers import run_itm

# Each page: (x, y, text). The text goes as in a PDF, with WinAnsi: \351 is
# the e with an acute accent. The second page has a table of three rows: with
# only one, Xpdf takes the column of numbers as another block and moves it up.
PAGES = [
    [(72, 720, b"Demo annual report"), (72, 700, b"Human resources")],
    [(72, 720, b"Caf\\351 Demo statistics"),
     (72, 680, b"Teachers"), (200, 680, b"1234"),
     (72, 664, b"Support staff"), (200, 664, b"567"),
     (72, 648, b"Board"), (200, 648, b"89")],
    [(72, 720, b"Notes on support staff"), (72, 700, b"CAFE DEMO ANNEX")],
]


def build_pdf(pages):
    """A minimal PDF, with a well-formed cross-reference table."""
    n = len(pages)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(n)), n),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    for i, texts in enumerate(pages):
        content = b"".join(b"BT /F1 12 Tf %d %d Td (%s) Tj ET\n" % (x, y, t) for x, y, t in texts)
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                       b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (5 + 2 * i))
        objects.append(b"<< /Length %d >>\nstream\n%sendstream" % (len(content), content))
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


class RangeTest(unittest.TestCase):
    def test_ranges(self):
        self.assertEqual(page_range("5", 10), (5, 5))
        self.assertEqual(page_range("3-6", 10), (3, 6))
        self.assertEqual(page_range("4-", 10), (4, 10))
        self.assertEqual(page_range("8-40", 10), (8, 10))

    def test_bad_ranges_are_refused(self):
        for bad in ("0", "6-3", "a", "3-x", "", "11"):
            with self.assertRaises(ItmError, msg=bad):
                page_range(bad, 10)

    def test_normalize_ignores_case_and_accents(self):
        self.assertEqual(normalize("CAFÉ Ñandú"), "cafe nandu")


class _PdfCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.doc = self._pdf("report.pdf", PAGES)

    def _pdf(self, name, pages):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as handle:
            handle.write(build_pdf(pages))
        return path


class PdfTest(_PdfCase):
    def test_without_pdftotext_it_says_so(self):
        empty = os.path.join(self.tmp.name, "empty-path")
        os.mkdir(empty)
        saved = os.environ["PATH"]
        os.environ["PATH"] = empty
        try:
            # With no git on the PATH either, the helper runs python by its full path.
            code, _, err = run_itm("pdf", self.doc)
        finally:
            os.environ["PATH"] = saved
        self.assertEqual(code, 1)
        self.assertIn("pdftotext was not found", err)

    def test_a_missing_file_and_an_empty_text_are_errors(self):
        code, _, err = run_itm("pdf", os.path.join(self.tmp.name, "missing.pdf"))
        self.assertEqual(code, 1)
        self.assertIn("does not exist", err)
        code, _, err = run_itm("pdf", self.doc, "--find", "  ")
        self.assertEqual(code, 1)
        self.assertIn("--find needs a text", err)


@unittest.skipUnless(find_pdftotext(), "no pdftotext on this machine")
class PdfTextTest(_PdfCase):
    def test_the_text_page_by_page(self):
        code, out, err = run_itm("pdf", self.doc)
        self.assertEqual(code, 0, err)
        self.assertIn("=== page 1 of 3 ===", out)
        self.assertIn("=== page 3 of 3 ===", out)
        self.assertLess(out.index("Demo annual report"), out.index("=== page 2 of 3 ==="))
        self.assertLess(out.index("=== page 2 of 3 ==="), out.index("Teachers"))
        self.assertIn("Café Demo statistics", out)
        rows = [l for l in out.splitlines() if re.match(r"(Teachers|Support staff|Board)\s", l)]
        self.assertEqual(len(rows), 3, out)
        for row in rows:
            self.assertRegex(row, r"\S\s{2,}\d+$")
        self.assertTrue(rows[0].startswith("Teachers") and rows[0].endswith("1234"), rows)

    def test_pages(self):
        code, out, _ = run_itm("pdf", self.doc, "--pages", "2")
        self.assertEqual(code, 0)
        self.assertIn("=== page 2 of 3 ===", out)
        self.assertIn("Café", out)
        self.assertNotIn("Demo annual report", out)
        self.assertNotIn("Notes on support staff", out)
        code, out, _ = run_itm("pdf", self.doc, "--pages", "2-")
        self.assertEqual(code, 0)
        self.assertIn("Notes on support staff", out)
        self.assertNotIn("Demo annual report", out)
        code, _, err = run_itm("pdf", self.doc, "--pages", "4")
        self.assertEqual(code, 1)
        self.assertIn("has 3 pages", err)

    def test_find(self):
        code, out, _ = run_itm("pdf", self.doc, "--find", "statistics", "--find", "café", "--find", "budget")
        self.assertEqual(code, 0)
        self.assertIn("«statistics»: on 1 page (2)", out)
        self.assertIn("p.2    Café Demo statistics", out)
        self.assertIn("«café»: on 2 pages (2, 3)", out)
        self.assertIn("CAFE DEMO ANNEX", out)
        self.assertIn("«budget»: does not appear", out)
        code, out, _ = run_itm("pdf", self.doc, "--find", "cafe", "--pages", "3")
        self.assertIn("on 1 page between pages 3 and 3 (3)", out)
        self.assertNotIn("statistics", out)

    def test_what_cannot_be_read(self):
        code, _, err = run_itm("pdf", self._pdf("scanned.pdf", [[], []]))
        self.assertEqual(code, 1)
        self.assertIn("has no text (2 pages)", err)
        code, out, _ = run_itm("pdf", self._pdf("mixed.pdf", [PAGES[0], []]))
        self.assertEqual(code, 0)
        self.assertIn("=== page 2 of 2 ===\n(no text on this page)", out)
        fake = os.path.join(self.tmp.name, "fake.pdf")
        with open(fake, "w", encoding="utf-8") as handle:
            handle.write("this is not a pdf\n")
        code, _, err = run_itm("pdf", fake)
        self.assertEqual(code, 1)
        self.assertIn("pdftotext could not read", err)

    def test_found_next_to_git_with_only_git_on_the_path(self):
        """From PowerShell or cmd the PATH has Git/cmd (git, without
        pdftotext), not mingw64/bin."""
        exec_path = subprocess.run(["git", "--exec-path"], stdout=subprocess.PIPE).stdout.decode().strip()
        git_cmd = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(exec_path))), "cmd")
        if not os.path.isfile(os.path.join(git_cmd, "git.exe")) or os.path.exists(os.path.join(git_cmd, "pdftotext.exe")):
            self.skipTest("no Git/cmd without pdftotext: only on Git for Windows")
        saved = os.environ["PATH"]
        os.environ["PATH"] = git_cmd
        try:
            code, out, err = run_itm("pdf", self.doc)
        finally:
            os.environ["PATH"] = saved
        self.assertEqual(code, 0, err)
        self.assertIn("=== page 3 of 3 ===", out)


if __name__ == "__main__":
    unittest.main()
