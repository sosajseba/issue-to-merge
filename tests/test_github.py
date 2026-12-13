"""The GitHub API client against a fake server on 127.0.0.1: the token never
leaves the API's origin, answers that are not JSON are not shown, errors and
pages. No network."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from unittest import mock

from issue_to_merge import github
from issue_to_merge.base import ItmError
from issue_to_merge.github import GitHub, GitHubError

from .gitfixtures import GitCase, needs_git
from .helpers import LocalHTTPServer

TOKEN = "dummy-token-for-tests"
OK = (200, {"Content-Type": "application/json"}, b'{"ok": true}')


class FakeServer:
    """An HTTP server on a free port of 127.0.0.1 that records each request
    with its Authorization header and answers what its routes say."""

    def __init__(self):
        self.requests, self.routes = [], {}
        server = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                server.requests.append((self.command, self.path, self.headers.get("Authorization"), body))
                code, headers, payload = server.routes.get(self.path, (404, {}, b'{"message": "Not Found"}'))
                self.send_response(code)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        self.http = LocalHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def url(self, path, host="127.0.0.1"):
        return "http://%s:%d%s" % (host, self.port, path)

    def auth(self, path):
        return [a for _, p, a, _ in self.requests if p == path]

    def close(self):
        self.http.shutdown()
        self.http.server_close()


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.api, self.other = FakeServer(), FakeServer()
        self.addCleanup(self.api.close)
        self.addCleanup(self.other.close)
        self.gh = GitHub(TOKEN, api=self.api.url(""))

    def test_a_redirect_to_the_same_origin_keeps_the_token(self):
        self.api.routes.update({"/same": (302, {"Location": self.api.url("/target")}, b""), "/target": OK})
        self.assertEqual(self.gh.get("same"), {"ok": True})
        self.assertEqual(self.api.auth("/target"), ["Bearer " + TOKEN])

    def test_a_redirect_to_another_port_drops_the_token(self):
        self.api.routes["/away"] = (302, {"Location": self.other.url("/target")}, b"")
        self.other.routes["/target"] = OK
        self.assertEqual(self.gh.get("away"), {"ok": True})
        self.assertEqual(self.other.auth("/target"), [None])

    def test_a_redirect_to_another_host_drops_the_token(self):
        self.api.routes["/host"] = (302, {"Location": self.api.url("/target-host", host="localhost")}, b"")
        self.api.routes["/target-host"] = OK
        self.assertEqual(self.gh.get("host"), {"ok": True})
        self.assertEqual(self.api.auth("/target-host"), [None])

    def test_a_job_log_comes_from_the_signed_url_without_the_token(self):
        self.api.routes["/log"] = (302, {"Location": self.other.url("/signed?sig=abc")}, b"")
        self.other.routes["/signed?sig=abc"] = (200, {"Content-Type": "text/plain"}, b"2026-01-01 hello\n")
        self.assertIn("hello", self.gh.request("GET", "log", raw=True)[2])
        self.assertFalse(any(TOKEN in (a or "") for _, _, a, _ in self.other.requests))

    def test_an_answer_that_is_not_json_is_not_shown(self):
        self.api.routes["/text"] = (200, {"Content-Type": "text/plain"}, b"this is not json")
        with self.assertRaises(ItmError) as caught:
            self.gh.get("text")
        self.assertIn("not JSON", str(caught.exception))
        self.assertNotIn("this is not json", str(caught.exception))

    def test_a_redirected_log_asked_as_json_does_not_show_the_signed_url(self):
        self.api.routes["/log"] = (302, {"Location": self.other.url("/signed?sig=abc")}, b"")
        self.other.routes["/signed?sig=abc"] = (200, {"Content-Type": "text/plain"}, b"log line\n")
        with self.assertRaises(ItmError) as caught:
            self.gh.get("log")
        self.assertNotIn("sig=", str(caught.exception))
        self.assertNotIn("signed", str(caught.exception))

    def test_a_full_url_of_another_origin_is_refused_before_any_request(self):
        with self.assertRaises(ItmError):
            self.gh.get(self.other.url("/anything?x=1"))
        self.assertEqual(self.other.requests, [])

    def test_an_http_error_carries_github_message(self):
        self.api.routes["/bad"] = (422, {"Content-Type": "application/json"},
                                   json.dumps({"message": "Validation Failed", "errors": [{"code": "x"}]}).encode())
        with self.assertRaises(GitHubError) as caught:
            self.gh.post("bad", {"a": 1})
        self.assertEqual(caught.exception.status, 422)
        self.assertIn("Validation Failed", str(caught.exception))
        method, _, auth, body = self.api.requests[-1]
        self.assertEqual((method, auth, json.loads(body.decode())), ("POST", "Bearer " + TOKEN, {"a": 1}))

    def test_no_connection_is_a_github_error_with_status_zero(self):
        port = self.other.port
        self.other.close()
        gh = GitHub(TOKEN, api="http://127.0.0.1:%d" % port)
        with self.assertRaises(GitHubError) as caught:
            gh.get("x")
        self.assertEqual(caught.exception.status, 0)

    def test_paginate_follows_next_links_and_unwraps_listings(self):
        self.api.routes["/runs?per_page=100"] = (
            200, {"Content-Type": "application/json", "Link": '<%s>; rel="next"' % self.api.url("/runs?page=2")},
            json.dumps({"total_count": 3, "workflow_runs": [1, 2]}).encode())
        self.api.routes["/runs?page=2"] = (200, {"Content-Type": "application/json"},
                                           json.dumps({"total_count": 3, "workflow_runs": [3]}).encode())
        self.assertEqual(self.gh.paginate("runs"), [1, 2, 3])

    def test_paginate_refuses_an_object_with_two_lists(self):
        self.api.routes["/two?per_page=100"] = (200, {}, json.dumps({"a": [], "b": []}).encode())
        with self.assertRaises(ItmError):
            self.gh.paginate("two")

    def test_the_token_is_not_in_the_repr(self):
        self.assertNotIn(TOKEN, repr(self.gh))

    def test_client_reads_the_token_from_the_store(self):
        with mock.patch("issue_to_merge.credstore.read_secret", return_value=TOKEN) as read:
            gh = github.client(object())
        read.assert_called_once()
        self.assertEqual(read.call_args[0][0], "github-pat")
        self.assertEqual(gh.api, github.API)

    def test_a_stored_value_with_a_line_break_is_refused_without_showing_it(self):
        bad = "dummy-value\ninjected"
        with mock.patch("issue_to_merge.credstore.read_secret", return_value=bad):
            with self.assertRaises(ItmError) as caught:
                github.client(object())
        self.assertNotIn("dummy-value", str(caught.exception))
        with mock.patch("issue_to_merge.credstore.read_secret", return_value="  dummy-value\n"):
            self.assertEqual(github.client(object())._token, "dummy-value")

    def test_an_invalid_header_value_does_not_reach_the_message(self):
        gh = GitHub("dummy-value\r\nX-Injected: 1", api=self.api.url(""))
        with self.assertRaises(GitHubError) as caught:
            gh.get("anything")
        self.assertNotIn("dummy-value", str(caught.exception))
        self.assertEqual(self.api.requests, [])

    def test_quote(self):
        self.assertEqual(github.quote("docs/a b.md"), "docs/a%20b.md")
        self.assertEqual(github.quote("feature/x", keep_slash=False), "feature%2Fx")


@needs_git
class RemoteTest(GitCase):
    def remote(self, url):
        repo = self.root / "repos" / "demo"
        if not (repo / ".git").exists():
            self.init(repo)
            self.git("-C", repo, "remote", "add", "origin", url)
        else:
            self.git("-C", repo, "remote", "set-url", "origin", url)
        return repo

    def test_repo_slug(self):
        for url in ("git@github.com:octo-org/demo.git", "https://github.com/octo-org/demo",
                    "ssh://git@github.com/octo-org/demo.git"):
            self.assertEqual(github.repo_slug(self.remote(url)), ("octo-org", "demo"), url)
            self.assertTrue(github.is_github_remote(self.remote(url)), url)

    def test_a_remote_that_is_not_github(self):
        repo = self.remote(str(self.tmp / "remotes" / "demo.git"))
        self.assertFalse(github.is_github_remote(repo))
        self.assertFalse(github.is_github_remote(self.remote("https://example.invalid/github.com/octo-org/demo")))

    def test_without_origin_the_slug_fails(self):
        repo = self.init(self.root / "repos" / "bare-less")
        with self.assertRaises(ItmError):
            github.repo_slug(repo)


if __name__ == "__main__":
    unittest.main()
