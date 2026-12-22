"""Merge an own pull request into the default branch, only if every control
passes.

  itm merge <repo> <n> [--dry-run]

<repo> is the clone in repos/ (or <repo>@<n> for a worktree per issue), or
work-folder (work-folder@<slug> for one of its worktrees) for the work
folder's own repo: that is where itm push recorded which commit this session
pushed. The controls,
all of them against GitHub at that moment, and closed (when in doubt, it does
not merge):

  - the pull request is open, is not a draft, was opened by the account of the
    token and goes to the default branch of the repo, from a branch of the
    same repo;
  - its head is the commit that itm push pushed from this clone
    (branch.<branch>.itmpushed): nobody else pushed;
  - it touches nothing that the person merges: .github/, infrastructure
    (infra/, deploy/, terraform/, *.tf, *.tfvars), permissions (.claude/,
    CODEOWNERS), files of secrets or credentials (.env and its variants, keys
    and certificates, .npmrc, .netrc, Helm values, a secrets/ or credentials/
    folder, and any file with "secret" or "credential" in its path that is
    not code: a secrets.ts passes, a secret.yaml does not), the code that
    decides who merges (this command, the classifier and its instructions,
    the log of merges that measures it: issue_to_merge/commands/merge.py,
    commands/classify.py, classify.py, classify.md, classify_cases.py and
    merges.py), the rows the repo carries for itself (.itm/catalog/), nor a
    path the work folder or the repo reserves (below) unless the classifier
    lets it go; and GitHub lists all its files (with
    more than it lists, it does not merge);
  - the CI: every Actions run of the head finished green, with none pending
    (the last attempt of each workflow and event); every workflow that runs
    on this pull request ran: the ones without a path filter that can be
    read, and the ones whose path filter covers a file of the pull request
    (a workflow that names pull_request in a shape that is not read counts
    as running on every one); and if none ran, it does not merge;
  - the branch is up to date with the default branch (if not, itm sync-main
    and wait for the CI again: two pull requests green apart can break the
    default branch together) and GitHub gives it as mergeable, without
    conflicts;
  - it adds no check suppression without its reason (below);
  - the classifier (below) does not give it to the person.

The check suppressions: agents extend the patterns they read, and a
suppression left in a file is copied by the next one. The lines the pull
request adds (not the ones already there, the removed ones or one only moved:
the same text removed elsewhere in the pull request) are searched for the
markers of eslint-disable (all its forms), @ts-ignore, @ts-expect-error,
@ts-nocheck, # noqa, # type: ignore, # pragma: no cover, # pylint: disable,
# nosec, Rust #[allow( / #![allow( / #[expect(, Go //nolint, NOLINT,
@SuppressWarnings(, #pragma warning disable, rubocop:disable, biome-ignore,
istanbul and c8 ignore, @phpstan-ignore and swiftlint:disable, and those of
catalog/suppressions.tsv of the work folder (two columns separated by TAB:
the marker, its literal text with case ignored, and why; a malformed row or a
file that cannot be read stops every merge). Each one is listed with its file
and line. One with its reason passes, shown with it: on the same line, after
the marker, -- (or a further comment, # or //, for tools that read what
follows the marker) and at least two words:

  // eslint-disable-next-line no-console -- the CLI writes to the console
  //nolint:errcheck // closing a read-only file never fails here

One without its reason goes to the person, like a reserved path. Known
limits: a marker inside a string closed on the same line does not count; one
in a string of several lines (a fixture of a test) does. A file whose diff
GitHub does not give (binary, too large) goes to the person, unless it is
provably empty or a pure rename.

The classifier: with every other control passed except the reserved paths, a
model reads the diff of the head and says who merges it by what it changes
(itm classify --help: the instructions, the kinds, how it fails closed and
the evaluation). It decides only when catalog/classify.tsv of the work folder
approves its instructions and model; then a person decision stops the merge
whatever the files, and so does a classifier that could not judge it (an
error, a time limit, a model that did not say who it is, a file it cannot
see), and a session decision lets go the paths of
catalog/reserved.tsv marked kind (never the built-in ones above, nor those
marked person). Without the approval it runs in shadow: it says what it would
decide and the reserved paths stay with the person. Its decision, kept per
head and reused only while the same model answers, also goes in the row of the
log of merges.

In the work folder's own repo, the person also merges what decides the
controls: the agent permissions (.claude/) and its shared settings (itm.env,
an environment file), above, its local state (.itm/) and the catalogs that relax the controls or the autopilot
(catalog/profiles.tsv, reserved.tsv, mutations.tsv, autopilot.tsv,
autopilot-deny.tsv and suppressions.tsv). catalog/reserved.tsv reserves more paths of it under the
name work-folder.

catalog/reserved.tsv of the work folder adds paths of a repo that the person
merges too (the code of its own controls, for instance): three columns
separated by TAB, repo, path pattern and reason, and an optional fourth one,
person (the default) or kind: a path marked kind is the classifier's to let go
when it decides; with comments (#) and blank lines. The pattern starts at the
root of the repo, with * (inside a name) and ** (across folders), case
ignored; one that matches a folder reserves everything in it. The repo is its
name, without the account or .git. A malformed row (not those three or four
columns, a fourth that is not person or kind; a pattern with ?, quotes or
anything else that is not read, or with an empty, . or .. segment, as a
leading or trailing / gives) stops the merge of the repo its first column
names, and of every repo if that column is not a repo name. A file that cannot
be read stops every merge.

A repo can carry those rows itself, in its own .itm/catalog/reserved.tsv and
.itm/catalog/mutations.tsv: the same columns without the repo. They are read
on the head of the pull request, from GitHub (a 404 is "none"; any other
answer stops the merge), and the work folder's rows add to them: neither
takes away what the other reserves or requires. Not for the work folder's
own repo, whose catalog is catalog/.

catalog/mutations.tsv of the work folder makes a repo require mutations: in
a repo it names, the head of the pull request has to be the commit recorded
by a complete itm mutate run with every mutation red
(branch.<branch>.itmmutated, which itm mutate writes only with everything
committed on the branch: a run with uncommitted changes does not count). Two
columns separated by TAB, repo and reason, with comments (#) and blank lines;
the repo is its name, without the account or .git. Without the file, or
without a row of the repo, nothing is required. A malformed row (not those
two columns) stops the merge of the repo its first column names, and of every
repo if that column is not a repo name; a file that cannot be read stops
every merge. The check shows in its own line, [OK] or [NO], in a dry run too.

A pull request that only changes documentation that no test reads does not
need a CI run, nor mutations, and it says so in one line. It counts as such, with a closed
control, if:

  - GitHub lists all its files and each one (and its previous path, if it was
    renamed) is a .md file or is in docs/;
  - every active workflow that runs on a pull request has a path filter
    (paths) that can be read, and none of its paths covers those files: the
    filter is the list of what the tests read.

A workflow without a filter, with paths-ignore, with a negated path or with a
pattern that cannot be read, or that cannot be read, asks for everything
again. What did run has to be green anyway.

The merge goes with the method the repo allows (merge commit, else squash,
else rebase) and anchored to the checked head: if someone pushes in between,
GitHub refuses it. Right before, it compares with the default branch again, in
case another merge moved it meanwhile. Afterwards it checks that it was
merged and records it in the log of merges (.itm/merges.jsonl of the work
folder): the CI rounds (the distinct heads of the branch that ran the pull
request CI), the hours from the pull request opened to the merge, the version
it ran with (the package and the commit of the work folder), the autopilot
session, if any, and that itm merged it (by: itm); itm autopilot summary reads
it to measure whether merging without the person gets it right. If recording
fails it warns: the merge is done. GitHub deletes the branch, and the local
cleanup is itm update-repos'.

In an autopilot session (ITM_AUTOPILOT_SESSION), it merges only when its repo
is in mode merge in catalog/autopilot.tsv: in mode pr the session stops with
the pull request green, and a person merges it. A catalog that cannot be read
refuses too. A dry run checks without merging, and runs there as well.

--dry-run runs every control and does not merge.
"""
import os
import re
import time
from pathlib import Path

