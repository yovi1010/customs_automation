# EPIC: Declaration-grade BATCH reliability and approved-snapshot BG415A export

This file contains GitHub-ready issue bodies. It is a planning artifact; none of these issues has been created on GitHub.

## EPIC body

### Context

The BATCH workflow must turn a customs document packet into reviewed, evidence-backed declaration data for classification, origin, valuation, duty calculation, and an unsigned BG415A/MISV draft. Issues #419–#440 and PRs #441–#463 added important local reliability controls, but the current workflow still loses layout evidence, can silently accept incomplete invoice extraction, mutates review state without downstream invalidation, stores workflow state in memory, and exports XML from mutable job data.

The detailed evidence is in `docs/audits/batch_declaration_grade_reliability_audit_2026-07-11.md`.

### Goal

Create a declaration-grade evidence and execution spine in which:

- supported document packets are measured against a versioned held-out corpus;
- OCR/layout evidence is immutable and survives every stage;
- document and row classification can abstain safely;
- invoice extraction is coverage- and reconciliation-driven;
- reviewer actions are append-only and create versioned snapshots;
- classification, origin, valuation, TARIC/NTM, and XML are bound to an approved snapshot;
- jobs resume safely after failure or restart;
- BG415A XML is produced only from an approved declaration snapshot, with field lineage and explicit `not_checked` scope;
- production promotion requires statistical evidence rather than anecdotal success.

### Non-goals

- Autonomous customs filing or legal advice.
- Live MISV submission, signing, BG906A handling, or amendment workflows in this EPIC.
- New OCR or LLM provider integrations.
- Fuzzy grouping without deterministic tests and review behavior.
- A claim that XSD-valid XML is accepted by Bulgarian Customs.

### Business definition of done

- Tier-1 supported packet families and exclusion rules are documented.
- Held-out metrics meet the agreed thresholds with sample counts and 95% confidence intervals.
- Invoice line recall is >=95%, line precision is >=98%, and exact normalized monetary match is >=99% on the held-out Tier-1 corpus.
- Auto-accept precision is >=99.8%; uncertain cases abstain to review.
- There is zero silent page/table/reviewed-fact loss in the corpus.
- There is zero stale downstream artifact after an upstream correction in the test matrix.
- A process restart can resume every durable stage without duplicate artifacts or lost review decisions.
- No BATCH resource is accessible outside its owner/session/tenant.
- XML cannot be generated from an unapproved, superseded, or changed snapshot.
- BG415A output includes a lineage manifest, passes the pinned XSD, and clearly distinguishes checked, failed, and `not_checked` business rules.
- Unit/default tests make no live provider calls.

### Delivery strategy

Use tests first. Every child issue must add a failing contract, unit, workflow, or regression test before production logic. Migrations must be backward-compatible or include an explicit data migration and rollback plan. Feature flags and shadow comparison are required for changes that alter extraction or readiness decisions.

### Child issues and dependency waves

| Issue | Title | Depends on | Parallel notes |
|---|---|---|---|
| BATCH-R2-001 | Golden packet corpus and metric contract | None | First foundation |
| BATCH-R2-002 | Protected live evaluation, promotion, and drift gate | 001 | Infrastructure can start beside 003 |
| BATCH-R2-003 | Persist canonical OCR/layout artifacts through active BATCH | 001 | Parallel with 002 |
| BATCH-R2-004 | Versioned observations, provenance, and exact numeric contracts | 003 | Contract work can overlap late 003 |
| BATCH-R2-005 | Calibrated page-first classification and segmentation | 001, 003, 004 | Parallel with 006 after contracts |
| BATCH-R2-006 | Coverage-driven invoice extraction and deterministic recovery | 001, 003, 004 | Parallel with 005 |
| BATCH-R2-007 | Cross-document entity linking, conflicts, and allocation | 004, 005, 006 | Can begin on synthetic graph fixtures early |
| BATCH-R2-008 | Append-only review commands with concurrency control | 004 | Parallel with 007 and early 010 |
| BATCH-R2-009 | Immutable reviewed snapshots and dependency invalidation | 006, 007, 008 | Blocks durable downstream execution |
| BATCH-R2-010 | Central domain readiness and blocker taxonomy | 005, 006, 007 | Contract can run parallel with 008 |
| BATCH-R2-011 | Durable, idempotent, resumable BATCH orchestration | 009, 010 | Storage scaffolding may start earlier |
| BATCH-R2-012 | BATCH authorization, retention, and sensitive-data controls | 011 | Threat model/tests may start beside 011 |
| BATCH-R2-013 | Source-grounded packet review UI | 003, 006, 008, 010 | Parallel with 011 after API contracts |
| BATCH-R2-014 | Snapshot-bound domain dossiers and constrained LLM operations | 007, 009, 010 | Parallel with 013 |
| BATCH-R2-015 | Approved-snapshot-only BG415A export and lineage | 009, 010, 011, 014 | Must precede business-rule expansion |
| BATCH-R2-016 | MISV release and Bulgarian business-rule conformance | 002, 015 | Final declaration-grade gate |

---

## BATCH-R2-001 — Build the versioned golden packet corpus and metric contract

### Context

The current suite is broad and green, but the packet corpus is small and predominantly synthetic. A 95% claim cannot be made without defining the supported population, measuring packet-level failure, and distinguishing safe abstention from silent error.

### Goal

Create a versioned, redacted/synthetic packet corpus and deterministic evaluator that becomes the acceptance gate for every later ticket.

