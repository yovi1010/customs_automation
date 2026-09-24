# Dispute-only workflow follow-up

Implemented in the existing working tree on 2026-09-24. This supersedes the previous plan's decision to put missing-data and single-value confirmation cards on Diffs. Existing changes were preserved; no branch, commit, live OCR or paid model request was made.

## Findings and changes

1. **The review screen was asking the wrong questions.** Single-source ambiguities, missing fields and interpretation confirmations were being treated as interruptions. Diffs now uses the existing comparison matrix for meaningful cross-document differences, plus the existing validation queue for comparable package-breakdown disputes. Missing data remains editable in Draft. An explicit visit to Diffs stays on Diffs; the normal scan/continue transition skips it when there are no outstanding cross-document questions.
2. **Package breakdowns needed a choice, not a form per extracted cell.** The reported B/L breakdown (388 drums + 16 IBCs) and packing-list breakdown (380 drums + 24 IBCs) both total 404. The source-scoped reconciler preserves that agreement. The remaining breakdown dispute presents two compact document choices. Selection uses existing revision-checked audit commands and stable row identities; it does not approve the declaration. Ambiguous row mappings are not guessed. Original source facts remain available; reviewed projections and derived review metadata are rebuilt.
3. **Known weights were getting lost during interpretation/display.** The unit parser did not recognize attached units such as `13300.00KGS`. It now recognizes complete number/unit expressions, including tonnes and grams. A failed or not-yet-calculated draft uses the existing normalized packet evidence to fill weights and package counts where available, while respecting explicit reviewer edits/clears. It no longer requires completed calculation items to display these values.
4. **The verifier was checking obsolete extraction candidates.** Material-field verification now checks the structured extraction result instead of the earlier deterministic draft. The existing extraction/editor calls already receive OCR markdown and structured candidates. Their instructions now explicitly distinguish detail rows, subtotals, totals, repeated evidence and weight units, and exclude carrier boilerplate from shipment facts. This does not add another model pass. The structured-extraction cache key changed so a later reanalysis cannot reuse the obsolete interpretation contract; OCR artifacts can still be reused.
5. **Review buttons and navigation had concrete defects.** A reason field was mandatory even when the confirmation already had a source, preventing confirm/reject without typing. Cited decisions now receive an audited default reason; missing provenance still requires a supplied reason. The Draft-to-Diffs link was effectively undone by an automatic redirect; explicit navigation no longer redirects away. Source citation lookup now also accepts provisional extracted rows, fixing source links before successful calculation.
6. **An unrelated valuation input failure could discard independent suggestions.** Provisional valuation input errors now produce the existing domain-failure result and allow subsequent TARIC enrichment to run. Classification/origin results remain available when those stages succeeded. This does not manufacture a rate or code, bypass approval, or establish that the original live exception was a valuation error.
7. **Draft is the place to complete missing fields.** Extracted/reviewed descriptions, counts, weights and supported invoice values remain editable after failure. Missing inputs are highlighted in Draft and the XML review form. Available field provenance is shown; original documents remain accessible through draft citations. Remaining cross-document disputes use one compact Draft link instead of a warning wall. Approval, customs-valuation treatment, code validity and export requirements remain independently enforced.

## Files changed in this follow-up

| Area | Files |
| --- | --- |
| Dispute policy and choices | `src/customs_assistant/batch/document_intelligence/packet_comparison.py`; `app/pages/batch_flow/packet_issues.py`; `app/pages/batch_flow/diffs.py`; `app/routes/batch_flow_resolution.py` |
| Routes, source access and edit controls | `app/pages/batch_flow/routes.py`; `app/pages/batch_flow/draft.py`; `app/pages/batch_flow/declaration.py`; `app/pages/batch_flow/ui.py`; `app/locales/bg.json`; `app/locales/en.json` |
| Extraction interpretation | `src/customs_assistant/batch/document_intelligence/structured_extraction.py`; `extraction_editor.py`; `packet_extraction.py` |
| Weight parsing and pre-calculation display | `src/customs_assistant/core/measurement_units.py`; `src/customs_assistant/batch/models.py` |
| Partial decision results | `src/customs_assistant/batch/decision_pipeline.py`; `src/customs_assistant/batch/provisional_decision.py` |
| Regressions | `tests/test_dispute_only_flow.py`; `tests/test_packet_repair_cards.py`; `tests/test_batch_flow_screens.py`; `tests/test_meaningful_packet_review.py`; `tests/test_draft_source_citations.py` |

