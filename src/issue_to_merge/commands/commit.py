"""Commit in a repo of the work folder, with its controls.

  itm commit <repo> [--stage-all] -m "<message>" [-m "<paragraph>" ...]
  itm commit <repo> [--stage-all] -F <file-with-the-message>
  itm commit <repo> [--stage-all] -F - <<'EOF' ... EOF

With "-F -" (as in git) the message comes from the standard input, in UTF-8;
if it comes empty, nothing is committed. The message policy is the same in
the three forms: the commit-msg hook applies it. As in git, -m can be
repeated: the first one is the title and each of the others a paragraph of
the body.

The real controls are the hooks (identity, work branch, content and
message), so a plain "git commit" is just as covered. This command also puts
identity and hooks back in order if they drifted (husky rewrites them on
every npm install) and shows the diffstat before committing: if the line
count does not match what was touched, it is usually line-ending noise.

It does not run while itm mutate is mutating that repo or worktree (the
shared lock of .itm/locks/): the mutated file could end up in the commit.

If what is committed has .go files, gofmt -l runs first on their staged
content (what goes into the commit, not what is on disk) and it stops with
the list of the ones that are not formatted: the CI of a Go repo refuses
them and it costs another commit and another round. Without gofmt on the
PATH it warns and goes on: it is not a security control.

In an autopilot session (ITM_AUTOPILOT_SESSION), the message also gets the
trailer Autopilot-Session: <repo>@<n> (git commit --trailer), without
changing the identity: it tells a commit of those sessions apart from one of
a session a person directed. Outside them, the message stays as it came.
"""
import shutil
import subprocess
from pathlib import Path

from .. import config, locks, session
from .. import gitutil as git
from ..base import ItmError, info, read_text, warn
from ..repos import display_name, ensure_repo_config, require_work_branch, resolve_repo


def configure(parser):
    parser.add_argument("repo")
    parser.add_argument("--stage-all", action="store_true", help="stage every change before committing")
    message = parser.add_mutually_exclusive_group(required=True)
    message.add_argument("-m", "--message", dest="messages", action="append",
                         help="the commit message; repeated, each one is a paragraph (as in git)")
    message.add_argument("-F", "--file", dest="file", help='a file with the message; "-" reads the standard input')


def execute(args):
    session.require_repo(args.repo, "itm commit")
    root = config.require_root()
    cfg = config.load(root)
    if args.file == "-":
        args.messages, args.file = [read_text("-", "the commit message")], None
    elif args.file and not Path(args.file).is_file():
        raise ItmError("%s does not exist." % args.file)
    repo = resolve_repo(root, args.repo)
    name = display_name(root, repo)
    if locks.held(root, name, "mutate") is not None:
        raise ItmError(locks.message(root, name, "itm commit", "mutate",
                                     reason="the mutated file could end up in the commit"))
    ensure_repo_config(root, repo, cfg)
    require_work_branch(repo)

    if args.stage_all:
        git.must(["-C", repo, "add", "-A"])
    staged = git.run(["-C", repo, "diff", "--cached", "--quiet", "--exit-code"])
    if staged.returncode == 0:
        raise ItmError("There are no staged changes in %s." % name)
    if staged.returncode != 1:
        raise ItmError("The staged changes of %s could not be read." % name)
    check_gofmt(repo)

    info("Changes to commit in %s:" % name)
    git.passthrough(["-C", repo, "diff", "--cached", "--stat"])
    info("")
    mark = session.trailer()
    extra = ["--trailer", mark] if mark else []
    if args.file:
        return git.passthrough(["-C", repo, "commit", "-F", str(Path(args.file).resolve())] + extra)
    return git.passthrough(["-C", repo, "commit"] + [a for m in args.messages for a in ("-m", m)] + extra)


def go_files(repo):
    """The .go files the commit adds or changes (deleted ones are not
    formatted)."""
    listing = git.must(["-C", repo, "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR"])
    return [path for path in listing.split("\0") if path.endswith(".go")]


def check_gofmt(repo, gofmt=None):
    """Stop if a staged .go file is not formatted with gofmt. `gofmt` is the
    program to run (the tests pass a fake one); by default the PATH's."""
    paths = go_files(repo)
    if not paths:
        return
    gofmt = gofmt or shutil.which("gofmt")
    if not gofmt:
        warn("gofmt is not installed: the format of %d .go file(s) is not checked." % len(paths))
        return
    bad = []
    for path in paths:
        content = subprocess.run(["git", "-C", str(repo), "show", ":" + path], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        if content.returncode != 0:
            raise ItmError("%s could not be read from the index." % path)
        result = subprocess.run([gofmt, "-l"], input=content.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode != 0:
            error = result.stderr.decode("utf-8", "replace").strip().splitlines()
            bad.append("%s (gofmt could not read it: %s)" % (path, error[0] if error else "no detail"))
        elif result.stdout.strip():
            bad.append(path)
    if bad:
        raise ItmError("There are .go files that are not formatted (the CI refuses them):\n%s\n"
                       "Run gofmt -w on each one, stage it again and commit." % "\n".join("  " + b for b in bad))
