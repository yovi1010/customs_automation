# BATCH Declaration-Grade Reliability Audit

**Repository:** `yovi1010/customs_automation`

**Audited revision:** `1d80a3d3` (`master`)

**Audit date:** 2026-07-11

**Scope:** BATCH upload, OCR, document intelligence, human review, classification, origin, valuation, declaration-line preparation, and BG415A/MISV draft XML.

**Mode:** Read-only technical and product audit. No production behavior was changed.

## Executive decision

The system has a substantial amount of deterministic workflow logic and a large green test suite, but it is not yet possible to claim 95% packet extraction accuracy or declaration-grade continuity.

The main problem is not OCR quality in isolation. It is the loss of evidence and state between layers:

1. Rich OCR layout is produced but is discarded by the active multi-document upload path.
2. Invoice extraction accepts the first partially successful strategy instead of reconciling all evidence against coverage and arithmetic invariants.
3. Reviewer decisions are mixed back into OCR-shaped text instead of becoming immutable reviewed facts.
4. Corrections do not invalidate or deterministically recompute dependent classification, origin, valuation, TARIC, and XML results.
5. Jobs, OCR state, review state, decision traces, and export state are principally process memory, so restarts and multi-worker execution are unsafe.
6. Readiness is split across several contracts and does not consistently express readiness by domain.
7. BG415A output is correctly guarded as an unsigned local draft, but it is built from mutable current job state rather than an approved, versioned snapshot. XSD validity is not equivalent to Bulgarian Customs business acceptance.

The correct next EPIC is therefore not another round of isolated extraction heuristics. It is a declaration-grade evidence and execution spine that preserves layout, makes uncertainty explicit, treats review as a versioned transaction, and allows downstream decisions and XML only from an approved snapshot.

## Confidence statement

At this revision:

- **Internal deterministic test health:** strong. The targeted BATCH/MISV set and full suite pass.
- **Evidence continuity:** weak. The normal upload path loses the richest OCR artifact.
- **Invoice-line recall safety:** weak-to-moderate. Several useful strategies exist, but the stop rule can accept incomplete results.
- **Human-review integrity:** weak. Corrections are mutable and are not tied to downstream invalidation.
- **Operational resilience:** weak. Runtime state is in memory and background execution uses a daemon thread.
- **BG415A local draft generation:** meaningful and guarded, but incomplete by design.
- **95% production claim:** not demonstrated. The current corpus is too small and synthetic, and no statistically defensible live promotion gate was found.

“95% accurate” must be decomposed. A safe launch target is not one blended number:

| Capability | Proposed launch metric |
|---|---:|
| Page/document-family classification, supported Tier-1 families | >= 95% macro F1 on a held-out, packet-level corpus |
| Required header fields, supported Tier-1 families | >= 98% field accuracy |
| Invoice line-item extraction | >= 95% line recall and >= 98% line precision |
| Monetary field exact match after locale normalization | >= 99% |
| Unsafe auto-accept rate | <= 0.2% |
| Auto-accept precision | >= 99.8% |
| Silent loss of OCR pages/tables/reviewed facts | 0 |
| Stale downstream result after an upstream correction | 0 |
| XML generated from an unapproved or changed snapshot | 0 |

These thresholds should be accompanied by sample counts and 95% confidence intervals. Abstention and `needs_review` are expected and should not be treated as failures when the evidence is insufficient.

## What the BATCH module is trying to do

The intended lifecycle is sound:

```mermaid
flowchart LR
    A["Upload packet"] --> B["OCR and layout"]
    B --> C["Page and document triage"]
    C --> D["Structured observations and document facts"]
    D --> E["Packet validation and human review"]
    E --> F["Approved packet snapshot"]
    F --> G["Declaration-line normalization"]
    G --> H["Classification dossier"]
    G --> I["Origin dossier"]
    G --> J["Valuation dossier"]
    H --> K["Declaration readiness"]
    I --> K
    J --> K
    K --> L["BG415A draft mapping and validation"]
```

