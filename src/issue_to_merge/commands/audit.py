"""Audit repos for credentials, leaks of the work folder (its phrases and its
local path) and agent configuration copied into a repo. Naming agents or AI
is not a finding. Unlike the hooks it looks at the whole repo: it reports for
review, it does not block.

  itm audit <repo> [<repo> ...]
  itm audit --all
  itm audit --history <repo>     also messages, tags, notes and every content
                                 added in the history

<repo> is a repo of the work folder, a worktree of one (<repo>@<n>) or the
path of any git repo (a path has a / or a \\, or is "."): the audit only
reads. A repo of the work folder is checked with the controls of its profile
(catalog/profiles.tsv); any other repo, with all of them.

Content: tracked files and new or modified files not yet committed. History:
every branch and tag reachable; it can take a while in big repos. Exit code 1
if there are findings. A line of your own (the identity of the work folder)
or one not committed is a finding; one of another person is reported apart.
"""
import re
from pathlib import Path

from .. import config
from .. import gitutil as git
from ..base import ItmError, info
from ..policy import Checks, Policy, Sample, is_exempt, is_placeholder, is_truncated
from ..repos import checks_for_child, display_name, email_matches, list_repos, resolve_repo

MAX_SHOWN = 40


def configure(parser):
    parser.add_argument("repos", nargs="*", metavar="repo")
    parser.add_argument("--all", action="store_true", help="every repo in repos/")
    parser.add_argument("--history", action="store_true", help="the whole history too")


def resolve_target(root, arg):
    """A repo name of the work folder, <repo>@<n>, or the path of any git
    repo: the audit only reads."""
    if arg == "." or "/" in arg or "\\" in arg:
        folder = Path(arg)
        if not folder.is_dir():
            raise ItmError("%s does not exist." % arg)
        top = git.out(["-C", folder, "rev-parse", "--show-toplevel"])
        if not top:
            raise ItmError("%s is not a git repo." % arg)
        return Path(top).resolve()
    return resolve_repo(root, arg)


def line_owner(repo, path, lineno, cfg):
    """Who wrote a line: "yours", "uncommitted" or another person's e-mail."""
    blame = git.out(["-C", repo, "blame", "--porcelain", "-L", "%d,%d" % (lineno, lineno), "--", path]) or ""
    author = ""
    for line in blame.splitlines():
        if line.startswith("author-mail "):
            author = line[len("author-mail "):].strip("<>")
            break
    if not author or author == "not.committed.yet":
        return "uncommitted"
    return "yours" if email_matches(author, cfg.git_email) else author


def classify_paths(repo, findings, cfg):
    """A forbidden path is an own finding only if the configured identity
    added it or it is not committed; if another person versioned it, it is
    configuration of that repo."""
    own = False
    for finding in findings:
        path = finding.split(" | ", 1)[1]
        author = git.out(["-C", repo, "log", "--all", "--diff-filter=A", "--format=%ae", "-1", "--", path])
        if not author:
            info("  uncommitted path | %s" % path)
            own = True
        elif email_matches(author, cfg.git_email):
            info("  path added by you | %s" % path)
            own = True
        else:
            info("  (for information) path of another person | %s [by %s]" % (path, author))
    return own


def repo_paths(repo):
    tracked = git.out(["-C", repo, "-c", "core.quotePath=false", "ls-files"])
    untracked = git.out(["-C", repo, "-c", "core.quotePath=false", "ls-files", "--others", "--exclude-standard"])
    if tracked is None or untracked is None:
        raise ItmError("The files of %s could not be listed." % repo)
    seen, paths = set(), []
    for path in tracked.splitlines() + untracked.splitlines():
        if path and path not in seen:
            seen.add(path)
            paths.append(path)
    return paths


def read_file(repo, path):
    """The content of a file of the work tree, or None if it does not exist.
    Binary files are read too, as text with replacements: a key inside one
    is still a key."""
    target = Path(repo) / path
    if target.is_symlink() or not target.is_file():
        return None
    try:
        return target.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return None


def print_hits(repo, kind, hits, cfg, regex=None):
    """Findings attributed with git blame. Only the own or uncommitted lines
    count (returns True). With a regex, they are credentials: never shown."""
    own = others = shown = 0
    for path, lineno, text in hits:
        if regex is not None:
            if is_placeholder(text) or is_truncated(text, regex):
                continue
            text = "[possible credential, content hidden]"
        owner = line_owner(repo, path, lineno, cfg)
        mine = owner in ("yours", "uncommitted")
        if mine:
            own += 1
        else:
            others += 1
        if shown >= MAX_SHOWN:
            continue
        if mine:
            info("  %s | %s:%d [%s]: %s" % (kind, path, lineno, owner, text[:150]))
        else:
            info("  (for information) %s | %s:%d [by %s]: %s" % (kind, path, lineno, owner, text[:120]))
        shown += 1
    if own + others > shown:
        info("  %s | ... and %d more" % (kind, own + others - shown))
    return own > 0