### Scope

- Define Tier-1 supported document families, languages, scan-quality bands, and packet shapes.
- Include clean PDFs, scans, rotations, mixed pages, bundled PDFs, duplicate pages, credit notes, multi-invoice packets, multiple currencies/locales, split tables, and missing/supporting documents.
- Store expected page types, segment boundaries, document roles, fields, invoice rows, totals, links, issues, readiness, and selected declaration lines.
- Define metric formulas and denominators for type/role accuracy, boundary accuracy, field accuracy, line precision/recall, exact money, linking, blocker recall, auto-accept precision, and silent-loss rate.
- Split fixtures into development and held-out sets. Do not tune against held-out expected payloads.
- Produce machine-readable per-packet and aggregate reports with bootstrap or Wilson 95% confidence intervals where applicable.

### Tests to write first

- `tests/regression/test_packet_corpus_manifest.py`
  - rejects duplicate packet/document IDs and source hashes;
  - rejects fixtures missing expected labels or provenance;
  - proves held-out expected payloads are not imported by runtime code;
  - proves deterministic ordering and report serialization.
- `tests/regression/test_packet_quality_metrics.py`
  - exact hand-calculated precision/recall examples;
  - abstention is separate from wrong auto-accept;
  - silent missing rows/pages are counted as failures;
  - confidence intervals and zero-denominator behavior are correct.
- Add at least one happy, review-required, and blocked packet per Tier-1 family.

### Acceptance criteria

- Corpus manifest is versioned and includes license/privacy classification.
- No raw customer document is committed.
- Every expected fact/row has a stable ID and source reference where the fixture supports it.
- Evaluator produces deterministic JSON and Markdown reports.
- Baseline results at the pre-change revision are recorded without weakening expected outputs.
- CI can run the synthetic/redacted subset under mock providers.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/regression/test_packet_corpus_manifest.py tests/regression/test_packet_quality_metrics.py tests/regression/test_packet_regression.py -q
```

All pass; baseline report is reviewed and attached to the PR.

### Dependencies and parallelization

No dependency. This is the first blocking ticket. Corpus authoring can be divided by document family, but the metric contract and IDs must be owned centrally.

---

## BATCH-R2-002 — Add protected live evaluation, promotion, shadow comparison, and drift detection

### Context

Mock-provider tests prove deterministic behavior but not OCR/LLM quality. Provider/model/prompt changes require a gated live evaluation that never runs in the default unit suite and never silently promotes a worse configuration.

### Goal

Build an explicitly enabled evaluation workflow that measures live provider output on an approved redacted corpus, compares candidate and baseline versions, and blocks promotion on regression.

### Scope

- Add an integration-only runner guarded by required credentials and an explicit live-eval flag.
- Record provider, model, prompt, parser, config, code, and corpus versions.
- Compare candidate vs baseline per family and globally.
- Gate on line recall/precision, exact money, unsafe auto-accept, classifier calibration, cost, latency, and provider failure rate.
- Support shadow evaluation with no impact on production decisions.
- Add drift alerts by document family/template cohort and a quarantine path for recurring failures.
- Add a correction-to-regression intake command that creates redacted candidate fixtures; human approval is required before corpus promotion.

### Tests to write first

- `tests/test_document_ai_live_eval_contract.py`: default run is skipped and performs no network call; explicit run fails closed when metadata is absent.
- `tests/test_document_ai_promotion_policy.py`: candidate with better average but worse safety metric is rejected; insufficient sample size cannot be promoted; per-family regression blocks global promotion.
- `tests/test_document_ai_shadow_report.py`: report is deterministic and PII-safe.
- `tests/test_correction_regression_intake.py`: raw payload is not copied; duplicate source hashes deduplicate; fixture remains quarantined until approved.

### Acceptance criteria

- Default `pytest` remains offline.
- Live reports include sample count, confidence intervals, versions, costs, and redacted failure IDs.
- Promotion policy is code-reviewed and cannot be bypassed by average accuracy alone.
- A rollback pointer to the prior provider/config version is recorded.
- Drift or provider failure results in `needs_review`/fallback, not silent success.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_document_ai_live_eval_contract.py tests/test_document_ai_promotion_policy.py tests/test_document_ai_shadow_report.py tests/test_correction_regression_intake.py -q
```

Offline tests pass. One separately authorized live report is attached, with no secrets or customer content.

### Dependencies and parallelization

Depends on BATCH-R2-001. Runner infrastructure can proceed in parallel with BATCH-R2-003.

---

## BATCH-R2-003 — Persist the canonical OCR/layout artifact through the active BATCH path

### Context

The OCR layer can build `OcrLayoutArtifact`, but the normal page-combination, cache, and reconciliation flow drops it and calls text reconciliation. This forces downstream table reconstruction from flattened projections.

### Goal

Make the immutable layout artifact the canonical OCR output for every uploaded page/document and ensure the active packet workflow consumes it.

### Scope

- Add schema version, artifact/run ID, source SHA-256, provider/config version, timestamps, page identity, and extraction warnings.
- Preserve page dimensions, rotation, reading order, blocks, lines, tokens, cells, table IDs, row/column spans, confidence, and raw provider reference where allowed.
- Carry artifacts through per-page composition, upload cache/persistence, document segmentation, bundle reconciliation, and review export.
- Treat plain text, page text, and HTML as deterministic projections.
- Add backward-compatible loading/migration for current cached/persisted shapes.
- If a provider supplies no geometry, persist an explicit capability/absence status.

