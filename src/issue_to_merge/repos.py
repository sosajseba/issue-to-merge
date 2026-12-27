"""The repos of a work folder: where they live, their identity, their hooks,
their SSH command and the branch policy.

Each subfolder of repos/ with a .git is an independent repo. The hooks are
not copied into the repo: core.hooksPath points to .itm/hooks/ of the work
folder, written by `itm hooks`. If the repo already had hooks of its own
(husky, for example), their path is kept in itm.nativeHooksPath and the
dispatcher runs them after the controls.

A work branch per issue can live in its own worktree, repos/.wt/<repo>-<n>: it
shares the configuration of the clone (identity, hooks, SSH) and the commands
name it <repo>@<n>. The profile of the repo is looked up by the repo; locks go
by the worktree.

The work folder is a git repository too, and its changes follow the same
circuit under a reserved name: work-folder for the folder itself, and
work-folder@<slug> for a branch in its own worktree, .itm/wt/<slug>, so that
the folder never switches branch while other sessions read its rules. No repo
of repos/ can take that name.
"""
import os
import re
import shutil
from pathlib import Path

from . import gitutil as git
from .base import ItmError, info
from .config import STATE_DIR, require_config
from .policy import Checks, checks_for_profile, load_profiles

# Branch policy: commits only on work branches, and everything reaches the
# default branch through a pull request.
PROTECTED_BRANCHES = ("main", "master", "develop")
WORK_BRANCH_RE = re.compile(r"^(feature|fix|hotfix)/\S+$")

REPOS = "repos"
WORKTREES = ".wt"
# The local git setting that keeps the repo's own hooks path.
NATIVE_HOOKS_KEY = "itm.nativeHooksPath"

WORKTREE_NAME_RE = re.compile(r"^(?P<repo>[A-Za-z0-9_.-]+)@(?P<n>[0-9]+)$")
WORKTREE_DIR_RE = re.compile(r"^(?P<repo>[A-Za-z0-9_.-]+)-(?P<n>[0-9]+)$")
REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
# A work branch whose slug starts with an issue number: fix/12-short-name.
ISSUE_BRANCH_RE = re.compile(r"^(feature|fix|hotfix)/(?P<n>[0-9]+)-\S+$")

# The work folder's own repo, by its reserved name, and its worktrees in
# .itm/wt/<slug>, named work-folder@<slug>.
WORK_FOLDER = "work-folder"
WORK_FOLDER_WT_NAME_RE = re.compile(r"^work-folder@(?P<slug>[A-Za-z0-9][A-Za-z0-9._-]*)$")
WORK_FOLDER_WT_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# The local files a worktree needs from the clone: the ones git ignores that
# set up the environment (dev.env, .env, .env.local, config.local). itm branch
# copies them into a new worktree, and the cleanup keeps a merged worktree
# whose copy differs from the clone's.
LOCAL_FILES = re.compile(r"(^|/)(\.env(\.[^/]+)?|[^/]+\.env|[^/]+\.local)$")


def repos_dir(root):
    return Path(root) / REPOS


def worktrees_dir(root):
    return Path(root) / REPOS / WORKTREES


def hooks_dir(root):
    return Path(root) / STATE_DIR / "hooks"


def work_folder_worktrees_dir(root):
    return Path(root) / STATE_DIR / "wt"


def is_work_folder_name(name):
    """True if `name` names the work folder or a worktree of it."""
    return name == WORK_FOLDER or bool(WORK_FOLDER_WT_NAME_RE.match(name or ""))


def work_folder_worktree_of(root, top):
    """The slug if `top` is a worktree of the work folder in .itm/wt/<slug>,
    recognized on disk as git builds it (is_work_folder); None otherwise."""
    if not top or same_path(top, root):
        return None
    top = Path(top)
    if not same_path(top.parent, work_folder_worktrees_dir(root)) or not WORK_FOLDER_WT_SLUG_RE.match(top.name):
        return None
    return top.name if is_work_folder(root, top) else None


def norm(path):
    """A comparable form of a path: absolute, without links and, on Windows,
    without telling case or slash kinds apart."""
    return os.path.normcase(os.path.realpath(str(path)))


