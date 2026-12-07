"""Push the work branch of a repo of the work folder and, optionally, open
the pull request.

  itm push <repo>
  itm push <repo> --pr --title "<title>" (--body-file <file> | --body "<text>") [--draft] [--base <branch>]
  itm push <repo> [--pr] [--title "<title>"] [--body-file <file>] --dry-run

The target of the pull request is the one itm branch recorded; without one,
the default branch of the remote (flows/branches.md). --base changes it for
this pull request.

Push and pull request go outside the machine: the agent confirms them with
the person first. The pre-push hook checks branch, authors and content again;
the title and the body of the pull request are checked here with the same
policy, because they stay in the repo too. The pull request is opened through
the GitHub API with the stored token; the push uses git's credential.

--dry-run runs the checks without pushing or calling the API: it passes the
title and the body through the policy and shows the branch, the target and
the commits it would push (against what the last fetch saw). Run it before
showing the pull request to the person, so that a refused text shows up
before their confirmation. Without --pr it checks a loose title and body.

GitHub closes an issue on merge only with its English keywords (Closes,
Fixes, Resolves #N). A body that says "Cierra #N", "Resuelve #N" or "Arregla
#N" (Spanish) without a "Closes #N" leaves the issue open after the merge:
the push stops it first, in the dry run and in the real one, and says what to
write.

With the first pull request of each repo, GitHub's deletion of the branch on
merge (delete_branch_on_merge) is turned on: the cleanup of branches is
automatic. Only in a repo of the own account (ITM_GITHUB_OWNER): the
settings of another account's repo are not touched.

A branch without commits that are not in the default branch (the one of the
last fetch) is not pushed: there is no pull request to open, and it is
usually a commit a hook refused without anyone seeing it. The real push
refuses, with or without --pr, and the dry run says so.

After a push, the pushed commit stays in the git configuration of the branch
(branch.<name>.itmpushed): itm merge only merges a pull request whose head is
that commit.

In an autopilot session (ITM_AUTOPILOT_SESSION), the body of the pull request
gets at its foot who opened it (the session <repo>@<n>) and the trailer
Autopilot-Session, as its commits do; the dry run says so. The policy checks
the body with the footer. Outside those sessions, the body goes as it came.
"""
import re
import sys

from .. import config, github, session
from .. import gitutil as git
from ..base import ItmError, info, read_text, warn
from ..github import GitHubError
from ..policy import Checks, Policy, Sample
from ..repos import display_name, ensure_repo_config, require_default_branch, require_work_branch, resolve_repo

DELETE_ON_MERGE_KEY = "itm.deleteBranchOnMerge"
PUSHED_KEY = "itmpushed"


def configure(parser):
    parser.add_argument("repo")
    parser.add_argument("--pr", action="store_true", help="open the pull request after the push")
    parser.add_argument("--title", help="the title of the pull request")
    body = parser.add_mutually_exclusive_group()
    body.add_argument("--body", help="the body of the pull request")
    body.add_argument("--body-file", help='a file with the body; "-" reads the standard input')
    parser.add_argument("--draft", action="store_true", help="open the pull request as a draft")
    parser.add_argument("--base", help="the target branch of the pull request, if it is not the recorded one")
    parser.add_argument("--dry-run", action="store_true", help="check everything without pushing or opening it")


# "Cierra #12", "cierran el issue #12", "Resuelve #12", "Arregla #12",
# "Corrige #12": what reads in Spanish as closing an issue. "Lo cierra el PR
# 2" names no issue, and does not count.
FOREIGN_CLOSING = re.compile(
    r"\b(cierra|cierran|resuelve|resuelven|arregla|arreglan|corrige|corrigen)\s+(?:el\s+)?(?:issue\s+)?#(\d+)",
    re.IGNORECASE)
# The keywords with which GitHub closes an issue on merge.
GITHUB_CLOSING = re.compile(r"\b(close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#(\d+)", re.IGNORECASE)


