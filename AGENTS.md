# AGENTS.md

Instructions for any coding agent (and any person) working on this
repository.

## What this is

issue-to-merge is a command line tool (`issue-to-merge`, short form `itm`)
that gives coding agents a guarded delivery circuit: work branch, commit,
push, pull request, CI and merge, with controls that fail closed. It is
being ported, module by module, from a private workspace; each part arrives
as one issue and one pull request.

| Path | What is there |
| --- | --- |
| `src/issue_to_merge/cli.py` | Entry point: dispatches each command to its module |
| `src/issue_to_merge/commands/` | One module per command |
| `src/issue_to_merge/base.py` | Shared basics: `ItmError`, output encoding, reading a text (`read_text`), whether a person is at the terminal (`is_terminal`) |
| `src/issue_to_merge/config.py` | The work folder (`itm.env` marks it) and its configuration (`itm.env`, `.itm/config.env`) |
| `src/issue_to_merge/policy.py` | The content policy: credentials, local paths, leak phrases (the base ones and those of `catalog/leak-phrases.tsv`) and agent configuration paths; profiles per repo |
| `src/issue_to_merge/mask.py` | The allow-list mask of configuration files, Terraform state and outputs |
| `src/issue_to_merge/credstore.py` | The credential store: Windows Credential Manager, the macOS Keychain (`security`), `systemd-creds --user` on Linux |
| `src/issue_to_merge/gitutil.py` | Running git, always with its arguments as a list |
| `src/issue_to_merge/github.py` | The GitHub API client: token from the store, never sent to another origin; answers that are not JSON are not shown; and the download of a file, without a token or redirects |
| `src/issue_to_merge/images.py` | The images of an issue as local files (`itm autopilot task`, `itm read --issue`): which addresses are downloaded, the limits and the folder `.itm/images/` |
| `src/issue_to_merge/published.py` | What the GitHub commands share: repo names and the policy applied to a text before it is published |
| `src/issue_to_merge/repos.py` | The repos of the work folder (`repos/`, worktrees in `repos/.wt/`), identity, hooks path, SSH and branch policy |
| `src/issue_to_merge/hooks.py` | The git hooks: the controls, the profile by real location, and the scripts `itm hooks` writes in `.itm/hooks/` |
| `src/issue_to_merge/session.py` | The mark of an autopilot session (`ITM_AUTOPILOT_SESSION`), the refusal to run on another repo and the trailer `Autopilot-Session` of its commits and pull requests |
| `src/issue_to_merge/locks.py` | Locks between sessions in `.itm/locks/`: a lock of the system on a file that is never deleted, released when its process ends |
| `src/issue_to_merge/ssh.py` | git over SSH: the state of the agent and which account GitHub recognizes the key as |
| `src/issue_to_merge/proxy.py` | The proxy of `itm measure`: connects only to public addresses that are not of this machine |
| `src/issue_to_merge/measure.mjs` | The browser part of `itm measure` (Playwright, run by node) |
| `src/issue_to_merge/verify.mjs` | The browser part of `itm verify` (the repo's Playwright, run by node) |
| `src/issue_to_merge/instances.py` | Instances of the local environment: the declarations of `catalog/instances.tsv`, the repo's script and the reservations in `.itm/instances/` |
| `src/issue_to_merge/psqlcheck.py` | The check of a seed file handed to psql (`itm seed` with the seed input `psql`): what makes psql run a system command is refused |
| `src/issue_to_merge/testenv.py` | The test environment of a repo (`.itm/test-env/<repo>.env`), the copy's instance on top, and the suite locks (`catalog/serial-suites.tsv`) |
| `src/issue_to_merge/processes.py` | Processes started by itm: the fingerprint of their start time (a reused pid is not the same process), the interrupt and the cut of the tree, shared by `itm test`, `itm mutate` and the autopilot |
| `src/issue_to_merge/launchers.py` | The launchers of the autopilot (tmux, headless, command): open, alive and close a session, read the screen (command), and the wrapper `itm autopilot _run` |
| `src/issue_to_merge/cleanup.py` | Cleanup of merged work branches, local and remote, and of their worktrees |
| `src/issue_to_merge/agents.py` | What the autopilot needs from a coding agent (the adapter: command, permission gate, model per request, cost, budget), the Claude Code adapter and its permission hook (`itm autopilot permission`), and the permission settings of a manual session that `itm init` writes and `itm doctor` checks |
| `src/issue_to_merge/codex.py` | The Codex CLI adapter: its command with the hook on the command line, the Codex id of a session from its rollouts, cost in tokens, activity and screen patterns, and a manual session (`itm codex`): its command line and the rules of its hook |
| `src/issue_to_merge/grok.py` | The Grok Build adapter: its command with Grok's own deny rules, the private home with the fail-closed hook and its check (`grok inspect`), cost and weekly cap from `grok usage`, activity and screen patterns |
| `src/issue_to_merge/classify.py` | The classifier of `itm merge`: who merges a pull request by what it changes. Its instructions are `classify.md`, its fixed cases `classify_cases.py`; a change to any of them, to `commands/merge.py`, `commands/classify.py` or `merges.py` is always the person's |
| `src/issue_to_merge/targets.py` | The targets of the quality report (`itm autopilot summary`): speed against quality over two windows, the two by two, the wait for the person and the classifier in shadow; the cache of what GitHub said of each pull request |
| `src/issue_to_merge/suppressions.py` | The check suppressions a pull request adds (`eslint-disable`, `# noqa`...), their reason and the markers of `catalog/suppressions.tsv`, for `itm merge` |
| `src/issue_to_merge/rulecheck.py` | The references of the rules that no longer resolve (`itm doctor --rules`): commands, options, catalogs, settings, links and paths; `tests/test_rules.py` runs it on the base rules |
| `src/issue_to_merge/branchguard.py` | The branch created with git by hand in a repo of the work folder: reads a Bash or PowerShell command and says the `itm branch` to use; for `itm agent-hook git-branch` and the hook of `itm codex` |
| `src/issue_to_merge/finish.py` | How an autopilot session ends (`itm autopilot finish`) and the check of that end on GitHub |
| `src/issue_to_merge/repocatalog.py` | The catalog rows a repo carries for itself (`.itm/catalog/` of the repo): reading them, and which work folder rows repeat them |
| `src/issue_to_merge/catalog.py` | The catalog of repos of the work folder (`catalog/repos.tsv`) and the cache of the account's repos (`.itm/repos-cache.json`) |
| `src/issue_to_merge/autopilot/` | The autopilot: its configuration (`catalog/autopilot.tsv`, `ITM_AUTOPILOT_*`), the approval and the candidates, the zones reserved for the person (`reserved.py`), and one module per subcommand of `itm autopilot` (registered in `SUBCOMMANDS` of `commands/autopilot.py`) |
| `src/issue_to_merge/rules/` | The base rules that ship with the package (`AGENTS.md` and `flows/`): `itm init` copies them to `.itm/rules/` of the work folder. `key-rules.md` is the short version a session has in context by itself (`commands/agent_hook.py`): its table and its bullets are word for word those of `AGENTS.md`, which `tests/test_agent_hook.py` checks |
| `docs/` | Documentation of contracts a repo can meet (`instances.md`), the autopilot (`autopilot.md`: configuration, approval, modes, launchers, schedulers, the adapter interface) and the guide to try it on a Mac (`macos.md`), in English and Spanish |
| `docs/demo/` | The demo of the README: `demo.py` runs the real circuit against a local remote and the fake GitHub of the tests and draws `circuit.svg`; `tests/test_demo.py` checks it is up to date |
| `examples/` | Minimal repos that meet those contracts, used by the tests |
| `tests/` | Unit and end-to-end tests (`unittest`), and `parallel.py`, which runs them one module per process |
| `.github/workflows/test.yml` | CI: Linux, macOS and Windows, Python 3.8 and the newest (3.8 on Linux, in a container), and the package (sdist and wheel) installed in a clean environment |
| `.github/workflows/publish.yml` | Publishes the package on PyPI when a release `v<version>` is published, with trusted publishing (environment `pypi`) |

## Rules for the code

- **Python 3.8+ and the standard library only.** No runtime dependencies. No
  syntax or library calls newer than 3.8 (`str.removeprefix`, `list[str]`,
  `match`, `importlib.resources.files`...).
- **One module per command** in `commands/`: its docstring is the long help,
  `configure(parser)` adds the options and `execute(args)` returns the exit
  code. Register it in `COMMANDS` in `cli.py`. Expected failures raise
  `ItmError`; the CLI prints the message and exits with 1.
- **Controls fail closed.** When a check cannot decide (a file it cannot read,
  an answer it does not understand), it refuses; it never lets the operation
  through.
- **git always with its arguments as a list**, never through a shell.
- **English** in code, messages, help and docs. `README.es.md` is the
  Spanish translation of `README.md`: change both together.
- **The base rules name only real commands.** The Commands table in
  `src/issue_to_merge/rules/AGENTS.md` marks each one `available` or
  `coming (#<issue>)`, and `tests/test_rules.py` checks it against `COMMANDS`:
  the pull request that adds a command marks it `available`, and one that
  changes how a command is used updates the rules that describe it.
- **Credentials are never shown, copied, passed as arguments or written to a
  file**, not even in tests: tests use fake tokens and fake servers.

## Tests

```sh
PYTHONPATH=src python -m unittest discover -s tests -t . -v
```

(On Windows PowerShell: `$env:PYTHONPATH="src"; python -m unittest discover -s tests -t . -v`.)

The CI runs them with `python tests/parallel.py` (same environment): each
module in its own process, as many at once as CPUs, the output of each one
whole when it ends and the slowest modules at the end. It is faster on a
machine of your own too.

- Every change comes with its tests, and a test that is meant to catch a bug
  must fail without the fix.
- **Neutral fixtures:** no real people, organizations, repositories, e-mails
  or local paths. Use `example.invalid`, `octo-org/demo` and temporary
  folders.
- Tests never reach the network and never touch a real repository: they build
  disposable repos, remotes and servers in a temporary folder.
- **Tests that hold on a slow runner** (Windows starts processes and writes
  files slower, and a test that passes on Linux by milliseconds fails there):
  - a time limit that is not what the test checks has ample margin (30 s or
    more); only a test of something that never ends uses a short one;
  - a file that another process reads is written aside and renamed when it is
    complete, so it is never read half written;
  - a CI failure that does not come from the change can be run again to go
    on, but it becomes an issue naming the test: running it again without one
    leaves the flaky test in place.
- Code that only exists on one system is tested on that system: the CI runs
  Linux, macOS and Windows. The real Windows Credential Manager and the real
  macOS Keychain are only touched on a CI runner (the Keychain, in a
  temporary keychain the test creates and deletes).
- The real-browser test of `itm measure` runs only with node and
  `ITM_TEST_PLAYWRIGHT=<folder of an installed playwright package>` (with its
  Chromium); run it when you change `proxy.py` or `measure.mjs`. The same
  variable runs the real-browser test of `itm verify` (with
  `@axe-core/playwright` next to it for the accessibility check); run it
  when you change `verify.mjs` or `commands/verify.py`.

## Branches and pull requests

- Never commit to `main`. Work on `feature/<slug>` or `fix/<slug>`, and every
  change reaches `main` through a pull request with a green CI.
- One issue, one pull request. The pull request says `Closes #<n>`.
- Changes to `.github/` are reviewed and merged by a maintainer.
- The CI only runs on GitHub-hosted runners. This repository is public: never
  add a self-hosted runner.

## Releases

- The version lives in `src/issue_to_merge/__init__.py` and changes through a
  pull request like any other change: the last one before the release, not a
  pull request of its own. Every pull request runs the six jobs of the CI, and
  one that only changes the number adds nothing.
- A release is published on GitHub with the tag `v<version>`;
  `.github/workflows/publish.yml` builds it and publishes it on PyPI. A tag
  that is not the version of the package is refused.
