# The autopilot

[Leer en castellano](autopilot.es.md)

`itm autopilot` takes the issues you approve and runs one agent session per
issue, up to a pull request with a green CI or up to the merge, behind the
same controls as a manual session. It is a script, not an agent: it does not
interpret the issue. Every pass (one round) it watches the sessions it
launched, closes the ones that ended, resumes once one that died and
launches new ones up to the caps. What a session follows is
[the autopilot flow](https://github.com/sosajseba/issue-to-merge/blob/main/src/issue_to_merge/rules/flows/autopilot.md)
of the base rules.

Nothing runs until you set it up and turn it on. It never merges anything in
a repo you did not put in `catalog/autopilot.tsv`.

## Set it up

1. Choose the repos and who approves, in `catalog/autopilot.tsv` of the work
   folder, one row per repo, fields separated by a TAB:

   ```
   my-repo	your-login	pr	1
   ```

   | Field | What it is |
   | --- | --- |
   | repo | The name (of `ITM_GITHUB_OWNER`) or `account/repo` |
   | approvers | GitHub logins separated by commas: the autopilot takes only the issues they open ([approval](#approval)) |
   | mode | `pr` (the default when empty) or `merge` ([modes](#modes)) |
   | sessions | Sessions at the same time for that repo (1 when empty) |

   After them, options as `name=value`, each in a field of its own:

   | Option | What it does |
   | --- | --- |
   | `depends-on=<heading>\|...`, `zone=<heading>\|...`, `criteria=<heading>\|...` | Other headings read as `## Depends on`, `## Zone` and `## Acceptance criteria` (for issues written in another language) |
   | `nothing=<word>\|...` | Other words read as `Nothing` (or `None`) in `## Depends on` and `## Zone`: the word for "no dependencies" or "no zone" in the language of the issues, such as `nothing=Nada\|Ninguno`. The word counts whole: `Nada` and `Nada.` are nothing, `Nadador` is not |
   | `label-<role>=<name>` | The name of a label of the repo. The roles are `manual`, `on-hold`, `in-progress`, `needs-person` and `revert` |
   | `priority=<label>\|...` | The priority labels of the repo, from the most to the least urgent, such as `priority=blocker\|priority: high\|priority: low`: the order its issues are taken in ([order](#the-order-of-the-issues)). Without it, by number |

   Lines that start with `#` are comments. A malformed row stops the
   autopilot: nothing is taken from a catalog that cannot be read whole.

2. The global settings go in `itm.env` (or `.itm/config.env`):

   | Variable | Default | What it is |
   | --- | --- | --- |
   | `ITM_AUTOPILOT_SESSIONS` | 2 | Sessions at the same time, in total |
   | `ITM_AUTOPILOT_HOURS` | 2 | Hours a session may run before it is cut |
   | `ITM_AUTOPILOT_WARN` | 20 | Minutes before the cut at which the session is warned, once ([its time limit](#stopping-it-and-watching-it)) |
   | `ITM_AUTOPILOT_QUIET` | 20 | Minutes a session may stay quiet after its turn ended without `finish` |
   | `ITM_AUTOPILOT_STALE` | 24 | Hours without activity after which a pass reports an issue in progress elsewhere |
   | `ITM_AUTOPILOT_LAUNCHER` | `tmux` if installed | `tmux`, `headless` or `command` ([launchers](#launchers)) |
   | `ITM_AUTOPILOT_AGENT` | `claude` | The agent ([adapters](#adapters)) |

   The model and the effort of each session come from the levels of the base
   rules; an optional `catalog/models.tsv` changes them: which model each
   level is, and which level and effort each type of request gets, a new
   type included
   ([models](https://github.com/sosajseba/issue-to-merge/blob/main/src/issue_to_merge/rules/flows/models.md)).
   A malformed row stops the pass, naming the line, and `itm doctor` shows it.

3. `itm autopilot setup <repo>` shows the labels the repo is missing and, after
   your confirmation, creates them (`--yes` skips the question: only after you
   confirmed). `itm autopilot status <repo>` and `task <n> --repo <repo>` limit
   themselves to one repo. Until they exist nothing is launched there.
4. `itm autopilot status` shows what would be taken, what waits and why (an
   unfinished dependency, a zone that overlaps another session's, an
   approval that an edit dropped), without changing anything. `itm autopilot
   pass --dry-run` says what a pass would do.
5. Run the passes: `itm autopilot loop` in a terminal, or the system's
   scheduler ([schedulers](#schedulers)).

## Approval

An issue is taken only if it is open, one of the approvers of the repo
opened it, and no label keeps it out (`manual`, `on-hold`, `in-progress`,
`needs-person`). The script checks the author on GitHub, never by the text of
the issue.

The `approvers` list is how you decide whose issues are taken: there is no
wildcard for anybody, and no label approves an issue. An issue opened by
someone outside the list is never taken; if it is of interest, an approver
opens one of their own (it can link the original).

If someone who is not an approver edited the body after it was opened, the
approval falls and the issue waits.

A session does not see what anybody writes: `itm autopilot task <n>` gives it
the body and only the comments of the approvers (and not those an outsider
edited later). What it reads is the task, never a permission.

Images count too: paste a screenshot, better with marks on it, in the body or
in a comment of an approver, and the session gets it as a local file to open.
Say how to read it ("what is not marked stays as it is"). Only attachments
hosted by GitHub are downloaded, in PNG, JPEG, GIF or WebP, up to 10 MB each
and 20 images or 50 MB per issue; the text says which one was left out and
why. They are kept in `.itm/images/`, which git ignores, until the session is
merged, its worktree is cleaned up or, 30 days later, another image is
downloaded. In a manual session,
`itm read <repo> --issue <n>` gives the same.

An issue waits for the ones it names under `## Depends on` (numbers like
`#12, #13`) until they are done, and for an issue already in progress on the
same `## Zone` (paths in backticks), whoever runs it. Both fail closed: a
number it cannot resolve, or a section with text and no `#N`, leaves the issue waiting with
the reason. `revert` on a merged pull request, added by an approver, launches
a session that reverts it; its pull request carries a `## Retro` section: why
the reverted change got through and the control that would have stopped it,
with its level (code, check, verification, prose or review).

An issue whose whole `## Zone` is in paths a person merges (the ones
`itm merge` refuses: `.github/`, infrastructure, permissions, secrets, the
rows of `catalog/reserved.tsv` and of the repo's own
`.itm/catalog/reserved.tsv`, except those marked `kind`) is not taken either:
a session would only stop on arrival. The pass says why in one comment on the
issue, once, and `itm autopilot status` lists it as waiting. An approver adds
`manual`, or gives the go-ahead with a comment whose first line is
`/itm go-ahead`: then a session goes up to the pull request, and a person
merges it. With one path that is not reserved, the issue is taken as any
other. `itm issue` warns when it creates one like that without `manual`. From
a session, `itm comment` and `itm api` refuse to write the go-ahead and to edit
the text of an issue. They go by the mark of the session: a control for a
session that follows its rules, not a barrier for one that removes the mark.

`itm issue`, in a repo of the autopilot, refuses an issue it would take that
has no `## Acceptance criteria` (or a heading of the row's `criteria=`) with
at least one line (or it carries `manual`), and from an autopilot session an issue always carries `manual`:
the autopilot does not feed itself.

### The order of the issues

Reverts go first, then the issues by number. With `priority=` in the row of
the repo, the issues go by the position of their label in that list, and by
number within the same label:

- An issue with several of the labels counts as the most urgent one; an issue
  with none goes after all the listed ones.
- When the zones of two issues cross, the more urgent one is taken and the
  other waits for it, whatever their numbers.
- An urgent issue that waits only for a zone keeps its place: a less urgent
  one whose zone crosses its own waits too, with the reason, and one that does
  not cross it can start. An issue held for anything else (a dependency, a
  reserved zone, no approval) blocks nobody.

The label only orders the issues that passed every other check: it approves
nothing, skips nothing, and never stops a running session.
`itm autopilot status` shows it next to the title. A label of the list that
the repo does not have counts as any other missing one: nothing is launched
there until `itm autopilot setup <repo>` creates it. An empty or repeated
label, or one that is already the label of a role, is a malformed row.

### Several work folders on one repo

Two people can run the autopilot on the same repo, each from their own work
folder. Before it adds `in-progress`, a pass comments a marker with the id of
its work folder (random, kept in `.itm/autopilot/folder-id`). An
`in-progress` without a session is released as `needs-person` only when it is
this folder's: its last marker carries this folder's id, was written by this
folder's account, and the label was not removed after it. Any other one
(another folder's, or a person's who works the issue by hand) is left alone:
it is not taken, its `## Zone` counts as taken, and after
`ITM_AUTOPILOT_STALE` hours without activity on the issue the pass only says
so. `itm autopilot status` lists them, with their owner.

## Modes

- **`pr`** (the default): the session goes up to a pull request with its CI
  green and stops, with the link, as `needs-person`. `itm merge` refuses in its
  session. It is the mode to start in, and the one for a repo that is not
  yours.
- **`merge`**: it goes up to `itm merge`, with every control of the merge. A pull
  request that touches `.github/`, infrastructure, permissions, secrets or a
  path of `catalog/reserved.tsv` is still merged by a person: it stops with
  its link.

Whatever the mode, the script checks the end on GitHub: a merge counts only if
the pull request is merged and the issue is closed.

## Launchers

A launcher opens a session, says whether it is alive and closes it; only the
command launcher can also read its screen; tmux, and the command launcher
with its send template, can write a line to the session (the warning before
the hours cap). All of them start `itm autopilot _run <repo>@<n>` (an internal
wrapper, never run by hand) that sets the session marker
`ITM_AUTOPILOT_SESSION=<repo>@<n>` and starts the agent with an argument list,
without a shell.

The marker also signs what the session does: `itm commit` adds the trailer
`Autopilot-Session: <repo>@<n>` to each commit (the author stays the person
of `.itm/config.env`) and `itm push --pr` puts at the foot of the pull request
body who opened it and the same trailer. `git log
--format='%(trailers:key=Autopilot-Session,valueonly)'` lists them. Outside a
session, nothing is added.

| Launcher | Systems | You see and write to the session with |
| --- | --- | --- |
| `tmux` (the default where installed) | Linux, macOS | `tmux attach -t itm-autopilot`, one window per session |
| `headless` | Linux, macOS, Windows | `itm autopilot logs <repo>@<n> [--follow]`; you cannot write to it |
| `command` | Linux, macOS, Windows | The terminal application you work in (an IDE with terminal tabs, another multiplexer), through its command line |

A session nobody can see is a decision of the person: `headless` is used only
when `ITM_AUTOPILOT_LAUNCHER=headless` is set. Without tmux and without that
variable nothing is launched.

### The command launcher

`ITM_AUTOPILOT_LAUNCHER=command` drives any terminal application that has a
command line. You define it in `itm.env` (or `.itm/config.env`) with
templates: each one is a JSON list of arguments, run as a list, never
through a shell, from the work folder, with up to 60 seconds to answer.

| Variable | Required | What it does | Its exit code |
| --- | --- | --- | --- |
| `ITM_AUTOPILOT_COMMAND_OPEN` | yes | Opens a window that runs the session | 0: opened; anything else: the launch fails |
| `ITM_AUTOPILOT_COMMAND_ALIVE` | yes | Says whether the window is still there | 0: it is; anything else: it is not |
| `ITM_AUTOPILOT_COMMAND_ALIVE_KEY` | no | For an application whose alive template exits with 0 also for a window already closed and says inside its JSON answer whether it is there: where, with keys separated by dots (`result.terminal.connected`); the window is there only if the value there is `true`. An answer that is not JSON, or without that key, is a window that is not there | |
| `ITM_AUTOPILOT_COMMAND_CLOSE` | yes | Closes the window | 0: closed; anything else: a warning (a window kept for the person is tried again by the next pass) |
| `ITM_AUTOPILOT_COMMAND_READ` | no | Writes the text on the screen of the window to its output | 0: read; anything else: not read |
| `ITM_AUTOPILOT_COMMAND_SEND` | no | Writes a line to the window, as if typed, and Enter: the warning before the hours cap | 0: written; anything else: the next pass tries again |
| `ITM_AUTOPILOT_COMMAND_HANDLE` | no | Where the handle is in the JSON that the open template answers: keys separated by dots (`result.terminal.handle`) | |
| `ITM_AUTOPILOT_COMMAND_READY` | no | Says whether the application can open windows now (it is open), with up to 20 seconds to answer | 0: ready; anything else, or no answer in time: not ready |
| `ITM_AUTOPILOT_COMMAND_READY_KEY` | no | For an application that exits with 0 and says inside its JSON answer whether it is ready: where, with keys separated by dots (`result.runtime.reachable`); the value there must be `true` | |

The placeholders, inside any argument:

| Placeholder | In | What it becomes |
| --- | --- | --- |
| `{title}` | all but ready | The session, `<repo>@<n>` |
| `{folder}` | all | The work folder |
| `{command}` | open | The wrapper as one line: with POSIX shell quoting, or on Windows with the quoting of a program's arguments (`subprocess.list2cmdline`), which does not protect `& \| ^ %` from `cmd.exe`: there, prefer `{argv}` |
| `{argv}` | open | The wrapper as separate arguments; it must be a whole argument |
| `{text}` | send | The line to write, one argument |
| `{handle}` | alive, close, read, send | What the open template answered (trimmed: one line, not empty, not starting with `-`), or the value at `ITM_AUTOPILOT_COMMAND_HANDLE` |

The program (the first argument) is a plain name or path, without
placeholders. A placeholder a template does not take, a template that is not
a list of texts, or a required one missing stops the launch with the reason;
nothing is launched on a guess.

How a session goes:

1. The open template opens the window with `{command}` (or `{argv}`), and
   its answer gives the handle.
2. The wrapper writes its own pid in the session folder and waits; the
   launch writes the session and the wrapper starts the agent. A wrapper that
   does not start in 2 minutes, an open template that exits with an error,
   or an answer without the handle leave the session not launched, with the
   reason (the issue goes `needs-person`), and the wrapper never starts the
   agent. Each launch has its own token: a wrapper of an earlier launch that
   a slow terminal starts late never starts its agent.
3. The session is alive while the wrapper's process is (its pid and its
   start time, like the other launchers). It is cut the same way: Ctrl+C
   first, then the process tree. If the terminal does not start the wrapper
   leading its own process group, the Ctrl+C becomes a SIGTERM to the agent,
   and the cut reaches only the wrapper and the agent. On Windows the
   Ctrl+C (CTRL_BREAK) only reaches a session on the console of whoever
   cuts it: a session in another terminal is cut with its tree right away.
4. When it ends, the close template closes its window, if the alive
   template says it is still there.

With the read template, `itm autopilot status` shows the sessions that run
and what their screen says: `waits for a permission`, `working`, or `its
turn ended: it waits for the person`.

The ready template is for an application that is not always open. Each pass
runs it once, first; while it fails, the pass is like a pause: it launches
nothing and resumes nothing, the sessions that run are still watched, no
issue gets `needs-person`, and a session that died (closing the application
usually ends all of them) keeps its one resume for the first pass that finds
the application ready again, within `ITM_AUTOPILOT_HOURS`. The pass, `itm
autopilot status` and the autopilot line of `itm doctor` say why and since
when. Without the template, an application that is closed makes each launch
fail, and its issue becomes `needs-person`. The only placeholder it takes is
`{folder}`.

An example, for Orca (`orca-ide`): its `terminal show` exits with 0 also for a
tab that was already closed, with `"connected": false` in its answer, so the
alive template goes with its key; its `status` says inside whether the
application is running. For another application, the same shape with its own
commands:

```sh
ITM_AUTOPILOT_LAUNCHER=command
ITM_AUTOPILOT_COMMAND_OPEN=["orca-ide", "terminal", "create", "--worktree", "path:{folder}", "--title", "itm {title}", "--command", "{command}", "--json"]
ITM_AUTOPILOT_COMMAND_HANDLE=result.terminal.handle
ITM_AUTOPILOT_COMMAND_ALIVE=["orca-ide", "terminal", "show", "--terminal", "{handle}", "--json"]
ITM_AUTOPILOT_COMMAND_ALIVE_KEY=result.terminal.connected
ITM_AUTOPILOT_COMMAND_CLOSE=["orca-ide", "terminal", "close", "--terminal", "{handle}", "--tab", "--json"]
ITM_AUTOPILOT_COMMAND_READ=["orca-ide", "terminal", "read", "--terminal", "{handle}", "--screen"]
ITM_AUTOPILOT_COMMAND_SEND=["orca-ide", "terminal", "send", "--terminal", "{handle}", "--text", "{text}", "--enter", "--json"]
ITM_AUTOPILOT_COMMAND_READY=["orca-ide", "status", "--json"]
ITM_AUTOPILOT_COMMAND_READY_KEY=result.runtime.reachable
```

### Sessions opened by hand: `itm sessions watch`

The same templates follow the sessions that you, or a main session, open by
hand in that application (several in parallel, one per issue), which the
autopilot does not watch:

```sh
itm sessions watch fix-login=<handle> docs-api=<handle>
```

`<handle>` is what the open template answered for that window, and the title
is a name of your own for the line it prints. Every 15 seconds
(`--interval`) it asks each window whether it is still there (the alive
template), reads its screen (the read template, required: without it the
command stops and says so) and classifies it with the screen patterns of the
work folder's agent (`ITM_AGENT`, or `--agent`: Claude Code, in `agents.py`,
Codex, in `codex.py`, or Grok Build, in `grok.py`; another agent adds its own):

| State | When |
| --- | --- |
| `asks for a permission` | The agent waits for the person to approve something |
| `waits for the person` | The session wrote `FOR THE PERSON: <what to do>` at the start of a line, and neither a prompt line with text nor a new message of the session came after it |
| `working` | A step is running: the spinner with its counter |
| `waiting on something of its own` | No step running, but commands, monitors or subagents of its own run in the background |
| `idle` | None of the above, in two reads in a row |
| `no terminal` | The alive template says the window is not there (without that template, the read failed) |
| `read error` | The read hung or failed |
| `finished` | The session recorded its end with `itm sessions finish` and is idle (below) |

It prints `HH:MM:SS <title>: <state>` only when a state changes, and never
what the screen says: the screen is external content. It ends only when
every session finished (`--rounds N` stops after N reads): leave it running
in the background, in Claude Code with the Monitor tool, from the moment the
first session opens until the last one is done, and read the screen of a
session at each change of its state.

A session that finished its request (its pull request merged or closed, its
journal entry recorded) says so as its last step, with the title it is
watched with (whoever launches it tells it):

```sh
itm sessions finish fix-login --pull-request app#42 --journal journal/requests/2026-12-12-fix-login.md
```

It checks, failing closed, that the pull request is merged or closed on
GitHub and that the journal entry is committed and, with a journal remote,
pushed, and records the end in `.itm/sessions/finished/<title>.json`. When
the watch sees that session idle with its end recorded, it checks the pull
request on GitHub again, closes its tab with the close template
(`ITM_AUTOPILOT_COMMAND_CLOSE`; without it, or if it fails, it says to close
it by hand), prints `<title>: finished` and a line with what is left:
`still watched: <title> (<state>), ...`, or `none left: every session
finished`, and then it ends. If the check fails, the session stays `idle`
and `<title>: finish not verified: <why>` says so once per reason. It never
gives the session another request: continuing is up to whoever launched
it. An autopilot session ends with `itm autopilot finish` instead. A work folder whose sessions write that line in
another language sets it with `ITM_PERSON_MARK` (for example
`ITM_PERSON_MARK=PARA LA PERSONA:`); `FOR THE PERSON:` is recognized too.

## Schedulers

- `itm autopilot loop [--every 10m]`: a pass now and then one every few
  minutes, in the foreground, on every system. Ctrl+C stops the passes, not
  the sessions.
- `itm autopilot install [--every 10m] [--enable]`: writes the scheduler of
  the system for this work folder and says how to turn it on; `--enable` turns
  it on, which is your call.

  | System | Scheduler |
  | --- | --- |
  | Linux | A systemd user timer and service in `~/.config/systemd/user/`, with `KillMode=process` |
  | macOS | A LaunchAgent in `~/Library/LaunchAgents/`, with `AbandonProcessGroup` |
  | Windows | A task of the Task Scheduler, run while you are logged on |

  In all of them the sessions outlive the pass that launched them. The
  command prints how to turn the scheduler off.

Two passes never overlap: a pass takes the lock of the autopilot or ends.

## Stopping it, and watching it

- `itm autopilot pause [--reason <text>]`: launches nothing new; what runs is
  still watched. `itm autopilot resume` goes on.
- `itm autopilot stop [--reason <text>]`: pauses and cuts the sessions that
  run, with Ctrl+C first so that `itm mutate` restores its file. The next pass
  leaves the cut ones as `needs-person`.
- It pauses by itself when two sessions in a row die in under two minutes
  (something is broken: the agent, its login), and it does not launch with the
  work folder off its default branch, not clean
  or with commits that are not pushed, with the budget of the agent
  reached, or with the ready template of the command launcher failing (nor
  does it resume then). A session that passes `ITM_AUTOPILOT_HOURS` is cut and its
  issue becomes `needs-person`.
- A session is followed, costed and resumed by the agent it was launched
  with (its record's), even if `ITM_AUTOPILOT_AGENT` changed meanwhile: if
  that agent cannot be used, or cannot tell which session is the one it
  launched (a Codex fork), the resume waits and is not spent. Its usage is
  counted once: the row of the resume has what it consumed until then, and
  the row of the close only what came after, in tokens and in USD (a USD
  figure below the one counted started again with the resumed process, and
  is taken as it is).
- A session knows its time limit, so it can pace its work and end with a
  clean handoff instead of being cut midway: its prompt (and the one that
  resumes it) says when it started and when it is cut, every `itm` command
  it runs says on stderr how much is left (`autopilot session demo@7: 35 min
  left of 2 hours (cut at 15:30)`), and once it has `ITM_AUTOPILOT_WARN`
  minutes or less left (half the hours, if that is less) the pass
  writes it a warning, once: with tmux, or
  with the send template of the command launcher. A headless session cannot
  be written to, and sees only the line of its commands. The cut stays as
  the hard backstop.
- A session that ends as `needs-person` with its process alive (it ran
  `finish --needs-person`, the merge it claimed is not one, or it ended its
  turn and stayed quiet) is not cut, with the tmux and the command
  launchers: its agent waits at the end of its turn and its window stays
  open, so you can read what it tried and write to it. It does not count in
  `ITM_AUTOPILOT_SESSIONS` nor in `ITM_AUTOPILOT_HOURS`, and the quiet check
  does not apply to it: another issue is launched in its slot. Each pass
  looks at it again, and once the issue is closed or loses `needs-person`
  it cuts it (Ctrl+C first) and closes its window; if the close fails (the
  terminal does not answer), the next pass tries again. If you close its
  window yourself, it is forgotten. `itm autopilot stop` does not cut these;
  one cut by the hours cap or by `stop` is closed as before.
  `itm autopilot status` lists them apart from the running ones.
- `itm autopilot status` (what would be taken), `itm autopilot summary
  [--days N] [--quality]` (what it did, what stopped it, the cost,
  whether what was merged got it right and what the sessions reported
  without stopping) and the autopilot line of
  `itm doctor`, which reads the last pass without the network.

### What stopped it, and what the issue could have avoided

A session that stops says the cause, from a fixed list: `itm autopilot finish
<n> --needs-person "<reason>" --cause <cause>`. `reserved` (infrastructure or
a reserved path), `too-big` and `decision` (one the issue leaves open) are
what the issue could have said; `ci`, `tool` (a tool or policy of itm),
`merge` (only the merge is missing) and `other` are not. When to use each one
is in the rules of the session (`.itm/rules/flows/autopilot.md`, "When to
stop").

`itm autopilot summary`, with or without `--quality`, shows the stops of the
period by cause and the share of its sessions with one the issue could have
avoided, next to the same number of days before:

```
Stops for the person: 3, in 3 of 12 sessions, by cause:
  2x reserved (avoidable from the issue)
  1x unknown
  Avoidable from the issue: 2 of 12 sessions (17%), against 1 of 9 sessions (11%) in the 7 days before; unknown causes are not counted as avoidable: 1 now, 0 before.
```

- A session that stopped, was answered in its window and went on to the merge
  counts as merged and also as a stop.
- A session that only asked in its terminal (its turn ended with the line for
  the person, `FOR THE PERSON:` or `ITM_PERSON_MARK`) counts as one stop with
  the cause `unknown`, however long the talk was. It is read from its transcript when it is closed, with
  Claude Code and Codex; Grok's has no times, so there only the stops recorded
  with `finish` count.
- `session` is the stop the pass decided: the session was cut, died, went
  quiet without asking, or claimed a merge that is not one.
- A row of the history from before the causes shows as `unknown`: the cause is
  never guessed from the text of the reason.

### Whether the merges got it right

To decide with data what `itm merge` may merge on its own, `itm autopilot
summary` ends with the quality of what the autopilot merged alone, of
everything `itm merge` merged and, apart, of what the person merged on GitHub,
to compare against:

- `itm merge` records every merge in `.itm/merges.jsonl`: the CI rounds (the
  distinct heads of the branch that ran the pull request CI), the hours from
  the pull request opened to the merge, the version it ran with, the
  autopilot session, if any, and who merged it (`by`: `itm`).
- An own pull request the person merged on GitHub goes in too, as `by:
  person`: `itm ci <repo> <n> --wait-merge` records it when it sees the merge,
  and `itm autopilot summary --quality` first catches up the own pull requests
  merged in the period that have no row (in the repos of the log, of
  `catalog/repos.tsv`, of `catalog/autopilot.tsv` and the work folder's own).
  A row without `by` is from before: `itm merge` wrote it.
- Each session keeps the version it ran with and, merged, the hours from the
  issue to the merge, in its history row.
- The version is the package version and, when the work folder is a git
  repository, its commit (`0.3.0+1a2b3c4d5e6f`): with more than one in the
  period, the quality is also shown per version, to compare before and after
  a change of rules.
- Reverted pull requests come from the history without the network (a revert
  session). With `--quality`, the summary also reads GitHub, GET only and once
  per pull request: the revert label or a merged pull request titled
  "Revert" that names it marks it reverted, and an issue with the `bug`
  label, opened after the merge, that names it counts as a bug it caused.
  What GitHub said is kept in `.itm/quality/aftermath.jsonl`, so the targets
  below use it without reading GitHub again.

### The targets: speed against quality

After the quality, the summary pairs one speed target with one quality target,
over the last 30 days against the 30 before (when the log is shorter, it says
how many days the earlier window covers), and names the quadrant of the two by
two they fall in, with a suggestion. It decides nothing.

- **Speed:** the share of the merged own pull requests that merged without
  the person (`by: itm`: autopilot and manual sessions), overall and per repo,
  and the median hours from the pull request opened to the merge. A revert
  pull request of the autopilot is left out: it corrects another merge. The
  person's merges reach the log only through `itm ci --wait-merge` and the
  catch-up of `--quality`, back `--days`: each catch-up that read every repo
  is kept in `.itm/quality/caught-up.jsonl`, and the windows are compared
  only when consecutive catch-ups cover both up to the last day (otherwise it
  says from when they are covered; `itm autopilot summary --quality --days
  60` covers them once).
- **Quality:** the share reverted or with a bug after, over those judged: a
  revert session, or what `--quality` read on GitHub (in this run or kept from
  an earlier one, with when it looked). A bug takes time to show up: a clean
  look counts only when it was made 7 days or more after the merge.
  `--quality` still reads only the pull requests of its `--days`, so a merge
  never looked at, or looked at too early, counts as not judged until a run
  whose `--days` covers it looks again (`--days 60`: both windows).
- **Waiting for the person:** of what the person merged, the median hours from
  ready to the merge. Ready is the later of two hand-overs before the merge:
  the first `itm merge` of the last head that reached the classifier (every
  other control passed, CI green, in `.itm/classify/decisions.jsonl`), and
  the last autopilot session that ended `needs-person` with that pull
  request. The line says how many had one.
- **The two by two**, with the person's merges caught up in both windows and
  at least 10 merged and 10 judged in each (otherwise it says there is too
  little data, and why). Slower: the share without the person fell more than
  5 points, or the median to merge grew more than 25% and by half an hour or
  more; when the share and the median disagree, slower wins. Worse: the share
  reverted or with a bug after grew more than 5 points. Faster (or the same) and not worse: keep going. Faster and
  worse: add tests or controls for what got through, the retro of each one
  (`.itm/rules/flows/improvements.md`). Slower and not worse: look for the new
  bottleneck; the line gives the CI rounds, the `itm sync-main` runs of the
  autopilot sessions and the wait for the person of each window. Slower and
  worse: tighten (more goes to the person) until it recovers.
- **The classifier:** titled by what is true now: "in shadow" while
  `catalog/classify.tsv` does not approve the current instructions with the
  model that answers them (the one of the last decision kept with the model
  of the catalog, as `itm merge` compares it), "deciding" with the approval
  (digest, model and the evaluation it cites) once it does, and "approved,
  not asked yet" while the catalog approves the current instructions but no
  kept decision says which model answers them. Of the pull requests of the last 30 days
  that carry a decision (the one `itm merge` recorded in its row of the log
  or, for what the person merged, the last kept decision before the merge, in
  shadow when the catalog does not approve its instructions and the model
  that answered it), the
  counts of each decision by who merged and what happened after (reverted,
  with a bug after, clean, not looked at). A window that holds both states
  says so, with the dates of the merges of each state, and splits the counts
  in shadow and deciding. Then the date and result of the last
  `itm classify evaluate`, or that there is none.

It reads the log of merges, the history of the autopilot, the decisions, the
evaluations and the approvals of the classifier and its two files in
`.itm/quality/`: no network call of its own.

### What the sessions reported without stopping

A session has two ways out: merged, or `needs-person`. What was not right but
did not stop it (a file that should be there and is not, a credential that
answered strangely, a tool that failed without an error, a test that had to
be run twice) is reported in one line, and the session goes on:

```
itm autopilot report 7 "the instance of the worktree had no seed: ran itm seed again"
itm report "itm ci --wait returned no runs twice before the first one" --repo app@42
```

The first is for an autopilot session (its prompt says the command exists and
when to use it), the second for a manual one: `--repo <repo>@<n>` says which
repo and issue it was about, if any. In an autopilot session the repo and the
issue are the session's, and another one is refused. It does not end the
session and does not touch the issue or its labels. The line passes the
content policy (no credentials, no path of the work folder, no leak phrases:
one that does not pass is refused and nothing is recorded)
and goes to `.itm/reports.jsonl` with the repo, the issue, the time, the
version and whether the session was the autopilot's or manual. Without
network.

`itm autopilot summary` lists the reports of the period, grouped when the same
thing repeats across sessions (case, spacing and numbers do not count), the
most repeated first, with the sessions that reported it: the same thing in
several sessions is a broken environment, not a bad issue.

`itm report` and `itm autopilot report` are allowed in the permissions of a
manual session that `itm init` writes: a work folder from before gets them
with the next `itm init`.

### Who merges, by what the change does

`itm merge` also asks a classifier (`itm classify --help`): a model reads the
diff of the head, isolated (no tools, no connectors, no settings), and says
whether the session may merge it or the person has to, by what it changes:
credentials, permissions, the controls and what publishes are the person's
whatever the file; a test, a retry, a message or a rename is the session's
even inside a reserved file. It fails closed. It decides only after `itm
classify evaluate --part held-out` passed over pull requests already merged,
next to what happened to them (of those that touch a reserved path, the ones
it gives to the session had no more bugs after than those that touch none,
which `itm merge` already merges alone), and the person added the row it prints to
`catalog/classify.tsv`: then a person decision stops the merge, and a session
decision lets go the paths of `catalog/reserved.tsv` marked `kind`. Until
then it runs in shadow: its decision shows in `itm merge` and in the log of
merges, and changes nothing. The decision of a head is kept and reused only
while the same model answers: when an alias such as `sonnet` moves to a new
model, that one is asked again, and it needs its own evaluation and row.

The evaluation draws its sample before any model is asked. It takes every
pull request of the part that was reverted or had a bug after; up to half of
the places left go to good ones that touch a reserved path, and the rest to
the other good ones. In each group the order is a digest of the repo and the
number, so a few new merges replace at most as many of the sample. As the two
groups are not taken in the same proportion, in the shares of bugs each good
one counts for those of its group that were not taken. To compare two models,
`itm classify evaluate --part held-out --same-as <run> --model <model>` runs
over the pull requests of an earlier run (it prints its name at the end) and
shows both side by side: how many each one gave to the session, where they
disagree and what happened after to those. That run only compares: it approves
nothing.

### What catching up with the default branch cost

Two sessions that touch the same files clash at merge time: the second one
brings in the default branch (`itm sync-main`), solves the conflict and runs
tests and CI again. To tell whether the `## Zone` of the issues is worth it,
when a session is closed its history row keeps, read from its transcript:

- how many times it ran `itm sync-main`;
- the minutes and the tokens (its subagents' included) spent after its pull
  request was ready, its first `itm merge` attempt, and those of the whole
  session, to give their share.

`itm autopilot summary` shows them per session (`[2 sync-main; after ready
14.0 min (30%), 120000 tokens (25%)]`, or `never ready` without a merge
attempt) and in total for the period. A session whose transcript could not
be read has none, and a resumed one is read only when it is closed.

The state is in `.itm/autopilot/`: `sessions/<repo>-<n>/`, `history.jsonl`,
`pause` and `last-pass.json`, among other files of its own.
It is never versioned.

An issue that stopped as `needs-person` is taken again when you remove its
worktree and branch and the label.

## What a session cannot do

The session runs in its own worktree, with the marker above. With it, `itm
branch`, `itm commit`, `itm sync-main`, `itm push` and `itm merge` refuse
another repo; `itm issue` adds `manual`; `itm api` neither creates issues nor
touches labels; nothing adds `revert`. The permission hook of the agent
approves what a manual session would ask you, and denies `gh`, `curl` and
`wget`, the connectors (MCP), `terraform plan` and `apply`, and editing the
work folder outside `repos/`. The controls come from the installed package, not
from the clone the session edits; the rules the session reads are the copy in
`.itm/rules/` of the work folder (`itm init` refreshes it after an upgrade);
and the autopilot neither launches nor resumes a session while the work
folder (when it is a git repository) is off its default branch, has
uncommitted changes or has commits that are not on origin: a change that was
not reviewed and merged does not judge the sessions. The reason shows in the
pass and in `itm autopilot status`.

The work folder can add its own denials in `catalog/autopilot-deny.tsv`: a
command its sessions never run, such as a cloud command that runs a script on a
remote machine, which is infrastructure in practice. Two columns separated by
TAB, a regular expression searched in the command (case ignored) and the
reason the session gets, with comments (`#`) and blank lines:

```
# pattern	reason
aws\s+ssm\s+send-command	it runs a script on the remote machine: the person does it
```

It only adds: the denials above are checked first and still apply. A
malformed row (not two columns, an expression that does not compile or one
that matches an empty command) makes the hook deny every request, and the
pass launches and resumes nothing, naming the line; `itm doctor` shows it.

## Adapters

An adapter (`src/issue_to_merge/agents.py`) is what the autopilot needs from a
coding agent. It gives five things:

| What | Method | Contract |
| --- | --- | --- |
| The command of a session | `command(root, session_id, prompt, model, effort, resume=False)` | An argument list: a new session, or the same conversation resumed. Never a shell line |
| The permission gate | `prepare(root)` and `denials` | A control of the agent itself, not the session's text, that denies `gh-curl-wget`, `work-folder` and `connectors` (`REQUIRED_DENIALS`) |
| The model and the effort | `models` (level `small`, `medium`, `large`) and `model_for(request_type)` | From the levels of the base rules, or from `catalog/models.tsv` (`use_catalog`) |
| The cost | `cost(session_id)` | What a finished session consumed, or `None` |
| A budget (optional) | `budget(state_dir)` | `None`, or `(allowed, reason)`; without the figure nothing is launched |

It may also give `not_launchable(root, launcher)` (why no session can be
launched from this work folder with this launcher; the pass asks it before
taking any issue and before a resume, so a launch that would fail never
takes one nor spends a resume), `activity(session_id)` (whether the turn ended and when the
last activity was, so a quiet session is detected; without it only the hours
cap ends it) and `environment()` (variables the session needs, never a
credential). An agent that names its sessions itself gives `agent_id(session_id)`
(the id it gave the session, once found: the pass keeps it in the record) and
`bind(session_id, agent_id)` (the pass gives it back on every later pass, and
the adapter follows that session and no other), and `resume_blocked(session_id)`
(why the session cannot be resumed now but may be later: the pass asks it
before spending the resume).

Outside the autopilot, an adapter may give the permission settings of a
manual session: `manual_settings_path(root)` (the agent's own settings file in
the work folder), `write_manual_settings(root)` (create it, or add only what is
missing and keep the person's entries) and `manual_settings_problems(root)`
(what `itm doctor` flags). For Claude Code the same file carries the hooks of
a manual session (`itm agent-hook`: the key rules and `itm update` when it
opens, the key rules after a compaction, no branch made with git by hand); in
an autopilot session they do nothing. An adapter whose `manual_settings_path` returns
`None` has none: `itm init` and `itm doctor` report its manual sessions as
unprotected. `manual_notes()` gives lines that `itm init` and `itm doctor`
print about what a manual session of the agent gets from those settings and
what not.

An adapter without a settings file can open its manual sessions through an
itm command instead (`manual_launcher`, Codex: `itm codex`): `itm init` and
`itm doctor` name that command instead of reporting them unprotected.

**It fails closed:** an adapter whose gate cannot deny each control of
`REQUIRED_DENIALS` is not launched (`require_gate`). A session ends by running
`itm autopilot finish <n> --merged <pr>` or `--needs-person "<reason>" --cause
<cause>`, for any
agent; the script verifies it on GitHub.

The first adapter is Claude Code (`ITM_AUTOPILOT_AGENT=claude`), with its
permission hook (`itm autopilot permission`, called by the agent). Its
settings: `ITM_AUTOPILOT_CLAUDE_COMMAND` (the executable, `claude`),
`ITM_AUTOPILOT_CLAUDE_SMALL`, `_MEDIUM` and `_LARGE` (the model of each level,
`haiku`, `sonnet` and `opus` by default; they win over a `level` row of
`catalog/models.tsv`) and `ITM_AUTOPILOT_WEEKLY_CAP` (a
percentage of the weekly usage of the subscription from which nothing is
launched; off by default). To add another agent, write its adapter, register it
in `ADAPTERS`, and prove its gate with the tests of `tests/test_agents.py`.

### Codex

The second adapter is the Codex CLI (`ITM_AUTOPILOT_AGENT=codex`, and
`ITM_AGENT=codex` for `itm sessions watch`), in `src/issue_to_merge/codex.py`,
checked with codex-cli 0.177.4. Its settings: `ITM_AUTOPILOT_CODEX_COMMAND`
(the executable, `codex`) and `ITM_AUTOPILOT_CODEX_SMALL`, `_MEDIUM` and
`_LARGE` (`gpt-6-luna`, `gpt-6.2-sol` and `gpt-6.3-astra` by default; they win
over a `level` row of `catalog/models.tsv`). The effort goes as Codex's
`model_reasoning_effort`, with the same names.

| What | How |
| --- | --- |
| The session | The interactive Codex, `codex [PROMPT]`, with `--sandbox danger-full-access` and `--ask-for-approval never` (like Claude Code's auto mode: nobody answers a question), and the work folder trusted for that run (`-c projects=...`), so it does not stop to ask |
| The permission gate | `-c hooks.PreToolUse=...` and `hooks.PermissionRequest`, with no matcher: `itm autopilot permission --agent codex` runs before every tool call and denies with the same rules as Claude Code's hook (a shell command is read as a Bash command, each file of a patch as an edit, an `mcp__` tool as a connector). It is on the command line, never in a file of the person; `--enable hooks` turns the hooks on even if the person's configuration turns them off, and `--dangerously-bypass-hook-trust` runs it without waiting for the person to trust it. A request of a shell tool (`exec_command`, `shell`, `write_stdin`...) without a command it can read is denied. Without the session marker it still decides: it never lets a request through for lack of it, nor a request without a tool. If the hook fails or cannot run at all (the interpreter, the package), it ends with exit code 2, which Codex takes as a block for either event. The bypass of the trust would also run any hook of a project layer, so a work folder with a `.codex/` in a project layer is not launched or resumed, without reading what it holds: the layers are the folders from the first one up with `.git` down to the work folder (every folder up to the root of the disk without a `.git`), and the root marker is fixed on the command line (`-c project_root_markers=[".git"]`) so Codex reads those same ones. The person's own Codex home does not count. A repo in `repos/` is not a layer of a session started at the work folder |
| No connectors | The hook denies any `mcp__` tool: that is what holds. On top, `-c mcp_servers={}` and `--disable` of `apps`, `plugins`, `remote_plugin`, the browser and computer use, so they are not offered |
| Every call through the hook | In Codex 0.177 the model calls its tools from code mode (`exec`): the shell (`exec_command`) and `apply_patch` inside it still go through the hook one by one, checked on a real session. `--disable unified_exec` (terminals that take input later): each shell call is one command the hook reads whole |
| The session id | Codex does not take one up front: itm writes its own id at the end of the first prompt (`[itm session <uuid>]`) and finds the rollout whose first task message (after the context Codex records) ends with it, in `~/.codex/sessions` (or `$CODEX_HOME/sessions`). The first time it is found, its Codex id goes to the record, and from then on only that session is followed: a fork (another session with a copy of the first task, tag included) is never followed, costed or resumed. Before that, with more than one session with the tag, none is taken (it fails closed), and the resume waits without being spent. A resume is `codex resume <Codex id> <prompt>`, with the same options |
| The cost | The tokens of the `token_usage_record` lines of the session's rollout and of its subagents' (each response once). Codex records no price: `cost_usd` is empty and `itm autopilot summary` shows only the tokens |
| The activity | The turn ended when the last turn event of its rollout is `task_complete`; the last activity is when a rollout of the session was last written |
| The helpers | The ones of a Claude Code session, from the same files (`helpers.py`), written before each launch and resume (nothing with `ITM_AGENT=none`). The skills `development` and `request` in `.agents/skills/` of the work folder, where Codex reads the skills of a project, as they are (a file the person edited is kept, as `itm init` does). The helper agents `explorer`, `output-reader` and `reviewer` as roles of subagents, `-c agents={...}` (the whole table for that run: the person's own roles are not offered): each with the instructions of its definition, the Codex model of its level (`haiku` is `small`, `sonnet` is `medium`), its effort and `sandbox_mode = "read-only"`, in a file of `.itm/autopilot/codex-agents/`; Codex has no tool that only reads, so a reader is told to read through the shell with commands that only read. A `.agents/skills/` that Codex would read as the project's and is not the work folder's (one in a folder above it, without a `.git` in the work folder) or the person's (`~/.agents`) stops the launch, like a `.codex/`: a repo does not bring its skills into a session. Checked on a real session: it quoted the `development` skill and ran `reviewer`, which read the diff and the code and reported the bug |
| The screen | `itm sessions watch` and `itm autopilot status` know Codex's screen: the approval dialog, `Working (12s • esc to interrupt)`, the line for the person after the bullet `•` (answered by a new message of the session or by a message of the person, not by the composer's placeholder) and background terminals |

A manual session: `itm codex` (instead of `codex`), in the work folder or in
any folder inside it (a clone of `repos/`, a worktree), opens the interactive
Codex with the same protection as an autopilot session, and nothing written
in `~/.codex/config.toml`:

| What | How |
| --- | --- |
| The rules of the work folder | `project_root_markers=["itm.env"]`: the project is the work folder, so Codex reads its `AGENTS.md`, and the one of each folder down to the current one, also from `repos/<repo>` (with its default marker, `.git`, it would stop at the repo's root) |
| The permission hook | `itm autopilot permission --agent codex --manual` on every tool call, failing closed (exit code 2 when it cannot run). It denies what the autopilot's hook denies (`gh`, `curl` and `wget`, `terraform plan` and `apply`, the connectors, `catalog/autopilot-deny.tsv`), with the rule `work-folder` of a manual session (the patch tool edits only `repos/`, `journal/`, `.itm/wt/` and the temporary folder, and never a `.git/`, `.codex/`, `.claude/` or `.agents/` inside them), plus the deny list of a manual Claude Code session: its command entries (the environment, the URL of a remote, skipping the git hooks...) on each simple command, also after assignments and prefixes (`FOO=1`, `time`, `sudo`), with the program's folder and quotes taken out, and inside what `bash -c`, `sh -c` or `eval` run; its file entries (`.env`, `*.pem`, `~/.ssh/`..., and `/proc/*/environ`) on an edit, on another tool's path and on the words of a shell command, with `~` and variables expanded and redirections cut, except `itm show-config` and `itm terraform-state` (they mask what they read). It reads the words of a command: a path built while it runs (a glob, `find -exec`) is not seen. A branch created with git by hand in a repo of the work folder (`git switch -c`...) is denied too, naming the `itm branch` to use. With the marker of an autopilot session, the autopilot's rules apply on top |
| No approvals | `--ask-for-approval never` and `--sandbox danger-full-access`: what the hook does not deny runs, like a Claude Code session in auto mode; Codex's hooks cannot ask the person (a `PreToolUse` hook only denies), so what a manual Claude Code session asks (`git push`, `itm comment`...) runs |
| Hook trust | `--dangerously-bypass-hook-trust` for this run, with the hook written on its command line; it refuses to open when a folder from the work folder down to the current one has a `.codex/` of its own, which Codex would read as a project layer and whose hooks it would run. The work folder is a trusted project for this run only |
| No connectors | `mcp_servers={}` and the features of apps, plugins, the browser and computer use off, as in an autopilot session |
| The helpers | The skills in `.agents/skills/` of the work folder and the helper agents as roles, as in an autopilot session, written before Codex opens (not with `--dry-run`). Codex reads the work folder's skills from any folder inside it; it refuses to open when a folder below the work folder down to the current one (a repo, `repos/`) has a `.agents/skills/` of its own, and the hook denies an edit of a `.agents/` inside a repo. Checked on a real session opened in a clone: the `development` skill and `reviewer` |

`--model`, `--effort`, `--resume <id or name>` and a first prompt pass to
Codex; `--dry-run` prints the command line. `itm init` and `itm doctor` say
that a manual session opens with `itm codex`; a bare `codex` gets none of
this. What a Claude Code session gets by itself and a Codex one does not: the
key rules in its context when it opens and after a compaction, and `itm
update` when it opens. There, `AGENTS.md` still asks for both.

What it does not do:

- **The weekly cap:** Codex has no call that reads the week's usage before
  launching. With `ITM_AUTOPILOT_WEEKLY_CAP` set, nothing is launched; take it
  out to launch Codex sessions without a cap.
- **The catch-up figures** of `itm autopilot summary` (`sync-main` and the
  minutes after the first `itm merge`): Claude Code only.
- **The classifier of `itm merge`:** it does not run with Codex; an agent
  that cannot classify gives every pull request to the person.
- **The `headless` launcher:** the interactive Codex needs a terminal; use
  `tmux` or `command`. With `headless`, and with a `.codex/` in a project
  layer, the pass takes no issue and resumes no session, and says why (a
  resume not done is not spent).
- A command that writes through the shell (a redirection, `sed -i`) is not
  read as an edit, as with Claude Code: the rule covers the patch tool. A
  patch written through the shell (`apply_patch <<'EOF'`) is read as one only
  when Codex intercepts it and sends it to the hook as a patch.

### Grok Build

The third adapter is Grok Build (`ITM_AUTOPILOT_AGENT=grok`, and
`ITM_AGENT=grok` for `itm sessions watch`), in `src/issue_to_merge/grok.py`,
checked with grok 2.0.21. Its settings: `ITM_AUTOPILOT_GROK_COMMAND` (the
executable, `grok`) and `ITM_AUTOPILOT_GROK_SMALL`, `_MEDIUM` and `_LARGE`
(`grok-4.6`, `grok-4.7` and `claude-opus-5-6` by default; they win over a
`level` row of `catalog/models.tsv`). Grok Build serves models of several
providers (`grok models` lists them): a level can name any of them, as long as
the plan includes it (Grok asks the person otherwise, and the watcher reports
that session as waiting for the person). The effort goes as
`--reasoning-effort`, with the same names.

| What | How |
| --- | --- |
| The session | The interactive Grok, `grok --session-id <uuid> [PROMPT]`, with `-m <model>`, `--permission-mode dontAsk`, `--trust` and `--no-memory`; allow rules for reading, searching, the shell, subagents, the web, and edits only in `repos/` of the work folder and the temporary folder (only `repos/` when the temporary folder holds the work folder) |
| Its own home | Each session runs with `GROK_HOME` at `.itm/autopilot/grok-home` in the work folder (outside git: the work folder stays clean), with the login of the person passed by its path (`GROK_AUTH_PATH`, the file is never read by itm). itm writes that home before each launch: the work folder trusted, automatic updates off, the MCP servers of Claude and Cursor off (`[compat.*] mcps = false`), the account's managed MCP connectors and their gateway tools off (`[managed_mcps]`), workflows and memory off, and the permission hook. The home's `disabled-hooks` (the hooks turned off in `/hooks`, which `grok inspect` does not show) is deleted before each launch and resume. The Grok variables that change its configuration, trust, hooks, permissions or connectors (`GROK_CONFIG`, `GROK_FOLDER_TRUST`, `GROK_CURSOR_HOOK_ENTRIES`, `GROK_MANAGED_MCPS_ENABLED` and the like) get fixed values in the session and in the check, and any other `GROK_` variable goes empty in both, so both see the same Grok. The person's user-level Claude hooks, which Grok reads, still run, as in a Claude Code session |
| The permission gate | Grok's own rules on the command line deny `gh`, `curl` and `wget` (also by path or inside `bash -c`) by themselves, and also the plain `terraform plan` and `apply`, every `mcp__` tool and reading the person's `auth.json`. The `PreToolUse` hook of its home, with no matcher, runs `itm autopilot permission --agent grok` (the program and its arguments, no shell, with Python's `-I` so a module left in the work folder does not take the place of the package) before every tool call and denies with the same rules as Claude Code's hook: a shell command as a Bash command, each file tool (`write`, `search_replace`, `Write`, `StrReplace`, `Delete`...) as an edit, with the path Grok resolved too, any other tool that names paths (except the ones that only read) as an edit of each, an `mcp__` or `server__tool` tool or an MCP dispatcher as a connector, and the code tool (`Execute`) and a request it cannot read whole (truncated, without a tool) are denied. It has `failClosed = true`: if the hook cannot start or fails, Grok refuses the call (checked on a real session: every call refused). The edits outside `repos/` are held by the hook: in a terminal, `dontAsk` asks before such an edit instead of refusing it |
| What its home loads | Before each launch or resume, `grok inspect --json` from the work folder, with that home: the work folder trusted, our hook loaded from the home once and no other hook from there, no MCP server, no hook of the project (a `.grok/` or `.claude/` hook of the work folder) other than the two of a manual session that `itm init` writes, which do nothing here, no configuration layer of the work folder, no policy that keeps only managed hooks (`allow_managed_hooks_only`, which would skip ours), no Claude settings file Grok can read (the ones it lists and their neighbours, the user's, the managed one, and the `.claude/` of the work folder and of each folder above it) with an allow rule for every tool, an MCP tool or an edit outside `repos/` and the temporary folder, or with a `defaultMode` other than `default`, `dontAsk`, `plan` or `auto` (`bypassPermissions` allows every tool), and no agent definition that declares `mcpServers`, hooks or such a `permissionMode`. A plugin it finds enabled (the person's, or one of Claude's it reads) is turned off in that home, stays off for the next launches, and the check runs again; whatever is still there, nothing is launched or resumed, and the pass says why |
| The session id | Grok takes it up front: `--session-id <uuid>` for a new session and `--resume <uuid>` for a resume, the same id, with the same options |
| The cost | `grok usage <id>` with that home: the tokens of each model the session used (input without the cached part, cached, cache creation, output) and the price in dollars only when Grok reports one (`costUsdTicks`; with a subscription it does not) |
| The activity | The session's transcript in that home (`agent-host/projects/*/agent-transcripts/<id>/<id>.jsonl`): the turn ended when the last message is the agent's with only text; the last activity is when the transcript was last written |
| The helpers | Grok reads the skills and the helper agents of `.claude/` as they are, also with the session's home (checked on a real session: the `development` skill and `reviewer`, with the checks of what its home loads passing). A helper agent names a Claude Code model (`haiku`, `sonnet`), which a Grok plan may not include (Grok then refuses to spawn it): `--rules` tells the session the Grok model of each one's level (`explorer` and `output-reader` with the `small` one, `reviewer` with the `medium` one), and it spawns them with it |
| The weekly cap | `grok usage --json` gives the share of the week used (`usedPercent`) and when it resets; with `ITM_AUTOPILOT_WEEKLY_CAP` set, nothing is launched from that share up, or if it cannot be read |
| The screen | `itm sessions watch` and `itm autopilot status` know Grok's screen: the approval card (`3 (●) Yes, proceed`, `2/4:select`), another card that asks the person (a model the plan does not include), the status row with its spinner and `[stop]`, the line for the person (answered by a new message of the session or a prompt of the person), the background row (`◎ 1 command · 2 monitors still running`) |

What it does not do:

- **The catch-up figures** of `itm autopilot summary`: Claude Code only.
- **The stops only asked in the terminal:** its transcript has no times; the
  ones recorded with `finish` count.
- **The classifier of `itm merge`:** it does not run with Grok; an agent that
  cannot classify gives every pull request to the person.
- **The MCP servers of a plugin:** plugins are turned off in the session's
  home, and a work folder whose Grok still loads one, or any MCP server, is
  not launched.
- **The `headless` launcher:** the interactive Grok needs a terminal; use
  `tmux` or `command`.
- **A manual session:** `itm init` writes the same `.claude/settings.json` as
  for Claude Code, which Grok reads (its deny, ask and allow rules), with
  `AGENTS.md`, `CLAUDE.md` and the helper agents and skills of `.claude/`
  (a helper agent names a Claude Code model: with a plan that does not
  include it, the session has to spawn it with a Grok model). It
  does not get Claude Code's auto mode: what no rule decides goes to Grok's
  own mode (auto-review by default), and in always-approve an ask rule asks
  only for a shell command. `itm init` and `itm doctor` say so. Of the hooks
  in that file, in a folder Grok trusts, it runs the one that stops a branch
  created with git by hand, and `itm update` when the session opens, but not
  the key rules: by its documentation, what a `SessionStart` hook prints does
  not reach the model, and it does not run after a compaction. There,
  `AGENTS.md` still asks for the base rules to be read.
- A command that writes through the shell (a redirection, `sed -i`) is not
  read as an edit, as with Claude Code: the rule covers the file tools.
