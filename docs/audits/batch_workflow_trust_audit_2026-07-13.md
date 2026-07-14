# BATCH workflow trust and customs-compliance audit

**Date:** 13 July 2026
**Repository:** `customs_automation` at `b5305fb8` on `master`
**Audit mode:** Report-only; no product code, configuration, tests, declarations, or customer documents were modified
**Live providers used:** Mistral OCR and Google Gemini through the repository's configured provider abstractions
**Legal posture:** This is a technical and customs-domain quality assessment for human review. It is not legal advice, a binding tariff decision, or authorization to file a declaration.

## Executive verdict

The current BATCH workflow is **not trustworthy for declaration-grade automation or unattended XML production**. It is usable as an early assisted-document-review workspace, but only if a customs professional independently verifies the packet, classification, origin, customs value, duty measures, supplementary units, and declaration data.

Eight additional out-of-sample packets (SET_1, SET_3, SET_4, SET_6, SET_7, SET_9, SET_10 and SET_11) did not improve that verdict. Independent document review found repeatable evidence for the same weaknesses, and live Gemini-backed runs of SET_3, SET_7 and SET_9 reproduced the primary-invoice and duty failures while exposing new fail-unsafe defects: silent invoice-line loss, a VAT identifier interpreted as a nine-digit tax amount, percentages/references interpreted as money, charges associated to the wrong shipment, multimodal legs treated as contradictions, and expert calculation documents contaminating current transaction values. The score therefore remains **28/100**.

The failure is not primarily that the LLM “reasons badly.” The larger problem is the workflow contract around the models:

1. decisive facts are lost or assigned to the wrong document role before reasoning starts;
2. identical goods are classified independently, then grouped after contradictory decisions already exist;
3. historical TARIC context is not propagated end to end;
4. applicable measures are not evaluated as a set, so a suspension, preference, quota, trade-remedy or conditional measure can be ignored;
5. missing origin and provider fallback can appear as a completed check instead of a blocker;
6. packet, filing, domain and XML readiness are presented through different gates;
7. the XML output is correctly an unsigned local draft, but the current UI does not make the gap between “mappable XML” and “submission-ready declaration” sufficiently concrete.

The live SET_8 run is the decisive example. The packet contains enough evidence for a professional to identify Chinese-origin aqueous phosphoric acid at 85%+, yet the application:

- lost the origin and chemical composition evidence;
- classified two materially identical lines under different headings;
- did not determine a duty rate;
- did not calculate a usable customs value/duty result;
- surfaced an XML setup screen that counted four setup blockers but did not represent the unresolved customs-domain blockers.

Independent review also found that the prepared expert SET_8 declaration itself is probably not fully correct. It used the historically appropriate TARIC code `2809200010`, but applied 5.5% duty even though the 2020 EU autonomous-suspension regulation lists the exact 85%+ phosphoric-acid product at 0%. The declared KPP supplementary quantity also appears inconsistent with the certificate of analysis. This confirms that expert declarations should be treated as comparison evidence, not unquestioned ground truth.

## Trust scorecard

These scores are qualitative audit ratings, not statistical accuracy estimates. A statistically defensible score requires a representative, labelled packet corpus.

| Workflow stage | Score | Audit conclusion |
|---|---:|---|
| Upload and packet creation | 2/5 | Upload works, but the first file is made primary without invoice evidence. |
| OCR and text recovery | 3/5 | Both providers ran successfully and much text was recovered, but layout, totals and cross-page semantics are not reliably preserved. |
| Document triage and role assignment | 1/5 | Several high-impact documents were misclassified; legal guidance became origin proof and logistics documents became invoices. |
| Structured fact extraction | 2/5 | Basic invoice totals can be good, but parties, dates, total/line semantics, origin, HS and composition are often lost or corrupted. |
| Declaration-line normalization | 2/5 | Invoice lines are produced, but evidence linking, total allocation, packaging and product identity are not reliable enough. |
| TARIC classification | 1/5 | Identical goods received incompatible codes; packet HS evidence and technical certificates did not constrain the decision. |
| Origin determination | 1/5 | A.TR semantics are partly understood, but origin proof can be fabricated by role promotion and clear Chinese origin was missed. |
| Customs valuation | 2/5 | The UCC method cascade exists, but evidence gates, cost-role triage and user-facing finality prevent reliable packet outcomes. |
| TARIC/NTM and duty | 0/5 | Historical date is dropped, missing origin is not handled as a precondition, provider fallback is ambiguous, and measure selection ignores suspensions. |
| Readiness and reviewer control | 1/5 | Multiple readiness models diverge; the packet and XML views do not expose one canonical set of blockers. |
| BG415A/MISV draft | 1/5 | There is useful snapshot, lineage and XSD machinery, but it is an unsigned local draft with incomplete/unverified national rule coverage. |
| Auditability | 3/5 | Provenance and immutable-snapshot components are strong, but source facts and domain outcomes can still be wrong before they are audited. |

**Overall declaration-trust assessment: 28/100 — do not file from the current output.**

## Scope and method

The audit combined four evidence streams across ten real packet fact patterns:

- static review of BATCH, document-intelligence, classification, origin, valuation, duty, readiness and MISV/BG415A code;
- review of existing unit, workflow, regression and XML tests;
- independent visual and textual review of SET_1, SET_3, SET_4, SET_5, SET_6, SET_7, SET_8, SET_9, SET_10 and SET_11 and the available prepared customs outputs;
- a real-provider black-box run of the local application using five representative packets: SET_5, SET_8, SET_3, SET_7 and SET_9.

The real application was started with mock LLM mode disabled and the configured Google provider selected. Logs confirmed successful Mistral OCR and Gemini model calls. No direct provider SDK was introduced and no source code was changed.

### Evidence integrity

| Artifact | SHA-256 |
|---|---|
| SET_5 packet archive | `D49E65F84E690D7AE3370694073D57C2F6B319737B0A2D9CD73721B08EF4997D` |
| SET_8 packet archive (the supplied path is named `SET_8.rar`, not `SEG_8.rar`) | `6A8F08D20A8A2774F91679F63C361E5F338160FCD4EDB645373BE0AA8C6BF834` |
| SET_8 prepared-declarations archive | `06855EE89A4625102CD0A02AEBB48AAB0FD4AE9FFF45ABA1F3ED716B8438F1C8` |
| SET_5 prepared declaration PDF | `5B6BA510B00B559C2B90817CBE0F9775D964FC919885339DA89804F35D404394` |
| SET_1 packet archive | `106DF9D66816F159BD46F4BE3A2B05FCF3D18B026DF735C55FF26BD49613E612` |
| SET_3 packet archive | `A41A7A47EA48CAF509566324128219C07B06B5940EFB59B9186D359B130F1F65` |
| SET_4 packet archive | `9E209957A1DDBFD3AF7B415B83F0388D8AB35BEAB6206E3A6301308C324F4B43` |
| SET_6 packet archive | `3FE63E88B644E6758BAD5E148D944029A27C1CB20B77904A95AE6351BF5A09F3` |
| SET_7 packet archive | `11214712554970F809806DDC6017D745E12823BB57E5432DF680F38FD97B8350` |
| SET_9 packet archive | `C35E3CB847A0F44F880D47B63ACDA5495B40DE8E5052A469273820151BB54D4C` |
| SET_10 packet archive | `EEBB8F22C1D251EB091DE9C0841AA157FE0CDE7DEB6E522A4FBA69E7859191A3` |
| SET_11 packet archive | `F84949E1E62278D4AAC46F030FA9B989B63D1A859EC57EE7DC053963F8DD3B34` |

