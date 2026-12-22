"""The git hooks, end to end: real commits and pushes in disposable repos of a
temporary work folder. Every control has a test that shows its refusal."""
import os
import shutil
import subprocess
from pathlib import Path
from unittest import mock

from issue_to_merge import hooks
from issue_to_merge.hooks import HOOK_NAMES, HookFail, check_push, hooks_written, write_hooks

from .gitfixtures import EMAIL, GitCase, needs_git, python_script
from .helpers import write

# A token with the shape of a real one, built so this file has none.
TOKEN = "ghp_" + "a1B2c3D4e5" * 4


@needs_git
class BranchAndIdentityTest(GitCase):
    def setUp(self):
        super().setUp()
        self.repo = self.new_repo("demo")

    def test_a_commit_on_main_is_refused(self):
        self.assertRefused(self.commit_file(self.repo, "a.txt", "hello"), "the branch 'main' takes no commits")

    def test_a_commit_on_a_branch_that_is_not_a_work_branch_is_refused(self):
        self.git("-C", self.repo, "switch", "-q", "-c", "release/1.0")
        self.assertRefused(self.commit_file(self.repo, "a.txt", "hello"), "'release/1.0'")

    def test_a_commit_on_a_detached_head_is_refused(self):
        self.git("-C", self.repo, "switch", "-q", "--detach")
        self.assertRefused(self.commit_file(self.repo, "a.txt", "hello"), "detached HEAD")

    def test_a_clean_commit_on_a_work_branch_passes(self):
        for branch in ("feature/x", "fix/1-y", "hotfix/z"):
            self.git("-C", self.repo, "switch", "-q", "-c", branch, "main")
            self.assertAccepted(self.commit_file(self.repo, branch.replace("/", "-") + ".txt", "normal content"))

    def test_another_email_is_refused(self):
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/x")
        proc = self.git("-C", self.repo, "-c", "user.email=someone@example.invalid", "commit", "-q",
                        "--allow-empty", "-m", "chore: empty", check=False)
        self.assertRefused(proc, "someone@example.invalid", EMAIL)

    def test_an_author_email_from_the_environment_is_refused(self):
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/x")
        env = dict(os.environ, GIT_AUTHOR_EMAIL="someone@example.invalid")
        proc = self.git("-C", self.repo, "commit", "-q", "--allow-empty", "-m", "chore: empty", check=False, env=env)
        self.assertRefused(proc, "AUTHOR")

    def test_another_name_is_refused(self):
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/x")
        proc = self.git("-C", self.repo, "-c", "user.name=Someone Else", "commit", "-q", "--allow-empty",
                        "-m", "chore: empty", check=False)
        self.assertRefused(proc, "Someone Else")

    def test_without_identity_in_the_work_folder_everything_is_refused(self):
        os.remove(str(self.root / ".itm" / "config.env"))
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/x")
        self.assertRefused(self.commit_file(self.repo, "a.txt", "hello"), "no identity configured")

    def test_an_amend_during_a_rebase_passes(self):
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/x")
        self.assertAccepted(self.commit_file(self.repo, "a.txt", "one"))
        editor = python_script(self.tmp, "edit_first.py",
                               "import sys\np = sys.argv[1]\nt = open(p).read()\n"
                               "open(p, 'w').write(t.replace('pick', 'edit', 1))\n")
        env = dict(os.environ, GIT_SEQUENCE_EDITOR=editor)
        self.git("-C", self.repo, "rebase", "-q", "-i", "HEAD~1", env=env)
        try:
            proc = self.git("-C", self.repo, "commit", "-q", "--amend", "--allow-empty", "-m", "feat: rewritten",
                            check=False)
            self.assertAccepted(proc)
        finally:
            self.git("-C", self.repo, "rebase", "--abort", check=False)


