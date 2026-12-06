"""The journal as its own git repository: journal/ of the work folder, with
main as its only branch and, if the person wants a copy off the machine, a
private remote.

The journal is one per work folder and every session of the machine writes in
it. Three things keep them from stepping on each other:

  the lock      .itm/locks/journal-journal.lock: one commit or push of the
                journal at a time; a second one waits for it (JOURNAL_WAIT)
  only paths    a commit carries only the paths it names (git commit --only):
                what another session has staged or unsaved stays out
  confirmed     itm journal commit writes each commit it made in
                .git/itm-confirmed of the journal. A push sends the tip of
                main only if every pending commit is confirmed or named by
                its sha: a commit made by hand that nobody confirmed stops it

The journal has no hooks of its own (they require work branches, and the
journal commits on main): its controls run here. The content policy (local
paths of the work folder and credentials) is applied to what a commit
carries, its paths and its message, and again, before every push, to every
commit that is going out, so a commit made by hand does not skip it either.
"""
import contextlib
import re
import sys
from pathlib import Path

from . import gitutil as git
from . import locks, session
from .base import ItmError, info
from .policy import Checks, Policy, Sample

FOLDER = "journal"
BRANCH = "main"
# Seconds a commit or a push waits for another one of the journal.
JOURNAL_WAIT = 120
LEDGER = "itm-confirmed"
LOCK_NAME = "journal"
LOCK_KIND = "journal"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# The journal is the person's own: it may name the work folder and agent
# configuration. Local paths and credentials stay controlled.
CHECKS = Checks(leak_phrases=False, agent_paths=False)
REMOTE_REF = "refs/remotes/origin/" + BRANCH


def folder(root):
    return Path(root) / FOLDER


def deny_in_session(what):
    """An autopilot session never writes the journal: it is the person's."""
    if session.current():
        raise ItmError("This is an autopilot session (%s): it %s never. The journal is the person's."
                       % (session.current(), what))


def is_repo(journal):
    """True if journal/ is the top of its own git repository (not a folder
    of the work folder's repo)."""
    if not (journal / ".git").is_dir():
        return False
    top = git.out(["-C", journal, "rev-parse", "--show-toplevel"])
    return bool(top) and Path(top).resolve() == journal.resolve()


def require_repo(journal):
    if not is_repo(journal):
        raise ItmError("%s is not a git repository of its own. Create it with: itm journal init" % journal)
    head = git.out(["-C", journal, "symbolic-ref", "-q", "HEAD"])
    if head != "refs/heads/" + BRANCH:
        raise ItmError("The journal is on %s, not on %s: nothing is done."
                       % (head[len("refs/heads/"):] if head else "a detached HEAD", BRANCH))


def has_commits(journal):
    return git.ok(["-C", journal, "rev-parse", "--verify", "--quiet", "refs/heads/" + BRANCH])


def has_remote(journal):
    return "origin" in (git.out(["-C", journal, "remote"]) or "").split()


@contextlib.contextmanager
def lock(root, wait=JOURNAL_WAIT):
    """One commit or push of the journal at a time on the machine; another one
    waits up to `wait` seconds."""
    with locks.take(root, LOCK_NAME, LOCK_KIND, what="this commit or push of the journal", wait=wait):
        yield


# --- Confirmed commits ------------------------------------------------------

def _ledger(journal):
    return journal / ".git" / LEDGER


def confirmed(journal):
    try:
        text = _ledger(journal).read_text(encoding="utf-8")
    except OSError:
        return set()
    return {line.strip() for line in text.splitlines() if SHA_RE.match(line.strip())}


def confirm(journal, sha):
    with open(str(_ledger(journal)), "a", encoding="utf-8", newline="\n") as handle:
        handle.write(sha + "\n")


def _prune(journal):
    """Drop from the ledger what is already on the remote."""
    left = [sha for sha in sorted(confirmed(journal))
            if not git.ok(["-C", journal, "merge-base", "--is-ancestor", sha, REMOTE_REF])]
    try:
        _ledger(journal).write_text("".join(sha + "\n" for sha in left), encoding="utf-8")
    except OSError:
        pass


# --- The content policy -----------------------------------------------------

def _print_findings(findings):
    for line in findings:
        print(line, file=sys.stderr)


