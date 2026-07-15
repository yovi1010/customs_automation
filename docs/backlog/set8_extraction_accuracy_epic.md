# EPIC: Recover SET_8 and make LLM-assisted document extraction measurable

This file is a planning artifact containing GitHub-ready issue bodies. It does
not create GitHub issues and does not implement the changes.

Related implementation tickets for the new extraction flow are in
`docs/backlog/llm_extraction_accuracy_flow_tickets.md`.

## Outcome

The existing BATCH workflow must convert readable OCR and layout evidence into
complete, reviewable candidate facts before classification, origin, valuation,
TARIC, duty, or BG415A work starts. SET_8 proves that the current implementation
does not yet do that reliably: the OCR is materially readable, 11 live model
calls completed without provider failure, but the workflow ended with no goods
rows and no downstream customs result.

This epic preserves the 10 defects observed in the 15 July 2026 SET_8 desktop
run and adds a bounded implementation plan for the improved flow:

```text
OCR text + layout
        |
        v
reviewer-selected primary invoice and reviewed document roles
        |
        v
existing DocumentObjectExtractionAgent creates candidates only
        |
        v
deterministic candidate fusion, arithmetic, coverage, and source checks
        |
        +---- failed invariants ----> one targeted verifier/repair pass
        |                                  |
        |                                  v
        +---------------------------- revalidate
        |
        v
reviewer promotes/corrects candidates with an audit event
        |
        v
immutable reviewed snapshot
        |
        v
classification -> origin -> valuation -> TARIC/duty -> draft export
```

The LLM remains a candidate generator. It must not write authoritative packet
facts, declaration lines, customs codes, origin conclusions, customs values,
duty rates, or XML fields directly.

## Stakeholders and why this matters

- **Customs reviewer:** should validate extracted rows and evidence instead of
  manually rebuilding a clear invoice.
- **Compliance owner:** needs an explicit audit trail and must not receive a
  false success when rows, origin proof, charges, or enrichment are missing.
- **Engineering:** needs stage-level evidence explaining why a live model call
  produced zero promoted facts.
- **Business:** has already invested in OCR and structured extraction; the value
  is realized only when readable packets proceed to reviewed customs decisions.

## Verified current state

Verified on `master` at `6ce3eaa5` and in the 15 July 2026 live SET_8 run.

### Live evidence

| Signal | Observed result |
|---|---|
| Uploaded documents | 17 PDFs |
| Primary invoice | Explicitly selected by the reviewer |
| Live model calls | 11 completed; no provider failure recorded |
| Screens reviewed | 22 |
| Screenshots | 73 |
| Browser JavaScript errors | 0 |
| Invoice rows promoted | 0 instead of 2 |
| Terminal result | No extracted goods rows |
| Classification/origin/valuation/TARIC/duty/XML | Not produced |

The local evidence report is
`.gstack/qa-reports/set8-live-20260715-220042/qa-report-localhost-set8-2026-07-15.md`.
It is intentionally not a committed customer-document fixture.

### Packet review targets

The following values are evidence-review targets, not autonomous legal
conclusions:

| Area | SET_8 review target |
|---|---|
| Invoice | `200702-CY-B124`, 2020-08-10, CIF Varna, USD 41,859 |
| Line 1 | Phosphoric acid; 13.3 MT; 380 drums; USD 810/MT; USD 10,773 |
| Line 2 | Phosphoric acid; 39.6 MT; 24 IBC; USD 785/MT; USD 31,086 |
| Shipment totals | 52.9 MT net; 54,838 kg gross; 404 packages |
| Origin evidence | China, non-preferential Certificate of Origin |
| Classification evidence | HS `2809.20` on the certificate |
| Regulatory context | 2020-10-02; destination BG; origin CN; procedure 4000; no preference claim |
| Prior duty evidence | 5.5% and BGN 3,851.17, as comparison evidence only |

### Existing implementation that must be extended

