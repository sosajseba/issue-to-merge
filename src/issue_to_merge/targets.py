"""The targets of the quality report: one of speed and one of quality, over
the last WINDOW days against the WINDOW before, and the quadrant of the two by
two they fall in, with what it suggests. It decides nothing. Then the
classifier, in shadow or deciding once catalog/classify.tsv approves it: its
decisions against who merged and what happened after, and its last
evaluation.

  - Speed: the share of the merged own pull requests that merged without the
    person (by: itm in the log of merges, autopilot and manual sessions),
    overall and per repo, and the median hours from the pull request opened to
    the merge. A revert pull request of the autopilot is left out, as in the
    quality lines: it corrects another merge.
  - Quality: the share of the merged pull requests reverted or with a bug
    after, over those judged: reverted (a revert session of the autopilot, or
    GitHub), with a bug after (GitHub), or clean when GitHub was looked at
    MATURE days or more after the merge (a bug takes time to show up: an
    earlier clean look does not judge it).
  - Waiting for the person: of what the person merged, the median hours from
    ready to the merge. Ready is the later of two hand-overs before the merge:
    the first itm merge of the last head that reached the classifier (every
    other control passed, CI green), from .itm/classify/decisions.jsonl, and
    the last autopilot session that ended needs-person with that pull request.
    A pull request without either is not counted, and the line says how many
    had one.

The person's merges get into the log only by itm ci --wait-merge and by the
catch-up of itm autopilot summary --quality, back --days. Each catch-up that
read every repo is kept in .itm/quality/caught-up.jsonl: the share without the
person is compared only when consecutive catch-ups cover both windows up to
the last day (itm autopilot summary --quality --days 60 covers them once);
otherwise it says from when they are covered.

The two by two, with the catch-ups covering both windows and at least
MIN_DATA merged and MIN_DATA judged in each (otherwise it says too little data
and why):

  - slower: the share without the person fell more than MARGIN points, or the
    median to merge grew more than SLOWER times and by at least MIN_HOURS;
    faster, the opposite; otherwise the same;
  - worse: the share reverted or with a bug after grew more than MARGIN
    points; better, the opposite; otherwise the same.

When the share and the median move in opposite directions, slower wins.
Faster (or the same) and the same or better: keep going. Faster and worse:
add tests or controls for what got through (the retro of each one, in the
improvements flow). Slower and the same or better: look for the new
bottleneck (CI rounds, catching up with the default branch, waiting for the
person). Slower and worse: tighten, more goes to the person, until it
recovers.

What GitHub said of each pull request (reverted, bugs after) is kept in
.itm/quality/aftermath.jsonl, with when it was looked at, when itm autopilot
summary --quality reads it, so the windows use it without reading GitHub
again: --quality reads only the pull requests of its --days, as before. A
pull request never looked at, or looked at too early, counts as not judged
until a run whose --days covers it looks again.

Besides those two files, it reads the log of merges, the history of the
autopilot, and the decisions, the evaluations and the approvals of the
classifier. No network.
"""
import datetime
import json
import math
import os
import time
from pathlib import Path

from . import classify, config, finish, merges, stops
from .base import ItmError

WINDOW = 30
MIN_DATA = 10
# Points of a share (0 to 100).
MARGIN = 5
SLOWER = 1.25
MIN_HOURS = 0.5
MATURE = 7
AFTERMATH = "quality/aftermath.jsonl"
CAUGHT_UP = "quality/caught-up.jsonl"
DAY = 86400
# Beyond this a moment is not one (year 5138): a broken row.
LAST_MOMENT = 1e11


def aftermath_file(root):
    return Path(root) / config.STATE_DIR / AFTERMATH


def caught_up_file(root):
    return Path(root) / config.STATE_DIR / CAUGHT_UP