All extracted working copies and screenshots are local audit artifacts. They must not be published or attached to tickets without redaction because the source packets may contain commercially sensitive data.

## End-to-end architecture observed

```mermaid
flowchart LR
    A["Upload packet"] --> B["First file marked primary"]
    B --> C["OCR and segmentation"]
    C --> D["Deterministic + LLM triage"]
    D --> E["Document schemas and fact extraction"]
    E --> F["Normalize declaration lines"]
    F --> G["Classify each line independently"]
    G --> H["Group by selected tariff candidate"]
    H --> I["Origin, valuation, TARIC/NTM and duty"]
    I --> J["Packet/domain/filing readiness"]
    J --> K["Approved snapshot"]
    K --> L["BG415A mapping + XSD + partial conformance"]
    L --> M["Unsigned local XML draft"]
```

The most consequential ordering error is `classify each line independently → group by selected code`. Grouping should establish the product decision unit before classification, using shared evidence and deterministic consistency checks.

## Packet comparison: SET_5

### Independent document understanding

The packet describes an import from Türkiye of PVC resin, commercial invoice `CI-TR-24-127-2` dated 11 March 2024:

- product: INOVYN 267RC PVC resin;
- invoice quantity: 22.50 metric tonnes;
- net/gross mass: 22,500 / 22,840 kg;
- 18 big bags;
- declared invoice HS: `390410`;
- invoice amount: EUR 20,250;
- Incoterm: FCA Istanbul;
- certificate of origin: Belgium;
- A.TR movement certificate: evidence of free-circulation/customs-union status, not proof of origin;
- freight invoice: EUR 1,250 / BGN 2,444.79 from Türkiye to Haskovo.