from .. import classify, config, github, merges, repocatalog, session, suppressions
from .. import gitutil as git
from ..base import ItmError, info, warn
from ..github import GitHubError
from ..published import number
from ..repos import REPO_NAME_RE, WORK_FOLDER, WORKTREE_NAME_RE, display_name, is_work_folder_name, resolve_repo

# What itm push records on the branch: the commit it pushed.
PUSHED_KEY = "itmpushed"

GREEN = ("success", "skipped", "neutral")
# pulls/<n>/files lists 3000 files at most.
MAX_FILES = 3000

# What the person merges: CI and deploy, infrastructure, permissions and
# secrets. Compared against the path and against the previous path of a
# renamed file.
# DOTALL: a path with a line break in its name (git allows it) is matched as
# a whole.
_I = re.IGNORECASE | re.DOTALL
CODE_EXTENSIONS = ("go", "ts", "tsx", "js", "jsx", "mjs", "cjs", "py", "cs", "java", "kt", "rb", "rs", "php",
                   "swift", "sql", "css", "scss", "vue", "svelte", "md")
RESERVED = [
    (re.compile(r"^\.github/", _I), "the CI or the GitHub configuration (.github/)"),
    (re.compile(r"(^|/)(infra|deploy|terraform)/", _I), "the infrastructure"),
    (re.compile(r"\.tf(vars)?$", _I), "the infrastructure (terraform)"),
    (re.compile(r"(^|/)\.claude/", _I), "the permissions (.claude/)"),
    (re.compile(r"(^|/)CODEOWNERS$", _I), "the permissions (CODEOWNERS)"),
    (re.compile(r"(^|/)\.env[^/]*$|\.env(\.[^/]*)?$", _I), "an environment file (.env)"),
    (re.compile(r"\.(pem|key|pfx|p12|p8|crt|cer|der|jks|keystore|kdbx|gpg|asc|ovpn)$", _I),
     "a key or a certificate"),
    (re.compile(r"(^|/)(id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|\.npmrc|\.pypirc|\.netrc|\.git-credentials"
                r"|\.htpasswd|kubeconfig)$", _I), "a credentials file"),
    (re.compile(r"(^|/)([^/]*[.-])?values([.-][^/]*)?\.ya?ml$", _I), "the Helm values"),
    (re.compile(r"(^|/)(secrets?|credentials?)/", _I), "a secrets folder"),
    # "secret" or "credential" in the name stops it, except in code
    # (secrets.ts, reveal_secret_test.go), which handles secrets and is not
    # one. Any other extension, or none (secret.yaml, credentials.json,
    # client_secret, a .snap), keeps stopping: when in doubt, it is a
    # credential.
    (re.compile(r"^(?!.*\.(%s)$).*(secret|credential)" % "|".join(CODE_EXTENSIONS), _I),
     "secrets or credentials"),
    # Who merges is decided by this command, the classifier, its instructions
    # and the log of merges that measures it: a change to them is always the
    # person's, wherever issue-to-merge is.
    (re.compile(r"(^|/)issue_to_merge/(commands/(merge|classify)\.py|classify(_cases)?\.py|classify\.md"
                r"|merges\.py)$", _I), "the code that decides who merges (the merge, the classifier)"),
    # The rows the repo carries for itself: they reserve paths and require
    # mutations of every work folder that clones it.
    (re.compile(r"^\.itm/catalog(/|$)", _I), "the repo's own catalog (.itm/catalog/)"),
]

