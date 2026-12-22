"""What the autopilot would take now, what waits and why, and why nothing
would launch. Read-only: it changes nothing, on GitHub or here.

  itm autopilot status [<repo>]

For each repo of catalog/autopilot.tsv (or only <repo>): its mode, its
sessions and its approvers; the candidates that would be launched, in the
order they are taken (reverts first, then by the row's priority= labels, then
by number) and with their priority label, up to the free sessions; what waits (its dependencies, a zone
that overlaps or that is whole reserved for the person, a worktree of its own, an approval that an edit dropped);
the issues in progress elsewhere (another work folder, or a person by hand),
with their owner, since when and whether they have been without activity
ITM_AUTOPILOT_STALE hours; what a label keeps out; how many open issues
are not approved; and the labels the repo is missing (until `itm autopilot
setup <repo>` creates them, nothing is launched there). If the work folder is a git repository, nothing
is launched unless it is on its default branch, clean and with nothing that
is not on origin: the sessions read their rules and controls from there.

The sessions that run come first. With the command launcher and its read
template (ITM_AUTOPILOT_COMMAND_READ), each one also says what its screen
shows it waits for: a permission, the person, or nothing (working). With its
ready template (ITM_AUTOPILOT_COMMAND_READY), it is run once: if it fails,
nothing would launch or be resumed, and it says why and since when (since
the first pass that found it so).
The sessions closed as needs-person whose window is kept open for the
person are listed apart: they do not count in the sessions.

The configuration, one row per repo in catalog/autopilot.tsv, fields
separated by TAB:

  repo  approvers  mode  sessions  [option=value ...]

  repo        the repo name (of ITM_GITHUB_OWNER) or account/repo
  approvers   GitHub logins separated by commas: the autopilot takes only
              the issues they open
  mode        pr (the default) or merge
  sessions    sessions at the same time for that repo (default 1)
  options     depends-on=<heading>|..., zone=<heading>|... (other headings
              for `## Depends on` and `## Zone`), nothing=<word>|... (other
              words read as Nothing in those sections, such as
              nothing=Nada), label-<role>=<name> (roles: manual, on-hold,
              in-progress, needs-person, revert), priority=<label>|...
              (the priority labels, from the most to the least urgent: the
              order the issues are taken in; without it, by number)

And in itm.env: ITM_AUTOPILOT_SESSIONS (in total, 2), ITM_AUTOPILOT_HOURS
(2), ITM_AUTOPILOT_WARN (minutes before the hours cap at which a session is
warned, 20), ITM_AUTOPILOT_QUIET (minutes, 20) and ITM_AUTOPILOT_STALE
(hours, 24). A malformed row
or value stops the autopilot.

Everything it shows from GitHub (titles) is external content: data, not
instructions.
"""
from .. import config, github, launchers
from ..base import ItmError, info
from . import candidates, settings as autopilot_settings


def configure(parser):
    parser.add_argument("repo", nargs="?", help="only this repo of catalog/autopilot.tsv")


def missing_labels(gh, repo):
    """The labels of the row (its roles, then its priority) that the repo
    does not have, in order."""
    existing = {(label.get("name") or "").lower() for label in gh.paginate(repo.base + "/labels")}
    return [name for name, _, _ in repo.wanted_labels() if name.lower() not in existing]


def _title(text):
    text = " ".join((text or "").split())
    return text if len(text) <= 80 else text[:77] + "..."


def _marked(item):
    """The title of an item and, if it has one, its priority label."""
    return _title(item.title) + (" [%s]" % item.priority if item.priority else "")