The working tree also contains earlier sprint changes; this table describes this follow-up, not the entire uncommitted diff.

## Verification

New regressions reproduced failures before the corresponding fixes: single-source interruption, oversized breakdown forms, explicit Diffs redirect, obsolete verification inputs, valuation-error propagation, missing provisional weights and attached-unit parsing. Existing route tests cover stale revisions, audited corrections and reload persistence.

**Targeted and related suite: 388 passed in 19.60 seconds.** Exact command:

```powershell
.venv/Scripts/python.exe C:/Users/vikto/AppData/Local/Temp/codex_offline_suite.py tests/test_dispute_only_flow.py tests/test_failed_draft_editing.py tests/test_draft_source_citations.py tests/test_packet_repair_cards.py tests/test_meaningful_packet_review.py tests/test_measurement_units.py tests/test_measurement_promotion.py tests/test_packing_list_form_box_weights.py tests/test_batch_decision_pipeline.py tests/test_batch_flow_diffs_design.py tests/test_batch_flow_screens.py tests/test_draft_manual_workflow_regressions.py tests/test_document_object_extraction_agent.py tests/test_extraction_editor_loop.py tests/test_provisional_decision_calculation.py tests/test_batch_flow_draft_xml_export.py tests/test_packet_discrepancy_regressions.py tests/test_packet_comparison_matrix.py -q --tb=short --show-capture=no
```

The temporary runner sets `CUSTOMS_USE_MOCK_LLM=true`, isolates job/file repositories from the user's database, rejects non-local socket connections, and invokes pytest. It is a verification helper, not a production dependency.

**Broader suite:** the same runner with no arguments invokes `pytest tests/ -q -m "not integration" --maxfail=5 --tb=short`. Result: **221 passed, 6 deselected, 5 failed**, stopping at five failures. These are the same saved-packet snapshot mismatches observed before this follow-up:

- `test_set5_pvc_expected_outcome`
- `test_set6_soap_noodles_expected_outcome`
- `test_set6_runner_produces_matching_comparison_report`
- `test_set7_eps_expected_outcome`
- `test_set8_phosphoric_acid_expected_outcome`

Their diffs include removed single-source weight warnings and additional origin regulatory-context requirements from existing working-tree changes. Expected snapshots were not blindly regenerated. The full repository suite is therefore not claimed green.

`git -c core.safecrlf=false diff --check` passed.

### Saved packet, read-only replay

The failing packet was loaded through a read-only SQLite connection and evaluated in memory using cached evidence. No source files, saved packet or OCR artifacts were overwritten.

- No false total-count disagreement for the two breakdowns totaling 404.
- One genuine package-composition question, with two source choices.
- Selecting the packing-list breakdown resolves that question in the reviewed projection.
- Both extracted goods rows now have net and gross weights in provisional draft display.
- An offline pipeline replay with stubbed domain providers reached classification and completed two processed rows. This verifies workflow wiring, not live model accuracy or live duty retrieval.

### Browser verification

An isolated synthetic app on port 5003 used mocked providers and blocked external network access. Verified:

- Compact document-choice controls resolve the breakdown without typing.
- Resolving the synthetic remaining dispute enables Continue to Draft.
- Forced calculation failure retains editable, prefilled description, weights and invoice value.
- A weight correction persists after reload.
- A source link opens the correct synthetic PDF page before successful calculation.
- Returning to Diffs stays there instead of redirecting back to Draft.

The user's app on port 5002 was not restarted or modified by the browser test.

## Remaining verification and operating note

Restart the local application to load the code changes. Saved evidence is projected using the updated deterministic review/display logic without requiring repeat OCR. Testing the revised Luna interpretation itself requires reanalysis and a separately authorized live call; none was performed here.

The original live calculation exception remains unproven. Existing redacted diagnostics record stage, exception class, duration and correlation ID for a future failure. A successful live calculation and the repository-wide snapshot baseline remain separate verification items. Product evidence still must support the classification; unavailable or ambiguous regulatory results remain explicitly unresolved rather than fabricated.
