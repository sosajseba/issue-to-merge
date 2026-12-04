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
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge import config, instances
from issue_to_merge.base import ItmError
from issue_to_merge.commands import measure, verify

from .gitfixtures import GitCase, needs_git
from .helpers import run_itm, write
from .test_instances import EXAMPLE, EXAMPLE_FILES


class AskedTest(unittest.TestCase):
    def test_widths_and_themes(self):
        self.assertEqual(verify.widths("desktop,390"), [list(verify.DESKTOP), ["390", 390, 844, True]])
        for bad in ("", "tablet", "100", "2000"):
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
        self.assertEqual(verify.address("http://localhost:3000/x", None), "http://localhost:3000/x")
        for path, base in (("notes", "http://127.0.0.1:8800"), ("https://example.invalid/", None),
                           ("/notes", "http://example.invalid"), ("/notes", None),
                           ("http://user" + ":" + "pw" + "@127.0.0.1:1/", None), ("file:///etc/passwd", None)):
            with self.assertRaises(ItmError, msg=(path, base)):
                verify.address(path, base)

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
        self.assertEqual(verify.judge({"runs": []})[0], 2)
        self.assertEqual(verify.judge({"error": "no axe"})[0], 2)
        self.assertEqual(verify.judge({"runs": [{"width": "desktop", "theme": "light", "images": []}]})[0], 2)


def free_port():
    with contextlib.closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@needs_git
class EnvironmentTest(GitCase):
    """The lifecycle of the environment with the example's --up, --down and
    --status, and a capture that is faked (the browser is not run)."""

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

    def status(self):
        return instances.run(self.path, self.declaration, 1, "--status").returncode

    def fake_capture(self, command, log, limit):
        cfg = json.loads(Path(command[2]).read_text(encoding="utf-8"))
        self.captured.append((cfg["url"], self.status()))
        write(Path(cfg["folder"]) / "summary.json", json.dumps({"url": cfg["url"], "runs": [
            {"width": "desktop", "theme": "light", "images": ["desktop-light.png"]}]}))
        return 0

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

    def test_down_is_brought_up_captured_and_brought_down(self):
        self.assertEqual(self.status(), 3)
        code, said = self.verify()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.captured, [("http://127.0.0.1:%d/" % self.port, 0)])
        self.assertIn("brought down", said)
        self.assertEqual(self.status(), 3)

    def test_keep_up_leaves_it_up(self):
        code, said = self.verify("--keep-up")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.status(), 0)

    def test_up_is_used_as_it_is_and_left_up(self):
        self.assertEqual(instances.run(self.path, self.declaration, 1, "--up").returncode, 0)
        code, said = self.verify()
        self.assertEqual(code, 0, said)
        self.assertIn("is up; it is used as it is", said)
        self.assertEqual(self.status(), 0)

    def test_a_port_taken_by_something_else_is_not_touched(self):
        with contextlib.closing(socket.socket()) as other:
            other.bind(("127.0.0.1", self.port))
            other.listen(1)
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

    def test_a_declaration_without_the_url_variable_is_refused(self):
        write(self.root / "catalog" / "instances.tsv", "demo\tdev.py\t-\n")
        with self.assertRaises(ItmError) as caught:
            self.verify()
        self.assertIn("variable of the URL", str(caught.exception))


@unittest.skipUnless(os.environ.get("ITM_TEST_PLAYWRIGHT") and shutil.which("node"),
                     "a real browser needs node and ITM_TEST_PLAYWRIGHT=<folder of an installed playwright package>")
@needs_git
class RealBrowserTest(EnvironmentTest):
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

    def test_accessibility_with_axe_next_to_playwright(self):
        axe = Path(os.environ["ITM_TEST_PLAYWRIGHT"]).parent / "@axe-core" / "playwright"
        if not (axe / "package.json").is_file():
            self.skipTest("@axe-core/playwright is not next to playwright")
        code, out, err = self.verify_real("--accessibility")
        self.assertEqual(code, 0, out + err)
        folder = Path(out.split("folder ")[1].splitlines()[0].strip())
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual([v for v in summary["runs"][0]["violations"] if v["impact"] in verify.SERIOUS], [])