# What the person merges in the work folder's own repo, on top of RESERVED:
# what decides the controls.
WORK_FOLDER_RESERVED = [
    (re.compile(r"^\.itm(/|$)", _I), "the local state of the work folder (.itm/)"),
    (re.compile(r"^catalog/(profiles|reserved|mutations|autopilot|autopilot-deny|classify|classify-labels"
                r"|suppressions)\.tsv$", _I), "a catalog that relaxes the controls or the autopilot"),
]

# The paths each work folder reserves on top of those, per repo.
RESERVED_CATALOG = "catalog/reserved.tsv"
# The repos whose pull requests need a complete itm mutate run on the head.
MUTATIONS_CATALOG = "catalog/mutations.tsv"
# What itm mutate records on the branch: the commit where every mutation was
# red (commands/mutate.py, CONFIG_KEY).
MUTATED_KEY = "itmmutated"

# Documentation: a .md anywhere, or what is in docs/.
DOCUMENTATION = re.compile(r"\.md$|^docs/", _I)
PR_TRIGGER = re.compile(r"^(\s*)(-\s*)?pull_request(_target)?\s*:\s*(#.*)?$")
YAML_KEY = re.compile(r"^(\s*)([\w-]+)\s*:(.*)$")
# Any mention: a workflow that names pull_request in a way that is not read
# counts as running on every pull request (closed).
MENTIONS_PR = re.compile(r"pull_request")


def configure(parser):
    parser.add_argument("repo", help="a repo of repos/, <repo>@<n>, work-folder or work-folder@<slug>")
    parser.add_argument("pr", help="the number of the pull request")
    parser.add_argument("--dry-run", action="store_true", help="run the controls without merging")


def _catalog_text(root, name):
    """The text of a catalog file of the work folder, or None if it is not
    there. Fails closed (ItmError): only "it is not there" means there is no
    file; a folder that cannot be searched, a link loop or catalog being a
    file is a refusal."""
    source = Path(root) / name
    try:
        try:
            os.lstat(str(source))
        except FileNotFoundError:
            folder = str(source.parent)
            if os.path.lexists(folder) and not os.path.isdir(folder):
                raise
            return None
        return source.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise ItmError("%s cannot be read: %s" % (name, error))


def _named(repo):
    return bool(REPO_NAME_RE.match(repo)) and repo not in (".", "..") and not repo.lower().endswith(".git")


def repo_catalog(gh, base, sha, name):
    """The text of the repo's own catalog `name` (.itm/catalog/<name>) on the
    commit `sha`, or None if the repo carries none (GitHub answers 404).
    Fails closed (ItmError): any other answer."""
    path = repocatalog.path_in_repo(name)
    try:
        return gh.get_raw("%s/contents/%s" % (base, github.quote(path)), {"ref": sha})
    except GitHubError as error:
        if error.status == 404:
            return None
        raise ItmError("%s of the repo could not be read on %s: %s" % (path, sha[:12], error))


def _sources(root, name, own):
    """[(label, rows)] of a catalog: the work folder's, then the repo's own
    (`own`: its text, or None), whose rows get `repo` in front."""
    work = "catalog/%s" % name
    found = []
    text = _catalog_text(root, work)
    if text is not None:
        found.append((work, list(repocatalog.rows(text))))
    if own is not None:
        found.append((repocatalog.path_in_repo(name), list(repocatalog.rows(own, repo=""))))
    return found


def load_mutations(root, names, own=None):
    """The reason why catalog/mutations.tsv of the work folder, or the repo's
    own .itm/catalog/mutations.tsv (`own`: its text on the head), requires
    mutations of a repo known by any of `names` (case ignored), or None.
    Without either, None. Fails closed (ItmError): a file that cannot be
    read, or a malformed row of that repo or of one that cannot be told."""
    wanted = {name.lower() for name in names if name}
    reasons = []
    for where, found in _sources(root, "mutations.tsv", own):
        mine = where != MUTATIONS_CATALOG
        for line_number, cols in found:
            named = mine or _named(cols[0])
            if named and not mine and cols[0].lower() not in wanted:
                continue
            if not named or len(cols) != 2 or not cols[1]:
                raise ItmError("%s:%d: %s" % (where, line_number, "one column is required: the reason" if mine else
                                              "two columns separated by TAB are required: repo (its name) and reason"))
            reasons.append("%s, in %s:%d" % (cols[1], where, line_number))
    return "; ".join(reasons) if reasons else None


