---
name: request
description: Take a new request (a question, a review, a bug, a requirement or an operation) through the request flow of the work folder - understand, record, classify and execute, with its confirmations. Use it when the person brings something to solve.
---

From the root of the work folder, follow the base rules
(`.itm/rules/AGENTS.md`) and the local rules (`AGENTS.md`):

1. Do what the base rules ask at the start of a session ("At the start of a
   session"), with `itm doctor --summary`.
2. Read `.itm/rules/flows/request.md` and follow it with the person's
   request: classify it first and say how you take it before doing anything,
   with the model level and the effort that go with it
   (`.itm/rules/flows/models.md`).
3. A change to code follows `.itm/rules/flows/development.md` (the
   `development` skill).
4. When it closes, go over what blocked you, what the person corrected and
   what you had to discover, and propose the improvements worth it
   (`.itm/rules/flows/improvements.md`).

This skill only points to the flows: where it and they differ, the flows
win.
