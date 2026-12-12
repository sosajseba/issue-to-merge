"""The log of the merges, to measure whether merging without the person gets
it right: one row per merged pull request, with the CI rounds it needed, how
long it took, the version it ran with and who merged it (by): itm, for what
itm merge merged, and person, for an own pull request the person merged on
GitHub. itm ci --wait-merge records the person's merge when it sees it, and
itm autopilot summary --quality first catches up from GitHub the own pull
requests merged in the period that have no row; then it looks on GitHub
whether each pull request was reverted or caused a bug. A row without by is
from before by existed: itm merge wrote it.

It lives in .itm/merges.jsonl of the work folder: every session of the
machine (and every worktree, which is inside the work folder) writes to the
same one.
"""
import calendar
import datetime
import json
import time
from pathlib import Path

from . import __version__, config
from . import gitutil as git
from .base import ItmError
from .github import GitHubError

FILE = "merges.jsonl"
BUG = "bug"
# Who merged it.
BY_ITM = "itm"
BY_PERSON = "person"


def log_file(root):
    return Path(root) / config.STATE_DIR / FILE


def version(root):
    """The version this runs with: the package version and, when the work
    folder is a git repository (its rules and catalogs), its commit:
    0.3.0+1a2b3c4d5e6f."""
    commit = None
    if (Path(root) / ".git").exists():
        commit = git.out(["-C", str(root), "rev-parse", "--short=12", "HEAD"])
    return "%s+%s" % (__version__, commit) if commit else __version__


def record(root, row):
    path = log_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def rows(root):
    """The rows of the log; a line that is not a JSON object is skipped."""
    path, found = log_file(root), []
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return found
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            found.append(row)
    return found


def github_time(text):
    """A moment as GitHub gives it (2026-12-06T10:00:00Z), or None."""
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None


def hours_between(start, end):
    """The hours between two moments of GitHub, with one decimal, or None."""
    a, b = github_time(start), github_time(end)
    if not a or not b:
        return None
    return round(max(0.0, (b - a).total_seconds()) / 3600, 1)


def ci_rounds(gh, base, branch):
    """How many distinct heads of the branch ran the pull request CI: each
    push it took to reach green is one round."""
    runs = gh.paginate("%s/actions/runs" % base, params={"branch": branch, "event": "pull_request"},
                       key="workflow_runs")
    return len({run.get("head_sha") for run in runs if isinstance(run, dict) and run.get("head_sha")})


def _labels(item):
    return {(label.get("name") or "").lower() for label in (item or {}).get("labels") or []
            if isinstance(label, dict)}


def aftermath(gh, base, number, merged_at, revert_label="revert"):
    """What happened after a merged pull request, according to GitHub:
    reverted (it has the revert label, or a merged pull request whose title
    starts with "Revert" names it) and the issues with the bug label, opened
    after the merge, that name it. Read-only."""
    reverted = revert_label.lower() in _labels(gh.get("%s/issues/%d" % (base, number)))
    merged = github_time(merged_at)
    bugs = set()
    for event in gh.paginate("%s/issues/%d/timeline" % (base, number)):
        if not isinstance(event, dict) or event.get("event") != "cross-referenced":
            continue
        source = (event.get("source") or {}).get("issue") or {}
        if source.get("pull_request"):
            if (source.get("pull_request") or {}).get("merged_at") and \
                    str(source.get("title") or "").lower().startswith("revert"):
                reverted = True
            continue
        opened = github_time(source.get("created_at"))
        if BUG in _labels(source) and isinstance(source.get("number"), int) and \
                (merged is None or (opened is not None and opened >= merged)):
            bugs.add(source["number"])
    return {"reverted": reverted, "bugs": sorted(bugs)}


def median(values):
    values = sorted(v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool))
    if not values:
        return None
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2.0


def by(row):
    """Who merged the pull request of a row: a row without by is itm's."""
    return BY_PERSON if row.get("by") == BY_PERSON else BY_ITM


def _key(repo, number):
    return (str(repo or "").lower(), number)


def logged(root):
    """The (repo, number) that already have a row, repo in lowercase."""
    return {_key(row.get("repo"), row.get("pr")) for row in rows(root) if isinstance(row.get("pr"), int)}


def epoch(text):
    """A moment of GitHub as seconds since the epoch (UTC), or None."""
    moment = github_time(text)
    return calendar.timegm(moment.timetuple()) if moment else None


def record_person(gh, root, full_name, pr, rounds=None, known=None):
    """The row of an own pull request that the person merged on GitHub, if it
    has none yet (itm merge already wrote it, or an earlier catch-up did).
    pr: the pull request as GitHub gives it, merged. Returns True if it
    recorded it. The CI rounds are counted on GitHub unless given; if they
    cannot be counted, the row goes without them."""
    number = pr.get("number")
    if not isinstance(number, int) or not pr.get("merged_at"):
        return False
    known = logged(root) if known is None else known
    if _key(full_name, number) in known:
        return False
    branch = (pr.get("head") or {}).get("ref")
    if rounds is None and branch:
        try:
            rounds = ci_rounds(gh, "repos/%s" % full_name, branch)
        except (GitHubError, ItmError):  # a count that fails leaves the row without it
            rounds = None
    record(root, {
        "at": epoch(pr.get("merged_at")) or round(time.time(), 3), "repo": full_name, "pr": number,
        "title": pr.get("title"), "branch": branch, "sha": pr.get("merge_commit_sha"),
        "opened": pr.get("created_at"), "merged": pr.get("merged_at"),
        "hours": hours_between(pr.get("created_at"), pr.get("merged_at")), "ci_rounds": rounds,
        "version": version(root), "autopilot": None, "by": BY_PERSON,
        "merged_by": (pr.get("merged_by") or {}).get("login")})
    known.add(_key(full_name, number))
    return True


def catch_up(gh, root, repos, since, me):
    """Record the own pull requests (opened by `me`) of `repos` (owner/name)
    merged since `since` (seconds) that have no row: the person merged them on
    GitHub. Returns how many it recorded. Reads GitHub (the search and each
    pull request); a repo it cannot read raises GitHubError for the caller to
    say."""
    day = time.strftime("%Y-%m-%d", time.gmtime(since))
    known, added = logged(root), 0
    for full_name in repos:
        found = gh.paginate("search/issues", params={
            "q": "repo:%s is:pr is:merged author:%s merged:>=%s" % (full_name, me, day)}, key="items")
        for item in found:
            number = item.get("number") if isinstance(item, dict) else None
            if not isinstance(number, int) or _key(full_name, number) in known:
                continue
            pr = gh.get("repos/%s/pulls/%d" % (full_name, number)) or {}
            when = epoch(pr.get("merged_at"))
            if when is None or when < since:
                continue
            if record_person(gh, root, full_name, pr, known=known):
                added += 1
    return added
