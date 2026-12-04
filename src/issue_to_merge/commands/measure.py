"""Measure the page load of a published site: when it appears for whoever
visits it and how much data it downloads, on desktop and on mobile, the first
visit and the second.

  itm measure <url> [--widths 1440,390] [--rounds 3] [--appears <selector>]
                    [--compare <earlier measurement>] [--timeout S] [--playwright <folder>]

Examples:
  itm measure https://example.com/ --appears main
  itm measure https://example.com/ --compare .itm/outputs/measure-example.com-20260101-101500

Time first, bytes second: what a visitor notices is when the site appears,
not how much it weighs. So the first column is "appears":

  - with --appears <selector>, the first time that element is in view (not
    hidden, opaque and inside the screen);
  - without --appears, the largest contentful paint (LCP) of the page.

For each width (1440 is desktop; 390, a touch phone) and each round (3 by
default) it opens a new browser context, with nothing stored, and visits the
page twice: the first visit and the second, with what the first one stored.
For each visit it records: when it appears, the first contentful paint, the
load event, how many requests, how many MB transferred, how many came from
what was stored, the last request and each request (without the query of the
URL), to see the slowest and the heaviest ones.

On screen there is one line per width and visit with the median of the rounds
(and the range of "appears"). In a folder of .itm/outputs/ of the work folder
it leaves: measurement.json (each round and the medians: what --compare
reads), summary.md (what was on screen, with the slowest and heaviest
requests of the middle round), a screenshot per width and visit of the last
round, and measure.log. The last 10 folders are kept: copy elsewhere a
"before" measurement you want to keep.

--compare <folder or measurement.json> adds the before/after table, in
Markdown, ready to paste into the journal (it also stays in comparison.md).

Public sites only. The URL is http:// or https://, without user or password,
and its name has to resolve only to public Internet addresses. Besides, the
browser goes out through a proxy of its own that, on each connection,
resolves the name again and connects only to a public address: a redirect, a
request of the page or a name that points to this machine or to the home
network is refused, and counted in the "blocked" line. What runs on this
machine is for itm local.

The numbers are from this machine and its network: they compare before and
after in the same conditions, not the time of any visitor. The browser does
not use HTTP/3 (it goes through the proxy).

It needs node and an installed Playwright with its Chromium: the first
repos/<repo>/node_modules/playwright or repos/<repo>/<folder>/node_modules/
playwright, or --playwright <folder of the package>. That package runs on
this machine, outside the proxy, as when you run that repo's own tests: use
one from a repo you trust. Exits with 0 if every
visit loaded, 1 if one failed or did not appear.
"""
import json
import os
import shutil
import statistics
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .. import config, proxy
from ..base import ItmError, info
from ..repos import repos_dir

SCRIPT = Path(__file__).resolve().parents[1] / "measure.mjs"
WIDTHS = {1440: (1440, 900, False), 390: (390, 844, True)}
ROUNDS = 3
TIMEOUT = 45
LIST = 5
KEEP = 10


def configure(parser):
    parser.add_argument("url", help="https://... of a public site")
    parser.add_argument("--widths", default="1440,390",
                        help="widths in px, separated by commas (default 1440,390; under 600 is measured as a phone)")
    parser.add_argument("--rounds", type=int, default=ROUNDS, help="rounds per width (default %d)" % ROUNDS)
    parser.add_argument("--appears", metavar="SELECTOR", help="the element whose appearing is measured; without it, "
                                                              "the LCP")
    parser.add_argument("--compare", metavar="EARLIER", help="folder or measurement.json of an earlier measurement")
    parser.add_argument("--timeout", type=int, default=TIMEOUT,
                        help="limit of each visit, in seconds (default %d)" % TIMEOUT)
    parser.add_argument("--playwright", metavar="FOLDER", help="the folder of the playwright package "
                                                              "(node_modules/playwright)")


