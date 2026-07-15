# LLM-assisted extraction accuracy flow: implementation tickets

This file contains 12 GitHub-ready implementation tickets for the flow defined
in `docs/backlog/set8_extraction_accuracy_epic.md`. It is a planning artifact;
none of these issues is created on GitHub by this document.

## Architecture decision

Extend the existing `DocumentObjectExtractionAgent` and BATCH-R2 evidence,
review, snapshot, and evaluation contracts. Do not add a parallel “invoice
agent,” raw Gemini call, second review state, or direct LLM-to-declaration path.

The model proposes candidates. Deterministic code validates and fuses them. The
reviewer promotes or corrects them. Downstream customs work consumes only the
approved snapshot.

## Shared typed contracts

EXTRACT-001 owns the trace/status names and EXTRACT-002 owns the coverage/result
names and migrations. Implementations must provide the following stable
semantics in existing `document_intelligence/models.py` contracts:

```python
class ExtractionRunStatus(StrEnum):
    NOT_CHECKED = "not_checked"
    COMPLETE = "complete"
    NEEDS_REVIEW = "needs_review"
    BLOCKED = "blocked"
    FAILED = "failed"


class ExtractionStage(StrEnum):
    ELIGIBILITY = "eligibility"
    EVIDENCE_PACK = "evidence_pack"
    GENERATION = "generation"
    PARSE = "parse"
    VALIDATION = "validation"
    FUSION = "fusion"
    REPAIR = "repair"
    PROMOTION = "promotion"


class ExtractionStageEvent(BaseModel):
    sequence: int
    stage: ExtractionStage
    status: ExtractionRunStatus
    reason_codes: list[str]
    started_at: datetime
    completed_at: datetime
    duration_ms: int
    candidate_counts: dict[str, int]


class ExtractionCoverageReport(BaseModel):
    status: ExtractionRunStatus
    line_state: InvoiceLineExtractionState
    invoice_signal_count: int
    source_table_count: int
    source_row_signal_count: int
    candidate_row_count: int
    accepted_row_count: int
    duplicate_candidate_count: int
    header_required_missing: list[str]
    material_field_missing: list[str]
    unresolved_gap_codes: list[str]
    quantity_price_checks_passed: bool | None
    line_total_check_passed: bool | None
    currency_check_passed: bool | None
    source_anchor_check_passed: bool


class ExtractionRunTrace(BaseModel):
    run_id: str
    prior_run_id: str | None
    packet_snapshot_id: str | None
    document_id: str
    segment_id: str | None
    schema_document_type: DocumentType
    schema_role: DocumentRole
    provider: str | None
    model_id: str | None
    prompt_version: str
    extractor_version: str
    input_artifact_ids: list[str]
    input_character_count: int
    input_page_count: int
    truncated: bool
    terminal_status: ExtractionRunStatus
    first_failing_stage: ExtractionStage | None
    events: list[ExtractionStageEvent]
    issue_codes: list[str]
    total_latency_ms: int | None
    repair_attempt_count: int


class ExtractionRepairOperation(BaseModel):
    operation_id: str
    operation: Literal[
        "add_candidate",
        "replace_candidate_value",
        "split_candidate",
        "join_row_fragments",
        "mark_not_found",
    ]
    target_candidate_id: str | None
    field_key: str | None
    proposed_value: str | None
    source_observation_ids: list[str]
    reason_code: str
    confidence: float
```

Rules for these contracts:

- No raw OCR or LLM response is stored in `ExtractionRunTrace`.
- `candidate_counts` uses a fixed allowlist of strategy names.
- `mark_not_found` is explicit; absence is never silently interpreted as empty.
- Repair operations cannot approve, delete authoritative facts, set TARIC codes,
  choose origin treatment, calculate customs value, or write XML.
- Every accepted operation is reapplied to the original candidate set and all
  deterministic validators run again.

Contract ownership is fixed:

| Contract | Owner ticket | Rule |
|---|---|---|
| `ExtractionRunStatus`, `ExtractionStage`, `ExtractionStageEvent`, `ExtractionRunTrace` | EXTRACT-001 | Land first as an additive diagnostic contract. |
| `ExtractionCoverageReport` and extensions to `SchemaExtractionResult`/`InvoiceLineExtractionResult` | EXTRACT-002 | Reuse the EXTRACT-001 run ID and status enum. |
| `ExtractionRepairOperation` | EXTRACT-007 | Do not expose it from production code before targeted repair exists. |

One `ExtractionRunTrace` exists per `(run_id, document_id, segment_id, schema,
extractor_profile_version)`. It contains ordered immutable stage events. The
first event whose status is not `complete` is persisted as
`first_failing_stage`; later fallback/repair events remain visible and cannot
erase it.

`InvoiceLineExtractionState` maps to the run status as follows:

| Line state | Run status |
|---|---|
| `complete` | `complete` |
| `partial_needs_recovery` | `needs_review` |
| `ambiguous_needs_review` | `needs_review` |
| `blocked` | `blocked` |

Run traces and `prior_run_id` are persisted with the versioned extraction
artifact/job provider report. They are not stored only in process memory or log
output.

## Shared decision rules

### Fixture and fake-provider ownership

- The already-committed canonical synthetic packet at
  `tests/fixtures/packets/SET_8/` is the shared prerequisite for every ticket.
  Tickets may add narrowly scoped rows/documents to that fixture in their own
  patch, but must not create competing SET_8 roots. EXTRACT-011 owns final corpus
  validation, baseline regeneration, held-out separation, and promotion of any
  correction-derived fixture.
