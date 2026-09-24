# BATCH implementation plan: Mistral OCR + GPT-6 Luna

Date: 23 September 2026
Status: historical developer handoff from 23 September; implementation and follow-up fixes are now recorded in the [24 September release summary](packet_workflow_release_2026-09-24.md). The original plan and evaluation below are preserved as historical evidence, not current completion claims.
Repository: `C:/Users/vikto/Desktop/Taric/customs_automation`
Reviewed baseline: `61480c0d93426ca6fd0aaadeb8076e4f544d8a96` plus the retained working-copy reliability changes described below.

## 1. Decision and scope

Keep the current BATCH upload, scan, review, draft, calculation and export journey. Improve the internals through small changes to existing providers, evidence contracts and workflow adapters.

The target pipeline is:

```mermaid
flowchart TD
    A[Uploaded original files] --> B[Mistral OCR: text, HTML tables, blocks]
    B --> C[Canonical evidence with stable source IDs]
    C --> D[Luna: triage and structured extraction]
    D --> E[Existing DocumentBundle and observation contracts]
    E --> F[Validation and material packet comparisons]
    F --> G[Revision-bound classification, origin and valuation dossiers]
    G --> H[Luna recommendations with retrieved rule evidence]
    H --> I[Existing domain checks, TARIC measures and duty calculations]
    I --> J[Editable draft with citations and review status]
    C --> K[One targeted image reread when needed]
    K --> D
```

Use `mistral-ocr-latest` for the initial OCR integration, recording the requested and returned model identity. Use `gpt-6-luna` for BATCH LLM extraction, ambiguous document triage, semantic packet review, classification recommendations and origin reasoning. Keep mathematical calculations, official-code validation, strict origin eligibility, source identity and review transitions deterministic.

This is not a global search-and-replace of Gemini or a new declaration engine. Existing non-BATCH uses remain outside scope. No new model provider, frontend framework, vector database, filing subsystem or XML format is required.

Success means more complete, correctly sourced drafts with fewer unnecessary questions. It does not mean hiding uncertainty or making every packet appear ready.

## 2. Evidence available for this plan

### Current source review and historical audit

The attached `BATCH_MVP_Audit.pdf`, dated 22 September, is evidence about a prior working copy. Its recommendations are not instructions to execute. Its former Mistral outage is not assumed to persist: the user reported resolution and this evaluation successfully called Mistral again.

The audit's money parsing, unknown-document extraction, long-document coverage, party comparison, named-place comparison and semantic-status defects were checked against current code. Focused offline probes reproduced F02-F08 after experiment cleanup. F09 was checked through the route and handoff logic; no fresh browser acceptance test was performed.

### Bounded live evaluation

Only SET_6 and SET_8 are authorized for this evaluation. These exercise a mixed invoice/credit/correspondence/photo attachment and shared-description goods rows with different prices and packaging. The runner fixes the packet allowlist, uses sequential requests, disables automatic retries, caches completed requests and never sends a third packet.

The probe calls the official APIs from an external evaluation script. It is not installed in the application and does not establish production integration correctness. It uses Mistral OCR followed by Luna strict JSON extraction, medium reasoning, no tools and `store=False`. It does not test final customs classification, preferential eligibility, duty selection or browser-to-export behavior.

Final measured results are recorded in Appendix A. No production-quality accuracy percentage should be inferred from two familiar packets.

### Verified SDK integration gap

The installed versions inspected were `mistralai 1.12.4`, `openai 2.30.0`, `pydantic 2.12.5` and `httpx` already present in the project. The repository permits `mistralai>=1.0.0,<2.0.0`.

An actual Mistral response for SET_8's invoice contained 17 blocks with coordinates. Validating it through the installed SDK's `OCRResponse` discarded the blocks; adapting it with the current application produced zero block/cell bounding boxes. The installed OCR call signature also does not expose `include_blocks`. This is an integration defect independent of Luna quality.

The raw table objects returned HTML content but no individual cell rectangles. Source block geometry is useful; exact cell geometry must not be promised merely because table HTML exists.

## 3. API choices

### Mistral: use the OCR endpoint, retain its structural output

The documented OCR API provides separate HTML tables and source blocks. Map table placeholders back to table content, and preserve extracted headers and footers. Request block output explicitly; do not rely on an alias's changing defaults. [OCR guide](https://docs.mistral.ai/studio/document-processing/basic_ocr) · [OCR API reference](https://docs.mistral.ai/api/endpoint/ocr)

Proposed request profile, successfully exercised through HTTP in this evaluation:

```json
{
  "model": "mistral-ocr-latest",
  "table_format": "html",
  "include_blocks": true,
  "confidence_scores_granularity": "block",
  "include_image_base64": false,
  "extract_header": true,
  "extract_footer": true
}
```

The document payload is supplied separately from retained original bytes. The application should not create publicly accessible document URLs. Keep original files for previews and targeted image reads.

**Implementation choice:** isolate a typed, async HTTP adapter for this endpoint using the existing `httpx` dependency, behind the existing OCR entry point. This avoids expanding the Mistral dependency pin across the application just to retain new fields. Do not introduce raw HTTP into domain logic. An SDK upgrade may replace this adapter later, but requires its own compatibility evidence and is not a prerequisite for this plan.