The repository already contains meaningful pieces for nearly every box: OCR routing, page results, document bundles, validation issues, invoice strategies, reconciliation, declaration lines, classification/origin/valuation workbenches, packet review export, TARIC status, and BG415A XSD validation. The instability comes from incomplete contracts between those pieces, not from a total absence of features.

## Verified critical findings

### P0-1 — Rich OCR layout is dropped by the active upload path

`src/customs_assistant/batch/ocr.py:1765-1780` builds `OcrLayoutArtifact`, including layout-aware output. The page-combination path at `src/customs_assistant/batch/ocr.py:2097-2109` constructs a new `OcrResult` without carrying that artifact. The UI cache at `app/main.py:4363-4369` retains text, page text, and page results only. Packet reconciliation at `app/main.py:4271-4304` calls `DocumentReconciler.reconcile_text(...)`; no production caller of `reconcile_layout_artifact(...)` was found.

**Business effect:** table cells, coordinates, reading order, and geometry do not survive into the normal BATCH review flow. Later stages must reconstruct invoice lines from flattened text/HTML and cannot reliably highlight exact source evidence.

**Required outcome:** every OCR run must persist a versioned, immutable artifact and the normal packet path must consume it. Text is a projection of the artifact, not the primary stored truth.

### P0-2 — A partial early invoice strategy can suppress better evidence

`src/customs_assistant/batch/document_intelligence/reconciler/extractors/goods.py:292-295` marks HTML/grid strategies as stop strategies. At `:367-376`, the plain-row strategy can be skipped when candidates already exist, and at `:416-417` the loop breaks after any accepted candidate from a stop strategy.

There is no required row-coverage, total-reconciliation, or completeness gate before stopping.

**Business effect:** an HTML table that recovers one or two rows can prevent recovery of remaining rows by complementary strategies. The packet can look superficially successful while silently omitting goods.

**Required outcome:** all eligible candidate strategies run or are explicitly skipped for a recorded reason; a deterministic reconciler selects/merges candidates using row coverage, totals, units, descriptions, and conflict rules. Partial success must produce `needs_review`, never silent completion.

### P0-3 — Reviewer-approved goods are reintroduced as synthetic OCR text

`app/main.py:1593-1633` renders reviewer fields into an HTML table. `app/main.py:1658-1662` appends that table to OCR text. The processing gate at `app/main.py:1687-1693` checks a document-level confirmation field rather than a versioned set of reviewed row facts.

**Business effect:** human corrections can be reparsed, duplicated, or lose stable row identity and provenance. The system cannot distinguish machine observation from reviewer decision cleanly.

**Required outcome:** reviewer actions create append-only commands and reviewed observations with stable IDs. OCR remains immutable. A materialized reviewed packet is derived from the command log.

### P0-4 — Corrections can leave classification, origin, valuation, and XML stale

`src/customs_assistant/batch/decision_pipeline.py:301-403` computes declaration lines and all downstream domains in one pass. Review routes mutate job state directly (`app/main.py:5032-5051` and `:5922-5950`). `src/customs_assistant/batch/review_corrections.py:371-414` replaces fact values on a copied bundle but does not bind downstream outputs to a source snapshot.

**Business effect:** a corrected quantity, price, origin statement, Incoterm, or product description can coexist with decisions calculated from the previous value.

**Required outcome:** every approved snapshot has a content hash and revision. Each downstream artifact records that hash. Corrections create a new revision and deterministically invalidate only affected domains; no stale artifact may be shown as current.

### P0-5 — Runtime state is not durable or resumable

`src/customs_assistant/batch/processor.py:423-424` stores jobs in a process-local dictionary; `:483-493` removes them after 120 minutes of inactivity; `:549-553` uses a daemon thread. `app/main.py:1427-1434` keeps OCR, triage, bundle, and task state in module-level dictionaries. Uploaded bytes are persisted separately, but derived state is not a durable workflow record.

