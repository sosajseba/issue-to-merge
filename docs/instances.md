# Instances of the local environment

*[Español](instances.es.md)*

Several agent sessions can work on the same repo at once, each in its own
worktree (`itm branch <repo> --branch fix/<n>-<slug> --worktree`). Code is
isolated by the worktree; the local environment is not: two sessions that
run their tests against the same database, the same buckets or the same
ports step on each other. Instances fix that. Each worktree gets a number
from 1 to 9, and the repo creates, for that number, its own database,
buckets and ports.

issue-to-merge chooses the number, keeps it and passes it. The repo does
the work, through a small contract that any repo can meet with a script.

## The contract

Declare the repo in `catalog/instances.tsv` of your work folder: three
columns separated by TAB, and a fourth one if the repo has `--seed`.

```
# repo	script	URL variable (- if none)	seed input (optional)
my-app	dev.sh	APP_URL	psql
```

Or the repo declares itself, for every work folder that clones it: the same
row without the repo, in `.itm/catalog/instances.tsv` of the repo (read from
its clone in `repos/`). Then a row of the work folder for that repo has to
say the same, or every command that uses instances refuses; `itm init` and
`itm update` say when it repeats the repo's and can be removed.

- **script**: a path inside the repo, with forward slashes (a link that
  points outside is refused). A `.sh` runs with bash (on Windows, the one of
  Git for Windows, never the WSL one), a `.py` with the Python that runs
  itm, anything else directly. It runs with the copy of the repo as its
  current folder, with a time limit per call.
- **URL variable**: the variable of `--env` that holds the address of the
  app, for the commands that open it in a browser; `-` if there is none. A
  repo that serves more than one front end (an app and an admin console,
  each on its port) lists their variables separated by commas, the default
  one first: `APP_URL,CONSOLE_URL`. An empty or a repeated name is refused.
- **seed input**: what `--seed` does with the file, for `itm seed`.
  `psql` if it hands it to psql (`psql -f -`, `docker exec -i ... psql`):
  itm checks the file first (below). `other` if it reads it some other way
  (sqlite3, an HTTP call) and checking it is its own business. Without this
  column, `itm seed` refuses: it cannot know whether the file reaches a
  shell. The other commands do not need it.

The script understands these calls. `N` goes from 1 to 9; `0` is the default
environment, the one the clone uses.

| Call | Required | What the repo does |
| --- | --- | --- |
| `--instance N --prepare` | yes | Create, migrate and seed what instance N needs: a database `<name>_N`, buckets with `-N`, ports shifted by N. Exit 0 when it is ready. |
| `--instance N --env` | yes | Print, one per line, `KEY=value` with what the tests and the app of instance N need (the database URL, the ports, the app address). It creates nothing. |
| `--instance N --remove` | yes | Delete everything of instance N. It succeeds when there is nothing to delete: itm runs it before every `--prepare`, to clean what an earlier copy with the same number left. It works from any copy of the repo: after a merge, the cleanup runs it from the clone, once the worktree is gone. |
| `--instance N --seed` | no | Apply what comes on its standard input (a SQL script, fixtures) to instance N. Used by `itm seed`. |
| `--instance N --up` / `--down` | no | Bring the app of instance N up in the background (and return when it answers), or bring it down. `--up` fails if it is already up: whoever calls it then knows it brought it up, and only then brings it down. Used by `itm verify`. |
| `--instance N --status` | no | Exit 0 if the app of instance N is up, 3 if it is down, anything else if it is half up or its port is taken by something else. Used by `itm verify`. |

Rules for the script:

- Keep nothing in the worktree: itm keeps the number. Data goes where the
  shared services keep it (the database server, the bucket store, a shared
  folder), so the worktree stays clean and can be removed after the merge.
  What the script does keep in the worktree, ignored by git (a state folder
  such as `.dev/`), is taken as regenerable: it does not keep a merged
  worktree, and it is deleted with it. A local configuration file (`.env`,
  `.env.*`, `*.env`, `*.local`) does keep it, unless it is the same, byte
  for byte, as the clone's (the copy `itm branch --worktree` makes).
- Never touch the default environment from a call with `N` between 1 and 9.
- `--env` prints values that may be secrets (a URL with a password): itm
  reads them inside its process and never prints them, nor passes them on a
  command line. What the script prints in other calls is shown with those
  values, and every line that looks like a credential, hidden; the whole
  output stays in `.itm/outputs/`, on this machine. If `--env` fails, its
  `KEY=value` lines are never shown, only the rest.