| Capability | Existing implementation | Remaining gap exposed by SET_8 |
|---|---|---|
| LLM provider boundary | `src/customs_assistant/core/llm_providers.py:53` and `:1020` | Do not add a raw Gemini/provider call outside this abstraction. |
| Schema-aware LLM extractor | `src/customs_assistant/batch/document_intelligence/structured_extraction.py:842` | The agent exists, but the live result did not populate the invoice or supporting facts. |
| Agent orchestration | `structured_extraction.py:1733` and `app/main.py:5632` | Per-document run/parse/validation/promotion outcomes are not visible enough to isolate zero-output failures. |
| Prompt and bounded repair | `structured_extraction.py:2421`, `:2587`, and `:2849` | Input is text-truncated, output is capped, and repair targets validation issues rather than explicit row-coverage gaps. |
| Typed extraction output | `document_intelligence/models.py:2187` | `SchemaExtractionResult` needs an explicit coverage/run contract and exhaustive not-found reporting. |
| Invoice extraction state | `document_intelligence/models.py:2303` | State exists, but not every candidate path proves coverage before reporting complete. |
| Layout candidate merge | `document_intelligence/reconciler/coordinator.py:991` | Any non-empty layout result currently sets `COMPLETE` and `coverage_invariants_passed=True`; that is not proof of row completeness. |
| Line-set gate | `src/customs_assistant/batch/line_set_integrity.py:694` and `:803` | It blocks unsafe downstream work but does not recover a readable invoice that produced zero rows. |
| Document validation | `document_intelligence/validation.py:355` | Review must block material omissions and preserve explicit reviewer acknowledgements. |
| Review bundle route | `app/main.py:5632` | A caught enrichment exception falls back to deterministic data, but the reviewer needs a stable extraction status and actionable failure reason. |
| PDF source stream | `app/main.py:6641` and PDF.js handling at `app/pages/batch/fasthtml_routes.py:14175` | The live reviewer saw a blank preview and no source request. |
| Runtime readiness | `app/main.py:1080` | The live UI showed an unavailable banner and an unawaited-coroutine warning despite available dependencies. |

## Root-cause position

The exact cause of every rejected SET_8 value cannot be reconstructed from the
current telemetry. That missing diagnostic evidence is itself the first flow
ticket.

The following code-level contributors are confirmed:

1. The improved flow is not greenfield. `DocumentObjectExtractionAgent` already
   performs schema extraction and repair. Creating another agent would duplicate
   contracts and make promotion rules harder to audit.
2. The current prompt receives `ocr_text[:schema_agent_max_chars]`; the default
   limit is 12,000 characters in `src/customs_assistant/core/config.py:937`-`:968`.
   There is no layout-aware evidence budget or row-inventory pass at that seam.
3. The repair call rewrites a complete extraction payload based on validation
   issues. It does not return narrow patch operations against stable candidate
   IDs and is not explicitly driven by missing-row coverage.
4. The layout merge path can mark extraction complete merely because at least
   one layout candidate exists. Completeness must be computed, not assigned.
5. Provider success is not extraction success. The run proved 11 completed model
   calls, but did not expose, per document, whether the call was triage,
   extraction, verification, repair, parsed, rejected, or promoted.

The following causes remain hypotheses until reproduced with the new trace:

- prompt truncation removed material evidence;
- JSON parsed but every candidate failed source or schema validation;
- document role selection chose a schema without invoice line columns;
- layout candidates overwrote or suppressed LLM/text candidates;
- a later projection or review-state write dropped valid candidates.

No ticket may silently choose one hypothesis before the trace proves it.

## Scope

### In scope

- Close all 10 observed defects with targeted tests and desktop manual QA.
- Improve the existing LLM-assisted schema extraction path.
- Preserve OCR/layout provenance, exact decimals, uncertainty, and audit state.
- Add deterministic row coverage, reconciliation, promotion, and repair gates.
- Add protected live evaluation and shadow rollout for extraction changes.
- Prove the SET_8 primary invoice reaches reviewed declaration lines and then
  reaches downstream domain stages.

### Out of scope

- A new OCR provider or a new LLM provider integration.
- Fine-tuning a model before the prompt/contract/integration path is measured.
- Autonomous customs classification, origin, valuation, duty finalization, XML
  approval, signing, or customs submission.
- Changes to BG415A/MISV schemas or B2B submission.
- Mobile UI work.
- Committing raw SET_8 documents, raw OCR, screenshots, or commercial values as
  customer fixtures. Tests must use synthetic or approved redacted data.

## What is working well and must not be replaced

- The provider abstraction in `core/llm_providers.py`.
- Canonical OCR/layout artifacts and immutable file identity.
- Existing `SchemaExtractionResult`, `GoodsLineCandidate`,
  `InvoiceLineExtractionResult`, observation, snapshot, and line-integrity
  contracts. Extend them rather than creating parallel public models.
