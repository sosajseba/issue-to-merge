"""The work folder's own repo in the circuit, under the reserved name
work-folder (work-folder@<slug> for a worktree in .itm/wt/<slug>): branch,
commit, push, ci and merge, and the cleanup of its merged worktree by itm
update. End to end against a disposable work folder versioned with a bare
remote and the fake GitHub; no network."""
import json
import os
import subprocess
import unittest
from unittest import mock
from urllib.parse import urlencode

from issue_to_merge import config
from issue_to_merge.base import ItmError
from issue_to_merge.commands import ci, merge
from issue_to_merge.github import GitHub
from issue_to_merge.repos import display_name, resolve_repo

from .fakegithub import HEAD, OWNER, REPO
from .gitfixtures import EMAIL, needs_git
from .helpers import write
from .test_circuit import CircuitCase
from .test_github import FakeServer
from .test_merge import MergeCase


class VersionedWorkFolder:
    """The work folder as a git repository on main with a bare remote, as
    itm init leaves it once the person versions it."""

    def version_work_folder(self):
        self.work_remote = self.tmp / "remotes" / "work.git"
        write(self.root / ".gitignore", "repos/\n.itm/\njournal/\n")
        write(self.root / "AGENTS.md", "local rules\n")
        self.git("init", "-q", "--bare", "-b", "main", self.work_remote)
        self.init(self.root)
        self.git("-C", self.root, "remote", "add", "origin", self.work_remote)
        self.git("-C", self.root, "add", "-A")
        self.git("-C", self.root, "commit", "-q", "--no-verify", "-m", "chore: work folder")
        self.git("-C", self.root, "push", "-q", "-u", "origin", "main")


