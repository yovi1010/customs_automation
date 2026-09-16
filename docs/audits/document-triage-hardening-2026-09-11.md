# Document triage hardening — 11 September 2026

Implemented in the working tree. No deployment, commits, provider changes, or customer-document fixtures were added.

## Resulting workflow

1. Extract and retain document evidence, including rejected or unpromoted proposals.
2. Compare eligible facts by field meaning, source independence, party role, and package level.
3. Show Differences for meaningful differences between comparable sources and focused clarification when a material field has multiple credible interpretations. Label source interpretation separately from a document disagreement.
4. Open a provisional declaration draft directly when there are no such questions. Missing data and uncertain document roles remain repair tasks. Source comparison is collapsed by default, not appended as expanded questions under the draft.
5. Preserve source evidence alongside corrections. Calculate only after an explicit reviewer action passes the existing material approval gate.

Navigation, saving a correction, and deferring a difference do not approve evidence or acknowledge away an issue. Calculation and filing readiness remain distinct from access to the draft.

## Implementation map

| Area | Changes and primary files |
| --- | --- |
| Shared review policy | `packet_comparison.py` adds versioned action, comparison basis, independent-source count, question/repair projections, rejected evidence, and dependent-output scope. `batch_flow_resolution.py` uses this policy and preserves original evidence after corrections. |
| Semantic extraction | `field_evidence.py`, reconciler `party.py`, `shipment.py`, and `coordinator.py` reject CMR instructions and party-role words inside contractual prose as party names, recover numbered party regions including multilingual/inline variants, and reject product ratios as package counts even when OCR inserts spaces around the slash. |
| Unfamiliar tables | `extraction_evidence.py` distinguishes printed header cells from column metadata, preserving the first goods row in headerless/continuation tables. Existing positioned evidence, chunking, source identities, and coverage validation remain in use. |
| Invoice authority | `line_set_integrity.py` excludes unpromoted schema-agent proposals from authoritative source-row counts. `structured_extraction.py` prevents summary-only evidence from promoting an invoice goods row while retaining the raw proposal. |
| Recovery | The existing bounded repair pass now includes the affected table header and same-page totals as context. Unrelated goods rows stay excluded. Existing one-attempt and prompt-size limits, replay checks, exact arithmetic, and failure diagnostics remain active. |
| Navigation and draft | `scan.py`, `diffs.py`, `draft.py`, and `routes.py` share the question policy. Draft source rows are projected without inventing decisions. Uncertain fields, candidate rejection, and existing row/coverage review are accessible from the draft. |
| Auditable actions | New draft correction/candidate/calculation handlers use owner scope, expected revisions, detached job copies, the existing command log, and compare-and-swap persistence. Explicit calculation uses the strict approval gate. Rejecting a persisted candidate remains possible when new schema extraction is disabled. |
| Evidence inspection | `source_review.py` exposes original values and optional comparison. `evidence_preview.py` renders a crop only for a matching file checksum and a unique exact OCR anchor with usable geometry. Otherwise the original page opens. |
| Observability | `document_ai_quality.py` adds question precision/recall, unnecessary-question and missed-difference rates, and measured recovery time. Missing denominators/timings are `not_checked`. Navigation logs contain counts only. Triage INFO evidence previews are always redacted. |
| Localization | New draft guidance, recovery actions, and source-state labels are provided in English and Bulgarian. Existing issue localization and design components are reused. |

## Important decisions

- A single valid source is usable evidence, but is not described as independently corroborated.
- Copies with the same content hash do not count as independent agreement.
- Different seller/exporter roles or different packaging levels require clarification of meaning before presenting a difference question.
- Two different references printed on one invoice remain a source interpretation task on the review step. The system does not invent which reference is authoritative or skip this decision as though no review remained.
- OCR failure is not a business contradiction. Rejected text remains inspectable rather than becoming a selectable party or count.
- A proposed extra row does not acquire authority merely by appearing in an extraction candidate collection.
- Invoice arithmetic and coverage remain conservative. The changes do not silently replace a printed amount with a calculated amount.
- A provisional draft is not an approved declaration. Existing dependent calculations and export readiness checks remain responsible for their own prerequisites.

## Verification

Run the acceptance suite from the repository root:

```powershell
.venv/Scripts/python.exe scripts/verify_document_triage.py
```

Final result: **468 passed in 23.19 seconds**. The new-module lint checks, selected correctness lint, and `git diff --check` passed.

The runner selects 26 related suites, forces `CUSTOMS_USE_MOCK_LLM=true`, and creates temporary job/file databases. It does not open the operator's saved job database. Provider behavior in extraction tests uses existing network-free fakes. The suite covers extraction, arithmetic, recovery, source-row integrity, field comparison, approval, revision handling, navigation, document inclusion, and the vertical packet workflow.

