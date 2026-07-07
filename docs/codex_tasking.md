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

## Golden Snapshot Rules

- Update `tests/fixtures/packets/SET_*/expected_snapshot.json` only when the
  behavior change is intentional.
- Explain each snapshot update in the PR or final Codex response with a
  before/after packet summary.
- Snapshot failures should show compact diffs. Do not attach raw documents or
  copied OCR pages to explain a failure.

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

Live verification is manual and opt-in. It requires local raw packet paths in
the fixture manifests plus an explicit environment gate:

```bash
LIVE_LLM_REGRESSION=1 python tools/run_live_packet_regression.py --live
```

Do not run live verification in default CI or ordinary unit tests.

## Final Response Checklist

Every Codex completion must include:

- Files changed.
- Behavior before and after.
- Tests added or updated.
- Exact commands run and command results.
- Packet regression output for affected SETs.
- Known limitations.
- Confirmation that no raw document text was committed.