- Schema-agent response fixtures live under
  `tests/fixtures/extraction_responses/` and contain valid, malformed,
  partial, empty, uncited, and repaired JSON payloads.
- Fake providers implement `BaseLLMProvider.generate()` and record prompt/system/
  JSON-mode metadata without a network call.
- Fake TARIC tests use the existing duty/TARIC provider protocol and record the
  exact regulatory context passed by EXTRACT-010.
- `tests/test_set8_primary_invoice_live_path.py` uses the application route/test
  client path through `_build_review_document_bundle`, review commands, packet
  finalization, and job polling. Direct calls to the extractor alone do not close
  SET8-001.

### Attached commercial-invoice acceptance matrix

The six locally supplied commercial-invoice files from SET_1, SET_3, SET_6,
SET_7, SET_10, and SET_11 were inspected page by page on 2026-07-15. They remain
outside Git and are not copied into fixtures. Synthetic fixtures must change all
party, address, account, reference, and commercial values while preserving the
following structural patterns:

| Local pattern | Material extraction behavior | Owning tickets |
|---|---|---|
| SET_1 | Image-only, tiled one-page scan; one goods row; European decimals; a visually repeated total row that must not become a second item; blank origin, HS, package, and weight fields remain explicitly not found | EXTRACT-003 through -006, -011 |
| SET_3 | Low-contrast image-only scan; invoice and proforma references; facts in a marks block; explicit origin and supplier HS; Incoterm text combined with an A.TR assertion; header/footer address conflict | EXTRACT-003 through -006, -008, -011 |
| SET_6 | Eight-page mixed bundle under one filename; corrupt CID text layer; primary invoice, credit note, correspondence, and damage photos; a linked negative adjustment; numeric/amount-in-words conflict | EXTRACT-003 through -009, -011; SET8-003 |
| SET_7 | Two-page scan-only invoice; five similar goods rows; mixed separator semantics within one table; supplier, producer, and origin countries differ; sparse duplicate template page | EXTRACT-003 through -006, -008, -011 |
| SET_10 | Image-only one-page scan; row-level package, net/gross weight, unit price per mass, origin, and supplier HS evidence | EXTRACT-003 through -006, -008, -011 |
| SET_11 | Corrupt/partial text layer; one goods row; dual invoice references; package/net/gross facts outside the table; no HS present | EXTRACT-003 through -006, -008, -011 |

These observations amend the shared definition of done:

1. A missing, corrupt, CID-only, or commercially empty text layer triggers the
   existing whole-page OCR path. It can never produce a successful empty
   extraction.
2. Page/segment routing happens before schema extraction. An uploaded file may
   contain several legal document types, and supporting pages cannot contribute
   purchased-goods rows unless explicitly linked and promoted.
3. Invoice, proforma, credit-note, transport, container, supplier-HS, and bank
   references retain separate typed fields and source anchors.
4. Total/subtotal/adjustment rows and sparse duplicate pages are excluded from
   goods-row coverage while remaining available for reconciliation.
5. Numeric normalization is field- and unit-aware; one document may use the same
   punctuation with different meanings. Every normalized number retains its raw
   token and printed scale.
6. Amount-in-words disagreements, address disagreements, and arithmetic failures
   create provenance-backed review issues instead of silent precedence rules.
7. Absent package, weight, origin, HS, transport, or valuation facts are explicit
   `not_found` results. Exporter location, Incoterm, A.TR, or a producer address
   cannot fill them by inference.
8. Every extracted header, line, total, adjustment, and not-found decision
   survives persistence with document/segment/page identity, source evidence,
   confidence, method, and review status.

### Material fields and reviewer overrides

`DocumentReviewSchema` is authoritative. Every `ReviewFieldSpec` or line column
with `required=True` or `material=True` must be selected, explicitly not found,
or represented by a blocking/review issue.

| Condition | Reviewer may override? | Required result |
|---|---|---|
| Missing primary-invoice goods row | No “accept missing”; reviewer must add/correct/reject invoice role | `blocked` until line coverage passes |
| Unknown source anchor for a machine candidate | No machine promotion; reviewer may re-enter manually with reason | Manual fact carries actor/revision and no false source citation |
| Quantity × unit price or line-sum mismatch | Reviewer may correct values or record a documented invoice rounding rule | Remains blocked until exact policy check passes |
| Document type/role ambiguity | Yes, explicit reviewer type/role command | Re-run schema extraction and invalidate affected evidence |
| Origin/preference/legal condition | No extraction-layer legal override | Remains a domain reviewer question |
| Low-confidence but source-cited non-material value | Yes | Append-only promotion/override event |

### Exact arithmetic policy

- Parse and calculate with `Decimal`; binary `float` is not permitted.
- Preserve raw token and currency scale.
- Quantity × unit price and sum(lines) are exact at the printed precision. If the
  invoice prints per-line rounding, quantize each line to that currency scale
  before summing and record `invoice_printed_rounding` as the policy.
- A tolerance other than zero is forbidden unless the source document prints a
  rounding adjustment or the reviewer records a typed rounding decision.
- Taxes, freight, discounts, credits, and subtotals participate only when the
  active `ReviewTotalsPolicy` identifies them; they are never inferred from an
  unlabeled amount.

### Evaluation denominators and promotion authority

- Document type/role denominator: every labeled logical document/segment.
- Required/material field denominator: every expected schema key marked required
  or material, including explicit expected-not-found labels.
- Invoice-line recall denominator: every ground-truth source invoice row.
- Invoice-line precision denominator: every promoted candidate invoice row.
- Exact money/currency denominator: every labeled amount/currency pair.
- Auto-accept precision denominator: every packet/document/row the system marks
  ready without a corrective reviewer command.
