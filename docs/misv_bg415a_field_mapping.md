# MISV BG415A Field Mapping

This file is an unsigned draft generated for review. It has not been submitted to MISV and is not a customs acceptance or legal clearance decision.

## Mapping Boundary

BG415A field mapping is implemented by `customs_assistant.misv.bg415a.mapper.map_batch_to_bg415a_draft_declaration`. The mapper converts normalized BATCH declaration data plus BG415A metadata into the internal draft model that `customs_assistant.misv.bg415a.xml_writer.write_bg415a_draft_xml` serializes.

The mapper is deterministic and conservative. It does not invent required customs values. Missing inputs become mapper or readiness issues and can produce `blocked` or `needs_review`.

## Required Inputs

The mapping boundary needs two input groups:

- BATCH declaration data: normalized goods lines, source document references, invoice values, masses, packages, origin country, and tariff candidate codes.
- MISV metadata: message header, declaration metadata, party identifiers, schema/catalog profile, and explicit draft scope markers.

Supplemental `Bg415AMappingContext` can provide procedure mappings, document groups, delivery terms, transport, goods location, parties, and review warnings when those values are not carried by normalized BATCH lines.

## Field Mapping Summary

| Source | BG415A model or XML path | Notes |
| --- | --- | --- |
| `metadata.message_header.sender` | `BG415A/Sender` | Required MISV message header metadata. |
| `metadata.message_header.sender_code` | `BG415A/SenderCode` | Required MISV message header metadata. |
| `metadata.message_header.recipient` | `BG415A/Recipient` | Required MISV message header metadata. |
| `metadata.message_header.recipient_code` | `BG415A/RecipientCode` | Required MISV message header metadata. |
| `metadata.message_header.preparation_date_and_time` | `BG415A/preparationDateAndTime` | Required message timestamp. |
| Reviewed setup `message_id` | `BG415A/IntConRef` | Required; BG415A uses the same reviewed unique reference as `MessageId`. |
| Reviewed setup `message_id` | `BG415A/MessageId` | Required sender-assigned unique message reference, maximum 14 characters. The application does not derive it by truncating the LRN. |
| `metadata.message_header.message_type` | `BG415A/MessageType` | Must be `BG415A`. |
| `metadata.message_header.test_indicator` | `BG415A/TestIndicator` | Optional local test marker when supplied. |
| `metadata.declaration_metadata.declaration_code` | `BG415A/DECHEA/DeclarationCode` | Standard-import fixture uses `H1`; RBG031 permits H1-H5 and I1. |
| Reviewed setup `lrn` | `BG415A/DECHEA/Lrn` | Required RBG007 local reference number. Automatic allocation is disabled until a durable operator/year sequence allocator exists. |
| `metadata.declaration_metadata.declaration_type` | `BG415A/DECHEA/DeclarationType` | Synthetic fixture uses `IM`; RBG033 permits IM or CO. |
| `metadata.declaration_metadata.additional_declaration_type` | `BG415A/DECHEA/AddDeclarationType` | Required declaration metadata. |
| BATCH line invoice values | `BG415A/DECHEA/TotalAmountInvoiced` | Summed when invoice values are available. |
| `metadata.declaration_metadata.invoice_currency` | `BG415A/DECHEA/InvoiceCurrency` | Used as default line currency. |
| BATCH line gross masses | `BG415A/DECHEA/TotalGrossMassKg` | Summed from goods-item gross masses. |
| BATCH line net masses | `BG415A/DECHEA/TotalNetMassKg` | Summed only when net mass is available. |
| Generated goods-item count | `BG415A/DECHEA/TotalNumberOfItems` | Derived from mapped goods items. |
| BATCH package counts | `BG415A/DECHEA/TotalPackages` | Summed when package counts are available. |
| `metadata.party_metadata.declarant_tin` or context parties | `BG415A/CUSDEC/DECLARANT/TIN` | Declarant party is required. |
| `metadata.party_metadata.importer_tin` or context parties | `BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/TIN` | Importer party is required. |
| `metadata.party_metadata.exporter_tin` or context parties | `BG415A/CUSDEC/EXPORTER/TIN` | Exporter is a `CUSDEC`-level child before `GOODSSHIPMENT`; it is required by current mapper construction. |
| Context shipment ID or batch ID/LRN | `BG415A/CUSDEC/GOODSSHIPMENT` | Used for shipment-level provenance and grouping. |
| Context delivery terms | `BG415A/CUSDEC/GOODSSHIPMENT/DeliveryTerms` | Optional when available; casing matches the current XML writer. |
| Context document groups | Previous, supporting, transport, additional references, and additional information groups | Optional but reviewable evidence should be supplied when available. |
| BATCH `line_id` and item order | `BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM` | Goods item order is deterministic. |
| BATCH `description` | Goods item description | Required for each goods item. |
| BATCH `hs_code` 10-digit candidate | `CommodityCode` split into HS6, CN2, and TARIC2 | Required; current mapper requires 10 digits. |
| BATCH `gross_mass` and `net_mass` | `GOODSMEASURE` | Gross mass is required; net mass is optional but checked when present. |
| BATCH `package_type`, `package_count` | `PACKAGING` | Package type is required; count is optional. |
| BATCH `value`, `currency`, `quantity`, `unit` | Internal `Bg415AInvoiceLine`; declaration totals | Value is required for internal model completeness and declaration totals. Current XML does not emit item-level `INVOICELINE`. |
| BATCH `origin_country` | `Origin` | Current mapping treats origin as non-preferential evidence. |
| Context procedure mapping | `Procedure` | Requested procedure, previous procedure, and at least one additional procedure are required. |
| BATCH document references | Item document references and source provenance | Used for auditability and reviewer traceability. |

