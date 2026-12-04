"""Publish a review on a pull request of a GitHub repo (of ITM_GITHUB_OWNER):
anchored to the commit that was reviewed, with the content policy applied to
the body, and checked after publishing it.

  itm review <repo> <n> --event COMMENT|APPROVE|REQUEST_CHANGES --commit <sha> --body-file <file> [--dry-run]

Before publishing it stops if:
  - the pull request is not open;
  - its head is not --commit: the pull request changed after the review, and
    it has to be reviewed again;
  - the body is empty or does not pass the content policy of the repos
    (credentials, leak phrases, local paths of the work folder).
It publishes with commit_id set to that head, reads the review back and
checks that the published body is the one of the file. It prints the id and
the link.

--dry-run runs every check and publishes nothing: it serves to check the text
before asking for the confirmation.

Publishing is an action outside: it is confirmed with the person, with the
exact text in view, before running it without --dry-run.
"""
from .. import config, github
from ..base import ItmError, info, read_text
from ..published import SHA_RE, check_policy, number, plain, repo_name

EVENTS = ("COMMENT", "APPROVE", "REQUEST_CHANGES")


def configure(parser):
    parser.add_argument("repo")
    parser.add_argument("pr", help="the number of the pull request")
    parser.add_argument("--event", required=True, choices=EVENTS)
    parser.add_argument("--commit", required=True, help="the reviewed sha")
    parser.add_argument("--body-file", required=True,
                        help='the file with the body of the review; "-" reads the standard input')
    parser.add_argument("--dry-run", action="store_true", help="run every check without publishing")


def review(gh, root, owner, repo, num, event, commit, body, dry_run=False):
    """Check and, unless dry_run, publish the review. Returns the published
    review (None in a dry run)."""
    if event not in EVENTS:
        raise ItmError("The event of a review is one of %s." % ", ".join(EVENTS))
    if not SHA_RE.match(commit or ""):
        raise ItmError("--commit has to be the reviewed sha (7 to 40 hexadecimal characters).")
    body = plain(body)
    if not body.strip():
        raise ItmError("The body of the review is empty.")
    base = "repos/%s/%s/pulls/%s" % (owner, repo, num)

    # 1. The pull request is still at the reviewed commit.
    pr = gh.get(base) or {}
    state, head = pr.get("state"), ((pr.get("head") or {}).get("sha") or "")
    if state != "open":
        raise ItmError("The pull request %s is not open (%s)." % (num, state))
    if not head or not head.lower().startswith(commit.lower()):
        raise ItmError("The pull request changed since the review: its head is %s and %s was reviewed. "
                       "Review it again." % (head[:8] or "unknown", commit[:8]))

    # 2. The same policy a pull request gets.
    check_policy(root, [(body, "review body")], "The body of the review")

    info("pull request %s of %s/%s: %s" % (num, owner, repo, pr.get("title")))
    info("author: %s | head: %s | event: %s" % ((pr.get("user") or {}).get("login"), head[:8], event))
    info("policy: no findings")
    if dry_run:
        info("dry run: nothing was published.")
        return None

    # 3. Publish anchored to the verified head.
    created = gh.post(base + "/reviews", {"event": event, "commit_id": head, "body": body}) or {}
    if not created.get("id"):
        raise ItmError("GitHub did not return the id of the review: check it on GitHub.")
    info("review %s (%s): %s" % (created.get("id"), created.get("state"), created.get("html_url")))

    # 4. What was published has to be the file.
    published = gh.get("%s/reviews/%s" % (base, created["id"])) or {}
    if plain(published.get("body")) != body:
        raise ItmError("The review %s was published but its body differs from the file: check it on GitHub."
                       % created["id"])
    if (published.get("commit_id") or head) != head:
        raise ItmError("The review %s was published on %s, not on the reviewed head %s: check it on GitHub."
                       % (created["id"], published.get("commit_id")[:8], head[:8]))
    info("published body identical to the file")
    return created


def execute(args):
    repo = repo_name(args.repo)
    num = number(args.pr, "the pull request")
    if not SHA_RE.match(args.commit):
        raise ItmError("--commit has to be the reviewed sha (7 to 40 hexadecimal characters).")
    body = read_text(args.body_file, "the body of the review")
    root = config.require_root()
    cfg = config.load(root)
    config.require_config(cfg)
    owner = config.require_github_owner(cfg)
    review(github.client(cfg), root, owner, repo, num, args.event, args.commit, body, dry_run=args.dry_run)
    return 0