def check_url(url, resolver=proxy.resolve, public=proxy.is_public):
    """The URL rebuilt from what was checked, or ItmError: http(s), without
    user or password, ASCII only, and a name that resolves only to public
    addresses."""
    if not url or "\\" in url or any(ord(c) < 33 or ord(c) > 126 for c in url):
        raise ItmError("The URL %r is not accepted: no spaces, no \\ and ASCII only." % url)
    parts = urlsplit(url)
    if "@" in parts.netloc:
        raise ItmError("The URL cannot carry a user or a password.")
    if parts.scheme not in ("http", "https"):
        raise ItmError("The URL has to start with http:// or https://: %r does not." % url)
    try:
        port = parts.port
    except ValueError:
        raise ItmError("The port of %r is not valid." % url)
    if port == 0:
        raise ItmError("The port of %r is not valid." % url)
    host = parts.hostname or ""
    if not host:
        raise ItmError("The URL %r has no host." % url)
    try:
        proxy.valid_addresses(host, port or (443 if parts.scheme == "https" else 80), resolver, public)
    except proxy.Refused as error:
        raise ItmError("itm measure is for public sites: %s. What runs on this machine goes with itm local." % error)
    netloc = ("[%s]" % host if ":" in host else host) + ("" if port is None else ":%d" % port)
    return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, parts.fragment))


def widths(text):
    result = []
    for piece in (text or "").split(","):
        piece = piece.strip().lower()
        if piece.endswith("px"):
            piece = piece[:-2]
        if not piece.isdigit() or not 240 <= int(piece) <= 3840:
            raise ItmError("--widths takes numbers from 240 to 3840, separated by commas: %r does not fit." % text)
        n = int(piece)
        result.append(list(WIDTHS.get(n, (n, 900 if n >= 600 else 844, n < 600))))
    return result


def find_playwright(root, given=None):
    if given:
        folder = Path(given).resolve()
        if not (folder / "package.json").is_file():
            raise ItmError("%s is not the folder of the playwright package (it has no package.json)." % given)
        return folder
    base = repos_dir(root)
    repos = sorted(p for p in base.glob("*") if p.is_dir() and not p.name.startswith(".")) if base.is_dir() else []
    for repo in repos:
        candidates = [repo / "node_modules" / "playwright"]
        candidates += [sub / "node_modules" / "playwright" for sub in sorted(repo.iterdir())
                       if sub.is_dir() and not sub.name.startswith(".") and sub.name != "node_modules"]
        for candidate in candidates:
            if (candidate / "package.json").is_file():
                return candidate
    raise ItmError("There is no Playwright in any repo (repos/<repo>/node_modules or repos/<repo>/<folder>/"
                   "node_modules): install it in the repo that brings it, or give --playwright <folder>.")


def new_output_folder(root, name):
    """A new folder in .itm/outputs/ of the work folder, keeping the last KEEP
    of the measure ones."""
    base = root / config.STATE_DIR / "outputs"
    base.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = base / ("%s-%s" % (name, stamp))
    n = 1
    while folder.exists():
        n += 1
        folder = base / ("%s-%s-%d" % (name, stamp, n))
    folder.mkdir()
    old = sorted((p for p in base.glob("measure-*") if p.is_dir() and p != folder), key=lambda p: p.stat().st_mtime)
    for stale in old[:max(0, len(old) - (KEEP - 1))]:
        shutil.rmtree(str(stale), ignore_errors=True)
    return folder


