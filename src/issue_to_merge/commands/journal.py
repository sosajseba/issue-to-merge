"""The journal (journal/ of the work folder) as its own git repository, with a
private remote: commit and push it, with a lock for parallel sessions.

  itm journal init
  itm journal commit <path> [<path>...] -m "<message>"
  itm journal commit <path> [<path>...] -F <file>|-
  itm journal push --list
  itm journal push <sha> [<sha>...]
  itm journal remote
  itm journal remote --create <name>
  itm journal remote --connect <name>|<owner>/<name>

init     makes journal/ a git repository of its own, on main, with the
         identity of the work folder. If the work folder's repository already
         tracks files in journal/, it stops and says how to take them out.
         Add journal/ to the .gitignore of the work folder (itm init writes
         it in a new one).

commit   commits only the paths named and pushes them at once. A path is
         relative to the journal (requests/2026-01-15-x.md), to the work
         folder (journal/requests/2026-01-15-x.md) or absolute inside the
         journal. What another session has staged or unsaved does not go in.
         A deleted file commits its removal. The content policy (local paths
         of the work folder, credentials) applies to the paths, their content
         and the message: with a finding nothing is committed. The commit is
         recorded as confirmed and pushed in the same step; if the push does
         not go out (no network, a remote that moved, a commit made by hand
         pending), the commit stays, confirmed: the next itm journal commit of
         any session pushes it, or itm journal push <sha>. Without a remote it
         stays local, and says so.

push     pushes what was left: --list shows the pending commits
         (origin/main..main) and marks those confirmed by itm journal commit.
         With shas, it pushes the tip of main only if every pending commit is
         one of them or was confirmed; one that nobody confirmed (a commit
         made by hand, maybe by another session) stops the push. Before
         pushing, the content policy runs on every commit going out.

remote   without options, says whether the journal has a remote. The journal
         is private: it can hold context that goes nowhere else.
         --create <name> creates a private repository <name> in
         ITM_GITHUB_OWNER (the account or its organization) and connects it;
         --connect connects an existing one, which must be private and empty.
         Both audit the whole history of the journal with the content policy
         and only then make the first push. Every commit that goes must be
         confirmed by itm journal commit or named with --include <sha>, as in
         a push. Run again after a failure, the same command goes on with the
         repository it already connected. Creating a repository is an action
         outside: the agent confirms it with the person first, with the name
         in view.

Every commit and push of the journal holds its lock (.itm/locks/): if another
session is committing or pushing, it waits up to two minutes. An autopilot
session never runs these: the journal is the person's.
"""
import argparse
import re
import sys
from pathlib import Path

from .. import config, github
from .. import gitutil as git
from .. import journal as jr
from ..base import ItmError, info, read_text, warn
from ..github import GitHubError
from ..repos import apply_identity, apply_ssh
from .clone import clone_url

# Paths are given as they are: a * or a [ is a character of the name, never a
# pattern that would take the files of another session.
LITERAL = "--literal-pathspecs"
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def configure(parser):
    sub = parser.add_subparsers(dest="subcommand", metavar="<subcommand>")
    sub.required = True

    sub.add_parser("init", help="make journal/ a git repository of its own, on main")

    commit = sub.add_parser("commit", help="commit only the paths named and push them at once")
    commit.add_argument("paths", nargs="+", metavar="path")
    message = commit.add_mutually_exclusive_group(required=True)
    message.add_argument("-m", "--message", dest="message", help="the commit message")
    message.add_argument("-F", "--file", dest="message_file", help='a file with the message; "-" reads stdin')
    commit.add_argument("--no-push", action="store_true", help="commit and confirm, without pushing")
    commit.add_argument("--wait", type=int, default=jr.JOURNAL_WAIT, help=argparse.SUPPRESS)

    push = sub.add_parser("push", help="push the confirmed commits, or the ones named by their sha")
    push.add_argument("shas", nargs="*", metavar="sha")
    push.add_argument("--list", action="store_true", help="show the pending commits")
    push.add_argument("--wait", type=int, default=jr.JOURNAL_WAIT, help=argparse.SUPPRESS)

    remote = sub.add_parser("remote", help="the remote of the journal; create or connect a private one")
    how = remote.add_mutually_exclusive_group()
    how.add_argument("--create", metavar="name", help="create a private repository and connect it")
    how.add_argument("--connect", metavar="name", help="connect an existing private, empty repository")
    remote.add_argument("--include", action="append", metavar="sha",
                        help="a commit made by hand that the person confirmed (repeat it for each one)")


