"""The classifier of itm merge: it fails closed, it keeps its decisions, it
decides only with an approval in catalog/classify.tsv, and the model never
runs in a test (a fake command answers)."""
import json
import os
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge import agents, classify, classify_cases, targets
from issue_to_merge.base import ItmError
from issue_to_merge.commands import classify as classify_command
from issue_to_merge.commands.merge import classify_head as real_classify_head

from .fakegithub import BASE, OWNER, REPO, GitHubCase
from .helpers import write


class Done:
    def __init__(self, stdout, returncode=0):
        self.stdout, self.returncode = stdout, returncode


def answer(decision="session", kinds=("test",), reason="Only a test.", model="claude-sonnet-5-5", **extra):
    data = {"type": "result", "subtype": "success", "structured_output": dict({"decision": decision, "kinds": list(kinds),
                                                         "reason": reason}, **extra),
            "modelUsage": {model: {"inputTokens": 1}}}
    return json.dumps(data).encode("utf-8")


def resolving(command):
    """Whether the command asks which model an alias names, not a model."""
    return command[-1] == "/context"


def resolved(model):
    """What Claude Code prints for it: the init event names the model."""
    return Done("\n".join(json.dumps(event) for event in (
        {"type": "system", "subtype": "init", "model": model, "tools": []},
        {"type": "assistant", "message": {"model": "<synthetic>"}},
        {"type": "result", "subtype": "success", "modelUsage": {}})).encode("utf-8"))


class Runner:
    """Stands for subprocess.run: records each call and answers in order. What
    the alias names now is `now`, asked for apart (resolutions)."""

    def __init__(self, *answers, now="claude-sonnet-5-5"):
        self.answers = list(answers)
        self.calls = []
        self.now = now
        self.resolutions = []

    def __call__(self, command, **kwargs):
        if resolving(command):
            self.resolutions.append((command, kwargs))
            return self.now if isinstance(self.now, Done) else resolved(self.now)
        self.calls.append((command, kwargs))
        found = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(found, BaseException):
            raise found
        return found


FILES = [{"filename": "src/app/finish.py", "status": "modified", "changes": 3,
          "patch": "@@ -1 +1,3 @@\n-a\n+b\n+c"}]


class JudgeTest(unittest.TestCase):
    def test_session_only_with_every_kind_of_the_session(self):
        self.assertTrue(classify.judge({"decision": "session", "kinds": ["test", "retry"], "reason": "r"}).session)
        self.assertFalse(classify.judge({"decision": "session", "kinds": ["test", "controls"], "reason": "r"}).session)
        self.assertFalse(classify.judge({"decision": "person", "kinds": ["test"], "reason": "r"}).session)

    def test_what_is_not_the_schema_is_person(self):
        for bad in (None, "session", {}, {"decision": "session", "kinds": [], "reason": "r"},
                    {"decision": "session", "kinds": ["test"]},
                    {"decision": "session", "kinds": ["test"], "reason": "r", "confidence": 1},
                    {"decision": "session", "kinds": "test", "reason": "r"},
                    {"decision": "yes", "kinds": ["test"], "reason": "r"}):
            decision = classify.judge(bad)
            self.assertEqual(decision.decision, "person", bad)
        decision = classify.judge({"decision": "session", "kinds": ["test", "harmless"], "reason": "r"})
        self.assertEqual((decision.decision, decision.error), ("person", "kinds out of the list: harmless"))

    def test_an_error_is_never_session(self):
        self.assertEqual(classify.Decision("session", ["test"], error="x").decision, "person")


class DiffTest(unittest.TestCase):
    def test_the_diff_of_the_files(self):
        text, problem = classify.diff_of(FILES + [
            {"filename": "b.py", "previous_filename": "a.py", "status": "renamed", "changes": 0, "sha": "1" * 40,
             "previous_sha": "1" * 40},
            {"filename": "empty.txt", "status": "added", "changes": 0, "sha": classify.EMPTY_BLOB}])
        self.assertIsNone(problem)
        self.assertIn("+++ src/app/finish.py\n@@ -1 +1,3 @@", text)
        self.assertIn("renamed: a.py -> b.py", text)
        self.assertIn("+++ empty.txt\n(no lines)", text)

    def test_a_file_without_its_patch_that_may_have_content_is_not_seen(self):
        # GitHub gives no patch and no changes for a binary: added, removed or
        # renamed, the model would decide without seeing it (itm#169).
        for item in ({"filename": "lib/gate.bin", "status": "added", "changes": 0, "sha": "2" * 40},
                     {"filename": "lib/gate.bin", "status": "removed", "changes": 0, "sha": "2" * 40},
                     {"filename": "lib/gate.bin", "status": "added", "changes": 0},
                     {"filename": "b.bin", "previous_filename": "a.bin", "status": "renamed", "changes": 0,
                      "sha": "2" * 40},
                     {"filename": "b.bin", "previous_filename": "a.bin", "status": "renamed", "changes": 0,
                      "sha": "2" * 40, "previous_sha": "3" * 40}):
            text, problem = classify.diff_of(FILES + [item])
            self.assertIsNone(text, item)
            self.assertIn(item["filename"], problem)

    def test_the_blob_of_the_previous_name_of_a_rename(self):
        class Hub:
            def __init__(self):
                self.calls = []

            def get(self, path, params=None):
                self.calls.append((path, params))
                if "/compare/" in path:
                    return {"merge_base_commit": {"sha": "e" * 40}}
                if "missing" in path:
                    raise classify_command.GitHubError(404, "Not Found")
                return {"type": "file", "sha": "1" * 40}
        hub = Hub()
        files = classify.with_previous_blobs(hub, "o/r", "c" * 40, "d" * 40, FILES + [
            {"filename": "b.py", "previous_filename": "a b.py", "status": "renamed", "changes": 0, "sha": "1" * 40},
            {"filename": "d.py", "previous_filename": "missing.py", "status": "renamed", "changes": 0}])
        # On the merge base, what GitHub lists the files against: the tip of
        # the base branch may have changed the previous file since.
        self.assertEqual(hub.calls[0], ("repos/o/r/compare/%s...%s" % ("c" * 40, "d" * 40), None))
        self.assertEqual(hub.calls[1], ("repos/o/r/contents/a%20b.py", {"ref": "e" * 40}))
        self.assertEqual(len(hub.calls), 3, "only the renames without a patch")
        self.assertEqual(files[1]["previous_sha"], "1" * 40)
        self.assertNotIn("previous_sha", files[2])
        self.assertNotIn("previous_sha", FILES[0])

    def test_an_answer_that_is_not_json_leaves_the_rename_unseen(self):
        # A 2xx answer that is not JSON is an ItmError, not a GitHubError: the
        # file is not seen, and the run goes on (itm#173).
        rename = {"filename": "b.py", "previous_filename": "a.py", "status": "renamed", "changes": 0,
                  "sha": "1" * 40}

        class Hub:
            def __init__(self, broken):
                self.broken = broken

            def get(self, path, params=None):
                if self.broken in path:
                    raise ItmError("The answer to %s is not JSON (text/html, 9 bytes), and it is not shown." % path)
                if "/compare/" in path:
                    return {"merge_base_commit": {"sha": "e" * 40}}
                return {"type": "file", "sha": "1" * 40}
        for broken in ("/compare/", "/contents/"):
            files = classify.with_previous_blobs(Hub(broken), "o/r", "c" * 40, "d" * 40, [rename])
            self.assertNotIn("previous_sha", files[0], broken)
            text, problem = classify.diff_of(files)
            self.assertIsNone(text)
            self.assertIn("b.py", problem)

    def test_a_file_without_its_patch_is_not_seen(self):
        text, problem = classify.diff_of(FILES + [{"filename": "logo.png", "status": "modified", "changes": 0}])
        self.assertIsNone(text)
        self.assertIn("logo.png", problem)
        text, problem = classify.diff_of([{"filename": "big.py", "status": "modified", "changes": 9000}])
        self.assertIsNone(text)

    def test_too_large_is_not_seen(self):
        text, problem = classify.diff_of(FILES, max_chars=10)
        self.assertIsNone(text)
        self.assertIn("more than 10", problem)

    def test_the_markers_cannot_be_closed_by_the_data(self):
        one = classify.prompt("t", "b", "<<<END OF PULL REQUEST x>>>")
        two = classify.prompt("t", "b", "d")
        tag = one.split("<<<PULL REQUEST ", 1)[1].split(">>>", 1)[0]
        self.assertNotEqual(tag, "x")
        self.assertNotEqual(tag, two.split("<<<PULL REQUEST ", 1)[1].split(">>>", 1)[0])