# The fourth column of catalog/reserved.tsv: who lets the path go.
BY_PERSON, BY_KIND = "person", "kind"


def load_reserved(root, names, with_mode=False, own=None):
    """[(pattern, reason)] that catalog/reserved.tsv of the work folder, and
    the repo's own .itm/catalog/reserved.tsv (`own`: its text on the head),
    reserve for a repo known by any of `names` (case ignored); with_mode,
    [(pattern, reason, mode)], mode person or kind. Without either, none.
    Fails closed (ItmError): a file that cannot be read, or a malformed row
    of that repo or of one that cannot be told."""
    wanted = {name.lower() for name in names if name}
    found = []
    for source, listed in _sources(root, "reserved.tsv", own):
        mine = source != RESERVED_CATALOG
        for line_number, cols in listed:
            repo = cols[0]
            named = mine or _named(repo)
            if named and not mine and repo.lower() not in wanted:
                continue
            where = "%s:%d" % (source, line_number)
            if not named or len(cols) not in (3, 4) or not all(cols[1:]) or \
                    (len(cols) == 4 and cols[3] not in (BY_PERSON, BY_KIND)):
                if mine:
                    raise ItmError("%s: two columns separated by TAB are required: path pattern and reason; and "
                                   "a third, optional: person or kind" % where)
                raise ItmError("%s: three columns separated by TAB are required: repo (its name), path pattern "
                               "and reason; and a fourth, optional: person or kind" % where)
            mode = cols[3] if len(cols) == 4 else BY_PERSON
            glob = cols[1]
            # ? is refused: GitHub reads it as "the previous character,
            # optional" and path_pattern as one character. Quotes would be
            # matched as part of the name.
            pattern = None if re.search(r"[?\"']", glob) else path_pattern(glob)
            if pattern is None or any(part in ("", ".", "..") for part in glob.split("/")):
                raise ItmError("%s: %r is not a path pattern: from the root of the repo, with * and **, without "
                               "quotes or a leading or trailing /" % (where, glob))
            reason = "a path reserved in %s (%s)" % (source, cols[2])
            found.append((pattern, reason, mode))
            if glob.endswith("/**"):
                # The folder itself too: a submodule is listed by its folder.
                found.append((path_pattern(glob[:-3]), reason, mode))
    return found if with_mode else [(pattern, reason) for pattern, reason, _ in found]


def _reason(path, extra):
    """Why the person merges a pull request that touches `path`, or None. A
    reserved pattern that matches a folder reserves what is in it."""
    reason = next((r for pattern, r in RESERVED if pattern.search(path)), None)
    if reason:
        return reason
    parts = path.split("/")
    prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    return next((r for pattern, r in extra if any(pattern.search(p) for p in prefixes)), None)


def reserved_paths(files, extra=()):
    """[(path, reason)] of the files of the pull request that the person
    merges: the built-in list, and `extra`, those of the repo in the work
    folder (load_reserved)."""
    found = []
    for item in files:
        for path in filter(None, (item.get("filename"), item.get("previous_filename"))):
            reason = _reason(path, extra)
            if reason:
                found.append((path, reason))
                break
    return found


def _active_workflows(gh, base):
    return [wf for wf in gh.paginate("%s/actions/workflows" % base, key="workflows")
            if wf.get("state") == "active" and (wf.get("path") or "").startswith(".github/workflows/")]


def required_workflows(gh, base, sha, paths=None):
    """{id: name} of the active workflows that must have run on this pull
    request: the ones that run on every pull request (no path filter that can
    be read), and the ones whose path filter covers a file of the pull request
    (`paths`). The YAML is read with regular expressions, without parsing it;
    a file that cannot be read counts as required (closed)."""
    found = {}
    for wf in _active_workflows(gh, base):
        name = wf.get("name") or wf["path"]
        try:
            text = gh.get_raw("%s/contents/%s" % (base, github.quote(wf["path"])), {"ref": sha})
        except GitHubError:
            found[wf["id"]] = name
            continue
        filters = pr_filters(text)
        if filters is None or (filters and covers(filters, paths or [])):
            found[wf["id"]] = name
    return found


def covers(filters, paths):
    """True if a path filter covers one of the paths. A pattern that cannot be
    read covers everything."""
    for item in filters:
        pattern = path_pattern(item)
        if pattern is None or any(pattern.search(p) for p in paths):
            return True
    return False


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _meaningful(line):
    return line.strip() and not line.strip().startswith("#")