- Silent critical loss denominator: every expected page, material field, and
  source invoice row; any unreported loss is a failure.

Promotion needs at least 50 documents per supported document family, 200
commercial invoices, 500 invoice rows, and 500 auto-accept decisions across the
protected corpus. Report Wilson 95% confidence intervals for proportions. The
existing point-estimate gates remain binding; the interval is reported and a
lower bound below the prior active profile blocks promotion as a regression.
The product owner, customs-compliance reviewer, and engineering owner must all
approve the redacted promotion report. No single role can approve alone.
Every family activated by the candidate profile must independently have at least
50 held-out documents. A family below that minimum remains on `legacy`; it cannot
borrow sample size from another family or the global aggregate.

For this epic, Tier-1 families are: commercial invoice; packing list; bill of
lading/transport document; Certificate of Origin; insurance evidence;
freight/service/terminal invoice; payment order; health/quality/analysis
certificate; notice of arrival; and dispatch instruction. Until family-specific
calibration is available, auto-routing requires confidence >=0.90 and a margin
>=0.15 over the second candidate. Otherwise the result is `needs_review`.

### Runtime and rollout limits

- New configuration keys: `CUSTOMS_EXTRACTION_PROFILE` (default `legacy`),
  `CUSTOMS_EXTRACTION_SHADOW_ENABLED` (default `false`), and
  `CUSTOMS_EXTRACTION_SHADOW_SAMPLE_PERCENT` (default `10`, range 0-100).
- Profile definitions are versioned application configuration, not environment
  reads in domain logic. The environment keys are parsed only by `core/config.py`.
- Shadow runs execute at most once per `(content_hash, profile_version)` and do
  not retry provider failures.
- Candidate profile p95 latency may not exceed the greater of 15 seconds or 120%
  of the active-profile baseline per document family. Mean provider cost per
  document may not exceed 125% of baseline without explicit product-owner
  approval recorded in the promotion event.
- Rollback sets `CUSTOMS_EXTRACTION_PROFILE` to the recorded prior profile,
  disables shadow, restarts workers, runs the profile smoke test, and confirms
  the new run trace reports the prior version. Keep the prior profile readable
  for at least 90 days after promotion.
- Before EXTRACT-012, all candidate behavior lands under the inactive
  `candidate_r3` profile branch owned by EXTRACT-002. `legacy` remains the only
  active production value. EXTRACT-012 owns shadow activation and promotion.
- The committed comparison baseline is
  `tests/fixtures/packets/baselines/extraction_profile_legacy.json`. EXTRACT-011
  regenerates it only through the protected evaluator with explicit reviewer
  approval. Full-suite skip comparison uses the pre-ticket CI test report
  attached to the epic issue and the candidate CI report; any newly skipped
  non-integration test fails the gate.

## Ticket inventory

| ID | Title | Priority | Effort | Dependencies |
|---|---|---:|---:|---|
| EXTRACT-001 | Add PII-safe extraction run traces and a failure taxonomy | P0 | 2 days | None |
| EXTRACT-002 | Unify extraction result, coverage, and explicit-not-found contracts | P0 | 3 days | EXTRACT-001 |
| EXTRACT-003 | Build a layout-aware, non-silent-truncating evidence pack | P0 | 3 days | EXTRACT-001, -002 |
| EXTRACT-004 | Generate row-complete primary-invoice candidates through the existing agent | P0 | 3 days | EXTRACT-002, -003 |
| EXTRACT-005 | Fuse deterministic, layout, and LLM candidates without false completeness | P0 | 3 days | EXTRACT-002, -004 |
| EXTRACT-006 | Gate extraction on deterministic coverage and reconciliation invariants | P0 | 3 days | EXTRACT-002, -005 |
| EXTRACT-007 | Replace whole-payload repair with targeted, revalidated operations | P0 | 3 days | EXTRACT-004, -006 |
| EXTRACT-008 | Reconcile approved evidence across invoice, shipment, origin, and valuation scopes | P1 | 3 days | EXTRACT-002, -006; SET8-003 |
| EXTRACT-009 | Add reviewer candidate promotion, correction, and audit actions | P0 | 3 days | EXTRACT-006, -007 |
| EXTRACT-010 | Bind downstream domains to the approved extraction snapshot | P0 | 3 days | EXTRACT-008, -009 |
| EXTRACT-011 | Add protected vertical evaluation and correction-to-regression intake | P0 | 3 days | EXTRACT-001 through -010 |
| EXTRACT-012 | Ship behind shadow comparison, promotion gates, and instant rollback | P1 | 2 days | EXTRACT-011 |

Estimated total: 34 engineering days if executed sequentially. Several test
fixture and UI tasks can run in parallel after EXTRACT-002 freezes the contracts.

---

## EXTRACT-001: Add PII-safe extraction run traces and a failure taxonomy

### Context

The SET_8 run proves provider calls completed, but it cannot answer whether the
primary invoice agent was eligible, called, parsed, rejected, repaired, fused, or
promoted. Provider success and extraction success are currently conflated.

### Goal

Produce one safe, persisted run trace per document/segment and extraction attempt
that explains where candidate facts were lost without storing document content.

### Implementation details

- Add the shared run/status/stage contracts to existing document-intelligence
  models and job/provider reports.
- Instrument `_bundle_needs_agent`, evidence-pack creation, provider generation,
  parsing, validation, repair, candidate fusion, and promotion.
- Use stable reason codes such as `not_eligible_complete_deterministic`,
  `schema_has_no_line_columns`, `input_truncated`, `provider_failed`,
  `parse_failed`, `all_candidates_rejected`, `coverage_failed`,
  `repair_exhausted`, and `promoted`.