@needs_git
class WorkFolderCircuitTest(VersionedWorkFolder, CircuitCase):
    def setUp(self):
        super().setUp()
        self.version_work_folder()
        self.tree = self.root / ".itm" / "wt" / "rules"

    def branch_in_worktree(self):
        out = self.assertOk(self.itm("branch", "work-folder", "--branch", "feature/rules", "--task", "local rules",
                                     "--worktree", "--offline"))
        self.assertIn("work-folder@rules", out)
        return out

    def committed_in_worktree(self):
        self.branch_in_worktree()
        write(self.tree / "AGENTS.md", "local rules, better\n")
        self.assertOk(self.itm("commit", "work-folder@rules", "--stage-all", "-m", "docs: better local rules"))

    def test_the_worktree_does_not_touch_the_folders_branch(self):
        out = self.branch_in_worktree()
        self.assertIn(str(self.tree), out)
        self.assertEqual(self.branch(self.tree), "feature/rules")
        self.assertEqual(self.head(self.tree), self.head(self.root, "origin/main"))
        self.assertEqual(self.branch(self.root), "main")
        self.assertEqual(self.git("-C", self.root, "status", "--porcelain").stdout, "")
        # Its personal state is never copied into the worktree.
        self.assertFalse((self.tree / ".itm").exists())
        self.assertEqual(display_name(self.root, resolve_repo(self.root, "work-folder@rules")), "work-folder@rules")
        self.assertEqual(display_name(self.root, resolve_repo(self.root, "work-folder")), "work-folder")

    def test_commit_and_push_from_the_worktree_go_through_the_hooks(self):
        self.committed_in_worktree()
        self.assertEqual(self.git("-C", self.tree, "log", "-1", "--format=%ae").stdout.strip(), EMAIL)
        # The hooks of the work folder apply: a credential is refused.
        write(self.tree / "notes.md", "token = '%s'\n" % ("ghp_" + "Ab3d" * 9))
        self.assertFails(self.itm("commit", "work-folder@rules", "--stage-all", "-m", "docs: notes"))
        self.reset(self.tree)
        out = self.assertOk(self.itm("push", "work-folder@rules"))
        self.assertIn("Branch pushed", out)
        self.assertIn("itm push work-folder@rules --pr", out)
        remote = self.git("ls-remote", "--heads", self.work_remote, "feature/rules").stdout.split()[0]
        self.assertEqual(remote, self.head(self.tree))
        self.assertEqual(self.git("-C", self.root, "config", "branch.feature/rules.itmpushed").stdout.strip(), remote)

    def test_push_opens_the_pull_request_of_the_work_folders_repo(self):
        self.committed_in_worktree()
        self.git("-C", self.root, "remote", "set-url", "origin", "https://github.com/octo-org/work.git")
        self.git("-C", self.root, "remote", "set-url", "--push", "origin", self.work_remote)
        write(self.root / ".itm" / "config.env", "ITM_GIT_EMAIL=%s\nITM_GIT_NAME=Dev Example\n"
              "ITM_GIT_PROTOCOL=https\nITM_GITHUB_OWNER=octo-org\n" % EMAIL)
        api = FakeServer()
        self.addCleanup(api.close)
        # No pull request open yet for the branch: the push opens it.
        api.routes["/repos/octo-org/work/pulls?" + urlencode(
            {"head": "octo-org:feature/rules", "base": "main", "state": "open"})] = (
            200, {"Content-Type": "application/json"}, b"[]")
        api.routes["/repos/octo-org/work/pulls"] = (
            201, {"Content-Type": "application/json"},
            json.dumps({"number": 9, "html_url": "https://github.com/octo-org/work/pull/9"}).encode())
        api.routes["/repos/octo-org/work"] = (200, {"Content-Type": "application/json"},
                                              b'{"delete_branch_on_merge": true}')
        with mock.patch("issue_to_merge.github.client", return_value=GitHub("dummy-token", api=api.url(""))):
            out = self.assertOk(self.itm("push", "work-folder@rules", "--pr", "--title", "Better rules", "--body",
                                         "Closes #3"))
        self.assertIn("Pull request #9 opened against main", out)
        sent = [json.loads(body) for method, path, _, body in api.requests if method == "POST"]
        self.assertEqual(sent, [{"title": "Better rules", "head": "feature/rules", "base": "main",
                                 "body": "Closes #3", "draft": False}])

    def test_update_removes_the_merged_worktree(self):
        self.committed_in_worktree()
        self.assertOk(self.itm("push", "work-folder@rules"))
        other = self.tmp / "elsewhere"
        self.git("clone", "-q", self.work_remote, other)
        self.git("-C", other, "config", "user.email", EMAIL)
        self.git("-C", other, "config", "user.name", "Dev Example")
        self.git("-C", other, "merge", "-q", "--no-ff", "-m", "Merge feature/rules", "origin/feature/rules")
        self.git("-C", other, "push", "-q", "origin", "main")
        out = self.assertOk(self.itm("update", "--force"))
        self.assertIn("merged branches, deleted: feature/rules", out)
        self.assertFalse(self.tree.exists())
        self.assertEqual(self.git("-C", self.root, "branch", "--list", "feature/rules").stdout, "")
        self.assertEqual(self.branch(self.root), "main")
        self.assertEqual(self.head(self.root), self.head(other))

    def test_a_dirty_merged_worktree_is_kept(self):
        self.committed_in_worktree()
        self.assertOk(self.itm("push", "work-folder@rules"))
        self.git("--git-dir", self.work_remote, "update-ref", "refs/heads/main", self.head(self.tree))
        write(self.tree / "draft.md", "not committed\n")
        self.assertOk(self.itm("update", "--force"))
        self.assertTrue((self.tree / "draft.md").exists())
        self.assertIn("feature/rules", self.git("-C", self.root, "branch", "--list", "feature/rules").stdout)

    def test_refusals(self):
        self.assertFails(self.itm("branch", "work-folder", "--branch", "feature/a/b", "--task", "t", "--worktree",
                                  "--offline"), "no other /")
        self.branch_in_worktree()
        self.assertFails(self.itm("branch", "work-folder", "--branch", "fix/rules", "--task", "t", "--worktree",
                                  "--offline"), "already exists")
        self.assertFails(self.itm("branch", "work-folder@rules", "--branch", "feature/other", "--task", "t",
                                  "--worktree", "--offline"), "is a worktree")
        self.assertFails(self.itm("commit", "work-folder@missing", "-m", "x"), "There is no worktree work-folder@missing")
        self.assertFails(self.itm("clone", "work-folder"), "reserved name")
        self.assertFails(self.itm("update-repos", "work-folder"), "itm update")

    def test_a_folder_in_wt_that_is_not_its_worktree_is_refused(self):
        stray = self.root / ".itm" / "wt" / "stray"
        self.init(stray)
        self.assertFails(self.itm("commit", "work-folder@stray", "-m", "x"), "There is no worktree")

    def test_an_autopilot_session_does_not_touch_the_work_folder(self):
        with mock.patch.dict(os.environ, {"ITM_AUTOPILOT_SESSION": "demo@12"}):
            self.assertFails(self.itm("branch", "work-folder", "--branch", "feature/x", "--task", "t", "--worktree",
                                      "--offline"), "autopilot session")
        self.assertFalse((self.root / ".itm" / "wt").exists())


@needs_git
class NotVersionedTest(CircuitCase):
    def test_a_work_folder_that_is_not_a_git_repository(self):
        with self.assertRaisesRegex(ItmError, "not the top of a git repository"):
            resolve_repo(self.root, "work-folder")


