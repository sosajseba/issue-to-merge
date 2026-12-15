"""The demo of the README, recorded from the real tool.

  python docs/demo/demo.py [--out docs/demo/circuit.svg] [--transcript]

It runs the circuit with the real `itm` commands in a disposable work folder:
a work branch, a commit that the hooks refuse (a token pasted by mistake),
the commit fixed, the push with its pull request, a merge refused because the
CI has not finished, the CI and the merge. git talks to a bare repository in
the same temporary folder (origin still reads as GitHub, through git's
`insteadOf`), and the GitHub API is the fake one of the tests, on 127.0.0.1:
no network, no token, nothing outside the temporary folder.

What the commands print, git and hooks included, is what the animated SVG
shows; only the temporary folder is written as `~/work`. The dates of the
commits are fixed, so the same version of the tool draws the same SVG:
tests/test_demo.py checks that the one in the repository is up to date.
"""
import argparse
import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for path in (ROOT, ROOT / "src"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from issue_to_merge import cli  # noqa: E402
from issue_to_merge.hooks import write_hooks  # noqa: E402
from issue_to_merge.repos import install_hooks  # noqa: E402
from tests.fakegithub import BASE, ME, OWNER, REPO, FakeGitHub  # noqa: E402

SVG = HERE / "circuit.svg"
ISSUE, PR = 7, 8
BRANCH = "feature/7-retry-on-timeout"
GITHUB_URL = "https://github.com/%s/%s.git" % (OWNER, REPO)
DATE = "2026-01-15T10:00:00Z"
JOBS = ["ubuntu-latest / Python 3.8", "ubuntu-latest / Python 3.x",
        "windows-latest / Python 3.8", "windows-latest / Python 3.x"]
WORKFLOW = ".github/workflows/test.yml"

APP_BEFORE = '''import urllib.request


def upload(url, data):
    return urllib.request.urlopen(url, data, timeout=10)
'''

# Looks like a GitHub token to the policy; it is not one, and it is built
# here so that this file does not carry one.
FAKE_TOKEN = "ghp_" + "Zx81Qw7Rt2" * 4

APP_WITH_TOKEN = '''import socket
import urllib.request

TOKEN = "%s"


def upload(url, data, attempts=3):
    for attempt in range(attempts):
        try:
            return urllib.request.urlopen(url, data, timeout=10)
        except socket.timeout:
            if attempt == attempts - 1:
                raise
''' % FAKE_TOKEN

APP_FIXED = APP_WITH_TOKEN.replace('TOKEN = "%s"' % FAKE_TOKEN, 'TOKEN = os.environ["UPLOAD_TOKEN"]').replace(
    "import socket\n", "import os\nimport socket\n")

# Machine variables that would change what git does.
_DROP = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_DIR",
         "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "EMAIL", "GIT_SEQUENCE_EDITOR", "GIT_EDITOR")


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


class Demo:
    """The work folder, the remote and the fake GitHub, and the steps."""

    def __init__(self, tmp):
        self.tmp = tmp
        self.root = tmp / "work"
        self.remote = tmp / "remotes" / "demo.git"
        self.repo = self.root / "repos" / "demo"
        self.steps = []  # (kind, text): "command", "note" or "output"
        self.codes = []  # exit code of each command, in order
        self.pr = None
        self.runs = []
        self.api = FakeGitHub()

    # --- setup ---------------------------------------------------------------

    def git(self, *args):
        subprocess.run(["git"] + [str(a) for a in args], check=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def set_up(self):
        gitconfig = self.tmp / "gitconfig"
        # origin reads as GitHub, and git fetches and pushes to the bare repository.
        write(gitconfig, '[url "%s"]\n\tinsteadOf = %s\n' % (self.remote.as_posix(), GITHUB_URL))
        write(self.root / "itm.env", "# shared defaults\n")
        write(self.root / ".itm" / "config.env",
              "ITM_GIT_EMAIL=dev@example.invalid\nITM_GIT_NAME=Dev Example\nITM_GIT_PROTOCOL=https\n"
              "ITM_GITHUB_OWNER=%s\n" % OWNER)
        (self.root / "repos").mkdir(parents=True)
        write_hooks(self.root)
        self.git("init", "-q", "--bare", "-b", "main", self.remote)
        self.git("init", "-q", "-b", "main", self.repo)
        for key, value in (("core.autocrlf", "false"), ("user.email", "dev@example.invalid"),
                           ("user.name", "Dev Example")):
            self.git("-C", self.repo, "config", key, value)
        self.git("-C", self.repo, "remote", "add", "origin", GITHUB_URL)
        write(self.repo / "README.md", "# demo\n")
        write(self.repo / "src" / "app.py", APP_BEFORE)
        self.git("-C", self.repo, "add", "-A")
        self.git("-C", self.repo, "commit", "-q", "--no-verify", "-m", "chore: first version")
        self.git("-C", self.repo, "push", "-q", "--no-verify", "-u", "origin", "main")
        install_hooks(self.root, self.repo)
        self.routes()

    def routes(self):
        r = self.api.routes
        r[("GET", BASE)] = (200, {"default_branch": "main", "full_name": "%s/%s" % (OWNER, REPO),
                                  "allow_merge_commit": True, "delete_branch_on_merge": True})
        r[("GET", "/user")] = (200, {"login": ME})
        r[("GET", BASE + "/pulls")] = (200, [])
        r[("POST", BASE + "/pulls")] = self.open_pr
        r[("GET", BASE + "/pulls/%d" % PR)] = lambda q: (200, self.pr)
        r[("GET", BASE + "/pulls/%d/files" % PR)] = (200, [{"filename": "src/app.py", "status": "modified",
                                                             "patch": "@@ -1 +1 @@\n-x = 1\n+x = 2"}])
        r[("GET", BASE + "/actions/workflows")] = (200, {"total_count": 1, "workflows": [
            {"id": 1, "name": "test", "path": WORKFLOW, "state": "active"}]})
        r[("GET", BASE + "/contents/" + WORKFLOW)] = (200, b"name: test\non:\n  pull_request:\n")
        r[("GET", BASE + "/actions/runs")] = lambda q: (200, {"total_count": len(self.runs),
                                                              "workflow_runs": self.runs})
        r[("GET", BASE + "/actions/runs/50/jobs")] = lambda q: (200, {"total_count": 4, "jobs": [
            {"id": 60 + i, "name": name, "status": self.runs[0]["status"],
             "conclusion": self.runs[0]["conclusion"]} for i, name in enumerate(JOBS)]})
        r[("PUT", BASE + "/pulls/%d/merge" % PR)] = self.merge_pr

    def open_pr(self, request):
        body = request.json()
        head = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], stdout=subprocess.PIPE,
                              universal_newlines=True, check=True).stdout.strip()
        self.pr = {"number": PR, "title": body["title"], "state": "open", "draft": False, "user": {"login": ME},
                   "head": {"sha": head, "ref": body["head"], "repo": {"full_name": "%s/%s" % (OWNER, REPO)}},
                   "base": {"ref": body["base"]}, "changed_files": 1, "mergeable": True, "merged": False,
                   "html_url": "https://github.com/%s/%s/pull/%d" % (OWNER, REPO, PR)}
        self.api.routes[("GET", BASE + "/compare/main...%s" % head)] = (200, {"behind_by": 0})
        self.runs = [{"id": 50, "workflow_id": 1, "name": "test", "event": "pull_request", "head_sha": head,
                      "status": "in_progress", "conclusion": None, "run_attempt": 1, "run_number": 31}]
        return 201, self.pr

    def merge_pr(self, request):
        sha = "9f3c2a1b7d4e" + "5" * 28
        self.pr = dict(self.pr, merged=True, state="closed", merge_commit_sha=sha)
        return 200, {"merged": True, "sha": sha}

    # --- the steps -----------------------------------------------------------

    def note(self, text):
        self.steps.append(("note", "# " + text))

    def itm(self, *args):
        """Run `itm <args>` in this process, with what it prints and what git
        and the hooks print, in order."""
        shown = ["itm"] + [('"%s"' % a) if " " in a else a for a in args]
        self.steps.append(("command", " ".join(shown)))
        out = self.tmp / "out.txt"
        fd = os.open(str(out), os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
        sys.stdout.flush()
        sys.stderr.flush()
        saved = os.dup(1), os.dup(2)
        try:
            os.dup2(fd, 1)
            os.dup2(fd, 2)
            with open(str(out), "a", encoding="utf-8", buffering=1) as stream, \
                    contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
                try:
                    code = cli.main(list(args))
                except SystemExit as stop:
                    code = stop.code
        finally:
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
            for f in saved + (fd,):
                os.close(f)
        self.codes.append(code)
        with open(str(out), encoding="utf-8", errors="replace") as f:
            text = f.read()
        for line in self.clean(text).splitlines():
            self.steps.append(("output", line))

    def clean(self, text):
        text = text.replace("\r\n", "\n")
        for path in (self.remote, self.tmp / "work", self.tmp):
            for form in (str(path), path.as_posix()):
                text = text.replace(form, GITHUB_URL if path == self.remote else "~/work")
        return text.rstrip("\n")

    def run(self):
        self.itm("branch", "demo", "--branch", BRANCH, "--task", "retry the upload on a timeout")
        self.note("the agent writes the retry, and pastes a token into the code by mistake")
        write(self.repo / "src" / "app.py", APP_WITH_TOKEN)
        self.itm("commit", "demo", "--stage-all", "-m", "feat: retry the upload on a timeout")
        self.note("refused, and the token was not shown. The code reads it from the environment now")
        write(self.repo / "src" / "app.py", APP_FIXED)
        self.itm("commit", "demo", "--stage-all", "-m", "feat: retry the upload on a timeout")
        self.itm("push", "demo", "--pr", "--title", "Retry the upload on a timeout", "--body", "Closes #%d" % ISSUE)
        self.itm("merge", "demo", str(PR))
        self.note("the CI is still running: no merge. A few minutes later")
        self.runs[0].update(status="completed", conclusion="success")
        self.itm("ci", "demo", str(PR))
        self.itm("merge", "demo", str(PR))


def _classifier(root, full_name, num, pr, files):
    """The classifier of itm merge, without a model: what it would answer for
    this pull request. No catalog/classify.tsv approves it: it is shadow."""
    from issue_to_merge import classify
    return classify.Decision(classify.SESSION, ["retry"], "It retries the upload after a timeout; what it sends "
                             "does not change.", "the-medium-model", "0123456789abcdef")


def record():
    """The steps of the demo and the exit code of each command."""
    tmp = Path(tempfile.mkdtemp(prefix="itm-demo-")).resolve()
    env = {k: v for k, v in os.environ.items() if k not in _DROP}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(tmp / "gitconfig"),
                "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true", "GIT_AUTHOR_DATE": DATE,
                "GIT_COMMITTER_DATE": DATE})
    previous = os.getcwd()
    demo = Demo(tmp)
    try:
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("issue_to_merge.github.client", side_effect=lambda cfg: demo.api.client()), \
                mock.patch("issue_to_merge.commands.merge.classify_head", side_effect=_classifier):
            demo.set_up()
            os.chdir(str(demo.root))
            demo.run()
    finally:
        os.chdir(previous)
        demo.api.close()
        shutil.rmtree(str(tmp), onerror=_writable)
    return demo.steps, demo.codes