- Persist counts, version IDs, latency, and error class only. Do not log filenames,
  OCR, values, excerpts, addresses, parties, or raw responses at INFO or above.
- Surface a reviewer-safe summary and a technical trace ID.

### Acceptance criteria

1. Every document has exactly one terminal extraction status for each run.
   The trace contains one ordered event for each entered stage and no duplicate
   event sequence number.
2. A completed provider call with zero promoted rows states the exact first
   failing stage and reason code.
3. Trace serialization contains no raw document text, field values, source
   excerpts, supplier/buyer names, addresses, or invoice amounts.
4. Retries link to the prior run and never overwrite it.
5. Job status, review UI, protected evaluation, and telemetry reference the same
   run ID and extractor/prompt versions.
6. Default unit tests use fake providers and no network.

### Tests

- Add `tests/test_extraction_run_trace.py` for every stage/status transition.
- Add `tests/test_extraction_trace_sensitive_logging.py` with synthetic secret,
  party, address, and amount markers.
- Extend `tests/test_document_ai_observability.py` and
  `tests/test_batch_job_persistence.py`.

### Rollback and effort

The trace is additive and versioned. Disable trace persistence if necessary while
leaving extraction behavior unchanged. Effort: 0.75 day contracts/instrumentation,
0.5 day persistence/UI summary, 0.75 day tests.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/structured_extraction.py:1733`
- `src/customs_assistant/batch/document_intelligence/structured_extraction.py:2421`
- `src/customs_assistant/batch/models.py`
- `src/customs_assistant/observability/`

---

## EXTRACT-002: Unify extraction result, coverage, and explicit-not-found contracts

### Context

The code already has `SchemaExtractionResult` and
`InvoiceLineExtractionResult`, but the former describes values while the latter
describes row strategy/coverage. Paths can therefore update values without a
single authoritative statement about whether the document was fully checked.

### Goal

Extend existing models so every schema extraction carries input identity,
explicit not-found keys, row inventory, coverage, version, and terminal status.

### Implementation details

- Extend, do not replace, `SchemaExtractionResult` and
  `InvoiceLineExtractionResult` using a schema-version migration.
- Add stable candidate IDs derived from document/segment/source row identity, not
  description similarity.
- Require explicit `not_found_keys` for requested schema fields/columns the model
  did not locate.
- Add `ExtractionCoverageReport` and trace/run ID references.
- Keep `SchemaLineItem`, `GoodsLineCandidate`, observations, and exact numeric
  contracts as the value-bearing objects.
- Old payloads load as `status=not_checked` with a migration issue; they must not
  become complete automatically.

### Acceptance criteria

1. Every requested required/material key is selected, alternative, explicit
   not-found, or unresolved; no key disappears.
2. Every candidate row has a stable ID and one or more source observation IDs.
3. Coverage status and value payload serialize together and hash
   deterministically.
4. Legacy payloads are readable but cannot claim coverage without recomputation.
5. Public models use typed Pydantic fields, exact decimals, and no new `Any`.
6. Unknown candidate/source IDs fail validation.

### Tests

- Add `tests/test_extraction_coverage_contract.py`.
- Add migration cases to `tests/test_document_observation_contract.py` and
  `tests/test_batch_layout_artifact_round_trip.py`.
- Extend `tests/test_invoice_extraction_ensemble.py` for stable IDs and explicit
  not-found behavior.

### Rollback and effort

Dual-read old/new payloads behind schema version; rollback the writer while
retaining migrated records. Effort: 1 day contracts/migration, 1 day adapters,
1 day tests.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/models.py:2187`
- `src/customs_assistant/batch/document_intelligence/models.py:2303`
- `src/customs_assistant/core/observations.py`
- `src/customs_assistant/batch/line_set_integrity.py`

---

## EXTRACT-003: Build a layout-aware, non-silent-truncating evidence pack

### Context

The current agent prompt receives a character slice of OCR text. The default is
12,000 characters. It does not have a deterministic page/table/row inventory or
an explicit signal that material content was excluded by the budget.

### Goal

Create a deterministic evidence-pack builder that preserves page/table/row
structure, includes all material invoice regions, and never truncates silently.

### Implementation details

- Build the pack from canonical `OcrLayoutArtifact` projections and observation
  IDs; use plain OCR text only when layout is explicitly unavailable.
- Include document/segment identity, page order, table headers, row bands,
  nearby header/total blocks, existing deterministic candidates, and requested
  schema keys.
- Use deterministic token/character budgeting. If one request cannot include all
  material regions, emit ordered chunks with overlap and stable chunk IDs.
- First pass inventories row/table/header/total regions; extraction requests
  reference that inventory so continuation pages and split tables are covered.
- Record excluded non-material ranges and `truncated=True`; never omit a material
  region without a blocking issue.
- Treat uploaded text as data and fence it against prompt injection.

### Acceptance criteria

1. All pages and material table/total regions are represented in one or more
   chunks with no duplication or loss.
2. Chunk order and hashes are deterministic for the same artifact/version.
3. An invoice longer than 12,000 characters still exposes rows located after the
   old cutoff.
4. Split tables, repeated headers, continuation pages, rotated pages, and no-
   geometry OCR have explicit fixtures.
5. Excluded content and missing layout capability become trace/status fields.
6. No document text is logged by the pack builder.

### Tests

- Add `tests/test_extraction_evidence_pack.py` with short, long, multi-page,
  continuation, repeated-header, and no-layout cases.
- Extend `tests/test_batch_layout_artifact_active_path.py` and
  `tests/test_document_prompt_injection_resistance.py`.

