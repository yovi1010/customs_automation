# Canonical fact resolution: backend consolidation

## Scope and decision

The attached backend recommendations are implemented through the existing comparison contract and `DocumentValidationEngine`. Workflow pages, step order, styles, and locales were not edited in this task. Their file hashes were checked against a baseline captured before implementation.

Deleting material approval entirely is not an acceptable optimization. The absence of document differences cannot establish source-row completeness, immutable provenance, an authorized snapshot, or valid invoice arithmetic. Those invariants remain. The old review rules now consume canonical field decisions rather than creating independent classification stops for the same source assertions.

## Authoritative field state

`fact_resolution.py` builds a typed, versioned `PacketFactResolution` containing the existing comparison matrix, four field dispositions, canonical values, reason codes, evidence digest, and exact arithmetic checks:

- `resolved`: a canonical value is established.
- `resolved_with_warning`: a canonical value is established while rejected or out-of-scope evidence remains available.
- `needs_review`: a credible conflict or arithmetic discrepancy requires a field decision.
- `missing_uncertain`: a value or its scope cannot be established; this is not fabricated as a difference question.

The matrix retains source documents, pages, excerpts, selected values, and rejected alternatives. Extractor assertions excluded by party role or document scope are now retained explicitly as rejected comparison evidence. Their old issue IDs remain in the validation report for audit.

The Diffs/draft backend adapter and validation use this same resolver. Validation reports persist its result. Review queues carry the resulting stage and related issue IDs; existing readiness adapters consume those reports and queues. No parallel OCR provider, validation engine, global cache, or UI was added.

## Correction and approval consistency

Explicit selections are read by one shared helper from the applied command-log position of the current snapshot. An explicit pick of an existing value is still a real decision, even if it does not change the extracted text. Both comparison and approval now honor it. Merely marking a queue item accepted cannot waive a conflict that still exists in current evidence.

Approval reruns owned validation checks against the current reviewed projection instead of trusting an earlier report. External rule issues and explicit document-checklist requirements are retained. Existing owner, snapshot, revision, source-anchor, and approval checks remain in force. Current field questions are represented once as `fact_resolution:<field-key>` with related legacy issue IDs.

Legacy assertions covered by the same resolved evidence become informational audit records. Unestablished supplemental scope remains a completion/filing warning rather than an independent classification stop. Explicit blocking financial, extraction, document-eligibility, and other safety rules are not downgraded by this consolidation. A provisional draft and a filing-ready declaration remain different capabilities within the same existing workflow.

## Arithmetic and semantics

Printed row values are checked against quantity and printed unit price using exact decimals. Checks explicitly report `passed`, `failed`, or `not_checked`; a missing price is not a successful check. A current arithmetic failure remains a question after an attempted confirmation of the same inconsistent amount. Corrections must make the current facts reconcile.

Header reconciliation and field resolution reuse the existing monetary equation implementation, including discounts, credits, tax, freight, and insurance. An incomplete set of row amounts is not treated as a complete subtotal. No amount is silently replaced by an inferred arithmetic result. Goods subtotal and an explicit tax-inclusive invoice total are distinct semantic roles and are not presented as competing values for one field.

## Saved-packet assessment and performance

The previously reported packet was loaded read-only. Before consolidation its material gate contained six legacy `decision` blockers outside the Diffs question. The revised gate has the invoice-reference question as the immediate field decision and no additional legacy classification blockers; completion warnings remain. The stored job, amounts, and approvals were not rewritten or reprocessed with live providers.

A local microbenchmark on a synthetic golden packet, with three warmups and forty samples, measured a median of **9.071 ms** for the previous duplicate comparison-build pattern versus **4.400 ms** for the shared unreviewed-packet path. Reviewed packets retain the separate original-evidence projection when necessary for provenance. Fresh approval evaluation on the saved packet measured approximately **34.9 ms** median across eight samples. These are local computation measurements, not end-to-end OCR/LLM latency or production throughput claims.

## Files and verification

Implementation: `fact_resolution.py`, `packet_comparison.py`, `validation.py`, `approval_gate.py`, `review_queue.py`, and the backend adapters `app/routes/batch_flow_resolution.py` and `app/routes/batch_review_surface.py`.

Regression coverage: `tests/test_canonical_fact_resolution.py`, the updated canonical arithmetic expectation in `tests/test_document_validation_report.py`, and expanded `scripts/verify_document_triage.py` coverage. Tests include rejected boilerplate, genuine conflicts, missing optional data, exact arithmetic, explicit selections, stale validation reports, external blockers, serialization, queue/readiness propagation, and non-waivable current conflicts.

Commands:

```powershell
.venv/Scripts/python.exe scripts/verify_document_triage.py
.venv/Scripts/python.exe -m ruff check src/customs_assistant/batch/document_intelligence/fact_resolution.py tests/test_canonical_fact_resolution.py
.venv/Scripts/python.exe -m ruff check src/customs_assistant/batch/document_intelligence/validation.py src/customs_assistant/batch/document_intelligence/approval_gate.py src/customs_assistant/batch/document_intelligence/packet_comparison.py src/customs_assistant/batch/document_intelligence/review_queue.py app/routes/batch_flow_resolution.py app/routes/batch_review_surface.py --select E9,F63,F7,F82
git diff --check
```

Final result: **580 passed in 31.69 seconds**. Both Ruff checks passed, `git diff --check` passed, and the UI/page/locale hash comparison reported no changes. Regression tests reproduced the lost explicit-choice and subtotal/total conflicts before the fixes.

The runner isolates both databases and mocks providers. No live external services are used. This does not establish accuracy on every unseen layout; missing extraction and unknown scope continue to be explicit uncertainty, with existing recovery mechanisms retained. No commit, deployment, or production-data migration was performed.
