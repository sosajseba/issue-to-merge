# Flow: a code change in a repo

From the request to the merge. The hooks check identity, branch and content in
every commit and every push, whoever runs git; these steps add the order and
the confirmations.

## 0. Before starting

- The request is understood, classified and, if it is not trivial, recorded
  ([request](request.md)). If it is a bug, the person already confirmed the
  diagnosis.
- The person approved the plan: what changes, in which repo and what stays
  out. If the analysis had a second look ([request](request.md),
  "Requirement"), the approved plan is the one with its corrections.

## 1. Have the repo

```
itm catalog search <text>
itm clone <repo>          # confirm with the person before cloning
```

If it was already cloned, `itm clone` only puts identity and hooks in order.
Read the repo's README, its `.editorconfig` and how it runs its tests before
changing anything.

## 2. Create the branch

```
itm branch <repo> --branch feature/<slug> --task "<what is done>"
```

- It comes from the remote's default branch and its pull request goes back to
  it ([branches](branches.md)). The tool fetches and fast-forwards the local
  base before branching; if the local base has commits of its own, it stops.
- `feature/*` for features, `fix/*` or `hotfix/*` for fixes.
- With other sessions on the same repo, `--worktree`, and the other commands
  take `<repo>@<n>` ([branches](branches.md), "One worktree per issue").

## 3. Implement

- Follow the repo's conventions (style, structure, tests). If `knowledge/`
  has something on the subject, read it.
- Minimal change: do not reformat or reorder what you do not touch.
- **Test first when the request is a rule:** a test that is red without the
  change and green with it. A test meant to catch a bug has to fail without
  the fix.
- Nothing of the work folder in the repo (`AGENTS.md`, `CLAUDE.md`, agent
  configuration folders), and no local paths of the machine.
- Configuration with secrets: read it with `itm show-config`, and never add a
  real secret.
- A test that needs something shaped like a token never writes it as a
  literal: it builds it by concatenation (`"ghp_" + "a" * 36`), or the hooks
  stop the commit.

## 4. Verify

- Build and run the repo's tests (`npm test`, `pytest`, `go test`, whatever it
  uses). If something fails and it is not your change, say so.
- A long output (the whole suite, a CI log) does not go into the
  conversation: it goes to a temporary file, and from there you read what
  failed and the summary, or a reader does ([models](models.md), "Readers").
  Say that it passed with the summary in view, not without looking.
- To prove that a test catches what it is meant to catch, `itm mutate`: it
  changes an exact text, runs the test and restores the file. A mutation that
  survives is covered with a test on the same branch. In a repo of
  `catalog/mutations.tsv`, `itm merge` asks for a run with every mutation red
  on the head: run it with everything committed (a run with uncommitted
  changes is not recorded), and again after any new commit.
- What you start in order to verify (a local environment, a test server) is
  stopped at the end, without asking.
- Review the diff: `git -C repos/<repo> diff --stat`. If the line count does
  not look like what you touched, it is line-ending noise: fix it before
  committing.
- A second look at the diff before the pull request can go to a reader, given
  the diff in a file and the repo folder, not your conclusion.

## 5. Commit

```
itm commit <repo> --stage-all -m "feat: <what changes>"
```

- Conventional commits (`feat:`, `fix:`, `chore:`, `docs:`, `refactor:`,
  `test:`), in the language of the repo's history.
- Commits go out with the person's identity.
- `itm commit` and `itm push` go in separate calls. Chained with `&&`, the ask
  rule for pushes stops the whole line, the commit included.
- If a hook refuses the commit, **fix the cause**. Never `--no-verify`. The
  hook's message says whether it was a control of issue-to-merge or the repo's
  own hook (husky, a linter).

## 6. Bring the default branch (if needed)

If the default branch moved and the pull request needs it (conflicts, or
testing against the latest):

```
itm sync-main <repo>
```

It is a `git pull origin main`, as a merge. If there are conflicts, the tool
lists them: they are resolved with the person. With work not committed yet,
`itm sync-main <repo> --with-changes` keeps it aside and applies it again
after the merge ([branches](branches.md)).

## 7. Push and pull request (with the go-ahead to the plan)

The go-ahead to the plan covers the open pull request: no separate "open the
PR" is asked for. First a dry run: it passes the title and the body through
the policy and shows branch, target and the commits to push, without pushing
or calling the API, so a refused text is fixed before publishing:

```
itm push <repo> --pr --title "<title>" --body-file <file.md> --dry-run
```

Stop and ask the person, instead of going on, if:

- the change went outside the approved plan (another repo, another piece,
  more pull requests);
- the dry run, a hook or a control refused something, or there is a conflict
  with the default branch;
- something is not verified: a red test, or the mutations the repo asks for;
- the pull request touches permissions, secrets, `.github/workflows/`, the
  infrastructure, a path reserved in `catalog/reserved.tsv` or the repo's
  own catalog (`.itm/catalog/`).

