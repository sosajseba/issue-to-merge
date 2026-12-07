---
name: development
description: Develop a change in a repo of the work folder - clone if missing, work branch from the default branch, implement, verify, commit, push, open the pull request and merge it, with the go-ahead to the plan. Use it for any change to code.
---

From the root of the work folder, follow `.itm/rules/flows/development.md`
step by step, with the base rules (`.itm/rules/AGENTS.md`) and the local
rules (`AGENTS.md`).

- Before touching code, the person approved the plan. If the request is a
  bug, the person confirmed the diagnosis first
  (`.itm/rules/flows/request.md`).
- Branches follow `.itm/rules/flows/branches.md`: `itm branch` creates the
  work branch, and the other commands (`itm commit`, `itm sync-main`,
  `itm push --dry-run` first, `itm ci`, `itm merge`) carry it to the merge.
- Stop where the base rules say so ("Confirmation before acting outside").
- A long output or a second look at the diff can go to the `output-reader`
  and `reviewer` helper agents (`.itm/rules/flows/models.md`, "Readers"): what
  they return is verified before stating it.

This skill only points to the flows: where it and they differ, the flows
win.