def execute(args):
    root = config.require_root()
    url = check_url(args.url)
    chosen = widths(args.widths)
    if not 1 <= args.rounds <= 10:
        raise ItmError("--rounds goes from 1 to 10.")
    if not 5 <= args.timeout <= 300:
        raise ItmError("--timeout goes from 5 to 300 seconds.")
    earlier = read_measurement(args.compare) if args.compare else None
    playwright = find_playwright(root, args.playwright)
    node = shutil.which("node")
    if not node:
        raise ItmError("node was not found: itm measure drives the browser with Playwright, which runs on node.")
    folder = new_output_folder(root, "measure-" + (urlsplit(url).hostname or "site"))
    cfg = {"playwright": str(playwright), "url": url, "widths": chosen, "rounds": args.rounds,
           "appears": args.appears, "timeout": args.timeout, "folder": str(folder)}
    info("measuring %s: %s, %d round(s), appears = %s" % (url, ", ".join(str(w[0]) for w in chosen), args.rounds,
                                                           args.appears or "LCP"))
    with proxy.Proxy() as running:
        cfg["proxy"] = running.port
        (folder / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        with open(str(folder / "measure.log"), "w", encoding="utf-8") as log:
            code = _run([node, str(SCRIPT), str(folder / "config.json")], log,
                        args.timeout * 2 * args.rounds * len(chosen) + 120)
        refused = list(running.refused)
    raw = folder / "raw.json"
    if code != 0 or not raw.is_file():
        last = (folder / "measure.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()[-8:]
        raise ItmError("The browser did not finish (it exited with %s). The end of %s:\n  %s"
                       % (code, folder / "measure.log", "\n  ".join(last)))
    measurement = summarize(json.loads(raw.read_text(encoding="utf-8")), args.appears, refused)
    (folder / "measurement.json").write_text(json.dumps(measurement, ensure_ascii=False, indent=1), encoding="utf-8")
    text = lines(measurement)
    for line in text:
        info(line)
    detail = ["# %s" % measurement["url"], ""] + ["- " + l for l in text] + [""] + request_detail(measurement)
    if earlier:
        table = compare(earlier, measurement)
        info()
        for line in table:
            info(line)
        (folder / "comparison.md").write_text("\n".join(table) + "\n", encoding="utf-8")
        detail += [""] + table
    (folder / "summary.md").write_text("\n".join(detail) + "\n", encoding="utf-8")
    info("folder: %s" % folder)
    return 1 if any(row["failures"] for row in measurement["rows"]) else 0


def _run(command, log, limit):
    """The exit code of node, or "limit". In its own process group: past the
    limit, node is stopped with the Chromium it launched."""
    apart = {"start_new_session": True} if os.name != "nt" else {
        "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **apart)
    try:
        return process.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            import signal
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                process.kill()
        else:
            subprocess.call(["taskkill", "/F", "/T", "/PID", str(process.pid)], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
        process.wait()
        return "limit"


def _median(values):
    values = [v for v in values if v is not None]
    return int(statistics.median(values)) if values else None


def summarize(raw, selector, refused=()):
    """The medians per width and visit, with each round."""
    rows, keys = [], []
    for v in raw.get("visits", []):
        if (v["width"], v["visit"]) not in keys:
            keys.append((v["width"], v["visit"]))
    for width, visit in keys:
        rounds = []
        for v in raw["visits"]:
            if v["width"] != width or v["visit"] != visit:
                continue
            requests = v.get("requests") or []
            appears = v.get("appears") if selector else v.get("lcp")
            document = next((r for r in requests if r.get("type") == "Document"), None)
            error = v.get("error")
            if not error and document and (document.get("status") or 0) >= 400:
                error = "the page answered %s" % document["status"]
            if not error and document and document.get("failed"):
                error = "the page did not load (%s)" % document["failed"]
            rounds.append({
                "round": v.get("round"), "appears": appears, "fcp": v.get("fcp"), "load": v.get("load"),
                "requests": len(requests), "bytes": sum(r.get("bytes") or 0 for r in requests),
                "from_cache": sum(1 for r in requests if r.get("cache")),
                "last": max([r["end"] for r in requests if r.get("end") is not None] or [0]),
                "error": error, "detail": requests,
            })
        failures = [x["error"] or "did not appear" for x in rounds if x["error"] or x["appears"] is None]
        row = {"width": width, "visit": visit, "failures": failures, "rounds": rounds}
        for key in ("appears", "fcp", "load", "requests", "bytes", "from_cache", "last"):
            row[key] = _median([x[key] for x in rounds])
        seen = [x["appears"] for x in rounds if x["appears"] is not None]
        row["range"] = [min(seen), max(seen)] if seen else None
        rows.append(row)
    hosts = sorted({h for h, _ in refused})
    return {"url": raw.get("url"), "appears": selector or "LCP", "rows": rows,
            "blocked": {"requests": len(refused), "hosts": hosts[:20]}}


def _s(ms):
    return "-" if ms is None else "%.1f s" % (ms / 1000.0)


def _mb(b):
    return "-" if b is None else "%.1f MB" % (b / 1e6)


def lines(measurement):
    output = []
    for row in measurement["rows"]:
        span = ""
        if row["range"] and len(row["rounds"]) > 1:
            span = " (%s to %s)" % (_s(row["range"][0]).replace(" s", ""), _s(row["range"][1]))
        line = "%s %s: appears %s%s, %s requests, %s, %s from what was stored, last request %s" % (
            row["width"], row["visit"], _s(row["appears"]), span, row["requests"], _mb(row["bytes"]),
            row["from_cache"], _s(row["last"]))
        if row["failures"]:
            line += "; %d round(s) with a problem: %s" % (len(row["failures"]), row["failures"][0])
        output.append(line)
    blocked = measurement.get("blocked") or {}
    if blocked.get("requests"):
        output.append("blocked: %d request(s) to addresses that are not public (%s)"
                      % (blocked["requests"], ", ".join(blocked.get("hosts") or [])))
    return output


def request_detail(measurement):
    """Per width and visit, from the middle round: the slowest and the
    heaviest requests."""
    output = []
    for row in measurement["rows"]:
        if not row["rounds"]:
            continue
        order = sorted(row["rounds"], key=lambda x: x["appears"] if x["appears"] is not None else 10 ** 9)
        middle = order[len(order) // 2]["detail"]
        output.append("## %s %s (middle round)" % (row["width"], row["visit"]))
        output.append("The slowest (start -> end):")
        finished = [r for r in middle if r.get("end") is not None]
        for r in sorted(finished, key=lambda r: r["end"] - (r.get("start") or 0), reverse=True)[:LIST]:
            output.append("- %s -> %s, %s%s: %s" % (_s(r.get("start")), _s(r["end"]), _mb(r.get("bytes")),
                                                    " (stored)" if r.get("cache") else "", r["url"]))
        output.append("The heaviest:")
        for r in sorted(middle, key=lambda r: r.get("bytes") or 0, reverse=True)[:LIST]:
            output.append("- %s: %s" % (_mb(r.get("bytes")), r["url"]))
        output.append("")
    return output


def read_measurement(path):
    target = Path(path)
    if target.is_dir():
        target = target / "measurement.json"
    try:
        measurement = json.loads(target.read_text(encoding="utf-8"))
        for row in measurement["rows"]:
            row["width"], row["visit"], row["appears"], row["requests"], row["bytes"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ItmError("%s is not a measurement of itm measure (measurement.json is missing or unreadable)." % path)
    return measurement


def compare(before, after):
    """The before/after table, in Markdown."""
    table = ["| | before | after |", "|---|---|---|"]
    if before.get("url") != after.get("url") or before.get("appears") != after.get("appears"):
        table.insert(0, "Note: before measured %s (appears = %s) and now %s (appears = %s).\n"
                     % (before.get("url"), before.get("appears"), after.get("url"), after.get("appears")))
    earlier = {(row["width"], row["visit"]): row for row in before["rows"]}

    def cell(x):
        return "-" if x is None else "appears %s; %s requests, %s" % (_s(x["appears"]), x["requests"], _mb(x["bytes"]))

    for row in after["rows"]:
        table.append("| %s, %s visit | %s | %s |" % (row["width"], row["visit"],
                                                    cell(earlier.get((row["width"], row["visit"]))), cell(row)))
    return table