@needs_git
class ContentTest(GitCase):
    def setUp(self):
        super().setUp()
        self.repo = self.new_repo("demo")
        write(self.repo / "CLAUDE.md", "# Team guide\n")
        self.git("-C", self.repo, "add", "CLAUDE.md")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "docs: guide")
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/x")

    def test_naming_agents_and_ai_is_allowed(self):
        self.assertAccepted(self.commit_file(self.repo, "src/b.txt", "// Adjusted by an AI agent (Claude, Codex)"))

    def test_a_credential_is_refused_and_never_printed(self):
        output = self.assertRefused(self.commit_file(self.repo, "src/e.txt", 'token = "%s"' % TOKEN), "credential")
        self.assertNotIn(TOKEN, output)
        self.assertNotIn(TOKEN[4:], output)

    def test_a_placeholder_credential_passes(self):
        self.assertAccepted(self.commit_file(self.repo, "src/f.txt", 'token = "ghp_%s"' % ("X" * 36)))

    def test_the_local_path_of_the_work_folder_is_refused(self):
        self.assertRefused(self.commit_file(self.repo, "src/d.txt", "see %s/notes" % self.root.as_posix()),
                           "local path")

    def test_a_new_agents_md_is_refused(self):
        self.assertRefused(self.commit_file(self.repo, "AGENTS.md", "notes"), "forbidden path | AGENTS.md")

    def test_a_new_agent_configuration_folder_is_refused(self):
        self.assertRefused(self.commit_file(self.repo, ".claude/settings.json", "{}"), "forbidden path")

    def test_the_secret_data_folder_is_refused(self):
        self.assertRefused(self.commit_file(self.repo, "secret-data/a.json", "{}"), "forbidden path")

    def test_the_claude_md_the_repo_already_versions_can_be_edited(self):
        write(self.repo / "CLAUDE.md", "# Team guide\nAsk the agent to run the tests.\n")
        self.git("-C", self.repo, "add", "CLAUDE.md")
        self.assertAccepted(self.git("-C", self.repo, "commit", "-q", "-m", "docs: guide", check=False))

    def test_in_that_claude_md_a_credential_is_still_refused(self):
        write(self.repo / "CLAUDE.md", '# Team guide\ntoken = "%s"\n' % TOKEN)
        self.git("-C", self.repo, "add", "CLAUDE.md")
        self.assertRefused(self.git("-C", self.repo, "commit", "-q", "-m", "docs: guide", check=False))

    def test_a_file_git_takes_as_binary_is_scanned_too(self):
        path = self.repo / "src" / "blob.dat"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'\x00\x01token = "' + TOKEN.encode() + b'"\n')
        self.git("-C", self.repo, "add", "src/blob.dat")
        self.assertRefused(self.git("-C", self.repo, "commit", "-q", "-m", "feat: blob", check=False), "credential")

    def test_a_lockfile_is_exempt_from_content(self):
        self.assertAccepted(self.commit_file(self.repo, "package-lock.json", '{"r": "the parent repo"}'))


@needs_git
class MessageTest(GitCase):
    def setUp(self):
        super().setUp()
        self.repo = self.new_repo("demo")
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/x")

    def commit(self, *messages):
        args = ["-C", self.repo, "commit", "-q", "--allow-empty"]
        for message in messages:
            args += ["-m", message]
        return self.git(*args, check=False)

    def test_a_message_can_name_agents(self):
        self.assertAccepted(self.commit("feat: x", "Done with Claude Code."))

    def test_a_local_path_in_the_message_is_refused(self):
        self.assertRefused(self.commit("feat: x", "see %s/notes" % self.root.as_posix()), "commit-msg")

    def test_a_credential_in_the_message_is_refused(self):
        self.assertRefused(self.commit("feat: x", 'token = "%s"' % TOKEN), "commit-msg")

    def test_a_leak_phrase_in_the_message_is_refused(self):
        self.assertRefused(self.commit("feat: x", "copied from the parent repo"), "commit-msg")

    def test_comment_lines_are_scanned_too(self):
        # With -m, git keeps a line that starts with # in the message.
        self.assertRefused(self.commit("feat: x", "# see %s/notes" % self.root.as_posix()), "commit-msg")


