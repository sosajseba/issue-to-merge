"""The policy engine, without git: what it must flag, what it must not, and
how it reports a finding."""
import tempfile
import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath

from issue_to_merge.base import ItmError
from issue_to_merge.policy import (LEAK_PHRASES, PROFILE_AGENTS, PROFILES, Checks, Policy, Sample,
                                   checks_for_profile, load_leak_phrases, load_profiles)

from .helpers import write

ROOT = PureWindowsPath("C:/example/work")
# Built in parts: written whole, the credential control of any repo using
# these hooks would stop this file.
TOKEN = "ghp_" + "a1B2c3D4e5" * 4


def findings(lines, checks=None, root=ROOT):
    sample = Sample()
    for number, line in enumerate(lines, 1):
        sample.add(line, "file.txt", number)
    return Policy(root).scan(sample, checks)


class ScanTest(unittest.TestCase):
    def flagged(self, line):
        self.assertTrue(findings([line]), line)

    def clean(self, line):
        self.assertEqual(findings([line]), [], line)

    def test_naming_agents_or_ai_is_not_a_finding(self):
        for line in ["Text generated with AI", "an AI model.", "Adjusted by Claude", "skills: [a, b]",
                     "header anthropic-version", "with ChatGPT and artificial intelligence",
                     "Co-Authored-By: Claude"]:
            self.clean(line)

    def test_root_path_in_every_spelling(self):
        self.flagged("see C:/example/work/scripts")
        self.flagged("see C:\\example\\work\\scripts")
        self.flagged("see /c/example/work/scripts")
        self.flagged("see c:/EXAMPLE/Work/x")

    def test_root_path_on_posix(self):
        root = PurePosixPath("/srv/example/work")
        self.assertTrue(findings(["at /srv/example/work/repos"], root=root))
        self.assertEqual(findings(["at /srv/example/other"], root=root), [])

    def test_leak_phrase(self):
        self.flagged("the parent repo has it")
        self.flagged("see the Work Folder Root")

    def test_token_is_flagged_and_never_shown(self):
        found = findings(['token = "%s"' % TOKEN])
        self.assertTrue(found)
        self.assertNotIn(TOKEN, "\n".join(found))
        self.assertIn("possible credential, content hidden", "\n".join(found))

    def test_credentials(self):
        self.flagged("https://user:" + "password@host/x")
        self.flagged("-----BEGIN RSA " + "PRIVATE KEY-----")
        self.flagged("github_pat_" + "A1b2C3d4E5" * 3)
        self.flagged("AccountKey=" + "Ab12Cd34Ef56Gh78Ij90Kl==")
        self.flagged('client_secret: "' + "q1w2e3r4t5y6u7i8o9" + '"')

    def test_placeholders_and_short_values_pass(self):
        self.clean('token = "ghp_' + "X" * 36 + '"')
        self.clean('api_key = "<your-api-key-goes-here>"')
        self.clean("password = short")

    def test_truncated_examples(self):
        # A documentation example cut with an ellipsis is no token; a whole
        # one is still flagged, also with an ellipsis elsewhere or after it.
        self.clean("WWW-Authenticate: Bearer resource_metadata=" + "...")
        self.clean('pass' + 'word = "abcdefghijklmnop' + '\u2026"')
        self.flagged("Authorization: Bearer " + "abcdefghij" * 3)
        self.flagged("Authorization: Bearer " + "abcdefghij" * 3 + " (see" + " ...)")
        self.flagged('token = "%s"...' % TOKEN)

    def test_families_can_be_turned_off(self):
        off = Checks(leak_phrases=False, root_path=False, secrets=False)
        self.assertEqual(findings(["the parent repo", "C:/example/work", 'token = "%s"' % TOKEN], off), [])
        only_secrets = Checks(leak_phrases=False, root_path=False)
        self.assertEqual(len(findings(["the parent repo", 'token = "%s"' % TOKEN], only_secrets)), 1)

    def test_max_shown(self):
        sample = Sample()
        sample.add_text("\n".join("the parent repo %d" % n for n in range(8)), "notes.md")
        found = Policy(ROOT, max_shown=3).scan(sample)
        self.assertEqual(len(found), 4)
        self.assertIn("... and 5 more", found[-1])
        self.assertIn("notes.md:1:", found[0])


class SampleTest(unittest.TestCase):
    def test_diff_real_line_and_commit_and_exempt_lockfile(self):
        diff = "\n".join([
            "ITMCOMMIT 0123456789abcdef", "diff --git a/src/x.py b/src/x.py", "--- a/src/x.py", "+++ b/src/x.py",
            "@@ -1,0 +5,3 @@", "+clean line", "+made with Claude", "+see the parent repo",
            "diff --git a/old.txt b/old.txt", "--- a/old.txt", "+++ /dev/null", "@@ -1 +0,0 @@",
            "-the parent repo",
            "diff --git a/package-lock.json b/package-lock.json", "--- a/package-lock.json",
            "+++ b/package-lock.json", "@@ -1,0 +1 @@", '+"resolved": "the parent repo"',
        ])
        sample = Sample()
        sample.add_diff(diff)
        found = Policy(ROOT).scan(sample)
        self.assertEqual(len(found), 1, found)
        self.assertIn("0123456789 src/x.py:7:", found[0])

    def test_messages(self):
        sample = Sample()
        sample.add_messages("ITMMSG abcdef0123456789\nTitle\n\nmentions the parent repo\n"
                            "ITMMSG 9876543210fedcba\nclean\n")
        found = Policy(ROOT).scan(sample)
        self.assertEqual(len(found), 1, found)
        self.assertIn("commit message abcdef0123:3:", found[0])


