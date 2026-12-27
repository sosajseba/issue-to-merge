# Flow: a new request

All work starts here: a question, an idea, a bug, a review. The goal is that
any agent, in any session, knows what was asked, what was decided and where it
stands, without depending on the memory of one conversation.

Before starting, the work folder is up to date: `itm update`, at the start of
every new request too, also where a hook ran it when the session opened ([the base rules](../AGENTS.md), "At the start of a
session").

## 1. Understand

Before touching anything, make clear (and ask what is missing):

- **The result wanted:** what has to exist or work at the end.
- **Scope and out of scope.**
- **The repos involved:** find them with `itm catalog`. A GitHub URL serves to
  work out the repo's name; do not open it in a browser.
- **The evidence at hand:** logs, links to runs, existing issues, screenshots.
  An issue is read with `itm read <repo> --issue <n>`: it downloads its images
  and says the path of each one. Open them before planning, and say which one
  could not be downloaded if the plan depends on it.

Do not invent base branches, versions or repo names. What cannot be read or
asked stays as pending.

When you ask the person to choose between technical options, explain each one
with an example from their own data and what changes in practice, and say
which one you recommend. Record the decision only when they confirm it knowing
what they choose. Before proposing new work, check that it solves what the
person needs first.

## 2. Classify

The type of the request sets how far the agent goes without asking again.
Reading is always allowed; changing a repo, only with the plan approved and on
a work branch; publishing, also with the approval that applies
([the base rules](../AGENTS.md), "Confirmation before acting outside").

Say the type in the first answer ("I take it as a bug: first the diagnosis,
without touching code"), so the person can correct it right away. When in
doubt, the most restrictive type, and ask. With the type, say the model level
and the effort that go with it ([models](models.md)); if the open session is
on another one, say so and propose a new session.

### Question or analysis

"How does X handle retries?", "where is Y configured?", "A or B?", "write me an
analysis of Z".

- Read only: code, history, pull requests, issues, logs. Building or running
  tests is fine if it does not change versioned files.
- If the survey covers several repos, other branches or the history, propose
  cloning them (with confirmation, with the concrete list) instead of reading
  them through the API.
- If the clone is on a work branch or has uncommitted changes (it may belong
  to another session), read from `origin/main` after a `git fetch`, with
  `git show origin/main:<path>` and `git grep <pattern> origin/main`, without
  switching branches or stashing, and cite that commit.
- The answer carries evidence: file and line, commit, pull request or issue.
- A long analysis goes to `journal/analyses/`.
- If a bug or an improvement shows up, report it and do not fix it. If the
  person wants to go ahead, the request becomes a bug or a requirement.

### Review

A pull request (own, a collaborator's or a third party's) or code that someone
wants to understand or evaluate.

- Read only, even if the fix looks obvious.
- A pull request is read with `itm read`, whether the repo is cloned or not:
  metadata, checks, comments and diff, with configuration masked.
- A large pull request (dozens of files) is reviewed on a clone: the diff
  through the API is not enough to build, run the tests or read what the pull
  request does not touch. Check out its head in a separate worktree, detached,
  so the clone's branch does not move, and remove it at the end:
  `git -C repos/<repo> fetch origin pull/<n>/head`, then
  `git -C repos/<repo> worktree add --detach <folder> FETCH_HEAD` and, when
  done, `git -C repos/<repo> worktree remove --force <folder>`. Before
  running its tests, check that they do not load secrets or a real
  environment's configuration.
- The second round, after the author pushes: write down the sha reviewed in
  the first one and read only what is new with
  `itm read <repo> --pr <n> --since <sha>`.
- Do not state from memory how a database, a framework or an external API
  behaves: test what you are going to state before publishing it.
- Findings prioritized and with evidence, in the answer or in
  `journal/analyses/`.
- Commenting on a pull request is publishing: with confirmation, with the
  exact text in view. The review is written to a file and published with
  `itm review`, anchored to the reviewed commit: it stops if the pull request
  changed since the review. Never commit or push on someone else's branch.
- If the code is a third party's, the corrections are proposed to them (a
  comment or an issue); they are not made from here.

### Bug

"There is a bug here", "this fails", "the app returns 500".

1. **Diagnosis, without touching the repo.** Reproduce (in a temporary copy if
   something has to run), find the cause, since when it is there (commit or
   version) and what it affects. The fix is described, not applied.
2. **Confirmation.** Present the diagnosis to the person: whether it exists,
   the cause, the impact and the proposed fix. They confirm that it is a bug
   and that it gets fixed.
3. **Issue, if the person wants one.** To leave a record on GitHub, propose
   the issue with the diagnosis; creating it is publishing, with their OK. It
   is not required to fix the bug.
4. **Execution.** A `fix/<slug>` branch with `itm branch` and
   [the development flow](development.md), up to the merge: the confirmation in
   step 2 is the go-ahead. The pull request mentions the issue if there is one.
5. **Retro, if it came from a merge.** If the diagnosis leads to a pull
   request already merged, the request closes with the retro of why it got
   through and the control that would have stopped it
   ([improvements](improvements.md), "The retro of a defect that escaped").

### Requirement

A new feature, a change of behavior, a technical improvement.

The person approves a plan before anything changes, so the plan has to be
enough to decide on: the result, the scope and what stays out, the repos, the
impact, the options with the one you recommend, and what changes in how many
pull requests. If the analysis decides something no test controls, it gets a
second look before the person sees it (below). With the go-ahead, develop
([development](development.md)) up to the merge, without asking for a
separate "open the PR"; stop in the cases of [the base rules](../AGENTS.md)
("Confirmation before acting outside").

**The second look at an analysis.** An analysis that decides texts someone
will read, which consequence stays in view, which tests read the files, a
migration plan or the list of what goes in and what stays out has errors of
meaning that no test catches. So, before the go-ahead:

- **A reader does it** ([models](models.md), "Readers"), on the large level:
  give it the path of the analysis file and the repo folder, not your own
  conclusion. It checks the analysis against the code.
- **It looks for:**
  - statements the code does not support: a text that, once shortened, becomes
    false or loses a step, a subject, a condition or a permission;
  - what the analysis says stays in view and does not: it is in a tooltip, it
    only appears under a condition or after saving;
  - tests that read those files as text, and the exact sentence or shape they
    require;
  - texts built from variables, constants or conditionals that a check does
    not see and the analysis did not list;
  - one more case of the same kind missing from the list;
  - what the analysis builds by hand and the repo already has;
  - the controls that act when something is saved (a hook, a trigger, a
    validation): their consequence has to be visible before the change, in the
    analysis, not found after it is applied.
- **What it returns is a hint:** verify each finding, apply it to the analysis
  and only then show it to the person, saying how many corrections came out of
  the review.
- **It does not apply** to a question, a bug (the person confirms the
  diagnosis), an operation, a change whose result its tests fully control, an
  analysis of a few lines, or when the person says it is not needed.

**A performance request** ("make it load faster") is measured before and
after in the same conditions (`itm measure` for a public site), and the
comparison goes to the request's journal. First the time the person sees (when
the page appears), then the bytes; the first and the second visit, on desktop
and on a phone width. The plan says which number is expected to move, and the
close, whether it moved.

