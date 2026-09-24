# BATCH performance and correctness fixes — verification

Date: 24 September 2026

## Outcome

The original packet-finalization timeout has been resolved in the local SET_8 browser run. The existing upload → analysis → differences → draft workflow reaches both the customs draft and full BG415A declaration screen. Real Mistral OCR and OpenAI GPT-6 Luna were used. `COMMERCIAL INVOICE.pdf` was explicitly selected as the main invoice and that selection survived retries and application restarts.

This is **successful navigation and provisional calculation, not a clean extraction acceptance or production release**. Two goods rows appear in the draft; tariff/origin suggestions and indicative valuation are available. Source/evidence warnings remain. No declaration was approved, signed, filed, or represented as legally complete. The production extraction-profile activation gate remains unchanged.

## Changes implemented

### Performance and recovery

- Removed repeated entity extraction from the OCR preview path.
- Extract documents concurrently, with a bounded limit of three, stable output ordering, per-document timeouts, and isolated extraction agents.
- Added durable extraction stages scoped to the job, owner, document inputs, extraction profile, model, and relevant settings. Successful matching inputs are reusable; failed provider outputs are not reusable successes.
- Bound finalization timeout to the actual number of document-processing waves. Increasing the timeout is accompanied by concurrency and cache fixes, rather than being the sole remedy.
- Preserve completed document work and display recoverable failure state. Restored persisted scan results after restart, and saved retry state before starting background work.
- Pin the requested extraction profile at the browser workflow entry point. Rebinding an OCR review draft requires the same uploaded-file hash and retains the previous draft reference.

### Provider and extraction correctness

- Forward strict structured-output calls through the existing logging/provider wrapper.
- Use Luna Responses JSON mode for legacy JSON requests; validate refusal, incomplete, and empty responses.
- Normalize strict JSON schemas for the provider's supported subset, including defaults and unsupported regular-expression constructs.
- Bind invoice candidate responses to the supplied observation/region inventory. Require printed numeric strings and supplied row excerpts rather than invented identifiers or paraphrased evidence.
- Preserve ordinary source labels and the response contract for non-Luna layout extraction.
- Prevent a missing value in one extraction chunk from negating a positive observation in another. Equivalent confirm/replace editor proposals agree.
- Correct Mistral geometry and confidence mapping, invalidate older incomplete layout cache versions, and retain native-text pages in mixed native/scanned PDFs.
- Keep Luna configuration at BATCH boundaries instead of changing the shared chat classifier.
- Adapt chapter retrieval to a JSON object with a `chapters` array, retaining older array-response compatibility. Small responses do not consume their entire token budget on reasoning.

### Review, provenance, and draft behavior

- Recompute packet consistency from current reviewed facts; invalidate stale semantic results when evidence changes.
- Preserve material severity when merging repeated issues. Detect country conflicts even when party names match, and preserve package-composition discrepancies despite equal totals.
- Suppress narrowly identified vessel-caption and container-detail false positives without discarding their source evidence.
- Preserve source regions, cells, observations, and page references through declaration-line normalization and UI aliases.
- Make origin recommendations/conflicts visible in the draft.
- Fix source preview links for provisional draft rows; the observed invoice link opens the original PDF page.
- Add an explicitly provisional calculation action. Results are stored separately from approval/export handoff and are invalidated by evidence, snapshot, regulatory-context, or model-setting changes. Existing integrity checks still apply.
- Support reviewed route origin/destination in snapshot projection. The live run exposed an unsupported-field failure when a later reviewer action projected previously stored route values; this was reproduced, fixed, and retested.

## Browser verification

Only the supplied SET_8 packet was used. Its archive was extracted outside the repository; 17 PDFs were uploaded. Some PDFs produce multiple logical document segments. The same packet was retried while fixing live integration defects; this was not a single-call or single-pass cost benchmark. Small synthetic provider-schema/chapter probes were also used. No second customer packet was tested.

| Step | Observed result |
| --- | --- |
| Upload and primary invoice | Files retained; commercial invoice explicitly selected |
| OCR and classification | Real provider processing completed; progress survived restart |
| Finalization | Completed rather than displaying the original timeout |
| Differences | One remaining package-total choice; invoice and packing-list supported total selected for the draft |
| Draft | Two goods rows visible; review warnings retained |
| Provisional calculation | Completed with real Luna tariff suggestions, origin evidence, and indicative valuation |
| Evidence | Invoice source link returned the original PDF page; whole-page fallback used where precise geometry could not be resolved |
| Export dialog | Clearly identified as an unsigned, incomplete local XML draft |
| Full declaration | BG415A form opened; missing mandatory fields explicitly counted |

Measured examples from local logs:

- Packet finalization: approximately **123 seconds** in one completed run (excluding preceding upload/OCR/triage).
- Final successful provisional calculation: approximately **83 seconds**, from 10:48:29 to 10:49:52 local time.
- These are stage timings, not a full cold-start packet SLA. Cached retries still incurred some triage work when input metadata changed. There is no defensible before/after percentage or exact total API cost from this run.

