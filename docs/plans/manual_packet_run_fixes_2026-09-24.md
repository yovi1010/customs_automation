# Local nine-document packet: diagnosis and fixes

## Evidence from the failed manual run

Log: `logs/customs_assistant_20260924_120853.log`.

- Mistral OCR calls succeeded. Saved layout artifacts identify both requested and returned model as `mistral-ocr-latest`.
- Triage used Luna, but structured extraction used `OpenAIProvider:gpt-5-mini`. The job was pinned to `legacy`, not `mistral_luna_v1`.
- Reconciliation ran from 12:14:04 to 12:16:11 local time, then hit the legacy deadline.
- Backend triage recognized both invoices as commercial invoices, the packing list as a packing list, and the movement certificate as A.TR. Several screenshot labels therefore disagree with backend recognition. The old browser cookie was not captured before manual correction; the origin of every incorrect label cannot be established retrospectively.

## Changes

1. `app/pages/batch_flow/routes.py`: durable reviewer choices still win; fresh triage now replaces stale automatic cookie suggestions. Cookie suggestions are only a fallback when fresh triage is unavailable. All mapping remains keyed by immutable upload ID.
2. `app/main.py`: a supporting commercial invoice retains its actual document type. Only its role becomes supporting valuation. Selecting one primary invoice no longer converts every other commercial invoice into a service invoice.
3. `app/main.py`: confirmation identity includes the complete extraction-profile digest. A changed profile creates a distinct attempt rather than reusing a legacy-pinned job; existing job history is preserved.
4. Local ignored `.env`: `CUSTOMS_EXTRACTION_PROFILE=mistral_luna_v1`. This persists across normal local launches. The production default and promotion evidence requirements remain unchanged.
5. `app/main.py`: invoice building creates a reviewed-goods projection only when goods rows were explicitly confirmed. Document-type confirmation also creates a durable review draft; it must not be mistaken for goods-row approval. Explicit goods-row projections still undergo the existing strict validation.
6. `app/main.py`: post-extraction type corrections now address each logical document by its exact segment filename and page-scoped OCR. Passing a multi-document upload's parent filename was ambiguous and left the old types unchanged, causing repeated re-extraction on Continue. `tests/test_scan_type_reextract.py` covers both segmented and single-document uploads and the corrected secondary-invoice behavior.

## Live verification

The existing nine-file packet was reused with `commercial_invoice.pdf` still primary. No additional packet was uploaded. OCR artifacts were restored from cache without another Mistral request. `e_faktura.pdf` accepted the commercial-invoice selection and retained it after reload.

The first corrected attempt was pinned to `mistral_luna_v1`. Every completed OpenAI call used the Luna model hash `9a7e60cd1c7b`, through `/v1/responses`; no GPT-5-mini call was observed. Extraction/validation reached invoice build in about 98 seconds. This exposed the type-confirmation versus goods-row-confirmation bug described above, which was reproduced offline before fixing.

The next run completed packet finalization at 12:39:37 local time, approximately 96 seconds after processing started. Job `7450b693-21c4-5248-b15b-1702940e7c3a` reached `awaiting_review`, with finalization `complete` and no job error. Its log is `logs/customs_assistant_20260924_123707.log`. This run exposed the subsequent segment-targeting navigation bug, fixed separately above. OCR reuse is verified; structured extraction was not entirely reused after re-triage, so this is not a zero-call retry benchmark.

After the segment fix, the existing completed job was resumed without a new full packet extraction. The two manually selected `other` uploads were successfully reclassified across all four retained page segments. Continue then opened Diffs. For this local verification, the cited primary-invoice seller and net-weight values were selected; the browser reached **"Чернова на митническа декларация"** at approximately 12:50, with `#flow-draft-body` present. Declaration approval, calculation approval and XML export were not performed. The application remains running locally on port 5001.

Remaining observed limitations: those four segment corrections took about three minutes because the correction path makes sequential extraction/editor/verification calls. The Diffs screen also presented seller-name formatting and `22.500,00 KGS` versus `22.500 KG` as differences. These are follow-up performance and normalization work, not resolved by the timeout/profile fix. The exact original source of all Image 1 labels remains uncertain; the stale-suggestion precedence defect is independently reproduced and fixed.

## Offline verification

Runner blocks outbound sockets, sets `CUSTOMS_USE_MOCK_LLM=true`, and uses temporary job/file databases:

```powershell
.venv/Scripts/python.exe C:/Users/vikto/Desktop/Taric/Other/evaluation_reports/fixes_2026-09-24/offline_pytest.py tests/test_scan_manual_run_regressions.py tests/test_batch_flow_screens.py tests/test_flow_calculation_handoff.py tests/test_real_packet_audit_regressions.py tests/test_live_batch_003_durable_finalization.py tests/test_live_batch_009_primary_gate_ocr_queue.py tests/test_review_draft_projection_non_table.py tests/test_primary_invoice_candidate_generation.py tests/test_scan_type_reextract.py tests/test_extraction_profile_trace_isolation.py -q
```

Result: **281 passed**. New regressions were first run against the faulty implementation: three initial failures, followed by separate failing projection and segmentation regressions. All now pass. `tests/test_batch_flow_screens.py` was updated to represent a reviewer override using durable review state.

Additional provider/cache/persistence subset:

```powershell
.venv/Scripts/python.exe C:/Users/vikto/Desktop/Taric/Other/evaluation_reports/fixes_2026-09-24/offline_pytest.py tests/test_packet_extraction_concurrency.py tests/test_openai_luna_provider_contract.py tests/test_extraction_profile_activation.py tests/test_primary_invoice_candidate_generation.py tests/test_batch_job_persistence.py -q
```

Result: **81 passed** (overlaps the larger subset; do not sum as unique tests).

## Limits

This verifies the reported local packet, not the 50-sample production activation gate. Reusing OCR is not a fresh-upload latency benchmark. Retained human-review warnings and customs decision quality require their own acceptance checks. No raw customer documents or secrets were added to the repository. Existing uncommitted changes were preserved; no commit or branch was created.