### Tests to write first

- Extend `tests/test_batch_ocr_layout_artifacts.py` so multi-page image/PDF combination retains all page artifacts and IDs.
- `tests/test_batch_layout_artifact_active_path.py` proves the UI/service packet path calls layout-aware reconciliation and never silently substitutes text when layout exists.
- `tests/test_batch_layout_artifact_round_trip.py` verifies serialization, source hash, spans, rowspan/colspan, ordering, and backward-compatible load.
- Failure tests: one page OCR failure, missing geometry, duplicate page, rotation, split table, and restart reload.

### Acceptance criteria

- No active BATCH path discards an available artifact.
- Reconciliation inputs carry source artifact/page/table/cell IDs.
- Artifact persistence is immutable and content-addressed.
- Raw document text is not logged at INFO or above.
- Missing layout capability becomes a reviewable warning/status.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_batch_ocr_layout_artifacts.py tests/test_batch_layout_artifact_active_path.py tests/test_batch_layout_artifact_round_trip.py tests/test_batch_bundled_pdf_detection.py -q
```

All pass, including a vertical upload-to-bundle artifact assertion.

### Dependencies and parallelization

Depends on BATCH-R2-001 for acceptance fixtures. Can run parallel with BATCH-R2-002. BATCH-R2-004 should freeze its contract near the end of this ticket.

---

## BATCH-R2-004 — Introduce versioned observations, exact provenance, and exact numeric contracts

### Context

Current provenance does not provide immutable observation identity, exact text/token/geometry spans, extractor versions, or supersession. Several stable workflow models store money and quantities as `float`.

### Goal

Create the shared evidence contract on which extraction, review, dossiers, readiness, and XML lineage can safely depend.

### Scope

- Add immutable `Observation`, `ObservationSource`, and `ObservationDerivation` Pydantic contracts.
- Include observation ID, artifact/source hash, document/page/table/cell/token IDs, character span, polygon/bounding box, raw value, normalized value, confidence, extractor/version/config, created time, and superseded-by links.
- Add typed candidates separate from promoted/reviewed facts.
- Introduce exact decimal values with raw token, canonical decimal string/`Decimal`, currency, scale, locale decision, and ambiguity flags.
- Migrate public line/fact contracts away from binary float for money. Preserve compatibility at input boundaries with explicit warnings/migration.
- Define deterministic observation/fact ordering and hashing.

### Tests to write first

- `tests/test_document_observation_contract.py`: immutable IDs, source spans, geometry, derivation, supersession, deterministic hashes.
- `tests/test_exact_customs_numbers.py`: `1.234,56`, `1,234.56`, spaces, apostrophes, negatives, credit notes, currency mismatch, rounding, high precision, and ambiguous forms.
- `tests/test_observation_promotion.py`: machine candidate cannot overwrite source; reviewed fact cites observations; unknown citation fails validation.
- Migration tests load old float payloads but serialize the new exact contract and emit a non-sensitive warning.

### Acceptance criteria

- Cross-module public facts and reviewed rows can cite stable observation IDs.
- Money comparisons and invoice reconciliation use exact decimal arithmetic.
- No new public contract uses `Any` or `float` for monetary values.
- Unknown or out-of-bounds spans/citations are rejected.
- Schema/version migration is documented.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_document_observation_contract.py tests/test_exact_customs_numbers.py tests/test_observation_promotion.py -q
```

All pass; impacted legacy line/reconciliation tests pass without weakened assertions.

### Dependencies and parallelization

Depends on BATCH-R2-003. Contract design can overlap its final implementation, but both must merge together or behind compatible feature flags.

---

## BATCH-R2-005 — Calibrate page-first document classification and packet segmentation

### Context

The repository has deterministic role/legal-function logic and segment semantics, but production confidence is not calibrated by document family and uncertainty can still be promoted too early. Mixed PDFs and repeated headers require page-first candidate ranking and explicit boundary review.

### Goal

Classify pages and segments with top-k candidates, calibrated thresholds, deterministic evidence, and safe abstention before document-level reconciliation.

### Scope

- Produce page candidates from text/layout cues and optional LLM second pass.
- Use per-family thresholds and margin rules rather than one global confidence threshold.
- Segment bundled PDFs using page candidates, invoice/reference continuity, layout transitions, blank pages, and repeated headers.
- Preserve physical file identity separately from logical document/segment identity.
- Provide deterministic packet-level primary/support/non-declarable role assignment after segmentation.
- Expose boundary and class alternatives for review.

### Tests to write first

- Extend `tests/test_document_triage_classifier.py` with exact top-k, abstention, per-class threshold, and conflicting-signal cases.
- Extend `tests/test_batch_bundled_pdf_detection.py` for multiple invoices in one PDF, certificate + invoice, duplicate page, continuation page, blank separator, and incorrect LLM suggestion.
- `tests/test_document_classification_calibration.py` validates reliability curves/expected calibration error and rejects an under-sampled threshold.
- Packet tests assert deterministic segment IDs and no page loss/duplication.

### Acceptance criteria

