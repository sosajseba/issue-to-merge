"""The credential store.

Linux (systemd-creds --user) runs with a fake systemd-creds and a temporary
folder, on every platform: the backend is called directly. Windows
(Credential Manager) runs against the real store, so only on a disposable CI
runner, with a random prefix that it removes at the end: never on someone's
machine. macOS (the Keychain, with security) runs with a fake security on
every platform, and against the real one only on a macOS CI runner, in a
temporary keychain.
"""
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

from issue_to_merge import credstore
from issue_to_merge.base import ItmError

from .helpers import write

VALUE = "test-value-123"

# A fake systemd-creds: it "encrypts" by reversing the text and keeps the name
# inside, as the real one does. FAKE_CREDS_MODE changes its behavior.
FAKE = r'''
import os, sys
args = sys.argv[1:]
mode = os.environ.get("FAKE_CREDS_MODE", "")
if mode == "old":
    sys.stderr.write("systemd-creds: unrecognized option '--user'\n")
    sys.exit(1)
assert args[0] == "--user" and args[2].startswith("--name=") and len(args) == 5, args
action, name = args[1], args[2].split("=", 1)[1]
# The secret goes in and out through the standard streams, never a file.
assert (action == "encrypt" and args[3] == "-") or (action == "decrypt" and args[4] == "-"), args
if action == "encrypt":
    data = sys.stdin.buffer.read()
    if mode == "broken":
        data = b"garbage"
    with open(args[4], "wb") as f:
        f.write(name.encode() + b"\n" + data[::-1])
elif action == "decrypt":
    with open(args[3], "rb") as f:
        stored, data = f.read().split(b"\n", 1)
    if stored.decode() != name:
        sys.stderr.write("Embedded credential name does not match\n")
        sys.exit(1)
    if mode == "broken":
        data = b"something else"[::-1]
    elif mode == "binary":
        data = b"\xff\xfe\x00"
    sys.stdout.buffer.write(data[::-1])
'''


class Cfg:
    def __init__(self, prefix="itm-test"):
        self.credstore_prefix = prefix
        self.github_owner = "octo-org"


class LinuxStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp = Path(self.tmp.name).resolve()
        fake = tmp / "fake_creds.py"
        write(fake, FAKE)
        saved = (credstore.SYSTEMD_CREDS, credstore.CRED_DIR, credstore.shutil.which,
                 credstore._windows, credstore.available, credstore._macos)

        def restore():
            (credstore.SYSTEMD_CREDS, credstore.CRED_DIR, credstore.shutil.which,
             credstore._windows, credstore.available, credstore._macos) = saved
        self.addCleanup(restore)
        # On a Mac the public functions would go to the Keychain.
        credstore._macos = lambda: False
        self.addCleanup(os.environ.pop, "FAKE_CREDS_MODE", None)
        credstore.SYSTEMD_CREDS = [sys.executable, str(fake)]
        credstore.CRED_DIR = str(tmp / "config")
        self.config_dir = tmp / "config"
        self.cfg = Cfg()
        self.file = self.config_dir / "itm-test" / "github-pat.cred"

    def mode(self, value):
        os.environ["FAKE_CREDS_MODE"] = value

    def test_store_and_read(self):
        self.assertFalse(credstore._linux_exists("github-pat", self.cfg))
        with self.assertRaisesRegex(ItmError, "not loaded.*itm credentials set github-pat"):
            credstore._linux_read("github-pat", self.cfg)
        credstore._linux_write("github-pat", VALUE, self.cfg)
        self.assertTrue(self.file.is_file())
        self.assertNotIn(VALUE.encode(), self.file.read_bytes())
        self.assertFalse(self.file.with_name(self.file.name + ".new").exists())
        if os.name != "nt":
            self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.file.parent.stat().st_mode & 0o777, 0o700)
        self.assertTrue(credstore._linux_exists("github-pat", self.cfg))
        self.assertEqual(credstore._linux_read("github-pat", self.cfg), VALUE)

    def test_store_again_replaces_and_keeps_the_value_exact(self):
        credstore._linux_write("github-pat", VALUE, self.cfg)
        credstore._linux_write("github-pat", VALUE + "\n", self.cfg)
        self.assertEqual(credstore._linux_read("github-pat", self.cfg), VALUE + "\n")

    def test_public_functions_use_the_linux_backend_outside_windows(self):
        credstore._windows = lambda: False
        credstore.available = lambda: True
        self.assertFalse(credstore.secret_exists("github-pat", self.cfg))
        credstore.write_secret("github-pat", VALUE, self.cfg)
        self.assertTrue(credstore.secret_exists("github-pat", self.cfg))
        self.assertEqual(credstore.read_secret("github-pat", self.cfg), VALUE)
        self.assertTrue(credstore.remove_secret("github-pat", self.cfg))
        self.assertFalse(credstore.remove_secret("github-pat", self.cfg))

    def test_a_secret_outside_the_inventory_is_refused(self):
        credstore._windows = lambda: False
        credstore.available = lambda: True
        for call in (lambda: credstore.read_secret("other", self.cfg),
                     lambda: credstore.write_secret("other", VALUE, self.cfg),
                     lambda: credstore.remove_secret("other", self.cfg)):
            with self.assertRaisesRegex(ItmError, "not in the inventory"):
                call()
        self.assertFalse((self.config_dir / "itm-test" / "other.cred").exists())

    def test_the_name_goes_inside_the_encrypted_file(self):
        credstore._linux_write("github-pat", VALUE, self.cfg)
        other = self.config_dir / "other" / "github-pat.cred"
        other.parent.mkdir(parents=True)
        other.write_bytes(self.file.read_bytes())
        with self.assertRaisesRegex(ItmError, "could not be decrypted"):
            credstore._linux_read("github-pat", Cfg("other"))

    def test_a_prefix_with_slashes_or_dots_is_refused(self):
        for prefix in ("../outside", "..", ".", "a/b", "a b", "", "itm\n"):
            with self.assertRaisesRegex(ItmError, "ITM_CREDSTORE_PREFIX", msg=prefix):
                credstore._cred_file("github-pat", Cfg(prefix))
            with self.assertRaisesRegex(ItmError, "ITM_CREDSTORE_PREFIX", msg=prefix):
                credstore._target("github-pat", Cfg(prefix))

    def test_an_encryption_that_does_not_read_back_is_not_stored(self):
        credstore._linux_write("github-pat", VALUE, self.cfg)
        self.mode("broken")
        with self.assertRaisesRegex(ItmError, "could not be read back"):
            credstore._linux_write("github-pat", "other", self.cfg)
        self.assertFalse(self.file.with_name(self.file.name + ".new").exists())
        os.environ.pop("FAKE_CREDS_MODE")
        self.assertEqual(credstore._linux_read("github-pat", self.cfg), VALUE)

    def test_content_that_is_not_text_is_refused(self):
        credstore._linux_write("github-pat", VALUE, self.cfg)
        self.mode("binary")
        with self.assertRaisesRegex(ItmError, "not UTF-8 text"):
            credstore._linux_read("github-pat", self.cfg)

    def test_a_systemd_without_user_says_which_version_is_needed(self):
        credstore._linux_write("github-pat", VALUE, self.cfg)
        self.mode("old")
        with self.assertRaisesRegex(ItmError, "systemd 256"):
            credstore._linux_read("github-pat", self.cfg)

    def test_without_systemd_creds_nothing_is_stored(self):
        credstore.SYSTEMD_CREDS = None
        credstore.shutil.which = lambda _: None
        with self.assertRaisesRegex(ItmError, "no credential store"):
            credstore._linux_write("github-pat", "x", Cfg("none"))
        self.assertFalse((self.config_dir / "none" / "github-pat.cred").exists())
        if sys.platform.startswith("linux"):
            self.assertFalse(credstore.available())
            self.assertFalse(credstore.secret_exists("github-pat", self.cfg))
            with self.assertRaisesRegex(ItmError, "no credential store"):
                credstore.read_secret("github-pat", self.cfg)

    def test_remove(self):
        credstore._linux_write("github-pat", VALUE, self.cfg)
        self.assertTrue(credstore._linux_remove("github-pat", self.cfg))
        self.assertFalse(self.file.exists())
        self.assertFalse(credstore._linux_remove("github-pat", self.cfg))

    def test_description(self):
        self.assertIn("octo-org", credstore.description("github-pat", self.cfg))
        self.assertEqual(credstore.description("other", self.cfg), "(no description)")


@unittest.skipUnless(sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true",
                     "the real Windows store is only touched on a disposable CI runner")
