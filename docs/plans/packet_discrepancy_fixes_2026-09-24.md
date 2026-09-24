# Packet discrepancies and editable failed drafts

> Follow-up: the later broker feedback supersedes the Diffs presentation described here. See [Dispute-only workflow follow-up](packet_dispute_only_followup_2026-09-24.md). Diffs now shows cross-document disputes; single-source confirmations and missing fields no longer interrupt the path to Draft.

Implemented on 2026-09-24 in the existing working tree. Existing uncommitted work was preserved. No commit, branch, push, OCR rerun or paid provider test was performed.

## Behavior

1. Package reconciliation groups detail rows by source and stable row identity. It excludes subtotals from composition, avoids adding different documents together, distinguishes incompatible packaging levels, and excludes sources explicitly linked to other shipments. The two reported breakdowns both total 404; their differing package-type allocations remain a review question. Different container scopes produce a scope question instead of a claimed composition conflict.
2. Diffs now renders actionable package omissions, breakdown questions and single-value confirmations from the existing validation/review queue. Cards name the affected fields and show document/page evidence. Breakdown corrections address individual source rows. Internal `package.row.…` paths are not presented as explanations. Draft uses one compact link to outstanding Diffs questions instead of the warning wall. Additional cards are included in the Diffs question count.
3. Confirmation provenance comes from the request's own evidence first, including facts excluded from canonical declaration data. The fallback requires the exact field and value and retains multiple sources. Tax review displays its invoice-tax label, amount, source and known reason; unknown interpretations and absent provenance remain explicit. Confirm/correct/reject decisions are revisioned audit commands. Confirming the tax extraction does not promote it into customs valuation or approve the packet.
4. Draft corrections work with no processed calculation items. Inputs submit stable source-row identity and expected review revision. Existing goods-row/fact correction commands save reviewed evidence, invalidate dependent output and preserve edits across reload. Numeric edits reject invalid/negative/nonfinite numbers and fractional package counts, accept unambiguous decimal-comma input, and normalize supported explicit mass units. Stale/ambiguous submissions request a refresh. Missing decision outputs remain uncalculated.
5. Failed provisional calculations record stage, exception class, elapsed milliseconds and correlation ID. Failure diagnostics exclude exception messages, raw document content and provider payloads.

Classification and origin continue through the existing independent domain path despite unrelated package questions. Approval, valuation dependencies, declarability and export requirements remain enforced.

## Implementation files

| Files | Changes |
| --- | --- |
| `src/customs_assistant/batch/document_intelligence/packet_consistency.py` | Source-scoped package aggregation, total/detail comparison, meaningful weight questions, rebuilding obsolete derived package findings. |
| `src/customs_assistant/batch/document_intelligence/validation.py` | Confirmation provenance and reason contracts; exact fallback matching. |
| `src/customs_assistant/batch/document_intelligence/review_queue.py` | Carry confirmation identity/reason to existing review UI. |
| `src/customs_assistant/batch/document_intelligence/review_commands.py`, `review_state.py` | Typed audited confirmation dispositions projected onto reviewed evidence. |
| `src/customs_assistant/batch/document_intelligence/review_corrections.py` | Preserve the corrected package row's original document anchors. |
| `app/pages/batch_flow/packet_issues.py` | Cached review-queue projection, repair cards, source references and typed numeric input normalization. |
| `app/pages/batch_flow/diffs.py`, `draft.py`, `routes.py` | Diffs repairs, compact Draft summary, revision-bound corrections without calculated items. |
| `app/review_issue_localization.py`, `app/locales/bg.json`, `app/locales/en.json` | Meaningful localized labels and missing/conflict/interpretation explanations. |
| `src/customs_assistant/batch/provisional_decision.py`, `decision_pipeline.py`, `models.py` | Redacted stage-level failure diagnostics with backward-compatible persisted defaults. |

## Verification

New regressions were first observed failing for cross-document package aggregation, failed-draft editing, package detail values appearing as shipment totals, incompatible pallet/drum totals, row-addressed composition corrections, and decimal-comma input. The corresponding fixes pass.

New or extended tests:

- `tests/test_packet_discrepancy_regressions.py`: equal and unequal totals, repeated rows, detail-versus-total comparison, complete weight evidence, packaging levels, subtotals, container scopes, excluded/multiple/missing confirmation provenance.
- `tests/test_packet_repair_cards.py`: source/reason/action rendering, additional question counts, tax audit without valuation promotion, exact source-row package correction, numeric parsing.
- `tests/test_failed_draft_editing.py`: no-items failure editing, stale rejection, two source rows edited out of display order, SQLite repository reload and no provider calls.
- `tests/test_provisional_decision_calculation.py`: redacted stage diagnostics and unchanged approval boundary.
- `tests/test_batch_decision_pipeline.py`: classification and origin execution with unrelated package discrepancies, using fake providers.

### Related regression suite

**481 passed in 23.82 seconds.** After the final Diffs count change, the focused follow-up suite also passed: **15 passed in 4.86 seconds**. The follow-up overlaps the larger suite; do not add these counts together.