def pr_filters(text):
    """The paths of the pull_request and pull_request_target triggers of the
    workflow: [] if it does not run on pull requests, None if it runs on them
    without a filter that can be read (closed). Read with regular expressions,
    without parsing the YAML: what does not have the usual shape is None, and
    a workflow that mentions pull_request without a trigger line that is read
    (on: [push, pull_request], pull_request: {...}) is None too."""
    if not MENTIONS_PR.search(text):
        return []
    lines = text.splitlines()
    patterns, triggers = [], 0
    for i, line in enumerate(lines):
        m = PR_TRIGGER.match(line)
        if not m:
            continue
        if m.group(2):
            return None  # "- pull_request" in a list: no filter
        triggers += 1
        indent = len(m.group(1))
        block = []
        for following in lines[i + 1:]:
            if not _meaningful(following):
                continue
            if _indent(following) <= indent:
                break
            block.append(following)
        paths = None
        for j, block_line in enumerate(block):
            key = YAML_KEY.match(block_line)
            if not key:
                continue
            if key.group(2) == "paths-ignore":
                return None
            if key.group(2) != "paths":
                continue
            if key.group(3).strip() or paths is not None:
                return None  # inline ([...]) or repeated
            paths = []
            for item in block[j + 1:]:
                if _indent(item) <= _indent(block_line):
                    break
                value = re.match(r"^\s*-\s+(.+?)\s*(#.*)?$", item)
                if not value:
                    return None
                path = value.group(1)
                if len(path) >= 2 and path[0] == path[-1] and path[0] in "'\"":
                    path = path[1:-1]
                paths.append(path)
        if not paths:
            return None
        patterns.extend(paths)
    return patterns if triggers else None


def path_pattern(pattern):
    """The regular expression of a path of GitHub's filter (*, ** and ?), case
    ignored so it covers more; None if it uses anything else (a negation, [],
    {}, +) or a backslash: read as covering everything."""
    if not pattern or re.search(r"[\[\]{}+!\\]", pattern):
        return None
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile("^%s$" % out, _I)


def only_documentation(gh, base, sha, files, total):
    """True if the pull request only changes documentation (.md or docs/) that
    no pull request workflow looks at: no test reads it. When in doubt, False."""
    if not files or len(files) != total or len(files) >= MAX_FILES:
        return False
    paths = [p for f in files for p in (f.get("filename"), f.get("previous_filename")) if p]
    if not paths or not all(DOCUMENTATION.search(p) for p in paths):
        return False
    for wf in _active_workflows(gh, base):
        try:
            text = gh.get_raw("%s/contents/%s" % (base, github.quote(wf["path"])), {"ref": sha})
        except GitHubError:
            return False
        filters = pr_filters(text)
        if filters is None or covers(filters, paths):
            return False
    return True


def run_order(run):
    """The newest wins: first the run (its id grows), then the attempt in it."""
    return (run.get("id") or 0, run.get("run_attempt") or 1)


def behind(gh, base, main, sha):
    """How many commits of the default branch the head is missing, or None if
    it could not be compared."""
    try:
        value = (gh.get("%s/compare/%s...%s" % (base, github.quote(main, keep_slash=False), sha)) or {}).get("behind_by")
    except GitHubError:
        return None
    return value if isinstance(value, int) else None


def check_ci(gh, base, sha, no_runs_ok=False, paths=None):
    """The problems of the CI of the head: an empty list if all is green.
    no_runs_ok: the pull request only changes documentation that no workflow
    looks at, and that none ran is not a problem. paths: the files of the pull
    request, for the workflows with a path filter."""
    problems = []
    runs = gh.paginate("%s/actions/runs" % base, {"head_sha": sha}, key="workflow_runs")
    # Of each workflow its last attempt counts: a rerun job that passed covers
    # the one that failed.
    last = {}
    for run in runs:
        key = (run.get("workflow_id"), run.get("event"))
        if key not in last or run_order(run) > run_order(last[key]):
            last[key] = run
    for run in last.values():
        if run.get("status") != "completed":
            problems.append("the run %s has not finished (%s)" % (run.get("name"), run.get("status")))
        elif run.get("conclusion") not in GREEN:
            problems.append("the run %s ended in %s" % (run.get("name"), run.get("conclusion")))
    ran = {run.get("workflow_id") for run in runs}
    for wf_id, name in sorted(required_workflows(gh, base, sha, paths).items(), key=lambda x: str(x[1])):
        if wf_id not in ran:
            problems.append("the workflow %s runs on this pull request and did not run on this head" % name)
    if not runs and not problems and not no_runs_ok:
        problems.append("no workflow ran on this head: without CI there is no automatic merge (if the pull "
                        "request touches nothing the CI looks at, the person merges it)")
    return problems


def _with_mergeable(gh, base, num, attempts=5, pause=3, sleep=time.sleep):
    """The pull request with mergeable already computed: GitHub computes it in
    the background and answers null at first."""
    pr = {}
    for i in range(attempts):
        pr = gh.get("%s/pulls/%s" % (base, num)) or {}
        if pr.get("mergeable") is not None:
            return pr
        if i + 1 < attempts:
            sleep(pause)
    return pr