**Business effect:** restart, deployment, worker death, or multiple application workers can lose or split review state, decision traces, and exports. Work is not safely resumable and exactly-once behavior is not established.

**Required outcome:** persisted job stages, immutable artifacts, idempotency keys, leases/retries, and resumable stage execution. Sensitive payload retention and deletion must be explicit.

### P0-6 — XML is not tied to an immutable approval boundary

`app/main.py:5356-5382` passes current packet lines and current job-derived metadata to the BG415A export service. `src/customs_assistant/misv/bg415a/job_adapter.py:511-512` reads `job.normalized_declaration_lines` directly. The download route accepts `?acknowledge_review=true` (`app/main.py:5215-5237`), and the setup page constructs that URL automatically for review-only output (`app/main.py:5429-5435`).

The service correctly blocks hard errors, requires acknowledgement for review-only status, validates against XSD, and states `can_submit=False`. The defect is the source boundary: it does not require an immutable approved packet/declaration snapshot and does not prove that approval still matches the values being serialized.

**Business effect:** an unsigned draft can be generated from mutable or changed job state. The audit can say that review was acknowledged without proving who approved which exact data revision.

**Required outcome:** XML mapping accepts only a signed application-level snapshot reference: snapshot ID/hash, reviewer identity, approval time, domain readiness versions, code-list/rule versions, and per-field/per-line source lineage. Query parameters must not constitute durable approval.

## Verified high-priority findings

### P1-1 — Readiness is fragmented

Packet readiness, filing readiness, declaration completeness, valuation readiness, and BG415A readiness are separate views. `src/customs_assistant/batch/packet_readiness.py:108-127` can mark a packet approved while preserving unresolved issue IDs, and the production workflow does not consistently use this method. The decision pipeline proceeds through all domains after the document confirmation gate.

Use one versioned readiness contract with separate dimensions:

- extraction
- document identity/segmentation
- packet completeness
- classification
- origin
- valuation
- TARIC/NTM enrichment
- declaration mapping
- XML/XSD
- external business-rule validation

Every dimension must be `ready`, `needs_review`, `blocked`, or `not_checked`, with stable blockers and reviewer actions.

### P1-2 — Provenance is too coarse for source-grounded review

`EvidenceProvenance` (`src/customs_assistant/core/models.py:499-522`) includes document, page/table/row/line, excerpt, and confidence, but not stable observation IDs, character/token spans, geometry, extractor run/version, source hash, prompt/model version, or supersession. OCR token/cell/artifact models (`src/customs_assistant/batch/ocr_quality.py:223-372`) lack enough identity and span links to support immutable evidence lineage. The minimal HTML table parser in `src/customs_assistant/batch/ocr.py:109-147` ignores attributes, losing rowspan/colspan semantics.

### P1-3 — Exact numeric meaning is weakened by float contracts

Goods candidates, structured line items, declaration quantities, and processed monetary fields use `float` in public workflow contracts (including `src/customs_assistant/core/models.py:1477-1514`, `src/customs_assistant/batch/declaration_lines.py:557-608`, and `src/customs_assistant/batch/models.py:740-758`). Later conversion via `Decimal(str(value))` cannot restore digits or locale meaning already lost.

Store raw token text, normalized decimal string/`Decimal`, currency, scale, locale decision, and ambiguity flags. Never compare money using binary floating point.

### P1-4 — Cross-document links collapse real relationships

`DocumentLink` (`src/customs_assistant/core/models.py:1318-1350`) links source and target filenames but lacks invoice/line targets, allocation, candidate-vs-approved status, and reviewer decision. `_links_by_source` in `src/customs_assistant/batch/declaration_lines.py:2566-2588` retains one strongest link per source filename.

This is insufficient for packets with multiple invoices, split transport charges, certificates covering subsets of lines, or conflicting references.

### P1-5 — LLM dossiers are not observation-constrained

