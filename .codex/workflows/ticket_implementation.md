# Ticket Implementation Workflow

This file describes how we plan, write, implement, verify, merge, and clean up
sprint tickets in this repo.

## Purpose

Use this workflow when we are working ticket by ticket with Codex.

The goal is to keep:

- ticket scope clear before implementation starts
- local verification as the real quality gate
- the sprint overview aligned with reality
- branch and worktree cleanup consistent after merge

## Source Of Truth

For this repo:

- the sprint overview lives in `app/pages/sprint/routes.py`
- local verification is the source of truth
- GitHub CI does not block progress or merge unless the user explicitly says
  otherwise
- OpenCode GitHub Actions, OpenCode reviews, and OpenCode workflow runs are
  skipped for Codex work; do not invoke them, wait on them, rerun them, or treat
  them as a coding gate

## Working Model

We use a simple loop:

1. We agree on sprint goals and the next work items.
2. Codex drafts the sprint tickets.
3. The user starts a ticket explicitly.
4. Codex implements the ticket end to end.
5. Codex verifies locally, opens the PR, and reports the result.
6. After approval, Codex merges, cleans up branches or worktrees, and updates
   the sprint board.

## Ticket Template

Each sprint ticket should be specific enough that implementation can start
without rediscovering the task from scratch.

Use this structure when drafting a ticket:

```text
Ticket: SPR-XXX
Title: <short verb-led title>
Goal: <what this ticket should achieve>
Why: <why it matters to the sprint or product>
Scope:
- <what is included>
- <what is included>
Out of scope:
- <what this ticket should not solve>
Acceptance:
- <observable done condition>
- <observable done condition>
Tests:
- <tests that must pass>
- <manual or smoke checks if relevant>
Touch points:
- <existing files or modules likely to change>
- <new files or modules to create if needed>
Inputs:
- <links, files, folders, APIs, examples>
Constraints:
- <architecture, policy, or workflow rules>
```

## Sprint Planning

Before implementation starts:

- agree on the sprint goal
- break the work into `SPR-XXX` tickets
- add or refine the tickets in `app/pages/sprint/routes.py`

When a ticket is written into the sprint overview:

- `title` should be short and verb-led
- `description` should describe the scope and intended outcome
- `notes` should capture status hints, caveats, or implementation context
- `branch` should hold the ticket branch name during work, then `master` after
  merge

## Kickoff

Use this format when starting a ticket:

```text
Check .codex/workflows/ticket_implementation.md first.

Ticket: SPR-XXX
Goal: <what done looks like>
Inputs: <files, links, folders, examples>
Constraints: <special rules>
Overrides: <example: skip GitHub workflow gating>
```

## Implementation Loop

### 1. Understand

Codex should:

- read the relevant repo guidance first
- inspect the current code before changing anything
- identify the right worktree if multiple worktrees are in use

### 2. Branch

Default branch naming:

- `ticket-SPR-XXX`

Create the branch from the correct base branch before implementing.

### 3. Build

During implementation, Codex should:

- implement directly instead of stopping at analysis
- keep edits scoped to the ticket
- add focused tests with the change
- for bugs, create a reproduction first in `tests/reproductions/`
- keep the user updated with short progress notes while working

### 4. Verify

Default local gate:

- `ruff`
- `pytest`
- a small smoke check when the ticket touches external data, ingestion, or UI

Codex should run targeted checks during implementation and the agreed full
local gate before opening a PR.

### 5. PR

Default PR behavior:

- commit format: `ticket-SPR-XXX: <brief summary>`
- base branch: `master`
- open a PR with a short summary and test evidence

GitHub CI is not a blocking gate for now. OpenCode GitHub Actions, OpenCode
reviews, and OpenCode workflow runs are skipped entirely for Codex work. If
local checks pass but GitHub checks are pending, failing, or unstable, Codex
should report that clearly and continue according to user instruction without
waiting on those external workflows.

### 6. Merge And Cleanup

After a PR is merged, Codex should:

- delete the local branch
- delete the remote branch
- remove the worktree if it is no longer needed
- update the sprint overview to reflect the merged state

If a worktree may still be needed for nearby follow-up work, Codex should say
so before deleting it.

## Sprint Overview Updates

The sprint board in `app/pages/sprint/routes.py` should stay aligned with
reality.

Codex should update it:

- when a new ticket is added after sprint planning
- when a ticket becomes `Ready`, `In Progress`, `Review`, `Blocked`, or `Done`
- when branch or PR state changes matter
- after merge, to set the ticket to `Done`, update notes, and set the branch to
  `master`

Status meanings:

- `Backlog`: planned but not ready
- `Ready`: clear and unblocked
- `In Progress`: active implementation
- `Review`: implemented and awaiting approval or merge
- `Blocked`: waiting on human input or an external dependency
- `Done`: merged and cleaned up

## Pause Conditions

Codex should pause and ask for input only when:

- the ticket implies a meaningful architecture tradeoff
- source data is ambiguous enough to risk the wrong implementation
- a policy or workflow decision needs a human call
- credentials, manual downloads, or a non-recoverable environment step is
  required

Otherwise, Codex should keep moving until the ticket is genuinely handled.