- Every page belongs to exactly one segment or an explicit unresolved bucket.
- Low-confidence/margin cases are `needs_review`, not forced.
- LLM output cannot override deterministic evidence without a recorded candidate comparison.
- Primary invoice is scored after segmentation and no support/non-declarable document can silently become primary.
- Golden-corpus metrics meet the agreed class/boundary threshold.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_document_triage_classifier.py tests/test_document_classification_calibration.py tests/test_batch_bundled_pdf_detection.py -q
```

All pass; BATCH-R2-001 report includes before/after by family.

### Dependencies and parallelization

Depends on BATCH-R2-001, 003, and 004. Can run in parallel with BATCH-R2-006 once observation contracts are frozen.

---

## BATCH-R2-006 — Replace stop-on-first invoice extraction with a coverage-driven ensemble and recovery state machine

### Context

The current invoice strategy registry can stop after any accepted HTML/grid candidate. Partial extraction can therefore suppress later strategies and silently omit rows.

### Goal

Run and reconcile all relevant invoice extraction strategies, measure completeness, and recover or escalate deterministically.

### Scope

- Remove “any candidate means stop” semantics.
- Record each strategy run, applicability reason, candidates, coverage, warnings, and version.
- Merge candidates by source row/cell identity, not description similarity alone.
- Score header mapping, description continuity, quantity/unit/price/amount semantics, row coverage, subtotal/grand-total reconciliation, currency consistency, and duplicate risk.
- Model `complete`, `partial_needs_recovery`, `ambiguous_needs_review`, and `blocked` states.
- Add deterministic recovery for continuation pages, split rows, repeated headers, wrapped descriptions, missing columns, subtotal boundaries, and credit notes.
- Never hallucinate a missing line; unresolved gaps become explicit issues with reviewer actions.

### Tests to write first

- Add a regression in `tests/test_batch_commercial_invoice_table_extraction.py` where HTML finds one row and plain/grid evidence contains three; expected result is all three without duplicates.
- `tests/test_invoice_extraction_ensemble.py`: candidate merge, conflict ordering, strategy errors, exact provenance, deterministic output.
- `tests/test_invoice_recovery_state_machine.py`: partial totals, continuation page, split description, duplicated header, credit note, no table, and unreconciled amount.
- Golden fixtures assert exact line count, exact descriptions, exact decimals/currency, source IDs, totals, and state—not “at least one line.”

### Acceptance criteria

- All applicable strategies run unless a recorded deterministic rule skips them.
- Stop is permitted only after completeness invariants pass.
- Line omissions and duplicates are detected by the evaluator.
- Arithmetic uses exact decimal contracts.
- Strategy/provider failure becomes reviewable and does not erase other candidates.
- Held-out invoice metrics meet EPIC thresholds.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_batch_commercial_invoice_table_extraction.py tests/test_invoice_extraction_ensemble.py tests/test_invoice_recovery_state_machine.py tests/test_batch_invoice_atr_review_regressions.py -q
```

All pass; before/after corpus report is attached.

### Dependencies and parallelization

Depends on BATCH-R2-001, 003, and 004. Runs in parallel with BATCH-R2-005. It blocks snapshot/readiness completion.

---

## BATCH-R2-007 — Build a cross-document entity-link, conflict, and allocation graph

### Context

Current document links are principally filename-to-filename and one strongest link may replace multiple relationships. That cannot represent certificates or charges applying to selected invoices/lines.

### Goal

Create deterministic, reviewable links among documents, invoices, shipments, parties, containers, references, and declaration lines.

### Scope

- Add candidate and approved link contracts with stable source/target entity IDs, link type, scope, allocation, evidence observation IDs, confidence, decision, and reviewer audit.
- Extract invoice numbers, credit-note references, purchase/order references, transport refs, container IDs, party IDs, certificate refs, and covered item ranges.
- Detect conflicting currencies, totals, weights, parties, countries, Incoterms, and reference relationships.
- Allocate freight/insurance/discounts and supporting documents to shipment/invoice/line scope using deterministic rules; ambiguous allocation requires review.
- Preserve multiple valid relationships from one document.

### Tests to write first

- `tests/test_document_entity_graph.py`: many-to-many links, stable ordering, duplicate candidates, approved overrides, unknown entity rejection.
- `tests/test_packet_conflict_detection.py`: currency, total, party, origin, weight, and reference conflicts with evidence and suggested actions.
- `tests/test_charge_and_document_allocation.py`: shipment-wide, invoice-only, selected-line, split allocation, ambiguous allocation, and no double counting.
- Packet fixtures cover two invoices with one transport document and one certificate covering only one invoice.

### Acceptance criteria

- No filename-only link is required by downstream domain logic.
- Multiple relationships are preserved.
- Every approved link cites evidence or a reviewer command.
- Ambiguous allocation cannot be auto-promoted.
- Valuation/origin/classification adapters consume only approved/applicable links.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_document_entity_graph.py tests/test_packet_conflict_detection.py tests/test_charge_and_document_allocation.py -q
```

All pass; relevant declaration-line and valuation tests pass.

### Dependencies and parallelization

Depends on BATCH-R2-004, 005, and 006. Graph fixtures can be authored while 005/006 are in progress.

---

## BATCH-R2-008 — Replace mutable review edits with append-only commands and optimistic concurrency

### Context

Reviewer goods are currently rendered to HTML and appended to OCR text. Other review routes mutate bundle/job state directly. This blurs machine evidence and human decision and permits lost updates.

### Goal

Make every review action attributable, idempotent, version-aware, and reversible without changing source OCR.

### Scope

- Define typed commands: confirm/reclassify page or document, split/merge segment, add/edit/delete/reorder goods row, promote/reject candidate, correct fact, approve/reopen domain, resolve/dismiss issue, approve link/allocation.
- Require command ID/idempotency key, actor, timestamp, expected revision, reason, target IDs, before/after values, and source observation IDs.
- Store an append-only command log and deterministic materializer.
- Reject stale revisions with a conflict response; never last-write-wins silently.
- Add inverse/reopen commands rather than editing history.
- Remove synthetic reviewer HTML from the authoritative processing path.

### Tests to write first

- `tests/test_packet_review_commands.py`: each command, validation, audit payload, deterministic projection, undo/reopen.
- `tests/test_packet_review_concurrency.py`: two reviewers update same row; stale revision returns conflict and no lost update.
- `tests/test_review_command_idempotency.py`: retry creates one command/effect.
- Regression: reviewer-added lines remain structured, retain stable IDs/decimals/provenance, and are never reparsed as OCR.

### Acceptance criteria

- Source OCR/layout artifacts remain byte-for-byte unchanged after review.
- Every materialized reviewed value points to machine observations and/or one reviewer command.
- Direct route-level mutation of authoritative packet facts is removed.
- Commands are PII-safe in logs; sensitive values stay in protected storage.
- Replaying commands from the same base artifact yields the same reviewed projection/hash.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_packet_review_commands.py tests/test_packet_review_concurrency.py tests/test_review_command_idempotency.py tests/test_batch_invoice_atr_review_regressions.py -q
```

