---
description: Implement tickets end-to-end with review, test, and PR
agent: build
subtask: true
---

Implement the following tickets:
$ARGUMENTS

For each ticket, execute in order:

1. **Understand**: Read AGENTS.md and DESIGN.md. Identify which domain module (classification/origin/valuation) is affected. Determine the correct worktree (batch-flow or chat-flow).

2. **Branch**: Create a branch named `ticket-<id>` from the current worktree's base branch.

3. **Implement**: Follow all coding standards from AGENTS.md — async-first, strict typing, Pydantic models, Google docstrings, `get_llm_provider()` for LLM calls, no cross-module imports.

4. **Review**: Invoke @code-reviewer to review your implementation. Wait for its report.

5. **Fix**: Address ALL issues the reviewer raises. Do not skip any.

6. **Test**: Run `pytest` from the project root. If any tests fail, fix them and re-run until all pass.

7. **PR**: Commit with a message like `ticket-<id>: <brief description>`. Push the branch. Run:
   ```
   gh pr create --title "ticket-<id>: <description>" --body "Closes #<id>"
   ```
   The body must include:
   - What was implemented
   - Which modules changed
   - Test results summary

If the ticket references a GitHub Issue, link it in the PR. If no issue number exists, just link the ticket ID.
