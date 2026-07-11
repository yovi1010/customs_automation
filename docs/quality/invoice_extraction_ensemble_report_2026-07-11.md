# Invoice extraction ensemble report — 2026-07-11

Ticket: `BATCH-R2-006`

The committed synthetic acceptance suite proves that partial structured output
does not stop later applicable strategies, all strategy attempts and skips are
recorded, duplicate candidates retain merge diagnostics, strategy exceptions
preserve other evidence, and missing/unreconciled rows become explicit states.

Production/held-out before-and-after precision and recall remain `not_checked`.
The v1 corpus does not yet contain an approved, sufficiently sampled set of
runtime invoice predictions. A live accuracy claim must use BATCH-R2-002's
protected evaluation and promotion gates.

States are:

- `complete`: candidates exist and completeness invariants pass;
- `partial_needs_recovery`: candidates survive but a strategy or explicit
  invoice-total invariant remains unresolved;
- `ambiguous_needs_review`: multiple plausible row projections require review;
- `blocked`: no defensible invoice row was extracted.

No state permits inventing a missing row. Gaps remain reviewer-visible.
