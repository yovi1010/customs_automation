# Packet Regression Fixtures

These packet fixtures are synthetic, sanitized OCR/triage snapshots for the
packet regression harness. They do not contain raw customer PDFs or raw customer
document text.

`manifest.json` may point to local raw document paths through `local_path` or
`local_path_env` for gated live-provider experiments, but those files are not
committed. The committed `expected_snapshot.json` files contain only sanitized
workflow outputs.
