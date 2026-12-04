"""`itm measure` without network: which addresses are public, which URLs are
accepted (with a fake resolver), the proxy (CONNECT and http, what it refuses
and what it lets through, against servers on 127.0.0.1), the summary and the
before/after table, and the command with a fake node."""
import http.server
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from issue_to_merge import proxy
from issue_to_merge.base import ItmError
from issue_to_merge.commands import measure

from .helpers import run_itm, write

NAMES = {"site.test": ["8.8.8.8"], "home.test": ["192.168.0.10"], "mixed.test": ["8.8.4.4", "127.0.0.1"],
         "8.8.8.8": ["8.8.8.8"], "127.0.0.1": ["127.0.0.1"], "2130706433": ["127.0.0.1"]}


def resolver_of(names):
    def resolver(host, port):
        if host not in names:
            raise OSError("does not exist")
        return list(names[host])
    return resolver


class AddressTest(unittest.TestCase):
    def test_inside_addresses_are_not_public(self):
        for ip in ("127.0.0.1", "127.8.8.8", "10.1.2.3", "172.16.0.1", "192.168.1.1", "100.64.0.1",
                   "169.254.169.254", "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "::", "fe80::1", "fc00::1",
                   "fd12::1", "::ffff:127.0.0.1", "::ffff:192.168.0.1", "64:ff9b::7f00:1", "2002:7f00:1::1",
                   "ff02::1", "not-an-ip", "fe80::1%eth0", "2001:0:a00:1::f7f7:f7f7", "::7f00:1",
                   "::ffff:0:7f00:1", "64:ff9b::808:808", "64:ff9b:1::1", "192.0.0.170", "198.18.0.1"):
            self.assertFalse(proxy.is_public(ip), ip)

    def test_internet_addresses_are_public(self):
        for ip in ("8.8.8.8", "1.1.1.1", "2606:4700:4700::1111", "::ffff:8.8.8.8"):
            self.assertTrue(proxy.is_public(ip), ip)

    def test_an_address_of_this_machine_is_not_public(self):
        self.assertTrue(proxy.is_this_machine("127.0.0.1"))
        self.assertFalse(proxy.is_this_machine("8.8.8.8"))
        try:
            # The address this machine goes out with (UDP, nothing is sent):
            # even in a public range, it is from here.
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 53))
                own = s.getsockname()[0]
        except OSError:
            self.skipTest("no route to tell the own address")
        self.assertTrue(proxy.is_this_machine(own))
        self.assertFalse(proxy.is_public(own))

    def test_the_browser_goes_through_the_proxy(self):
        text = measure.SCRIPT.read_text(encoding="utf-8")
        for piece in ("server: `http://127.0.0.1:${cfg.proxy}`", "bypass: '<-loopback>'",
                      "'--proxy-bypass-list=<-loopback>'",
                      "'--force-webrtc-ip-handling-policy=disable_non_proxied_udp'", "'--disable-quic'"):
            self.assertIn(piece, text)


class UrlTest(unittest.TestCase):
    def test_accepted(self):
        resolver = resolver_of(NAMES)
        for url, expected in (("https://site.test", "https://site.test/"),
                              ("http://SITE.test:8080/a?b=1#c", "http://site.test:8080/a?b=1#c"),
                              ("https://8.8.8.8/x", "https://8.8.8.8/x"),
                              ("https://site.test/@user", "https://site.test/@user")):
            self.assertEqual(measure.check_url(url, resolver), expected)

    def test_refused(self):
        resolver = resolver_of(NAMES)
        for url in ("http://localhost:5173/", "https://a.localhost/", "https://printer.local/", "https://127.0.0.1/",
                    "https://2130706433/", "https://home.test/", "https://mixed.test/", "https://missing.test/",
                    "ftp://site.test/", "https://user@site.test/", "https://site.test@127.0.0.1/",
                    "https://site.test\\@127.0.0.1/", "https://site.test:99999/", "https://site.test:0/",
                    "https:///no-host",
                    "https://sité.test/", "https://site.test/ space", ""):
            with self.assertRaises(ItmError, msg=url):
                measure.check_url(url, resolver)

    def test_this_machine_is_sent_to_itm_local(self):
        with self.assertRaisesRegex(ItmError, "itm local"):
            measure.check_url("http://localhost:5173/")


