# MISV BG415A Draft Export

This file is an unsigned draft generated for review. It has not been submitted to MISV and is not a customs acceptance or legal clearance decision.

## Purpose

The BG415A draft export turns reviewed BATCH declaration data plus required MISV metadata into a local BG415A XML draft for operator review. It is a guarded export boundary for the standard import H1 draft profile against the bundled MISV 5.07 BG415A schema.

The implementation lives under `customs_assistant.misv.bg415a`:

- `customs_assistant.misv.bg415a.export_service.check_bg415a_draft_export_readiness` checks whether the draft can be generated.
- `customs_assistant.misv.bg415a.snapshot_export.export_approved_bg415a_snapshot` builds XML only from an exact approved immutable snapshot.
- `customs_assistant.misv.bg415a.xsd_validator` compiles the bundled XSD and validates generated XML against it.

The app route `/batch/export/{job_id}/xml/setup` renders the operator setup and readiness review screen. The route `/batch/export/{job_id}/xml/readiness` returns readiness audit JSON without generating XML bytes. Download requires a created declaration snapshot, approval of its exact hash, and a durable actor-scoped acknowledgement.

## What It Does

- Maps normalized BATCH declaration lines into a BG415A draft declaration model.
- Combines BATCH line data with a caller-supplied BG415A metadata profile.
- Preserves source references from normalized lines, metadata, fixtures, and mapper context where available.
- Runs deterministic readiness checks before XML download.
- Emits audit metadata with `can_submit=false`, `not_submitted_to_misv=true`, readiness JSON, and the unsigned draft warning.
- Writes deterministic XML and validates it against the bundled MISV 5.07 `BG415A.xsd`.
- Blocks XML bytes when required data is missing, readiness is blocked, acknowledgement is missing, or XSD validation fails.

## What It Does Not Do

- It does not submit anything to MISV.
- It does not sign XML or create a MISV B2B envelope.
- It does not produce a customs acceptance, release, clearance, or legal decision.
- It does not prove that MISV business rules will accept the declaration.
- It does not complete live TARIC, NTM, guarantee, CBAM/Y128, preference, supplementary-unit, or workbook-dependent rule checks.
- It does not replace human classification, valuation, origin, or filing review.

## Required BATCH Data

At least one normalized declaration line is required. The mapper currently needs the following BATCH line data for each goods item:

| BATCH source | BG415A use |
| --- | --- |
| `line_id` | Stable goods-item provenance and issue routing. |
| `description` | Goods item description. |
| `hs_code` containing a 10-digit TARIC candidate | Split into HS6, CN2, and TARIC2 commodity fields. |
| `gross_mass` | Goods-item gross mass and declaration total gross mass. |
| `net_mass` when available | Goods-item and declaration net mass. |
| `package_type` | Packaging type code. |
| `package_count` when available | Packaging count and declaration total packages. |
| `value` | Invoice line value and declaration total amount invoiced. |
| `currency` or metadata invoice currency | Invoice line currency. |
| `quantity` and `unit` when available | Invoice quantity and unit. |
| `origin_country` | Goods-item non-preferential origin country. |
| `document_references` | Source provenance for invoice, packing, transport, origin, and other evidence. |

The mapper also needs supplemental context that is not always present on normalized lines:

- Procedure metadata per line or a default procedure: requested procedure, previous procedure, and at least one additional procedure.
- Supporting, previous, transport, additional-reference, or additional-information document groups when available.
- Shipment, delivery terms, transport, goods location, and party details when the metadata profile does not provide enough party identifiers.

Missing required BATCH data is surfaced as reviewable readiness issues. The service should prefer `blocked` or `needs_review` over silent success.

## Required MISV Metadata

The metadata profile is supplied to `load_bg415a_metadata_profile` through the export service. Required metadata includes:

| Metadata source | Required fields |
| --- | --- |
| `message_header` | `sender`, `sender_code`, `recipient`, `recipient_code`, `preparation_date_and_time`, `interchange_control_reference`, `message_id`, `message_type=BG415A`, and optional `test_indicator`. |
| `declaration_metadata` | `declaration_code=H1`, RBG007-formatted `lrn`, `declaration_type=IM`, `additional_declaration_type`, `lodging_office_code`, and `invoice_currency`. |
| `party_metadata` | Declarant, importer, and exporter TIN values unless equivalent parties are supplied through mapper context. |
| `catalog` and schema fields | `schema_version` or `catalog.schema_profile` for MISV 5.07, `catalog_id=BG415A-MISV-5.07-draft-field-catalog`, and root element `BG415A`. |
| `draft_scope` | Explicit local-draft markers such as `xml_signature=out_of_scope`, `taric_enrichment=not_checked`, `ntm_enrichment=not_checked`, and `live_submission=not_allowed`. |

