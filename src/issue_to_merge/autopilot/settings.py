"""The configuration of the autopilot.

catalog/autopilot.tsv (versioned with the work folder), one row per repo,
fields separated by TAB:

  repo  approvers  mode  sessions  [option=value ...]

  repo        the repo name (of ITM_GITHUB_OWNER) or account/repo
  approvers   GitHub logins, separated by commas: the autopilot takes only
              the issues they open. There is no wildcard for anybody.
  mode        pr (up to a green pull request, then it stops; the default when
              empty) or merge (up to the merge, with itm merge)
  sessions    sessions at the same time for that repo (default 1 when empty)

Options, each one as name=value in a field of its own:

  depends-on=<heading>[|<heading>...]
  zone=<heading>[|<heading>...]
  criteria=<heading>[|<heading>...]
              other headings read as `## Depends on`, `## Zone` or
              `## Acceptance criteria` (for issues written in another
              language, for example).
  nothing=<word>[|<word>...]
              other words read as Nothing (or None) in `## Depends on` and
              `## Zone`: the word for "no dependencies" or "no zone" in the
              language of the issues. A word counts whole: nothing=Nada
              takes `Nada` and `Nada.`, not `Nadador`.
  label-<role>=<name>
              the name of a label in that repo; the roles and their defaults
              are manual, on-hold, in-progress, needs-person and revert.
  priority=<label>[|<label>...]
              the priority labels of that repo, from the most to the least
              urgent: its issues are taken in that order, and by number within
              the same label. Without it, by number.

approval= and label-autopilot= are errors: the autopilot used to approve an
issue also by the autopilot label, and a row written for that is not read as
something else.

Lines that start with # are comments. A malformed row stops the autopilot:
nothing is taken from a catalog that cannot be read whole.

Global settings, in itm.env (or .itm/config.env):

  ITM_AUTOPILOT_SESSIONS  sessions at the same time, in total (default 2)
  ITM_AUTOPILOT_HOURS     hours a session may run (default 2)
  ITM_AUTOPILOT_WARN      minutes before the hours cap at which the
                          session is warned, once (default 20)
  ITM_AUTOPILOT_QUIET     minutes a session may stay quiet (default 20)
  ITM_AUTOPILOT_STALE     hours without activity after which an issue in
                          progress elsewhere is reported (default 24)
"""
import re
from pathlib import Path

from .. import config
from ..base import ItmError, warn

CATALOG = "catalog/autopilot.tsv"

MODES = ("pr", "merge")
LABEL_ROLES = ("manual", "on-hold", "in-progress", "needs-person", "revert")
# What each label means, for `itm autopilot setup`.
LABEL_DESCRIPTIONS = {
    "manual": "The autopilot does not take it: a person does it",
    "on-hold": "Waits for a decision outside the repo: the autopilot does not take it",
    "in-progress": "An autopilot session is working on it",
    "needs-person": "The autopilot stopped: it needs a person",
    "revert": "Revert this merged pull request (counts only when an approver adds it)",
}
PRIORITY_DESCRIPTION = "Priority %d of %d for the autopilot: the order it takes the approved issues in"
PRIORITY_COLOR = "d4c5f9"
LABEL_COLORS = {
    "manual": "c5def5", "on-hold": "fbca04",
    "in-progress": "1d76db", "needs-person": "d93f0b", "revert": "b60205",
}
DEPENDS_HEADING = "Depends on"
# What the autopilot no longer reads: a row with them stops, with the reason.
_REMOVED = {
    "approval": "approval was removed: the autopilot takes only the issues opened by the approvers of the row",
    "label-autopilot": ("label-autopilot was removed: there is no autopilot label, the autopilot takes only "
                        "the issues opened by the approvers of the row"),
}
ZONE_HEADING = "Zone"
CRITERIA_HEADING = "Acceptance criteria"

LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO = re.compile(r"^(?:(?P<owner>[A-Za-z0-9][A-Za-z0-9-]{0,38})/)?(?P<repo>[A-Za-z0-9._-]+)$")
_OPTION = re.compile(r"^(?P<key>[a-z][a-z-]*)=(?P<value>.*)$")
# The options that take other names for a heading of the issue.
HEADING_OPTIONS = ("depends-on", "zone", "criteria")
# A heading alias: words, without the characters that would break the section.
_HEADING = re.compile(r"^[^\s#|`][^#|`\n]*$")
# The words that always mean nothing, and the form of one more: letters and
# digits, with spaces, hyphens or apostrophes inside.
NOTHING_WORDS = ("Nothing", "None")
_WORD = re.compile(r"^\w(?:[\w' -]*\w)?$")
# A label name as GitHub takes it, without commas (they separate labels in a query).
_LABEL = re.compile(r"^[^,\s][^,\n]{0,49}$")