## Item Invoice-Line Limitation

The mapper stores BATCH `value`, `currency`, `quantity`, and `unit` on the internal `Bg415AInvoiceLine` model and uses invoice values to populate declaration-level totals such as `BG415A/DECHEA/TotalAmountInvoiced`. The current XML writer does not serialize item-level `INVOICELINE`.

The bundled XSD requires `InvDest` semantics when `INVOICELINE` is present. Item-level `INVOICELINE` output is therefore deferred until `InvDest` semantics are implemented and tested. Until then, treat invoice-line fields as internal model/declaration-total input only, not as emitted item-level XML.

## Readiness Inputs

Run readiness through the export service:

```python
from customs_assistant.misv.bg415a.export_service import (
    check_bg415a_draft_export_readiness,
)

readiness_check = check_bg415a_draft_export_readiness(
    batch_id=batch_id,
    lines=normalized_declaration_lines,
    metadata_profile_data=metadata_profile_data,
    mapping_context=mapping_context,
)
```

Readiness status values mean:

- `blocked`: Required BATCH data, MISV metadata, mapper output, readiness rules, or XSD validation prevent draft generation.
- `needs_review`: Local XML generation is possible only after reviewer acknowledgement because TARIC, NTM, workbook-dependent, signing, or submission checks are not complete.
- `ready_for_draft_export`: Local draft generation is ready, but the XML remains unsigned, not submitted, and not legal clearance.

## Validator Command

Compile the schema:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m customs_assistant.misv.bg415a.xsd_validator --compile-only
```

Validate a generated draft:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m customs_assistant.misv.bg415a.xsd_validator <path-to-bg415a-draft.xml>
```

Passing schema validation means the generated XML conforms to the bundled local XSD. It does not mean MISV business acceptance, TARIC acceptance, NTM acceptance, customs clearance, or legal approval.

## Synthetic Fixture Guidance

Use `tests/fixtures/bg415a/synthetic_batch.json` and `tests/fixtures/bg415a/synthetic_metadata.json` as the golden fixture inputs. Run:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'; python -m pytest tests/misv/test_bg415a_export_service.py -q
```

Fixture additions must be synthetic or anonymized. Do not commit customer data, raw document text, real invoice amounts, real supplier names, real addresses, or personal contact data. Keep `contains_customer_data=false`, `not_for_submission=true`, and source references that are safe for audit review.
