# Differences interaction fixes — 11 September 2026

## Confirmed causes

The stored review command log contained the goods-row correction. The save was
not lost: the response updated the footer and an effectively hidden status, but
left the displayed value and question list unchanged. Correcting the row exposed
an arithmetic discrepancy with the unchanged invoice total. That new question
was absent from the browser, and the footer counter excluded singleton arithmetic
questions even though they disabled Continue.

A second backend defect kept a stale goods subtotal copied from the original
single invoice row. Correcting both the row and the invoice total therefore still
failed reconciliation. The row-derived subtotal is now recalculated in the
reviewed projection. Its original source evidence remains unchanged. Independently
printed subtotals and explicit reviewer subtotal corrections are preserved.

The visual defects came from an edit form inside the narrow Action cell and a
fixed-height, independently scrolling Differences container inside the page shell.

## Changes

- `app/pages/batch_flow/diffs.py`: input in the Value cell; Save/Cancel in the
  Action cell; compact manual form; visible saved feedback; current question and
  summary updates; authoritative footer count; direct link to remaining questions.
  Failed corrections preserve the typed input and show their error in the footer.
- `app/pages/batch_flow/ui.py`: document scrolling, natural-height content, sticky
  footer, bounded inline editors, horizontal manual input and Save button.
- `app/pages/batch_flow/routes.py`: pass the changed field to the response so
  unrelated table editors stay intact; use persisted state after a save failure.
- `app/locales/en.json` and `app/locales/bg.json`: compact editor labels and a
  specific explanation of arithmetic discrepancies.
- `src/customs_assistant/batch/document_intelligence/review_state.py`: recompute
  the identifiable row-derived subtotal, including legacy packets whose fallback
  was incorrectly labelled printed; retain source and correction provenance.
- `src/customs_assistant/batch/document_intelligence/reconciler/extractors/declaration_facts/shipment.py`:
  identify the subtotal fallback as calculated at extraction time.
- `tests/test_diffs_interactions.py`, `tests/test_diffs_browser_interactions.py`,
  `tests/test_batch_flow_diffs_design.py`: regression and browser coverage.
- `scripts/verify_document_triage.py`: include the new regressions.

The four workflow steps, explicit approval, filing safeguards, original document
evidence, and append-only correction history remain in place. No customer packet
was modified as part of verification.

## Verification

The browser test uses the real application shell and HTMX 2.0.7 with Bootstrap
5.3.2 CSS. Requests are fulfilled by TestClient and local static assets; external
requests are not sent. Browser coverage includes:

1. Open the Value editor and cancel a change.
2. Reject an invalid amount, show the error, and retain the typed input.
3. Save the corrected row and show both the new value and the new total question.
4. Correct the total and resolve the invoice-number radio question.
5. Verify the selected radio, `1 of 1` counter, enabled Continue button, and
   absence of HTMX missing-target errors.
6. Verify stable table width, no page horizontal overflow, one page scroller,
   and a footer at the viewport bottom on both long and short pages.
7. Verify the manual card input and Save button share a horizontal row.
8. Continue into the draft and enqueue exactly one approval-bound calculation.

Backend tests also preserve independent printed subtotals, verify legacy fallback
handling, and ensure projection does not rewrite the original source packet.

Commands (PowerShell, repository root):

```powershell
$env:CUSTOMS_TEST_HTMX_PATH = "$env:TEMP/codex-htmx-2.0.7.js"
$env:CUSTOMS_TEST_BOOTSTRAP_PATH = "$env:TEMP/codex-bootstrap-5.3.2.css"
.venv/Scripts/python.exe scripts/verify_document_triage.py -k test_browser_save
.venv/Scripts/python.exe scripts/verify_document_triage.py
.venv/Scripts/python.exe -m ruff check app/pages/batch_flow/diffs.py app/pages/batch_flow/ui.py app/pages/batch_flow/routes.py src/customs_assistant/batch/document_intelligence/review_state.py src/customs_assistant/batch/document_intelligence/reconciler/extractors/declaration_facts/shipment.py --select E9,F63,F7,F82,F841
.venv/Scripts/python.exe -m ruff check tests/test_diffs_interactions.py tests/test_diffs_browser_interactions.py
git diff --check
```

The runner sets mock LLM mode and temporary, isolated job/file databases.
The static asset files must exist locally; the browser test skips when their
environment variables are absent. No runtime dependency was added.

Results: browser acceptance passed; the complete selected regression suite passed
654 tests; targeted Ruff and whitespace checks passed.

Limitations: live OCR, LLM, TARIC, and valuation services were not called during
verification. Enqueued calculation and draft navigation were verified with an
isolated job, while existing fake-provider tests cover the downstream results.
