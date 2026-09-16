# PR 683 regression repair validation

The repair includes the unfinished local changes from the previous debugging pass.
It preserves human review, source identity, and unknown duty values.

## Causes and changes

- Invoice arithmetic previously counted supporting customs rows alongside the
  selected invoice. `fact_resolution.py` now sums only the primary invoice and
  included continuation pages, excluding valuation adjustments. Incomplete or
  ambiguous source rows leave the subtotal unchecked.
- Classification evidence and technical recovery used legacy filename links,
  which could promote evidence from another page or upload. The shared resolver
  in `legacy_link_migration.py` now requires unambiguous stable entities and an
  approved item link. Domain permissions and current-shipment scope remain
  mandatory in `declaration_classification.py` and `technical_recovery.py`.
- Validation normalization now passes the selected invoice ID and authoritative
  entity graph rather than reintroducing legacy filename links.
- Generic service-charge detection overrode explicit freight invoice titles.
  The reconciler honors standalone freight/transport headings while ignoring
  references to another freight invoice.
- The operations dashboard failed when one persisted job had an obsolete schema.
  `BatchProcessor.snapshot_jobs()` skips unreadable records without deleting them
  and logs only their count.
- Legacy test fixtures now use current approval hashes, typed unknown-enrichment
  states, scoped evidence, and the current draft UI/export contracts. Classification
  policy tests isolate unrelated candidate-comparison dependencies; session tests
  provide offline evidence-backed comparison responses.
- SET_5 through SET_9 snapshots retain unapproved handoff blockers and unknown duty
  amounts. Independent assertions across all five packets prevent snapshot updates
  from silently weakening these gates.
- Pytest discovery is restricted to `tests/` and the root smoke-test module. This
  prevents archived checkouts under `logs/` from causing duplicate-module errors.
- The packing-identity fixture now supplies stable document IDs and graph links.
  Absent, candidate, and rejected links retain identity blockers even when a
  legacy filename link claims a match; an approved link recovers the description.
- Windows startup used a callable loop factory that older supported Uvicorn
  versions cannot accept. `_uvicorn_loop_setup()` now selects the legacy asyncio
  setting when the factory API is absent, preserving the selector policy.
  Tests cover both APIs and the non-Windows automatic setting.

New focused regression modules are `tests/test_invoice_subtotal_scope.py` and
`tests/test_stable_classification_links.py`. Freight detection, unreadable-job
handling, and packet approval/duty assertions extend existing test modules.

## Verification environment

Local runtime: Windows, Python 3.13.6. CI uses Linux, Python 3.11.
Live packet and Ollama flags are disabled. The final full-suite run uses fresh
temporary job and file repositories instead of local application history.

```powershell
$testState = Join-Path $env:TEMP ('customs-pr683-tests-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $testState | Out-Null
$env:CUSTOMS_BATCH_JOB_REPOSITORY_PATH = Join-Path $testState 'jobs.sqlite'
$env:CUSTOMS_BATCH_FILE_REPOSITORY_PATH = Join-Path $testState 'files.sqlite'
$env:CUSTOMS_USE_MOCK_LLM = 'true'
$env:CUSTOMS_PACKET_REGRESSION_LIVE = '0'
$env:LIVE_LLM_REGRESSION = '0'
$env:CUSTOMS_TEST_OLLAMA = '0'
$env:PYTHONIOENCODING = 'utf-8'
python -u -m pytest -q --tb=short --show-capture=no
```

Full-suite result: pending.

Additional commands and results:

