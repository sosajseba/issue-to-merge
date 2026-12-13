"""itm verify: what is asked, the decisions on the environment, the judgement
of summary.json and, end to end against the example repo, bringing the app of
an instance up and down. The capture itself runs only with a real browser
(ITM_TEST_PLAYWRIGHT)."""
import argparse
import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge import config, instances
from issue_to_merge.base import ItmError
from issue_to_merge.commands import measure, verify

from .gitfixtures import GitCase, needs_git
from .helpers import LocalHTTPServer, run_itm, write
from .test_instances import EXAMPLE, EXAMPLE_FILES


class AskedTest(unittest.TestCase):
    def test_widths_and_themes(self):
        self.assertEqual(verify.widths("desktop,390"), [list(verify.DESKTOP), ["390", 390, 844, True]])
        for bad in ("", "tablet", "100", "2000", "\u00b2", "39\u0660"):
            with self.assertRaises(ItmError):
                verify.widths(bad)
        self.assertEqual(verify.themes("light,dark"), ["light", "dark"])
        with self.assertRaises(ItmError):
            verify.themes("sepia")

    def test_steps(self):
        folder = Path(self.tmp())
        good = folder / "good.json"
        write(good, json.dumps([{"click": "#a", "capture": "after-click"}, {"type": "#n", "text": "Ana"},
                                {"key": "Enter", "on": "#n"}, {"wait": ".saved"}]))
        self.assertEqual(len(verify.read_steps(str(good))), 4)
        for steps in ({"click": "#a"}, [{"click": "#a", "wait": "#b"}], [{"type": "#n"}], [{"click": "#a", "text": "x"}],
                      [{"wait": "#a", "on": "#b"}], [{"click": "#a", "capture": "../x"}], [{"click": ""}],
                      [{"click": "#a", "script": "x"}], ["#a"]):
            bad = folder / "bad.json"
            write(bad, json.dumps(steps))
            with self.assertRaises(ItmError, msg=steps):
                verify.read_steps(str(bad))
        write(folder / "broken.json", "[{")
        with self.assertRaises(ItmError):
            verify.read_steps(str(folder / "broken.json"))

    def tmp(self):
        import tempfile
        path = tempfile.mkdtemp(prefix="itm-verify-")
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def test_address(self):
        self.assertEqual(verify.address("/notes", "http://127.0.0.1:8800/"), "http://127.0.0.1:8800/notes")
        self.assertEqual(verify.address("http://127.0.0.1:8800/x", "http://127.0.0.1:8800"), "http://127.0.0.1:8800/x")
        self.assertEqual(verify.address("/go?next=http://localhost/", "http://127.0.0.1:8800"),
                         "http://127.0.0.1:8800/go?next=http://localhost/")
        base = "http://127.0.0.1:8800"
        for path, base in (("notes", base), ("https://example.invalid/", base), ("/notes", "http://example.invalid"),
                           ("/notes", None), ("http://user" + ":" + "pw" + "@127.0.0.1:8800/", base),
                           ("file:///etc/passwd", base), ("http://localhost:3000/", base),
                           ("http://127.0.0.1:8801/", base), ("https://127.0.0.1:8800/", base)):
            with self.assertRaises(ItmError, msg=(path, base)):
                verify.address(path, base)

    def test_the_app_of_a_whole_address_and_of_a_path(self):
        values = {"APP": "http://127.0.0.1:8800", "CONSOLE": "http://127.0.0.1:8900/", "DB": "postgres://u" + ":" + "p@x/db"}
        both = ["APP", "CONSOLE"]
        self.assertEqual(verify.target("/s", both, values), ("APP", "http://127.0.0.1:8800/s"))
        self.assertEqual(verify.target("/s", ["CONSOLE"], values), ("CONSOLE", "http://127.0.0.1:8900/s"))
        self.assertEqual(verify.target("http://127.0.0.1:8900/x", both, values), ("CONSOLE", "http://127.0.0.1:8900/x"))
        self.assertEqual(verify.target("http://127.0.0.1:8800/x", both, values), ("APP", "http://127.0.0.1:8800/x"))
        for path, apps in (("http://127.0.0.1:8901/", both), ("http://127.0.0.1:8800/", ["CONSOLE"]),
                           ("https://example.invalid/", both)):
            with self.assertRaises(ItmError, msg=(path, apps)):
                verify.target(path, apps, values)
        with self.assertRaises(ItmError):
            verify.target("http://127.0.0.1:8800/", ["APP", "MISSING"], values)

    def test_pick_app_and_what_is_hidden(self):
        declaration = instances.Declaration("demo", "dev.py", ["APP", "CONSOLE"])
        self.assertEqual(verify.pick_app(declaration, None), ["APP", "CONSOLE"])
        self.assertEqual(verify.pick_app(declaration, "CONSOLE"), ["CONSOLE"])
        with self.assertRaises(ItmError) as caught:
            verify.pick_app(declaration, "OTHER")
        self.assertIn("APP, CONSOLE", str(caught.exception))
        secret = "http://user" + ":" + "pw" + "@127.0.0.1:8900"
        values = {"APP": "http://127.0.0.1:8800", "CONSOLE": secret, "DB": "/data/db.sqlite"}
        self.assertEqual(sorted(verify.hidden_values(values, declaration)), sorted([secret, "/data/db.sqlite"]))

    def test_decide(self):
        self.assertEqual(verify.decide(0), "use")
        self.assertEqual(verify.decide(3), "up")
        for code in (1, 2, 4):
            with self.assertRaises(ItmError):
                verify.decide(code)

    def test_judge(self):
        ok = {"runs": [{"width": "desktop", "theme": "light", "images": ["desktop-light.png"]}]}
        self.assertEqual(verify.judge(ok), (0, []))
        warned = {"runs": [dict(ok["runs"][0], console=[{"type": "warning", "text": "deprecated"}])]}
        self.assertEqual(verify.judge(warned)[0], 0)
        broken = {"runs": [dict(ok["runs"][0], console=[{"type": "error", "text": "boom"}],
                                failedRequests=[{"url": "http://127.0.0.1/api", "why": "HTTP 500"}])]}
        code, lines = verify.judge(broken)
        self.assertEqual(code, 1)
        self.assertEqual(len(lines), 2)
        self.assertEqual(verify.judge(broken, ["boom", "HTTP 500"])[0], 0)
        violation = {"runs": [dict(ok["runs"][0], violations=[
            {"rule": "button-name", "impact": "critical", "image": "x.png", "targets": ["#save"]},
            {"rule": "region", "impact": "moderate", "image": "x.png", "targets": ["main"]}])]}
        self.assertEqual(verify.judge(violation)[0], 1)
        self.assertEqual(verify.judge(violation, ["button-name"])[0], 0)
        step = {"runs": [dict(ok["runs"][0], images=[], failedStep={"index": 2, "step": {"click": "#x"}, "why": "t"})]}
        self.assertEqual(verify.judge(step)[0], 2)
        typed = {"runs": [dict(ok["runs"][0], images=[], failedStep={"index": 1, "step": {"type": "#pass", "text":
                                                                                         "s3cr3t-typed"}, "why": "t"})]}
        code, lines = verify.judge(typed)
        self.assertEqual(code, 2)
        self.assertNotIn("s3cr3t-typed", "".join(lines))
        self.assertIn("#pass", "".join(lines))
        self.assertEqual(verify.judge({"runs": []})[0], 2)
        self.assertEqual(verify.judge({"error": "no axe"})[0], 2)
        self.assertEqual(verify.judge({"runs": [{"width": "desktop", "theme": "light", "images": []}]})[0], 2)