The setup workflow requires the reviewer to enter both the RBG007 LRN and a
sender-assigned unique message ID of at most 14 characters. `IntConRef` is set to
that same reviewed message ID. The application intentionally does not allocate
LRN sequence numbers or derive a message ID from a truncated LRN because neither
operation can prove the official uniqueness requirements without durable
sender-scoped allocation state.

Do not use real customer names, addresses, invoice values, or raw document text in committed metadata fixtures. Synthetic metadata should set `fixture_kind=synthetic`, `contains_customer_data=false`, and `not_for_submission=true`.

## Run Readiness

There is no separate readiness CLI. Run readiness through the `customs_assistant` export service boundary or through the app route.

Minimal module example:

```python
from customs_assistant.misv.bg415a.export_service import (
    check_bg415a_draft_export_readiness,
)

readiness_check = check_bg415a_draft_export_readiness(
    batch_id="syn-bg415a-batch-001",
    lines=normalized_declaration_lines,
    metadata_profile_data=bg415a_metadata_profile,
    mapping_context=bg415a_mapping_context,
)

print(readiness_check.readiness.status)
print(readiness_check.audit_metadata.model_dump_json(indent=2))
```

## Operator Flow

The FastHTML route is behind a feature flag. Start the app with:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; $env:CUSTOMS_FEATURE_XML_EXPORT='true'; python app/main.py
```

Then process a batch packet and open:

```text
GET /batch/export/<job_id>/xml/setup
```

The setup screen shows grouped BG415A readiness blockers and review warnings,
reviewer-editable profile metadata, declaration metadata, procedure defaults,
line-item evidence, and the explicit draft acknowledgement checkbox. Saving the
setup stores the reviewer-entered BG415A export state on the in-memory batch job
and can optionally store a reusable local profile.

The readiness endpoint returns audit JSON without downloading XML:

```text
GET /batch/export/<job_id>/xml/readiness
```

The response is audit JSON. A `409` response means local draft generation is blocked. A `200` response only means local draft generation is possible; it is still unsigned and not submitted.

When readiness permits a local draft, use the immutable workflow:

```text
POST /batch/export/<job_id>/xml/snapshots
POST /batch/export/<job_id>/xml/snapshots/<snapshot_id>/approve
POST /batch/export/<job_id>/xml/acknowledgements
GET /batch/export/<job_id>/xml?snapshot_id=<snapshot_id>&acknowledgement_id=<acknowledgement_id>
```

The download response uses `application/xml`, sets `X-BG415A-Draft-Only: true`,
and names the file as a BG415A draft. If readiness is blocked or acknowledgement
is missing, the download route returns a blocking audit response instead of XML bytes.

## Status Meanings

| Status | Meaning | Operator action |
| --- | --- | --- |
| `blocked` | Required metadata, required BATCH data, mapper output, readiness rules, or XSD validation failed. XML bytes are not downloadable. | Fix the listed issues and re-run readiness. |
| `needs_review` | Local XML can be generated, but explicit human acknowledgement is required because checks remain partial or not checked. | Review issues, record acknowledgement only if the reviewer accepts the draft-only limits, then download for review. |
| `ready_for_draft_export` | Local readiness found no blocking or review-only issues. | The file is still only an unsigned local draft and still must not be treated as MISV acceptance or legal clearance. |

The export service result uses `ready` for a downloadable result corresponding to readiness `ready_for_draft_export`. Readiness JSON keeps the explicit `ready_for_draft_export` value.

## Run XSD Validation

Compile the bundled MISV 5.07 BG415A schema without validating an instance:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m customs_assistant.misv.bg415a.xsd_validator --compile-only
```

Validate a generated BG415A draft XML file:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m customs_assistant.misv.bg415a.xsd_validator <path-to-bg415a-draft.xml>
```

Schema validation checks XML structure, ordering, datatype constraints, and the local MISV 5.07 XSD dependency bundle. It is not business acceptance. MISV B2B can still reject a later signed submission, for example through a BG906A business response.

## Run The Synthetic Fixture

The golden fixture is synthetic and lives under `tests/fixtures/bg415a/`. It is safe for unit tests because it contains no customer data and is marked not for submission.

Run the fixture/export service test:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/misv/test_bg415a_export_service.py -q
```

Run the XSD validator tests:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/misv/test_bg415a_xsd_validator.py -q
```

Do not replace these fixtures with raw customer documents. New fixtures must be anonymized or synthetic and must preserve warning, provenance, and not-for-submission markers.