### Operation

Publishing a release (a GitHub Release, a package), creating a repo, changing
a repo's settings on GitHub (visibility, permissions, secrets, webhooks). They
work on something already done, and each operation goes with confirmation,
with what will be done in view: version, branch, commits, settings.

### Work folder

Changes to the local rules, the knowledge or the catalog of the work folder.
Many come from other requests, as improvements recorded in
`journal/improvements/` ([improvements](improvements.md)). A change to the
base rules or to the tools is not made in `.itm/rules/` (the next `itm init`
replaces it): it is proposed to issue-to-merge.

## 3. Record

If the request is not solved in one answer, create or update
`journal/requests/YYYY-MM-DD-<slug>.md`. The date, here and in the entries, is
the local one, not UTC: at night they differ.

The journal is its own git repository (`itm journal init`) and, if the person
wants a copy off the machine, it has a private remote. Commit the entry with
`itm journal commit` when you create it, when a decision is noted and when
the request closes: it commits only the files you name and pushes them at
once, and needs no confirmation. With other sessions writing the journal at
the same time, each one commits only its own files, and never with plain
`git commit` or `git push` in `journal/`: a commit made by hand stops every
push until someone names it by its sha. If the journal has no remote, the
command says so: propose a private repository to the person once and, with
their confirmation,
`itm journal remote --create <name>` (it audits the history before the first
push). If a push does not go out, the commit stays confirmed and the next
`itm journal commit` pushes it; `itm journal push --list` shows what is left.

```md
# <short title>

- Request: <date and origin, if it is not the person>
- Type: question | review | bug | requirement | operation | work folder
- Status: analysis | waiting for confirmation | in progress | waiting for <what> | closed
- Model: <level and effort it was done with; if it had to go up, to which and why>

## Request
<what was asked, in the person's words, and the result wanted>

## Analysis
<findings, with evidence: file and line, commit, run, issue>

## Decisions
- <date>: <decision>

## Work
- Issues: <numbers and titles>
- Branches and pull requests: <repo, branch, pull request>

## Pending
- <what is missing and who solves it>
```

The journal is the person's and private: it can hold context that goes
nowhere else. Never copy its content into a repo.

## 4. Execute

Each type has its steps and each flow its confirmations. A single approval
chains actions outside in only two cases: the go-ahead to the plan (commit,
push of the work branch, own pull request and its merge) and the OK to a batch
of issues. Anything else (comments, reviews, releases, settings) is not
chained: each one goes with its confirmation.

## 5. Close

When it is done (or paused):

- update the status and the pending items of the journal entry and commit
  it: `itm journal commit <file>... -m "<message>"` ("Record", above);
- list what was applied and what was only proposed;
- if something was left halfway (a refused push, a merge with conflicts),
  write down the exact point to resume from;
- go over what blocked you, what the person corrected and what you had to
  discover or do by hand. What helps another request is recorded and proposed
  as an improvement ([improvements](improvements.md)), in a short block at the
  end of the answer;
- the next request starts in a new session, with the issue and this file as
  the handover: that is why the journal is up to date before closing
  ([models](models.md), "One session per request").

## Requests from another person

A collaborator can ask for something about their own repo or someone else's
(review their pull request, explain a module, a specific change).

- **Analysis or review:** prepared here and handed to that person; a comment
  on their pull request goes with confirmation, like any publication.
- **Code:** the commit and the pull request always go out with the identity of
  whoever operates the work folder, on their own branch. Nobody else's
  identity is used, and nobody else's branch gets commits.
