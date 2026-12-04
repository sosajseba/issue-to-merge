"""What the commands that talk to GitHub share: how a repo is named, and the
content policy applied to a text before it is published (an issue, a
comment, a review).

A repo is named by its name alone, in the account of ITM_GITHUB_OWNER, or as
<account>/<repo> where a command reads a repo of another account. A worktree
per issue, <repo>@<n>, names the same repo on GitHub.
"""
import re
import sys

from .base import ItmError
from .policy import Checks, Policy, Sample

REPO_RE = re.compile(r"^[A-Za-z0-9._-]+$")
NUMBER_RE = re.compile(r"^[0-9]+$")
SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_OWNER_AND_REPO = re.compile(r"^(?:(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/)?(?P<repo>[A-Za-z0-9._-]+)$")
_WORKTREE = re.compile(r"^(?P<repo>[A-Za-z0-9._-]+)@[0-9]+$")


def plain(value):
    """A text as GitHub keeps it, for comparing: without carriage returns and
    without the final line breaks."""
    return (value or "").replace("\r", "").rstrip("\n")


def repo_name(name, worktree=False):
    """The bare name of a repo in the account of ITM_GITHUB_OWNER. With
    worktree, <repo>@<n> is accepted too and gives <repo>."""
    found = _WORKTREE.match(name or "") if worktree else None
    if found:
        name = found.group("repo")
    if not REPO_RE.match(name or "") or name in (".", ".."):
        raise ItmError("Invalid repo name: %s. Only the name goes, without the account%s." % (
            name, " (or <repo>@<n>)" if worktree else ""))
    return name


def owner_and_repo(name, owner):
    """(account, repo): a bare name belongs to `owner`; account/repo, to that
    account. Nothing else: neither a URL nor a path."""
    found = _OWNER_AND_REPO.match(name or "")
    if not found or found.group("repo") in (".", ".."):
        raise ItmError("Invalid repo name: %s. Use the bare name, or account/repo for one of another account." % name)
    return (found.group("owner") or owner), found.group("repo")


def number(value, what="the issue or pull request"):
    if not NUMBER_RE.match(value or ""):
        raise ItmError("The number of %s has to be numeric: %s" % (what, value))
    return value


def check_policy(root, texts, what):
    """Refuse when a text breaks the content policy of the repos (credentials,
    leak phrases, local paths of the work folder). texts: [(text, label)].
    The findings go to stderr; a credential is never printed."""
    sample = Sample()
    for text, label in texts:
        sample.add_text(text, label)
    findings = Policy(root).scan(sample, Checks())
    if findings:
        for line in findings:
            print(line, file=sys.stderr)
        raise ItmError("%s does not pass the policy: nothing was published." % what)
