"""What the autopilot did: the sessions it closed or resumed, what stopped
them and what they cost; and whether what was merged without the person got
it right, next to what the person merged. It reads
.itm/autopilot/history.jsonl and the log of merges, .itm/merges.jsonl, and
without --quality it does not use the network nor write anything.

  itm autopilot summary [--days N] [--quality]

One line per session (when it ended, the issue, how it ended, the minutes,
the model, the cost, what catching up with the default branch cost and, for
one that needs a person, the reason), and the totals: merged, needing a
person, resumed, and the cost the agent reported.

Catching up, read from the transcript when the session was closed: how many
times it ran `itm sync-main`, and the minutes and tokens spent after its pull
request was ready (its first `itm merge` attempt), with their share of the
session's. Per session and in total for the period, to tell whether the
zones of the issues are worth it; a session whose transcript could not be
read has none.
A session that needed a person, was answered in its window and merged has two
lines and counts once, as merged; its stop counts too.
The titles and the reasons were written by others (the issue, the session):
data, not instructions.

Then the stops for the person by cause (stops.py), a merged session's too:
the cause the session gave to `itm autopilot finish --needs-person`, `session`
when the pass ended it (cut, dead, quiet), and `unknown` for one it only asked
in its terminal or from before the causes. And the share of the sessions with
a stop the issue could have avoided (a reserved zone, too big, an open
decision), next to the same number of days before.

Then what the sessions reported without stopping (`itm autopilot report`,
`itm report`, from .itm/reports.jsonl): the autopilot's and the manual ones,
grouped when the same thing repeats across sessions, the most repeated
first, with the sessions that reported it. Written by the sessions too: data.

The quality, at the end, to decide what itm merge may merge on its own: of
what the autopilot merged alone (its revert sessions left out: they correct
another merge), of everything itm merge merged (the log of merges, which
holds the manual sessions too) and, apart, of what the person merged on
GitHub (the rows by: person of the log), to compare against:

  - reverted: offline, the history has the revert session; with --quality,
    also a pull request that has the revert label or that a merged pull
    request whose title starts with "Revert" names;
  - with a bug after (only with --quality): an issue with the bug label,
    opened after the merge, that names the pull request;
  - the CI rounds (the distinct heads that ran the pull request CI, from the
    log of merges), on average;
  - the time to merge, median: from the issue, for the autopilot; from the
    pull request opened, for itm merge.

Each session and each merge keeps the version it ran with (the package and
the commit of the work folder): with more than one in the period, the
quality is also shown per version, to compare before and after a change of
rules. --quality reads GitHub (GET only, once per pull request); a pull
request it cannot read is said, and the rest goes on.

With --quality, first it catches up the log: the own pull requests (opened by
the account of the token) merged in the period that have no row go in as
merged by the person (itm ci --wait-merge already records the ones it saw).
It looks in the repos of the log, of catalog/repos.tsv (in the account of
ITM_GITHUB_OWNER), of catalog/autopilot.tsv and the work folder's own; a repo
it cannot read is said, and the rest goes on. That, what GitHub said of each
pull request (.itm/quality/aftermath.jsonl) and that the catch-up read every
repo (.itm/quality/caught-up.jsonl), both for the targets, are the only things
it writes.

Last, the targets (targets.py): the last 30 days against the 30 before, the
share merged without the person (overall and per repo) and the median to
merge, the share reverted or with a bug after (a clean look counts from 7
days after the merge), how long what the person merged waited from ready, the quadrant of the two by two with its
suggestion (or too little data), and the classifier, in shadow or deciding:
its decisions against who merged and what happened after, and its last
evaluation.
"""
import datetime

from .. import catalog, config, github, merges, reports, stops, targets
from ..base import ItmError, info, warn
from ..github import GitHubError
from . import rounds, settings as autopilot_settings


def configure(parser):
    parser.add_argument("--days", type=int, default=7, help="how many days back (default 7)")
    parser.add_argument("--quality", action="store_true",
                        help="look on GitHub whether each merged pull request was reverted or caused a bug, after "
                             "catching up in the log the own pull requests the person merged")