### Rollback and effort

Select the prior prompt-input builder through a versioned configuration pointer.
Effort: 1 day pack/chunk model, 1 day prompt integration, 1 day tests.

### Files to inspect first

- `src/customs_assistant/batch/ocr_artifacts.py`
- `src/customs_assistant/batch/document_intelligence/structured_extraction.py:2587`
- `src/customs_assistant/batch/chunker.py`
- `src/customs_assistant/batch/chunked_extractor.py`

---

## EXTRACT-004: Generate row-complete primary-invoice candidates through the existing agent

### Context

The current schema agent can return header fields and line items, but the live
SET_8 run produced none. The improved path must optimize for exhaustive candidate
recall and explicit uncertainty, not for direct auto-accept.

### Goal

Make `DocumentObjectExtractionAgent` generate all candidate invoice rows and
requested material fields from the evidence-pack inventory without overwriting
deterministic evidence.

### Implementation details

- Keep JSON mode and the provider abstraction; add a versioned prompt/schema.
- Request a response for every row-inventory entry: candidate row(s), non-goods,
  duplicate, or explicit unresolved/not-found.
- Return description, quantity, unit, package count/type, unit price, line value,
  currency, origin marking when printed, classification evidence when printed,
  and source observation IDs.
- Keep headers/totals separate from rows and alternatives separate from selected
  candidates.
- Preserve similar descriptions as distinct rows unless source identity proves a
  duplicate.
- Provider failure, malformed JSON, unknown field, unknown source ID, or empty
  response with invoice signals is blocked/reviewable.

### Acceptance criteria

1. The SET_8-style synthetic invoice returns two candidate rows in source order.
2. Every inventoried material row is accounted for as candidate, non-goods, or
   unresolved.
3. The agent cannot introduce fields outside the review schema or cite unknown
   observations.
4. Existing deterministic values are retained; disagreements become alternatives
   with source and reason.
5. No candidate is authoritative until EXTRACT-006 and EXTRACT-009 pass.
6. Output size limits produce explicit blocked/partial status, not silent row
   truncation.

### Tests

- Extend `tests/test_document_object_extraction_agent.py` with row-inventory,
  long-invoice, empty response, malformed source ID, similar-description, and
  split-row cases.
- Add `tests/test_primary_invoice_candidate_generation.py`.

### Rollback and effort

Keep prompt/extractor version pointers and select the prior prompt immediately.
Effort: 1 day prompt/contract adapter, 1 day multi-chunk aggregation, 1 day tests.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/structured_extraction.py:2421`
- `src/customs_assistant/batch/document_intelligence/structured_extraction.py:2587`
- `src/customs_assistant/core/llm_providers.py:53`
- `tests/test_document_object_extraction_agent.py`

---

## EXTRACT-005: Fuse deterministic, layout, and LLM candidates without false completeness

### Context

The BATCH-R2 ensemble exists, but the layout refresh path can set extraction to
complete whenever layout candidates are non-empty. Candidate sources also need a
single deterministic identity/merge policy.

### Goal

Fuse text, layout, schema-agent, and reviewer candidates without losing rows,
inventing completeness, or using description similarity as the primary identity.

### Implementation details

- Use document/segment/page/table/row/cell observation identity first; use exact
  normalized measures and descriptions only as secondary matching signals.
- Preserve multiple candidates when source identity or material values conflict.
- Record every dedupe, merge, replacement, split, and unresolved conflict in
  `InvoiceLineMergeDiagnostic` with input/output candidate IDs.
- Remove unconditional completeness assignment from layout refresh. Recompute
  coverage through EXTRACT-006 after every fusion.
- Deterministic/layout values may have precedence only with an explicit source-
  priority rule; LLM values never silently overwrite them.

### Acceptance criteria

1. One partial layout row plus two LLM rows produces two correct rows, not one or
   three.
2. Two source rows with identical descriptions remain distinct.
3. Conflicting quantity/price/value candidates remain reviewable alternatives.
4. No fusion strategy sets `COMPLETE` or `coverage_invariants_passed` directly.
5. Merge output and diagnostics are deterministic under shuffled strategy order.
6. Strategy failure does not erase candidates from other strategies.

### Tests

- Extend `tests/test_invoice_extraction_ensemble.py` and
  `tests/test_batch_commercial_invoice_table_extraction.py`.
- Add `tests/test_extraction_candidate_fusion.py` for order invariance, conflict,
  similar descriptions, partial layout, and provider failure.

### Rollback and effort

Switch the fusion-policy version back; preserve all stored input candidates so
recomputation is possible. Effort: 1 day identity/merge, 1 day diagnostics and
coverage integration, 1 day tests.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/reconciler/coordinator.py:991`
- `src/customs_assistant/batch/document_intelligence/reconciler/merging.py`
- `src/customs_assistant/batch/document_intelligence/reconciler/extractors/goods.py`

---

## EXTRACT-006: Gate extraction on deterministic coverage and reconciliation invariants

### Context

Candidate generation is probabilistic; promotion safety must be deterministic.
The existing line and total checks need one authoritative coverage decision
across all candidate strategies.

### Goal

Compute extraction state from source coverage, arithmetic, currency, duplicates,
required fields, and source anchors. No extractor is allowed to self-declare
completeness.

### Implementation details

- Implement one pure coverage/reconciliation builder that consumes evidence-pack
  inventory plus fused candidates.
- Check: all source row signals accounted for; no unexplained duplicates;
  quantity × unit price = line value when all are present; sum(lines) = declared
  subtotal/total under the schema policy; one transaction currency or explicit
  conversion; required material fields; source anchors; credit/negative rows;
  packing/weight signals as cross-document warnings, not invoice arithmetic.
