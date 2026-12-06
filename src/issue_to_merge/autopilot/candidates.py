"""What the autopilot can take from a repo, verified on GitHub and never from
the text of an issue.

Approval, by one of the routes of the repo (settings.py):
  - author: the author of the issue is an approver;
  - label: the autopilot label was added by an approver (the issue events),
    and the body was not edited afterwards by someone who is not one.
With either route, a body whose last edit was made by someone who is not an
approver (after the label, on the label route) loses the approval, and the
issue waits with the reason. The last edit and its editor come from GraphQL
(lastEditedAt, editor); an answer that cannot be read drops the approval. An
approver who edits the body after someone else takes it as theirs: it is the
last edit that counts.

`## Depends on` and `## Zone` fail closed: a reference or a path that cannot
be read keeps the issue waiting, with the reason, instead of being skipped.

A candidate is an open, approved issue without the labels manual, on-hold,
in-progress or needs-person and without a worktree of its own
(repos/.wt/<repo>-<n>), that does not wait for its `## Depends on` and whose
`## Zone` does not overlap with a running session or an earlier candidate.
A merged pull request with the revert label is a candidate too, only if an
approver added the label. Reverts go first, then the issues by number.
"""
import re
from datetime import datetime

from .. import github
from ..base import ItmError
from .settings import has_worktree

EXCLUDING = ("manual", "on-hold", "in-progress", "needs-person")

_NOTHING = re.compile(r"^\W*(nothing|none)\b", re.I)
# #N, repo#N, account/repo#N; and the URL of an issue or pull request.
_REFERENCE = re.compile(r"(?<![\w/.#-])(?:(?:([\w.-]+)/)?([\w.-]+))?#(\d+)\b")
_ISSUE_URL = re.compile(r"github\.com/([\w.-]+)/([\w.-]+)/(?:issues|pull)/(\d+)", re.I)
_BACKTICKS = re.compile(r"`([^`\n]+)`")
_LONE_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(\S+)\s*$")
_LIST_LINE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\S")
_WILDCARD = re.compile(r"[*?\[{]")

_EDIT_QUERY = ("query($owner: String!, $name: String!, $number: Int!) {"
               " repository(owner: $owner, name: $name) {"
               " issue(number: $number) { lastEditedAt editor { login } } } }")


class Candidate:
    def __init__(self, kind, number, title, zone, route=""):
        self.kind, self.number, self.title, self.zone, self.route = kind, number, title, zone, route

    def __repr__(self):
        return "Candidate(%s #%d)" % (self.kind, self.number)


class Waiting:
    def __init__(self, number, title, reasons):
        self.number, self.title, self.reasons = number, title, reasons

    def __repr__(self):
        return "Waiting(#%d: %s)" % (self.number, "; ".join(self.reasons))


class Review:
    """What a repo offers: candidates in order, what waits and why, what a
    label keeps out and how many open issues are not approved."""

    def __init__(self):
        self.candidates, self.waiting, self.held, self.unapproved = [], [], [], []


def labels_of(item):
    return {(label.get("name") or "").lower() for label in item.get("labels") or []}


def _login(user):
    return ((user or {}).get("login") or "").lower()


