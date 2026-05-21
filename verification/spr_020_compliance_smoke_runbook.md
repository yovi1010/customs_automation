# SPR-020 Compliance Smoke Runbook

Use `verification/spr_020_compliance_smoke_pack.json` as the source of truth for
local smoke coverage. The pack is intentionally data-driven so new scenarios can
be added without rewriting the test assertions.

## Local Procedure

1. Start the local app and open `/chat` for chat scenarios.
2. Run each `chat` scenario input in order, then download `/chat/export`.
3. Open `/batch` for batch scenarios and create a small local invoice or paste
   the scenario `fixture_lines` into an upload fixture.
4. Complete the review table, open item detail panels, and download CSV and
   Excel exports where the scenario permits export.
5. Record the observed evidence fields listed in `evidence_log_schema` into
   `verification/spr_020_compliance_smoke_results.md` or a dated copy.

## Pass Criteria

- Each product family in the pack is exercised once.
- Both chat and batch flows are exercised.
- Wording, citations, origin warnings, regulatory risks, review gates, exports,
  and lineage are captured across the pack.
- Blocked or manual-review lines are not represented as final declarations.
- Export artifacts preserve source, warning, citation, and lineage references.
