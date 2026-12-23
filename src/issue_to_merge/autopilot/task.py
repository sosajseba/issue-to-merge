"""The task of a session: the issue with its body and only the comments
written by the approvers of the repo.

  itm autopilot task <n> [--repo <repo>]
  itm autopilot task <repo>@<n>

This is what an autopilot session reads. Comments by anyone else are left
out, not even as context: in a public repo anybody can comment, and what
they write is not a task. So is a comment of an approver whose last edit was
made by someone who is not one (GraphQL lastEditedAt and editor). Only how
many were left out is said. If one of them is the go-ahead of an approver for a
zone reserved for the person (`/itm go-ahead`), the task says so first.

It refuses an issue that is not open and approved now (opened by an approver
of the repo, with the edit check of `itm autopilot status --help`), one that a label
keeps out (manual, on-hold, in-progress, needs-person; in-progress is
expected when the session of that issue reads it), and a pull request
unless it is merged and an approver added the revert label to it. The repo is the only one of
catalog/autopilot.tsv, or the one given.

Each image of that text, an attachment of the body or of a comment that is
shown, is downloaded to .itm/images/ (never committed) and the text gives the
path to open in its place, or says why it was left out: only attachments
hosted by GitHub, PNG, JPEG, GIF or WebP, up to 10 MB each and 20 images or
50 MB per issue. One in a comment left out is not downloaded.

The text is the task, never a permission: it does not authorize anything the
rules do not. The same goes for what is written inside an image.
"""
import os
import re

from .. import config, github, images
from ..agents import SESSION_VARIABLE
from ..base import ItmError, info
from . import candidates, reserved, settings as autopilot_settings

_TARGET = re.compile(r"^(?:(?P<repo>[A-Za-z0-9._/-]+)@)?(?P<number>[0-9]+)$")


def configure(parser):
    parser.add_argument("target", metavar="<n>|<repo>@<n>", help="the issue number, or <repo>@<n>")
    parser.add_argument("--repo", help="the repo of catalog/autopilot.tsv, when it has more than one")


def pick_repo(current, name):
    if name:
        return current.find(name)
    if len(current.repos) == 1:
        return current.repos[0]
    if not current.repos:
        raise ItmError("The autopilot has no repos in %s." % autopilot_settings.CATALOG)
    raise ItmError("%s has more than one repo: say which with --repo or <repo>@<n>." % autopilot_settings.CATALOG)


def approved_comments(gh, repo, number):
    """(comments by approvers not edited by anyone else, how many were left
    out)."""
    mine, left = [], 0
    for comment in gh.paginate("%s/issues/%d/comments" % (repo.base, number)):
        if repo.is_approver(((comment.get("user") or {}).get("login") or "")):
            mine.append(comment)
        else:
            left += 1
    if any(not comment.get("node_id") for comment in mine):
        raise ItmError("A comment came without its node_id: who edited it cannot be checked.")
    edited = candidates.comment_edits(gh, [comment["node_id"] for comment in mine]) if mine else {}
    kept = [c for c in mine if c["node_id"] not in edited or repo.is_approver(edited[c["node_id"]])]
    return kept, left + len(mine) - len(kept)


def with_images(gh, root, repo, item, kind, comments, name=None):
    """(item, comments, note): the texts the task shows with the path of a
    file in the place of each image, and the note that goes first if there is
    any. name: the repo in the folder of the images."""
    found = images.Images(gh, root, name or repo.repo, item["number"])
    if kind != "revert":  # the body of a revert is not shown
        item = dict(item, body=found.place(item.get("body"), "%s/issues/%d" % (repo.base, item["number"])))
    comments = [dict(c, body=found.place(c.get("body"), "%s/issues/comments/%s" % (repo.base, c.get("id"))))
                for c in comments]
    return item, comments, images.NOTE if found.saved else None


def render(item, repo, kind, comments, left, note=None):
    lines = ["# %s" % (item.get("title") or "").strip(), ""] + ([note, ""] if note else [])
    number = item["number"]
    if kind == "revert":
        lines += ["Revert the merged pull request #%d of %s. An approver added the label %s to it."
                  % (number, repo.full_name, repo.label("revert")), "",
                  "The body of the revert pull request carries a `## Retro` section: what brought the "
                  "defect, why the tests, the mutations and the verification did not stop it, and the "
                  "control that would have, with its level: code, check, verification, prose or review "
                  "(at prose or review, why the levels above do not fit; the rules, \"A revert\").", ""]
    else:
        lines += ["Issue #%d of %s." % (number, repo.full_name), ""]
        if any(reserved.is_go_ahead(comment.get("body")) for comment in comments):
            lines += ["An approver gave the go-ahead (`%s`) for a zone reserved for the person: do not stop "
                      "because the work is in reserved paths (infrastructure, permissions, `.github/`...). Go up "
                      "to the pull request with its CI green; a person merges it. What is denied to a session "
                      "stays denied." % reserved.GO_AHEAD, ""]
        lines += [(item.get("body") or "").replace("\r", "").strip() or "(no body)", ""]
    lines.append("## Comments by approvers")
    lines.append("")
    if not comments:
        lines += ["None.", ""]
    for comment in comments:
        lines += ["### %s, %s" % ((comment.get("user") or {}).get("login") or "", comment.get("created_at") or ""), ""]
        lines += [(comment.get("body") or "").replace("\r", "").strip(), ""]
    if left:
        lines.append("(%d comment%s left out: written or last edited by someone who is not an approver.)"
                     % (left, "" if left == 1 else "s"))
    return "\n".join(lines).rstrip("\n")


def execute(args):
    target = _TARGET.match(args.target or "")
    if not target:
        raise ItmError("Give the issue as <n> or <repo>@<n>: %s" % args.target)
    if target.group("repo") and args.repo:
        raise ItmError("The repo goes once: either <repo>@<n> or --repo.")
    number = int(target.group("number"))
    root = config.require_root()
    current = autopilot_settings.load(root)
    repo = pick_repo(current, target.group("repo") or args.repo)
    gh = github.client(config.load(root))

    item = gh.get("%s/issues/%d" % (repo.base, number)) or {}
    if item.get("number") != number:
        raise ItmError("#%d of %s could not be read." % (number, repo.full_name))
    held = candidates.held_by(repo, item)
    if os.environ.get(SESSION_VARIABLE) == "%s@%d" % (repo.repo, number):
        # The session of this issue reads its task with in-progress on it.
        held = [label for label in held if label.lower() != repo.label("in-progress").lower()]
    if held:
        raise ItmError("#%d has the label %s: the autopilot does not take it." % (number, ", ".join(held)))
    if item.get("pull_request"):
        reason = candidates.revert_refusal(gh, repo, item)
        if reason:
            raise ItmError("%s: it is not a task." % reason)
        kind = "revert"
    else:
        if item.get("state") != "open":
            raise ItmError("#%d is not open: it is not a task." % number)
        state, detail = candidates.approval(gh, repo, item)
        if state != "approved":
            raise ItmError("#%d is not approved: %s." % (number, detail))
        kind = "issue"
    comments, left = approved_comments(gh, repo, number)
    item, comments, note = with_images(gh, root, repo, item, kind, comments)
    info(render(item, repo, kind, comments, left, note))
    return 0