def same_path(a, b):
    return norm(a) == norm(b)


# --- Where a repo is --------------------------------------------------------

def worktree_of(root, top):
    """(repo, number) if `top` is a worktree of a repo of the work folder: it
    lives in repos/.wt/<repo>-<n> and git says it belongs to repos/<repo>.
    None otherwise. The folder name alone is not enough."""
    if not top:
        return None
    top = Path(top)
    if not same_path(top.parent, worktrees_dir(root)):
        return None
    m = WORKTREE_DIR_RE.match(top.name)
    if not m:
        return None
    common = git.out(["-C", top, "rev-parse", "--git-common-dir"])
    if not common or not same_path(top / common, repos_dir(root) / m.group("repo") / ".git"):
        return None
    return m.group("repo"), m.group("n")


def child_of(root, top):
    """The name of the repo of the work folder that `top` is (repos/<name>, or
    a worktree of it), recognized by its real location: no variable can fake
    it. None if it is not one."""
    if not top:
        return None
    if same_path(Path(top).parent, repos_dir(root)):
        return Path(top).name
    found = worktree_of(root, top)
    return found[0] if found else None


def is_work_folder(root, top):
    """True if `top` is the work folder's own repo or a worktree of it. A
    worktree is recognized on disk, as git builds it: its .git is a file
    "gitdir: <root>/.git/worktrees/<n>", and that folder points back to
    top/.git. git is not asked: GIT_DIR or GIT_COMMON_DIR in the environment
    would change its answer."""
    if not top:
        return False
    if same_path(top, root):
        return True
    marker = Path(top) / ".git"
    try:
        line = marker.read_text(encoding="utf-8", errors="replace").strip() if marker.is_file() else ""
    except OSError:
        return False
    if not line.startswith("gitdir:"):
        return False
    gitdir = Path(top, line[len("gitdir:"):].strip())
    if not same_path(gitdir.parent, Path(root) / ".git" / "worktrees"):
        return False
    try:
        back = (gitdir / "gitdir").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return False
    return same_path(Path(back), marker)


def checks_for_child(root, top):
    """The families that apply to the CONTENT and the paths of a repo of the
    work folder: those of its profile (catalog/profiles.tsv), or all of them.
    ValueError if the list is malformed: it fails closed for every repo."""
    table = load_profiles(root)
    name = child_of(root, top)
    return checks_for_profile(table.get(name)) if name else Checks()


def display_name(root, repo_dir):
    """work-folder or work-folder@<slug> for the work folder and its
    worktrees, <repo>@<n> for a worktree per issue, or the name of the
    repo."""
    if same_path(repo_dir, root):
        return WORK_FOLDER
    slug = work_folder_worktree_of(root, repo_dir)
    if slug:
        return "%s@%s" % (WORK_FOLDER, slug)
    found = worktree_of(root, repo_dir)
    if found:
        return "%s@%s" % found
    return Path(repo_dir).name


def issue_number(branch):
    """The issue number the slug of the branch starts with (fix/12-x gives
    "12"), or None."""
    m = ISSUE_BRANCH_RE.match(branch or "")
    return m.group("n") if m else None


def worktree_dir(root, repo, n):
    return worktrees_dir(root) / ("%s-%s" % (repo, n))


def worktrees(repo_dir):
    """The worktrees of a repo according to git, without the main one: dicts
    with path, branch (None if detached) and prunable (its folder is gone)."""
    listing = git.out(["-C", repo_dir, "worktree", "list", "--porcelain"]) or ""
    result = []
    for block in listing.replace("\r", "").split("\n\n"):
        entry = {"path": None, "branch": None, "prunable": False}
        for line in block.splitlines():
            if line.startswith("worktree "):
                entry["path"] = Path(line[len("worktree "):])
            elif line.startswith("branch refs/heads/"):
                entry["branch"] = line[len("branch refs/heads/"):]
            elif line == "prunable" or line.startswith("prunable "):
                entry["prunable"] = True
        if entry["path"] is not None:
            result.append(entry)
    return result[1:]


