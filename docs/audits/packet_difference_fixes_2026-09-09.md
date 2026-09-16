# Packet difference fixes — 2026-09-09

Implemented the follow-up to `latest_packet_differences_bug_report_2026-09-09.md` in its recommended order. Existing unrelated working-tree changes were retained.

## Behavior

1. **Weight scope and provenance.** Shipment comparisons exclude goods-row weights. Complete commercial mass sums preserve every contributing anchor and are marked calculated. Incomplete rows cannot produce a partial shipment total. Calculated totals no longer quote the first component row as if the total were printed there. Older saved facts with the existing derivation notes receive the same display treatment without migration. Genuine shipment disagreements and single-document `not_checked` behavior remain covered.
2. **Origin extraction and promotion.** When layout metadata exceeds the editor input budget but the complete OCR text fits, the editor receives the complete text. A normalized country code with an exact, equivalent printed-country excerpt is preserved as the printed country through field validation, packet promotion, and comparison. Unsupported country fragments remain rejected. Missing origin can show the recorded evidence-input limitation; a saved manual correction is explicitly identified as reviewer input. A packet-level unknown decision continues to be superseded by a later correction, including the same previously selected country.
3. **Party roles and invoice enrichment.** Certificate exporter evidence is visible as an unconfirmed role candidate, with its original role and source, requiring an explicit selection. It is not automatically promoted to seller or recommended as confirmed. Filtered quality-certificate boilerplate remains excluded. The candidate-generation prompt now includes the complete Pydantic JSON schema, including nested shapes and literal document roles. Invalid responses still fail validation. Missing seller cards can explain recorded invoice coverage failure.
4. **Origin correction retention found during regression testing.** Invalidating dependent results now preserves recorded explicit row-origin overrides and their provenance. A packet-level unknown decision clears inherited origin without erasing an explicit row correction, including in the WIP XML export.

## Investigation evidence and limits

The historical invoice trace records three generated responses, zero provider failures, zero parsed chunks, and validation failures on document type, role, fields, totals, nested row fields, and source notes. This confirms response-contract rejection rather than a provider outage. The previous prompt named keys without defining their nested shapes; the new prompt supplies the actual contract. The rejected raw responses were not reconstructed or accepted permissively.

Synthetic tests reproduce both certificate text exclusion by layout metadata and rejection of normalized country codes whose printed equivalents are present. The historical trace does not identify exactly which country-bearing region was omitted or which country edit was rejected. These fixes close reproduced failure paths; they do not retrospectively prove which one caused that historical missing origin.

Truncated layout evidence remains reviewable even when complete plain text can be supplied. Documents whose text also exceeds the budget retain the existing explicit truncation warning. No live-provider replay was performed, so provider response quality on a future run is not guaranteed.

No saved customer packet was rerun or overwritten. No customer document or raw provider payload was added to fixtures. Regulatory-date behavior was not changed.

## Files changed in this follow-up

Production:

- `src/customs_assistant/batch/document_intelligence/checklist_field_sources.py`
- `src/customs_assistant/batch/document_intelligence/measurement_promotion.py`
- `src/customs_assistant/batch/document_intelligence/packet_consistency.py`
- `src/customs_assistant/batch/document_intelligence/packet_comparison.py`
- `src/customs_assistant/batch/document_intelligence/reconciler/extractors/declaration_facts/shipment.py`
- `src/customs_assistant/batch/document_intelligence/extraction_editor.py`
- `src/customs_assistant/batch/document_intelligence/structured_extraction.py`
- `src/customs_assistant/batch/models.py`
- `app/pages/batch_flow/diffs.py`
- `app/locales/en.json`
- `app/locales/bg.json`

Tests:

- `tests/test_packet_comparison_matrix.py`
- `tests/test_measurement_promotion.py`
- `tests/test_extraction_editor_loop.py`
- `tests/test_primary_invoice_candidate_generation.py`
- `tests/test_packet_difference_rendering.py` — new synthetic English/Bulgarian rendering and correction-retry coverage.

## Validation

Failing reproductions were observed before the corresponding fixes for row-versus-total comparison, calculated evidence display, exporter-only visibility, incomplete mass totals, complete-text retention, normalized-country promotion, response-schema prompting, corrected-origin messaging, and legacy calculated evidence. The existing unknown-origin route/export regression additionally exposed the row-override retention defect and passes after its fix.

All commands below ran with mocked LLM configuration. New extraction tests use scripted providers; no live provider or customer-packet replay was used.

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_packet_comparison_matrix.py tests/test_measurement_promotion.py tests/test_extraction_editor_loop.py tests/test_extraction_evidence_pack.py tests/test_primary_invoice_candidate_generation.py tests/test_packet_difference_rendering.py tests/test_packet_consistency_review.py tests/test_batch_origin_evidence_semantics.py tests/test_primary_invoice_candidate_trust_boundary.py tests/test_extraction_candidate_fusion.py tests/test_flow_unknown_origin.py tests/test_packet_review_commands.py tests/test_reviewed_packet_snapshots.py -q --tb=short --show-capture=no
```

**174 passed in 15.98s.**

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_batch_commercial_invoice_table_extraction.py tests/test_set8_lossless_batch_vertical.py tests/test_set8_primary_invoice_live_path.py tests/test_classification_decision_engine.py tests/test_flow_revised_draft_refresh.py tests/test_batch_approved_stage_resume.py tests/test_batch_decision_pipeline.py tests/test_flow_duty_refresh_context.py tests/test_customs_decision_table_rendering.py -q --tb=short --show-capture=no
```

**144 passed in 33.08s.**

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_batch_export.py tests/test_declaration_packet_review_export_dto.py tests/test_declaration_packet_review_export_decisions.py tests/test_batch_flow_draft_xml_export.py tests/test_audit_batch_020_line_set_integrity.py -q --tb=short --show-capture=no
```

**44 passed in 27.31s.** Total: **362 passing tests** across these suites.

Final additional rendering check:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_packet_difference_rendering.py -q --tb=short --show-capture=no
git -c core.safecrlf=false diff --check
```

**3 passed in 4.04s; diff check clean.** English/Bulgarian FastHTML output was verified using synthetic data, not a live customer session.

Focused Ruff checks for syntax, invalid control flow, and undefined names (`--select E9,F63,F7,F82`) passed. An unrestricted Ruff check was not clean: it reported style/import/type-checking warnings and existing unused locals in touched modules. Unrelated lint cleanup was not included.