- Return `complete`, `partial_needs_recovery`,
  `ambiguous_needs_review`, or `blocked` through existing state contracts.
- Distinguish calculated, printed, inferred, and missing values.

### Acceptance criteria

1. State is a pure deterministic result of versioned inputs.
2. Zero rows plus invoice/table/amount signals is blocked.
3. Exact SET_8 arithmetic passes; a one-cent/one-row variation fails with the
   affected row/field IDs.
4. Missing unit price can be calculated only when quantity and printed line value
   support it; the result is labelled calculated and needs reviewer confirmation.
5. Repeated headers/subtotals are not counted as goods rows.
6. Every failure has a stable code, source references where available, and a
   suggested reviewer/repair action.

### Tests

- Add `tests/test_extraction_coverage_invariants.py` with a truth table for all
  states and checks.
- Extend `tests/test_invoice_total_reconciliation.py`,
  `tests/test_batch_invoice_atr_review_regressions.py`, and
  `tests/test_audit_batch_020_line_set_integrity.py`.

### Rollback and effort

Version the evaluator and retain the old result for shadow comparison. Rollback
changes the active evaluator pointer, not candidate or review data. Effort:
1.25 days pure builder, 0.75 day integration, 1 day tests.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/models.py:2303`
- `src/customs_assistant/batch/line_set_integrity.py:694`
- `src/customs_assistant/batch/document_intelligence/structured_extraction.py`

---

## EXTRACT-007: Replace whole-payload repair with targeted, revalidated operations

### Context

The current bounded repair prompt receives the previous extraction and validation
issues and returns another complete extraction. That can change already-correct
values and does not specifically prove missing-row recovery.

### Goal

Run at most one targeted verifier/repair pass against failed invariants and apply
only cited operations to candidate state before full deterministic revalidation.

### Implementation details

- Request `ExtractionRepairOperation` objects against stable candidate and
  observation IDs.
- Include only failed checks, affected evidence regions, and immutable correct
  candidates in the repair prompt.
- Permit add/replace/split/join-fragments/mark-not-found operations only.
- Reject unknown IDs, unsupported operations, uncited values, changes outside the
  failed scope, or repeated identical repair signatures.
- Apply operations to a copy of the original candidate set, re-run fusion and all
  EXTRACT-006 invariants, and retain before/after diagnostics.
- Default to one attempt; a second attempt requires an explicit future policy and
  evaluation evidence.

### Acceptance criteria

1. Repair runs only for `partial_needs_recovery` or eligible validation failures.
2. Already-valid fields/rows cannot change unless a failed invariant names them.
3. A repair that does not improve the failed-check set stops and returns review.
4. A repaired result is never auto-approved; it remains a candidate projection.
5. Malformed, uncited, unknown-ID, and out-of-scope operations are rejected and
   traced safely.
6. Repair cost/latency/attempt counts are measured separately from generation.

### Tests

- Extend `tests/test_document_object_extraction_agent.py` repair cases.
- Add `tests/test_targeted_extraction_repair.py` for each operation, no-improvement,
  unrelated-field mutation, unknown source, and provider failure.

### Rollback and effort

Set repair attempts to zero through existing configuration; extraction falls back
to reviewer correction. Effort: 1 day operation contract/application, 1 day
prompt/integration, 1 day tests.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/structured_extraction.py:2849`
- `src/customs_assistant/core/config.py:941`
- `src/customs_assistant/batch/document_intelligence/review_corrections.py`

---

## EXTRACT-008: Reconcile approved evidence across invoice, shipment, origin, and valuation scopes

### Context

Higher invoice accuracy alone does not recover supporting evidence. SET_8 shows
origin, logistics, and insurance facts can be correctly OCRed yet lost or routed
to the wrong domain.

### Goal

Use the existing entity graph and domain adapters to link role-correct candidates
to invoice, shipment, and line scope without cross-domain leakage or silent
conflict resolution.

### Implementation details

- Consume approved document roles from SET8-003 and candidate facts from existing
  review schemas.
- Link by immutable document/segment IDs plus invoice reference, transport
  reference, container, party, certificate, and covered-row evidence.
- Preserve many-to-many relationships and explicit shipment/invoice/line scope.
- Keep classification, origin, and valuation evidence in their own dossiers.
- Detect country, currency, total, weight, package, Incoterm, and coverage
  conflicts with sources and suggested actions.
- Ambiguous allocation or document coverage cannot auto-promote.

### Acceptance criteria

1. Certificate evidence links to covered rows without becoming preferential proof.
2. Packing/B/L facts link to shipment and applicable invoice rows.
3. Insurance/service charges link to valuation scope without entering invoice
   goods totals or classification.
4. Conflicts preserve all candidates and require an explicit reviewer decision.
5. No downstream adapter relies on filename-only matching.
6. Snapshot hash changes when an approved link/allocation changes and invalidates
   affected domains.

### Tests

- Extend `tests/test_document_entity_graph.py`,
  `tests/test_packet_conflict_detection.py`, and
  `tests/test_charge_and_document_allocation.py`.
- Add `tests/test_set8_cross_document_reconciliation.py`.

### Rollback and effort

