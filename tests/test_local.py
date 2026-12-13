"""itm local against an HTTP server on 127.0.0.1, started here: URLs that are
not this machine are refused before connecting, the request arrives with its
method, headers and body, a redirect is not followed, an error status exits
with 1, a binary body is not shown and a proxy of the environment is not
used."""
import http.server
import json
import os
import tempfile
import threading
import unittest

from issue_to_merge.base import ItmError
from issue_to_merge.commands.local import validate_url

from .helpers import LocalHTTPServer, run_itm, write


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8") if length else ""
        if self.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", "https://example.invalid/outside")
            self.end_headers()
            return
        if self.path.startswith("/missing"):
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"not here")
            return
        if self.path.startswith("/binary"):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.end_headers()
            self.wfile.write(b"\x89PNG\x00\x01")
            return
        echo = {"method": self.command, "path": self.path, "x": self.headers.get("X-Test"), "body": body}
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(json.dumps(echo, ensure_ascii=False).encode("utf-8"))

    do_GET = do_POST = do_DELETE = _answer


class ValidateUrlTest(unittest.TestCase):
    def test_accepted_and_rebuilt(self):
        for url, expected in (("http://localhost:8080/api?x=1", "http://localhost:8080/api?x=1"),
                              ("http://127.0.0.1", "http://127.0.0.1/"),
                              ("https://LOCALHOST:5001/health#frag", "https://localhost:5001/health")):
            self.assertEqual(validate_url(url), expected, url)

    def test_refused(self):
        for url in ("https://example.invalid/", "http://localhost@example.invalid/", "http://user@localhost/",
                    "http://localhost.example.invalid/", "http://127.0.0.2/", "http://[::1]/", "ftp://localhost/",
                    "http://localhost\\@example.invalid/", "http://localhost:99999/", "http://localhost:/",
                    "http://localhost:080/", "localhost:8080", "http://localhost /", "http://0x7f000001/",
                    "http://locаlhost/", ""):
            with self.assertRaises(ItmError, msg=url):
                validate_url(url)


class LocalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = LocalHTTPServer(("127.0.0.1", 0), _Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_get_with_a_header(self):
        code, out, err = run_itm("local", self.base + "/hello?a=1", "-H", "X-Test: yes")
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith("HTTP 200"))
        for part in ('"method": "GET"', '"x": "yes"', '"path": "/hello?a=1"'):
            self.assertIn(part, out)

    def test_post_with_a_body_file_in_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = os.path.join(tmp, "body.json")
            write(body, '{"name": "ñandú"}')
            code, out, err = run_itm("local", self.base + "/add", "-X", "post", "--body-file", body)
        self.assertEqual(code, 0, err)
        self.assertIn('"method": "POST"', out)
        self.assertIn("ñandú", out)

    def test_body_from_stdin(self):
        code, out, err = run_itm("local", self.base + "/echo", "-X", "DELETE", "--body-file", "-", stdin=b"x")
        self.assertEqual(code, 0, err)
        self.assertIn('"method": "DELETE"', out)
        self.assertIn('"body": "x"', out)

    def test_a_redirect_is_not_followed(self):
        code, out, _ = run_itm("local", "http://localhost:%d/redirect" % self.server.server_address[1])
        self.assertEqual(code, 0)
        self.assertIn("HTTP 302", out)
        self.assertIn("Location: https://example.invalid/outside", out)

    def test_an_error_status_exits_with_1_and_shows_the_body(self):
        code, out, _ = run_itm("local", self.base + "/missing")
        self.assertEqual(code, 1)
        self.assertIn("HTTP 404", out)
        self.assertIn("not here", out)

    def test_a_binary_body_is_not_shown(self):
        code, out, _ = run_itm("local", self.base + "/binary")
        self.assertEqual(code, 0)
        self.assertIn("body of 6 bytes", out)
        self.assertNotIn("PNG", out.split("Content-Type")[1].split("\n", 1)[1])

    def test_a_proxy_of_the_environment_is_not_used(self):
        saved = {k: os.environ.get(k) for k in ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")}
        os.environ.update(HTTP_PROXY="http://127.0.0.1:9", http_proxy="http://127.0.0.1:9", NO_PROXY="", no_proxy="")
        try:
            code, out, err = run_itm("local", self.base + "/hello")
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.assertEqual(code, 0, err)
        self.assertIn("HTTP 200", out)

    def test_refusals(self):
        code, _, err = run_itm("local", "https://example.invalid/")
        self.assertEqual(code, 1)
        self.assertIn("only reaches localhost", err)
        code, _, err = run_itm("local", "http://127.0.0.1:9/")
        self.assertEqual(code, 1)
        self.assertIn("Could not connect", err)
        code, _, err = run_itm("local", self.base + "/hello", "-H", "no colon")
        self.assertEqual(code, 1)
        self.assertIn("is not 'Name: value'", err)
        code, _, err = run_itm("local", self.base + "/hello", "--timeout", "0")
        self.assertEqual(code, 1)
        self.assertIn("--timeout", err)


if __name__ == "__main__":
    unittest.main()
