"""See an interface change in the browser and keep the evidence, on the local
environment of a copy of a repo: bring it up if it is down, capture the page
and save what was seen.

  itm verify <repo>[@<n>] <path> [--widths a,b] [--themes a,b] [--wait-for <selector>]
             [--expected <text> ...] [--steps <file.json>] [--accessibility]
             [--timeout S] [--keep-up] [--instance N] [--playwright <folder>] [--app <VARIABLE>]

Examples:
  itm verify my-app@12 /notes --widths desktop,390 --themes light,dark
  itm verify my-app@12 / --steps steps.json --accessibility
  itm verify my-app@12 /settings --app CONSOLE

The repo must be declared in catalog/instances.tsv with the variable of the
URL of its app, and its script must have the optional verbs --up, --down and
--status (docs/instances.md). <path> goes after that URL (from --env of the
copy's instance; in the clone, of the default environment, instance 0); a
whole address is accepted only if it is that same app (scheme, host and
port).

A repo with more than one app (an app and a console, each on its port)
declares their variables separated by commas (APP,CONSOLE). --app <VARIABLE>
picks one of them, and without it the first one is captured; a variable that
is not in the row stops before anything is brought up. A whole address is
accepted if it is any of the row's apps (with --app, only that one), and it
is captured as that app. The URLs of the apps are shown as they are (local,
no user); every other value of --env stays hidden. --up, --down and --status
are per instance, not per app: they bring the whole environment up or down. The browser makes no request outside this machine (they count as
failed requests), and a page that ends up elsewhere (a redirect, a link) is
not captured: exit 2.

What is typed in a step (a password to log in) is not kept: the
configuration the browser reads is removed when it ends, and a failed step
is shown without its text. What the app prints (console, errors) goes
through the same hiding as the values of --env, on screen and in
summary.json.

What it does, in order:

  0. Before anything is brought up, the installed packages are compared with
     the lock file: in the copy and in each of its folders that has a
     package.json and a package-lock.json, every dependency of package.json
     (not the optional ones) has to be in node_modules at the version the lock
     file says. If not, it stops (exit 2) naming each package and the
     `npm ci` to run in that folder.
  1. `<script> --instance N --status`: 0 is up, and it is used as it is; 3 is
     down, and `--up` brings it up (and checks --status again). Anything else
     (half up, a port taken by another copy) stops without touching it:
     capturing there would be looking at other code.
  2. The capture, with the Playwright of the repo (node_modules/playwright of
     the copy or of one of its folders, or --playwright): for each width and
     theme, a new browser context, the page, the steps and an image.
  3. If it brought the environment up, `--down` at the end, unless --keep-up
     (also on Ctrl+C or SIGTERM). If --down does not leave it down, it exits
     with 2 even if the capture went well.

Everything goes to a folder of .itm/outputs/ (the last 10 are kept): one
image per width and theme, summary.json (the console errors and warnings, the
page errors, the failed requests, the accessibility violations) and the log
of the browser.

Steps: --steps <file.json> is a list, in order, of what is done before the
capture, each on the first element in view, with the network quiet after it:

  [{"click": "[data-testid=grid]", "capture": "grid"},
   {"type": "#name", "text": "Ana"},
   {"key": "Enter", "on": "#name"},
   {"wait": ".saved"}]

A step with "capture": "<name>" leaves another image, <width>-<theme>-<name>.png.
A "wait" goes with a selector of the new screen: one that is also in the old
one is met before it changes. Logging in is done with steps too.

--accessibility checks each image with axe (WCAG 2.1 AA), which needs
@axe-core/playwright in the repo next to playwright: a serious or critical
violation makes it fail, unless --expected names its rule or a piece of its
selector. With it and without --playwright, the Playwright is the first one
with @axe-core/playwright in the same node_modules/ (in the same order: the
copy's own, then its folders alphabetically); if none has it, the first one.

On screen goes one line: how many images, how many runs with something
unexpected and the folder; below it, what was unexpected in each run. It
exits with 0 if all went well, 1 if something was unexpected (a console
error, a page error, a failed request, a serious violation) and 2 if it
could not capture or a step could not be done. Before taking an image as
evidence, open it: the summary says what happened on the page, not that it
shows what was meant to be shown.

While it runs it holds the environment lock of that instance: another
itm verify of the same instance is refused, and one of another instance runs
at the same time. A worktree without its instance is refused.
"""
import json
import os
import re
import shutil
import signal
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .. import config, instances, locks
from ..base import ItmError, info
from ..repos import WORKTREE_NAME_RE, resolve_repo

