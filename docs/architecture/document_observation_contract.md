# Document observation and exact-number contract

Schema versions: `document_observation.v1` and `exact_customs_number.v1`.

An observation is an immutable machine record tied to a content-addressed OCR
artifact. Its identity includes exact document/page/table/cell/token and
character-span provenance, normalized geometry, extractor/version/config, raw
and normalized values, derivation, and supersession. Reviewer corrections are
separate promoted facts and may not overwrite observations.

Public facts and reviewed rows cite stable observation IDs. Promotion rejects
citations that are absent from the packet. Deterministic JSON ordering and
SHA-256 identity make replay and audit comparison independent of insertion
order.

Exact customs numbers retain the raw token, locale decision, canonical decimal
string, `Decimal`, scale, currency, ambiguity, mismatch, and explicit rounding
state. Ambiguous tokens are review-required rather than guessed.

Legacy payload migration

- Existing binary-float inputs remain accepted at compatibility boundaries.
- Loading a float populates the corresponding exact contract. Explicit bulk
  migration emits a generic, non-sensitive warning; the numeric value is never
  included in it.
- New code should populate exact contracts directly from source tokens.
- Compatibility float fields are deprecated and must not be used for new
  monetary calculations or persisted public/export contracts.