@needs_git
class PushTest(GitCase):
    def setUp(self):
        super().setUp()
        self.repo = self.new_repo("demo")
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/x")
        self.assertAccepted(self.commit_file(self.repo, "a.txt", "normal content"))

    def push(self, *refs):
        return self.git("-C", self.repo, "push", "-q", "origin", *refs, check=False)

    def test_a_work_branch_is_pushed(self):
        self.assertAccepted(self.push("feature/x"))

    def test_a_push_to_main_is_refused(self):
        self.assertRefused(self.push("feature/x:main"), "push to 'main' refused")

    def test_a_push_to_a_branch_that_is_not_a_work_branch_is_refused(self):
        self.assertRefused(self.push("feature/x:refs/heads/release/1.0"), "release/1.0")

    def test_a_tag_is_refused(self):
        self.git("-C", self.repo, "tag", "v9.9.9")
        self.assertRefused(self.push("v9.9.9"), "tags are not pushed")

    def test_another_kind_of_ref_is_refused(self):
        self.assertRefused(self.push("feature/x:refs/notes/x"), "target not allowed")

    def test_a_commit_made_with_no_verify_is_caught_on_push(self):
        write(self.repo / "g.txt", "see %s\n" % self.root.as_posix())
        self.git("-C", self.repo, "add", "g.txt")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "feat: g")
        self.assertRefused(self.push("feature/x"), "local path")

    def test_a_new_agent_path_made_with_no_verify_is_caught_on_push(self):
        write(self.repo / "AGENTS.md", "notes\n")
        self.git("-C", self.repo, "add", "AGENTS.md")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "docs: notes")
        self.assertRefused(self.push("feature/x"), "forbidden path")

    def test_a_message_made_with_no_verify_is_caught_on_push(self):
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "--allow-empty", "-m", "feat: y",
                 "-m", 'token = "%s"' % TOKEN)
        output = self.assertRefused(self.push("feature/x"), "credential")
        self.assertNotIn(TOKEN, output)

    def test_a_foreign_author_is_caught_on_push(self):
        self.git("-C", self.repo, "-c", "user.email=someone@example.invalid", "commit", "-q", "--no-verify",
                 "--allow-empty", "-m", "feat: theirs")
        self.assertRefused(self.push("feature/x"), "foreign author")

    def test_deleting_a_remote_work_branch_passes(self):
        self.assertAccepted(self.push("feature/x"))
        self.assertAccepted(self.push("--delete", "feature/x"))

    def test_no_maintenance_of_git_is_left_running(self):
        # It would outlive the push and collide with the cleanup of the test.
        trace = self.tmp / "trace.txt"
        with mock.patch.dict(os.environ, {"GIT_TRACE": str(trace)}):
            self.assertAccepted(self.commit_file(self.repo, "b.txt", "more"))
            self.assertAccepted(self.push("feature/x"))
        text = trace.read_text(encoding="utf-8", errors="replace")
        self.assertIn("receive-pack", text)
        self.assertNotIn("maintenance run", text)
        self.assertNotIn("gc --auto", text)

    def test_deleting_main_is_refused(self):
        self.assertRefused(self.push("--delete", "main"), "push to 'main' refused")

    def test_a_ref_line_that_is_not_understood_is_refused(self):
        class Ctx:
            pass
        with self.assertRaises(HookFail):
            check_push(Ctx(), "", "refs/heads/feature/x abc\n")