def check_mutations(root, names, sha, mutated, docs, copy=None, own=None):
    """(problems, notes) of the mutations: required only for a repo of
    catalog/mutations.tsv or of its own .itm/catalog/mutations.tsv (`own`,
    its text on the head), and then the head has to be the commit itm mutate
    recorded (`mutated`). A pull request of documentation only needs none."""
    try:
        reason = load_mutations(root, names, own=own)
    except ItmError as error:
        return [str(error)], []
    if not reason:
        return [], []
    if docs:
        return [], [("--", "the repo requires mutations (%s), not for documentation only" % reason)]
    if mutated == sha:
        return [], [("OK", "mutations: a complete itm mutate run, every mutation red, recorded on the head %s (%s)"
                     % (sha[:12], reason))]
    if mutated:
        found = "the last run recorded is on %s, not on the head" % mutated[:12]
    else:
        found = "no run is recorded on this branch"
    return ["the repo requires mutations (%s) and %s %s: with everything committed on the head, run "
            "itm mutate <spec.json> --repo %s until every mutation is red"
            % (reason, found, sha[:12], copy or "<the copy of the branch>")], []


def check(gh, owner, repo, num, pushed, root, clone=None, pause=3, sleep=time.sleep, mutated=None, copy=None,
          classifier=None, verdict=None):
    """(pr, problems, notes). Empty problems: it can be merged. notes:
    [(mark, text)], what passed (OK) or was not required (--), and why. root:
    the work folder, whose catalog reserves paths and requires mutations;
    clone: the name of the repo's folder in repos/, or work-folder for the
    work folder's own repo (it reserves more paths); mutated: the commit itm
    mutate recorded on the branch; copy: the folder of that copy, for the
    command to run."""
    base = "repos/%s/%s" % (owner, repo)
    try:
        repo_data = gh.get(base) or {}
        pr = _with_mergeable(gh, base, num, pause=pause, sleep=sleep)
        me = (gh.get("user") or {}).get("login")
        sha, head_ref, base_ref = pr["head"]["sha"], pr["head"]["ref"], pr["base"]["ref"]
    except (GitHubError, KeyError, TypeError) as error:
        raise ItmError("The pull request %s of %s/%s could not be read: %s" % (num, owner, repo, error))
    problems = []
    main = repo_data.get("default_branch")
    if pr.get("state") != "open" or pr.get("merged"):
        problems.append("the pull request is not open (%s)" % ("merged" if pr.get("merged") else pr.get("state")))
    if pr.get("draft"):
        problems.append("the pull request is a draft")
    author = (pr.get("user") or {}).get("login")
    if not me or author != me:
        problems.append("the pull request was not opened by the account of the token (%s)" % author)
    if not main or base_ref != main:
        problems.append("the pull request goes to %s, not to the default branch (%s)" % (base_ref, main))
    if not repo_data.get("full_name") or (pr["head"].get("repo") or {}).get("full_name") != repo_data.get("full_name"):
        problems.append("the branch of the pull request is from another repo")
    if not pushed:
        problems.append("this clone has no push of %s recorded: push it with itm push" % head_ref)
    elif pushed != sha:
        problems.append("the head of the pull request (%s) is not the commit this session pushed (%s): there was "
                        "another push" % (sha[:12], pushed[:12]))
    files = gh.paginate("%s/pulls/%s/files" % (base, num))
    if len(files) != pr.get("changed_files") or len(files) >= MAX_FILES:
        problems.append("GitHub lists %d of %s files of the pull request: with one unseen, the person merges it"
                        % (len(files), pr.get("changed_files")))
    # By every name the repo goes by: the one of the origin, the one GitHub
    # gives it now (it may have been renamed) and the one of its folder.
    names = (repo, (repo_data.get("full_name") or "").rpartition("/")[2], clone)
    # The rows the repo carries for itself, as they are on the head. The work
    # folder's own repo has its catalog in catalog/.
    own = {}
    for name in ("reserved.tsv", "mutations.tsv"):
        try:
            own[name] = None if clone == WORK_FOLDER else repo_catalog(gh, base, sha, name)
        except ItmError as error:
            own[name] = None
            problems.append(str(error))
    try:
        listed = load_reserved(root, names, with_mode=True, own=own["reserved.tsv"])
    except ItmError as error:
        listed = []
        problems.append(str(error))
    extra = [(pattern, reason) for pattern, reason, mode in listed if mode == BY_PERSON]
    by_kind = [(pattern, reason) for pattern, reason, mode in listed if mode == BY_KIND]
    if clone == WORK_FOLDER:
        extra = WORK_FOLDER_RESERVED + extra
    for path, reason in reserved_paths(files, extra):
        problems.append("it touches %s: %s. The person merges that pull request" % (reason, path))
    # A path marked kind that the built-in list or a person row also covers
    # is the person's.
    held = {path for path, _ in reserved_paths(files, extra)}
    kind_paths = [(path, reason) for path, reason in reserved_paths(files, by_kind) if path not in held]
    notes = []
    # Each rename without a patch with the blob of its previous name, so that
    # a pure rename is seen (classify.unseen).
    seen = classify.with_previous_blobs(gh, "%s/%s" % (owner, repo), (pr.get("base") or {}).get("sha"), sha, files)
    more_problems, more_notes = check_suppressions(root, seen)
    problems.extend(more_problems)
    notes.extend(more_notes)
    docs = only_documentation(gh, base, sha, files, pr.get("changed_files"))
    if docs:
        notes.append(("--", "it only changes documentation that no pull request workflow looks at (.md or docs/): "
                      "a CI run is not required"))
    more_problems, more_notes = check_mutations(root, names, sha, mutated, docs, copy=copy,
                                                own=own["mutations.tsv"])
    problems.extend(more_problems)
    notes.extend(more_notes)
    paths = [p for f in files for p in (f.get("filename"), f.get("previous_filename")) if p]
    problems.extend(check_ci(gh, base, sha, no_runs_ok=docs, paths=paths))
    if main:
        missing = behind(gh, base, main, sha)
        if missing is None:
            problems.append("the branch could not be compared with %s" % main)
        elif missing:
            problems.append("the branch is %d commit(s) behind %s: itm sync-main and wait for the CI again"
                            % (missing, main))
    if pr.get("mergeable") is not True:
        problems.append("GitHub does not give it as mergeable (%s)" % (
            "it is still computing it" if pr.get("mergeable") is None else "it has conflicts"))
    reserved_problems = [p for p in problems if p.endswith("The person merges that pull request")]
    if len(problems) > len(reserved_problems):
        notes.append(("--", "the classifier was not asked: other controls did not pass"))
        for path, reason in kind_paths:
            problems.append("it touches %s: %s. The person merges that pull request" % (reason, path))
        return pr, problems, notes
    decision = (classifier or classify_head)(root, "%s/%s" % (owner, repo), num, pr, seen)
    try:
        models = classify.approved_models(root)
    except ItmError as error:
        models = set()
        notes.append(("--", str(error)))
    approved = decision.digest == classify.digest() and decision.model in models
    if verdict is not None:
        verdict.update(decision=decision, shadow=not approved)
    if models and decision.error:
        # An approved classifier that could not judge does not fall back to
        # the shadow: the person merges it.
        problems.append("the approved classifier could not judge it: %s. The person merges that pull request"
                        % decision.text())
        for path, reason in kind_paths:
            problems.append("it touches %s: %s. The person merges that pull request" % (reason, path))
    elif not approved:
        notes.append(("--", "classifier in shadow (%s does not approve the instructions %s with %s): it would "
                      "decide %s" % (classify.APPROVALS, decision.digest, decision.model, decision.text())))
        for path, reason in kind_paths:
            problems.append("it touches %s: %s. The person merges that pull request" % (reason, path))
    elif not decision.session:
        problems.append("the classifier gives it to the person: %s" % decision.text())
    else:
        notes.append(("OK", "the classifier gives it to the session: %s" % decision.text()))
        for path, reason in kind_paths:
            notes.append(("OK", "it touches %s: %s, and the classifier lets it go" % (reason, path)))
    return pr, problems, notes


