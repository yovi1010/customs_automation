# Codex Orchestrator Worktree Workflow

Use this workflow when multiple Codex workers implement Customs Automation
tickets in parallel. The goal is to keep each ticket isolated, reviewable, and
safe for document-heavy customs data.

## Roles

**Delegator**

- Assign one ticket per implementer unless the ticket explicitly bundles work.
- Create one isolated worktree and one branch per ticket.
- Avoid assigning two active tickets to the same conflict-heavy file unless the
  merge order is coordinated.
- Track each ticket as `todo`, `in_progress`, `ready_for_review`, `returned`,
  `merged_to_worktree`, or `blocked`.

**Implementer**

- Implement only the assigned ticket.
- Read the ticket, `AGENTS.md`, and the ticket's listed files before editing.
- Keep patches narrow and avoid unrelated refactors.
- Use synthetic or approved anonymized fixtures only.
- Run targeted tests first and report the exact commands and results.
- Hand off the branch for review instead of pushing or merging directly to
  `master`.

**Reviewer**

- Confirm the patch satisfies the ticket and does not exceed scope.
- Re-run the targeted tests or document why they were not run.
- Check that no raw customer documents or sensitive customer data were added.
- Merge only through the orchestrator/review flow, not by bypassing review with a
  direct `master` push.

## Branch And Worktree Naming

Use one local worktree per ticket. Keep names predictable so the delegator can
inspect or clean them up safely.

Recommended branch format:

```text
ticket/<ticket-id>-<short-slug>
```

Recommended worktree directory format:

```text
../customs_automation_<ticket-id>
```

Concrete example:

```bash
git fetch origin master
git worktree add ../customs_automation_DAI-000 -b ticket/DAI-000-orchestrator-worktree-guardrails origin/master
cd ../customs_automation_DAI-000
```

Before editing, each implementer should confirm the worktree is scoped to the
assigned ticket:

```bash
git status --short
git branch --show-current
```

Do not use a shared worktree for parallel implementation tickets. Do not
recommend direct pushes or direct merges to `master` from an implementer
worktree.

## Ticket Handoff Format

The delegator should hand off each ticket with enough context that an
implementer does not need to ask which files or tests define done.

Use this format:

```markdown
Ticket: DAI-000 - Short title
Worktree: ../customs_automation_DAI-000
Branch: ticket/DAI-000-short-slug
Base: origin/master

Goal:
- One or two sentences from the ticket.

Files to inspect first:
- AGENTS.md
- docs/product_roadmap.md
- path/to/ticket-specific/file.py

Required behavior:
- Concrete outcomes expected from the patch.

Required tests or checks:
- CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/<target>.py -q
- For docs-only tickets, run markdown or diff checks only if configured.

Scope limits:
- No unrelated refactors.
- No new live external service calls in unit tests.
- No raw customer documents or sensitive customer data.
```

## Implementer PR Or Review Handoff

Every implementer handoff must include these fields:

```markdown
Summary:
- What changed and why.

Changed files:
- docs/codex_orchestrator_worktree_workflow.md
- tests/example_test.py

Tests run:
- CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/example_test.py -q
- git diff --check

Results:
- Passed, failed, skipped, or not run with a clear reason.

Limitations:
- Known gaps, manual QA not applicable, or follow-up work.
```

For UI, export, uploaded-file, or operator-facing workflow tickets, add manual
QA notes describing the route, fixture, packet, or export used and what the
reviewer should see.

## Testing Rules

- Run targeted tests before broader suites.
- Use `CUSTOMS_USE_MOCK_LLM=true` for LLM-adjacent tests.
- Unit tests must not call live LLMs, OCR providers, TARIC endpoints, NTM
  services, databases, or external network APIs.
- Integration tests that use live services must be explicitly marked
  `@pytest.mark.integration`, skipped by default unless required environment
  variables are present, and documented in the test.
- If a check has not run, report it as not run. Do not imply success.

Docs-only tickets do not need Python tests unless they modify scripts or code.
Run repository markdown tooling only when the repository already configures it.

## Data Privacy And Fixture Rules

Customs packets can contain commercially sensitive and personal data. Treat raw
documents, OCR text, invoice values, supplier and customer names, addresses,
bank data, contact data, product descriptions, and real invoice numbers as
sensitive.

Implementers must not commit:

- Raw customer PDFs, images, spreadsheets, email attachments, or screenshots.
- Real invoice numbers, company names, addresses, bank details, contact details,
  or commercially sensitive values.
- Full raw OCR text or unredacted LLM prompts/responses from customer packets.

Use synthetic fixtures by default. Real packet fixtures must be anonymized,
approved for repository use, or kept in a local ignored private directory. If a
ticket needs private packets, document the local path or environment variable
without committing the files.

## Reviewer Checklist

- [ ] The change matches the assigned ticket and stays within scope.
- [ ] Changed files are limited to the ticket's expected surface.
- [ ] The implementer avoided unrelated refactors.
- [ ] Targeted tests or relevant checks were run and reported.
- [ ] Unit tests do not require live LLM, OCR, TARIC, NTM, database, or network
      services.
- [ ] No raw customer documents or sensitive customer data were committed.
- [ ] Reviewable evidence, source provenance, issue IDs, statuses, and
      uncertainty are preserved when the ticket touches workflow outputs.
- [ ] Missing evidence or unchecked enrichment is not treated as success.
- [ ] The handoff includes summary, changed files, tests run, results, and
      limitations.
- [ ] The patch does not recommend or rely on direct implementer pushes or
      direct merges to `master`.

## Worktree Cleanup Check

Before deleting a completed worktree, use the read-only protection checker:

```bash
python tools/worktree_protection_check.py --repo ../customs_automation_DAI-000 --base master
```

Only remove a worktree after human review confirms it is clean, its useful
commits are preserved where intended, and no untracked files need to be saved.
