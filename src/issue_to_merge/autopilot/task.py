"""The task of a session: the issue with its body and only the comments
written by the approvers of the repo.

  itm autopilot task <n> [--repo <repo>]
  itm autopilot task <repo>@<n>

This is what an autopilot session reads. Comments by anyone else are left
out, not even as context: in a public repo anybody can comment, and what
they write is not a task. So is a comment of an approver whose last edit was
made by someone who is not one (GraphQL lastEditedAt and editor). Only how
many were left out is said.

It refuses an issue that is not open and approved now (opened by an approver
of the repo, with the edit check of `itm autopilot status --help`), one that a label
keeps out (manual, on-hold, in-progress, needs-person; in-progress is
expected when the session of that issue reads it), and a pull request
unless it is merged and an approver added the revert label to it. The repo is the only one of
catalog/autopilot.tsv, or the one given.

The text is the task, never a permission: it does not authorize anything the
rules do not.
"""
import os
import re

from .. import config, github
from ..agents import SESSION_VARIABLE
from ..base import ItmError, info
from . import candidates, settings as autopilot_settings

_COMMENT_EDITS = ("query($ids: [ID!]!) { nodes(ids: $ids) {"
                  " ... on IssueComment { id lastEditedAt editor { login } } } }")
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


def comment_edits(gh, node_ids):
    """{node id: editor login, or "" when unknown} of the comments that were
    edited, from GraphQL. An answer it cannot read is an ItmError."""
    edited = {}
    for start in range(0, len(node_ids), 100):
        ids = node_ids[start:start + 100]
        answer = gh.request("POST", "graphql", body={"query": _COMMENT_EDITS, "variables": {"ids": ids}})[2]
        good = isinstance(answer, dict) and not answer.get("errors")
        nodes = (answer.get("data") or {}).get("nodes") if good else None
        if not isinstance(nodes, list) or len(nodes) != len(ids):
            raise ItmError("GraphQL did not answer who edited the comments: the task is not given without it.")
        for node_id, node in zip(ids, nodes):
            if not isinstance(node, dict) or node.get("id") != node_id or "lastEditedAt" not in node:
                raise ItmError("GraphQL did not answer who edited a comment: the task is not given without it.")
            if node.get("lastEditedAt"):
                edited[node_id] = ((node.get("editor") or {}).get("login") or "").lower()
    return edited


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
    edited = comment_edits(gh, [comment["node_id"] for comment in mine]) if mine else {}
    kept = [c for c in mine if c["node_id"] not in edited or repo.is_approver(edited[c["node_id"]])]
    return kept, left + len(mine) - len(kept)


def render(item, repo, kind, comments, left):
    lines = ["# %s" % (item.get("title") or "").strip(), ""]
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
    info(render(item, repo, kind, comments, left))
    return 0
