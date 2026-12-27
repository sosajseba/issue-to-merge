# issue-to-merge

[![test](https://github.com/sosajseba/issue-to-merge/actions/workflows/test.yml/badge.svg)](https://github.com/sosajseba/issue-to-merge/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/sosajseba/issue-to-merge/blob/main/LICENSE)
![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)

[Leer en castellano](https://github.com/sosajseba/issue-to-merge/blob/main/README.es.md)

**Guarded delivery for coding agents.** From an issue to a merged pull
request, behind controls that fail closed and that no agent can talk its way
around.

<p align="center">
  <img src="https://raw.githubusercontent.com/sosajseba/issue-to-merge/main/docs/demo/circuit.svg" alt="itm in a terminal: a work branch, a commit the hooks refuse because it has a token, the fixed commit, the push with its pull request, a merge refused while the CI runs, the green CI and the merge" width="100%">
</p>

<sub>Recorded from the real <code>itm</code>, against a local remote and a fake GitHub API:
<code>python docs/demo/demo.py</code> draws it again, and a test keeps it up to date.</sub>

## Why

Coding agents already write good code. The risky part is everything after
the code: the branch, the commit, the push, the pull request, the CI and the
merge. A rule written in a prompt is a suggestion; a long session forgets it,
and a confident model argues past it.

issue-to-merge moves those rules out of the prompt and into git hooks and a
command line tool. **The tool decides whether the next step is allowed, not
the model.** The same controls hold for every agent and every person, every
time.

## What it does

- **Fail-closed git hooks.** Identity, work branches only (never a commit on
  `main`), no credentials and no local machine paths in the content, the
  commit messages or the text of a pull request, nor phrases that name the
  work folder as the parent repo (in another language too: you add yours in
  `catalog/leak-phrases.tsv`). When a check cannot decide, it refuses.
- **A guarded merge.** `itm merge` only merges a pull request that is yours,
  whose head is the commit you pushed, with every CI run green and the branch
  up to date. Changes to `.github/`, permissions, secrets or infrastructure are
  merged by a person, and so are the paths you reserve per repo in
  `catalog/reserved.tsv`. A repo listed in `catalog/mutations.tsv` also needs
  an `itm mutate` run, every mutation red, on the head. A check suppression
  the pull request adds (`eslint-disable`, `@ts-ignore`, `# noqa`, `//nolint`
  and the like, plus yours in `catalog/suppressions.tsv`) goes to a person,
  unless it carries its reason on the same line: agents copy the exceptions
  they read. A repo can carry
  those rows itself, in its own `.itm/catalog/`, for every work folder that
  clones it: the work folder's rows only add to them. Every merge is
  recorded, and `itm autopilot summary` tells whether what was merged without
  a person got it right: reverts, bugs it caused, CI rounds, time to merge.
- **Credential custody.** The GitHub token lives in the operating system
  store (Windows Credential Manager, the macOS Keychain, `systemd-creds` on
  Linux) and is read
  inside the tool's own process. No command prints it; the agent never sees
  it.
- **Secret masking.** Configuration files, pull request diffs and Terraform
  state are shown through an allow-list mask: the agent reads the shape, not
  the secrets.
- **Mutation checks.** `itm mutate` proves that a test catches the change it is
  meant to catch, then restores the file byte for byte.
- **Parallel sessions.** One worktree per issue and, if the repo has one, one
  instance of the local environment per worktree (database, ports), so
  several agents work on the same repo without stepping on each other. See
  [docs/instances.md](https://github.com/sosajseba/issue-to-merge/blob/main/docs/instances.md).
- **Evidence.** `itm verify` captures an interface change in a real browser
  (with an accessibility check), `itm measure` the page load of a site, and
  `itm usage` the tokens each model consumed.
- **An autopilot.** `itm autopilot` takes the issues you approve and runs one
  agent session per issue, up to a green pull request or up to the merge,
  behind the same controls, with a pause and a stop, the launchers and
  schedulers of the three systems, and a launcher defined by commands for
  the terminal application you work in. Its permission hook denies what a
  session must never do on its own, plus the commands you list in
  `catalog/autopilot-deny.tsv`. Its commits and pull requests carry the
  trailer `Autopilot-Session: <repo>@<n>`, so you can tell them from yours.
  The sessions you open by hand through the same launcher are followed with
  `itm sessions watch`, left running in the background while they work: one
  line per change of state (asks for a permission, waits for the person,
  working, idle...), never what the screen says; a session that ends with
  `itm sessions finish` is reported finished and its tab is closed. See
  [docs/autopilot.md](https://github.com/sosajseba/issue-to-merge/blob/main/docs/autopilot.md).

It works with any agent that reads `AGENTS.md`: Claude Code, Codex, Grok
Build, Cursor, Copilot and others. The autopilot and `itm sessions watch`
launch and follow Claude Code, Codex and Grok Build sessions; what Codex does
not get yet (a price, the weekly cap, the classifier of `itm merge`) is in
[docs/autopilot.md](https://github.com/sosajseba/issue-to-merge/blob/main/docs/autopilot.md#codex),
with its manual sessions opened by `itm codex`,
and what Grok Build does not (the classifier of `itm merge`, the MCP servers
of plugins, Claude Code's auto mode in a manual session) in
[docs/autopilot.md](https://github.com/sosajseba/issue-to-merge/blob/main/docs/autopilot.md#grok-build). Python 3.8+ with the standard library only: nothing to
install besides git and Python. The CI tests it on Linux, macOS and Windows.

## Install

From [PyPI](https://pypi.org/project/issue-to-merge/):

```sh
pipx install issue-to-merge
# or
uv tool install issue-to-merge
```

You get two commands: `issue-to-merge` and its short form, `itm`.

It runs on Linux, macOS and Windows. The GitHub token is kept by the
operating system: on Linux it needs systemd 256 or newer (`systemd-creds`);
on macOS it goes to your login Keychain; on Windows, to the Credential
Manager. Trying it on a Mac for the first time:
[docs/macos.md](https://github.com/sosajseba/issue-to-merge/blob/main/docs/macos.md).

## Quick start

```sh
itm init my-work
cd my-work
itm setup                          # your git identity and GitHub account
itm credentials set github-pat     # in your own terminal, never from an agent
itm clone my-repo                  # into repos/, with identity and hooks
itm doctor                         # the state of everything, without network
```

Then open your agent in `my-work` and bring it an issue.

`itm init` creates your **work folder**: the place where you and your agents
operate your repos. It holds your local rules (`AGENTS.md`), the catalog of
your repos, what you know about them and a journal of requests; the repos are
cloned inside it, in `repos/`. The tools and the base rules come from the
package; the work folder is yours and stays private. `itm catalog search`
looks in the catalog and, after `itm catalog refresh`, also in a cache of
every repo of your GitHub account, marking the ones the catalog lacks.

The journal is its own git repository (`itm journal init`), with a private
remote if you want a copy off the machine (`itm journal remote --create
<name>`, which audits its history before the first push). Each session commits
only its own entries with `itm journal commit`, which pushes them at once and
waits for another session that is committing: several agents write the
journal at the same time without stepping on each other.

The work folder can be a git repository of yours too, and its changes (local
rules, knowledge, catalog) follow the same circuit as a repo under the
reserved name `work-folder`: `itm branch work-folder --branch feature/<slug>
--task "..." --worktree` puts the branch in `.itm/wt/<slug>`, so the folder
does not switch branch while other sessions read its rules, and `itm commit`,
`push`, `ci` and `merge` take it as `work-folder@<slug>`. `itm merge` leaves to
you what decides the controls: the agent permissions (`.claude/`), `.itm/`,
`itm.env`, the catalogs that relax the controls or the autopilot
(`profiles.tsv`, `reserved.tsv`, `mutations.tsv`, `autopilot.tsv`,
`autopilot-deny.tsv`, `suppressions.tsv`) and what `catalog/reserved.tsv` lists for `work-folder`.
Its CI is yours to add: without one, `itm merge` only merges a change of
documentation. `itm update` removes the worktree once its branch is merged.

The base rules are what your agent follows: how a request is handled
(understand, classify, record, execute, close), the branches, what needs your
confirmation before acting outside, what the hooks control, how credentials
are kept and how the work folder learns from its mistakes. `itm init` copies
them to `.itm/rules/` and your `AGENTS.md` points to them; run it again after
an upgrade. Your own rules go in `AGENTS.md`.

A long session compacts its conversation, and with it the rules your agent
had read. So in Claude Code the **key rules load by themselves**: `itm init`
adds two hooks to `.claude/settings.json`. When a session opens, is resumed or
is compacted, the short version of the base rules goes into its context; when
it opens, `itm update` runs too, and without network the session opens anyway
and says so. And a branch created with git by hand in one of your repos
(`git switch -c`, `git checkout -b`, `git branch <new>`), in Bash or in
PowerShell, is stopped with the `itm branch` command to use. A work folder you
already have gets them with `itm init`; `itm` has to be on the `PATH` of your
agent. Codex (`itm codex`) gets only the stop of the branch; Grok Build, that
and the update, not the key rules ([details](https://github.com/sosajseba/issue-to-merge/blob/main/docs/autopilot.md#grok-build)).

`itm init` also writes `knowledge/issue-template.md`, the template of an issue
the autopilot can take (what happens today, what should happen, acceptance
criteria to walk through, out of scope, depends on, zone). It is yours: a
second run keeps it as you edited it, and the improvements flow points to it.

`itm init` also writes the **permissions of a manual session** of your agent
(for Claude Code, `.claude/settings.json`). They **deny** reading `.env`
files, private keys, credential files (`~/.ssh` included) and secret files
(`*.secret`, `secret-data/`), dumping the environment (`env`, `printenv`),
printing the URL of a remote, the git credential helper settings,
`gh auth login`, raw Terraform state and outputs (`itm terraform-state` reads
them masked) and skipping the git hooks (`--no-verify`, `core.hooksPath`);
they **ask** before `curl`, `wget`, `gh`, `git push`, a write through
`itm api`, `itm review`, `itm comment`, `itm clone` and an edit of `.claude/`
or `.itm/`; and they **allow** the `itm` commands that the go-ahead to a plan
already covers (`branch`, `commit`, `push`, `ci`, `merge`...) and those that
only read. They are a guardrail, not a sandbox: the file rules cover the
agent's file tools, not a `cat` through the shell, and the base rules forbid
both. Run again on a folder that has them, it keeps your entries and hooks and only
adds what is missing; `itm doctor` warns when one of its entries is gone. An
agent without such settings (or `ITM_AGENT=none`) is reported as unprotected:
its manual sessions rely only on the hooks and on you.

For your agent (Claude Code, Grok Build or Codex; `ITM_AGENT` in `itm.env`,
or `none`), `itm init` also installs three helper agents on a smaller model and medium effort,
with read-only tools: an **explorer** that finds where something is and returns
the paths and the lines, an **output reader** that reports each failing case of
a saved test, `itm mutate` or CI output, and a **reviewer** that checks a diff or an analysis
against the code without knowing your session's conclusion. And two skills,
**request** and **development**, that point to the flows. What they return is
verified by the main session before it states it. A helper you edit is kept;
`itm doctor` lists what is installed. Codex takes the same ones in its own
form: the skills in `.agents/skills/`, and the helper agents as roles of its
subagents on the command line of `itm codex` and of the autopilot.

## Commands

| | |
| --- | --- |
| **Work folder** | `init`, `setup`, `credentials`, `doctor`, `hooks`, `catalog`, `clone`, `update`, `update-repos` |
| **The circuit** | `branch`, `commit`, `push`, `sync-main`, `ci`, `merge` |
| **GitHub** | `issue`, `comment`, `review`, `read`, `api` |
| **Checks** | `audit`, `mutate`, `test`, `verify`, `measure` |
| **Autopilot and sessions** | `autopilot`, `sessions`, `report` |
| **Local environment** | `instance`, `seed`, `local` |
| **Reading safely** | `show-config`, `terraform-state`, `pdf`, `usage` |

`itm --help` lists them and `itm <command> --help` explains each one.

## Roadmap

The first version is complete: the hooks, the whole circuit, the GitHub
commands, the checks and parallel sessions with their instances, published
on PyPI, and now the autopilot. Next: more agents for the autopilot (today
Claude Code).

## Built with agents

This project is developed with coding agents, under the same rules it ships:
every change after the first commit arrived through an issue, a work branch, a pull request with a
green CI and a guarded merge. Contributions made with
agents are welcome: see [CONTRIBUTING](https://github.com/sosajseba/issue-to-merge/blob/main/CONTRIBUTING.md).

## License

[MIT](https://github.com/sosajseba/issue-to-merge/blob/main/LICENSE) © Juan Sosa
