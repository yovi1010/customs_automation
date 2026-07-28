# Codex Tasking Guardrails

Use these rules for future Codex implementation tickets on the customs packet
workflow. The goal is a small, auditable patch that maintainers can validate
without live OCR, live LLM, or live TARIC calls unless a manual verification is
explicitly requested.

## Scope Rules

- Keep PRs small and ticket-scoped. Avoid drive-by refactors.
- Read the ticket and the listed modules before editing.
- Preserve the human-in-the-loop workflow. Do not present AI output as final
  legal advice or autonomous customs filing.
- Do not change provider configuration, provider defaults, API keys, secrets,
  or production credentials unless the ticket explicitly requires it.
- Do not add new external services or live API calls to unit tests.

## Data Handling Rules

- Do not commit raw packet PDFs, raw OCR text, customer documents, prompts, or
  raw LLM responses.
- Use synthetic or anonymized fixtures. Fixture manifests may point to local
  raw document paths through environment variables, but those files must remain
  outside the repository.
- Default logs must remain metadata-only. If a task touches logging, include a
  privacy test that proves raw document snippets are absent.
- Golden snapshots must be sanitized declaration outputs, not document dumps.
- Workflow snapshot sections may contain only stage/action enum values, stable
  reason codes, counts, domain statuses, BG415A readiness category, line IDs,
  TARIC/origin codes, nullable duty/value primitives, currency, and cell
  states. They must not add OCR, evidence snippets, prompts, names, addresses,
  or invoice amounts outside the existing declaration-value contract.

## Golden Snapshot Rules

- Update `tests/fixtures/packets/SET_*/expected_snapshot.json` only when the
  behavior change is intentional.
- Explain each snapshot update in the PR or final Codex response with a
  before/after packet summary.
- Snapshot failures should show compact diffs. Do not attach raw documents or
  copied OCR pages to explain a failure.
- When workflow behavior changes, cover the clean path, supporting OCR
  warning, origin and valuation cross-domain gates, isolated unsafe line,
  missing declaration metadata, and material-edit/BG415A staleness in the
  existing packet-regression test module.

## Required Test Matrix

Use `docs/packet_acceptance_matrix.md` to choose the smallest sufficient test
set. Every implementation ticket should include:

- Targeted unit tests for functions or adapters changed by the ticket.
- Stage-level integration tests when OCR, triage, validation, declaration-line,
  classification, valuation, origin, or duty behavior changes.
- Packet snapshots for SET_5 through SET_9 when central packet workflow behavior
  changes.
- Privacy/logging tests when prompts, OCR, snippets, telemetry, or logs change.

## Offline Commands

Run targeted tests first:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/<target_test_file>.py -q
```

Run the packet snapshots without live providers:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/regression/test_packet_regression.py -m packet_regression -q
```

Run all five packet fixtures through the summary script:

```bash
CUSTOMS_USE_MOCK_LLM=true python tools/run_live_packet_regression.py
```

## Live Verification

Live verification is manual and opt-in. Raw document paths are never stored in
fixture manifests. Supply a content-addressed `packet_live_map.v1` JSON file per
packet from a directory outside the Git worktree. The map must contain absolute
paths and SHA-256 hashes for every manifest file ID.

The external map shape is:

```json
{
  "schema_version": "packet_live_map.v1",
  "packet_id": "SET_5",
  "corpus_version": "approved-redacted-v1",
  "population": "approved_redacted_live",
  "ocr_cost_per_page_usd": "0.001",
  "documents": [
    {
      "file_id": 1,
      "path": "C:/secure/customs-packets/SET_5.pdf",
      "sha256": "<64 lowercase hex characters>"
    }
  ]
}
```

For shadow runs, use `authorized_private_pilot` as the population. The
multi-packet tool expects each map to be named `<PACKET_ID>.json`.

Use `shadow-live` for authorized private pilot packets. It exercises runtime
OCR, triage, verification, classification, origin, valuation, and TARIC stages,
but its results cannot promote a release:

```bash
LIVE_LLM_REGRESSION=1 python tools/run_live_packet_regression.py \
  --mode shadow-live --raw-map-dir C:/secure/customs-live-maps
```

Use `protected-live` only with an approved, redacted corpus. Every map must use
the `approved_redacted_live` population and declare the OCR cost per page:

```bash
LIVE_LLM_REGRESSION=1 python tools/run_live_packet_regression.py \
  --mode protected-live --raw-map-dir C:/secure/customs-live-maps \
  --report-output-dir C:/secure/customs-live-reports
```

Live modes fail if any required stage is replayed. They emit only PII-safe stage
telemetry and aggregate quality metrics. Adapter invocations are recorded only
at actual runtime boundaries; provider call counts declare whether they were
measured at the provider or high-level adapter boundary. The promotion gate
requires stable source/content line recall, Decimal money/currency equality,
exact TARIC code, retrieved and exact duty rate, material origin agreement,
valuation reconciliation, and UI/backend agreement, with no critical silent
errors. Full snapshots, comparison diffs, raw maps, screenshots, and reports
must remain outside Git. Do not run live verification in default CI or ordinary
unit tests. `--live` remains only as a deprecated alias for
`--mode protected-live`.

## Final Response Checklist

Every Codex completion must include:

- Files changed.
- Behavior before and after.
- Tests added or updated.
- Exact commands run and command results.
- Packet regression output for affected SETs.
- Known limitations.
- Confirmation that no raw document text was committed.
