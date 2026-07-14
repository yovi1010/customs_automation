# Highest-priority BATCH defect remediation report

**Date:** 14 July 2026
**Scope:** Eight approved trust-boundary defects and their release validation
**Legal posture:** Technical and customs-compliance decision support for human review. The output is not legal advice, a binding tariff decision, or authorization for autonomous filing.

## Executive result

All eight planned defect remediations are implemented and pass the complete mock-only test suite. The sanitized SET_7 and SET_8 regression cases now demonstrate the intended fail-closed behavior for invoice-row integrity, COA routing, grouping, origin evidence, historical TARIC context, conditional measures, currency identity, and supporting valuation charges.

This delivery does **not** prove production accuracy or satisfy the EPIC-wide confidence-interval gate. The gated live commands stopped before any external call because the sanitized manifests do not contain local raw-document mappings. Inspection also confirmed that the current `--live` path still constructs replay classification, valuation, and TARIC providers after the raw-path gate. Therefore no result in this report is described as a live Gemini or live official-TARIC result.

Canonical readiness remains human-reviewable and fail-closed. Neither SET_7 nor SET_8 reports filing readiness while required classification, origin, TARIC, valuation, BG415A, XSD, or external-rule evidence is unresolved.

## Before/after findings

| Trust boundary | Before remediation | Verified after remediation |
|---|---|---|
| Invoice rows | Identical descriptions could collapse before normalization; SET_8 lost a row. | Extraction-stage and downstream snapshots block count/value drift. SET_8 retains two rows: 13.3 MT / USD 10,773 and 39.6 MT / USD 31,086. |
| COA triage | Technical tables could be promoted to invoice/goods evidence. | Strong COA headings and batch/test-result structure retain technical authority. Five adversarial SET_7 COAs create zero goods rows. |
| Grouping | Grouping could obscure whether commercial lines had changed. | Grouping changes only the classification decision unit. Member IDs, quantities, values, currencies, order, and references are invariant; automatic merge events block. |
| Origin | Country claims, generic certificates, invoice declarations, and exporter identifiers were conflated. | Typed proof candidates preserve provenance. Generic COO supports country only; REX/approved-exporter evidence cannot prove preference without valid declaration wording. |
| Historical TARIC | Invoice date could become the legal date and discovery waited for all applicability inputs. | `regulatory_effective_date` is explicit. Discovery and applicability have separate states; 8-digit codes require dated child expansion and are never padded. |
| Conditional measures | A single rate could hide a suspension or unresolved legal condition. | Full measure sets retain base, conditional, candidate, and effective rates. Deterministic evidence can support a condition but cannot finalize it without the required reviewer confirmation. |
| FX and currency identity | Stale fallback and unlabeled currency conversion could produce declaration-grade money. | `CustomsExchangeRateQuote` records currency identities, requested/reference/source dates, source, rate, and status. Stale fallback is prohibited for batch filing and unavailable rates remain review-required. |
| Supporting charges | Service invoices and payment evidence could be ignored or misused. | Service invoices route to a typed valuation ledger; net/tax/gross/scope remain traceable. Payment orders cannot independently create a charge. Customs-value and import-VAT decisions remain separate. |

## Release evidence

### SET_7 sanitized replay

- Commercial row recall: **5/5 (100%)**.
- COA false-goods count: **0/5**; all five adversarial COAs remain `certificate_of_analysis` / `supporting_goods_detail`.
- The five invoice rows remain separate and carry their own USD 10,048 values.
- The shared tariff result is propagated without merging the five commercial rows.
- Origin remains `requires_input` because product-specific preferential-origin evidence is absent.
- TARIC discovery remains `not_checked` because this sanitized fixture does not provide an explicit regulatory effective date.
- Canonical readiness: **blocked**, as required.

### SET_8 sanitized replay and focused legal-condition tests

- Commercial row recall: **2/2 (100%)**.
- Exact source money: USD 10,773 + USD 31,086 = **USD 41,859**.
- Exact source quantity: 13.3 MT + 39.6 MT = **52.9 MT**.
- Both rows retain TARIC `2809200010` and remain separate declaration lines.
- One product group is used for the shared classification decision; monetary and quantity fields are not propagated or merged.
- Historical discovery uses **2020-10-02** and origin **CN**.
- The packet replay exposes the ordinary 5.5% rate as provisional, not filing-final.
- The focused condition test exposes the 5.5% third-country base measure and the 0% autonomous-suspension candidate. COA assay 85.19% matches product identity and concentration, but status remains `needs_review` and the effective rate remains unset until reviewer confirmation.
- The approved quote benchmark preserves full precision: USD 41,859 × 1.67279 BGN/USD = BGN 70,021.31661, rounded only at declaration output to **BGN 70,021.32**.
- Non-preferential origin country CN is present; preferential proof is not invented.
- Canonical readiness: **blocked**, as required.

These denominators are defect-closure checks, not statistically representative performance estimates. SET_7 and SET_8 are development regression fixtures and cannot be counted as protected held-out evidence.

## Provider, latency, and cost record

| Run | Provider/model identity | Result | Runtime | External model/API cost |
|---|---|---:|---:|---:|
| Packet regression | `offline_replay` / `packet-regression`; prompt SHA `offline`; TARIC version `offline` | 9 passed, 2 deselected | 5.55 s | 0 |
| Complete test suite | Mock/replay providers only | 3,730 passed, 4 skipped | 166.20 s | 0 |
| SET_7 gated live command | No provider reached | Blocked: six local raw paths missing | included in 8.9 s combined attempt | 0 |
| SET_8 gated live command | No provider reached | Blocked: one local raw path missing | included in 8.9 s combined attempt | 0 |

No customer document, raw provider request, or raw provider response was committed.

## Test commands and outcomes

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'
python -m pytest tests/regression/test_packet_regression.py -m packet_regression -q
# 9 passed, 2 deselected

python -m pytest tests/ -q
# 3730 passed, 4 skipped, 20 warnings
```

The required live commands were also attempted exactly as gated:

```powershell
$env:LIVE_LLM_REGRESSION='1'
python tools/run_live_packet_regression.py --packet SET_7 --live
python tools/run_live_packet_regression.py --packet SET_8 --live
```

Both exited with code 1 before provider execution because the manifests lack per-document local raw paths.

## Remaining release limitations and follow-up tickets

1. **Make the gated live runner genuinely live.** Map locally extracted RAR contents to manifest documents outside Git, invoke the existing OCR/LLM/TARIC/FX provider abstractions when `--live` is set, record provider/model/version/latency/cost, and retain only redacted metrics. Merely satisfying the current raw-path check would still run replay decision providers.
2. **Run protected-corpus evaluation.** SET_7/SET_8 are no longer held out. The required recall, precision, exact-money, critical-silent-error, and auto-accept metrics still need the protected corpus, minimum sample counts, and Wilson confidence intervals.
3. **Obtain customs-domain sign-off.** A qualified reviewer must confirm the SET_8 product identity and historical suspension applicability before 0% can become final.
4. **Complete authority evidence.** Bulgarian MISV workbook/WSDL/release evidence, BG415A domain-rule coverage review, signing, submission, and customs-response handling remain outside this remediation.
5. **Do not infer overall trust from green unit tests.** The original audit identified broader OCR/provider and production-data risks. This release closes the eight specified defects but does not authorize unattended declaration filing.

## Release decision

**Code/test gate: passed.**
**Live provider gate: not executed; safely blocked by missing local mappings.**
**EPIC statistical/authority gate: still outstanding.**
**Autonomous filing: not authorized.**
