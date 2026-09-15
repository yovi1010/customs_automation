# Price-basis and amount-review follow-up — 14 September 2026

## Findings

The saved packet has 20,240 kg, unit price 275, line value 5,566 and no price denominator. Its printed invoice header says Unit Price (Ton): 20,240 / 1,000 * 275 = 5,566. The total and line value agree. The remaining arithmetic failure concerns quantity times price, not equality of those amounts.

The earlier fix missed the active CandidateInvoiceRow contract and its layout adapter. That contract rejected the price-denominator field. The review link merely scrolled to an already-visible question, while the editor was inside a closed details section. A global arithmetic warning was repeated under unaffected invoice totals.

The saved SDS and TIR documents were manually assigned Other. Neither has structured document facts in this saved run; green ticks do not establish downstream evidence use. Manual document choices and customer packets were not changed or reprocessed.

## Changes

- src/customs_assistant/batch/document_intelligence/extraction_candidates.py: optional explicit price denominator; extraction profile v2.
- src/customs_assistant/batch/document_intelligence/structured_extraction.py: preserve denominator, recover an unambiguous printed denominator from the same page/table header with provenance; retain compatibility with v1 candidate results.
- src/customs_assistant/batch/document_intelligence/models.py and targeted_extraction_repair.py: retain the field through source-cited invoice repairs.
- app/pages/batch_flow/diffs.py: resolve action opens the relevant price-denominator editor and focuses it; arithmetic notices appear only on affected fields.
- tests/test_price_basis_review_regressions.py: six cases covering explicit and header-derived basis, unrelated tables, unaffected totals, executable navigation behavior, and arithmetic with structured basis even when candidate IDs differ.

## Validation

Initial regressions: 4 failed, 1 passed after correcting the synthetic row identity. Final new regressions: 6 passed. No live OCR, TARIC or LLM calls.

Environment:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'
$env:CUSTOMS_BATCH_JOB_REPOSITORY_PATH="$env:TEMP\taric-audit-regression-jobs.sqlite"
$env:CUSTOMS_BATCH_FILE_REPOSITORY_PATH="$env:TEMP\taric-audit-regression-files.sqlite"
```

Final command (282 passed, 4 deselected):

```powershell
python -m pytest tests/test_price_basis_review_regressions.py tests/test_real_packet_audit_regressions.py tests/test_primary_invoice_candidate_generation.py tests/test_primary_invoice_candidate_trust_boundary.py tests/test_targeted_extraction_repair.py tests/test_targeted_extraction_repair_integration.py tests/test_canonical_fact_resolution.py tests/test_batch_flow_screens.py tests/test_batch_review_command_routes.py -q -k "not test_draft_duty_cell_shows_taric_timeout_hint and not test_draft_table_splits_quantity_and_uses_plain_inputs and not test_draft_banners_and_lodging_warn_when_office_empty and not test_proceed_opens_provisional_draft_without_starting_calculations"
```

The four exclusions are the previously documented UI failures; this follow-up does not claim they pass. Navigation JavaScript was executed against a synthetic DOM, not a live customer browser session. `git diff --check` on changed production files passed.

## Saved packet

No automatic migration or reprocessing was performed. Once the updated application is loaded, use the resolve action to enter and save the source-supported price unit `ton`; do not change the matching total or line amount merely to bypass validation. Other genuine unresolved validations continue to block approval.
