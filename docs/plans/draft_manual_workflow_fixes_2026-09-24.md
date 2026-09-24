# Draft manual workflow fixes — 24 September 2026

## Findings and behavior changes

1. **Idle first entry:** `_prepare_flow_draft` rejected the normal `Packet inputs changed` marker left by source corrections. It now starts one preview for the current inputs, including when a previous preview belongs to superseded inputs. A current failed preview still requires explicit retry. Approval is never automatic.
2. **Blank TARIC recommendation:** the comparison model could abstain while the initial model had already proposed a verified ten-digit leaf. A complete, valid comparison now retains that proposal if its assessment is not contradicted. Missing evidence still produces `needs_review`; malformed responses, invalid codes, invented references, and contradicted proposals do not receive this fallback. The classifier cache version was bumped.
3. **Misleading six-digit popup:** the sheet could replace a blank decision with the document's source HS code. Converting the workbench to dictionaries also hid its nested evidence comparison. The sheet now retains the typed workbench, does not revive source HS when a workbench exists, and limits the alternative list to verified candidates when verification data exists.
4. **Manual edit did not save:** “Промени кода” only toggled the editor. The editor now has an explicit “Запази кода” submission, ten-digit format guidance, browser validation, and an inline server-error region. The backend verifies declarability for the declaration date before saving. Invalid/unavailable verification preserves the previous value. An eight-digit value such as `39041099` is not silently padded.
5. **Confirmation restarted the whole pipeline:** new previews persist the complete typed calculation result. Confirmation checks that the preview matches current inputs, records explicit input approval, rebuilds the approved extraction handoff and line integrity checks, and saves the reviewed outputs atomically. It does not repeat OCR, classification, origin, valuation, or TARIC provider calls. Manual changes remain in the saved outputs. Old-code regulatory enrichments are removed rather than attached to a changed manual code.
6. **Concurrent edits:** the confirmation button submits a digest of the displayed calculation. The route rejects a stale display, and the repository checks the preview again inside the write transaction so a newer manual edit cannot be overwritten.

“Потвърди прегледа” means the reviewer approves the reviewed input revision. It does not automatically approve every domain conclusion, supply missing product facts, resolve duty applicability, or file a declaration. Existing domain and export requirements remain.

## Files changed in this follow-up

- `app/pages/batch_flow/routes.py`: automatic start, typed sheet projection, manual-code verification, atomic confirmation.
- `app/pages/batch_flow/draft.py`: explicit manual save, validation feedback, verified alternatives.
- `app/locales/bg.json`, `app/locales/en.json`: save and verification messages.
- `src/customs_assistant/classification/evidence_comparison.py`: retain a verified, non-contradicted provisional selection after a valid abstention.
- `src/customs_assistant/core/classification_evidence.py`: comparison cache version.
- `src/customs_assistant/batch/models.py`: persist the complete typed preview calculation. The existing pipeline result contract moved here and remains importable from `decision_pipeline.py`.
- `src/customs_assistant/batch/provisional_decision.py`: calculation persistence, manual-edit preservation, origin/valuation model settings in the input hash.
- `src/customs_assistant/batch/decision_pipeline.py`: deterministic approval binding, integrity checks, summaries and provenance.
- `src/customs_assistant/batch/orchestration.py`, `src/customs_assistant/batch/processor.py`: reject confirmation when a concurrent preview edit won the save race.
- `tests/test_draft_manual_workflow_regressions.py`: ten regressions covering rendering, selection, actual route lifecycle, confirmation, concurrency, and invalid/unavailable declarability.
- `tests/test_flow_draft_duty_override.py`, `tests/test_duty_estimate.py`: offline declarability fakes for existing manual-code route tests.

Existing uncommitted work was preserved. No commits, branches, or production dependencies were added.

## Verification

The first regression run reproduced the idle entry, absent save action, and discarded verified proposal. After the fixes, the focused checks and the broader set passed.

PowerShell test environment (isolates tests from the user's job and upload repositories):

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'
$env:CUSTOMS_BATCH_JOB_REPOSITORY_PATH=Join-Path $env:TEMP 'codex-manual-draft-jobs.sqlite'
$env:CUSTOMS_BATCH_FILE_REPOSITORY_PATH=Join-Path $env:TEMP 'codex-manual-draft-files.sqlite'
```

Exact broader command — **435 passed**:

```powershell
.venv/Scripts/python -m pytest tests/test_draft_manual_workflow_regressions.py tests/test_draft_calculation_regressions.py tests/test_provisional_decision_calculation.py tests/test_evidence_candidate_comparison.py tests/test_provisional_draft_review.py tests/test_flow_calculation_handoff.py tests/test_flow_revised_draft_refresh.py tests/test_batch_classification_evidence_dossier.py tests/test_taric_declarability_status.py tests/test_batch_flow_screens.py tests/test_batch_flow_draft_xml_export.py tests/test_batch_approved_stage_resume.py tests/test_batch_decision_pipeline.py tests/test_batch_job_persistence.py tests/test_draft_valuation_routes.py tests/test_draft_missing_duty_presentation.py tests/test_draft_duty_recalc.py tests/test_draft_valuation_estimate.py tests/test_flow_draft_duty_override.py tests/test_duty_estimate.py -q --tb=short
```

Browser verification used an isolated server on port 5003 with synthetic fixtures and fake providers. Verified through actual controls:

- Entering draft immediately displayed loading, then populated the ten-digit code without a click.
- “Промени кода” revealed the input and Save button.
- An eight-digit entry remained in the editor with browser validation.
- Saving a ten-digit entry updated the main table and closed the sheet.
- Confirmation immediately displayed “Прегледът е потвърден”, preserving the edited code without another loading cycle.

The temporary server and tab were closed. The user's application on port 5001 was left running.

Final focused and static checks (all passed):

```powershell
.venv/Scripts/python -m pytest tests/test_draft_manual_workflow_regressions.py tests/test_draft_calculation_regressions.py -q --tb=short
.venv/Scripts/python -m compileall -q app/pages/batch_flow/routes.py app/pages/batch_flow/draft.py src/customs_assistant/batch/decision_pipeline.py src/customs_assistant/batch/models.py src/customs_assistant/batch/provisional_decision.py src/customs_assistant/batch/processor.py src/customs_assistant/batch/orchestration.py src/customs_assistant/classification/evidence_comparison.py
git -c core.safecrlf=false diff --check
```

## Limits and retest instructions

- No real Mistral, GPT, or TARIC requests were made for this verification. The existing run was inspected read-only. Provider behavior on a fresh live packet remains to be checked.
- Restart the local application to load the fixes, then run a fresh analysis. Existing persisted results are not rewritten retrospectively; older previews without the complete calculation payload retain the legacy approval path.
- A verified ten-digit code can remain a conditional suggestion when product evidence is insufficient. The application must not invent a declarable code or treat unresolved evidence as approval.