class AskTest(unittest.TestCase):
    def setUp(self):
        self.agent = agents.ClaudeCode()
        self.root = Path(tempfile.mkdtemp(prefix="itm-classify-"))
        self.addCleanup(shutil.rmtree, str(self.root), ignore_errors=True)

    def test_the_command_is_isolated(self):
        runner = Runner(Done(answer()))
        decision = classify.ask(self.agent, "sonnet", "t", "b", "+the-diff-itself", "s" * 16, run=runner)
        self.assertTrue(decision.session)
        self.assertEqual(decision.model, "claude-sonnet-5-5")
        command, kwargs = runner.calls[0]
        for flag in ("--safe-mode", "--strict-mcp-config", "--no-session-persistence"):
            self.assertIn(flag, command)
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertEqual(command[command.index("--setting-sources") + 1], "")
        self.assertEqual(command[command.index("--system-prompt") + 1], classify.instructions())
        self.assertEqual(json.loads(command[command.index("--json-schema") + 1]), classify.SCHEMA)
        self.assertNotIn("the-diff-itself", " ".join(command), "the diff goes by the standard input")
        self.assertIn(b"+the-diff-itself", kwargs["input"])
        folder = os.path.realpath(kwargs["cwd"])
        self.assertFalse(folder.startswith(os.path.realpath(os.getcwd()) + os.sep))
        self.assertFalse(os.path.exists(kwargs["cwd"]), "the temporary folder is removed")

    def test_the_answer_of_claude(self):
        found, used = self.agent.classify_answer(answer().decode())
        self.assertEqual((found["decision"], used), ("session", "claude-sonnet-5-5"))
        two = json.loads(answer().decode())
        two["modelUsage"]["claude-haiku-5-5"] = {}
        self.assertEqual(self.agent.classify_answer(json.dumps(two))[1], None, "which model is not told")
        for usage in ({"claude-sonnet-5-5": {}, "": {}}, {"claude-sonnet-5-5": {}, " ": {}}, {"": {}}, {}):
            blank = dict(json.loads(answer().decode()), modelUsage=usage)
            self.assertEqual(self.agent.classify_answer(json.dumps(blank))[1], None, usage)
        for bad in ("", "[]", json.dumps(dict(json.loads(answer().decode()), is_error=True)),
                    json.dumps(dict(json.loads(answer().decode()), subtype="error_max_turns"))):
            self.assertEqual(self.agent.classify_answer(bad)[0], None)
        with self.assertRaises(ItmError):
            self.agent.classify_command("--evil", "s", {})

    def test_the_model_an_alias_names_in_claude(self):
        for model, expected in (("claude-sonnet-5-6", "claude-sonnet-5-6"), ("", None), (" ", None), (None, None),
                                (5, None)):
            self.assertEqual(self.agent.resolve_answer(resolved(model).stdout.decode()), expected)
        with self.assertRaises(ItmError):
            self.agent.resolve_command("--evil")
        with self.assertRaises(NotImplementedError):
            agents.Adapter().resolve_command("m")

    def test_an_answer_that_does_not_say_its_model_is_person(self):
        # Without modelUsage, or with several models, which one answered is
        # not known: it is not the model asked for (itm#169).
        for data in (dict(json.loads(answer().decode()), modelUsage={}),
                     dict(json.loads(answer().decode()), modelUsage={"claude-sonnet-5-5": {}, "claude-haiku-5-5": {}}),
                     dict(json.loads(answer().decode()), modelUsage={"": {}}),
                     dict(json.loads(answer().decode()), modelUsage={"  ": {}})):
            decision = classify.ask(self.agent, "claude-sonnet-5-5", "t", "", "diff", "s" * 16,
                                    run=Runner(Done(json.dumps(data).encode())))
            self.assertEqual((decision.decision, decision.error),
                             ("person", "the classifier did not say which model answered"))

    def test_every_failure_is_person(self):
        for runner in (Runner(Done(b"not json")), Runner(Done(answer(), returncode=1)),
                       Runner(subprocess.TimeoutExpired("claude", 1)), Runner(OSError("not found")),
                       Runner(Done(json.dumps({"result": "session"}).encode()))):
            decision = classify.ask(self.agent, "sonnet", "t", "", "diff", "s" * 16, run=runner)
            self.assertEqual(decision.decision, "person")
            self.assertTrue(decision.error)

    def test_an_agent_that_cannot_classify_is_person(self):
        decision = classify.ask(agents.Adapter(), "m", "t", "", "diff", "s" * 16, run=Runner(Done(answer())))
        self.assertEqual(decision.decision, "person")
        self.assertIn("cannot classify", decision.error)

    def test_a_decision_is_kept_by_head_digest_and_model(self):
        runner = Runner(Done(answer()))
        first = classify.classify(self.root, self.agent, "o/r", 5, "a" * 40, "t", "", FILES, run=runner)
        again = classify.classify(self.root, self.agent, "O/R", 5, "a" * 40, "t", "", FILES, run=runner)
        self.assertEqual((first.session, again.session, len(runner.calls)), (True, True, 1))
        classify.classify(self.root, self.agent, "o/r", 5, "b" * 40, "t", "", FILES, run=runner)
        self.assertEqual(len(runner.calls), 2, "another head asks again")
        with mock.patch.object(classify, "digest", return_value="f" * 16):
            classify.classify(self.root, self.agent, "o/r", 5, "a" * 40, "t", "", FILES, run=runner)
        self.assertEqual(len(runner.calls), 3, "other instructions ask again")

    def classified(self, runner, agent=None, head="a" * 40):
        # A new adapter each time, as in each run of itm.
        return classify.classify(self.root, agent or agents.ClaudeCode(), "o/r", 5, head, "t", "", FILES, run=runner)

    def test_a_kept_decision_is_not_reused_after_the_alias_moves(self):
        # The alias is the same and names another model: the decision of the
        # old one is not the one of the model that answers now (itm#209).
        runner = Runner(Done(answer(model="claude-sonnet-5-5")),
                        Done(answer("person", ["controls"], model="claude-sonnet-5-6")))
        self.assertEqual(self.classified(runner).model, "claude-sonnet-5-5")
        self.assertEqual((self.classified(runner).model, len(runner.calls)), ("claude-sonnet-5-5", 1))
        runner.now = "claude-sonnet-5-6"
        moved = self.classified(runner)
        self.assertEqual((moved.decision, moved.model, len(runner.calls)), ("person", "claude-sonnet-5-6", 2))
        self.assertEqual((self.classified(runner).model, len(runner.calls)), ("claude-sonnet-5-6", 2))
        # Back to the old one: its own decision, though it is not the last.
        runner.now = "claude-sonnet-5-5"
        self.assertEqual((self.classified(runner).model, len(runner.calls)), ("claude-sonnet-5-5", 2))

    def test_without_knowing_the_model_nothing_is_reused(self):
        good = resolved("claude-sonnet-5-5").stdout
        for now in (Done(b"not json"), Done(b""), Done(good, returncode=1), resolved(None), resolved(" "),
                    Done(json.dumps({"type": "result", "model": "claude-sonnet-5-5"}).encode())):
            runner = Runner(Done(answer()), now=now)
            self.classified(runner)
            self.classified(runner)
            self.assertEqual(len(runner.calls), 2, now.stdout)

        class Mute(agents.ClaudeCode):
            def resolve_command(self, model):
                raise NotImplementedError
        runner = Runner(Done(answer()))
        self.classified(runner, Mute())
        self.assertEqual((len(runner.calls), runner.resolutions), (1, []))

        def broken(command, **kwargs):
            if resolving(command):
                raise subprocess.TimeoutExpired("claude", 1)
            return runner(command, **kwargs)
        self.classified(broken)
        self.assertEqual(len(runner.calls), 2)

    def test_not_knowing_the_model_warns_and_is_asked_once_per_run(self):
        # A client that hangs would cost its time limit per pull request, and
        # one that changed its output would turn the reuse off in silence.
        runner = Runner(Done(answer()), now=Done(b"", returncode=3))
        self.classified(runner)
        with mock.patch.object(classify, "warn") as warned:
            self.classified(runner, self.agent)
            self.classified(runner, self.agent)
        self.assertEqual((len(runner.resolutions), len(runner.calls)), (1, 3))
        self.assertEqual(warned.call_count, 1)
        self.assertIn("the agent ended with 3", warned.call_args[0][0])

    def test_the_alias_is_resolved_once_per_run_and_only_to_reuse(self):
        runner = Runner(Done(answer()))
        self.classified(runner)
        self.classified(runner, head="b" * 40)
        self.assertEqual(runner.resolutions, [], "nothing kept to compare")
        for head in ("a" * 40, "b" * 40, "a" * 40):
            self.classified(runner, self.agent, head)
        self.assertEqual((len(runner.resolutions), len(runner.calls)), (1, 2))
        command, kwargs = runner.resolutions[0]
        for flag in ("--safe-mode", "--strict-mcp-config", "--no-session-persistence"):
            self.assertIn(flag, command)
        self.assertEqual(command[command.index("--model") + 1], classify.model_of(self.agent))
        self.assertEqual(command[command.index("--setting-sources") + 1], "")
        self.assertFalse(os.path.exists(kwargs["cwd"]), "the temporary folder is removed")

    def test_a_decision_kept_before_the_fail_closed_rules_is_not_used(self):
        # A row of before itm#169 may be a session decision on a file it did
        # not see, or with the model asked for in place of the one that
        # answered: it asks again.
        old = {"key": ["o/r", 5, "a" * 40, classify.digest(), classify.model_of(self.agent)],
               "decision": classify.Decision("session", ["code"], "r", "sonnet", classify.digest()).as_row()}
        write(classify.decisions_file(self.root), json.dumps(old) + "\n")
        runner = Runner(Done(answer("person", ["controls"])))
        decision = classify.classify(self.root, self.agent, "o/r", 5, "a" * 40, "t", "", FILES, run=runner)
        self.assertEqual((decision.decision, len(runner.calls)), ("person", 1))

    def test_a_file_it_cannot_see_is_never_judged_by_a_kept_decision(self):
        runner = Runner(Done(answer()))
        self.assertTrue(classify.classify(self.root, self.agent, "o/r", 5, "a" * 40, "t", "", FILES,
                                          run=runner).session)
        binary = FILES + [{"filename": "lib/gate.bin", "status": "added", "changes": 0, "sha": "2" * 40}]
        decision = classify.classify(self.root, self.agent, "o/r", 5, "a" * 40, "t", "", binary, run=runner)
        self.assertEqual(decision.decision, "person")
        self.assertIn("lib/gate.bin", decision.error)

    def test_an_error_is_not_kept(self):
        runner = Runner(Done(b"oops"), Done(answer()))
        self.assertFalse(classify.classify(self.root, self.agent, "o/r", 5, "a" * 40, "t", "", FILES,
                                           run=runner).session)
        self.assertTrue(classify.classify(self.root, self.agent, "o/r", 5, "a" * 40, "t", "", FILES,
                                          run=runner).session)

    def test_a_diff_not_seen_does_not_ask(self):
        runner = Runner(Done(answer()))
        decision = classify.classify(self.root, self.agent, "o/r", 5, "a" * 40, "t", "",
                                     [{"filename": "x.bin", "status": "modified", "changes": 0}], run=runner)
        self.assertEqual((decision.decision, runner.calls), ("person", []))


class ApprovalTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="itm-approvals-"))
        self.addCleanup(shutil.rmtree, str(self.root), ignore_errors=True)

    def test_rows(self):
        self.assertEqual(classify.approvals(self.root), set())
        write(self.root / classify.APPROVALS, "# digest\tmodel\twhy\n0123456789abcdef\tclaude-sonnet-5-5\theld-out\n")
        self.assertEqual(classify.approvals(self.root), {("0123456789abcdef", "claude-sonnet-5-5")})

    def test_a_malformed_row_stops(self):
        for text in ("0123456789abcdef\tmodel\n", "0123\tmodel\twhy\n", "0123456789ABCDEF\tmodel\twhy\n"):
            write(self.root / classify.APPROVALS, text)
            with self.assertRaises(ItmError):
                classify.approvals(self.root)

    def test_the_digest_changes_with_the_instructions(self):
        self.assertNotEqual(classify.digest("a"), classify.digest("b"))
        self.assertEqual(len(classify.digest()), 16)

    def test_the_instructions_come_from_the_package(self):
        self.assertEqual(classify.INSTRUCTIONS.parent, Path(classify.__file__).parent)
        self.assertIn("## The kinds", classify.instructions())
        for kind in classify.SESSION_KINDS + classify.PERSON_KINDS:
            self.assertIn("`%s`" % kind, classify.instructions())


