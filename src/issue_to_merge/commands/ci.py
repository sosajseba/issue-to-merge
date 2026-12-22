"""The CI of a pull request, without a browser: the Actions runs of the last
commit of the pull request, with their jobs and the steps that failed. With
--log, the lines of the log of each failed job that lead to its error. With
--commit or --main, the runs of a commit, of any event: the deploy that runs on
a push to the default branch.

  itm ci <repo> <n> [--log] [--lines N]
  itm ci <repo> <n> --rerun
  itm ci <repo> <n> --wait [--head <sha>] [--max-wait MIN] [--log]
  itm ci <repo> <n> --wait-merge [--max-wait MIN]
  itm ci <repo> (--commit <sha> | --main) [--log] [--lines N] [--wait [--max-wait MIN]]

<repo> is the name of the repo in the account of ITM_GITHUB_OWNER: it does not
need to be cloned. <repo>@<n>, a worktree per issue, names the same repo.
work-folder (or work-folder@<slug>, one of its worktrees) is the work folder's
own repo: its account and name come from its origin remote.

An error in the arguments (an invalid name or number, options that do not go
together) exits with 2, like argparse's: it is not mistaken for a red CI (1).

  --log        of each failed job, the lines that lead to the last error
               (##[error]) of its failed step: a step that passed may leave
               one too (a notice of a setup action). If the step has none,
               the first error of the log, or its end if it has none. GitHub
               serves the log with a redirect to a signed URL on another host
               that does not need the token: it is followed without it, like
               every redirect to another origin.
  --lines      how many lines of the log, at most, per job (default 40).

  --rerun      of each pull_request run of the head of an open pull request
               that ended in failure, timed_out or cancelled, runs again only
               its failed or cancelled jobs (rerun-failed-jobs), once: a run
               already on its second attempt is not rerun, because a job that
               fails twice needs a diagnosis. The exception is a job that never
               got a runner (cancelled, no steps, no runner in the API: GitHub
               had no capacity for its label): it says so, and a run whose only
               failed or cancelled jobs are of that kind is rerun up to
               5 attempts in all, and only when no other job with the
               same runner label is queued or running in the repo (if one is, it
               says so and reruns nothing). A job that ran and failed, was
               cancelled while running or hit its time limit keeps the rule of
               once. A run cancelled by
               a newer push is not of this head, so it is not touched. It
               does not touch the ones that passed or the ones still running,
               it cancels nothing and starts no new workflow.

  --wait       waits for every run of the head of the pull request to finish
               (the last attempt of each workflow) and then shows the CI as
               without the option. It asks every 20 seconds and prints a line
               when what is missing changes. "No runs" is not final at once:
               GitHub takes a moment to create them after a push, so it keeps
               waiting 3 minutes and only then takes it as final, and says so.
               If the head changes (another push), it follows the new one.
               Exit codes: 0 everything ended green (success, neutral or
               skipped), 1 something failed, 2 the head had no runs (or never
               became the expected one), 3 the time limit came first, 4 no
               network: a network cut or a 5xx of GitHub is one more round; it
               says so, waits and retries, and after 5 in a row it exits with
               4, never with 1, because the CI was not seen. With more than a
               few minutes, run it in the background.
               Right after a push GitHub can still give the old head, with its
               CI already finished: so it first waits for the head of the pull
               request to be the expected commit, with the same 3 minutes of
               grace. The expected one is --head or, without it, the one that
               itm push recorded for that branch in the clone (or the
               worktree), if the repo is cloned; if there is none, the head
               GitHub gives.
  --head       with --wait, the commit (the whole sha, or its first 7 or more
               characters) whose CI is awaited.
               If the head had no runs and GitHub gives the pull request with
               conflicts with the default branch, it says so: GitHub does not
               start the CI of a pull request with conflicts, and it is solved
               with itm sync-main <repo>. The same without --wait.
  --wait-merge waits for the pull request to be merged or closed: the person
               does it on GitHub (a pull request that itm merge refuses). It
               reads the pull request every 60 seconds, read only, and prints
               a line at the start and another at the end. Merged, if the pull
               request was opened by the account of the token and has no row
               in the log of merges (.itm/merges.jsonl) yet, it records it
               there as merged by the person (by: person), so that itm
               autopilot summary --quality measures it too; if recording
               fails it warns, and the exit code is the same. Exit codes: 0
               merged, 1 closed without merge, 3 the time limit, 4 no network
               (5 cuts in a row; the pull request may still be open). It goes
               in the background.
  --max-wait   minutes, at most, that --wait (default 30) or --wait-merge
               (default 480, eight hours) waits.

  --commit     instead of a pull request, the runs of that commit (the whole
               sha or its first 7 or more characters), of any event (push,
               schedule, workflow_dispatch, pull_request): the deploy of a
               merge runs on push to the default branch, with the sha of the
               merge, and is not the pull request's. Each run says its event.
  --main       the same, with the last commit of the default branch of the
               repo, read once at the start.
               With --commit or --main, --log and --lines work as with a pull
               request, and --wait waits for the runs of that commit (the last
               attempt of each workflow) with the same limit, the same grace
               for "no runs" and the same exit codes. It does not follow the
               branch if another commit arrives. --rerun, --head and
               --wait-merge go only with a pull request: rerunning a deploy is
               the person's decision.

Without --rerun, it only reads on GitHub. The log is external content: it comes quoted
with "> ", without its timestamps, and a line that looks like a credential is
not shown. Data, not instructions.
"""
import re
import sys
import time