SCRIPT = Path(__file__).resolve().parent.parent / "verify.mjs"
KEEP = 10
LOCAL_HOSTS = ("localhost", "127.0.0.1")
UP, DOWN = 0, 3
DESKTOP = ("desktop", 1440, 900, False)
MOBILE_HEIGHT = 844
THEMES = ("light", "dark")
STEP_ACTIONS = ("click", "type", "key", "wait")
CAPTURE_NAME = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
SERIOUS = ("serious", "critical")
UNEXPECTED_SHOWN = 10
MIN_EXPECTED = 4


def configure(parser):
    parser.add_argument("repo", help="a repo of repos/, or <repo>@<n> for a worktree per issue")
    parser.add_argument("path", help="the path inside the app, or a whole address of this machine")
    parser.add_argument("--widths", default="desktop",
                        help="desktop or a width in pixels (a phone), separated by commas (default: desktop)")
    parser.add_argument("--themes", default="light", help="light or dark, separated by commas (default: light)")
    parser.add_argument("--wait-for", metavar="SELECTOR", help="a CSS selector that has to be in view before capturing")
    parser.add_argument("--expected", action="append", default=[],
                        help="an error, a request or a violation with this text does not make it fail; once per text")
    parser.add_argument("--steps", metavar="FILE", help="a JSON file with what is done before capturing, in order")
    parser.add_argument("--accessibility", action="store_true",
                        help="check each image with WCAG 2.1 AA: a serious or critical violation makes it fail")
    parser.add_argument("--timeout", type=int, default=30, help="seconds of each wait of the capture (default 30)")
    parser.add_argument("--keep-up", action="store_true", help="if it brought the environment up, leave it up")
    parser.add_argument("--instance", type=instances.number,
                        help="the instance (1 to 9; without it, the copy's own, or the default one in the clone)")
    parser.add_argument("--playwright", metavar="FOLDER", help="the folder of the playwright package")
    parser.add_argument("--app", metavar="VARIABLE",
                        help="the app to capture, by the variable of its URL in catalog/instances.tsv "
                             "(default: the first one of the row)")


# --- what is asked ----------------------------------------------------------

def widths(text):
    result = []
    for part in [p.strip() for p in (text or "").split(",") if p.strip()]:
        if part == "desktop":
            result.append(list(DESKTOP))
        elif re.fullmatch(r"[0-9]{1,4}", part) and 280 <= int(part) <= 1440:
            result.append([part, int(part), MOBILE_HEIGHT, True])
        else:
            raise ItmError("%r is not a width: desktop, or a number of pixels from 280 to 1440." % part)
    if not result:
        raise ItmError("--widths needs at least one width.")
    return result


def themes(text):
    result = [p.strip() for p in (text or "").split(",") if p.strip()]
    if not result or any(t not in THEMES for t in result):
        raise ItmError("--themes takes light and dark, separated by commas.")
    return result


def read_steps(path):
    """The steps of the file, checked: a list of objects with one action
    each (click, type with text, key with an optional on, wait) and an
    optional capture name."""
    if not path:
        return []
    try:
        steps = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise ItmError("%s is not a readable JSON file: %s" % (path, error))
    if not isinstance(steps, list):
        raise ItmError("%s has to be a list of steps." % path)
    for i, step in enumerate(steps, 1):
        where = "step %d of %s" % (i, path)
        if not isinstance(step, dict):
            raise ItmError("%s is not an object." % where)
        actions = [a for a in STEP_ACTIONS if a in step]
        allowed = set(STEP_ACTIONS) | {"text", "on", "capture"}
        if len(actions) != 1 or set(step) - allowed:
            raise ItmError("%s needs exactly one of %s, and only text, on or capture besides."
                           % (where, ", ".join(STEP_ACTIONS)))
        if not all(isinstance(v, str) and v for v in step.values()):
            raise ItmError("%s has a value that is not a non-empty text." % where)
        if actions[0] == "type" and "text" not in step:
            raise ItmError("%s types without a text." % where)
        if "text" in step and actions[0] != "type":
            raise ItmError("%s has a text, which only goes with type." % where)
        if "on" in step and actions[0] != "key":
            raise ItmError("%s has on, which only goes with key." % where)
        if "capture" in step and not CAPTURE_NAME.match(step["capture"]):
            raise ItmError("%s: the capture name takes letters, digits, - and _ only." % where)
    return steps


