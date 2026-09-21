# September 18 VPS pilot investigation

Investigated September 21, 2026 against master `10cdf575` and the deployed
copy of that same commit. Customer documents and log payloads are not included.

## Confirmed cause

The operator selected a primary invoice and attempted to advance at 08:18:20,
08:19:57, and 08:32:48 (log timestamps). Each attempt hit the material approval
gate. This was not simply an operator failing to click Continue.

Offline replay of all four recorded commercial-invoice responses reproduced
`SchemaExtractionResult` finalization raising `selected schema field keys must
be unique`. The provider had returned the same invoice amounts in both `fields`
and `totals`, sometimes using numeric text in one and amount/currency text in
the other. The extraction wrapper misleadingly logged `provider_failed` and
discarded the useful extraction. No live provider call was needed to reproduce
the exception.

The same document also exposed an OCR edge case: the Incoterm was joined to its
column label. The matcher rejected that explicit source evidence. Separately,
the goods-row amount was joined to another numeric column; its reconstructed
excerpt did not establish a reliable source row. That ambiguity still requires
review and is not repaired by inventing delimiters or accepting the model's
amount without evidence.

The UI treated resolved comparison choices as permission to attempt approval.
When the stricter material gate rejected the packet, the operator remained on
the analysis/comparison screen with a generic pending message, away from the
draft's source-correction controls.

## Changes

- `structured_extraction.py`: reconcile duplicate selected keys before computing
  the current extraction contract. Equivalent money representations use validated
  currency context. Keep validated provenance; conflicting values become review
  alternatives, never an arbitrary selected winner. Recognize an Incoterm joined
  directly to its own label, retaining the original OCR excerpt.
- `routes.py`: after a material approval denial, open the saved editable draft
  with a review warning and a link to source corrections. Do not approve the
  packet, run calculations, or auto-fetch a quote on this response. Other errors
  and stale revisions retain their existing handling.
- `test_invoice_extraction_duplicate_fields.py`: synthetic provider responses
  cover duplicate placement, conflicting values/currencies, equivalent monetary
  representations, retained provenance, and positive/negative Incoterm anchors.
- `test_flow_calculation_handoff.py`: real material-gate rejection through both
  Continue routes reaches correction controls without approval, revision changes,
  or calculation launch.

## Validation commands

All pytest runs use `$env:CUSTOMS_USE_MOCK_LLM='true'` in PowerShell.

```powershell
python -m pytest tests/test_invoice_extraction_duplicate_fields.py -q --tb=short
python -m pytest tests/test_flow_calculation_handoff.py -k material_blocker -q --tb=short
python -m pytest tests/test_invoice_extraction_duplicate_fields.py tests/test_ticket_333_source_anchor_matching.py tests/test_document_object_extraction_agent.py -q --tb=short
python -m pytest tests/test_flow_calculation_handoff.py -k material_blocker -q --tb=short --show-capture=no

$regressionFiles = @(rg --files tests | Where-Object { $_ -match '^tests\\test_(extraction_|document_object_extraction|invoice_extraction_|batch_schema_|batch_commercial_invoice|batch_approved_stage|approved_extraction|set8_material|snapshot_approval|flow_|batch_flow|ticket_333|batch_logging_contracts|extraction_trace_sensitive)' })
python -m pytest @regressionFiles -q --tb=short -m 'not integration and not live_packet_regression'

python -m ruff check tests/test_invoice_extraction_duplicate_fields.py tests/test_flow_calculation_handoff.py
python -m compileall -q app/pages/batch_flow/routes.py src/customs_assistant/batch/document_intelligence/structured_extraction.py
git diff --check
```

The original eight extraction regression cases and both route regressions failed
before their fixes. The focused extraction suite subsequently passed 56 tests;
the latest route checks passed 2 tests (4 deselected). Four actual log-response
replays now finish without an exception and retain 9–10 invoice fields. They
remain blocked for the unsupported goods-row amount, as intended.

The changed production files have 45 pre-existing Ruff findings, unchanged from
the base commit, with no new diagnostics. The two changed test files pass Ruff;
compilation and whitespace checks pass.

The broader run selected 41 relevant files: **665 passed, 8 skipped in 696.57s**.
This covers extraction, contracts, provenance/privacy, approval handoffs, and the
batch-flow UI. It is not the entire repository suite. The latest review-link
route checks passed separately after the UI link was added.

## Deployment scope and limits

Deploy by fast-forwarding the existing VPS checkout and restarting `customs.service`.
No schema migration, new dependency, customer-record edit, or automatic packet
approval is part of this fix. Preserve the previous revision and an owner-only
environment-file backup for rollback. Disable raw forensic logging using the
existing `CUSTOMS_LOG_CONTENT_MODE=default` and `CUSTOMS_LOCAL_FORENSIC_DEBUG=false`
settings; retain existing logs for the operator.

At investigation time the service answered HTTP 200 and reported review available.
It was in developer mode, with existing product-master and schema-release readiness
warnings. This patch does not certify production readiness or legal correctness.
The original packet needs reviewer correction or improved OCR/re-extraction of
the ambiguous goods row. No successful customer export is established by this log.
