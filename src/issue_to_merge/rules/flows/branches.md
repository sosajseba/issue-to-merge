# Flow: branches

One flow for every repo: the default branch (`main`, or whatever the repo has
as default on GitHub) is always stable, and every change reaches it through a
pull request from a work branch. The pull request is where the person can see
what the agent did before it goes in.

| Branch | Comes from | Goes back to (pull request) | What for |
| --- | --- | --- | --- |
| `main` | fixed | receives every pull request | the stable one; never committed or pushed to directly |
| `feature/<slug>` | `main` | `main` | a new feature or change |
| `fix/<slug>` | `main` | `main` | a fix |
| `hotfix/<slug>` | `main` | `main` | an urgent fix: same circuit, another name |

- The default branch is the remote's (`origin/HEAD`). If a repo uses `master`
  or another one, the tools take it on their own: nobody picks the base or the
  target by hand.
- `<slug>` in kebab-case and short: the branch name stays in the repo.
- One branch per task. If the default branch moved and the pull request needs
  it (conflicts, or testing against the latest), bring it with
  `itm sync-main`.

## One worktree per issue

So that several sessions can work at the same time on the same repo without
stepping on each other, the branch of an issue can go to its own worktree:

- `itm branch <repo> --branch fix/<n>-<slug> --task "..." --worktree` creates
  `repos/.wt/<repo>-<n>` from a freshly fetched default branch. `<n>` is the
  issue number, which the slug starts with; it refuses if there is already a
  branch or a worktree for that number: one issue, one branch.
- The clone is not touched: neither its branch in use, nor its files, nor its
  local default branch. It stays on the default branch, for reading.
- The worktree shares the clone's configuration: identity and hooks.
- The other commands take it as `<repo>@<n>`.
- When the branch is merged, the cleanup (below) removes the worktree and
  deletes the branch.
- **Without `--worktree`, `itm branch` does not move a clone that may belong
  to another session:** it refuses, and points to `--worktree`, if the clone
  has uncommitted changes, untracked files or a branch in use with commits
  that are not in the default branch. git would carry them to the new branch,
  mixed with the task's work.

How several sessions share a repo: one session per issue, each in its own
worktree, touching only its own. What is numbered collides even when the
issues differ: the second one to merge brings the default branch with
`itm sync-main` and fixes what collided.

- **Migrations with the same number:** git shows no conflict, because the
  files have different names. `itm sync-main` warns when a new file of the
  branch and a new one of the default branch carry the same number in the same
  folder: renumber the branch's one and, if the repo has instances, prepare
  the instance again.
- **Generated files:** regenerated with the repo's generator, never resolved by
  hand.
- **Infrastructure changes:** never in parallel. One at a time, even if the
  issues are different.

If the repo has instances of its local environment (declared in
`catalog/instances.tsv`), each worktree that runs tests against a database
or brings the app up uses its own: `itm instance <repo>@<n>`, once per
worktree, chooses the number, reserves it and prepares it. Never pick the
number by hand: two sessions that look at the same time pick the same one.
From then on the commands take the copy's instance by themselves (`itm test`,
`itm mutate`, `itm seed`, `itm verify`), and the cleanup removes it with the
worktree. Tests run with `itm test`, never with the variables on the command
line: the test environment of a repo is `.itm/test-env/<repo>.env`, which the
person writes. A whole suite listed in `catalog/serial-suites.tsv` runs one
at a time, with the reason of its row. An interface change is seen with
`itm verify <repo>@<n> <path>`, on the copy's own app; open the images
before taking them as evidence. A pull request closed without a merge:
`itm instance <repo>@<n> --remove`. The contract a repo meets is in the
package's `docs/instances.md`.

## The work folder's own repo

The work folder, versioned in a git repository, changes through the same
circuit under the reserved name `work-folder`:

- `itm branch work-folder --branch feature/<slug> --task "..." --worktree`
  creates `.itm/wt/<slug>`: the folder does not switch branch while other
  sessions read its rules. The other commands take it as `work-folder@<slug>`.
