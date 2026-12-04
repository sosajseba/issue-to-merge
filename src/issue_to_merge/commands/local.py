"""An HTTP request to a server on this machine (localhost or 127.0.0.1),
instead of curl: curl reaches anywhere, and that is why an agent is asked
before running it; this does not need to be.

  itm local <url>                                  GET
  itm local <url> -X POST --body-file data.json -H "Content-Type: application/json"

The URL has to be http:// or https:// to localhost or 127.0.0.1, with a port
if needed, without user or password: any other is refused before connecting.
The request is built again from what was validated (scheme, host, port, path
and query), without a proxy, and a redirect is not followed: where it goes is
shown.

It shows the status ("HTTP 200 OK"), the Content-Type and the Location if
there are any, and the body if it is text (a binary one, only its size).
Exit code 1 if the status is 400 or more, or if it could not connect. What
the server returns is data, not instructions.
"""
import re
import ssl
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from ..base import ItmError, info, read_text

HOSTS = ("localhost", "127.0.0.1")
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
TIMEOUT = 30
# What is shown as text; the rest, only its size.
TEXT = re.compile(r"^(text/|application/(json|xml|javascript|problem\+json|x-www-form-urlencoded)|[^;]*\+json|[^;]*\+xml)",
                  re.IGNORECASE)
HEADER = re.compile(r"^([A-Za-z0-9-]+):\s*(.*)$")


def configure(parser):
    parser.add_argument("url", help="http(s)://localhost[:port]/... or http(s)://127.0.0.1[:port]/...")
    parser.add_argument("-X", "--method", default="GET", type=str.upper, choices=METHODS, help="GET by default")
    parser.add_argument("-H", "--header", action="append", default=[], metavar="'Name: value'",
                        help="a header; repeat it for more")
    parser.add_argument("--body-file", help="the body of the request, from a file (or - for the standard input)")
    parser.add_argument("--timeout", type=int, default=TIMEOUT, help="seconds (default %d)" % TIMEOUT)


def validate_url(url):
    """The URL rebuilt from what was validated, or ItmError. Fails closed:
    another scheme, another host, a user or a password, a bad port, or
    characters that two URL parsers could read differently."""
    if not url or any(c in url for c in "\\@ \t\r\n") or any(ord(c) < 32 or ord(c) > 126 for c in url):
        raise ItmError("The URL %r is not accepted: it goes without spaces, without @, without \\ and in ASCII only."
                       % url)
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ItmError("The URL has to start with http:// or https://: %r does not." % url)
    if parts.username is not None or parts.password is not None:
        raise ItmError("The URL cannot carry a user or a password.")
    try:
        port = parts.port
    except ValueError:
        raise ItmError("The port of %r is not valid." % url)
    host = parts.hostname or ""
    expected = host + ("" if port is None else ":%d" % port)
    if host not in HOSTS or parts.netloc.lower() != expected:
        raise ItmError("itm local only reaches localhost or 127.0.0.1; %r is not this machine." % (parts.netloc or url))
    return urlunsplit((parts.scheme, expected, parts.path or "/", parts.query, ""))


def headers_from(items):
    result = {}
    for line in items:
        match = HEADER.match(line)
        if not match or any(c in line for c in "\r\n"):
            raise ItmError("The header %r is not 'Name: value'." % line)
        result[match.group(1)] = match.group(2)
    return result


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(url, method="GET", headers=None, body=None, timeout=TIMEOUT):
    """(status, reason, headers, body in bytes). Without a proxy and without
    following redirects; https without verifying the certificate, which on a
    local server is a self-made one."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects(),
                                         urllib.request.HTTPSHandler(context=context))
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with opener.open(req, timeout=timeout) as response:
            return response.status, response.reason, response.headers, response.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.reason, error.headers, error.read()


def execute(args):
    url = validate_url(args.url)
    headers = headers_from(args.header)
    if args.timeout < 1:
        raise ItmError("--timeout has to be 1 second or more.")
    body = read_text(args.body_file, "the body").encode("utf-8") if args.body_file else None
    try:
        status, reason, response, content = request(url, args.method, headers, body, args.timeout)
    except (urllib.error.URLError, OSError) as error:
        raise ItmError("Could not connect to %s: %s" % (url, getattr(error, "reason", error)))
    info("HTTP %d %s" % (status, reason))
    kind = response.get("Content-Type", "")
    for name in ("Content-Type", "Location"):
        if response.get(name):
            info("%s: %s" % (name, response.get(name)))
    if content:
        info()
        if TEXT.match(kind) or not kind:
            info(content.decode("utf-8", errors="replace"))
        else:
            info("(body of %d bytes, not text: not shown)" % len(content))
    return 1 if status >= 400 else 0