class WorkFolderMergeTest(MergeCase):
    """itm merge on the work folder's own repo: every control of a repo, and
    what decides the controls is the person's to merge."""

    def setUp(self):
        super().setUp()
        write(self.tmp / "gitconfig", "")
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1",
                                               "GIT_CONFIG_GLOBAL": str(self.tmp / "gitconfig")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.run_git("init", "-q", "-b", "main", str(self.root))
        self.run_git("-C", str(self.root), "remote", "add", "origin", "https://github.com/%s/%s.git" % (OWNER, REPO))
        self.run_git("-C", str(self.root), "config", "branch.fix/5-thing.itmpushed", HEAD)

    @staticmethod
    def run_git(*args):
        subprocess.run(["git"] + list(args), check=True, stdout=subprocess.DEVNULL)

    def touches(self, *paths):
        self.files = [{"filename": p, "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b"} for p in paths]
        self.pr["changed_files"] = len(self.files)

    def assertRefused(self, name, fragment):
        code, out, err = self.itm("merge", name, "5")
        self.assertEqual(code, 1, out + err)
        self.assertIn(fragment, out)
        self.assertEqual(self.gh_server.sent("PUT"), [])

    def test_merges_with_every_control(self):
        self.touches("AGENTS.md", "knowledge/domain.md", "catalog/repos.tsv")
        code, out, err = self.itm("merge", "work-folder", "5")
        self.assertEqual(code, 0, out + err)
        self.assertIn("[OK] every control", out)
        self.assertIn("itm update", err + out)
        self.assertEqual(len(self.gh_server.sent("PUT")), 1)

    def test_the_agent_permissions(self):
        self.touches("AGENTS.md", ".claude/settings.json")
        self.assertRefused("work-folder", "the permissions (.claude/): .claude/settings.json")

    def test_the_catalogs_that_relax_the_controls(self):
        for path in ("catalog/profiles.tsv", "catalog/reserved.tsv", "catalog/mutations.tsv", "catalog/autopilot.tsv",
                     "catalog/autopilot-deny.tsv", "catalog/classify.tsv", "catalog/classify-labels.tsv",
                     "catalog/suppressions.tsv"):
            self.touches(path)
            self.assertRefused("work-folder", "a catalog that relaxes the controls or the autopilot: " + path)

    def test_its_state_and_its_settings(self):
        self.touches(".itm/rules/AGENTS.md")
        self.assertRefused("work-folder", "the local state of the work folder (.itm/): .itm/rules/AGENTS.md")
        self.touches("itm.env")
        self.assertRefused("work-folder", "an environment file (.env): itm.env")

    def test_what_the_reserved_catalog_lists_for_it(self):
        write(self.root / "catalog" / "reserved.tsv", "work-folder\tknowledge/**\tthe person's notes\n")
        self.touches("knowledge/domain.md")
        self.assertRefused("work-folder", "reserved in catalog/reserved.tsv (the person's notes): knowledge/domain.md")

    def test_from_its_worktree(self):
        self.run_git("-C", str(self.root), "-c", "user.email=dev@example.invalid", "-c", "user.name=Dev Example",
                     "commit", "-q", "--allow-empty", "-m", "start")
        self.run_git("-C", str(self.root), "worktree", "add", "-q", "-b", "fix/5-thing",
                     str(self.root / ".itm" / "wt" / "thing"))
        self.touches("catalog/profiles.tsv")
        self.assertRefused("work-folder@thing", "a catalog that relaxes the controls")

    def test_a_repo_of_repos_may_have_those_paths(self):
        self.touches("catalog/profiles.tsv", ".itm/rules/AGENTS.md")
        self.merge_options["clone"] = REPO
        self.assertTrue(self.merge()["merged"])


class CiTargetTest(unittest.TestCase):
    def test_the_work_folder_is_the_repo_of_its_origin(self):
        root = object()
        with mock.patch.object(ci, "resolve_work_folder", return_value="folder") as resolve, \
                mock.patch.object(ci.github, "repo_slug", return_value=("octo-org", "work")):
            self.assertEqual(ci.target(root, config.Config({}), "work-folder@rules"), ("octo-org", "work"))
        resolve.assert_called_once_with(root, "work-folder")

    def test_other_names_are_of_the_account(self):
        cfg = config.Config({"ITM_GITHUB_OWNER": "octo-org"})
        self.assertEqual(ci.target(None, cfg, "demo@12"), ("octo-org", "demo"))

    def test_validate_takes_the_reserved_names(self):
        args = mock.Mock(repo="work-folder@rules", lines=40, commit=None, main=False, pr="5", rerun=False,
                         wait=False, wait_merge=False, head=None, max_wait=None)
        self.assertFalse(ci.validate(args))


if __name__ == "__main__":
    unittest.main()
