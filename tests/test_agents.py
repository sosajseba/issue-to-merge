"""The agent adapter and the Claude Code permission hook. No test runs a
real agent: the commands are only built, and the budget call is a fake."""
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from issue_to_merge import agents
from issue_to_merge.base import ItmError
from issue_to_merge.config import Config

from .helpers import run_itm, write

SESSION = ("demo", 7)
SID = "0b6c3f5e-2d1a-4c8e-9f7b-3a5d6e7f8a9b"


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-agents-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        self.root = self.tmp / "work"
        write(self.root / "itm.env", "# shared defaults\n")
        self.worktree = self.root / "repos" / ".wt" / "demo-7"
        self.worktree.mkdir(parents=True)


def bash(command):
    return {"tool_name": "Bash", "tool_input": {"command": command}}


def edit(path, cwd=None, tool="Edit"):
    request = {"tool_name": tool, "tool_input": {"file_path": str(path)}}
    if cwd is not None:
        request["cwd"] = str(cwd)
    return request


class PermissionTest(Folder):
    """Each denial is checked twice: denied with the rules, and allowed with
    its own rule taken out, so the test fails without that rule."""

    def decide(self, request, session=SESSION):
        return agents.decide_permission(request, self.root, session)

    def behavior(self, request, session=SESSION):
        answer = self.decide(request, session)
        return answer["hookSpecificOutput"]["decision"]["behavior"] if answer else None

    def assertDeniedBy(self, rule, request):
        self.assertEqual(self.behavior(request), "deny", request)
        others = [(name, check) for name, check in agents.PERMISSION_RULES if name != rule]
        self.assertEqual(len(others), len(agents.PERMISSION_RULES) - 1, rule)
        with mock.patch.object(agents, "PERMISSION_RULES", others):
            self.assertEqual(self.behavior(request), "allow", "without %s: %r" % (rule, request))

    def test_outside_a_session_it_decides_nothing(self):
        for request in (bash("gh pr list"), {"tool_name": "mcp__mail__send"}, edit(self.root / "itm.env"),
                        bash("ls")):
            self.assertEqual(self.decide(request, session=None), {})

    def test_what_a_manual_session_would_ask_is_allowed(self):
        for request in (bash("python -m unittest"), bash("itm push demo@7 --pr"), bash("git log -1"),
                        edit(self.worktree / "src" / "app.py"), edit("src/app.py", cwd=self.worktree),
                        edit(Path(tempfile.gettempdir()) / "itm-scratch.txt"),
                        {"tool_name": "WebFetch", "tool_input": {}}):
            self.assertEqual(self.behavior(request), "allow", request)

    def test_connectors(self):
        self.assertDeniedBy("connectors", {"tool_name": "mcp__mail__send", "tool_input": {"to": "x"}})

    def test_gh_curl_and_wget(self):
        for command in ("gh issue create -t x", "curl https://example.invalid", "wget example.invalid",
                        "cd src && gh pr merge 3", "echo $(curl -s x)", "gh.exe api user", "ls | wget -i -",
                        'bash -c "curl x"', "sh -c 'gh pr merge 3'", "/usr/bin/curl x", '"gh" api user',
                        "\\curl x", "C:\\tools\\GH.EXE api", "python -c \"os.system('curl x')\""):
            self.assertDeniedBy("gh-curl-wget", bash(command))

    def test_words_that_only_contain_them_are_not_denied(self):
        for command in ("git log --grep=gh", "python curlify.py", "ls wgetrc", "echo ghost", "ls src/ghost"):
            self.assertEqual(self.behavior(bash(command)), "allow", command)

    def test_terraform_plan_and_apply(self):
        for command in ("terraform plan", "terraform -chdir=infra apply -auto-approve", "cd x; terraform plan",
                        'bash -c "terraform apply"', 'terraform -chdir "infra" plan', "/opt/terraform apply"):
            self.assertDeniedBy("infrastructure", bash(command))
        for command in ("terraform fmt", "terraform validate", "itm terraform-state infra"):
            self.assertEqual(self.behavior(bash(command)), "allow", command)

    def test_editing_the_work_folder_outside_repos(self):
        for request in (edit(self.root / "itm.env"), edit(self.root / ".itm" / "autopilot" / "x.json", tool="Write"),
                        edit("../../../.itm/rules/AGENTS.md", cwd=self.worktree),
                        edit(self.root / "repos" / ".." / "catalog" / "repos.tsv", tool="MultiEdit"),
                        {"tool_name": "NotebookEdit", "tool_input": {"notebook_path": str(self.root / "n.ipynb")}},
                        edit(self.root / "repos-not-really" / "x"),
                        edit(Path.home() / ".claude" / "settings.json", tool="Write"),
                        edit(Path(tempfile.gettempdir()).parent / "elsewhere.txt")):
            self.assertDeniedBy("work-folder", request)

    def deny_file(self, text):
        write(self.root / agents.EXTRA_DENIALS, text)

    def reason(self, request):
        return self.decide(request)["hookSpecificOutput"]["decision"].get("message", "")

    def test_extra_denials_from_the_work_folder(self):
        self.deny_file("# commands that change the infrastructure\n\n"
                       "aws\\s+ssm\\s+send-command\tit runs a script on the remote machine\n"
                       "\\bkubectl\\s+delete\\b\tthe cluster is the person's\n")
        for command in ("aws ssm send-command --document-name x", "cd infra && AWS SSM  Send-Command x",
                        'bash -c "kubectl delete pod x"'):
            self.assertDeniedBy("extra", bash(command))
        self.assertIn("it runs a script on the remote machine", self.reason(bash("aws ssm send-command")))
        self.assertIn(agents.EXTRA_DENIALS, self.reason(bash("aws ssm send-command")))
        self.assertIn("the cluster is the person's", self.reason(bash("kubectl delete ns x")))
        for request in (bash("aws s3 ls"), bash("kubectl get pods"), edit(self.worktree / "aws-ssm.md")):
            self.assertEqual(self.behavior(request), "allow", request)

    def test_without_the_file_nothing_is_added(self):
        self.assertEqual(agents.load_extra_denials(self.root), [])
        self.assertEqual(self.behavior(bash("aws ssm send-command")), "allow")

    def test_the_base_denials_still_apply_with_the_file(self):
        self.deny_file("aws\\s+ssm\tremote scripts\n")
        self.assertDeniedBy("gh-curl-wget", bash("gh pr merge 3"))
        self.assertDeniedBy("infrastructure", bash("terraform apply"))
        self.assertDeniedBy("connectors", {"tool_name": "mcp__mail__send", "tool_input": {}})
        self.assertDeniedBy("work-folder", edit(self.root / "catalog" / "autopilot-deny.tsv"))
        self.assertIn("gh, curl or wget", self.reason(bash("gh pr merge 3")))

    def test_a_malformed_file_denies_everything_naming_the_line(self):
        cases = (
            ("# fine\naws ssm\n", ":2: two columns"),
            ("aws ssm\tremote\textra\n", ":1: two columns"),
            ("aws ssm\t\n", ":1: two columns"),
            ("ok\tfine\n(unclosed\treason\n", ":2: '(unclosed' is not a regular expression"),
            (".*\tall\n", ":1: '.*' matches an empty command"),
        )
        for text, message in cases:
            self.deny_file(text)
            for request in (bash("ls"), edit(self.worktree / "src" / "app.py")):
                self.assertDeniedBy("extra", request)
                self.assertIn(agents.EXTRA_DENIALS + message, self.reason(request), text)
            self.assertIn(agents.EXTRA_DENIALS + message, agents.check_extra_denials(self.root))
        (self.root / agents.EXTRA_DENIALS).write_bytes(b"\xff\tnot utf-8\n")
        self.assertDeniedBy("extra", bash("ls"))
        self.assertIn("cannot be read", self.reason(bash("ls")))

    def test_the_hook_command_with_extra_denials(self):
        self.deny_file("aws\\s+ssm\tremote scripts\n")
        for command, behavior in (("aws ssm send-command", "deny"), ("ls", "allow")):
            code, out, _ = run_itm("autopilot", "permission", "--root", str(self.root),
                                   stdin=json.dumps(bash(command)).encode("utf-8"),
                                   extra_env={agents.SESSION_VARIABLE: "demo@7"})
            self.assertEqual((code, json.loads(out)["hookSpecificOutput"]["decision"]["behavior"]), (0, behavior))

    def test_a_request_it_cannot_read(self):
        self.assertDeniedBy("unreadable", {"tool_name": "Bash", "tool_input": {"command": ["gh", "pr"]}})
        self.assertDeniedBy("unreadable", {"tool_name": "Edit", "tool_input": {"file_path": {"p": 1}}})

    def test_the_hook_command(self):
        request = json.dumps(bash("curl x")).encode("utf-8")
        code, out, _ = run_itm("autopilot", "permission", "--root", str(self.root), stdin=request,
                               extra_env={agents.SESSION_VARIABLE: "demo@7"})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["decision"]["behavior"], "deny")
        env = {k: v for k, v in os.environ.items() if k != agents.SESSION_VARIABLE}
        with mock.patch.dict(os.environ, env, clear=True):
            code, out, _ = run_itm("autopilot", "permission", "--root", str(self.root), stdin=request)
        self.assertEqual((code, json.loads(out)), (0, {}))

    def test_inside_a_session_the_hook_denies_when_it_fails(self):
        for marker, request in (("demo@7", "{not json"), ("demo@x", json.dumps(bash("ls"))),
                                ("demo@7", json.dumps(["a list"]))):
            out = io.StringIO()
            with mock.patch.dict(os.environ, {agents.SESSION_VARIABLE: marker}), \
                    mock.patch("sys.stderr", io.StringIO()):
                agents.execute_permission(SimpleNamespace(root=str(self.root)), io.StringIO(request), out)
            self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["decision"]["behavior"], "deny",
                             (marker, request))