def _writable(func, path, _):
    os.chmod(path, 0o700)
    func(path)


# --- the animated SVG -----------------------------------------------------------

WIDTH, COLS, VISIBLE = 900, 104, 24
FONT, LINE, CHAR, PAD, TOP = 13, 18, 7.8, 18, 44
HEIGHT = TOP + VISIBLE * LINE + PAD
COLORS = {"text": "#c9d1d9", "dim": "#8b949e", "note": "#d2a8ff", "prompt": "#3fb950", "command": "#f0f6fc",
          "bad": "#ff7b72", "good": "#56d364"}
BAD = ("[NO]", "refused", "Not merged", "Error", "rejected")
GOOD = ("[OK]", "merged into", "opened against", "success")


def wrap(text):
    lines = []
    while len(text) > COLS:
        cut = text.rfind(" ", 0, COLS)
        cut = cut if cut > COLS // 2 else COLS
        lines.append(text[:cut])
        text = "  " + text[cut:].lstrip(" ")
    return lines + [text]


def color(kind, text):
    if kind == "note":
        return COLORS["note"]
    if kind == "command":
        return COLORS["command"]
    if any(word in text for word in BAD):
        return COLORS["bad"]
    if any(word in text for word in GOOD):
        return COLORS["good"]
    return COLORS["text"]