def checks_of(root, repo):
    """What the content and the paths of the repo are checked for, by its
    profile. A malformed profiles list fails closed."""
    try:
        return checks_for_child(root, repo)
    except ValueError as error:
        raise ItmError(str(error))


def audit_content(root, repo, policy, cfg):
    found = False
    paths = repo_paths(repo)
    checks = checks_of(root, repo)

    info("Paths")
    if classify_paths(repo, policy.scan_paths(paths, checks), cfg):
        found = True

    leak = ((policy.leak_phrases if checks.leak_phrases else [])
            + (policy.root_paths if checks.root_path else []))
    hits = {"leak": [], "secret": []}
    for path in paths:
        if is_exempt(path):
            continue
        text = read_file(repo, path)
        if text is None:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            lower = line.lower()
            hit = (path, number, line)
            if any(p in lower for p in leak):
                hits["leak"].append(hit)
            if checks.secrets and policy.secret_regex.search(line):
                hits["secret"].append(hit)

    info("Content")
    found = print_hits(repo, "work folder leak", hits["leak"], cfg) or found
    found = print_hits(repo, "credential", hits["secret"], cfg, regex=policy.secret_regex) or found
    return found


def audit_history(root, repo, policy, cfg):
    found = False
    info("Paths in the history")
    historic = git.out(["-C", repo, "-c", "core.quotePath=false", "log", "--all", "--format=", "--name-only",
                        "--diff-filter=AR"])
    if historic is None:
        raise ItmError("The history of %s could not be read." % repo)
    checks = checks_of(root, repo)
    if classify_paths(repo, policy.scan_paths(historic.splitlines(), checks), cfg):
        found = True

    info("Messages, tags, notes and content in the history")
    # Messages, tags and notes with every check; the content, without what the
    # profile of the repo allows.
    messages = Sample()
    messages.add_messages(git.out(["-C", repo, "log", "--all", "--format=ITMMSG %H%n%B"]) or "")
    for tag in (git.out(["-C", repo, "for-each-ref", "refs/tags", "--format=%(refname:short)"]) or "").splitlines():
        contents = git.out(["-C", repo, "for-each-ref", "refs/tags/" + tag, "--format=%(contents)"]) or ""
        messages.add_text(contents, "tag " + tag)
    for line in (git.out(["-C", repo, "notes", "list"]) or "").splitlines():
        parts = line.split()
        if len(parts) == 2:
            messages.add_text(git.out(["-C", repo, "notes", "show", parts[1]]) or "", "note of " + parts[1][:10])
    diff = git.out(["-C", repo, "-c", "core.quotePath=false", "log", "--all", "-p", "--text", "--no-color",
                    "--no-ext-diff", "--no-textconv", "-U0", "--src-prefix=a/", "--dst-prefix=b/",
                    "--diff-filter=ACMR", "--format=ITMCOMMIT %H"])
    if diff is None:
        raise ItmError("The content of the history of %s could not be read." % repo)
    content = Sample()
    content.add_diff(diff)

    full = Policy(root, max_shown=10 ** 9)
    shown = 0
    for finding in full.scan(messages, Checks()) + full.scan(content, checks):
        # In the history a finding is own if the commit is of the configured
        # identity; the rest is reported apart.
        match = re.search(r"\b([0-9a-f]{10})\b", finding)
        author = git.out(["-C", repo, "log", "-1", "--format=%ae", match.group(1)]) if match else ""
        if not author or email_matches(author, cfg.git_email):
            line, found = finding, True
        else:
            line = "  (for information) %s [by %s]" % (finding.strip(), author)
        if shown < MAX_SHOWN * 4:
            info(line)
            shown += 1
    return found


def execute(args):
    root = config.require_root()
    cfg = config.load(root)
    targets = list(list_repos(root)) if args.all else []
    targets += [resolve_target(root, arg) for arg in args.repos]
    if not targets:
        raise ItmError("Give at least one repo, or --all. See --help.")

    policy = Policy(root, max_shown=MAX_SHOWN)
    findings = False
    for repo in targets:
        info("== %s" % display_name(root, repo))
        findings = audit_content(root, repo, policy, cfg) or findings
        if args.history:
            findings = audit_history(root, repo, policy, cfg) or findings
        info("")
    if findings:
        info("There are findings to review: confirm each one before acting.")
        return 1
    info("No findings.")
    return 0