def _time(value):
    """A GitHub timestamp as a datetime, or None if it cannot be read."""
    try:
        return datetime.strptime(value or "", "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


# --- Sections of the body -------------------------------------------------------

def section(body, headings):
    """The text of the `<heading>` sections of the body (one of headings,
    without regard to case, at any level and in bold or not), each up to the
    next heading, joined. None if there is none."""
    names = "|".join(re.escape(h) for h in headings)
    pattern = re.compile(r"^#{1,6}[ \t]+(?:\*\*|__)?(?:%s)(?![\w])(?:\*\*|__)?[ \t]*:?(?:\*\*|__)?"
                         r"(?P<text>.*?)(?=^#{1,6}[ \t]|\Z)" % names, re.M | re.S | re.I)
    found = [match.group("text") for match in pattern.finditer(body or "")]
    return "\n".join(found) if found else None


def dependencies(body, settings):
    """(numbers, blocks) of the `## Depends on` section. Without the section,
    or with Nothing, ([], []). What cannot be read is a block that keeps the
    issue waiting: a reference to another repo, or text without any #N."""
    text = section(body, settings.depends_headings)
    if text is None:
        return [], []
    numbers, blocks = [], []

    def note(account, name, number):
        if name and (name.lower() != settings.repo.lower()
                     or (account and account.lower() != settings.owner.lower())):
            blocks.append("%s#%s, of another repo" % ("%s/%s" % (account, name) if account else name, number))
        elif int(number) not in numbers:
            numbers.append(int(number))

    for account, name, number in _ISSUE_URL.findall(text):
        note(account, name, number)
    rest = _ISSUE_URL.sub(" ", text)
    for account, name, number in _REFERENCE.findall(rest):
        note(account, name, number)
    if re.search(r"#[0-9]", _REFERENCE.sub(" ", rest)):
        # #1/#2, #12abc: a reference it cannot read is not skipped.
        blocks.append("its `## %s` to write each reference as #N, apart" % settings.depends_headings[0])
    if not numbers and not blocks and text.strip() and not _NOTHING.match(text.strip()):
        blocks.append("its `## %s` to list the issues as #N, or say Nothing" % settings.depends_headings[0])
    return sorted(numbers), blocks


def zone_of(body, settings):
    """(paths, blocks) of the `## Zone` section: the paths normalized and
    without repeats, in backticks or alone on a list line. Without the
    section, or with Nothing, ([], []): no zone, no overlap. What cannot be
    read is a block that keeps the issue waiting: a list line that is not a
    path, a path it cannot take (absolute, with .., only a wildcard), or a
    section without any path."""
    text = section(body, settings.zone_headings)
    paths, blocks = [], []
    if text is None or not text.strip() or _NOTHING.match(text.strip()):
        return paths, blocks
    heading = settings.zone_headings[0]
    for line in text.splitlines():
        parts = _BACKTICKS.findall(line)
        if not parts:
            item = _LONE_ITEM.match(line)
            if item:
                parts = [item.group(1)]
            elif _LIST_LINE.match(line):
                blocks.append("its `## %s` to write each path in backticks: %s" % (heading, line.strip()[:60]))
        for part in parts:
            path = zone_path(part)
            if path is None:
                blocks.append("its `## %s` to name paths of the repo, not %s" % (heading, part.strip()[:60]))
            elif path not in paths:
                paths.append(path)
    if not paths and not blocks:
        blocks.append("its `## %s` to list the paths it touches, or say Nothing" % heading)
    return paths, blocks


def zone(body, settings):
    """The paths of the `## Zone` section that could be read."""
    return zone_of(body, settings)[0]


def zone_path(text):
    """A path of a zone, or None if it is not one: a sentence, an absolute
    path or one with .. do not count; a wildcard cuts the path there
    (src/**/x.py is src)."""
    text = _WILDCARD.split(text.strip().replace("\\", "/"), 1)[0]
    text = re.sub(r":\d+(?::\d+)?$", "", text)  # src/x.py:42, a line
    if not text or re.search(r"\s", text) or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        return None
    parts = [p for p in text.split("/") if p and p != "."]
    if not parts or ".." in parts:
        return None
    return "/".join(parts)


def overlap(ones, others):
    """The paths where two zones overlap: the same path, or one inside the
    other (of the two, the more precise). Without regard to case: on Windows
    and macOS src/App and src/app are the same folder."""
    found = []
    for a in ones:
        for b in others:
            low_a, low_b = a.lower(), b.lower()
            if low_a == low_b or low_a.startswith(low_b + "/") or low_b.startswith(low_a + "/"):
                path = a if len(a) >= len(b) else b
                if path not in found:
                    found.append(path)
    return found


# --- GitHub ------------------------------------------------------------------

def default_routes(gh, settings):
    """label in a public repo, author in a private one. A repo that cannot be
    read is an error: its visibility is not guessed."""
    data = gh.get(settings.base) or {}
    if not isinstance(data.get("private"), bool):
        raise ItmError("The visibility of %s could not be read." % settings.full_name)
    return ["author"] if data["private"] else ["label"]


def routes_of(gh, settings):
    return list(settings.routes) if settings.routes else default_routes(gh, settings)


def last_labeled(gh, settings, number, label):
    """(login, time) of the last time the label was added, from the events
    of the issue or pull request; (None, None) if it never was."""
    who, when = None, None
    for event in gh.paginate("%s/issues/%d/events" % (settings.base, number)):
        if event.get("event") == "labeled" and ((event.get("label") or {}).get("name") or "").lower() == label.lower():
            who, when = _login(event.get("actor")), event.get("created_at")
    return who, when


def last_edit(gh, settings, number):
    """(time, editor) of the last edit of the body of an issue, from GraphQL;
    (None, None) if it was never edited. An answer it cannot read is an
    ItmError."""
    variables = {"owner": settings.owner, "name": settings.repo, "number": number}
    answer = gh.request("POST", "graphql", body={"query": _EDIT_QUERY, "variables": variables})[2]
    if not isinstance(answer, dict) or answer.get("errors"):
        raise ItmError("GraphQL did not answer the last edit of #%d" % number)
    issue = ((answer.get("data") or {}).get("repository") or {}).get("issue")
    if not isinstance(issue, dict) or "lastEditedAt" not in issue:
        raise ItmError("GraphQL did not answer the last edit of #%d" % number)
    if not issue.get("lastEditedAt"):
        return None, None
    return issue["lastEditedAt"], _login(issue.get("editor")) or None


def approval(gh, settings, issue, routes):
    """(state, detail): ("approved", route), ("dropped", reason) when a route
    approved it and an edit took the approval away, or ("no", reason)."""
    number = issue["number"]
    by_author = "author" in routes and settings.is_approver(_login(issue.get("user")))
    label_time, not_approved = None, "neither its author nor the %s label approve it" % settings.label("autopilot")
    if "label" in routes and settings.label("autopilot").lower() in labels_of(issue):
        who, when = last_labeled(gh, settings, number, settings.label("autopilot"))
        if settings.is_approver(who):
            label_time = when
        else:
            not_approved = "the label %s was added by %s, who is not an approver" % (
                settings.label("autopilot"), who or "nobody")
    if not by_author and label_time is None:
        return "no", not_approved

    try:
        edited, editor = last_edit(gh, settings, number)
    except ItmError as error:
        return "dropped", "%s: the approval is not taken without it" % error
    if edited is None or settings.is_approver(editor):
        return "approved", "author" if by_author else "label"
    # Edited by someone who does not approve: only an approval given after
    # that edit (the label, added later) still holds.
    if label_time is not None:
        edit_time, labeled = _time(edited), _time(label_time)
        if edit_time is not None and labeled is not None and edit_time < labeled:
            return "approved", "label"
    return "dropped", "its body was edited by %s, who is not an approver, %s" % (
        editor or "an unknown account", "after the label" if label_time is not None else "after it was opened")


def dependency_state(gh, settings, number):
    """None if #number is done (an issue closed as completed or a merged pull
    request); otherwise (open, why): open is True when it only has to be
    closed, the normal case. An error reading it is never taken as done."""
    try:
        item = gh.get("%s/issues/%d" % (settings.base, number)) or {}
    except github.GitHubError as error:
        if error.status in (404, 410):
            return False, "#%d, which does not exist" % number
        return False, "#%d, which could not be read (%s)" % (number, error)
    except ItmError as error:
        return False, "#%d, which could not be read (%s)" % (number, error)
    if item.get("pull_request"):
        if (item.get("pull_request") or {}).get("merged_at"):
            return None
        if item.get("state") == "open":
            return True, "#%d" % number
        return False, "#%d, a pull request closed without merging" % number
    if item.get("state") == "open":
        return True, "#%d" % number
    if item.get("state") == "closed" and item.get("state_reason") == "completed":
        return None
    if item.get("state_reason") == "not_planned":
        return False, "#%d, closed as not planned" % number
    return False, "#%d, closed without completing (%s)" % (number, item.get("state_reason") or "no reason")


def waits_for(gh, settings, issue, seen):
    """The reasons an issue waits for its dependencies: [] if it waits for
    nothing. seen caches the state of each number across issues."""
    numbers, blocks = dependencies(issue.get("body"), settings)
    reasons = []
    for number in numbers:
        if number == issue["number"]:
            blocks.append("#%d, which is the issue itself" % number)
            continue
        if number not in seen:
            seen[number] = dependency_state(gh, settings, number)
        if seen[number] is not None:
            (reasons if seen[number][0] else blocks).append(seen[number][1])
    return ["waits for " + r for r in reasons + blocks]


def held_by(settings, item):
    """The labels that keep an issue or pull request out (manual, on-hold,
    in-progress, needs-person, by their names in the repo)."""
    names = labels_of(item)
    return [settings.label(role) for role in EXCLUDING if settings.label(role).lower() in names]


def revert_refusal(gh, settings, item):
    """Why a pull request is not a revert to take, or None: it has to be
    merged and carry the revert label, added by an approver."""
    number, label = item["number"], settings.label("revert")
    if not (item.get("pull_request") or {}).get("merged_at"):
        return "#%d is a pull request that is not merged: there is nothing to revert" % number
    if label.lower() not in labels_of(item):
        return "#%d is a pull request without the label %s" % (number, label)
    who, _ = last_labeled(gh, settings, number, label)
    if not settings.is_approver(who):
        return "the label %s was added by %s, who is not an approver" % (label, who or "nobody")
    return None


def worktree_reason(settings, number):
    return "has its worktree, repos/.wt/%s-%d: it is not taken until it is removed" % (settings.repo, number)


def review(gh, root, settings, running=None):
    """What the repo offers now. running: {number: zone} of the sessions
    already running in this repo; their issues are not candidates and their
    zones count as taken."""
    running = dict(running or {})
    result = Review()
    routes = routes_of(gh, settings)
    found, seen = [], {}

    for item in gh.paginate("%s/issues" % settings.base, {"state": "all", "labels": settings.label("revert")}):
        number, title = item["number"], item.get("title") or ""
        if not item.get("pull_request") or not (item.get("pull_request") or {}).get("merged_at"):
            continue
        if number in running:
            continue
        held = held_by(settings, item)
        if held:
            result.held.append((number, title, held))
            continue
        reason = revert_refusal(gh, settings, item)
        if not reason and has_worktree(root, settings, number):
            reason = worktree_reason(settings, number)
        if reason:
            result.waiting.append(Waiting(number, title, [reason]))
            continue
        found.append(((0, number), Candidate("revert", number, title, [], "label")))

    for issue in gh.paginate("%s/issues" % settings.base, {"state": "open"}):
        if issue.get("pull_request"):
            continue
        number, title = issue["number"], issue.get("title") or ""
        if number in running:
            if not running[number]:
                running[number] = zone(issue.get("body"), settings)
            continue
        held = held_by(settings, issue)
        if held:
            result.held.append((number, title, held))
            continue
        state, detail = approval(gh, settings, issue, routes)
        if state == "no":
            result.unapproved.append(number)
            continue
        if state == "dropped":
            result.waiting.append(Waiting(number, title, ["approval dropped: " + detail]))
            continue
        if has_worktree(root, settings, number):
            result.waiting.append(Waiting(number, title, [worktree_reason(settings, number)]))
            continue
        paths, zone_blocks = zone_of(issue.get("body"), settings)
        reasons = waits_for(gh, settings, issue, seen) + ["waits for " + block for block in zone_blocks]
        if reasons:
            result.waiting.append(Waiting(number, title, reasons))
            continue
        found.append(((1, number), Candidate("issue", number, title, paths, detail)))

    taken = {number: paths for number, paths in running.items() if paths}
    for _, candidate in sorted(found, key=lambda pair: pair[0]):
        crossings = [(other, overlap(candidate.zone, paths)) for other, paths in sorted(taken.items())]
        crossings = [(other, paths) for other, paths in crossings if paths]
        if crossings:
            result.waiting.append(Waiting(candidate.number, candidate.title, [
                "waits for #%d, which touches %s" % (other, ", ".join(paths)) for other, paths in crossings]))
            continue
        if candidate.zone:
            taken[candidate.number] = candidate.zone
        result.candidates.append(candidate)
    result.waiting.sort(key=lambda item: item.number)
    return result
