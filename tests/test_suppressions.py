"""The check suppressions a pull request adds (suppressions.py): each marker,
its reason, the lines that were already there, the catalog of the work
folder, and the known limits."""
import shutil
import tempfile
import unittest
from pathlib import Path

from issue_to_merge.base import ItmError
from issue_to_merge.suppressions import added, load_markers

from .helpers import write


def patch(*lines, start=10):
    """A patch of one hunk starting at line `start` of the new file."""
    return "@@ -%d,%d +%d,%d @@ def f():\n" % (start, len(lines), start, len(lines)) + "\n".join(lines)


def file(path, *lines, **extra):
    return dict({"filename": path, "status": "modified", "patch": patch(*lines)}, **extra)


# (path, added line, marker name): one per built-in marker, and every form of
# eslint-disable.
EACH = [
    ("web/a.js", "/* eslint-disable */", "eslint-disable"),
    ("web/a.js", "// eslint-disable-next-line no-console", "eslint-disable"),
    ("web/a.js", "foo(); // eslint-disable-line", "eslint-disable"),
    ("web/a.js", "/* eslint-disable no-alert, no-console */", "eslint-disable"),
    ("web/a.ts", "// @ts-ignore", "@ts-ignore"),
    ("web/a.ts", "  // @ts-expect-error", "@ts-expect-error"),
    ("web/a.ts", "// @ts-nocheck", "@ts-nocheck"),
    ("src/a.py", "import os  # noqa", "# noqa"),
    ("src/a.py", "import os  # noqa: F401", "# noqa"),
    ("src/a.py", "x = f()  # type: ignore", "# type: ignore"),
    ("src/a.py", "x = f()  # type: ignore[attr-defined]", "# type: ignore"),
    ("src/a.py", "if debug:  # pragma: no cover", "# pragma: no cover"),
    ("src/a.py", "def f():  # pylint: disable=unused-argument", "# pylint: disable"),
    ("src/a.py", "run(cmd, shell=True)  # nosec", "# nosec"),
    ("src/a.rs", "#[allow(dead_code)]", "#[allow(...)]"),
    ("src/lib.rs", "#![allow(clippy::all)]", "#[allow(...)]"),
    ("src/a.rs", "#[expect(unused)]", "#[allow(...)]"),
    ("cmd/a.go", "f.Close() //nolint", "//nolint"),
    ("cmd/a.go", "f.Close() //nolint:errcheck", "//nolint"),
    ("src/a.cc", "int x; // NOLINT", "NOLINT"),
    ("src/A.java", "@SuppressWarnings(\"unchecked\")", "@SuppressWarnings"),
    ("src/A.cs", "#pragma warning disable CS0168", "#pragma warning disable"),
    ("lib/a.rb", "def f # rubocop:disable Metrics/AbcSize", "rubocop:disable"),
    ("web/a.ts", "// biome-ignore lint/style: x", "biome-ignore"),
    ("web/a.js", "/* istanbul ignore next */", "istanbul/c8 ignore"),
    ("web/a.js", "/* c8 ignore next */", "istanbul/c8 ignore"),
    ("src/a.php", "/** @phpstan-ignore-next-line */", "@phpstan-ignore"),
    ("src/a.swift", "// swiftlint:disable force_cast", "swiftlint:disable"),
]


class MarkersTest(unittest.TestCase):
    def test_each_marker_added_is_listed_with_its_file_and_line(self):
        for path, line, name in EACH:
            found, unseen = added([file(path, " context", "+" + line)])
            self.assertEqual(found, [(path, 11, name, None)], line)
            self.assertEqual(unseen, [])

    def test_a_plain_line_is_nothing(self):
        for line in ("x = 1", "// disable the button", "# a note about types", "allow(user)", "# nosecurity"):
            self.assertEqual(added([file("src/a.py", "+" + line)]), ([], []), line)

    def test_the_line_counts_the_hunk_and_skips_the_removed_lines(self):
        lines = ["-old", " keep", "+new", "+import os  # noqa"]
        self.assertEqual(added([file("src/a.py", *lines)])[0], [("src/a.py", 12, "# noqa", None)])
        two = "@@ -1 +1 @@\n x\n@@ -40,2 +41,3 @@\n a\n+b\n+c  # noqa\n\\ No newline at end of file"
        self.assertEqual(added([{"filename": "b.py", "patch": two}])[0], [("b.py", 43, "# noqa", None)])


class ReasonTest(unittest.TestCase):
    def reason(self, line):
        found, _ = added([file("src/a", "+" + line)])
        self.assertEqual(len(found), 1, line)
        return found[0][3]

    def test_with_its_reason_it_passes_and_says_it(self):
        cases = {
            "// eslint-disable-next-line no-console -- the CLI writes to the console":
                "the CLI writes to the console",
            "/* eslint-disable no-alert -- legacy dialogs */": "legacy dialogs",
            "x = f()  # type: ignore[attr-defined]  # the stub lacks it": "the stub lacks it",
            "import os  # noqa: F401 -- re-exported for callers": "re-exported for callers",
            "f.Close() //nolint:errcheck // closing a read-only file": "closing a read-only file",
            "#[allow(dead_code)] // used by the macro only": "used by the macro only",
            "// @ts-expect-error -- the types of the library are wrong": "the types of the library are wrong",
        }
        for line, reason in cases.items():
            self.assertEqual(self.reason(line), reason, line)

    def test_a_reason_too_short_or_before_the_marker_is_none(self):
        for line in ("// eslint-disable-line -- x", "// eslint-disable-line --", "# noqa -- ok",
                     "// the console -- eslint-disable-line", "x = 1  # nosec#weird"):
            self.assertIsNone(self.reason(line), line)