The European Commission describes A.TR as proof of the customs status of goods in free circulation. It does not replace the separate determination of origin. See [EU–Türkiye customs-union guidance](https://taxation-customs.ec.europa.eu/turkey-customs-unions-and-preferential-arrangements_en).

### Prepared declaration comparison

| Topic | Prepared declaration | Independent assessment | Live system |
|---|---|---|---|
| Commodity | `390410` family, PVC resin | Consistent with packet description; exact 10-digit and measure set still require date-specific TARIC confirmation | SET_5 did not reach a stable end result after review/reload |
| Origin | Belgium | Supported by the separate origin certificate | Origin role was partly extracted, but one guidance document was falsely promoted to origin proof |
| Customs-union treatment | A.TR / `9TR`; duty due 0 | Conceptually correct for qualifying industrial goods in free circulation; A.TR is not origin evidence | A.TR text semantics were described correctly, but the certificate number was missed |
| Customs value | BGN 42,050.35 | Arithmetic equals invoice converted at 1.95583 plus the full freight invoice | No reliable final result |
| Third-country duty | 6.5%, theoretical BGN 2,733.27; due BGN 0 | Plausible presentation, subject to historical TARIC confirmation | No reliable final result |
| VAT | BGN 8,410.07 | Arithmetically 20% of the stated customs value when customs duty due is zero | No reliable final result |

### SET_5 caveat the expert declaration does not resolve

Under FCA, transport to the place of introduction into the EU customs territory is an Article 71 customs-value addition, while distinguishable post-entry transport may be excluded under Article 72. The expert added the full Türkiye-to-Haskovo freight invoice. That is conservative but may overstate customs value if the post-entry leg can be objectively split. The product needs a route-cost allocation question and explicit reviewer decision instead of an all-or-nothing freight amount. The EU Commission summarises the transaction-value method and Articles 70–74 on its [customs valuation page](https://taxation-customs.ec.europa.eu/customs/calculation-customs-duties/customs-valuation_en).

## Packet comparison: SET_8

### Independent document understanding

The packet describes two containers of food-grade phosphoric acid imported from China in 2020:

- invoice date: 10 August 2020;
- delivery term: CIF Varna;
- total invoice: USD 41,859;
- net/gross mass: 52,900 / 54,838 kg;
- packages: 404;
- line 1: 13.3 tonnes in 380 × 35 kg packages at USD 810/tonne, USD 10,773;
- line 2: 39.6 tonnes in 24 × 1,650 kg IBCs at USD 785/tonne, USD 31,086;
- certificate of origin: China;
- invoice HS: `2809.20`;
- certificate of analysis: phosphoric acid 85.19%, P2O5 61.7%;
- one terminal/service invoice: BGN 803.06 before VAT;
- another downstream service/transport invoice: BGN 664.98 before VAT.

### Classification and duty

The prepared declaration uses TARIC `2809200010`. Independent review supports that historical suffix. The 2020 EU autonomous-suspension regulation identifies:

- CN `ex 2809 20 00`;
- TARIC suffix `10`;
- aqueous phosphoric acid, CAS RN 7664-38-2, containing 85% or more phosphoric acid;
- autonomous duty rate 0%;
- application from 1 January 2020.

See [Council Regulation (EU) 2019/2197, entry for 2809 20 00 10](https://eur-lex.europa.eu/legal-content/GA/TXT/?qid=1780722531691&uri=CELEX%3A02019R2197-20191227).

The packet description and 85.19% analysis match that product wording. Therefore the prepared declaration's 5.5% third-country duty is **probably wrong**, subject to a customs specialist confirming product identity, the historical measure conditions and absence of an exclusion not visible in the packet.

The application would also produce the wrong result even if it recovered the correct code and origin. A direct call through the repository duty service returned the first 5.5% third-country measure while the same official response also contained the 0% autonomous suspension. The selector does not rank or resolve measure applicability; it chooses a customs-union measure when available and otherwise returns the first measure.

### Value, VAT and supplementary unit

| Topic | Prepared declaration | Independent assessment | Live system |
|---|---|---|---|
| TARIC | `2809200010` | Supported for the 2020 85%+ product | Line 1: food preparation code; line 2: 2809 family |
| Origin | China | Supported by certificate and shipment evidence | Missing / requires more information |
| Customs value | BGN 70,021.32 | Arithmetic is correct: USD 41,859 × 1.67279; CIF Varna already includes transport/insurance to Varna | No usable final valuation |
| Duty | 5.5%, BGN 3,851.17 | Probably wrong because the exact product was listed for 0% autonomous suspension | Duty unavailable; service design would still select 5.5% |
| Import-VAT base | BGN 74,675.55 | Equals customs value + stated duty + BGN 803.06 terminal cost; treatment of first-destination costs is plausible, but depends on service scope and known destination | Terminal invoice ignored as a payment order |
| VAT | BGN 14,935.11 | Arithmetic follows the expert base. If duty is 0 and only BGN 803.06 is added, illustrative VAT becomes BGN 14,164.88 | No usable final result |
| Supplementary quantity | 22,532.755 KPP | Appears wrong: it equals half the net mass × 85.19% acid, not total shipment × P2O5 | Composition evidence was not extracted |

If KPP means kilograms of diphosphorus pentoxide and the declaration covers the full 52,900 kg shipment, the COA value of 61.7% implies **32,639.3 kg P2O5**, subject to confirming the historical supplementary-unit requirement and the declared goods scope. This must be reviewed by a customs specialist before any correction is filed.

The second BGN 664.98 invoice cannot be automatically included or excluded from the packet alone. The product should ask whether it relates to the known first destination at the time of import and whether the amount is already included elsewhere, then record the decision separately for customs value and import-VAT base.

## Live black-box findings

### SET_5

1. The first uploaded file, the A.TR certificate, became the primary invoice automatically.
2. Manual correction to the commercial invoice was possible, but later reload returned to a state in which the A.TR was again primary, indicating fragile primary-state persistence/reconstruction.
3. The commercial invoice total and core product description were extracted, but the buyer was confused with a seller stamp, unit price was missing, and the document segment role contradicted the primary selection.
4. The electronic invoice representation was treated as an independent commercial invoice; no duplicate/representation link was shown.
5. The freight invoice amount was extracted, but seller/buyer were reversed, invoice date selection was wrong and route evidence was missing.
6. The CMR year was transposed from 2024 to 2042; carrier, vehicle and route facts were not reliably structured.
7. The certificate of origin yielded Belgium, but authority/stamp fields contained broad HTML/table text.
8. A rules-of-origin guidance document was correctly identified as rules/ignored by both deterministic and LLM components, yet the final role became certificate-of-origin/supporting-origin evidence.
9. The A.TR UI explanation correctly distinguished free circulation from origin, but the visible certificate number `G1443208` was not extracted.
10. The run ended in packet review with `primary_not_found_missing_ci` log signals and did not produce a stable declaration outcome.

### SET_8

1. The commercial invoice provided the date, seller, currency, totals and two lines, but buyer, unit prices, line value field and clean Incoterm place were incomplete.
2. Both terminal/service invoices were labelled payment orders and ignored.
3. The bill of lading captured 404 packages but only one container's gross mass, lost container IDs and route, and polluted route/carrier fields with table text.
4. The certificate of analysis and quality certificate were recognized as technical documents but did not produce the 85.19% acid and 61.7% P2O5 facts needed for classification and supplementary units.
5. The certificate of origin did not produce China or the printed HS `2809.20` as usable decision facts.
6. A health certificate became a freight invoice and generated false goods/invoice issues.
7. An arrival notice and forwarding order became commercial/primary invoices, adding false currency and quantity conflicts.
8. The packing list used a per-package or partial value as shipment weight and did not preserve the two packaging rows plus totals.
9. Packet review showed 11 issues, 12 actions and zero blockers, while the later domain pipeline was unable to establish classification, origin, valuation or duty.
10. Two identical product lines received incompatible tariff decisions: a food-preparation code for line 1 and heading 2809 for line 2.
11. TARIC calls failed repeatedly; the audit export recorded no document HS/CN codes and no usable duty.
12. The audit payload reported `filing_readiness=not_ready_for_filing`, 19 warnings, null decision synthesis, generic A.TR guidance irrelevant to a China packet, and `national_xml_feasible=false`.
13. The XML setup screen counted only declarant/importer/sender/office setup blockers, not the unresolved line, origin, value, duty and packaging problems.

Supporting browser evidence is indexed in [the QA report](../../.gstack/qa-reports/qa-report-localhost-2026-07-13.md).

## Out-of-sample validation across eight additional packets

The added packets are not a random or statistically representative population, but they are materially different transactions: polymers, soap intermediates, expanded perlite, several Incoterms, road and sea movements, single- and multi-product invoices, A.TR/free-circulation evidence, certificates of origin, product-specific certificates of analysis, insurance, transit documents, local charges and a prepared customs calculation. They are therefore strong adversarial validation cases for workflow contracts.

| Packet | Independent transaction facts | What the packet validates or newly exposes | Live run |
|---|---|---|---|
| SET_1 | HDPE resin, 23.375 MT, EUR 25,712.50, DAP Sofia; certificate states Germany; A.TR and shipment from Türkiye | A.TR/free circulation must not overwrite German origin; broker-service invoice is not goods value; product grade/technical evidence is needed before confirming a 3901 classification | No |
| SET_3 | PVC INOVYN 267RD, 22.5 MT, EUR 20,700, FCA Istanbul; invoice HS 390410; Belgian origin certificate; EUR 1,250 matching freight | Positive origin and tariff-candidate evidence is clear; FCA freight must enter a reviewed border-allocation ledger; rules/guidance is not origin proof | Yes |
| SET_4 | Sibling PVC shipment with the same goods/value but a different truck | Packet contains two EUR 1,250 freight invoices, only one matching the SET_4 vehicle/order; naive packet-wide charge aggregation would double-count or attach SET_3 freight | No |
| SET_6 | Soap noodles 80/20, 22,000 kg, CIF Varna, credit-adjusted USD 18,581.20; Türkiye origin; COA composition | The eight-page “commercial invoice” contains one invoice page plus seven cargo-photo pages; file-level roles are insufficient. Destination/post-arrival charges must not be blindly added to CIF customs value | No |
| SET_7 | Expanded polystyrene, five grades, 32 MT, USD 50,240, CIF Varna; five product COAs; two containers | Multi-product line completeness, per-grade COA/lot linking and complementary container documents are mandatory; sea plus road is one route chain, not a contradiction | Yes |
| SET_9 | Expanded perlite, 500 kg, EUR 315, EXW; EUR 280 freight; prepared code `6806209000` | Exact benchmark: BGN 616.09 invoice + BGN 547.63 freight = BGN 1,163.72 customs value; 0% duty; BGN 232.74 VAT. Prepared outputs must be advisory evidence, not current invoice facts | Yes |
| SET_10 | Filter-aid expanded perlite, 20,240 kg, USD 5,566, EXW; BGN 3,559.60 freight; Türkiye; “not insured” declaration | Explicit negative evidence should set insurance addition to zero; EXW transport needs route/border allocation; technical use and particle-size evidence must reach classification | No |
| SET_11 | Soap noodles 80/20, 22,000 kg, USD 19,800, CIP; Türkiye; COA and insurance certificate | CIP carriage/insurance inclusion must prevent double-addition while still validating the insurance evidence; e-invoice/PDF representations must be linked | No |

### Live SET_3 result: clear context, no duty result

- The first uploaded certificate of origin became the main invoice. The real commercial invoice had to be selected manually.
- Real OCR read the invoice number as `11` from address text rather than `CI-TR-24-064-1`; it missed the date, unit price and invoice total on the review screen.
- The final workflow displayed tariff `3904.10.00.80` and origin Belgium, yet duty remained “—”. This directly reproduces the user's reported defect: a packet with a usable code candidate and country still does not obtain a rate.
- Customs value remained EUR 20,700 even though the matching FCA freight invoice is EUR 1,250 and requires a reviewed pre-border allocation.
- The packet proposed a transport reference as `24 EUR` goods value and calculated a false line sum of EUR 64,240 against the EUR 20,700 invoice.
- Ten review issues and zero blockers were shown despite the missing duty and unreconciled value.

### Live SET_7 result: silent line loss and destructive money typing

- The first COA became the primary invoice. Charge invoices, insurance, bill of lading, arrival/dispatch documents and manifest were mostly unknown.
- Invoice OCR retained only three of five product grades, dropping BF395M and BF495 without a blocking line-completeness invariant.
- The buyer VAT identifier `BG 131177940` became a **USD 131,177,940 VAT amount**, producing a displayed balance difference of **−USD 131,155,332**.
- A later stage displayed five lines again, but there was no reviewed explanation for the count changing from three to five. Silent loss followed by silent reappearance is not an auditable reconciliation.
- Two packing lists for two containers were offered as conflicting alternatives even though they are complementary. Normal sea and road legs were treated as a transport-mode conflict.
- The result displayed line-level duty amounts, but every line remained blocked and the route, currency/value derivation and supporting evidence were not declaration-safe.

### Live SET_9 result: correct code/rate, wrong customs value

SET_9 provides the strongest exact benchmark because the packet includes a prepared customs calculation. The prepared output is not assumed legally infallible, but its arithmetic reconciles to the source invoice and freight document.

| Element | Source-supported benchmark | Live BATCH result | Assessment |
|---|---:|---:|---|
| TARIC | `6806209000` | Internally `6806209000`; UI `6806.20.90` | Candidate matched, but declarable 10-digit code and legal date should be explicit in the UI/audit |
| Origin | Türkiye | Türkiye | Matched |
| Invoice value | EUR 315 / BGN 616.09 | EUR 315 | Source amount matched |
| Freight addition | EUR 280 / BGN 547.63 | Omitted | Incorrect for the demonstrated EXW benchmark |
| Customs value | BGN 1,163.72 | EUR 315 invoice only | Incorrect and unreconciled |
| Duty | 0% / BGN 0 | EUR 0.00 | Rate outcome matched, but the base was wrong |
| Import VAT | BGN 232.74 | Not established as a reconciled declaration result | Incomplete |

The prepared customs documents also polluted the current transaction candidates: the 20% rate text appeared as `20 PEN` goods value/currency, and the benchmark VAT amount BGN 232.74 was offered as a possible goods value/invoice total. An MSDS was classified as an air waybill, creating a false road/air conflict, while a CMR was offered as a transport invoice. These are trust-boundary failures: prior declarations, duty sheets and calculations may corroborate a result, but they cannot populate the commercial transaction ledger.

### Cross-packet conclusion

The new evidence changes the remediation emphasis, not the verdict. The dominant risk is now demonstrably broader than OCR accuracy: untyped semantic candidates are allowed to cross legal domains, documents are not scoped to a transaction or route segment, and no fail-closed invariant checks whether line counts and monetary equations remain stable between stages. Those controls must precede further XML productization.

## Root-cause analysis

### 1. Primary document is selected before evidence exists

`app/main.py` marks the first uploaded file as primary through `is_primary=is_first`. This makes archive ordering a business decision. Later triage can expose contradictions, but the initial wrong primary influences extraction, validation and user trust.

**Required behavior:** primary invoice selection must be a scored, reviewable decision after segmentation, or remain unresolved. Filename hints may assist but cannot be the sole authority.

### 2. Triage reconciliation can promote legally negative evidence

`batch/document_intelligence/triage.py` reconciles deterministic and LLM signals, but the live guidance document showed that the final priority/conflict path can override two correct lower-level results. There is no strong hard-negative rule for language such as “guidance,” “rules,” “example,” or “does not certify origin.”

**Required behavior:** a negative-evidence classifier must prevent guidance, blank templates, explanatory notes and example certificates from becoming shipment proof. Conflicts should fail to `unknown`/review, never to a stronger evidentiary role.

### 3. Stable schemas do not capture decisive certificate facts

The certificate-of-origin review schema focuses on origin fields and does not provide a reliable goods/HS row contract. Technical certificate schemas do not carry the concentration and compound facts needed by the declaration workflow. Generic HS extraction exists, but evidence-routing policy treats document tariff codes as review-only and the live run logged none.

**Required behavior:** add typed, provenance-bearing certificate goods rows and technical analyte results. Printed supplier/certificate HS codes may become corroborating candidates, never final classifications by themselves.

### 4. Classification happens before product grouping

`decision_pipeline.py` normalizes lines, classifies them concurrently with `asyncio.gather`, overwrites each line with its selected code, and only then groups lines. `declaration_line_grouping.py` uses the selected tariff candidate in the grouping key. This guarantees that contradictory model choices split the very lines that should constrain one another.

**Required behavior:** build deterministic product candidates from description, material/composition, SKU, manufacturer and packet links; group before classification; classify once per group; propagate one reviewed decision to member lines.

### 5. Historical reference date is dropped at the TARIC boundary

The decision pipeline derives a reference date from the invoice and places it in the TARIC context. `enrich_declaration_taric_line` then calls `get_duty_rate_with_warnings(code, country)` without passing that date, and the provider protocol does not require it. Classification itself can also resolve current children before the historic duty call.

For SET_8, current `2809200000` is not the correct declarable node for the 2020 query; historical suffix `2809200010` is decisive.

**Required behavior:** an immutable `RegulatoryContext` containing effective date, origin, destination, procedure and preference must be mandatory at every classification, TARIC, NTM, supplementary-unit and duty boundary.

### 6. Missing origin is treated as a provider call, not a precondition failure

The live SET_8 duty lookup was made without a usable origin country. That produced retries and HTTP 500 responses. Direct service calls with `2809200010`, `CN`, and `2020-10-02` succeeded. The user-observed “TARIC cannot return a duty rate” is therefore frequently an upstream data-contract failure, not pure endpoint unreliability.

**Required behavior:** if origin, date or declarable code is missing, do not call TARIC. Return a stable blocker identifying the missing precondition and its source lineage.

### 7. Duty fallback can be labelled as a completed check

`TaricDutyService` catches upstream failures and can return a result with `rate=None` plus fallback metadata. `taric_enrichment.py` mainly treats thrown exceptions as lookup failure, so a swallowed failure may be represented as checked/provisional rather than failed/not-checked. Existing tests emphasize provider exceptions and do not cover a non-throwing no-rate result.

**Required behavior:** `rate=None`, missing declarable-code confirmation, stale snapshot or incomplete measure evaluation must never be `checked`. Use explicit `blocked`, `not_checked`, `lookup_failed`, or `no_applicable_measure` statuses.

### 8. The duty selector ignores measure applicability and precedence

`_select_duty_measure` returns the first customs-union duty for a country, otherwise the first measure. It does not resolve autonomous suspensions, preferences, end-use suspensions, quotas, anti-dumping/countervailing duties, exclusions, document conditions, footnotes or measure validity as a coherent set.

For SET_8 the official response contains a 5.5% third-country measure and a 0% autonomous suspension. The code returns 5.5% because it appears first.

**Required behavior:** duty determination must evaluate all applicable measures, conditions and evidence; output both the base rate and the selected effective measure set, with legal basis and unresolved conditions.

### 9. Valuation logic exists, but cost evidence is not delivered to it

The valuation module contains the Article 70–74 method cascade and Incoterm adjustment concepts. In practice, strict evidence requirements and document-role errors block the workflow. Terminal costs, freight scope, insurance and first-destination costs need a typed ledger with separate customs-value and import-VAT decisions.

**Required behavior:** never infer “ignored” from a payment-document label. Extract every monetary charge into a ledger, deduplicate it, identify route/service scope, and require explicit inclusion/exclusion decisions.

### 10. Readiness is fragmented

Packet review, filing readiness, per-domain readiness, line approval guards, XML mapper readiness and snapshot export conformance are separate. The XML setup page invokes mapper readiness on mutable job lines; final download requires an approved snapshot and conformance report. The UI can therefore show four XML setup blockers while the declaration is not remotely ready.

**Required behavior:** one versioned readiness aggregate must drive every screen and export. It must expose status per extraction, triage, packet, line normalization, classification, origin, valuation, duty, TARIC/NTM, supplementary units, BG415A mapping, XSD and national business rules.

### 11. BG415A is a useful draft subsystem, not a filing integration

Positive controls already exist:

- immutable declaration snapshots and separate approval records;
- packet-snapshot binding and stale-state gates;
- field lineage and hashes;
- XSD compilation/validation;
- explicit `can_submit=False`, unsigned-draft notices and audit attempts.

However, the bundled MISV 5.07 release manifest says:

- `authority_status=local_unverified`;
- effective date not checked;
- specialist approval not checked;
- national business-rules workbook unavailable;
- WSDL and release notes unavailable.

The conformance engine marks supplementary-unit, document-code, procedure/preference, guarantee, authorization and TARIC/NTM-currentness rules `not_checked` and blocking. Yet the export result may still contain XML bytes with status `needs_review`, and the HTTP route downloads those bytes after acknowledgement. This is acceptable only for a clearly labelled review draft; it is not evidence of Bulgarian Customs acceptance.

### 12. Candidate values are not protected by semantic types and equations

The extraction contracts distinguish fields nominally, but downstream candidate recovery still accepts weak text-to-money conversions. In `declaration_valuation.py`, a currency token can be any three-letter sequence accepted by the normalizer and a single remaining number can become a money candidate through fallback. The live failures show the practical consequence: a VAT identifier became a VAT amount, a percentage became `PEN`, and a transport reference became EUR goods value.

**Required behavior:** identifiers, percentages, quantities, rates, currency codes and money must be separate validated types with source-label/geometry evidence. Arithmetic invariants must reconcile lines, charges, tax and totals; an extreme or impossible difference must block advancement rather than merely appear on a review form.

### 13. Packet evidence is not transaction-scoped

The platform has entity and provenance structures, but charge and supporting-document use is not gated by a reviewed shipment association. SET_4 contains one freight invoice for its truck and one for SET_3's truck. A packet-wide “freight” candidate pool cannot safely determine which amount belongs to the declaration.

**Required behavior:** create a transaction evidence graph linking invoices, credit notes, transport documents, charges, containers, vehicles, lots and goods lines through typed references. Association must be scored, reversible and reviewer-approved when ambiguous; only linked evidence may feed a declaration total.

### 14. File-level roles can override page-level reality

Segmentation and page provenance exist, but the workflow still presents and reasons about aggregate document roles. SET_6's eight-page commercial-invoice PDF contains one invoice page and seven cargo photographs. Bill-of-lading terms, MSDS pages and other attachments likewise cannot safely inherit an invoice or transport role for all pages.

**Required behavior:** page/segment roles must be authoritative. A file may contain several roles, with explicit aggregation rules. Unsupported pages remain `unknown`/supporting and cannot create invoice, origin, freight or air-waybill facts merely because of the filename or another page's role.

### 15. Prior customs outputs are not isolated from transaction evidence

The SET_9 duty-rate sheet and tax calculation are valuable comparison evidence, but the workflow treated their 20% rate and BGN 232.74 VAT result as candidate commercial values. This creates circular validation: an expert output can cause the system to “discover” the answer or corrupt the source transaction.

**Required behavior:** prepared declarations, duty calculations and broker worksheets need a dedicated `prior_customs_output` trust class. Their code/rate/base/date may be extracted for variance analysis, but they must be excluded from invoice, freight, insurance and current-value candidate pools.

### 16. Route legs and complementary documents are flattened into conflicts

One shipment can legitimately use sea, road and transit legs and can have one packing list or COA per container/lot. The live SET_7 run treated sea plus road as a mode conflict and complementary packing lists as alternatives. SET_9's MSDS-to-air-waybill error made that conflict even less reliable.

**Required behavior:** represent an ordered route graph with leg mode, origin/destination, border/first destination, carrier, vehicle/container and charge scope. Conflict detection should compare claims about the same leg/entity, not every distinct value in the packet.

### 17. No end-to-end line-completeness invariant exists

The reconciler can flag a local layout/text line-count mismatch, but no workflow-wide contract proves that the reviewed invoice line set is preserved through normalization, grouping, classification, valuation and export. SET_7 moved from three extracted lines to five final lines without a reviewed merge/split event.

**Required behavior:** each stage must emit a line-set hash and explicit derivation events. A count or identity change requires a reviewed split, merge, duplicate or recovery record, and invoice totals/quantities must reconcile before downstream legal decisions run.

## Why the existing tests passed while the product failed

Two targeted mock-only commands passed all 121 tests:

```text
55 passed in 11.48s
66 passed in 5.93s
```

The passing tests are valuable for contract and regression safety, but they do not establish business accuracy. Important coverage gaps include:

- no realistic SET_8 end-to-end fixture asserting one product group and one tariff decision;
- no historical duty test containing competing 5.5% and 0% measures;
- no test that missing origin prevents a TARIC network call;
- no no-rate/fallback result test asserting `not_checked` or `blocked`;
- no certificate-of-origin/COA test asserting origin, printed HS, acid percentage and P2O5 lineage into the decision dossier;
- no invoice-representation deduplication acceptance test;
- no packet test proving terminal charges appear in both customs-value and import-VAT ledgers;
- no five-line invoice invariant proving that OCR, normalization and final results preserve the same reviewed line set;
- no typed-money adversarial test rejecting VAT IDs, percentages, reference numbers and prior-tax calculations as goods values;
- no sibling-shipment fixture proving that a freight invoice is linked by vehicle/order/container before valuation;
- no multimodal/complementary-document fixture distinguishing route legs and per-container packing lists from conflicts;
- no mixed-content PDF fixture assigning invoice and cargo-photo pages different roles;
- no EXW exact-arithmetic fixture asserting invoice plus linked pre-border freight, duty base and import VAT;
- no single canonical readiness assertion from upload through XML;
- no national conformance fixture from a Bulgarian Customs accepted/rejected corpus.

The full mock-only test suite also passed: **3,581 passed, 4 skipped, 20 warnings in 214.96 seconds**. This is strong regression evidence for the codebase, but it does not alter the customs-accuracy verdict because the live declaration failures described above are not represented by the current assertions.

## Ticket-ready remediation backlog

Priority definitions:

- **P0:** can produce an incorrect legal/tax result, fabricate evidence, or present unsafe readiness;
- **P1:** materially prevents declaration completion or requires costly manual recovery;
- **P2:** important control, usability or pilot-readiness improvement.

### AUDIT-BATCH-001 — Group goods before classification

**Priority:** P0
**Problem:** materially identical lines are classified independently and contradictory selected codes become grouping keys.
**Smallest implementation surface:** `batch/decision_pipeline.py`, `batch/declaration_line_grouping.py`, classification adapter contracts.
**Expected design:** build product-candidate groups from deterministic packet evidence before calling the classifier; classify once per group; distribute the reviewed group result to members.

**Acceptance criteria:**

- SET_8's two phosphoric-acid lines are one group despite package and unit-price differences;
- exactly one classification request is made for the group;
- every member line receives the same reviewed TARIC code, rationale and evidence set;
- conflicts in composition/SKU/manufacturer split the group deterministically and are reviewable;
- ordering is stable across repeated runs;
- no live provider is called in unit tests.

### AUDIT-BATCH-002 — Make historical regulatory context mandatory

**Priority:** P0
**Problem:** the invoice date is derived but dropped before duty lookup; current nomenclature can be applied to historic imports.
**Smallest implementation surface:** shared regulatory context model in `core/`, classification and `batch/taric_enrichment.py`, duty-provider protocol.

**Acceptance criteria:**

- effective date, origin country, destination, procedure and preference are required inputs;
- the date is visible in every audit record and outgoing TARIC request;
- `2809200010/CN/2020-10-02` resolves as the historical declarable code;
- a current generic code cannot silently replace a historical child;
- stale/current-only corpus data returns `not_checked`/blocked, never success.

### AUDIT-BATCH-003 — Evaluate the full applicable TARIC measure set

**Priority:** P0
**Problem:** the selector returns the first measure and ignores autonomous suspensions and other conditional measures.
**Smallest implementation surface:** `core/duty_service.py` measure model, selection engine and audit DTO.

**Acceptance criteria:**

- a fixture containing 5.5% third-country duty and 0% autonomous suspension selects the 0% measure when product/date conditions are satisfied;
- the output preserves the base rate, effective rate, measure type, legal act, validity, footnotes and conditions;
- preferences, customs-union treatment, quotas, suspensions and trade remedies are evaluated, not overwritten;
- unresolved evidence produces reviewer questions and no final rate;
- measure ordering in the provider response cannot change the result.

### AUDIT-BATCH-004 — Fail closed on TARIC preconditions and no-rate fallback

**Priority:** P0
**Problem:** missing origin triggers provider retries; swallowed provider failure can look checked.
**Smallest implementation surface:** TARIC enrichment status model and duty adapter.

**Acceptance criteria:**

- missing origin/date/declarable code prevents a network call;
- each missing precondition becomes a stable issue with field key, source references and reviewer action;
- `rate=None` cannot yield `checked` or `ready`;
- retry exhaustion produces a redacted reviewable error;
- telemetry distinguishes precondition failure, upstream failure, no measure, conditional measure and successful determination.

### AUDIT-BATCH-005 — Preserve certificate goods and technical composition facts

**Priority:** P0
**Problem:** certificate of origin, printed HS and COA analytes do not reach the declaration decision dossier.
**Smallest implementation surface:** document review schemas, fact extraction and evidence routing.

**Acceptance criteria:**

- certificate-of-origin goods rows capture origin, description, quantity, printed HS/CN, certificate reference, authority and page/region provenance;
- COA/quality rows capture analyte, result, unit, method/specification and lot/batch link;
- SET_8 exposes China, printed `2809.20`, acid 85.19% and P2O5 61.7%;
- printed codes are corroborating candidates only, never autonomous final classification;
- raw table HTML cannot populate authority or stamp fields;
- human correction re-runs dependent validation and preserves history.

### AUDIT-BATCH-006 — Add legal-evidence hard negatives to document triage

**Priority:** P0
**Problem:** rules/guidance can become certificates or shipment proof.
**Smallest implementation surface:** deterministic triage policy and reconciliation tests.

**Acceptance criteria:**

- guidance, examples, templates and documents containing “does not certify” cannot be assigned a positive evidence role;
- deterministic and LLM agreement on ignored/guidance cannot be overridden to a stronger role;
- irreconcilable conflicts produce `unknown` and mandatory review;
- the SET_5 guidance fixture is `rules_of_origin_guidance` / ignored;
- the valid SET_5 origin certificate remains positive evidence.

### AUDIT-BATCH-007 — Use one canonical declaration-readiness aggregate

**Priority:** P0
**Problem:** packet, filing, domain and XML readiness disagree.
**Smallest implementation surface:** existing `batch/domain_readiness.py` aggregate and adapters; BATCH/XML UI routes.

**Acceptance criteria:**

- every workflow screen consumes one versioned readiness aggregate;
- all declaration domains show `ready`, `needs_review`, `blocked` or `not_checked` independently;
- XML mapping readiness never hides classification/origin/valuation/duty/TARIC/NTM blockers;
- acknowledgement cannot convert `not_checked` to ready;
- download requires the declared product mode: either “review draft” with explicit incomplete domains, or a separately defined declaration-ready gate;
- the SET_8 XML screen lists the actual domain blockers, not only EORI/office setup.

### AUDIT-BATCH-008 — Replace first-file primary selection with reviewed invoice resolution

**Priority:** P1
**Problem:** archive order selects the primary invoice and corrected state can regress.
**Acceptance criteria:**

- no file is primary before invoice evidence exists;
- filename hints such as “commercial invoice” contribute but do not decide alone;
- multiple invoice representations are linked to one transaction;
- correction is durable across reload and invalidates/re-runs dependent facts;
- missing/ambiguous primary remains explicit and blocks invoice-dependent domains.

### AUDIT-BATCH-009 — Add document representation and monetary deduplication

**Priority:** P1
**Problem:** commercial PDF and electronic invoice can be double-counted.
**Acceptance criteria:**

- duplicate/representation detection uses invoice number, seller, buyer, currency, amount, date and line fingerprints;
- user can confirm `same transaction`, `credit/debit relation`, or `independent invoice`;
- one canonical transaction feeds totals while all source representations remain linked and auditable;
- false-positive deduplication is reversible.

### AUDIT-BATCH-010 — Create a customs-value and import-VAT charge ledger

**Priority:** P1
**Problem:** freight, insurance, terminal and destination costs disappear through document roles.
**Acceptance criteria:**

- every monetary charge is extracted regardless of document label;
- each charge records currency, amount, tax, service type, route segment, included-in-invoice status and document/page evidence;
- separate decisions exist for customs value and import-VAT base;
- FCA SET_5 prompts for pre-entry/post-entry freight allocation;
- CIF SET_8 does not double-add included freight/insurance;
- both terminal invoices are visible, with explicit inclusion/exclusion reasons.

### AUDIT-BATCH-011 — Preserve row, total, package and container semantics

**Priority:** P1
**Problem:** per-package and per-container values become shipment totals.
**Acceptance criteria:**

- extraction distinguishes line, subtotal, document total and packet total;
- B/L and packing-list totals reconcile all containers;
- package type/count, net/gross mass and shipping marks remain linked by row;
- partial values cannot silently populate declaration totals;
- inconsistencies become targeted questions rather than arbitrary selected values.

### AUDIT-BATCH-012 — Complete and verify Bulgarian MISV conformance coverage

**Priority:** P0 for “submission-ready” positioning; P2 if the product remains explicitly draft-only
**Problem:** local XSD validity is not national acceptance; release provenance and business rules are incomplete.
**Acceptance criteria:**

- authoritative MISV release source, effective date, archive/checksums, workbook, WSDL and release notes are stored or referenced under an approved retention policy;
- Bulgarian customs/domain specialists approve rule coverage;
- supplementary units, document codes, procedure/preference combinations, guarantees, authorizations, TARIC/NTM currentness and totals are validated;
- accepted and rejected anonymized BG415A fixtures are replayed;
- XML remains labelled unsigned review draft until signing, transport, response handling and operational authorization are separately implemented;
- no UI copy implies that XSD-valid equals accepted by Bulgarian Customs.

### AUDIT-BATCH-013 — Build a declaration-grade golden packet corpus

**Priority:** P0
**Problem:** internal contract tests pass without measuring packet-level customs correctness.
**Acceptance criteria:**

- synthetic/anonymized fixtures cover SET_5 and SET_8 fact patterns without committing raw customer documents;
- labels include document/segment roles, fields, line links, groups, classification, origin, valuation additions/exclusions, effective measures, supplementary units and readiness;
- happy, review-required and blocked variants exist;
- metrics include field precision/recall, exact-money accuracy, group consistency, blocker recall, silent-loss rate and declaration-delta count;
- release gates require zero critical silent errors on the golden set.

### AUDIT-BATCH-014 — Make reviewer questions evidence-specific

**Priority:** P2
**Problem:** generic actions such as A.TR guidance appear on irrelevant packets and do not identify the missing legal fact.
**Acceptance criteria:**

- questions name the exact field, document/page, conflicting candidates and downstream impact;
- country/arrangement-specific questions are emitted only when applicable;
- SET_8 asks about China origin evidence, 85% concentration, terminal charge scope and historical suspension conditions;
- every resolution records actor, time, before/after value, evidence and invalidated domains.

### AUDIT-BATCH-015 — Enforce typed money semantics and arithmetic gates

**Priority:** P0
**Problem:** identifiers, percentages and references can become monetary amounts/currencies, and impossible equations do not stop the workflow.
**Smallest implementation surface:** structured-extraction field validators, shared money parsing, packet monetary reconciliation and readiness adapter.

**Acceptance criteria:**

- a VAT/EORI/tax identifier cannot populate tax amount, goods value, freight or insurance;
- a percentage cannot become a currency/amount pair, including the SET_9 `20 PEN` failure;
- a transport, order or invoice reference cannot become EUR 24 goods value without explicit monetary label and currency evidence;
- SET_7's five lines plus valid invoice totals reconcile; USD 131,177,940 VAT is rejected and blocks the stage;
- line subtotal, discount/credit, tax, freight and document-total equations use exact decimal arithmetic and tolerances approved by domain rules;
- failed equations produce stable blockers and cannot be acknowledged into `ready`.

### AUDIT-BATCH-016 — Build a transaction-scoped evidence graph

**Priority:** P0
**Problem:** packet-wide evidence pools can attach a charge or supporting document to the wrong shipment, line, lot or container.
**Smallest implementation surface:** existing document-intelligence entity graph, packet review commands and declaration-fact routing.

**Acceptance criteria:**

- documents link to transaction, invoice, vehicle, container, order, lot and line entities with typed provenance;
- SET_4 links only the X9625EM/X1437EM freight invoice to its declaration and leaves SET_3's X3389KM/X0521EM invoice unconsumed/reviewable;
- SET_7's two packing lists attach to their respective containers and combine rather than conflict;
- COA rows attach to the correct grade/lot, including the split BF395M quantities;
- ambiguous associations block dependent values and can be confirmed/rejected reversibly with audit history;
- declaration totals consume only evidence linked to the selected transaction.

### AUDIT-BATCH-017 — Make page and segment roles authoritative

**Priority:** P1
**Problem:** mixed-content files inherit one aggregate role, allowing photos, standard terms or attachments to generate legal facts.
**Smallest implementation surface:** segmentation role model, triage aggregation and downstream fact routing.

**Acceptance criteria:**

- SET_6 page 1 is the commercial invoice and pages 2–8 are cargo images/supporting evidence, not invoice pages;
- bill-of-lading terms and reverse pages cannot create invoice or charge facts;
- an MSDS cannot become an air waybill without positive transport-document structure;
- file role is a summary of reviewed segments and cannot override a segment hard negative;
- every consumed fact retains segment/page/region provenance;
- unknown segments remain explicit and cannot silently feed declaration domains.

### AUDIT-BATCH-018 — Model route legs and Incoterm cost inclusion

**Priority:** P0
**Problem:** transport is flattened to one mode and costs are not reliably separated by included/excluded status, EU border and first destination.
**Smallest implementation surface:** shipment facts, valuation charge ledger and packet conflict rules.

**Acceptance criteria:**

- an ordered route represents sea, road and transit legs without treating distinct legs as contradictions;
- each charge records leg, service, border/first-destination scope, included-in-price status and customs-value/import-VAT treatment;
- SET_9 reconciles EUR 315 EXW plus EUR 280 freight to BGN 1,163.72 customs value on the benchmark rate/date;
- SET_10's explicit “not insured” evidence resolves the insurance addition to zero instead of missing;
- SET_11 CIP does not double-add carriage or insurance already included in the invoice price;
- SET_6 and SET_8 post-arrival/destination charges remain separately reviewable and are not blanket-added.

### AUDIT-BATCH-019 — Isolate prior customs outputs as advisory evidence

**Priority:** P0
**Problem:** prepared declarations, tax calculations and duty sheets contaminate current invoice and currency candidates.
**Smallest implementation surface:** document roles/trust classes, structured extraction routing and variance/audit DTO.

**Acceptance criteria:**

- prior declaration/calculation documents cannot populate current goods value, tax amount, freight, insurance or transaction currency;
- SET_9's BGN 232.74 remains a prior VAT benchmark and never becomes invoice total/goods value;
- `20%` remains a rate and never becomes `20 PEN`;
- prior code/date/rate/base/tax are extracted with page provenance into a comparison-only object;
- the UI shows source-vs-prior-vs-system variances without silently selecting the prior result;
- a prepared expert result never satisfies a missing primary-source evidence requirement.

### AUDIT-BATCH-020 — Add line-set completeness and stage-consistency gates

**Priority:** P0
**Problem:** invoice lines can disappear or reappear between OCR, review, normalization and final output without an auditable event.
**Smallest implementation surface:** document review state, declaration-line normalization, pipeline stage audit and readiness.

**Acceptance criteria:**

- SET_7 produces five reviewed grades from the invoice and preserves all five through output;
- every stage records stable source-line identities, count, quantities, amounts and a line-set hash;
- count/identity changes require an explicit split, merge, duplicate or recovery event with actor/reason;
- unmatched source rows or unexplained final rows are blocking;
- line quantities and values reconcile to invoice totals before classification/duty begins;
- repeated runs produce the same line ordering and identities.

## Recommended delivery sequence

This is a risk-ordered six-sprint plan, assuming two-week sprints and one cross-functional team. It is not a commitment estimate; capacity and dependencies must be refined during ticket planning. No XML expansion should outrun the fail-closed controls.

| Sprint | Goal | Tickets | Exit evidence |
|---|---|---|---|
| 1 | Fail-closed golden gates | 013, 015, 020 and the blocker-only safety slice of 007 | Golden SET_3/7/9-style fixtures exist; zero identifier-as-money defects; no silent line loss; failed arithmetic and unexplained line changes block advancement |
| 2 | Trustworthy triage and page roles | 006, 008, 009, 017 | First file is never primary by order; guidance/photos/MSDS hard negatives work; representations are linked; mixed-content pages cannot create cross-role facts |
| 3 | Transaction and product decision units | 005, 016, 001, 014 | SET_4 consumes only its freight; SET_7 links five grades/COAs/containers; product groups are built before one classification call; reviewer questions identify exact evidence |
| 4 | Historical origin/TARIC/measure engine | 002, 003, 004 | Date/origin/declarable 10-digit code reach every lookup; missing context prevents calls; all applicable measures and conditions are evaluated; no missing rate is “checked” |
| 5 | Valuation and transport ledger | 010, 011, 018, 019 | SET_9 exact value/duty/VAT benchmark reconciles; SET_10 not-insured resolves to zero; SET_11 CIP is not double-added; prior expert outputs cannot contaminate current values |
| 6 | Canonical readiness and Bulgarian XML qualification | complete 007, then 012 | One aggregate drives every screen/export; all unresolved domains are visible; authoritative MISV rule artifacts and accepted/rejected fixtures are reviewed with Bulgarian customs specialists |

### Sprint 1 — Fail-closed golden gates

Make the newly observed destructive errors impossible before improving extraction breadth. Convert the real packet patterns into anonymized/synthetic fixtures; do not commit customer documents. Treat `line-set changed`, `identifier parsed as money`, `impossible monetary equation`, `no duty rate`, and `domain not checked` as blockers. The safety slice of 007 only needs to prevent any downstream screen or review-draft export from presenting these states as ready; the full readiness/UI consolidation remains in Sprint 6.

### Sprint 2 — Trustworthy triage and page roles

Fix the earliest trust boundary: invoice resolution, hard-negative evidence, representations and mixed files. Validate SET_3/7/9 first-file failures, SET_6's one-invoice-plus-seven-photo file, SET_5 guidance, and SET_9 MSDS/CMR confusions. Exit only when a wrong role cannot silently strengthen legal evidence.

### Sprint 3 — Transaction and product decision units

Create the reviewed relationships that the legal domains consume. SET_4 is the gate for charge-to-shipment association; SET_7 is the gate for container, lot, COA and five-grade completeness; SET_8 remains the gate for classifying one material group once. Do not add fuzzy grouping until deterministic identifiers and reviewer controls are proven.

### Sprint 4 — Historical TARIC and effective measures

Make regulatory context immutable and resolve measures as a set. The critical acceptance cases are SET_8's historical 2020 phosphoric-acid suspension and SET_3's clear Belgian-origin/code context that currently returns no rate. Audit output must expose the exact 10-digit declarable code, legal date, origin, measure basis, conditions, source status and provider outcome.

### Sprint 5 — Valuation and transport ledger

Finish the charge ledger only after evidence associations and route legs exist. SET_9 is the exact arithmetic release gate: BGN 616.09 + BGN 547.63 = BGN 1,163.72 customs value, 0% duty and BGN 232.74 VAT for the supplied benchmark. SET_10, SET_11, SET_6 and SET_8 exercise negative insurance, included CIP/CIF costs and post-arrival/first-destination distinctions.

### Sprint 6 — Canonical readiness and Bulgarian XML qualification

Consolidate the safety slice into one versioned declaration-readiness aggregate and qualify the draft XML against authoritative Bulgarian MISV artifacts and broker/customs-specialist UAT. Decide explicitly whether the product goal is a high-quality unsigned broker-review draft or an operational filing integration with signing, submission, response/error handling, amendments and governance. Those are different products and require different controls.

## Pilot exit criteria

Before a pilot user is allowed to rely on the BATCH result:

- 100% of packet documents and segments have a reviewed role or explicit `unknown` status;
- mixed-content files are governed by page/segment roles and cannot leak facts across roles;
- all monetary documents are accounted for or explicitly excluded;
- every consumed charge/supporting document is linked to the selected transaction, route leg and relevant line/container/lot;
- identifiers, percentages, rates, quantities and money remain type-separated and all monetary equations reconcile;
- the reviewed source-line set is preserved through every stage or changed only by an explicit audited split/merge/recovery event;
- every declaration line belongs to one stable product group;
- no group contains conflicting selected classifications;
- origin separates non-preferential origin, preferential origin and free-circulation/customs-union evidence;
- effective-date TARIC evaluation returns the complete applicable measure set;
- no missing rate, stale corpus or failed lookup is `checked`;
- customs value and import-VAT base have separate, fully reconciled ledgers;
- supplementary units and document conditions are checked or blocking;
- one readiness aggregate drives review, approval and XML;
- the output is not downloadable as “ready” when any required domain is `not_checked`;
- every field in XML has accepted evidence lineage or an explicit reviewer-entered source;
- golden packet tests pass with no critical silent error.

## Positive foundations worth preserving

The audit found several strong components that should be extended rather than replaced:

- provider abstraction and mock-only unit-test defaults;
- Pydantic workflow contracts;
- explicit human approval/override concepts;
- document/page provenance and review commands;
- entity-graph, segment and deterministic reconciliation foundations that can support stronger scoping controls;
- UCC valuation-method cascade;
- immutable packet/declaration snapshots, hashes and stale-state checks;
- BG415A XSD validation, field lineage and export-attempt audit records;
- explicit draft-only and `can_submit=False` language.

The platform does not need a wholesale rewrite. It needs a smaller number of decisive workflow contracts to become authoritative: product grouping, regulatory context, measure applicability, evidence routing, monetary ledger and canonical readiness.

## Limitations

- Ten real packet fact patterns were independently reviewed and five were run live. This is materially stronger defect evidence, but it remains a convenience sample and is not a population accuracy estimate.
- Prepared customs outcomes were available for SET_5, SET_8 and the SET_9 calculation/duty benchmark. The other added packets were evaluated against their primary source documents, not a final expert declaration.
- The documents and prepared declarations may contain errors; SET_8 demonstrably appears to do so. SET_9 arithmetic was used as a reconciled benchmark, not as an unquestioned legal determination.
- No live submission was attempted and no external state was mutated beyond provider calls required for the audit.
- The Bulgarian MISV 5.07 bundle in the repository is locally supplied and not authority/effective-date verified.
- Duty and tax conclusions must be confirmed by a qualified customs professional against the full historical TARIC measure details and national practice before filing or amendment.
- Browser screenshots contain user-supplied commercial data and must remain local or be redacted.

## Source notes

- European Commission, [Türkiye customs union and A.TR/free-circulation status](https://taxation-customs.ec.europa.eu/turkey-customs-unions-and-preferential-arrangements_en).
- European Commission, [Customs valuation and UCC Articles 69–76 overview](https://taxation-customs.ec.europa.eu/customs/calculation-customs-duties/customs-valuation_en).
- EUR-Lex, [Council Regulation (EU) 2019/2197 autonomous tariff suspensions](https://eur-lex.europa.eu/legal-content/GA/TXT/?qid=1780722531691&uri=CELEX%3A02019R2197-20191227).
- Repository code, tests, local MISV release manifest, the supplied SET_1/3/4/5/6/7/8/9/10/11 packets, and the available prepared declarations/calculations.

No quantitative accuracy chart is included because the ten packets are a convenience sample and severity counts are not a performance metric. A chart would imply statistical representativeness that the evidence does not support.
