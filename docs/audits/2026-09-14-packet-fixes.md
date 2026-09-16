# Real-packet audit fixes — 14 September 2026

Implemented against the existing uncommitted work. No customer packet was automatically reprocessed. No branch or commit was created.

## Correction to the audit

The safety data sheet and TIR carnet appeared as **Undefined**. The reviewer manually selected **Other**. Their saved Other labels were not evidence that the classifier itself selected Other. The confirmed UI defect was the scan screen's incomplete type whitelist. Explicit reviewer choices, including Other and an explicit cleared/unknown choice, remain authoritative.

## Changes

- Scan obtains all supported backend document types while preserving its existing ordering. Recognized SDS/TIR types are available and localized. Unrecognized labels have a readable fallback. A stale automatic unknown value can be refreshed; explicit reviewer choices are preserved.
- Party evidence rejects the reported Bulgarian/French/English form instructions and registration-number pairs. It does not require Western company suffixes or reject unfamiliar company/person names merely because they contain digits or non-Latin characters.
- Shared exact quantity conversion distinguishes the quantity unit from the printed price denominator. Typed schema rows, goods candidates and reviewed rows carry `unit_price_unit`. Cached, explicitly labelled price headers can recover that field. Schema validation, coverage and fact-resolution arithmetic use compatible units. Candidate fusion and review edits preserve the basis. The field is exposed in the existing source review, and the arithmetic message explains the unit distinction.
- Comparison requests include a generated model-response schema, shared legal notes only once, and a bounded response budget proportional to candidate count. Harmless scalar prose is normalized without another model call. Missing candidates, invented references, unsupported selections, multiple supported candidates and provider failures remain review-required.
- Flat-cache parent entries are excluded when their returned paths identify descendants. Document and provisional candidates are ordered before speculative model alternatives. The 50-candidate cap remains explicit: overflow is still incomplete coverage, never a successful exhaustive comparison.
- The pipeline/cache identity is `evidence-comparison-v2`. Older saved results remain historical results.
- Linked typed document codes now reach the dossier as attributed candidates. Permitted linked technical facts reach the structured profile; restricted or ambiguously linked sources are not promoted. Technical recovery checks the updated document record when recording its outcome, while retaining its once-per-identity and approval restrictions.
- Manual TARIC selection synchronizes the item and workbench inside existing item persistence. Old reasoning/descriptions are not attached to a new code. The prior model comparison is labelled historical. Manual entry itself does not grant classification approval.
- A downstream deterministic classification safeguard may require review but cannot silently replace a compared selection and retain its explanation.

## Main changed files

- `app/pages/batch_flow/scan.py`, `routes.py`, `draft.py`
- `app/routes/batch_flow_resolution.py`, `batch_review_surface.py`
- `app/locales/en.json`, `bg.json`
- `src/customs_assistant/core/quantity_basis.py`, `classification_evidence.py`
- `src/customs_assistant/classification/evidence_comparison.py`
- `src/customs_assistant/batch/declaration_classification.py`, `processor.py`, `orchestration.py`, `line_set_integrity.py`
- `src/customs_assistant/batch/document_intelligence/models.py`, `review_schemas.py`, `structured_extraction.py`, `extraction_coverage.py`, `extraction_candidate_fusion.py`, `fact_resolution.py`, `field_evidence.py`, `packet_comparison.py`, `review_commands.py`, `review_state.py`
- `tests/test_real_packet_audit_regressions.py`

## Regression coverage

Synthetic regressions were run failing before their corresponding fixes: omitted document types; invalid party options; missing comparison response contract; scalar-prose parsing; missing price-basis persistence; false kg/tonne arithmetic; padded parent inclusion; manual-selection synchronization; missing attributed source codes; ambiguous technical linkage.

Additional tests cover unfamiliar names, explicit reviewer choices, correction from an incorrect line total to the correct total with tonne pricing, existing failure fallbacks, historical contracts, source restrictions and once-only recovery. Existing classification, extraction, coverage, comparison, review, override and scan suites were exercised.

## Commands and results

PowerShell environment used for acceptance testing:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'
$env:CUSTOMS_BATCH_JOB_REPOSITORY_PATH="$env:TEMP\taric-audit-regression-jobs.sqlite"
$env:CUSTOMS_BATCH_FILE_REPOSITORY_PATH="$env:TEMP\taric-audit-regression-files.sqlite"
```

Final broad acceptance command:

```powershell
python -m pytest tests/test_real_packet_audit_regressions.py tests/test_evidence_candidate_comparison.py tests/test_canonical_fact_resolution.py tests/test_batch_schema_extraction_normalization.py tests/test_extraction_coverage_contract.py tests/test_batch_classification_evidence_dossier.py tests/test_flow_draft_duty_override.py tests/test_classifier.py tests/test_invoice_coverage_replay_integration.py tests/test_audit_batch_020_line_set_integrity.py tests/test_packet_comparison_matrix.py tests/test_meaningful_packet_review.py tests/test_batch_flow_screens.py -q --tb=short -k 'not test_draft_duty_cell_shows_taric_timeout_hint and not test_draft_table_splits_quantity_and_uses_plain_inputs and not test_draft_banners_and_lodging_warn_when_office_empty and not test_proceed_opens_provisional_draft_without_starting_calculations'
```

Result: **401 passed, 1 skipped, 4 deselected**, 13.15 seconds.

After the final manual-description synchronization adjustment:

```powershell
python -m pytest tests/test_real_packet_audit_regressions.py tests/test_flow_draft_duty_override.py -q --tb=short
```

Result: **28 passed**, 5.15 seconds.

```powershell
git diff --check
python -m ruff check src/customs_assistant/classification/evidence_comparison.py src/customs_assistant/core/quantity_basis.py tests/test_real_packet_audit_regressions.py --output-format concise
python -m ruff format --check src/customs_assistant/classification/evidence_comparison.py src/customs_assistant/core/quantity_basis.py tests/test_real_packet_audit_regressions.py
```

All three checks passed. Existing larger modules contain unrelated lint findings, including FastHTML route-function redefinitions and unused variables; these were not broadly reformatted or refactored.

## Existing failures recorded separately

The unfiltered UI run still has four failures involving earlier work:

1. `test_draft_duty_cell_shows_taric_timeout_hint`: previous timeout wording.
2. `test_draft_table_splits_quantity_and_uses_plain_inputs`: expects a removed banner icon.
3. `test_draft_banners_and_lodging_warn_when_office_empty`: expects the removed success banner.
4. `test_proceed_opens_provisional_draft_without_starting_calculations`: expects the previous manual calculation flow.

A separate technical fixture suite also fails at `test_set8_certificate_and_coa_facts_reach_decision_dossier`: it expects normalized `line.hs_code` to be absent, but receives `280920`. This assertion occurs before the new dossier comparison path. That run produced 201 passes, one skip and this failure.

## Limits

- No live OCR, LLM or TARIC acceptance run was performed, and no measured accuracy improvement is claimed.
- Unknown documents cannot be guaranteed to classify correctly. They must remain inspectable and review-required when identification, source authority, product linkage or decisive facts are unresolved.
- Restricted technical sources still require explicit review. They are not automatically made authoritative to make a packet pass.
- Candidate sets exceeding the configured bound still require review. The implementation does not pretend to compare missing official definitions.
- Existing saved customer packets retain their reviewer choices and historical analysis. A fresh, explicitly initiated run is needed to exercise the updated pipeline on those documents.
