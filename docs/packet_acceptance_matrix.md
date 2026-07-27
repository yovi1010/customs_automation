# Packet Acceptance Test Matrix

This matrix defines the offline release-safety path for the batch customs packet
workflow. Prefer the smallest relevant row for a ticket, then add packet
snapshots when the change affects cross-stage behavior.

| Layer | Purpose | Primary selectors | Live providers |
|---|---|---|---|
| Unit | Fixed functions, models, normalizers, gates, and adapters. | Ticket-specific files such as `tests/test_ocr_quality_pipeline.py`, `tests/test_document_triage_classifier.py`, `tests/test_declaration_fact_merge_policy.py`, `tests/test_ca06_declaration_line_normalization.py`, `tests/test_ca07_declaration_valuation_adapter.py`, `tests/test_spr_054_declaration_classification_workbench.py`, `tests/test_spr_069_origin_result_separation.py`, `tests/test_spr_070_duty_treatment_resolver.py`. | No |
| Packet stage integration | Upload/OCR review, triage, segment review, bundle validation, declaration lines, classification workbench, valuation worksheet, origin/duty, and TARIC enrichment. | `tests/test_batch_bundled_pdf_detection.py`, `tests/test_batch_ocr_quality_review_layer.py`, `tests/test_batch_processor_document_bundle_pipeline.py`, `tests/test_document_validation_report.py`, `tests/test_batch_pipeline_evidence_gating.py`, `tests/test_batch_taric_enrichment_pipeline.py`. | No |
| Packet snapshots | End-to-end route/helper replay for SET_5 through SET_9 with committed OCR/LLM replay data, metadata-only workflow state, and sanitized decision-cell snapshots. | `python -m pytest tests/regression/test_packet_regression.py -m packet_regression -q` | No |
| Privacy and logging | Prove default logs and telemetry do not expose raw OCR, prompts, evidence snippets, or sensitive identifiers. | `tests/test_batch_logging_contracts.py`, `tests/test_observability_foundation.py`, `tests/test_spr_048_sensitive_logging.py`. | No |
| Shadow-live verification | Runtime-provider check on authorized private pilot packets; cannot promote. External hashed raw maps are required. | `LIVE_LLM_REGRESSION=1 python tools/run_live_packet_regression.py --mode shadow-live --raw-map-dir <external-dir>` | Yes, gated |
| Protected-live verification | Promotion-gating check on an approved redacted corpus. Fails on replayed stages and emits content-free telemetry/metrics only. | `LIVE_LLM_REGRESSION=1 python tools/run_live_packet_regression.py --mode protected-live --raw-map-dir <external-dir> --report-output-dir <external-dir>` | Yes, gated |

## Golden Packet Coverage

| Packet | Snapshot test | Expected scope |
|---|---|---|
| SET_5 PVC TR/BE | `test_set5_pvc_expected_outcome` | Primary invoice scope, freight inclusion/review, TARIC child gate, origin and A.TR duty treatment. |
| SET_6 Soap Noodles TR | `test_set6_soap_noodles_expected_outcome` | OCR source decision, credit-note valuation adjustment, one goods line, A.TR treatment. |
| SET_7 EPS Mexico | `test_set7_eps_expected_outcome` | Commercial invoice page facts, five invoice grades or grouped equivalents, insurance cap suppression. |
| SET_8 Phosphoric Acid China | `test_set8_phosphoric_acid_expected_outcome` | Commercial invoice selection, package-only suppression, phosphoric-acid TARIC child, CN origin and duty. |
| SET_9 Expanded Perlite Turkey | `test_set9_perlite_expected_outcome` | Freight mapping, EXW valuation, perlite TARIC child preservation, A.TR/customs-union review path. |
| Workflow funnel | `test_set_workflow_snapshots_are_compact_and_keep_all_decision_cells`, `test_workflow_scenarios_keep_independent_gates_and_stale_export_protection` | Four-stage visibility, action-specific gates, manual-review count, BG415A block state, four sanitized decision cells, and seven offline workflow scenarios. |

## CI Contract

The `offline-packet-regression` CI job runs the SET_5 to SET_9 snapshots with:

```bash
CUSTOMS_USE_MOCK_LLM=true
CUSTOMS_PACKET_REGRESSION_LIVE=0
LIVE_LLM_REGRESSION=0
python -m pytest tests/regression/test_packet_regression.py -m packet_regression -q --tb=short
```

This path includes the workflow-funnel scenarios and must not require raw PDFs,
live OCR, live LLM, live TARIC, or network access.