def free_port():
    with contextlib.closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class NameLookupTest(unittest.TestCase):
    """The servers on 127.0.0.1 do not ask for the name of their address:
    http.server's HTTPServer asks socket.getfqdn, and on macOS runners that
    lookup took ~35 s each time, in every --up of the example (#170)."""

    def assert_no_lookup(self, make):
        with mock.patch.object(socket, "getfqdn", side_effect=AssertionError("getfqdn was asked")):
            server = make()
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_name, "127.0.0.1")
        self.assertEqual(server.server_port, server.server_address[1])

    def test_the_example_server(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("instances_demo_dev", str(EXAMPLE / "dev.py"))
        dev = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dev)
        self.assert_no_lookup(lambda: dev.Server(("127.0.0.1", 0), dev.Page))

    def test_the_server_of_the_tests(self):
        from http.server import BaseHTTPRequestHandler
        self.assert_no_lookup(lambda: LocalHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler))


@needs_git
class FindPlaywrightTest(unittest.TestCase):
    """Which node_modules/playwright is used, with and without --accessibility."""

    def copy(self, *folders, axe=()):
        import tempfile
        copy = Path(tempfile.mkdtemp(prefix="itm-verify-")).resolve()
        self.addCleanup(shutil.rmtree, str(copy), True)
        for folder in folders:
            write(copy / folder / "node_modules" / "playwright" / "package.json", "{}\n")
        for folder in axe:
            write(copy / folder / "node_modules" / "@axe-core" / "playwright" / "package.json", "{}\n")
        return copy

    def test_accessibility_prefers_the_one_with_axe_next_to_it(self):
        copy = self.copy("a", "b", axe=["b"])
        self.assertEqual(verify.find_playwright(copy, accessibility=True), copy / "b" / "node_modules" / "playwright")
        self.assertEqual(verify.find_playwright(copy), copy / "a" / "node_modules" / "playwright")

    def test_axe_without_playwright_next_to_it_does_not_count(self):
        copy = self.copy("b", "c", axe=["a", "c"])
        self.assertEqual(verify.find_playwright(copy, accessibility=True), copy / "c" / "node_modules" / "playwright")

    def test_the_copy_s_own_comes_first_among_those_with_axe(self):
        copy = self.copy(".", "a", axe=[".", "a"])
        self.assertEqual(verify.find_playwright(copy, accessibility=True), copy / "node_modules" / "playwright")

    def test_without_axe_anywhere_the_choice_is_today_s(self):
        copy = self.copy("a", "b")
        self.assertEqual(verify.find_playwright(copy, accessibility=True), copy / "a" / "node_modules" / "playwright")

    def test_the_given_folder_wins(self):
        copy = self.copy("a", "b", axe=["b"])
        given = copy / "a" / "node_modules" / "playwright"
        for accessibility in (True, False):
            self.assertEqual(verify.find_playwright(copy, str(given), accessibility), given)

    def test_no_playwright_is_still_an_error(self):
        copy = self.copy(axe=["a"])
        with self.assertRaises(ItmError):
            verify.find_playwright(copy, accessibility=True)


