"""The demo app: notes in the database of DEMO_DB."""
import contextlib
import os
import sqlite3


def connect():
    path = os.environ.get("DEMO_DB")
    if not path:
        raise RuntimeError("DEMO_DB is not set: run the tests with the environment of an instance")
    return contextlib.closing(sqlite3.connect(path))


def add(text):
    with connect() as db, db:
        db.execute("INSERT INTO notes (text) VALUES (?)", (text,))


def all_notes():
    with connect() as db:
        return [row[0] for row in db.execute("SELECT text FROM notes ORDER BY id")]