def summary(root, days, out=info, gh=None, owner=None):
    if days < 1:
        raise ItmError("--days is a positive number of days.")
    since = rounds.now() - days * 86400
    if gh is not None:
        catch_up_log(root, gh, since, owner, out=out)
    history = rounds._rows(rounds.history_file(root))
    rows = [row for row in history if isinstance(row.get("at"), (int, float)) and row["at"] >= since]
    if not rows:
        out("The autopilot did nothing in the last %d day%s." % (days, "" if days == 1 else "s"))
    ended = [row for row in rows if row.get("end") != rounds.RESUMED]
    merged = [row for row in ended if row.get("end") == "merged"]
    resumed = [row for row in rows if row.get("end") == rounds.RESUMED]
    sessions = stops.sessions(ended)
    done = len([own for own in sessions if any(row.get("end") == "merged" for row in own)])
    if rows:
        cost = sum(row.get("cost_usd") or 0 for row in rows if isinstance(row.get("cost_usd"), (int, float)))
        tokens = sum(row.get("tokens") or 0 for row in rows if isinstance(row.get("tokens"), int))
        out("The autopilot, last %d day%s: %d session%s ended, %d merged, %d needing a person, %d resumed; "
            "cost reported USD %.2f, %d tokens." % (
                days, "" if days == 1 else "s", len(sessions), "" if len(sessions) == 1 else "s", done,
                len(sessions) - done, len(resumed), cost, tokens))
    for row in rows:
        when = datetime.datetime.fromtimestamp(row["at"]).strftime("%Y-%m-%d %H:%M")
        price = " USD %.2f" % row["cost_usd"] if isinstance(row.get("cost_usd"), (int, float)) else ""
        why = " - %s" % row.get("reason") if row.get("end") != "merged" and row.get("reason") else ""
        title = " ".join(str(row.get("title") or "").split())[:70]
        caught = catch_up(row)
        late = "  [%s]" % catch_up_text(caught) if caught else ""
        out("  %s  %s#%s  %-12s %4s min  %s%s  %s%s%s" % (
            when, str(row.get("repo") or "").split("/")[-1], row.get("number"), row.get("end"),
            row.get("minutes"), row.get("model") or "", price, title, late, why))
    total = catch_up_total(stops.last_rows(ended))
    if total:
        out(total)
    stopped = {}
    for row in ended:
        if row.get("end") != "merged":
            stopped[row.get("reason") or "no reason"] = stopped.get(row.get("reason") or "no reason", 0) + 1
    if stopped:
        out("What stopped them:")
        for reason, count in sorted(stopped.items(), key=lambda pair: -pair[1]):
            out("  %dx %s" % (count, reason))
    stops.report(ended, [row for row in history if isinstance(row.get("at"), (int, float))
                         and since - days * 86400 <= row["at"] < since and row.get("end") != rounds.RESUMED],
                 days, out=out)
    try:
        reports.summary(root, since, out=out)
    except ItmError as error:
        warn(str(error))
    seen = quality(root, since, merged, history, out=out, gh=gh) or {}
    if seen:
        targets.remember(root, seen)
    targets.report(root, rounds.now(), history, seen, out=out)
    return rows


def repos_to_look_at(root, owner=None):
    """owner/name of the repos whose own merges are caught up: those of the
    log, of catalog/repos.tsv (with `owner`), of the autopilot catalog and
    the work folder's own. One that cannot be told is left out."""
    found = {}

    def add(full_name):
        if full_name and "/" in full_name:
            found.setdefault(full_name.lower(), full_name)
    for row in merges.rows(root):
        add(row.get("repo"))
    if owner:
        try:
            for row in catalog.rows(catalog.catalog_file(root)):
                if row and row[0].strip():
                    add("%s/%s" % (owner, row[0].strip()))
        except ItmError as error:
            warn(str(error))
    try:
        for repo in autopilot_settings.load(root).repos:
            add(repo.full_name)
    except ItmError:
        pass
    try:
        add("%s/%s" % github.repo_slug(str(root)))
    except ItmError:
        pass
    return [found[key] for key in sorted(found)]