def check_staged(root, journal, paths, message):
    """The policy on what the commit of `paths` carries: the paths added,
    their added lines and the message. ItmError with the findings in view."""
    policy = Policy(root)
    names = git.run(["--literal-pathspecs", "-C", journal, "-c", "core.quotePath=false", "diff", "--cached", "--name-only",
                     "--diff-filter=AR", "--"] + paths)
    diff = git.run(["--literal-pathspecs", "-C", journal, "-c", "core.quotePath=false", "diff", "--cached", "--text",
                    "--no-color",
                    "--no-ext-diff", "--no-textconv", "-U0", "--src-prefix=a/", "--dst-prefix=b/",
                    "--diff-filter=ACMR", "--"] + paths)
    if names.returncode != 0 or diff.returncode != 0:
        raise ItmError("What the journal commit carries could not be read: nothing is committed.")
    sample = Sample()
    sample.add_diff(diff.stdout)
    text = Sample()
    text.add_text(message, "commit message")
    findings = (policy.scan_paths(names.stdout.splitlines(), CHECKS) + policy.scan(sample, CHECKS)
                + policy.scan(text, CHECKS))
    if findings:
        _print_findings(findings)
        raise ItmError("The commit has local paths of the work folder or credentials (details above): nothing is "
                       "committed.")


def check_commits(root, journal, revs):
    """The policy on the commits of `revs` (git log arguments): their paths,
    their content and their messages. ItmError with the findings in view.
    History that cannot be read is not clean."""
    policy = Policy(root)
    names = git.out(["-C", journal, "-c", "core.quotePath=false", "log", "--format=", "--name-only",
                     "--diff-filter=AR"] + revs)
    messages = git.out(["-C", journal, "log", "--format=ITMMSG %H%n%B"] + revs)
    diff = git.out(["-C", journal, "-c", "core.quotePath=false", "log", "-p", "--remerge-diff", "--text",
                    "--no-color", "--no-ext-diff", "--no-textconv", "-U0", "--src-prefix=a/", "--dst-prefix=b/",
                    "--diff-filter=ACMR", "--format=ITMCOMMIT %H"] + revs)
    if names is None or messages is None or diff is None:
        raise ItmError("The commits of the journal could not be read (the check needs git 2.36 or newer): nothing "
                       "is pushed.")
    content, text = Sample(), Sample()
    content.add_diff(diff)
    text.add_messages(messages)
    findings = (policy.scan_paths(names.splitlines(), CHECKS) + policy.scan(content, CHECKS)
                + policy.scan(text, CHECKS))
    if findings:
        _print_findings(findings)
        raise ItmError("Commits of the journal have local paths of the work folder or credentials (details above): "
                       "nothing is pushed. Fix them in a new commit, or rewrite them with the person.")


# --- Pushing ----------------------------------------------------------------

def list_commits(journal, revs, stream=None, marked=()):
    stream = stream or sys.stdout
    text = git.out(["-C", journal, "log", "--reverse", "--date=format:%Y-%m-%d %H:%M",
                    "--format=%H  %h  %ad  %an  %s"] + revs) or ""
    for line in text.splitlines():
        sha, rest = line.split("  ", 1)
        mark = "  (itm journal commit)" if sha in marked else ""
        print("  " + rest + mark, file=stream)


def remote_refs(cfg, journal):
    """The names of every ref of origin. ItmError if it cannot be asked."""
    answer = git.run(git.net_args(cfg) + ["-C", journal, "ls-remote", "origin"], env=git.quiet_env())
    if answer.returncode != 0:
        raise ItmError("The remote of the journal could not be asked.")
    return [line.split("\t", 1)[1] for line in answer.stdout.splitlines() if "\t" in line]


def remote_has_main(cfg, journal):
    """True if origin has main (exactly refs/heads/main)."""
    return "refs/heads/" + BRANCH in remote_refs(cfg, journal)


def unconfirmed(journal, revs, named=()):
    """The commits of `revs` that itm journal commit did not confirm and
    that are not in `named`."""
    shas = git.out(["-C", journal, "rev-list", "--reverse"] + revs)
    if shas is None:
        raise ItmError("The commits of the journal could not be listed: nothing is pushed.")
    ledger = confirmed(journal)
    return [sha for sha in shas.splitlines() if sha and sha not in ledger and sha not in named]