The final successful calculation used the chapter fallback because the legacy array prompt conflicted with JSON-object mode. That contract was subsequently fixed, covered by offline tests, and verified with one successful live synthetic chapter request. The application was restarted with the final code; the whole packet was not unnecessarily reprocessed for that isolated change.

## Remaining acceptance gaps

1. **Extraction coverage still requires review.** Luna's candidate pass did not independently recover both goods rows reliably; the final two-row draft also uses existing baseline extraction. Merged table cells, row-role evidence, and exact numeric provenance remain weaknesses. Candidate/table identity alignment needs further corpus-level validation. This run does not establish complete Luna-only extraction.
2. **Source highlighting is not uniformly precise.** Some legacy HTML-table identities differ from provider table identities. The tested source action opens the correct page with an honest whole-page fallback rather than a fabricated box.
3. **Evidence and package-row warnings remain.** Reaching the draft does not clear those warnings or create an approval. Full declaration data also lacks required reviewer-supplied fields; the observed full form reported 26 missing mandatory fields.
4. **Duty rates are not certified by this run.** The local runtime reports unavailable/degraded regulatory/schema capabilities. Indicative valuation and tariff suggestions are not confirmation of a current applicable duty rate or export conformance.
5. **Production activation is still gated.** The 50-sample evaluation gate is unmet. `mistral_luna_v1` was enabled only for this local test process, not activated for general production use.

These gaps mean the broader request to make everything error-free is **not fully satisfied**. The timeout, provider-contract, retry-state, correction-handoff, and navigation defects addressed here are fixed, but the packet must not be promoted to an approved declaration on that basis.

## Validation commands

The offline runner sets `CUSTOMS_USE_MOCK_LLM=true`, assigns isolated temporary job/file databases, and blocks outbound network connections. Unit tests therefore do not call live providers. Isolating the databases also eliminated misleading test delays caused by retention checks reading a large existing local database.

Run from the repository root in PowerShell:

```powershell
.venv/Scripts/python.exe C:/Users/vikto/Desktop/Taric/Other/evaluation_reports/fixes_2026-09-24/offline_pytest.py tests/test_primary_invoice_candidate_generation.py tests/test_openai_luna_provider_contract.py tests/test_packet_extraction_concurrency.py tests/test_draft_source_citations.py tests/test_review_extraction_regressions.py tests/test_review_workflow_regressions.py tests/test_packet_issue_materiality.py tests/test_packet_consistency_review.py tests/test_provisional_decision_calculation.py tests/test_mixed_ocr_retry_regressions.py tests/test_batch_flow_screens.py tests/test_batch_decision_pipeline.py tests/test_flow_calculation_handoff.py tests/test_set8_lossless_batch_vertical.py tests/test_document_review_corrections.py tests/test_classification_attribute_schema.py tests/test_classifier.py -q
git -c core.safecrlf=false diff --check
```

The route-projection and chapter-object regression tests were first run failing, then passed after their fixes. Final combined result: **385 passed, 1 skipped in 13.32 seconds**; `git diff --check` passed. Output is recorded in `handoff_regressions.txt` in the external verification directory. Earlier interrupted diagnostic runs are not counted as passing suites.

## Implementation surfaces

Existing files changed in this work include:

- `app/main.py`, `app/locales/{en,bg}.json`
- `app/pages/batch_flow/{routes,scan,diffs,draft}.py`
- `app/routes/{batch_flow_resolution,batch_review_surface}.py`
- `src/customs_assistant/core/{config,llm_providers}.py`
- `src/customs_assistant/classification/{classifier,context}.py`
- `src/customs_assistant/batch/{models,processor,ocr,ocr_artifacts,mistral_ocr_client,decision_pipeline,declaration_classification,declaration_origin,declaration_lines}.py`
- `src/customs_assistant/batch/document_intelligence/{models,conflicts,extraction_candidates,extraction_editor,packet_comparison,packet_consistency,structured_extraction,triage,review_corrections}.py`
- `src/customs_assistant/batch/document_intelligence/reconciler/coordinator.py`
- Relevant provider, invoice-candidate, source-citation, classification, flow-screen, and calculation-handoff tests.

New runtime modules:

- `src/customs_assistant/batch/document_intelligence/packet_extraction.py`
- `src/customs_assistant/batch/provisional_decision.py`

New focused regression files:

- `tests/test_packet_extraction_concurrency.py`
- `tests/test_review_extraction_regressions.py`
- `tests/test_review_workflow_regressions.py`
- `tests/test_provisional_decision_calculation.py`
- `tests/test_mixed_ocr_retry_regressions.py`

The working tree already contained substantial implementation changes before this task. Those were preserved. No branch, commit, push, or PR was created. Repository configuration hides untracked files in ordinary `git status`; developers must include the new runtime and test modules when preparing a commit.

Private logs, test output, input-file copies, and the isolated live job database remain outside the repository under `C:/Users/vikto/Desktop/Taric/Other/evaluation_reports/fixes_2026-09-24/`. Do not commit those customer-data artifacts. This report intentionally omits commercial document contents.