If none of that happens, the same without `--dry-run`.

- The title and the body of the pull request go through the same policy as a
  commit. The body explains what changes, why and how it was verified. If
  there is an issue it says `Closes #<n>`, with that English keyword: GitHub
  only closes the issue on merge with `Closes`, `Fixes` or `Resolves`. A pull
  request that does not close it yet (the first of several) says
  `Refs #<n>`.
- The body is not copied into the chat: the person reads it in the pull
  request, where they can edit it. After opening it, the person gets the
  link, the title and what changes in a few lines.
- The pushes that follow to the same branch while the pull request is open
  (a red CI, a correction the person asked for) are covered by the go-ahead
  too, with the same stops.
- If what the pull request does changed (a later commit, a diagnosis that
  turned out wrong), its title and body are corrected with the same
  `itm push <repo> --pr --title ... --body-file ...`: on a branch with an
  open pull request against the same target, it updates them instead of
  opening another one, with the same policy and checks, shows what changes
  (`--dry-run` first) and reads the pull request back. It is covered by the
  go-ahead as long as the new text tells what the pull request does. Never
  by hand with `itm api -X PATCH`, which skips those checks.
- If the push fails with `Permission denied (publickey)`, the key is not in
  the SSH agent: `itm credentials` diagnoses it and the person loads it.

## 8. If the CI fails

To wait for the CI, `itm ci <repo> <n> --wait`, in the background: it waits
for every run of the head to finish and exits with its result (green, red, no
runs, time limit or no network; `itm ci --help` has the codes), without a
hand-made loop. "No runs" right after a push is not final: GitHub takes a
moment to create them.

What failed is read with `itm ci <repo> <n> --log`: the failed jobs and steps,
and the lines of the log that lead to the error. No browser needed.

If the error is not the change's but the environment's (a runner that went
down, a network timeout, a known flaky test), `itm ci <repo> <n> --rerun`
reruns only the failed or cancelled jobs (a job that hit its
`timeout-minutes` ends cancelled), without asking. Once: if it fails again the same
way, it is not the environment, and it gets a diagnosis. The exception is a
job that never got a runner (cancelled with no steps and no runner: GitHub's
capacity, as with macOS): `--rerun` says so and reruns it up to 5 attempts in
all, and only while no other job of the same runner label is queued or
running. If your own CI is cancelled like that past the limit, ask a person to
rerun it from GitHub.

If it fails because of something outside that the change does not touch (a
new vulnerability in a dependency, a container image that disappeared), the
fix goes in THIS pull request: a separate commit, with its own message, and a
section in the pull request body that explains it. A separate pull request
leaves the first one red until the other is merged. It goes in its own pull
request only if the person asks.

## 9. The merge

- With the pull request's CI green, the agent merges, without asking: the
  go-ahead to the plan covers it. `itm merge <repo> <n>` does the controls,
  failing closed (see its `--help`): own pull request, head pushed by this
  session, the whole CI green, the branch up to date with the default branch
  (if not, `itm sync-main`, push and wait for the CI again), no conflicts,
  and in a repo of `catalog/mutations.tsv` (or whose own
  `.itm/catalog/mutations.tsv` asks for them) the mutations on the head. A pull
  request that only changes documentation (`.md` or `docs/`) that no pull
  request workflow reads needs neither mutations nor a CI run: `itm merge`
  already skips them. The paths filter of the workflows is the list of what
  the tests read; when in doubt, it asks for everything.
- If a control does not pass, it is not forced: fix the cause (a red CI, a
  branch behind) or tell the person. Never a merge through `itm api`.
- Pull requests that touch `.github/`, infrastructure, permissions, secrets or
  a path of the repo reserved in `catalog/reserved.tsv` or in the repo's own
  `.itm/catalog/` (its `--help` has the format), or that change that
  catalog, are merged by the person: `itm merge` refuses them, and so does a
  pull request its classifier gives to the person, once approved. Do not edit
  that file, nor `catalog/classify.tsv`, to get a pull request through. Tell them, with the
  link: `FOR THE PERSON: merge <link>`. `itm ci <repo> <n> --wait-merge`, in
  the background, tells you when they do, and records the merge in the log of
  merges (`.itm/merges.jsonl`) as the person's.
- Merged: the person gets the link in one line. Check the issue, run
  `itm update-repos` and note it in the journal. The deploy and the CI that
  follow are not watched unless the person asks.
- There are no branches to clean up by hand ([branches](branches.md),
  "Automatic cleanup").
- Publishing a release (a GitHub Release, a package) is a separate operation,
  with confirmation ([request](request.md), "Operation").

## 10. Close the circuit

- Update the request's journal entry: branch, pull request, what is pending.
- The next request goes in a new session ([models](models.md), "One session
  per request"): what it needs to know is in the issue and in the journal.
- Do not overstate the status: an open pull request is not a merged change,
  and a merged one is not a released one.