def list_repos(root):
    folder = repos_dir(root)
    if not folder.is_dir():
        return []
    # A link inside repos/ could point anywhere: it is not a repo of the work
    # folder.
    return sorted(d for d in folder.iterdir() if d.is_dir() and not d.is_symlink() and (d / ".git").exists())


def resolve_work_folder(root, name):
    """The top level of the work folder (work-folder) or of its worktree
    work-folder@<slug> (.itm/wt/<slug>). Fails if it is not a git repository,
    or the worktree does not exist or is not one of the work folder."""
    m = WORK_FOLDER_WT_NAME_RE.match(name or "")
    if not m:
        top = git.out(["-C", root, "rev-parse", "--show-toplevel"])
        if not top or not same_path(top, root):
            raise ItmError("The work folder %s is not the top of a git repository: it has no branches to work on."
                           % root)
        return Path(top).resolve()
    folder = work_folder_worktrees_dir(root) / m.group("slug")
    if not folder.is_dir() or not work_folder_worktree_of(root, folder):
        raise ItmError("There is no worktree %s of the work folder (%s). It is created with itm branch %s --branch "
                       "feature/%s --task ... --worktree." % (name, folder, WORK_FOLDER, m.group("slug")))
    return folder.resolve()


def resolve_repo(root, name):
    """The top level of the repo `name` (repos/<name>) or of the worktree
    <repo>@<n> (repos/.wt/<repo>-<n>); for the reserved names work-folder and
    work-folder@<slug>, the work folder or its worktree. Fails if it does not
    exist or is not a repo of the work folder."""
    if is_work_folder_name(name):
        return resolve_work_folder(root, name)
    m = WORKTREE_NAME_RE.match(name or "")
    if m:
        folder = worktrees_dir(root) / ("%s-%s" % (m.group("repo"), m.group("n")))
    elif REPO_NAME_RE.match(name or "") and name not in (".", ".."):
        folder = repos_dir(root) / name
    else:
        raise ItmError("%r is not a repo name: use the name of a folder in %s, or <repo>@<n>." % (name, REPOS))
    if not folder.is_dir():
        if m:
            raise ItmError("There is no worktree %s (%s). It is created with itm branch %s --branch fix/%s-<slug> "
                           "--task ... --worktree." % (name, folder, m.group("repo"), m.group("n")))
        raise ItmError("There is no repo %s in %s. Clone it with itm clone %s." % (name, folder.parent, name))
    top = git.out(["-C", folder, "rev-parse", "--show-toplevel"])
    if not top or not same_path(top, folder):
        raise ItmError("%s is not the top of a git repository." % folder)
    if not m and not same_path(Path(top).parent, repos_dir(root)):
        raise ItmError("%s is not directly inside %s." % (folder, repos_dir(root)))
    if m and not worktree_of(root, top):
        raise ItmError("%s is not a worktree of repos/%s." % (folder, m.group("repo")))
    return Path(top).resolve()


# --- Identity and hooks -----------------------------------------------------

def email_matches(left, right):
    return bool(left) and left.lower() == (right or "").lower()


def hooks_target(root):
    """The value of core.hooksPath for the work folder: an absolute path with
    forward slashes, which git understands on Windows and everywhere else."""
    return hooks_dir(root).resolve().as_posix()


def hooks_state(root, repo_dir):
    """"ok", "missing" or "other:<path>"."""
    current = git.out(["-C", repo_dir, "config", "--local", "--get", "core.hooksPath"]) or ""
    if not current:
        return "missing"
    if current.lower() == hooks_target(root).lower():
        return "ok"
    return "other:" + current


def identity_state(repo_dir, cfg):
    """"ok" or a description of what is off."""
    email = git.out(["-C", repo_dir, "config", "--local", "--get", "user.email"]) or ""
    if not email_matches(email, cfg.git_email):
        return 'user.email="%s"' % (email or "<empty>")
    if cfg.git_name:
        name = git.out(["-C", repo_dir, "config", "--local", "--get", "user.name"]) or ""
        if name != cfg.git_name:
            return 'user.name="%s"' % (name or "<empty>")
    return "ok"