class AlreadyThereTest(unittest.TestCase):
    def test_context_and_removed_lines_do_not_count(self):
        lines = [" import os  # noqa", "-import sys  # noqa", "+import sys"]
        self.assertEqual(added([file("src/a.py", *lines)]), ([], []))

    def test_a_moved_line_does_not_count(self):
        moved = [file("src/a.py", "-import os  # noqa"), file("src/b.py", "+    import os  # noqa")]
        self.assertEqual(added(moved), ([], []))
        within = [file("src/a.py", "-x = f()  # type: ignore", " y", "+x = f()  # type: ignore")]
        self.assertEqual(added(within), ([], []))

    def test_one_removed_covers_only_one_added(self):
        lines = ["-import os  # noqa", "+import os  # noqa", "+import os  # noqa"]
        self.assertEqual(added([file("src/a.py", *lines)])[0], [("src/a.py", 11, "# noqa", None)])


class LimitsTest(unittest.TestCase):
    def test_a_marker_in_a_string_closed_on_the_line_is_not_one(self):
        for line in ('MARK = "# noqa"', "rule = 'eslint-disable-line'", 'f("x", "// @ts-ignore")',
                     "s = `/* eslint-disable */`"):
            self.assertEqual(added([file("tests/t.py", "+" + line)]), ([], []), line)

    def test_a_quote_left_open_is_not_a_string(self):
        for line in ("x = 1  # don't  # noqa", "// it's fine eslint-disable-line"):
            self.assertEqual(len(added([file("src/a", "+" + line)])[0]), 1, line)

    def test_a_marker_in_a_fixture_of_several_lines_counts(self):
        lines = ['+SOURCE = """', "+import os  # noqa", '+"""']
        self.assertEqual(added([file("tests/t.py", *lines)])[0], [("tests/t.py", 11, "# noqa", None)])

    def test_a_file_without_its_diff_is_not_seen(self):
        found, unseen = added([{"filename": "lib/big.js", "status": "modified", "changes": 9000}])
        self.assertEqual(found, [])
        self.assertEqual(len(unseen), 1)
        self.assertIn("lib/big.js", unseen[0])

    def test_an_empty_file_or_a_pure_rename_is_seen(self):
        empty = {"filename": "a/__init__.py", "status": "added", "changes": 0,
                 "sha": "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"}
        rename = {"filename": "b.py", "previous_filename": "a.py", "status": "renamed", "changes": 0,
                  "sha": "1" * 40, "previous_sha": "1" * 40}
        self.assertEqual(added([empty, rename]), ([], []))


class CatalogTest(unittest.TestCase):
    """catalog/suppressions.tsv: the markers a work folder adds."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="itm-suppressions-"))
        self.addCleanup(shutil.rmtree, str(self.root), ignore_errors=True)

    def catalog(self, text):
        write(self.root / "catalog" / "suppressions.tsv", text)

    def test_without_the_file_only_the_built_in_ones(self):
        self.assertEqual(load_markers(self.root), [])

    def test_a_marker_of_the_catalog_counts_case_ignored(self):
        self.catalog("# marker\treason\n\nskipcq\tDeepSource\nSAFETY-IGNORE\tour own\n")
        markers = load_markers(self.root)
        self.assertEqual([name for _, name in markers], ["skipcq", "SAFETY-IGNORE"])
        found, _ = added([file("src/a.py", "+x = 1  # SkipCQ: PYL-W0612", "+y = 2  # safety-ignore -- known and "
                                                                          "accepted")], markers)
        self.assertEqual(found, [("src/a.py", 10, "skipcq", None),
                                 ("src/a.py", 11, "SAFETY-IGNORE", "known and accepted")])
        self.assertEqual(added([file("src/a.py", "+x = 1  # skipcq")])[0], [], "only with the catalog")

    def test_a_malformed_row_names_its_line(self):
        for text, message in (("skipcq\n", "two columns"), ("skipcq\t\n", "two columns"),
                              ("a\tb\tc\n", "two columns"), ("ab\tshort\n", "too short"),
                              ("skipcq\tone\nSKIPCQ\ttwo\n", "already above")):
            self.catalog(text)
            with self.assertRaisesRegex(ItmError, "catalog/suppressions.tsv:\\d: .*%s" % message, msg=repr(text)):
                load_markers(self.root)

    def test_a_file_that_cannot_be_read(self):
        self.catalog("")
        (self.root / "catalog" / "suppressions.tsv").write_bytes(b"\xff\xfe\x00bad")
        with self.assertRaisesRegex(ItmError, "cannot be read"):
            load_markers(self.root)


if __name__ == "__main__":
    unittest.main()