- `itm merge` refuses what the person merges there: the agent permissions,
  `.itm/`, `itm.env`, the catalogs that relax the controls or the autopilot
  and what `catalog/reserved.tsv` lists for `work-folder`.
- `itm update` removes the worktree, clean, once its branch is merged.
- An autopilot session never touches it.

## Tools

| Step | Command |
| --- | --- |
| Create the work branch from the up-to-date default branch | `itm branch <repo> --branch feature/<slug> --task "..."` |
| The same, in its own worktree (`<repo>@<n>` in the other commands) | `itm branch <repo> --branch fix/<n>-<slug> --task "..." --worktree` |
| Bring the current default branch into the branch | `itm sync-main <repo>` |
| Check the push and the pull request text without publishing anything | `itm push <repo> --pr ... --dry-run` |
| Push and pull request against the default branch | `itm push <repo> --pr ...` |
| Merge the own pull request with a green CI | `itm merge <repo> <n>` |
| After a merge: default branch up to date and the branch deleted | `itm update-repos` |

`itm sync-main` needs a clean tree. With work not committed yet that is not
ready to commit, `itm sync-main <repo> --with-changes` keeps it aside and
applies it again after the merge. If it brings conflicts, it lists them: they
are resolved with the person, then `git add` and `git commit --no-edit`.

## Controls

The tools apply them and, for anyone who uses git in the repo, so do the
hooks:

- Commits only on `feature/*`, `fix/*` and `hotfix/*`. Never on `main`,
  `master`, `develop` or any other branch.
- Only work branches are pushed. The one exception is creating `main` on an
  **empty** remote, to initialize a new repo: the hook checks against the
  remote that it has no branches, and scans the content like any push.
- Tags are not pushed. A version is published on GitHub (Releases), on the
  merged default branch and with confirmation.

## An empty repo

A repo created on GitHub without a README is empty. The hooks do not allow a
commit on `main`, not even the first one, so `main` is created from a work
branch:

1. `git -C repos/<repo> switch -c feature/start` and the first commit (the
   README); the hooks check it like any other.
2. With confirmation: `git -C repos/<repo> push -u origin feature/start:main`.
   It is the pre-push exception: the remote has no branches.
3. `git -C repos/<repo> switch main` (it follows `origin/main`) and
   `git -C repos/<repo> branch -D feature/start`.

Creating the repo with "Add a README" avoids it: it already has `main`. A new
repo also goes into `catalog/repos.tsv`.

## Automatic cleanup

A work branch whose pull request was merged is deleted on its own, without
asking or confirming, because there is nothing to lose:

- `itm push --pr` turns on, in the repo, GitHub's deletion of the branch on
  merge.
- `itm update-repos` and `itm branch` clean up the merged branches of the
  repos: if the branch in use is merged and has no changes, it goes back to
  the default branch, fast-forwards it and deletes the branch. After a merge
  nobody switches branches by hand.

A branch counts as merged when it was pushed and its commits are already in
the remote's default branch or, if it was merged with squash or rebase, when
GitHub reports its pull request as merged with that same tip. A branch left
only on GitHub has to have a merged pull request with that tip: being
contained in the default branch is not enough, because a branch just created
is too. Never touched: a branch that was not pushed, one with commits that are
not in the default branch, or the branch in use with uncommitted changes. The
remote copy is deleted only if it is still where the last fetch saw it.

A merged branch that lives in a worktree is deleted only if the worktree
has nothing to lose: no changes, no untracked files, and no ignored local
configuration file (`.env`, `.env.*`, `*.env`, `*.local`) other than an
unchanged copy of the clone's. Other ignored files (`node_modules/`, build
output, an instance's state) are regenerable and go with it. First the
worktree is removed, then the local and remote branches. Otherwise, nothing
is touched.

## What the tools never do

- **Merge someone else's pull request, or an own one without `itm merge`.**
  The own one is merged by `itm merge`, with its controls
  ([development](development.md), "The merge"); the ones it refuses
  (`.github/`, infrastructure, permissions, secrets, reserved paths), by the
  person on GitHub.
- **Push to the default branch** or rewrite its history.
- **Delete a branch that is not merged** without confirmation.