All pass, including route adapter tests.

### Dependencies and parallelization

Depends on BATCH-R2-004. Can run in parallel with BATCH-R2-007 and the readiness contract design.

---

## BATCH-R2-009 — Create immutable reviewed snapshots and deterministic dependency invalidation

### Context

Current corrections replace bundle facts while prior declaration lines and domain results can remain on the job. There is no authoritative content hash tying a downstream artifact to reviewed inputs.

### Goal

Materialize immutable packet revisions, approve exact revisions, and invalidate/recompute downstream artifacts when relevant inputs change.

### Scope

- Define `ReviewedPacketSnapshot` with revision, content hash, base artifact hashes, command-log position, reviewed facts/rows/links/issues, schema versions, actor, and timestamps.
- Define `ApprovedPacketSnapshot` with reviewer approval, scope, approval reason, and supersession state.
- Define a dependency graph from inputs to declaration lines, classification, origin, valuation, TARIC/NTM, readiness, and XML.
- Require every derived artifact to store input snapshot ID/hash and algorithm/config version.
- On correction, create a new revision and mark affected artifacts `stale`; reuse unaffected artifacts only when deterministic dependency hashes match.
- Prevent approval of unresolved blocking issues and prevent downstream use of superseded approval.

### Tests to write first

- `tests/test_reviewed_packet_snapshots.py`: deterministic hashes, immutable revisions, approval/reopen/supersession, empty optional sections.
- `tests/test_batch_dependency_invalidation.py`:
  - description change invalidates classification and declaration mapping;
  - origin evidence change invalidates origin and affected duty/preferences;
  - price/freight/Incoterm change invalidates valuation/duty/XML;
  - unrelated reviewer note does not invalidate domain results;
  - stale artifacts are never returned as current.
- `tests/test_snapshot_approval_gate.py`: unresolved blocker, changed revision, wrong actor/owner, and replayed approval all fail safely.

### Acceptance criteria

- No downstream contract can be constructed without a snapshot reference.
- Snapshot hashes are deterministic across process restarts.
- A correction never mutates an approved revision.
- UI/API exposes stale status and required recomputation.
- Audit history preserves every approval, reopen, and supersession.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_reviewed_packet_snapshots.py tests/test_batch_dependency_invalidation.py tests/test_snapshot_approval_gate.py tests/test_batch_decision_pipeline.py -q
```

All pass; a vertical correction test proves no old domain/XML result remains current.

### Dependencies and parallelization

Depends on BATCH-R2-006, 007, and 008. Blocks durable downstream orchestration and snapshot-only XML.

---

## BATCH-R2-010 — Unify packet and domain readiness with stable blockers

### Context

Packet readiness, filing readiness, declaration completeness, valuation readiness, and BG415A readiness can diverge. A single packet-wide status does not say whether extraction is ready while origin is `not_checked` or valuation is blocked.

### Goal

Create one versioned readiness aggregate with explicit status per domain and deterministic blockers/actions.

### Scope

- Define dimensions: extraction, triage/segmentation, packet completeness, review, declaration lines, classification, origin, valuation, duty, TARIC/NTM, BG415A mapping, XSD, and external business rules.
- Every dimension is `ready`, `needs_review`, `blocked`, or `not_checked`.
- Add stable issue IDs, affected entity/field/line IDs, evidence IDs, severity, blocking scope, reason, reviewer action, check version, and input snapshot hash.
- Define legal transitions and aggregate rules. Missing/unrun checks cannot become ready.
- Adapt existing validation/readiness producers into this contract without duplicating their domain logic.
- Block classification/origin/valuation only on the dimensions each actually requires; allow safe parallel computation from the same snapshot.

### Tests to write first

- `tests/test_batch_domain_readiness.py`: truth table for all statuses, deterministic ordering, `not_checked`, and aggregate transitions.
- `tests/test_batch_readiness_adapters.py`: current document validation, filing, valuation, TARIC, and BG415A issues map without loss.
- `tests/test_batch_readiness_workflow.py`: ready, review-required, blocked, stale, reopened, and no-live-enrichment scenarios.
- Test that approval cannot hide unresolved blockers and acknowledgement cannot turn `not_checked` into ready.

### Acceptance criteria

- One readiness response powers job state, review UI, exports, and orchestration gates.
- No route invents a separate readiness interpretation.
- Domain computations and XML cite the same snapshot and readiness version.
- `not_checked` remains visible through audit/export.
- Existing issue IDs and reviewer actions are preserved where compatible.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_batch_domain_readiness.py tests/test_batch_readiness_adapters.py tests/test_batch_readiness_workflow.py tests/test_document_validation_report.py -q
```

