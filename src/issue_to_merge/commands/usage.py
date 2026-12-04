"""Tokens consumed per model, read from the local transcripts of Claude Code
(the desktop app, the CLI and the IDE extensions).

  itm usage                          last 7 days, per model, every project
  itm usage --project demo           only the sessions opened in a folder named like that
  itm usage --days 30 --by day       the last month, day by day
  itm usage --since 2026-10-01       from a date (--until, optional)
  itm usage --all --by project       everything recorded, per project
  itm usage --days 1 --by session    today, per conversation
  itm usage --json                   the exact numbers, for another program

Claude Code keeps each conversation in ~/.claude/projects (or in
CLAUDE_CONFIG_DIR), with the model and the tokens of every response: input,
cache write and cache read, and output. Each session belongs to the project
(the folder) where it was opened; without --project every project is added
up and the share of each one is shown below. Of the conversations only those
numbers and the title of each session are taken; it does not reach the
network nor use credentials. Dates are in local time.

It does not count the internal calls of the app (titles, page summaries),
which are not in the transcripts, nor the percentage of the plan: the account
reports that one.

"Avg ctx" is the cache read divided by the calls: how much each response
rereads, on average. It grows with the length of the conversation; it is the
number that says whether a session got too long. What subagents did (the
transcripts in <session>/subagents/) counts in their session, and is also
shown apart: a row "in subagents" under each model that used them and a line
at the bottom with their share of the total.
"""
import argparse
import datetime
import json
import os
import re
import time

from ..base import ItmError, info, warn

DEFAULT_DAYS = 7
SYNTHETIC = "<synthetic>"
# usage counters, in the order of the columns.
FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
HEADERS = ("Calls", "Input", "Cache write", "Cache read", "Output", "Total", "Avg ctx")
JSON_KEYS = ("calls", "input", "cache_write", "cache_read", "output", "total")
CACHE_READ = 1 + FIELDS.index("cache_read_input_tokens")  # its position in [calls, counters...]
AGENT_LABEL = "in subagents"
GROUPINGS = ("model", "day", "project", "session")
TITLE_KEYS = {"custom-title": "customTitle", "ai-title": "aiTitle"}
TITLE_WIDTH = 70


def _date(text):
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise argparse.ArgumentTypeError("invalid date: %s (format YYYY-MM-DD)" % text)


def _days(text):
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError("it has to be a number of days greater than zero: %s" % text)
    return int(text)


def configure(parser):
    period_group = parser.add_mutually_exclusive_group()
    period_group.add_argument("--days", type=_days, metavar="N",
                              help="last N days, today included (default %d)" % DEFAULT_DAYS)
    period_group.add_argument("--since", type=_date, metavar="YYYY-MM-DD", help="from that date")
    period_group.add_argument("--all", action="store_true", help="everything recorded")
    parser.add_argument("--until", type=_date, metavar="YYYY-MM-DD", help="up to that date, included (default today)")
    parser.add_argument("--by", choices=GROUPINGS, default="model",
                        help="breakdown; inside each group, per model (default: per model only)")
    parser.add_argument("--project", metavar="TEXT", help="only the projects whose folder contains the text")
    parser.add_argument("--json", action="store_true", help="JSON output, with the exact numbers")


def project_dirs():
    """The transcript folders: the one of CLAUDE_CONFIG_DIR, if it is set;
    otherwise ~/.claude/projects and ~/.config/claude/projects, those that
    exist."""
    own = os.environ.get("CLAUDE_CONFIG_DIR")
    home = os.path.expanduser("~")
    bases = [os.path.expanduser(own)] if own else [os.path.join(home, ".claude"), os.path.join(home, ".config", "claude")]
    return [os.path.join(base, "projects") for base in bases if os.path.isdir(os.path.join(base, "projects"))]


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _tokens(usage):
    """The counters of a line. Some come with usage at zero and the real data
    in usage.iterations: of the two, the larger."""
    own = [_count(usage.get(field)) for field in FIELDS]
    steps = usage.get("iterations")
    steps = [step for step in steps if isinstance(step, dict)] if isinstance(steps, list) else []
    if steps:
        summed = [sum(_count(step.get(field)) for step in steps) for field in FIELDS]
        own = [max(a, b) for a, b in zip(own, summed)]
    return own


