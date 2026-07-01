# Codex Ticket Template

Use this template for implementation tickets in the Customs Automation Platform.
Keep each ticket narrow enough for one focused patch and one clear verification
path.

## Ticket ID And Title

`T000: Short imperative title`

## Product Context

Explain how this ticket supports the document-packet declaration-preparation
workflow:

- Upload customs document packets.
- Extract structured fields.
- Detect missing documents, missing facts, and inconsistencies.
- Normalize declaration lines.
- Group lines by tariff candidate.
- Surface classification, valuation, origin, TARIC, and NTM blockers.
- Export Excel/audit outputs for human review.

State any human-in-the-loop guardrail that matters for the ticket. Do not frame
AI output as final legal advice or autonomous filing.

## Goal

Describe the smallest user-visible, exportable, or integration-testable outcome
this ticket must deliver.

## Non-Goals

List what this ticket must not do.

Examples:

- Do not change unrelated modules.
- Do not add new production dependencies.
- Do not introduce new live external API calls.
- Do not alter public contracts unless explicitly required.
- Do not build autonomous customs filing.

## Relevant Files To Inspect First

List files or directories Codex must read before editing.

Examples:

- `README.md`
- `AGENTS.md`
- `docs/product_roadmap.md`
- `src/customs_assistant/batch/`
- `src/customs_assistant/batch/document_intelligence/`
- `tests/`

## Expected Behavior

Describe the behavior after the ticket is complete.

Include:

- Inputs and outputs.
- Review statuses such as `ready`, `needs_review`, `blocked`, and
  `not_checked`.
- Provenance, evidence, confidence, uncertainty, and audit requirements.
- Deterministic ordering requirements.
- Fallback behavior when evidence, enrichment, OCR, or LLM output is missing.
- Any export, UI route, batch job, or integration-test boundary that must expose
  the behavior.

## Acceptance Criteria

- [ ] The requested behavior is implemented.
- [ ] The behavior is exposed through a test, batch job state, export object, or
      UI route.
- [ ] Human reviewer approval, override, or follow-up remains explicit where
      customs judgment is required.
- [ ] Missing evidence or unchecked enrichment is not treated as success.
- [ ] Workflow output preserves source provenance and audit metadata.
- [ ] Sensitive data is not logged or committed.
- [ ] Public contracts are typed and documented where applicable.

## Required Tests

List targeted tests to add or update.

Cover the relevant cases:

- Happy path.
- Review-required path.
- Blocked path.
- Deterministic ordering.
- Empty optional sections.
- No-live-API behavior.
- Vertical acceptance tests when the ticket touches packet review, grouping,
  export, or central workflow contracts.

Unit tests must not call live LLMs, OCR providers, TARIC endpoints, NTM services,
or external network APIs.

Integration tests may call live services only when they are explicitly marked
with `@pytest.mark.integration`, skipped by default unless required environment
variables are present, and documented in the test.

## Required Commands

Run targeted tests first:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/<target_test_file>.py -q
```

For central batch, packet review, grouping, export, or workflow contract changes,
also run the relevant broader subset:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/ -q
```

For docs-only tickets, run markdown tooling only if already configured in the
repository.

## Manual QA

Required when the ticket changes UI, routes, exports, uploaded-file handling, or
operator-facing workflows.

Document:

- How to start the app or trigger the workflow.
- Which fixture, upload, or sample packet to use.
- What the reviewer should see.
- What export file or audit output should contain.
- What should happen for missing, inconsistent, blocked, or not-checked inputs.

If manual QA is not applicable, state why.

## Data Handling And Security

State whether the ticket touches uploaded documents, OCR text, invoice data,
supplier names, product descriptions, addresses, personal contact data,
telemetry, or logs.

Required guardrails:

- Do not commit raw customer documents.
- Use synthetic or anonymized fixtures.
- Do not log raw document text, invoice amounts, company names, addresses, API
  keys, access tokens, or personal contact data at INFO level or above.
- Keep analytics and telemetry PII-safe and redacted.

## Final Response Requirements

Codex must report:

- Files changed.
- Behavior implemented.
- Tests added or updated.
- Exact commands run.
- Command results.
- Manual QA performed or why it was not applicable.
- Limitations or follow-up recommendations.

## Notes For Codex

- Keep the patch narrow and ticket-scoped.
- For parallel Codex ticket work, follow
  `docs/codex_orchestrator_worktree_workflow.md` for isolated worktrees,
  review handoff fields, reviewer checks, and data-safety rules.
- Use existing architecture and models before creating new systems.
- Prefer deterministic pure functions for workflow logic.
- Add or update tests for every behavior change.
- Preserve reviewability, provenance, auditability, and explicit uncertainty.
- Only create branches, commits, pushes, or pull requests when explicitly asked.