def check_suppressions(root, files):
    """(problems, notes) of the check suppressions the pull request adds
    (suppressions.py): one without its reason, or a diff that cannot be read,
    goes to the person; one with its reason passes, and is shown with it. A
    catalog/suppressions.tsv that cannot be read stops the merge."""
    try:
        markers = suppressions.load_markers(root)
    except ItmError as error:
        return [str(error)], []
    found, unseen = suppressions.added(files, markers)
    problems, notes = [], []
    for why in unseen:
        problems.append("its new check suppressions cannot be seen: %s. The person merges that pull request" % why)
    for path, line, name, reason in found:
        if reason:
            notes.append(("OK", "it adds a check suppression with its reason: %s:%s: %s -- %s"
                          % (path, line, name, reason)))
        else:
            problems.append("it adds a check suppression without its reason: %s:%s: %s. The person merges that "
                            "pull request" % (path, line, name))
    return problems, notes


def classify_head(root, full_name, num, pr, files):
    """The decision of the classifier for the head of the pull request, with
    the agent of the work folder and the model of its catalog."""
    from ..agents import load_models
    from ..autopilot.rounds import agent_of
    try:
        agent = agent_of(config.load(root))
        agent.use_catalog(load_models(root))
    except ItmError as error:
        return classify.Decision(classify.PERSON, digest=classify.digest(), error="no agent to classify (%s)" % error)
    return classify.classify(root, agent, full_name, int(num), pr["head"]["sha"], pr.get("title"), pr.get("body"),
                             files)


def merge_method(repo_data):
    for key, name in (("allow_merge_commit", "merge"), ("allow_squash_merge", "squash"),
                      ("allow_rebase_merge", "rebase")):
        if repo_data.get(key, key == "allow_merge_commit"):
            return name
    raise ItmError("The repo allows no merge method.")


