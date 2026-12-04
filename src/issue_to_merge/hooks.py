"""The git hooks of a work folder: the controls that apply to anyone who
commits in its repos, agent or person.

`itm hooks` writes .itm/hooks/ in the work folder and points core.hooksPath of
each repo there. Each hook is a short sh script that runs run_hook.py with the
Python that installed it (written next to them, in .itm/hooks/python), and
run_hook.py calls run() here with its own name:

  pre-commit        identity + work branch + added paths and lines
  pre-merge-commit  identity + work branch (what a merge brings already went
                    through its own control)
  commit-msg        the commit message
  pre-push          only work branches + authors + content and messages of
                    the commits that are on no remote yet. One exception:
                    creating main on an empty remote (initializing a new repo)

After the controls, the repo's own hook runs, if there is one (husky or
another), so its flows keep working. The other hook names only chain that
own hook.

The profile of the repo comes from where it really is, not from a variable:

  child        a repo in repos/ (or a worktree of one, repos/.wt/<repo>-<n>),
               or any other repo: every rule; a repo with the "agents" profile
               (catalog/profiles.tsv) may version agent configuration
  work-folder  the work folder's own repo, or a worktree of it: work branches
               and pull requests like a child; its content versions its own
               agent configuration and names itself

Naming agents or AI is allowed everywhere. The controls are identity, branch,
credentials, local paths and that agent configuration is not copied into a
repo. The only way around them is --no-verify, which an agent must never use.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import config
from . import gitutil as git
from .base import ItmError
from .policy import COMMIT_MARKER, MESSAGE_MARKER, Checks, Policy, Sample
from .repos import (NATIVE_HOOKS_KEY, branch_is_allowed_work, branch_is_protected, checks_for_child, child_of,
                    email_matches, hooks_dir, is_work_folder, repos_dir, same_path)

CONTROLLED = ("pre-commit", "pre-merge-commit", "commit-msg", "pre-push")
# Every hook name that gets a script: the controlled ones and the ones that
# only chain the repo's own hook.
HOOK_NAMES = (
    "applypatch-msg", "commit-msg", "post-applypatch", "post-checkout", "post-commit", "post-merge",
    "post-rewrite", "pre-applypatch", "pre-auto-gc", "pre-commit", "pre-merge-commit", "pre-push",
    "pre-rebase", "prepare-commit-msg",
)
LAUNCHER = "run_hook.py"
PYTHON_FILE = "python"
# --text: a file that git takes as binary (a NUL byte, a -diff attribute) is
# scanned too, instead of "Binary files differ".
DIFF_ARGS = ["--text", "--no-color", "--no-ext-diff", "--no-textconv", "-U0",
             "--src-prefix=a/", "--dst-prefix=b/", "--diff-filter=ACMR"]
ZERO_SHA = re.compile(r"^0+$")
PREFIX = "[itm]"

_SHIM = """\
#!/bin/sh
# issue-to-merge hook, written by `itm hooks`: runs the controls of the work
# folder with the Python recorded in ./python (or python3, python, py -3).
# Do not edit it and never skip it with --no-verify.
case "$0" in */*) dir=${0%/*} ;; *) dir=. ;; esac
name=${0##*/}
py=""
[ -f "$dir/python" ] && IFS= read -r py < "$dir/python"
if [ -n "$py" ] && [ -x "$py" ]; then
  exec "$py" "$dir/run_hook.py" "$name" "$@"
fi
for cand in python3 python "py -3"; do
  if $cand -c 'import sys; sys.exit(sys.version_info < (3, 8))' >/dev/null 2>&1; then
    exec $cand "$dir/run_hook.py" "$name" "$@"
  fi
done
echo "" >&2
echo "[itm] $name refused: no Python 3.8 or newer was found to run the hooks. Run itm hooks again." >&2
exit 1
"""

_LAUNCHER = """\
# Written by `itm hooks`: runs the issue-to-merge controls for the git hook
# named in the first argument, from the package that installed it. Do not
# edit it: `itm hooks` writes it again.
import sys
from pathlib import Path

