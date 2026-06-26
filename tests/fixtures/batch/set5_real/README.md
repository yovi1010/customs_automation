# SET_5 Real Batch Regression Fixture

This fixture captures the SET_5 downstream failure from
`set5_real_audit_pack_171df9c3.json` without storing source PDFs or requiring
OCR/LLM calls.

Known-bad audit output exported the real product `PVC INOVYN 267RC`, a
certification footer as a second goods line, and spurious `NET`/`GROSS` weight
rows with `KGS` as a value currency.

Expected outcome: one declaration goods line for `PVC INOVYN 267RC`; footer text
and weight labels are not declaration goods, mass units are never monetary
currencies, and incomplete customs value remains null.