- Exact `Decimal` arithmetic and typed money/currency handling.
- Existing document validation, append-only review commands, snapshots,
  readiness, entity graph, and domain dossier boundaries.
- Strict origin semantics: a Certificate of Origin may support
  non-preferential origin but is not preferential proof by itself.
- The human reviewer remains the authority for promotion/override.

## Child issue inventory

The original severity count remains **2 Critical, 6 High, and 2 Medium**.

| ID | Title | Severity | Effort | Dependencies |
|---|---|---:|---:|---|
| SET8-001 | Convert the reviewed commercial invoice into two structured rows | Critical | 2 days | EXTRACT-001 through EXTRACT-007 |
| SET8-002 | Preserve Certificate of Origin facts and line coverage | Critical | 2 days | SET8-003, EXTRACT-002, -003, -007, -008 |
| SET8-003 | Correct supporting-document type and role routing | High | 3 days | EXTRACT-001, -002 |
| SET8-004 | Preserve packing-list and bill-of-lading logistics facts | High | 2 days | SET8-003, EXTRACT-002, -003, -008 |
| SET8-005 | Extract insurance facts for valuation without confusing insured value and premium | High | 2 days | SET8-003, EXTRACT-002, -003, -008 |
| SET8-006 | Block document approval when material facts or rows are unresolved | High | 2 days | EXTRACT-006, -009 |
| SET8-007 | Restore source PDF rendering on every review screen | High | 2 days | None |
| SET8-008 | Execute dated TARIC and duty review after approved rows exist | High | 2 days | SET8-001, SET8-002, EXTRACT-010 |
| SET8-009 | Return accurate runtime-readiness state without coroutine warnings | Medium | 1 day | None |
| SET8-010 | Localize and deduplicate reviewer validation messages | Medium | 1.5 days | None |

The 12 new flow tickets are listed in
`docs/backlog/llm_extraction_accuracy_flow_tickets.md`.

## Dependency and delivery waves

```text
Wave 0  EXTRACT-001 tracing
        SET8-007 PDF preview
        SET8-009 runtime readiness
        SET8-010 localization

Wave 1  EXTRACT-002 canonical contract
        EXTRACT-003 layout-aware evidence pack
        SET8-003 document routing

Wave 2  EXTRACT-004 row-complete LLM candidates
        EXTRACT-005 deterministic candidate fusion
        EXTRACT-006 coverage and reconciliation gate

Wave 3  EXTRACT-007 targeted repair
        SET8-001 primary invoice
        SET8-002 origin certificate
        SET8-004 logistics facts
        SET8-005 insurance facts

Wave 4  EXTRACT-008 cross-document handoffs
        EXTRACT-009 reviewer promotion/correction
        SET8-006 approval blocker

Wave 5  EXTRACT-010 downstream snapshot handoff
        SET8-008 TARIC/duty execution

Wave 6  EXTRACT-011 protected evaluation
        EXTRACT-012 shadow rollout and rollback
```

The order matters. Accuracy work without EXTRACT-001 cannot prove where values
were lost. LLM candidate generation must precede repair. Review and downstream
work must consume deterministic, coverage-checked candidates, not raw model
output. Live promotion is last because it depends on measurable candidate and
review behavior.

## Epic definition of done

1. Every observed SET_8 defect is closed by its own testable ticket.
2. The normal desktop UI path promotes exactly two SET_8 invoice rows in source
   order with exact reviewed values and source anchors.
3. The invoice header reconciles to USD 41,859 and both quantity-times-unit-price
   checks reconcile exactly.
4. Certificate, logistics, and insurance facts remain role-correct, source-cited,
   and reviewable.
5. Approval is disabled for missing material rows, unresolved arithmetic, stale
   extraction, or unacknowledged role conflicts.
6. An approved immutable snapshot reaches classification, origin, valuation, and
   dated TARIC/duty stages. Missing legal conditions remain `needs_review` or
   `not_checked`, never fabricated success.
7. Protected metrics meet the existing BATCH-R2 promotion gates: invoice-line
   recall >=95%, precision >=98%, exact money/currency >=99%, auto-accept
   precision >=99.8%, with zero silent critical row/page loss. Results include
   sample counts and 95% confidence intervals.
8. The default test suite makes no live provider calls.
9. No customer document, OCR text, company, address, or commercial payload is
   committed or logged at INFO or above.
