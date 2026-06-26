# SET_4 e-Fatura Batch Regression Fixture

This fixture captures the SET_4 downstream failure where a partial e-Fatura row
`RD , %` replaced the real PVC goods line. It also includes the reviewed
commercial-invoice OCR snippet from the final HTTP review submission so tests
can exercise deterministic extraction and normalization without live OCR.

Expected outcome: one declaration goods line for `PVC INOVYN 267RD`; partial row
fragments, certification footer text, and weight labels do not become
declaration lines.
