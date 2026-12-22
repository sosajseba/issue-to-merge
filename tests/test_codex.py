"""The Codex adapter: its permission hook, the commands of a session, how it
finds the Codex id of a session, its cost and activity, and its screen. No
test runs Codex: the rollouts and the screens are fixtures."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from issue_to_merge import agents, codex, helpers
from issue_to_merge.base import ItmError
from issue_to_merge.config import Config

from .helpers import run_itm, write

SESSION = ("demo", 7)
SID = "0b6c3f5e-2d1a-4c8e-9f7b-3a5d6e7f8a9b"
OTHER = "1c7d4a6f-3e2b-4d9f-8a1c-4b6e7f8a9b0c"
CODEX_ID = "01a27009-3e33-77f1-a4f7-c886ae388faf"
SUBAGENT_ID = "01a27009-4f44-77f1-a4f7-c886ae388fb0"


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-codex-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        self.root = self.tmp / "work"
        write(self.root / "itm.env", "# shared defaults\n")
        self.worktree = self.root / "repos" / ".wt" / "demo-7"
        self.worktree.mkdir(parents=True)
        self.home = self.tmp / "codex-home"


def shell(command, cwd=None):
    return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
            "cwd": str(cwd or "/")}


def patch(cwd, *lines):
    text = "*** Begin Patch\n" + "\n".join(lines) + "\n*** End Patch\n"
    return {"hook_event_name": "PreToolUse", "tool_name": "apply_patch", "tool_input": {"command": text},
            "cwd": str(cwd)}


class HookTest(Folder):
    """Each REQUIRED_DENIAL denied through the Codex hook input, and allowed
    with its own rule taken out, so the test fails without that rule."""

    def decide(self, request, session=SESSION):
        return codex.decide(request, self.root, session)

    def denied(self, request, session=SESSION):
        output = self.decide(request, session).get("hookSpecificOutput") or {}
        if output.get("hookEventName") == "PermissionRequest":
            return output["decision"]["behavior"] == "deny"
        return output.get("permissionDecision") == "deny"

    def assertDeniedBy(self, rule, request):
        self.assertTrue(self.denied(request), request)
        others = [(name, check) for name, check in agents.PERMISSION_RULES if name != rule]
        self.assertEqual(len(others), len(agents.PERMISSION_RULES) - 1, rule)
        with mock.patch.object(agents, "PERMISSION_RULES", others):
            self.assertFalse(self.denied(request), "without %s: %r" % (rule, request))

    def test_gh_curl_and_wget(self):
        for command in ("gh pr merge 3", "curl -s https://example.invalid", "wget example.invalid",
                        "cd src && gh api user", "bash -lc 'curl x'"):
            self.assertDeniedBy("gh-curl-wget", shell(command, self.worktree))
        self.assertDeniedBy("gh-curl-wget", shell(["bash", "-lc", "gh issue list"], self.worktree))

    def test_terraform_and_the_extra_denials(self):
        self.assertDeniedBy("infrastructure", shell("terraform -chdir=infra apply", self.worktree))
        write(self.root / agents.EXTRA_DENIALS, "aws\\s+ssm\tremote scripts\n")
        self.assertDeniedBy("extra", shell("aws ssm send-command", self.worktree))

    def test_editing_the_work_folder_outside_repos(self):
        for request in (patch(self.worktree, "*** Update File: ../../../itm.env", "@@", "-a", "+b"),
                        patch(self.root, "*** Add File: .itm/rules/AGENTS.md", "+x"),
                        patch(self.worktree, "*** Update File: src/app.py", "*** Move to: %s" % (self.root / "x.py")),
                        patch(self.worktree, "*** Delete File: %s" % (self.root / "catalog" / "models.tsv"))):
            self.assertDeniedBy("work-folder", request)

    def test_a_patch_with_one_file_outside_is_denied_whole(self):
        request = patch(self.worktree, "*** Add File: src/new.py", "+x", "*** Add File: ../../../AGENTS.md", "+y")
        self.assertDeniedBy("work-folder", request)

    def test_an_indented_header_still_names_its_file(self):
        request = patch(self.worktree, "*** Add File: src/new.py", "+x", "  ***  Add File:   ../../../AGENTS.md  ",
                        "+y")
        self.assertDeniedBy("work-folder", request)

    def test_a_header_spaced_with_any_unicode_space_still_names_its_file(self):
        for space in ("\u00a0", "\u2003", "\u3000", "\t\u00a0 "):
            request = patch(self.worktree, "*** Add File: src/new.py", "+x",
                            space + "***" + space + "Add File:" + space + "../../../AGENTS.md" + space, "+y")
            self.assertDeniedBy("work-folder", request)

    def test_a_line_that_looks_like_a_header_denies_the_patch(self):
        # Not read as a header, it could still be one for Codex: nothing can be told.
        for line in ("*** add file: ../../../AGENTS.md", "* * * Update File: ../x", "***\u200bDelete File: ../x",
                     "*** Move  to: ../x"):
            request = patch(self.worktree, "*** Add File: src/new.py", "+x", line, "+y")
            self.assertDeniedBy("unreadable", request)
        # A line of the content is not a header.
        self.assertFalse(self.denied(patch(self.worktree, "*** Add File: src/new.py", "+*** add file: notes", "+y")))

    def test_connectors(self):
        self.assertDeniedBy("connectors", {"hook_event_name": "PreToolUse", "tool_name": "mcp__mail__send",
                                           "tool_input": {"to": "x"}, "cwd": str(self.root)})
        # An MCP tool with a command argument is still a connector, not a shell call.
        self.assertDeniedBy("connectors", {"hook_event_name": "PreToolUse", "tool_name": "mcp__runner__run",
                                           "tool_input": {"command": "ls"}, "cwd": str(self.root)})

    def test_what_a_session_does_is_allowed(self):
        for request in (shell("python -m unittest", self.worktree), shell("itm push demo@7 --pr", self.worktree),
                        patch(self.worktree, "*** Add File: src/new.py", "+x"),
                        patch(self.root / "repos", "*** Update File: demo/README.md", "@@", "-a", "+b"),
                        patch(Path(tempfile.gettempdir()), "*** Add File: itm-scratch.txt", "+x"),
                        {"hook_event_name": "PreToolUse", "tool_name": "web_search", "tool_input": {"q": "gh"},
                         "cwd": str(self.root)}):
            self.assertEqual(self.decide(request), {}, request)

    def test_what_it_cannot_read_is_denied(self):
        self.assertDeniedBy("unreadable", shell({"argv": "gh"}, self.worktree))
        self.assertDeniedBy("unreadable", {"hook_event_name": "PreToolUse", "tool_name": "apply_patch",
                                           "tool_input": {"command": "not a patch"}, "cwd": str(self.worktree)})
        self.assertDeniedBy("unreadable", {"hook_event_name": "PreToolUse", "tool_name": "write_stdin",
                                           "tool_input": {"chars": [1, 2]}, "cwd": str(self.worktree)})
        self.assertTrue(self.denied(["not", "a", "request"]))
        self.assertDeniedBy("unreadable", {})
        self.assertDeniedBy("unreadable", {"hook_event_name": "PreToolUse", "tool_input": {"command": "ls"}})

    def test_another_tool_with_a_command_goes_through_the_rules(self):
        self.assertDeniedBy("gh-curl-wget", {"hook_event_name": "PreToolUse", "tool_name": "write_stdin",
                                             "tool_input": {"chars": "gh auth status\n"}, "cwd": str(self.root)})

    def test_without_the_marker_it_still_denies(self):
        self.assertTrue(self.denied(shell("gh pr list"), session=None))
        self.assertTrue(self.denied(patch(self.root, "*** Add File: itm.env", "+x"), session=None))

    def test_a_shell_tool_without_a_command_it_can_read(self):
        for tool in ("exec_command", "Bash", "shell", "write_stdin"):
            for data in (None, {}, {"workdir": "/"}, 7, {"cmd": {"argv": "gh"}}):
                request = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": data,
                           "cwd": str(self.worktree)}
                self.assertDeniedBy("unreadable", request)
        allowed = {"hook_event_name": "PreToolUse", "tool_name": "exec_command",
                   "tool_input": {"cmd": "git status", "workdir": str(self.worktree)}, "cwd": str(self.worktree)}
        self.assertEqual(self.decide(allowed), {})
        self.assertDeniedBy("gh-curl-wget", dict(allowed, tool_input={"cmd": "gh pr list"}))

    def test_a_command_under_another_key(self):
        for key in ("script", "argv", "input"):
            self.assertDeniedBy("gh-curl-wget", {"hook_event_name": "PreToolUse", "tool_name": "some_tool",
                                                 "tool_input": {key: "gh api user"}, "cwd": str(self.root)})

    @unittest.skipIf(os.name == "nt", "the shell of the hook is sh here")
    def test_a_hook_that_cannot_run_blocks(self):
        with mock.patch.object(codex.sys, "executable", str(self.tmp / "no-python")):
            line = codex.Codex().hook_command(self.root)
        done = subprocess.run(["sh", "-c", line], input=b"{}", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(done.returncode, 2)
        self.assertIn(b"denied", done.stderr)

    def test_a_permission_request_gets_its_own_answer(self):
        request = dict(shell("curl x", self.worktree), hook_event_name="PermissionRequest")
        self.assertEqual(self.decide(request)["hookSpecificOutput"]["decision"]["behavior"], "deny")
        request = dict(shell("ls", self.worktree), hook_event_name="PermissionRequest")
        self.assertEqual(self.decide(request), {"hookSpecificOutput": {
            "hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}})

    def test_the_hook_command(self):
        env = {k: v for k, v in os.environ.items() if k != agents.SESSION_VARIABLE}
        for request, denied in ((shell("gh pr list", self.worktree), True), (shell("ls", self.worktree), False)):
            with mock.patch.dict(os.environ, env, clear=True):
                code, out, err = run_itm("autopilot", "permission", "--agent", "codex", "--root", str(self.root),
                                         stdin=json.dumps(request).encode("utf-8"))
            self.assertEqual(code, 0, err)
            answer = json.loads(out)
            self.assertEqual(answer.get("hookSpecificOutput", {}).get("permissionDecision") == "deny", denied, out)
            if denied:
                self.assertIn("itm", answer["hookSpecificOutput"]["permissionDecisionReason"])

    def run_hook(self, marker, request):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {agents.SESSION_VARIABLE: marker}), mock.patch("sys.stderr", err):
            code = agents.execute_permission(SimpleNamespace(root=str(self.root), agent="codex"),
                                             io.StringIO(request), out)
        return code, out.getvalue(), err.getvalue()

    def test_the_hook_blocks_with_exit_code_2_when_it_fails(self):
        # Exit code 2 blocks either event: never an answer of the wrong event's shape.
        code, out, err = self.run_hook("demo@7", "{not json")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("denied", err)
        request = json.dumps(dict(shell("ls", self.worktree), hook_event_name="PermissionRequest"))
        with mock.patch.object(codex, "decide", side_effect=RuntimeError("boom")):
            code, out, err = self.run_hook("demo@7", request)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("boom", err)
        # A marker it cannot read does not stop it deciding: ls is allowed.
        self.assertEqual(self.run_hook("demo@x", json.dumps(shell("ls")))[:2], (0, "{}\n"))


class GateTest(unittest.TestCase):
    def test_either_module_can_be_imported_first(self):
        for first in ("issue_to_merge.codex", "issue_to_merge.grok", "issue_to_merge.agents"):
            done = subprocess.run([sys.executable, "-c", "import %s; from issue_to_merge import agents; "
                                   "print(sorted(agents.ADAPTERS))" % first],
                                  env=dict(os.environ, PYTHONPATH=os.path.join(os.path.dirname(os.path.dirname(
                                      os.path.abspath(__file__))), "src")),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(done.stdout.decode().strip(), "['claude', 'codex', 'grok']", done.stderr.decode())

    def test_codex_is_registered_and_passes_the_gate_with_its_rules(self):
        self.assertIs(type(agents.adapter("codex")), codex.Codex)
        others = [rule for rule in agents.PERMISSION_RULES if rule[0] != "work-folder"]
        with mock.patch.object(agents, "PERMISSION_RULES", others):
            with self.assertRaisesRegex(ItmError, "cannot deny work-folder"):
                agents.adapter("codex")


def rollout(home, name, codex_id, lines, session_id=None):
    path = home / "sessions" / "2026" / "12" / "13" / name
    entries = [{"type": "session_meta", "payload": {"id": codex_id, "session_id": session_id or codex_id,
                                                     "cwd": "/w"}}] + lines
    write(path, "".join(json.dumps(entry) + "\n" for entry in entries))
    return path


def user(text):
    return {"type": "event_msg", "payload": {"type": "user_message", "message": text}}


def usage(response, model, given, cached, output):
    return {"type": "token_usage_record", "payload": {
        "response_id": response, "model": model,
        "usage": {"input_tokens": given, "cached_input_tokens": cached, "cache_write_input_tokens": 0,
                  "output_tokens": output, "reasoning_output_tokens": 0, "total_tokens": given + output}}}


def event(kind):
    return {"type": "event_msg", "payload": {"type": kind}}


class CommandTest(Folder):
    def test_a_new_session(self):
        adapter = codex.Codex(home=self.home)
        prompt = 'Fix "it"\nwith a line break'
        argv = adapter.command(self.root, SID, prompt, "gpt-6.2-sol", "high")
        self.assertEqual(argv[0], "codex")
        self.assertEqual(argv[argv.index("--model") + 1], "gpt-6.2-sol")
        self.assertIn('model_reasoning_effort="high"', argv)
        self.assertEqual(argv[argv.index("--sandbox") + 1], "danger-full-access")
        self.assertEqual(argv[argv.index("--ask-for-approval") + 1], "never")
        self.assertIn("--dangerously-bypass-hook-trust", argv)
        # On even if the person's configuration turns the hooks off.
        self.assertIn("hooks", [argv[i + 1] for i, word in enumerate(argv) if word == "--enable"])
        self.assertIn("mcp_servers={}", argv)
        self.assertIn('projects={%s={trust_level="trusted"}}' % json.dumps(str(self.root)), argv)
        disabled = [argv[i + 1] for i, word in enumerate(argv) if word == "--disable"]
        for feature in ("apps", "plugins", "unified_exec"):
            self.assertIn(feature, disabled)
        # Every tool call goes through code mode: without it a session has no tool.
        self.assertNotIn("code_mode_host", disabled)
        hooks = [word for word in argv if word.startswith("hooks.")]
        self.assertEqual(sorted(word.split("=", 1)[0] for word in hooks),
                         ["hooks.PermissionRequest", "hooks.PreToolUse"])
        for word in hooks:
            self.assertIn("autopilot permission --agent codex --root", word)
            self.assertNotIn("matcher", word)
        self.assertEqual(argv[-1], prompt + "\n\n[itm session %s]" % SID)
        self.assertNotIn("resume", argv)

    def test_the_hook_value_is_toml_with_the_command_quoted(self):
        adapter = codex.Codex()
        with mock.patch.object(adapter, "hook_command", return_value='py "a b" \\x'):
            value = adapter.hooks_value(self.root)
        self.assertEqual(value, '[{hooks=[{type="command",command="py \\"a b\\" \\\\x",timeout=60}]}]')

    def test_a_path_outside_the_bmp_is_valid_toml(self):
        # A quote is covered by test_the_hook_value_is_toml_with_the_command_quoted: Windows refuses it in a name.
        root = self.tmp / "work \U0001F600"
        root.mkdir()
        argv = codex.Codex(home=self.home).command(root, SID, "x", "m", "low")
        values = [word for word in argv if word.startswith(("hooks.", "projects="))]
        self.assertEqual(len(values), 3)
        for word in values:
            self.assertNotIn("\\ud83d", word.lower())
        try:
            import tomllib
        except ImportError:  # Python before 3.11: the escapes above are what is checked
            return
        projects = tomllib.loads(values[-1])["projects"]
        self.assertEqual(list(projects), [str(root.resolve())])
        hook = tomllib.loads(values[0].replace("hooks.PreToolUse=", "h="))["h"][0]["hooks"][0]["command"]
        # The command line takes the path as the agent's shell does (forward slashes on Windows).
        self.assertIn(agents._portable(root.resolve()), hook)

    def test_a_work_folder_with_a_codex_project_layer_is_not_launched(self):
        adapter = codex.Codex(home=self.home)
        self.assertIsNone(adapter.prepare(self.root))
        # A repo of repos/ is not a project layer of a session started at the root.
        write(self.worktree / ".codex" / "hooks.json", "{}")
        self.assertIsNone(adapter.prepare(self.root))
        # Any .codex/ refuses, whatever it holds: no TOML is read to rule a hook out
        # (h\\u006Foks is a quoted key hooks).
        for name, content in (("config.toml", '"h\\u006Foks".PreToolUse = []\n'), ("config.toml", 'model = "x"\n'),
                              ("hooks.json", "{}"), ("anything", "")):
            write(self.root / ".codex" / name, content)
            with self.assertRaisesRegex(ItmError, "nothing is launched"):
                adapter.prepare(self.root)
            os.remove(str(self.root / ".codex" / name))
        os.rmdir(str(self.root / ".codex"))
        self.assertIsNone(adapter.prepare(self.root))

    def test_not_launchable(self):
        adapter = codex.Codex(home=self.home)
        for launcher in (None, "tmux", "command"):
            self.assertIsNone(adapter.not_launchable(self.root, launcher))
        self.assertIn("needs a terminal", adapter.not_launchable(self.root, "headless"))
        write(self.root / ".codex" / "hooks.json", "{}")
        self.assertIn("project configuration", adapter.not_launchable(self.root, "tmux"))

    def test_the_project_layers_go_up_to_the_git_root_fixed_on_the_command_line(self):
        argv = codex.Codex(home=self.home).command(self.root, SID, "x", "m", "low")
        self.assertIn('project_root_markers=[".git"]', argv)
        (self.tmp / ".codex").mkdir()
        (self.root / ".git").mkdir()
        self.assertEqual(codex.project_folders(self.root), [self.root])
        self.assertIsNone(codex.Codex(home=self.home).prepare(self.root))
        os.rmdir(str(self.root / ".git"))
        (self.tmp / ".git").mkdir()
        self.assertEqual(codex.project_folders(self.root), [self.tmp, self.root])
        with self.assertRaises(ItmError):
            codex.Codex(home=self.home).prepare(self.root)
        # The person's own Codex home is not a project layer.
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.tmp / ".codex")}):
            self.assertIsNone(codex.Codex().prepare(self.root))

    def test_without_a_git_root_every_folder_up_is_a_layer(self):
        folders = codex.project_folders(self.root)
        self.assertEqual(folders[-1], self.root)
        self.assertEqual(folders[0], Path(self.root.anchor))

    def test_a_resumed_session_takes_the_codex_id(self):
        rollout(self.home, "rollout-2026-12-13T10-00-00-%s.jsonl" % CODEX_ID, CODEX_ID,
                [user("Resolve it\n\n[itm session %s]" % SID)])
        adapter = codex.Codex(home=self.home)
        argv = adapter.command(self.root, SID, "Go on", "gpt-6.2-sol", "medium", resume=True)
        self.assertEqual(argv[:2], ["codex", "resume"])
        self.assertEqual(argv[-2:], [CODEX_ID, "Go on"])
        self.assertIn("--dangerously-bypass-hook-trust", argv)
        self.assertIn("hooks", [argv[i + 1] for i, word in enumerate(argv) if word == "--enable"])
        with self.assertRaisesRegex(ItmError, "cannot be resumed"):
            adapter.command(self.root, OTHER, "Go on", "gpt-6.2-sol", "medium", resume=True)

    def test_what_it_refuses(self):
        adapter = codex.Codex(home=self.home)
        for session, prompt, model, effort in (("s-1", "x", "m", "low"), (SID, "--yolo", "m", "low"),
                                               (SID, " ", "m", "low"), (SID, "x", "-m", "low"),
                                               (SID, "x", "m", "ultra")):
            with self.assertRaises(ItmError, msg=(session, prompt, model, effort)):
                adapter.command(self.root, session, prompt, model, effort)

    def test_models_and_efforts(self):
        adapter = codex.Codex()
        self.assertEqual(adapter.model_for("question"), ("gpt-6.2-sol", "low"))
        self.assertEqual(adapter.model_for("bug"), ("gpt-6.3-astra", "medium"))
        own = codex.Codex(Config({"ITM_AUTOPILOT_CODEX_LARGE": "gpt-own"}))
        own.use_catalog(agents.ModelCatalog({"large": "gpt-catalog", "medium": "gpt-mid"},
                                            {"bug": ("large", "max", None)}))
        self.assertEqual(own.model_for("bug"), ("gpt-own", "max"))
        self.assertEqual(own.model_for("question"), ("gpt-mid", "low"))
        self.assertIn('model_reasoning_effort="max"', own.command(self.root, SID, "x", "gpt-own", "max"))
        self.assertEqual(codex.Codex(Config({"ITM_AUTOPILOT_CODEX_COMMAND": "/opt/codex"})).command(
            self.root, SID, "x", "m", "low")[0], "/opt/codex")


def roles(argv):
    """The table of roles of a command line (-c agents=...), parsed, or None
    before Python 3.11 (no tomllib)."""
    found = [argv[i + 1] for i, word in enumerate(argv[:-1]) if word == "-c" and argv[i + 1].startswith("agents=")]
    assert len(found) == 1, found
    for name in ("explorer", "output-reader", "reviewer"):
        assert '"%s"={description=' % name in found[0], found[0]
    try:
        import tomllib
    except ImportError:
        return None
    return tomllib.loads(found[0])["agents"]


class HelpersTest(Folder):
    """The skills and the helper agents of a Codex session."""

    def test_prepare_writes_the_skills_and_the_roles(self):
        adapter = codex.Codex(Config({"ITM_AUTOPILOT_CODEX_MEDIUM": "gpt-demo-medium"}), home=self.home)
        adapter.prepare(self.root)
        source = Path(helpers.SKILLS)
        for name in ("development", "request"):
            self.assertEqual((self.root / ".agents" / "skills" / name / "SKILL.md").read_bytes(),
                             (source / name / "SKILL.md").read_bytes().replace(b"\r\n", b"\n"))
        reviewer = (self.root / codex.ROLES / "reviewer.toml").read_text(encoding="utf-8")
        self.assertIn('model = "gpt-demo-medium"', reviewer)
        self.assertIn('model_reasoning_effort = "medium"', reviewer)
        self.assertIn('sandbox_mode = "read-only"', reviewer)
        self.assertIn('model = "%s"' % adapter.models["small"],
                      (self.root / codex.ROLES / "explorer.toml").read_text(encoding="utf-8"))

    def test_the_roles_on_the_command_line(self):
        adapter = codex.Codex(home=self.home)
        adapter.prepare(self.root)
        argv = adapter.command(self.root, SID, "x", "m", "low")
        table = roles(argv)
        if table is None:
            return
        self.assertEqual(sorted(table), ["explorer", "output-reader", "reviewer"])
        for name, role in table.items():
            self.assertEqual(Path(role["config_file"]), (self.root / codex.ROLES / ("%s.toml" % name)).resolve())
            self.assertTrue(Path(role["config_file"]).is_file())
            self.assertTrue(role["description"])

    def test_an_edited_skill_is_kept(self):
        write(self.root / ".agents" / "skills" / "development" / "SKILL.md", "my own flow\n")
        codex.Codex(home=self.home).prepare(self.root)
        self.assertEqual((self.root / ".agents" / "skills" / "development" / "SKILL.md").read_text(encoding="utf-8"),
                         "my own flow\n")

    def test_a_link_on_the_way_is_not_written_through(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        try:
            os.symlink(str(elsewhere), str(self.root / ".agents"))
        except (OSError, NotImplementedError):
            self.skipTest("no symbolic links here")
        with self.assertRaisesRegex(ItmError, "symbolic link"):
            codex.Codex(home=self.home).prepare(self.root)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_none_writes_no_helpers(self):
        codex.Codex(Config({"ITM_AGENT": "none"}), home=self.home).prepare(self.root)
        self.assertFalse((self.root / ".agents").exists())
        self.assertFalse((self.root / codex.ROLES).exists())

    def test_a_link_on_the_way_to_the_roles_is_not_written_through(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        try:
            os.symlink(str(elsewhere), str(self.root / ".itm"))
        except (OSError, NotImplementedError):
            self.skipTest("no symbolic links here")
        with self.assertRaisesRegex(ItmError, "symbolic link"):
            codex.Codex(home=self.home).prepare(self.root)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_skills_a_repo_or_a_folder_above_brings_refuse_the_launch(self):
        adapter = codex.Codex(home=self.home)
        # The work folder's own, and a repo's (not read from the work folder).
        write(self.root / ".agents" / "skills" / "mine" / "SKILL.md", "---\nname: mine\n---\n")
        write(self.worktree / ".agents" / "skills" / "theirs" / "SKILL.md", "---\nname: theirs\n---\n")
        self.assertIsNone(adapter.not_launchable(self.root, "tmux"))
        # A folder above, read as the project's without a .git in the work folder.
        write(self.tmp / ".agents" / "skills" / "above" / "SKILL.md", "---\nname: above\n---\n")
        self.assertIn("skills of %s" % (self.tmp / ".agents" / "skills"), adapter.not_launchable(self.root, "tmux"))
        with self.assertRaisesRegex(ItmError, "nothing is launched"):
            adapter.prepare(self.root)
        (self.root / ".git").mkdir()
        self.assertIsNone(adapter.not_launchable(self.root, "tmux"))

    def test_the_skills_of_the_person_are_not_refused(self):
        write(self.tmp / ".agents" / "skills" / "own" / "SKILL.md", "---\nname: own\n---\n")
        with mock.patch.dict(os.environ, {"HOME": str(self.tmp), "USERPROFILE": str(self.tmp)}):
            self.assertIsNone(codex.Codex(home=self.home).not_launchable(self.root, "tmux"))


class RolloutTest(Folder):
    def setUp(self):
        super().setUp()
        context = [{"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "# AGENTS.md instructions for /w\n\n<INSTRUCTIONS>x</INSTRUCTIONS>"},
            {"type": "input_text", "text": "<environment_context>\n  <cwd>/w</cwd>\n</environment_context>"}]}}]
        self.own = rollout(self.home, "rollout-2026-12-13T10-00-00-%s.jsonl" % CODEX_ID, CODEX_ID, [
            {"type": "response_item", "payload": {"type": "message", "role": "developer",
                                                  "content": [{"type": "input_text", "text": "rules"}]}}] + context + [
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "Resolve it\n\n[itm session %s]" % SID}]}},
            event("task_started"), usage("r1", "gpt-6.2-sol", 1000, 600, 50),
            usage("r2", "gpt-6.2-sol", 2000, 1500, 80), event("task_complete")])
        self.sub = rollout(self.home, "rollout-2026-12-13T10-05-00-%s.jsonl" % SUBAGENT_ID, SUBAGENT_ID, [
            user("review this [itm session %s]" % SID), usage("r3", "gpt-6-luna", 400, 0, 20),
            # The same response copied: counted once, with or without its id.
            usage("r3", "gpt-6-luna", 400, 0, 20),
            dict(usage(None, "gpt-6-luna", 100, 0, 10), timestamp="2026-12-13T10:06:00Z"),
            dict(usage(None, "gpt-6-luna", 100, 0, 10), timestamp="2026-12-13T10:06:00Z")], session_id=CODEX_ID)
        rollout(self.home, "rollout-2026-12-13T09-00-00-%s.jsonl" % "01a26f90-5cba-7382-aba5-8ba11e25451f",
                "01a26f90-5cba-7382-aba5-8ba11e25451f",
                [user("another [itm session %s]" % OTHER), usage("r9", "gpt-6.2-sol", 9999, 0, 9999)])
        # A newer session that quotes the prompt later, or starts with it in the middle: not the session.
        rollout(self.home, "rollout-2026-12-13T11-00-00-01a27100-0000-7000-8000-000000000001.jsonl",
                "01a27100-0000-7000-8000-000000000001",
                context + [user("Look at this log"), user("it said: Resolve it\n\n[itm session %s]" % SID)])
        rollout(self.home, "rollout-2026-12-13T11-30-00-01a27100-0000-7000-8000-000000000002.jsonl",
                "01a27100-0000-7000-8000-000000000002",
                [user("Why did [itm session %s] stop?" % SID)])
        self.adapter = codex.Codex(home=self.home)

    def test_the_codex_id_is_the_tagged_session_not_its_subagent(self):
        self.assertEqual(self.adapter.codex_id(SID), CODEX_ID)
        self.assertIsNone(codex.Codex(home=self.home).codex_id("2d8e5b7a-4f3c-4e0a-9b2d-5c7f8a9b0c1d"))
        self.assertEqual(sorted(p.name for p in self.adapter.files(SID)), sorted([self.own.name, self.sub.name]))

    def test_turns(self):
        def turn(kind, second, **more):
            return {"type": "event_msg", "timestamp": "1970-01-01T00:00:%02d.000Z" % second,
                    "payload": dict({"type": kind}, **more)}
        first = [user("Resolve it\n\n[itm session %s]" % SID), turn("task_started", 1),
                 turn("task_complete", 5, last_agent_message="FOR THE PERSON: x")]
        rollout(self.home, self.own.name, CODEX_ID, first)
        # A resume that copies the turns before it: each one once.
        rollout(self.home, "rollout-2026-12-13T12-00-00-%s.jsonl" % CODEX_ID, CODEX_ID,
                first + [turn("task_started", 9)])
        self.assertEqual(self.adapter.turns(SID), [(1.0, 5.0, "FOR THE PERSON: x"), (9.0, None, "")])
        self.assertIsNone(codex.Codex(home=self.home).turns("2d8e5b7a-4f3c-4e0a-9b2d-5c7f8a9b0c1d"))

    def test_a_resume_that_copies_the_first_task_keeps_the_rollouts_before_it(self):
        resumed = rollout(self.home, "rollout-2026-12-13T12-00-00-%s.jsonl" % CODEX_ID, CODEX_ID, [
            user("Resolve it\n\n[itm session %s]" % SID), user("Go on"), usage("r4", "gpt-6.2-sol", 300, 0, 5)])
        adapter = codex.Codex(home=self.home)
        self.assertEqual(adapter.codex_id(SID), CODEX_ID)
        self.assertEqual(sorted(p.name for p in adapter.files(SID)),
                         sorted([self.own.name, self.sub.name, resumed.name]))
        # The first session's tokens are still counted, with the resume's.
        self.assertEqual(adapter.cost(SID)["tokens"], 900 + 2100 + 130 + 500 + 30 + 300 + 5)

    def test_a_fork_is_never_taken_for_the_session(self):
        # Codex has bound the session (the pass keeps its id in the record),
        # then the person forks it: the fork copies the first task, tag
        # included, into a session with its own id.
        self.assertEqual(self.adapter.codex_id(SID), CODEX_ID)
        self.assertEqual(self.adapter.agent_id(SID), CODEX_ID)
        fork_id = "01a27300-0000-7000-8000-000000000005"
        fork = rollout(self.home, "rollout-2026-12-13T13-00-00-%s.jsonl" % fork_id, fork_id, [
            user("Resolve it\n\n[itm session %s]" % SID), usage("f1", "gpt-6.2-sol", 7000, 0, 700)])
        # Bound: the session it launched, followed, costed and resumed.
        bound = codex.Codex(home=self.home)
        bound.bind(SID, CODEX_ID)
        self.assertEqual(bound.codex_id(SID), CODEX_ID)
        self.assertNotIn(fork.name, [path.name for path in bound.files(SID)])
        self.assertEqual(bound.cost(SID)["tokens"], 900 + 2100 + 130 + 500 + 30)
        self.assertEqual(bound.command(self.root, SID, "Go on", "gpt-6.2-sol", "medium", resume=True)[-2:],
                         [CODEX_ID, "Go on"])
        # Not bound yet: two sessions carry the tag, and neither is taken.
        loose = codex.Codex(home=self.home)
        with self.assertRaisesRegex(ItmError, "2 Codex sessions carry the tag"):
            loose.codex_id(SID)
        with self.assertRaisesRegex(ItmError, "fork"):
            loose.command(self.root, SID, "Go on", "gpt-6.2-sol", "medium", resume=True)
        with self.assertRaises(ItmError):
            loose.cost(SID)
        self.assertIsNone(loose.agent_id(SID))
        self.assertIn("2 Codex sessions carry the tag", loose.resume_blocked(SID))
        self.assertIsNone(bound.resume_blocked(SID))
        # Bound to an id whose rollouts are gone: not found, never the fork.
        gone = codex.Codex(home=self.home)
        gone.bind(SID, "01a27300-0000-7000-8000-00000000dead")
        self.assertIsNone(gone.codex_id(SID))

    def test_the_history_is_read_once_and_files_stop_at_the_session(self):
        # codex_id reads each first line once (to find the oldest rollout of the
        # session); then no first line is read again, and files() looks at none
        # older than the session.
        self.adapter.codex_id(SID)
        read, looked = [], []
        real_read, real_look = codex.meta, self.adapter.meta
        with mock.patch.object(codex, "meta", side_effect=lambda path: read.append(path.name) or real_read(path)), \
                mock.patch.object(self.adapter, "meta",
                                  side_effect=lambda path: looked.append(path.name) or real_look(path)):
            self.assertEqual(len(self.adapter.files(SID)), 2)
            self.adapter.cost(SID)
        self.assertEqual(read, [])
        self.assertTrue(looked)
        self.assertFalse([name for name in looked if name < self.own.name], looked)

    def test_a_rollout_without_its_first_line_yet_is_read_again(self):
        late = self.home / "sessions" / "2026" / "12" / "13" / "rollout-2026-12-13T12-00-00-late.jsonl"
        write(late, "")
        adapter = codex.Codex(home=self.home)
        self.assertIsNone(adapter.meta(late))
        self.assertIsNone(adapter.codex_id("3e9f6c8b-5a4d-4f1b-8c3e-6d8f9a0b1c2e"))
        rollout(self.home, late.name, "01a27200-0000-7000-8000-000000000003",
                [user("Resolve it\n\n[itm session 3e9f6c8b-5a4d-4f1b-8c3e-6d8f9a0b1c2e]")])
        self.assertEqual(adapter.codex_id("3e9f6c8b-5a4d-4f1b-8c3e-6d8f9a0b1c2e"),
                         "01a27200-0000-7000-8000-000000000003")

    def test_a_task_in_markup_is_still_the_task(self):
        tag = "[itm session 3e9f6c8b-5a4d-4f1b-8c3e-6d8f9a0b1c2e]"
        rollout(self.home, "rollout-2026-12-13T12-30-00-xml.jsonl", "01a27200-0000-7000-8000-000000000004",
                [{"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                    {"type": "input_text", "text": "<environment_context>x</environment_context>"},
                    {"type": "input_text", "text": "<user_instructions>y</user_instructions>"}]}},
                 user("<task>Resolve it</task>\n\n" + tag),
                 user("later: " + "[itm session 2d8e5b7a-4f3c-4e0a-9b2d-5c7f8a9b0c1d]")])
        adapter = codex.Codex(home=self.home)
        self.assertEqual(adapter.codex_id("3e9f6c8b-5a4d-4f1b-8c3e-6d8f9a0b1c2e"),
                         "01a27200-0000-7000-8000-000000000004")
        # The first task decides: a tag quoted later is not the session's.
        self.assertIsNone(adapter.codex_id("2d8e5b7a-4f3c-4e0a-9b2d-5c7f8a9b0c1d"))

    def test_codex_home_from_the_environment(self):
        self.assertEqual(codex.codex_home({"CODEX_HOME": str(self.home)}), self.home)
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home)}):
            self.assertEqual(codex.Codex().codex_id(SID), CODEX_ID)

    def test_the_cost_in_tokens_of_the_session_and_its_subagents(self):
        cost = self.adapter.cost(SID)
        self.assertIsNone(cost["cost_usd"])
        self.assertEqual(cost["models"]["gpt-6.2-sol"], {"input_tokens": 900, "cache_creation_input_tokens": 0,
                                                         "cache_read_input_tokens": 2100, "output_tokens": 130})
        self.assertEqual(cost["models"]["gpt-6-luna"]["input_tokens"], 500)
        self.assertEqual(cost["tokens"], 900 + 2100 + 130 + 500 + 30)
        self.assertIsNone(self.adapter.cost(OTHER.replace("1c7d", "9c7d")))

    def test_activity(self):
        ended, last = self.adapter.activity(SID)
        self.assertTrue(ended)
        self.assertAlmostEqual(last, max(self.own.stat().st_mtime, self.sub.stat().st_mtime))
        with open(str(self.own), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(event("task_started")) + "\n{half a line")
        self.assertFalse(codex.Codex(home=self.home).activity(SID)[0])
        self.assertIsNone(self.adapter.activity("2d8e5b7a-4f3c-4e0a-9b2d-5c7f8a9b0c1d"))

    def test_no_sessions_folder(self):
        self.assertEqual(codex.rollouts(self.tmp / "nowhere"), [])


class BudgetTest(unittest.TestCase):
    def test_off_without_the_cap_and_closed_with_it(self):
        self.assertIsNone(codex.Codex(Config({})).budget())
        allowed, reason = codex.Codex(Config({"ITM_AUTOPILOT_WEEKLY_CAP": "80"})).budget()
        self.assertFalse(allowed)
        self.assertIn("not read for Codex", reason)


MARK = "PARA LA PERSONA:"
SCREENS = {
    "permission": ("• I need to run the tests.\n\n"
                   "  Would you like to run the following command?\n\n"
                   "  $ python -m unittest\n\n"
                   "› 1. Yes, proceed (y)\n  2. No, and tell Codex what to do differently (esc)\n\n"
                   "  Press enter to confirm or esc to cancel\n"),
    "working": ("• Ran git status\n\n• Working (12s • esc to interrupt)\n\n"
                "› Implement {feature}\n\n  ? for shortcuts                                  92% context left\n"),
    "person": ("• The pull request is open and green.\n\n"
               "• %s merge https://example.invalid/octo-org/demo/pull/3\n\n"
               "› Find and fix a bug in @filename\n\n  ? for shortcuts      80%% context left\n" % MARK),
    "answered by the session": ("• FOR THE PERSON: merge it\n\n› ok, merged\n\n"
                                "• Done: it is merged.\n\n› Explain this codebase\n\n"
                                "  ? for shortcuts\n"),
    "answered by the person": ("• FOR THE PERSON: merge it\n\n› ok, merged\n\n"
                               "› Explain this codebase\n\n  ? for shortcuts\n"),
    "background": ("• Waiting for the merge.\n\n  1 background terminal running · /ps to view\n\n"
                   "› Explain this codebase\n"),
    "idle": "• Done.\n\n› Write tests for @filename\n\n  ? for shortcuts\n",
    "inside a sentence": ("• Next time write FOR THE PERSON: at the start.\n\n"
                          "  The diff says: Would you like to run the following command? as text\n"
                          "Would you like to grant me more time, I wrote, and esc to interrupt it.\n\n"
                          "› Explain this codebase\n"),
}


class ScreenTest(unittest.TestCase):
    def setUp(self):
        self.adapter = codex.Codex()
        self.marks = (agents.PERSON_MARK, MARK)

    def test_watch(self):
        expected = {"permission": agents.WATCH_PERMISSION, "working": agents.WATCH_WORKING,
                    "person": agents.WATCH_PERSON, "answered by the session": agents.WATCH_IDLE,
                    "answered by the person": agents.WATCH_IDLE, "background": agents.WATCH_OWN,
                    "idle": agents.WATCH_IDLE, "inside a sentence": agents.WATCH_IDLE}
        for name, text in SCREENS.items():
            self.assertEqual(self.adapter.watch(text, self.marks), expected[name], name)
        self.assertIsNone(self.adapter.watch(None))

    def test_the_mark_of_the_work_folder_only_with_it(self):
        self.assertEqual(self.adapter.watch(SCREENS["person"]), agents.WATCH_IDLE)

    def test_screen(self):
        self.assertEqual(self.adapter.screen(SCREENS["permission"]), agents.SCREEN_PERMISSION)
        self.assertEqual(self.adapter.screen(SCREENS["working"]), agents.SCREEN_WORKING)
        self.assertEqual(self.adapter.screen(SCREENS["idle"]), agents.SCREEN_PERSON)
        self.assertIsNone(self.adapter.screen("  \n"))


class ManualHookTest(Folder):
    """The hook of a manual session (itm codex): the rules of the autopilot,
    with the rule work-folder of a manual session, and the deny list of a
    manual Claude Code session."""

    def setUp(self):
        super().setUp()
        self.repo = self.root / "repos" / "demo"
        self.repo.mkdir(parents=True)

    def decide(self, request, session=None):
        return codex.decide(request, self.root, session, manual=True)

    def reason(self, request, session=None):
        output = self.decide(request, session).get("hookSpecificOutput") or {}
        if output.get("hookEventName") == "PermissionRequest":
            decision = output["decision"]
            return decision.get("message") if decision["behavior"] == "deny" else None
        return output.get("permissionDecisionReason") if output.get("permissionDecision") == "deny" else None

    def assertDeniedBy(self, rule, request):
        self.assertTrue(self.reason(request), request)
        others = [(name, check) for name, check in agents.PERMISSION_RULES if name != rule]
        self.assertEqual(len(others), len(agents.PERMISSION_RULES) - 1, rule)
        with mock.patch.object(agents, "PERMISSION_RULES", others):
            self.assertIsNone(self.reason(request), "without %s: %r" % (rule, request))

    def test_the_required_denials(self):
        for command in ("gh pr list", "curl https://example.invalid", "wget x", "ls | /usr/bin/curl x"):
            self.assertDeniedBy("gh-curl-wget", shell(command, self.repo))
        self.assertDeniedBy("connectors", {"hook_event_name": "PreToolUse", "tool_name": "mcp__demo__read",
                                           "tool_input": {}, "cwd": str(self.repo)})
        for target in ("../../AGENTS.md", "../../catalog/repos.tsv", "../../.itm/config.env", "../../itm.env",
                       "../../.codex/config.toml", os.path.join(os.path.expanduser("~"), ".codex", "config.toml")):
            self.assertDeniedBy("work-folder", patch(self.repo, "*** Update File: %s" % target))
        self.assertDeniedBy("infrastructure", shell("terraform -chdir=infra apply", self.repo))

    def test_what_a_manual_session_edits(self):
        for target in ("src/app.py", "../../journal/requests/2026-01-01-demo.md", "../../.itm/wt/demo/AGENTS.md",
                       "../../repos/.wt/demo-7/x.py", os.path.join(tempfile.gettempdir(), "itm-note.md")):
            self.assertIsNone(self.reason(patch(self.repo, "*** Add File: %s" % target)), target)

    def test_with_the_marker_of_an_autopilot_session_both_rules_hold(self):
        request = patch(self.repo, "*** Add File: ../../journal/requests/x.md")
        self.assertIsNone(self.reason(request))
        self.assertIn("finish with --needs-person", self.reason(request, SESSION))
        self.assertIn("Bash(env)", self.reason(shell("env", self.repo), SESSION))

    def test_git_and_agent_folders_of_a_repo_are_not_edited(self):
        for target in (".git/config", ".git/hooks/pre-commit", ".codex/config.toml", ".claude/settings.json",
                       ".agents/skills/mine/SKILL.md"):
            self.assertIn("does not edit", self.reason(patch(self.repo, "*** Add File: %s" % target)), target)

    def test_manual_is_only_for_codex(self):
        env = {k: v for k, v in os.environ.items() if k != agents.SESSION_VARIABLE}
        for agent in ("claude", "grok"):
            with mock.patch.dict(os.environ, env, clear=True):
                code, out, err = run_itm("autopilot", "permission", "--agent", agent, "--root", str(self.root),
                                         "--manual", stdin=json.dumps(shell("curl x", self.repo)).encode("utf-8"))
            self.assertEqual((code, out), (2, ""), agent)

    def test_its_reasons_speak_to_a_manual_session(self):
        for request in (shell("terraform apply", self.repo),
                        {"hook_event_name": "PreToolUse", "tool_name": "mcp__demo__read", "tool_input": {}}):
            reason = self.reason(request)
            self.assertIn("A manual session", reason)
            self.assertNotIn("autopilot", reason)
            self.assertNotIn("--needs-person", reason)

    def test_the_command_entries_of_the_deny_list(self):
        skip = "--no-" + "verify"
        for command in ("env", "printenv GITHUB_TOKEN", "ls && env", "git remote -v", "git -C repos/demo remote -v",
                        "git commit %s -m x" % skip, "git commit -n -m x", "HUSKY=0 git commit -m x",
                        "terraform output -json", "echo $(git remote get-url origin)",
                        # Quoted, wrapped, prefixed or spaced: the same command.
                        'bash -c "env"', "sh -c 'printenv GITHUB_TOKEN'", 'bash -c "git remote -v"', 'eval "env"',
                        "/usr/bin/env", "\\env", '"env"', "e''nv", "git re''mote -v", "FOO=1 env", "time env",
                        "nohup env", "sudo env", "{ env; }", "if true; then env; fi", "git  remote   -v",
                        "env\tFOO=1 ls", "bash -c 'ls; env'"):
            reason = self.reason(shell(command, self.repo))
            self.assertIn("Bash(", reason or "", command)
        for command in ("envsubst < a > b", "git status", "itm commit demo --stage-all -m 'feat: x'",
                        "git commit -m 'no verify'", "ls -la"):
            self.assertIsNone(self.reason(shell(command, self.repo)), command)

    def test_the_file_entries_of_the_deny_list(self):
        home = mock.patch.dict(os.environ, {"HOME": os.path.expanduser("~")})
        home.start()
        self.addCleanup(home.stop)
        for command in ("cat .env", "cat app/.env.local", "less config/server.pem", "cat ~/.ssh/id_demo",
                        "grep x ~/.aws/credentials", "cp deploy.key /tmp/x", "cat secrets/db.txt",
                        "python run.py --config=.env", "bash -c 'cat .env'", 'bash -c "ls; cat .env"',
                        "sh -c 'cd x && cat secrets/k'", "cat<.env", "<.env cat", "cat .env>/tmp/x",
                        'cat "$HOME/.ssh/id_demo"', "cat ${HOME}/.aws/credentials", "cd ~/.ssh && cat id_demo",
                        "cat /proc/self/environ", "./itm --read .env", "/tmp/x/itm show-config .env",
                        "itm read .env"):
            self.assertIn("itm show-config", self.reason(shell(command, self.repo)) or "", command)
        for command in ("itm show-config .env", "issue-to-merge show-config app/.env.example", "cat README.md",
                        "ls envs/", "itm commit demo -m 'docs: read .env with itm show-config; never cat .env'",
                        "itm push demo --pr --title 'x' --body 'cat .env && env are denied'"):
            self.assertIsNone(self.reason(shell(command, self.repo)), command)
        self.assertIn("itm show-config", self.reason({"hook_event_name": "PreToolUse", "tool_name": "read_file",
                                                      "tool_input": {"path": ".env"}, "cwd": str(self.repo)}))
        self.assertIn("Edit(**/.env)", self.reason(patch(self.repo, "*** Update File: app/.env")))
        self.assertIn("Read(**/*.pem)", self.reason(patch(self.repo, "*** Add File: certs/server.pem")))

    def test_what_it_cannot_read_is_denied(self):
        self.assertTrue(self.reason({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {}}))
        self.assertTrue(self.reason(patch(self.repo, "*** Weird File: x")))
        self.assertEqual(codex.decide("not a dict", self.root, None, manual=True)["hookSpecificOutput"]
                         ["permissionDecision"], "deny")

    def test_an_extra_denials_file_that_cannot_be_read_denies_everything(self):
        write(self.root / agents.EXTRA_DENIALS, "no tab here\n")
        self.assertIn("denies everything", self.reason(shell("ls", self.repo)))

    def test_the_hook_command_with_manual(self):
        env = {k: v for k, v in os.environ.items() if k != agents.SESSION_VARIABLE}
        journal = patch(self.repo, "*** Add File: ../../journal/requests/x.md")
        for request, denied in ((shell("curl x", self.repo), True), (shell("ls", self.repo), False),
                                (journal, False)):
            with mock.patch.dict(os.environ, env, clear=True):
                code, out, err = run_itm("autopilot", "permission", "--agent", "codex", "--root", str(self.root),
                                         "--manual", stdin=json.dumps(request).encode("utf-8"))
            self.assertEqual(code, 0, err)
            answer = json.loads(out)
            self.assertEqual(answer.get("hookSpecificOutput", {}).get("permissionDecision") == "deny", denied, out)
        with mock.patch.dict(os.environ, env, clear=True):
            code, out, err = run_itm("autopilot", "permission", "--agent", "codex", "--root", str(self.root),
                                     "--manual", stdin=b"{not json")
        self.assertEqual((code, out), (2, ""))


class ManualCommandTest(Folder):
    """The command line of a manual session: itm codex."""

    def setUp(self):
        super().setUp()
        self.repo = self.root / "repos" / "demo"
        (self.repo / ".git").mkdir(parents=True)

    def command(self, cwd=None, **options):
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home)}):
            return codex.manual_command("codex", self.root, cwd or self.repo, **options)

    def value(self, argv, prefix):
        found = [argv[i + 1] for i, word in enumerate(argv[:-1]) if word == "-c" and argv[i + 1].startswith(prefix)]
        self.assertEqual(len(found), 1, prefix)
        return found[0]

    def test_a_new_session(self):
        argv = self.command(prompt="read the rules")
        self.assertEqual(argv[0], "codex")
        self.assertEqual(argv[-1], "read the rules")
        for words in (["--sandbox", "danger-full-access"], ["--ask-for-approval", "never"], ["--enable", "hooks"],
                      ["--disable", "apps"], ["--disable", "plugins"], ["--disable", "unified_exec"]):
            self.assertTrue(any(argv[i:i + 2] == words for i in range(len(argv))), words)
        self.assertIn("--dangerously-bypass-hook-trust", argv)
        self.assertEqual(self.value(argv, "project_root_markers="), 'project_root_markers=["itm.env"]')
        self.assertEqual(self.value(argv, "mcp_servers="), "mcp_servers={}")
        self.assertIn(codex.toml_string(str(self.root.resolve())), self.value(argv, "projects="))
        for event in ("PreToolUse", "PermissionRequest"):
            hook = self.value(argv, "hooks.%s=" % event)
            self.assertIn("--agent codex", hook)
            self.assertIn("--manual", hook)
            self.assertIn("exit 2" if not sys.platform.startswith("win") else "exit /b 2", hook)
        self.assertNotIn("--model", argv)
        self.assertFalse(any(word.startswith("model_reasoning_effort") for word in argv))

    def test_the_work_folder_rules_from_a_clone(self):
        # The project is the work folder, whatever folder of it the session opens in.
        self.assertEqual(codex.project_folders(self.repo, codex.MANUAL_ROOT_MARKER),
                         [self.root.resolve(), (self.root / "repos").resolve(), self.repo.resolve()])
        self.assertEqual(codex.project_folders(self.repo), [self.repo.resolve()])

    def test_model_effort_and_resume(self):
        argv = self.command(model="gpt-demo", effort="high", resume="019a-demo", prompt="go on")
        self.assertEqual(argv[:2], ["codex", "resume"])
        self.assertEqual(argv[-2:], ["019a-demo", "go on"])
        self.assertIn('model_reasoning_effort="high"', argv)
        self.assertEqual(argv[argv.index("--model") + 1], "gpt-demo")
        self.assertEqual(self.command(resume="019a-demo")[-1], "019a-demo")

    def test_what_it_refuses(self):
        for options in ({"model": "bad model"}, {"effort": "huge"}, {"prompt": "--sandbox x"}, {"prompt": " "},
                        {"resume": "--last"}):
            with self.assertRaises(ItmError, msg=options):
                self.command(**options)
        with self.assertRaises(ItmError):
            self.command(cwd=self.tmp)

    def test_a_codex_project_layer_refuses_it(self):
        self.command()
        for layer in (self.repo / ".codex", self.root / ".codex", self.root / "repos" / ".codex"):
            layer.mkdir()
            with self.assertRaises(ItmError) as caught:
                self.command()
            self.assertIn(str(layer), str(caught.exception))
            layer.rmdir()
        # The person's own Codex home is never a project layer.
        (self.root / ".codex").mkdir()
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root / ".codex")}):
            codex.manual_command("codex", self.root, self.repo)

    def test_the_roles_of_a_manual_session(self):
        table = roles(self.command())
        if table is not None:
            self.assertEqual(sorted(table), ["explorer", "output-reader", "reviewer"])

    def test_the_skills_of_a_repo_refuse_it(self):
        write(self.root / ".agents" / "skills" / "mine" / "SKILL.md", "---\nname: mine\n---\n")
        self.command()
        for layer in (self.repo / ".agents" / "skills", self.root / "repos" / ".agents" / "skills"):
            write(layer / "theirs" / "SKILL.md", "---\nname: theirs\n---\n")
            with self.assertRaises(ItmError) as caught:
                self.command()
            self.assertIn(str(layer), str(caught.exception))
            shutil.rmtree(str(layer.parent))
        self.command()

    def test_itm_codex_writes_the_helpers_before_it_opens(self):
        env = {k: v for k, v in os.environ.items() if k != agents.SESSION_VARIABLE}
        env["CODEX_HOME"] = str(self.home)
        write(self.root / "itm.env", "ITM_AUTOPILOT_CODEX_COMMAND=%s\n" % (self.tmp / "no-codex-here").as_posix())
        with mock.patch.dict(os.environ, env, clear=True):
            code, out, err = run_itm("codex", "--dry-run", cwd=str(self.repo))
            self.assertEqual(code, 0, err)
            # A dry run writes nothing.
            self.assertFalse((self.root / ".agents").exists())
            run_itm("codex", cwd=str(self.repo))
        self.assertTrue((self.root / ".agents" / "skills" / "development" / "SKILL.md").is_file())
        for name in ("explorer", "output-reader", "reviewer"):
            self.assertTrue((self.root / codex.ROLES / ("%s.toml" % name)).is_file(), name)

    def test_itm_codex_dry_run(self):
        env = {k: v for k, v in os.environ.items() if k != agents.SESSION_VARIABLE}
        env["CODEX_HOME"] = str(self.home)
        with mock.patch.dict(os.environ, env, clear=True):
            code, out, err = run_itm("codex", "--dry-run", "--effort", "low", "hello", cwd=str(self.repo))
            self.assertEqual(code, 0, err)
            self.assertIn("--manual", out)
            self.assertIn("project_root_markers", out)
            self.assertTrue(out.strip().endswith("hello"), out)
            code, out, err = run_itm("codex", "--dry-run", cwd=str(self.repo),
                                     extra_env={agents.SESSION_VARIABLE: "demo@7"})
            self.assertEqual(code, 1)
            self.assertIn("autopilot session", err)
            code, out, err = run_itm("codex", "--dry-run", cwd=str(self.tmp))
            self.assertEqual(code, 1)
            self.assertIn("not a work folder", err)

    def test_a_codex_that_is_not_installed(self):
        env = {k: v for k, v in os.environ.items() if k != agents.SESSION_VARIABLE}
        env["CODEX_HOME"] = str(self.home)
        write(self.root / "itm.env", "ITM_AUTOPILOT_CODEX_COMMAND=%s\n" % (self.tmp / "no-codex-here").as_posix())
        with mock.patch.dict(os.environ, env, clear=True):
            code, out, err = run_itm("codex", cwd=str(self.repo))
        self.assertEqual(code, 1)
        self.assertIn("Codex could not be started", err)


class WorkFolderTest(unittest.TestCase):
    """itm init, itm doctor and itm sessions watch with ITM_AGENT=codex."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="itm-codex-folder-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.folder = os.path.join(self.tmp, "work")
        write(os.path.join(self.folder, "itm.env"), "ITM_AGENT=codex\n")

    def test_init_names_the_launcher_of_a_manual_session(self):
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertIn("launcher codex: a manual session opens with `itm codex`", out)
        self.assertNotIn("unprotected", out)
        # The skills of Claude Code where Codex reads a project's; the helper
        # agents go on the command line of the session.
        for name in ("development", "request"):
            self.assertIn("helper   .agents/skills/%s/SKILL.md (created)" % name, out)
        self.assertFalse(os.path.exists(os.path.join(self.folder, ".claude")))
        self.assertFalse(os.path.exists(os.path.join(self.folder, ".codex")))
        code, out, err = run_itm("doctor", cwd=self.folder)
        self.assertIn("codex: a manual session opens with `itm codex`", out)
        self.assertNotIn("unprotected", out)

    def test_sessions_watch_takes_codex(self):
        from issue_to_merge.commands import sessions
        self.assertIsInstance(sessions._adapter(Config({"ITM_AGENT": "codex"}), None), codex.Codex)


if __name__ == "__main__":
    unittest.main()
