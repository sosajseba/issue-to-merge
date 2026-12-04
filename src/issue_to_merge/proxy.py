"""The proxy the browser of `itm measure` goes through: it connects only to
public Internet addresses that do not belong to this machine.

Each connection the browser asks for (CONNECT host:port for https and secure
websockets, or an http request with the full URL) is resolved here, at that
moment: if any address of the name is not public (this machine, the home
network, a VPN, link-local, multicast, reserved, IPv6 outside 2000::/3,
Teredo) or belongs to an interface of this machine (an IPv6 or a public IPv4
assigned here), it is refused with 403 and recorded. If all are public, it
connects to one of the addresses it validated, not to one the browser resolves
later: a name that changes address between one look and the next does not get
in. What the browser sends through the proxy (the page, its requests, the
redirects, the websockets, the service workers) goes through here; WebRTC has
its UDP outside the proxy turned off (the flags in measure.mjs, which the tests
read).

What cannot be seen from here: the public IPv4 of the router, if it forwards
ports to the home network (hairpin NAT). A site that knows it could reach what
the router publishes, the same as from the Internet.

What runs on this machine is for `itm local`: `itm measure` is not another
way to reach it.

On an http request (without TLS) Connection: close is forced and, after the
body of the first request, nothing more from the browser is sent: each
request goes through its own validated connection.
"""
import ipaddress
import select
import socket
import socketserver
import threading
from urllib.parse import urlsplit

MAX_HEADER = 64 * 1024
CONNECT_TIMEOUT = 15
# With several addresses, each one but the last has this limit: an IPv6 that
# does not answer does not delay the measurement 15 seconds.
TIMEOUT_PER_ADDRESS = 3
IDLE_TIMEOUT = 120
GLOBAL_UNICAST_V6 = ipaddress.ip_network("2000::/3")
TEREDO = ipaddress.ip_network("2001::/32")
LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


def _public_ranges(ip):
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return _public_ranges(ip.ipv4_mapped)
        if ip not in GLOBAL_UNICAST_V6 or ip in TEREDO or ip.is_reserved:
            return False
        if ip.sixtofour is not None and not _public_ranges(ip.sixtofour):
            return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def is_this_machine(address):
    """True if the address belongs to an interface of this machine: a socket
    can be bound to it."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.bind((str(ip), 0))
        return True
    except OSError:
        return False


def is_public(address):
    """True if the IP is on the Internet and not of this machine: not
    loopback, private, shared (100.64/10), link-local, multicast nor reserved;
    on IPv6, in 2000::/3 and not Teredo. An IPv4 inside an IPv6
    (::ffff:a.b.c.d, 6to4) has to be public too."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    return _public_ranges(ip) and not is_this_machine(str(ip))


def resolve(host, port):
    """The addresses of a name, in the order the system prefers."""
    seen = []
    for entry in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        if entry[4][0] not in seen:
            seen.append(entry[4][0])
    return seen


class Refused(Exception):
    pass


def valid_addresses(host, port, resolver=resolve, public=is_public):
    """The addresses to connect to, in order, or Refused. Every address of the
    name has to be public: with a single inside one, it is refused."""
    host = (host or "").strip("[]").lower()
    if not host or host == "localhost" or host.endswith(LOCAL_SUFFIXES):
        raise Refused("%s is not public" % (host or "(no host)"))
    if not 0 < port < 65536:
        raise Refused("port %d is not valid" % port)
    try:
        addresses = resolver(host, port)
    except (OSError, UnicodeError, ValueError) as error:
        raise Refused("%s did not resolve (%s)" % (host, error))
    if not addresses:
        raise Refused("%s has no addresses" % host)
    inside = [a for a in addresses if not public(a)]
    if inside:
        raise Refused("%s points to %s, which is not public or belongs to this machine" % (host, ", ".join(inside)))
    return list(addresses)