class SessionTest(unittest.TestCase):
    def test_the_marker(self):
        self.assertIsNone(agents.current_session({}))
        self.assertEqual(agents.current_session({agents.SESSION_VARIABLE: "demo@7"}), ("demo", 7))
        for value in ("demo", "demo@0", "demo@7x", "a/b@7", "@7"):
            with self.assertRaises(ItmError):
                agents.current_session({agents.SESSION_VARIABLE: value})


class GateTest(unittest.TestCase):
    def test_an_agent_that_cannot_deny_every_control_is_not_launched(self):
        class Weak(agents.Adapter):
            name = "weak"
            denials = ("connectors", "gh-curl-wget")

        with self.assertRaisesRegex(ItmError, "cannot deny work-folder"):
            agents.require_gate(Weak())

    def test_claude_code_denies_every_control_with_its_rules(self):
        self.assertIs(type(agents.adapter("claude")), agents.ClaudeCode)
        others = [rule for rule in agents.PERMISSION_RULES if rule[0] != "connectors"]
        with mock.patch.object(agents, "PERMISSION_RULES", others):
            with self.assertRaisesRegex(ItmError, "cannot deny connectors"):
                agents.adapter("claude")

    def test_an_unknown_agent(self):
        with self.assertRaisesRegex(ItmError, "no adapter"):
            agents.adapter("other")


