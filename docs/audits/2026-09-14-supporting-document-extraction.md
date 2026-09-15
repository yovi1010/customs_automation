# Supporting-document extraction follow-up

## Delivered behavior

- Existing SDS technical and TIR transport schemas remain the extraction contracts. Regression coverage verifies every supported DocumentType survives triage coercion.
- Scan distinguishes recognized type from extracted evidence. Status uses persisted schema extraction results, matched by document identity and selected type; administrative SDS references alone do not count as technical facts.
- Other/Unknown documents display a review-only instruction instead of a success tick. Choose a specific type in the dropdown, then use “Extract selected document type”.
- The explicit action reuses cached OCR and the existing locked-type enrichment workflow. It supports same-type retries, checks the displayed revision, and records a RECLASSIFY_DOCUMENT command. Ordinary navigation does not force another extraction.
- New data rebuilds active review state. The previous ledger and full command log are retained in a backward-compatible typed archive. Old approvals are historical, not automatically reapplied.
- No saved customer packet was reprocessed and no manual document choice was changed automatically.

## Files

- app/pages/batch_flow/scan.py: status projection and explicit extraction control.
- app/pages/batch_flow/routes.py: revision-bound, audited retry dispatch.
- app/routes/batch_flow_resolution.py: explicit retry selection and prior review archive.
- app/main.py: pass explicit retry IDs into existing cached-text enrichment.
- src/customs_assistant/batch/models.py: PacketReviewArchive and default-empty history.
- app/locales/bg.json and en.json: status and action labels.
- tests/test_supporting_document_scan.py: regression tests for supported types, unknown handling, routing, relevant evidence, stale revisions, audited dispatch and persisted history.

## Validation

Mock providers only. Test repositories isolated through:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'
$env:CUSTOMS_BATCH_JOB_REPOSITORY_PATH="$env:TEMP\taric-supporting-docs-jobs.sqlite"
$env:CUSTOMS_BATCH_FILE_REPOSITORY_PATH="$env:TEMP\taric-supporting-docs-files.sqlite"
```

Initial new regressions: 3 failed, 2 passed before implementation.

Broader command:

```powershell
python -m pytest tests/test_supporting_document_scan.py tests/test_scan_type_reextract.py tests/test_batch_flow_screens.py tests/test_batch_review_command_routes.py tests/test_document_triage_classifier.py tests/test_batch_review_state_initialization.py -q -k "not test_draft_duty_cell_shows_taric_timeout_hint and not test_draft_table_splits_quantity_and_uses_plain_inputs and not test_draft_banners_and_lodging_warn_when_office_empty and not test_proceed_opens_provisional_draft_without_starting_calculations"
```

Result: **315 passed, 3 failed, 4 deselected**. The four exclusions are the previously documented draft UI failures. Three additional assertions in test_scan_type_reextract.py conflict with existing navigation/log initialization behavior on paths without an explicit retry:

- test_scan_continue_without_changes_redirects_to_diffs: expects flow-diffs-body; response navigates to the draft when there are no meaningful questions.
- test_scan_continue_filename_coo_hint_does_not_reextract: same obsolete Differences-screen expectation.
- test_scan_continue_blocks_posted_unknown_type: expects a null command log; current navigation initializes an empty command log. This is not an automatic type override.

These assertions were left unchanged. The broader suite is not fully green.

Final targeted command:

```powershell
python -m pytest tests/test_supporting_document_scan.py -q --tb=short
```

No live browser/customer-packet extraction was used to verify this patch. OCR cache availability is still required; missing cached text remains an explicit error. Extraction status indicates facts were produced, not that source authority, product linkage, classification or origin conclusions have been approved.

Final targeted result: **71 passed**. Scoped git diff --check passed.