GLOBALS = (
    ("sessions", "ITM_AUTOPILOT_SESSIONS", "2"),
    ("hours", "ITM_AUTOPILOT_HOURS", "2"),
    ("warn", "ITM_AUTOPILOT_WARN", "20"),
    ("quiet", "ITM_AUTOPILOT_QUIET", "20"),
    ("stale", "ITM_AUTOPILOT_STALE", "24"),
)
# Settings that were removed: a work folder that still sets one gets a
# warning, never a stop.
REMOVED = (
    ("ITM_AUTOPILOT_DAILY", "the autopilot has no daily cap; the sessions at the same time, the hours of each "
                            "session and the usage budget of the agent are the limits"),
)


class RepoSettings:
    """One row of catalog/autopilot.tsv."""

    def __init__(self, owner, repo, approvers, mode="pr", sessions=1, depends=None, zone=None,
                 labels=None, line=0, criteria=None, nothing=None, priority=None):
        self.owner, self.repo = owner, repo
        self.approvers = [a.lower() for a in approvers]
        self.mode, self.sessions = mode, sessions
        self.depends_headings = [DEPENDS_HEADING] + list(depends or [])
        self.zone_headings = [ZONE_HEADING] + list(zone or [])
        self.criteria_headings = [CRITERIA_HEADING] + list(criteria or [])
        self.nothing_words = list(NOTHING_WORDS) + list(nothing or [])
        self.labels = dict((role, role) for role in LABEL_ROLES)
        self.labels.update(labels or {})
        self.priority = list(priority or [])
        self.line = line

    @property
    def full_name(self):
        return "%s/%s" % (self.owner, self.repo)

    @property
    def base(self):
        """The API path of the repo."""
        return "repos/%s/%s" % (self.owner, self.repo)

    def is_approver(self, login):
        return bool(login) and login.lower() in self.approvers

    def label(self, role):
        return self.labels[role]

    def priority_of(self, names):
        """(position, label) of the most urgent priority label among names, in
        lower case; an item with none goes after all of them, with None."""
        for position, label in enumerate(self.priority):
            if label.lower() in names:
                return position, label
        return len(self.priority), None

    def wanted_labels(self):
        """[(name, description, color)] of the labels the repo has to have:
        the ones of the roles, then the ones of the priority."""
        wanted = [(self.label(role), LABEL_DESCRIPTIONS[role], LABEL_COLORS[role]) for role in LABEL_ROLES]
        return wanted + [(name, PRIORITY_DESCRIPTION % (position, len(self.priority)), PRIORITY_COLOR)
                         for position, name in enumerate(self.priority, 1)]

    def __repr__(self):
        return "RepoSettings(%s)" % self.full_name


def _positive(value, what, line, default):
    value = value.strip() or default
    if not re.match(r"^[1-9][0-9]{0,3}$", value):
        raise ItmError("%s, line %d: %s has to be a positive integer: %r" % (CATALOG, line, what, value))
    return int(value)