def execute(args):
    jr.deny_in_session("writes the journal")
    root = config.require_root()
    cfg = config.load(root)
    journal = jr.folder(root)
    return {"init": _init, "commit": _commit, "push": _push, "remote": _remote}[args.subcommand](
        root, cfg, journal, args)


# --- init -------------------------------------------------------------------

def _init(root, cfg, journal, args):
    config.require_config(cfg)
    if journal.exists() and not journal.is_dir():
        raise ItmError("%s is not a folder: nothing is done." % journal)
    if jr.is_repo(journal):
        apply_identity(journal, cfg)
        apply_ssh(journal, cfg)
        info("journal: already a git repository; identity checked.")
        return 0
    if (journal / ".git").exists():
        raise ItmError("%s has a .git that is not a repository of its own: look at it with the person." % journal)
    # The work folder's own repository must not track the journal: the two
    # would hold the same files.
    top = git.out(["-C", root, "rev-parse", "--show-toplevel"])
    if top and Path(top).resolve() == Path(root).resolve():
        tracked = git.out(["-C", root, "ls-files", "--", jr.FOLDER])
        if tracked:
            raise ItmError("The repository of the work folder tracks files in journal/. Take them out of it first "
                           "(they stay on disk): git rm -r -q --cached journal, add journal/ to .gitignore and "
                           "commit that; then run itm journal init again.")
    journal.mkdir(parents=True, exist_ok=True)
    git.must(["init", "-q", journal])
    git.must(["-C", journal, "symbolic-ref", "HEAD", "refs/heads/" + jr.BRANCH])
    apply_identity(journal, cfg)
    apply_ssh(journal, cfg)
    info("journal: git repository created on %s, with the identity of the work folder." % jr.BRANCH)
    if top and Path(top).resolve() == Path(root).resolve() and not git.ok(
            ["-C", root, "check-ignore", "-q", jr.FOLDER + "/"]):
        warn("the work folder's repository does not ignore journal/: add the line journal/ to its .gitignore.")
    info("To keep a copy off the machine, with the person's confirmation: itm journal remote --create <name>")
    return 0


# --- commit -----------------------------------------------------------------

def _inside(journal, name):
    """True if the journal has something with that name, on disk or in git
    (a folder just removed with git rm)."""
    if (journal / name).exists():
        return True
    return jr.has_commits(journal) and bool(git.out([LITERAL, "-C", journal, "ls-tree", "--name-only", "HEAD", "--", name]))


def resolve_paths(journal, paths):
    """The paths relative to the journal, with /. Relative to it, to the work
    folder (journal/...) or absolute inside it."""
    top = journal.resolve()
    result = []
    for text in paths:
        given = Path(text)
        if given.is_absolute():
            full = Path(_resolve(given))
        else:
            full = Path(_resolve(top / given))
            # journal/requests/x.md, as written from the work folder: unless the
            # journal itself has a journal/ inside.
            if given.parts and given.parts[0] == top.name and not _inside(top, given.parts[0]):
                full = Path(_resolve(top.parent / given))
        if full != top and top not in full.parents:
            raise ItmError("%s is not inside the journal." % text)
        if full == top:
            raise ItmError("Name the files or folders, not the whole journal.")
        rel = full.relative_to(top)
        if rel.parts[0].lower() == ".git":
            raise ItmError("%s is internal to git." % text)
        result.append(rel.as_posix())
    return result


def _resolve(path):
    # strict=False: a deleted file still resolves. Windows refuses some names
    # (a * or a ?) with an OSError on Python 3.8: not a path of the journal.
    try:
        return Path(path).resolve()
    except OSError:
        raise ItmError("%s is not a valid path on this system." % path)


def _stage(journal, rel):
    if (journal / rel).exists() or git.out([LITERAL, "-C", journal, "ls-files", "--", rel]):
        git.must([LITERAL, "-C", journal, "add", "-A", "--", rel])
    elif not (jr.has_commits(journal)
              and git.out([LITERAL, "-C", journal, "ls-tree", "-r", "--name-only", "HEAD", "--", rel])):
        raise ItmError("%s does not exist in the journal." % rel)
    # Otherwise it was removed with git rm: the removal is in the index.