def pending(cfg, journal):
    """Fetch origin/main and return (tip, pending shas, oldest first)."""
    if not remote_has_main(cfg, journal):
        raise ItmError("The remote of the journal has no %s yet: the first push goes with itm journal remote "
                       "--connect, after the audit of the history." % BRANCH)
    if not git.ok(git.net_args(cfg) + ["-C", journal, "fetch", "-q", "origin",
                                       "+refs/heads/%s:%s" % (BRANCH, REMOTE_REF)], env=git.quiet_env()):
        raise ItmError("The remote of the journal could not be fetched.")
    if not git.ok(["-C", journal, "merge-base", "--is-ancestor", REMOTE_REF, "refs/heads/" + BRANCH]):
        raise ItmError("origin/%s has commits that %s does not have (pushed from another machine). Bring them "
                       "first: git -C journal pull --ff-only. If %s has commits of its own too (the two diverged), "
                       "look at both with the person before rebasing anything." % (BRANCH, BRANCH, BRANCH))
    # The tip is fixed once: the list, the check and the push use the same one.
    tip = git.must(["-C", journal, "rev-parse", "refs/heads/" + BRANCH])
    shas = git.run(["-C", journal, "rev-list", "--reverse", "%s..%s" % (REMOTE_REF, tip)])
    if shas.returncode != 0:
        raise ItmError("What is pending in the journal could not be listed.")
    return tip, [line for line in shas.stdout.splitlines() if line]


def push(root, cfg, journal, named):
    """Push the tip of main if every pending commit is in `named` (the shas a
    session gave) or was confirmed by itm journal commit, and passes the
    policy. Runs inside the lock. ItmError, with nothing pushed, otherwise."""
    tip, shas = pending(cfg, journal)
    rng = ["%s..%s" % (REMOTE_REF, tip)]
    by_commit = confirmed(journal)

    extra = [sha for sha in shas if sha not in named and sha not in by_commit]
    missing, already = [], []
    for sha in named:
        if sha in shas:
            continue
        if git.ok(["-C", journal, "merge-base", "--is-ancestor", sha, REMOTE_REF]):
            already.append(sha)
        else:
            missing.append(sha)
    if missing:
        print("These commits are not on %s of the journal:" % BRANCH, file=sys.stderr)
        for sha in missing:
            list_commits(journal, ["-1", sha], sys.stderr)
        raise ItmError("Nothing was pushed.")
    if extra:
        print("There are pending commits that nobody confirmed (made by hand, maybe by another session):",
              file=sys.stderr)
        for sha in extra:
            list_commits(journal, ["-1", sha], sys.stderr)
        raise ItmError("Nothing was pushed. Show these commits to the person and, if they confirm them, run "
                       "itm journal push again with their shas.")
    for sha in already:
        info("Already on origin: %s" % git.out(["-C", journal, "log", "-1", "--format=%h %s", sha]))
    if not shas:
        info("journal: nothing to push.")
        return
    check_commits(root, journal, rng)

    info("journal: pushing %d commit(s):" % len(shas))
    list_commits(journal, rng, marked=by_commit)
    if git.passthrough(git.net_args(cfg) + ["-C", journal, "push", "-q", "origin",
                                            "%s:refs/heads/%s" % (tip, BRANCH)], env=git.quiet_env()) != 0:
        raise ItmError("The push of the journal failed.")
    git.ok(["-C", journal, "update-ref", REMOTE_REF, tip])
    _prune(journal)
    now = git.out(["-C", journal, "rev-parse", "refs/heads/" + BRANCH])
    if now != tip:
        print("Warning: %s moved during the push; this was not pushed:" % BRANCH, file=sys.stderr)
        list_commits(journal, ["%s..%s" % (tip, now)], sys.stderr)
    info("journal: origin/%s at %s." % (BRANCH, tip[:7]))


def resolve_sha(journal, arg):
    if not re.match(r"^[0-9a-fA-F]{7,40}$", arg):
        raise ItmError("Not a sha: %s" % arg)
    sha = git.out(["-C", journal, "rev-parse", "--verify", "--quiet", arg + "^{commit}"])
    if not sha:
        raise ItmError("The journal has no commit %s." % arg)
    return sha