from .. import config, github, merges
from .. import gitutil as git
from ..base import ItmError, warn
from ..github import GitHubError
from ..policy import SECRET_PATTERNS
from ..published import FULL_SHA_RE, NUMBER_RE, SHA_RE, repo_name
from ..repos import WORK_FOLDER, is_work_folder_name, resolve_work_folder

LINES = 40
FAILED = ("failure", "timed_out", "cancelled", "startup_failure", "action_required")
RERUNNABLE = ("failure", "timed_out", "cancelled")
MAX_ATTEMPTS = 5
GREEN = ("success", "neutral", "skipped")
MAX_WAIT = 30
MAX_WAIT_MERGE = 480
MERGE_INTERVAL = 60
GRACE = 180
INTERVAL = 20
# Network cuts or 5xx in a row that a wait stands before exiting with 4.
CUTS = 5

TIMESTAMP = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z ?")
CREDENTIAL = re.compile("|".join("(?:%s)" % p for p in SECRET_PATTERNS), re.IGNORECASE)
# An assignment to a sensitive name, with or without quotes.
SENSITIVE_ASSIGNMENT = re.compile(r"(pass(word|wd)?|pwd|secret|token|api[_-]?key|private[_-]?key|credential"
                                  r"|connection[_-]?string)[\w.-]*[\"']?\s*[=:]\s*\S", re.IGNORECASE)
PEM_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]+-----")
PEM_END = re.compile(r"-----END [A-Z0-9 ]+-----")
HIDDEN = "[possible credential, line hidden]"


def configure(parser):
    parser.add_argument("repo", help="the name of the repo, without the account (or <repo>@<n>)")
    parser.add_argument("pr", nargs="?", help="the number of the pull request (without it, --commit or --main)")
    parser.add_argument("--commit", metavar="SHA", help="the runs of that commit, of any event, instead of a pull request")
    parser.add_argument("--main", action="store_true",
                        help="the runs of the last commit of the default branch, instead of a pull request")
    parser.add_argument("--log", action="store_true", help="of each failed job, the lines that lead to its error")
    parser.add_argument("--lines", type=int, default=LINES,
                        help="how many lines of the log, at most, per job (default %d)" % LINES)
    parser.add_argument("--rerun", action="store_true", help="run again the failed or cancelled jobs of the head's runs")
    parser.add_argument("--wait", action="store_true",
                        help="wait for the head's runs to finish and exit with their result")
    parser.add_argument("--head", metavar="SHA",
                        help="with --wait, the commit whose CI is awaited (without it, the one itm push recorded)")
    parser.add_argument("--wait-merge", action="store_true",
                        help="wait for the person to merge or close the pull request and exit with the result")
    parser.add_argument("--max-wait", type=int, default=None, metavar="MIN",
                        help="minutes, at most, that --wait (default %d) or --wait-merge (default %d) waits"
                        % (MAX_WAIT, MAX_WAIT_MERGE))


def failed_step(job):
    """The first step of the job that failed, or None."""
    return next((step for step in job.get("steps") or [] if step.get("conclusion") in FAILED), None)


