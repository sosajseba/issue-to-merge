import os
import tempfile
import unittest
from pathlib import Path

from issue_to_merge import config
from issue_to_merge.base import ItmError

from .helpers import write


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "work"
        write(self.root / config.MARKER, "# defaults\nITM_UPDATE_MINUTES=15\nITM_GIT_PROTOCOL=https\n")

    def personal(self, content):
        write(self.root / config.CONFIG_FILE, content)

    def test_find_root_walks_up(self):
        inner = self.root / "repos" / "demo" / "src"
        inner.mkdir(parents=True)
        self.assertEqual(config.find_root(inner), self.root)
        self.assertEqual(config.require_root(inner), self.root)

    def test_outside_a_work_folder(self):
        outside = Path(self.tmp.name) / "elsewhere"
        outside.mkdir()
        self.assertIsNone(config.find_root(outside))
        with self.assertRaisesRegex(ItmError, "not a work folder"):
            config.require_root(outside)

    def test_personal_values_override_defaults(self):
        self.personal('ITM_GIT_EMAIL=dev@example.invalid\nITM_GIT_NAME="Demo Dev"\nITM_UPDATE_MINUTES=5\n')
        cfg = config.load(self.root)
        self.assertEqual(cfg.git_email, "dev@example.invalid")
        self.assertEqual(cfg.git_name, "Demo Dev")
        self.assertEqual(cfg.update_minutes, "5")
        self.assertEqual(cfg.git_protocol, "https")
        self.assertEqual(cfg.credstore_prefix, config.DEFAULT_PREFIX)
        self.assertTrue(config.config_present(cfg))
        config.require_config(cfg)

    def test_values_are_not_expanded_and_only_itm_keys_count(self):
        self.personal("ITM_GIT_NAME=$HOME\\x\nOTHER=1\nexport ITM_GITHUB_OWNER=octo-org\n# ITM_GIT_EMAIL=a@b\n")
        cfg = config.load(self.root)
        self.assertEqual(cfg.git_name, "$HOME\\x")
        self.assertNotIn("OTHER", cfg.values)
        self.assertEqual(cfg.github_owner, "")
        self.assertEqual(cfg.git_email, "")

    def test_environment_variables_do_not_count(self):
        os.environ["ITM_GIT_EMAIL"] = "intruder@example.invalid"
        self.addCleanup(os.environ.pop, "ITM_GIT_EMAIL", None)
        cfg = config.load(self.root)
        self.assertEqual(cfg.git_email, "")
        with self.assertRaisesRegex(ItmError, "no identity configured"):
            config.require_config(cfg)

    def test_an_unknown_protocol_is_ssh(self):
        self.personal("ITM_GIT_PROTOCOL=ftp\n")
        self.assertEqual(config.load(self.root).git_protocol, "ssh")

    def test_an_unreadable_file_is_an_error_not_an_empty_config(self):
        (self.root / config.CONFIG_FILE).mkdir(parents=True)
        with self.assertRaisesRegex(ItmError, "could not be read"):
            config.load(self.root)

    def test_a_file_that_is_not_utf8_is_an_error(self):
        (self.root / config.STATE_DIR).mkdir()
        (self.root / config.CONFIG_FILE).write_bytes(b"ITM_GIT_NAME=\xff\n")
        with self.assertRaisesRegex(ItmError, "could not be read"):
            config.load(self.root)

    def test_github_owner(self):
        self.personal("ITM_GITHUB_OWNER=octo-org\n")
        self.assertEqual(config.require_github_owner(config.load(self.root)), "octo-org")

    def test_github_owner_refusals(self):
        with self.assertRaisesRegex(ItmError, "ITM_GITHUB_OWNER is missing"):
            config.require_github_owner(config.load(self.root))
        for bad in ("octo/org", "-octo", "a" * 40, "octo org"):
            self.personal("ITM_GITHUB_OWNER=%s\n" % bad)
            with self.assertRaisesRegex(ItmError, "not a valid GitHub account", msg=bad):
                config.require_github_owner(config.load(self.root))


if __name__ == "__main__":
    unittest.main()