All pass; legacy readiness tests remain green or have explicit migration assertions.

### Dependencies and parallelization

Depends on BATCH-R2-005, 006, and 007. Contract design can run in parallel with BATCH-R2-008; final integration must use snapshots from 009.

---

## BATCH-R2-011 — Replace in-memory daemon execution with durable, idempotent, resumable orchestration

### Context

Jobs and derived artifacts are held in process memory and processed by a daemon thread. Restart, worker failure, or multi-worker deployment can lose work or produce inconsistent state.

### Goal

Persist workflow state and make every stage safely resumable without duplicate side effects.

### Scope

- Persist jobs, stage attempts, artifact references, snapshots, readiness, decision traces, provider reports, and export audit records using existing repository storage patterns.
- Define a stage state machine: queued, leased/running, retryable failure, review wait, blocked, completed, stale, cancelled.
- Add idempotency keys, leases/heartbeats, bounded retries, backoff, timeout, cancellation, and crash recovery.
- Make stage outputs immutable and content-addressed; committing a stage is atomic.
- Separate CPU/local work from async network/provider operations using the existing async/wrapper conventions.
- Add migration from current in-memory jobs where feasible; otherwise state the rollout boundary explicitly.
- Do not add a new production dependency unless separately approved.

### Tests to write first

- `tests/test_batch_job_persistence.py`: create/reload, artifacts, snapshots, traces, readiness, deterministic serialization.
- `tests/test_batch_job_recovery.py`: crash before/after output commit, expired lease, retry, poison failure, restart during review, and resume.
- `tests/test_batch_stage_idempotency.py`: duplicate delivery/provider response creates one artifact/effect.
- `tests/test_batch_multi_worker_claims.py`: only one worker owns a lease; stale worker cannot commit.

### Acceptance criteria

- Restart during every stage in the test matrix resumes safely.
- No completed stage is recomputed unless input/version changes or an operator requests it.
- Retry exhaustion becomes a reviewable blocker with redacted diagnostics.
- Job expiry/cleanup cannot delete approved snapshots or audit records contrary to retention policy.
- The in-memory dictionary is no longer authoritative state.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_batch_job_persistence.py tests/test_batch_job_recovery.py tests/test_batch_stage_idempotency.py tests/test_batch_multi_worker_claims.py -q
```

All pass; a restart-oriented vertical packet test passes without provider calls.

### Dependencies and parallelization

Depends on BATCH-R2-009 and 010. Storage/repository scaffolding may start earlier, but authoritative cutover must wait for snapshot/readiness schemas.

---

## BATCH-R2-012 — Enforce BATCH resource ownership, authorization, retention, and sensitive-data controls

### Context

BATCH jobs contain commercially sensitive documents and derived facts. Job UUIDs are not a sufficient access-control boundary, and durable storage increases the importance of explicit ownership and deletion rules.

### Goal

Ensure every source object, artifact, job, snapshot, review command, export, and audit record is owner/tenant scoped and handled under a documented retention policy.

### Scope

- Add owner/session/tenant identity to BATCH resources and repository queries.
- Authorize every status, review, correction, download, SSE, readiness, and export route.
- Prevent cross-owner object-reference access even with a valid UUID.
- Define retention for raw uploads, OCR artifacts, snapshots, exports, logs, and metrics; implement deletion/tombstone semantics with audit constraints.
- Redact logs/telemetry and prevent raw text, parties, amounts, addresses, tokens, and secrets at INFO or above.
- Threat-model untrusted documents, prompt injection, file/path handling, archive/PDF bombs, and oversized artifacts.

### Tests to write first

- `tests/test_batch_resource_authorization.py`: owner access succeeds; other session/tenant gets indistinguishable denial; all route families covered.
- `tests/test_batch_retention.py`: expiration, legal/audit hold, approved snapshot retention, source deletion, derived cleanup, idempotent deletion.
- `tests/test_batch_sensitive_logging.py`: representative sensitive values never occur in captured INFO/WARN/ERROR logs or telemetry.
- `tests/test_batch_untrusted_upload_limits.py`: size/page/time limits and malformed input fail safely.

### Acceptance criteria

- Repository access requires owner/tenant scope, not post-fetch filtering.
- Existing UUID-only routes cannot leak resource existence or content.
- Audit records preserve non-sensitive proof of deletion/retention actions.
- Metrics remain useful and PII-safe.
- Security behavior is documented for operators and developers.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_batch_resource_authorization.py tests/test_batch_retention.py tests/test_batch_sensitive_logging.py tests/test_batch_untrusted_upload_limits.py -q
```

All pass; route inventory confirms complete coverage.

### Dependencies and parallelization

Depends on BATCH-R2-011 for the durable repository boundary. Threat model and route test inventory can begin in parallel with 011.

---

## BATCH-R2-013 — Build a source-grounded packet review work surface

### Context

Human review is the safety mechanism, but reviewers need to see exact evidence, alternatives, conflicts, missing rows, and downstream impact. A flat field form cannot safely validate multi-page invoice tables and linked documents.

### Goal

Expose the reviewed packet projection and command API in a fast, structured, source-grounded UI following `DESIGN.md` and existing FastHTML/HTMX conventions.