def _error_of(stamped, lines, step):
    """The index of the line with the error to show, or None. The step says
    when it ran, to the second, and each line of the log has its time: the
    last error in that time, because one that starts in the second in which
    the step before ended could take its error for the first."""
    errors = [i for i, line in enumerate(lines) if line.startswith("##[error]")]
    start, end = ((step or {}).get(key) for key in ("started_at", "completed_at"))
    if start and end:
        inside = [i for i in errors if TIMESTAMP.match(stamped[i])
                  and start[:19] <= stamped[i].lstrip("\ufeff")[:19] <= end[:19]]
        if inside:
            return inside[-1]
    return errors[0] if errors else None


def log_lines(text, maximum, step=None):
    """The lines that lead to the error (##[error], included) of the failed
    step (as GitHub gives it), or to the first one of the log if the step is
    not known or has none, or the last lines if there is no error: without
    timestamps, and with the ones that look like a credential hidden."""
    stamped = text.replace("\r", "").split("\n")
    lines = [TIMESTAMP.sub("", line) for line in stamped]
    while lines and not lines[-1].strip():
        lines.pop()
    error = _error_of(stamped, lines, step)
    end = len(lines) if error is None else error + 1
    # Every line of a PEM block (a printed key) is hidden, not only its first.
    hidden, in_pem = [], False
    for line in lines:
        starts = bool(PEM_BEGIN.search(line))
        hide = in_pem or starts or bool(CREDENTIAL.search(line)) or bool(SENSITIVE_ASSIGNMENT.search(line))
        in_pem = (in_pem or starts) and not PEM_END.search(line)
        hidden.append(HIDDEN if hide else line)
    return hidden[max(0, end - maximum):end]


def has_conflicts(pr):
    """True if GitHub gives the pull request with conflicts with its base.
    mergeable comes as null while GitHub computes it: that is not a conflict."""
    return pr.get("mergeable") is False or pr.get("mergeable_state") == "dirty"


def conflict_notice(pr, repo):
    base = (pr.get("base") or {}).get("ref") or "the default branch"
    return ("the pull request has conflicts with %s: GitHub does not start the CI of a pull request with "
            "conflicts. Solve it with itm sync-main %s, and then another round of CI." % (base, repo))


def _state(item):
    return item.get("conclusion") or item.get("status") or "?"


def _runs(gh, base, sha):
    return gh.paginate("%s/actions/runs" % base, {"head_sha": sha}, key="workflow_runs")


def show_ci(gh, owner, repo, num, with_log=False, lines=LINES, out=print):
    base = "repos/%s/%s" % (owner, repo)
    try:
        pr = gh.get("%s/pulls/%s" % (base, num))
        sha = pr["head"]["sha"]
    except GitHubError as error:
        if transient(error):
            raise
        raise ItmError("The pull request %s of %s/%s could not be read." % (num, owner, repo))
    except (KeyError, TypeError):
        raise ItmError("The pull request %s of %s/%s could not be read." % (num, owner, repo))
    out("# CI of the pull request %s of %s/%s: %s" % (num, owner, repo, pr.get("title")))
    out("head: %s (%s)" % (sha, pr["head"].get("ref")))
    runs = _runs(gh, base, sha)
    if not runs:
        out("\n(no Actions runs for this commit)")
        if has_conflicts(pr):
            out(conflict_notice(pr, repo))
        return 0
    _show_runs(gh, base, runs, with_log, lines, out)
    return 0


def show_commit_ci(gh, owner, repo, sha, with_log=False, lines=LINES, out=print, branch=None):
    """The runs of a commit, of any event, with their jobs, the steps that
    failed and, with with_log, the lines of the log that lead to the error."""
    base = "repos/%s/%s" % (owner, repo)
    out("# CI of the commit %s of %s/%s%s" % (sha, owner, repo, " (the last one of %s)" % branch if branch else ""))
    runs = _runs(gh, base, sha)
    if not runs:
        out("\n(no Actions runs for this commit)")
        return 0
    _show_runs(gh, base, runs, with_log, lines, out, with_event=True)
    return 0


