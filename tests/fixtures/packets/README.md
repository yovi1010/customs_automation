# Packet Regression Fixtures

These packet fixtures are synthetic, sanitized OCR/triage snapshots for the
packet regression harness. They do not contain raw customer PDFs or raw customer
document text.

`manifest.json` may point to local raw document paths through `local_path` or
`local_path_env` for gated live-provider experiments, but those files are not
committed. The committed `expected_snapshot.json` files contain only sanitized
workflow outputs.

## Fixture Format

Each packet directory contains:

- `manifest.json`: sanitized replay inputs for the offline fixture runner.
- `expected_snapshot.json`: stable sanitized workflow output used for comparison.

`manifest.json` uses this top-level shape:

- `packet_id`: stable packet identifier, usually matching the directory name.
- `schema_version`: fixture schema version. Current value is `1`.
- `origin_config`: optional form-style origin settings replayed into the batch
  workflow.
- `documents`: uploaded packet documents with saved OCR text, page metadata,
  document-triage groups, and reviewer-confirmed review fields.
- `classifications`: offline classification replay decisions keyed by product
  description text.
- `valuations`: offline valuation replay decisions keyed by product description
  text.
- `taric`: optional offline TARIC duty/risk replay rows keyed by TARIC code and
  origin country.
- `expected_snapshot`: expected output filename. Defaults to
  `expected_snapshot.json`.
- `local_raw_document_note`, `local_path`, and `local_path_env`: optional local
  pointers for gated maintainer-only experiments. Do not commit those raw files.

Document entries contain:

- `file_id`, `filename`, `mime_type`, and `is_primary`: uploaded-file metadata.
- `pages`: one row per saved OCR page, with `page_number`, sanitized `text`,
  OCR `source`, `quality_score`, and `preprocessing_actions`.
- `triage_groups`: expected document role segmentation, including
  `document_type`, `role`, `page_range`, `confidence`, review flag, rationale,
  and safe evidence snippets.
- `review_fields`: saved reviewer confirmations for page-segment document type,
  role, primary invoice, and other packet review fields.

Replay entries must be deterministic and offline:

- `classifications[].match` and `valuations[].match` select the replay response
  by substring match against a normalized declaration-line description.
- Classification replay rows provide the selected TARIC candidate, description,
  confidence, reasoning, and optional alternatives.
- Valuation replay rows provide transaction value, currency, customs value,
  duty fields, notes, missing information, and review/finality state.
- TARIC replay rows provide a saved duty/risk response. Missing rows must not
  trigger live TARIC calls in tests.

## Running and Comparing

Run all packet snapshots without live providers:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/regression/test_packet_regression.py -m packet_regression -q
```

Run one fixture and print a stable comparison report:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m tests.regression.packet_runner tests/fixtures/packets/SET_6 --comparison-report
```

The comparison report includes deterministic `added_paths`, `removed_paths`,
`changed_paths`, and a compact unified diff. It does not update snapshots.

## Safety Rules

- Use synthetic or approved sanitized OCR/table text only.
- Do not commit raw PDFs, screenshots, customer names, addresses, invoice
  identifiers, or commercially sensitive values.
- Keep evidence snippets minimal and safe.
- Do not update `expected_snapshot.json` just to hide a regression. Snapshot
  updates require a scoped behavior change and an explanation in the PR.
- If a packet exposes downstream extraction, classification, valuation, origin,
  or TARIC defects outside the active ticket, file or document a follow-up
  instead of expanding the fixture patch.
