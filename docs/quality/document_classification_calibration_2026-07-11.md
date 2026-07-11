# Document classification calibration report — 2026-07-11

Ticket: `BATCH-R2-005`  
Corpus contract: `packet_corpus.v1`

## Promotion status

Family-level before/after production metrics are `not_checked`. The committed
v1 corpus defines expected families and boundaries but does not yet contain
approved live-provider page predictions with sufficient per-family sample
sizes. Reporting synthetic unit-test outcomes as production accuracy would be
misleading.

Threshold promotion is therefore fail-closed: an under-sampled family or a
family below its required auto-accept precision raises a validation error.
Promotion must use the protected evaluation path from BATCH-R2-002 with an
approved/redacted held-out corpus. Until then, existing deterministic defaults
remain active and explicit family overrides are review-gated.

## Implemented measurement contract

- Equal-width reliability bins expose count, mean confidence, and accuracy.
- Expected calibration error is weighted by each bin's observation count.
- Page decisions expose stable top-k candidates, the applied family threshold,
  candidate margin, and explicit abstention.
- Every source page remains assigned exactly once to a logical segment or an
  unresolved `unknown` review bucket.
- Physical filename identity remains separate from deterministic logical
  segment identity.

## Local acceptance evidence

The targeted classifier, calibration, bundled-PDF, family-scoring, logical
segmentation, and A.TR guardrail suites passed 83 tests with mock providers.