def timeline(steps):
    """[(kind, text, shown_at, typed_until)] and the total duration."""
    rows, t = [], 1.0
    for index, (kind, text) in enumerate(steps):
        if kind == "command":
            typing = min(1.6, 0.035 * len(text))
            rows.append((kind, text, t, t + typing))
            t += typing + 0.5
        elif kind == "note":
            rows.append((kind, text, t, t))
            t += 1.6
        else:
            for part in wrap(text):
                rows.append((kind, part, t, t))
                t += 0.06
            following = steps[index + 1][0] if index + 1 < len(steps) else None
            if following != "output":
                bad = any(any(word in s for word in BAD) for k, s in steps[max(0, index - 3):index + 1])
                t += 2.8 if bad else 1.6
    return rows, t + 3.0


def keytimes(points, total):
    return ";".join("%.4f" % (p / total) for p in points)


def render(steps):
    rows, total = timeline(steps)
    dur = "%.2fs" % total
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
           'role="img" aria-label="itm demo: work branch, a commit refused by the hooks, the pull request, '
           'a merge refused while the CI runs, and the merge">' % (WIDTH, HEIGHT, WIDTH, HEIGHT),
           '<title>itm: from a work branch to a guarded merge</title>',
           '<defs><clipPath id="screen"><rect x="0" y="%d" width="%d" height="%d"/></clipPath>'
           % (TOP - 6, WIDTH, HEIGHT - TOP), ]
    for i, (kind, text, start, end) in enumerate(rows):
        if kind == "command":
            full = (len(text) + 2) * CHAR + 2
            values = "0;0;%.1f;%.1f;0" % (full, full)
            out.append('<clipPath id="t%d"><rect x="%d" y="0" width="0" height="%d">'
                       '<animate attributeName="width" values="%s" keyTimes="0;%s;0.995;1" dur="%s" '
                       'repeatCount="indefinite"/></rect></clipPath>'
                       % (i, PAD, HEIGHT * 50, values, keytimes([start, end], total), dur))
    out.append('</defs>')
    out.append('<rect width="%d" height="%d" rx="10" fill="#0d1117"/>' % (WIDTH, HEIGHT))
    out.append('<rect width="%d" height="30" rx="10" fill="#161b22"/><rect y="20" width="%d" height="10" '
               'fill="#161b22"/>' % (WIDTH, WIDTH))
    for x, fill in ((18, "#ff5f56"), (38, "#ffbd2e"), (58, "#27c93f")):
        out.append('<circle cx="%d" cy="15" r="6" fill="%s"/>' % (x, fill))
    out.append('<text x="%d" y="20" fill="%s" font-family="ui-monospace,SFMono-Regular,Menlo,Consolas,monospace" '
               'font-size="12" text-anchor="middle">itm: issue to merge, with the controls in the way</text>'
               % (WIDTH // 2, COLORS["dim"]))

    # The screen scrolls up as the lines go past the visible ones.
    points, values, shown = [0.0], ["0 0"], 0
    for kind, text, start, end in rows:
        shown += 1
        offset = max(0, shown - VISIBLE) * LINE
        if offset and ("0 %d" % -offset) != values[-1]:
            points += [max(points[-1], start - 0.12), start]
            values += [values[-1], "0 %d" % -offset]
    points += [total * 0.995, total]
    values += [values[-1], "0 0"]
    out.append('<g clip-path="url(#screen)" font-family="ui-monospace,SFMono-Regular,Menlo,Consolas,monospace" '
               'font-size="%d"><g><animateTransform attributeName="transform" type="translate" values="%s" '
               'keyTimes="%s" dur="%s" repeatCount="indefinite"/>' % (FONT, ";".join(values),
                                                                    keytimes(points, total), dur))
    for i, (kind, text, start, end) in enumerate(rows):
        y = TOP + 8 + i * LINE
        show = ('<animate attributeName="opacity" values="0;1;0" keyTimes="0;%s;0.995" dur="%s" '
                'calcMode="discrete" repeatCount="indefinite"/>' % (keytimes([start], total), dur))
        if kind == "command":
            out.append('<g opacity="0" clip-path="url(#t%d)">%s<text x="%d" y="%d" xml:space="preserve">'
                       '<tspan fill="%s">$ </tspan><tspan fill="%s">%s</tspan></text></g>'
                       % (i, show, PAD, y, COLORS["prompt"], COLORS["command"], escape(text)))
        else:
            style = ' font-style="italic"' if kind == "note" else ""
            out.append('<text x="%d" y="%d" fill="%s"%s opacity="0" xml:space="preserve">%s%s</text>'
                       % (PAD, y, color(kind, text), style, show, escape(text)))
    out.append('</g></g></svg>')
    return "\n".join(out) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Record the demo of the README from the real itm.")
    parser.add_argument("--out", default=str(SVG), help="where to write the SVG (default: %(default)s)")
    parser.add_argument("--transcript", action="store_true", help="print the recorded steps too")
    args = parser.parse_args(argv)
    steps, codes = record()
    if args.transcript:
        for kind, text in steps:
            print(("$ " if kind == "command" else "") + text)
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(render(steps))
    print("exit codes: %s; written: %s" % (" ".join(str(c) for c in codes), args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