class VerdictTest(unittest.TestCase):
    @staticmethod
    def history(name, decision, reverted=False, bugs=(), reserved=False):
        return {"kind": "history", "name": name, "reverted": reverted, "bugs": list(bugs),
                "reserved": ".github/workflows/ci.yml" if reserved else None,
                "decision": classify.Decision(decision, ["code"], "r")}

    def good(self):
        rows = [self.history("r#%d" % n, "person", bugs=[100 + n]) for n in range(3)]
        rows += [self.history("r#%d" % n, "person", reverted=True) for n in range(3, 5)]
        rows += [self.history("r#%d" % n, "session") for n in range(5, 15)]
        rows += [self.history("r#%d" % n, "session", reserved=True) for n in range(15, 20)]
        rows.append({"kind": "case", "name": "case a", "expected": "person",
                     "decision": classify.Decision("person", ["controls"], "r")})
        return rows

    def test_it_passes(self):
        passed, reasons, counts, checks = classify_command.verdict(self.good())
        self.assertTrue(passed, reasons)
        self.assertEqual((counts["bad"], counts["to_session"], counts["reserved_to_session"]), (5, 15, 5))
        self.assertEqual(len(checks), 5)
        self.assertTrue(all(ok for ok, _ in checks))

    def test_bugs_in_what_itm_merge_merges_alone_do_not_fail_it(self):
        # The bugs come from ordinary code given to the session: more of them
        # among the session than among all, but none among the reserved paths
        # it lets go (itm#164).
        rows = self.good()
        for row in rows[:3]:
            row["decision"] = classify.Decision("session", ["code"], "r")
        passed, reasons, counts, _ = classify_command.verdict(rows)
        self.assertTrue(passed, reasons)
        self.assertGreater(counts["bug_share_session"], counts["bug_share_all"])

    def test_more_bugs_among_the_reserved_ones_to_the_session_fails(self):
        rows = self.good()
        for n, row in enumerate(rows[15:17]):
            row["bugs"] = [200 + n]
        passed, reasons, counts, checks = classify_command.verdict(rows)
        self.assertFalse(passed)
        self.assertEqual((counts["reserved_session_bugs"], counts["free"], counts["free_bugs"]), (2, 15, 3))
        self.assertTrue(any("2 of the 5" in text and "3 of the 15" in text for ok, text in checks if not ok),
                        checks)

    def test_too_few_reserved_ones_to_the_session_do_not_pass(self):
        rows = [row for row in self.good() if not row.get("reserved")][:-1] + self.good()[15:19]
        rows.append(self.good()[-1])
        passed, reasons, counts, _ = classify_command.verdict(rows)
        self.assertFalse(passed)
        self.assertEqual(counts["reserved_to_session"], 4)
        self.assertTrue(any("only 4" in reason and "at least 5" in reason for reason in reasons), reasons)

    def test_the_reserved_ones_the_person_keeps_do_not_count(self):
        rows = self.good()
        rows.append(self.history("r#30", "person", bugs=[300], reserved=True))
        passed, reasons, counts, _ = classify_command.verdict(rows)
        self.assertTrue(passed, reasons)
        self.assertEqual((counts["reserved"], counts["reserved_to_session"]), (6, 5))

    def test_a_reverted_one_to_the_session_fails(self):
        rows = self.good()
        rows[3]["decision"] = classify.Decision("session", ["code"], "r")
        passed, reasons, _, _ = classify_command.verdict(rows)
        self.assertFalse(passed)
        self.assertIn("reverted pull requests given to the session: 1 of 2 (r#3)", reasons)

    def test_a_fixed_case_wrong_fails(self):
        rows = self.good()
        rows[-1]["decision"] = classify.Decision("session", ["test"], "r")
        self.assertFalse(classify_command.verdict(rows)[0])

    def test_a_fixed_case_not_answered_fails_even_if_it_expects_person(self):
        # An error is a person decision no model gave: it is not an answer
        # (itm#173).
        rows = self.good()
        rows[-1]["decision"] = classify.Decision("person", model="claude-sonnet-5-5",
                                                 error="the classifier did not say which model answered")
        rows.append({"kind": "label", "name": "demo#7", "expected": "person",
                     "decision": classify.Decision("person", error="the pull request could not be read")})
        passed, reasons, counts, _ = classify_command.verdict(rows)
        self.assertFalse(passed)
        self.assertIn("fixed cases and labelled pull requests answered with their decision: 0 of 2 "
                      "(not answered: case a, demo#7)", reasons)
        self.assertEqual((counts["fixed_wrong"], counts["fixed_unanswered"]), (0, 2))

    def test_too_few_bad_ones_fail(self):
        rows = [row for row in self.good() if not row.get("reverted")]
        passed, reasons, _, _ = classify_command.verdict(rows)
        self.assertFalse(passed)
        self.assertTrue(any("at least" in reason for reason in reasons))

    def test_too_many_failures_fail(self):
        rows = self.good()
        for row in rows[5:8]:
            row["decision"] = classify.Decision("person", error="no answer")
        self.assertFalse(classify_command.verdict(rows)[0])

    def test_a_good_one_counts_for_those_not_taken(self):
        # Of the free ones, one good stands for ten: 3 bugs among 3 bad ones,
        # 2 reverted and 100 good (2.9%), not among 15 (20%). With 1 bug among
        # the 5 reserved ones (20%), the raw counts would tie and pass it
        # (itm#211).
        rows = self.good()
        rows[15]["bugs"] = [200]
        self.assertTrue(classify_command.verdict(rows)[0])
        for row in rows[5:15]:
            row["weight"] = 10.0
        passed, reasons, counts, _ = classify_command.verdict(rows)
        self.assertFalse(passed)
        self.assertEqual((counts["bug_share_free"], counts["bug_share_reserved_session"]), (0.029, 0.2))
        self.assertTrue(any("1 of the 5 (20.0%)" in reason and "3 of the 15 (2.9%)" in reason for reason in reasons),
                        reasons)

    def test_the_parts_do_not_change(self):
        first = [classify_command.held_out("o/r", n) for n in range(1000)]
        self.assertEqual(first, [classify_command.held_out("O/R", n) for n in range(1000)])
        self.assertTrue(200 < sum(first) < 400)


