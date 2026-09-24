# Packet workflow release summary — 2026-09-24

This summary describes the implementation prepared for review and merge. Earlier reports in this directory record individual investigation stages; their test counts and unresolved findings describe those stages, not a cumulative release certification.

## User workflow

1. Upload source documents, select the main invoice, and review document classification.
2. Resolve meaningful cross-document disputes on Diffs. Equivalent package totals are compared within each source and shipment scope; a genuine packaging-breakdown disagreement remains a compact source choice.
3. Enter Draft directly when there are no outstanding disputes. Provisional classification, origin and valuation run independently of unrelated missing declaration fields where their own evidence requirements permit.
4. Inspect citations and correct available fields in Draft. Stable row identity, review revisions and audited corrections preserve edits through reload and calculation failure. Missing fields remain visible rather than being filled with invented values.
5. Confirm review explicitly. The full declaration form and unsigned work-in-progress XML share current reviewed/preview data. This does not bypass the separate guarded snapshot export or imply live filing.

The extraction status asking for reviewer confirmation is a review hold, not a failed calculation. It no longer prevents the first provisional calculation. Actual failed calculations retain an explicit retry action and redacted stage diagnostics.

## Configuration and evidence boundaries

- `mistral_luna_v1` is a registered extraction profile that pins its interpretation model to OpenAI `gpt-6-luna`. `legacy` and `candidate_r3` remain registered alternatives. The profile identity is retained on each job; switching configuration does not relabel existing source artifacts.
- `CUSTOMS_DOCUMENT_EXTRACTION_PROVIDER` / `CUSTOMS_DOCUMENT_EXTRACTION_MODEL` apply where the profile supplies no model override. Global LLM settings alone do not select this profile.
- Batch classification uses the `BATCH_CLASSIFICATION` task configuration through the existing provider abstraction. Explicit `CUSTOMS_BATCH_CLASSIFICATION_PROVIDER` / `CUSTOMS_BATCH_CLASSIFICATION_MODEL` take precedence over global settings. OCR configuration is separate.
- Mistral layout adaptation retains available table/block evidence; source previews use a labeled page/table fallback when verified region geometry is unavailable. A citation link is evidence access, not a claim that every extracted interpretation is correct.
- Profile availability in code is not production activation. Existing [evaluation, activation and rollback requirements](../quality/extraction_profile_operations.md) still apply.

## Implementation references

| Surface | Code |
| --- | --- |
| Provider and extraction profile | `core/llm_providers.py`, `core/extraction_profiles.py`, `core/config.py` |
| Packet interpretation and source-scoped reconciliation | `batch/document_intelligence/structured_extraction.py`, `packet_consistency.py`, `packet_comparison.py` |
| Provisional calculation and approval binding | `batch/provisional_decision.py`, `batch/decision_pipeline.py` |
| Review commands and persistence | `batch/document_intelligence/review_commands.py`, `batch/orchestration.py` |
| Diffs, editable Draft and citations | `app/pages/batch_flow/{diffs,draft,packet_issues,source_review,routes}.py` |
| Shared declaration and work-in-progress XML projection | `misv/bg415a/{wip_export,job_adapter}.py`, `app/pages/batch_flow/declaration.py` |

Paths beginning `core/`, `batch/` or `misv/` are relative to `src/customs_assistant/`. The existing [append-only review-command contract](../architecture/packet_review_commands.md) remains applicable; provisional calculations do not create approval commands.

## Verification record and limits

Final local release verification passed: **6,353 passed, 14 skipped, 6 integration tests deselected** (347.05 seconds). The command was `.venv/Scripts/python.exe C:/Users/vikto/AppData/Local/Temp/codex_offline_suite.py tests/ test_cost_saving_options.py -q -m 'not integration' --tb=short --show-capture=no`. The temporary runner set `CUSTOMS_USE_MOCK_LLM=true`, isolated local repository databases, and blocked non-local network connections before invoking pytest. It is a local verification harness, not a production dependency.

The repository's configured CI Ruff lint/format checks and gradual mypy subset passed locally. The CI regulatory-content fixture built and validated successfully. Independent extraction, workflow and packet-reconciliation reviews found no remaining blocker after regression fixes. GitHub CI results and the merge record are recorded on the release PR.

PR review follow-up corrected three additional edge cases before merge: package source selections now propagate to goods only through unique source-row/observation links; selected image-only recovery documents survive extraction and reconciliation as unverified evidence; later chunk-provider failures retain successful earlier evidence and explicitly mark unchecked chunks. Each issue has a failing-before/passing-after regression. Focused offline runs passed: 33 package/workflow tests, 74 extraction-editor tests, 24 packet/recovery tests and 94 reconciliation tests (these subsets overlap). An independent review of all three fixes found no remaining blocker.

Detailed reports retain exact commands, regression results and whether a check used mocked services or an authorized live call:

- [Mistral/Luna integration verification](mistral_luna_batch_fix_verification_2026-09-24.md)
- [Packet discrepancy corrections](packet_discrepancy_fixes_2026-09-24.md)
- [Dispute-only workflow and editable failed drafts](packet_dispute_only_followup_2026-09-24.md)
- [Declaration/XML prefill, Diffs persistence and automatic TARIC startup](declaration_prefill_and_diff_save_fixes_2026-09-24.md)

Use synthetic fixtures and mocked providers for regression tests. The reports' read-only saved-packet replays reuse cached evidence without writing customer packets or repeating OCR. The original generic calculation exception was not conclusively attributed; the later missing-TARIC startup defect was reproduced and fixed separately. Neither offline tests nor earlier bounded live checks establish universal extraction accuracy, a current applicable duty rate, or production profile approval. Release-wide test/CI results belong to the final PR verification record.

Restart the application/workers to load these changes, then reopen saved packets. Deterministic review, display and XML prefill fixes use existing cached evidence. Testing a new extraction interpretation requires explicit reanalysis and may incur provider calls.