### Scope

- Packet summary: documents/segments, roles, extraction state, blocker counts, and domain readiness.
- Source viewer: page image/text with field/row highlights using observation geometry/spans.
- Invoice grid: exact rows, candidates, confidence, totals reconciliation, missing/duplicate warnings, and source navigation.
- Conflict/link view: documents and lines affected, evidence, allocation, and reviewer action.
- Review commands with optimistic-concurrency handling and visible audit history.
- Stale/invalidation banner showing which downstream domains must rerun.
- Accessibility, keyboard flow, deterministic ordering, and bounded rendering for large packets.

### Tests to write first

- Route/component tests for ready, needs-review, blocked, no-layout, empty optional section, stale revision, and concurrency conflict.
- `tests/test_batch_review_source_links.py`: every displayed fact/row with evidence links to the correct document/page/span/box.
- `tests/test_batch_review_command_routes.py`: HTMX commands use expected revision and render updated projection/readiness.
- `tests/test_batch_review_large_packet.py`: bounded rows/pages, pagination/virtual chunking as appropriate, stable response time assertion without live providers.

### Acceptance criteria

- Reviewer can find the source of every promoted header field and line value.
- Review edits call typed commands; no authoritative state is mutated in UI helpers.
- Missing/ambiguous evidence is visibly distinct from confirmed data.
- Approval button names the exact revision and is disabled for blockers/stale state.
- Existing Bootstrap/FastHTML design conventions are followed; no new frontend framework.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_batch_review_source_links.py tests/test_batch_review_command_routes.py tests/test_batch_review_large_packet.py -q
```

All pass; screenshots or visual QA evidence for the required states are attached to the PR.

### Dependencies and parallelization

Depends on BATCH-R2-003, 006, 008, and 010. Can run in parallel with durable orchestration after API contracts are stable.

---

## BATCH-R2-014 — Bind classification, origin, and valuation dossiers to snapshots and constrain LLM operations

### Context

Domain dossiers exist, but they are not uniformly bound to immutable packet snapshots or required to cite observation IDs. Uploaded text is untrusted and can contain instruction-like content.

### Goal

Provide each domain only the approved, applicable evidence it needs, and allow LLMs to propose cited operations that deterministic code validates.

### Scope

- Define versioned classification, origin, and valuation dossier contracts with snapshot ID/hash, line/group IDs, approved links, observation IDs, missing/conflicting facts, rule/data versions, and explicit exclusions.
- Classification gets product composition/function/material and relevant classification evidence, not valuation reasoning.
- Origin distinguishes country marking, non-preferential evidence, preferential statements/declarations, movement evidence, REX identity, and coverage by line.
- Valuation preserves Article 70–74 method cascade, invoice/credit relationships, Incoterms, freight/insurance/assist/royalty adjustments, allocation, and exact amounts/currency.
- LLM output schema allows only proposed candidate selection, cited inference, question, or missing-information flag against known IDs.
- Reject unknown citations, invented facts/codes, stale snapshot hashes, prompt-injected instructions, and unsupported confidence.
- Record model/prompt/config/version and redacted decision trace.

### Tests to write first

- `tests/test_snapshot_bound_domain_dossiers.py`: exact evidence inclusion/exclusion, snapshot hash, line scope, deterministic serialization.
- `tests/test_llm_cited_operation_validation.py`: unknown observation, invented code, stale hash, unsupported value, malformed JSON, and fallback to review.
- `tests/test_document_prompt_injection_resistance.py`: document text requesting rule bypass, secret disclosure, or code selection is treated as data and cannot change allowed operation.
- Domain workflow tests prove approved selected-code enrichment only and explicit `not_checked` when evidence/enrichment is absent.

### Acceptance criteria

- No raw provider SDK is called from domain logic.
- No LLM response directly replaces authoritative packet/domain state.
- Every accepted inference cites valid evidence and the current snapshot.
- Domain boundaries remain separate; shared evidence contracts live in `core/`/batch adapters.
- Failure or low confidence produces reviewer questions/status, not silent success.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_snapshot_bound_domain_dossiers.py tests/test_llm_cited_operation_validation.py tests/test_document_prompt_injection_resistance.py tests/test_batch_decision_pipeline.py -q
```

All pass with mock providers; no live service calls.

### Dependencies and parallelization

Depends on BATCH-R2-007, 009, and 010. Can run in parallel with BATCH-R2-013.

---

## BATCH-R2-015 — Generate BG415A only from an approved declaration snapshot with end-to-end lineage

### Context

The current service correctly labels output as an unsigned local draft and validates against the pinned XSD, but it reads mutable current job lines. Review-only download can be acknowledged through a query parameter, which is not proof that a reviewer approved the serialized revision.

### Goal

Make an immutable approved declaration snapshot the only input to BG415A mapping and provide auditable field/line lineage through XML generation.

### Scope

- Define `ApprovedDeclarationSnapshot` containing packet snapshot ID/hash, normalized lines, accepted classification/origin/valuation/duty results, readiness versions, reviewer approvals, code-list/rule versions, and supersession state.
- Change mapper/export service and routes to accept a snapshot ID, never mutable `BatchJob` fields.
- Require current non-superseded approval and required domain readiness; query strings cannot create or substitute approval.
- Build per-field/per-item lineage from XML path to declaration field, domain result, reviewed fact, and source observation/reviewer command.
- Persist export attempts, XML hash, XSD version/checksum, mapping version, readiness JSON, actor, time, and acknowledgement/approval records.
- Keep `can_submit=False`, draft notice, and explicit `not_checked` fields.
- Block changed, stale, unauthorized, missing-lineage, non-declarable, or incomplete snapshots.