def merge(gh, owner, repo, num, pushed, root, clone=None, dry_run=False, pause=3, sleep=time.sleep, out=info,
          mutated=None, copy=None, classifier=None):
    """Run the controls and, unless dry_run, merge. Returns the final pull
    request (None in a dry run)."""
    verdict = {}
    pr, problems, notes = check(gh, owner, repo, num, pushed, root, clone=clone, pause=pause, sleep=sleep,
                                mutated=mutated, copy=copy, classifier=classifier, verdict=verdict)
    out("# Merge of the pull request %s of %s/%s: %s" % (num, owner, repo, pr.get("title")))
    out("head: %s (%s) -> %s" % (pr["head"]["sha"], pr["head"]["ref"], pr["base"]["ref"]))
    for mark, note in notes:
        out("  [%s] %s" % (mark, note))
    if problems:
        for problem in problems:
            out("  [NO] " + problem)
        raise ItmError("Not merged: %d control(s) did not pass (detail above)." % len(problems))
    out("  [OK] every control")
    if dry_run:
        out("dry run: not merged.")
        return None

    base = "repos/%s/%s" % (owner, repo)
    repo_data = gh.get(base) or {}
    method = merge_method(repo_data)
    # Another merge may have moved the default branch after the controls.
    missing = behind(gh, base, repo_data.get("default_branch") or pr["base"]["ref"], pr["head"]["sha"])
    if missing != 0:
        raise ItmError("The default branch moved while the controls ran (%s commit(s) behind): itm sync-main and "
                       "wait for the CI again. Not merged." % missing)
    try:
        gh.request("PUT", "%s/pulls/%s/merge" % (base, num), body={"sha": pr["head"]["sha"], "merge_method": method})
    except GitHubError as error:
        raise ItmError("GitHub did not merge the pull request: %s" % error)
    final = gh.get("%s/pulls/%s" % (base, num)) or {}
    if not final.get("merged"):
        raise ItmError("GitHub accepted the request but the pull request is not merged: look at %s."
                       % final.get("html_url"))
    out("pull request #%s merged into %s (%s, %s): %s" % (num, pr["base"]["ref"], method,
                                                         (final.get("merge_commit_sha") or "")[:12],
                                                         final.get("html_url")))
    log_merge(gh, base, "%s/%s" % (owner, repo), int(num), pr, final, root, verdict)
    return final


def log_merge(gh, base, full_name, num, pr, final, root, verdict=None):
    """One row in the log of merges (merges.py), to measure later whether
    the merge got it right. The merge is done: a failure here warns and
    nothing else."""
    try:
        rounds = merges.ci_rounds(gh, base, pr["head"]["ref"])
    except (GitHubError, ItmError) as error:
        rounds = None
        warn("the CI rounds of the pull request could not be counted: %s" % error)
    try:
        merges.record(root, {
            "at": round(time.time(), 3), "repo": full_name, "pr": num, "title": pr.get("title"),
            "branch": pr["head"]["ref"], "sha": final.get("merge_commit_sha"), "opened": pr.get("created_at"),
            "merged": final.get("merged_at"), "hours": merges.hours_between(pr.get("created_at"),
                                                                           final.get("merged_at")),
            "ci_rounds": rounds, "version": merges.version(root), "autopilot": session.current() or None,
            "by": merges.BY_ITM, "classified": _classified(verdict)})
    except OSError as error:
        warn("the merge was not recorded in the log of merges: %s" % error)


def _classified(verdict):
    """The decision of the classifier for the row of the log, or None."""
    decision = (verdict or {}).get("decision")
    if decision is None:
        return None
    return dict(decision.as_row(), shadow=bool(verdict.get("shadow")))


def require_merge_mode(root):
    """In an autopilot session, its repo has to be in mode merge."""
    mark = session.current()
    if not mark:
        return
    from ..autopilot import settings as autopilot_settings
    repo = mark.split("@", 1)[0]
    try:
        mode = autopilot_settings.load(root).find(repo).mode
    except ItmError as error:
        raise ItmError("This autopilot session cannot tell the mode of %s (%s): it does not merge." % (repo, error))
    if mode != "merge":
        raise ItmError("%s is in mode %s in %s: an autopilot session stops with the pull request green and does not "
                       "merge it. Finish with itm autopilot finish --needs-person, the link and --cause merge."
                       % (repo, mode, autopilot_settings.CATALOG))


def execute(args):
    session.require_repo(args.repo, "itm merge")
    num = number(args.pr, "the pull request")
    root = config.require_root()
    if not args.dry_run:
        require_merge_mode(root)
    cfg = config.load(root)
    config.require_config(cfg)
    repo_dir = resolve_repo(root, args.repo)
    owner, repo = github.repo_slug(repo_dir)
    gh = github.client(cfg)
    try:
        branch = gh.get("repos/%s/%s/pulls/%s" % (owner, repo, num))["head"]["ref"]
    except (GitHubError, KeyError, TypeError) as error:
        raise ItmError("The pull request %s of %s/%s could not be read: %s" % (num, owner, repo, error))
    pushed = git.out(["-C", repo_dir, "config", "--local", "--get", "branch.%s.%s" % (branch, PUSHED_KEY)])
    mutated = git.out(["-C", repo_dir, "config", "--local", "--get", "branch.%s.%s" % (branch, MUTATED_KEY)])
    name = display_name(root, repo_dir)
    worktree = WORKTREE_NAME_RE.match(name)
    if is_work_folder_name(name):
        clone = WORK_FOLDER
    else:
        clone = worktree.group("repo") if worktree else name
    merge(gh, owner, repo, num, pushed, root, clone=clone,
          dry_run=args.dry_run, mutated=mutated, copy=os.path.relpath(str(repo_dir), str(root)))
    if not args.dry_run:
        if clone == WORK_FOLDER:
            info("The branch cleanup, and that of its worktree, is done by itm update.")
        else:
            info("If the repo deploys on every merge to its default branch, the deploy already started. The branch "
                 "cleanup is done by itm update-repos (in %s)." % name)
    return 0