def _jsonl(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    found = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            found.append(row)
    return found


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _moment(value):
    """A moment in seconds that a row can hold, or None."""
    return value if _number(value) and 0 <= value < LAST_MOMENT else None


def _key(repo, number):
    return (str(repo or "").lower(), number)


def _rewrite(path, rows):
    """Replace a file with these rows, through a temporary one; a failure
    loses only the cache."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".%d.tmp" % os.getpid())
        with open(str(temporary), "w", encoding="utf-8", newline="\n") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        os.replace(str(temporary), str(path))
    except OSError:
        pass


def remember(root, seen, now=None):
    """Keep what GitHub said of each pull request ({(repo, pr):
    {"reverted", "bugs"} or None}) and when, one row per pull request."""
    now = round(time.time(), 3) if now is None else now
    rows = dict(((row["repo"], row["pr"]), row) for row in _aftermath_rows(root))
    changed = False
    for key, found in seen.items():
        if found is not None:
            rows[key] = {"looked": now, "repo": key[0], "pr": key[1], "reverted": bool(found.get("reverted")),
                         "bugs": [bug for bug in found.get("bugs") or [] if isinstance(bug, int)]}
            changed = True
    if changed:
        _rewrite(aftermath_file(root), [rows[key] for key in sorted(rows)])


def _aftermath_rows(root):
    found = []
    for row in _jsonl(aftermath_file(root)):
        if isinstance(row.get("pr"), int) and isinstance(row.get("bugs"), list) and \
                _moment(row.get("looked")) is not None:
            found.append({"looked": row["looked"], "repo": str(row.get("repo") or "").lower(), "pr": row["pr"],
                          "reverted": bool(row.get("reverted")), "bugs": row["bugs"]})
    return found


def remembered(root):
    """The last thing GitHub said of each pull request, by (repo, pr):
    {"reverted", "bugs", "looked"}."""
    return dict(((row["repo"], row["pr"]), {"reverted": row["reverted"], "bugs": row["bugs"],
                                            "looked": row["looked"]}) for row in _aftermath_rows(root))


def remember_catch_up(root, since, now=None):
    """A catch-up of the person's merges that read every repo, from `since`."""
    row = {"at": round(time.time(), 3) if now is None else now, "since": since}
    try:
        path = caught_up_file(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(path), "a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(row) + "\n")
    except OSError:
        pass


def caught_up(root):
    """(from, until): the span the consecutive catch-ups cover, going back
    from the last one; (None, None) without any."""
    runs = sorted((row["at"], row["since"]) for row in _jsonl(caught_up_file(root))
                  if _moment(row.get("at")) is not None and _moment(row.get("since")) is not None
                  and row["since"] <= row["at"])
    if not runs:
        return None, None
    until, covered = runs[-1]
    for at, since in reversed(runs[:-1]):
        if at >= covered:
            covered = min(covered, since)
    return covered, until


def merged_at(row):
    """The moment of the merge of a row of the log, in seconds: when it was
    recorded (itm merge, right after merging; a person's merge, its moment on
    GitHub), as the quality lines take it."""
    return _moment(row.get("at")) or _moment(merges.epoch(row.get("merged")))


def _decisions(root):
    """The kept decisions of the classifier: (repo, pr, at, head, digest,
    model, decision), oldest first."""
    found = []
    for row in _jsonl(classify.decisions_file(root)):
        key = row.get("key")
        if not isinstance(key, list) or len(key) != 6 or not isinstance(key[2], int) or \
                not all(isinstance(part, str) for part in key[3:]) or _moment(row.get("at")) is None or \
                not isinstance(row.get("decision"), dict):
            continue
        found.append((str(key[1]).lower(), key[2], row["at"], key[3], key[4], key[5], row["decision"]))
    return found


def _evaluations_file(root):
    from .commands import classify as classify_command
    return classify_command.evaluations_file(root)


class Row:
    """A merged pull request of the log, with what is known of it."""

    def __init__(self, log, aftermath, reverted):
        self.repo = str(log["repo"])
        self.pr = log["pr"]
        self.at = merged_at(log)
        self.by = merges.by(log)
        self.hours = log.get("hours")
        self.ci_rounds = log.get("ci_rounds")
        self.classified = log.get("classified")
        self.reverted = reverted or bool(aftermath and aftermath.get("reverted"))
        bugs = None if aftermath is None else list(aftermath.get("bugs") or [])
        if bugs == [] and not self.reverted and (aftermath.get("looked") or 0) < self.at + MATURE * DAY:
            bugs = None  # clean, but looked at too early to say so
        self.bugs = bugs
        self.ready = None
        self.shadow = None  # what it would have decided, in shadow
        self.decided = None  # what it decided, approved

    @property
    def judged(self):
        return self.reverted or self.bugs is not None

    @property
    def bad(self):
        return self.reverted or bool(self.bugs)

    def outcome(self):
        if self.reverted:
            return "reverted"
        if self.bugs:
            return "with a bug after"
        return "clean" if self.bugs is not None else "not looked at"


def _pct(part, whole):
    return "%d of %d (%d%%)" % (part, whole, round(100.0 * part / whole)) if whole else "0 of 0"


def _points(part, whole):
    return round(100.0 * part / whole) if whole else None


def _hours(value):
    return "%.1f h" % value if value is not None else "no time"


def _day(seconds):
    return datetime.datetime.fromtimestamp(seconds).strftime("%Y-%m-%d")


class Window:
    def __init__(self, rows, sessions):
        self.rows = rows
        self.sessions = sessions
        self.alone = [row for row in rows if row.by == merges.BY_ITM]
        self.person = [row for row in rows if row.by == merges.BY_PERSON]
        self.judged = [row for row in rows if row.judged]
        self.bad = [row for row in self.judged if row.bad]
        self.median = merges.median(row.hours for row in rows)
        self.ready = merges.median(row.ready for row in self.person)
        self.handed = [row for row in self.person if row.ready is not None]
        ci = [row.ci_rounds for row in rows if isinstance(row.ci_rounds, int) and not isinstance(row.ci_rounds, bool)]
        self.ci = float(sum(ci)) / len(ci) if ci else None
        self.sync_main = sum(s["catch_up"]["sync_main"] for s in sessions
                             if isinstance(s.get("catch_up"), dict) and _number(s["catch_up"].get("sync_main")))

    def share(self):
        return _points(len(self.alone), len(self.rows))

    def bad_share(self):
        return _points(len(self.bad), len(self.judged))

    def enough(self):
        return len(self.rows) >= MIN_DATA and len(self.judged) >= MIN_DATA


def _longer(a, b):
    """Whether the median a is longer enough than b to count."""
    return a is not None and b is not None and a > b * SLOWER and a - b >= MIN_HOURS


def speed(now, before):
    """faster, the same or slower."""
    share, was = now.share(), before.share()
    if share < was - MARGIN or _longer(now.median, before.median):
        return "slower"
    if share > was + MARGIN or _longer(before.median, now.median):
        return "faster"
    return "the same"


def quality(now, before):
    """better, the same or worse."""
    share, was = now.bad_share(), before.bad_share()
    if share > was + MARGIN:
        return "worse"
    if share < was - MARGIN:
        return "better"
    return "the same"


def _names(rows):
    return ", ".join("%s#%s" % (row.repo.split("/")[-1], row.pr) for row in rows)


def quadrant(now, before):
    """(name, the suggestion) of the two by two."""
    fast, good = speed(now, before), quality(now, before)
    slower, worse = fast == "slower", good == "worse"
    if not slower and not worse:
        return ("%s, quality %s" % (fast, good), "keep going.")
    if not slower:
        return ("%s, quality worse" % fast,
                "add tests or controls for what got through (%s): the retro of each one, in the improvements flow."
                % _names(now.bad))
    if not worse:
        return ("slower, quality %s" % good, "look for the new bottleneck: CI rounds %s on average against %s; "
                "sync-main %d against %d in the autopilot sessions; waiting for the person %s median against %s." % (
                    "%.1f" % now.ci if now.ci is not None else "unknown",
                    "%.1f" % before.ci if before.ci is not None else "unknown", now.sync_main, before.sync_main,
                    _hours(now.ready), _hours(before.ready)))
    return ("slower, quality worse", "tighten: more goes to the person (fewer kinds the session merges, reserved "
            "paths) until it recovers.")


def _ready(root, history, rows):
    """The moment each pull request the person merged was ready (Row.ready,
    in hours to the merge)."""
    decisions, ended = {}, {}
    for repo, pr, at, head, _digest, _model, _decision in _decisions(root):
        decisions.setdefault((repo, pr), []).append((at, head))
    for row in history:
        at = _moment(row.get("at"))
        if row.get("end") == finish.NEEDS_PERSON and isinstance(row.get("pr"), int) and at is not None:
            ended.setdefault(_key(row.get("repo"), row["pr"]), []).append(at)
    for row in rows:
        if row.by != merges.BY_PERSON:
            continue
        key = _key(row.repo, row.pr)
        moments = []
        kept = sorted(item for item in decisions.get(key, []) if item[0] <= row.at)
        if kept:
            head = kept[-1][1]
            moments.append(min(at for at, other in kept if other == head))
        moments += [at for at in ended.get(key, []) if at <= row.at]
        if moments:
            row.ready = round((row.at - max(moments)) / 3600.0, 1)


def _approved(root):
    try:
        return classify.approvals(root)
    except ItmError:
        return set()


def _shadow(root, rows):
    """The decision of the classifier on each row, in shadow (row.shadow) or
    approved (row.decided): the one itm merge recorded in its row of the log,
    or, for what the person merged, the last kept decision before the merge,
    in shadow when the catalog does not approve its instructions and the
    model that answered it (as itm merge compares them, not the alias it was
    asked with)."""
    approved = _approved(root)
    kept = {}
    for repo, pr, at, _head, digest, model, decision in _decisions(root):
        kept.setdefault((repo, pr), []).append((at, digest, model, decision))
    for row in rows:
        if row.by == merges.BY_ITM:
            if isinstance(row.classified, dict) and \
                    row.classified.get("decision") in (classify.PERSON, classify.SESSION):
                if row.classified.get("shadow"):
                    row.shadow = row.classified["decision"]
                else:
                    row.decided = row.classified["decision"]
            continue
        before = sorted((item for item in kept.get(_key(row.repo, row.pr), []) if item[0] <= row.at),
                        key=lambda item: item[0])
        if before:
            _at, digest, model, decision = before[-1]
            if decision.get("decision") in (classify.PERSON, classify.SESSION):
                if (decision.get("digest") or digest, decision.get("model") or model) in approved:
                    row.decided = decision["decision"]
                else:
                    row.shadow = decision["decision"]


def current_model(root):
    """The model the classifier asks in this work folder, as itm merge picks
    it (the agent of the work folder and the model of its catalog: an alias,
    such as sonnet), or None when it cannot be told."""
    from .agents import load_models
    from .autopilot.rounds import agent_of
    try:
        agent = agent_of(config.load(root))
        agent.use_catalog(load_models(root))
        return classify.model_of(agent)
    except ItmError:
        return None


def answering_model(root, sign):
    """The model that answered the last kept decision of the instructions
    `sign` asked with the current model (the one an approval names, as
    itm merge compares it), or None when it was never asked or the current
    model cannot be told."""
    asked = current_model(root)
    if asked is None:
        return None
    for _repo, _pr, _at, _head, digest, model, decision in sorted(_decisions(root), key=lambda item: item[2],
                                                                   reverse=True):
        if digest == sign and model == asked:
            return decision.get("model") or model
    return None


def approval(root):
    """The state of the classifier now, for the title of its section:
    ("deciding", digest, model, evaluation) when catalog/classify.tsv
    approves the current instructions with the model that answers them (the
    last one that did); ("not asked", digest, models, evaluations) when it
    approves the current instructions but the model that answers is not known
    yet (itm merge decides only if it is one of those); None while it runs in
    shadow, and when the catalog cannot be read (itm merge decides nothing
    then)."""
    try:
        rows = classify.approval_rows(root)
    except ItmError:
        return None
    sign = classify.digest()
    approved = {model: reason for (digest, model), reason in rows.items() if digest == sign}
    if not approved:
        return None
    model = answering_model(root, sign)
    if model is not None:
        return ("deciding", sign, model, approved[model]) if model in approved else None
    models = sorted(approved)
    return "not asked", sign, " or ".join(models), "; ".join(approved[name] for name in models)


def last_evaluation(root):
    """The last run with a verdict: one of --same-as only compares."""
    from .commands import classify as classify_command
    rows = [row for row in _jsonl(_evaluations_file(root)) if _moment(row.get("at")) is not None
            and row.get("part") != classify_command.COMPARED]
    return rows[-1] if rows else None


def report(root, now, history, seen=None, out=print):
    """The targets and the classifier. seen: what GitHub said in
    this run, by (repo, pr); the rest comes from the cache."""
    start, middle = now - 2 * WINDOW * DAY, now - WINDOW * DAY
    known = remembered(root)
    for key, found in (seen or {}).items():
        if found is not None:
            known[key] = dict(found, looked=now)
    reverted, reverts = set(), set()
    for row in history:
        if row.get("kind") == "revert" and row.get("end") == finish.MERGED:
            reverted.add(_key(row.get("repo"), row.get("number")))
            if isinstance(row.get("pr"), int):
                reverts.add(_key(row.get("repo"), row["pr"]))
    log = {}
    for row in merges.rows(root):
        if row.get("repo") and isinstance(row.get("pr"), int) and merged_at(row) is not None:
            key = _key(row["repo"], row["pr"])
            if key not in reverts:
                log[key] = row  # the last row of a pull request
    rows = [Row(row, known.get(key), key in reverted) for key, row in log.items() if merged_at(row) >= start]
    if not rows:
        return
    rows.sort(key=lambda row: row.at)
    _ready(root, history, rows)
    sessions = stops.last_rows([row for row in history if _moment(row.get("at")) is not None
                                and row.get("end") != "resumed"])
    current = Window([row for row in rows if row.at >= middle], [s for s in sessions if s["at"] >= middle])
    previous = Window([row for row in rows if row.at < middle], [s for s in sessions if start <= s["at"] < middle])
    covered, until = caught_up(root)
    complete = covered is not None and covered <= start and until >= now - DAY
    out("Targets, the last %d days against the %d before (from %s):" % (WINDOW, WINDOW, _day(start)))
    if not complete:
        out("  The person's merges are caught up %s: the share without the person counts only what was caught "
            "up (itm autopilot summary --quality --days %d covers both windows)." % (
                "from %s to %s" % (_day(covered), _day(until)) if covered is not None else "in no run yet",
                2 * WINDOW))
    out("  Speed: merged without the person %s against %s; pull request to merge %s median against %s." % (
        _pct(len(current.alone), len(current.rows)), _pct(len(previous.alone), len(previous.rows)),
        _hours(current.median), _hours(previous.median)))
    for repo in sorted(set(row.repo.lower() for row in rows)):
        now_rows = [row for row in current.rows if row.repo.lower() == repo]
        before_rows = [row for row in previous.rows if row.repo.lower() == repo]
        out("    %s: %s against %s" % (
            now_rows[0].repo if now_rows else before_rows[0].repo,
            _pct(len([r for r in now_rows if r.by == merges.BY_ITM]), len(now_rows)),
            _pct(len([r for r in before_rows if r.by == merges.BY_ITM]), len(before_rows))))
    unjudged = len(current.rows) - len(current.judged) + len(previous.rows) - len(previous.judged)
    out("  Quality: reverted or with a bug after %s judged against %s%s." % (
        _pct(len(current.bad), len(current.judged)), _pct(len(previous.bad), len(previous.judged)),
        "; %d merged not judged: never looked at, or looked at less than %d days after the merge (itm autopilot "
        "summary --quality --days %d looks again)" % (unjudged, MATURE, 2 * WINDOW) if unjudged else ""))
    out("  Waiting for the person: ready to merge %s median (%d of %d with a hand-over) against %s (%d of %d)." % (
        _hours(current.ready), len(current.handed), len(current.person), _hours(previous.ready),
        len(previous.handed), len(previous.person)))
    if complete and current.enough() and previous.enough():
        name, suggestion = quadrant(current, previous)
        out("  Two by two: %s: %s" % (name, suggestion))
    elif not complete:
        out("  Two by two: too little data to compare: the person's merges are not caught up in both windows.")
    else:
        out("  Two by two: too little data to compare (at least %d merged and %d judged in each window; now %d "
            "merged, %d judged; before %d merged, %d judged)." % (
                MIN_DATA, MIN_DATA, len(current.rows), len(current.judged), len(previous.rows),
                len(previous.judged)))
    shadow(root, current.rows, out)


def _plural(count):
    return "%d merged pull request%s" % (count, "" if count == 1 else "s")


def _groups(rows, attr, out, indent):
    """Per decision and who merged: how many, and what happened after."""
    for decision in (classify.SESSION, classify.PERSON):
        for by, who in ((merges.BY_ITM, "itm merge"), (merges.BY_PERSON, "the person")):
            group = [row for row in rows if getattr(row, attr) == decision and row.by == by]
            if not group:
                continue
            counts = {}
            for row in group:
                counts[row.outcome()] = counts.get(row.outcome(), 0) + 1
            out("%s%s, merged by %s: %d (%s)" % (indent, decision, who, len(group), ", ".join(
                "%d %s" % (counts[name], name) for name in ("reverted", "with a bug after", "clean",
                                                            "not looked at") if counts.get(name))))


def shadow(root, rows, out=print):
    """The classifier section: titled by what is true now (deciding, with its
    approval, or in shadow), and its decisions of the window, split when the
    window holds both states."""
    _shadow(root, rows)
    state = approval(root)
    approved = state is not None and state[0] == "deciding"
    if approved:
        title = "Classifier deciding (%s approves the instructions %s with %s: %s)" % (
            (classify.APPROVALS,) + state[1:])
    elif state:
        title = ("Classifier approved, not asked yet (%s approves the instructions %s with %s: %s; it decides once "
                 "one of them answers)" % ((classify.APPROVALS,) + state[1:]))
    else:
        title = "Classifier in shadow"
    shadowed = [row for row in rows if row.shadow]
    deciding = [row for row in rows if row.decided]
    after = " (what it %s, who merged it, what happened after):"
    if shadowed and deciding:
        out("%s, the last %d days: %s: %s in shadow (merged %s to %s) and %s "
            "deciding (merged %s to %s)%s" % (
                title, WINDOW, "the window crosses the approval" if approved else "the window holds both states",
                _plural(len(shadowed)), _day(shadowed[0].at), _day(shadowed[-1].at),
                _plural(len(deciding)), _day(deciding[0].at), _day(deciding[-1].at),
                after % "decided or would decide"))
        out("  In shadow:")
        _groups(shadowed, "shadow", out, "    ")
        out("  Deciding:")
        _groups(deciding, "decided", out, "    ")
    elif shadowed:
        out("%s, the last %d days: %s with a decision%s%s" % (
            title, WINDOW, _plural(len(shadowed)), ", all in shadow, before the approval" if approved else "",
            after % "would decide"))
        _groups(shadowed, "shadow", out, "  ")
    elif deciding:
        out("%s, the last %d days: %s with a decision%s%s" % (
            title, WINDOW, _plural(len(deciding)),
            "" if approved else ", all deciding, under an approval it no longer has", after % "decided"))
        _groups(deciding, "decided", out, "  ")
    else:
        out("%s, the last %d days: no merged pull request carries a decision." % (title, WINDOW))
    last = last_evaluation(root)
    if last is None:
        out("  Last evaluation: none (itm classify evaluate).")
    else:
        out("  Last evaluation: %s, %s, it %s (instructions %s, model %s)." % (
            _day(last["at"]), last.get("part") or "held-out", "passed" if last.get("passed") else "did not pass",
            last.get("digest"), last.get("model")))