def ensure_repo_config(root, repo_dir, cfg):
    """Put identity, hooks and SSH in order, and say what changed. The
    commands that operate a repo call it, so a husky that rewrote
    core.hooksPath is fixed on the next use. The hooks are written first if
    they are missing: core.hooksPath never points to an empty folder."""
    from .hooks import hooks_written, write_hooks
    require_config(cfg)
    name = display_name(root, repo_dir)
    if not hooks_written(root):
        write_hooks(root)
    state = identity_state(repo_dir, cfg)
    if state != "ok":
        apply_identity(repo_dir, cfg)
        info("Identity applied in %s (it was: %s)." % (name, state))
    state = hooks_state(root, repo_dir)
    if state != "ok":
        install_hooks(root, repo_dir)
        info("issue-to-merge hooks turned on in %s (it was: %s)." % (name, state))
    if ssh_state(repo_dir, cfg) == "missing":
        apply_ssh(repo_dir, cfg)
        info("SSH with the agent set in %s." % name)


def apply_identity(repo_dir, cfg):
    require_config(cfg)
    git.must(["-C", repo_dir, "config", "--local", "user.email", cfg.git_email])
    if cfg.git_name:
        git.must(["-C", repo_dir, "config", "--local", "user.name", cfg.git_name])


def install_hooks(root, repo_dir):
    target = hooks_target(root)
    current = git.out(["-C", repo_dir, "config", "--local", "--get", "core.hooksPath"]) or ""
    # A path of the repo's own (husky writes it again on every npm install) is
    # kept to chain it, never dropped.
    if current and current.lower() != target.lower():
        git.must(["-C", repo_dir, "config", "--local", NATIVE_HOOKS_KEY, current])
    git.must(["-C", repo_dir, "config", "--local", "core.hooksPath", target])


def uninstall_hooks(root, repo_dir):
    """Give the repo back its own hooks path. A hooks path that is not ours is
    left as it is."""
    if hooks_state(root, repo_dir) != "ok":
        return
    native = git.out(["-C", repo_dir, "config", "--local", "--get", NATIVE_HOOKS_KEY]) or ""
    if native:
        git.must(["-C", repo_dir, "config", "--local", "core.hooksPath", native])
        git.run(["-C", repo_dir, "config", "--local", "--unset", NATIVE_HOOKS_KEY])
    else:
        git.run(["-C", repo_dir, "config", "--local", "--unset", "core.hooksPath"])


# --- SSH --------------------------------------------------------------------
#
# On Windows, the ssh of Git for Windows does not talk to the Windows
# ssh-agent, the one that keeps the key between reboots: each repo uses
# Windows' OpenSSH. Elsewhere the system ssh is used, which reaches the agent
# through SSH_AUTH_SOCK. Both go in core.sshCommand of each repo: the global
# git configuration is not touched. In batch mode, without the key in the
# agent it fails at once instead of waiting for a passphrase nobody will type.

SSH_OPTIONS = "-o BatchMode=yes -o ConnectTimeout=15"


