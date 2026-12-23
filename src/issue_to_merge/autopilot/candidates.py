"""What the autopilot can take from a repo, verified on GitHub and never from
the text of an issue.

Approval: the author of the issue is one of the approvers of the repo
(settings.py). There is no other route: an issue opened by someone else is
never taken, whatever its labels; if it is of interest, an approver opens one
of their own. A body whose last edit was made by someone who is not an
approver loses the approval, and the issue waits with the reason. The last edit and its editor come from GraphQL
(lastEditedAt, editor); an answer that cannot be read drops the approval. An
approver who edits the body after someone else takes it as theirs: it is the
last edit that counts.

`## Depends on` and `## Zone` fail closed: a reference or a path that cannot
be read keeps the issue waiting, with the reason, instead of being skipped.

A candidate is an open, approved issue without the labels manual, on-hold,
in-progress or needs-person and without a worktree of its own
(repos/.wt/<repo>-<n>), that does not wait for its `## Depends on` and whose
`## Zone` does not overlap with a running session, an issue in progress
elsewhere or an earlier candidate. One whose whole zone is reserved for the
person waits for the go-ahead of an approver (reserved.py).

The owner of an in-progress label: when the autopilot launches a session it
comments a marker with the id of its work folder (.itm/autopilot/folder-id)
before it adds the label. An issue in progress that is not of a running
session of this work folder is someone else's (another work folder, or a
person who works it by hand), unless its last marker carries this folder's id,
was written by this folder's own account and the label was not removed after
it. Every other zone in progress, whoever runs it, counts as taken.
A merged pull request with the revert label is a candidate too, only if an
approver added the label. Reverts go first, then the issues by number.

With priority= in the row, the issues go by the position of their most urgent
priority label (one with none, last) and then by number, and an issue that
waits only for a zone keeps its place: a less urgent one whose zone crosses
its own waits too. The label only orders what passed every other check.
"""
import re

from .. import github
from ..base import ItmError
from . import reserved
from .settings import has_worktree

EXCLUDING = ("manual", "on-hold", "in-progress", "needs-person")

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
_COMMENT_EDITS = ("query($ids: [ID!]!) { nodes(ids: $ids) {"
                  " ... on IssueComment { id lastEditedAt editor { login } } } }")


def _says_nothing(text, settings):
    """Whether the section says Nothing, None or one of the words of the
    row's nothing= option, whole: Nada and Nada. are nothing, Nadador is not."""
    words = "|".join(re.escape(w) for w in settings.nothing_words)
    return bool(re.match(r"^\W*(?:%s)(?!\w)" % words, text.strip(), re.I))


def _nothing_list(settings):
    """Nothing, None or Nada: the words it accepts, for a message."""
    words = settings.nothing_words
    return "%s or %s" % (", ".join(words[:-1]), words[-1])


class Candidate:
    """priority: its most urgent label of the row's priority=, or None."""

    def __init__(self, kind, number, title, zone, priority=None):
        self.kind, self.number, self.title, self.zone = kind, number, title, zone
        self.priority = priority

    def __repr__(self):
        return "Candidate(%s #%d)" % (self.kind, self.number)


class Waiting:
    """reserved: [(path, reason)] when its whole zone is the person's and no
    approver gave the go-ahead; noticed_by: the logins that already said so
    in a comment. priority: as in Candidate. position: its place in the
    list before the number, 0 for all without priority=."""

    def __init__(self, number, title, reasons, reserved=(), noticed_by=(), priority=None,
                 position=0):
        self.number, self.title, self.reasons = number, title, reasons
        self.priority, self.position = priority, position
        self.reserved, self.noticed_by = list(reserved), set(noticed_by)

    def __repr__(self):
        return "Waiting(#%d: %s)" % (self.number, "; ".join(self.reasons))


class Review:
    """What a repo offers: candidates in order, what waits and why, what a
    label keeps out, how many open issues are not approved and the issues in
    progress that are not of a running session of this work folder."""

    def __init__(self):
        self.candidates, self.waiting, self.held, self.unapproved = [], [], [], []
        self.in_progress = []


class Owner:
    """Who holds an in-progress label: folder is the id of the work folder in
    the last valid marker (None without one), login who wrote that marker or,
    without one, who added the label, since when (ISO time), and mine if it is
    this work folder's."""

    def __init__(self, folder, login, since, mine):
        self.folder, self.login, self.since, self.mine = folder, login, since, mine

    def describe(self):
        if self.mine:
            return "this work folder, without a session"
        if self.folder:
            return "the autopilot of another work folder (%s, of %s)" % (self.folder, self.login or "nobody")
        return "marked by %s, by hand or by an earlier version" % (self.login or "an unknown account")


def labels_of(item):
    return {(label.get("name") or "").lower() for label in item.get("labels") or []}