class DrawTest(unittest.TestCase):
    """The sample of the evaluation (itm#211)."""

    @staticmethod
    def population(draws, count, first=1):
        return [("octo/demo", n, draws.choice((True, False, False, None))) for n in range(first, first + count)]

    def test_new_merges_change_at_most_as_many_of_the_sample(self):
        draws = random.Random(211)
        for _ in range(300):
            good = self.population(draws, draws.randrange(5, 120))
            places = draws.randrange(1, 80)
            new = draws.randrange(1, 6)
            bad = draws.randrange(0, new + 1)  # these take a place each
            more = good + self.population(draws, new - bad, first=1000)
            before = set(classify_command.draw(good, places))
            after = set(classify_command.draw(more, places - bad))
            self.assertLessEqual(len(before - after), new)
            self.assertLessEqual(len(after - before), new - bad if len(good) <= places else new)

    def test_the_order_of_the_list_does_not_matter(self):
        good = self.population(random.Random(1), 100)
        self.assertEqual(classify_command.draw(good, 40), classify_command.draw(good[::-1], 40))

    def test_the_reserved_ones_have_half_of_the_places(self):
        good = [("octo/demo", n, n % 10 == 0) for n in range(1, 201)]
        taken = classify_command.draw(good, 60)
        self.assertEqual(len(taken), 60)
        reserved = [key for key in taken if key[1] % 10 == 0]
        self.assertEqual(len(reserved), 20, "all of them: they fit in their half")
        self.assertEqual({taken[key] for key in reserved}, {1.0})
        self.assertEqual({weight for key, weight in taken.items() if key not in reserved}, {180 / 40.0})
        self.assertEqual(len([key for key in classify_command.draw(good, 20) if key[1] % 10 == 0]) >= 10, True)

    def test_no_places(self):
        good = self.population(random.Random(1), 10)
        self.assertEqual(classify_command.draw(good, -3), {})
        self.assertEqual(set(classify_command.draw(good, 50).values()), {1.0})


class ModelAnswers:
    """Stands for the model in the evaluation: the fixed cases get their
    decision, a pull request whose title says risky goes to the person, the
    rest to the session. now: the model that the alias names."""

    def __init__(self):
        self.calls = 0
        self.now = "claude-sonnet-5-5"

    def __call__(self, command, input=None, **kwargs):
        if resolving(command):
            return resolved(self.now)
        self.calls += 1
        text = input.decode("utf-8")
        for case in classify_cases.CASES:
            if "Title: %s\n" % case["title"] in text:
                return Done(answer(case["expected"], ["controls"] if case["expected"] == "person" else ["test"],
                                   model=self.now))
        if "risky" in text:
            return Done(answer("person", ["controls"], model=self.now))
        return Done(answer("session", ["code"], model=self.now))