def _local(stamp):
    """Local time of a Claude Code timestamp (ISO in UTC: 2026-10-05T12:34:56.789Z)."""
    try:
        utc = datetime.datetime.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S")
        return utc.replace(tzinfo=datetime.timezone.utc).astimezone()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _jsonl_files(folder):
    found = []
    for current, dirs, files in os.walk(folder):
        dirs.sort()
        found.extend(os.path.join(current, name) for name in files if name.endswith(".jsonl"))
    return sorted(found)


class Response:
    __slots__ = ("model", "stamp", "session", "project", "tokens", "subagent")

    def __init__(self, model, stamp, session, project, tokens, subagent=False):
        self.model = model
        self.stamp = stamp
        self.session = session
        self.project = project
        self.tokens = tokens
        self.subagent = subagent

    def merge(self, stamp, tokens):
        self.tokens = [max(a, b) for a, b in zip(self.tokens, tokens)]
        if stamp and (not self.stamp or stamp < self.stamp):
            self.stamp = stamp


class Transcripts:
    """The model responses of every transcript, once each.

    Claude Code writes one line per block of each response (text, a tool
    call), all with the same message.id, and when a session is resumed it
    copies the history into a new file. So responses are counted by
    message.id, with the largest value of each counter: the output grows from
    one line to the next.
    """

    def __init__(self):
        self.files = 0
        self.responses = {}  # message.id -> Response
        self.titles = {}     # session -> {"customTitle": ..., "aiTitle": ...}
        self.folders = {}    # project folder -> cwd of its sessions

    def read(self, projects_dir, newer_than=None):
        """newer_than: a file that did not change since that moment (epoch)
        cannot have later responses, and it is not read."""
        for path in _jsonl_files(projects_dir):
            # <project>/<session>.jsonl, or <project>/<session>/subagents/agent-<id>.jsonl
            parts = os.path.relpath(path, projects_dir).replace("\\", "/").split("/")
            project = parts[0] if len(parts) > 1 else ""
            session = parts[min(1, len(parts) - 1)].split(".")[0]
            subagent = len(parts) > 3 and parts[-2] == "subagents"
            self.files += 1
            try:
                if newer_than and os.path.getmtime(path) < newer_than:
                    continue
                with open(path, "rb") as handle:
                    for raw in handle:
                        if b'"usage"' in raw or b'Title"' in raw:
                            self._line(raw, project, session, subagent)
            except OSError as error:
                warn("%s could not be read: %s" % (path, error.strerror or error))

    def _line(self, raw, project, session, subagent=False):
        try:
            entry = json.loads(raw)
        except ValueError:
            return  # a line half written
        if not isinstance(entry, dict):
            return
        kind = entry.get("type")
        if kind in TITLE_KEYS:
            title = entry.get(TITLE_KEYS[kind])
            if isinstance(title, str) and title.strip():
                self.titles.setdefault(entry.get("sessionId") or session, {})[TITLE_KEYS[kind]] = title
            return
        message = entry.get("message")
        if kind != "assistant" or not isinstance(message, dict):
            return
        usage = message.get("usage")
        model = message.get("model")
        key = message.get("id") or entry.get("requestId") or entry.get("uuid")
        if not isinstance(usage, dict) or not isinstance(model, str) or model == SYNTHETIC or not key:
            return
        if project not in self.folders and isinstance(entry.get("cwd"), str):
            self.folders[project] = entry["cwd"]
        stamp = entry.get("timestamp") if isinstance(entry.get("timestamp"), str) else ""
        known = self.responses.get(key)
        if known is None:
            self.responses[key] = Response(model, stamp, entry.get("sessionId") or session, project, _tokens(usage),
                                           subagent)
        else:
            known.merge(stamp, _tokens(usage))

    def title(self, session):
        titles = self.titles.get(session) or {}
        text = " ".join((titles.get("customTitle") or titles.get("aiTitle") or "").split())
        return text if len(text) <= TITLE_WIDTH else text[:TITLE_WIDTH - 3] + "..."

    def project_labels(self, keys):
        """The folder name of each project; if two have the same name, the whole path."""
        paths = {key: self.folders.get(key) or key for key in keys}
        names = {key: re.split(r"[\\/]", path.rstrip("\\/"))[-1] or path for key, path in paths.items()}
        repeated = {name for name in names.values() if list(names.values()).count(name) > 1}
        return {key: paths[key] if name in repeated else name for key, name in names.items()}