@needs_git
class EmptyRemoteTest(GitCase):
    def make(self, name):
        repo = self.root / "repos" / name
        bare = self.tmp / "remotes" / (name + ".git")
        self.git("init", "-q", "--bare", "-b", "main", bare)
        self.init(repo, "feature/start")
        self.git("-C", repo, "remote", "add", "origin", bare)
        from issue_to_merge.repos import install_hooks
        install_hooks(self.root, repo)
        return repo

    def test_main_is_created_on_an_empty_remote_and_only_then(self):
        repo = self.make("fresh")
        self.assertAccepted(self.commit_file(repo, "src/main.py", "print('hello')", "chore: start"))
        self.assertAccepted(self.git("-C", repo, "push", "-q", "origin", "feature/start:main", check=False))
        self.assertAccepted(self.commit_file(repo, "other.txt", "other", "feat: other"))
        proc = self.git("-C", repo, "push", "-q", "origin", "feature/start:main", check=False)
        self.assertRefused(proc, "push to 'main' refused")

    def test_main_is_not_created_on_a_remote_that_has_other_branches(self):
        repo = self.make("fresh-used")
        self.assertAccepted(self.commit_file(repo, "a.txt", "a", "chore: start"))
        self.assertAccepted(self.git("-C", repo, "push", "-q", "origin", "feature/start", check=False))
        proc = self.git("-C", repo, "push", "-q", "origin", "feature/start:main", check=False)
        self.assertRefused(proc, "push to 'main' refused")

    def test_the_first_push_also_scans_the_content(self):
        repo = self.make("fresh-bad")
        write(repo / "x.txt", "see %s\n" % self.root.as_posix())
        self.git("-C", repo, "add", "x.txt")
        self.git("-C", repo, "commit", "-q", "--no-verify", "-m", "chore: start")
        proc = self.git("-C", repo, "push", "-q", "origin", "feature/start:main", check=False)
        self.assertRefused(proc, "local path")

    def test_a_remote_that_does_not_answer_is_not_empty(self):
        repo = self.make("fresh-gone")
        self.assertAccepted(self.commit_file(repo, "a.txt", "a", "chore: start"))
        missing = self.tmp / "remotes" / "missing.git"
        self.git("-C", repo, "remote", "set-url", "origin", missing)
        proc = self.git("-C", repo, "push", "-q", "origin", "feature/start:main", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(missing.exists())


@needs_git
class MergeTest(GitCase):
    def test_what_a_merge_brings_does_not_block_and_the_resolution_is_checked(self):
        repo = self.new_repo("demo")
        write(repo / "conf.txt", "base line\n")
        self.git("-C", repo, "add", "conf.txt")
        self.git("-C", repo, "commit", "-q", "--no-verify", "-m", "chore: conf")
        self.git("-C", repo, "branch", "-q", "feature/merge")
        # A teammate adds their agent configuration on main.
        write(repo / ".claude" / "settings.json", "{}\n")
        write(repo / "conf.txt", "base line\nteam line\n")
        self.git("-C", repo, "add", ".")
        self.git("-C", repo, "commit", "-q", "--no-verify", "-m", "chore: team changes")
        self.git("-C", repo, "switch", "-q", "feature/merge")
        write(repo / "conf.txt", "base line\nour line\n")
        self.git("-C", repo, "commit", "-q", "-am", "feat: our line")
        self.git("-C", repo, "merge", "-q", "main", check=False)
        write(repo / "conf.txt", "base line\nour line\nteam line\nsee %s\n" % self.root.as_posix())
        self.git("-C", repo, "add", "conf.txt")
        self.assertRefused(self.git("-C", repo, "commit", "-q", "--no-edit", check=False), "local path")
        write(repo / "conf.txt", "base line\nour line\nteam line\n")
        self.git("-C", repo, "add", "conf.txt")
        self.assertAccepted(self.git("-C", repo, "commit", "-q", "--no-edit", check=False))


@needs_git
class MergePushTest(GitCase):
    """pre-push and merge commits made with --no-verify."""

    def setUp(self):
        super().setUp()
        self.repo = self.new_repo("demo")
        write(self.repo / "conf.txt", "base line\n")
        self.git("-C", self.repo, "add", "conf.txt")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "chore: conf")
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "main")
        self.git("-C", self.repo, "switch", "-q", "-c", "feature/merge")
        write(self.repo / "conf.txt", "base line\nour line\n")
        self.assertAccepted(self.git("-C", self.repo, "commit", "-q", "-am", "feat: ours", check=False))
        self.git("-C", self.repo, "push", "-q", "origin", "feature/merge")
        # A teammate's work on main, with their agent configuration.
        self.git("-C", self.repo, "switch", "-q", "main")
        write(self.repo / ".claude" / "settings.json", "{}\n")
        write(self.repo / "conf.txt", "base line\nteam line\n")
        self.git("-C", self.repo, "add", ".")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "chore: team")
        self.git("-C", self.repo, "push", "-q", "--no-verify", "origin", "main")
        self.git("-C", self.repo, "switch", "-q", "feature/merge")
        self.git("-C", self.repo, "merge", "-q", "main", check=False)

    def finish(self, content, extra=None):
        write(self.repo / "conf.txt", content)
        self.git("-C", self.repo, "add", "conf.txt")
        if extra:
            write(self.repo / extra[0], extra[1])
            self.git("-C", self.repo, "add", extra[0])
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "--no-edit")
        return self.git("-C", self.repo, "push", "-q", "origin", "feature/merge", check=False)

    def test_a_clean_merge_is_pushed_although_main_brought_agent_configuration(self):
        self.assertAccepted(self.finish("base line\nour line\nteam line\n"))

    def test_a_conflict_resolution_with_a_local_path_is_caught(self):
        self.assertRefused(self.finish("base line\nour line\nsee %s\n" % self.root.as_posix()), "local path")

    def test_a_file_added_in_the_merge_is_caught(self):
        self.assertRefused(self.finish("base line\nour line\nteam line\n", ("AGENTS.md", "rules\n")),
                           "forbidden path")