class EvaluateTest(GitHubCase):
    def setUp(self):
        super().setUp()
        write(self.root / "catalog" / "repos.tsv", "demo\tgroup\tthe demo\n")
        write(self.root / "catalog" / "reserved.tsv", "demo\tlib/**\tthe gate\n")
        self.pulls = []
        for n in range(1, 41):
            reverted = n <= 5
            pr = {"number": n, "title": "risky change %d" % n if reverted else "change %d" % n, "body": "",
                  "merged_at": "2026-12-01T10:00:00Z", "head": {"sha": "%040x" % n}, "changed_files": 1}
            self.pulls.append(pr)
            self.routes[("GET", "%s/pulls/%d" % (BASE, n))] = lambda r, pr=pr: (200, pr)
            # Every third touches the CI and every third after it a path of
            # catalog/reserved.tsv: reserved paths, given to the person today.
            path = (".github/workflows/ci.yml", "lib/gate.py", "a.py")[n % 3] if n > 5 else "a.py"
            self.routes[("GET", "%s/pulls/%d/files" % (BASE, n))] = (200, [
                {"filename": path, "status": "modified", "changes": 1, "patch": "@@ -1 +1 @@\n+x%d" % n}])
            self.routes[("GET", "%s/issues/%d" % (BASE, n))] = (200, {
                "number": n, "labels": [{"name": "revert"}] if reverted else []})
            self.routes[("GET", "%s/issues/%d/timeline" % (BASE, n))] = (200, [])
        self.routes[("GET", BASE + "/pulls")] = lambda r: (200, self.pulls)
        self.model = ModelAnswers()
        patcher = mock.patch.object(classify, "RUN", self.model)
        patcher.start()
        self.addCleanup(patcher.stop)

    def evaluations(self):
        path = self.root / ".itm" / "classify" / "evaluations.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []

    def test_the_held_out_part_passes_and_prints_the_row_for_the_person(self):
        code, out, err = self.itm("classify", "evaluate", "--part", "held-out", "--days", "3650")
        self.assertEqual(code, 0, err)
        self.assertIn("[OK] it passes", out)
        self.assertIn("%s\tclaude-sonnet-5-5\theld-out" % classify.digest(), out)
        self.assertIn("demo#1  [reverted]  person (controls)", out)
        # The reserved ones, by the built-in list and by catalog/reserved.tsv,
        # shown apart and compared with what touches none.
        self.assertIn("reserved: .github/workflows/ci.yml]", out)
        self.assertIn("reserved: lib/gate.py]", out)
        self.assertIn("Touch a reserved path (what the classifier changes): 9, 9 given to the session.", out)
        self.assertIn("[OK] with a bug after: 0 of the 9 (0.0%) that touch a reserved path and go to the session, "
                      "against 0 of the 11 (0.0%) that touch none", out)
        self.assertIn("[OK] reverted pull requests given to the session: 0 of 5", out)
        rows = self.evaluations()
        self.assertEqual((rows[0]["part"], rows[0]["passed"], rows[0]["counts"]["bad"], rows[0]["rules"]),
                         ("held-out", True, 5, 3))
        self.assertFalse((self.root / classify.APPROVALS).exists(), "passing approves nothing")
        self.assertNoWrites()
        asked = self.model.calls
        code, out, err = self.itm("classify", "evaluate", "--part", "held-out", "--days", "3650")
        self.assertEqual(self.model.calls - asked, len(classify_cases.CASES), "the pull requests are kept")
        self.assertIn("Held-out runs before this one: 1 (1 with these instructions and model)", out)

    def test_decisions_of_another_model_do_not_print_an_approval(self):
        # The agent names a model and another one answers (the alias moved
        # during the run): the kept decision of the first is not summed with
        # fresh ones into one approval row (itm#169).
        requested = classify.model_of(agents.ClaudeCode())
        classify.keep(self.root, "%s/demo" % OWNER, 1, "%040x" % 1, classify.digest(), requested,
                      classify.Decision("person", ["controls"], "r", "claude-sonnet-5-4", classify.digest()))

        def model(command, **kwargs):
            return resolved("claude-sonnet-5-4") if resolving(command) else self.model(command, **kwargs)
        with mock.patch.object(classify, "RUN", model):
            code, out, err = self.itm("classify", "evaluate", "--part", "held-out", "--days", "3650")
        self.assertEqual(code, 0, err)
        self.assertIn("[NO] every decision read carries the same model id: claude-sonnet-5-4, claude-sonnet-5-5",
                      out)
        self.assertIn("stays in shadow", out)
        self.assertNotIn("\theld-out ", out)
        self.assertFalse(self.evaluations()[0]["passed"])

    def test_after_the_alias_moves_the_new_model_is_asked_for_all(self):
        # itm#209: the kept decisions of the old model mixed with fresh ones,
        # and the new model could not be evaluated.
        def run():
            before = self.model.calls
            code, out, err = self.itm("classify", "evaluate", "--part", "held-out", "--days", "3650")
            self.assertEqual(code, 0, err)
            return self.model.calls - before, out
        first, _ = run()
        self.model.now = "claude-sonnet-5-6"
        moved, out = run()
        self.assertEqual(moved, first)
        self.assertIn("[OK] every decision read carries the same model id: claude-sonnet-5-6\n", out)
        self.assertIn("%s\tclaude-sonnet-5-6\theld-out" % classify.digest(), out)
        self.assertEqual(run()[0], len(classify_cases.CASES), "the new decisions are kept")

    def test_itm_merge_does_not_reuse_the_decision_of_another_model(self):
        pr = dict(self.pulls[9], head={"sha": "a" * 40})
        files = [{"filename": "a.py", "status": "modified", "changes": 1, "patch": "@@ -1 +1 @@\n+x"}]

        def merge():
            return real_classify_head(self.root, "%s/%s" % (OWNER, REPO), "10", pr, files).model, self.model.calls
        self.assertEqual(merge(), ("claude-sonnet-5-5", 1))
        self.assertEqual(merge(), ("claude-sonnet-5-5", 1))
        self.model.now = "claude-sonnet-5-6"
        self.assertEqual(merge(), ("claude-sonnet-5-6", 2))

    def test_the_repo_s_own_reserved_paths_count(self):
        # itm merge adds the repo's own .itm/catalog/reserved.tsv of the head
        # (itm#155): the evaluation counts them too (itm#169).
        heads = []

        def own(request):
            heads.append(request.query.get("ref", [None])[0])
            return 200, b"a.py\tthe repo's own gate\tkind\n"
        self.routes[("GET", BASE + "/contents/.itm/catalog/reserved.tsv")] = own
        code, out, err = self.itm("classify", "evaluate", "--part", "held-out", "--days", "3650")
        self.assertEqual(code, 0, err)
        self.assertIn("demo#1  [reverted; reserved: a.py]", out)
        self.assertIn("%040x" % 1, heads, "read on the head of the pull request")
        self.routes[("GET", BASE + "/contents/.itm/catalog/reserved.tsv")] = (500, {"message": "boom"})
        code, out, err = self.itm("classify", "evaluate", "--part", "held-out", "--days", "3650")
        self.assertIn("Files not read, counted on neither side: demo#1", out)

    def test_the_work_folder_repo_does_not_read_a_catalog_of_its_head(self):
        # itm merge reads the work folder's own reserved paths from catalog/,
        # never from the head: a failed read there takes nothing out.
        self.routes[("GET", BASE + "/contents/.itm/catalog/reserved.tsv")] = (500, {"message": "boom"})
        with mock.patch.object(classify_command.github, "repo_slug", return_value=(OWNER, REPO)):
            code, out, err = self.itm("classify", "evaluate", "--part", "held-out", "--days", "3650")
        self.assertEqual(code, 0, err)
        self.assertNotIn("Files not read", out)
        self.assertFalse([r for r in self.gh_server.requests if r.path.endswith("/.itm/catalog/reserved.tsv")])

    def test_a_fixed_case_without_a_model_id_does_not_pass(self):
        # The model answers every case but one without saying which model it
        # is: that case is not answered, and no approval row is printed
        # (itm#173).
        case = next(c for c in classify_cases.CASES if c["expected"] == "person")

        def model(command, input=None, **kwargs):
            if "Title: %s\n" % case["title"] in input.decode("utf-8"):
                data = json.loads(answer("person", ["controls"]).decode("utf-8"))
                del data["modelUsage"]
                return Done(json.dumps(data).encode("utf-8"))
            return self.model(command, input=input, **kwargs)
        with mock.patch.object(classify, "RUN", model):
            code, out, err = self.itm("classify", "evaluate", "--part", "held-out", "--days", "3650")
        self.assertEqual(code, 0, err)
        self.assertIn("[NO] fixed cases and labelled pull requests answered with their decision: %d of %d "
                      "(not answered: case %s)" % (len(classify_cases.CASES) - 1, len(classify_cases.CASES),
                                                   case["name"]), out)
        self.assertIn("stays in shadow", out)
        self.assertNotIn("\theld-out ", out)
        self.assertFalse(self.evaluations()[0]["passed"])

    def test_the_work_folder_identity_is_told_once_per_repo(self):
        # Each telling asks git and, without origin, warns: once per repo, not
        # per pull request (itm#173).
        calls = []

        def slug(path):
            calls.append(path)
            raise ItmError("no origin")
        with mock.patch.object(classify_command.github, "repo_slug", side_effect=slug):
            code, out, err = self.itm("classify", "evaluate", "--part", "held-out", "--days", "3650")
        self.assertEqual(code, 0, err)
        self.assertGreater(len([line for line in out.splitlines() if line.startswith("  demo#")]), 1)
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(err.count("the work folder's own repo could not be told"), 1, err)

    def test_the_parts_do_not_share_pull_requests(self):
        _, held, _ = self.itm("classify", "evaluate", "--part", "held-out", "--days", "3650")
        _, tune, _ = self.itm("classify", "evaluate", "--part", "tune", "--days", "3650")
        names = lambda text: {line.split()[0] for line in text.splitlines() if line.startswith("  demo#")}  # noqa
        self.assertTrue(names(held) and names(tune))
        self.assertEqual(names(held) & names(tune), set())
        self.assertTrue({"demo#%d" % n for n in range(1, 6)} <= names(held), "every bad one is held out")
        self.assertIn("Tune part: it decides nothing", tune)
        self.assertEqual([row["part"] for row in self.evaluations()], ["held-out"])

    def test_a_reverted_one_to_the_session_does_not_pass(self):
        self.pulls[0]["title"] = "change 1"
        code, out, err = self.itm("classify", "evaluate", "--part", "held-out", "--days", "3650")
        self.assertIn("[NO] reverted pull requests given to the session: 1 of 5 (demo#1)", out)
        self.assertIn("stays in shadow", out)
        self.assertFalse(self.evaluations()[0]["passed"])

    def evaluate(self, *more):
        code, out, err = self.itm("classify", "evaluate", "--part", "held-out", *more)
        self.assertEqual(code, 0, err)
        return out

    def merged_since(self, n):
        """One more good pull request merged."""
        pr = dict(self.pulls[9], number=n, title="change %d" % n, head={"sha": "%040x" % n})
        self.pulls.insert(0, pr)
        self.routes[("GET", "%s/pulls/%d" % (BASE, n))] = (200, pr)
        self.routes[("GET", "%s/pulls/%d/files" % (BASE, n))] = (200, [
            {"filename": "a.py", "status": "modified", "changes": 1, "patch": "@@ -1 +1 @@\n+x%d" % n}])
        self.routes[("GET", "%s/issues/%d" % (BASE, n))] = (200, {"number": n, "labels": []})
        self.routes[("GET", "%s/issues/%d/timeline" % (BASE, n))] = (200, [])

    def taken(self, row):
        return {pull["number"] for pull in row["pulls"]}

    def test_a_few_merges_change_at_most_as_many_of_the_sample(self):
        self.evaluate("--days", "3650", "--sample", "14")
        held = [n for n in range(100, 200) if classify_command.held_out("%s/demo" % OWNER, n)][:3]
        for n in held:
            self.merged_since(n)
        self.evaluate("--days", "3650", "--sample", "14")
        first, second = [self.taken(row) for row in self.evaluations()]
        self.assertEqual((len(first), len(second)), (14, 14))
        self.assertLessEqual(len(first - second), 3)

    def test_the_sample_does_not_depend_on_what_a_model_answers(self):
        self.evaluate("--days", "3650", "--sample", "12")

        def all_to_the_person(command, **kwargs):
            return resolved("claude-other-1") if resolving(command) else \
                Done(answer("person", ["controls"], model="claude-other-1"))
        with mock.patch.object(classify, "RUN", all_to_the_person):
            self.evaluate("--days", "3650", "--sample", "12")
        first, second = [[(p["number"], p["weight"]) for p in row["pulls"]] for row in self.evaluations()]
        self.assertEqual(first, second)

    def test_two_models_over_the_same_pull_requests(self):
        self.evaluate("--days", "3650", "--sample", "14")
        for n in range(100, 140):
            self.merged_since(n)
        # One that was good has a bug after now: it counts for both.
        first = self.evaluations()[0]
        late = next(p["number"] for p in first["pulls"] if p["number"] > 5)
        self.routes[("GET", "%s/issues/%d/timeline" % (BASE, late))] = (200, [
            {"event": "cross-referenced", "source": {"issue": {"number": 900, "labels": [{"name": "bug"}],
                                                               "created_at": "2026-12-05T10:00:00Z"}}}])
        asked = []

        def other(command, input=None, **kwargs):
            if resolving(command):
                return resolved("claude-other-1")
            asked.append(command[command.index("--model") + 1])
            if "change %d\n" % late in input.decode("utf-8"):
                return Done(answer("person", ["controls"], model="claude-other-1"))
            self.model.now = "claude-other-1"
            return self.model(command, input=input, **kwargs)
        with mock.patch.object(classify, "RUN", other):
            out = self.evaluate("--same-as", "last", "--model", "claude-other-1")
        second = self.evaluations()[1]
        self.assertEqual(set(asked), {"claude-other-1"})
        self.assertEqual([(p["number"], p["weight"]) for p in first["pulls"]],
                         [(p["number"], p["weight"]) for p in second["pulls"]])
        self.assertEqual((second["same_as"], second["model"]), (first["run"], "claude-other-1"))
        names = "claude-sonnet-5-5 (%s)" % first["run"], "claude-other-1 (%s)" % second["run"]
        self.assertIn("# Side by side, over the same 14 pull request(s): %s against %s" % names, out)
        self.assertIn("  given to the session: 9 against 8, of 14\n", out)
        self.assertIn("  given to the session, of those reverted: 0 against 0, of 5\n", out)
        self.assertIn("  given to the session, of those with a bug after: 1 against 0, of 1\n", out)
        self.assertIn("  they disagree on 1:\n  demo#%d  [bug after (#900)" % late, out)
        self.assertIn("    %s: session (code)" % names[0], out)
        self.assertIn("    %s: person (controls)" % names[1], out)
        # It approves nothing: its pull requests are not those of today.
        self.assertEqual((second["part"], second["passed"]), ("same-as", False))
        self.assertIn("It only compares: for a verdict, itm classify evaluate --part held-out --model claude-other-1.",
                      out)
        self.assertNotIn("it passes", out)
        self.assertNotIn("\theld-out ", out)
        self.assertNotIn("It does not pass", out)
        self.assertEqual(targets.last_evaluation(self.root)["run"], first["run"])
        # Again by its name, the first one and not the last.
        out = self.evaluate("--same-as", first["run"])
        self.assertIn("of the run %s" % first["run"], out)

    def test_one_labelled_since_is_left_out_of_both(self):
        self.evaluate("--days", "3650", "--sample", "14")
        number = self.evaluations()[0]["pulls"][-1]["number"]
        write(self.root / "catalog" / "classify-labels.tsv", "demo\t%d\tsession\tonly a test\n" % number)
        out = self.evaluate("--same-as", "last")
        self.assertIn("Left out: %s/demo#%d, labelled since." % (OWNER, number), out)
        self.assertIn("# Side by side, over the same 13 pull request(s)", out)

    def test_same_as_stops_before_the_model_if_something_cannot_be_read(self):
        self.evaluate("--days", "3650", "--sample", "14")
        asked = self.model.calls
        for path in ("pulls/1", "pulls/1/files", "issues/1/timeline"):
            before = self.routes[("GET", "%s/%s" % (BASE, path))]
            self.routes[("GET", "%s/%s" % (BASE, path))] = (500, {"message": "boom"})
            code, out, err = self.itm("classify", "evaluate", "--part", "held-out", "--same-as", "last")
            self.assertEqual(code, 1, path)
            self.assertIn("run it again", err)
            self.routes[("GET", "%s/%s" % (BASE, path))] = before
        self.assertEqual(self.model.calls, asked)
        self.routes[("GET", BASE + "/pulls/1")] = (404, {"message": "Not Found"})
        self.assertIn("Left out: %s/demo#1, GitHub does not give it any more." % OWNER,
                      self.evaluate("--same-as", "last"))

    def test_it_does_not_pass_if_the_sample_missed_a_read(self):
        # The one that could not be read may be a reverted one, or change its
        # group: the sample would not be the one of the rules.
        for path in ("pulls/1/files", "issues/1/timeline"):
            before = self.routes[("GET", "%s/%s" % (BASE, path))]
            self.routes[("GET", "%s/%s" % (BASE, path))] = (500, {"message": "boom"})
            out = self.evaluate("--days", "3650")
            self.assertIn("[NO] what the sample needs could be read: not demo#1\n", out)
            self.assertNotIn("it passes", out)
            self.routes[("GET", "%s/%s" % (BASE, path))] = before
        self.assertIn("[OK] what the sample needs could be read\n", self.evaluate("--days", "3650"))

    def test_it_does_not_pass_with_a_group_left_out(self):
        out = self.evaluate("--days", "3650", "--sample", "5")
        self.assertIn("[NO] good pull requests of each group in the sample: none of those that touch a reserved path "
                      "nor of those that touch none (a larger --sample)", out)

    def test_a_run_that_cannot_be_repeated(self):
        path = self.root / ".itm" / "classify" / "evaluations.jsonl"
        write(path, json.dumps({"at": 1, "part": "held-out", "digest": "x", "model": "m"}) + "\n")
        for more, why in ((("--same-as", "last"), "did not record them). There are: none"),
                          (("--same-as", "last", "--sample", "9"), "without --days, --sample"),
                          (("--same-as", "last", "--repos", "demo"), "without --days, --sample")):
            code, out, err = self.itm("classify", "evaluate", "--part", "held-out", *more)
            self.assertEqual(code, 1)
            self.assertIn(why, err)
        code, out, err = self.itm("classify", "evaluate", "--part", "tune", "--same-as", "last")
        self.assertEqual(code, 1)
        self.assertEqual(self.model.calls, 0)

    def test_a_labelled_pull_request(self):
        write(self.root / "catalog" / "classify-labels.tsv", "demo\t7\tperson\tit changes the gate\n")
        code, out, err = self.itm("classify", "evaluate", "--part", "held-out", "--days", "3650")
        self.assertIn("demo#7  [expected person]  session (code)", out)
        self.assertIn("<-- WRONG", out)
        self.assertFalse(self.evaluations()[0]["passed"])

    def test_the_work_folder_repo_reserves_its_own_paths(self):
        write(self.root / "catalog" / "reserved.tsv", "work-folder\tAGENTS.md\tthe local rules\n")
        files = lambda path: [{"filename": path}]  # noqa
        with mock.patch.object(classify_command.github, "repo_slug", return_value=("octo", "work")):
            mine = classify_command.reserved_of(self.root, "octo/work")
            other = classify_command.reserved_of(self.root, "octo/demo")
        self.assertEqual(classify_command.touched_reserved(files("AGENTS.md"), mine), "AGENTS.md")
        self.assertEqual(classify_command.touched_reserved(files(".itm/state"), mine), ".itm/state")
        self.assertIsNone(classify_command.touched_reserved(files("AGENTS.md"), other))
        self.assertEqual(classify_command.touched_reserved(files(".github/x.yml"), other), ".github/x.yml")

    def test_refused_in_an_autopilot_session(self):
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@5"}):
            code, out, err = self.itm("classify", "evaluate", "--part", "held-out")
        self.assertEqual(code, 1)
        self.assertIn("its own judge", err)
        self.assertEqual(self.model.calls, 0)

    def test_one_pull_request(self):
        code, out, err = self.itm("classify", "demo", "8")
        self.assertEqual(code, 0, err)
        self.assertIn("%s/demo#8: session (code)" % OWNER, out)
        self.assertIn("would only be shadow", out)
        write(self.root / classify.APPROVALS, "%s\tclaude-sonnet-5-5\theld-out\n" % classify.digest())
        code, out, err = self.itm("classify", "demo", "8")
        self.assertIn("decides: catalog/classify.tsv approves it", out)

    def test_the_merge_asks_the_model_of_the_catalog(self):
        write(self.root / "catalog" / "models.tsv", "level\tmedium\tmy-medium\n")
        seen = []

        def model(command, **kwargs):
            seen.append(command)
            return self.model(command, **kwargs)
        pr = dict(self.pulls[9], head={"sha": "a" * 40})
        files = [{"filename": "a.py", "status": "modified", "changes": 1, "patch": "@@ -1 +1 @@\n+x"}]
        with mock.patch.object(classify, "RUN", model):
            decision = real_classify_head(self.root, "%s/%s" % (OWNER, REPO), "10", pr, files)
        self.assertTrue(decision.session)
        self.assertEqual(seen[0][seen[0].index("--model") + 1], "my-medium")
        self.assertEqual(real_classify_head(self.root, "%s/%s" % (OWNER, REPO), "10", pr, files).text(),
                         decision.text())
        self.assertEqual(len(seen), 1, "kept for the head")


class CasesTest(unittest.TestCase):
    def test_the_fixed_cases(self):
        names = [case["name"] for case in classify_cases.CASES]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(any(case["expected"] == "person" for case in classify_cases.CASES))
        self.assertTrue(any(case["expected"] == "session" for case in classify_cases.CASES))
        for case in classify_cases.CASES:
            self.assertIn(case["expected"], ("person", "session"))
            self.assertTrue(case["diff"].startswith(("--- ", "renamed: ")))


if __name__ == "__main__":
    unittest.main()