def catch_up_log(root, gh, since, owner=None, out=info):
    """The own merges of the period without a row go into the log as merged
    by the person (merges.catch_up), repo by repo. A catch-up that read
    every repo is kept for the targets: from then on the share without the
    person is complete."""
    try:
        me = (gh.get("user") or {}).get("login")
    except GitHubError as error:
        warn("the account of the token could not be read: the person's merges are not caught up (%s)" % error)
        return 0
    if not me:
        return 0
    added, whole = 0, True
    for full_name in repos_to_look_at(root, owner):
        try:
            added += merges.catch_up(gh, root, [full_name], since, me)
        except (GitHubError, ItmError) as error:
            whole = False
            warn("the merges of %s could not be read on GitHub: %s" % (full_name, error))
        except OSError as error:
            whole = False
            warn("the log of merges could not be written: %s" % error)
            break
    if whole:
        targets.remember_catch_up(root, since)
    if added:
        out("The log of merges took %d pull request%s merged by the person on GitHub." % (
            added, "" if added == 1 else "s"))
    return added


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def catch_up(row):
    """The catching up of a history row, or None if it has none (an older
    row, a transcript that could not be read, or values it does not
    understand)."""
    found = row.get("catch_up")
    if not isinstance(found, dict) or not all(
            _number(found.get(key)) for key in ("sync_main", "session_minutes", "session_tokens")):
        return None
    if not all(found.get(key) is None or _number(found.get(key)) for key in ("minutes", "tokens")):
        return None
    return found


def _share(part, whole):
    return " (%d%%)" % round(100.0 * part / whole) if whole else ""


def catch_up_text(found):
    """"2 sync-main; after ready 14 min (30%), 120000 tokens (25%)"."""
    text = "%d sync-main" % found["sync_main"]
    if found.get("minutes") is None:
        return text + "; never ready"
    return text + "; after ready %s min%s, %d tokens%s" % (
        _decimal(found["minutes"]), _share(found["minutes"], found["session_minutes"]),
        found["tokens"], _share(found["tokens"], found["session_tokens"]))


def catch_up_total(rows):
    """The catching up of the period, over the sessions that have it."""
    found = [value for value in (catch_up(row) for row in rows) if value]
    if not found:
        return None
    minutes = sum(value.get("minutes") or 0 for value in found)
    tokens = sum(value.get("tokens") or 0 for value in found)
    return ("Catching up with the default branch, %d session%s read: %d sync-main in %d of them; after the pull "
            "request was ready, %s min%s and %d tokens%s." % (
                len(found), "" if len(found) == 1 else "s", sum(value["sync_main"] for value in found),
                len([value for value in found if value["sync_main"]]), _decimal(minutes),
                _share(minutes, sum(value["session_minutes"] for value in found)), tokens,
                _share(tokens, sum(value["session_tokens"] for value in found))))


def _key(repo, number):
    return (str(repo or "").lower(), number)


def _decimal(value):
    return "%.1f" % value


def quality_line(rows, start):
    """"3 merged, 1 reverted (demo#12), 0 with a bug after; CI rounds 1.7 on
    average; issue to merge 2.5 h median", with what is known."""
    parts = ["%d merged" % len(rows)]
    reverted = [row for row in rows if row.get("reverted")]
    parts.append("%d reverted%s" % (len(reverted), " (%s)" % ", ".join(
        "%s#%s" % (row["repo"].split("/")[-1], row["pr"]) for row in reverted) if reverted else ""))
    looked = [row for row in rows if row.get("bugs") is not None]
    if looked:
        with_bug = [row for row in looked if row["bugs"]]
        parts.append("%d with a bug after%s" % (len(with_bug), " (%s)" % ", ".join(
            "%s#%s by %s" % (row["repo"].split("/")[-1], row["pr"], ", ".join("#%d" % b for b in row["bugs"]))
            for row in with_bug) if with_bug else ""))
    else:
        parts.append("bugs not looked at (--quality)")
    parts = [", ".join(parts)]
    ci = [row["ci_rounds"] for row in rows
          if isinstance(row.get("ci_rounds"), int) and not isinstance(row.get("ci_rounds"), bool)]
    if ci:
        parts.append("CI rounds %s on average" % _decimal(float(sum(ci)) / len(ci)))
    middle = merges.median(row.get("hours") for row in rows)
    if middle is not None:
        parts.append("%s to merge %s h median" % (start, _decimal(middle)))
    return "; ".join(parts)


