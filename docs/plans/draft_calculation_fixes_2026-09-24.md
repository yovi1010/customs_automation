# Draft calculation and declarable TARIC fixes — 24 September 2026

## Implemented

- New BATCH packets explicitly default to today's declaration date. Old invoice dates and an earlier session's regulatory date no longer determine a new packet's tariff lookup date. The upload and draft screens expose the date. A draft date change is audited, revokes the previous approval, invalidates derived outputs, and requires recalculation. Existing saved dates are not silently rewritten.
- Draft entry automatically schedules one provisional calculation when none has been attempted. Navigation and polling do not retry failed previews. Human approval remains explicit.
- OpenAI providers keep separate asynchronous HTTP clients per event loop. Approved calculation workers and packet finalization workers close their own transports before their event loops end. Underlying exception class names are logged without request/response content.
- Successful, still-current previews remain visible while approved calculations run or fail. The technical failure message no longer claims that document fields caused the failure.
- The footer contains confirmation and download, with one conditional recalculate/retry action. Already-approved data has a status instead of another approval button. Back navigation is outside the footer.
- HS/CN formatting no longer pads zeros or truncates a code into apparent TARIC validity.
- The classifier receives the declaration date, binds its cache to that date and a new pipeline version, and compares officially verified declarable children. Validation has a concurrency limit of four. An unavailable sibling check fails candidate retrieval rather than presenting a partial set as complete.
- A single verified child replaces an invalid parent as a provisional suggestion, while its product-fit review remains required. Failed/malformed/invented comparisons do not publish an unassessed recommendation. Failed final verification clears the selected code. Verified selections propagate into normalized declaration lines and the draft.
- The TARIC panel displays at most three alternatives; the complete comparison remains in stored audit data.
- Unavailable duty now displays the underlying reason, including an incomplete/unverified code or missing procedure, rather than showing only manual entry.
- Edits to visible provisional rows are persisted in the preview with expected-item/revision checks. They do not publish an approved result or create an export handoff.

## Files changed in this task

Existing uncommitted work was preserved. These files contain this task's incremental changes:

- `app/main.py`
- `app/locales/bg.json`, `app/locales/en.json`
- `app/pages/batch_flow/routes.py`, `draft.py`, `ui.py`, `upload.py`
- `src/customs_assistant/core/llm_providers.py`, `models.py`, `classification_evidence.py`, `duty_service.py`
- `src/customs_assistant/classification/classifier.py`, `evidence_comparison.py`
- `src/customs_assistant/batch/processor.py`, `decision_pipeline.py`, `declaration_classification.py`, `provisional_decision.py`, `orchestration.py`
- `tests/test_draft_calculation_regressions.py` (new)
- `tests/test_provisional_draft_review.py`, `test_flow_calculation_handoff.py`, `test_batch_flow_screens.py`, `test_batch_approved_stage_resume.py`, `test_draft_missing_duty_presentation.py`, `test_evidence_candidate_comparison.py`

## Verification

Regression tests were run before fixes and reproduced zero padding, absent automatic scheduling, cross-loop client reuse, invalid-parent retention, lost preview edit persistence, and date/failure-state problems. Existing assertions requiring the old buttons or hidden duty failure reasons were updated to the requested behavior.

PowerShell (from the repository root):

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'
$env:CUSTOMS_BATCH_JOB_REPOSITORY_PATH=Join-Path $env:TEMP 'codex-draft-final-jobs.sqlite'
$env:CUSTOMS_BATCH_FILE_REPOSITORY_PATH=Join-Path $env:TEMP 'codex-draft-final-files.sqlite'
.venv/Scripts/python -m pytest tests/test_draft_calculation_regressions.py tests/test_provisional_decision_calculation.py tests/test_evidence_candidate_comparison.py tests/test_openai_luna_provider_contract.py tests/test_provisional_draft_review.py tests/test_flow_calculation_handoff.py tests/test_flow_revised_draft_refresh.py tests/test_batch_classification_evidence_dossier.py tests/test_taric_declarability_status.py tests/test_batch_flow_screens.py tests/test_batch_flow_draft_xml_export.py tests/test_batch_approved_stage_resume.py tests/test_llm_provider_observability.py tests/test_live_batch_001_regulatory_context.py tests/test_batch_decision_pipeline.py tests/test_batch_job_persistence.py tests/test_draft_valuation_routes.py tests/test_draft_missing_duty_presentation.py tests/test_draft_duty_recalc.py tests/test_draft_valuation_estimate.py -q --tb=short
```

Result at the broad verification checkpoint: **411 passed, 1 skipped** (integration test skipped). After the final fail-closed candidate changes and one additional regression, the affected subset was rerun:

```powershell
.venv/Scripts/python -m pytest tests/test_draft_calculation_regressions.py tests/test_evidence_candidate_comparison.py tests/test_taric_declarability_status.py tests/test_batch_decision_pipeline.py tests/test_batch_classification_evidence_dossier.py -q --tb=short
```

Result: **105 passed**. These counts overlap and should not be added.

Also passed:

```powershell
.venv/Scripts/python -m compileall -q app/pages/batch_flow app/main.py src/customs_assistant/classification src/customs_assistant/core/llm_providers.py src/customs_assistant/core/duty_service.py src/customs_assistant/batch/decision_pipeline.py src/customs_assistant/batch/provisional_decision.py src/customs_assistant/batch/orchestration.py
git -c core.safecrlf=false diff --check
```

Separate read-only checks, outside pytest, called `TaricDutyService.check_declarable_status` against the official service for public tariff codes. The service rejected `3904100000` and confirmed `3904100015`, `3904100025`, `3904100080`, and `3904100085` as declarable for the current date. This verifies service behavior, not which child fits the user's goods or the applicable duty rate.

## Operational notes and limits

- Restart the local application to load these changes. New packets default to today. For an existing packet, change the displayed declaration date to today if that is the intended declaration date, then select Recalculate; no document re-upload is necessary.
- No paid OpenAI or Mistral calls were made for this change. A complete live packet/browser run was not repeated. The cross-loop client defect is reproduced and fixed, but the earlier log did not retain enough detail to prove it was the sole cause of the original connection error.
- A declarable code is necessary but does not establish product fit, preference eligibility, or a final duty rate. Missing decisive evidence or unavailable official services remain review-required; no rate or classification is invented.
- Explicit historical declarations still require dated nomenclature support; the existing current-only cache cannot provide historical expansions. Old source documents used for a present declaration do not trigger that historical path.
- Approval still executes the existing approved pipeline and its safeguards. This patch does not redesign it into an approval-only promotion of all provisional domain results.
- No commits, pushes, or profile activation changes were made.