10. Extraction can be disabled or rolled back to the previous version without
    corrupting reviewed snapshots.

---

## SET8-001: Convert the reviewed commercial invoice into two structured rows

### Context

The primary invoice OCR exposes the invoice number, date, CIF term, currency,
two goods rows, unit prices, line values, and total. The structured review shows
no header values and no rows, and the workflow stops before all customs domains.

### Root cause to prove

The loss can occur at agent execution, response parsing, validation, candidate
fusion, projection, or review persistence. EXTRACT-001 must identify the exact
stage before this ticket changes extraction behavior.

### Goal

Produce two reviewable commercial-invoice candidates and preserve them through
review, normalization, snapshot creation, and job status.

### Implementation details

- Add a synthetic SET_8-style invoice with the two exact row shapes and split
  packaging units; do not use the customer PDF.
- Exercise the same `_build_review_document_bundle` and confirmation path used by
  the UI, not a direct fixture-only adapter.
- Reuse `DocumentObjectExtractionAgent`, `SchemaExtractionResult`,
  `InvoiceLineExtractionResult`, and line-set integrity contracts.
- Preserve row order and distinct source identities even though the descriptions
  are similar.
- Empty model output, parse rejection, or validation rejection must produce one
  stable blocking issue with a rerun/manual-entry action.

### Acceptance criteria

1. The synthetic invoice produces exactly two candidates and two reviewed rows.
2. Row 1 is 13.3 MT at USD 810/MT with line value USD 10,773 and 380 drums.
3. Row 2 is 39.6 MT at USD 785/MT with line value USD 31,086 and 24 IBC.
4. Sum of rows is exactly USD 41,859; neither row is merged or duplicated.
5. Every material cell has a document/page/row or text-span source anchor.
6. Zero rows from readable invoice signals is `blocked`, never a successful
   empty invoice.
7. Default tests use a fake LLM provider; an opt-in live SET_8 run verifies the
   normal UI path.

### Tests

- Add `tests/test_set8_primary_invoice_live_path.py` with happy, parse-failure,
  rejected-candidate, and zero-row cases.
- Extend `tests/test_batch_commercial_invoice_table_extraction.py` and
  `tests/test_batch_invoice_atr_review_regressions.py` for exact row identity.
- Extend `tests/regression/test_packet_regression.py` only with synthetic/redacted
  expected data.

### Rollback and effort

Feature-flag the changed extraction/promotion version. Revert the ticket and
select the prior version; existing reviewed snapshots remain immutable.

Estimated effort: 0.5 day reproduction and trace, 0.5 day integration fix,
1 day tests and desktop QA.

### Files to inspect first

- `app/main.py:5632`
- `src/customs_assistant/batch/document_intelligence/structured_extraction.py:1733`
- `src/customs_assistant/batch/document_intelligence/structured_extraction.py:2421`
- `src/customs_assistant/batch/document_intelligence/reconciler/coordinator.py:991`
- `src/customs_assistant/batch/line_set_integrity.py:694`

---

## SET8-002: Preserve Certificate of Origin facts and line coverage

### Context

The document is correctly recognized as a Certificate of Origin, but the UI
shows no origin evidence and no origin country. The OCR contains China, invoice
linkage, two product/package entries, weights, certificate identifiers, and HS
2809.20.

### Goal

Create reviewable non-preferential origin evidence linked to the correct invoice
rows without treating the certificate as preferential proof.

### Implementation details

- Use the Certificate of Origin review schema and existing
  `certificate_goods_rows`; do not add origin logic to valuation or
  classification modules.
- Extract production/origin country, certificate number, issuer, invoice
  reference, goods-row coverage, HS evidence, packages, and weights.
- Route HS 2809.20 as classification evidence only.
- Preserve explicit evidence semantics: non-preferential certificate evidence,
  not a preference claim or REX proof.
- Ambiguous row coverage becomes a reviewer link question.

### Acceptance criteria

1. Country `CN` and certificate identity are visible with source anchors.
2. Both certificate goods rows are represented or an explicit coverage issue
   identifies the missing row.
3. HS `2809.20` reaches the classification evidence dossier as an unapproved
   candidate.
4. The origin dossier labels the document non-preferential and does not claim a
   preferential rate.
5. Invoice linkage cites the invoice reference or a reviewer command.
6. Missing/ambiguous certificate data is `needs_review`, not “no origin
   evidence” when evidence is present.

