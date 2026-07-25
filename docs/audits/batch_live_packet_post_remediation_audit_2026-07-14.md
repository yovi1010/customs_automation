# BATCH live-packet post-remediation audit

**Date:** 14 July 2026
**Repository revision:** `e244273a4aa094a7402855dda2bf3e668ce8327d` (`master`)
**Audit mode:** Report-only. No production code, configuration, tests, declarations, or supplied documents were modified.
**Live providers:** Configured Mistral OCR path and Google `gemini-3.1-flash-lite`, with `CUSTOMS_USE_MOCK_LLM=false`.
**Legal posture:** This is a technical and customs-domain quality assessment for human review. It is not legal advice, a binding tariff/origin decision, or authorization to file a customs declaration.

## Executive verdict

The post-remediation BATCH workflow is **not ready for declaration-grade use, duty calculation, or Bulgarian XML submission**. It is not yet safe even as a streamlined human-review tool because the UI can hide known verifier disputes, omit completed backend rows, approve an understated customs value, or remain busy for minutes without creating a job.

The most important finding is that the frequently missing duty rate is not primarily an EU TARIC availability problem. It is an end-to-end context and orchestration failure:

1. the upload/review UI does not collect a declaration effective date, customs procedure, or preference claim;
2. `BatchProcessor.submit_job` therefore never populates those fields;
3. origin can also be lost between an item result and the normalized/TARIC context;
4. the repaired TARIC layer correctly refuses to treat an incomplete lookup as checked;
5. the reviewer sees no rate, or never reaches a job at all because final packet confirmation hangs or validation blocks on a false extraction issue.

A direct call through the application's existing `TaricDutyService` disproved a blanket upstream explanation. With explicit code, country and date, the same adapter returned:

| Packet benchmark | Direct service result |
|---|---|
| SET_8, `2809200010`, CN, 2020-10-02 | Third-country base 5.5%; conditional outcome; no final effective rate without further condition review |
| SET_9, `6806209000`, TR, 2024-12-04 | Successful 0% determination |
| SET_11, `3401209000`, TR, 2020-04-24 | Successful 0% determination |

