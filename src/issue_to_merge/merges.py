"""The log of the merges itm merge made, to measure whether merging without
the person gets it right: one row per merged pull request, with the CI
rounds it needed, how long it took and the version it ran with. itm
autopilot summary reads it and, with --quality, looks on GitHub whether each
pull request was reverted or caused a bug.

It lives in .itm/merges.jsonl of the work folder: every session of the
machine (and every worktree, which is inside the work folder) writes to the
same one.
"""
import datetime
import json
from pathlib import Path

from . import __version__, config
from . import gitutil as git

FILE = "merges.jsonl"
BUG = "bug"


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
