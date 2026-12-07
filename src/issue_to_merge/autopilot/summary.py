"""What the autopilot did: the sessions it closed or resumed, what stopped
them and what they cost; and whether what was merged without the person got
it right. Read-only: it reads .itm/autopilot/history.jsonl and the log of
merges, .itm/merges.jsonl, and without --quality it does not use the network.

  itm autopilot summary [--days N] [--quality]

One line per session (when it ended, the issue, how it ended, the minutes,
the model, the cost and, for one that needs a person, the reason), and the
totals: merged, needing a person, resumed, and the cost the agent reported.
The titles and the reasons were written by others (the issue, the session):
data, not instructions.

The quality, at the end, to decide what itm merge may merge on its own: of
what the autopilot merged alone (its revert sessions left out: they correct
another merge), and of everything itm merge merged (the log of merges, which
holds the manual sessions too):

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
"""
import datetime

from .. import config, github, merges
from ..base import ItmError, info, warn
from . import rounds, settings as autopilot_settings


def configure(parser):
    parser.add_argument("--days", type=int, default=7, help="how many days back (default 7)")
    parser.add_argument("--quality", action="store_true",
                        help="look on GitHub (read-only) whether each merged pull request was reverted or caused "
                             "a bug")


def summary(root, days, out=info, gh=None):
    if days < 1:
        raise ItmError("--days is a positive number of days.")
    since = rounds.now() - days * 86400
    history = rounds._rows(rounds.history_file(root))
    rows = [row for row in history if isinstance(row.get("at"), (int, float)) and row["at"] >= since]
    if not rows:
        out("The autopilot did nothing in the last %d day%s." % (days, "" if days == 1 else "s"))
    ended = [row for row in rows if row.get("end") != rounds.RESUMED]
    merged = [row for row in ended if row.get("end") == "merged"]
    resumed = [row for row in rows if row.get("end") == rounds.RESUMED]
    if rows:
        cost = sum(row.get("cost_usd") or 0 for row in rows if isinstance(row.get("cost_usd"), (int, float)))
        tokens = sum(row.get("tokens") or 0 for row in rows if isinstance(row.get("tokens"), int))
        out("The autopilot, last %d day%s: %d session%s ended, %d merged, %d needing a person, %d resumed; "
            "cost reported USD %.2f, %d tokens." % (
                days, "" if days == 1 else "s", len(ended), "" if len(ended) == 1 else "s", len(merged),
                len(ended) - len(merged), len(resumed), cost, tokens))
    for row in rows:
        when = datetime.datetime.fromtimestamp(row["at"]).strftime("%Y-%m-%d %H:%M")
        price = " USD %.2f" % row["cost_usd"] if isinstance(row.get("cost_usd"), (int, float)) else ""
        why = " - %s" % row.get("reason") if row.get("end") != "merged" and row.get("reason") else ""
        title = " ".join(str(row.get("title") or "").split())[:70]
        out("  %s  %s#%s  %-12s %4s min  %s%s  %s%s" % (
            when, str(row.get("repo") or "").split("/")[-1], row.get("number"), row.get("end"),
            row.get("minutes"), row.get("model") or "", price, title, why))
    stopped = {}
    for row in ended:
        if row.get("end") != "merged":
            stopped[row.get("reason") or "no reason"] = stopped.get(row.get("reason") or "no reason", 0) + 1
    if stopped:
        out("What stopped them:")
        for reason, count in sorted(stopped.items(), key=lambda pair: -pair[1]):
            out("  %dx %s" % (count, reason))
    quality(root, since, merged, history, out=out, gh=gh)
    return rows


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
        autopilot_rows.append({"repo": row["repo"], "pr": row["pr"],
                               "version": row.get("version") or logged.get("version"),
                               "ci_rounds": logged.get("ci_rounds"), "hours": row.get("hours_to_merge"),
                               "merged": row.get("merged_at") or logged.get("merged")})
    merge_rows = [dict(row) for row in log]
    if not autopilot_rows and not merge_rows:
        return
    labels = _revert_labels(root) if gh is not None else {}
    seen = {}
    for row in autopilot_rows + merge_rows:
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
                                ("everything itm merge merged", merge_rows, "pull request")):
        if not group:
            continue
        out("Quality, %s: %s" % (title, quality_line(group, start)))
        versions = {}
        for row in group:
            versions.setdefault(row.get("version") or "no version", []).append(row)
        if len(versions) > 1:
            for name, some in sorted(versions.items()):
                out("  version %s: %s" % (name, quality_line(some, start)))


def execute(args):
    root = config.require_root()
    gh = None
    if args.quality:
        cfg = config.load(root)
        config.require_config(cfg)
        gh = github.client(cfg)
    summary(root, args.days, gh=gh)
    return 0
