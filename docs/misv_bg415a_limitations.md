# MISV BG415A Limitations And Guardrails

This file is an unsigned draft generated for review. It has not been submitted to MISV and is not a customs acceptance or legal clearance decision.

## Scope

BG415A support is currently limited to local unsigned draft generation for review. The service can check readiness, serialize XML, and validate the XML against the bundled MISV 5.07 BG415A XSD. It is intentionally not a live customs filing integration.

The current implementation is useful for developers and operators who need a reviewable draft artifact, source provenance, deterministic readiness issues, and a repeatable synthetic fixture. It is not sufficient for autonomous filing.

## Schema Validation Versus Business Acceptance

Schema validation answers a narrow question: does this XML instance satisfy the bundled MISV 5.07 `BG415A.xsd` structure, order, and datatype constraints?

Business acceptance is broader. MISV may apply business rules, current TARIC measures, NTM controls, declaration-type restrictions, document-code conditions, guarantee checks, authorization checks, digital-signature checks, and submission-channel rules that are not fully represented by XSD validation. A later MISV B2B submission can still be rejected, including through a BG906A business response.

Passing this command is therefore not business acceptance:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m customs_assistant.misv.bg415a.xsd_validator <path-to-bg415a-draft.xml>
```

Use this command only to compile the bundled schema:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m customs_assistant.misv.bg415a.xsd_validator --compile-only
```

## Status Guardrails

Readiness comes from `customs_assistant.misv.bg415a.export_service.check_bg415a_draft_export_readiness`.

- `blocked`: Do not download or use XML. Required BATCH data, required MISV metadata, mapper output, readiness rules, or XSD validation failed.
- `needs_review`: XML may be generated locally only after explicit reviewer acknowledgement. This status is expected while current TARIC, NTM, workbook-dependent rules, signing, or submission checks remain incomplete.
- `ready_for_draft_export`: Local draft generation is ready. This still does not mean the draft is signed, submitted, accepted, or legally cleared.

Every status remains review-only. Do not present any BG415A draft status as a customs release or legal clearance decision.

## TARIC And Business-Rule Limitations

Current TARIC and business-rule checks are not fully covered in the MVP because the BG415A work has a deliberately narrow boundary:

- The mapper requires a 10-digit tariff candidate so it can populate HS6, CN2, and TARIC2 XML fields, but it does not prove that the code is current or correct.
- TARIC enrichment and NTM enrichment are marked `not_checked` unless a later workflow explicitly supplies reviewed results.
- Workbook-dependent rule automation is partial. Supplementary units, document-code conditions such as CBAM/Y128, preference/additional-procedure combinations, guarantee requirements, and authorization request 8f coverage need human review or later automation.
- XSD validation cannot replace MISV business-rule execution.

These gaps should surface as `needs_review` or `not_checked` guardrails, not as success.

## Versioned Conformance Evidence

`schemas/misv_5_07/release_manifest.json` pins every retained XSD byte. The owner
has attested that the inspected archive is the official Bulgarian Customs MISV
5.07 package, and `source_inventory.json` records exact fingerprints for all 49
members without committing the raw workbook, DOCX, WSDL, notes, or archive. This
is recorded as `owner_attested_official`, not `authoritative_verified`: the
release notes establish a release date of 29 May 2026, but not an independently
verified effective/activation date.

The deterministic conformance report uses stable rule IDs and exact Decimal checks
for item counts, invoice totals, gross/net mass, and injected offline currency-list
evidence. Generated `workbook_catalog.json` inventories all 358 BG415A entries and
150 referenced rule IDs. The implemented writer catalogue covers only 63 entries
and 61 workbook rows. All official rule coverage therefore remains blocking
`not_checked`; RBG010 is separately `source_missing` because row 267 references it
without a definition. Current TARIC/NTM and nomenclature membership also remain
blocking `not_checked`. A reviewer acknowledgement cannot turn those results into
business-rule readiness. Promotion additionally requires a passing fixture/corpus
gate, an evidence-pack digest, and Bulgarian customs-domain specialist approval.

The manifest verifier binds that evidence to a locally retained coverage catalog:
its file checksum, canonical coverage digest, and embedded MISV release ID must
all match the selected release. Conformance reports use the selected release's
verified digest rather than an implicit bundled default.