class Group:
    def __init__(self, key):
        self.key = key
        self.start = None
        self.project = None
        self.models = {}  # model -> [calls, input, cache write, cache read, output]
        self.agents = {}  # the same, only what subagents did (already included in models)

    def add(self, response, when):
        targets = [self.models] + ([self.agents] if response.subagent else [])
        for target in targets:
            counts = target.setdefault(response.model, [0] * (1 + len(FIELDS)))
            counts[0] += 1
            for index, value in enumerate(response.tokens, 1):
                counts[index] += value
        if self.start is None or when < self.start:
            self.start = when
        if self.project is None:
            self.project = response.project

    def counts(self, models=None):
        """Calls and counters added up across the models."""
        total = [0] * (1 + len(FIELDS))
        for counts in (self.models if models is None else models).values():
            total = [a + b for a, b in zip(total, counts)]
        return total

    def agent_counts(self):
        return self.counts(self.agents)

    def agent_model(self, model):
        return self.agents.get(model) or [0] * (1 + len(FIELDS))

    def total(self):
        return sum(self.counts()[1:])

    def sorted_models(self, models=None):
        models = self.models if models is None else models
        return sorted(models.items(), key=lambda item: (-sum(item[1][1:]), item[0]))


def period(args, today):
    """(since, until) as local dates; None is no limit."""
    until = args.until or (None if args.all else today)
    if args.all:
        since = None
    elif args.since:
        since = args.since
    else:
        since = until - datetime.timedelta(days=(args.days or DEFAULT_DAYS) - 1)
    if since and until and since > until:
        raise ItmError("--since (%s) is after --until (%s)." % (since, until))
    return since, until


def aggregate(transcripts, since, until, grouping, project_text):
    """The groups of the breakdown, the total per model, the total per
    project, the dates with data and the responses without a readable date
    (left out)."""
    groups = {}
    totals = Group("")
    projects = {}
    days = set()
    undated = 0
    wanted = (project_text or "").casefold()
    for response in transcripts.responses.values():
        if wanted and wanted not in ("%s %s" % (transcripts.folders.get(response.project, ""), response.project)).casefold():
            continue
        when = _local(response.stamp)
        if when is None:
            undated += 1
            continue
        day = when.date()
        if (since and day < since) or (until and day > until):
            continue
        days.add(day)
        totals.add(response, when)
        projects.setdefault(response.project, Group(response.project)).add(response, when)
        if grouping != "model":
            key = {"day": day.isoformat(), "project": response.project, "session": response.session}[grouping]
            groups.setdefault(key, Group(key)).add(response, when)
    by_total = lambda group: (-group.total(), group.key)
    if grouping == "day":
        ordered = sorted(groups.values(), key=lambda group: group.key)
    elif grouping == "project":
        ordered = sorted(groups.values(), key=by_total)
    else:
        ordered = sorted(groups.values(), key=lambda group: (group.start, group.key))
    return ordered, totals, sorted(projects.values(), key=by_total), days, undated


