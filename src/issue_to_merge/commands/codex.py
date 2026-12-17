"""Open a manual Codex session in the work folder, with the protection of a
manual Claude Code session.

  itm codex                          a new session in the current folder
  itm codex "what to do"             with its first prompt
  itm codex --model M --effort high  with a model and an effort
  itm codex --resume <id|name>       the same conversation, resumed
  itm codex --dry-run                print the command line, without opening

Run it in the work folder or in any folder inside it (a clone of repos/, a
worktree). It runs the interactive Codex (ITM_AUTOPILOT_CODEX_COMMAND,
`codex` by default) in that folder with:

  - the work folder as the project (project_root_markers = itm.env): Codex
    reads its AGENTS.md, and the one of each folder down to the current
    one, wherever the session opens; with its default marker (.git) a
    session in repos/<repo> would read only the repo's;
  - the itm permission hook on every tool call
    (`itm autopilot permission --agent codex --manual`), which denies what a
    manual session must not do and fails closed: gh, curl and wget (GitHub
    goes through itm, localhost through itm local), terraform plan and
    apply, editing the work folder outside repos/, journal/ and .itm/wt/,
    the connectors, the extra denials of catalog/autopilot-deny.tsv, and the
    deny list of a manual Claude Code session (the environment, the URL of a
    remote, skipping the git hooks, secret files such as .env or *.pem);
  - no approval prompts and no sandbox: what the hook does not deny runs,
    like a Claude Code session in auto mode;
  - no MCP server, connector, plugin, browser or computer use;
  - the helpers of a Claude Code session, from the same definitions: the
    skills development and request, written in .agents/skills/ of the work
    folder (where Codex reads a project's skills; a file you edited is
    kept), and the helper agents explorer, output-reader and reviewer as
    roles of subagents (`-c agents=...`, the whole table for this run), each
    with its instructions, the Codex model of its level, its effort and a
    read-only sandbox, written in .itm/autopilot/codex-agents/;
  - the hook trusted for this run only, and the work folder as a trusted
    project for this run only. Nothing is written in ~/.codex/config.toml:
    another folder, or a bare `codex`, keeps the person's own configuration.

Because the trust of the hooks is bypassed for this run, it refuses to open
when a folder from the work folder down to the current one has a .codex/ of
its own: Codex would read it as a project layer and run any hook it brings.
It also refuses when one of those folders below the work folder has a
.agents/skills/ (a repo's skills): a repo does not bring its own skills into
the session.

A bare `codex` in the work folder gets none of this. A command that writes
through the shell (a redirection, sed -i) is not read as an edit; the rule
covers the patch tool, as with the autopilot. The deny list is read on the
words of a command: a path built while it runs (a glob, find -exec) is not
seen.
"""
import os
import subprocess
import sys

from .. import agents, codex, config
from ..base import ItmError


def configure(parser):
    parser.add_argument("prompt", nargs="?", default=None, help="the first prompt of the session (optional)")
    parser.add_argument("--model", default=None, help="the model (default: the one of your Codex configuration)")
    parser.add_argument("--effort", choices=agents.EFFORTS, default=None,
                        help="the reasoning effort (default: the one of your Codex configuration)")
    parser.add_argument("--resume", default=None, metavar="SESSION",
                        help="resume a Codex session by its id or its name")
    parser.add_argument("--dry-run", action="store_true", help="print the command line and do not open Codex")


def execute(args):
    root = config.require_root()
    cfg = config.load(root)
    adapter = codex.Codex(cfg)
    argv = codex.manual_command(adapter.executable, root, os.getcwd(), model=args.model, effort=args.effort,
                                resume=args.resume, prompt=args.prompt)
    if os.environ.get(agents.SESSION_VARIABLE):
        raise ItmError("This is an autopilot session (%s): a manual session is opened by the person."
                       % agents.SESSION_VARIABLE)
    if args.dry_run:
        print(" ".join(agents._shell_line([word]) for word in argv))
        return 0
    for line in codex.prepare_helpers(root, cfg, adapter.models):
        print("helper   %s" % line)
    sys.stdout.flush()
    try:
        if sys.platform.startswith("win"):
            return subprocess.call(argv)
        os.execvp(argv[0], argv)
    except OSError as error:
        raise ItmError("Codex could not be started (%s): %s. Install it, or set ITM_AUTOPILOT_CODEX_COMMAND."
                       % (argv[0], error))
    return 0