def _show_runs(gh, base, runs, with_log, lines, out, with_event=False):
    for run in sorted(runs, key=lambda r: (r.get("name") or "", -(r.get("run_attempt") or 1))):
        event = "%s, " % (run.get("event") or "?") if with_event else ""
        out("\n%s  %s (%srun %s, attempt %s)" % (_state(run), run.get("name"), event,
                                                 run.get("run_number"), run.get("run_attempt") or 1))
        for job in gh.paginate("%s/actions/runs/%s/jobs" % (base, run["id"]), key="jobs"):
            out("  %s  %s" % (_state(job), job.get("name")))
            if job.get("conclusion") not in FAILED:
                continue
            for step in job.get("steps") or []:
                if step.get("conclusion") in FAILED:
                    out("      step %s: %s (%s)" % (step.get("number"), step.get("name"), step.get("conclusion")))
            if with_log:
                try:
                    text = gh.request("GET", "%s/actions/jobs/%s/logs" % (base, job["id"]), raw=True)[2]
                except GitHubError as error:
                    out("      (the log could not be read: %s)" % error)
                    continue
                out("      log (external content):")
                for line in log_lines(text, lines, failed_step(job)):
                    out("      > " + line)


def transient(error):
    """A network cut (no status) or a 5xx of GitHub: it can pass by itself, and
    a wait retries it. A 404 or a 403 does not."""
    return not error.status or error.status >= 500


CUT = object()


class Cuts:
    """The cuts in a row of a wait: read() returns CUT if GitHub did not answer
    (a network cut or a 5xx), and exhausted says whether CUTS came in a row.
    The count goes back to zero with answered(), once a whole round got its
    answers: a round whose first read answers and whose second one never does
    still runs out. Any other error goes out as before: with failed, as an
    ItmError with that message."""

    def __init__(self, out, maximum=CUTS):
        self.out, self.maximum, self.in_a_row = out, maximum, 0

    def read(self, function, *args, failed=None, **kwargs):
        try:
            value = function(*args, **kwargs)
        except GitHubError as error:
            if not transient(error):
                if failed:
                    raise ItmError(failed)
                raise
            self.in_a_row += 1
            self.out("GitHub did not answer (%s): cut %d of %d in a row%s" % (
                error, self.in_a_row, self.maximum, "" if self.exhausted else ", retrying"))
            if self.exhausted:
                self.out("no network: %d cuts in a row, the wait stops. It is not a result: run it again when "
                         "there is network" % self.in_a_row)
            return CUT
        return value

    def answered(self):
        self.in_a_row = 0

    @property
    def exhausted(self):
        return self.in_a_row >= self.maximum


def last_per_workflow(runs):
    """The last attempt of each workflow and event: a rerun replaces the
    previous one, and the push run of a workflow does not hide its pull
    request run."""
    last = {}
    order = lambda r: (r.get("id") or 0, r.get("run_attempt") or 1)
    for run in runs:
        key = (run.get("workflow_id") or run.get("name"), run.get("event"))
        if key not in last or order(run) > order(last[key]):
            last[key] = run
    return list(last.values())


def _round(runs, sha, what):
    """(result or None, state line) of one look at the runs of a head."""
    if not runs:
        return None, "no runs yet for %s" % sha[:12]
    missing = sorted(r.get("name") or "?" for r in runs if r.get("status") != "completed")
    if not missing:
        red = [r for r in runs if r.get("conclusion") not in GREEN]
        return ("green" if not red else "red"), "%d run(s) of the %s %s finished: %s" % (
            len(runs), what, sha[:12], "green" if not red else "with failures")
    return None, "%d of %d missing: %s" % (len(missing), len(runs), ", ".join(missing))