class ClaudeCodeTest(Folder):
    def test_new_and_resumed(self):
        claude = agents.ClaudeCode()
        prompt = 'Fix "it"\nwith a line break'
        new = claude.command(self.root, SID, prompt, "opus", "medium")
        self.assertEqual(new[:3], ["claude", "--disallowedTools", "AskUserQuestion"])
        self.assertEqual(new[new.index("--session-id") + 1], SID)
        self.assertEqual(new[new.index("--permission-mode") + 1], "auto")
        self.assertEqual(new[new.index("--settings") + 1], str(claude.settings_path(self.root)))
        self.assertIn("--strict-mcp-config", new)
        self.assertEqual(new[-1], prompt)
        resumed = claude.command(self.root, SID, prompt, "opus", "medium", resume=True)
        self.assertEqual(resumed[resumed.index("--resume") + 1], SID)
        for wrong in ("s-1", "--resume", SID.upper()):
            with self.assertRaises(ItmError):
                claude.command(self.root, wrong, prompt, "opus", "medium")
        self.assertNotIn("--session-id", resumed)
        with self.assertRaises(ItmError):
            claude.command(self.root, SID, "--dangerously-skip-permissions", "opus", "medium")

    def test_models_by_request_type(self):
        claude = agents.ClaudeCode()
        self.assertEqual(claude.model_for("bug"), ("opus", "medium"))
        self.assertEqual(claude.model_for("bounded-requirement"), ("sonnet", "medium"))
        self.assertEqual(claude.model_for("something else"), ("opus", "medium"))
        own = agents.ClaudeCode(Config({"ITM_AUTOPILOT_CLAUDE_LARGE": "claude-x"}))
        self.assertEqual(own.model_for("requirement"), ("claude-x", "medium"))

    def models(self, text):
        write(self.root / "catalog" / "models.tsv", text)
        return agents.load_models(self.root)

    def test_without_the_catalog_the_base_table_holds(self):
        self.assertIsNone(agents.load_models(self.root))
        claude = agents.ClaudeCode()
        claude.use_catalog(None)
        for name, (level, effort) in agents.REQUEST_LEVELS.items():
            self.assertEqual(claude.model_for(name), (claude.models[level], effort))
            self.assertEqual(claude.request(name), (level, effort, None))

    def test_the_catalog_changes_levels_and_request_types(self):
        catalog = self.models("# levels and requests\n\nlevel\tmedium\tclaude-mid[1m]\n"
                              "request\tbug\tmedium\tmedium\thigh\nrequest\tdocs\tsmall\tlow\n"
                              "request\tunknown\tmedium\tlow\n")
        self.assertEqual(list(catalog.requests), ["bug", "docs", "unknown"])
        claude = agents.ClaudeCode()
        claude.use_catalog(catalog)
        self.assertEqual(claude.model_for("bug"), ("claude-mid[1m]", "medium"))
        self.assertEqual(claude.request("bug"), ("medium", "medium", "high"))
        self.assertEqual(claude.model_for("docs"), ("haiku", "low"))
        # A type of the base rules the catalog does not change keeps its row.
        self.assertEqual(claude.model_for("requirement"), ("opus", "medium"))
        self.assertEqual(claude.model_for("bounded-requirement"), ("claude-mid[1m]", "medium"))
        # A type nobody knows takes the catalog's unknown.
        self.assertEqual(claude.model_for("something else"), ("claude-mid[1m]", "low"))
        # The agent's own setting still wins over the catalog's level.
        own = agents.ClaudeCode(Config({"ITM_AUTOPILOT_CLAUDE_MEDIUM": "mine"}))
        own.use_catalog(catalog)
        self.assertEqual(own.model_for("bug"), ("mine", "medium"))

    def test_a_malformed_catalog_names_the_line(self):
        for text, error in (
                ("level\tmedium\n", "three columns"),
                ("level\thuge\topus\n", "not a level"),
                ("level\tlarge\t-x\n", "not a model name"),
                ("request\tbug\tmedium\n", "four or five columns"),
                ("request\tBug!\tmedium\tlow\n", "not a request type"),
                ("request\tbug\tmedium\tloud\n", "not an effort"),
                ("request\tbug\tmedium\thigh\tlow\n", "below the effort"),
                ("request\tbug\tmedium\tlow\t\n", "an empty column"),
                ("request\tbug\tmedium\tlow\nrequest\tbug\tlarge\tlow\n", "already in the catalog"),
                ("model\tbug\tmedium\tlow\n", "`level` or `request`")):
            with self.assertRaises(ItmError, msg=text) as caught:
                self.models("# first\n" + text)
            self.assertIn(error, str(caught.exception))
            self.assertIn("catalog/models.tsv, line %d" % (2 if "already" not in error else 3), str(caught.exception))

    def test_the_settings_file(self):
        claude = agents.ClaudeCode()
        path = claude.prepare(self.root)
        settings = json.loads(path.read_text(encoding="utf-8"))
        hook = settings["hooks"]["PermissionRequest"][0]["hooks"][0]
        self.assertIn("autopilot permission --root", hook["command"])
        self.assertIn("Bash(gh:*)", settings["permissions"]["deny"])
        self.assertTrue(str(path).startswith(str(self.root / ".itm")))


