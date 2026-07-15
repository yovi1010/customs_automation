# Backlog index

Backlog documents are GitHub-ready planning artifacts. Their presence in this
directory does not mean the issues have been filed or implemented.

| Backlog | Scope | Ticket count | Repository status |
|---|---|---:|---|
| [Declaration-grade BATCH reliability](batch_declaration_grade_reliability_epic.md) | Original evidence, review, snapshot, orchestration, domain, and BG415A foundation | 16 primary tickets | BATCH-R2-001 through BATCH-R2-016 have matching merged implementations on `master`; later hardening also exists |
| [SET_8 extraction accuracy epic](set8_extraction_accuracy_epic.md) | The 10 live SET_8 defects, preserving 2 Critical, 6 High, and 2 Medium severities | 10 defect tickets | Proposed after the 2026-07-15 live desktop run |
| [LLM-assisted extraction accuracy flow](llm_extraction_accuracy_flow_tickets.md) | Measurement, contracts, evidence packing, candidate generation/fusion, deterministic gates, repair, review, downstream handoff, evaluation, and rollout | 12 flow tickets | Proposed; extends the existing BATCH-R2 implementation |

The extraction-flow backlog also contains a privacy-safe acceptance matrix for
the six locally inspected commercial-invoice shapes from SET_1, SET_3, SET_6,
SET_7, SET_10, and SET_11. Raw customer documents and values remain outside Git;
implementation tests use structurally equivalent synthetic fixtures.

## Recommended next sequence

1. Start with EXTRACT-001 so every later live failure has a stage/reason trace.
2. Freeze EXTRACT-002 contracts before parallel implementation begins.
3. Complete EXTRACT-003 through EXTRACT-007 and close SET8-001 against the normal
   desktop path.
4. Correct document routing, supporting evidence, and reviewer approval through
   SET8-002 through SET8-006 and EXTRACT-008/009.
5. Complete the approved-snapshot handoff and SET8-008 TARIC/duty path.
6. Run the protected evaluation and shadow rollout gates last.

SET8-007, SET8-009, and SET8-010 are independent defects and may be completed in
parallel without changing the extraction contracts.

## Ticket creation policy

- File the epic first, then create child issues using the stable IDs and exact
  issue bodies in the linked documents.
- Preserve dependencies and priorities when assigning GitHub issue numbers.
- Do not paste raw SET_8 documents, OCR, screenshots, company data, addresses, or
  commercial payloads into GitHub issues.
- Attach only synthetic/redacted fixtures and PII-safe metrics.
- Do not describe a ticket as complete until its targeted tests and stated manual
  QA pass.