def parse_row(fields, line, default_owner):
    """A RepoSettings from the fields of a row. Anything it does not
    understand is an error: the autopilot does not run on a guess."""
    where = "%s, line %d" % (CATALOG, line)
    fields = [f.strip() for f in fields]
    if len(fields) < 2 or not fields[0] or not fields[1]:
        raise ItmError("%s: a row needs at least the repo and its approvers, separated by TAB." % where)
    found = _REPO.match(fields[0])
    if not found or found.group("repo") in (".", ".."):
        raise ItmError("%s: invalid repo: %r (the name, or account/repo)." % (where, fields[0]))
    owner = found.group("owner") or default_owner
    if not owner:
        raise ItmError("%s: %s has no account and ITM_GITHUB_OWNER is missing." % (where, fields[0]))
    approvers = [a.strip() for a in fields[1].split(",")]
    if not approvers or any(not LOGIN_RE.match(a) for a in approvers):
        raise ItmError("%s: approvers are GitHub logins separated by commas: %r" % (where, fields[1]))
    mode = (fields[2] if len(fields) > 2 else "").lower() or "pr"
    if mode not in MODES:
        raise ItmError("%s: the mode is pr or merge, not %r." % (where, mode))
    sessions = _positive(fields[3] if len(fields) > 3 else "", "the sessions", line, "1")

    depends, zone, criteria, nothing, priority, labels = [], [], [], [], [], {}
    seen = set()
    for field in fields[4:]:
        if not field:
            continue
        option = _OPTION.match(field)
        if not option:
            raise ItmError("%s: an option is name=value: %r" % (where, field))
        key, value = option.group("key"), option.group("value").strip()
        if key in seen:
            raise ItmError("%s: the option %s is repeated." % (where, key))
        seen.add(key)
        if key in _REMOVED:
            raise ItmError("%s: %s." % (where, _REMOVED[key]))
        if key in HEADING_OPTIONS:
            headings = [h.strip() for h in value.split("|")]
            if not headings or any(not _HEADING.match(h) for h in headings):
                raise ItmError("%s: %s takes headings separated by |, without #, | or backticks: %r"
                               % (where, key, value))
            {"depends-on": depends, "zone": zone, "criteria": criteria}[key].extend(headings)
        elif key == "nothing":
            words = [w.strip() for w in value.split("|")]
            if any(not _WORD.match(w) for w in words):
                raise ItmError("%s: nothing takes words separated by |, of letters and digits: %r" % (where, value))
            nothing.extend(words)
        elif key == "priority":
            priority = [name.strip() for name in value.split("|")]
            if any(not _LABEL.match(name) for name in priority):
                raise ItmError("%s: priority takes label names separated by |, none of them empty, without commas: %r"
                               % (where, value))
            if len({name.lower() for name in priority}) != len(priority):
                raise ItmError("%s: priority has the same label twice: %r" % (where, value))
        elif key.startswith("label-") and key[len("label-"):] in LABEL_ROLES:
            if not _LABEL.match(value):
                raise ItmError("%s: invalid label name for %s: %r" % (where, key, value))
            labels[key[len("label-"):]] = value
        else:
            raise ItmError("%s: unknown option %s. The options are depends-on, zone, criteria, nothing, priority and "
                           "label-<role> (%s)." % (where, key, ", ".join(LABEL_ROLES)))
    settings = RepoSettings(owner, found.group("repo"), approvers, mode, sessions, depends, zone, labels, line,
                            criteria, nothing, priority)
    names = [settings.label(role).lower() for role in LABEL_ROLES]
    if len(set(names)) != len(names):
        raise ItmError("%s: two roles share the same label name." % where)
    for name in priority:
        if name.lower() in names:
            raise ItmError("%s: %s cannot be a priority: it is already the label of a role." % (where, name))
    return settings


def catalog_file(root):
    return Path(root) / CATALOG


def load_catalog(root, default_owner):
    """The rows of catalog/autopilot.tsv, in order. No file, no rows. A
    malformed row, or a repo twice, is an error for the whole catalog."""
    path = catalog_file(root)
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise ItmError("%s could not be read: %s" % (CATALOG, error))
    result, names = [], set()
    for number, line in enumerate(text.splitlines(), 1):
        line = line.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        settings = parse_row(line.split("\t"), number, default_owner)
        key = settings.full_name.lower()
        if key in names:
            raise ItmError("%s, line %d: %s is already in the catalog." % (CATALOG, number, settings.full_name))
        names.add(key)
        result.append(settings)
    return result


class Settings:
    """The autopilot of a work folder: its repos and its global settings."""

    def __init__(self, root, repos, values):
        self.root = Path(root)
        self.repos = repos
        for attribute, _, _ in GLOBALS:
            setattr(self, attribute, values[attribute])

    def find(self, name):
        """The settings of a repo by its name or account/repo."""
        name = (name or "").lower()
        for settings in self.repos:
            if name in (settings.repo.lower(), settings.full_name.lower()):
                return settings
        raise ItmError("%s is not in %s." % (name, CATALOG))


def _number(cfg, key, default, integer):
    value = cfg.get(key, default).strip()
    pattern = r"^[0-9]{1,4}$" if integer else r"^[0-9]{1,4}(\.[0-9]{1,3})?$"
    if not re.match(pattern, value) or float(value) <= 0:
        raise ItmError("%s has to be a positive %s: %r" % (key, "integer" if integer else "number", value))
    return int(value) if integer else float(value)


def warn_removed(cfg):
    """A warning for each removed setting the configuration still sets."""
    for key, why in REMOVED:
        if cfg.get(key).strip():
            warn("%s no longer exists and is ignored: %s. Remove it from itm.env or .itm/config.env." % (key, why))


def global_values(cfg):
    """The global settings, {attribute: value}, from the configuration. Any
    value it cannot read stops it."""
    return {attribute: _number(cfg, key, default, attribute == "sessions")
            for attribute, key, default in GLOBALS}


def load(root, warn_removed_settings=False):
    """The settings of the work folder at root. Any value it cannot read
    stops it. warn_removed_settings: a removed setting that is still set
    warns, never stops; only for the person (the pass, status), not in the
    commands a session runs."""
    cfg = config.load(root)
    if warn_removed_settings:
        warn_removed(cfg)
    return Settings(root, load_catalog(root, cfg.github_owner), global_values(cfg))


def has_worktree(root, settings, number):
    """True if the issue already has its worktree in repos/.wt/: someone is on it."""
    return (Path(root) / "repos" / ".wt" / ("%s-%d" % (settings.repo, number))).exists()