def local(url, what):
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in LOCAL_HOSTS \
            or parts.username or parts.password:
        raise ItmError("%s is not an address of this machine (http://localhost or http://127.0.0.1, without a user): "
                       "itm verify is for the local environment." % what)
    return url


def address(path, base):
    """The address to capture: a whole address of this machine as it is, or
    the path after the base URL of the app."""
    if not base:
        raise ItmError("--env did not say the URL of the app.")
    local(base, "the URL of the app from --env")
    if path.startswith("/"):
        return base.rstrip("/") + path
    whole = urlsplit(local(path, "the address"))
    mine = urlsplit(base)
    if _origin(whole) != _origin(mine):
        raise ItmError("%s is not the app of this copy (%s://%s): capturing it would be looking at other code."
                       % (path, mine.scheme, mine.netloc))
    return path


def _origin(parts):
    return parts.scheme, (parts.hostname or "").lower(), parts.port


def hidden_values(values, declaration):
    """The values of --env to hide: all but the URLs of the row's apps that
    are local and without a user (no secret: they are shown)."""
    def shown(key, value):
        if key not in declaration.url_variables:
            return False
        try:
            local(value, key)
        except ItmError:
            return False
        return True
    return [v for k, v in values.items() if not shown(k, v)]


def pick_app(declaration, app):
    """The apps that may be captured: [app] if it is one of the row's, all of
    them without --app. ItmError if it is not in the row."""
    if app is None:
        return list(declaration.url_variables)
    if app not in declaration.url_variables:
        raise ItmError("--app %s is not an app of %s: %s declares %s." % (
            app, declaration.repo, instances.DECLARATIONS, ", ".join(declaration.url_variables)))
    return [app]


def target(path, apps, values):
    """(variable, address) to capture. A path goes after the URL of the first
    of apps; a whole address has to be one of apps (scheme, host and port),
    and is captured as that app."""
    if path.startswith("/") or len(apps) == 1:
        return apps[0], address(path, values.get(apps[0]))
    for app in apps:
        base = values.get(app)
        if not base:
            raise ItmError("--env did not say the URL of the app %s." % app)
        local(base, "the URL of the app %s from --env" % app)
    whole = urlsplit(local(path, "the address"))
    for app in apps:
        if _origin(whole) == _origin(urlsplit(values[app])):
            return app, path
    raise ItmError("%s is not an app of this copy (%s): capturing it would be looking at other code."
                   % (path, ", ".join("%s %s" % (a, values[a]) for a in apps)))


# --- the environment --------------------------------------------------------

def status(copy, declaration, n):
    proc = instances.run(copy, declaration, n, "--status")
    return proc.returncode


def decide(code):
    """"use" (up) or "up" (down: bring it up); anything else stops."""
    if code == UP:
        return "use"
    if code == DOWN:
        return "up"
    raise ItmError("The environment is neither up nor down (--status exited with %d: half up, or its port taken by "
                   "something else, such as another copy). Nothing is touched: capturing there would be looking at "
                   "other code. Check it with the repo's script." % code)


def find_playwright(copy, given=None, accessibility=False):
    """The playwright package of the copy: --playwright as given; if not, the
    first node_modules/playwright, the copy's own and then its folders in
    order. With accessibility, the first one with @axe-core/playwright in the
    same node_modules/ wins, and if none has it, the same first one."""
    if given:
        folder = Path(given).resolve()
        if not (folder / "package.json").is_file():
            raise ItmError("%s is not the folder of the playwright package (it has no package.json)." % given)
        return folder
    candidates = [copy / "node_modules" / "playwright"]
    try:
        children = sorted(copy.iterdir())
    except OSError as error:
        raise ItmError("%s cannot be read: %s" % (copy, error))
    candidates += [sub / "node_modules" / "playwright" for sub in children
                   if sub.is_dir() and not sub.name.startswith(".") and sub.name != "node_modules"]
    found = [c for c in candidates if (c / "package.json").is_file()]
    if accessibility:
        with_axe = [c for c in found if (c.parent / "@axe-core" / "playwright" / "package.json").is_file()]
        found = with_axe + found
    if found:
        return found[0]
    raise ItmError("%s has no Playwright (node_modules/playwright in the copy or in one of its folders): install "
                   "the repo's dependencies in this copy, or give --playwright <folder>." % copy.name)


