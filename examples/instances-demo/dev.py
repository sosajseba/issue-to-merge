"""The local environment of the demo app, with instances: several copies of
the repo (worktrees) can each have their own database and port, on the same
machine, at the same time. It meets the contract of issue-to-merge
(docs/instances.md in issue-to-merge).

  python dev.py --instance N --prepare   create the database of N and seed it
  python dev.py --instance N --env       print the variables of N
  python dev.py --instance N --remove    delete the database of N
  python dev.py --instance N --seed      apply the SQL on stdin to N
  python dev.py --instance N --up        serve the page of N in the background
  python dev.py --instance N --down      stop it
  python dev.py --instance N --status    0 if it is up, 3 if it is down, 4 if
                                         its port is taken by something else

N goes from 1 to 9; 0 is the default environment. The databases live in one
shared folder outside the repo, as the databases of a shared server would:
INSTANCES_DEMO_HOME, or instances-demo in the temporary folder of the
machine. Instance N is the file instance-N.sqlite there (default.sqlite for
0) and the port INSTANCES_DEMO_PORT (8700 by default) + 100 * N. The page
lists the notes of its database.

Standard library only.
"""
import argparse
import contextlib
import html
import http.server
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time

SCHEMA = "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL)"


def home():
    return os.environ.get("INSTANCES_DEMO_HOME") or os.path.join(tempfile.gettempdir(), "instances-demo")


def database(n):
    return os.path.join(home(), "default.sqlite" if n == 0 else "instance-%d.sqlite" % n)


def port(n):
    return int(os.environ.get("INSTANCES_DEMO_PORT") or 8700) + 100 * n


def pid_file(n):
    return os.path.join(home(), "instance-%d.pid" % n)


def answers(n):
    try:
        with socket.create_connection(("127.0.0.1", port(n)), timeout=0.5):
            return True
    except OSError:
        return False


def running_pid(n):
    try:
        with open(pid_file(n)) as handle:
            pid = int(handle.read().strip())
    except (OSError, ValueError):
        return None
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"], stdout=subprocess.PIPE,
                             universal_newlines=True).stdout
        return pid if str(pid) in out else None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    return pid


def state(n):
    """0 up (its own process answers), 3 down, 4 the port answers but it is
    not ours, or ours does not answer."""
    pid, up_now = running_pid(n), answers(n)
    if pid and up_now:
        return 0
    if not pid and not up_now:
        return 3
    return 4


class Page(http.server.BaseHTTPRequestHandler):
    instance = 0

    def do_GET(self):
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return
        with contextlib.closing(sqlite3.connect(database(self.instance))) as db:
            notes = [row[0] for row in db.execute("SELECT text FROM notes ORDER BY id")]
        items = "".join("<li>%s</li>" % html.escape(note) for note in notes)
        body = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Notes</title></head>'
                '<body><main><h1>Notes of instance %d</h1><ul id="notes">%s</ul></main></body></html>'
                % (self.instance, items)).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def serve(n):
    Page.instance = n
    http.server.HTTPServer(("127.0.0.1", port(n)), Page).serve_forever()


def up(n):
    now = state(n)
    if now == 0:
        print("instance %d is already up" % n)
        return
    if now == 4:
        sys.exit("port %d is taken by something else" % port(n))
    if not os.path.exists(database(n)):
        sys.exit("instance %d is not prepared: python dev.py --instance %d --prepare" % (n, n))
    # Detached, so that it outlives this call.
    extra = {"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
    with open(os.path.join(home(), "instance-%d.log" % n), "ab") as log:
        proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--instance", str(n), "--serve"],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log, **extra)
    with open(pid_file(n), "w") as handle:
        handle.write(str(proc.pid))
    for _ in range(100):
        if answers(n):
            print("instance %d up on port %d" % (n, port(n)))
            return
        time.sleep(0.1)
    sys.exit("instance %d did not come up" % n)


def down(n):
    pid = running_pid(n)
    if pid:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        else:
            os.kill(pid, signal.SIGTERM)
        for _ in range(50):
            if not answers(n):
                break
            time.sleep(0.1)
    try:
        os.remove(pid_file(n))
    except FileNotFoundError:
        pass
    print("instance %d down" % n)


def prepare(n):
    os.makedirs(home(), exist_ok=True)
    with contextlib.closing(sqlite3.connect(database(n))) as db, db:
        db.execute(SCHEMA)
        if not db.execute("SELECT COUNT(*) FROM notes").fetchone()[0]:
            db.execute("INSERT INTO notes (text) VALUES (?)", ("welcome to instance %d" % n,))
    print("prepared %s" % database(n))


def env(n):
    print("DEMO_INSTANCE=%d" % n)
    print("DEMO_DB=%s" % database(n))
    print("DEMO_PORT=%d" % port(n))
    print("DEMO_URL=http://127.0.0.1:%d" % port(n))


def remove(n):
    if n == 0:
        sys.exit("the default environment is not removed")
    down(n)
    try:
        os.remove(database(n))
        print("removed %s" % database(n))
    except FileNotFoundError:
        print("nothing to remove for instance %d" % n)


def seed(n):
    if not os.path.exists(database(n)):
        sys.exit("instance %d is not prepared: python dev.py --instance %d --prepare" % (n, n))
    sql = sys.stdin.read()
    with contextlib.closing(sqlite3.connect(database(n))) as db, db:
        db.executescript(sql)
    print("seeded %s" % database(n))


def main():
    parser = argparse.ArgumentParser(description="the local environment of the demo app")
    parser.add_argument("--instance", type=int, default=0, choices=range(0, 10), metavar="N")
    group = parser.add_mutually_exclusive_group(required=True)
    for verb in ("prepare", "env", "remove", "seed", "up", "down", "status", "serve"):
        group.add_argument("--" + verb, dest="verb", action="store_const", const=verb)
    args = parser.parse_args()
    if args.verb == "status":
        sys.exit(state(args.instance))
    {"prepare": prepare, "env": env, "remove": remove, "seed": seed, "up": up, "down": down,
     "serve": serve}[args.verb](args.instance)


if __name__ == "__main__":
    main()
