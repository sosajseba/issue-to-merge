"""Create an issue in a GitHub repo (of ITM_GITHUB_OWNER), with the content
policy applied to the title and the body, and check it after creating it.

  itm issue <repo> --title <title> --body-file <file> [--label <label> ...] [--dry-run]

Before creating it stops if:
  - the title or the body is empty;
  - they do not pass the content policy of the repos (credentials, leak
    phrases, local paths of the work folder);
  - a label does not exist in the repo: a new label is created apart, with
    confirmation (itm api repos/<account>/<repo>/labels -X POST -f name=...);
  - there is already an open issue with the same title: running again a batch
    that was cut halfway does not duplicate the ones already created.
It creates the issue with its labels, reads it back and checks that the
published title, body and labels are the ones asked for. It prints the number
and the link.

--dry-run runs every check and creates nothing: it serves to check the text
before asking for the confirmation.

Creating an issue is an action outside: it is confirmed with the person, with
the title and the labels in view (one OK covers a batch proposed together),
before running it without --dry-run.

From an autopilot session (ITM_AUTOPILOT_SESSION) the issue always carries
manual: it is created with the person's account, and without the label the
autopilot would feed itself. No issue is created with revert: only a person
adds it, on GitHub. Nor with in-progress or needs-person: they are the
autopilot's own state (a session holds the issue, or one stopped and waits
for a person), added by the autopilot or by a person on GitHub. The three are
refused by the names of the repo's row, or the defaults, in any case.

In a repo of catalog/autopilot.tsv, an issue the autopilot would take (the
logged-in account is an approver of the repo, and it carries none of manual,
on-hold, in-progress or needs-person) stops if its body has no
"## Acceptance criteria" (or a heading of the row's criteria= option) with at
least one line: write them, or add manual.
Outside a session, one that passes says so in a line. The label names are the
ones of the repo's row.

There too, an issue without manual whose whole "## Zone" is reserved for the
person (the paths itm merge leaves to the person) gets a warning, never a
stop: the autopilot does not take it until an approver comments
`/itm go-ahead` on it. Add manual if a person will do it.
"""
from .. import config, github, session
from ..autopilot import candidates, reserved, settings as autopilot
from ..base import ItmError, info, read_text, warn
from ..published import check_policy, plain, repo_name

# The labels of the autopilot. manual keeps an issue out of it; revert on a
# merged pull request is a person's approval to revert it.
MANUAL = "manual"
REVERT = "revert"
# in-progress and needs-person are the autopilot's state of an issue.
STATE = ("in-progress", "needs-person")
CRITERIA = (autopilot.CRITERIA_HEADING,)


def configure(parser):
    parser.add_argument("repo")
    parser.add_argument("--title", required=True, help="the title of the issue")
    parser.add_argument("--body-file", required=True,
                        help='the file with the body of the issue; "-" reads the standard input')
    parser.add_argument("--label", action="append", default=[], help="a label that already exists in the repo; repeat it")
    parser.add_argument("--dry-run", action="store_true", help="run every check without creating anything")


def repo_settings(root, owner, repo):
    """The row of the repo in catalog/autopilot.tsv, or None if the autopilot
    is not on there. A catalog that cannot be read stops the command."""
    for row in autopilot.load_catalog(root, owner):
        if row.owner.lower() == owner.lower() and row.repo.lower() == repo.lower():
            return row
    return None


def takes(gh, row, labels):
    """True if the autopilot would take an issue the logged-in account
    creates with these labels: that account is an approver of the repo, and
    no label keeps it out."""
    names = {label.lower() for label in labels}
    if candidates.held_by(row, {"labels": [{"name": n} for n in names]}):
        return False
    login = ((gh.get("user") or {}).get("login") or "")
    return row.is_approver(login)


def has_criteria(body, headings=CRITERIA):
    """True if the body has one of headings with at least one line under it."""
    text = candidates.section(body, headings)
    return bool(text and text.strip())


def reserved_zone(gh, root, row, body):
    """[(path, reason)] if the whole zone of the body is reserved for the
    person; [] if not, without a zone or with one that cannot be read. It is
    only for a warning: what cannot be compared is said, and does not stop."""
    written = {}
    paths, blocks = candidates.zone_of(body, row, written)
    if not paths or blocks:
        return []
    try:
        return reserved.Reserved(gh, root, row.owner, row.repo).whole(paths, written)
    except ItmError as error:
        warn("the zone of the issue could not be compared with the reserved paths: %s" % error)
        return []


