# Origin Advisory vs Filing Readiness

## Purpose

Origin has two different product modes:

- **Chat advisory** helps a user reason through preference eligibility. It can say a line likely qualifies when the user confirms the right proof basis and transport facts, but it must phrase the answer conditionally.
- **Batch filing** prepares declaration-grade evidence. It must stay strict and block direct filing until the product-specific rule and origin evidence pack are complete.

Both modes use the same origin engine, rules, and evidence model. The difference is how the result is interpreted.

## Core Principle

Preferential origin has two layers:

| Layer | Meaning | Examples |
| --- | --- | --- |
| Origin conditions | Whether the goods meet the agreement rule. | Wholly obtained, PSR, sufficient processing, tolerance, cumulation. |
| Claim formalities | Whether the importer/exporter has the right proof to claim preference. | Statement on origin, origin declaration, EUR.1/EUR-MED, importer knowledge, direct transport/non-alteration evidence. |

`REX` is not proof by itself. It is an exporter authorization or identifier. A REX number can support the claim only when paired with a valid statement on origin or origin declaration where the agreement requires it.

## Chat Advisory Flow

Chat is a consultant workflow. It asks the user questions, accepts user-stated facts, and gives conditional guidance. It should not represent an advisory result as declaration filing approval.

```mermaid
flowchart TD
    A["User describes origin scenario"] --> B["OriginConversationHandler collects answers"]
    B --> C["OriginRequest with origin_decision_channel = chat_advisory"]
    C --> D["OriginService.determine_origin()"]
    D --> E["OriginEngine.determine_origin()"]
    E --> F{"Agreement found?"}
    F -->|No| G["No preferential agreement"]
    F -->|Yes| H{"Proof basis known?"}
    H -->|No| I["Ask which proof basis is held"]
    H -->|REX only| J["Explain REX is not proof and ask for statement/declaration"]
    H -->|Valid proof basis stated| K{"Direct transport or non-alteration facts?"}
    K -->|No| L["Ask for direct transport/non-manipulation evidence"]
    K -->|Yes| M["Advisory likely qualifies"]
    M --> N["Show filing caveats separately"]
```

### Chat Output Contract

When minimum advisory facts are present, Chat may say:

> Likely qualifies, provided the statement/origin declaration is valid, the exporter identifier is valid where required, and origin records are retained.

Chat should still ask for more facts when:

- the user only says they have "documents" without naming the proof basis;
- the user provides only a REX number;
- the proof type is not accepted under the selected agreement;
- direct transport or non-alteration evidence is missing;
- importer knowledge is claimed without importer-held supporting records.

Filing-readiness issues, such as incomplete corpus coverage, should be shown as caveats in Chat rather than suppressing a valid advisory conclusion.

## Batch Filing Flow

Batch is a declaration-preparation workflow. It evaluates a line as if it may feed a broker handoff or filing package. This path is stricter than Chat.

```mermaid
flowchart TD
    A["Declaration line facts"] --> B["Resolve agreement"]
    B --> C["Fetch exact PSR"]
    C --> D["Run deterministic PSR evaluation"]
    D --> E{"PSR met?"}
    E -->|No| F["Does not qualify or review required"]
    E -->|Yes| G["Build OriginClaimEvidencePack"]
    G --> H["Check proof basis"]
    H --> I["Check exporter authorization"]
    I --> J["Check supporting records"]
    J --> K["Check direct transport/non-alteration"]
    K --> L{"Evidence pack filing_ready?"}
    L -->|Yes| M["Origin preference qualifies for declaration package"]
    L -->|No| N["Missing evidence or review fallback"]
    M --> O["Declaration export package"]
    N --> O
    O --> P{"Unresolved assumptions?"}
    P -->|No| Q["can_file = true"]
    P -->|Yes| R["can_file = false"]
```

### Batch Output Contract

Batch should not mark a line filing-ready unless all mandatory filing evidence is resolved:

- exact PSR is selected and deterministically satisfied;
- proof basis is accepted under the agreement;
- exporter authorization or identifier is valid where required;
- importer knowledge has importer-held supporting records;
- direct transport or non-alteration evidence is present;
- corpus coverage is sufficient, or the result is explicitly routed to review;
- declaration export has no unresolved origin assumptions.

Metadata-only agreements may support broker review, but they must not be marked direct-fileable.

## Channel Semantics in Code

The shared request/result models carry the distinction:

| Field | Role |
| --- | --- |
| `origin_decision_channel` | `chat_advisory` for Chat, `batch_filing` for strict filing behavior. Default is `batch_filing`. |
| `advisory_origin_status` | Chat-oriented status: `likely_qualifies`, `does_not_qualify`, or `needs_more_facts`. |
| `filing_readiness` | Filing status from the `OriginClaimEvidencePack`: `filing_ready`, `review_required`, `blocked`, or `not_applicable`. |
| `filing_blocking_reasons` | Declaration-grade blockers that may be caveats in Chat. |
| `filing_required_evidence` | Declaration-grade evidence still required. |

Important implementation points:

- Chat requests set `origin_decision_channel = "chat_advisory"` in the conversation flow.
- Batch and declaration paths keep the default `batch_filing` behavior unless explicitly changed.
- `OriginService.apply_finality()` computes filing readiness for both channels, but only `batch_filing` uses filing blockers to downgrade the primary result.
- `OriginClaimEvidencePack` remains the shared compliance truth model for proof basis, exporter authorization, supporting evidence, transport/non-alteration, and corpus gaps.

## Behavior Matrix

| Scenario | Chat advisory | Batch filing |
| --- | --- | --- |
| Statement on origin plus valid REX, direct transport confirmed | Likely qualifies, with validity and retention caveat. | Filing-ready if PSR and corpus/evidence are complete. |
| User says "I have the documents" but no proof type | Ask which proof basis is held. | Missing evidence. |
| REX number only | Explain REX is authorization only; ask for statement/declaration. | Missing evidence, not filing-ready. |
| EU-Japan Japanese exporter statement | Ask/check Japan Corporate Number, not REX. | Requires Japan Corporate Number evidence where applicable. |
| Importer knowledge | Ask/check importer-held records. | Requires importer-held supporting records. |
| Direct transport unknown | Ask for direct transport or non-manipulation evidence. | Missing evidence, not filing-ready. |
| Metadata-only agreement corpus | Advisory caveat or review note. | Review fallback, not direct-fileable. |

## Testing Expectations

Use focused tests before wider regression:

```powershell
$env:PYTHONPATH='src'; python -m pytest tests/test_origin_channel_semantics.py tests/test_origin_claim_evidence_pack.py tests/test_spr_056_declaration_origin_preference.py tests/test_spr_060_declaration_export.py -q
```

The full release gate remains:

```powershell
$env:PYTHONPATH='src'; python -m pytest -q
```