Map `content` and `top_left_x/top_left_y/bottom_right_x/bottom_right_y` into existing block text and geometry. Preserve page dimensions, zero-based provider page index versus one-based application page number, orientation, HTML and provider usage. Do not manufacture confidence when the service returns null.

### Mistral annotations and Q&A: not part of the default pipeline

Annotations add an LLM interpretation stage after OCR. Document annotations use OCR Markdown and the first eight extracted image regions; BBox annotations interpret extracted images/figures. They are not a guarantee of coordinates for every extracted business field. [Annotations documentation](https://docs.mistral.ai/studio/document-processing/annotations)

Document Q&A likewise combines OCR with a language-model step. [Document Q&A documentation](https://docs.mistral.ai/studio/document-processing/document_qna)

Since Luna is the chosen interpretation model, omit both features initially. Paying for overlapping interpretation would add another source of disagreement and complicate provenance. Retain the possibility of a separately evaluated visual-figure reader only if a concrete unmet need appears.

### OpenAI: Responses API and strict output contracts

Luna supports image input and Structured Outputs. Standard short-context prices are $0.10/M input tokens and $0.50/M output tokens; longer prompts have different rates. Record metered usage rather than estimating from PDF file size. [Luna model documentation](https://developers.openai.com/api/docs/models/gpt-6-luna)

Use `AsyncOpenAI` inside the existing provider abstraction, `model="gpt-6-luna"`, `reasoning={"effort":"medium"}` initially, and `text.format` with a strict JSON schema generated from a compatible Pydantic contract. Do not send legacy temperature parameters without explicit capability support. Budget reasoning and visible output together. Treat refusal, incomplete output, timeout, invalid schema and unknown citation IDs as explicit failures or review states, never empty success. Strict JSON does not guarantee factual correctness. [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs) · [Reasoning](https://developers.openai.com/api/docs/guides/reasoning)

Ordinary extraction sees OCR evidence. Targeted recovery can send the original page image or bounded PDF pages through the same abstraction. PDF input can include text and page images; preserve the mapping back to original page numbers. [File inputs](https://developers.openai.com/api/docs/guides/file-inputs)

Set `store=False` for extraction requests. This is not equivalent to zero data retention; deployment must use the organization's agreed retention and regional processing configuration. Keep private evidence out of routine logs. [Data controls](https://developers.openai.com/api/docs/guides/your-data)

## 4. Reuse the existing architecture

| Responsibility | Existing surface to extend |
|---|---|
| Upload, OCR queue, preview, finalization | `app/main.py`; `batch/ocr.py`; `batch/ocr_queue.py` |
| Source pages, tables, geometry, durable cache | `batch/ocr_quality.py`; `batch/ocr_artifacts.py` |
| Model selection and requests | `core/config.py`; `core/llm_providers.py`; `core/extraction_profiles.py` |
| Triage and document segmentation | `batch/document_intelligence/triage.py`; existing reconciler/segmentation paths |
| Extraction, evidence chunks, candidate inventory and repair | `structured_extraction.py`; `extraction_editor.py`; `extraction_evidence.py`; `extraction_candidates.py`; `extraction_candidate_fusion.py`; `extraction_coverage.py`; `targeted_extraction_repair.py` in document intelligence |
| Immutable source facts and exact values | `core/observations.py`; `batch/document_intelligence/models.py` |
| Validation and user questions | existing `DocumentValidationEngine`; `packet_consistency.py`; `packet_comparison.py`; `conflicts.py` |
| Line and group identity | `batch/declaration_lines.py`; `batch/declaration_line_grouping.py` |
| Domain context and orchestration | `batch/domain_dossiers.py`; `batch/decision_pipeline.py` |
| Classification | `classification/classifier.py`; `batch/declaration_classification.py` |
| Origin | `origin/engine.py`; `origin/non_preferential_lite.py`; `origin/deterministic_evaluator.py`; `batch/declaration_origin.py` |
| Valuation, duty and regulatory data | `batch/declaration_valuation.py`; `batch/duty_treatment.py`; `core/duty_service.py`; existing content repository and TARIC adapters |
| Source inspection and draft | `app/pages/batch_flow/source_review.py`; `evidence_preview.py`; `draft.py`; `routes.py` |

Do not add an independent JSON-to-declaration pipeline beside `DocumentBundle`. Normalize Luna responses into the current observation/candidate contracts and preserve the existing snapshot, review-command, job persistence and export mechanisms.

## 5. Data contract and extraction behavior

### Source identity

Create source IDs in application code before prompting Luna. Each returned field must select a supplied source ID and an exact evidence span. Reject references outside the current packet and revision. Distinguish reference existence from evidence actually supporting the field.

Use `ObservationSource`, `Observation`, `ObservationDerivation`, `ObservationCandidate`, `ReviewedObservationFact` and `ExactCustomsNumber`. Extend these contracts additively only when a reviewed requirement cannot be expressed. Do not invent source spans for image-only evidence: use the existing candidate/provenance envelope with explicit geometry/grounding availability until a verified span exists.

Required information, across existing contracts:

| Information | Required behavior |
|---|---|
| File/document/page identity | Content hash, original file identity, logical document ID, physical page, source region |
| Field meaning | Canonical field key and role/scope; seller, shipper and carrier remain different roles |
| Values | Raw printed token plus normalized value; exact decimal strings and `Decimal` for calculations |
| Numeric semantics | Quantity/unit, price/basis unit and denominator, currency, package count/type, weight/unit kept separate |
| Row semantics | Goods, credit, charge, subtotal, total, note or unresolved; preserve inventory and exclusion reason |
| Confidence | Reader confidence and interpretation/grounding state separately; no invented measured accuracy |
| Derivation | Printed versus normalized versus converted/calculated; link parent observations and formula version |
| Review | Explicit unresolved/contradictory/unreadable state, alternatives and suggested action |
| Reproducibility | Provider/model, schema/prompt/parser/profile versions, page coverage, usage and timing |

The runtime cache key must include source hash and processing profile. Changes to OCR model/options, parser, schema or extraction prompt invalidate the affected artifacts. Never reinterpret an old coordinate system as if it came from the new profile.

### Tables and row preservation

Preserve original HTML plus a canonical cell grid, including empty cells, `rowspan`, `colspan`, repeated headers, source sequence and continuation across pages. The current `_HtmlTableParser` ignores attributes; fix this before treating its grid as authoritative.

Shared description cells may support two goods rows. A goods row's source identity must not collapse merely because its description equals another row's. A credit or invoice total must not become another goods line.

Let Luna interpret row roles from the complete table, header and footer context. Validate the proposed disposition against source evidence, arithmetic and existing coverage inventory. Narrow deterministic label patterns must not be the only way to accept a well-grounded non-goods disposition. Where role remains uncertain, retain an unresolved row for review instead of silently dropping it or counting it as goods.

Keep raw evidence available to later reasoning. Do not serialize accepted JSON back to plain text and ask another extractor to rediscover it.

### Coverage and bounded recovery

Use the existing evidence-pack and coverage contracts for every relevant page, not only invoice tables. Each region must be processed, intentionally excluded with a reason, or explicitly unchecked. Replace first-N-character truncation with chunks and deterministic merging.

Include table headers and units in each continuation chunk. Carry logical-document context across chunk boundaries. Deduplicate by source identity, not description similarity. Use a bounded semaphore for independent document extraction, then a deterministic ordered merge into the shared bundle.

Default recovery proposal: one targeted Luna vision reread for missing rows, unreadable material fields or conflicting interpretations. No repeated broad whole-packet prompts. Original and reread observations coexist; disagreement remains visible. OCR failures retain readable neighboring pages and a usable partial draft, with failed pages clearly marked.

## 6. Triage and material mismatches

Keep document type, legal function and extraction confidence distinct. A health certificate may contain useful goods observations without establishing origin. A technical letter can remain `unknown` while contributing composition or grade evidence.

Preserve existing guardrails for primary-invoice selection, prior declarations, A.TR, certificates and transaction scope. Use Luna to resolve ambiguous families and logical boundaries; do not create another invoice because its number appears in a reference or repeated letterhead.

Produce one canonical comparison result consumed by job state, review UI and export. Compare all observations of the same role within the same transaction. Do not automatically equate or conflict different roles.

| Situation | Default presentation |
|---|---|
| Equivalent units after an explicit valid conversion | Match; preserve conversion evidence |
| Seller differs from shipper | No mismatch solely from the different roles |
| Different authoritative seller identifiers in one transaction | Material question with both sources |
| Same Incoterm code but different named place | Review question when both refer to the contractual named place |
| Invoice amount differs from packing-list amount that is not a value field | No monetary mismatch; correct the field-role interpretation |
| Goods subtotal minus separately evidenced credit equals invoice total | Reconciled adjustment, not an unexplained total mismatch |
| Equal package totals but different package descriptions | Informational unless packaging meaning, allocation or declaration inputs are affected |
| Missing optional phone/address detail | Detail view, not a blocking question |
| Missing composition needed to distinguish tariff candidates | One actionable classification question citing what is known |
| Missing origin proof | Domain-specific missing evidence; keep extracted goods and other available results |
| Semantic review failed or skipped | Explicit `not_checked` component status; preserve completed checks |

Materiality should be an explicit, typed decision derived from affected fields/domains, source authority and transaction links. Luna may propose an explanation but may not suppress a hard numeric/identifier conflict without a supported reconciliation. Keep suppressed/informational issues in the audit history. Deduplicate by affected fact and decision, not merely by message text.

Do not expose every model review note directly as a question. The live extraction probe already generated packaging/damage notes that require materiality review before becoming user-facing work.

## 7. Context, reasoning and duty calculation

### Context construction and retrieval

Continue using snapshot-bound domain dossiers. Include only relevant line/group facts, linked documents, source IDs, missing/conflicting facts, provenance and retrieved rule versions. Reuse the existing product evidence profile and entity graph for cross-document association. A matching description alone must not merge transactions or establish line identity.

Build classification context from description, composition, grade, processing, physical form, use and specifications. Keep valuation-only amounts and unrelated party details out unless they matter to the decision. Retrieve relevant nomenclature candidates/notes, BTI/ECJ evidence through current services. Retain candidate rejection reasons and verify proposed codes against the official candidate set.

For long technical documents, retrieve source chunks by product/reference and required attribute, not only document type. A summary is a convenience, never the sole retained evidence. If a critical attribute is missing, one targeted original-source read should be possible. Retrieval failures and skipped regions must be `not_checked`, not treated as absence of a legal requirement.

### TARIC reasoning with Luna

Change the BATCH classification provider configuration to Luna through `TARICClassifier` and its existing workbench. Preserve the official-candidate validation and confidence gates. Require proposed code, alternatives, differentiating attributes, observation citations, rule citations and unresolved questions. A valid-looking 10-digit string is not proof of a valid current TARIC code.

### Origin reasoning with Luna: actual BATCH integration is required

The current BATCH preferential-origin path calls `determine_declaration_origin_preference`, which is deterministic. Merely changing `CUSTOMS_ORIGIN_MODEL` changes other origin calls but does not add Luna reasoning to this BATCH path.

Add a bounded recommendation step at the existing batch/origin boundary using the origin dossier and existing domain service interfaces. Implement the reasoning in `origin/`, exposed through a typed result to the batch adapter. Reuse applicable `OriginEngine`/non-preferential services; do not invoke a broad conversational session or share private internals across domains.

The recommendation should distinguish stated country of origin, supported non-preferential origin, potential preference, movement/free-circulation evidence and missing evidence. It must cite source facts and retrieved rules and may abstain. Keep the deterministic preferential evaluator and evidence requirements as enforcement. A model recommendation never silently changes a missing/unsupported eligibility result into an entitlement.

REX identity alone is not sufficient origin proof; A.TR is not interchangeable with proof of preferential origin. Conflicts between model interpretation and domain checks become a reviewer question. Do not infer origin from dispatch or seller location.

### Valuation and duty

Luna can identify cost semantics, evidence and unresolved inputs. Preserve the valuation method cascade and deterministic calculation services. Retrieve rates/measures with effective date, import geography, proposed code, origin, procedure, additional codes and evidence conditions through existing adapters.

Amounts use `Decimal`, explicit currency conversions and source-linked allocations. Price per tonne must be reconciled with mass, not multiplied by box count. Missing freight is not zero. Missing rate lookup is not zero duty. A hypothetical scenario must name its assumptions and must not populate an unconditional final duty field.

Return the selected rate/measure identifiers, date, calculation basis, formula and evidence conditions alongside each duty result. Recompute dependent results after source, code, origin, date or reviewer changes. Preserve partial results from unaffected domains.

### Draft access and approval

Keep the same user-visible stages. Separate entering a draft, provisional calculation, export of an incomplete draft and explicit domain approval. Do not make opening or calculating a draft implicitly approve all source facts.

The retained scan reliability change currently blocks on any failed uploaded file. Adjust this policy deliberately in the draft-completion ticket: failed pages remain failed, but an optional failed supporting file should not erase usable invoice lines. Never restore the old behavior that marked failed OCR as completed triage.

## 8. Citations in the draft

Use existing source cards, draft evidence route and crop renderer. For every material prefilled field and goods row, show an accessible source action beside the value. Start with document/page/excerpt; add highlighted block/table regions when geometry is verified.

Resolve source IDs to geometry in application code. The model selects evidence; it does not supply authoritative pixel coordinates. A table block may be highlighted as a whole if individual cell rectangles are unavailable. Label this honestly as a table-level source.

Replace fragile exact-excerpt-only crop lookup with stable source-region lookup, while retaining content-hash, packet/session authorization, revision and page-range checks. Preserve safe fallback to the original page for duplicated excerpts, rotation, missing dimensions or uncertain geometry. Test pixel-to-PDF transformations against original crop boxes and rotation; do not assume rendered OCR images share the PDF coordinate space.

Support three different citation presentations:

- Printed field: source document, page, region and printed text.
- Derived field: source inputs, conversion/formula and rounding; opening each input is possible.
- TARIC/origin/duty recommendation: document evidence plus retrieved rule/measure evidence, effective date and status.

Reviewer corrections remain separate audited facts. Export retains source IDs, document/page labels and derivation, even when an offline workbook cannot open the authenticated preview URL. Do not insert access tokens in workbook links.

## 9. Audit defects to carry forward

| ID | Current assessment | Required treatment |
|---|---|---|
| F01 | Historical 429 outage is no longer reproduced in the live API probe. Active fallback/recovery wiring still needs an integration test. | Bound queue/retry behavior; use actual upload-path failure tests and one targeted alternate read. |
| F02 | Reproduced: `USD810/MT` is treated differently from `USD 810/MT`. | Separate currency, amount and price basis; prefer typed source cells; retain real weight-as-money protection. |
| F03 | Reproduced: adjacent whitespace-separated values are consumed as one number. | Bounded numeric grammar and exact-value helpers; test grouped spaces and column boundaries. |
| F04 | Reproduced unknown schema remains extremely narrow; source path can block unknown extraction. | Generic typed observations with provisional use; unknown type must not discard useful visible context. |
| F05 | Reproduced: distinguishing tail fact omitted by 12,000-character input limit. | Complete region coverage and chunk merging, with targeted retrieval and explicit unchecked regions. |
| F06 | Reproduced: named-place disagreement is absent from the Incoterm comparison. | Compare contractual code/place separately; avoid confusing destination with contractual named place. |
| F07 | Reproduced: meaningful party token additions match; same-role contradictions differ between comparison layers. | Identifier-aware equivalence, possible-alias state and one canonical comparison result. |
| F08 | Reproduced: failed semantic review merges into `ready` without stage outcome. | Persist per-stage success/disabled/failed state separately from issue severity. |
| F09 | Current source still couples calculation and approval. | Explicit provisional calculation over a revision, retaining approval requirements for final decisions. |
| N01 | Current HTML fallback drops merged-cell attributes. | Preserve spans and source row identity. |
| N02 | Installed SDK drops actual OCR block geometry; existing adapter expects different keys. | Typed adapter for actual payload; geometry contract replay tests. |
| N03 | Earlier Gemini experiment reported credit/total rows re-entering as goods downstream; narrow first-cell label code remains. | Retest with new observations; fix row disposition/fusion rather than hiding rows in transcription. |
| N04 | OpenAI adapter uses GPT-5-specific routing and does not enforce JSON in its Responses branch. | Capability-aware Luna Responses support and schema-constrained contracts. |

A stronger model does not remove any of F02-F09 or N01-N04 by itself.

## 10. Ordered developer work packages

Each package must ship as a narrow patch with tests. New test filenames below are proposed; existing filenames are listed where verified. No branch/commit/PR workflow is mandated by this plan.

### P1 — Preserve Mistral layout at the actual upload boundary

Dependencies: none.
Files: `batch/ocr.py`, `batch/ocr_quality.py`, `batch/ocr_artifacts.py`, `core/config.py`; small OCR client module at the existing batch boundary if needed.

- Implement the typed HTTP transport described in section 3 without new dependencies.
- Preserve block text/coordinates/confidence, table HTML/spans, header/footer and actual page identity.
- Version the OCR profile and durable cache; expose missing geometry explicitly.
- Honor bounded queue timeouts, cancellation and transient retry policy; do not multiply SDK and queue retry loops.

Acceptance: sanitized replay of the real response retains all blocks and correct page dimensions; merged cells survive; no invented cell boxes; failed/partial/blank pages remain distinct; real public preview path uses the adapter.

Tests: extend `test_batch_ocr_layout_artifacts.py`, `test_batch_layout_artifact_active_path.py`, `test_batch_ocr_provider_router.py`; add `test_mistral_ocr_payload_contract.py`. Include 429, timeout, malformed payload and cache-version change. Validate SDK/HTTP response assumptions through sanitized fixtures, not live unit tests.

### P2 — Add Luna capability support to the existing provider

Dependencies: none; integrate after P1.
Files: `core/llm_providers.py`, `core/config.py`, `core/extraction_profiles.py`.

- Add typed structured-response support to the provider abstraction without breaking existing `generate` callers.
- Route Luna to Responses explicitly; support strict schema and optional source images.
- Track completion/refusal/incomplete state, model and token usage; omit content from logs.
- Introduce an explicit document-extraction task setting instead of relying on the global provider or valuation model. Route editor, repair and verifier calls through the same selected profile.
- Add a proposed `mistral_luna_v1` extraction profile to the existing registry; do not pretend this name is usable before implementation.

Acceptance: mocked requests have expected model/endpoint/schema/effort/retention parameters; incomplete/refused output cannot produce accepted facts; other configured providers still work. Keep global and non-BATCH settings unchanged.

Tests: new `test_openai_luna_provider_contract.py`; existing extraction-profile activation/rollback tests. All SDK interactions mocked.

### P3 — Source-backed extraction, exact numbers and row completeness

Dependencies: P1, P2.
Files: `structured_extraction.py`, `extraction_candidates.py`, `extraction_candidate_fusion.py`, `extraction_evidence.py`, `extraction_coverage.py`, `core/observations.py` as necessary.

- Use strict Luna candidates over page/table evidence, mapped directly into current contracts.
- Fix F02/F03 and N03 with reproducing tests before code changes.
- Preserve all row dispositions and exact values; prevent credits/totals from reappearing during fusion.
- Validate field-role evidence and reference membership separately. Never drop a supported row solely because a text regex is inconclusive; retain reviewable uncertainty.

Acceptance: SET_8-equivalent two-row merged description survives; SET_6-equivalent one goods row plus separate credit/final total survives; consistent printed/normalized/derived distinctions reach draft/export DTOs.

Tests: extend `test_document_object_extraction_agent.py`, `test_batch_schema_extraction_normalization.py`, `test_set8_lossless_batch_vertical.py`, `test_extraction_candidate_fusion.py`; add `test_invoice_adjustment_row_disposition.py`. Cover currency adjacency, decimal comma/dot, grouped spaces, adjacent numbers, zero/absent costs and product names containing “total”.

### P4 — Complete triage/context coverage and targeted recovery

Dependencies: P3.
Files: `triage.py`, `review_schemas.py`, `extraction_editor.py`, `structured_extraction.py`, `targeted_extraction_repair.py`, existing segmentation/reconciler modules.

- Preserve logical documents across physical file boundaries/pages and repeated references.
- Add useful provisional observations for unknown/supporting documents.
- Remove silent prefix-only handling for relevant content; use coverage-aware chunks.
- Wire one source-image recovery attempt into the real upload/finalization path; keep failed neighboring pages visible.

Acceptance: type uncertainty does not erase a composition fact; first/middle/last-page decisive facts are recovered or marked unchecked; duplicate letterhead creates no extra business document; photo-only pages trigger honest visual-review/recovery status.

Tests: extend `test_document_triage_classifier.py`, `test_batch_logical_document_segmentation.py`, `test_extraction_evidence_pack.py`, `test_document_prompt_injection_resistance.py`; new `test_document_coverage_recovery.py`. Include combined attachments, skipped chunks, prompt injection and deterministic order.

### P5 — One material comparison result across UI, jobs and exports

Dependencies: P3/P4.
Files: `conflicts.py`, `packet_consistency.py`, `packet_comparison.py`, existing validation/review contracts.

- Fix F06/F07; compare parties by role/transaction and delivery terms by code and contractual place.
- Persist component check outcomes to fix F08 before enabling Luna semantic review.
- Apply the section 6 materiality policy, deduplicate questions and retain explanations/audit records for informational findings.

Acceptance: a true identifier/amount conflict remains visible; legitimate seller/shipper differences and equivalent units do not create blocking questions; semantic timeout is distinguishable from a successful review with no issues; reordering inputs does not change the result.

Tests: `test_document_conflict_normalization.py`, `test_packet_consistency_review.py`, `test_packet_comparison_matrix.py`, `test_semantic_packet_reviewer.py`; new `test_packet_issue_materiality.py`. Test the same result through job serialization and export.

### P6 — Luna reasoning through existing domain dossiers

Dependencies: P2-P5.
Files: `batch/domain_dossiers.py`, `batch/decision_pipeline.py`, `batch/declaration_classification.py`, `classification/classifier.py`, `batch/declaration_origin.py`, applicable `origin/` services.

- Bind recommendations and retrieval evidence to the current snapshot and line/group identity.
- Configure Luna in `TARICClassifier`; retain official-code validation and cited alternatives.
- Add the bounded origin recommendation step specified in section 7, preserving deterministic eligibility and evidence requirements.
- Cache/reuse group reasoning only when classification-relevant facts match. Keep per-line origin/valuation contexts distinct even when classification is shared.

Acceptance: every substantive recommendation cites in-packet observations and retrieved sources; missing composition prompts a material question; unsupported origin proof stays unresolved; model outage retains completed domains; source edits invalidate dependent recommendations.

Tests: `test_batch_classification_evidence_dossier.py`, `test_snapshot_bound_domain_dossiers.py`, `test_spr_056_declaration_origin_preference.py`, `test_batch_partial_domain_results.py`; new `test_luna_batch_origin_recommendation.py`. Use mocked retrieval and model outputs, including fabricated citation IDs and stale snapshots.

### P7 — Reliable provisional valuation/duty within the same workflow

Dependencies: P5/P6.
Files: `batch/declaration_valuation.py`, `batch/duty_treatment.py`, `core/duty_service.py`, `batch/decision_pipeline.py`, approval/handoff contracts, existing BATCH routes and scan projection.

- Separate provisional calculation from approval (F09) without weakening final approval checks.
- Preserve UCC method cascade, explicit charge evidence and deterministic rate application.
- Mark missing measure/rate/currency/date/unit inputs explicitly; maintain useful unaffected draft fields.
- Allow partial draft progress after optional supporting-file failure while retaining failed OCR status.

Acceptance: missing origin evidence does not erase invoice lines; missing duty lookup is not zero; no approval command is produced merely by provisional calculation/export; revision-safe recomputation works for code/origin/date/amount changes.

Tests: existing `test_draft_duty_recalc.py`, `test_draft_missing_duty_presentation.py`, `test_spr_070_duty_treatment_resolver.py`, `test_batch_partial_domain_results.py`, `test_ocr_provider_failure_regression.py`; new `test_batch_provisional_calculation.py`. Update the current failed-supporting-file hard-stop expectation deliberately, preserving its failure-honesty assertion.

### P8 — Draft citations and audit/export continuity

Dependencies: P1/P3 for citations; P6/P7 for recommendation/calculation citations.
Files: `app/pages/batch_flow/source_review.py`, `evidence_preview.py`, `draft.py`, `routes.py`; existing export DTO/workbook modules.

- Add field/row source actions using stable source IDs and existing modal/preview flow.
- Show verified region highlights and labeled page/table fallbacks; expose calculation inputs and rule citations.
- Carry provenance and stage status into the existing workbook/audit outputs.
- Follow `DESIGN.md` and existing FastHTML/HTMX conventions. No new navigation stage or frontend framework.

Acceptance: source action opens the correct authorized original page; hash/revision mismatch prevents a stale crop; repeated values cannot select an arbitrary region; rotated/no-geometry pages still open; reviewer edits are labeled and audited.

Tests: new `test_draft_source_citations.py`; existing `test_packet_review_export_route.py`, `test_batch_export.py`, `test_declaration_packet_audit_completeness.py`. Include document-level, row-level, calculated and recommendation citations, plus cross-session access denial.

### P9 — Integrated replay, controlled rollout and rollback

Dependencies: P1-P8.

Run synthetic regression suites first, then the two allowed real packets through upload → triage → review → draft → calculation → export. Use a reviewer to record correction count and question relevance. Reuse saved extraction output when evaluating downstream mapping so repeated tests do not repeatedly charge OCR/model calls.

Activate through the existing extraction-profile mechanism only after acceptance evidence is recorded. Persist profile choice on each new job; in-flight jobs retain their profile. Keep an explicit rollback to the previous configured profile; do not silently mix providers after partial failure.

No broader live corpus run is authorized by this plan execution. A future pilot beyond these two packets requires a separately agreed scope and budget.

## 11. Acceptance gates and measurements

The two-packet gates are necessary regression evidence, not a generalization claim:

- Both packets retain every physical page in the coverage ledger.
- The three expected primary-invoice goods rows are retained; no credit/subtotal/total is counted as an extra goods row.
- All 25 frozen primary-invoice reference checks pass, or any remaining discrepancy is explicitly resolved with evidence before promotion.
- Every material prefilled field/row has a valid source reference or a clearly labeled reviewer/derived origin; source existence alone is not sufficient.
- All sampled highlights open the intended physical evidence. Unavailable localization uses a labeled fallback.
- Known material contradictions remain visible; benign differences from section 6 do not become mandatory questions.
- No failed/disabled check masquerades as completed, no unavailable rate becomes zero, and no provisional action grants final approval.
- Corrections survive reload/export and invalidate stale dependent calculations.
- Targeted and relevant broader offline suites pass without external network attempts.

Record per packet: time to first editable draft, total completion time, per-stage p50/p95 where sample size permits, model/OCR calls and usage, complete row recall, extra-row count, exact identifier/amount/unit errors, source-anchor correctness, reviewer corrections and material-question precision/recall. With only two packets report raw counts and timings; do not present a meaningful population p95 or statistically established precision.

Classify failures by reader, interpretation, adapter/fusion, evidence routing, retrieval and calculation. This prevents paying for a different model to compensate for a deterministic adapter defect.

Performance improvements should come from OCR caching, bounded independent calls, reuse of source-backed observations and group reasoning, selective image rereads and dependency-aware recomputation. Do not eliminate source evidence or stage reporting to make the flow appear faster.

## 12. Test execution guidance

For each bug fix, first demonstrate a failing targeted synthetic regression, then implement the fix and rerun. Live services must not be called by ordinary tests.

Example targeted command after P3:

```powershell
$env:CUSTOMS_USE_MOCK_LLM = 'true'
.venv/Scripts/python.exe -m pytest tests/test_document_object_extraction_agent.py tests/test_batch_schema_extraction_normalization.py tests/test_set8_lossless_batch_vertical.py tests/test_extraction_candidate_fusion.py -q
```

For P5:

```powershell
$env:CUSTOMS_USE_MOCK_LLM = 'true'
.venv/Scripts/python.exe -m pytest tests/test_document_conflict_normalization.py tests/test_packet_consistency_review.py tests/test_packet_comparison_matrix.py tests/test_semantic_packet_reviewer.py -q
```

Use a network-denial harness for offline verification. Mark explicit live tests `integration` and skip them by default. Keep sanitized response fixtures in tests; keep original packets and raw API results outside the repository. Do not install test-only probe scripts into production.

## 13. Cleanup performed for this handoff

Removed the uncommitted Gemini OCR experiment from the active tree:

- Restored experiment-only changes in `core/config.py`, `core/llm_providers.py`, `core/startup_diagnostics.py`, `batch/ocr_quality.py` and `tests/test_set8_lossless_batch_vertical.py` to HEAD.
- Removed only the two Gemini routing branches from `batch/ocr.py`, retaining the pre-existing HTTP status/retry fix.
- Moved `batch/gemini_ocr.py`, `tests/test_gemini_ocr.py`, the Gemini experiment report and the two untracked LlamaParse evaluation artifacts out of the repository.

Preserved the pre-existing app/localization/scan failure-handling changes and `tests/test_ocr_provider_failure_regression.py`. These are reliability work, not alternate-reader experiments. Kept the existing normal Google provider and all committed functionality. No `.env` files, credentials, dependency pins, branches or commits were changed.

A full pre-cleanup working-copy backup, patch and hashes are available at:

`C:/Users/vikto/Desktop/Taric/Other/evaluation_reports/mistral_luna_plan_2026-09-23/pre_cleanup_backup/`

Moved artifacts are under the sibling `removed_experiments/` directory. Historical evidence elsewhere in `Other/evaluation_reports/` was retained. New private probe results and scripts are also outside the repository. Final SHA-256 checks verified all five preserved files unchanged, all five moved artifacts intact and all five restored files byte-for-byte equal to HEAD; see `cleanup_verification.json`. `git diff --check` passed.

## Appendix A. Evaluation results and limits

### Live API extraction: completed within the two-packet limit

The full run processed SET_6 and SET_8 only: **30 PDF files, 43 physical pages**. The preliminary primary-invoice calls were reused from cache during the full run, not charged again. No retries or third-packet requests were made.

| Measure | Observed result |
|---|---|
| Mistral OCR requests | 30 successful / 30 completed; 43 pages returned |
| Luna strict-schema extraction requests | 30 successful / 30 completed |
| Frozen primary-invoice checks | SET_6: 10/10; SET_8: 15/15 |
| Primary-invoice goods rows | 3/3 expected rows; no extra goods rows |
| Credit and total handling in primary invoices | Credit and totals retained as non-goods roles |
| Returned source references | 718; zero references to nonexistent supplied IDs |
| Median OCR request time | 2.96 seconds per file |
| Median Luna request time | 15.28 seconds per file |
| Luna input tokens | 129,080, including 29,841 cached tokens |
| Luna output tokens | 53,955, including 13,179 reasoning tokens |
| Estimated Luna cost | $0.0372 |
| Estimated OCR cost | $0.1720 |
| Estimated combined cost | **$0.2092 (about $0.21)** |

The 25 frozen checks cover invoice identifiers, currency, Incoterm, total, goods-row count and each goods row's description, quantity, unit, unit price and amount. They do not score every supporting-document field. The reference data was used for scoring, not included in extraction prompts.

Costs use standard list prices: OCR $4/1,000 pages; Luna $0.10/M uncached input, $0.01/M cached input and $0.50/M output. Reasoning tokens are already included in output and are not charged twice in this estimate. These are estimates, not verified billing receipts; regional premiums or account-specific terms are not included. [Mistral OCR pricing](https://docs.mistral.ai/models/ocr-4-1) · [Luna pricing](https://developers.openai.com/api/docs/models/gpt-6-luna)

The request and returned OCR model were both `mistral-ocr-latest`; the response did not disclose a dated version. The current documentation identifies OCR 4.1, but this run does not prove which dated deployment served the alias. Preserve the alias metadata and evaluate a documented fixed model before making release-to-release comparisons.

### What these results establish, and what they do not

This is encouraging evidence for **Mistral OCR → Luna extraction** on the selected difficult invoices. It is not a production comparison against the current Gemini pipeline, a broad accuracy benchmark, or proof that downstream fusion preserves the extracted rows.

Three table regions from the two original invoices were visually checked using returned block geometry. They selected the intended tables. This supports table-level highlighting; exact cell localization and all 718 references' semantic correctness remain unmeasured. Valid IDs alone do not prove that an assertion is supported by the cited text.

The mixed SET_6 file was separated into invoice, credit-note, correspondence and image-attachment segments. The text-only Luna pass did not interpret the photographs. A coverage ledger must therefore distinguish a page's presence from completion of its relevant visual interpretation. Use the targeted image path when those photographs contain material evidence.

Some generated review notes concerned packaging or damage details. Their existence is not evidence that they should become mandatory questions. The materiality policy still requires implementation and evaluation.

No live classification, origin, TARIC lookup, duty calculation, integrated BATCH run or browser acceptance test was performed. Request medians are API timings, not upload-to-draft latency. No claim of end-to-end improvement is made yet.

### Offline verification after cleanup

**34 tests passed in 12.41 seconds; zero outbound network attempts.** The five collected files were:

- `tests/test_ocr_provider_failure_regression.py`
- `tests/test_set8_lossless_batch_vertical.py`
- `tests/test_batch_ocr_provider_router.py`
- `tests/test_batch_layout_artifact_active_path.py`
- `tests/test_batch_ocr_layout_artifacts.py`

The runner set `CUSTOMS_USE_MOCK_LLM=true`, disabled outbound sockets, excluded `integration` and `live_packet_regression`, disabled pytest's cache provider and put temporary files outside the repository. No new test was added because production behavior was not implemented in this task.

Focused offline audit probes reproduced F02-F08. The SDK replay reproduced dropped layout blocks without making an API call. Those findings justify the work packages even though the direct API extraction succeeded.

### Reproducible command and evidence record

Commands executed from the repository, with evaluation scripts and outputs outside it:

```powershell
$evaluationRoot = 'C:/Users/vikto/Desktop/Taric/Other/evaluation_reports/mistral_luna_plan_2026-09-23'
.venv/Scripts/python.exe "$evaluationRoot/run_offline_tests.py" test_ocr_provider_failure_regression test_set8_lossless_batch_vertical test_batch_ocr_provider_router test_batch_layout_artifact_active_path test_batch_ocr_layout_artifacts test_startup_diagnostics test_llm_providers
.venv/Scripts/python.exe "$evaluationRoot/run_audit_probes.py"
.venv/Scripts/python.exe "$evaluationRoot/probe.py" smoke
.venv/Scripts/python.exe "$evaluationRoot/probe.py" all
.venv/Scripts/python.exe "$evaluationRoot/summarize.py"
```

The two final test-name arguments did not resolve to existing files and were omitted by the copied runner. The five collected files above are the actual test coverage, not seven. The fully expanded pytest command is preserved in `offline_workflow_tests_command.txt` beside its log.

Evidence files include `probe_scope.json`, `probe_summary.json`, `adapter_probe.json`, `audit_probe_results.json`, `offline_workflow_tests.log`, `cleanup_manifest.json` and the private `private_probe/` responses. Keep these private outputs outside Git. Developers should reuse the saved API results for adapter and downstream replay before spending on another live call; the commands above are an execution record, not a request to rerun paid tests.

## Appendix B. Handoff boundaries

Implemented during this task: experiment cleanup and this plan only. The production Mistral/Luna integration, new contracts, materiality changes, citation expansion and domain behavior described above are future work packages.

The original audit is at `C:/Users/vikto/Downloads/BATCH_MVP_Audit.pdf`. Current offline defect outputs, cleanup checks, API scope and raw private results are under `C:/Users/vikto/Desktop/Taric/Other/evaluation_reports/mistral_luna_plan_2026-09-23/`.

The principal unresolved question is integrated behavior: strong API extraction does not establish that the current reconciler, candidate fusion, review policy and domain handoffs will preserve that output. P3-P9 explicitly close that gap without replacing the BATCH workflow.
