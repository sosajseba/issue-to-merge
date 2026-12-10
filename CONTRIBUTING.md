# Contributing

Thanks for your interest in issue-to-merge. The project is young: the first
version is being ported piece by piece, and each piece is an issue.

## Before you start

- Look for an open issue, or open one describing the problem before writing
  code. Issues labeled `good first issue` are a good place to begin.
- Read [AGENTS.md](AGENTS.md): it has the rules for the code and the tests,
  and it is the same document your agent will read.

## Development

You need git and Python 3.8 or newer. There is nothing else to install.

```sh
git clone https://github.com/<you>/issue-to-merge
cd issue-to-merge
PYTHONPATH=src python -m unittest discover -s tests -t . -v   # or, in parallel: python tests/parallel.py
PYTHONPATH=src python -m issue_to_merge --help
```

## Pull requests

1. A branch per change (`feature/<slug>` or `fix/<slug>`), from `main`.
2. Tests for the new behavior, with neutral fixtures.
3. The pull request template filled in, with `Closes #<n>`.
4. A green CI on Linux, macOS and Windows.

Keep a pull request to one issue: small pull requests are reviewed faster.

## Contributions made with AI agents

Welcome: this project is built with coding agents too. Three conditions:

- **You are responsible for the change.** "The agent wrote it" is not an
  answer in a review.
- **Another agent reviews it, and tests cover it.** Before the pull request,
  have a second agent review the change, and add tests for the new behavior:
  that is how a change made with agents is checked here.
- **Say so in the pull request** (which agent, and for what). It is not held
  against you; it helps the review.

## License

By contributing you agree that your contributions are licensed under the
[MIT License](LICENSE).