def closings_that_do_not_close(body):
    """The issues the body closes with a word GitHub does not read, and not
    with one of GitHub's: [(word, number)], in order of appearance."""
    closed = {m.group(2) for m in GITHUB_CLOSING.finditer(body or "")}
    seen, result = set(), []
    for m in FOREIGN_CLOSING.finditer(body or ""):
        number = m.group(2)
        if number not in closed and number not in seen:
            seen.add(number)
            result.append((m.group(1), number))
    return result


def check_closings(body):
    missing = closings_that_do_not_close(body)
    if missing:
        for word, number in missing:
            print('pull request body: "%s #%s" does not close the issue on merge: GitHub only closes with Closes, '
                  'Fixes or Resolves. Write "Closes #%s", or "Refs #%s" if the pull request does not close it.'
                  % (word, number, number, number), file=sys.stderr)
        raise ItmError("The body of the pull request closes an issue with a word GitHub does not read (details "
                       "above). Nothing was pushed.")


def check_pr_text(root, title, body):
    sample = Sample()
    sample.add_text(title, "pull request title")
    sample.add_text(body, "pull request body")
    findings = Policy(root).scan(sample, Checks())
    if findings:
        for line in findings:
            print(line, file=sys.stderr)
        raise ItmError("The title or the body of the pull request does not pass the policy (details above). "
                       "Nothing was pushed.")


def hide_credentials(text):
    """git's output can carry the URL of the remote; if an old clone has it
    with credentials, they are not shown."""
    return re.sub(r"(://)[^/@\s]+@", r"\1<credentials>@", text)


def ensure_delete_on_merge(gh, owner, name, repo):
    """Turn on, on GitHub, the deletion of a pull request's branch when it is
    merged. Asked once per repo and noted in its local configuration."""
    if git.out(["-C", repo, "config", "--local", "--get", DELETE_ON_MERGE_KEY]) == "true":
        return
    try:
        if not (gh.get("repos/%s/%s" % (owner, name)) or {}).get("delete_branch_on_merge"):
            gh.request("PATCH", "repos/%s/%s" % (owner, name), body={"delete_branch_on_merge": True})
            info("GitHub now deletes the branch of each pull request of %s/%s when it is merged (turned on now)."
                 % (owner, name))
        git.must(["-C", repo, "config", "--local", DELETE_ON_MERGE_KEY, "true"])
    except GitHubError as error:
        warn("GitHub's deletion of branches on merge could not be turned on (%s). The cleanup of itm update-repos "
             "and itm branch deletes them anyway." % error)


def commits_over_base(repo, base):
    """How many commits HEAD has that are not in origin/<base>, by the last
    fetch; None if that reference is not there (nothing to compare)."""
    ref = "refs/remotes/origin/" + base
    if not git.ok(["-C", repo, "show-ref", "--verify", "--quiet", ref]):
        return None
    return int(git.must(["-C", repo, "rev-list", "--count", "%s..HEAD" % ref]))


NO_COMMITS = ("The branch %s has no commits that are not in origin/%s: there is nothing to push. If a hook refused "
              "the commit, fix the cause and commit again.")


def _pr_text(args):
    """(title, body) of the pull request, checked to be there."""
    if not args.title:
        raise ItmError("The pull request needs --title.")
    if not (args.body or args.body_file):
        raise ItmError("The pull request needs --body or --body-file.")
    return args.title, session.mark_body(_body(args))


def _body(args):
    if args.body_file:
        return read_text(args.body_file, "the body of the pull request")
    return args.body or ""


def check_github_remote(repo, name):
    """(owner, repo) of origin, if it is GitHub; ItmError otherwise."""
    if not github.is_github_remote(repo):
        raise ItmError("The origin remote of %s is not GitHub: the pull request cannot be opened. Nothing was "
                       "pushed." % name)
    return github.repo_slug(repo)


def check_commits(repo, branch, base, suffix):
    """Refuse without commits over origin/<base>, or without that reference
    to compare (a base never fetched)."""
    count = commits_over_base(repo, base)
    if count is None:
        raise ItmError("There is no origin/%s in this clone to compare %s with: fetch it, or check --base. %s"
                       % (base, branch, suffix))
    if count == 0:
        raise ItmError(NO_COMMITS % (branch, base) + " " + suffix)