This is the correct legal shape: TARIC is a dated measure set containing third-country duties, preferences, suspensions, quotas, customs-union measures and restrictions—not a timeless code-to-rate table. The [European Commission's TARIC description](https://taxation-customs.ec.europa.eu/customs/calculation-customs-duties/customs-tariff/eu-customs-tariff-taric_en) confirms that scope and its daily use by national clearance systems.

### Release decision

| Capability | Decision | Reason |
|---|---|---|
| Assisted document inspection | Restricted internal pilot only | OCR and basic invoice extraction often work, but visible verification is not authoritative. |
| Classification/origin/valuation/duty | No-go | Required evidence and declaration context are lost across boundaries; exact packet benchmarks fail. |
| Automated duty calculation | No-go | Normal UI jobs cannot provide the context required for an official checked measure result. |
| Human approval of declaration-ready output | No-go | Readiness, valuation, TARIC and UI state can disagree. |
| BG415A/MISV XML draft | Developer/reviewer draft only | Local XSD support is useful, but authority provenance, national business rules, signing, B2B submission and response handling are incomplete. |
| Autonomous filing | Explicitly out of scope | The product must remain human-in-the-loop. |

## Scope and method

The audit combined five evidence streams:

- static review of upload, OCR, segmentation, verification, reconciliation, normalization, classification, origin, valuation, TARIC, readiness, persistence, SSE and BG415A/MISV code;
- review of the 13 July audit and the 14 July high-priority remediation evidence;
- independent visual review of every supplied document before observing the application result;
- real-provider black-box application runs with the commercial invoice explicitly selected as primary;
- direct, dated calls through the existing official TARIC service boundary plus targeted mock-only regression tests.

### Document corpus reviewed

The ten RAR archives were extracted only to a temporary audit directory outside the repository. They contained 122 valid PDFs and no non-PDF payloads. Every page was rendered and visually inspected; text extraction alone was not treated as authoritative.

| Packet | PDFs | Pages visually reviewed | Main decision stress |
|---|---:|---:|---|
| SET_1 | 12 | 29 | A.TR/free circulation versus German origin; DAP valuation; service-invoice isolation |
| SET_3 | 9 | 11 | Clear PVC code/origin; FCA freight; dated duty retrieval |
| SET_4 | 11 | 14 | Sibling shipment; two freight invoices but only one transaction match |
| SET_5 | 9 | 11 | Clear PVC code/origin; separate FCA freight; verifier dispute |
| SET_6 | 13 | 23 | Mixed-content invoice/photos; credit adjustment; CIF; prior tariff notice |
| SET_7 | 18 | 26 | Five grades/COAs; two containers; line completeness; conditional origin proof |
| SET_8 | 17 | 20 | Two phosphoric-acid rows; assay evidence; historical/conditional duty measures |
| SET_9 | 13 | 17 | Exact EXW freight/value/duty/VAT benchmark; prior-output isolation |
| SET_10 | 11 | 21 | Expanded versus unexpanded perlite code conflict; EXW freight; negative insurance evidence |
| SET_11 | 9 | 10 | CIP insurance; e-invoice/PDF linkage; exact amount/package extraction |
| **Total** | **122** | **182** | |

The rendered pages, screenshots and raw browser traces remain in temporary local audit directories and were not committed because they contain commercial information. The report uses packet IDs and only the minimum derived facts needed to reproduce defects.

### Live execution controls

- Each application process ran on a separate local port (`8101`, `8102` or `8103`) with mock LLM mode disabled.
- Each run used a fresh browser session and the visible **Set as Primary** control on the commercial invoice before OCR/processing.
- Provider keys and raw requests/responses were never printed into this report.
- Unit/regression tests remained mock-only and made no live provider calls.
- The preferred in-app browser control failed during setup with `Cannot redefine property: process`; installed Playwright was used as the browser fallback.

## What improved since the prior audit

The 14 July remediation added valuable fail-closed domain contracts:

- a typed `TaricRegulatoryContext` separates discovery inputs from applicability inputs;
- historical code expansion and conditional-measure models exist;
- line-set integrity, product grouping, origin proof typing, valuation charge ledgers and canonical readiness have substantially better unit coverage;
- the BG415A subsystem has immutable snapshot, provenance, XSD and conformance guardrails;
- direct TARIC lookups can now return successful, conditional, precondition-failure and upstream-failure outcomes rather than fabricating a rate.

Those improvements are real, but they are mostly below the UI boundary or exercised through replay providers. The live routes do not populate the new regulatory context, do not always preserve the enriched verifier result, and can fail before or after the durable job boundary. Green unit tests therefore do not yet represent the user journey.

## End-to-end target and observed breakpoints

```mermaid
flowchart LR
    A["Upload packet"] --> B["Reviewer selects primary invoice"]
    B --> C["Durable parallel OCR and page segmentation"]
    C --> D["Authoritative verified packet snapshot"]
    D --> E["Explicit declaration context"]
    E --> F["Normalize lines and group products"]
    F --> G["Classification dossier"]
    F --> H["Origin dossier"]
    F --> I["Valuation charge ledger"]
    G --> J["Dated TARIC/NTM measure evaluation"]
    H --> J
    I --> K["Canonical declaration readiness"]
    J --> K
    K --> L["Human approval and immutable snapshot"]
    L --> M["BG415A draft mapping and conformance"]
    M --> N["Future signing, B2B submission, response handling"]

    D -. "verifier disputes hidden" .-> X1["P0"]
    E -. "fields absent from UI/job" .-> X2["P0"]
    I -. "freight extracted but omitted" .-> X3["P0"]
    K -. "SSE row lost / readiness diverges" .-> X4["P0"]
```

The product needs four explicit human gates: primary invoice selection, verified packet acceptance, domain decision approval, and final declaration snapshot approval. None should be replaceable by an inferred default.

## Packet-by-packet comparison

### Summary matrix

| Packet | Independent expected behavior | Live result | Primary gap |
|---|---|---|---|
| SET_1 | Preserve German origin separately from Turkish A.TR; DAP prevents double-added main carriage; isolate broker charges | 12/12 reviewed after 333 s and 181 OCR polls; final POST returned after 67 s but UI never advanced; PDF stream produced two APSW 500s | Historical shipment rows caused false blockers; origin/free-circulation mismatch; confirmation transition failure |
| SET_3 | Retain PVC candidate, Belgian origin and matching FCA freight; query dated measure set | Reached Result Review in 127 s; clear tariff/origin evidence but TARIC discovery/applicability/enrichment all `not_checked`; UI row stream failed | Regulatory context precondition; false money/party/place conflicts; APSW/SSE failures |
| SET_4 | Link only the shipment-matching freight invoice; surface sibling-charge ambiguity | 11/11 reviewed; 326 s total; final POST returned but no Result Review; one APSW 500; packet blocked on two generic row issues | Did not detect wrong-shipment freight/CMR; confirmation transition failure |
| SET_5 | One PVC line; Belgian origin; A.TR as free-circulation evidence; reviewed FCA freight allocation | OCR reached 9/9 review in about 90 s; all documents confirmed; final POST busy for >240 s, no job | Verifier dispute hidden; freight isolated from valuation; confirmation hang |
| SET_6 | One soap-noodles line; credit-adjusted total; CIF; Turkish origin/A.TR; prior tariff notice as evidence | OCR 160.6 s; all 13 documents confirmed; final POST exceeded 180 s, no job | Exact amount/buyer mismatch hidden; tariff notice ignored; confirmation hang |
| SET_7 | Preserve five grades and five COA links; route/containers complementary; dated classification/origin/duty | 18/18 reviewed; first review ~158 s; packet blocked at ~242 s; five source rows reduced to three visible rows, then destructive re-extraction | Line loss, false tax value, lost packing anchors; no downstream job |
| SET_8 | Preserve two rows in one product group; CN origin; historical code/measure set; conditional duty review | 17/17 reviewed; final validation returned to review with two false `package_row_incomplete` blockers; no job/TARIC call | Printed or implied unit-price evidence did not survive; actionable field not focused |
| SET_9 | Add linked EXW freight once; retain `6806209000`; TR/A.TR; return 0%; exact customs value/VAT benchmark | Backend completed correct basic line/code/origin, but UI showed no rows; freight omitted; TARIC `not_checked` | Missing job context, incorrect valuation approval, SSE serialization, APSW 500 |
| SET_10 | Surface `6806209000` versus `25301000` evidence conflict; add EXW freight; record no insurance; query dated rate | Backend completed one line/candidate but UI showed no rows; origin lost before TARIC; valuation collapsed to zero; no duty | Cross-domain origin loss, missing context, freight/FX unresolved, SSE serialization |
| SET_11 | Preserve exact CIP invoice/package values; link e-invoice/PDF; do not double-add included insurance; query dated rate | OCR 70.2 s; all 9 documents confirmed; final POST exceeded 180 s, no job | Invalid verifier JSON hidden as no exceptions; exact value/package errors; confirmation hang |

### SET_5, SET_6 and SET_11: known defects rendered as “No exceptions”

The enriched verifier correctly detected material problems, but the segmented UI reconstructed a weaker deterministic bundle:

- SET_5: the displayed buyer was the seller. The hidden verifier identified the actual buyer and disputed the field, while the screen said **No exceptions**.
- SET_6: the hidden validation found a material invoice-line difference and the verifier corrected the buyer; the visible screen said sums matched and showed no exception.
- SET_11: every material-field verification was `not_checked` after invalid provider JSON; the screen still said sums matched/no exceptions.

The source path is deterministic: `DocumentEvidencePanel` receives the enriched cached `DocumentBundle`, but `SegmentDetailPanels` calls `_segment_bundle` and rebuilds each segment with `DocumentReconciler`. This discards `field_verifications`, confirmation requests and provider-verifier state from the authoritative bundle.

All three packets then reproduced a separate orchestration failure. After every document had been explicitly confirmed, `/batch/process/confirmed` remained busy for 180–240+ seconds and did not return a job ID, status route, review route or result. The server remained healthy on `/`. The route re-triages the active document, loops through all documents, rebuilds verified context and validation, and only then calls `submit_job` inside the request.

### SET_1: historical shipment evidence blocks the current declaration

The named commercial invoice was explicitly selected and the primary extraction recovered the current goods line, date, currency, DAP term, quantity and line value. Entering verification took 332.8 seconds and 181 `/batch/ocr/run` polls. After all 12 documents were confirmed, the final POST returned HTTP 200 in 66.8 seconds, but the browser remained on OCR Verify and no duty/result-review screen became reachable within the 180-second cap. Total run time was 571 seconds.

Packet reconciliation reported ten `package_row_incomplete` issues plus a package-total scope gap and an origin mismatch. Several supporting documents describe an earlier, larger upstream shipment. They should be linked as provenance, not treated as rows competing with the current truck shipment. German origin and Turkish export/free-circulation status are also compatible facts; their difference is not inherently an origin conflict. The [EU–Türkiye customs-union guidance](https://taxation-customs.ec.europa.eu/turkey-customs-unions-and-preferential-arrangements_en) describes A.TR as evidence of goods in free circulation, which must remain distinct from origin determination.

The dedicated invoice-total field displayed “Not detected” even though line/subtotal mathematics reconciled. The embedded primary-invoice viewer was blank because two concurrent file-stream requests returned the same APSW threading violation seen in other packets.

### SET_3: the user's missing-duty example reproduced exactly

SET_3 reached Result Review after 127 seconds. Live Gemini calls succeeded and the invoice review recovered the PVC description, quantity/value, EUR/FCA terms and Belgian claimed origin. Multiple packet documents explicitly carry `39041000`; the packet also contains A.TR/free-circulation evidence and Bulgaria as destination.

Nevertheless, declaration telemetry ended at `taric_enrichment` with `rate_available=false`, discovery/applicability/enrichment all `not_checked`, and `taric_lookup_outcome=precondition_failure`. No dated rate was requested or displayed. This is the clearest confirmation that the reported defect is caused by missing/failed context propagation—not a provider outage.

The review experience added nine noisy actions: a printed date treated as missing, party spelling/address variants treated as different entities, the extracted goods description treated as missing, a transport reference interpreted as EUR 24 goods value, the correct invoice value compared with an unexplained line sum of EUR 64,240, and street/postal text treated as the FCA named place. Two PDF streams failed with APSW threading violations and four SSE attempts failed serialization.

### SET_4: generic validation misses the material transaction mismatch

The application correctly extracted the selected invoice's date, EUR/FCA terms, Belgian origin claim, goods, quantity, value and invoice total. It took 118 seconds and 76 OCR polls to reach verification. After all 11 documents were confirmed, the final POST returned HTTP 200 in 28 seconds, but no Result Review appeared within the 180-second cap; total run time was 326 seconds.

The packet was blocked on two generic `package_row_incomplete` issues. It did not identify the material business problem: one CMR/freight pair belongs to SET_3's different vehicle/shipment and must not be used for SET_4 valuation. This demonstrates that packet-wide presence of a freight document is not enough. The evidence graph must link charges by invoice/order/vehicle/container/route and either exclude the wrong-shipment document or ask the reviewer to resolve the association. One verification endpoint also returned the recurring APSW concurrency 500 and left the PDF viewer blank.

### SET_8: false extraction blocker prevents a valid duty request

The application recovered the two invoice rows, their quantities, line totals, invoice total, currency, CIF term and Chinese dispatch/origin evidence. The line totals reconciled. Final validation nevertheless emitted two blocking `package_row_incomplete` issues because the two `goods.unit_price` anchors were empty; the packet returned to document review and no durable job was created.

The safe behavior is not to invent a unit price. It is to preserve a printed unit price if present or derive an explicitly **calculated, reviewer-confirmation-required** unit price from reliable quantity and line total. The UI should reopen the exact two affected line fields, not restart the reviewer at document one.

A direct service call with the historical code, country and date reached the legal measure layer and returned a 5.5% base with an unresolved conditional outcome. The missing application rate is therefore an upstream workflow failure in this run, not proof that the TARIC endpoint could not answer.

### SET_7: five source lines become three, then unusable five-row data

The expert baseline contains five expandable-polystyrene grades, five commercial lines, five product COAs, two containers and 32,000 kg total. The live invoice review showed only three rows and a line sum below the invoice total. A later structured pass emitted five indexes, but their descriptions were empty and the same line value was repeated. Packet validation then blocked on row/scope issues, so classification, the conditional EU–Mexico origin declaration and dated TARIC evaluation were unreachable.

This is not ordinary OCR uncertainty. It is a destructive stage transition: useful first-pass rows are lost, then replaced without a reviewed recovery/split event. A large non-tax identifier was also interpreted as an enormous USD tax/VAT amount and included in reconciliation. Clear package counts and weights from the two packing lists were rejected after source anchors disappeared between layout and packet facts.

The safe response is a focused line/anchor review while preserving every recovered source row. Unresolved packaging can block final declaration approval without necessarily preventing a clearly labelled provisional classification/TARIC analysis.

### SET_9: the decisive exact-arithmetic failure

SET_9 provides the clearest benchmark:

- invoice: EUR 315, EXW;
- separately evidenced freight: EUR 280;
- source-supported customs-value starting total: EUR 595;
- packet conversion benchmark: BGN 1,163.72;
- duty: 0;
- import VAT benchmark: BGN 232.74.

The live backend job completed one 500 kg line with EUR 315, candidate `6806209000` and item origin TR. The reconciled bundle contained the EUR 280 freight fact. Yet the valuation worksheet approved EUR 315, marked transport to border `not_applicable`, and showed no blocking valuation action. This is a fail-unsafe domain result: evidence existed, was omitted, and approval remained possible.

The job's `regulatory_effective_date`, `customs_procedure`, `preference_claim`, `target_market` and `trade_agreement` were all `None`. TARIC status was `not_checked`/`precondition_failure`. A direct call for the same code/country/date returned a successful 0% determination.

The final browser screen said **No Rows To Show** even though the backend had completed the item. `/batch/stream/{job_id}` uses `item.model_dump()` in Python mode and then calls `json.dumps` without a Pydantic JSON encoder. `Decimal`/date/enum payloads raise `TypeError` at `app/main.py:5540`, so the browser never receives the row.

### SET_10: origin and value disappear between domains

The live backend completed one line with candidate `6806209000` and item-level origin TR. The TARIC enrichment nevertheless received no origin. The job also had no effective date, procedure or preference, and ended `not_checked`/`precondition_failure` without a duty rate.

The invoice amount and EXW term were extracted, but the declaration valuation worksheet had a zero declaration-currency customs value and correctly remained non-approvable because freight, FX and duty treatment were unresolved. This is safer than SET_9's false approval, but still demonstrates broken cross-document evidence flow. The UI again showed no row despite a completed backend item.

The packet also contains a material classification conflict: current product/technical evidence supports expanded perlite while an export/transit code denotes unexpanded perlite. The reviewer needs both candidates and their sources; a selected recommendation must not erase the conflict.

The final packet queue attributed the commercial invoice amount to the separate transport-invoice filename and offered an implausible line sum from that source. During OCR navigation the visible heading advanced before the hidden filename field, which is consistent with facts being joined through mutable UI state instead of immutable file ID. Safety-document “air transport” wording also became a shipment-mode candidate and conflicted with an actual truck leg. These facts must be scoped by source role and entity before reconciliation.

### Database concurrency observed across normal review

Normal UI concurrency repeatedly produced:

```text
apsw.ThreadingViolationError: Cursor couldn't run because the Connection is busy in another thread
```

Observed endpoints included a file stream during SET_9 and a verification endpoint during SET_8; the same exception appeared in other live-process logs. `app/pages/batch/fasthtml_routes.py` creates one global `database("data/batch_files.db")` connection/table and accesses it from async routes and threadpool-served sync routes. A reviewer can therefore lose the PDF preview or verification response while OCR polling is active.

## Root-cause findings

### P0-1 — The UI cannot construct the regulatory contract the domain now requires

`BatchOriginControls` exposes trade direction, free-text agreement, target market and manufacturing location. `_batch_origin_config_from_form` serializes only those fields. `BatchProcessor.submit_job` assigns them but never assigns `regulatory_effective_date`, `customs_procedure` or `preference_claim`.

Repository-wide assignment search found those fields populated only by the regression runner. The production UI path has no assignment.

`TaricRegulatoryContext` correctly requires:

- discovery: effective date, origin country, destination country;
- applicability: customs procedure and preference state.

The fix is not to silently substitute invoice date for declaration acceptance date. The UI should propose evidence-derived values where appropriate, show their source, and require explicit reviewer acceptance. Preference should be a typed claim state—not a free-text trade-agreement hint.

### P0-2 — An enriched verifier is not authoritative in the review screen

Segment rendering recomputes evidence and drops disputes. This violates a core human-in-the-loop guarantee: known uncertainty is less visible than unknown uncertainty. No field may display “No exceptions” when its verification is `disputed`, `ambiguous`, `missing` or `not_checked`.

### P0-3 — Final confirmation performs expensive packet reconstruction before job creation

The request boundary is doing OCR-adjacent triage/reconciliation/validation work for every file. Three unrelated packets reproduced a 180–240+ second busy state before durable job creation. A browser disconnect or worker restart can lose the operation because there is no resumable job ID yet.

### P0-4 — The raw-upload persistence boundary is not concurrency-safe

The global APSW connection crosses worker/thread boundaries. Client retries may hide some incidents but cannot guarantee document-review integrity. Storage ownership must be fixed at the repository boundary.

### P0-5 — SSE uses Python-mode Pydantic serialization

The durable job can finish successfully while the UI displays an empty declaration grid. Tests currently assert that EventSource JavaScript exists; none execute an SSE item containing real `Decimal`, date and enum fields.

### P0-6 — Valuation evidence is extracted but not reliably linked to the declaration

SET_5 and SET_9 both expose separate freight correctly at document level, but the primary invoice/valuation path omits it. In SET_9 the omission was falsely approvable. In SET_10 the same family of missing links blocked the worksheet with a zero value.

The current incoterm/cascade behavior can default a zero transport amount to `not_applicable` unless a narrow freight-required path is triggered. That is unsafe when the packet already contains a freight fact. The [Commission's customs-valuation guidance](https://taxation-customs.ec.europa.eu/customs/calculation-customs-duties/customs-valuation_en) describes the Article 70 transaction-value basis, Article 71 additions, Article 72 exclusions and Article 74 fallback sequence; the product must preserve an evidence-backed inclusion/exclusion decision for each charge.

### P0/P1-7 — Prior customs documents lose useful classification evidence or contaminate commercial facts

Examples:

- explicit PVC/soap/perlite codes in export, transit and notice documents did not reach the classification dossier;
- a SET_6 tariff notification containing the precise candidate was triaged as ignore;
- a prior tariff/rate or VAT calculation in SET_9 became a competing goods value/currency candidate.

The correct contract is a separate `prior_customs_output`/`customs_classification_evidence` trust class. It may contribute a sourced candidate and variance check, but can never create current invoice value, freight, tax or origin facts and can never become an autonomous final classification.

### P0/P1-8 — File identity, exact fields and equations are not stable across stages

Live errors included commercial facts attributed to a transport filename, wrong buyers, wrong line totals, wrong package counts, address/label text as structured values, a missing goods description after it was visible in OCR, a non-tax identifier used as an enormous tax value, and unit-price/packing anchors disappearing before packet validation. Confidence scores and “ready” labels did not protect the reviewer.

Immutable `file_id` must be the only cross-request document key; filename is display metadata. Every material field needs semantic type validation, a source anchor, a verification state, and deterministic equations. Stage-to-stage line changes require explicit derivation events, not silent loss/reappearance.

### P1-9 — OCR is serial and poll-heavy; primary selection is not a true precondition

`_next_ocr_batch_file` returns one pending file and `/batch/ocr/run` starts one task per poll. Observed time to review was about 70 s for 9 documents, 90 s for 9, 161 s for 13, 185 s total for 13, and over 300 s end-to-end for an 11-document packet. High-frequency polling also increases pressure on the unsafe shared database connection.

The route can begin OCR before rejecting an unresolved primary invoice and uses first-file fallbacks in OCR/confirmation paths. This contradicts the intended workflow and can spend real-provider cost on the wrong document before the reviewer acts.

### P1-10 — The “live” packet regression runner is replay after a raw-path gate

The gated runner checks environment/raw paths, but `_fixture_caches` always supplies manifest OCR/triage data and `_packet_processor` injects replay classification, valuation, code expansion and TARIC providers. Satisfying the current path gate would still not exercise the live providers.

The current SET_8 `--live` command stopped because a referenced raw file was absent, before any provider call. The runner therefore cannot validate production OCR/model/TARIC accuracy and should not be described as a live gate.

### P1-11 — Warning/error logging and raw-upload retention remain unsafe

The default formatter only summarizes long INFO+ messages above a threshold. Short product grades, company-like strings, locations and amounts written in words survive unchanged. A synthetic formatter diagnostic confirmed all four markers remained in a WARNING line.

Raw response snippets are still emitted at warning/error in classification and ECJ parsing, and schema-validation diagnostics can include bounded raw values. Logging must be safe at the call site; a regex/length formatter is only defense in depth.

The live audit expanded `data/batch_files.db` to approximately 261 MB of raw uploaded bytes. Retention tests cover the durable `BatchJobRepository`, not this separate raw-upload table. Raw documents are removed only through explicit file/session actions; expiry, legal hold, tombstones and auditable deletion are not unified with job retention.

### P1-12 — Production prerequisites are degraded at startup

Live startup reported:

- development fallback for `SESSION_SECRET`;
- product master unavailable;
- origin vector index unavailable.

These are deployment/configuration blockers. They should appear in a health/readiness endpoint and prevent a production-ready banner; they should not silently disable reuse or evidence retrieval.

### P0 go-live epic — BG415A/MISV is a local draft, not a Bulgarian filing integration

The MISV test suite is strong for the current declared scope: 130 targeted tests passed. The implementation and documentation also correctly say the output is an unsigned local draft. However, the retained release manifest still records:

- `authority_status=local_unverified`;
- effective date not checked;
- missing national business-rule workbook, WSDL and release notes;
- customs-domain specialist approval not checked;
- signing, B2B submission, retry/idempotency and BG906A response handling out of scope.

XSD validity cannot establish business acceptance. Bulgarian Customs announced that Import Centralised Clearance Phase 2 went into production on 21 April 2025 and links its functional specification through the e-portal; current implementation must be reconciled against the authoritative active package, not only a locally retained schema. See the [Bulgarian Customs MISV-CO2 notice](https://customs.bg/wps/portal/agency/media-center/on-focus/13-12-24-import-phase-2).

## Ticket-ready backlog

Priority definitions:

- **P0:** can produce or hide a wrong legal/tax result, lose evidence, or prevent a reliable declaration result.
- **P1:** materially prevents efficient completion, security, auditability or production operation.
- **P2:** important hardening after the principal trust boundaries are fixed.

### LIVE-BATCH-001 — Add and persist a typed declaration regulatory context

**Priority:** P0
**Smallest implementation surface:** BATCH controls/form parsing, `BatchProcessor.submit_job`, shared regulatory context, decision pipeline and audit DTO.

**Required behavior:** collect or reviewably derive declaration effective date, destination, origin/treatment country, customs procedure and preference claim state; persist once and pass unchanged through code expansion, TARIC, NTM, duty, readiness and export.

**Acceptance criteria:**

- the UI cannot label TARIC checked without all discovery inputs;
- missing inputs create one field-specific reviewer action each;
- item-level reviewed origin reaches the TARIC context or an explicit conflict blocks it;
- SET_9 code/country/date produces an audited 0% result through the normal UI path;
- SET_8 retains base and conditional measures without finalizing unresolved conditions;
- invoice date is never silently substituted for declaration acceptance date;
- unit tests use fake providers; one opt-in integration test records the actual outgoing context.

### LIVE-BATCH-002 — Make the enriched verified bundle authoritative in segmented review

**Priority:** P0
**Smallest implementation surface:** `DocumentEvidencePanel`, `SegmentDetailPanels`, segment-to-bundle projection and correction/revalidation tests.

**Acceptance criteria:**

- a disputed buyer or amount is visible on the exact segment and blocks relevant confirmation;
- `not_checked` never renders as “No exceptions”;
- field verification, confirmation request, source anchor and reviewer correction survive segment switching;
- corrections re-run affected validation and create an auditable event;
- the UI contains one authoritative bundle version/hash, not a synchronous reconstructed alternative.

### LIVE-BATCH-003 — Return a durable job before packet finalization work

**Priority:** P0
**Smallest implementation surface:** `/batch/process/confirmed`, background orchestration and progress state.

**Acceptance criteria:**

- confirmation of a 20-document packet returns a job ID/202 response in at most 2 seconds under the test benchmark;
- triage/reconciliation/validation stages run behind durable progress with timeouts and idempotency keys;
- cached document bundles are reused when their content/reviewer-state hash is unchanged;
- browser disconnect/reload resumes the same job;
- a stage timeout becomes a reviewable issue, not an indefinitely disabled button;
- SET_5/6/11 no longer spend 180+ seconds before job creation.

### LIVE-BATCH-004 — Replace the shared APSW connection with a concurrency-safe repository

**Priority:** P0
**Smallest implementation surface:** raw batch-file repository and route dependencies.

**Acceptance criteria:**

- no global connection/cursor crosses threads or requests;
- parallel verify, PDF stream, primary-selection and OCR-progress requests produce zero thread violations/500s;
- owner/session/tenant isolation remains enforced;
- WAL/busy-timeout/transaction behavior is explicit and tested;
- a stress test uses at least a realistic 20-document access pattern.

### LIVE-BATCH-005 — Use typed JSON-mode SSE events and a recovery path

**Priority:** P0
**Smallest implementation surface:** `/batch/stream/{job_id}`, SSE event DTOs and client reconnection/fallback.

**Acceptance criteria:**

- event payloads serialize `Decimal`, date, datetime, enum and nested Pydantic fields with `model_dump(mode="json")` or an equivalent typed encoder;
- a completed backend line renders exactly once in the grid;
- reconnecting is idempotent and resumes from an event ID/cursor;
- stream failure is visible and falls back to job polling;
- SET_9 and SET_10 no longer show “No Rows To Show” when the backend contains one item.

### LIVE-BATCH-006 — Build a transaction-scoped valuation evidence ledger

**Priority:** P0
**Smallest implementation surface:** document facts, evidence association, valuation input builder, cascade review and readiness.

**Acceptance criteria:**

- every freight, insurance, credit, terminal and inland charge has source, currency, amount, shipment/route association, scope and inclusion decision;
- evidence present in the packet can never default to `not_applicable` without a sourced exclusion decision;
- EXW/FCA charges require pre-entry/post-entry allocation where needed;
- CIF/CIP included carriage/insurance is not double-added;
- SET_9 produces the exact reviewed EUR 595/BGN 1,163.72 benchmark and cannot approve EUR 315;
- SET_5 surfaces the separate freight on the primary valuation review;
- SET_6 reconciles gross invoice, credit and net starting value;
- missing FX blocks approval without collapsing the displayed source amount to zero.

### LIVE-BATCH-007 — Route prior customs evidence into a separate classification dossier

**Priority:** P0/P1
**Smallest implementation surface:** document triage/types, classification fact extraction and dossier adapter.

**Acceptance criteria:**

- codes from customs declarations, export/e-invoice forms, transit item lists, tariff notices and prior calculations are retained with document/page/excerpt provenance;
- prior codes are candidates only and require reviewer confirmation;
- prior duty/VAT/value fields cannot enter current invoice or charge candidate pools;
- SET_5, SET_6, SET_9, SET_10 and SET_11 expected code evidence reaches the classification workbench;
- conflicting expanded/unexpanded perlite codes remain visible until explicitly resolved.

### LIVE-BATCH-008 — Enforce immutable file identity, exact fields and line-set invariants

**Priority:** P0/P1
**Smallest implementation surface:** schema extraction, material verifier, reconciliation, normalized-line adapter and packet validation.

**Acceptance criteria:**

- visible document, hidden active ID, preview and submitted review state change atomically;
- a commercial fact can never be attributed to a freight/supporting filename; immutable file ID is the join key;
- material money, quantity, rate, percentage, identifier, country and package fields use distinct validated types;
- tax/charge extraction requires a valid semantic label and amount/currency structure; impossible outliers are unusable, not included in arithmetic;
- every accepted material field has a source anchor and verification state;
- reliable quantity × unit price = line total and sum(lines) = invoice total equations are exact-Decimal checks;
- a calculated value is marked calculated and requires confirmation;
- SET_8's two line rows proceed with printed or reviewable implied unit prices;
- SET_6/11 exact totals and package counts are recovered or visibly disputed;
- description/quantity/value cannot disappear between OCR, verification, normalization and SSE;
- any line split/merge/drop/recovery emits a reviewed derivation event.

### LIVE-BATCH-009 — Hard-gate primary selection and make OCR bounded/concurrent

**Priority:** P1
**Smallest implementation surface:** upload/process routes, OCR queue and progress channel.

**Acceptance criteria:**

- no OCR/LLM call occurs until the reviewer explicitly selects a primary invoice;
- all first-file fallbacks are removed from legal workflow paths;
- bounded parallel OCR uses backpressure and per-file retry/timeout state;
- content-hash/provider-version caching avoids repeat calls;
- one event/progress channel replaces five-second per-file polling;
- high-confidence supporting documents can be batch-confirmed only when no material exception exists; human approval remains explicit.

### LIVE-BATCH-010 — Make the protected corpus runner genuinely live

**Priority:** P1
**Smallest implementation surface:** `tests/regression/packet_runner.py`, local raw-path mapping and evaluation reports.

**Acceptance criteria:**

- `--live` uses live OCR, triage, verifier, classification, origin, valuation and TARIC adapters, not replay implementations;
- the run fails if any required stage is replayed;
- provider/model/version, call count, latency, error category and cost estimate are recorded without document content;
- replay, shadow-live and protected-live modes are separately named;
- protected metrics cover line recall, exact-money accuracy, critical silent errors, rate-retrieval coverage, valuation reconciliation and UI/backend agreement;
- raw local document mappings and screenshots stay outside Git.

### LIVE-BATCH-011 — Make default logs content-safe and unify raw-document retention

**Priority:** P1
**Smallest implementation surface:** unsafe response log call sites, formatter tests, raw artifact repository and retention service.

**Acceptance criteria:**

- warnings/errors never include raw LLM/OCR/user values or response substrings;
- safe call-site helpers emit event IDs, hashes, sizes and error classes only;
- synthetic tests prove product/company/location/free-text amount markers are absent from every default sink;
- raw uploads and derived jobs share TTL, legal-hold, owner deletion and auditable tombstone rules;
- expiry tests verify source bytes, caches and derived artifacts are deleted together;
- deployment documentation states encryption-at-rest and provider-retention assumptions.

### LIVE-BATCH-012 — Expose production dependency health

**Priority:** P1
**Smallest implementation surface:** configuration validation and health/readiness endpoint.

**Acceptance criteria:**

- production startup fails closed on a development session secret;
- product master, origin index, OCR, LLM, TARIC content and schema-release status are individually reported;
- degraded capabilities are visible to the reviewer and telemetry without PII;
- readiness distinguishes developer mode, degraded review mode and production-ready mode.

### LIVE-BATCH-013 — Complete authoritative BG415A/MISV conformance and submission as a separate epic

**Priority:** P0 go-live epic
**Smallest implementation surface:** release evidence, business rules, snapshot/export gate, signing and B2B transport. This must remain separate from extraction tickets.

**Acceptance criteria:**

- active Bulgarian release artifacts have authoritative source, checksum, effective date and retained rollback package;
- workbook/codelist/business-rule coverage is mapped and reviewed by a Bulgarian customs specialist;
- current TARIC/NTM, document codes, supplementary units, procedures, guarantees and authorizations are checked before approval;
- XML is generated only from an approved immutable snapshot;
- approved signing profile/certificate handling is implemented and audited;
- B2B envelope, idempotent retries, timeouts and BG906A/other responses are handled visibly;
- accepted and rejected conformance fixtures are retained without customer data;
- until all gates pass, every export remains labelled **unsigned local review draft—not submitted/not accepted**.

### LIVE-BATCH-014 — Preserve usable duty results when a supplemental lookup fails

**Priority:** P2 static hardening
**Smallest implementation surface:** `TaricDutyService.get_duty_rate_with_warnings` and TARIC enrichment status mapping.

The service currently changes the overall outcome to `upstream_failure` if any warning or duty-expression supplemental lookup falls back, even when the primary measure evaluation succeeded. This was not reproduced in the three direct benchmarks, so it is a static risk rather than a confirmed live defect.

**Acceptance criteria:**

- primary measure discovery, regulatory warnings, duty expression and NTM have separate statuses;
- a valid discovered rate remains visible as provisional when a supplemental lookup fails;
- the aggregate never claims fully checked until all mandatory components succeed;
- tests cover all partial-failure combinations.

## Recommended implementation order

1. **Stop unsafe presentation:** LIVE-BATCH-001 through 006. These address missing legal context, hidden disputes, missing jobs, database 500s, empty completed grids and incorrect valuation approval.
2. **Restore evidence integrity:** LIVE-BATCH-007 and 008. Codes, lines, amounts and conflicts must survive into the correct domain.
3. **Make the workflow operable and measurable:** LIVE-BATCH-009 through 012.
4. **Only then promote XML:** LIVE-BATCH-013, with 014 as TARIC hardening.

Do not begin signing/submission work while the source declaration can still omit freight, lose origin, hide verifier disputes or fail to display completed lines.

## Test and command evidence

### Targeted mock-only tests

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'
.\.venv\Scripts\python.exe -m pytest tests/test_batch_taric_enrichment_pipeline.py tests/test_taric_enrichment_failure_states.py tests/regression/test_packet_regression.py tests/test_audit_batch_012_misv_conformance_coverage.py -q
# 42 passed in 9.23s

.\.venv\Scripts\python.exe -m pytest tests/misv -q
# 130 passed in 14.56s

.\.venv\Scripts\python.exe -m pytest tests/test_audit_batch_008_primary_invoice_resolution.py tests/test_batch_ocr_state_transitions.py tests/test_batch_review_large_packet.py tests/test_vertical_packet_review_workflow.py tests/test_batch_retention.py tests/test_batch_sensitive_logging.py -q
# 42 passed in 9.40s
```

No live service was called by those tests.

### Offline packet runner

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'
.\.venv\Scripts\python.exe tools/run_live_packet_regression.py
```

Result: five packet snapshots completed in replay/offline mode. SET_5, SET_7, SET_8 and SET_9 returned normalized replay lines; SET_6 blocked before decision. This is contract evidence, not live provider accuracy.

### Gated “live” runner

```powershell
$env:CUSTOMS_USE_MOCK_LLM='false'
$env:LIVE_LLM_REGRESSION='1'
.\.venv\Scripts\python.exe tools/run_live_packet_regression.py --live --packet SET_8
```

Result: exited before provider execution because the fixture referenced a missing local raw path. Static inspection additionally showed that later stages would still use replay providers.

### Direct real TARIC service benchmark

```powershell
@'
import asyncio
from customs_assistant.core.duty_service import TaricDutyService

CASES = [
    ('SET_8', '2809200010', 'CN', '2020-10-02'),
    ('SET_9', '6806209000', 'TR', '2024-12-04'),
    ('SET_11', '3401209000', 'TR', '2020-04-24'),
]

async def main():
    service = TaricDutyService()
    for packet, code, country, ref_date in CASES:
        result = await service.get_duty_rate_with_warnings(
            code, country, reference_date=ref_date
        )
        print(packet, result.base_rate, result.effective_rate,
              result.rate_is_final, result.lookup_outcome.value)

asyncio.run(main())
'@ | .\.venv\Scripts\python.exe -
```

Result: SET_8 `5.5 / None / False / conditional_measure`; SET_9 `0.0 / 0.0 / True / successful_determination`; SET_11 `0.0 / 0.0 / True / successful_determination`.

### Synthetic warning-log diagnostic

```powershell
@'
import logging
from customs_assistant.core.logging_config import SensitiveDataFormatter

fmt = SensitiveDataFormatter('%(levelname)s %(message)s')
record = logging.LogRecord(
    name='audit', level=logging.WARNING, pathname=__file__, lineno=1,
    msg='Malformed model response: PRODUCT-GRADE ALPHA supplied by DEMO INDUSTRIES in TESTVILLE, amount twenty thousand units',
    args=(), exc_info=None,
)
line = fmt.format(record)
for marker in ('PRODUCT-GRADE ALPHA', 'DEMO INDUSTRIES', 'TESTVILLE', 'twenty thousand'):
    print(marker, marker in line)
'@ | .\.venv\Scripts\python.exe -
```

Result: all four markers returned `True`; default WARNING output did not redact them.

## Limitations and follow-up validation gate

- Ten packets are valuable adversarial evidence but are not a statistically representative production population.
- Prepared customs declarations/rate sheets were used as comparison evidence, not unquestioned legal ground truth.
- Direct TARIC results are date/code/country-specific and remain subject to measure conditions, document validity and reviewer confirmation.
- Real browser runs incurred provider calls, but the application does not yet expose complete provider cost telemetry.
- A complete test suite was not rerun because this audit changed no production code and targeted tests covered the inspected boundaries. The last remediation report records a separate complete mock-only suite.
- No MISV submission, signature or customs-acceptance test was attempted; the product does not implement that authority boundary.
- Temporary screenshots/raw working copies contain commercial data. They should be deleted or retained under an approved audit/legal-hold policy, not attached directly to tickets.

### Exit gate for the next pilot

Before another declaration-grade pilot, require all of the following:

1. LIVE-BATCH-001 through 008 closed with tests;
2. all ten packets complete the normal UI path with no hidden critical disagreement, no route 500, no missing grid row and no indefinite busy state;
3. exact SET_9 valuation arithmetic reconciles;
4. dated TARIC status is visible and source-stamped for every packet with sufficient inputs;
5. protected live-run metrics are produced by real—not replay—providers;
6. XML remains disabled except as a clearly labelled review draft until LIVE-BATCH-013 is complete.

## Final conclusion

The codebase now contains many of the right domain models, but the live product is still failing at the boundaries that determine trust: authoritative verification, declaration context, evidence association, durable orchestration, concurrent storage and result transport. The fastest path to the stated business goal is not more autonomous reasoning or XML UI polish. It is to make one verified fact graph flow deterministically from document review through classification, origin, valuation and dated TARIC evaluation into one canonical readiness state, with explicit reviewer actions at every unresolved legal condition.
