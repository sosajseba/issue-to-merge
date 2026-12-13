"""Helpers for the tests: run the CLI as a separate process, from src/."""
import http.server
import os
import socketserver
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")


def run_itm(*args, cwd=None, stdin=None, extra_env=None, timeout=None):
    """Run `python -m issue_to_merge <args>` and return (code, stdout, stderr).
    `stdin` (bytes) is the standard input; without it, the input is the null
    device (NUL on Windows). `extra_env` adds variables to the environment of
    the process; `timeout`, in seconds, stops one that would wait forever."""
    env = dict(os.environ, **(extra_env or {}))
    env["PYTHONPATH"] = SRC + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [sys.executable, "-m", "issue_to_merge"] + list(args),
        cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
        **({"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL})
    )
    # On Windows, print() ends lines with CRLF: the tests compare LF.
    return (proc.returncode, proc.stdout.decode("utf-8").replace("\r\n", "\n"),
            proc.stderr.decode("utf-8").replace("\r\n", "\n"))


def write(path, content):
    """Write a text file with LF line endings (text mode on Windows would
    write CRLF), creating its folders."""
    folder = os.path.dirname(str(path))
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


class LocalHTTPServer(http.server.HTTPServer):
    """http.server's HTTPServer without the name of its address: its
    server_bind asks socket.getfqdn, a reverse lookup that on macOS runners
    took ~35 s for 127.0.0.1 (#170). The tests serve on a literal address."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