@needs_git
class FakedLocationTest(GitCase):
    """GIT_DIR and GIT_WORK_TREE cannot borrow another repo's profile."""

    def test_the_work_folder_as_work_tree_of_a_child_gets_every_rule(self):
        repo = self.new_repo("demo")
        self.git("-C", repo, "switch", "-q", "-c", "feature/x")
        write(self.root / "AGENTS.md", "rules\n")
        env = dict(os.environ, GIT_DIR=str(repo / ".git"), GIT_WORK_TREE=str(self.root))
        self.git("-C", self.root, "add", "AGENTS.md", env=env)
        proc = self.git("-C", self.root, "commit", "-q", "-m", "docs: rules", check=False, env=env)
        self.assertRefused(proc, "forbidden path")

    def test_a_repo_cannot_borrow_the_agents_profile_of_another(self):
        write(self.root / "catalog" / "profiles.tsv", "tool\tagents\tits subject is agents\n")
        tool = self.new_repo("tool")
        other = self.new_repo("other")
        self.git("-C", other, "switch", "-q", "-c", "feature/x")
        write(tool / "AGENTS.md", "rules\n")
        env = dict(os.environ, GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(tool))
        self.git("-C", tool, "add", "AGENTS.md", env=env)
        proc = self.git("-C", tool, "commit", "-q", "-m", "docs: rules", check=False, env=env)
        self.assertRefused(proc, "forbidden path")


@needs_git
class ProfileTest(GitCase):
    def test_the_work_folder_versions_its_agent_configuration_but_not_credentials(self):
        self.init(self.root)
        from issue_to_merge.repos import install_hooks
        install_hooks(self.root, self.root)
        write(self.root / ".gitignore", "repos/\n.itm/\n")
        self.git("-C", self.root, "add", ".gitignore", "itm.env")
        self.git("-C", self.root, "commit", "-q", "--no-verify", "-m", "chore: start")
        self.assertRefused(self.commit_file(self.root, "notes.md", "a note"), "'main'")
        self.reset(self.root)
        self.git("-C", self.root, "switch", "-q", "-c", "feature/rules")
        self.assertAccepted(self.commit_file(self.root, "CLAUDE.md", "@AGENTS.md"))
        self.assertAccepted(self.commit_file(self.root, "knowledge/n.md", "copied from the parent repo"))
        self.assertRefused(self.commit_file(self.root, "knowledge/k.md", 'token = "%s"' % TOKEN), "credential")
        self.reset(self.root)
        self.assertRefused(self.commit_file(self.root, "knowledge/p.md", "see %s/x" % self.root.as_posix()),
                           "local path")

    def test_a_worktree_of_the_work_folder_has_its_profile(self):
        self.init(self.root)
        from issue_to_merge.repos import install_hooks
        install_hooks(self.root, self.root)
        write(self.root / "README.md", "work\n")
        self.git("-C", self.root, "add", "README.md")
        self.git("-C", self.root, "commit", "-q", "--no-verify", "-m", "chore: start")
        outside = self.tmp / "elsewhere" / "rules"
        self.git("-C", self.root, "worktree", "add", "-q", "-b", "feature/wt", outside, "HEAD")
        self.assertAccepted(self.commit_file(outside, "AGENTS.md", "rules for the agents"))

    def test_the_agents_profile_lets_a_repo_version_agent_configuration(self):
        write(self.root / "catalog" / "profiles.tsv", "tool\tagents\tits subject is agents\n")
        tool = self.new_repo("tool")
        other = self.new_repo("other")
        for repo in (tool, other):
            self.git("-C", repo, "switch", "-q", "-c", "feature/x")
        self.assertAccepted(self.commit_file(tool, "AGENTS.md", "rules for the agents"))
        self.assertAccepted(self.commit_file(tool, ".claude/settings.json", "{}"))
        self.assertAccepted(self.git("-C", tool, "push", "-q", "origin", "feature/x", check=False))
        self.assertRefused(self.commit_file(tool, "docs/e.md", "see %s" % self.root.as_posix()), "local path")
        self.reset(tool)
        self.assertRefused(self.commit_file(tool, "docs/f.md", 'token = "%s"' % TOKEN), "credential")
        self.reset(tool)
        self.assertRefused(self.commit_file(tool, "secret-data/g.json", "{}"), "forbidden path")
        self.reset(tool)
        self.assertRefused(self.commit_file(other, "AGENTS.md", "rules"), "forbidden path")
        self.reset(other)

    def test_outside_repos_the_same_name_has_no_profile(self):
        write(self.root / "catalog" / "profiles.tsv", "tool\tagents\tits subject is agents\n")
        outside = self.new_repo("tool", folder=self.tmp / "elsewhere")
        self.git("-C", outside, "switch", "-q", "-c", "feature/x")
        self.assertRefused(self.commit_file(outside, "AGENTS.md", "rules"), "forbidden path")

    def test_a_worktree_per_issue_shares_the_profile_and_a_fake_one_does_not(self):
        write(self.root / "catalog" / "profiles.tsv", "tool\tagents\tits subject is agents\n")
        tool = self.new_repo("tool")
        other = self.new_repo("other")
        real = self.root / "repos" / ".wt" / "tool-3"
        self.git("-C", tool, "worktree", "add", "-q", "-b", "fix/3-guide", real, "HEAD")
        self.assertAccepted(self.commit_file(real, "CLAUDE.md", "@AGENTS.md"))
        fake = self.root / "repos" / ".wt" / "tool-8"
        self.git("-C", other, "worktree", "add", "-q", "-b", "fix/8-fake", fake, "HEAD")
        self.assertRefused(self.commit_file(fake, "AGENTS.md", "rules"), "forbidden path")

    def test_a_malformed_profile_list_refuses_every_commit(self):
        write(self.root / "catalog" / "profiles.tsv", "tool\teverything\treason\n")
        repo = self.new_repo("demo")
        self.git("-C", repo, "switch", "-q", "-c", "feature/x")
        self.assertRefused(self.commit_file(repo, "a.txt", "normal content"), "profiles.tsv")
        self.reset(repo)
        write(self.root / "catalog" / "profiles.tsv", "")
        self.assertAccepted(self.commit_file(repo, "a.txt", "normal content"))


