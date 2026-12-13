"""What was not right but did not stop the work, in one line: the session
records it and goes on.

  itm report "<what happened, one line>" [--repo <repo>[@<n>]]

A file that should be there and is not, a credential that answered
strangely, a tool that failed without an error, a test that had to be run
twice. It does not stop the session and does not touch any issue: it goes to
.itm/reports.jsonl (repo, issue, time, version), after the content policy
(no credentials, no path of the work folder, no leak phrases),
and `itm autopilot summary` lists the reports of the period, grouped when the
same thing repeats. Without network.

Outside an autopilot session it is a manual one: --repo <repo>@<n> says
which repo and issue it was about, if any. In an autopilot session it is the
same as `itm autopilot report <n>`: the repo and the issue are the session's.
"""
from .. import reports


def configure(parser):
    reports.configure(parser)


def execute(args):
    return reports.execute(args)
