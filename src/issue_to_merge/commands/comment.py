"""Comment on an issue or a pull request of a GitHub repo (of
ITM_GITHUB_OWNER), with the content policy applied to the body, and check it
after publishing it.

  itm comment <repo> <number> --body-file <file> [--dry-run]

Before publishing it stops if the body is empty or does not pass the content
policy of the repos (credentials, leak phrases, local paths of the work
folder). It shows the repo, the number, whether it is an issue or a pull
request, and its title. It publishes through the API (a pull request is
commented on the same way as an issue), reads the comment back and checks
that the published body is the one of the file, line endings aside.

--dry-run runs the checks and publishes nothing: it serves to check the text
before asking for the confirmation.

Commenting is an action outside: it is confirmed with the person, with the
text in view, before running it without --dry-run.

An autopilot session does not write `/itm go-ahead` as the first line: it is
the go-ahead of an approver to an issue whose whole zone is reserved for the
person.
"""
from .. import config, github, session
from ..autopilot import reserved
from ..base import ItmError, info, read_text
from ..published import check_policy, number, plain, repo_name


def configure(parser):
    parser.add_argument("repo")
    parser.add_argument("number", help="the number of the issue or the pull request")
    parser.add_argument("--body-file", required=True,
                        help='the file with the body of the comment; "-" reads the standard input')
    parser.add_argument("--dry-run", action="store_true", help="run every check without publishing")


def comment(gh, root, owner, repo, num, body, dry_run=False):
    """Check and, unless dry_run, publish the comment. Returns the published
    comment (None in a dry run)."""
    body = plain(body)
    if not body.strip():
        raise ItmError("The body of the comment is empty.")
    reserved.refuse_from_session(session.current(), body)
    check_policy(root, [(body, "comment body")], "The body of the comment")

    base = "repos/%s/%s" % (owner, repo)
    target = gh.get("%s/issues/%s" % (base, num)) or {}
    # GitHub sends the key "pull_request" only for a pull request.
    kind = "pull request" if target.get("pull_request") is not None else "issue"
    info("comment on %s/%s#%s (%s): %s" % (owner, repo, num, kind, target.get("title") or ""))
    info("%d characters; policy: no findings" % len(body))
    if dry_run:
        info("dry run: nothing was published.")
        return None

    created = gh.post("%s/issues/%s/comments" % (base, num), {"body": body}) or {}
    if not created.get("id"):
        raise ItmError("GitHub did not return the id of the comment: check it on GitHub.")
    published = gh.get("%s/issues/comments/%s" % (base, created["id"])) or {}
    info("comment: %s" % (created.get("html_url") or published.get("html_url") or ""))
    if plain(published.get("body")) != body:
        raise ItmError("The comment was published but its body differs from the file: check it on GitHub.")
    info("published body identical to the file")
    return created


def execute(args):
    repo = repo_name(args.repo)
    num = number(args.number)
    body = read_text(args.body_file, "the body of the comment")
    root = config.require_root()
    cfg = config.load(root)
    config.require_config(cfg)
    owner = config.require_github_owner(cfg)
    comment(github.client(cfg), root, owner, repo, num, body, dry_run=args.dry_run)
    return 0
