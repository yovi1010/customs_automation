# SET_3 Manual Batch Regression Fixture

This fixture captures the downstream boundary from `set3_manual_audit_pack.json`
without storing source PDFs or requiring OCR/LLM calls.

Known-bad audit output exported three declaration lines: the real product
`PVC INOVYN 267RD`, plus spurious `NET` and `GROSS` weight rows. The bad rows
also treated `KGS` as a value currency and exported incomplete customs values as
`0.0 EUR`.

Expected outcome: one declaration goods line for `PVC INOVYN 267RD`; weight
labels are evidence only, mass units are never monetary currencies, and an
incomplete customs value remains null.
