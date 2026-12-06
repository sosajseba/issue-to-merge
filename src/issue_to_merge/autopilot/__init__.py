"""The autopilot: a script, not an agent, that takes approved issues and runs
one agent session per issue up to the pull request or the merge, behind the
same controls as a manual session.

  settings.py     catalog/autopilot.tsv and the ITM_AUTOPILOT_* settings
  candidates.py   approval, `## Depends on`, `## Zone` and what can be taken
  rounds.py       the pass: launch, watch, close, resume; pause, resume, stop, plan
  summary.py      what it did and what it cost

Each subcommand of `itm autopilot` is a module of this package with a
docstring (its help), configure(parser) and execute(args), registered in
SUBCOMMANDS of commands/autopilot.py.
"""