sys.path.insert(0, {package_parent!r})
from issue_to_merge import hooks  # noqa: E402

sys.exit(hooks.run(Path(__file__).resolve().parent.parent.parent, sys.argv[1], sys.argv[2:]))
"""


class HookFail(Exception):
    pass


# --- Writing the hooks ------------------------------------------------------

def _replace(path, content, mode=None):
    """Write a file in one step (a git run never sees half a hook), never
    through a link."""
    temporary = str(path) + ".tmp"
    if os.path.lexists(temporary):
        os.unlink(temporary)
    with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    if mode is not None:
        os.chmod(temporary, mode)
    os.replace(temporary, str(path))


def write_hooks(root, python=None):
    """Write .itm/hooks/ of the work folder: the sh script of each hook name,
    the launcher and the Python that runs them (this one by default). Safe to
    run again: it rewrites them with the installed version."""
    folder = hooks_dir(root)
    if os.path.islink(str(folder)) or (folder.exists() and not folder.is_dir()):
        raise ItmError("%s is not a folder: the hooks were not written." % folder)
    folder.mkdir(parents=True, exist_ok=True)
    package_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _replace(folder / LAUNCHER, _LAUNCHER.format(package_parent=package_parent))
    _replace(folder / PYTHON_FILE, Path(python or sys.executable).as_posix() + "\n")
    for name in HOOK_NAMES:
        _replace(folder / name, _SHIM, 0o755)
    return folder


def hooks_written(root):
    """True if every hook script, the launcher and the Python file are there."""
    folder = hooks_dir(root)
    return all((folder / name).is_file() for name in HOOK_NAMES + (LAUNCHER, PYTHON_FILE))


# --- The context of one run -------------------------------------------------

def _print_findings(findings):
    for line in findings:
        print(line, file=sys.stderr)


class Context:
    def __init__(self, root, name):
        self.root = Path(root)
        self.name = name
        self.cfg = config.load(self.root)
        if not config.config_present(self.cfg):
            raise HookFail("the work folder has no identity configured (%s). Run itm setup at %s."
                           % (config.CONFIG_FILE, self.root))
        self.top = git.out(["rev-parse", "--show-toplevel"])
        self.common = _common_dir()
        # GIT_DIR or GIT_WORK_TREE can put the work tree of one repo on top of
        # another repository: the profile needs both, the work tree's real
        # location and the repository the commit goes to, to agree.
        if (is_work_folder(self.root, self.top) and self.common is not None
                and same_path(self.common, self.root / ".git")):
            self.profile = "work-folder"
        else:
            self.profile = "child"
        self.policy = Policy(self.root)

    def content_checks(self):
        """The families that apply to the CONTENT, by profile. Messages are
        always checked with all of them. A malformed profile list lets nothing
        through."""
        if self.profile == "work-folder":
            return Checks(leak_phrases=False, agent_paths=False)
        name = child_of(self.root, self.top)
        if not name or self.common is None or not same_path(self.common, repos_dir(self.root) / name / ".git"):
            return Checks()  # not a repo of the work folder, or a mismatch: every family
        try:
            return checks_for_child(self.root, self.top)
        except ValueError as error:
            raise HookFail("%s. Fix the list in the work folder." % error)

    def repo_name(self):
        return Path(self.top).name if self.top else "<repo>"


# --- Controls ---------------------------------------------------------------

def _common_dir():
    """The absolute common git dir of the repository the hook runs for, or
    None if git cannot tell."""
    common = git.out(["rev-parse", "--git-common-dir"])
    if not common:
        return None
    return Path(os.path.abspath(common))


def _ident(who):
    ident = git.out(["var", who])
    if ident is None:
        raise HookFail("%s could not be resolved." % who)
    email = ident.split("<", 1)[1].split(">", 1)[0] if "<" in ident else ""
    name = ident.split(" <", 1)[0]
    return email, name


def check_identity(ctx):
    for who in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        email, name = _ident(who)
        label = who[:-len("_IDENT")]
        if not email_matches(email, ctx.cfg.git_email):
            raise HookFail('the e-mail of %s is "%s" and the work folder requires "%s". Run itm hooks %s or check '
                           "GIT_AUTHOR_EMAIL/GIT_COMMITTER_EMAIL." % (label, email, ctx.cfg.git_email, ctx.repo_name()))
        if ctx.cfg.git_name and name != ctx.cfg.git_name:
            raise HookFail('the name of %s is "%s" and the work folder requires "%s".' % (label, name, ctx.cfg.git_name))


def hook_branch():
    """The current branch. During a rebase HEAD is detached: the branch being
    rebased is used."""
    branch = git.out(["symbolic-ref", "--quiet", "--short", "HEAD"])
    if branch:
        return branch
    git_dir = git.out(["rev-parse", "--git-dir"]) or ".git"
    for name in ("rebase-merge/head-name", "rebase-apply/head-name"):
        head_file = Path(git_dir) / name
        if head_file.is_file():
            value = head_file.read_text(encoding="utf-8", errors="replace").strip()
            return value[len("refs/heads/"):] if value.startswith("refs/heads/") else value
    return ""


def check_branch(ctx):
    branch = hook_branch()
    if not branch:
        raise HookFail("detached HEAD: commit from a feature/*, fix/* or hotfix/* branch.")
    if branch_is_protected(branch) or not branch_is_allowed_work(branch):
        raise HookFail("the branch '%s' takes no commits. Create a work branch feature/*, fix/* or hotfix/*."
                       % branch)


def check_staged(ctx):
    findings = []
    # When a merge with conflicts is concluded, the diff against HEAD carries
    # everything that comes from the other branch (other people's work, which
    # already went through its own control). Against MERGE_HEAD only this
    # branch and the resolution of the conflict show.
    base = ["MERGE_HEAD"] if git.ok(["rev-parse", "-q", "--verify", "MERGE_HEAD"]) else []
    checks = ctx.content_checks()

    paths = git.run(["-c", "core.quotePath=false", "diff", "--cached", "--name-only", "--diff-filter=AR"] + base)
    if paths.returncode != 0:
        raise HookFail("the staged paths could not be read.")
    findings += ctx.policy.scan_paths(paths.stdout.splitlines(), checks)

    diff = git.run(["-c", "core.quotePath=false", "diff", "--cached"] + DIFF_ARGS + base)
    if diff.returncode != 0:
        raise HookFail("the staged diff could not be read.")
    sample = Sample()
    sample.add_diff(diff.stdout)
    findings += ctx.policy.scan(sample, checks)
    if findings:
        _print_findings(findings)
        raise HookFail("the staged changes have forbidden paths, work folder leaks or credentials (details above).")


def check_message(ctx, message_file):
    comment = git.out(["config", "--get", "core.commentChar"]) or ""
    if comment in ("", "auto"):
        comment = "#"
    scissors = comment + " ------------------------ >8 ------------------------"
    try:
        raw = Path(message_file).read_text(encoding="utf-8", errors="replace")
    except OSError:
        raise HookFail("the commit message could not be read.")
    # The diff that "git commit -v" adds below the scissors is dropped. The
    # comment lines are scanned too: with -m or -F git keeps them in the
    # message, and the hook cannot tell which cleanup mode applies.
    kept = []
    for line in raw.splitlines():
        if line.startswith(scissors):
            break
        kept.append(line)
    sample = Sample()
    sample.add_text("\n".join(kept), "commit message")
    findings = ctx.policy.scan(sample, Checks())
    if findings:
        _print_findings(findings)
        raise HookFail("the commit message has work folder leaks or credentials (details above).")


def check_outgoing(ctx, tip):
    pending = git.run(["rev-list", "-n", "1", tip, "--not", "--remotes"])
    if pending.returncode != 0:
        raise HookFail("the commits to push could not be listed.")
    if not pending.stdout.strip():
        return
    findings = []
    checks = ctx.content_checks()
    authors = git.run(["log", "--format=%H%x09%ae%x09%ce", tip, "--not", "--remotes"])
    if authors.returncode != 0:
        raise HookFail("the authors of the commits to push could not be read.")
    for line in authors.stdout.splitlines():
        sha, author, committer = (line.split("\t") + ["", ""])[:3]
        if not email_matches(author, ctx.cfg.git_email) or not email_matches(committer, ctx.cfg.git_email):
            findings.append("  foreign author | commit %s: author %s, committer %s" % (sha[:10], author, committer))

    paths = git.run(["-c", "core.quotePath=false", "log", "--format=", "--name-only", "--diff-filter=AR",
                     tip, "--not", "--remotes"])
    if paths.returncode != 0:
        raise HookFail("the paths of the commits to push could not be read.")
    findings += ctx.policy.scan_paths(paths.stdout.splitlines(), checks)

    # Content, with the families of the profile.
    content = git.run(["-c", "core.quotePath=false", "log", "-p"] + DIFF_ARGS
                      + ["--format=" + COMMIT_MARKER + "%H", tip, "--not", "--remotes"])
    if content.returncode != 0:
        raise HookFail("the content of the commits to push could not be read.")
    sample = Sample()
    sample.add_diff(content.stdout)
    findings += ctx.policy.scan(sample, checks)

    # Merge commits: git log -p shows no diff for them. --remerge-diff shows
    # what the merge recorded beyond the automatic merge (a conflict
    # resolution, a file added in the merge), not what the other branch
    # brought, which went through its own control.
    merges = git.run(["rev-list", "--merges", tip, "--not", "--remotes"])
    if merges.returncode != 0:
        raise HookFail("the merge commits to push could not be listed.")
    if merges.stdout.strip():
        merged_paths = git.run(["-c", "core.quotePath=false", "log", "--merges", "--remerge-diff", "--format=",
                                "--name-only", "--diff-filter=AR", tip, "--not", "--remotes"])
        merged = git.run(["-c", "core.quotePath=false", "log", "--merges", "--remerge-diff"] + DIFF_ARGS
                         + ["--format=" + COMMIT_MARKER + "%H", tip, "--not", "--remotes"])
        if merged_paths.returncode != 0 or merged.returncode != 0:
            raise HookFail("what the merge commits to push add could not be read (git 2.36 or newer is needed "
                           "for --remerge-diff).")
        findings += ctx.policy.scan_paths(merged_paths.stdout.splitlines(), checks)
        sample = Sample()
        sample.add_diff(merged.stdout)
        findings += ctx.policy.scan(sample, checks)

    # Messages, always with all of them.
    messages = git.run(["log", "--format=" + MESSAGE_MARKER + "%H%n%B", tip, "--not", "--remotes"])
    if messages.returncode != 0:
        raise HookFail("the messages of the commits to push could not be read.")
    sample = Sample()
    sample.add_messages(messages.stdout)
    findings += ctx.policy.scan(sample, Checks())

    if findings:
        _print_findings(findings)
        raise HookFail("the commits to push have foreign authors, forbidden paths, work folder leaks or credentials "
                       "(details above).")


def remote_is_empty(ctx, url):
    """A new repo is initialized by creating main with the first push. It is
    allowed only if the remote has no branch at all: it is checked against the
    remote itself and, if it does not answer, the push is refused."""
    result = git.run(git.net_args(ctx.cfg) + ["ls-remote", "--heads", url], env=git.quiet_env())
    return result.returncode == 0 and not result.stdout.strip()


def check_push(ctx, url, stdin_data):
    for line in stdin_data.splitlines():
        parts = line.split()
        if not parts:
            continue
        if len(parts) < 4:
            raise HookFail("a ref line that is not understood: %s" % line)
        local_ref, local_sha, remote_ref, remote_sha = parts[:4]
        if remote_ref.startswith("refs/heads/"):
            branch = remote_ref[len("refs/heads/"):]
        elif remote_ref.startswith("refs/tags/"):
            raise HookFail("tags are not pushed (%s): a version is published on GitHub, on the merged default "
                           "branch." % remote_ref[len("refs/tags/"):])
        else:
            raise HookFail("target not allowed: %s." % remote_ref)

        deleting = bool(ZERO_SHA.match(local_sha))
        creating = bool(ZERO_SHA.match(remote_sha))

        if branch == "main" and creating and not deleting and remote_is_empty(ctx, url):
            check_outgoing(ctx, local_sha)
            continue

        if branch_is_protected(branch) or not branch_is_allowed_work(branch):
            raise HookFail("push to '%s' refused. Only feature/*, fix/* or hotfix/* branches are pushed; "
                           "the change reaches %s through a pull request." % (branch, branch))

        # Deleting a remote work branch uploads no content.
        if deleting:
            continue
        check_outgoing(ctx, local_sha)


# --- The repo's own hook ----------------------------------------------------

def _find_sh():
    found = shutil.which("sh")
    if found:
        return found
    # Outside Git Bash: the sh of Git for Windows, next to its exec-path.
    exec_path = git.out(["--exec-path"])
    if exec_path:
        candidate = Path(exec_path).parents[2] / "usr" / "bin" / "sh.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def run_native(root, name, args, stdin_data):
    native = git.out(["config", "--local", "--get", NATIVE_HOOKS_KEY])
    if not native:
        common = git.out(["rev-parse", "--git-common-dir"])
        if not common:
            return 0
        native = os.path.join(common, "hooks")
    hook = Path(native) / name
    if not hook.is_file() or same_path(hook.parent, hooks_dir(root)):
        return 0

    if os.name != "nt" and os.access(str(hook), os.X_OK):
        command = [str(hook)]
    elif os.name != "nt":
        return 0  # git does not run a hook that is not executable either
    else:
        sh = _find_sh()
        if not sh:
            print("\n%s %s refused: the repo has a hook of its own (%s) and no sh was found to run it.\n"
                  % (PREFIX, name, hook), file=sys.stderr)
            return 1
        command = [sh, str(hook)]
    status = subprocess.run(command + list(args),
                            input=stdin_data if name == "pre-push" else None,
                            universal_newlines=True).returncode
    if status != 0:
        print("\n%s %s refused by the repo's own hook (%s), not by the issue-to-merge controls.\n"
              % (PREFIX, name, hook), file=sys.stderr)
    return status


# --- Entry ------------------------------------------------------------------

def run(root, name, args):
    """Run the hook `name` for the work folder `root` (where the launcher
    lives). Returns the exit code for git."""
    # The stdin of pre-push carries the refs: it is read whole before any git
    # runs, to hand it to the repo's own hook afterwards.
    stdin_data = sys.stdin.read() if name == "pre-push" else ""
    try:
        if name in CONTROLLED:
            ctx = Context(root, name)
            if name in ("pre-commit", "pre-merge-commit"):
                check_identity(ctx)
                check_branch(ctx)
                if name == "pre-commit":
                    check_staged(ctx)
            elif name == "commit-msg":
                if not args:
                    raise HookFail("git did not pass the message file.")
                check_message(ctx, args[0])
            elif name == "pre-push":
                check_push(ctx, args[1] if len(args) > 1 else "", stdin_data)
    except HookFail as fail:
        print("\n%s %s refused: %s" % (PREFIX, name, fail), file=sys.stderr)
        print("%s Fix the cause; do not use --no-verify.\n" % PREFIX, file=sys.stderr)
        return 1
    except ItmError as error:
        print("\n%s %s refused: %s\n" % (PREFIX, name, error), file=sys.stderr)
        return 1
    return run_native(root, name, args, stdin_data)