The classification dossier and prompts carry useful context, but facts/candidates are not required to cite immutable observation IDs or snapshot hashes (`src/customs_assistant/batch/declaration_classification.py:84-160`, `:709-899`). System prompts do not consistently state that uploaded document content is untrusted and that embedded instructions must be ignored (`src/customs_assistant/classification/classifier.py:200-235`; `src/customs_assistant/batch/structured_extraction.py:69-76`, `:2455-2503`).

LLMs should propose operations against known IDs, not return a replacement truth object. Outputs with unknown citations, unsupported values, or values outside candidates must fail closed to review.

### P1-6 — No defensible evidence for a 95% production claim

The current tests are broad and valuable, including exact invoice-line assertions, but the visible packet matrix is small and synthetic. Five synthetic invoice families cannot estimate production accuracy by supplier template, scan quality, language, document family, multi-invoice structure, and OCR/provider version. The existing quality aggregation lacks confidence intervals, calibration assessment, and a protected live promotion gate.

The corpus must be packet-level, held out, stratified, redacted, and versioned. It must measure silent omission separately from visible `needs_review` abstention.

### P1-7 — Sensitive BATCH resources lack a clear ownership boundary

`BatchJob` does not carry a session/tenant owner and routes retrieve jobs by job UUID without a consistent authorization check. UUID entropy is not an access-control model. Durable storage work must include tenant/session scoping, authorization tests, redacted logs, retention, and deletion.

## BG415A and Bulgarian Customs readiness

The repository’s own MISV documentation is appropriately conservative:

- `docs/misv_bg415a_draft_export.md` describes a local, unsigned draft.
- `docs/misv_bg415a_limitations.md` lists deferred or `not_checked` business rules.
- `docs/misv_bg415a_schema_provenance.md` records a local MISV 5.07 source bundle and committed XSD subset.
- `docs/misv_bg415a_field_mapping.md` documents current mappings and gaps.

Current positive controls include:

- explicit draft-only notice and `can_submit=False`
- deterministic mapper/readiness contracts
- blocked vs review-only states
- XSD validation
- schema checksums
- audit metadata for export attempts

Current declaration-grade gaps include:

- item-level invoice-line serialization semantics are deferred
- current TARIC/NTM and conditional document-code rules are not fully enforced
- supplementary-unit rules are not fully enforced
- workbook-dependent rules are not fully enforced
- preference/additional-procedure/guarantee/authorization rules are incomplete
- signing, submission, BG906A responses, rejection handling, and amendment lifecycle are out of scope
- export state is not durable and is not bound to an approved snapshot

Therefore the correct product claim is: **the application can produce a guarded BG415A/MISV 5.07 unsigned local draft that may pass the committed XSD subset. It cannot yet claim a customs-acceptable or submission-ready declaration.**

The external specification must be treated as a moving dependency. A release manifest, official-source fingerprint, effective dates, code-list versions, and regression suite are required for every supported MISV release.

## Assessment of issues #419–#440 and PRs #441–#463

The sprint materially improved the repository. It added regression reporting, decision traces, deterministic evidence roles, primary-invoice scoring, file/segment semantics, raw text/table metadata, invoice strategy selection, description cleanup, numeric parsing, invoice totals/credit notes, synthetic fixtures, support evidence, legal-function policy, reliability levels, valuation/origin/classification dossiers, declarability guards, selected-code enrichment, candidate comparison, provider controls, and fixes for reviewed invoice goods.

Those changes should be retained. The issue is that several are local islands rather than a continuous contract:

- Decision traces are attached to in-memory jobs, not durable snapshots.
- Raw layout metadata is preserved in some contracts but the main upload path still drops the canonical layout artifact.
- Strategy infrastructure exists, but stop-on-any-candidate remains unsafe.
- Review fixes improve one recurring path but still convert reviewer data into reparsed HTML.
- Reliability labels exist, but there is no production-calibrated promotion policy.
- Domain dossiers exist, but they are not snapshot- and observation-ID constrained.
- XML mapping is guarded, but it is not approval-snapshot-only.