LRNs and sender-assigned message IDs remain reviewer inputs. Automatic LRN
generation is disabled until an atomic, durable operator/year sequence allocator
can enforce RBG007 uniqueness; `MessageId` is not inferred by truncating an LRN.
Timezone-aware preparation timestamps are converted to Europe/Sofia local wall
time before serialization. Retained naive timestamps are treated as already
reviewed Bulgarian local wall time for backward compatibility.

The checks presently implemented are local consistency policy, not claims about
unavailable MISV workbook semantics:

- `LC-ITEM-COUNT-001`: header item count equals the number of emitted goods items.
- `LC-GROSS-MASS-001`: header gross mass equals the exact Decimal sum of item gross masses.
- `LC-INVOICE-TOTAL-001`: header invoice total equals the exact Decimal sum of item values.
- `LC-NET-GROSS-001`: each item net mass is less than or equal to its gross mass.
- `BG415A.BR.CURRENCY.001`: all currencies occur in an exact, content-addressed,
  current offline code-list snapshot; otherwise the result is `not_checked`.

The workbook's CL sheet contains examples, not a current authoritative code-list
snapshot. It must not be used to claim current customs offices, document codes,
procedures, supplementary units, guarantees, authorizations, TARIC, or NTM.

The retained synthetic conformance corpus contains one local-check accepted case
and one rejected invoice-total case. “Accepted” in that fixture means only that
the implemented deterministic checks produced no failure; it is not a Bulgarian
Customs or MISV acceptance fixture.

Release upgrades are immutable: ingest and checksum a new candidate, compare it to
the active manifest, migrate synthetic fixtures, run regression/conformance gates,
obtain specialist approval, then activate it while retaining the prior release as a
rollback target. A failed gate cannot promote. Rollback is a new activation decision,
not mutation or deletion of historical manifests.

## XML Signing And B2B Submission

XML signing and MISV B2B submission are out of scope for this MVP. The draft writer does not emit a digital signature. The export service records `can_submit=false` and `not_submitted_to_misv=true`.

Do not send generated draft XML to MISV as-is. A future signing and B2B submission ticket must define:

- Which certificate store and signing profile are approved.
- How signatures are generated, verified, and audited.
- How B2B envelopes, transport, retries, and response parsing work.
- How BG906A or other response messages are surfaced to reviewers.
- Which logs are safe and how sensitive payloads are redacted.

## Updating The Schema Version Later

Schema version updates require a separate ticket and a provenance update. Do not silently replace schema files.

Recommended update steps:

1. Record the new source archive, inspection date, extraction date, checksums, root message, and scope decision in `docs/misv_bg415a_schema_provenance.md`.
2. Add or update the bundled schema package under `src/customs_assistant/misv/schemas/` with only files approved for repository storage.
3. Update `MISV_SCHEMA_VERSION`, `SCHEMA_PACKAGE`, and related constants in `customs_assistant.misv.bg415a.xsd_validator`.
4. Update field catalog IDs and workbook/source references in `customs_assistant.misv.bg415a.field_catalog`.
5. Update metadata profile accepted schema values in `customs_assistant.misv.bg415a.metadata_profile`.
6. Re-run schema bundle, mapper, writer, readiness, export service, and docs tests.
7. Document any business-rule or workbook changes that remain not checked.

At minimum, run:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/misv/test_bg415a_xsd_validator.py -q
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/misv/test_bg415a_export_service.py -q
```

## Synthetic Fixture And Data Safety

Use the golden synthetic fixture under `tests/fixtures/bg415a/`:

- `synthetic_batch.json`
- `synthetic_metadata.json`
- `expected_readiness_blocked.json`
- `expected_readiness_ready_or_review.json`

Run the fixture coverage with:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/misv/test_bg415a_fixtures.py -q
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/misv/test_bg415a_export_service.py -q
```

Fixture data must remain synthetic or anonymized. Do not commit raw customer documents, real invoice values, supplier names, addresses, raw OCR text, API keys, access tokens, or personal contact data. Keep warnings explicit and preserve source references that are useful for audit without exposing sensitive data.

Unit tests must not call live LLMs, live OCR providers, live TARIC endpoints, MISV B2B, or other external network APIs.
