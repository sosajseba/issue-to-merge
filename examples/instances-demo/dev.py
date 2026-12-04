"""The local environment of the demo app, with instances: several copies of
the repo (worktrees) can each have their own database and port, on the same
machine, at the same time. It meets the contract of issue-to-merge
(docs/instances.md in issue-to-merge).

  python dev.py --instance N --prepare   create the database of N and seed it
  python dev.py --instance N --env       print the variables of N
  python dev.py --instance N --remove    delete the database of N
  python dev.py --instance N --seed      apply the SQL on stdin to N

N goes from 1 to 9; 0 is the default environment. The databases live in one
shared folder outside the repo, as the databases of a shared server would:
INSTANCES_DEMO_HOME, or instances-demo in the temporary folder of the
machine. Instance N is the file instance-N.sqlite there (default.sqlite for
0) and the port 8700 + 100 * N.

Standard library only.
"""
import argparse
import contextlib
import os
import sqlite3
import sys
import tempfile

SCHEMA = "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL)"


def home():
    return os.environ.get("INSTANCES_DEMO_HOME") or os.path.join(tempfile.gettempdir(), "instances-demo")


def database(n):
    return os.path.join(home(), "default.sqlite" if n == 0 else "instance-%d.sqlite" % n)


def port(n):
    return 8700 + 100 * n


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
    for verb in ("prepare", "env", "remove", "seed"):
        group.add_argument("--" + verb, dest="verb", action="store_const", const=verb)
    args = parser.parse_args()
    {"prepare": prepare, "env": env, "remove": remove, "seed": seed}[args.verb](args.instance)


if __name__ == "__main__":
    main()