New regressions cover CMR conditions, product ratios, multilingual numbered boxes, inline party blocks, headerless tables, summary-only invoice proposals, source independence, same-document references, package levels, question-quality metrics, draft access without decisions, stale revisions, explicit approval after manual recovery, and conservative PDF crops.

Additional checks:

```powershell
git diff --check
.venv/Scripts/python.exe -m ruff check app/pages/batch_flow/source_review.py app/pages/batch_flow/evidence_preview.py src/customs_assistant/batch/document_intelligence/field_evidence.py tests/test_meaningful_packet_review.py tests/test_provisional_draft_review.py scripts/verify_document_triage.py
.venv/Scripts/python.exe -m ruff check app/pages/batch_flow app/routes/batch_flow_resolution.py app/routes/batch_review_surface.py src/customs_assistant/batch/document_intelligence src/customs_assistant/batch/line_set_integrity.py src/customs_assistant/batch/models.py src/customs_assistant/observability/document_ai_quality.py --select E9,F63,F7,F82
```

Full-file lint on existing modules also reports pre-existing style findings, including repeated FastHTML route function names. Those unrelated modules were not reformatted wholesale.

A headless Edge rendering check used a synthetic Bulgarian draft with outbound requests blocked. At 1440 px it had no horizontal page overflow and no duplicate element IDs. This was a rendering check, not a deployed-system or live-provider evaluation.

## Limits and rollout

Unknown layouts may still need human correction. The acceptance corpus proves the covered failure modes; it does not establish accuracy on every supplier, language, scan quality, or layout. The fallback is explicit uncertainty and a repairable draft, not a claim of successful extraction.

The source crop intentionally abstains for missing checksums, uncertain/repeated anchors, missing geometry, or rotations that cannot be mapped safely. Advanced row promotion/joining and coverage repair reuse the existing packet-review workbench.

Existing failed packets are not automatically reprocessed against a live provider. Opening them uses the new comparison and draft policies; fixing their original extraction may still require a source correction, candidate disposition, or the existing re-extraction action. Prior approvals are not fabricated or rewritten.

Before deployment, exercise the accepted customer packet and additional held-out layouts in the normal authorized evaluation environment. Use the new question metrics together with the existing field, row-boundary, and arithmetic metrics: reducing the question count alone is not evidence of improved quality. No production accuracy or recovery-time claims have been inferred from synthetic tests.


## Follow-up: reported UI regression and amount error

The saved packet `59c7402f-fdc2-500b-a9f1-ac2a8637dc05` was inspected read-only. The separate task **Improve packet review UI** contributed commit `83af4e0b`, which changed Diffs styling. The expanded corrections and generic issue cards under the draft were introduced by this task's `source_review.py`, not that styling commit. Links from those cards incorrectly opened a summary-fragment endpoint as a standalone page.

The expanded draft additions have been removed. The draft now has one collapsed optional source comparison section, with fields individually collapsed. It emits no generic issue cards. Advanced row review links directly to `/surface`, eliminating the intermediate almost-empty summary page. Source evidence and audited correction endpoints remain available. The existing compact Diffs styling and backend extraction safeguards are retained.

Comparison policy v2 keeps multiple credible references for one field on the review step as a source interpretation question. The saved packet now yields one such invoice-reference question. Direct navigation to Draft also returns to unresolved review, unless the reviewer explicitly chose the existing flagged-draft path. The review heading distinguishes these questions from business disagreements.

The invoice PDF visually shows 19,800, whereas saved OCR reads 19,600. The saved OCR row also contains the correct unit price. The description/weight/amount extractor consumed that line as quantity, discarded the price, and later used the total. Consequently quantity-price validation was not checked. It now retains adjacent same-currency printed unit price and row amount, activating the existing arithmetic check. A replay of the actual saved OCR excerpt preserves one row and its printed price, reports arithmetic failure, and does not overwrite the OCR amount. Synthetic tests cover this exact layout, missing price abstention, and propagation into coverage validation. This is detection and preservation for review, not an automatic OCR digit correction.

The saved packet still has legacy material-approval blockers beyond the comparison question, including party roles, packaging scope, transport, incomplete extraction, and document triage. Cleaning up the UI does not resolve or waive them. Its existing amount and approvals were not rewritten. Unifying actionable comparison questions with the older approval issue system remains necessary before claiming the entire packet can complete without additional review. The older optional review workspace was not redesigned in this patch.

Verification: the regression tests failed before the fixes (routing, expanded draft panel, lost unit price), then passed. `.venv/Scripts/python.exe scripts/verify_document_triage.py` passed **472 tests** with isolated databases and mocked providers. Focused Ruff correctness checks passed. Headless Edge rendered the actual saved packet offline at 1440 x 1000: no horizontal overflow, zero visible correction forms on the initial draft, and zero generic issue cards. Source comparison opens on demand. This was an offline render and source replay, not a live end-to-end provider run. No customer documents were added to fixtures.