### Tests

- Add `tests/test_set8_certificate_origin_extraction.py` with complete,
  one-row-missing, wrong-country, and no-preference cases.
- Extend `tests/test_batch_origin_evidence_semantics.py` and
  `tests/test_batch_schema_line_item_classification_evidence.py`.
- Add a domain-dossier assertion in `tests/test_snapshot_bound_domain_dossiers.py`.

### Rollback and effort

Revert the schema/extractor change; keep any reviewer corrections as append-only
events. Estimated effort: 0.5 day fixture/trace, 0.75 day extraction and routing,
0.75 day tests.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/models.py:2835`
- `src/customs_assistant/batch/document_intelligence/structured_extraction.py:5650`
- `src/customs_assistant/batch/document_intelligence/reconciler/extractors/origin.py`
- `src/customs_assistant/batch/declaration_origin.py`

---

## SET8-003: Correct supporting-document type and role routing

### Context

The live run promoted a notice of arrival and dispatch instruction toward
commercial-invoice roles, treated service invoices as payment orders, and
described a health certificate as a freight invoice. Wrong roles select the
wrong extraction schema and discard customs-relevant evidence.

### Goal

Classify each SET_8 document into the correct legal function or abstain for
review, without promoting supporting records to primary invoice.

### Implementation details

- Add synthetic examples for notice of arrival, dispatch instruction, service or
  terminal invoice, payment order, health certificate, freight invoice, and
  commercial invoice.
- Produce top candidates, score/margin, evidence signals, and explicit
  `needs_review` when the margin is below the per-family threshold.
- Make reviewer-selected primary status an independent role decision; document
  type classification cannot silently replace it.
- Preserve useful secondary roles, including valuation charge evidence and
  regulatory/technical certificate evidence.

### Acceptance criteria

1. A notice of arrival and dispatch instruction cannot auto-promote to primary
   goods invoice.
2. Service/terminal invoices retain invoice and charge evidence and are not
   routed as payment orders.
3. A health certificate remains certificate/regulatory evidence, not freight
   invoice evidence.
4. Low-margin cases abstain with top alternatives and one reviewer action.
5. Every decision records deterministic signals, optional LLM suggestion, model
   version, and reviewer override.
6. Page/segment coverage remains exactly once with deterministic ordering.

### Tests

- Add `tests/test_set8_supporting_document_routing.py` for all observed types.
- Extend `tests/test_document_triage_classifier.py`,
  `tests/test_document_classification_calibration.py`, and
  `tests/test_batch_bundled_pdf_detection.py`.
- Add UI coverage for override and abstention in
  `tests/test_batch_document_specific_review_panels.py`.

### Rollback and effort

Keep old thresholds as the rollback configuration. Estimated effort: 1 day
fixtures/calibration, 1 day routing, 1 day tests and review QA.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/triage.py:663`
- `src/customs_assistant/batch/document_intelligence/calibration.py`
- `src/customs_assistant/batch/document_intelligence/review_schemas.py`
- `src/customs_assistant/batch/document_intelligence/segment_authority.py`

---

## SET8-004: Preserve packing-list and bill-of-lading logistics facts

### Context

The packing list contains 404 packages, 52,900 kg net, and 54,838 kg gross, but
the structured output loses package count and reports gross weight as 3 MT. The
bill of lading loses reference, packages, route, container, and weight evidence.

### Goal

Extract and reconcile logistics facts with exact units, source anchors, document
scope, and conflicts against invoice/shipment evidence.

### Implementation details

- Use typed package count, package type, net weight, gross weight, weight unit,
  container, vessel, route, and transport reference fields.
- Prevent dates and ordinal values from entering container/vehicle fields.
- Keep aggregate shipment rows separate from item rows.
- Reconcile invoice, packing list, and bill of lading without overwriting a
  conflict; show both values and source documents.

### Acceptance criteria

1. The SET_8-style packing list yields 404 packages, 52,900 kg net, and 54,838 kg
   gross.
2. The B/L yields its transport reference, route/vessel, containers, 404
   packages, and available weights.
3. Values retain unit and document/page/row source anchors.
4. Impossible conversions or date-as-container candidates are rejected with a
   stable reason.
5. Cross-document mismatches create one conflict with affected shipment/line
   IDs; no value silently wins.

### Tests