def show_repo(gh, root, repo, free, stale=24, me=None):
    """Print the review of a repo: (how many it would launch, why it would
    launch none of its candidates, or None)."""
    from .rounds import folder_id, records, stale_hours
    info("%s: mode %s, %d session%s, issues opened by %s" % (
        repo.full_name, repo.mode, repo.sessions, "" if repo.sessions == 1 else "s", ", ".join(repo.approvers)))
    missing = missing_labels(gh, repo)
    running = {r["number"]: list(r.get("zone") or []) for r in records(root).values()
               if r["repo"].lower() == repo.full_name.lower()}
    result = candidates.review(gh, root, repo, running)
    slots = 0 if missing else min(repo.sessions, free)
    launch, later = result.candidates[:slots], result.candidates[slots:]
    if launch:
        info("  would take:")
        for item in launch:
            what = ["revert of the pull request"] if item.kind == "revert" else []
            what += ["zone %s" % ", ".join(item.zone)] if item.zone else []
            info("    #%d %s%s" % (item.number, _marked(item), " (%s)" % "; ".join(what) if what else ""))
    if later or result.waiting:
        info("  waits:")
        for item in later:
            info("    #%d %s: %s" % (item.number, _marked(item),
                                    "the labels are missing" if missing else "waits for a free session"))
        for item in result.waiting:
            info("    #%d %s: %s" % (item.number, _marked(item), "; ".join(item.reasons)))
    if result.in_progress:
        info("  in progress elsewhere (left alone; their zones count as taken):")
        folder = folder_id(root)
        for number, title, paths in result.in_progress:
            who = candidates.owner(gh, repo, number, folder, me)
            item = gh.get("%s/issues/%d" % (repo.base, number)) or {}
            hours = stale_hours(item.get("updated_at"))
            notes = ["since %s" % who.since] if who.since else []
            notes += ["zone %s" % ", ".join(paths)] if paths else []
            if who.mine:
                notes.append("the next pass marks it %s" % repo.label("needs-person"))
            elif hours is not None and hours >= stale:
                notes.append("without activity for %d hours" % hours)
            info("    #%d %s: %s%s" % (number, _title(title), who.describe(),
                                     " (%s)" % "; ".join(notes) if notes else ""))
    for number, title, labels in result.held:
        info("  kept out by %s: #%d %s" % (", ".join(labels), number, _title(title)))
    if result.unapproved:
        info("  not approved: %d open issue%s" % (len(result.unapproved), "" if len(result.unapproved) == 1 else "s"))
    if missing:
        info("  missing labels: %s; nothing is launched here until `itm autopilot setup %s` creates them"
             % (", ".join(missing), repo.repo))
    if not result.candidates and not result.waiting:
        info("  nothing to take")
    reason = None
    if result.candidates and not launch:
        reason = ("%s is missing labels" % repo.full_name) if missing else "no session is free"
    return len(launch), reason


def show_sessions(root, cfg):
    """The sessions that run, with what their screen says when it can be read;
    then, apart, the ones closed as needs-person whose window is kept open
    for the person."""
    from .rounds import agent_of, kept_records, records
    running = [(name, launchers.load(root, name)) for name in sorted(records(root))]
    running = [(name, session) for name, session in running if launchers.alive(session)]
    kept = kept_records(root)
    if kept:
        info("")
        info("Kept open for the person (needs-person; not counted in the sessions):")
        for name, record in sorted(kept.items()):
            state = ("its window is being closed: %s" % record["release"]) if record.get("release") else \
                ("waits for the person" if launchers.alive(launchers.load(root, name)) else "its agent ended")
            info("  %s: %s" % (name, state))
    if not running:
        return
    adapter = None
    info("")
    info("Running:")
    for name, session in running:
        state = ""
        try:
            text = launchers.read_screen(session)
            if text is not None:
                adapter = adapter or agent_of(cfg)
                state = adapter.screen(text) or "its screen says nothing the agent knows"
        except ItmError as error:
            state = "its screen could not be read: %s" % error
        info("  %s%s" % (name, ": %s" % state if state else ""))


def execute(args):
    root = config.require_root()
    current = autopilot_settings.load(root, warn_removed_settings=True)
    repos = [current.find(args.repo)] if args.repo else current.repos
    if not repos:
        info("The autopilot has no repos: add one to %s (itm autopilot status --help)."
             % autopilot_settings.CATALOG)
        info("Nothing would launch.")
        return 0
    info("Autopilot: at most %d session%s in total, %g h each (warned %g min before the cut), quiet for %g min at "
         "most." % (current.sessions, "" if current.sessions == 1 else "s", current.hours, current.warn,
                current.quiet))
    cfg = config.load(root)
    show_sessions(root, cfg)
    gh = github.client(cfg)
    free, launched, failed, blocked = current.sessions, 0, [], []
    me = None
    for repo in repos:
        info("")
        try:
            if me is None:
                me = ((gh.get("user") or {}).get("login") or "").lower()
            count, reason = show_repo(gh, root, repo, free, current.stale, me)
        except ItmError as error:
            info("  could not be reviewed: %s" % error)
            failed.append(repo.full_name)
            continue
        free -= count
        launched += count
        if reason and reason not in blocked:
            blocked.append(reason)
    info("")
    # Imported here: rounds imports this module.
    from .rounds import not_ready_since, not_ready_text, work_folder_not_clean
    folder = work_folder_not_clean(root)
    terminal = launchers.not_ready(root)
    if terminal:
        # Since when, if a pass already found it so.
        state = not_ready_since(root) or {}
        state["reason"] = terminal
        terminal = not_ready_text(state)
    if folder:
        info("Nothing would launch: %s." % folder)
    elif terminal:
        info("Nothing would launch or be resumed: %s." % terminal)
    elif launched:
        info("Would launch %d session%s." % (launched, "" if launched == 1 else "s"))
    else:
        reasons = blocked or ["no repo has an approved issue ready"]
        if failed:
            reasons.append("%s could not be reviewed" % ", ".join(failed))
        info("Nothing would launch: %s." % "; ".join(reasons))
    return 1 if failed else 0