def transcript_line(message_id, model, tokens, **extra):
    entry = {"type": "assistant", "timestamp": "2026-12-01T10:00:00.000Z", "sessionId": "s-1",
             "message": {"id": message_id, "model": model,
                         "usage": dict(zip(("input_tokens", "cache_creation_input_tokens",
                                            "cache_read_input_tokens", "output_tokens"), tokens))}}
    entry.update(extra)
    return json.dumps(entry)


class CostTest(Folder):
    def test_the_cost_of_a_session_with_its_subagents(self):
        projects = self.tmp / "claude" / "projects" / "-work"
        write(projects / "s-1.jsonl", "\n".join([
            transcript_line("m1", "opus", (10, 0, 100, 5)),
            transcript_line("m1", "opus", (10, 0, 100, 7)),  # the same response, later line
            json.dumps({"type": "result", "totalCostUSD": 0.25}),
            transcript_line("m2", "opus", (1, 2, 3, 4)),
            json.dumps({"type": "result", "totalCostUSD": 0.5}),
        ]) + "\n")
        write(projects / "s-1" / "subagents" / "agent-a.jsonl", transcript_line("m3", "haiku", (1, 1, 1, 1)) + "\n")
        write(projects / "s-2.jsonl", transcript_line("m9", "opus", (1000, 0, 0, 0)) + "\n")
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.tmp / "claude")}):
            cost = agents.ClaudeCode().cost("s-1")
            self.assertIsNone(agents.ClaudeCode().cost("s-3"))
        self.assertEqual(cost["cost_usd"], 0.5)
        self.assertEqual(cost["tokens"], 117 + 10 + 4)
        self.assertEqual(cost["models"]["opus"]["output_tokens"], 11)
        self.assertEqual(cost["models"]["haiku"]["input_tokens"], 1)