class ExampleCase(GitCase):
    """A work folder with the example repo, a worktree demo@11 and its
    instance, on a free port. Every other port the tests derive from it goes
    down (the free port can be 65535, the top of Windows' ephemeral range)."""

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "shared-databases"
        self.port = free_port()
        self.env = {"INSTANCES_DEMO_HOME": str(self.home), "INSTANCES_DEMO_PORT": str(self.port - 100)}
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = self.new_repo("demo")
        for rel in EXAMPLE_FILES:
            target = self.repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(EXAMPLE / rel), str(target))
        self.git("-C", self.repo, "add", "-A")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "feat: demo app")
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "main")
        write(self.root / "catalog" / "instances.tsv", "demo\tdev.py\tDEMO_URL\n")
        self.path = self.root / "repos" / ".wt" / "demo-11"
        self.git("-C", self.repo, "worktree", "add", "-q", "-b", "fix/11-x", self.path, "main")
        code, out, err = run_itm("instance", "demo@11", cwd=str(self.root), extra_env=self.env)
        self.assertEqual(code, 0, out + err)
        self.playwright = self.path / "node_modules" / "playwright"
        write(self.playwright / "package.json", "{}\n")
        self.declaration = instances.declared(self.root, "demo")
        self.addCleanup(lambda: instances.run(self.path, self.declaration, 1, "--down"))
        self.captured = []

    def dev(self, verb):
        return instances.run(self.path, self.declaration, 1, verb).returncode

    def status(self):
        return instances.run(self.path, self.declaration, 1, "--status").returncode

    def fake_capture(self, command, log, limit):
        cfg = json.loads(Path(command[2]).read_text(encoding="utf-8"))
        self.captured.append((cfg["url"], self.status()))
        self.playwright_seen = cfg["playwright"]
        self.config_seen = Path(command[2])
        write(Path(cfg["folder"]) / "summary.json", json.dumps({"url": cfg["url"], "runs": [
            {"width": "desktop", "theme": "light", "images": ["desktop-light.png"],
             "console": [{"type": "warning", "text": "opened %s" % self.database()}]}]}))
        return 0

    def database(self):
        return str(self.home / "instance-1.sqlite")

    def verify(self, *extra):
        parser = argparse.ArgumentParser()
        verify.configure(parser)
        args = parser.parse_args(["demo@11", "/"] + list(extra))
        with mock.patch.object(config, "require_root", return_value=self.root), \
                mock.patch.object(measure, "_run", side_effect=self.fake_capture), \
                mock.patch.object(verify.shutil, "which", return_value="node"), \
                contextlib.redirect_stdout(io.StringIO()) as said:
            code = verify.execute(args)
        return code, said.getvalue()