def _unstage(journal, paths):
    if jr.has_commits(journal):
        git.run([LITERAL, "-C", journal, "reset", "-q", "--"] + paths)
    else:
        git.run([LITERAL, "-C", journal, "rm", "-r", "-q", "--cached", "--ignore-unmatch", "--"] + paths)


def _commit(root, cfg, journal, args):
    config.require_config(cfg)
    jr.require_repo(journal)
    message = read_text(args.message_file, "the commit message") if args.message_file else args.message
    if not message or not message.strip():
        raise ItmError("The message is empty: nothing is committed.")
    paths = resolve_paths(journal, args.paths)

    with jr.lock(root, args.wait):
        apply_identity(journal, cfg)
        for rel in paths:
            _stage(journal, rel)
        if git.ok([LITERAL, "-C", journal, "diff", "--cached", "--quiet", "--exit-code", "--"] + paths):
            raise ItmError("No changes in %s: nothing is committed." % ", ".join(paths))
        try:
            jr.check_staged(root, journal, paths, message)
        except ItmError:
            _unstage(journal, paths)
            raise
        info("Changes to commit in the journal:")
        git.passthrough([LITERAL, "-C", journal, "diff", "--cached", "--stat", "--"] + paths)
        before = git.out(["-C", journal, "rev-parse", "--verify", "--quiet", "HEAD"])
        # --only: the commit carries only these paths, whatever else is staged.
        # The message goes in a file with LF: through a text pipe Windows
        # would turn each line ending into CRLF.
        message_path = journal / ".git" / "ITM_JOURNAL_MSG"
        with open(str(message_path), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(message)
        try:
            done = git.run([LITERAL, "-C", journal, "commit", "-q", "--only", "-F", message_path, "--"] + paths)
        finally:
            try:
                message_path.unlink()
            except OSError:
                pass
        for text in (done.stdout, done.stderr):
            if text.strip():
                print(text.rstrip())
        sha = git.out(["-C", journal, "rev-parse", "--verify", "--quiet", "HEAD"])
        if done.returncode != 0 or not sha or sha == before:
            raise ItmError("Nothing was committed in the journal.")
        jr.confirm(journal, sha)
        info("journal: commit %s %s" % (sha[:7], git.out(["-C", journal, "log", "-1", "--format=%s", sha])))

        if args.no_push:
            return 0
        if not jr.has_remote(journal):
            info("journal: it has no remote, the commit stays on this machine. To keep a copy off it, propose a "
                 "private repository to the person and, with their confirmation: itm journal remote --create "
                 "<name>")
            return 0
        try:
            jr.push(root, cfg, journal, {sha})
        except ItmError as error:
            raise ItmError("%s The commit %s stays in the journal, confirmed: the next itm journal commit pushes "
                           "it, or itm journal push %s." % (error, sha[:7], sha[:7]))
    return 0


# --- push -------------------------------------------------------------------

def _push(root, cfg, journal, args):
    if not args.list and not args.shas:
        raise ItmError("Give --list or the confirmed shas. See --help.")
    if args.list and args.shas:
        raise ItmError("--list takes no sha.")
    jr.require_repo(journal)
    if not jr.has_remote(journal):
        raise ItmError("The journal has no remote origin: there is nowhere to push. See itm journal remote.")
    if args.list:
        tip, shas = jr.pending(cfg, journal)
        if not shas:
            info("journal: no pending commits; %s is up to date with origin." % jr.BRANCH)
        else:
            info("journal: %d commit(s) not pushed:" % len(shas))
            jr.list_commits(journal, ["%s..%s" % (jr.REMOTE_REF, tip)], marked=jr.confirmed(journal))
        return 0
    named = {jr.resolve_sha(journal, arg) for arg in args.shas}
    with jr.lock(root, args.wait):
        jr.push(root, cfg, journal, named)
    return 0


# --- remote -----------------------------------------------------------------

def _split(cfg, text):
    owner, _, name = text.rpartition("/")
    owner = owner or config.require_github_owner(cfg)
    if not config.OWNER_RE.match(owner) or not NAME_RE.match(name) or name in (".", ".."):
        raise ItmError("%s is not a GitHub repository name." % text)
    return owner, name


def _remote(root, cfg, journal, args):
    jr.require_repo(journal)
    if not args.create and not args.connect:
        if not jr.has_remote(journal):
            info("journal: no remote. The journal stays on this machine. To keep a copy off it, propose a private "
                 "repository to the person and, with their confirmation: itm journal remote --create <name>")
            return 0
        try:
            owner, name = github.repo_slug(journal)
            info("journal: origin is %s/%s." % (owner, name))
        except ItmError:
            info("journal: origin is not on GitHub.")
        return 0

    config.require_config(cfg)
    owner, name = _split(cfg, args.create or args.connect)
    if args.create and "/" in args.create:
        raise ItmError("--create takes only the name: the repository goes in ITM_GITHUB_OWNER.")
    same = False
    if jr.has_remote(journal):
        current = None
        try:
            current = github.repo_slug(journal) if github.is_github_remote(journal) else None
        except ItmError:
            pass
        if not current or (current[0].lower(), current[1].lower()) != (owner.lower(), name.lower()):
            raise ItmError("The journal already has another remote origin: nothing is done.")
        same = True  # a run before stopped after connecting it: go on
    if not jr.has_commits(journal):
        raise ItmError("The journal has no commits yet: commit an entry first (itm journal commit --no-push).")
    named = {jr.resolve_sha(journal, arg) for arg in args.include or ()}
    left = jr.unconfirmed(journal, ["refs/heads/" + jr.BRANCH], named)
    if left:
        print("Commits of the journal that nobody confirmed (made by hand, maybe by another session):",
              file=sys.stderr)
        for sha in left:
            jr.list_commits(journal, ["-1", sha], sys.stderr)
        raise ItmError("Nothing was done. Show these commits to the person and, if they confirm them, run the same "
                       "command again with --include <sha> for each one.")

    gh = github.client(cfg)
    if args.create and not same:
        _create(gh, owner, name)
    data = _repo(gh, owner, name)
    if data.get("private") is not True:
        raise ItmError("%s/%s is not private: the journal does not go there." % (owner, name))

    if not jr.has_remote(journal):
        git.must(["-C", journal, "remote", "add", "origin", clone_url(owner, name, cfg.git_protocol)])
    apply_ssh(journal, cfg)
    if jr.remote_refs(cfg, journal):
        raise ItmError("%s/%s is not empty: it is not the first push. Choose an empty repository, or bring what it "
                       "has with the person." % (owner, name))

    with jr.lock(root):
        info("Auditing the whole history of the journal before the first push...")
        jr.check_commits(root, journal, ["refs/heads/" + jr.BRANCH])
        info("No findings.")
        tip = git.must(["-C", journal, "rev-parse", "refs/heads/" + jr.BRANCH])
        if jr.unconfirmed(journal, [tip], named):
            raise ItmError("The journal moved during the audit: run the same command again.")
        if git.passthrough(git.net_args(cfg) + ["-C", journal, "push", "-q", "origin",
                                                "%s:refs/heads/%s" % (tip, jr.BRANCH)], env=git.quiet_env()) != 0:
            raise ItmError("The first push of the journal failed: run the same command again.")
        git.ok(["-C", journal, "update-ref", jr.REMOTE_REF, tip])
        git.ok(["-C", journal, "config", "branch.%s.remote" % jr.BRANCH, "origin"])
        git.ok(["-C", journal, "config", "branch.%s.merge" % jr.BRANCH, "refs/heads/" + jr.BRANCH])
        jr._prune(journal)
    info("journal: connected to the private repository %s/%s; origin/%s at %s." % (owner, name, jr.BRANCH, tip[:7]))
    return 0


def _create(gh, owner, name):
    try:
        me = (gh.get("user") or {}).get("login") or ""
    except GitHubError as error:
        raise ItmError("The token's account could not be read (%s)." % error)
    body = {"name": name, "private": True, "auto_init": False, "has_issues": False, "has_wiki": False,
            "has_projects": False, "description": "Private journal of an issue-to-merge work folder"}
    path = "user/repos" if me.lower() == owner.lower() else "orgs/%s/repos" % github.quote(owner, keep_slash=False)
    try:
        gh.post(path, body)
    except GitHubError as error:
        raise ItmError("The repository %s/%s could not be created (%s)." % (owner, name, error))
    info("Private repository %s/%s created." % (owner, name))


def _repo(gh, owner, name):
    try:
        data = gh.get("repos/%s/%s" % (github.quote(owner, keep_slash=False), github.quote(name, keep_slash=False)))
    except GitHubError as error:
        raise ItmError("The repository %s/%s could not be read (%s)." % (owner, name, error))
    if not isinstance(data, dict):
        raise ItmError("The answer about %s/%s is not a repository." % (owner, name))
    return data
