# issue-to-merge

[Leer en castellano](README.es.md)

**Guarded delivery for coding agents.** From an issue to a merged pull request,
with controls that fail closed and that no agent can talk its way around.

Coding agents already write good code. What is still missing is the part
after the code: the branch, the commit, the push, the pull request, the CI
and the merge, done with the same guarantees every time, no matter which agent
(or person) is at the keyboard. issue-to-merge is that layer. The rules live
in git hooks and in a command line tool, not in a prompt: the tool decides
whether the next step is allowed, not the model.

> **Status: under construction.** The first version has the package,
> `itm init`, the base rules, `itm show-config`, the policy engine, the
> masking, the credential store, the git hooks (`itm hooks`), the git and
> GitHub clients, locks, branch cleanup, the extras (`itm mutate`,
> `itm local`, `itm pdf`, `itm terraform-state`, `itm usage`, `itm measure`),
> `itm setup`, `itm credentials`, `itm doctor`, the whole circuit (`itm catalog`,
> `itm clone`, `itm branch`, `itm commit`, `itm push`, `itm sync-main`,
> `itm update-repos`, `itm audit`, `itm ci`, `itm merge`, `itm review`,
> `itm issue`, `itm comment`, `itm read`, `itm api`), the CI, and the
> instances of the local environment (`itm instance`, `itm seed`, `itm test`, `itm verify`, see
> [docs/instances.md](docs/instances.md)). The
> rest of the commands below
> are being ported, one
> pull request at a time, from a private workspace that has shipped a real
> product with agents every day. See the [roadmap](#roadmap).

## What it does

- **Fail-closed git hooks, for any agent or person.** Identity, work branches
  only (never a commit on `main`), no credentials and no local machine paths
  in the content or in the messages.
- **Credential custody.** The GitHub token lives in the operating system
  store (Windows Credential Manager, `systemd-creds` on Linux) and is read
  inside the tool's own process: no command prints it, and the agent never
  sees it.
- **Secret masking.** Configuration files, pull request diffs and Terraform
  state are shown with an allow-list mask: the agent reads the shape, not the
  secrets.
- **The circuit.** Request, work branch, commit, push, pull request, CI and a
  guarded merge that only goes through when the pull request is yours, its
  head is the one you pushed, the CI is green and the branch is up to date.
  Changes to `.github/`, permissions or infrastructure are merged by a person.
- **Mutation checks.** Prove that a test actually catches the change it is
  meant to catch, and restore the file byte for byte.
- **Token usage.** What each model consumed, per day, project or session, from
  local transcripts and without network.

Everything is Python 3.8+ with the standard library only: nothing to install
besides git and Python. The CI tests it on Linux and Windows.

## Install

Until the first release on PyPI, from the repository:

```sh
pipx install git+https://github.com/sosajseba/issue-to-merge
# or
uv tool install git+https://github.com/sosajseba/issue-to-merge
```

You get two commands: `issue-to-merge` and its short form, `itm`.

## Quick start

```sh
itm init my-work
cd my-work
itm setup                          # your git identity and GitHub account
itm credentials set github-pat     # in your own terminal, never from an agent
itm doctor                         # the state of everything, without network
```

`itm init` creates your **work folder**: the place where you and your agents
operate your repos. It holds your local rules (`AGENTS.md`), the catalog of
your repos, what you know about them and a journal of requests. Your repos
are cloned inside it, in `repos/`. The tools and the base rules come from the
package; the work folder is yours and stays private.

The base rules are what your agent follows: how a request is handled
(understand, classify, record, execute, close), the branches, what needs your
confirmation before acting outside, what the hooks control, how credentials
are kept and how the work folder learns from its mistakes. `itm init` copies
them to `.itm/rules/` and your `AGENTS.md` points to them; run it again after
an upgrade to bring them up to date. Your own rules go in `AGENTS.md`.

## Roadmap

First version, without the autopilot:

1. **Base library (done):** policy engine, masking, credential store, git hooks, git
   and GitHub clients, locks and cleanup.
2. **The circuit (done):** branch, commit, push, sync with main, update,
   audit, CI, merge, review, issue, comment, read and API.
3. **Extras:** mutation checks, local HTTP, PDF text, Terraform state and
   token usage, page load measurement (with Playwright), doctor, setup and
   credentials (done).
4. **Base rules (done):** the generic `AGENTS.md` and the flows that agents
   follow, in `.itm/rules/` of every work folder.

Next: parallel sessions with one local environment per worktree. The
contract and `itm instance` are done ([docs/instances.md](docs/instances.md));
`itm test` and `itm verify` too. Later: an autopilot that takes issues
to merge on its own.

## Built with agents

This project is developed with coding agents, under the same rules it ships.
Contributions made with agents are welcome: see [CONTRIBUTING](CONTRIBUTING.md).

## License

[MIT](LICENSE) © Juan Sosa