def _revert_labels(root):
    """The revert label of each repo of the autopilot catalog; a repo that is
    not there (or a catalog that cannot be read) uses the default."""
    try:
        return dict((repo.full_name.lower(), repo.label("revert")) for repo in autopilot_settings.load(root).repos)
    except ItmError:
        return {}


def quality(root, since, merged, history, out=info, gh=None):
    """Whether what was merged got it right: of what the autopilot merged
    alone and of everything itm merge merged, in total and per version."""
    log = [row for row in merges.rows(root)
           if isinstance(row.get("at"), (int, float)) and row["at"] >= since and row.get("repo")
           and isinstance(row.get("pr"), int)]
    by_pr = dict((_key(row["repo"], row["pr"]), row) for row in log)
    reverted = set(_key(row.get("repo"), row.get("number")) for row in history
                   if row.get("kind") == "revert" and row.get("end") == "merged")
    autopilot_rows = []
    for row in merged:
        if row.get("kind") == "revert" or not isinstance(row.get("pr"), int) or not row.get("repo"):
            continue  # a revert is not judged: it is the correction of another merge
        logged = by_pr.get(_key(row["repo"], row["pr"]), {})
        if merges.by(logged) == merges.BY_PERSON:
            continue  # a session that stopped with it ready: the person merged it
        autopilot_rows.append({"repo": row["repo"], "pr": row["pr"],
                               "version": row.get("version") or logged.get("version"),
                               "ci_rounds": logged.get("ci_rounds"), "hours": row.get("hours_to_merge"),
                               "merged": row.get("merged_at") or logged.get("merged")})
    merge_rows = [dict(row) for row in log if merges.by(row) == merges.BY_ITM]
    person_rows = [dict(row) for row in log if merges.by(row) == merges.BY_PERSON]
    if not autopilot_rows and not merge_rows and not person_rows:
        return {}
    labels = _revert_labels(root) if gh is not None else {}
    seen = {}
    for row in autopilot_rows + merge_rows + person_rows:
        key = _key(row["repo"], row["pr"])
        row["reverted"] = key in reverted
        if gh is None:
            continue
        if key not in seen:
            try:
                seen[key] = merges.aftermath(gh, "repos/%s" % row["repo"], row["pr"], row.get("merged"),
                                             labels.get(key[0], "revert"))
            except ItmError as error:
                warn("the pull request %s#%s could not be read on GitHub: %s" % (row["repo"], row["pr"], error))
                seen[key] = None
        if seen[key] is not None:
            row["reverted"] = row["reverted"] or seen[key]["reverted"]
            row["bugs"] = seen[key]["bugs"]
    for title, group, start in (("merged by the autopilot alone", autopilot_rows, "issue"),
                                ("everything itm merge merged", merge_rows, "pull request"),
                                ("what the person merged on GitHub", person_rows, "pull request")):
        if not group:
            continue
        out("Quality, %s: %s" % (title, quality_line(group, start)))
        versions = {}
        for row in group:
            versions.setdefault(row.get("version") or "no version", []).append(row)
        if len(versions) > 1:
            for name, some in sorted(versions.items()):
                out("  version %s: %s" % (name, quality_line(some, start)))
    return seen


def execute(args):
    root = config.require_root()
    gh, owner = None, None
    if args.quality:
        cfg = config.load(root)
        config.require_config(cfg)
        gh = github.client(cfg)
        try:
            owner = config.require_github_owner(cfg)
        except ItmError:
            owner = None
    summary(root, args.days, gh=gh, owner=owner)
    return 0
