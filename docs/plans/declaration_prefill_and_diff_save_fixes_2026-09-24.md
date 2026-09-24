# Declaration prefill and Diffs save fixes — 2026-09-24

## Findings and changes

- The saved packet had two completed provisional items but no approved job items or stored normalized lines. The declaration form and unsigned XML read the latter collections, so known data disappeared. Both now use the same current-preview/reviewed-evidence projection. Missing fields remain missing; this does not approve the packet or bypass filing checks.
- The extracted-row table placed source controls beside inputs in narrow cells. Inputs and compact source actions now stack vertically.
- A failed Diffs choice save could mutate the cached job before persistence succeeded. The route now edits a copy, avoids an unnecessary write for unchanged choices, and disables Continue while a choice is saving. Existing revision checks remain active.
- Declaration fields now include document/page links when their evidence can be resolved unambiguously. Totals, delivery terms and supported goods fields carry source records. Ambiguous or absent evidence is not assigned an invented source.

Changed implementation files: `app/pages/batch_flow/{declaration,diffs,draft,packet_issues,routes,source_review,ui}.py` and `src/customs_assistant/misv/bg415a/{job_adapter,wip_export}.py`. Added regressions in `tests/test_declaration_current_draft_regressions.py`.

## Verification

The new regressions failed before the corresponding fixes and now pass. Tests use mocked services, isolated test databases and a temporary runner that rejects non-local socket connections.

```powershell
.venv/Scripts/python.exe C:/Users/vikto/AppData/Local/Temp/codex_offline_suite.py tests/test_declaration_current_draft_regressions.py tests/test_declaration_prefill.py tests/misv tests/test_draft_source_citations.py tests/test_failed_draft_editing.py tests/test_batch_flow_draft_xml_export.py tests/test_draft_manual_workflow_regressions.py tests/test_draft_calculation_regressions.py tests/test_dispute_only_flow.py tests/test_batch_flow_screens.py tests/test_batch_flow_diffs_design.py -q --tb=short --show-capture=no
```

Result: **422 passed in 25.22s**. Following the final compact-source spacing adjustment, the six new regressions were rerun: **6 passed in 4.60s**.

```powershell
.venv/Scripts/python.exe C:/Users/vikto/AppData/Local/Temp/codex_offline_suite.py tests/ -q -m 'not integration' --maxfail=5 --tb=short --show-capture=no
git -c core.safecrlf=false diff --check
```

Full-suite result: **221 passed, 5 failed, 6 deselected** before the failure limit. These are the previously observed SET5/SET6/SET7/SET8 packet expected-outcome snapshot mismatches (including SET6 comparison-report test). Expected snapshots were not blindly regenerated. Diff whitespace check passed.

Read-only saved-packet replay: completed preview, current snapshot/input hashes, no domain failures. Declaration and downloaded XML agree, excluding preparation timestamp; invoice total, gross mass, item/package counts, currency and Incoterm populate. Resolved 29 source links. Uploaded files, stored packet, commands and audit history were not modified; no OCR or provider calls were made.

Browser checks used an isolated synthetic application on port 5003: discrepancy selection and continuation, editable rows after forced calculation failure, vertically separated inputs/source actions, populated declaration fields, and a document citation opening its PDF preview. The user's application on port 5001 was left untouched.

## Limits

The latest saved calculation completed successfully. Its available log did not contain the particular Diffs error reported by the user; no captured application stderr was available. The reproduced failed-save mutation and submission timing defects are fixed, but attribution of the original visible error remains unproven. No new live calculation was attempted. Some filing metadata still needs reviewer input; source citations are provided only where provenance resolves reliably.

Restart the application to load the Python changes, then reopen the saved packet. Re-uploading documents or rerunning OCR is unnecessary for these presentation/export fixes.

## Follow-up: extraction review hold prevented TARIC startup

The next reported packet had no provisional preview at all. Its extraction finalization had recorded the known message `Packet validation needs reviewer confirmation before customs decisions can start.` Draft did not recognize that message as a review hold: it rendered a calculation-failure banner and suppressed automatic preview startup. This was confirmed from the saved packet, not inferred from the screenshot.

Added the existing finalization message to the review-gate error set in `app/pages/batch_flow/routes.py`. Provisional suggestions may now start while approval/export safeguards remain enforced. Actual failed previews still require an explicit retry. Two regressions in `tests/test_draft_calculation_regressions.py` reproduced the failure before the fix, then passed: review-hold presentation and automatic startup through a mocked calculation to a visible TARIC result, without approval or duplicate calculation.

```powershell
.venv/Scripts/python.exe C:/Users/vikto/AppData/Local/Temp/codex_offline_suite.py tests/test_draft_calculation_regressions.py tests/test_provisional_draft_review.py tests/test_flow_calculation_handoff.py tests/test_dispute_only_flow.py tests/test_batch_flow_screens.py tests/test_batch_approved_stage_resume.py -q --tb=short --show-capture=no
```

Result: **223 passed in 15.89s**. Read-only replay of the reported packet confirmed resolved Diffs, no stored preview, correct uncalculated state, exactly one calculation-start request, and no approval creation. No live provider calls or saved-packet writes were made. Restart and reopen Draft to use the corrected startup path; live TARIC generation is still to be verified.

The full-suite command above was rerun: **221 passed, 5 failed, 6 deselected in 20.80s**, with the same five snapshot failures. `git -c core.safecrlf=false diff --check` also passed.