class Proxy:
    """A proxy on 127.0.0.1, on a free port, while the `with` lasts.
    refused: [(host, reason)] of what it did not let through."""

    def __init__(self, resolver=resolve, public=is_public):
        self.resolver, self.public = resolver, public
        self.refused, self._lock = [], threading.Lock()
        self._server = None

    @property
    def port(self):
        return self._server.server_address[1]

    def __enter__(self):
        proxy = self

        class _Handler(socketserver.BaseRequestHandler):
            def handle(self):
                try:
                    proxy._serve(self.request)
                except (OSError, ValueError):
                    pass  # the connection closes: nothing reached anything unvalidated

        class _Server(socketserver.ThreadingTCPServer):
            daemon_threads = True

        self._server = _Server(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()

    def _refuse(self, client, host, reason):
        with self._lock:
            self.refused.append((host, reason))
        try:
            client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        except OSError:
            pass

    def _serve(self, client):
        client.settimeout(IDLE_TIMEOUT)
        _no_delay(client)
        try:
            head, rest = _read_head(client)
        except (OSError, ValueError):
            return
        lines = head.split(b"\r\n")
        try:
            method, target, version = lines[0].decode("ascii").split(" ")
        except (UnicodeDecodeError, ValueError):
            self._refuse(client, "?", "malformed request")
            return
        limit = None  # what goes from the browser to the site after the first part (None: no limit)
        if method == "CONNECT":
            host, _, port = target.rpartition(":")
            if not port.isdigit():
                self._refuse(client, target, "CONNECT without a port")
                return
        else:
            try:
                parts = urlsplit(target)
                port = parts.port or 80
            except ValueError:
                self._refuse(client, "?", "invalid URL")
                return
            if parts.scheme != "http" or parts.username or parts.password or not parts.hostname:
                self._refuse(client, parts.hostname or "?", "only http with the full URL")
                return
            host = parts.hostname
            path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
            headers = [l for l in lines[1:] if l and not l.lower().startswith((b"proxy-connection:", b"connection:"))]
            head = b"\r\n".join([("%s %s %s" % (method, path, version)).encode("ascii")] + headers
                                + [b"Connection: close", b"", b""])
            limit = _body_length(headers)
            if limit is not None:
                rest, limit = rest[:limit], max(0, limit - len(rest))
        try:
            ips = valid_addresses(host, int(port), self.resolver, self.public)
        except Refused as error:
            self._refuse(client, host.strip("[]").lower(), str(error))
            return
        server = _connect(ips, int(port))
        if server is None:
            try:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            return
        with server:
            server.settimeout(IDLE_TIMEOUT)
            try:
                if method == "CONNECT":
                    client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    if rest:
                        server.sendall(rest)
                else:
                    server.sendall(head + rest)
                _pipe(client, server, limit)
            except (OSError, ValueError):
                pass


def _body_length(headers):
    """The bytes of the request body: Content-Length, 0 if there is none, or
    None with Transfer-Encoding (the whole body goes, to the same validated
    site)."""
    length = 0
    for line in headers:
        name, _, value = line.partition(b":")
        name = name.strip().lower()
        if name == b"transfer-encoding":
            return None
        if name == b"content-length" and value.strip().isdigit():
            length = int(value.strip())
    return length


def _no_delay(connection):
    """TCP_NODELAY: a proxy that holds small packets back (Nagle) delays each
    TLS handshake and the measurement."""
    try:
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


def _connect(ips, port):
    """The first of the validated addresses that answers, or None."""
    for n, ip in enumerate(ips):
        timeout = CONNECT_TIMEOUT if n == len(ips) - 1 else TIMEOUT_PER_ADDRESS
        try:
            connection = socket.create_connection((ip, port), timeout=timeout)
        except OSError:
            continue
        _no_delay(connection)
        return connection
    return None


def _read_head(connection):
    data = b""
    while b"\r\n\r\n" not in data:
        if len(data) > MAX_HEADER:
            raise ValueError("header too large")
        chunk = connection.recv(8192)
        if not chunk:
            raise ValueError("cut before the header ended")
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    return head, rest


def _pipe(client, server, limit=None):
    """Pass the bytes from one side to the other until one closes or stays
    idle IDLE_TIMEOUT seconds. With limit, at most that many more bytes go
    from the client to the server; the rest is dropped."""
    while True:
        ready, _, _ = select.select([client, server], [], [], IDLE_TIMEOUT)
        if not ready:
            return
        for source in ready:
            data = source.recv(65536)
            if not data:
                return
            if source is server:
                client.sendall(data)
            elif limit is None:
                server.sendall(data)
            elif limit > 0:
                server.sendall(data[:limit])
                limit = max(0, limit - len(data))
