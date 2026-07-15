# Product Roadmap

## MVP Thesis

Customs Assistant should help a customs operator turn one uploaded document
packet into a reviewable declaration-preparation pack with less manual retyping
and a clearer list of missing or risky items.

The Release 1 workflow is:

1. Upload a customs document packet.
2. Extract structured fields and declaration lines.
3. Detect missing documents, missing facts, and inconsistent facts.
4. Normalize invoice lines and group them by tariff candidate.
5. Surface classification, valuation, origin, TARIC, and NTM blockers for human
   review.
6. Export reviewed Excel and audit outputs for broker handoff or internal
   compliance review.

The product remains human-in-the-loop. AI output must be evidence-backed,
reviewable, and explicitly uncertain where facts or enrichment are missing. The
system must not present recommendations as final legal advice or autonomous
customs filing.

Release 1 is successful when a pilot user can process one real customs packet
from upload to reviewed Excel/audit output with less manual retyping and a clear
review queue. This is an MVP validation target, not a claim of product-market
fit.

## Sequencing Principles

- Prioritize the document-packet workflow over broad advisory chat features.
- Prefer deterministic pure functions before UI wiring.
- Use existing batch, document-intelligence, classification, valuation, origin,
  and export contracts before creating new parallel systems.
- Expose every stable workflow contract through a test, job state, export
  object, or UI route.
- Preserve source provenance, confidence, issue IDs, reviewer actions, audit
  metadata, and explicit `not_checked` state.
- Avoid live external APIs in unit tests. Use synthetic golden packet fixtures
  and mock LLM behavior by default.
- Prefer `needs_review` or `blocked` when evidence is missing, inconsistent, or
  not checked.

## Vertical-Slice Rule

Every 3 to 4 implementation tickets must expose something visible, exportable,
or integration-testable.

Examples of acceptable vertical exposure:

- A golden packet fixture validated by a vertical acceptance test.
- Packet review state visible in a batch job result.
- Grouped declaration lines exported into an audit DTO or Excel workbook.
- A review summary surfaced in an existing route or HTMX partial.
- A deterministic integration test that exercises upload, extraction fixture,
  validation, grouping, review status, and export output.

Avoid isolated DTOs, internal-only builders, or unconnected service classes
unless the same ticket wires them into a testable workflow boundary.

## Milestone 0: Product And Test Grounding

Goal: make the target workflow repeatable enough that implementation tickets can
move in small, verifiable increments.

Scope:

- Product roadmap and repeatable Codex ticket template.
- Synthetic golden packet fixtures for representative customs packets.
- Vertical acceptance test skeletons for upload-to-review and review-to-export
  paths.
- Documentation of expected statuses, blocker categories, reviewer actions, and
  audit expectations.

Exit criteria:

- Roadmap and ticket template exist under `docs/`.
- At least one synthetic packet fixture describes happy-path, review-required,
  and blocked conditions.
- Vertical acceptance tests can run without live LLM, OCR, TARIC, or NTM calls.
- Future tickets can point to a fixture, expected behavior, and required test
  command.

## Milestone 1: Packet Review Core

Goal: turn extracted document facts into a reviewable packet summary.

Scope:

- Document packet validation using existing `DocumentBundle` and
  `DocumentValidationEngine` boundaries.
- Missing-document, missing-field, OCR-quality, conflict, invoice, certificate,
  and evidence issues mapped to reviewable packet issues.
- Packet status aggregation using `ready`, `needs_review`, `blocked`, and
  `not_checked`.
- Reviewer-facing issue metadata: issue IDs, field keys, document/page
  references, safe evidence snippets, severity, and suggested actions.
- Batch job integration for packet review state.

Exit criteria:

- Packet review summary is generated deterministically from synthetic fixtures.
- Happy path, review-required path, blocked path, deterministic ordering, empty
  optional sections, and no-live-API behavior are covered by tests.
- Batch job output exposes packet review state or an equivalent workflow
  boundary.

## Milestone 2: Declaration Line Grouping And Review Workbench

Goal: normalize extracted declaration lines and organize them into reviewable
tariff candidate groups.

Scope:

- Deterministic line normalization for invoice and declaration facts.
- Grouping by tariff candidate using explicit, tested rules.
- Group-level summary containing member line IDs, candidate codes, evidence,
  confidence, missing facts, and reviewer questions.
- Classification, valuation, and origin adapters that preserve domain
  boundaries and do not bypass existing review/audit mechanisms.
- TARIC/NTM enrichment status wiring with explicit `not_checked`,
  `needs_review`, or `blocked` outcomes when enrichment is unavailable.

Exit criteria:

- Group IDs and member line IDs are stable across runs.
- Group summaries show enough evidence and questions for human review.
- Missing or failed enrichment never appears as success.
- Vertical acceptance tests cover line grouping and group review status from a
  synthetic packet fixture.

## Milestone 3: Reviewed Export And Pilot Workflow

Goal: produce a reviewable Excel/audit output that a pilot user can use for
broker handoff or internal compliance review.

Scope:

- Packet-review export DTO that includes extraction results, validation issues,
  line groups, reviewer decisions, enrichment statuses, and audit metadata.
- Excel workbook integration for declaration lines, missing items, blocker
  review, grouped tariff candidates, valuation notes, and audit references.
- Route or export integration that exposes the reviewed output through an
  existing workflow boundary.
- Pilot metrics for review time, manual retyping avoided, missing/risky items
  found, reviewer overrides, and export completion.

Exit criteria:

- A synthetic packet can flow from fixture or upload boundary to reviewed export
  in an automated vertical acceptance test.
- Excel/audit output preserves provenance, uncertainty, issue IDs, reviewer
  actions, and group membership.
- The UI or export route exposes the output without requiring direct database
  inspection.
- Pilot metrics are redacted and do not log raw document text, commercial
  values, company names, addresses, or personal contact data at INFO level or
  above.

## Definition Of Ready

A roadmap ticket is ready when it includes:

- Product context tied to the document-packet declaration-preparation workflow.
- A narrow goal and explicit non-goals.
- Files to inspect first.
- Expected behavior and acceptance criteria.
- Required tests and exact commands.
- Manual QA expectations when a route, export, or UI surface changes.
- Data handling notes for any document text, invoice data, supplier data, or
  telemetry touched by the change.
- Clear boundary decisions for classification, valuation, origin,
  document-intelligence, batch, export, and core modules.

## Definition Of Done

A roadmap ticket is done when:

- Requested behavior is implemented.
- Tests were added or updated for every behavior change.
- Required targeted tests pass with `CUSTOMS_USE_MOCK_LLM=true`.
- Unit tests do not call live LLM, OCR, TARIC, NTM, database, or external network
  services unless explicitly marked integration and skipped by default.
- The patch is narrow and avoids unrelated refactors.
- Public contracts are typed, documented, and Pydantic-backed when stable across
  module boundaries.
- Workflow outputs preserve provenance, review status, uncertainty, audit
  metadata, and reviewer actions.
- Sensitive data is not logged or committed.
- The final response reports files changed, behavior implemented, tests
  added/updated, exact commands run, command results, and limitations.

## Current Backlog Bundles

- `docs/backlog/batch_declaration_grade_reliability_epic.md` documents the
  declaration-grade BATCH foundation.
- `docs/backlog/set8_extraction_accuracy_epic.md` preserves the 10 defects from
  the 15 July 2026 live SET_8 run.
- `docs/backlog/llm_extraction_accuracy_flow_tickets.md` defines the 12-ticket
  accuracy flow that extends the existing `DocumentObjectExtractionAgent`.
- `docs/backlog/README.md` records status, counts, and recommended sequencing.

## Roadmap Ticket Order

Use this default order unless a ticket explains why it must differ:

1. Golden packet fixtures and vertical acceptance tests.
2. Packet review summary and validation issue surfacing.
3. Batch job integration for packet review state.
4. Deterministic line grouping by tariff candidate.
5. Group classification summary and reviewer questions.
6. TARIC/NTM status and enrichment wiring.
7. Packet-review export DTO and Excel/audit workbook integration.
8. UI route or export route integration.
9. Pilot metrics and feedback.