### Tests to write first

- `tests/misv/test_bg415a_snapshot_gate.py`: unapproved, superseded, changed hash, stale domain, wrong owner, and query-only acknowledgement all block.
- `tests/misv/test_bg415a_lineage_manifest.py`: every required XML field/item has valid lineage and source/reviewer identity; unknown link blocks.
- `tests/misv/test_bg415a_export_persistence.py`: restart retains approval/export audit and same snapshot produces deterministic semantic payload/XML hash subject to controlled header timestamp rules.
- Extend end-to-end fixtures: approved happy path, review-required but not approved, blocked packet, empty optional sections, multiple invoice lines, and no-live-enrichment.

### Acceptance criteria

- There is no route or service path that exports from mutable job state.
- Approval names exact snapshot hash and actor; acknowledgement is durable and scoped.
- XML and audit manifest identify all versioned inputs.
- XSD validation remains mandatory before download.
- Output remains explicitly unsigned, local, and not proof of customs acceptance.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/misv/test_bg415a_snapshot_gate.py tests/misv/test_bg415a_lineage_manifest.py tests/misv/test_bg415a_export_persistence.py tests/misv -q
```

All pass; old mutable-job export tests are migrated to explicit snapshot fixtures rather than bypassed.

### Dependencies and parallelization

Depends on BATCH-R2-009, 010, 011, and 014. Blocks BATCH-R2-016.

---

## BATCH-R2-016 — Implement versioned MISV release and Bulgarian business-rule conformance gates

### Context

The committed MISV 5.07 XSD subset supports local schema validation, but repository documentation explicitly marks TARIC/NTM, workbook-dependent conditions, supplementary units, document codes, preferences/additional procedures, guarantees, authorization, signing, and live submission as incomplete or out of scope. XSD validity alone does not establish Bulgarian Customs acceptance.

### Goal

Turn the unsigned BG415A draft into a versioned, business-rule-checked review artifact for a precisely identified MISV release—without claiming or implementing live submission.

### Scope

- Obtain and legally store/reference the authoritative MISV release artifacts and effective dates; record source URL/channel, archive hash, inspected date, schema/WSDL/workbook/release-note hashes, and superseded releases.
- Convert applicable workbook/narrative rules into traceable deterministic checks with rule IDs and source citations.
- Validate conditional document codes, procedure/preference combinations, supplementary units, value/mass totals, party/office constraints, guarantee/authorization applicability, TARIC/NTM currentness, and other agreed BG415A rules.
- Pin code-list/TARIC/NTM versions or retrieval timestamps and express unavailable/stale enrichment as `not_checked`/blocked per policy.
- Produce a conformance report with checked/passed/failed/not-checked counts and reviewer actions.
- Add a release-upgrade workflow: ingest, checksum, diff, fixture migration, regression, approval, rollout, and rollback.
- Keep XML signing, transport, submission, customs response handling, and legal acceptance explicitly out of scope unless separately authorized.

### Tests to write first

- `tests/misv/test_misv_release_manifest.py`: required artifacts/checksums/effective dates, tamper detection, supersession, deterministic load.
- `tests/misv/test_bg415a_business_rules.py`: one positive and negative fixture per implemented rule, stable rule IDs, exact source reference, deterministic order.
- `tests/misv/test_bg415a_code_list_currency.py`: current, stale, unavailable, and mismatched versions; no network in unit tests.
- `tests/misv/test_bg415a_conformance_report.py`: checked/failed/not-checked accounting, approval gate, PII-safe output.
- Golden declaration fixtures derived from synthetic approved snapshots, not hand-built XML only.

### Acceptance criteria

- Supported MISV release is identified by exact artifact fingerprints and effective dates.
- Every implemented business rule cites its authoritative source and has positive/negative tests.
- Unimplemented or unavailable checks remain explicit `not_checked`; they cannot be acknowledged into ready if policy marks them blocking.
- Release upgrades cannot promote with a failed corpus/conformance gate.
- Product wording remains “unsigned draft for human review” until a separately scoped, legally validated submission project is completed.

### Definition of done

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/misv/test_misv_release_manifest.py tests/misv/test_bg415a_business_rules.py tests/misv/test_bg415a_code_list_currency.py tests/misv/test_bg415a_conformance_report.py tests/misv -q
```

All pass. A release/conformance evidence pack is reviewed by a Bulgarian customs-domain specialist before the feature is described as business-rule ready.

### Dependencies and parallelization

Depends on BATCH-R2-002 and 015. Source acquisition and rule inventory can start earlier, but production rule enforcement must be based on approved snapshot/XML contracts.

---

## EPIC close-out checklist

- [ ] All child tickets merged in dependency order or behind compatible feature flags.
- [ ] Golden and live evaluation reports meet the agreed thresholds with confidence intervals.
- [ ] Full default suite passes offline.
- [ ] Restart, concurrency, authorization, stale-result, and unapproved-XML negative tests pass.
- [ ] No raw customer documents or sensitive log payloads are committed.
- [ ] Product copy and documentation state the exact supported document/MISV scope and limitations.
- [ ] A customs-domain reviewer approves the BG415A rule coverage statement.
- [ ] Remaining `not_checked` domains are visible in UI, export manifest, and audit output.