The supplied 21-ticket backlog had the correct architectural diagnosis. It should not be implemented verbatim because parts overlap with #419–#463. The companion issue bundle consolidates it into 16 remaining tickets, each aimed at closing an observed end-to-end gap rather than rebuilding completed mechanisms.

## Target architecture

```mermaid
flowchart TD
    U["Uploaded source object + SHA-256"] --> O["Immutable OCR/Layout Artifact"]
    O --> P["Page observations"]
    P --> C["Document/segment candidates"]
    P --> R["Row and field candidates"]
    C --> V["Versioned reviewed packet projection"]
    R --> V
    X["Append-only review commands"] --> V
    V --> S["Approved Packet Snapshot ID + hash"]
    S --> DL["Normalized declaration lines"]
    S --> CD["Classification dossier"]
    S --> OD["Origin dossier"]
    S --> VD["Valuation dossier"]
    DL --> RD["Central domain readiness"]
    CD --> RD
    OD --> RD
    VD --> RD
    RD --> DS["Approved Declaration Snapshot"]
    DS --> M["BG415A mapper + semantic rules"]
    M --> XSD["XSD validation"]
    XSD --> E["Unsigned draft + lineage manifest"]
```

Core invariants:

1. Uploaded bytes and OCR artifacts are immutable and content-addressed.
2. Every observation has a stable ID and exact source span/geometry where available.
3. Machine candidates never overwrite source observations.
4. Human review is append-only, attributable, and concurrency-safe.
5. Every derived artifact declares its input snapshot hash and algorithm/config version.
6. Upstream changes invalidate affected downstream artifacts.
7. No stage interprets missing or unrun evidence as success.
8. No XML is generated from mutable job state.
9. LLMs may rank or propose; deterministic code validates and promotes.
10. Metrics distinguish correct extraction, abstention, reviewer correction, and silent error.

## Recommended execution sequence

| Wave | Tickets | Outcome |
|---|---|---|
| 0 | BATCH-R2-001 | Measurable baseline and protected golden corpus |
| 1 | BATCH-R2-002, 003, 004 | Live promotion gate, durable layout evidence, observation/numeric contracts |
| 2 | BATCH-R2-005, 006, 007 | Calibrated triage, coverage-driven invoice extraction, cross-document graph |
| 3 | BATCH-R2-008, 009, 010 | Transactional review, snapshots/invalidation, central readiness |
| 4 | BATCH-R2-011, 012, 013 | Durable execution, resource security, source-grounded UI |
| 5 | BATCH-R2-014, 015 | Snapshot-bound dossiers and BG415A export |
| 6 | BATCH-R2-016 | MISV business-rule/release conformance and continuous regression intake |

Wave 1 tickets can run in parallel after the metric contract is frozen. Extraction and cross-document work can then run in parallel against the same observation contract. UI work should wait for the review/readiness contracts, not for all extraction tuning. MISV semantic conformance must follow snapshot-bound export so that rules are tested against immutable inputs.

## Verification performed

Commands:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/test_batch_invoice_atr_review_regressions.py tests/test_batch_commercial_invoice_table_extraction.py tests/test_document_reconciliation_v2.py tests/test_batch_bundled_pdf_detection.py tests/test_batch_ocr_layout_artifacts.py tests/test_document_triage_classifier.py tests/test_batch_processor_document_bundle_pipeline.py tests/test_document_validation_report.py tests/test_batch_decision_pipeline.py tests/regression/test_packet_regression.py tests/misv -q
```

Result: **392 passed in 66.62s**.

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests -q
```

Result: **3320 passed, 4 skipped, 20 warnings in 201.89s**.

No live OCR, LLM, TARIC, or external network provider was called by these tests.

## Limitations of this audit

- No real customer documents were inspected or committed.
- No statistically representative production corpus was available, so production accuracy was not estimated.
- No live OCR/LLM benchmark was run.
- No declaration was submitted to Bulgarian Customs, and the repository correctly contains no live submission workflow.
- The exact official MISV business-rule bundle and effective code lists must be re-verified with Bulgarian Customs before any submission-readiness claim.