The offline runner sets `CUSTOMS_USE_MOCK_LLM=true`, uses temporary job/file repositories, and rejects non-loopback socket connections. Exact commands:

```powershell
.venv/Scripts/python C:/Users/vikto/AppData/Local/Temp/codex_offline_suite.py tests/test_packet_discrepancy_regressions.py tests/test_failed_draft_editing.py tests/test_packet_repair_cards.py tests/test_provisional_decision_calculation.py tests/test_document_review_corrections.py tests/test_packet_consistency_review.py tests/test_packet_review_queue_backend.py tests/test_packet_comparison_matrix.py tests/test_batch_flow_diffs_design.py tests/test_batch_flow_screens.py tests/test_draft_manual_workflow_regressions.py tests/test_provisional_draft_review.py tests/test_flow_calculation_handoff.py tests/test_flow_revised_draft_refresh.py tests/test_batch_flow_draft_xml_export.py tests/test_batch_approved_stage_resume.py tests/test_batch_decision_pipeline.py tests/test_batch_job_persistence.py tests/test_draft_valuation_routes.py tests/test_draft_missing_duty_presentation.py tests/test_flow_draft_duty_override.py tests/test_batch_approval_decision_gate.py tests/test_packet_review_ui.py tests/test_batch_pareto_extraction_flow.py -q --tb=short

.venv/Scripts/python C:/Users/vikto/AppData/Local/Temp/codex_offline_suite.py tests/test_packet_repair_cards.py tests/test_batch_flow_diffs_design.py tests/test_failed_draft_editing.py -q --tb=short

.venv/Scripts/python C:/Users/vikto/AppData/Local/Temp/codex_packet_readonly_replay.py

.venv/Scripts/python -m compileall -q app/pages/batch_flow/packet_issues.py app/pages/batch_flow/diffs.py app/pages/batch_flow/draft.py app/pages/batch_flow/routes.py src/customs_assistant/batch/document_intelligence/packet_consistency.py src/customs_assistant/batch/document_intelligence/validation.py src/customs_assistant/batch/document_intelligence/review_queue.py src/customs_assistant/batch/document_intelligence/review_commands.py src/customs_assistant/batch/document_intelligence/review_state.py src/customs_assistant/batch/document_intelligence/review_corrections.py src/customs_assistant/batch/provisional_decision.py src/customs_assistant/batch/decision_pipeline.py

git -c core.safecrlf=false diff --check
```

Compilation and whitespace checks passed. Temporary runner scripts are local verification artifacts, not production dependencies. The same listed pytest selection can be run directly with the mock environment and isolated repositories.

### Browser and saved-packet checks

An isolated synthetic application on port 5003 replaced decision-provider execution with a forced exception. Browser checks confirmed:

- Readable tax amount/source/reason and working confirm control; the card disappeared after its audited decision.
- Both document breakdowns displayed together; correcting the packing-list source rows removed the composition issue.
- Draft remained editable after failure, with missing calculations explicit.
- Description and `2 t` mass corrections saved; the mass normalized to 2000 kg.
- The corrected values survived reload and another forced calculation failure.
- The Draft warning wall was replaced by a compact Diffs link.

The temporary server and browser tab were stopped. The user's application was left running.

Read-only SQLite replay of the reported failing packet used cached evidence and made no writes:

- False aggregate package-count mismatch: absent.
- Per-document missing-row weight cards: zero.
- Actual package-type composition question: retained.
- Two shipment weight interpretation confirmations: retained.
- Tax confirmation: source and recorded reason retained.
- Original extracted bundle: unchanged.

### Wider-suite limitation

The full offline attempt used:

```powershell
.venv/Scripts/python C:/Users/vikto/AppData/Local/Temp/codex_offline_suite.py
```

It invokes `pytest tests/ -q -m "not integration" --maxfail=5 --tb=short` with external sockets disabled. It stopped with **5 failed, 221 passed, 6 deselected**. Failures were expected-snapshot mismatches in:

- `tests/regression/test_packet_regression.py::test_set5_pvc_expected_outcome`
- `tests/regression/test_packet_regression.py::test_set6_soap_noodles_expected_outcome`
- `tests/regression/test_packet_regression.py::test_set6_runner_produces_matching_comparison_report`
- `tests/regression/test_packet_regression.py::test_set7_eps_expected_outcome`
- `tests/regression/test_packet_regression.py::test_set8_phosphoric_acid_expected_outcome`

Differences include origin-readiness requirements and informational weight findings. These snapshots were not blindly regenerated. The full repository suite is **not green**, and the remaining tests were not completed in that attempt. The working tree includes earlier changes beyond these four tickets; attribution of those snapshot changes requires separate review.

## Remaining verification

The original live calculation exception remains unproven. These fixes remove false review obstacles and restore correction workflows; they do not establish that the original exception is resolved. A live calculation result remains separately unverified. Restart the user's local application to load the changes, then use the new stage/correlation diagnostics if the original failure recurs. No re-upload or OCR rerun is needed for rebuilding the cached review cards.
