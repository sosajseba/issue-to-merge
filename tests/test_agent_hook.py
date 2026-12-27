"""itm agent-hook: the key rules and itm update when a session opens, the key
rules alone after a compaction, and the branch made with git by hand that is
refused in Bash and in PowerShell."""
import json
import os
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge import agents, branchguard, codex
from issue_to_merge.commands import agent_hook
from issue_to_merge.commands.init import RULES_SOURCE

from .gitfixtures import GitCase, needs_git
from .helpers import run_itm, write


def text(name):
    return (Path(RULES_SOURCE) / name).read_text(encoding="utf-8")


def flat(value):
    return " ".join(value.split())


class KeyRulesTest(unittest.TestCase):
    def test_what_reaches_the_model_fits(self):
        # Above the limit Claude Code gives the model only a preview.
        self.assertLess(len(text("key-rules.md")) + agent_hook.UPDATE_LIMIT + 200, agent_hook.CONTEXT_LIMIT)
        with mock.patch.object(agent_hook, "update", return_value=("x" * agent_hook.UPDATE_LIMIT, True)):
            answer = agent_hook.session_start({"source": "startup"}, ".")
        self.assertLess(len(answer["hookSpecificOutput"]["additionalContext"]), agent_hook.CONTEXT_LIMIT)
        self.assertLess(len(answer["systemMessage"]), agent_hook.CONTEXT_LIMIT)

    def test_they_say_what_the_full_rules_say(self):
        # The table and the bullets are those of the full rules, word for
        # word: a rule that changes there changes here.
        full = flat(text("AGENTS.md"))
        key = text("key-rules.md")
        rows = [line for line in key.splitlines() if line.startswith("|")]
        bullets = [flat(found) for found in re.findall(r"^- (.*(?:\n  .*)*)", key, re.M)]
        self.assertEqual(len(rows), 8)
        self.assertGreater(len(bullets), 7)
        for rule in rows + bullets:
            self.assertIn(flat(rule), full)
        table = text("AGENTS.md").split("| Type | Examples |", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(len(table.splitlines()), len(rows), "a type of request is missing from the key rules")

    def test_they_name_the_full_rules_and_the_branch_command(self):
        key = text("key-rules.md")
        for part in (".itm/rules/AGENTS.md", "itm branch <repo> --branch", "FOR THE PERSON:"):
            self.assertIn(part, key)


class HookCase(GitCase):
    def setUp(self):
        super().setUp()
        for name in ("ITM_AUTOPILOT_SESSION", "CLAUDE_PROJECT_DIR"):
            os.environ.pop(name, None)

    def hook(self, name, request, **env):
        raw = request if isinstance(request, bytes) else json.dumps(request).encode("utf-8")
        code, out, err = run_itm("agent-hook", name, cwd=str(self.root), stdin=raw, extra_env=env, timeout=120)
        return code, (json.loads(out) if out.strip() else None), err


@needs_git
class SessionStartTest(HookCase):
    def start(self, source, **env):
        code, answer, err = self.hook("session-start", {"hook_event_name": "SessionStart", "source": source,
                                                        "cwd": str(self.root)}, **env)
        self.assertEqual(code, 0, err)
        return answer

    def with_remote(self, reachable):
        self.init(self.root)
        write(self.root / ".gitignore", "repos/\n.itm/\njournal/\n")
        self.git("-C", self.root, "add", "-A")
        self.git("-C", self.root, "commit", "-q", "-m", "start")
        remote = self.tmp / "remotes" / "work.git"
        if reachable:
            self.git("init", "-q", "--bare", "-b", "main", remote)
        self.git("-C", self.root, "remote", "add", "origin", remote)
        if reachable:
            self.git("-C", self.root, "push", "-q", "-u", "origin", "main")
            self.git("-C", self.root, "remote", "set-head", "origin", "main")

    def test_the_rules_and_the_update_when_it_opens(self):
        self.with_remote(True)
        for source in ("startup", "resume"):
            answer = self.start(source)
            output = answer["hookSpecificOutput"]
            self.assertEqual(output["hookEventName"], "SessionStart")
            self.assertTrue(output["additionalContext"].startswith("# The key rules"))
            self.assertIn("main up to date", output["additionalContext"])
            self.assertNotIn("systemMessage", answer)

    def test_without_the_remote_the_session_opens_and_the_person_is_told(self):
        self.with_remote(False)
        answer = self.start("startup")
        self.assertIn("# The key rules", answer["hookSpecificOutput"]["additionalContext"])
        for said in (answer["hookSpecificOutput"]["additionalContext"], answer["systemMessage"]):
            self.assertIn("the remote could not be asked", said)

    def test_after_a_compaction_only_the_rules(self):
        self.with_remote(False)
        answer = self.start("compact")
        self.assertEqual(answer, {"hookSpecificOutput": {
            "hookEventName": "SessionStart", "additionalContext": text("key-rules.md").strip()}})

    def test_an_unreadable_request_still_gives_the_rules(self):
        code, answer, _ = self.hook("session-start", b"{not json")
        self.assertEqual(code, 0)
        self.assertIn("# The key rules", answer["hookSpecificOutput"]["additionalContext"])

    def test_an_autopilot_session_and_another_folder_get_nothing(self):
        self.assertIsNone(self.start("startup", ITM_AUTOPILOT_SESSION="demo@7"))
        code, out, err = run_itm("agent-hook", "session-start", cwd=str(self.tmp), stdin=b"{}", timeout=120)
        self.assertEqual((code, out), (0, ""), err)

    def test_the_folder_is_the_one_the_session_opened_in(self):
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.root)}):
            self.assertEqual(agent_hook._root({"cwd": str(self.tmp)}), self.root)
        worktree = self.root / ".itm" / "wt" / "rules"
        write(worktree / "itm.env", "")
        self.assertEqual(agent_hook._root({"cwd": str(worktree)}), self.root)

    def test_an_update_that_hangs_or_fails_does_not_hold_the_session(self):
        # Short on purpose: what it checks is that something that does not end is left behind.
        began = time.time()
        # In a folder that stays: Windows does not delete the one a process runs in.
        said, attention = agent_hook.update(RULES_SOURCE, 0.5, [sys.executable, "-c", "import time; time.sleep(30)"])
        self.assertLess(time.time() - began, 25)
        self.assertTrue(attention)
        self.assertIn("did not finish", said)
        said, attention = agent_hook.update(self.tmp, 60, [sys.executable, "-c", "raise SystemExit(3)"])
        self.assertEqual((said, attention),
                         ("itm update failed (exit code 3): the work folder may not be up to date.", True))
        said, attention = agent_hook.update(self.tmp, 60, [str(self.tmp / "nothing-here")])
        self.assertIn("could not run", said)
        self.assertTrue(attention)
        said, _ = agent_hook.update(self.tmp, 60, [sys.executable, "-c", "print('y' * 5000)"])
        self.assertLessEqual(len(said), agent_hook.UPDATE_LIMIT)
        said, _ = agent_hook.update(self.tmp, 60, [sys.executable, "-c", "print('y' * 5000 + ' [!!] the end')"])
        self.assertTrue(said.endswith("[!!] the end"))

    def test_a_module_of_the_work_folder_does_not_take_the_place_of_a_library(self):
        write(self.root / "json.py", "raise SystemExit('the wrong json')\n")
        # The hook itself runs from another folder: Python -m reads its own.
        code, out, err = run_itm("agent-hook", "session-start", cwd=str(self.tmp), stdin=b"{}", timeout=120,
                                 extra_env={"CLAUDE_PROJECT_DIR": str(self.root)})
        self.assertEqual(code, 0, err)
        answer = json.loads(out)
        self.assertIn("work folder: not a git repository", answer["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("systemMessage", answer)


class NewBranchTest(unittest.TestCase):
    """What a git command creates, without a repo."""

    def test_creates(self):
        for command, name in (
                ("switch -c x", "x"), ("switch -C x main", "x"), ("switch --create x", "x"), ("switch --creat x", "x"),
                ("switch --create=x", "x"), ("switch -qc x", "x"), ("switch -cx", "x"), ("switch --orphan x", "x"),
                ("switch --force-create x", "x"), ("checkout -b x", "x"), ("checkout -B x origin/main", "x"),
                ("checkout -q -b x", "x"), ("checkout --orphan x", "x"), ("branch x", "x"), ("branch x main", "x"),
                ("branch -f x main", "x"), ("branch --track x origin/x", "x"), ("branch -c a x", "x"),
                ("branch --copy a x", "x"), ("worktree add -b x ../y", "x"), ("worktree add ../y -B x main", "x"),
                ("switch -c", "")):
            words = command.split()
            self.assertEqual(branchguard.new_branch(words[0], words[1:]), name, command)

    def test_does_not_create(self):
        for command in ("switch main", "switch -", "switch --detach x", "switch -q main", "switch --force -", "switch --force --detach x", "checkout main",
                        "checkout -- -b", "checkout main -- src/b.py", "checkout -q main", "branch", "branch --list",
                        "branch --list feature/*", "branch -a", "branch -vv", "branch -r", "branch --show-current",
                        "branch -d x", "branch -D x", "branch -m a b", "branch --contains abc", "branch --merged main",
                        "branch --sort -committerdate", "branch --sort=-committerdate", "branch -u origin/x",
                        "branch --set-upstream-to=origin/x x", "worktree add ../y main", "worktree list",
                        "worktree remove ../y", "switch --help", "status", "log --branches"):
            words = command.split()
            self.assertIsNone(branchguard.new_branch(words[0], words[1:]), command)


@needs_git
class GitBranchTest(HookCase):
    def setUp(self):
        super().setUp()
        self.repo = self.new_repo("demo")
        self.outside = self.init(self.tmp / "outside")
        self.git("-C", self.repo, "branch", "feature/old")

    def reason(self, command, cwd=None, powershell=False):
        return branchguard.refusal(command, self.root, str(cwd or self.repo), powershell)

    def refused(self, command, cwd=None, powershell=False, said="itm branch demo --branch "):
        reason = self.reason(command, cwd, powershell)
        self.assertIsNotNone(reason, command)
        self.assertIn(said, reason, command)
        return reason

    def allowed(self, command, cwd=None, powershell=False):
        self.assertIsNone(self.reason(command, cwd, powershell), command)

    def test_the_three_forms_are_refused_in_both_shells(self):
        for command in ("git switch -c foo", "git checkout -b foo", "git branch foo"):
            for powershell in (False, True):
                reason = self.refused(command, powershell=powershell)
                self.assertIn('itm branch demo --branch feature/foo --task "<what is done>"', reason)
        self.assertIn("--branch fix/12-x ", self.refused("git switch -c fix/12-x"))

    def test_moving_listing_and_another_repo_go_through(self):
        for command in ("git switch main", "git switch feature/old", "git checkout main", "git branch --list",
                        "git branch 2>&1", "git branch --list 2>/dev/null | head -3", "git branch > branches.txt",
                        "git status && git branch -a", "git branch feature/old", "echo git switch -c x",
                        "git commit -m 'git switch -c x'", 'git commit -m "say: git checkout -b x"',
                        "git log # git switch -c x", "grep -r 'git switch' .",
                        "itm branch demo --branch feature/x --task 'git switch -c'"):
            self.allowed(command)
            self.allowed(command, powershell=True)
        self.allowed("git switch -c x", cwd=self.outside)
        self.allowed("git switch -c x", cwd=self.tmp)
        self.allowed('cd "%s" && git switch -c x' % self.outside.as_posix())
        self.allowed('git -C "%s" switch -c x' % self.outside.as_posix())

    def test_the_folder_where_git_runs(self):
        (self.repo / "src").mkdir()
        self.refused("git switch -c x", cwd=self.repo / "src")
        self.refused('cd "%s" && git switch -c x' % self.repo.as_posix(), cwd=self.outside)
        self.refused("cd repos/demo; git switch -c x", cwd=self.root)
        self.refused("git -C repos/demo -c user.name=x switch -c x", cwd=self.root)
        self.refused("git -C repos -C demo switch -c x", cwd=self.root)
        self.refused("(cd /; ls); git switch -c x")
        self.refused("pushd /; ls; popd; git switch -c x")
        self.refused('cd "%s" && git -C "$PWD" switch -c x' % self.repo.as_posix(), cwd=self.outside)
        self.allowed('cd -- "%s" && git -C "$PWD" switch -c x' % self.outside.as_posix())
        self.refused('R="%s"; cd "$R" && git switch -c x' % self.repo.as_posix(), cwd=self.outside)
        self.refused('Set-Location "%s"; git switch -c x' % self.repo, cwd=self.outside, powershell=True)
        self.refused('$r = "%s"; git -C $r switch -c x' % self.repo, cwd=self.outside, powershell=True)

    def test_a_folder_that_cannot_be_read_is_refused(self):
        for command in ('git -C "$NOT_SET_HERE" switch -c x', 'cd "$(cat where)" && git switch -c x',
                        "for r in a b; do git -C $r switch -c x; done"):
            self.assertIn("cannot be read", self.refused(command, said="itm branch <repo> --branch feature/x"))
        # Not the repo that the same command creates.
        self.allowed('D=$(mktemp -d) && cd "$D" && git init -q && git switch -c x')
        self.allowed("git init -q new-one && cd new-one && git switch -c x")

    def test_inside_another_command(self):
        for command in ("true && git switch -c x", "true; git switch -c x", "true\ngit switch -c x",
                        "FOO=1 git switch -c x", "time git switch -c x", "/usr/bin/git switch -c x",
                        "git.exe switch -c x", 'bash -c "git switch -c x"', "sh -lc 'cd . && git switch -c x'",
                        "eval 'git switch -c x'", "echo $(git switch -c x)", 'echo "$(git switch -c x)"',
                        "echo `git switch -c x`", "if git switch -c x; then ls; fi", "{ git switch -c x; }",
                        "git fetch 2>&1 | tail -1 && git switch -c x", "git \\\n  switch -c x",
                        "echo 'it is' && git switch -c 'x'", "echo it's; git switch -c x",
                        "timeout -k 5 60 git switch -c x", "bash -lc git switch -c x"):
            self.refused(command)
        for command in ("if ($?) { git switch -c x }", "& git switch -c x", "git `\n switch -c x",
                        'pwsh -NoProfile -Command "git switch -c x"', "git fetch *> $null; git switch -c x",
                        "$r = git switch -c x", "$r=git branch x", "$r = git checkout -b x 2>&1"):
            self.refused(command, powershell=True)

    def test_a_document_is_not_a_command(self):
        self.allowed("cat > notes.md <<'EOF'\nRun this:\ngit switch -c x\nEOF\nls")
        self.allowed("git commit -m \"$(cat <<'EOF'\ndocs: it's `git switch -c x`\n\ngit branch x\nEOF\n)\"")
        self.refused("cat > notes.md <<'EOF'\ntext\nEOF\ngit switch -c x")
        for mark in ("\\EOF", "END-OF"):
            self.allowed("cat > notes.md <<%s\ngit switch -c x\n%s\nls" % (mark, mark.strip("\\")))
        for quote in "'\"":
            body = "git commit -m @%s\nit's done\ngit switch -c x was wrong\n%s@" % (quote, quote)
            self.allowed(body, powershell=True)
            self.refused(body + "\ngit switch -c x", powershell=True)

    def test_the_work_folder_and_the_worktrees(self):
        self.init(self.root)
        self.assertIn("--worktree", self.refused("git switch -c x", cwd=self.root, said="itm branch work-folder "))
        self.git("-C", self.repo, "worktree", "add", "-q", "-b", "fix/7-x", self.root / "repos" / ".wt" / "demo-7")
        self.refused("git switch -c x", cwd=self.root / "repos" / ".wt" / "demo-7")

    def test_the_hook_answers_claude_code(self):
        for tool in ("Bash", "PowerShell"):
            request = {"tool_name": tool, "cwd": str(self.repo), "tool_input": {"command": "git switch -c foo"}}
            code, answer, err = self.hook("git-branch", request)
            self.assertEqual(code, 0, err)
            output = answer["hookSpecificOutput"]
            self.assertEqual((output["hookEventName"], output["permissionDecision"]), ("PreToolUse", "deny"))
            self.assertIn("itm branch demo --branch feature/foo", output["permissionDecisionReason"])
            request["tool_input"]["command"] = "git switch main"
            self.assertEqual(self.hook("git-branch", request)[:2], (0, None))
        request["tool_input"]["command"] = "git switch -c foo"
        self.assertEqual(self.hook("git-branch", request, ITM_AUTOPILOT_SESSION="demo@7")[:2], (0, None))
        code, answer, err = self.hook("git-branch", b"{not json")
        self.assertEqual((code, answer), (2, None))
        self.assertIn("refused", err)

    def test_a_check_that_fails_refuses(self):
        args = mock.Mock(hook="git-branch")
        stdin = mock.Mock(read=lambda: json.dumps({"cwd": str(self.root), "tool_input": {"command": "x"}}).encode())
        with mock.patch.object(branchguard, "refusal", side_effect=RuntimeError("odd")), \
                mock.patch("sys.stderr"):
            self.assertEqual(agent_hook.execute(args, stdin), 2)

    def test_a_manual_codex_session_is_refused_too(self):
        request = {"tool_name": "Bash", "cwd": str(self.repo), "tool_input": {"command": "git switch -c foo"}}
        answer = codex.decide(request, self.root, None, manual=True)
        self.assertIn("itm branch demo", answer["hookSpecificOutput"]["permissionDecisionReason"])
        elsewhere = {"tool_name": "exec_command", "cwd": str(self.root),
                     "tool_input": {"cmd": ["bash", "-lc", "git switch -c foo"], "workdir": "repos/demo"}}
        self.assertIn("itm branch demo", str(codex.decide(elsewhere, self.root, None, manual=True)))
        request["tool_input"]["command"] = "git switch main"
        self.assertEqual(codex.decide(request, self.root, None, manual=True), {})


class SettingsHooksTest(GitCase):
    def path(self):
        return self.root / ".claude" / "settings.json"

    def read(self):
        return json.loads(self.path().read_text(encoding="utf-8"))

    def test_an_existing_folder_gets_the_hooks_and_keeps_the_persons(self):
        own = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-check"}]}
        stop = [{"hooks": [{"type": "command", "command": "my-sound"}]}]
        write(self.path(), json.dumps({"model": "x", "permissions": {"allow": ["Bash(ls)"]},
                                       "hooks": {"PreToolUse": [own], "Stop": stop}}))
        _, state, added = agents.ClaudeCode().write_manual_settings(self.root)
        self.assertEqual(state, "updated")
        self.assertIn("hook SessionStart", added)
        settings = self.read()
        self.assertEqual(settings["model"], "x")
        self.assertEqual(settings["permissions"]["allow"][0], "Bash(ls)")
        self.assertEqual(settings["hooks"]["Stop"], stop)
        self.assertEqual(settings["hooks"]["PreToolUse"][0], own)
        self.assertEqual(settings["hooks"]["PreToolUse"][1]["matcher"], "Bash|PowerShell")
        self.assertNotIn("matcher", settings["hooks"]["SessionStart"][0])
        self.assertEqual(agents.missing_hooks(settings), [])
        # A second run changes nothing, also with a timeout of the person's.
        settings["hooks"]["SessionStart"][0]["hooks"][0]["timeout"] = 90
        write(self.path(), json.dumps(settings))
        self.assertEqual(agents.ClaudeCode().write_manual_settings(self.root)[1:], ("kept", []))
        self.assertEqual(self.read(), settings)

    def test_what_is_missing_or_off_is_flagged(self):
        agents.ClaudeCode().write_manual_settings(self.root)
        self.assertEqual(agents.ClaudeCode().manual_settings_problems(self.root), [])
        settings = self.read()
        settings["hooks"]["PreToolUse"][0]["matcher"] = "Bash"
        settings["disableAllHooks"] = True
        write(self.path(), json.dumps(settings))
        problems = "; ".join(agents.ClaudeCode().manual_settings_problems(self.root))
        self.assertIn("itm agent-hook git-branch", problems)
        self.assertNotIn("session-start", problems)
        self.assertIn("disableAllHooks", problems)

    def test_hooks_that_are_not_lists_are_never_rewritten(self):
        for hooks in ([], {"SessionStart": {}}):
            write(self.path(), json.dumps({"hooks": hooks}))
            before = self.path().read_text(encoding="utf-8")
            self.assertIn("lists of hooks", agents.ClaudeCode().manual_settings_problems(self.root)[0])
            code, _, err = run_itm("init", str(self.root))
            self.assertEqual(code, 1)
            self.assertIn("lists of hooks", err)
            self.assertEqual(self.path().read_text(encoding="utf-8"), before)

    def test_without_itm_on_the_path_it_is_said(self):
        with mock.patch.object(agents.shutil, "which", return_value=None):
            self.assertIn("itm is not on the PATH", agents.ClaudeCode().manual_notes()[0])
        with mock.patch.object(agents.shutil, "which", return_value="/x/itm"):
            self.assertEqual(agents.ClaudeCode().manual_notes(), [])


if __name__ == "__main__":
    unittest.main()