class EnvironmentTest(ExampleCase):
    """The lifecycle of the environment with the example's --up, --down and
    --status, and a capture that is faked (the browser is not run)."""

    def test_down_is_brought_up_captured_and_brought_down(self):
        self.assertEqual(self.status(), 3)
        code, said = self.verify()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.captured, [("http://127.0.0.1:%d/" % self.port, 0)])
        self.assertIn("brought down", said)
        self.assertEqual(self.status(), 3)

    def test_keep_up_leaves_it_up(self):
        self.assertEqual(self.status(), 3)
        code, said = self.verify("--keep-up")
        self.assertEqual(code, 0, said)
        self.assertIn("bringing up", said)
        self.assertIn("left up", said)
        self.assertEqual(self.status(), 0)

    def test_the_example_up_fails_if_it_is_already_up(self):
        said = []

        def call(verb):
            proc = instances.run(self.path, self.declaration, 1, verb)
            said.append("%s -> %d: %s" % (verb, proc.returncode,
                                          (proc.stdout + proc.stderr).decode("utf-8", "replace").strip()))
            return proc.returncode

        def story():
            log = self.home / "instance-1.log"
            server = log.read_text(encoding="utf-8", errors="replace") if log.exists() else "(no log)"
            return "\n".join(said) + "\nthe server's log:\n" + server[-2000:]

        self.assertEqual(call("--up"), 0, story())
        self.assertNotEqual(call("--up"), 0, story())
        self.assertEqual(call("--status"), 0, story())

    def test_a_down_that_fails_exits_with_2(self):
        real = instances.run

        def failing_down(copy, declaration, n, verb, **kwargs):
            if verb == "--down":
                return subprocess.CompletedProcess([verb], 1, b"", b"")
            return real(copy, declaration, n, verb, **kwargs)

        with mock.patch.object(instances, "run", side_effect=failing_down):
            code, said = self.verify()
        self.assertEqual(code, 2, said)
        self.assertIn("left up", said)

    def test_the_steps_file_does_not_stay_and_values_are_hidden(self):
        steps = self.tmp / "steps.json"
        write(steps, json.dumps([{"type": "#pass", "text": "typed-password"}]))
        code, said = self.verify("--steps", str(steps))
        self.assertEqual(code, 0, said)
        self.assertFalse(self.config_seen.exists())
        folder = self.config_seen.parent
        everything = "".join(p.read_text(encoding="utf-8") for p in folder.iterdir() if p.suffix in (".json", ".log"))
        self.assertNotIn("typed-password", everything)
        self.assertNotIn(self.database(), everything)
        self.assertIn("<hidden>", (folder / "summary.json").read_text(encoding="utf-8"))

    def test_accessibility_takes_the_playwright_with_axe(self):
        web = self.path / "web" / "node_modules"
        write(web / "playwright" / "package.json", "{}\n")
        write(web / "@axe-core" / "playwright" / "package.json", "{}\n")
        self.assertEqual(self.verify()[0], 0)
        self.assertEqual(self.playwright_seen, str(self.playwright))
        self.assertEqual(self.verify("--accessibility")[0], 0)
        self.assertEqual(self.playwright_seen, str(web / "playwright"))

    def test_a_short_expected_text_is_refused(self):
        with self.assertRaises(ItmError) as caught:
            self.verify("--expected", "500")
        self.assertIn("too short", str(caught.exception))

    def test_another_port_of_this_machine_is_refused(self):
        parser = argparse.ArgumentParser()
        verify.configure(parser)
        args = parser.parse_args(["demo@11", "http://127.0.0.1:%d/" % (self.port - 1)])
        with mock.patch.object(config, "require_root", return_value=self.root), self.assertRaises(ItmError) as caught:
            verify.execute(args)
        self.assertIn("not the app of this copy", str(caught.exception))

    def test_up_is_used_as_it_is_and_left_up(self):
        self.assertEqual(instances.run(self.path, self.declaration, 1, "--up").returncode, 0)
        code, said = self.verify()
        self.assertEqual(code, 0, said)
        self.assertIn("is up; it is used as it is", said)
        self.assertEqual(self.status(), 0)

    def test_a_port_taken_by_something_else_is_not_touched(self):
        with contextlib.closing(socket.socket()) as other:
            other.bind(("127.0.0.1", self.port))
            other.listen(16)
            with self.assertRaises(ItmError) as caught:
                self.verify()
            self.assertIn("neither up nor down", str(caught.exception))
        self.assertEqual(self.captured, [])

    def test_a_worktree_without_its_instance_is_refused(self):
        code, out, err = run_itm("instance", "demo@11", "--remove", cwd=str(self.root), extra_env=self.env)
        self.assertEqual(code, 0, out + err)
        with self.assertRaises(ItmError) as caught:
            self.verify()
        self.assertIn("has no instance", str(caught.exception))

    def with_console(self):
        """The example declared with a second app, its console, which --env
        says on another port."""
        write(self.root / "catalog" / "instances.tsv", "demo\tdev.py\tDEMO_URL,DEMO_CONSOLE_URL\n")
        real = instances.env
        self.console = "http://127.0.0.1:%d" % (self.port - 50)

        def env(*args, **kwargs):
            return dict(real(*args, **kwargs), DEMO_CONSOLE_URL=self.console)

        patcher = mock.patch.object(instances, "env", side_effect=env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_app_captures_the_console(self):
        self.with_console()
        code, said = self.verify("--app", "DEMO_CONSOLE_URL")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.captured, [(self.console + "/", 0)])

    def test_without_app_the_first_one_is_captured(self):
        self.with_console()
        code, said = self.verify()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.captured, [("http://127.0.0.1:%d/" % self.port, 0)])

    def test_an_app_not_in_the_row_stops_before_anything_is_brought_up(self):
        self.with_console()
        with self.assertRaises(ItmError) as caught:
            self.verify("--app", "OTHER_URL")
        self.assertIn("DEMO_URL, DEMO_CONSOLE_URL", str(caught.exception))
        self.assertEqual((self.status(), self.captured), (3, []))

    def test_a_whole_address_of_the_console_is_captured_as_it(self):
        self.with_console()
        parser = argparse.ArgumentParser()
        verify.configure(parser)
        args = parser.parse_args(["demo@11", self.console + "/settings"])
        with mock.patch.object(config, "require_root", return_value=self.root), \
                mock.patch.object(measure, "_run", side_effect=self.fake_capture), \
                mock.patch.object(verify.shutil, "which", return_value="node"), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(verify.execute(args), 0)
        self.assertEqual(self.captured, [(self.console + "/settings", 0)])
        args = parser.parse_args(["demo@11", "http://127.0.0.1:%d/" % (self.port - 51)])
        with mock.patch.object(config, "require_root", return_value=self.root), self.assertRaises(ItmError) as caught:
            verify.execute(args)
        self.assertIn("not an app of this copy", str(caught.exception))

    def test_a_declaration_without_the_url_variable_is_refused(self):
        write(self.root / "catalog" / "instances.tsv", "demo\tdev.py\t-\n")
        with self.assertRaises(ItmError) as caught:
            self.verify()
        self.assertIn("variable of the URL", str(caught.exception))


