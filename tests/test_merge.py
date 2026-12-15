"""itm merge against a fake GitHub: a scenario where every control passes,
and one test per control that breaks it and shows the refusal (nothing is
merged). Also the reading of workflow path filters, the documentation-only
exemption, and the commit itm push recorded in a real clone."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge.base import ItmError
from issue_to_merge.commands import merge
from issue_to_merge.commands import mutate
from issue_to_merge.commands.merge import load_mutations, load_reserved, path_pattern, pr_filters, reserved_paths

from .fakegithub import BASE, HEAD, MAIN_SHA, ME, OWNER, REPO, GitHubCase
from .gitfixtures import needs_git
from .helpers import write

WORKFLOW = ".github/workflows/test.yml"
ON_EVERY_PR = "name: test\non:\n  pull_request:\n  push:\n    branches: [main]\n"


class PathsTest(unittest.TestCase):
    def reserved(self, *paths):
        return [p for p, _ in reserved_paths([{"filename": p} for p in paths])]

    def test_what_the_person_merges(self):
        stopped = [".github/workflows/ci.yml", "infra/main.tf", "x/deploy/app.yaml", "net.tfvars", ".claude/settings.json",
                   "docs/CODEOWNERS", ".env", "web/.env.local", "certs/site.pem", "id_ed25519", ".npmrc",
                   "chart/values-prod.yaml", "config/secrets/app.txt", "credentials.json", "client_secret",
                   "secret.yaml"]
        self.assertEqual(self.reserved(*stopped), stopped)

    def test_a_line_break_in_a_name_does_not_hide_it(self):
        self.assertEqual(self.reserved("notes\nsecret.yaml", "a\n.github/x"), ["notes\nsecret.yaml"])

    def test_code_that_handles_secrets_passes(self):
        self.assertEqual(self.reserved("src/secrets.ts", "pkg/reveal_secret_test.go", "README.md", "src/app.py"), [])

    def test_the_previous_path_of_a_rename_counts(self):
        found = reserved_paths([{"filename": "notes/readme.txt", "previous_filename": ".github/CODEOWNERS"}])
        self.assertEqual([p for p, _ in found], [".github/CODEOWNERS"])


class MutationsCatalogTest(unittest.TestCase):
    """catalog/mutations.tsv: the repos whose pull requests need mutations."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-mutations-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)

    def catalog(self, *lines):
        write(self.tmp / "catalog" / "mutations.tsv", "".join(line + "\n" for line in lines))

    def test_without_the_file_nothing_is_required(self):
        self.assertIsNone(load_mutations(self.tmp, ["demo"]))

    def test_the_repo_by_any_of_its_names_and_only_it(self):
        self.catalog("# repo\treason", "", "Demo\tthe tests must bite")
        self.assertEqual(load_mutations(self.tmp, ["other", None, "demo"]),
                         "the tests must bite, in catalog/mutations.tsv:3")
        self.assertIsNone(load_mutations(self.tmp, ["other"]))

    def test_a_malformed_row_of_the_repo_fails(self):
        for row in ("demo", "demo\t", "demo\treason\textra"):
            self.catalog("other\tfine", row)
            with self.assertRaisesRegex(ItmError, "catalog/mutations.tsv:2: two columns", msg=repr(row)):
                load_mutations(self.tmp, ["demo"])
            self.assertEqual(load_mutations(self.tmp, ["other"]), "fine, in catalog/mutations.tsv:1", repr(row))

    def test_a_row_whose_repo_cannot_be_told_fails_for_every_repo(self):
        for row in ("octo-org/demo\treason", "demo.git\treason", "..\treason", "\treason"):
            self.catalog(row)
            with self.assertRaisesRegex(ItmError, "catalog/mutations.tsv:1", msg=repr(row)):
                load_mutations(self.tmp, ["other"])

    def test_a_file_that_cannot_be_read(self):
        (self.tmp / "catalog" / "mutations.tsv").mkdir(parents=True)
        with self.assertRaisesRegex(ItmError, "cannot be read"):
            load_mutations(self.tmp, ["demo"])

    def test_a_catalog_folder_that_is_a_file(self):
        write(self.tmp / "catalog", "not a folder")
        with self.assertRaisesRegex(ItmError, "cannot be read"):
            load_mutations(self.tmp, ["demo"])

    def test_the_key_is_the_one_itm_mutate_records(self):
        self.assertEqual(merge.MUTATED_KEY, mutate.CONFIG_KEY)


