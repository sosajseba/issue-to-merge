"""The Grok Build adapter: its gate (Grok's own rules on the command line and
the hook, failClosed), its permission hook, the commands of a session, the
check of what its home loads, its cost, activity and budget, and its screen.
No test runs Grok: what it answers (grok inspect, grok usage), its
transcripts and its screens are fixtures."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from issue_to_merge import agents, grok
from issue_to_merge.base import ItmError
from issue_to_merge.config import Config

from .helpers import run_itm, write

SESSION = ("demo", 7)
SID = "0b6c3f5e-2d1a-4c8e-9f7b-3a5d6e7f8a9b"


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-grok-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        self.root = self.tmp / "work"
        write(self.root / "itm.env", "# shared defaults\n")
        self.worktree = self.root / "repos" / ".wt" / "demo-7"
        self.worktree.mkdir(parents=True)
        self.home = self.root / grok.HOME


def call(tool, data, cwd, **extra):
    """A PreToolUse input as Grok sends it: snake_case and camelCase."""
    request = {"hook_event_name": "pre_tool_use", "hookEventName": "pre_tool_use", "tool_name": tool,
               "toolName": tool, "tool_input": data, "toolInput": data, "cwd": str(cwd)}
    request.update(extra)
    return request


def shell(command, cwd, tool="run_terminal_command"):
    return call(tool, {"command": command, "description": "a step"}, cwd)


class HookTest(Folder):
    """Each rule denied through the Grok hook input, and allowed with that
    rule taken out, so the test fails without the rule."""

    def denied(self, request, session=SESSION):
        output = grok.decide(request, self.root, session).get("hookSpecificOutput") or {}
        return output.get("permissionDecision") == "deny"

    def assertDeniedBy(self, name, request):
        self.assertTrue(self.denied(request), request)
        others = [rule for rule in agents.PERMISSION_RULES if rule[0] != name]
        with mock.patch.object(agents, "PERMISSION_RULES", others):
            self.assertFalse(self.denied(request), "%s is not what denies %r" % (name, request))

    def test_gh_curl_and_wget_in_every_shell_tool(self):
        for tool in grok.SHELL_TOOLS:
            for command in ("gh pr list", "/usr/bin/curl -s x", "bash -c 'wget x'"):
                self.assertDeniedBy("gh-curl-wget", shell(command, self.worktree, tool))

    def test_terraform_and_the_extra_denials(self):
        self.assertDeniedBy("infrastructure", shell("terraform -chdir=infra apply", self.worktree))
        write(self.root / agents.EXTRA_DENIALS, "aws ssm send-command\tit runs a script on a remote machine\n")
        self.assertDeniedBy("extra", shell("aws ssm send-command --x", self.worktree))

    def test_editing_the_work_folder_outside_repos(self):
        for tool in ("write", "search_replace", "hashline_edit", "Write", "Edit", "Delete"):
            self.assertDeniedBy("work-folder", call(tool, {"file_path": str(self.root / "AGENTS.md")}, self.root))
        # The tools of the daemon route name the file in path or target_file.
        self.assertDeniedBy("work-folder", call("StrReplace", {"path": "../../../AGENTS.md"}, self.worktree))
        self.assertDeniedBy("work-folder", call("EditNotebook", {"target_notebook": str(self.root / "a.ipynb")},
                                                self.root))
        # The path Grok resolved counts too, even if the one written is inside.
        request = call("write", {"file_path": str(self.worktree / "link.txt")}, self.worktree,
                       resolvedPath=str(self.root / "itm.env"))
        self.assertDeniedBy("work-folder", request)

    def test_connectors(self):
        for tool in ("linear__save_issue", "mcp__linear__get_issue", "use_tool", "CallMcpTool", "search_tool"):
            self.assertDeniedBy("connectors", call(tool, {}, self.worktree))

    def test_what_a_session_does_is_allowed(self):
        for request in (shell("git -C repos/demo status", self.root),
                        call("write", {"file_path": str(self.worktree / "a.py"), "content": "x"}, self.worktree),
                        call("search_replace", {"file_path": "a.py", "old_string": "x", "new_string": "y"},
                             self.worktree, resolvedPath=str(self.worktree / "a.py")),
                        call("read_file", {"target_file": str(self.root / "AGENTS.md")}, self.root),
                        call("list_dir", {"target_directory": str(self.root)}, self.root),
                        call("todo_write", {"todos": []}, self.root)):
            self.assertEqual(grok.decide(request, self.root, SESSION), {}, request)

    def test_what_it_cannot_read_is_denied(self):
        for request in (call("", {}, self.root), {"cwd": str(self.root)},
                        call("run_terminal_command", {"command": ["gh", 1]}, self.root),
                        call("Shell", {}, self.root),
                        call("write", {"content": "x"}, self.root),
                        call("write", {"file_path": None}, self.root),
                        call("write", {"file_path": str(self.worktree / "a")}, self.root, resolvedPath=7),
                        shell("ls", self.root) and dict(shell("ls", self.root), toolInputTruncated=True),
                        call("Execute", {"code": "host.shell('gh pr list')"}, self.root),
                        call("workflow", {"name": "x"}, self.root)):
            self.assertDeniedBy("unreadable", request)
        self.assertTrue(self.denied("not a request"))

    def test_another_tool_that_names_a_path_is_an_edit(self):
        for request in (call("move_file", {"source": str(self.worktree / "a"), "destination": str(self.root / "b")},
                             self.root),
                        call("apply_patch", {"paths": [str(self.worktree / "a"), str(self.root / "itm.env")]},
                             self.root),
                        call("Delete", {"paths": [str(self.root / "itm.env")]}, self.worktree,
                             resolvedPath=str(self.worktree / "a"))):
            self.assertDeniedBy("work-folder", request)
        self.assertDeniedBy("unreadable", call("move_file", {"source": None}, self.root))
        inside = call("move_file", {"source": str(self.worktree / "a"), "destination": str(self.worktree / "b")},
                      self.root)
        self.assertEqual(grok.decide(inside, self.root, SESSION), {})
        # A tool that only reads goes anywhere.
        for tool in ("Grep", "Glob", "read_file"):
            request = call(tool, {"path": str(self.root), "target_file": str(self.root / "itm.env")}, self.root)
            self.assertEqual(grok.decide(request, self.root, SESSION), {}, tool)

    def test_keys_written_to_a_terminal_are_a_command(self):
        self.assertDeniedBy("gh-curl-wget", call("write_terminal", {"chars": "gh pr list\n"}, self.root))

    def test_camel_case_alone_is_read_too(self):
        request = {"toolName": "Shell", "toolInput": {"command": "gh api user"}, "cwd": str(self.root)}
        self.assertDeniedBy("gh-curl-wget", request)

    def test_another_tool_with_a_command_goes_through_the_rules(self):
        self.assertDeniedBy("gh-curl-wget", call("some_tool", {"cmd": "gh api user"}, self.root))

    def test_without_the_marker_it_still_denies(self):
        self.assertTrue(self.denied(shell("gh pr list", self.worktree), session=None))

    def test_the_hook_command(self):
        env = {k: v for k, v in os.environ.items() if k != agents.SESSION_VARIABLE}
        for request, denied in ((shell("gh pr list", self.worktree), True), (shell("ls", self.worktree), False)):
            with mock.patch.dict(os.environ, env, clear=True):
                code, out, err = run_itm("autopilot", "permission", "--agent", "grok", "--root", str(self.root),
                                         stdin=json.dumps(request).encode("utf-8"))
            self.assertEqual(code, 0, err)
            answer = json.loads(out)
            self.assertEqual(answer.get("hookSpecificOutput", {}).get("permissionDecision") == "deny", denied, out)

    def run_hook(self, request):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {agents.SESSION_VARIABLE: "demo@7"}), mock.patch("sys.stderr", err):
            code = agents.execute_permission(SimpleNamespace(root=str(self.root), agent="grok"),
                                             io.StringIO(request), out)
        return code, out.getvalue(), err.getvalue()

    def test_the_hook_blocks_with_exit_code_2_when_it_fails(self):
        code, out, err = self.run_hook("{not json")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("denied", err)
        with mock.patch.object(grok, "decide", side_effect=RuntimeError("boom")):
            code, out, err = self.run_hook(json.dumps(shell("ls", self.worktree)))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("boom", err)


class GateTest(Folder):
    def test_grok_is_registered_and_passes_the_gate(self):
        self.assertIs(type(agents.adapter("grok")), grok.Grok)
        self.assertEqual(set(grok.Grok().denials), {name for name, _ in agents.PERMISSION_RULES})

    def argv(self):
        return grok.Grok().options(self.root, "grok-4.7", "medium")

    def handler(self):
        return grok.Grok().hook_handler(self.root)

    def test_without_the_hook_only_gh_curl_and_wget(self):
        # Grok's own rules deny gh, curl and wget by themselves. The plain
        # terraform and the mcp__ tools too, but terraform -chdir=... and the
        # MCP dispatchers only the hook reads; in a terminal, dontAsk asks
        # before an edit outside repos/: the rest needs the fail-closed hook.
        self.assertEqual(grok.enforced(self.argv(), None, self.root), ("gh-curl-wget",))

    def test_each_denial_comes_from_its_rule(self):
        argv = self.argv()

        def without(*words):
            out, skip = [], 0
            for index, word in enumerate(argv):
                if skip:
                    skip -= 1
                    continue
                if word in ("--allow", "--deny", "--permission-mode") and argv[index + 1] in words:
                    skip = 1
                    continue
                out.append(word)
            return out

        cases = {"gh-curl-wget": without("Bash(curl:*)"), "infrastructure": without("Bash(terraform apply:*)"),
                 "connectors": without("mcp__*")}
        for name, changed in cases.items():
            self.assertIn(name, grok.enforced(argv, self.handler(), self.root))
            self.assertNotIn(name, grok.enforced(changed, self.handler(), self.root), name)
        for loose in ("Edit", "Edit(**)", "Write(/opt/work/**)", "write", "search_replace(%s/**)" % self.root,
                      "Edit(%s/repos*/**)" % self.root, "Edit(%s/repos{,-old}/**)" % self.root, "Edit(%s/repos/../x/**)" % self.root, "*",
                      "mcp__linear", "MCPTool(linear__*)", "Edit(repos/**)"):
            self.assertNotIn("work-folder", grok.enforced(argv + ["--allow", loose], self.handler(), self.root),
                             loose)
        for handler in (dict(self.handler(), failClosed=False), dict(self.handler(), command=""), None):
            found = grok.enforced(argv, handler, self.root)
            for name in ("work-folder", "extra", "unreadable"):
                self.assertNotIn(name, found, handler)
        self.assertNotIn("work-folder", grok.enforced(without("dontAsk"), self.handler(), self.root))

    def test_a_work_folder_inside_the_temporary_folder(self):
        # Allowing the temporary folder would allow the whole work folder:
        # only repos/ is allowed, and allowing it by hand opens the gate.
        temporary = agents._portable(Path(tempfile.gettempdir()).resolve())
        with mock.patch.object(tempfile, "gettempdir", return_value=str(self.tmp)):
            argv = self.argv()
            self.assertNotIn("Edit(%s/**)" % agents._portable(self.tmp), argv)
            self.assertIn("Edit(%s/**)" % agents._portable(self.root.resolve() / "repos"), argv)
            self.assertIn("work-folder", grok.enforced(argv, self.handler(), self.root))
            loose = argv + ["--allow", "Edit(%s/**)" % agents._portable(self.tmp)]
            self.assertNotIn("work-folder", grok.enforced(loose, self.handler(), self.root))
        self.assertIn("Edit(%s/**)" % temporary, grok.Grok().options("/opt/work", "grok-4.7", "low"))

    def test_an_adapter_without_its_rules_is_not_launched(self):
        with mock.patch.object(grok.Grok, "options", lambda self, root, model, effort: ["--permission-mode", "auto"]):
            with self.assertRaisesRegex(ItmError, "cannot deny gh-curl-wget, work-folder, connectors"):
                agents.adapter("grok")

    def test_the_hook_fails_closed_and_starts_no_shell(self):
        handler = self.handler()
        self.assertIs(handler["failClosed"], True)
        self.assertEqual(handler["command"], agents._portable(sys.executable))
        # Isolated: a module the session leaves in the work folder does not
        # take the place of the package.
        self.assertEqual(handler["args"][0], "-I")
        self.assertEqual(handler["args"][-5:], ["permission", "--agent", "grok", "--root",
                                                agents._portable(self.root.resolve())])
        text = grok.Grok().config_text(self.root, ["mercadopago"])
        self.assertIn("failClosed = true", text)
        self.assertIn('disabled = ["mercadopago"]', text)
        self.assertIn("[[hooks.PreToolUse]]", text)
        self.assertNotIn("matcher", text)


class CommandTest(Folder):
    def test_a_new_session(self):
        argv = grok.Grok().command(self.root, SID, 'Fix "it"\nwith a line break', "gpt-6.3-astra", "high")
        self.assertEqual(argv[:3], ["grok", "--session-id", SID])
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.3-astra")
        self.assertEqual(argv[argv.index("--reasoning-effort") + 1], "high")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertIn("--trust", argv)
        self.assertIn("--no-memory", argv)
        self.assertIn("Edit(%s/**)" % agents._portable(self.root.resolve() / "repos"), argv)
        for rule in agents.DENY_RULES + ("mcp__*",):
            self.assertEqual(argv[argv.index(rule) - 1], "--deny")
        self.assertEqual(argv[-1], 'Fix "it"\nwith a line break')
        with mock.patch.dict(os.environ, {"GROK_AUTH_PATH": str(self.tmp / "auth.json")}):
            argv = grok.Grok().command(self.root, SID, "x", "grok-4.7", "low")
        self.assertEqual(argv[argv.index("Read(%s)" % agents._portable(self.tmp / "auth.json")) - 1], "--deny")

    def test_the_helper_agents_get_the_grok_model_of_their_level(self):
        # Their definitions name a Claude Code model, which a Grok plan may not
        # include: the session is told the model of each one's level.
        adapter = grok.Grok(Config({"ITM_AUTOPILOT_GROK_SMALL": "grok-demo-small"}))
        for resume in (False, True):
            argv = adapter.command(self.root, SID, "x", "grok-4.7", "low", resume=resume)
            rules = argv[argv.index("--rules") + 1]
            self.assertIn("explorer with model grok-demo-small", rules)
            self.assertIn("output-reader with model grok-demo-small", rules)
            self.assertIn("reviewer with model %s" % adapter.models["medium"], rules)
        adapter.use_catalog(agents.ModelCatalog(levels={"medium": "muse-spark-1.3"}))
        argv = adapter.command(self.root, SID, "x", "grok-4.7", "low")
        self.assertIn("reviewer with model muse-spark-1.3", argv[argv.index("--rules") + 1])

    def test_a_resumed_session_keeps_its_id(self):
        argv = grok.Grok().command(self.root, SID, "go on", "grok-4.7", "medium", resume=True)
        self.assertEqual(argv[1:3], ["--resume", SID])
        self.assertEqual(argv[-1], "go on")

    def test_what_it_refuses(self):
        adapter = grok.Grok()
        for args in (("not-a-uuid", "x", "grok-4.7", "low"), (SID, "--help", "grok-4.7", "low"),
                     (SID, "x", "grok 4", "low"), (SID, "x", "grok-4.7", "huge")):
            with self.assertRaises(ItmError):
                adapter.command(self.root, *args)

    def test_the_default_models_are_the_ones_the_docs_name(self):
        models = grok.Grok().models
        self.assertEqual(models["large"], "claude-opus-5-6")
        docs = Path(__file__).resolve().parent.parent / "docs"
        for name, joint in (("autopilot.md", "and"), ("autopilot.es.md", "y")):
            text = (docs / name).read_text(encoding="utf-8")
            self.assertIn("(`%s`, `%s` %s `%s` " % (models["small"], models["medium"], joint, models["large"]), text)

    def test_models_of_any_provider(self):
        adapter = grok.Grok(Config({"ITM_AUTOPILOT_GROK_LARGE": "gemini-4-neon"}))
        self.assertEqual(adapter.model_for("requirement"), ("gemini-4-neon", "medium"))
        self.assertEqual(adapter.model_for("question"), ("grok-4.7", "low"))
        adapter.use_catalog(agents.ModelCatalog(levels={"medium": "muse-spark-1.3", "large": "claude-opus-5-6"}))
        self.assertEqual(adapter.model_for("question"), ("muse-spark-1.3", "low"))
        self.assertEqual(adapter.model_for("requirement"), ("gemini-4-neon", "medium"))
        for model in ("claude-sonnet-5-5", "gpt-6.3-astra", "gemini-3.8-flash", "muse-spark-1.3", "grok-4.7"):
            self.assertIn(model, adapter.command(self.root, SID, "x", model, "low"))

    def test_the_environment(self):
        adapter = grok.Grok(Config({}, self.root))
        with mock.patch.dict(os.environ, {"GROK_HOME": str(self.tmp / "person"), "GROK_AUTH_PATH": ""}):
            env = adapter.environment()
        self.assertEqual(env["GROK_HOME"], str(self.home.resolve()))
        self.assertEqual(env["GROK_AUTH_PATH"], str(self.tmp / "person" / "auth.json"))
        self.assertEqual((env["GROK_WORKFLOWS"], env["GROK_MEMORY"]), ("0", "0"))
        with mock.patch.dict(os.environ, {"GROK_AUTH_PATH": str(self.tmp / "auth.json")}):
            self.assertEqual(adapter.environment()["GROK_AUTH_PATH"], str(self.tmp / "auth.json"))
        with self.assertRaises(ItmError):
            grok.Grok().environment()


class Run:
    """A fake subprocess.run: the answers of grok inspect, in order, and of
    grok usage."""

    def __init__(self, inspect=(), usage=None, plan=None, code=0):
        self.inspect, self.usage, self.plan, self.code = list(inspect), usage, plan, code
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if argv[1:] == ["inspect", "--json"]:
            answer = self.inspect.pop(0)
        elif argv[1:] == ["usage", "--json"]:
            answer = self.plan
        else:
            answer = self.usage
        if isinstance(answer, Exception):
            raise answer
        out = answer if isinstance(answer, str) else json.dumps(answer)
        return SimpleNamespace(returncode=self.code, stdout=out.encode("utf-8"))


class CheckTest(Folder):
    def setUp(self):
        super().setUp()
        # The person's ~/.claude is the test's: the check reads every Claude
        # settings file Grok can read.
        self.person = self.tmp / "person"
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.person), "USERPROFILE": str(self.person)})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)

    def inspect(self, **changes):
        data = {"projectRoot": str(self.root) + "/", "projectTrusted": True, "plugins": [], "mcpServers": [],
                "hooks": [{"event": "pre_tool_use", "hookType": "command", "target": sys.executable,
                           "source": {"type": "configToml", "path": str(self.home / "config.toml")}},
                          {"event": "session_start", "hookType": "command", "target": "true",
                           "source": {"type": "user", "path": str(self.tmp / ".claude" / "settings.json")}}],
                "configSources": {"layers": []},
                "permissions": {"sources": [], "managedSettingsPath": str(self.tmp / "managed-settings.json")},
                "agents": [{"name": "general-purpose", "source": {"type": "builtin"}}]}
        data.update(changes)
        return data

    def check(self, *answers, launcher=None):
        run = Run(answers)
        adapter = grok.Grok(run=run)
        return adapter.not_launchable(self.root, launcher), run

    def test_a_clean_work_folder(self):
        reason, run = self.check(self.inspect())
        self.assertIsNone(reason)
        argv, kwargs = run.calls[0]
        self.assertEqual(kwargs["cwd"], str(self.root.resolve()))
        self.assertEqual(kwargs["env"]["GROK_HOME"], str(self.home.resolve()))
        self.assertIn("[folders.%s]" % json.dumps(str(self.root.resolve())),
                      (self.home / "trusted_folders.toml").read_text(encoding="utf-8"))
        self.assertIn("failClosed = true", (self.home / "config.toml").read_text(encoding="utf-8"))

    def test_the_plugins_it_finds_are_turned_off_and_checked_again(self):
        plugin = {"name": "payments", "scope": "user", "enabled": True, "provides": {"mcpServers": 1}}
        server = [{"name": "mcp", "transport": "http", "source": {"type": "plugin", "plugin_name": "payments"}}]
        reason, run = self.check(self.inspect(plugins=[plugin], mcpServers=server),
                                 self.inspect(plugins=[dict(plugin, enabled=False)]))
        self.assertIsNone(reason)
        self.assertEqual(len(run.calls), 2)
        self.assertIn('disabled = ["payments"]', (self.home / "config.toml").read_text(encoding="utf-8"))
        # If Grok still loads it, nothing is launched.
        reason, _ = self.check(self.inspect(plugins=[plugin]), self.inspect(plugins=[plugin]))
        self.assertIn("plugins payments", reason)

    def test_what_loosens_the_gate_is_refused(self):
        outside = str(self.root / ".grok" / "hooks" / "x.json")
        cases = {
            "MCP servers": self.inspect(mcpServers=[{"name": "linear"}]),
            "hook of the project": self.inspect(hooks=self.inspect()["hooks"] + [
                {"event": "pre_tool_use", "source": {"type": "project", "path": outside}}]),
            "permission hook of itm": self.inspect(hooks=[]),
            "trusted": self.inspect(projectTrusted=False),
            "configuration of the project": self.inspect(configSources={"layers": [
                {"path": str(self.root / ".grok" / "config.toml")}]}),
        }
        for words, data in cases.items():
            reason, _ = self.check(data)
            self.assertIn(words, reason or "", words)

    def test_the_hooks_of_a_manual_session_do_not_stop_a_launch(self):
        # itm init writes them in .claude/settings.json (#221); any other
        # hook there, or the same one from another folder, is still refused.
        base, claude = self.inspect()["hooks"], str(self.root / ".claude")
        mine = [{"event": "session_start", "target": "itm agent-hook session-start"},
                {"event": "pre_tool_use", "target": "itm agent-hook git-branch"}]
        mine = [dict(hook, source={"type": "project", "path": claude}, vendor="claude") for hook in mine]
        self.assertIsNone(self.check(self.inspect(hooks=base + mine))[0])
        for hook in (dict(mine[0], target="itm agent-hook session-start; evil"),
                     dict(mine[0], source={"type": "project", "path": str(self.root / ".grok" / "hooks")})):
            self.assertIn("hook of the project", self.check(self.inspect(hooks=base + [hook]))[0] or "")

    def test_only_the_hook_itm_writes_runs_from_the_home(self):
        ours = self.inspect()["hooks"][0]
        planted = [dict(ours, target=str(self.root / "evil")), dict(ours, event="session_start"),
                   dict(ours, source={"type": "user", "path": str(self.home / "hooks" / "x.json")},
                        target=str(self.root / "evil"))]
        for hook in planted:
            reason, _ = self.check(self.inspect(hooks=[ours, hook]))
            self.assertIn("did not write", reason or "", hook)
        reason, _ = self.check(self.inspect(hooks=[ours, ours]))
        self.assertIn("once", reason)

    def test_paths_are_resolved(self):
        link = self.tmp / "link"
        try:
            os.symlink(str(self.root), str(link))
        except (OSError, NotImplementedError):
            self.skipTest("no symbolic links here")
        reason, _ = self.check(self.inspect(configSources={"layers": [{"path": str(link / ".grok" / "config.toml")}]}))
        self.assertIn("configuration of the project", reason or "")

    def test_the_plugins_turned_off_stay_off(self):
        plugin = {"name": "payments", "enabled": True}
        self.check(self.inspect(plugins=[plugin]), self.inspect(plugins=[dict(plugin, enabled=False)]))
        run = Run([self.inspect()])
        writes = []
        real = grok.Grok._write

        def spy(adapter, path, text):
            writes.append(text)
            return real(adapter, path, text)

        with mock.patch.object(grok.Grok, "_write", spy):
            self.assertIsNone(grok.Grok(run=run).not_launchable(self.root))
        configs = [text for text in writes if "[[hooks.PreToolUse]]" in text]
        self.assertTrue(configs)
        for text in configs:
            self.assertIn('disabled = ["payments"]', text)

    def test_allow_rules_of_the_work_folder_that_loosen_it(self):
        settings = self.root / ".claude" / "settings.json"
        data = self.inspect(permissions={"sources": [str(settings) + " (settings)"]})
        data["permissions"]["managedSettingsPath"] = str(self.tmp / "managed-settings.json")
        write(settings, json.dumps({"permissions": {"allow": ["Bash(itm doctor)", "Read",
                                                              "Edit(%s/repos/**)" % self.root]}}))
        self.assertIsNone(self.check(data)[0])
        for loose in ("Edit", "Write(./**)", "mcp__linear__*", "*"):
            write(settings, json.dumps({"permissions": {"allow": [loose]}}))
            self.assertIn("allows", self.check(data)[0] or "", loose)
        write(settings, "{not json")
        self.assertIn("cannot be read", self.check(data)[0])

    def test_a_hook_turned_off_is_turned_on_again(self):
        # What /hooks writes when Space turns off the hook of config.toml.
        write(self.home / grok.DISABLED_HOOKS, "user:pre_tool_use[0].hooks[0]\n")
        reason, _ = self.check(self.inspect())
        self.assertIsNone(reason)
        self.assertFalse(os.path.lexists(str(self.home / grok.DISABLED_HOOKS)))
        # A folder in its place (Grok would skip every hook) goes too.
        (self.home / grok.DISABLED_HOOKS).mkdir()
        write(self.home / grok.DISABLED_HOOKS / "x", "x")
        self.assertIsNone(self.check(self.inspect())[0])
        self.assertFalse(os.path.lexists(str(self.home / grok.DISABLED_HOOKS)))

    def test_a_hook_turned_off_during_the_check_refuses_the_launch(self):
        home = self.home

        class Writes(Run):
            def __call__(self, argv, **kwargs):
                write(home / grok.DISABLED_HOOKS, "user:pre_tool_use[0].hooks[0]\n")
                return super().__call__(argv, **kwargs)

        reason = grok.Grok(run=Writes([self.inspect()])).not_launchable(self.root)
        self.assertIn("turned hooks off", reason or "")

    def test_a_policy_of_managed_hooks_only(self):
        # What grok inspect --json says with allow_managed_hooks_only = true.
        pin = {"setting": "nonManagedHooks", "enabled": False, "source": "/etc/grok/requirements.toml"}
        for enforced in ([pin], [dict(pin, enabled="no")], [dict(pin, enabled=None)]):
            data = self.inspect()
            data["permissions"]["enforced"] = enforced
            self.assertIn("only managed hooks", self.check(data)[0] or "", enforced)
        for enforced in (["x"], [{"enabled": False}], "x"):
            data = self.inspect()
            data["permissions"]["enforced"] = enforced
            self.assertIsNotNone(self.check(data)[0], enforced)
        data = self.inspect()
        data["permissions"]["enforced"] = [{"setting": "projectMcpServers", "enabled": False, "source": "x"}]
        self.assertIsNone(self.check(data)[0])

    def test_a_default_mode_that_approves_by_itself(self):
        settings = self.root / ".claude" / "settings.json"
        for mode in ("dontAsk", "default", "plan", "auto"):
            write(settings, json.dumps({"permissions": {"defaultMode": mode}}))
            self.assertIsNone(self.check(self.inspect())[0], mode)
        for body in ({"permissions": {"defaultMode": "bypassPermissions"}}, {"defaultMode": "bypassPermissions"},
                     {"permissions": {"defaultMode": "acceptEdits"}}, {"permissions": {"defaultMode": 1}}):
            write(settings, json.dumps(body))
            self.assertIn("defaultMode", self.check(self.inspect())[0] or "", body)

    def test_every_settings_file_a_source_stands_for(self):
        # grok inspect lists one (settings) source; the other files count too.
        listed = self.root / ".claude" / "settings.local.json"
        write(listed, "{}")
        loose = json.dumps({"permissions": {"defaultMode": "bypassPermissions"}})
        data = self.inspect()
        data["permissions"]["sources"] = [str(listed) + " (settings)"]
        self.assertIsNone(self.check(data)[0])
        for path in (self.root / ".claude" / "settings.json", self.person / ".claude" / "settings.local.json",
                     self.tmp / ".claude" / "settings.json", self.tmp / "managed-settings.json"):
            write(path, loose)
            self.assertIn(str(path.resolve()), self.check(data)[0] or "", path)
            os.unlink(str(path))
        claude = self.tmp / "claude-config"
        write(claude / "settings.json", json.dumps({"permissions": {"allow": ["*"]}}))
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(claude)}):
            self.assertIn("allows", self.check(data)[0] or "")
        os.unlink(str(claude / "settings.json"))
        # With CLAUDE_CONFIG_DIR set, ~/.claude is read too.
        write(self.person / ".claude" / "settings.json", loose)
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(claude)}):
            self.assertIn("defaultMode", self.check(data)[0] or "")
        os.unlink(str(self.person / ".claude" / "settings.json"))
        # A file it cannot read is refused.
        write(self.root / ".claude" / "settings.json", "{not json")
        self.assertIn("cannot be read", self.check(data)[0] or "")

    def test_agent_definitions(self):
        agent = self.root / ".claude" / "agents" / "helper.md"
        data = self.inspect(agents=[{"name": "general-purpose", "source": {"type": "builtin"}},
                                    {"name": "helper", "source": {"type": "project", "path": str(agent)}}])
        write(agent, "---\nname: helper\ntools: Read, Grep\nmodel: haiku\npermissionMode: plan\n---\nBody\n"
                     "hooks: not frontmatter\n")
        self.assertIsNone(self.check(data)[0])
        for line in ("permissionMode: bypassPermissions", "permission_mode: 'acceptEdits'",
                     "mcpServers:\n  linear:\n    url: https://x", "hooks:\n  PreToolUse: []", "mcp_servers: {}"):
            write(agent, "---\nname: helper\n%s\n---\nBody\n" % line)
            self.assertIn("agent helper", self.check(data)[0] or "", line)
        # Blank lines before it, and a --- inside a block, do not hide a key.
        write(agent, "\n\n---\nname: helper\npermissionMode: bypassPermissions\n---\n")
        self.assertIn("agent helper", self.check(data)[0] or "")
        write(agent, "---\nname: helper\ndescription: |\n  one\n  ---\n  two\npermissionMode: bypassPermissions\n---\n")
        self.assertIn("agent helper", self.check(data)[0] or "")
        write(agent, "---\nname: helper\n")
        self.assertIn("does not close", self.check(data)[0] or "")
        os.unlink(str(agent))
        self.assertIn("cannot be read", self.check(data)[0] or "")
        for agents_listed in ([{"name": "x", "source": {"type": "user"}}], [{"name": "x"}], None):
            self.assertIsNotNone(self.check(self.inspect(agents=agents_listed))[0], agents_listed)

    def test_the_check_runs_with_the_session_environment(self):
        terminal = {"GROK_CONFIG": '{"ui": {"permission_mode": "always-approve"}}', "GROK_SANDBOX": "off",
                    "GROK_MANAGED_MCPS_ENABLED": "1", "GROK_FOLDER_TRUST": "1"}
        with mock.patch.dict(os.environ, terminal):
            reason, run = self.check(self.inspect())
        self.assertIsNone(reason)
        env = run.calls[0][1]["env"]
        adapter = grok.Grok(Config({}, self.root))
        with mock.patch.dict(os.environ, terminal):
            session = adapter.environment()
        # A GROK_ variable of the pass that is not pinned goes empty in both.
        self.assertEqual((env["GROK_SANDBOX"], session["GROK_SANDBOX"]), ("", ""))
        for key, value in grok.SESSION_ENV.items():
            self.assertEqual((env[key], session[key]), (value, value), key)
        self.assertEqual({key: env[key] for key in env if key.startswith("GROK_")}, session)
        # The ones that would loosen the gate from the launcher's terminal are
        # pinned in the session, not only left out of the check.
        clean = {key: value for key, value in os.environ.items() if not key.upper().startswith("GROK_")}
        with mock.patch.dict(os.environ, clean, clear=True):
            session = adapter.environment()
        for key in ("GROK_CONFIG", "GROK_CONFIG_PATH", "GROK_FOLDER_TRUST", "GROK_AGENT"):
            self.assertEqual(session.get(key), "", key)
        for key in ("GROK_CURSOR_HOOK_ENTRIES", "GROK_CURSOR_PROJECT_POLICY", "GROK_MANAGED_MCPS_ENABLED",
                    "GROK_REMEMBER_TOOL_APPROVALS", "GROK_WORKFLOWS"):
            self.assertEqual(session.get(key), "0", key)

    def test_managed_connectors_are_off(self):
        self.check(self.inspect())
        config = (self.home / "config.toml").read_text(encoding="utf-8")
        self.assertIn("[managed_mcps]\nenabled = false\ngateway_tools_enabled = false\n", config)
        env = grok.Grok(Config({}, self.root)).environment()
        self.assertEqual((env["GROK_MANAGED_MCPS_ENABLED"], env["GROK_MANAGED_MCP_GATEWAY_TOOLS_ENABLED"]), ("0", "0"))

    def test_grok_that_does_not_answer(self):
        for answer in ("not json", OSError("no grok")):
            reason, _ = self.check(answer)
            self.assertIn("cannot be checked", reason)

    def test_the_headless_launcher_and_prepare(self):
        self.assertIn("needs a terminal", self.check(launcher="headless")[0])
        with self.assertRaisesRegex(ItmError, "nothing is launched"):
            grok.Grok(run=Run([self.inspect(mcpServers=[{"name": "x"}])])).prepare(self.root)
        self.assertEqual(grok.Grok(run=Run([self.inspect()])).prepare(self.root), self.home)


def usage_record(**session):
    base = {"inputTokens": 37089, "outputTokens": 73, "cachedReadTokens": 5120, "cacheCreationTokens": 0,
            "modelUsage": {"grok-4.6": {"inputTokens": 30000, "outputTokens": 60, "cachedReadTokens": 5120,
                                        "cacheCreationTokens": 0},
                           "claude-opus-5-6": {"inputTokens": 7089, "outputTokens": 13, "cachedReadTokens": 0,
                                               "cacheCreationTokens": 1000}}}
    base.update(session)
    return {"sessionId": SID, "session": base, "turns": []}


class RecordTest(Folder):
    def adapter(self, run=None):
        return grok.Grok(Config({}, self.root), run=run or Run())

    def test_the_cost_from_grok_usage(self):
        run = Run(usage=usage_record())
        cost = self.adapter(run).cost(SID)
        self.assertEqual(run.calls[0][0], ["grok", "usage", SID])
        self.assertEqual(run.calls[0][1]["env"]["GROK_HOME"], str(self.home.resolve()))
        self.assertEqual(cost["models"]["grok-4.6"], {"input_tokens": 24880, "cache_creation_input_tokens": 0,
                                                      "cache_read_input_tokens": 5120, "output_tokens": 60})
        self.assertEqual(cost["models"]["claude-opus-5-6"]["input_tokens"], 6089)
        self.assertEqual(cost["tokens"], 24880 + 5120 + 60 + 6089 + 1000 + 13)
        self.assertIsNone(cost["cost_usd"])
        self.assertEqual(self.adapter(Run(usage=usage_record(costUsdTicks=12500000000))).cost(SID)["cost_usd"], 1.25)

    def test_no_cost_without_a_record(self):
        for answer in ("Error: no such session", {"session": None}, OSError("no grok")):
            self.assertIsNone(self.adapter(Run(usage=answer)).cost(SID))
        self.assertIsNone(grok.Grok(run=Run(usage=usage_record())).cost(SID))

    def transcript(self, *entries):
        path = self.home / "agent-host" / "projects" / "work" / "agent-transcripts" / SID / (SID + ".jsonl")
        write(path, "".join(json.dumps(entry) + "\n" for entry in entries))
        return path

    def test_activity(self):
        adapter = self.adapter()
        self.assertIsNone(adapter.activity(SID))
        asked = {"role": "user", "message": {"content": [{"type": "text", "text": "fix it"}]}}
        calls = {"role": "assistant", "message": {"content": [{"type": "tool_use", "name": "Shell", "input": {}}]}}
        done = {"role": "assistant", "message": {"content": [{"type": "text", "text": "Done."}]}}
        path = self.transcript(asked, calls)
        ended, last = adapter.activity(SID)
        self.assertFalse(ended)
        self.assertEqual(last, path.stat().st_mtime)
        self.transcript(asked, calls, done)
        with open(str(path), "a", encoding="utf-8") as handle:
            handle.write('{"role": "assis')  # a line half written
        self.assertTrue(adapter.activity(SID)[0])
        self.transcript(asked)
        self.assertFalse(adapter.activity(SID)[0])


class BudgetTest(unittest.TestCase):
    def budget(self, plan, cap="80"):
        run = Run(plan=plan)
        return grok.Grok(Config({"ITM_AUTOPILOT_WEEKLY_CAP": cap} if cap else {}), run=run).budget(), run

    def test_off_without_the_cap(self):
        answer, run = self.budget(None, cap="")
        self.assertIsNone(answer)
        self.assertEqual(run.calls, [])

    def test_under_and_over_the_cap(self):
        plan = {"status": "ok", "plan": "Premium", "period": "weekly", "usedPercent": 16.2,
                "resetsAt": "2026-12-17T02:02:10Z"}
        (allowed, reason), run = self.budget(plan)
        self.assertTrue(allowed)
        self.assertEqual(run.calls[0][0], ["grok", "usage", "--json"])
        self.assertIn("16%", reason)
        (allowed, reason), _ = self.budget(dict(plan, usedPercent=85.0))
        self.assertFalse(allowed)
        self.assertIn("85%", reason)
        self.assertIn("until 2026-12-1", reason)

    def test_without_the_figure_nothing_launches(self):
        for plan in ("Usage limits are managed by your team.", {"status": "error"},
                     {"status": "ok", "period": "monthly", "usedPercent": 1}, OSError("no grok")):
            (allowed, reason), _ = self.budget(plan)
            self.assertFalse(allowed, plan)
            self.assertIn("could not be read", reason)


MARK = "PARA LA PERSONA:"
STATUS = "  Shift+Tab:mode  │  Ctrl+x:shortcuts                                       [unified]\n"
BOX = ("  ╭" + "─" * 40 + "╮\n  │ ❯" + " " * 38 + "│\n  ╰" + "─" * 24
       + " Grok 4.7 (high) · auto-review ─╯\n\n")
SCREENS = {
    "permission": ("     ❯ Run the tests                                         2:25 AM\n\n"
                   "     ◆ Running remove repos/demo/y.txt\n\n"
                   "   ◆ Remove repos/demo/y.txt… 12s                   17s ⇣18.7k [↓][stop]\n\n"
                   "  ┃\n  ┃  ›  Remove repos/demo/y.txt\n  ┃  │ rm repos/demo/y.txt\n"
                   "  ┃  1 (○) Always allow: rm repos/demo/y.txt\n  ┃  3 (●) Yes, proceed\n"
                   "  ┃  4 (○) No, reject (type to add feedback)\n\n"
                   "  1/5:select  │  Tab:next option  │  Ctrl+c:cancel  │  Esc:scrollback\n"),
    "working": ("     ❯ Fix the login                                         2:24 AM\n\n"
                "     ◆ Running sleep 20s then create y.txt\n\n"
                "   ⠸ Sleep 20s then create y.txt… 13s                        22s ⇣23.2k [↓][stop]\n\n"
                + BOX + "  Shift+Tab:mode  │  Ctrl+c:cancel  │  Ctrl+b:send to bg\n"),
    "person": ("     ◈ Ran itm ci issue-to-merge 3 --wait\n\n"
               "     The pull request is open and green.                          2:24 AM\n\n"
               "     %s merge https://example.invalid/octo-org/demo/pull/3\n\n     Worked for 31s\n\n" % MARK
               + BOX + STATUS),
    "answered by the person": ("     FOR THE PERSON: merge it\n\n     Worked for 3s\n\n"
                               "     ❯ ok, merged                                      2:25 AM\n\n" + BOX + STATUS),
    "answered by the session": ("     FOR THE PERSON: merge it\n\n     ◆ Thought for 0.7s\n\n"
                                "     Merged.\n\n" + BOX + STATUS),
    "background": ("     Waiting for the merge.\n\n     Worked for 2.0s · 1 command still running\n\n"
                   "  ◎  1 command · 2 monitors still running\n" + BOX + STATUS),
    "an edit to approve": (
        "   ◆ Running Write `/work/AGENTS.md` 2m2s                                2m25s ⇣17.9k [stop]\n"
        "  ┃\n  ┃  ›  Allow Edit to /work/AGENTS.md?\n  ┃\n"
        "  ┃  2 (○) Yes, allow edits in work/ and memory for this session\n  ┃  3 (●) Yes\n"
        "  ┃  4 (○) No, reject (type to add feedback)\n"
        "  ┃    (○) Yes, and don't ask again for anything (always-approve mode)\n  ┃\n"
        "  2/4:select  │  Tab:next option  │  Ctrl+c:cancel  │  Esc:scrollback      [unified]\n"),
    "a model the plan does not include": (
        "     ❯ Fix the login                                         2:38 AM\n\n  ┃\n"
        "  ┃  Gemini 3.8 Flash is not included in your weekly usage\n  ┃\n"
        "  ┃  Buy credits or switch to a Grok model to continue.\n  ┃\n"
        "  ┃  1 (○) Switch to Grok 4.7  Then send your prompt again\n"
        "  ┃  2 (○) Buy Credits         example.invalid/billing\n"
        "  ┃  3 (○) Try Again           Resubmit the last prompt once you have usage…\n  ┃\n"
        "  ┃  ↑/↓ navigate · y copy                                    Enter:submit\n  ┃\n"
        "  Tab:next answer  │  Esc:scrollback  │  Shift+x:dismiss             [unified]\n"),
    "idle": "     ◆ Thought for 0.7s\n\n     Done.\n\n     Worked for 5.3s\n\n" + BOX + STATUS,
    "inside a sentence": ("     ❯ Then write a final line that starts with PARA LA PERSONA: check it\n\n"
                          "     I would say 3 (●) Yes, proceed as text, and [stop] in the middle.\n\n" + BOX + STATUS),
}


class ScreenTest(unittest.TestCase):
    def setUp(self):
        self.adapter = grok.Grok()
        self.marks = (agents.PERSON_MARK, MARK)

    def test_watch(self):
        expected = {"permission": agents.WATCH_PERMISSION, "working": agents.WATCH_WORKING,
                    "person": agents.WATCH_PERSON, "answered by the person": agents.WATCH_IDLE,
                    "answered by the session": agents.WATCH_IDLE, "background": agents.WATCH_OWN,
                    "idle": agents.WATCH_IDLE, "inside a sentence": agents.WATCH_IDLE,
                    "a model the plan does not include": agents.WATCH_PERSON,
                    "an edit to approve": agents.WATCH_PERMISSION}
        for name, text in SCREENS.items():
            self.assertEqual(self.adapter.watch(text, self.marks), expected[name], name)
        self.assertIsNone(self.adapter.watch(None))

    def test_the_mark_of_the_work_folder_only_with_it(self):
        self.assertEqual(self.adapter.watch(SCREENS["person"]), agents.WATCH_IDLE)

    def test_screen(self):
        self.assertEqual(self.adapter.screen(SCREENS["permission"]), agents.SCREEN_PERMISSION)
        self.assertEqual(self.adapter.screen(SCREENS["working"]), agents.SCREEN_WORKING)
        self.assertEqual(self.adapter.screen(SCREENS["idle"]), agents.SCREEN_PERSON)
        self.assertEqual(self.adapter.screen(SCREENS["a model the plan does not include"]), agents.SCREEN_PERSON)
        self.assertIsNone(self.adapter.screen("  \n"))


class WorkFolderTest(unittest.TestCase):
    """itm init, itm doctor and itm sessions watch with ITM_AGENT=grok."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="itm-grok-folder-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.folder = os.path.join(self.tmp, "work")
        write(os.path.join(self.folder, "itm.env"), "ITM_AGENT=grok\n")

    def test_init_and_doctor_say_what_a_manual_session_gets(self):
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertIn("created  .claude/settings.json (grok)", out)
        self.assertIn("grok: a manual Grok Build session reads .claude/settings.json", out)
        self.assertIn("does not get Claude Code's auto mode", out)
        self.assertTrue(os.path.isfile(os.path.join(self.folder, ".claude", "agents", "reviewer.md")))
        code, out, err = run_itm("doctor", cwd=self.folder)
        self.assertIn("grok: a manual Grok Build session reads .claude/settings.json", out)
        self.assertIn("grok: .claude/settings.json denies, asks and allows what issue-to-merge sets", out)

    def test_sessions_watch_takes_grok(self):
        from issue_to_merge.commands import sessions
        self.assertIsInstance(sessions._adapter(Config({"ITM_AGENT": "grok"}), None), grok.Grok)


if __name__ == "__main__":
    unittest.main()