class TopPortTest(ExampleCase):
    """free_port() at 65535, the top of the range: the tests that derive
    other ports from it still build valid addresses."""

    TOP = 65535

    def setUp(self):
        with contextlib.closing(socket.socket()) as probe:
            if os.name != "nt":  # as the example's server, so a closing one still counts as free
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", self.TOP))
            except OSError:
                self.skipTest("port %d is taken on this machine" % self.TOP)
        with mock.patch("%s.free_port" % __name__, return_value=self.TOP):
            super().setUp()
        self.assertEqual(self.port, self.TOP)

    with_console = EnvironmentTest.with_console
    test_another_port_of_this_machine_is_refused = EnvironmentTest.test_another_port_of_this_machine_is_refused
    test_app_captures_the_console = EnvironmentTest.test_app_captures_the_console
    test_a_whole_address_of_the_console_is_captured_as_it = \
        EnvironmentTest.test_a_whole_address_of_the_console_is_captured_as_it


class PackagesTest(ExampleCase):
    """node_modules against package-lock.json, before anything is brought up."""

    def project(self, folder, installed, locked, extra_manifest=None):
        manifest = {"dependencies": {"left-pad": "^1.0.0", "@scope/tool": "^2.0.0"}}
        manifest.update(extra_manifest or {})
        write(folder / "package.json", json.dumps(manifest))
        packages = {"": {}}
        packages.update({"node_modules/" + n: {"version": v} for n, v in locked.items()})
        write(folder / "package-lock.json", json.dumps({"lockfileVersion": 3, "packages": packages}))
        for name, version in installed.items():
            write(folder / "node_modules" / name / "package.json", json.dumps({"version": version}))

    def test_a_missing_package_stops_before_anything_is_brought_up(self):
        self.project(self.path, {"left-pad": "1.3.0"}, {"left-pad": "1.3.0", "@scope/tool": "2.1.0"})
        with self.assertRaises(ItmError) as caught:
            self.verify()
        self.assertIn("@scope/tool is not installed", str(caught.exception))
        self.assertIn("npm ci", str(caught.exception))
        self.assertEqual((self.status(), self.captured), (3, []))

    def test_a_different_version_names_both(self):
        self.project(self.path, {"left-pad": "1.2.0", "@scope/tool": "2.1.0"},
                     {"left-pad": "1.3.0", "@scope/tool": "2.1.0"})
        with self.assertRaises(ItmError) as caught:
            self.verify()
        self.assertIn("left-pad: installed 1.2.0, the lock file says 1.3.0", str(caught.exception))
        self.assertEqual((self.status(), self.captured), (3, []))

    def test_a_folder_of_the_copy_is_checked_too(self):
        self.project(self.path, {"left-pad": "1.3.0", "@scope/tool": "2.1.0"},
                     {"left-pad": "1.3.0", "@scope/tool": "2.1.0"})
        self.project(self.path / "web", {}, {"left-pad": "1.3.0", "@scope/tool": "2.1.0"})
        with self.assertRaises(ItmError) as caught:
            self.verify()
        self.assertIn("in web: run `npm ci` there", str(caught.exception))

    def test_all_matching_runs_as_always(self):
        both = {"left-pad": "1.3.0", "@scope/tool": "2.1.0"}
        self.project(self.path, both, both, {"optionalDependencies": {"fsevents": "^2"}})
        code, said = self.verify()
        self.assertEqual(code, 0, said)
        self.assertEqual(len(self.captured), 1)