class ReservedCatalogTest(unittest.TestCase):
    """catalog/reserved.tsv: the paths a work folder reserves per repo."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-reserved-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)

    def catalog(self, *lines):
        write(self.tmp / "catalog" / "reserved.tsv", "".join(line + "\n" for line in lines))

    def stopped(self, names, *paths):
        extra = load_reserved(self.tmp, names)
        return [p for p, _ in reserved_paths([{"filename": p} for p in paths], extra)]

    def test_without_the_file_nothing_more_is_reserved(self):
        self.assertEqual(load_reserved(self.tmp, [REPO]), [])

    def test_the_paths_of_the_repo_and_only_of_it(self):
        self.catalog("# repo\tpattern\treason", "", "demo\tsrc/gate.py\tthe gate", "other\tsrc/app.py\tthe app")
        self.assertEqual(self.stopped([REPO], "src/gate.py", "src/app.py"), ["src/gate.py"])
        self.assertEqual(self.stopped(["other"], "src/gate.py", "src/app.py"), ["src/app.py"])
        self.assertEqual(self.stopped(["third"], "src/gate.py", "src/app.py"), [])

    def test_patterns_from_the_root_with_case_ignored(self):
        self.catalog("Demo\tsrc/*.py\tcode", "demo\t**/gate/**\tgates", "demo\ttools\ttools")
        paths = ["SRC/App.py", "a/b/gate/x.txt", "tools/deep/run.sh", "lib/src/app.py", "gate.txt", "my-tools/x",
                 "docs/tools.txt"]
        self.assertEqual(self.stopped([REPO], *paths), paths[:3])

    def test_everything_under_a_folder_reserves_the_folder_too(self):
        # A submodule is listed by its folder.
        self.catalog("demo\tvendor/gate/**\tthe gate")
        self.assertEqual(self.stopped([REPO], "vendor/gate", "vendor/gate/a.py", "vendor/gates"),
                         ["vendor/gate", "vendor/gate/a.py"])

    def test_a_catalog_folder_that_is_a_file(self):
        write(self.tmp / "catalog", "")
        with self.assertRaisesRegex(ItmError, "cannot be read"):
            load_reserved(self.tmp, [REPO])

    def test_a_link_that_points_nowhere(self):
        for link in ("catalog/reserved.tsv", "catalog"):
            root = self.tmp / link.replace("/", "-")
            (root / link).parent.mkdir(parents=True)
            try:
                os.symlink(str(self.tmp / "missing"), str(root / link))
            except (OSError, NotImplementedError):
                self.skipTest("this system does not create symbolic links")
            with self.assertRaisesRegex(ItmError, "cannot be read", msg=link):
                load_reserved(root, [REPO])

    def test_a_catalog_that_cannot_be_looked_at(self):
        with mock.patch("os.lstat", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(ItmError, "cannot be read"):
                load_reserved(self.tmp, [REPO])

    def test_the_previous_path_of_a_rename_counts(self):
        self.catalog("demo\tsrc/gate.py\tthe gate")
        found = reserved_paths([{"filename": "src/other.py", "previous_filename": "src/gate.py"}],
                               load_reserved(self.tmp, [REPO]))
        self.assertEqual(found, [("src/gate.py", "a path reserved in catalog/reserved.tsv (the gate)")])

    def test_a_byte_order_mark_is_not_part_of_the_first_line(self):
        self.catalog("\ufeff# comment", "demo\tgate.py\tthe gate")
        self.assertEqual(self.stopped([REPO], "gate.py"), ["gate.py"])

    def test_a_malformed_row_of_the_repo_fails(self):
        for row in ("demo", "demo\tsrc/x", "demo\tsrc/x\t", "demo\t\treason", "demo\tsrc/x\treason\textra",
                    "demo\t!src/x\treason", "demo\tsrc/[ab]\treason", "demo\tsrc\\x\treason",
                    "demo\t/src/x\treason", "demo\tsrc/\treason", "demo\t./src\treason",
                    "demo\tsrc/../x\treason", "demo\tsrc//x\treason", "demo\tsrc/*.jsx?\treason",
                    "demo\t\"src/x\"\treason", "demo\t'src/x'\treason"):
            self.catalog("# head", row)
            with self.assertRaisesRegex(ItmError, "catalog/reserved.tsv:2", msg=repr(row)):
                load_reserved(self.tmp, [REPO])
            self.assertEqual(load_reserved(self.tmp, ["other"]), [], repr(row))

    def test_a_row_whose_repo_cannot_be_told_fails_for_every_repo(self):
        for row in ("demo src/x reason", "demo,src/x,reason", "octo-org/demo\tsrc/x\treason", "\tsrc/x\treason",
                    "..\tsrc/x\treason", "demo.git\tsrc/x\treason"):
            self.catalog(row)
            with self.assertRaisesRegex(ItmError, "catalog/reserved.tsv:1", msg=repr(row)):
                load_reserved(self.tmp, ["other"])

    def test_a_file_that_cannot_be_read(self):
        (self.tmp / "catalog" / "reserved.tsv").mkdir(parents=True)
        with self.assertRaisesRegex(ItmError, "cannot be read"):
            load_reserved(self.tmp, [REPO])

    def test_a_file_that_is_not_utf8(self):
        write(self.tmp / "catalog" / "reserved.tsv", "")
        (self.tmp / "catalog" / "reserved.tsv").write_bytes(b"demo\tgate\t\xff\n")
        with self.assertRaisesRegex(ItmError, "cannot be read"):
            load_reserved(self.tmp, [REPO])


class FiltersTest(unittest.TestCase):
    def test_paths_of_the_pull_request_trigger(self):
        text = "on:\n  push:\n  pull_request:\n    branches: [main]\n    paths:\n      - 'src/**'\n      - \"*.py\"  # code\n"
        self.assertEqual(pr_filters(text), ["src/**", "*.py"])

    def test_what_cannot_be_read_is_none(self):
        for text in ("on:\n  pull_request:\n", "on:\n  pull_request: # all\n", "on:\n  pull_request: {}\n",
                     "on:\n  pull_request:\n    paths-ignore:\n      - docs/**\n",
                     "on:\n  pull_request:\n    paths: [src/**]\n",
                     "on:\n  - pull_request\n  - push\n",
                     "on: [push, pull_request]\n"):
            self.assertIsNone(pr_filters(text), text)

    def test_a_workflow_that_does_not_run_on_pull_requests(self):
        self.assertEqual(pr_filters("on:\n  push:\n    branches: [main]\n"), [])

    def test_patterns(self):
        self.assertTrue(path_pattern("src/**").search("src/a/b.py"))
        self.assertTrue(path_pattern("**/*.md").search("README.md"))
        self.assertFalse(path_pattern("*.py").search("src/a.py"))
        for pattern in ("!docs/**", "src/[ab].py", "{a,b}", "a\\b", ""):
            self.assertIsNone(path_pattern(pattern), pattern)


class MergeCase(GitHubCase):
    """Every control passes; each test breaks one."""

    def setUp(self):
        super().setUp()
        self.repo = {"default_branch": "main", "full_name": "%s/%s" % (OWNER, REPO), "allow_merge_commit": True}
        self.pr = {"number": 5, "title": "Fix a thing", "state": "open", "draft": False, "user": {"login": ME},
                   "head": {"sha": HEAD, "ref": "fix/5-thing", "repo": {"full_name": "%s/%s" % (OWNER, REPO)}},
                   "base": {"ref": "main"}, "changed_files": 1, "mergeable": True, "merged": False,
                   "html_url": "https://github.example.invalid/pull/5"}
        self.files = [{"filename": "src/app.py", "status": "modified", "patch": "@@ -1 +1 @@\n-x = 1\n+x = 2"}]
        self.workflows = [{"id": 1, "name": "test", "path": WORKFLOW, "state": "active"}]
        self.workflow_text = ON_EVERY_PR
        self.other_workflows = {}
        self.runs = [{"id": 50, "workflow_id": 1, "name": "test", "event": "pull_request", "status": "completed",
                      "conclusion": "success", "run_attempt": 1}]
        self.behind = 0
        r = self.routes
        r[("GET", BASE)] = lambda q: (200, self.repo)
        r[("GET", BASE + "/pulls/5")] = lambda q: (200, self.pr)
        r[("GET", "/user")] = (200, {"login": ME})
        r[("GET", BASE + "/pulls/5/files")] = lambda q: (200, self.files)
        r[("GET", BASE + "/actions/workflows")] = lambda q: (200, {"total_count": 1, "workflows": self.workflows})
        r[("GET", BASE + "/contents/" + WORKFLOW)] = lambda q: (200, self.workflow_text.encode("utf-8"))
        for name in ("lint.yml", "e2e.yml"):
            path = BASE + "/contents/.github/workflows/" + name
            r[("GET", path)] = lambda q, name=name: (
                (200, self.other_workflows[name].encode("utf-8")) if name in self.other_workflows
                else (404, {"message": "Not Found"}))
        r[("GET", BASE + "/actions/runs")] = lambda q: (200, {"total_count": 1, "workflow_runs": self.runs})
        r[("GET", BASE + "/compare/main...%s" % HEAD)] = lambda q: (200, {"behind_by": self.behind})

        def put(request):
            self.pr = dict(self.pr, merged=True, state="closed", merge_commit_sha=MAIN_SHA)
            return 200, {"merged": True}

        r[("PUT", BASE + "/pulls/5/merge")] = put
        self.lines = []
        self.merge_options = {}

    def reserve(self, *lines):
        write(self.tmp / "work" / "catalog" / "reserved.tsv", "".join(line + "\n" for line in lines))

    def merge(self, pushed=HEAD, dry_run=False):
        return merge.merge(self.gh_server.client(), OWNER, REPO, "5", pushed, self.tmp / "work", dry_run=dry_run,
                           sleep=lambda s: None, out=self.lines.append, **self.merge_options)

    def refused(self, fragment, pushed=HEAD):
        with self.assertRaisesRegex(ItmError, "Not merged"):
            self.merge(pushed)
        problems = [line for line in self.lines if line.startswith("  [NO] ")]
        self.assertTrue(any(fragment in line for line in problems), "%r not in %r" % (fragment, problems))
        self.assertEqual(self.gh_server.sent("PUT"), [])


class MergeTest(MergeCase):
    def test_merges_anchored_to_the_checked_head(self):
        final = self.merge()
        self.assertTrue(final["merged"])
        self.assertEqual(self.gh_server.sent("PUT")[0].json(), {"sha": HEAD, "merge_method": "merge"})
        self.assertIn("  [OK] every control", self.lines)

    def test_a_dry_run_does_not_merge(self):
        self.assertIsNone(self.merge(dry_run=True))
        self.assertNoWrites()

    def test_the_method_the_repo_allows(self):
        self.repo.update(allow_merge_commit=False, allow_squash_merge=True)
        self.merge()
        self.assertEqual(self.gh_server.sent("PUT")[0].json()["merge_method"], "squash")

    def test_a_repo_without_any_method_is_an_error(self):
        self.repo.update(allow_merge_commit=False, allow_squash_merge=False, allow_rebase_merge=False)
        with self.assertRaisesRegex(ItmError, "no merge method"):
            self.merge()
        self.assertEqual(self.gh_server.sent("PUT"), [])

    def test_a_closed_pull_request(self):
        self.pr["state"] = "closed"
        self.refused("is not open")

    def test_a_draft(self):
        self.pr["draft"] = True
        self.refused("is a draft")

    def test_someone_elses_pull_request(self):
        self.pr["user"] = {"login": "someone-else"}
        self.refused("not opened by the account of the token")

    def test_a_pull_request_to_another_branch(self):
        self.pr["base"] = {"ref": "release"}
        self.refused("not to the default branch")

    def test_a_branch_of_a_fork(self):
        self.pr["head"]["repo"] = {"full_name": "fork-owner/demo"}
        self.refused("from another repo")

    def test_nothing_pushed_from_this_clone(self):
        self.refused("no push of fix/5-thing recorded", pushed=None)

    def test_another_push_after_this_session(self):
        self.refused("there was another push", pushed="c" * 40)

    def test_files_github_does_not_list(self):
        self.pr["changed_files"] = 2
        self.refused("GitHub lists 1 of 2 files")

    def test_a_reserved_path(self):
        self.files.append({"filename": ".github/workflows/test.yml"})
        self.pr["changed_files"] = 2
        self.refused("it touches the CI or the GitHub configuration")

    def test_a_new_check_suppression_without_its_reason_goes_to_the_person(self):
        self.files[0]["patch"] = "@@ -1,2 +1,3 @@\n import os  # noqa\n-x = 1\n+x = f()  # type: ignore\n+y = 2"
        self.refused("it adds a check suppression without its reason: src/app.py:2: # type: ignore. The person "
                     "merges that pull request")
        self.assertFalse(any("noqa" in line for line in self.lines), "the one already there does not count")

    def test_a_new_check_suppression_with_its_reason_passes_and_shows_it(self):
        self.files[0]["patch"] = "@@ -1 +1 @@\n-x = 1\n+x = f()  # type: ignore[misc]  # the stub lacks it"
        self.assertTrue(self.merge()["merged"])
        self.assertIn("  [OK] it adds a check suppression with its reason: src/app.py:1: # type: ignore -- the stub "
                      "lacks it", self.lines)

    def test_a_marker_of_the_work_folder_catalog(self):
        write(self.tmp / "work" / "catalog" / "suppressions.tsv", "skipcq\tDeepSource\n")
        self.files[0]["patch"] = "@@ -1 +1 @@\n-x = 1\n+x = 1  # skipcq"
        self.refused("src/app.py:1: skipcq")
        write(self.tmp / "work" / "catalog" / "suppressions.tsv", "skipcq\n")
        self.lines = []
        self.refused("catalog/suppressions.tsv:1: two columns")

    def test_a_file_whose_diff_is_not_given_goes_to_the_person(self):
        del self.files[0]["patch"]
        self.refused("its new check suppressions cannot be seen: the diff of src/app.py is not given")

    def test_a_path_the_work_folder_reserves(self):
        self.reserve("demo\tsrc/app.py\tthe code of the controls")
        self.refused("it touches a path reserved in catalog/reserved.tsv (the code of the controls): src/app.py. "
                     "The person merges")

    def test_the_same_path_reserved_in_another_repo(self):
        self.reserve("other\tsrc/app.py\tthe code of the controls")
        self.merge()

    def test_the_previous_path_of_a_renamed_file(self):
        self.reserve("demo\tsrc/gate.py\tthe gate")
        self.files = [{"filename": "src/app.py", "previous_filename": "src/gate.py", "status": "renamed"}]
        self.refused("src/gate.py")

    def test_the_name_github_gives_a_renamed_repo(self):
        self.repo["full_name"] = "%s/new-name" % OWNER
        self.pr["head"]["repo"] = {"full_name": "%s/new-name" % OWNER}
        self.reserve("new-name\tsrc/app.py\tthe app")
        self.refused("reserved in catalog/reserved.tsv")

    def test_the_name_of_the_folder_of_the_clone(self):
        self.merge_options["clone"] = "my-folder"
        self.reserve("my-folder\tsrc/app.py\tthe app")
        self.refused("reserved in catalog/reserved.tsv")

    def test_a_malformed_reserved_row(self):
        self.reserve("demo\tsrc/app.py")
        self.refused("catalog/reserved.tsv:1: three columns")

    # -- the classifier

    def approve(self, model="fake-model", digest=None):
        from issue_to_merge import classify
        write(self.tmp / "work" / "catalog" / "classify.tsv",
              "%s\t%s\theld-out\n" % (digest or classify.digest(), model))

    def decide(self, decision, *kinds):
        from issue_to_merge import classify
        self.classification = classify.Decision(decision, list(kinds), "Because.", "fake-model", classify.digest())

    def notes(self, mark):
        return [line for line in self.lines if line.startswith("  [%s] " % mark)]

    def test_in_shadow_a_path_marked_kind_stays_with_the_person(self):
        self.reserve("demo\tsrc/app.py\tthe controls\tkind")
        self.refused("reserved in catalog/reserved.tsv (the controls): src/app.py")
        self.assertTrue(any("classifier in shadow" in line and "would decide session (code)" in line
                            for line in self.notes("--")), self.lines)
        self.assertEqual(self.classified, [("%s/%s" % (OWNER, REPO), 5, HEAD)])

    def test_in_shadow_a_person_decision_does_not_stop_it(self):
        self.decide("person", "credentials")
        self.assertTrue(self.merge()["merged"])
        self.assertTrue(any("would decide person (credentials)" in line for line in self.notes("--")))

    def test_approved_a_session_decision_lets_a_path_marked_kind_go(self):
        self.approve()
        self.reserve("demo\tsrc/app.py\tthe controls\tkind")
        self.assertTrue(self.merge()["merged"])
        self.assertTrue(any("the classifier lets it go" in line and "src/app.py" in line
                            for line in self.notes("OK")), self.lines)

    def test_approved_a_person_decision_stops_it_whatever_the_files(self):
        self.approve()
        self.decide("person", "permissions")
        self.refused("the classifier gives it to the person: person (permissions): Because.")

    def test_approved_a_classifier_that_could_not_judge_stops_it(self):
        # A time limit, an answer without its model or a diff it cannot see
        # carries the model asked for (an alias), which no approval names: it
        # does not fall back to the shadow (itm#169).
        from issue_to_merge import classify
        self.approve(model="claude-sonnet-5-5")
        for error in ("the classifier did not answer (timed out)", "the classifier did not say which model answered",
                      "the diff of logo.png is not given by GitHub"):
            self.lines = []
            self.classification = classify.Decision(classify.PERSON, ["unclear"], error, "sonnet", classify.digest(),
                                                    error=error)
            self.refused("the approved classifier could not judge it: person (%s)" % error)

    def test_in_shadow_a_classifier_that_could_not_judge_does_not_stop_it(self):
        from issue_to_merge import classify
        self.approve(digest="0" * 16)
        self.classification = classify.Decision(classify.PERSON, model="sonnet", digest=classify.digest(),
                                                error="the classifier did not answer (timed out)")
        self.assertTrue(self.merge()["merged"])

    def real_classifier(self, model="fake-model"):
        """The classifier of itm merge with a fake model that gives the
        session."""
        import json
        from issue_to_merge import agents, classify

        class Done:
            returncode = 0
            stdout = json.dumps({"subtype": "success", "modelUsage": {model: {}}, "structured_output": {
                "decision": "session", "kinds": ["code"], "reason": "Ordinary code."}}).encode("utf-8")

        def classifier(root, full_name, num, pr, files):
            return classify.classify(root, agents.ClaudeCode(), full_name, int(num), pr["head"]["sha"],
                                     pr.get("title"), pr.get("body"), files, run=lambda *a, **k: Done())
        self.merge_options["classifier"] = classifier

    def test_approved_a_file_it_cannot_see_stops_it(self):
        self.approve()
        self.real_classifier()
        self.pr["base"] = {"ref": "main", "sha": "b" * 40}
        self.reserve("demo\tlib/**\tthe gate\tkind")
        self.files = [{"filename": "lib/gate.bin", "status": "added", "changes": 0, "sha": "2" * 40}]
        self.refused("the approved classifier could not judge it: person (the diff of lib/gate.bin")
        self.refused("reserved in catalog/reserved.tsv (the gate): lib/gate.bin")
        # A pure rename (the same blob under its previous name, on the merge
        # base) is seen.
        self.routes[("GET", BASE + "/compare/%s...%s" % ("b" * 40, HEAD))] = (
            200, {"merge_base_commit": {"sha": "e" * 40}})
        refs = []

        def old(request):
            refs.append(request.query.get("ref", [None])[0])
            return 200, {"type": "file", "sha": "2" * 40}
        self.routes[("GET", BASE + "/contents/lib/old.py")] = old
        self.files = [{"filename": "lib/gate.py", "previous_filename": "lib/old.py", "status": "renamed",
                       "changes": 0, "sha": "2" * 40}]
        self.lines = []
        self.assertTrue(self.merge()["merged"], self.lines)
        self.assertTrue(any("the classifier lets it go" in line for line in self.notes("OK")), self.lines)
        self.assertEqual(refs, ["e" * 40])

    def test_an_approval_of_other_instructions_or_model_is_shadow(self):
        self.reserve("demo\tsrc/app.py\tthe controls\tkind")
        self.approve(digest="0" * 16)
        self.refused("src/app.py")
        self.approve(model="another-model")
        self.refused("src/app.py")
        self.assertTrue(any("classifier in shadow" in line for line in self.notes("--")))

    def test_a_malformed_approval_is_shadow(self):
        self.reserve("demo\tsrc/app.py\tthe controls\tkind")
        write(self.tmp / "work" / "catalog" / "classify.tsv", "not a row\n")
        self.refused("src/app.py")
        self.assertTrue(any("catalog/classify.tsv:1" in line for line in self.notes("--")), self.lines)

    def test_approved_it_never_lets_go_a_path_marked_person_or_a_built_in_one(self):
        self.approve()
        self.reserve("demo\tsrc/app.py\tthe controls\tperson")
        self.refused("src/app.py")
        self.reserve("demo\tsrc/app.py\tthe controls\tkind", "demo\tsrc/**\tall of src")
        self.lines = []
        self.refused("(all of src): src/app.py")
        self.assertFalse(any("lets it go" in line for line in self.lines), "a path a person row holds is not let go")
        self.reserve("demo\t.github/**\tthe CI\tkind")
        self.files = [{"filename": ".github/workflows/test.yml"}]
        self.refused("it touches the CI or the GitHub configuration")

    def test_the_code_that_decides_who_merges_is_the_persons(self):
        self.approve()
        for path in ("src/issue_to_merge/classify.md", "src/issue_to_merge/classify.py",
                     "src/issue_to_merge/classify_cases.py", "src/issue_to_merge/commands/merge.py",
                     "src/issue_to_merge/commands/classify.py", "src/issue_to_merge/merges.py"):
            self.lines = []
            self.files = [{"filename": path}]
            self.refused("the code that decides who merges")
        self.files = [{"filename": "src/issue_to_merge/classify_helpers.py", "patch": "@@ -1 +1 @@\n-a\n+b"}]
        self.lines = []
        self.assertTrue(self.merge()["merged"])

    def test_not_asked_when_another_control_fails(self):
        self.runs[0]["conclusion"] = "failure"
        self.refused("ended in failure")
        self.assertEqual(self.classified, [])
        self.assertTrue(any("classifier was not asked" in line for line in self.notes("--")))

    def test_the_decision_goes_in_the_log(self):
        from issue_to_merge import merges
        self.merge()
        row = merges.rows(self.tmp / "work")[0]
        self.assertEqual((row["classified"]["decision"], row["classified"]["shadow"], row["classified"]["model"]),
                         ("session", True, "fake-model"))

    def test_the_fourth_column_of_the_reserved_catalog(self):
        self.reserve("demo\tsrc/app.py\tthe controls\tsometimes")
        self.refused("a fourth, optional: person or kind")
        self.reserve("demo\tsrc/app.py\tthe controls\tkind\textra")
        self.refused("three columns")

    def require_mutations(self, *lines):
        write(self.tmp / "work" / "catalog" / "mutations.tsv", "".join(line + "\n" for line in lines))

    def test_without_the_declaration_mutations_are_not_asked(self):
        self.merge_options = {"mutated": None}
        self.merge()
        self.assertFalse(any("mutations" in line for line in self.lines), self.lines)

    def test_mutations_recorded_on_the_head(self):
        self.require_mutations("%s\tthe tests must bite" % REPO)
        self.merge_options = {"mutated": HEAD}
        self.assertTrue(self.merge()["merged"])
        self.assertTrue(any(line.startswith("  [OK] mutations:") and HEAD[:12] in line for line in self.lines),
                        self.lines)

    def test_a_dry_run_shows_the_mutations_check(self):
        self.require_mutations("%s\tthe tests must bite" % REPO)
        self.merge_options = {"mutated": HEAD}
        self.assertIsNone(self.merge(dry_run=True))
        self.assertTrue(any(line.startswith("  [OK] mutations:") for line in self.lines), self.lines)
        self.merge_options = {"mutated": None}
        self.lines.clear()
        with self.assertRaisesRegex(ItmError, "Not merged"):
            self.merge(dry_run=True)
        self.assertTrue(any(line.startswith("  [NO] the repo requires mutations") for line in self.lines), self.lines)

    def test_no_mutations_recorded(self):
        self.require_mutations("%s\tthe tests must bite" % REPO)
        self.merge_options = {"mutated": None, "copy": "repos/.wt/demo-5"}
        self.refused("requires mutations (the tests must bite, in catalog/mutations.tsv:1) and no run is recorded "
                     "on this branch %s: with everything committed on the head, run itm mutate <spec.json> "
                     "--repo repos/.wt/demo-5" % HEAD[:12])

    def test_mutations_recorded_on_another_commit(self):
        self.require_mutations("%s\tthe tests must bite" % REPO)
        self.merge_options = {"mutated": MAIN_SHA}
        self.refused("the last run recorded is on %s, not on the head" % MAIN_SHA[:12])

    def test_a_malformed_mutations_row(self):
        self.require_mutations("%s" % REPO)
        self.merge_options = {"mutated": HEAD}
        self.refused("catalog/mutations.tsv:1: two columns")

    def test_a_red_run(self):
        self.runs[0]["conclusion"] = "failure"
        self.refused("ended in failure")

    def test_a_run_that_has_not_finished(self):
        self.runs[0].update(status="in_progress", conclusion=None)
        self.refused("has not finished")

    def test_a_rerun_that_passed_covers_the_failed_attempt(self):
        self.runs = [dict(self.runs[0], conclusion="failure"), dict(self.runs[0], run_attempt=2)]
        self.merge()

    def add_lint(self, text=None):
        self.workflows.append({"id": 2, "name": "lint", "path": ".github/workflows/lint.yml", "state": "active"})
        if text is not None:
            self.other_workflows["lint.yml"] = text

    def test_a_required_workflow_that_did_not_run(self):
        self.add_lint(ON_EVERY_PR)
        self.refused("lint runs on this pull request and did not run")

    def test_a_workflow_that_cannot_be_read_is_required(self):
        self.workflows.append({"id": 3, "name": "e2e", "path": ".github/workflows/e2e.yml", "state": "active"})
        self.refused("e2e runs on this pull request")

    def test_a_trigger_with_a_comment_or_braces_is_required(self):
        for text in ("on:\n  pull_request:  # every one\n", "on:\n  pull_request: {}\n",
                     "on:\n  pull_request: {branches: [main]}\n", "on: [push, pull_request]\n"):
            self.workflows = self.workflows[:1]
            self.lines.clear()
            self.add_lint(text)
            self.refused("lint runs on this pull request")

    def test_a_workflow_whose_path_filter_covers_the_change_is_required(self):
        self.add_lint("on:\n  pull_request:\n    paths:\n      - 'src/**'\n")
        self.refused("lint runs on this pull request")

    def test_a_workflow_whose_path_filter_does_not_cover_the_change_is_not(self):
        self.add_lint("on:\n  pull_request:\n    paths:\n      - 'web/**'\n")
        self.merge()

    def test_a_workflow_that_does_not_run_on_pull_requests_is_not_required(self):
        self.add_lint("on:\n  push:\n    branches: [main]\n")
        self.merge()

    def test_no_run_at_all(self):
        self.runs = []
        self.workflow_text = "on:\n  pull_request:\n    paths:\n      - lib/**\n"
        self.refused("no workflow ran on this head")

    def test_a_branch_behind_the_default_branch(self):
        self.behind = 3
        self.refused("3 commit(s) behind main")

    def test_a_comparison_that_fails(self):
        del self.routes[("GET", BASE + "/compare/main...%s" % HEAD)]
        self.refused("could not be compared")

    def test_conflicts_or_mergeable_still_unknown(self):
        self.pr["mergeable"] = False
        self.refused("it has conflicts")
        self.lines.clear()
        self.pr["mergeable"] = None
        self.refused("still computing it")

    def test_the_default_branch_moved_during_the_controls(self):
        calls = []

        def compare(request):
            calls.append(1)
            return 200, {"behind_by": 0 if len(calls) == 1 else 1}

        self.routes[("GET", BASE + "/compare/main...%s" % HEAD)] = compare
        with self.assertRaisesRegex(ItmError, "moved while the controls ran"):
            self.merge()
        self.assertEqual(self.gh_server.sent("PUT"), [])

    def test_a_merge_github_refuses(self):
        self.routes[("PUT", BASE + "/pulls/5/merge")] = (409, {"message": "Head branch was modified"})
        with self.assertRaisesRegex(ItmError, "did not merge"):
            self.merge()

    def test_a_merge_that_does_not_show_as_merged(self):
        self.routes[("PUT", BASE + "/pulls/5/merge")] = (200, {"merged": True})
        with self.assertRaisesRegex(ItmError, "not merged"):
            self.merge()

    def test_a_pull_request_that_cannot_be_read(self):
        del self.routes[("GET", BASE + "/pulls/5")]
        with self.assertRaisesRegex(ItmError, "could not be read"):
            self.merge()


class DocumentationTest(MergeCase):
    def setUp(self):
        super().setUp()
        self.files = [{"filename": "README.md", "patch": "@@ -1 +1 @@\n-a\n+b"}, {"filename": "docs/guide.txt", "patch": "@@ -1 +1 @@\n-a\n+b"}]
        self.pr["changed_files"] = 2
        self.workflow_text = "on:\n  pull_request:\n    paths:\n      - 'src/**'\n      - '*.py'\n"
        self.runs = []

    def test_documentation_no_workflow_looks_at_needs_no_run(self):
        self.merge()
        self.assertTrue(any("only changes documentation" in line for line in self.lines))

    def test_a_filter_that_covers_the_documentation_asks_for_the_ci(self):
        self.workflow_text += "      - 'docs/**'\n"
        self.refused("test runs on this pull request and did not run")

    def test_a_workflow_without_a_filter_asks_for_the_ci(self):
        self.workflow_text = ON_EVERY_PR
        self.refused("did not run on this head")

    def test_a_file_that_is_not_documentation_asks_for_the_ci(self):
        self.files.append({"filename": "src/app.py"})
        self.pr["changed_files"] = 3
        self.refused("test runs on this pull request and did not run")

    def test_documentation_needs_no_mutations(self):
        write(self.tmp / "work" / "catalog" / "mutations.tsv", "%s\tthe tests must bite\n" % REPO)
        self.merge()
        self.assertTrue(any(line.startswith("  [--] the repo requires mutations") for line in self.lines), self.lines)

    def test_what_did_run_still_has_to_be_green(self):
        self.runs = [{"id": 9, "workflow_id": 7, "name": "spell", "event": "pull_request", "status": "completed",
                      "conclusion": "failure"}]
        self.refused("spell ended in failure")


@needs_git
class MergeCommandTest(MergeCase):
    """itm merge end to end: the clone in repos/ says which commit was pushed."""

    def setUp(self):
        super().setUp()
        # A git that reads no configuration of the machine.
        write(self.tmp / "gitconfig", "")
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(self.tmp / "gitconfig")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.clone = self.root / "repos" / REPO
        for args in (["init", "-q", str(self.clone)],
                     ["-C", str(self.clone), "remote", "add", "origin", "https://github.com/%s/%s.git" % (OWNER, REPO)]):
            subprocess.run(["git"] + args, check=True)

    def record(self, sha):
        subprocess.run(["git", "-C", str(self.clone), "config", "branch.fix/5-thing.itmpushed", sha], check=True)

    def test_merges_what_this_clone_pushed(self):
        self.record(HEAD)
        code, out, err = self.itm("merge", REPO, "5")
        self.assertEqual(code, 0, err)
        self.assertIn("merged into main", out)
        self.assertEqual(len(self.gh_server.sent("PUT")), 1)

    def test_without_a_recorded_push_it_does_not_merge(self):
        code, out, err = self.itm("merge", REPO, "5")
        self.assertEqual(code, 1)
        self.assertIn("no push of fix/5-thing recorded", out)
        self.assertIn("Not merged", err)
        self.assertEqual(self.gh_server.sent("PUT"), [])

    def test_the_catalog_of_the_work_folder_reserves_a_path(self):
        self.record(HEAD)
        write(self.root / "catalog" / "reserved.tsv", "%s\tsrc/app.py\tthe app\n" % REPO)
        code, out, _ = self.itm("merge", REPO, "5")
        self.assertEqual(code, 1)
        self.assertIn("a path reserved in catalog/reserved.tsv (the app): src/app.py", out)
        self.assertEqual(self.gh_server.sent("PUT"), [])

    def test_the_catalog_requires_the_mutations_itm_mutate_recorded(self):
        self.record(HEAD)
        write(self.root / "catalog" / "mutations.tsv", "%s\tthe tests must bite\n" % REPO)
        code, out, _ = self.itm("merge", REPO, "5", "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("no run is recorded on this branch", out)
        self.assertIn("--repo %s" % os.path.join("repos", REPO), out)
        subprocess.run(["git", "-C", str(self.clone), "config", "branch.fix/5-thing.itmmutated", HEAD], check=True)
        code, out, err = self.itm("merge", REPO, "5")
        self.assertEqual(code, 0, err)
        self.assertIn("[OK] mutations:", out)
        self.assertEqual(len(self.gh_server.sent("PUT")), 1)

    def test_a_clone_in_a_folder_with_another_name_and_its_worktree(self):
        folder = self.root / "repos" / "my-folder"
        self.clone.rename(folder)
        self.clone = folder
        self.record(HEAD)
        for args in (["config", "user.name", "Dev Example"], ["config", "user.email", "dev@example.invalid"],
                     ["commit", "-q", "--allow-empty", "-m", "start"],
                     ["worktree", "add", "-q", "-b", "fix/7-x", str(self.root / "repos" / ".wt" / "my-folder-7")]):
            subprocess.run(["git", "-C", str(folder)] + args, check=True)
        write(self.root / "catalog" / "reserved.tsv", "my-folder\tsrc/app.py\tthe app\n")
        for name in ("my-folder", "my-folder@7"):
            code, out, _ = self.itm("merge", name, "5")
            self.assertEqual(code, 1, name)
            self.assertIn("reserved in catalog/reserved.tsv", out, name)
        self.assertEqual(self.gh_server.sent("PUT"), [])

    def test_a_repo_that_is_not_in_the_work_folder(self):
        code, _, err = self.itm("merge", "../elsewhere", "5")
        self.assertEqual(code, 1)
        self.assertIn("is not a repo name", err)
        self.assertEqual(self.gh_server.requests, [])

    def test_the_number_has_to_be_numeric(self):
        code, _, err = self.itm("merge", REPO, "5;rm")
        self.assertEqual(code, 1)
        self.assertIn("numeric", err)
        self.assertEqual(self.gh_server.requests, [])