@needs_git
class LeakPhrasesTest(GitCase):
    def test_an_extra_phrase_is_refused_in_content_and_messages(self):
        repo = self.new_repo("demo")
        self.git("-C", repo, "switch", "-q", "-c", "feature/x")
        self.assertAccepted(self.commit_file(repo, "a.md", "copiado de la carpeta padre"))
        write(self.root / "catalog" / "leak-phrases.tsv", "carpeta padre\tthe same leak in Spanish\n")
        self.assertRefused(self.commit_file(repo, "b.md", "copiado de la Carpeta Padre"), "work folder leak")
        self.reset(repo)
        self.assertRefused(self.commit_file(repo, "c.md", "normal", message="docs: de la carpeta padre"),
                           "work folder leak")
        self.reset(repo)
        self.assertRefused(self.commit_file(repo, "docs/carpeta padre.md", "normal"), "forbidden path")

    def test_the_agents_profile_is_not_checked_for_them(self):
        write(self.root / "catalog" / "profiles.tsv", "tool\tagents\tits subject is agents\n")
        write(self.root / "catalog" / "leak-phrases.tsv", "carpeta padre\tthe same leak in Spanish\n")
        tool = self.new_repo("tool")
        self.git("-C", tool, "switch", "-q", "-c", "feature/x")
        self.assertAccepted(self.commit_file(tool, "a.md", "copiado de la carpeta padre"))

    def test_a_malformed_list_refuses_every_commit_naming_the_line(self):
        write(self.root / "catalog" / "leak-phrases.tsv", "# extra\ncarpeta padre\n")
        repo = self.new_repo("demo")
        self.git("-C", repo, "switch", "-q", "-c", "feature/x")
        self.assertRefused(self.commit_file(repo, "a.txt", "normal content"), "leak-phrases.tsv:2:")
        self.reset(repo)
        write(self.root / "catalog" / "leak-phrases.tsv", "")
        self.assertAccepted(self.commit_file(repo, "a.txt", "normal content"))