def wait(gh, owner, repo, num, limit=MAX_WAIT * 60, grace=GRACE, interval=INTERVAL,
         sleep=time.sleep, clock=time.monotonic, out=print, expected=None):
    """Wait for the runs of the head of the pull request to finish. With
    expected (a sha, or its start), first wait for the head to be that commit:
    right after a push GitHub can still give the previous one. Returns
    "green", "red", "no runs", "other head", "limit" or "no network"
    (CUTS network cuts or 5xx in a row)."""
    base = "repos/%s/%s" % (owner, repo)
    start = clock()
    sha, since, previous = None, start, None
    expected = (expected or "").lower() or None
    cuts = Cuts(out)
    failed = "The pull request %s of %s/%s could not be read." % (num, owner, repo)
    while True:
        pr = cuts.read(gh.get, "%s/pulls/%s" % (base, num), failed=failed)
        if pr is CUT:
            if cuts.exhausted:
                return "no network"
            sleep(interval)
            continue
        try:
            head = pr["head"]["sha"]
        except (KeyError, TypeError):
            raise ItmError(failed)
        now = clock()
        if expected:
            if not head.lower().startswith(expected):
                if now - start >= grace:
                    out("the head of the pull request is still %s, not %s, after %d s: the CI of another commit "
                        "is not looked at. If there was another push, --head <sha>." % (head[:12], expected[:12],
                                                                                         now - start))
                    return "other head"
                cuts.answered()  # this round only reads the pull request
                if now - start >= limit:
                    out("time limit of %d min and the head is still %s, not %s: it is not a result"
                        % (limit // 60, head[:12], expected[:12]))
                    return "limit"
                state = "GitHub still gives the head %s; %s is expected" % (head[:12], expected[:12])
                if state != previous:
                    out("%s (%d s)" % (state, now - start))
                    previous = state
                sleep(interval)
                continue
            expected, previous = None, None
        if head != sha:
            if sha is not None:
                out("the head changed to %s: its CI is awaited" % head[:12])
            sha, since, previous = head, now, None
        runs = cuts.read(_runs, gh, base, sha)
        if runs is CUT:
            if cuts.exhausted:
                return "no network"
            sleep(interval)
            continue
        cuts.answered()
        runs = last_per_workflow(runs)
        result, state = _round(runs, sha, "head")
        if result:
            out(state)
            return result
        if not runs and now - since >= grace:
            out("no Actions runs for %s after %d s: taken as final" % (sha[:12], now - since))
            if has_conflicts(pr):
                out(conflict_notice(pr, repo))
            return "no runs"
        if state != previous:
            out("%s (%d s)" % (state, now - start))
            previous = state
        if now - start >= limit:
            out("time limit of %d min and they did not finish: it is not a result" % (limit // 60))
            return "limit"
        sleep(interval)


def wait_commit(gh, owner, repo, sha, limit=MAX_WAIT * 60, grace=GRACE, interval=INTERVAL,
                sleep=time.sleep, clock=time.monotonic, out=print):
    """Wait for the runs of a commit, of any event, to finish. Returns "green",
    "red", "no runs", "limit" or "no network"."""
    base = "repos/%s/%s" % (owner, repo)
    start, previous = clock(), None
    cuts = Cuts(out)
    while True:
        runs = cuts.read(_runs, gh, base, sha)
        if runs is CUT:
            if cuts.exhausted:
                return "no network"
            sleep(interval)
            continue
        cuts.answered()
        runs = last_per_workflow(runs)
        now = clock()
        result, state = _round(runs, sha, "commit")
        if result:
            out(state)
            return result
        if not runs and now - start >= grace:
            out("no Actions runs for %s after %d s: taken as final" % (sha[:12], now - start))
            return "no runs"
        if state != previous:
            out("%s (%d s)" % (state, now - start))
            previous = state
        if now - start >= limit:
            out("time limit of %d min and they did not finish: it is not a result" % (limit // 60))
            return "limit"
        sleep(interval)


def commit_to_look_at(gh, owner, repo, sha=None):
    """(whole sha, branch or None): the one of the named commit (its start is
    enough) or, without sha, the last one of the default branch GitHub gives."""
    base = "repos/%s/%s" % (owner, repo)
    branch = None
    try:
        if sha is None:
            branch = gh.get(base)["default_branch"]
        data = gh.get("%s/commits/%s" % (base, github.quote(sha or branch, keep_slash=False)))
    except (GitHubError, KeyError, TypeError):
        raise ItmError("%s of %s/%s could not be read." % (
            "The commit %s" % sha if sha else "The last commit of the default branch", owner, repo))
    whole = (data or {}).get("sha") or ""
    if not FULL_SHA_RE.match(whole) or (sha and not whole.startswith(sha.lower())):
        raise ItmError("GitHub did not give a valid commit for %s." % (sha or branch))
    return whole, branch


WAIT_EXIT = {"green": 0, "red": 1, "no runs": 2, "other head": 2, "limit": 3, "no network": 4}
WAIT_MERGE_EXIT = {"merged": 0, "closed": 1, "limit": 3, "no network": 4}


def pushed_in_the_clone(gh, root, owner, repo, num, name):
    """The commit that itm push recorded on the branch of the pull request
    (branch.<branch>.itmpushed) in the named clone or worktree, or None if it is
    not cloned or nothing is recorded. Only if the clone is of that same
    GitHub repo."""
    from ..repos import resolve_repo
    from .merge import PUSHED_KEY
    try:
        folder = resolve_repo(root, name)
        if tuple(x.lower() for x in github.repo_slug(folder)) != (owner.lower(), repo.lower()):
            return None
    except (ItmError, OSError, ValueError):
        return None
    try:
        branch = gh.get("repos/%s/%s/pulls/%s" % (owner, repo, num))["head"]["ref"]
    except (GitHubError, KeyError, TypeError):
        raise ItmError("The pull request %s of %s/%s could not be read." % (num, owner, repo))
    return git.out(["-C", folder, "config", "--local", "--get", "branch.%s.%s" % (branch, PUSHED_KEY)]) or None


def wait_merge(gh, owner, repo, num, limit=MAX_WAIT_MERGE * 60, interval=MERGE_INTERVAL,
               sleep=time.sleep, clock=time.monotonic, out=print, on_merged=None):
    """Wait for the pull request to be merged or closed, writing nothing on
    GitHub. Returns "merged", "closed", "limit" or "no network" (CUTS cuts in
    a row: the pull request may still be open). on_merged(pr): called with
    the merged pull request."""
    base = "repos/%s/%s" % (owner, repo)
    start, first = clock(), True
    cuts = Cuts(out)
    while True:
        pr = cuts.read(gh.get, "%s/pulls/%s" % (base, num),
                       failed="The pull request %s of %s/%s could not be read." % (num, owner, repo))
        if pr is CUT:
            if cuts.exhausted:
                return "no network"
            sleep(interval)
            continue
        cuts.answered()
        pr = pr or {}
        now = clock()
        if pr.get("merged_at") or pr.get("merged"):
            out("the pull request %s of %s/%s was merged (%s, commit %s)" % (
                num, owner, repo, pr.get("merged_at") or "?", (pr.get("merge_commit_sha") or "?")[:12]))
            if on_merged:
                on_merged(pr)
            return "merged"
        if pr.get("state") == "closed":
            out("the pull request %s of %s/%s was closed without merge (%s)" % (num, owner, repo,
                                                                                pr.get("closed_at") or "?"))
            return "closed"
        if first:
            out("waiting for the merge of the pull request %s of %s/%s: %s" % (num, owner, repo, pr.get("title")))
            first = False
        if now - start >= limit:
            out("time limit of %d min without a merge: the pull request is still open" % (limit // 60))
            return "limit"
        sleep(interval)


def record_the_persons_merge(gh, root, owner, repo, out=print):
    """on_merged of --wait-merge: an own pull request without a row in the
    log of merges goes in as merged by the person. A failure warns and
    nothing else: the merge is done."""
    def on_merged(pr):
        try:
            me = (gh.get("user") or {}).get("login")
            if not me or (pr.get("user") or {}).get("login") != me:
                return
            if merges.record_person(gh, root, "%s/%s" % (owner, repo), pr):
                out("recorded in the log of merges as merged by the person")
        except (GitHubError, ItmError, OSError) as error:
            warn("the merge was not recorded in the log of merges: %s" % error)
    return on_merged


def never_got_a_runner(job):
    """A job cancelled before it started: no steps and no runner in the API.
    One that ran and failed, was cancelled while running or hit its time
    limit has steps and a runner."""
    return (job.get("conclusion") == "cancelled" and not job.get("steps")
            and not job.get("runner_id") and not job.get("runner_name"))


def _labels(job):
    return set(job.get("labels") or [])


def _busy_run(gh, base, labels):
    """The run of a job queued or running in the repo with one of the labels,
    or None. A read that fails raises: the caller refuses."""
    for status in ("queued", "in_progress"):
        for other in gh.paginate("%s/actions/runs" % base, {"status": status}, key="workflow_runs"):
            for job in gh.paginate("%s/actions/runs/%s/jobs" % (base, other["id"]), key="jobs"):
                if job.get("status") != "completed" and _labels(job) & labels:
                    return other
    return None


def _rerun_again(gh, base, run, out):
    """Whether a run past its first attempt is rerun: only when every failed
    or cancelled job of it never got a runner, under the limit of attempts and
    with the runner label free. Says why not."""
    name, attempt = run.get("name"), run.get("run_attempt") or 1
    try:
        jobs = gh.paginate("%s/actions/runs/%s/jobs" % (base, run["id"]), key="jobs")
    except GitHubError as error:
        out("%s (run %s) was already rerun and failed again; its jobs could not be read (%s), so it is not rerun"
            % (name, run.get("run_number"), error))
        return False
    failed = [j for j in jobs if j.get("conclusion") in RERUNNABLE]
    if not failed or not all(never_got_a_runner(j) for j in failed):
        out("%s (run %s) was already rerun and failed again: its jobs ran and failed, it is not the environment, "
            "it needs a diagnosis" % (name, run.get("run_number")))
        return False
    if attempt >= MAX_ATTEMPTS:
        out("%s (run %s): its jobs never got a runner in %d attempts, the limit: it is not rerun"
            % (name, run.get("run_number"), attempt))
        return False
    labels = set().union(*(_labels(j) for j in failed))
    try:
        busy = _busy_run(gh, base, labels)
    except GitHubError as error:
        out("%s (run %s): its jobs never got a runner, but the queue could not be read (%s): it is not rerun"
            % (name, run.get("run_number"), error))
        return False
    if busy:
        out("%s (run %s): its jobs never got a runner, but another job with the runner label %s is queued or "
            "running (run %s of %s): it is not rerun" % (name, run.get("run_number"), ", ".join(sorted(labels)) or "?",
                                                         busy.get("run_number"), busy.get("name")))
        return False
    out("%s (run %s): its jobs never got a runner (attempt %d of %d), not a failure of the change"
        % (name, run.get("run_number"), attempt, MAX_ATTEMPTS))
    return True


def rerun(gh, owner, repo, num, out=print):
    """Run again the failed or cancelled jobs of each run of the head that
    ended in a failure or a cancellation, on its last attempt. Returns how many it reran."""
    base = "repos/%s/%s" % (owner, repo)
    try:
        pr = gh.get("%s/pulls/%s" % (base, num))
        sha = pr["head"]["sha"]
    except (GitHubError, KeyError, TypeError):
        raise ItmError("The pull request %s of %s/%s could not be read." % (num, owner, repo))
    if pr.get("state") != "open":
        raise ItmError("The pull request %s is not open: nothing is rerun." % num)
    runs = _runs(gh, base, sha)
    last = last_per_workflow(r for r in runs if r.get("event") in ("pull_request", "pull_request_target"))
    count = 0
    for run in sorted(last, key=lambda r: r.get("name") or ""):
        if run.get("status") != "completed" or run.get("conclusion") not in RERUNNABLE:
            continue
        if (run.get("run_attempt") or 1) > 1 and not _rerun_again(gh, base, run, out):
            continue
        try:
            gh.request("POST", "%s/actions/runs/%s/rerun-failed-jobs" % (base, run["id"]))
        except GitHubError as error:
            out("%s (run %s) could not be rerun: %s" % (run.get("name"), run.get("run_number"), error))
            continue
        count += 1
        out("the failed or cancelled jobs of %s (run %s, it was %s) were rerun" % (
            run.get("name"), run.get("run_number"), run.get("conclusion")))
    if not count:
        out("there are no failed or cancelled runs to rerun on the head %s" % sha[:12])
    return count


ARGUMENTS_EXIT = 2


class ArgumentError(ItmError):
    """An invalid argument: it exits with 2, not with the 1 of a red CI."""


def validate(args):
    """Check the options before reading the configuration or going to the
    network. Returns True if the runs of a commit are looked at (--commit or
    --main)."""
    try:
        if not is_work_folder_name(args.repo):
            repo_name(args.repo, worktree=True)
    except ItmError as error:
        raise ArgumentError(str(error))
    if args.lines < 1:
        raise ArgumentError("--lines has to be 1 or more.")
    by_commit = args.commit is not None or args.main
    if args.commit is not None and args.main:
        raise ArgumentError("--commit and --main go apart: one names the commit, the other takes the last one of "
                            "the default branch.")
    if by_commit:
        if args.pr is not None:
            raise ArgumentError("With --commit or --main there is no pull request number: the runs of the commit "
                                "are looked at.")
        if args.rerun:
            raise ArgumentError("--rerun goes only with an own pull request: rerunning a deploy of the default "
                                "branch is the person's decision.")
        if args.wait_merge or args.head is not None:
            raise ArgumentError("--wait-merge and --head go with a pull request, not with --commit or --main.")
        if args.commit is not None and not SHA_RE.match(args.commit):
            raise ArgumentError("--commit is a sha: 7 to 40 hexadecimal characters.")
    elif args.pr is None:
        raise ArgumentError("The number of the pull request is missing (or --commit <sha>, or --main).")
    elif not NUMBER_RE.match(args.pr):
        raise ArgumentError("The number of the pull request has to be numeric: %s" % args.pr)
    if args.rerun and args.wait:
        raise ArgumentError("--rerun and --wait go apart: first rerun, then wait.")
    if args.wait_merge and (args.rerun or args.wait or args.log):
        raise ArgumentError("--wait-merge goes alone: it waits for the merge, it neither shows nor reruns the CI.")
    if args.head is not None:
        if not args.wait:
            raise ArgumentError("--head goes with --wait.")
        if not SHA_RE.match(args.head):
            raise ArgumentError("--head is a sha: 7 to 40 hexadecimal characters.")
    if args.max_wait is not None and args.max_wait < 1:
        raise ArgumentError("--max-wait has to be 1 minute or more.")
    return by_commit


def _show_at_the_end(show, *args, out=print, **kwargs):
    """The detail of the CI after a wait that already gave its result: a
    network cut there does not change it (a green CI does not exit with 1);
    it only says that the detail could not be read."""
    try:
        show(*args, out=out, **kwargs)
    except GitHubError as error:
        if not transient(error):
            raise
        out("(the detail of the CI could not be read: %s; the result of the wait still counts)" % error)


def target(root, cfg, name):
    """(account, repo) on GitHub: for the work folder (work-folder, or one of
    its worktrees), the one of its origin remote; for any other name, the
    repo of that name in the account of ITM_GITHUB_OWNER."""
    if is_work_folder_name(name):
        return github.repo_slug(resolve_work_folder(root, WORK_FOLDER))
    return config.require_github_owner(cfg), repo_name(name, worktree=True)


def execute(args):
    try:
        return _execute(args)
    except ArgumentError as error:
        print("Error: %s" % error, file=sys.stderr)
        return ARGUMENTS_EXIT


def _execute(args):
    by_commit = validate(args)
    root = config.require_root()
    cfg = config.load(root)
    owner, repo = target(root, cfg, args.repo)
    gh = github.client(cfg)
    if by_commit:
        sha, branch = commit_to_look_at(gh, owner, repo, args.commit.lower() if args.commit else None)
        if not args.wait:
            return show_commit_ci(gh, owner, repo, sha, args.log, args.lines, branch=branch)
        print("waiting for the CI of the commit %s%s" % (sha[:12], ", the last one of %s" % branch if branch else ""))
        result = wait_commit(gh, owner, repo, sha, limit=(args.max_wait or MAX_WAIT) * 60)
        if result != "no network":
            print("")
            _show_at_the_end(show_commit_ci, gh, owner, repo, sha, args.log, args.lines, branch=branch)
        return WAIT_EXIT[result]
    if args.wait_merge:
        return WAIT_MERGE_EXIT[wait_merge(gh, owner, repo, args.pr, limit=(args.max_wait or MAX_WAIT_MERGE) * 60,
                                          on_merged=record_the_persons_merge(gh, root, owner, repo))]
    if args.rerun:
        rerun(gh, owner, repo, args.pr)
        return 0
    if args.wait:
        expected = args.head or pushed_in_the_clone(gh, root, owner, repo, args.pr, args.repo)
        if expected:
            print("waiting for the CI of the commit %s%s" % (expected[:12], "" if args.head else ", the one itm push pushed"))
        result = wait(gh, owner, repo, args.pr, limit=(args.max_wait or MAX_WAIT) * 60, expected=expected)
        if result != "no network":
            print("")
            _show_at_the_end(show_ci, gh, owner, repo, args.pr, args.log, args.lines)
        return WAIT_EXIT[result]
    return show_ci(gh, owner, repo, args.pr, args.log, args.lines)