def _login(user):
    return ((user or {}).get("login") or "").lower()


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
    or with Nothing (or a word of the row's nothing=), ([], []). What cannot be read is a block that keeps the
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
    if not numbers and not blocks and text.strip() and not _says_nothing(text, settings):
        blocks.append("its `## %s` to list the issues as #N, or say %s"
                      % (settings.depends_headings[0], _nothing_list(settings)))
    return sorted(numbers), blocks


def zone_of(body, settings, written=None):
    """(paths, blocks) of the `## Zone` section: the paths normalized and
    without repeats, in backticks or alone on a list line. Without the
    section, or with Nothing (or a word of nothing=), ([], []): no zone, no overlap. What cannot be
    read is a block that keeps the issue waiting: a list line that is not a
    path, a path it cannot take (absolute, with .., only a wildcard), or a
    section without any path. written, a dict, gets each path as the body has
    it, with its / at the end or its wildcard."""
    text = section(body, settings.zone_headings)
    paths, blocks = [], []
    if text is None or not text.strip() or _says_nothing(text, settings):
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
                if written is not None:
                    written[path] = part
    if not paths and not blocks:
        blocks.append("its `## %s` to list the paths it touches, or say %s" % (heading, _nothing_list(settings)))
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


# --- The owner of an in-progress label --------------------------------------

MARKER = "<!-- itm-autopilot-owner: %s -->"
_MARKER = re.compile(r"<!--\s*itm-autopilot-owner:\s*([0-9a-f]{8,32})\s*-->")


def valid_folder(text):
    """True if text can be the id of a work folder in a marker."""
    return bool(re.match(r"^[0-9a-f]{8,32}$", text or ""))


def owner_comment(folder, kind):
    """The comment the autopilot leaves before it adds in-progress."""
    what = "this revert" if kind == "revert" else "this issue"
    return (MARKER % folder + "\n" + "The autopilot of work folder `%s` took %s: its in-progress label is that "
            "work folder's. Another work folder leaves it alone and keeps off its `## Zone`." % (folder, what))


def owner(gh, settings, number, folder, me):
    """The Owner of the in-progress label of #number. A marker counts only if
    the label was not removed after it; it is mine only if it carries folder
    and me wrote it."""
    label = settings.label("in-progress").lower()
    marker = None
    for comment in gh.paginate("%s/issues/%d/comments" % (settings.base, number)):
        found = _MARKER.search(comment.get("body") or "")
        if found:
            marker = (found.group(1), _login(comment.get("user")), comment.get("created_at") or "")
    labeled, removed = (None, None), ""
    for event in gh.paginate("%s/issues/%d/events" % (settings.base, number)):
        if ((event.get("label") or {}).get("name") or "").lower() != label:
            continue
        if event.get("event") == "labeled":
            labeled = (_login(event.get("actor")), event.get("created_at"))
        elif event.get("event") == "unlabeled":
            removed = max(removed, event.get("created_at") or "")
    if marker and marker[2] and marker[2] >= removed:
        mine = bool(folder) and marker[0] == folder and bool(me) and marker[1] == me.lower()
        return Owner(marker[0], marker[1], marker[2], mine)
    return Owner(None, labeled[0], labeled[1], False)


# --- GitHub ------------------------------------------------------------------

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


def approval(gh, settings, issue):
    """(state, detail): ("approved", author), ("dropped", reason) when an
    edit by someone who is not an approver took the approval away, or ("no",
    reason) when the author is not an approver."""
    number, author = issue["number"], _login(issue.get("user"))
    if not settings.is_approver(author):
        return "no", "it was opened by %s, who is not an approver" % (author or "an unknown account")
    try:
        edited, editor = last_edit(gh, settings, number)
    except ItmError as error:
        return "dropped", "%s: the approval is not taken without it" % error
    if edited is None or settings.is_approver(editor):
        return "approved", author
    return "dropped", "its body was edited by %s, who is not an approver, after it was opened" % (
        editor or "an unknown account")


def comment_edits(gh, node_ids):
    """{node id: editor login, or "" when unknown} of the comments that were
    edited, from GraphQL. An answer it cannot read is an ItmError."""
    edited = {}
    for start in range(0, len(node_ids), 100):
        ids = node_ids[start:start + 100]
        answer = gh.request("POST", "graphql", body={"query": _COMMENT_EDITS, "variables": {"ids": ids}})[2]
        good = isinstance(answer, dict) and not answer.get("errors")
        nodes = (answer.get("data") or {}).get("nodes") if good else None
        if not isinstance(nodes, list) or len(nodes) != len(ids):
            raise ItmError("GraphQL did not answer who edited the comments: the task is not given without it.")
        for node_id, node in zip(ids, nodes):
            if not isinstance(node, dict) or node.get("id") != node_id or "lastEditedAt" not in node:
                raise ItmError("GraphQL did not answer who edited a comment: the task is not given without it.")
            if node.get("lastEditedAt"):
                edited[node_id] = ((node.get("editor") or {}).get("login") or "").lower()
    return edited


def reserved_zone(gh, settings, number, paths, listed, written=None):
    """(found, noticed_by) of an issue with the zone `paths`: found is
    [(path, reason)] if the whole zone is reserved for the person and no
    approver gave the go-ahead, or []; noticed_by, who already said it in a
    comment. listed is the Reserved of the repo."""
    found = listed.whole(paths, written)
    if not found:
        return [], set()
    comments = list(gh.paginate("%s/issues/%d/comments" % (settings.base, number)))
    given = [c for c in comments if settings.is_approver(_login(c.get("user"))) and reserved.is_go_ahead(c.get("body"))]
    if any(not c.get("node_id") for c in given):
        raise ItmError("a comment came without its node_id: who edited it cannot be checked")
    edited = comment_edits(gh, [c["node_id"] for c in given]) if given else {}
    if any(c["node_id"] not in edited or settings.is_approver(edited[c["node_id"]]) for c in given):
        return [], set()
    return found, {_login(c.get("user")) for c in comments if reserved.is_notice(c.get("body"))}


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
    zones count as taken. So do the zones of the other open issues in
    progress (in_progress: number, title, zone), whoever runs them."""
    running = dict(running or {})
    result = Review()
    found, seen = [], {}
    listed = reserved.Reserved(gh, root, settings.owner, settings.repo)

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
            result.waiting.append(Waiting(number, title, [reason], position=-1 if settings.priority else 0))
            continue
        found.append(((0, 0, number), Candidate("revert", number, title, [])))

    for issue in gh.paginate("%s/issues" % settings.base, {"state": "open"}):
        if issue.get("pull_request"):
            continue
        number, title = issue["number"], issue.get("title") or ""
        if number in running:
            if not running[number]:
                running[number] = zone(issue.get("body"), settings)
            continue
        held = held_by(settings, issue)
        if settings.label("in-progress") in held:
            result.in_progress.append((number, title, zone(issue.get("body"), settings)))
            continue
        if held:
            result.held.append((number, title, held))
            continue
        position, priority = settings.priority_of(labels_of(issue))
        state, detail = approval(gh, settings, issue)
        if state == "no":
            result.unapproved.append(number)
            continue
        if state == "dropped":
            result.waiting.append(Waiting(number, title, ["approval dropped: " + detail], priority=priority,
                                          position=position))
            continue
        if has_worktree(root, settings, number):
            result.waiting.append(Waiting(number, title, [worktree_reason(settings, number)], priority=priority,
                                          position=position))
            continue
        written = {}
        paths, zone_blocks = zone_of(issue.get("body"), settings, written)
        reasons = waits_for(gh, settings, issue, seen) + ["waits for " + block for block in zone_blocks]
        mine, noticed_by = [], ()
        if paths and not zone_blocks:
            try:
                mine, noticed_by = reserved_zone(gh, settings, number, paths, listed, written)
            except ItmError as error:
                reasons.append("its zone could not be compared with the reserved paths: %s" % error)
        if mine:
            reasons.append(reserved.waiting_reason(mine, settings.label("manual")))
        if reasons:
            result.waiting.append(Waiting(number, title, reasons, mine, noticed_by, priority, position))
            continue
        found.append(((1, position, number), Candidate("issue", number, title, paths, priority)))

    taken = {number: paths for number, paths in running.items() if paths}
    taken.update((number, paths) for number, _, paths in result.in_progress if paths)
    # The issues that wait only for a zone, with their order: they keep their
    # place before a less urgent one, never before one of the same priority.
    ahead = []
    for order, candidate in sorted(found, key=lambda pair: pair[0]):
        reasons = []
        for other, paths in sorted(taken.items()):
            crossing = overlap(candidate.zone, paths)
            if crossing:
                reasons.append("waits for #%d, which touches %s" % (other, ", ".join(crossing)))
        for other_order, other in ahead:
            crossing = overlap(candidate.zone, other.zone) if other_order[:2] < order[:2] else []
            if crossing:
                reasons.append("waits for #%d, more urgent (%s) and waiting for its zone, which touches %s"
                               % (other.number, other.priority, ", ".join(crossing)))
        if reasons:
            result.waiting.append(Waiting(candidate.number, candidate.title, reasons, priority=candidate.priority,
                                          position=order[1]))
            ahead.append((order, candidate))
            continue
        if candidate.zone:
            taken[candidate.number] = candidate.zone
        result.candidates.append(candidate)
    # Reverts first and by priority with priority=; by number without it.
    result.waiting.sort(key=lambda item: (item.position, item.number))
    return result
