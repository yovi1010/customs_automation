# Draft valuation and mismatch UI — 11 September 2026

Behavior notes updated 15 September 2026. Verification results below describe the 11 September run, not the current branch's full test suite.

## Implemented behavior

- Differences show the invoice amount and summed goods-line amount when they disagree. Both affected value rows receive an inline warning, and the footer explains the remaining issue with a link to the review question. Saving a correction updates these notices without replacing unrelated editors.
- The valuation sheet lets reviewers edit the invoice amount in its original currency (including USD) or EUR. A dated FX quote links the two amounts; a manual EUR estimate can also be saved while the quote remains unavailable. Editing the invoice header allocates its change across same-currency lines while retaining separate charges and credits.
- Missing transport/insurance adds zero to the draft estimate and remains explicitly unconfirmed. Entering an adjustment changes the preview immediately; saving persists it with reviewer identity and audit history. Charges already included in the invoice are not added again by the estimate builder.
- Invoice arithmetic sums only the selected commercial invoice and its included continuation pages. Supporting customs records, other invoices and valuation-adjustment segments remain outside the goods subtotal. Missing amounts or ambiguous source identities leave the subtotal unchecked.
- The estimate uses decimal arithmetic. Negative, non-finite, over-precision and stale submissions are rejected. Existing successful valuation adjustments remain part of the breakdown.
- Missing FX is fetched through the existing currency service, independently of the strict filing valuation. A failed dated quote remains unavailable with an explicit retry; it does not become a zero customs value or an automatic retry loop.
- Draft-only adjustments have separate audit records and retain the source amounts, tariff/origin decisions and evidence. Invoice edits invalidate the old filing customs value and calculated duty; background refresh preserves that invalidation through an exact source-line identity match. A later explicit filing override remains reviewer-owned.
- A valuation result requiring more input no longer projects its zero placeholder into the processed customs value.
- A partial-results review message uses an amber banner. Actual calculation failures retain red error presentation.
- Unavailable duty appears as a compact status in the duty field with a manual-rate control. Candidate rates remain separate from confirmed duty in CSV/Excel exports. Retrying a lookup does not confirm the tariff candidate or create a manual tariff override.
- The four workflow steps remain unchanged.

## Implementation surfaces

- `app/pages/batch_flow/diffs.py`: mismatch explanations, inline notices and synchronized footer.
- `app/pages/batch_flow/ui.py`: restrained highlighting of affected amount rows.
- `app/pages/batch_flow/draft.py`: editable estimate sheet, EUR display, live preview, FX loading/retry, review banner and duty failure state.
- `app/pages/batch_flow/routes.py`: authorized quote retrieval, validated/collision-checked cost saves, and duty retry.
- `app/locales/en.json`, `app/locales/bg.json`: localized explanations and controls.
- `src/customs_assistant/batch/draft_valuation.py`: typed state and deterministic calculation builder.
- `src/customs_assistant/batch/models.py`: persisted draft estimate and separate audit records.
- `src/customs_assistant/batch/orchestration.py`: preservation across calculation refresh.
- `src/customs_assistant/batch/decision_pipeline.py`: unavailable valuation remains null rather than zero.
- `tests/test_draft_valuation_estimate.py`, `tests/test_draft_valuation_routes.py`: calculation, failure, persistence, concurrency and audit regression checks.
- `tests/test_draft_invoice_corrections.py`, `tests/test_draft_invoice_correction_routes.py`, `tests/test_draft_missing_duty_presentation.py`, `tests/test_xlsx_export_mvp.py`: manual invoice edits, refresh preservation, unavailable-duty presentation and candidate-rate exports.
- `tests/test_diffs_browser_interactions.py`: offline real-HTMX browser coverage of mismatch notices and cost edit/preview/save/reload.
- `tests/test_batch_flow_screens.py`: updated value-sheet contract assertion.
- `scripts/verify_document_triage.py`: includes the new regression suites.

## Verification

The browser tests use local HTMX/Bootstrap assets, Edge in headless mode, a local TestClient, synthetic documents and fake FX responses. External browser requests are intercepted. The acceptance runner uses isolated temporary repositories and `CUSTOMS_USE_MOCK_LLM=true`.

PowerShell commands:

```powershell
$env:CUSTOMS_TEST_HTMX_PATH="$env:TEMP/codex-htmx-2.0.7.js"
$env:CUSTOMS_TEST_BOOTSTRAP_PATH="$env:TEMP/codex-bootstrap-5.3.2.css"
.venv/Scripts/python.exe scripts/verify_document_triage.py
.venv/Scripts/python.exe scripts/verify_document_triage.py -k 'draft_valuation or flow_draft or value_sheet or browser'
.venv/Scripts/python.exe -m ruff check src/customs_assistant/batch/draft_valuation.py tests/test_draft_valuation_estimate.py tests/test_draft_valuation_routes.py
.venv/Scripts/python.exe -m ruff check app/pages/batch_flow/routes.py app/pages/batch_flow/draft.py app/pages/batch_flow/diffs.py app/pages/batch_flow/ui.py src/customs_assistant/batch/models.py src/customs_assistant/batch/orchestration.py src/customs_assistant/batch/decision_pipeline.py --select E9,F63,F7,F82,F841
git diff --check
```

Final acceptance run: **674 passed in 45.15 seconds**. The preceding focused UI/valuation run passed **24 tests** (649 deselected). Both Ruff commands passed. `git diff --check` passed; Git emitted only repository line-ending notices. Intermediate test-fixture setup failures were corrected before the final run. The synthetic browser screenshot was visually inspected.

## Practical limits

The displayed amount is a reviewable draft estimate, not filing approval. Default zero means no additional cost was supplied; it does not assert there was no freight. Existing filing readiness and Article 70–74 rules remain in place. An applicable dated FX quote is required to convert non-EUR amounts; a manual EUR estimate can be saved without inventing a rate, but foreign-currency adjustments remain unconverted until a quote is available. An official duty lookup may remain unavailable if its upstream service fails. Unit and browser acceptance tests do not establish live provider availability. Customer invoice values and saved review choices were not changed for the 11 September verification. No commit, push, deployment or workflow-step change was performed during that verification.
