# Compact review and draft calculation handoff

## Findings

Read-only inspection of the saved run updated at 13:12:49 UTC on September 11 found one pending line, no classification result, no approval records, and two field-correction commands. Its error was the freshness marker `Packet inputs changed; refresh decisions for the current approved revision.` The draft renderer treated that marker as a calculation failure. The reviewer had reached Draft without starting the approval-bound decision worker.

The current material gate permits that reviewed snapshot to enter reasoning. Its remaining warnings concern later filing or supporting evidence; they do not block classification. Removing those checks would not resolve the missing calculation handoff.

The same job also lacked a TARIC destination despite this flow explicitly presenting “Import into Bulgaria.” Its stored reference date is July 28, 2026. That date is preserved; the invoice date and today's date are not substituted. Missing reference dates still remain missing, and no customs procedure or preference eligibility is invented.

The operator's stored run was not rewritten or approved during this investigation. An in-memory copy was used to confirm that the approval command can succeed.

## Implementation

- Selected Diffs options use a full-width, blue-bordered label. The detached parent inset outline was removed.
- The redundant visible saved-value footer was removed; the status announcement remains available to screen readers.
- Manual correction uses a tertiary `+` action; its existing audited POST route is preserved.
- Matched values use a three-column grid with clean filename/page references and wrapping rather than raw page fragments or truncation.
- Single-source values use a four-column table. Source excerpts and corrections open only when requested; neutral source chips still open document previews.
- The same four workflow screens remain. Continue to Draft now explicitly says “Approve data and create draft,” sends the displayed review revision, appends the existing approval command, and enqueues the existing durable worker. Navigation, field edits, legacy Continue requests without approval intent, and flagged continuation do not fabricate approval.
- Draft Calculate uses the same approval/resume helper. Updates are copied and saved with a revision check. The explicit approval path avoids unconditional saves before the compare-and-swap.
- Bulgaria is supplied as the known flow destination at intake and before first approval when no explicit destination/target market exists. Existing explicit destinations, dates, procedures, and preferences are preserved.
- A pending input refresh is not a red failure. A completed current result stops polling. Genuine pipeline errors retain their failure presentation, and the success banner is limited to current output.

## Changed files in this follow-up

Production: `app/pages/batch_flow/diffs.py`, `ui.py`, `scan.py`, `draft.py`, `routes.py`; `app/locales/en.json`, `bg.json`.

Tests: `tests/test_batch_flow_diffs_design.py`, `test_provisional_draft_review.py`, `test_flow_calculation_handoff.py`, and expected button copy in `test_batch_flow_screens.py`. The isolated runner `scripts/verify_document_triage.py` now includes durable resume and duty-estimate coverage.

Earlier backend hardening changes already present in the working tree are preserved.

## Validation

The initial targeted regressions reproduced the visible saved footer, raw `#pages` references, absent compact table, and incorrect failed state. These now pass.

The handoff tests exercise both Scan Continue and Diffs Continue through the real routes and durable stage machinery, with fake classification, valuation, and TARIC providers. They verify explicit snapshot approval, stale-revision rejection, populated tariff/customs value, a sourced duty estimate, and stopped polling. The duty estimate remains separate from unapproved filing duty.

Results: **647 tests passed** in 34.63 seconds. After the final concurrent-origin handoff guard, the targeted continuation/origin subset passed again (**6 passed**, 641 deselected). Both Ruff commands and the repository's normal `git diff --check` passed. A diagnostic invocation with Git's CRLF normalization disabled reported line-ending whitespace across existing Windows files; the normal repository configuration passes without changing those files.

Commands:

```powershell
.venv/Scripts/python.exe scripts/verify_document_triage.py
.venv/Scripts/python.exe -m ruff check tests/test_flow_calculation_handoff.py tests/test_provisional_draft_review.py tests/test_batch_flow_diffs_design.py
.venv/Scripts/python.exe -m ruff check app/pages/batch_flow/diffs.py app/pages/batch_flow/draft.py app/pages/batch_flow/routes.py app/pages/batch_flow/scan.py app/pages/batch_flow/ui.py --select E9,F63,F7,F82
git diff --check
```

Headless Edge visual checks used local styles and blocked network requests. The selected row and label both measured 950 px; the six-row review table measured 319 px. Quote and edit controls opened correctly. Diffs had no page overflow at desktop or 390 px width. Draft had no overflow at 1440 px and showed neither the false red banner nor a premature green success banner.

No live classification, OCR, valuation, or TARIC request was made for validation. Provider accuracy on the customer's packet is not established by the fake-provider tests. Existing saved drafts require the explicit “Approve reviewed data and calculate” action to generate fresh results after the updated application is loaded.