def system_ssh():
    """Windows' OpenSSH, or outside Windows the ssh of the PATH. None if there
    is none."""
    if os.name == "nt":
        exe = Path(os.environ.get("SystemRoot", "C:\\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
        return exe if exe.is_file() else None
    found = shutil.which("ssh")
    return Path(found) if found else None


def ssh_command():
    """The value of core.sshCommand, or None if it does not apply."""
    exe = system_ssh()
    return "%s %s" % (exe.as_posix(), SSH_OPTIONS) if exe else None


def ssh_state(repo_dir, cfg):
    """"ok", "missing", "own:<value>" (another value, respected) or "n/a"
    (https, or no ssh on the machine)."""
    wanted = ssh_command()
    if cfg.git_protocol != "ssh" or not wanted:
        return "n/a"
    current = git.out(["-C", repo_dir, "config", "--local", "--get", "core.sshCommand"]) or ""
    if not current:
        return "missing"
    return "ok" if current == wanted else "own:" + current


def apply_ssh(repo_dir, cfg):
    """Set the ssh command in the repo, if it applies and it has none of its
    own."""
    if ssh_state(repo_dir, cfg) == "missing":
        git.must(["-C", repo_dir, "config", "--local", "core.sshCommand", ssh_command()])


# --- Branches ---------------------------------------------------------------

def branch_is_protected(branch):
    return branch in PROTECTED_BRANCHES


def branch_is_allowed_work(branch):
    return bool(WORK_BRANCH_RE.match(branch or ""))


def branch_example(repo, branch=None, task=None, worktree=False):
    """A complete itm branch for `repo`, with what is already known."""
    if not branch_is_allowed_work(branch):
        # A name with a variable or a substitution says nothing here.
        known = branch if branch and not re.search(r"[$`]", branch) else ""
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", known).strip("-.")
        branch = "feature/" + (slug or "<slug>")
    if not task or re.search(r"[\"$`\\\n]", task):
        task = "<what is done>"
    return 'itm branch %s --branch %s --task "%s"%s' % (repo, branch, task, " --worktree" if worktree else "")


def tracked_changes(repo_dir):
    """What is modified or staged, without untracked files: a fast-forward or
    a branch switch does not overwrite those (git refuses if one collides), so
    they do not count as uncommitted changes."""
    return git.out(["-C", repo_dir, "status", "--porcelain", "--untracked-files=no"])


def default_branch(repo_dir):
    """The default branch of the remote: origin/HEAD or, if the clone does not
    know it, main or master. None if the remote has no branches yet."""
    head = git.out(["-C", repo_dir, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"])
    if head and git.ok(["-C", repo_dir, "show-ref", "--verify", "--quiet", "refs/remotes/" + head]):
        return head[len("origin/"):] if head.startswith("origin/") else head
    for candidate in ("main", "master"):
        if git.ok(["-C", repo_dir, "show-ref", "--verify", "--quiet", "refs/remotes/origin/" + candidate]):
            return candidate
    return None


def require_default_branch(repo_dir):
    """The branch a work branch comes from and its pull request goes back
    to, or ItmError if the remote has none."""
    base = default_branch(repo_dir)
    if not base:
        raise ItmError("%s has no default branch on origin (no origin/HEAD, main or master). A new repo is started "
                       "by pushing main (flows/branches.md, \"An empty repo\")." % Path(repo_dir).name)
    return base


def flow_summary(repo_dir):
    base = default_branch(repo_dir)
    if base:
        return "work branches from %s, pull requests to %s" % (base, base)
    return "remote without branches yet (started by pushing main)"


def current_branch(repo_dir):
    branch = git.out(["-C", repo_dir, "symbolic-ref", "--quiet", "--short", "HEAD"])
    if not branch:
        raise ItmError("%s is not on a local branch (detached HEAD)." % repo_dir)
    return branch


def require_work_branch(repo_dir):
    """The current branch, if it is a work branch; otherwise ItmError."""
    branch = current_branch(repo_dir)
    if branch_is_protected(branch):
        raise ItmError("Nothing is committed or pushed on %s. Use a work branch feature/*, fix/* or hotfix/* "
                       "(itm branch)." % branch)
    if not branch_is_allowed_work(branch):
        raise ItmError("%s is not an allowed work branch: use feature/*, fix/* or hotfix/*." % branch)
    return branch


def untracked_files(repo_dir):
    """The untracked files (not the ignored ones)."""
    listing = git.out(["-C", repo_dir, "ls-files", "--others", "--exclude-standard"])
    if listing is None:
        raise ItmError("The untracked files of %s could not be listed." % repo_dir)
    return [line for line in listing.splitlines() if line]


def require_clean(repo_dir, allow_untracked=False):
    """Refuse if there are uncommitted changes (or the state cannot be
    read). With allow_untracked, untracked files do not count."""
    if allow_untracked:
        dirty = tracked_changes(repo_dir)
    else:
        dirty = git.out(["-C", repo_dir, "status", "--porcelain"])
    if dirty is None or dirty:
        raise ItmError("%s has uncommitted changes (or its state could not be read). Leave it clean first."
                       % repo_dir)