def compact(value):
    """1.5 K, 2,846.7 M."""
    if value >= 999950:
        return "{:,.1f} M".format(value / 1e6)
    if value >= 1000:
        return "{:,.1f} K".format(value / 1e3)
    return str(value)


def _integer(value):
    return "{:,}".format(value)


def percent(part, whole):
    if not whole:
        return ""
    value = 100.0 * part / whole
    return "<1%" if 0 < value < 0.5 else "%d%%" % round(value)


def context(counts):
    """Average context per call: the cache read divided by the calls."""
    return int(round(counts[CACHE_READ] / counts[0])) if counts[0] else 0


def _row(label, counts, grand_total=None):
    total = sum(counts[1:])
    cells = [label, _integer(counts[0])] + [compact(value) for value in counts[1:]] + [compact(total)]
    cells.append(compact(context(counts)))
    if grand_total is not None:
        cells.append(percent(total, grand_total))
    return cells


def _model_rows(group, indent, grand_total=None):
    """One row per model and, under a model that used subagents, their share."""
    rows = []
    for model, counts in group.sorted_models():
        rows.append(_row(indent + model, counts, grand_total))
        if model in group.agents:
            rows.append(_row(indent + "  " + AGENT_LABEL, group.agents[model], grand_total))
    return rows


def _agents_line(totals, grand_counts):
    """Subagents: 17 of 446 calls and 890.6 K tokens (<1% of the total), in <model>."""
    agents = totals.agent_counts()
    if not agents[0]:
        return "Subagents: none in the period."
    tokens = sum(agents[1:])
    models = totals.sorted_models(totals.agents)
    if len(models) == 1:
        where = models[0][0]
    else:
        where = ", ".join("%s %s" % (model, percent(sum(counts[1:]), tokens)) for model, counts in models)
    return "Subagents: %s of %s calls and %s tokens (%s of the total), in %s." % (
        _integer(agents[0]), _integer(grand_counts[0]), compact(tokens), percent(tokens, sum(grand_counts[1:])), where)


def shares_line(projects, labels, grand_total, shown=5):
    """Per project: alpha 74%, beta 26%. The ones that do not fit are added up at the end."""
    if len(projects) <= shown + 1:
        shown = len(projects)
    parts = ["%s %s" % (labels[group.key], percent(group.total(), grand_total)) for group in projects[:shown]]
    if len(projects) > shown:
        rest = sum(group.total() for group in projects[shown:])
        parts.append("and %d more with %s" % (len(projects) - shown, percent(rest, grand_total)))
    return "Per project: %s (for one only, --project <name>)." % ", ".join(parts)


def _render(header, rows):
    """An aligned table. A row that is a text (the title of a group) goes alone on its line."""
    widths = [0] * len(header)
    for row in [header] + [row for row in rows if isinstance(row, list)]:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = []
    for row in [header] + rows:
        if isinstance(row, str):
            lines.append(row)
            continue
        row = row + [""] * (len(header) - len(row))
        cells = [row[0].ljust(widths[0])] + [cell.rjust(width) for cell, width in zip(row[1:], widths[1:])]
        lines.append("  ".join(cells).rstrip())
    return lines


def _group_info(grouping, group, transcripts, labels):
    if grouping == "day":
        return {"day": group.key}
    if grouping == "project":
        return {"project": labels[group.key], "folder": transcripts.folders.get(group.key) or group.key}
    return {"session": group.key, "start": group.start.strftime("%Y-%m-%d %H:%M"),
            "title": transcripts.title(group.key), "project": labels[group.project]}


def _group_title(grouping, data):
    if grouping == "day":
        return data["day"]
    if grouping == "project":
        return data["project"]
    parts = [data["start"], data["session"][:8], data["title"], "(%s)" % data["project"]]
    return "  ".join(part for part in parts if part)