class Echo(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = json.dumps({"path": self.path, "connection": self.headers.get("Connection"),
                           "proxy": self.headers.get("Proxy-Connection")}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def ask(port, raw):
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(raw)
        data = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
    return data.decode("utf-8", errors="replace")


class ProxyTest(unittest.TestCase):
    def setUp(self):
        self.echo = http.server.HTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=self.echo.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.echo.server_close)
        self.addCleanup(self.echo.shutdown)
        self.target = self.echo.server_address[1]
        names = {"public.test": ["127.0.0.1"], "home.test": ["192.168.0.10"], "mixed.test": ["127.0.0.1", "10.0.0.1"]}
        # 127.0.0.1 plays the public address: the echo is the site outside.
        self.proxy = proxy.Proxy(resolver_of(names), lambda ip: ip == "127.0.0.1").__enter__()
        self.addCleanup(self.proxy.__exit__)

    def test_http_reaches_the_site_with_connection_close(self):
        out = ask(self.proxy.port, ("GET http://public.test:%d/hello?x=1 HTTP/1.1\r\nHost: public.test\r\n"
                                    "Proxy-Connection: keep-alive\r\nConnection: keep-alive\r\n\r\n"
                                    % self.target).encode())
        self.assertIn("200 OK", out)
        self.assertIn('"path": "/hello?x=1"', out)
        self.assertIn('"connection": "close"', out)
        self.assertIn('"proxy": null', out)

    def test_connect_opens_a_tunnel(self):
        with socket.create_connection(("127.0.0.1", self.proxy.port), timeout=10) as s:
            s.sendall(("CONNECT public.test:%d HTTP/1.1\r\nHost: public.test\r\n\r\n" % self.target).encode())
            self.assertTrue(s.recv(4096).decode().startswith("HTTP/1.1 200"))
            s.sendall(b"GET /tunnel HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            data = b""
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        self.assertIn(b'"path": "/tunnel"', data)

    def test_refusals(self):
        t = self.target
        for request in ("CONNECT localhost:%d HTTP/1.1\r\n\r\n" % t, "CONNECT home.test:443 HTTP/1.1\r\n\r\n",
                        "CONNECT mixed.test:443 HTTP/1.1\r\n\r\n", "CONNECT 127.0.0.2:%d HTTP/1.1\r\n\r\n" % t,
                        "CONNECT missing.test:443 HTTP/1.1\r\n\r\n", "CONNECT public.test HTTP/1.1\r\n\r\n",
                        "GET http://home.test/ HTTP/1.1\r\nHost: home.test\r\n\r\n",
                        "GET http://user@public.test:%d/ HTTP/1.1\r\n\r\n" % t,
                        "GET https://public.test:%d/ HTTP/1.1\r\n\r\n" % t,
                        "GET /relative HTTP/1.1\r\nHost: public.test\r\n\r\n", "GARBAGE\r\n\r\n"):
            before = len(self.proxy.refused)
            out = ask(self.proxy.port, request.encode())
            self.assertTrue(out.startswith("HTTP/1.1 403"), request)
            self.assertEqual(len(self.proxy.refused), before + 1, request)


class ProxyRealPolicyTest(unittest.TestCase):
    """The proxy with the real address policy (is_public): the refusal comes
    from the address, not from a name the resolver does not know."""

    def test_inside_addresses_are_refused_for_being_inside(self):
        names = {"inside.test": ["127.0.0.1"], "home.test": ["192.168.0.10"], "v6.test": ["::1"]}
        real = proxy.resolve

        def resolver(host, port):
            return list(names[host]) if host in names else real(host, port)
        with proxy.Proxy(resolver) as running:
            for request, host in (("CONNECT inside.test:443 HTTP/1.1\r\n\r\n", "inside.test"),
                                  ("CONNECT v6.test:443 HTTP/1.1\r\n\r\n", "v6.test"),
                                  ("GET http://home.test/ HTTP/1.1\r\nHost: home.test\r\n\r\n", "home.test"),
                                  ("CONNECT [::1]:443 HTTP/1.1\r\n\r\n", "::1"),
                                  ("CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n", "127.0.0.1"),
                                  ("GET http://10.0.0.1/ HTTP/1.1\r\nHost: 10.0.0.1\r\n\r\n", "10.0.0.1")):
                before = len(running.refused)
                out = ask(running.port, request.encode())
                self.assertTrue(out.startswith("HTTP/1.1 403"), request)
                self.assertEqual(running.refused[before][0], host)
                self.assertIn("not public", running.refused[before][1], request)


class Recorder:
    """A TCP server that records every byte it receives on one connection
    until the client stays quiet, then answers and closes."""

    def __init__(self):
        self.received = b""
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        connection, _ = self.server.accept()
        with connection:
            connection.settimeout(1)
            try:
                while True:
                    chunk = connection.recv(65536)
                    if not chunk:
                        break
                    self.received += chunk
            except OSError:
                pass
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    def close(self):
        self.server.close()


class ProxyBodyTest(unittest.TestCase):
    def setUp(self):
        self.recorder = Recorder()
        self.addCleanup(self.recorder.close)
        self.proxy = proxy.Proxy(resolver_of({"public.test": ["127.0.0.1"]}), lambda ip: ip == "127.0.0.1")
        self.proxy.__enter__()
        self.addCleanup(self.proxy.__exit__)

    def test_after_the_body_nothing_more_goes_through(self):
        out = ask(self.proxy.port, ("POST http://public.test:%d/form HTTP/1.1\r\nHost: public.test\r\n"
                                    "Content-Length: 5\r\n\r\nhelloGET http://other.test/second HTTP/1.1\r\n"
                                    "Host: other.test\r\n\r\n" % self.recorder.port).encode())
        self.recorder.thread.join(10)
        self.assertIn("200 OK", out)
        self.assertTrue(self.recorder.received.startswith(b"POST /form HTTP/1.1\r\n"), self.recorder.received)
        self.assertTrue(self.recorder.received.endswith(b"\r\n\r\nhello"), self.recorder.received)
        self.assertNotIn(b"second", self.recorder.received)

    def test_a_chunked_body_goes_whole_to_the_same_site(self):
        ask(self.proxy.port, ("POST http://public.test:%d/up HTTP/1.1\r\nHost: public.test\r\n"
                              "Transfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n" % self.recorder.port).encode())
        self.recorder.thread.join(10)
        self.assertIn(b"5\r\nhello\r\n0\r\n\r\n", self.recorder.received)


def raw_measurement():
    def visit(width, name, rnd, appears, requests, error=None):
        return {"width": width, "visit": name, "round": rnd, "appears": appears,
                "lcp": None if appears is None else appears + 100, "fcp": 100, "load": 900, "error": error,
                "requests": requests}
    doc = {"url": "https://site.test/", "type": "Document", "status": 200, "start": 0, "end": 300, "bytes": 1000}
    image = {"url": "https://site.test/img.png", "type": "Image", "start": 400, "end": 2400, "bytes": 2000000}
    stored = dict(image, cache=True, bytes=0, end=450)
    return {"url": "https://site.test/", "visits": [
        visit(1440, "first", 1, 3000, [doc, image]), visit(1440, "second", 1, 1000, [doc, stored]),
        visit(1440, "first", 2, 3400, [doc, image]), visit(1440, "second", 2, 1200, [doc, stored]),
        visit(1440, "first", 3, 3200, [doc, image]),
        visit(1440, "second", 3, None, [dict(doc, status=503)]),
    ]}


class SummaryTest(unittest.TestCase):
    def test_medians_failures_and_blocked(self):
        m = measure.summarize(raw_measurement(), "main", [("home.test", "x"), ("home.test", "y"), ("localhost", "z")])
        first, second = m["rows"]
        self.assertEqual((first["appears"], first["range"]), (3200, [3000, 3400]))
        self.assertEqual((first["requests"], first["bytes"], first["failures"]), (2, 2001000, []))
        self.assertEqual(second["from_cache"], 1)
        self.assertEqual(second["failures"], ["the page answered 503"])
        self.assertEqual(m["blocked"], {"requests": 3, "hosts": ["home.test", "localhost"]})
        text = measure.lines(m)
        self.assertEqual(text[0], "1440 first: appears 3.2 s (3.0 to 3.4 s), 2 requests, 2.0 MB, 0 from what was "
                                  "stored, last request 2.4 s")
        self.assertIn("1 round(s) with a problem", text[1])
        self.assertTrue(text[2].startswith("blocked: 3"))
        self.assertIn("0.4 s -> 2.4 s, 2.0 MB: https://site.test/img.png", "\n".join(measure.request_detail(m)))

    def test_without_a_selector_the_lcp(self):
        m = measure.summarize(raw_measurement(), None)
        self.assertEqual((m["rows"][0]["appears"], m["appears"]), (3300, "LCP"))

    def test_compare(self):
        before = measure.summarize(raw_measurement(), "main")
        after = measure.summarize(dict(raw_measurement(), visits=raw_measurement()["visits"][:2]), "main")
        table = measure.compare(before, after)
        self.assertEqual(table[2], "| 1440, first visit | appears 3.2 s; 2 requests, 2.0 MB | appears 3.0 s; "
                                   "2 requests, 2.0 MB |")
        self.assertTrue(measure.compare(dict(before, url="https://other.test/"), after)[0].startswith("Note:"))

    def test_widths(self):
        for text, expected in (("1440,390", [[1440, 900, False], [390, 844, True]]), ("768", [[768, 900, False]]),
                               ("320px", [[320, 844, True]])):
            self.assertEqual(measure.widths(text), expected)
        for bad in ("", "abc", "100", "1440,,390", "p"):
            with self.assertRaises(ItmError, msg=bad):
                measure.widths(bad)

    def test_an_earlier_measurement_that_is_not_one_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            write(Path(folder) / "measurement.json", '{"rows": [{"width": 1}]}')
            with self.assertRaisesRegex(ItmError, "not a measurement"):
                measure.read_measurement(folder)
            with self.assertRaisesRegex(ItmError, "not a measurement"):
                measure.read_measurement(os.path.join(folder, "missing"))


FAKE_NODE = r'''#!/usr/bin/env python3
import json, sys
cfg = json.load(open(sys.argv[2], encoding="utf-8"))
assert cfg["proxy"] > 0 and cfg["url"].startswith("https://")
visits = []
for width, height, mobile in cfg["widths"]:
    for k in range(cfg["rounds"]):
        for name, ms in (("first", 2000 + k), ("second", 900)):
            visits.append({"width": width, "visit": name, "round": k + 1, "appears": ms, "lcp": ms, "fcp": 50,
                           "load": 100, "requests": [{"url": cfg["url"], "type": "Document", "status": 200,
                                                      "start": 0, "end": 80, "bytes": 5000000}]})
json.dump({"url": cfg["url"], "visits": visits}, open(cfg["folder"] + "/raw.json", "w"))
print("done")
'''


class CommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root = self.tmp / "work"
        write(self.root / "itm.env", "")
        self.package = self.tmp / "playwright"
        write(self.package / "package.json", "{}")

    def itm(self, *args, path=None):
        env = {"PATH": path} if path is not None else {}
        with mock.patch.dict(os.environ, env):
            return run_itm("measure", *[str(a) for a in args], cwd=str(self.root))

    @unittest.skipIf(os.name == "nt", "the fake node is a script with a shebang")
    def test_measures_and_compares_with_a_fake_node(self):
        bin_dir = self.tmp / "bin"
        write(bin_dir / "node", FAKE_NODE.replace("#!/usr/bin/env python3", "#!" + sys.executable))
        os.chmod(str(bin_dir / "node"), 0o755)
        path = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
        base = ["https://8.8.8.8/", "--playwright", self.package, "--rounds", "2", "--appears", "main"]
        code, out, err = self.itm(*base, path=path)
        self.assertEqual(code, 0, out + err)
        self.assertIn("1440 first: appears 2.0 s (2.0 to 2.0 s), 1 requests, 5.0 MB", out)
        self.assertIn("390 second", out)
        folder = Path(out.strip().splitlines()[-1].split("folder: ", 1)[1])
        self.assertEqual(folder.parent, self.root / ".itm" / "outputs")
        self.assertTrue((folder / "measurement.json").is_file())
        self.assertTrue((folder / "summary.md").is_file())
        code, out, err = self.itm(*(base + ["--compare", folder]), path=path)
        self.assertEqual(code, 0, out + err)
        self.assertIn("| 390, second visit | appears 0.9 s; 1 requests, 5.0 MB | appears 0.9 s", out)

    def test_refusals_before_anything_runs(self):
        for args, message in ((["http://localhost:5173/"], "itm local"),
                              (["https://8.8.8.8/", "--rounds", "0"], "--rounds"),
                              (["https://8.8.8.8/", "--timeout", "1"], "--timeout"),
                              (["https://8.8.8.8/", "--widths", "10"], "--widths"),
                              (["https://8.8.8.8/", "--compare", self.tmp / "missing"], "not a measurement"),
                              (["https://8.8.8.8/", "--playwright", self.tmp / "missing"], "playwright")):
            code, _, err = self.itm(*args)
            self.assertEqual(code, 1, args)
            self.assertIn(message, err)
        self.assertFalse((self.root / ".itm" / "outputs").exists())

    def test_without_node_it_says_so(self):
        code, _, err = self.itm("https://8.8.8.8/", "--playwright", self.package, path=str(self.tmp / "empty"))
        self.assertEqual(code, 1)
        self.assertIn("node was not found", err)

    def test_find_playwright_in_a_repo(self):
        with self.assertRaisesRegex(ItmError, "no Playwright"):
            measure.find_playwright(self.root)
        write(self.root / "repos" / "demo" / "web" / "node_modules" / "playwright" / "package.json", "{}")
        self.assertEqual(measure.find_playwright(self.root),
                         self.root / "repos" / "demo" / "web" / "node_modules" / "playwright")
        write(self.root / "repos" / "demo" / "node_modules" / "playwright" / "package.json", "{}")
        self.assertEqual(measure.find_playwright(self.root),
                         self.root / "repos" / "demo" / "node_modules" / "playwright")

    def test_only_the_last_output_folders_are_kept(self):
        base = self.root / ".itm" / "outputs"
        for n in range(measure.KEEP + 3):
            (base / ("measure-old-%02d" % n)).mkdir(parents=True)
            os.utime(str(base / ("measure-old-%02d" % n)), (1000 + n, 1000 + n))
        (base / "other-run").mkdir()
        new = measure.new_output_folder(self.root, "measure-site.test")
        kept = sorted(p.name for p in base.iterdir())
        self.assertIn(new.name, kept)
        self.assertIn("other-run", kept)
        self.assertEqual(len([k for k in kept if k.startswith("measure-")]), measure.KEEP)
        self.assertNotIn("measure-old-00", kept)


class Trap(http.server.BaseHTTPRequestHandler):
    hits = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        Trap.hits.append(self.path)
        self.send_response(200)
        self.end_headers()


@unittest.skipUnless(os.environ.get("ITM_TEST_PLAYWRIGHT") and shutil.which("node"),
                     "a real browser needs node and ITM_TEST_PLAYWRIGHT=<folder of an installed playwright package>")
class RealBrowserTest(unittest.TestCase):
    """A "public" page that tries to reach this machine with images, a fetch,
    a websocket, WebRTC and a redirect, and a trap on 127.0.0.1 that must
    receive nothing."""

    def test_nothing_reaches_this_machine(self):
        Trap.hits = []
        trap = http.server.HTTPServer(("127.0.0.1", 0), Trap)
        threading.Thread(target=trap.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(trap.server_close)
        self.addCleanup(trap.shutdown)
        port = trap.server_address[1]
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(udp.close)
        udp.bind(("127.0.0.1", 0))
        udp.settimeout(0.2)
        udp_port = udp.getsockname()[1]
        page = ("<!doctype html><title>x</title><h1 id=ready>hello</h1>"
                "<img src='http://127.0.0.1:{p}/image'><img src='http://localhost:{p}/image2'>"
                "<iframe src='/redirect'></iframe>"
                "<script>fetch('http://127.0.0.1:{p}/fetch').catch(()=>{{}});"
                "try{{new WebSocket('ws://127.0.0.1:{p}/websocket')}}catch(e){{}}"
                "try{{const pc=new RTCPeerConnection({{iceServers:[{{urls:'stun:127.0.0.1:{u}'}},"
                "{{urls:'turn:127.0.0.1:{u}?transport=udp',username:'a',credential:'b'}}]}});"
                "pc.createDataChannel('x');pc.createOffer().then(o=>pc.setLocalDescription(o))}}catch(e){{}}"
                "</script>").format(p=port, u=udp_port)

        class Site(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.startswith("/redirect"):
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1:%d/redirected" % port)
                    self.end_headers()
                    return
                body = page.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        try:
            site = http.server.HTTPServer(("127.0.0.2", 0), Site)
        except OSError as error:
            self.skipTest("127.0.0.2 cannot be used here (%s)" % error)
        threading.Thread(target=site.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(site.server_close)
        self.addCleanup(site.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        # The "public" site lives on 127.0.0.2; the trap, on 127.0.0.1, is "this machine".
        resolver = resolver_of({"site.test": ["127.0.0.2"], "127.0.0.1": ["127.0.0.1"]})
        with proxy.Proxy(resolver, lambda ip: ip == "127.0.0.2") as running:
            cfg = {"playwright": os.environ["ITM_TEST_PLAYWRIGHT"],
                   "url": "http://site.test:%d/" % site.server_address[1], "widths": [[800, 600, False]],
                   "rounds": 1, "appears": "#ready", "timeout": 20, "folder": str(folder), "proxy": running.port}
            write(folder / "config.json", json.dumps(cfg))
            import subprocess
            done = subprocess.run([shutil.which("node"), str(measure.SCRIPT), str(folder / "config.json")],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
                                  timeout=120)
            refused = sorted({h for h, _ in running.refused})
        packets = 0
        while True:
            try:
                udp.recvfrom(4096)
                packets += 1
            except OSError:
                break
        if done.returncode != 0 and "Executable doesn't exist" in done.stdout:
            self.skipTest("that Playwright has no Chromium installed")
        self.assertEqual(done.returncode, 0, done.stdout)
        raw = json.loads((folder / "raw.json").read_text(encoding="utf-8"))
        self.assertTrue(all(v.get("appears") is not None for v in raw["visits"]), raw)
        self.assertEqual(Trap.hits, [])
        self.assertEqual(packets, 0, "WebRTC sent UDP to this machine")
        self.assertIn("127.0.0.1", refused)
        self.assertIn("localhost", refused)


if __name__ == "__main__":
    unittest.main()