```powershell
python -u -m pytest tests/regression/test_packet_regression.py -m packet_regression -q --tb=short
# 15 passed, 2 deselected
python -u -m pytest tests/test_invoice_subtotal_scope.py tests/test_stable_classification_links.py tests/test_document_triage_classifier.py tests/test_operations_board.py test_cost_saving_options.py -q --tb=short
# 90 passed, 1 skipped
python -u -m pytest tests/test_packet_product_identity.py tests/test_startup.py -q --tb=short --show-capture=no
# 20 passed, including the Uvicorn 0.35 legacy startup path.
.venv/Scripts/python.exe -u -m pytest tests/test_startup.py -q --tb=short --show-capture=no
# 7 passed with Uvicorn 0.42.
python -m pytest --collect-only -q
# Initially 6,115 tests collected; no archived-checkout collision. Five further
# identity/startup cases were then added.

$paths = @('app/factory.py','app/routes','app/pages/batch/flow_steps','src/customs_assistant/batch/chunker.py','src/customs_assistant/costs','src/customs_assistant/observability/decision.py','src/customs_assistant/origin/import_flow.py','src/customs_assistant/origin/llm_query.py','tests/test_architecture_split_compatibility.py','tests/test_chunker.py','tests/test_decision_observability.py','tests/test_golden_regression_suite.py','tests/test_llm_provider_observability.py','tests/test_per_decision_costs.py')
python -m ruff check @paths
# All checks passed.
python -m ruff format --check @paths
# 24 files already formatted.
python -m mypy --follow-imports=skip src/customs_assistant/observability/decision.py src/customs_assistant/costs src/customs_assistant/batch/chunker.py src/customs_assistant/origin/import_flow.py src/customs_assistant/origin/llm_query.py
# Success: no issues found in 6 source files.

$bundlePath = Join-Path $env:TEMP 'customs-pr683-content-validation'
python tools/content_ingest/gold/build_content_bundle.py --legacy-data-dir tools/content_ingest/ci_fixtures/data --output-dir $bundlePath --corpus-version ci-fixture
python tools/content_ingest/gold/validate_content_bundle.py --db (Join-Path $bundlePath 'content.db') --manifest (Join-Path $bundlePath 'manifest.json') --data-dir tools/content_ingest/ci_fixtures/data --diagnostics (Join-Path $bundlePath 'diagnostics.json')
# Both commands exited 0.
git diff --check
# Passed.
```

The initial unrestricted discovery failed on an archived checkout under `logs/`.
The first explicit suite run was stopped to isolate application databases; it is
not counted as a completed validation run. The first completed isolated run found
the two remaining identity/startup failures: 2 failed, 6,096 passed, 17 skipped.
The startup regression also reproduced the actual legacy Uvicorn `KeyError`
before the application fix. No live-provider accuracy or filing readiness is
implied by these offline tests.

## Files changed

- `app/main.py`
- `docs/audits/draft-valuation-and-mismatch-ui-2026-09-11.md`
- `docs/audits/pr-683-regression-validation-2026-09-16.md`
- `pyproject.toml`
- `src/customs_assistant/batch/declaration_classification.py`
- `src/customs_assistant/batch/document_intelligence/fact_resolution.py`
- `src/customs_assistant/batch/document_intelligence/legacy_link_migration.py`
- `src/customs_assistant/batch/document_intelligence/reconciler/classification.py`
- `src/customs_assistant/batch/document_intelligence/technical_recovery.py`
- `src/customs_assistant/batch/document_intelligence/validation.py`
- `src/customs_assistant/batch/processor.py`
- `tests/fixtures/golden/classification_accuracy_v1.json`
- `tests/fixtures/packets/SET_5/expected_snapshot.json`
- `tests/fixtures/packets/SET_6/expected_snapshot.json`
- `tests/fixtures/packets/SET_7/expected_snapshot.json`
- `tests/fixtures/packets/SET_8/expected_snapshot.json`
- `tests/fixtures/packets/SET_9/expected_snapshot.json`
- `tests/regression/test_packet_regression.py`
- `tests/reproductions/repro_classification_recorded_media_guard.py`
- `tests/test_audit_batch_005_certificate_technical_facts.py`
- `tests/test_batch_flow_screens.py`
- `tests/test_batch_group_failure_isolation.py`
- `tests/test_batch_processor_document_bundle_pipeline.py`
- `tests/test_batch_schema_line_item_classification_evidence.py`
- `tests/test_batch_valuation_readiness.py`
- `tests/test_bg415a_browser_workflow.py`
- `tests/test_bg_language_readiness.py`
- `tests/test_ca_p0_004_005_precedents.py`
- `tests/test_declaration_prefill.py`
- `tests/test_diffs_reconciliation.py`
- `tests/test_document_reconciliation_v2.py`
- `tests/test_document_triage_classifier.py`
- `tests/test_draft_calculation_regressions.py`
- `tests/test_e2e_session.py`
- `tests/test_evidence_candidate_comparison.py`
- `tests/test_flow_duty_refresh_context.py`
- `tests/test_flow_requested_fixes.py`
- `tests/test_invoice_subtotal_scope.py`
- `tests/test_meaningful_packet_review.py`
- `tests/test_operations_board.py`
- `tests/test_packet_product_identity.py`
- `tests/test_packet_review_queue_backend.py`
- `tests/test_packet_weight_review.py`
- `tests/test_packing_list_form_box_weights.py`
- `tests/test_real_packet_audit_regressions.py`
- `tests/test_scan_type_reextract.py`
- `tests/test_set8_certificate_origin_extraction.py`
- `tests/test_spr_065_remote_operations.py`
- `tests/test_stable_classification_links.py`
- `tests/test_startup.py`
- `tests/test_ticket_331_non_goods_row_gate.py`
- `tests/test_ticket_332_efatura_table_extraction.py`
