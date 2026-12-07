"""The check of a seed file that a repo hands to psql: what makes psql run a
system command is refused, the rest of psql keeps working. Each refused case
was tried against a real psql 17: all of them ran a command (the variables,
with their value built by \\set or \\gset)."""
import unittest

from issue_to_merge import psqlcheck
from issue_to_merge.base import ItmError

REFUSED = [
    ("\\! id", "\\!"),
    ("\\!id", "\\! with no space"),
    ("SELECT 1;\n  \\! id\n", "\\! on line 2"),
    ("SELECT 1; \\! id", "\\! at the end of a SQL line"),
    ("\\echo x \\\\ \\! id", "\\! after \\\\"),
    ("\\o |cat\nSELECT 1;", "\\o to a pipe"),
    ("\\o '|cat'", "\\o to a quoted pipe"),
    ("SELECT 1 \\g |cat", "\\g to a pipe"),
    ("SELECT 1 \\gx |cat", "\\gx to a pipe"),
    ("SELECT 1 \\w |cat", "\\w to a pipe"),
    ("\\set v `id`", "backticks"),
    ("\\copy (SELECT 1) TO PROGRAM 'cat'", "\\copy program"),
    ("\\e", "the editor"),
    ("\\ef f", "the editor of a function"),
    ("\\ev v", "the editor of a view"),
    ("\\i /tmp/x.sql", "\\i"),
    ("\\ir x.sql", "\\ir"),
    ("SELECT '\\! id' AS c \\gset\n:c", "an unquoted variable"),
    ("SELECT 1 :c", "a variable at the end"),
    ("SELECT 1 :1", "a variable with a numeric name"),
    ("SELECT 1:::c", "a variable after a cast"),
    ("\\o :q", "a variable in a meta-command"),
    ("\\echo 'abc\n\\! id", "an unclosed string in a meta-command ends with the line"),
    ("SELECT xe'\\' \\! id --'", "xe' is not an E'"),
    ("'\\' \\! id --'", "' at the start is not an E'"),
    ("SELECT x$a$ \\! id $a$", "x$a$ does not open a $a$"),
    ("-- it's\n\\! id", "a ' in a comment"),
    ("SELECT 1;\r\n\\! id\r\n", "CRLF line ends"),
]

ACCEPTED = [
    ("SELECT 'a \\! b';", "\\! in a string"),
    ("SELECT $$ \\! b $$;", "\\! in a $$"),
    ("SELECT $t$ :c $t$;", ":c in a $t$"),
    ("SELECT E'it\\'s \\! x';", "\\! in an E'"),
    ("SELECT \"a\\!b\" FROM t;", "\\! in a quoted identifier"),
    ("-- \\! x\nSELECT 1;", "\\! in a comment"),
    ("/* \\! x */ SELECT 1;", "\\! in a /* */"),
    ("SELECT :'c', :\"c\";", "quoted variables"),
    ("SELECT 1::int, x::text;", "casts"),
    ("\\set ON_ERROR_STOP on\nSELECT 1 AS a \\gset", "\\set and \\gset"),
    ("\\echo hello", "\\echo"),
    ("\\if :{?a}\n\\endif", "\\if"),
    ("\\pset fieldsep ','", "\\pset"),
    ("SELECT '{\"a\":true}'::jsonb;", "a JSON literal"),
    ("SELECT 'hour:minutes';", "a colon in a string"),
    ("BEGIN;\nINSERT INTO notes (text) VALUES ('x');\nCOMMIT;\n", "plain SQL"),
]


class CheckTest(unittest.TestCase):
    def test_what_runs_a_system_command_is_refused(self):
        for sql, what in REFUSED:
            with self.subTest(what):
                with self.assertRaises(ItmError, msg=what) as caught:
                    psqlcheck.check(sql)
                self.assertIn("nothing is seeded", str(caught.exception))

    def test_the_rest_of_psql_keeps_working(self):
        for sql, what in ACCEPTED:
            with self.subTest(what):
                self.assertIsNone(psqlcheck.check(sql))

    def test_the_message_names_the_line(self):
        with self.assertRaises(ItmError) as caught:
            psqlcheck.check("SELECT 'a\nb';\n/* x\n*/\n\\! id\n")
        self.assertIn("Line 5", str(caught.exception))
        with self.assertRaises(ItmError) as caught:
            psqlcheck.check("SELECT 1 :tid;")
        self.assertIn(":'tid'", str(caught.exception))

    def test_bytes_that_are_not_utf8_are_refused(self):
        with self.assertRaises(ItmError) as caught:
            psqlcheck.check_bytes(b"SELECT '\xff';")
        self.assertIn("not UTF-8", str(caught.exception))
        self.assertIsNone(psqlcheck.check_bytes("\ufeffSELECT 'ñ';".encode("utf-8")))
        with self.assertRaises(ItmError):
            psqlcheck.check_bytes("\ufeff\\! id".encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
