"""A fake GitHub API on 127.0.0.1 and a test case that runs the commands of
the GitHub side against it, in process, from a disposable work folder. No
network, and a fake token that never leaves this process."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from issue_to_merge import cli
from issue_to_merge.github import GitHub

from .helpers import LocalHTTPServer, write

TOKEN = "dummy-token-for-tests"
OWNER = "octo-org"
REPO = "demo"
BASE = "/repos/%s/%s" % (OWNER, REPO)
ME = "octo-dev"
# Looks like a GitHub token to the policy; it is not one.
FAKE_SECRET = "ghp_" + "a1B2c3D4e5" * 4
HEAD = "a" * 40
MAIN_SHA = "b" * 40


class Request:
    def __init__(self, method, path, query, body, auth):
        self.method, self.path, self.query, self.body, self.auth = method, path, query, body, auth

    def json(self):
        return json.loads(self.body.decode("utf-8")) if self.body else None


class FakeGitHub:
    """An HTTP server that answers what `routes` says: (METHOD, path) ->
    (status, data) where data is JSON-able or bytes, or a callable that gets
    the Request and returns (status, data) or (status, data, headers). Every
    request is recorded."""

    def __init__(self):
        self.requests, self.routes = [], {}
        server = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                parts = urlsplit(self.path)
                request = Request(self.command, parts.path, parse_qs(parts.query), body,
                                  self.headers.get("Authorization"))
                server.requests.append(request)
                route = server.routes.get((self.command, parts.path))
                if route is None:
                    status, data, headers = 404, {"message": "Not Found"}, {}
                else:
                    answer = route(request) if callable(route) else route
                    status, data = answer[0], answer[1]
                    headers = answer[2] if len(answer) > 2 else {}
                if isinstance(data, bytes):
                    payload = data
                    headers.setdefault("Content-Type", "text/plain")
                else:
                    payload = json.dumps(data).encode("utf-8") if data is not None else b""
                    headers.setdefault("Content-Type", "application/json")
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer

            def log_message(self, *args):
                pass

        self.http = LocalHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.http.server_address[1]

    def client(self):
        return GitHub(TOKEN, api=self.url)

    def sent(self, method, path=None):
        """The requests made with that method (and path)."""
        return [r for r in self.requests if r.method == method and (path is None or r.path == path)]

    def close(self):
        self.http.shutdown()
        self.http.server_close()


class GitHubCase(unittest.TestCase):
    """A work folder with an identity and ITM_GITHUB_OWNER, the current folder
    inside it, and github.client() giving a client of the fake server."""

    def setUp(self):
        self.gh_server = FakeGitHub()
        self.addCleanup(self.gh_server.close)
        self.routes = self.gh_server.routes
        self.tmp = Path(tempfile.mkdtemp(prefix="itm-gh-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        self.root = self.tmp / "work"
        write(self.root / "itm.env", "# shared defaults\n")
        write(self.root / ".itm" / "config.env",
              "ITM_GIT_EMAIL=dev@example.invalid\nITM_GIT_NAME=Dev Example\nITM_GITHUB_OWNER=%s\n" % OWNER)
        (self.root / "repos").mkdir()
        previous = os.getcwd()
        os.chdir(str(self.root))
        self.addCleanup(os.chdir, previous)
        patcher = mock.patch("issue_to_merge.github.client", side_effect=lambda cfg: self.gh_server.client())
        patcher.start()
        self.addCleanup(patcher.stop)
        # The classifier of itm merge never asks a model in a test: by default
        # it gives the session, with a model no catalog approves (shadow).
        self.classified = []
        self.classification = None
        patcher = mock.patch("issue_to_merge.commands.merge.classify_head", side_effect=self.fake_classifier)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_classifier(self, root, full_name, num, pr, files):
        from issue_to_merge import classify
        self.classified.append((full_name, int(num), pr["head"]["sha"]))
        if self.classification is not None:
            return self.classification
        return classify.Decision(classify.SESSION, ["code"], "A fake decision.", "fake-model", classify.digest())

    def itm(self, *args, stdin=None):
        """Run the CLI in process: (code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        stdin_patch = mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin), encoding="utf-8")) \
            if stdin is not None else contextlib.ExitStack()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), stdin_patch:
            try:
                code = cli.main(list(args))
            except SystemExit as exit:
                code = exit.code
        return code, out.getvalue(), err.getvalue()

    def body_file(self, text, name="body.md"):
        path = self.tmp / name
        write(path, text)
        return str(path)

    def assertNoWrites(self):
        writes = [r for r in self.gh_server.requests if r.method != "GET"]
        self.assertEqual(writes, [], "a refused or dry-run command must not write on GitHub")