def _lock_versions(lock):
    """{name: version} of the top-level packages of a package-lock.json
    (lockfile v2/v3 `packages`, or v1 `dependencies`); the optional ones and
    the linked ones are left out."""
    found = {}
    packages = lock.get("packages")
    if isinstance(packages, dict):
        for key, entry in packages.items():
            if key.startswith("node_modules/") and "/node_modules/" not in key[1:] and isinstance(entry, dict) \
                    and entry.get("version") and not entry.get("link") and not entry.get("optional"):
                found[key[len("node_modules/"):]] = entry["version"]
    elif isinstance(lock.get("dependencies"), dict):
        for key, entry in lock["dependencies"].items():
            if isinstance(entry, dict) and entry.get("version") and not entry.get("optional"):
                found[key] = entry["version"]
    return found


def _json_file(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise ItmError("%s cannot be read as JSON: %s" % (path, error))
    return data if isinstance(data, dict) else {}


def package_problems(folder):
    """What differs between the lock file of a folder and its node_modules:
    a list of texts, empty if all matches or the folder has no lock file."""
    manifest, lock = folder / "package.json", folder / "package-lock.json"
    if not manifest.is_file() or not lock.is_file():
        return []
    wanted = _json_file(manifest)
    locked = _lock_versions(_json_file(lock))
    names = set()
    for key in ("dependencies", "devDependencies"):
        if isinstance(wanted.get(key), dict):
            names.update(wanted[key])
    problems = []
    for name in sorted(names):
        if name not in locked:
            continue
        installed = folder / "node_modules" / name / "package.json"
        if not installed.is_file():
            problems.append("%s is not installed (the lock file says %s)" % (name, locked[name]))
            continue
        version = _json_file(installed).get("version")
        if version != locked[name]:
            problems.append("%s: installed %s, the lock file says %s" % (name, version, locked[name]))
    return problems


def check_packages(copy):
    """Stops, naming the package and the npm ci to run, if node_modules does
    not match package-lock.json in the copy or in one of its folders."""
    try:
        children = sorted(p for p in copy.iterdir()
                          if p.is_dir() and not p.name.startswith(".") and p.name != "node_modules")
    except OSError as error:
        raise ItmError("%s cannot be read: %s" % (copy, error))
    lines = []
    for folder in [copy] + children:
        problems = package_problems(folder)
        if problems:
            where = "." if folder == copy else folder.name
            lines.append("  in %s: run `npm ci` there" % where)
            lines += ["    " + p for p in problems[:UNEXPECTED_SHOWN]]
            if len(problems) > UNEXPECTED_SHOWN:
                lines.append("    and %d more" % (len(problems) - UNEXPECTED_SHOWN))
    if lines:
        raise ItmError("node_modules does not match package-lock.json; nothing was brought up:\n" + "\n".join(lines))


def new_output_folder(root, name):
    base = Path(root) / config.STATE_DIR / "outputs"
    base.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    prefix = "verify-%s-" % name.replace("@", "-")
    folder, n = base / (prefix + stamp), 1
    while True:
        try:
            folder.mkdir()
            break
        except FileExistsError:
            n += 1
            folder = base / ("%s%s-%d" % (prefix, stamp, n))
    # Only those of this copy: another copy's may be in use right now.
    old = sorted((p for p in base.glob(prefix + "[0-9]*") if p.is_dir() and p != folder),
                 key=lambda p: p.stat().st_mtime)
    for stale in old[:max(0, len(old) - (KEEP - 1))]:
        shutil.rmtree(str(stale), ignore_errors=True)
    return folder


# --- the result -------------------------------------------------------------

def _expected(text, expected):
    return any(e and e in text for e in expected)


def judge(summary, expected=()):
    """(exit code, [lines]) of summary.json: 2 if a run has no image or a
    step could not be done, 1 if something was unexpected, 0 otherwise."""
    if summary.get("error"):
        return 2, [summary["error"]]
    runs = summary.get("runs") or []
    if not runs:
        return 2, ["the browser left no run"]
    code, lines = 0, []
    for run in runs:
        name = "%s-%s" % (run.get("width"), run.get("theme"))
        problems = []
        if run.get("error"):
            problems.append("could not capture: %s" % run["error"])
            code = 2
        if run.get("failedStep"):
            failed = run["failedStep"]
            shown = {k: v for k, v in (failed.get("step") or {}).items() if k != "text"}
            problems.append("step %s could not be done (%s): %s" % (failed.get("index"), json.dumps(shown),
                                                                    failed.get("why")))
            code = 2
        if not run.get("images") and not run.get("error") and not run.get("failedStep"):
            problems.append("no image")
            code = 2
        unexpected = []
        unexpected += ["console %s: %s" % (c.get("type"), c.get("text")) for c in run.get("console") or []
                       if c.get("type") == "error" and not _expected(c.get("text", ""), expected)]
        unexpected += ["page error: %s" % e for e in run.get("pageErrors") or [] if not _expected(e, expected)]
        unexpected += ["request %s: %s" % (r.get("url"), r.get("why")) for r in run.get("failedRequests") or []
                       if not _expected("%s %s" % (r.get("url"), r.get("why")), expected)]
        unexpected += ["accessibility %s (%s) in %s: %s" % (v.get("rule"), v.get("impact"), v.get("image"),
                                                            ", ".join(v.get("targets") or []))
                       for v in run.get("violations") or [] if v.get("impact") in SERIOUS
                       and not _expected(" ".join([v.get("rule", "")] + list(v.get("targets") or [])), expected)]
        if unexpected and code == 0:
            code = 1
        problems += unexpected[:UNEXPECTED_SHOWN]
        if len(unexpected) > UNEXPECTED_SHOWN:
            problems.append("and %d more, in summary.json" % (len(unexpected) - UNEXPECTED_SHOWN))
        for problem in problems:
            lines.append("  %s: %s" % (name, problem))
    return code, lines


def headline(summary, code, folder):
    runs = summary.get("runs") or []
    images = sum(len(r.get("images") or []) for r in runs)
    bad = sum(1 for r in runs if r.get("error") or r.get("failedStep") or r.get("console") or r.get("pageErrors")
              or r.get("failedRequests") or r.get("violations"))
    word = {0: "ok", 1: "something unexpected", 2: "could not capture"}[code]
    return "verify: %s; %d image(s), %d run(s) with notes; folder %s" % (word, images, bad, folder)


# --- running it -------------------------------------------------------------

def _redacted(value, values):
    """summary.json with every text through instances.redact: what the app
    printed (console, errors) may carry a value of --env."""
    if isinstance(value, str):
        return instances.redact(value, values)
    if isinstance(value, list):
        return [_redacted(v, values) for v in value]
    if isinstance(value, dict):
        return {k: _redacted(v, values) for k, v in value.items()}
    return value


def execute(args):
    root = config.require_root()
    copy = resolve_repo(root, args.repo)
    name = args.repo
    m = WORKTREE_NAME_RE.match(name)
    repo = m.group("repo") if m else name
    declaration = instances.declared(root, repo)
    if not declaration.url_variable:
        raise ItmError("%s is declared without the variable of the URL of its app (third column of %s): itm verify "
                       "does not know where to look." % (repo, instances.DECLARATIONS))
    apps = pick_app(declaration, args.app)
    chosen_widths, chosen_themes = widths(args.widths), themes(args.themes)
    steps = read_steps(args.steps)
    if not 5 <= args.timeout <= 300:
        raise ItmError("--timeout goes from 5 to 300 seconds.")
    short = [e for e in args.expected if len(e.strip()) < MIN_EXPECTED]
    if short:
        raise ItmError("--expected %r is too short: it would let through what matters. Give at least %d characters "
                       "of the error, the request or the rule." % (short[0], MIN_EXPECTED))
    n = instances.choose(root, name, args.instance)
    values = instances.env(copy, name, declaration, n)
    _, url = target(args.path, apps, values)
    playwright = find_playwright(copy, args.playwright, args.accessibility)
    check_packages(copy)
    node = shutil.which("node")
    if not node:
        raise ItmError("node was not found: the capture runs with the repo's Playwright, on node.")
    lock_name = repo if not n else "%s@instance%d" % (repo, n)
    with locks.take(root, lock_name, "environment", what="another itm verify"):
        return _verify(root, copy, name, declaration, n, url, playwright, node, chosen_widths, chosen_themes, steps,
                       hidden_values(values, declaration), args)


def _bring_down(copy, declaration, n, where):
    """True if --down left it down."""
    try:
        proc = instances.run(copy, declaration, n, "--down")
        down = proc.returncode == 0 and status(copy, declaration, n) == DOWN
    except ItmError as error:
        info("environment: --down of %s could not run: %s" % (where, error))
        return False
    if down:
        info("environment: brought down (--down)")
    else:
        info("environment: --down of %s did not leave it down; check it with the repo's script --status" % where)
    return down


def _verify(root, copy, name, declaration, n, url, playwright, node, chosen_widths, chosen_themes, steps, values,
            args):
    folder = new_output_folder(root, name)
    where = "instance %d" % n if n else "the default environment"
    brought_up = decide(status(copy, declaration, n)) == "up"
    # A SIGTERM (an agent that stops itm) goes through the finally below, as
    # Ctrl+C does: what it brought up, it brings down.
    previous = None
    if os.name != "nt" and threading.current_thread() is threading.main_thread():
        def interrupted(signum, frame):
            raise KeyboardInterrupt()
        previous = signal.signal(signal.SIGTERM, interrupted)
    code = 2
    try:
        if brought_up:
            info("environment: bringing up %s of %s (--up)..." % (where, name))
            proc = instances.run(copy, declaration, n, "--up")
            log = folder / "environment.log"
            log.write_text(instances.redact((proc.stdout or b"").decode("utf-8", "replace")
                                            + (proc.stderr or b"").decode("utf-8", "replace"), values),
                           encoding="utf-8")
            if proc.returncode != 0:
                raise ItmError("--up of %s failed (exit %d). Its output: %s" % (where, proc.returncode, log))
            if status(copy, declaration, n) != UP:
                raise ItmError("--up of %s finished but --status does not say it is up. Its output: %s" % (where, log))
        else:
            info("environment: %s of %s is up; it is used as it is" % (where, name))
        code = _capture(folder, url, playwright, node, chosen_widths, chosen_themes, steps, values, args)
        return code
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
        if brought_up and not args.keep_up:
            if not _bring_down(copy, declaration, n, where) and code == 0:
                code = 2
                info("verify: the capture went well, but the environment was left up: exit 2")
                return code  # noqa: B012 - the exit code has to say it
        elif brought_up:
            info("environment: left up (--keep-up); --down with the repo's script brings it down")


def _capture(folder, url, playwright, node, chosen_widths, chosen_themes, steps, values, args):
    cfg = {"playwright": str(playwright), "url": url, "widths": chosen_widths, "themes": chosen_themes,
           "waitFor": args.wait_for, "steps": steps, "accessibility": args.accessibility,
           "timeout": args.timeout, "folder": str(folder)}
    config_file = folder / "config.json"
    # It carries the steps, a password typed to log in included: it lives only
    # while the browser runs.
    fd = os.open(str(config_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(cfg, handle)
    limit = (args.timeout * (3 + len(steps)) + 30) * len(chosen_widths) * len(chosen_themes) + 60
    try:
        with open(str(folder / "capture.log"), "w", encoding="utf-8") as log:
            from .measure import _run
            exit_code = _run([node, str(SCRIPT), str(config_file)], log, limit)
    finally:
        try:
            config_file.unlink()
        except OSError:
            pass
    capture_log = folder / "capture.log"
    capture_log.write_text(instances.redact(capture_log.read_text(encoding="utf-8", errors="replace"), values),
                           encoding="utf-8")
    summary_file = folder / "summary.json"
    if not summary_file.is_file():
        last = capture_log.read_text(encoding="utf-8").strip().splitlines()[-8:]
        info("verify: could not capture (the browser exited with %s). The end of %s:" % (exit_code, capture_log))
        for line in last:
            info("  " + line)
        return 2
    try:
        summary = json.loads(summary_file.read_text(encoding="utf-8"))
        summary = dict(_redacted(summary, values), url=url)
    except ValueError:
        info("verify: %s cannot be read." % summary_file)
        return 2
    summary_file.write_text(json.dumps(summary, indent=1), encoding="utf-8")
    code, lines = judge(summary, args.expected)
    info(headline(summary, code, folder))
    for line in lines:
        info(line)
    return code