@needs_git
class NativeHookTest(GitCase):
    def test_the_repos_own_hook_runs_after_the_controls_and_can_refuse(self):
        repo = self.new_repo("demo", hooks=False)
        mark = self.tmp / "mark"
        own = repo / ".husky" / "_" / "pre-commit"
        write(own, '#!/bin/sh\necho chained > "%s"\n' % mark.as_posix())
        os.chmod(str(own), 0o755)
        self.git("-C", repo, "config", "core.hooksPath", ".husky/_")
        from issue_to_merge.repos import NATIVE_HOOKS_KEY, hooks_state, install_hooks
        install_hooks(self.root, repo)
        self.assertEqual(hooks_state(self.root, repo), "ok")
        self.assertEqual(self.git("-C", repo, "config", "--get", NATIVE_HOOKS_KEY).stdout.strip(), ".husky/_")
        self.git("-C", repo, "switch", "-q", "-c", "feature/x")
        self.assertAccepted(self.commit_file(repo, "h.txt", "normal"))
        self.assertTrue(mark.is_file())
        write(own, "#!/bin/sh\nexit 1\n")
        os.chmod(str(own), 0o755)
        self.assertRefused(self.commit_file(repo, "i.txt", "normal"), "the repo's own hook")

    def test_the_own_hook_does_not_run_when_a_control_refuses(self):
        repo = self.new_repo("demo", hooks=False)
        mark = self.tmp / "mark"
        own = repo / ".git" / "hooks" / "pre-commit"
        write(own, '#!/bin/sh\necho chained > "%s"\n' % mark.as_posix())
        os.chmod(str(own), 0o755)
        from issue_to_merge.repos import install_hooks
        install_hooks(self.root, repo)
        self.assertRefused(self.commit_file(repo, "a.txt", "on main"), "'main'")
        self.assertFalse(mark.exists())


@needs_git
class WriteHooksTest(GitCase):
    def test_every_hook_and_the_launcher_are_written(self):
        self.assertTrue(hooks_written(self.root))
        folder = self.root / ".itm" / "hooks"
        for name in HOOK_NAMES:
            text = (folder / name).read_text(encoding="utf-8")
            self.assertTrue(text.startswith("#!/bin/sh\n"))
            self.assertNotIn("\r", text)
            if os.name != "nt":
                self.assertTrue(os.access(str(folder / name), os.X_OK))
        python = (folder / "python").read_text(encoding="utf-8").strip()
        self.assertNotIn("\\", python)

    def test_a_link_or_a_file_in_place_of_the_folder_is_refused(self):
        from issue_to_merge.base import ItmError
        other = self.tmp / "other"
        write(other / "itm.env", "")
        write(other / ".itm" / "hooks", "a file")
        with self.assertRaises(ItmError):
            write_hooks(other)

    def test_a_broken_launcher_refuses(self):
        repo = self.new_repo("demo")
        self.git("-C", repo, "switch", "-q", "-c", "feature/x")
        write(self.root / ".itm" / "hooks" / "run_hook.py", "raise SystemExit(3)\n")
        proc = self.commit_file(repo, "a.txt", "normal")
        self.assertNotEqual(proc.returncode, 0)

    def test_without_any_python_the_shim_refuses(self):
        if os.name == "nt":
            self.skipTest("the shim is run by the sh of Git for Windows; checked on Linux")
        empty = self.tmp / "empty-path"
        empty.mkdir()
        write(self.root / ".itm" / "hooks" / "python", "/nonexistent/python\n")
        proc = subprocess.run([shutil.which("sh"), str(self.root / ".itm" / "hooks" / "pre-commit")],
                              env={"PATH": str(empty)}, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertRefused(proc, "no Python 3.8 or newer")


@needs_git
class RunTest(GitCase):
    """hooks.run without git around it."""

    def test_commit_msg_without_the_message_file_refuses(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(str(self.root))
        self.assertEqual(hooks.run(self.root, "commit-msg", []), 1)

    def test_a_hook_name_that_is_not_controlled_only_chains(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(str(self.tmp))
        self.assertEqual(hooks.run(Path(self.root), "post-checkout", []), 0)