def create(gh, root, owner, repo, title, body, labels, dry_run=False):
    """Check and, unless dry_run, create the issue. Returns the created issue
    (None in a dry run)."""
    title, body = (title or "").strip(), plain(body)
    if not title:
        raise ItmError("The title of the issue is empty.")
    if not body.strip():
        raise ItmError("The body of the issue is empty.")
    labels = list(dict.fromkeys(label.strip() for label in labels if label.strip()))
    # With the stored token it would count as added by the person.
    row = repo_settings(root, owner, repo)
    manual, revert = (row.label("manual"), row.label("revert")) if row else (MANUAL, REVERT)
    if any(label.lower() in (REVERT, revert.lower()) for label in labels):
        raise ItmError("itm issue does not add the %s label: it is a person's approval, added on GitHub." % revert)
    for role in STATE:
        name = row.label(role) if row else role
        if any(label.lower() in (role, name.lower()) for label in labels):
            raise ItmError("itm issue does not add the %s label: it is the autopilot's state of an issue, "
                           "added by the autopilot or by a person on GitHub." % name)
    # A session creates the issue with the person's account: without manual,
    # the autopilot would feed itself.
    if session.current() and not any(label.lower() == manual.lower() for label in labels):
        labels.append(manual)
    # An issue the autopilot would take needs criteria it can be checked by.
    autopilot_takes = bool(row) and takes(gh, row, labels)
    if autopilot_takes and not has_criteria(body, row.criteria_headings):
        # The repo's own name for the heading, if its row gives one.
        expected = row.criteria_headings[1] if len(row.criteria_headings) > 1 else row.criteria_headings[0]
        raise ItmError("The autopilot would take this issue and its body has no \"## %s\" with "
                       "at least one line: write them, or add the %s label." % (expected, manual))

    # 1. The same policy a pull request gets.
    check_policy(root, [(title, "issue title"), (body, "issue body")], "The title or the body of the issue")

    base = "repos/%s/%s" % (owner, repo)

    # 2. The labels have to exist: creating one changes the repo, and goes apart.
    existing = {label.get("name") for label in gh.paginate(base + "/labels")}
    missing = [label for label in labels if label not in existing]
    if missing:
        raise ItmError("These labels do not exist in %s/%s: %s. They are created apart, with confirmation."
                       % (owner, repo, ", ".join(missing)))

    # 3. No duplicates: an open issue with the same title already counts.
    open_issues = [i for i in gh.paginate(base + "/issues", {"state": "open"}) if "pull_request" not in i]
    repeated = next((i for i in open_issues if (i.get("title") or "").strip() == title), None)
    if repeated:
        raise ItmError("There is already an open issue with that title: #%s %s"
                       % (repeated.get("number"), repeated.get("html_url")))

    info("issue in %s/%s: %s" % (owner, repo, title))
    info("labels: %s" % (", ".join(labels) or "none"))
    info("policy: no findings")
    whole = reserved_zone(gh, root, row, body) \
        if row and not any(label.lower() == manual.lower() for label in labels) else []
    if whole:
        warn("the whole zone of the issue is reserved for the person (%s): the autopilot does not take it until an "
             "approver comments `%s` on it. If a person will do it, add the %s label."
             % (reserved.describe(whole), reserved.GO_AHEAD, manual))
    elif autopilot_takes:
        info("the autopilot will take this issue: it has criteria and nothing keeps it out.")
    if dry_run:
        info("dry run: nothing was created.")
        return None

    # 4. Create and read back: what was published has to be what was asked.
    created = gh.post(base + "/issues", {"title": title, "body": body, "labels": labels}) or {}
    num = created.get("number")
    if not num:
        raise ItmError("GitHub did not return the number of the issue: check it on GitHub.")
    info("issue #%s: %s" % (num, created.get("html_url")))
    published = gh.get("%s/issues/%s" % (base, num)) or {}
    if (published.get("title") or "").strip() != title or plain(published.get("body")) != body:
        raise ItmError("The issue #%s was created but its title or body differs from what was asked: "
                       "check it on GitHub." % num)
    if sorted(label.get("name") for label in published.get("labels") or []) != sorted(labels):
        raise ItmError("The issue #%s was created but its labels differ from the ones asked for: check it on GitHub."
                       % num)
    info("published title, body and labels identical to what was asked")
    return created


def execute(args):
    repo = repo_name(args.repo)
    body = read_text(args.body_file, "the body of the issue")
    root = config.require_root()
    cfg = config.load(root)
    config.require_config(cfg)
    owner = config.require_github_owner(cfg)
    create(github.client(cfg), root, owner, repo, args.title, body, args.label, dry_run=args.dry_run)
    return 0