- Add `tests/test_set8_logistics_fact_extraction.py`.
- Extend `tests/test_batch_fact_routing.py`,
  `tests/test_packet_conflict_detection.py`, and
  `tests/test_document_entity_graph.py`.

### Rollback and effort

Revert the specific extractors and keep prior facts as review-required. Estimated
effort: 0.75 day extractor, 0.5 day reconciliation, 0.75 day tests.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/reconciler/extractors/transport.py`
- `src/customs_assistant/batch/document_intelligence/reconciler/extractors/declaration_facts/shipment.py`
- `src/customs_assistant/batch/document_intelligence/models.py:2502`

---

## SET8-005: Extract insurance facts for valuation without confusing insured value and premium

### Context

The insurance document is typed correctly but contributes no material valuation
facts. It contains invoice linkage, insured party, goods, insured amount USD
46,044.90, date, and claim context. Insured value is not the same as insurance
premium or includable customs-value adjustment.

### Goal

Expose insurance evidence with correct amount semantics and require a reviewer
decision before any valuation inclusion.

### Implementation details

- Add typed `insured_value`, `premium_or_cost`, currency, coverage start,
  invoice/shipment link, route, and source fields.
- Never treat insured value as the insurance cost.
- Route a known premium/cost to the transaction-scoped valuation ledger only
  after scope and inclusion review.
- If only insured value exists, show it as corroborating evidence and ask for the
  premium/cost or an explicit inclusion decision.

### Acceptance criteria

1. USD 46,044.90 is displayed as insured value with source, not as premium.
2. Missing premium/cost creates a field-specific reviewer question.
3. No amount enters customs-value arithmetic without currency, scope, source,
   semantic level, and inclusion decision.
4. Invoice/shipment linkage is explicit and auditable.
5. CIF/CIP evidence does not double-add included insurance.

### Tests

- Add `tests/test_set8_insurance_evidence.py` with insured-value-only, explicit
  premium, currency mismatch, ambiguous scope, and CIF double-count cases.
- Extend `tests/test_charge_and_document_allocation.py`,
  `tests/test_batch_valuation_adjustments.py`, and
  `tests/test_batch_valuation_readiness.py`.

### Rollback and effort

Disable the new insurance extractor/ledger adapter while preserving source
documents and reviewer events. Estimated effort: 0.75 day contract/extractor,
0.5 day valuation adapter, 0.75 day tests.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/reconciler/extractors/valuation.py`
- `src/customs_assistant/batch/declaration_valuation.py`
- `src/customs_assistant/batch/valuation_readiness.py`

---

## SET8-006: Block document approval when material facts or rows are unresolved

### Context

The live review allowed confirmation of a primary invoice with all header fields
and rows missing. Other documents were marked ready despite OCR warnings or role
errors. Human review is not effective if approval does not name unresolved
material consequences.

### Goal

Make approval revision-specific, evidence-aware, and impossible while material
blockers are unresolved or unacknowledged.

### Implementation details

- Derive approval state from canonical validation/readiness, not UI-local rules.
- Block on zero primary-invoice rows with invoice signals, incomplete row
  coverage, unreconciled totals, missing source anchors, material verifier
  disputes, role conflicts, stale revisions, and failed/not-run extraction.
- Allow a documented reviewer override only where policy permits it; require
  reason, actor, timestamp, revision, affected field/row IDs, and downstream
  invalidation.

### Acceptance criteria

1. The SET_8 primary invoice cannot be approved with zero rows.
2. The approval control lists blocker count and focuses the first actionable
   field/row/source.
3. `not_checked` never renders as ready or “no issues.”
4. Any permitted override is append-only and invalidates affected downstream
   decisions.
5. Reloading the page preserves the exact revision and decision state.

### Tests

- Add `tests/test_set8_material_approval_gate.py`.
- Extend `tests/test_batch_review_command_routes.py`,
  `tests/test_batch_dependency_invalidation.py`, and
  `tests/test_batch_approval_blocker_i18n.py`.

### Rollback and effort