@unittest.skipUnless(os.environ.get("ITM_TEST_PLAYWRIGHT") and shutil.which("node"),
                     "a real browser needs node and ITM_TEST_PLAYWRIGHT=<folder of an installed playwright package>")
@needs_git
class RealBrowserTest(ExampleCase):
    """The same example, with the real capture."""

    def verify_real(self, *extra):
        return run_itm("verify", "demo@11", "/", "--playwright", os.environ["ITM_TEST_PLAYWRIGHT"], *extra,
                       cwd=str(self.root), extra_env=self.env)

    def test_capture_with_steps_widths_and_themes(self):
        steps = self.tmp / "steps.json"
        write(steps, json.dumps([{"wait": "#notes", "capture": "list"}]))
        code, out, err = self.verify_real("--widths", "desktop,390", "--themes", "light,dark", "--steps", str(steps))
        self.assertEqual(code, 0, out + err)
        folder = Path(out.split("folder ")[1].splitlines()[0].strip())
        images = sorted(p.name for p in folder.glob("*.png"))
        self.assertEqual(images, ["390-dark-list.png", "390-dark.png", "390-light-list.png", "390-light.png",
                                  "desktop-dark-list.png", "desktop-dark.png", "desktop-light-list.png",
                                  "desktop-light.png"])
        self.assertEqual(self.status(), 3)

    def test_a_step_that_cannot_be_done_exits_with_2(self):
        steps = self.tmp / "steps.json"
        write(steps, json.dumps([{"click": "#missing"}]))
        code, out, _ = self.verify_real("--steps", str(steps), "--timeout", "5")
        self.assertEqual(code, 2, out)
        self.assertIn("step 1 could not be done", out)

    def test_a_missing_page_is_unexpected(self):
        code, out, _ = run_itm("verify", "demo@11", "/missing", "--playwright", os.environ["ITM_TEST_PLAYWRIGHT"],
                               cwd=str(self.root), extra_env=self.env)
        self.assertEqual(code, 1, out)
        self.assertIn("HTTP 404", out)

    def test_a_page_that_goes_elsewhere_is_not_captured(self):
        code, out, _ = run_itm("verify", "demo@11", "/away", "--playwright", os.environ["ITM_TEST_PLAYWRIGHT"],
                               cwd=str(self.root), extra_env=self.env)
        self.assertEqual(code, 2, out)
        self.assertIn("example.invalid", out)
        folder = Path(out.split("folder ")[1].splitlines()[0].strip())
        self.assertEqual(list(folder.glob("*.png")), [])
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        self.assertIn("not of this machine: not made", [r["why"] for r in summary["runs"][0]["failedRequests"]])

    def test_accessibility_with_axe_next_to_playwright(self):
        axe = Path(os.environ["ITM_TEST_PLAYWRIGHT"]).parent / "@axe-core" / "playwright"
        if not (axe / "package.json").is_file():
            self.skipTest("@axe-core/playwright is not next to playwright")
        code, out, err = self.verify_real("--accessibility")
        self.assertEqual(code, 0, out + err)
        folder = Path(out.split("folder ")[1].splitlines()[0].strip())
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual([v for v in summary["runs"][0]["violations"] if v["impact"] in verify.SERIOUS], [])