class PathsTest(unittest.TestCase):
    def test_agent_configuration_paths_only(self):
        paths = Policy(ROOT).scan_paths(["src/a.py", "AGENTS.md", ".claude/settings.json", "docs/skill.md",
                                         "ai/model.py", "src/claude_client.py", ".cursorrules",
                                         ".github/copilot-instructions.md", "AGENTS.md"])
        self.assertEqual(paths, ["  forbidden path | AGENTS.md", "  forbidden path | .claude/settings.json",
                                 "  forbidden path | docs/skill.md", "  forbidden path | .cursorrules",
                                 "  forbidden path | .github/copilot-instructions.md"])

    def test_profile_agents_lets_agent_paths_through(self):
        agents = checks_for_profile(PROFILE_AGENTS)
        paths = Policy(ROOT).scan_paths(["AGENTS.md", ".claude/settings.json", "docs/skill.md", "CLAUDE.md",
                                         "docs/parent repo.md"], agents)
        self.assertEqual(paths, [])

    def test_profile_agents_keeps_secret_data_and_local_path(self):
        agents = checks_for_profile(PROFILE_AGENTS)
        for path in ("data/secret-data/x.json", "C:/example/work/x.md"):
            self.assertTrue(Policy(ROOT).scan_paths([path], agents), path)
        self.assertTrue(Policy(ROOT).scan_paths(["data/secret-data/x.json"]))
        self.assertTrue(Policy(ROOT).scan_paths(["data/secret-data/x.json"], Checks(False, False, False, False)))

    def test_profile_agents_keeps_credentials_in_contents(self):
        self.assertTrue(findings(['token = "%s"' % TOKEN], checks_for_profile(PROFILE_AGENTS)))

    def test_no_profile_is_every_check(self):
        self.assertEqual(checks_for_profile(None), Checks())
        with self.assertRaises(ValueError):
            checks_for_profile("everything")


class ProfilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def load(self, content):
        write(self.root / PROFILES, content)
        return load_profiles(self.root)

    def test_one_profile_per_repo_with_comments(self):
        self.assertEqual(self.load("# comment\n\ntoolkit\tagents\tits subject is agents\n"),
                         {"toolkit": "agents"})

    def test_without_the_list_none(self):
        self.assertEqual(load_profiles(self.root), {})

    def test_fails_closed(self):
        for content, reason in [
            ("toolkit\tagents\n", "three columns"),
            ("toolkit\tagents\t \n", "three columns"),
            ("toolkit agents reason\n", "three columns"),
            ("toolkit\tagents\treason\textra\n", "three columns"),
            ("toolkit\teverything\treason\n", "is not a profile"),
            ("toolkit\tAgents\treason\n", "is not a profile"),
            ("../toolkit\tagents\treason\n", "is not a repo name"),
            ("..\tagents\treason\n", "is not a repo name"),
            ("toolkit\tagents\tone\ntoolkit\tagents\tother\n", "already has its profile"),
        ]:
            with self.assertRaisesRegex(ValueError, reason, msg=repr(content)):
                self.load(content)

    def test_an_unreadable_list_fails_closed(self):
        (self.root / PROFILES).mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            load_profiles(self.root)

    def test_a_list_that_is_not_utf8_fails_closed(self):
        (self.root / "catalog").mkdir()
        (self.root / PROFILES).write_bytes(b"toolkit\tagents\t\xff\n")
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            load_profiles(self.root)


class LeakPhrasesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def load(self, content):
        write(self.root / LEAK_PHRASES, content)
        return load_leak_phrases(self.root)

    def test_phrases_in_lower_case_with_comments(self):
        self.assertEqual(self.load("# extra\n\nCarpeta Padre\tSpanish\nrepo raiz\tSpanish\n"),
                         ["carpeta padre", "repo raiz"])

    def test_without_the_list_none(self):
        self.assertEqual(load_leak_phrases(self.root), [])

    def test_fails_closed_naming_the_line(self):
        for content, reason in [
            ("carpeta padre\n", ":1: two columns"),
            ("carpeta padre\t \n", ":1: two columns"),
            ("# c\ncarpeta padre\tone\textra\n", ":2: two columns"),
            ("abc\treason\n", ":1: 'abc' is too short"),
            ("carpeta padre\tone\nCARPETA PADRE\tother\n", ":2: 'CARPETA PADRE' is already above"),
        ]:
            with self.assertRaisesRegex(ValueError, reason, msg=repr(content)):
                self.load(content)

    def test_an_unreadable_list_fails_closed(self):
        (self.root / LEAK_PHRASES).mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            load_leak_phrases(self.root)

    def test_the_policy_adds_them_to_the_base_phrases(self):
        sample = Sample()
        sample.add("copiado de la carpeta padre", "a.md", 1)
        sample.add("copied from the parent repo", "a.md", 2)
        self.assertEqual(len(Policy(self.root).scan(sample)), 1)
        write(self.root / LEAK_PHRASES, "carpeta padre\tSpanish\n")
        found = Policy(self.root).scan(sample)
        self.assertEqual(len(found), 2, found)
        self.assertTrue(Policy(self.root).path_hit("docs/carpeta padre.md"))
        self.assertEqual(Policy(self.root).scan(sample, Checks(leak_phrases=False)), [])

    def test_a_malformed_list_stops_the_policy(self):
        write(self.root / LEAK_PHRASES, "carpeta padre\n")
        with self.assertRaisesRegex(ItmError, "leak-phrases.tsv:1:"):
            Policy(self.root)


if __name__ == "__main__":
    unittest.main()