Revert the UI projection while retaining the stricter server validation. Do not
roll back to an unsafe approval path. Estimated effort: 0.75 day gate, 0.5 day
UI/command integration, 0.75 day tests/manual QA.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/validation.py:355`
- `src/customs_assistant/batch/document_intelligence/review_commands.py`
- `app/routes/batch_review_surface.py`
- `app/pages/batch/fasthtml_routes.py`

---

## SET8-007: Restore source PDF rendering on every review screen

### Context

All tested PDF review screens displayed a blank placeholder. No PDF stream
request appeared and no visible error was shown, so the reviewer could not
compare extracted facts with source pages.

### Goal

Render the active PDF/page reliably, expose loading/error states, and keep source
navigation synchronized with the reviewed document and field.

### Implementation details

- Reproduce with the current PDF.js initialization, tab switching, and file
  stream route.
- Verify authorization, URL generation, lazy initialization, hidden-pane size,
  active file identity, and request lifecycle.
- Add visible retry/error state; never present a blank pane as successful load.
- Preserve existing immutable file identity and owner/session isolation.

### Acceptance criteria

1. Every supported PDF emits one authorized stream request when activated.
2. The first page renders within 3 seconds as the median of five cold-viewer
   activations using Chromium at 1440x1000, local cached file storage, and a
   synthetic PDF of at most 10 pages/5 MB; the test records browser version and
   machine identifier/hash for comparison.
3. Switching among all 17 synthetic documents keeps the correct active file and
   page without blank or thumbnail-collapse states.
4. Source-anchor navigation opens the correct page and highlights or focuses the
   referenced area when geometry exists. When only a text span exists, it opens
   the correct page and focuses the matching extracted-text excerpt.
5. 404, authorization failure, corrupt PDF, and PDF.js failure show localized
   retryable errors.
6. No mobile work is included.

### Tests

- Add `tests/test_set8_pdf_review_preview.py` for rendered URL/active identity.
- Extend `tests/test_batch_ocr_state_transitions.py` and
  `tests/test_batch_review_source_links.py`.
- Perform desktop browser QA with screenshots for load, switch, source jump, and
  error states.

### Rollback and effort

Revert the PDF initialization change; the stream route remains unchanged.
Estimated effort: 0.5 day reproduction, 0.75 day fix, 0.75 day tests/visual QA.

### Files to inspect first

- `app/main.py:6641`
- `app/pages/batch/fasthtml_routes.py:13956`
- `app/pages/batch/fasthtml_routes.py:14175`
- `tests/reproductions/repro_ocr_pdf_zoom_thumbnail_collapse.py`

---

## SET8-008: Execute dated TARIC and duty review after approved rows exist

### Context

No TARIC or duty work ran because the workflow produced zero declaration lines.
SET_8 contains HS and origin evidence plus a prior payment record, but the
application must perform its own date/country/procedure-aware determination.

### Goal

After reviewer-approved lines and regulatory context exist, execute the normal
classification/TARIC/duty path and display checked, conditional, failed, and
not-checked components separately.

### Implementation details

- Consume only the approved snapshot from EXTRACT-010.
- Keep document HS 2809.20 and prior 5.5%/BGN 3,851.17 values as comparison
  evidence, not authoritative current outputs.
- Pass 2020-10-02, BG, CN, procedure 4000, and no-preference state unchanged.
- Preserve conditional measures and unresolved conditions; do not collapse them
  to a single effective rate.

### Acceptance criteria

1. Both approved lines reach classification and dated TARIC evaluation.
2. The outgoing TARIC context contains the reviewed date, destination, origin,
   procedure, preference state, and selected code candidate.
3. Primary measure discovery, conditions, duty expression, NTM, and calculation
   expose separate statuses and source/version timestamps.
4. Prior duty evidence is displayed as a variance/comparison only.
5. Missing classification approval or unresolved measure conditions produces
   `needs_review`/`not_checked`, not a fabricated duty.
6. An integration test uses a fake TARIC provider by default; a separately
   authorized live check is opt-in.

### Tests

- Add `tests/test_set8_approved_snapshot_taric_path.py`.
- Extend `tests/test_batch_taric_enrichment_pipeline.py`,
  `tests/test_declaration_group_taric_status.py`, and
  `tests/test_batch_decision_pipeline.py`.

### Rollback and effort

Disable the new snapshot handoff and retain the packet as review-required. Never
fall back to a document-stated duty as authoritative. Estimated effort: 0.5 day
handoff, 0.75 day status/duty integration, 0.75 day tests.

### Files to inspect first

- `src/customs_assistant/batch/declaration_classification.py`
- `src/customs_assistant/batch/taric_enrichment.py`
- `src/customs_assistant/core/duty_service.py`
- `src/customs_assistant/batch/decision_pipeline.py`

---

## SET8-009: Return accurate runtime-readiness state without coroutine warnings

### Context

The live UI displayed “System capability status unavailable” while telemetry
reported OCR, LLM, origin index, and TARIC content available. Backend output
included an unawaited `build_production_readiness` coroutine warning.

### Goal

Make readiness refresh deterministic and truthful for developer, degraded review,
and production-ready modes.

### Implementation details

- Reproduce on application startup and periodic refresh using the current sync
  wrapper.
- Assert no async readiness builder leaks through a sync boundary.
- Preserve the last successful report only with a visible stale timestamp; do not
  silently replace failure with production-ready.
- Emit safe component/error-class telemetry without raw configuration or secrets.

### Acceptance criteria

1. Startup and two refresh cycles emit no unawaited-coroutine warning.
2. Available components render individually and unavailable components name the
   reviewer impact/action.
3. Refresh failure renders stale/unavailable with last-checked time, never a
   contradictory blanket status.
4. Tests cover sync call, async loop, exception, stale result, and shutdown.

### Tests

- Add `tests/test_set8_runtime_readiness_refresh.py`.
- Extend `tests/test_production_readiness.py` and component rendering tests.

### Rollback and effort

Revert the refresh implementation and disable periodic refresh while retaining a
startup-only degraded banner. Estimated effort: 0.25 day reproduction, 0.25 day
fix, 0.5 day tests.

### Files to inspect first

- `app/main.py:1080`
- `app/components/runtime_readiness.py`
- `src/customs_assistant/core/startup_diagnostics.py:340`

---

## SET8-010: Localize and deduplicate reviewer validation messages

### Context

Bulgarian review screens expose internal English strings and raw schema/Pydantic
vocabulary. Some issues repeat and do not consistently name the document, field,
consequence, and required reviewer action.

### Goal

Render stable localized issue codes as concise Bulgarian reviewer guidance while
preserving technical detail in a safe debug/audit view.

### Implementation details

- Replace route-generated English labels with stable issue/action codes.
- Map schema and Pydantic failures to field-aware localized messages; never show
  raw exception strings as primary reviewer text.
- Deduplicate on issue code, document/segment ID, field/row ID, and source anchor.
- Keep the original safe error class/code in audit metadata.

### Acceptance criteria

1. Bulgarian UI contains no observed English strings such as “Field verification
   disputed” or “Not eligible as primary goods invoice.”
2. Every issue identifies the document, field/row, consequence, and next action.
3. Duplicate issues collapse deterministically without losing distinct sources.
4. English and Bulgarian locale key sets remain in parity.
5. Missing translation keys fail tests instead of rendering raw internal text.

### Tests

- Add `tests/test_set8_review_issue_localization.py`.
- Extend `tests/test_batch_localization.py` and
  `tests/test_batch_approval_blocker_i18n.py`.

### Rollback and effort

Revert the presentation mapper while retaining stable issue codes in contracts.
Estimated effort: 0.5 day mapping/locales, 0.5 day tests, 0.5 day desktop QA.

### Files to inspect first

- `app/pages/batch/fasthtml_routes.py:9008`
- `app/locales/bg.json`
- `app/locales/en.json`
- `src/customs_assistant/batch/document_intelligence/review_summary.py`

## Required verification commands for this defect group

Run targeted commands per ticket first. Before closing the epic, run:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'
python -m pytest tests/test_set8_primary_invoice_live_path.py tests/test_set8_certificate_origin_extraction.py tests/test_set8_supporting_document_routing.py tests/test_set8_logistics_fact_extraction.py tests/test_set8_insurance_evidence.py tests/test_set8_material_approval_gate.py tests/test_set8_pdf_review_preview.py tests/test_set8_approved_snapshot_taric_path.py tests/test_set8_runtime_readiness_refresh.py tests/test_set8_review_issue_localization.py -q
python -m pytest tests/regression/test_packet_regression.py tests/regression/test_packet_quality_metrics.py tests/regression/test_ca12_acceptance_guardrails.py -q
python -m pytest tests/ -q
```

The final protected live run is opt-in, uses local raw packet mappings, and must
not upload or commit its raw documents or screenshots. The final mock-only full
suite allows zero new failures, errors, or unexpected skips against the baseline.
Desktop evidence is produced by `tools/run_set8_desktop_regression.py`, retained
for 30 days by default, and signed off by the product owner, customs-compliance
reviewer, and engineering owner.