- Exit with something other than 0 when it fails, with the reason on the
  standard error. itm then says that the script of the copy did not answer
  this contract, names the call and quotes the first lines of what it
  printed: a copy branched before its repo adopted the contract shows its
  script's own usage text, and that is how it is recognized.

## What issue-to-merge does

- `itm instance <repo>@<n>`: chooses the lowest free number and writes its
  reservation in `.itm/instances/` under a lock, so two sessions that start
  at once never get the same one. Then it runs `--remove` and `--prepare`
  in the worktree, with the output in `.itm/outputs/`, and marks the
  reservation prepared. If preparing fails, the reservation stays and the
  next run prepares the same number.
- `itm test <repo>@<n> -- <command>`: runs the tests with the test
  environment of the repo (`.itm/test-env/<repo>.env`, written by the person)
  and the variables of `--env` on top. One run of tests at a time per
  instance; `itm mutate` does the same.
- `catalog/serial-suites.tsv` (repo, folder, reason), or the repo's own
  `.itm/catalog/serial-suites.tsv` (folder, reason), both together: a whole
  suite of that folder runs one at a time per repo, even across instances,
  for what an instance does not isolate. A single-test filter (`go test -run`,
  `pytest -k` or `path::test`, `jest`/`vitest -t`) is not a whole suite.
- `itm verify <repo>@<n> <path>`: brings the copy's app up if it is down
  (`--status`, `--up`), captures the page with the repo's Playwright (widths,
  themes, steps, accessibility) and brings it down at the end. Before
  bringing anything up it stops, naming the package and the `npm ci` to run,
  if a dependency of a `package.json` is not in `node_modules` or has another
  version than `package-lock.json` (in the copy and in its folders that have
  both files). Half up, or someone else's, it stops without touching it.
  With several apps declared, `--app <VARIABLE>` picks the one to capture
  (`itm verify my-app@3 /settings --app CONSOLE_URL`), and without it the
  first one; a variable that is not in the row stops before anything is
  brought up. A whole address is accepted if it is one of the row's apps
  (scheme, host and port), and is captured as that app. The URLs of the apps
  are shown; every other value of `--env` stays hidden. `--up`, `--down` and
  `--status` are per instance, not per app.
- `itm seed <repo>@<n> <file>`: runs `--seed` with the file on its standard
  input, against the copy's instance. With the seed input `psql`, it first
  reads the file as psql does and refuses it whole, naming the line, if it
  carries anything with which psql runs a system command: `\!`, an output
  to a pipe (`\o |cmd`, `\g |cmd`, `\w |cmd`), backticks in a
  meta-command, `\copy ... program`, the editor (`\e`), `\i` or `\ir`
  (another file nobody checked) or an unquoted variable (`:name`, whose
  value psql reads again as if it were in the file). Quoted variables
  (`:'name'`, `:"name"`), `\set`, `\gset`, `\echo` and `\if` keep
  working; strings, dollar quotes and comments do not count. A file that is
  not UTF-8 is refused. `COPY ... FROM PROGRAM` on the server side is SQL,
  not psql: a text check cannot close it; a `--seed` that does not connect
  as a superuser does.
- From then on, every command that uses the environment of a copy takes its
  instance by itself. A copy never runs against another copy's instance: an
  `--instance` that is not its own is refused. A worktree without its
  instance is refused too: it never falls back to the default environment,
  which belongs to the clone and to every other session.
- When the cleanup removes a merged worktree, it then runs `--remove` from
  the clone and drops the reservation; if that fails, the reservation stays
  and the next copy that takes the number starts with a `--remove`. A pull request closed without a merge:
  `itm instance <repo>@<n> --remove`.
- `itm doctor` lists the reservations and flags those whose worktree is
  gone; `itm instance --list` lists them too.

## What an instance does not isolate

Whatever is shared by the whole server: roles or users of a database server,
global queues, a process that only one copy can run. If two instances still
collide there, the tests of that repo should name those things with the
instance, or run one at a time: a row in `catalog/serial-suites.tsv`, with
its reason, until the repo fixes it.

## An example

[`examples/instances-demo/`](../examples/instances-demo/) is a minimal repo
that meets the contract with the standard library: each instance is a SQLite
file in a shared folder and a port. Its tests read `DEMO_DB`.