class WindowsStoreTest(unittest.TestCase):
    """Each test that gets to its end counts. At the end of the class, a
    workflow command leaves an annotation on the CI run saying how many ran
    against the real store: a run without it on Windows means they were
    skipped, and that can be checked from the API without reading logs."""

    passed = 0

    @classmethod
    def tearDownClass(cls):
        print("\n::notice title=Windows credential store::%d of %d tests ran against the real Credential Manager "
              "(Python %d.%d)" % (cls.passed, len(TESTS_AGAINST_THE_REAL_STORE), sys.version_info[0],
                                  sys.version_info[1]), flush=True)

    def setUp(self):
        self.cfg = Cfg("itm-ci-" + uuid.uuid4().hex[:12])
        self.addCleanup(self._cleanup)

    def _passed(self):
        type(self).passed += 1

    def _cleanup(self):
        try:
            credstore.remove_secret("github-pat", self.cfg)
        except ItmError:
            pass

    def test_store_read_and_remove(self):
        self.assertTrue(credstore.available())
        self.assertFalse(credstore.secret_exists("github-pat", self.cfg))
        with self.assertRaisesRegex(ItmError, "not loaded"):
            credstore.read_secret("github-pat", self.cfg)
        credstore.write_secret("github-pat", VALUE + "ñ", self.cfg)
        self.assertTrue(credstore.secret_exists("github-pat", self.cfg))
        self.assertEqual(credstore.read_secret("github-pat", self.cfg), VALUE + "ñ")
        credstore.write_secret("github-pat", VALUE + "-new", self.cfg)
        self.assertEqual(credstore.read_secret("github-pat", self.cfg), VALUE + "-new")
        self.assertTrue(credstore.remove_secret("github-pat", self.cfg))
        self.assertFalse(credstore.remove_secret("github-pat", self.cfg))
        self._passed()

    def test_a_value_over_the_limit_is_refused(self):
        with self.assertRaisesRegex(ItmError, "over the"):
            credstore.write_secret("github-pat", "x" * (credstore.CRED_MAX_BLOB // 2 + 1), self.cfg)
        self.assertFalse(credstore.secret_exists("github-pat", self.cfg))
        self._passed()


TESTS_AGAINST_THE_REAL_STORE = [name for name in dir(WindowsStoreTest) if name.startswith("test_")]


# A fake security: it keeps the items in a JSON file, takes "-i" with the
# command on its standard input, as the real one does, and writes each list of
# arguments it gets to a log, so a test can check the value never was one.
# FAKE_SECURITY_MODE changes its behavior.
FAKE_SECURITY = r'''
import json, os, sys
store, log = sys.argv[1], sys.argv[2]
args = sys.argv[3:]
mode = os.environ.get("FAKE_SECURITY_MODE", "")
with open(log, "a") as f:
    f.write(json.dumps(args) + "\n")
if args == ["-i"]:
    line = sys.stdin.read()
    assert line.endswith("\n") and line.count("\n") == 1, line
    args = line.split()
    if mode == "silent":
        sys.exit(0)  # the real one may fail inside -i and still end with 0
items = json.load(open(store)) if os.path.exists(store) else {}
action, rest = args[0], args[1:]
opts, keychain, i = {}, None, 0
while i < len(rest):
    if rest[i] in ("-a", "-s", "-w") and i + 1 < len(rest) and not (rest[i] == "-w" and action != "add-generic-password"):
        opts[rest[i]] = rest[i + 1]
        i += 2
    elif rest[i] in ("-U", "-w"):
        opts[rest[i]] = True
        i += 1
    else:
        assert keychain is None, rest
        keychain = rest[i]
        i += 1
key = "%s|%s|%s" % (keychain, opts["-a"], opts["-s"])
if action == "add-generic-password":
    assert "-U" in opts, args
    items[key] = opts["-w"]
elif action == "find-generic-password":
    if key not in items:
        sys.stderr.write("security: SecKeychainSearchCopyNext: The specified item could not be found.\n")
        sys.exit(44)
    if opts.get("-w") is True:
        data = items[key].encode() + b"\n"
        if mode == "binary":
            data = b"\xff\xfe\n"
        sys.stdout.buffer.write(data)
    else:
        sys.stdout.write('keychain: "x"\nclass: "genp"\n')
elif action == "delete-generic-password":
    if key not in items:
        sys.exit(44)
    del items[key]
elif action == "locked":
    sys.exit(51)
json.dump(items, open(store, "w"))
'''


class MacStoreTest(unittest.TestCase):
    """The macOS backend against the fake security, on every platform."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp = Path(self.tmp.name).resolve()
        fake = tmp / "fake_security.py"
        write(fake, FAKE_SECURITY)
        self.log = tmp / "args.log"
        saved = (credstore.SECURITY, credstore.KEYCHAIN, credstore._macos, credstore._windows)

        def restore():
            credstore.SECURITY, credstore.KEYCHAIN, credstore._macos, credstore._windows = saved
        self.addCleanup(restore)
        self.addCleanup(os.environ.pop, "FAKE_SECURITY_MODE", None)
        credstore.SECURITY = [sys.executable, str(fake), str(tmp / "items.json"), str(self.log)]
        credstore.KEYCHAIN = None
        self.cfg = Cfg()

    def arguments(self):
        import json
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_store_read_and_remove(self):
        self.assertFalse(credstore._macos_exists("github-pat", self.cfg))
        with self.assertRaisesRegex(ItmError, "not loaded.*itm credentials set github-pat"):
            credstore._macos_read("github-pat", self.cfg)
        credstore._macos_write("github-pat", VALUE, self.cfg)
        self.assertTrue(credstore._macos_exists("github-pat", self.cfg))
        self.assertEqual(credstore._macos_read("github-pat", self.cfg), VALUE)
        credstore._macos_write("github-pat", VALUE + "-new", self.cfg)
        self.assertEqual(credstore._macos_read("github-pat", self.cfg), VALUE + "-new")
        self.assertTrue(credstore._macos_remove("github-pat", self.cfg))
        self.assertFalse(credstore._macos_remove("github-pat", self.cfg))
        self.assertFalse(credstore._macos_exists("github-pat", self.cfg))

    def test_the_value_never_goes_as_an_argument(self):
        credstore._macos_write("github-pat", VALUE, self.cfg)
        credstore._macos_read("github-pat", self.cfg)
        calls = self.arguments()
        self.assertIn(["-i"], calls)
        for args in calls:
            self.assertFalse(any(VALUE in arg for arg in args), args)

    def test_the_item_is_named_by_prefix_and_name(self):
        credstore._macos_write("github-pat", VALUE, self.cfg)
        find = [args for args in self.arguments() if args and args[0] == "find-generic-password"][0]
        self.assertEqual(find[:5], ["find-generic-password", "-a", "github-pat", "-s", "itm-test:github-pat"])
        # Another prefix is another item.
        self.assertFalse(credstore._macos_exists("github-pat", Cfg("other")))

    def test_a_value_the_line_would_change_is_refused_before_storing(self):
        for value in ("with space", 'quo"te', "quo'te", "back\\slash", "tab\there", "new\nline", "eñe", "",
                      "ends-in-newline\n", "ends-in-return\r"):
            with self.assertRaisesRegex(ItmError, "printable ASCII", msg=repr(value)):
                credstore._macos_write("github-pat", value, self.cfg)
        self.assertFalse(self.log.exists())

    def test_a_store_that_does_not_read_back_fails(self):
        credstore._macos_write("github-pat", VALUE, self.cfg)
        os.environ["FAKE_SECURITY_MODE"] = "silent"
        with self.assertRaisesRegex(ItmError, "did not give the same value back"):
            credstore._macos_write("github-pat", "other-value", self.cfg)

    def test_content_that_is_not_text_is_refused(self):
        credstore._macos_write("github-pat", VALUE, self.cfg)
        os.environ["FAKE_SECURITY_MODE"] = "binary"
        with self.assertRaisesRegex(ItmError, "not UTF-8 text"):
            credstore._macos_read("github-pat", self.cfg)

    def test_another_error_is_not_taken_as_missing(self):
        # An exit code that is not "not found" (a locked keychain, a denied
        # access) fails closed: it is neither "missing" nor "removed".
        credstore.SECURITY = [sys.executable, "-c", "import sys; sys.exit(51)"]
        for call in (lambda: credstore._macos_exists("github-pat", self.cfg),
                     lambda: credstore._macos_read("github-pat", self.cfg),
                     lambda: credstore._macos_remove("github-pat", self.cfg)):
            with self.assertRaisesRegex(ItmError, "code 51"):
                call()

    def test_the_public_functions_use_the_keychain_on_macos(self):
        credstore._macos = lambda: True
        credstore._windows = lambda: False
        self.assertTrue(credstore.available())
        self.assertFalse(credstore.secret_exists("github-pat", self.cfg))
        credstore.write_secret("github-pat", VALUE, self.cfg)
        self.assertTrue(credstore.secret_exists("github-pat", self.cfg))
        self.assertEqual(credstore.read_secret("github-pat", self.cfg), VALUE)
        self.assertTrue(credstore.remove_secret("github-pat", self.cfg))
        with self.assertRaisesRegex(ItmError, "not in the inventory"):
            credstore.write_secret("other", VALUE, self.cfg)

    def test_without_security_there_is_no_store(self):
        credstore._macos = lambda: True
        credstore._windows = lambda: False
        saved = credstore.shutil.which, credstore.SECURITY_DEFAULT

        def restore():
            credstore.shutil.which, credstore.SECURITY_DEFAULT = saved
        self.addCleanup(restore)
        credstore.SECURITY = None
        credstore.SECURITY_DEFAULT = self.tmp.name + "/no-security"
        credstore.shutil.which = lambda _: None
        self.assertFalse(credstore.available())
        self.assertIn("security tool", credstore.unavailable_reason())
        with self.assertRaisesRegex(ItmError, "no credential store"):
            credstore.write_secret("github-pat", VALUE, self.cfg)


@unittest.skipUnless(sys.platform == "darwin" and os.environ.get("GITHUB_ACTIONS") == "true",
                     "the real Keychain is only touched on a disposable CI runner")
class RealKeychainTest(unittest.TestCase):
    """The real security, against a keychain the test creates in a temporary
    folder and deletes at the end: never the login one. As on Windows, an
    annotation on the CI run says how many ran."""

    passed = 0

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.keychain = str(Path(cls.tmp.name).resolve() / "itm-test.keychain-db")
        # The password of a keychain that lives for this test only. It goes
        # through the standard input as well.
        unlock = uuid.uuid4().hex
        line = "create-keychain -p %s %s\nset-keychain-settings %s\n" % (unlock, cls.keychain, cls.keychain)
        subprocess.run(["/usr/bin/security", "-i"], input=line.encode(), check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        cls.saved = credstore.KEYCHAIN, credstore.SECURITY
        credstore.KEYCHAIN, credstore.SECURITY = cls.keychain, None

    @classmethod
    def tearDownClass(cls):
        credstore.KEYCHAIN, credstore.SECURITY = cls.saved
        subprocess.run(["/usr/bin/security", "delete-keychain", cls.keychain],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        cls.tmp.cleanup()
        print("\n::notice title=macOS credential store::%d of %d tests ran against the real Keychain "
              "(Python %d.%d)" % (cls.passed, len(TESTS_AGAINST_THE_REAL_KEYCHAIN), sys.version_info[0],
                                  sys.version_info[1]), flush=True)

    def setUp(self):
        self.cfg = Cfg("itm-ci-" + uuid.uuid4().hex[:12])

    def test_store_read_and_remove(self):
        self.assertTrue(credstore.available())
        self.assertFalse(credstore.secret_exists("github-pat", self.cfg))
        with self.assertRaisesRegex(ItmError, "not loaded"):
            credstore.read_secret("github-pat", self.cfg)
        credstore.write_secret("github-pat", VALUE, self.cfg)
        self.assertTrue(credstore.secret_exists("github-pat", self.cfg))
        self.assertEqual(credstore.read_secret("github-pat", self.cfg), VALUE)
        credstore.write_secret("github-pat", VALUE + "-new", self.cfg)
        self.assertEqual(credstore.read_secret("github-pat", self.cfg), VALUE + "-new")
        self.assertTrue(credstore.remove_secret("github-pat", self.cfg))
        self.assertFalse(credstore.remove_secret("github-pat", self.cfg))
        type(self).passed += 1

    def test_every_character_the_line_takes_comes_back_exact(self):
        value = "fake_" + "A1b2C3d4_" * 9 + "!#$%&()*+,-./:;<=>?@[]^`{|}~"
        credstore.write_secret("github-pat", value, self.cfg)
        self.addCleanup(credstore.remove_secret, "github-pat", self.cfg)
        self.assertEqual(credstore.read_secret("github-pat", self.cfg), value)
        type(self).passed += 1


TESTS_AGAINST_THE_REAL_KEYCHAIN = [name for name in dir(RealKeychainTest) if name.startswith("test_")]


if __name__ == "__main__":
    unittest.main()