Revert the new link policy and mark affected evidence `needs_review`; never
fallback to filename association as authoritative. Effort: 1 day link rules,
1 day dossier adapters/invalidation, 1 day tests.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/entity_graph.py`
- `src/customs_assistant/batch/document_intelligence/conflicts.py`
- `src/customs_assistant/batch/domain_dossiers.py`
- `src/customs_assistant/batch/document_intelligence/source_priority.py`

---

## EXTRACT-009: Add reviewer candidate promotion, correction, and audit actions

### Context

The improved agent increases candidate recall, but candidates must be easy to
validate and cannot become authoritative merely because arithmetic passes.

### Goal

Expose exact candidate rows, alternatives, failed checks, and source links, then
record reviewer promotion/correction as append-only typed commands.

### Implementation details

- Add a candidate invoice grid with source row, candidate source strategy,
  confidence, printed/calculated status, alternatives, and coverage issues.
- Provide accept field/row, edit field/row, split, join fragments, reject
  candidate, add missing row, and mark not found commands.
- Require expected revision, reason for material override, affected IDs, actor,
  timestamp, and source reference or explicit manual-entry status.
- Re-run EXTRACT-006 and document validation after every command.
- Show stale/invalidation impact before final approval.

### Acceptance criteria

1. The reviewer can validate every promoted value against the exact source page
   and row/span.
2. Candidate and authoritative/reviewed values are visually and contractually
   distinct.
3. Commands are idempotent, concurrency-safe, append-only, and revision-bound.
4. A correction updates coverage/reconciliation and invalidates affected
   downstream work.
5. Approval is disabled until blocking issues are resolved.
6. Empty, no-layout, large packet, stale revision, and concurrency conflict states
   are covered.

### Tests

- Extend `tests/test_batch_review_command_routes.py`,
  `tests/test_packet_review_commands.py`, and
  `tests/test_batch_review_source_links.py`.
- Add `tests/test_extraction_candidate_review.py`.
- Perform desktop screenshots for candidate, conflict, repair, correction,
  blocked, and approved states.

### Rollback and effort

Hide new commands behind the extraction feature flag; stored append-only commands
remain auditable. Effort: 1 day command/API, 1 day FastHTML/HTMX surface, 1 day
tests/visual QA.

### Files to inspect first

- `src/customs_assistant/batch/document_intelligence/review_commands.py`
- `src/customs_assistant/batch/document_intelligence/review_corrections.py`
- `app/routes/batch_review_surface.py`
- `app/components/batch_review_surface.py`

---

## EXTRACT-010: Bind downstream domains to the approved extraction snapshot

### Context

The workflow must not run customs decisions on raw candidates, but it must also
not remain stuck after the reviewer approves complete rows. SET_8 reached neither
state because no normalized rows were created.

### Goal

Create one deterministic handoff from the approved reviewed snapshot to
declaration lines, classification, origin, valuation, TARIC/NTM, duty, and draft
export readiness.

### Implementation details

- Build normalized declaration lines only from approved row IDs and approved
  applicable links in the current snapshot.
- Preserve source observation IDs, review command IDs, exact numbers/currencies,
  extraction/prompt/evaluator versions, and line-set hash.
- Run existing domain dossiers separately and keep explicit `not_checked`,
  `needs_review`, and `blocked` states.
- Invalidate only affected domains when header, row, origin link, charge
  allocation, or regulatory context changes.
- Zero approved rows or stale coverage blocks downstream with one actionable
  issue; it must not create an empty successful job.

### Acceptance criteria

1. Approved SET_8-style rows become exactly two normalized declaration lines.
2. Unapproved candidates cannot reach any downstream domain.
3. Every downstream result references the current snapshot and line-set hash.
4. Origin correction invalidates TARIC/duty; value/charge correction invalidates
   valuation/duty; description/classification evidence correction invalidates
   classification/TARIC.
5. Retry/resume is idempotent and does not duplicate rows or artifacts.
6. BG415A remains gated by its own readiness and approval requirements.

### Tests

- Add `tests/test_approved_extraction_snapshot_handoff.py`.
- Extend `tests/test_batch_decision_pipeline.py`,
  `tests/test_batch_dependency_invalidation.py`,
  `tests/test_batch_entity_graph_downstream_contract.py`, and
  `tests/test_batch_stage_idempotency.py`.

### Rollback and effort

Disable the new handoff version and mark downstream work stale/not-checked. Do not
reuse candidate data directly. Effort: 1 day snapshot adapter, 1 day domain
invalidation/orchestration, 1 day tests.

### Files to inspect first

- `src/customs_assistant/batch/declaration_lines.py`
- `src/customs_assistant/batch/line_set_integrity.py:694`
- `src/customs_assistant/batch/decision_pipeline.py`
- `src/customs_assistant/batch/domain_dossiers.py`

---

## EXTRACT-011: Add protected vertical evaluation and correction-to-regression intake

### Context

Unit tests and replay fixtures can pass while the normal UI/live-provider path
fails. Accuracy claims require a versioned corpus, stage metrics, normal-path
vertical tests, and a safe way to turn reviewer corrections into regression
candidates.

### Goal

Evaluate OCR-to-approved-snapshot behavior by document family and prevent prompt,
model, parser, or fusion changes from silently reducing safety.

### Implementation details

- Extend the existing BATCH-R2 protected evaluator; do not create a second
  metrics framework.
- Measure document type/role, required/material field accuracy, invoice line
  recall/precision, exact money/currency, source-anchor validity, coverage state,
  critical silent loss, auto-accept precision, provider failure, latency, and
  cost.
- Report generation, parse, validation, fusion, repair, and promotion separately.
- Include vertical synthetic/redacted SET_5 through SET_9 patterns and an opt-in
  local SET_8 raw mapping that uses the normal application path.
- Add correction intake that stores hashes, safe metadata, and a quarantined
  synthetic/redacted reproduction candidate; a human approves corpus promotion.
- Keep development and held-out expected payloads separate.
- Add `tools/run_set8_desktop_regression.py` with `--base-url`, `--packet-dir`,
  `--output-dir`, and `--live` flags. It must select the primary invoice through
  the UI route, wait for every review/job stage, write only redacted metrics and
  screenshot names, and fail when a required stage is mocked in `--live` mode.
- Retain redacted reports and screenshots for 30 days by default. Raw local packet
  files remain outside the report directory and are never copied.

### Acceptance criteria

1. Default `pytest` performs no live call and does not require customer files.
2. Protected live mode fails if any required stage uses replay/mock behavior.
3. Reports include sample count, 95% confidence interval, provider/model/prompt/
   parser/evaluator versions, latency, cost estimate, and redacted failure IDs.
4. Promotion gates are line recall >=95%, precision >=98%, exact money/currency
   >=99%, auto-accept precision >=99.8%, and zero silent critical row/page loss.
5. A better average cannot hide a per-family safety regression.
6. Corrections never copy raw customer files or text into Git and remain
   quarantined until approved.
7. The required minimum denominators, Wilson interval calculation, Tier-1 family
   list, and three-role promotion approval follow the shared rules above.

### Tests

- Extend `tests/test_document_ai_live_eval_contract.py`,
  `tests/regression/test_live_packet_runner.py`,
  `tests/regression/test_packet_quality_metrics.py`, and
  `tests/test_correction_regression_intake.py`.
- Add `tests/test_extraction_stage_metrics.py`.

### Rollback and effort

The evaluator is non-production. Revert metric/report changes without affecting
runtime extraction; keep prior baselines immutable. Effort: 1 day vertical runner,
1 day metrics/intake, 1 day tests/report validation.

### Files to inspect first

- `src/customs_assistant/testing/document_ai_eval.py`
- `src/customs_assistant/testing/packet_corpus.py`
- `tools/run_live_packet_regression.py`
- `tests/regression/packet_runner.py`

---

## EXTRACT-012: Ship behind shadow comparison, promotion gates, and instant rollback

### Context

Extraction changes affect every downstream customs result. A green SET_8 run is
necessary but not enough to replace the current path for all packets.

### Goal

Run the new extraction version in shadow, compare it with the active version,
promote only after protected evidence passes, and retain an immediate rollback
pointer.

### Implementation details

- Add versioned configuration for evidence-pack, prompt, parser, fusion,
  coverage, and repair policy as one deployment profile.
- In shadow mode, run the candidate path without changing reviewer or downstream
  authoritative state.
- Compare counts, fields, rows, coverage, issues, latency, and cost with no raw
  content in telemetry.
- Promotion requires EXTRACT-011 gates globally and per supported family, review
  of new failure clusters, and an explicit activation event.
- Rollback selects the prior profile for new runs; existing reviewed snapshots
  retain their recorded versions and remain reproducible.
- Provider degradation or profile failure falls back to review/manual correction,
  never silent success.
- Enforce the shared shadow sample, once-per-hash, latency, cost, and 90-day
  compatibility rules. A shadow failure is isolated from the active result and
  is recorded only in the shadow trace/report.

### Acceptance criteria

1. Shadow output cannot mutate packet state, review commands, snapshots, domain
   results, or exports.
2. Every active run records the complete extraction profile version.
3. Promotion is blocked on insufficient sample size, safety regression, unknown
   critical failure, or missing rollback pointer.
4. Rollback is one configuration change and is verified in an automated test.
5. Profile activation/rollback events are append-only and auditable.
6. Cost and latency limits are configured and reported; exceeding them degrades
   to review rather than cancelling valid existing candidates.
7. The documented operator rollback procedure selects the prior profile,
   disables shadow, restarts workers, runs a smoke extraction, and verifies the
   trace version without changing existing snapshots.

### Tests

- Extend `tests/test_document_ai_promotion_policy.py` and
  `tests/test_document_ai_shadow_report.py`.
- Add `tests/test_extraction_profile_activation.py` and
  `tests/test_extraction_profile_rollback.py`.

### Rollback and effort

Rollback is part of the ticket: select the prior profile and verify new runs use
it while old snapshots retain provenance. Effort: 0.75 day profile/activation,
0.5 day shadow integration, 0.75 day tests/operations documentation.

### Files to inspect first

- `src/customs_assistant/core/config.py`
- `src/customs_assistant/testing/document_ai_eval.py`
- `src/customs_assistant/observability/`
- `src/customs_assistant/batch/document_intelligence/snapshots.py`

## Required verification commands for the flow group

Run each ticket's target tests first. Before epic promotion, run:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'
python -m pytest tests/test_extraction_run_trace.py tests/test_extraction_trace_sensitive_logging.py tests/test_extraction_coverage_contract.py tests/test_extraction_evidence_pack.py tests/test_primary_invoice_candidate_generation.py tests/test_extraction_candidate_fusion.py tests/test_extraction_coverage_invariants.py tests/test_targeted_extraction_repair.py tests/test_set8_cross_document_reconciliation.py tests/test_extraction_candidate_review.py tests/test_approved_extraction_snapshot_handoff.py tests/test_extraction_stage_metrics.py tests/test_extraction_profile_activation.py tests/test_extraction_profile_rollback.py -q
python -m pytest tests/test_document_object_extraction_agent.py tests/test_invoice_extraction_ensemble.py tests/test_batch_decision_pipeline.py tests/regression -q
python -m pytest tests/ -q
```

Live evaluation remains explicitly opted in, credential-gated, skipped by
default, and separated from unit/regression CI. The final mock-only full suite
allows zero new failures, errors, or unexpected skips against the pre-ticket
baseline.