def _period_text(since, until):
    if since == until:
        return "on %s" % since
    return "from %s to %s" % (since, until)


def _json_counts(counts, model=None, agents=None):
    """The counters with their total and their average context; with agents,
    also the share of the subagents, in "subagents"."""
    data = {"model": model} if model is not None else {}
    data.update(zip(JSON_KEYS, list(counts) + [sum(counts[1:])]))
    data["average_context"] = context(counts)
    if agents is not None:
        data["subagents"] = _json_counts(agents)
    return data


def _json_models(group):
    return [_json_counts(counts, model, group.agent_model(model)) for model, counts in group.sorted_models()]


def execute(args):
    dirs = project_dirs()
    if not dirs:
        raise ItmError("There are no Claude Code transcripts in ~/.claude/projects. If they are kept in another "
                       "folder, set CLAUDE_CONFIG_DIR.")
    since, until = period(args, datetime.date.today())
    # One day of margin over the local midnight of --since. A date the system
    # cannot convert (before 1970) skips no file.
    try:
        newer_than = time.mktime(since.timetuple()) - 86400 if since else None
    except (OverflowError, ValueError):
        newer_than = None
    transcripts = Transcripts()
    for directory in dirs:
        transcripts.read(directory, newer_than)
    groups, totals, projects, days, undated = aggregate(transcripts, since, until, args.by, args.project)
    # With --all, the period is the one of the data.
    since = since or (min(days) if days else None)
    until = until or (max(days) if days else None)
    labels = transcripts.project_labels({group.key for group in projects})
    infos = [_group_info(args.by, group, transcripts, labels) for group in groups]
    grand_counts = totals.counts()
    source = "%d transcripts in %s" % (transcripts.files, ", ".join(dirs))

    if args.json:
        result = {
            "since": since.isoformat() if since else None,
            "until": until.isoformat() if until else None,
            "by": args.by,
            "project": args.project,
            "sources": dirs,
            "files": transcripts.files,
            "models": _json_models(totals),
            "projects": [dict({"project": labels[group.key], "folder": transcripts.folders.get(group.key) or group.key},
                              **_json_counts(group.counts(), agents=group.agent_counts())) for group in projects],
            "total": _json_counts(grand_counts, agents=totals.agent_counts()),
        }
        if args.by != "model":
            result["groups"] = [dict(data, models=_json_models(group), average_context=context(group.counts()),
                                     subagents=_json_counts(group.agent_counts()))
                                for data, group in zip(infos, groups)]
        if undated:
            result["undated"] = undated
        info(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if not totals.models:
        scope = " of the project %s" % args.project if args.project else ""
        when = _period_text(since, until) if since else "recorded"
        info("No usage%s %s.\nSource: %s." % (scope, when, source))
        return 0
    scope = " of the project %s" % args.project if args.project else " in every project"
    title = "Claude Code token usage%s, %s (local time)" % (scope, _period_text(since, until))
    if args.by != "model":
        title += ", by " + args.by
    grand_total = totals.total()
    rows = []
    if args.by == "model":
        rows = _model_rows(totals, "", grand_total)
        header = ["Model"] + list(HEADERS) + ["%"]
    else:
        header = [""] + list(HEADERS) + ["%"]
        for data, group in zip(infos, groups):
            rows.append(_group_title(args.by, data))
            rows.extend(_model_rows(group, "  "))
        rows.append("Total")
        rows.extend(_model_rows(totals, "  ", grand_total))
    if args.by == "model" or len(totals.models) > 1:
        rows.append(_row("Total" if args.by == "model" else "  all", grand_counts))
    info(title + "\n")
    for line in _render(header, rows):
        info(line)
    info("")
    info(_agents_line(totals, grand_counts))
    if len(projects) > 1 and args.by != "project":
        info(shares_line(projects, labels, grand_total))
    info("Source: %s." % source)
    if undated:
        info("%d responses without a readable date were left out." % undated)
    return 0
