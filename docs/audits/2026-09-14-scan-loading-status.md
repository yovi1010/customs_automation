# Scan loading-status correction

The screenshot shows OCR completed for 3 of 10 files while processing is still active. The evidence-status caption introduced in the preceding change was rendered as soon as a row reached OCR `done`, before packet extraction had finished. This made an expected intermediate state look like a failed or unverified result.

Changes:
- app/pages/batch_flow/scan.py: hide evidence assessments and extraction retry controls during OCR, type confirmation, finalization, decision processing and explicit re-extraction. Keep document preview/type controls and existing loading indicators.
- app/pages/batch_flow/ui.py: keep the final evidence caption inside its document item, with aligned padding and consistent separators.
- tests/test_supporting_document_scan.py: five regressions for the intermediate states; all five failed before the fix.

Validation uses CUSTOMS_USE_MOCK_LLM=true and isolated temporary job/file repositories:

```powershell
python -m pytest tests/test_supporting_document_scan.py tests/test_batch_flow_screens.py -q -k "scan or supported_document or other_has or explicit_retry or reextraction_archives" --tb=short
```

The pasted traceback is Starlette ClientDisconnect while consuming a multipart request body before route handling. It does not identify the endpoint or the reason the client disconnected. The subsequent log entries show processing continued. No server exception handler or upload behavior was changed: the supplied excerpt is insufficient to attribute the disconnect to a particular application action. No customer packet was reprocessed.

Result: 138 passed, 87 deselected (outside the scan-focused selection). Scoped git diff --check passed.