def bash_call(call_id, command, at):
    return json.dumps({"type": "assistant", "timestamp": "2026-12-01T%s.000Z" % at, "sessionId": "s-1",
                       "message": {"id": "b-" + call_id, "content": [
                           {"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": command}}]}})


def assistant(message_id, at, tokens):
    return transcript_line(message_id, "opus", tokens, timestamp="2026-12-01T%s.000Z" % at)


class CatchUpTest(Folder):
    def catch_up(self, lines, subagent=()):
        projects = self.tmp / "claude" / "projects" / "-work"
        write(projects / "s-1.jsonl", "\n".join(lines) + "\n")
        if subagent:
            write(projects / "s-1" / "subagents" / "agent-a.jsonl", "\n".join(subagent) + "\n")
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.tmp / "claude")}):
            return agents.ClaudeCode().catch_up("s-1")

    def test_two_sync_main_after_the_first_merge(self):
        merge = bash_call("t3", "itm merge demo@4", "10:30:00")
        sync = bash_call("t4", "cd repos/demo && issue-to-merge sync-main demo@4", "10:40:00")
        found = self.catch_up([
            json.dumps({"type": "user", "timestamp": "2026-12-01T10:00:00.000Z", "message": {"content": "go"}}),
            assistant("m1", "10:10:00", (100, 0, 0, 0)),
            bash_call("t1", "itm sync-main demo@4", "10:20:00"),  # before it was ready: no catching up yet
            bash_call("t2", "echo itm merge is next; itm ci demo@4 --wait", "10:25:00"),
            merge,
            sync,
            sync,  # copied when the session was resumed: once
            assistant("m2", "10:45:00", (200, 0, 0, 0)),
            bash_call("t5", "itm sync-main demo@4 --with-changes", "10:50:00"),
            merge,  # the same call, copied when the session was resumed
            bash_call("t6", "~/.local/bin/itm merge demo@4", "11:00:00"),
            bash_call("t7", "itm merges --help; itm sync-mainly", "11:05:00"),  # neither command
            json.dumps({"type": "user", "timestamp": "2026-12-01T11:10:00.000Z", "message": {"content": "ok"}}),
        ], subagent=[assistant("m3", "10:35:00", (0, 0, 0, 100)), assistant("m4", "10:05:00", (0, 0, 0, 100))])
        self.assertEqual(found, {"sync_main": 3, "minutes": 40.0, "tokens": 300,
                                 "session_minutes": 70.0, "session_tokens": 500})

    def test_never_ready(self):
        found = self.catch_up([bash_call("t1", "itm sync-main demo@4", "10:20:00"),
                               assistant("m1", "10:30:00", (5, 0, 0, 0))])
        self.assertEqual(found, {"sync_main": 1, "minutes": None, "tokens": None,
                                 "session_minutes": 10.0, "session_tokens": 5})

    def test_without_a_transcript(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.tmp / "claude")}):
            self.assertIsNone(agents.ClaudeCode().catch_up("s-9"))


