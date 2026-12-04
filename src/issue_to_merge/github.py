"""A minimal client of the GitHub REST API, authenticated with the token in
the credential store.

The token lives only in this process: it goes in the header of each request
and is never printed nor passed to another program. A redirect to another
origin is followed without it: urllib copies the headers when it follows one,
to any host, and a job log redirects to a signed URL on another host that does
not need the token. An answer that is not JSON is not shown: it can be a log,
or carry a signed URL. No GitHub CLI is needed.
"""
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from . import gitutil as git
from .base import ItmError

API = "https://api.github.com"
TOKEN_NAME = "github-pat"


class GitHubError(ItmError):
    def __init__(self, status, message):
        super().__init__("GitHub answered %s: %s" % (status or "no connection", message))
        self.status = status


def _next_link(headers):
    for part in (headers.get("Link") or "").split(","):
        match = re.match(r'\s*<([^>]+)>;\s*rel="next"', part)
        if match:
            return match.group(1)
    return None


def origin(url):
    """(scheme, host, port) of a URL: what makes two URLs the same origin."""
    parts = urllib.parse.urlsplit(url)
    port = parts.port or {"https": 443, "http": 80}.get(parts.scheme)
    return parts.scheme, (parts.hostname or "").lower(), port


class _NoTokenToOtherOrigin(urllib.request.HTTPRedirectHandler):
    """Follows a redirect like urllib, but the token goes only if the target
    is the same origin: scheme, host and port. To the same origin it still
    goes: a renamed repo redirects inside the API, and without the token a
    private repo would answer 404."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and origin(new.full_url) != origin(req.full_url):
            new.remove_header("Authorization")
        return new


_open = urllib.request.build_opener(_NoTokenToOtherOrigin).open


class GitHub:
    def __init__(self, token, api=API):
        self._token = token
        self.api = api.rstrip("/")

    def __repr__(self):
        return "GitHub(%s)" % self.api

    def request(self, method, path, params=None, body=None, accept="application/vnd.github+json", raw=False):
        """(status, headers, data). With raw, data is text; otherwise, JSON."""
        if re.match(r"^https?://", path):
            # A full URL (the "next" link of a listing) gets the token only on
            # the API's own origin.
            if origin(path) != origin(self.api):
                raise ItmError("%s is not on the GitHub API: the token is not sent there." % path.split("?", 1)[0])
            url = path
        else:
            url = "%s/%s" % (self.api, path.lstrip("/"))
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self._token)
        req.add_header("Accept", accept)
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        req.add_header("User-Agent", "issue-to-merge")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with _open(req, timeout=60) as resp:
                status, headers, payload = resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as error:
            message = error.reason
            try:
                detail = json.loads(error.read().decode("utf-8", errors="replace"))
                message = detail.get("message") or message
                if detail.get("errors"):
                    message += " " + json.dumps(detail["errors"], ensure_ascii=False)
            except (ValueError, AttributeError, OSError):
                pass
            finally:
                error.close()
            raise GitHubError(error.code, message)
        except urllib.error.URLError as error:
            raise GitHubError(0, str(error.reason))
        except ValueError:
            # http.client refuses a header value with a line break, and its
            # message would carry the value.
            raise GitHubError(0, "the request could not be built (an invalid header value, not shown)")
        except (http.client.HTTPException, OSError) as error:
            # A cut in the middle of the request (a reset, a timeout while
            # reading) does not go through URLError: it is just as much "no
            # connection", and without this it ends as a traceback.
            raise GitHubError(0, "%s: %s" % (type(error).__name__, error))
        text = payload.decode("utf-8", errors="replace")
        if raw:
            return status, headers, text
        try:
            return status, headers, (json.loads(text) if text.strip() else None)
        except ValueError:
            # Neither the text nor the final URL, which can be a signed one:
            # only the path that was asked for.
            raise ItmError("The answer to %s is not JSON (%s, %d bytes), and it is not shown." % (
                path.split("?", 1)[0], headers.get("Content-Type") or "no type", len(payload)))

    def get(self, path, params=None, accept="application/vnd.github+json"):
        return self.request("GET", path, params=params, accept=accept)[2]

    def get_raw(self, path, params=None):
        return self.request("GET", path, params=params, accept="application/vnd.github.raw+json", raw=True)[2]

    def post(self, path, body):
        return self.request("POST", path, body=body)[2]

    def paginate(self, path, params=None, key=None):
        """Every page of a listing. key: the field with the list when the
        answer is an object (for example "check_runs"). Without key, from an
        object its only list is taken: GitHub's wrapped listings carry one,
        next to total_count."""
        params = dict(params or {})
        params.setdefault("per_page", 100)
        items, url = [], path
        while url:
            _, headers, data = self.request("GET", url, params=params)
            params = None  # the "next" link already carries the parameters
            items.extend(_page(data, key, path))
            url = _next_link(headers)
        return items


def _page(data, key, path):
    """The list of one page: the answer, its field key, or the only list of an
    object. An object with more than one list, without key, is an error:
    taking its keys as items would return anything."""
    if key:
        return (data or {}).get(key, [])
    if isinstance(data, dict):
        lists = [k for k, v in data.items() if isinstance(v, list)]
        if len(lists) != 1:
            raise ItmError("The answer to %s is an object with %s: there is no telling which one to paginate." % (
                path.split("?", 1)[0], ("the lists " + ", ".join(lists)) if lists else "no list"))
        return data[lists[0]]
    return data or []


def client(cfg):
    """A client with the token of the credential store. A token with spaces
    or control characters inside is refused without showing it: in a header
    it would end up in an error message."""
    from .credstore import read_secret
    token = read_secret(TOKEN_NAME, cfg).strip()
    if not token or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in token):
        raise ItmError("The stored %s is empty or has spaces or control characters inside: load it again."
                       % TOKEN_NAME)
    return GitHub(token)


_SLUG = re.compile(r"[:/](?P<owner>[^/:]+)/(?P<repo>[^/]+?)(?:\.git)?/?$")


def repo_slug(repo_dir):
    """(owner, repo) of the origin remote. The URL is read in here and never
    printed: some old clones carry credentials in it."""
    url = git.out(["-C", repo_dir, "config", "--get", "remote.origin.url"])
    match = _SLUG.search(url or "")
    if not match:
        raise ItmError("The GitHub owner and repo could not be told from the origin remote of %s." % repo_dir)
    return match.group("owner"), match.group("repo")


def is_github_remote(repo_dir):
    """True if origin points to github.com (by SSH or HTTPS). The URL is never
    printed."""
    url = git.out(["-C", repo_dir, "config", "--get", "remote.origin.url"]) or ""
    return bool(re.match(r"^(https://([^/@]+@)?github\.com/|ssh://git@github\.com/|git@github\.com:)", url))


def quote(value, keep_slash=True):
    """Encode for an API path: with keep_slash "/" is kept (file paths);
    without it, it is encoded (a branch like feature/x)."""
    return urllib.parse.quote(value, safe="/" if keep_slash else "")