def dry_run(root, repo, branch, base, args, name):
    """The checks of the push and the pull request, without network: nothing
    leaves the machine."""
    if args.pr:
        title, body = _pr_text(args)
    else:
        title, body = args.title or "", _body(args)
    if title or body:
        check_pr_text(root, title, body)
        check_closings(body)
        info("policy: the title and the body have no findings")
        if args.pr and session.current():
            info("attribution: the body carries at its foot the autopilot session %s" % session.current())
    if args.pr:
        check_github_remote(repo, name)
    remote = "refs/remotes/origin/" + branch
    if git.ok(["-C", repo, "show-ref", "--verify", "--quiet", remote]):
        since, where = remote, "origin/%s" % branch
    else:
        since, where = "refs/remotes/origin/" + base, "origin/%s (the branch is not on the remote)" % base
    commits = (git.out(["-C", repo, "log", "--oneline", "--no-decorate", "%s..HEAD" % since]) or "").splitlines()
    info("branch: %s | pull request target: %s" % (branch, base))
    info("commits it would push, against %s by the last fetch: %d" % (where, len(commits)))
    for line in commits:
        info("  " + line)
    check_commits(repo, branch, base, "(dry run: nothing was pushed)")
    info("dry run: nothing was pushed and no pull request was opened.")
    return 0


def execute(args):
    session.require_repo(args.repo, "itm push")
    root = config.require_root()
    cfg = config.load(root)
    repo = resolve_repo(root, args.repo)
    ensure_repo_config(root, repo, cfg)
    branch = require_work_branch(repo)
    name = display_name(root, repo)

    base = args.base or git.out(["-C", repo, "config", "--local", "--get", "branch.%s.itmtarget" % branch])
    if not base:
        base = require_default_branch(repo)
    if not git.ok(["-C", repo, "check-ref-format", "--branch", base]):
        raise ItmError("%r is not a branch name." % base)

    if args.dry_run:
        return dry_run(root, repo, branch, base, args, name)
    # Before anything else, also before reading the token: without commits there is nothing to push.
    check_commits(repo, branch, base, "Nothing was pushed.")

    if args.pr:
        title, body = _pr_text(args)
        check_pr_text(root, title, body)
        check_closings(body)
        # Before the push: without a token, or with a remote that is not GitHub, stop now.
        owner, repo_name = check_github_remote(repo, name)
        gh = github.client(cfg)
    elif args.title or args.body or args.body_file or args.draft:
        raise ItmError("--title, --body, --body-file and --draft go with --pr.")

    info("Pushing %s in %s (pull request target: %s)..." % (branch, name, base))
    result = git.run(git.net_args(cfg) + ["-C", repo, "push", "-u", "origin", branch], env=git.quiet_env())
    output = hide_credentials((result.stdout + result.stderr).rstrip())
    if output:
        print(output)
    if result.returncode != 0:
        if "workflow" in output and "scope" in output:
            warn("GitHub refused the push because it touches .github/workflows and git's credential lacks the "
                 "'workflow' permission. The person can add it to the credential or push it themselves (over SSH "
                 "this does not happen).")
        raise ItmError("The push failed; no pull request was opened.")
    # What this session pushed: itm merge only merges a pull request whose head is this commit.
    git.must(["-C", repo, "config", "--local", "branch.%s.%s" % (branch, PUSHED_KEY),
              git.must(["-C", repo, "rev-parse", "HEAD"])])

    if args.pr:
        pr = gh.post("repos/%s/%s/pulls" % (owner, repo_name),
                     {"title": title, "head": branch, "base": base, "body": body, "draft": args.draft})
        info("Pull request #%s opened against %s: %s" % (pr.get("number"), base, pr.get("html_url")))
        if cfg.github_owner and owner.lower() == cfg.github_owner.lower():
            ensure_delete_on_merge(gh, owner, repo_name, repo)
    else:
        info("")
        info("Branch pushed. To open the pull request against %s, with the person's confirmation:" % base)
        info('  itm push %s --pr --title "..." --body-file <file>' % name)
    return 0