def stream(utilization, resets=1767225600):
    return (json.dumps({"type": "system"}) + "\n" + json.dumps({
        "type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"seven_day": {
            "utilization": utilization, "resetsAt": resets}}}}) + "\n").encode("utf-8")


class BudgetTest(unittest.TestCase):
    def claude(self, cap, output=None, error=None):
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if error:
                raise error
            return subprocess.CompletedProcess(command, 0, stdout=output)

        values = {"ITM_AUTOPILOT_WEEKLY_CAP": cap} if cap is not None else {}
        return agents.ClaudeCode(Config(values), run=run), calls

    def test_off_by_default_and_no_call(self):
        claude, calls = self.claude(None)
        self.assertIsNone(claude.budget())
        self.assertEqual(calls, [])

    def test_under_and_over_the_cap(self):
        claude, calls = self.claude("80", stream(0.42))
        allowed, reason = claude.budget()
        self.assertTrue(allowed, reason)
        self.assertEqual(calls[0][calls[0].index("--model") + 1], "haiku")
        claude, _ = self.claude("80%", stream(0.8))
        allowed, reason = claude.budget()
        self.assertFalse(allowed)
        self.assertIn("80%", reason)

    def test_without_the_figure_nothing_launches(self):
        for output, error in ((b"no event here\n", None), (b"", None),
                              (None, OSError("not found")), (None, subprocess.TimeoutExpired("claude", 180))):
            claude, _ = self.claude("80", output, error)
            allowed, reason = claude.budget()
            self.assertFalse(allowed, (output, error))
            self.assertIn("could not be read", reason)

    def test_a_cap_that_is_not_a_percentage(self):
        for value in ("eighty", "0", "120", "-5"):
            claude, calls = self.claude(value)
            with self.assertRaises(ItmError):
                claude.budget()
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
