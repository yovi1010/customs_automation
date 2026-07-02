# MISV BG415A Draft XML Export Sprint

## CTO Verdict

The original sprint is pointed in the right direction, but it would not reliably
bring the project to a usable BG415A draft XML state without several changes.
The biggest gaps were:

- It used the wrong package path. This repo is `customs_assistant`, not
  `customs_automation`.
- It treated the XSD as enough. The real MISV workbook contains required,
  optional, dependent, code-list, and business-rule information that the XSD
  does not fully enforce.
- It placed the golden fixture too late. For this workflow, the fixture must
  drive the field map, mapper, readiness gate, writer, and validator.
- It under-specified the required MISV message header.
- It treated code lists and workbook rules as P1. For BG415A 5.07, basic static
  rule/catalogue handling is P0 because release 5.07 adds rule changes that can
  change export readiness.
- It did not clearly build on the repo's existing declaration export contracts.

The revised sprint below is sound for an unsigned, local, human-reviewed BG415A
draft XML export. It is not a sprint for live customs filing, XML signing,
full MISV business validation, or customs acceptance.

## Source Documents Inspected

Source provenance and the BGXML-00 redistribution decision are recorded in
[`docs/misv_bg415a_schema_provenance.md`](misv_bg415a_schema_provenance.md).

User-provided archive:

```text
MISV-TraderSpecification-5.07-Mon Jun 15 17_44_18 EEST 2026 -Wed Jul 01 16_56_33 EEST 2026.7z
```

Relevant files found in the archive:

- `MISV_XSDs_v.5.07/BG415A.xsd`
- `MISV_XSDs_v.5.07/cusdec.xsd`
- `MISV_XSDs_v.5.07/types.xsd`
- `MISV_XSDs_v.5.07/complex_types.xsd`
- `MISV_XSDs_v.5.07/common-elements.xsd`
- `MISV_XSDs_v.5.07/authreq8f.xsd`
- `MISV_XSDs_v.5.07/auto-elements.xsd`
- `MISV_XSDs_v.5.07/xmldsig-core-schema.xsd`
- `EO_Messages_5.07.xlsx`
- `MISV-FunctionalSpecification_v.5.07.docx`
- `MISV-WSspecification_v.5.07.docx`
- `misv-b2b.wsdl`
- `ReleaseNotes_5.07.txt`

Local inspection result:

- `BG415A.xsd` compiles successfully with `lxml.etree.XMLSchema`.
- `EO_Messages_5.07.xlsx` contains a dedicated `BG415A` sheet with 363 rows and
  a `Rules&Conditions` sheet with rule definitions.
- The WS specification confirms that B2B `sendMessage` expects signed XML, and
  that business rejection can arrive later as `BG906A`.

## Schema-Derived Facts That Must Drive The Sprint

`BG415A.xsd` root and order:

```text
BG415A
  MESSAGE_BG
  DECHEA
  CUSDEC
  AUTHORIZATIONREQUEST8F?  # conditional/optional in XSD
  ds:Signature?           # optional in XSD, required for B2B submission
```

Required message header fields from the workbook:

- `Sender`
- `SenderCode`
- `Recipient`
- `RecipientCode`
- `preparationDateAndTime`
- `IntConRef`
- `MessageId`
- `MessageType`

Optional message header field:

- `TestIndicator`

Core `DECHEA` fields:

- `DeclarationCode` is required.
- `Lrn` is required and governed by `RBG007`.
- `DeclarationType` is required.
- `AddDeclarationType` is required.
- `TotalAmountInvoiced` is dependent, not simply always required.
- `InvoiceCurrency` is required.
- `TotalGrossMassKg` is required and governed by `RBG022` and `RBG198`.
- `TotalNumberOfItems` is required.
- `TotalPackages` is dependent.
- `CompensatingProduct` is optional.

Core `CUSDEC` fields:

- `DECLARANT` is required.
- `GOODSSHIPMENT` is required.
- `GOODSSHIPMENT/GOODITEM` is required, up to 9999 items.
- `GOODSSHIPMENT/IMPORTER` is required.
- `LODGINGOFFICE` is required.

Core `GOODITEM` fields:

- `GoodsItemNo` is required.
- `Commodity` is required.
- `Commodity/descriptionOfGoods` is required.
- `Commodity/CommodityCode` is required.
- `Commodity/CommodityCode` is split into:
  - `harmonizedSystemSubheadingCode` (`an6`)
  - `combinedNomenclatureCode` (`an2`)
  - `taricCode` (`an2`)
  - optional `ADDTARICCODE`
  - optional `ADDCOMMODITYCODE`
- `Commodity/GOODSMEASURE` is required.
- `GOODSMEASURE/GrossMassKg` is required and must be greater than zero when
  present.
- `GOODSMEASURE/NetMassKg` is dependent in the workbook.
- `Procedure` is required.
- `Procedure/AdditionalProcedure` is required by the XSD sequence and workbook.
- `PACKAGING` is required.
- `PACKAGING/TypeOfPackages` is required.

Document groups exist at both goods-item and shipment levels:

- `PreviousDocument`
- `SupportingDocument`
- `TransportDocument`
- `AdditionalReference`
- `AdditionalInformation`

Important 5.07 release note impact:

- 5.07 updates `RBG125` and `RBG013`.
- 5.07 introduces `RBG202` for consignments with distance-sale goods whose
  intrinsic value does not exceed 150 EUR.
- Earlier 5.x notes add `RBG198`, `SWV011`, and `SWV012`, which affect gross/net
  mass and CBAM/document reference checks.

## Updated Sprint Objective

Sprint name:

```text
MISV BG415A 5.07 Draft XML Export For BATCH
```

Sprint length:

```text
10 working days
```

Main outcome:

```text
BATCH declaration export package
  -> MISV BG415A 5.07 export profile
  -> schema/workbook-aware readiness gate
  -> unsigned draft BG415A XML
  -> local BG415A.xsd validation
  -> downloadable XML and readiness/audit JSON
```

Sprint-end product promise:

The user can attempt:

```text
Export -> Bulgarian Import Declaration XML Draft - BG415A / MISV 5.07
```

The system returns one of:

- `blocked`: critical required data is missing or structurally invalid. No XML
  is downloadable.
- `needs_review`: XML can be produced, but unresolved workbook rules, current
  TARIC, missing enrichment, or business validation caveats remain. Download is
  allowed only after explicit draft acknowledgement.
- `ready_for_draft_export`: required sprint-scope data is present and local XSD
  validation passes.

No status means customs accepted, ready for live MISV submission, or legally
cleared.

## Architecture Decision

Use the existing repo architecture:

```text
src/customs_assistant/
  batch/
    declaration_export.py
    declaration_export_roadmap.py
    declaration_lines.py
  misv/
    bg415a/
      models.py
      field_catalog.py
      mapper.py
      readiness.py
      xml_writer.py
      xsd_validator.py
      export_service.py
    schemas/
      misv_5_07/
        xsd/
        README.md
        checksums.sha256
```

Do not create a new top-level `customs_automation` package.

The MISV adapter should consume existing batch/declaration outputs, especially:

- `NormalizedDeclarationLine`
- `DeclarationExportPackage`
- packet review export DTOs
- declaration completeness and filing handoff blockers

The adapter should not replace classification, valuation, origin, TARIC, packet
review, or broker handoff workflows.

## Sprint Tickets

### BGXML-00 - Register MISV 5.07 source bundle and scope decision

Priority: P0
Size: S

Goal: Record the exact source bundle, schema version, scope, and redistribution
decision before schema files are committed.

Relevant files to inspect first:

- `AGENTS.md`
- `docs/product_roadmap.md`
- `pyproject.toml`
- user-provided MISV 5.07 archive

Expected behavior:

- There is a docs note or schema README that records:
  - source archive filename
  - schema version `5.07`
  - root message `BG415A`
  - extraction date
  - checksum strategy
  - whether the raw XSD/workbook/docx files may be committed to this private repo
  - that the bundle is for local draft validation only

Acceptance criteria:

- [ ] The sprint has an explicit source-of-truth note.
- [ ] No raw customer data is introduced.
- [ ] If redistribution is uncertain, tickets store checksums and generated
      metadata while keeping raw source files out of git until approved.

Required tests:

- Docs-only. No tests unless markdown tooling already exists.

### BGXML-01 - Add MISV 5.07 schema bundle and schema resolver

Priority: P0
Size: M

Goal: Bundle the BG415A XSD dependency graph and compile it from a clean checkout.

Relevant files to inspect first:

- `pyproject.toml`
- `src/customs_assistant/batch/declaration_export_roadmap.py`
- `MISV_XSDs_v.5.07/BG415A.xsd`
- `MISV_XSDs_v.5.07/cusdec.xsd`
- `MISV_XSDs_v.5.07/common-elements.xsd`
- `MISV_XSDs_v.5.07/types.xsd`

Expected behavior:

```bash
python -m customs_assistant.misv.bg415a.xsd_validator --compile-only
```

returns:

```text
MISV schema version: 5.07
Root schema: BG415A.xsd
Schema compilation: OK
```

Implementation notes:

- Use `src/customs_assistant/misv/schemas/misv_5_07/xsd/`.
- Add all XSDs required by relative include/import resolution, including
  `authreq8f.xsd`, `auto-elements.xsd`, and `xmldsig-core-schema.xsd`.
- Add `lxml` as a direct dependency if the implementation uses
  `lxml.etree.XMLSchema`. It is present in the lock/runtime, but not currently a
  direct project dependency.
- Update package data so XSD files are available after installation.

Acceptance criteria:

- [ ] `BG415A.xsd` compiles in CI.
- [ ] Relative XSD includes/imports resolve without absolute paths.
- [ ] The schema bundle has `README.md` and `checksums.sha256`.
- [ ] A missing schema file fails with a clear error.

Required tests:

- `test_bg415a_schema_compiles_from_package_resources`
- `test_bg415a_schema_imports_resolve_relative_paths`
- `test_bg415a_schema_checksum_manifest_matches`
- `test_bg415a_schema_compile_missing_file_reports_clear_error`

Required command:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/misv/test_bg415a_schema_bundle.py -q
```

### BGXML-02 - Build BG415A field catalogue from XSD and workbook

Priority: P0
Size: L

Goal: Create the implementation field map before building models or XML writer.

Relevant files to inspect first:

- `EO_Messages_5.07.xlsx`
- `MISV_XSDs_v.5.07/BG415A.xsd`
- `MISV_XSDs_v.5.07/cusdec.xsd`
- `MISV_XSDs_v.5.07/common-elements.xsd`
- `MISV_XSDs_v.5.07/types.xsd`

Expected behavior:

- A versioned catalogue exists for BG415A fields with:
  - XML path
  - EU data element reference where available
  - display name
  - multiplicity
  - optionality (`R`, `O`, `D`, `N` where present)
  - format/type
  - code-list reference
  - rule IDs
  - XSD source location
  - workbook source row
- The catalogue distinguishes:
  - XSD-required fields
  - workbook-required fields
  - dependent fields
  - unsupported/out-of-scope fields

Acceptance criteria:

- [ ] Catalogue includes `MESSAGE_BG`, `DECHEA`, `CUSDEC`, `GOODSSHIPMENT`,
      `GOODITEM`, `Commodity`, `Procedure`, `PACKAGING`, document groups,
      `IMPORTER`, `DECLARANT`, and `LODGINGOFFICE`.
- [ ] Catalogue explicitly captures that `ds:Signature` is out of sprint scope
      for draft XML, even though it is required for live B2B submission.
- [ ] Catalogue includes rule IDs used by MVP readiness, including `RBG007`,
      `RBG022`, `RBG031`, `RBG198`, `RBG202`, `SWV011`, and `SWV012`.
- [ ] The field map is deterministic and versioned as MISV 5.07.

Required tests:

- `test_bg415a_field_catalog_contains_required_root_sequence`
- `test_bg415a_field_catalog_marks_message_header_required`
- `test_bg415a_field_catalog_distinguishes_xsd_and_workbook_optionality`
- `test_bg415a_field_catalog_includes_rule_sources`
- `test_bg415a_field_catalog_snapshot_is_stable`

Required command:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/misv/test_bg415a_field_catalog.py -q
```

### BGXML-03 - Add synthetic BG415A golden packet and metadata fixtures

Priority: P0
Size: M

Goal: Establish the vertical fixture before mapper/readiness/writer work.

Relevant files to inspect first:

- `docs/golden_packet_fixture_strategy.md`
- `tests/test_vertical_packet_review_workflow.py`
- `tests/test_spr_060_declaration_export.py`
- `tests/fixtures/`

Fixture profile:

```text
Message: BG415A
Schema: MISV 5.07
Declaration profile: standard import H1 draft
Goods shipment: 1
Goods items: 2
Documents: invoice, packing list, transport document
Currency: EUR
Procedure: standard import fixture procedure, documented as synthetic
Parties: synthetic declarant/importer/exporter
Offices: synthetic but format-valid lodging office
Mode: local draft only, not submittable
```

Expected files:

```text
tests/fixtures/bg415a/synthetic_batch.json
tests/fixtures/bg415a/synthetic_metadata.json
tests/fixtures/bg415a/expected_readiness_blocked.json
tests/fixtures/bg415a/expected_readiness_ready_or_review.json
```

Do not hand-maintain final XML in this ticket. The XML snapshot belongs after
the writer exists.

Acceptance criteria:

- [ ] Fixtures are fully synthetic.
- [ ] Fixtures include enough batch goods data and MISV metadata to drive the
      MVP mapper.
- [ ] Missing metadata fixture produces known `blocked` issues.
- [ ] Fixture values are marked as format/test values, not legally valid data.

Required tests:

- `test_bg415a_synthetic_batch_fixture_loads`
- `test_bg415a_synthetic_metadata_fixture_loads`
- `test_bg415a_fixture_contains_no_customer_data_marker`
- `test_bg415a_fixture_has_two_goods_items`

Required command:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/misv/test_bg415a_fixtures.py -q
```

### BGXML-04 - Define BG415A draft declaration and export profile models

Priority: P0
Size: L

Goal: Add typed models for the BG415A draft declaration layer.

Relevant files to inspect first:

- `src/customs_assistant/batch/declaration_export.py`
- `src/customs_assistant/batch/declaration_lines.py`
- `src/customs_assistant/batch/filing_handoff.py`
- `src/customs_assistant/declaration/models.py`
- `src/customs_assistant/core/`

Expected behavior:

The system can represent a complete BG415A draft declaration independently from
XML serialization.

Required top-level model areas:

- schema/profile metadata
- draft warning metadata
- MISV message header
- `DECHEA`
- declarant/importer/exporter/representative parties
- customs offices
- goods shipment
- goods items
- commodity code split
- procedure and additional procedures
- goods measures
- packaging
- document groups
- origin
- delivery terms
- transport/goods location where present
- guarantee/authorization placeholders with explicit not-checked or out-of-scope
  handling

Acceptance criteria:

- [ ] Models use Pydantic and Python 3.11+ type hints.
- [ ] Public models/functions have concise docstrings.
- [ ] Monetary and mass fields use `Decimal`, not float.
- [ ] Empty strings are rejected or normalized consistently.
- [ ] No required field silently accepts `TBD`, `UNKNOWN`, or `N/A`.
- [ ] Models include `source_references` or equivalent audit/provenance hooks.

Required tests:

- `test_bg415a_complete_synthetic_declaration_model_validates`
- `test_bg415a_model_requires_message_header`
- `test_bg415a_model_requires_at_least_one_goods_item`
- `test_bg415a_model_uses_decimal_for_amounts_and_masses`
- `test_bg415a_model_serializes_to_stable_json`
- `test_bg415a_model_rejects_required_placeholders`

Required command:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/misv/test_bg415a_models.py -q
```

### BGXML-05 - Add BG415A metadata profile storage or export-time input

Priority: P0
Size: M

Goal: Provide a controlled way to supply declaration-level metadata that BATCH
does not currently own.

Relevant files to inspect first:

- `src/customs_assistant/batch/`
- `app/main.py`
- existing batch job/session state modules

Expected behavior:

- Export can receive or load a versioned `BG415A_STANDARD_IMPORT_DRAFT`
  metadata profile.
- Missing profile returns `blocked` readiness, not a stack trace.
- Metadata is scoped to schema version `MISV_5_07`.

Sprint constraint:

Prefer a JSON/API/profile boundary first. A full multi-step UI form is not
required in this sprint unless the existing app already has an obvious metadata
form pattern to reuse.

Acceptance criteria:

- [ ] Metadata can be passed to the export service in tests.
- [ ] If persisted, metadata is schema-versioned and batch-scoped.
- [ ] Metadata does not mutate normalized BATCH goods lines.
- [ ] Missing metadata produces precise field-path issues.

Required tests:

- `test_bg415a_metadata_profile_loads_for_batch`
- `test_bg415a_missing_metadata_blocks_readiness`
- `test_bg415a_metadata_is_schema_version_scoped`
- `test_bg415a_metadata_does_not_mutate_batch_lines`

Required command:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/misv/test_bg415a_metadata_profile.py -q
```

### BGXML-06 - Map existing BATCH export data to BG415A declaration model

Priority: P0
Size: L

Goal: Convert existing BATCH declaration lines and export package data into the
BG415A draft declaration model.

Relevant files to inspect first:

- `src/customs_assistant/batch/declaration_export.py`
- `src/customs_assistant/batch/declaration_lines.py`
- `src/customs_assistant/batch/declaration_completeness.py`
- `src/customs_assistant/batch/declaration_packet_review_export.py`
- `tests/test_spr_060_declaration_export.py`
- `tests/test_vertical_packet_review_workflow.py`

Expected behavior:

Inputs:

- `DeclarationExportPackage` or the underlying normalized declaration lines
- BG415A metadata profile
- optional packet review/export audit context

Output:

- `MisvBg415ADraftDeclaration`

Required mappings:

- goods line order to `GoodsItemNo`
- description to `Commodity/descriptionOfGoods`
- commodity code to HS6, CN2, TARIC2, and optional additional codes
- gross/net mass to `GOODSMEASURE`
- invoice item amount to `INVOICELINE` when applicable
- origin to `ORIGIN`
- package data to `PACKAGING`
- document evidence to document groups where code and reference are available
- procedure metadata to `Procedure`
- message metadata to `MESSAGE_BG`
- declarant/importer/customs office metadata to required groups

Acceptance criteria:

- [ ] Mapper is deterministic and side-effect free.
- [ ] Mapper preserves line IDs and source provenance.
- [ ] Mapper reports gaps; it does not invent customs data.
- [ ] Mapper can produce the synthetic fixture declaration model.
- [ ] Mapper does not import classification/origin/valuation internals across
      domain boundaries.

Required tests:

- `test_bg415a_mapper_maps_two_goods_items_in_order`
- `test_bg415a_mapper_splits_commodity_code`
- `test_bg415a_mapper_preserves_source_line_ids`
- `test_bg415a_mapper_maps_documents_when_code_and_reference_present`
- `test_bg415a_mapper_reports_missing_required_metadata`
- `test_bg415a_mapper_does_not_mutate_export_package`

Required command:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/misv/test_bg415a_mapper.py -q
```

### BGXML-07 - Implement readiness gate with static catalogue and rule scaffolding

Priority: P0
Size: L

Goal: Decide whether BG415A XML export is blocked, review-only, or locally ready
for draft export.

Relevant files to inspect first:

- `EO_Messages_5.07.xlsx`
- `ReleaseNotes_5.07.txt`
- `src/customs_assistant/batch/declaration_completeness.py`
- `src/customs_assistant/batch/filing_handoff.py`

Expected statuses:

- `blocked`
- `needs_review`
- `ready_for_draft_export`

Required issue fields:

- issue ID
- severity
- status impact
- field path
- source rule or schema reference
- human-readable message
- suggested reviewer action
- source provenance where available

MVP blocking checks:

- missing message header required fields
- missing `DECHEA` required fields
- invalid or missing LRN format for the selected profile
- missing `DECLARANT`
- missing `IMPORTER`
- missing `LODGINGOFFICE`
- no goods items
- invalid commodity code split
- missing `Procedure` or additional procedure
- missing gross mass or non-positive mass
- missing package type
- XSD validation failure after writer runs

MVP review warnings:

- current TARIC measures not checked
- unimplemented workbook dependent rules
- supplementary units may be required but not checked
- document code conditions not fully checked
- preference/additional procedure rule coverage partial
- unsigned XML cannot be sent to MISV B2B
- B2B business rejection can still arrive as `BG906A`

Implement these specific 5.07-aware checks or warnings:

- `RBG007` LRN structure
- `RBG031` declaration code set for BG415A
- `RBG022` total gross mass equals item gross mass sum when applicable
- `RBG198` populated gross/net mass must be greater than zero
- `RBG202` preference/additional procedure relationship as either implemented
  check or explicit `needs_review` warning if not yet automated
- `SWV011` and `SWV012` as implemented check or explicit `needs_review`
  warning for CBAM/Y128 document coverage

Acceptance criteria:

- [ ] `blocked` never generates a normal XML download.
- [ ] `needs_review` requires explicit acknowledgement.
- [ ] Missing evidence is never treated as success.
- [ ] Unimplemented rules are visible as `needs_review`, not hidden.
- [ ] Readiness output is deterministic and safe to show to operators.

Required tests:

- `test_bg415a_readiness_blocks_missing_message_header`
- `test_bg415a_readiness_blocks_missing_importer`
- `test_bg415a_readiness_blocks_missing_lodging_office`
- `test_bg415a_readiness_blocks_invalid_commodity_code`
- `test_bg415a_readiness_blocks_non_positive_gross_mass`
- `test_bg415a_readiness_warns_when_taric_currentness_not_checked`
- `test_bg415a_readiness_surfaces_unimplemented_workbook_rules`
- `test_bg415a_readiness_reaches_ready_or_review_for_fixture`

Required command:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/misv/test_bg415a_readiness.py -q
```

### BGXML-08 - Implement deterministic BG415A XML writer

Priority: P0
Size: XL

Goal: Serialize the declaration model to ordered BG415A XML.

Relevant files to inspect first:

- `MISV_XSDs_v.5.07/BG415A.xsd`
- `MISV_XSDs_v.5.07/cusdec.xsd`
- `MISV_XSDs_v.5.07/common-elements.xsd`
- `src/customs_assistant/misv/bg415a/models.py`
- `src/customs_assistant/misv/bg415a/field_catalog.py`

Expected behavior:

```python
xml_bytes = write_bg415a_draft_xml(declaration)
```

The XML is:

- UTF-8 encoded
- deterministic
- ordered according to the XSD
- namespace-correct
- free of empty optional elements
- marked as draft/unsigned in export metadata and, if schema-safe, XML comment
- not signed
- locally XSD-valid for the golden fixture

Writer boundaries:

- The writer formats and serializes.
- It does not make customs decisions.
- It does not call TARIC, LLMs, OCR, MISV, SOAP, or live services.
- It does not mutate the declaration model.

Acceptance criteria:

- [ ] Root element is `BG415A`.
- [ ] Child sequence is `MESSAGE_BG`, `DECHEA`, `CUSDEC`,
      optional `AUTHORIZATIONREQUEST8F`, optional `ds:Signature`.
- [ ] `ds:Signature` is omitted in sprint output.
- [ ] Optional `None` values are omitted.
- [ ] Repeating groups preserve deterministic order.
- [ ] Decimal formatting has no float artifacts.
- [ ] Generated XML validates against bundled `BG415A.xsd`.

Required tests:

- `test_bg415a_writer_generates_xml_bytes`
- `test_bg415a_writer_uses_expected_root_and_sequence`
- `test_bg415a_writer_preserves_goods_item_order`
- `test_bg415a_writer_omits_empty_optional_elements`
- `test_bg415a_writer_formats_decimals_canonically`
- `test_bg415a_writer_does_not_emit_signature`
- `test_bg415a_writer_output_validates_against_xsd`
- `test_bg415a_writer_snapshot_canonical_xml`

Required command:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/misv/test_bg415a_xml_writer.py -q
```

### BGXML-09 - Add local XSD validation service and CLI

Priority: P0
Size: M

Goal: Validate generated XML against the bundled MISV 5.07 BG415A schema.

Relevant files to inspect first:

- `src/customs_assistant/misv/bg415a/xsd_validator.py`
- `tests/misv/test_bg415a_schema_bundle.py`

Expected behavior:

```bash
python -m customs_assistant.misv.bg415a.xsd_validator path/to/BG415A_DRAFT.xml
```

Success output:

```text
Schema: MISV 5.07 / BG415A.xsd
Validation: PASS
```

Failure output:

```text
Validation: FAIL
Line: <line>
Column: <column>
Message: <xsd validator message>
```

Acceptance criteria:

- [ ] Validator has a public typed service API.
- [ ] Validator has a CLI.
- [ ] Validation errors include line, column, message, and schema context where
      available.
- [ ] Export service converts validation failure into readiness issues.

Required tests:

- `test_bg415a_xsd_validator_accepts_golden_xml`
- `test_bg415a_xsd_validator_rejects_invalid_xml`
- `test_bg415a_xsd_validator_error_contains_line_column_message`
- `test_bg415a_xsd_validator_cli_returns_zero_for_valid_xml`
- `test_bg415a_xsd_validator_cli_returns_nonzero_for_invalid_xml`

Required command:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/misv/test_bg415a_xsd_validator.py -q
```

### BGXML-10 - Wire BG415A draft export service into BATCH export boundary

Priority: P0
Size: L

Goal: Expose BG415A readiness and XML generation through the existing BATCH
export/service boundary.

Relevant files to inspect first:

- `app/main.py`
- `src/customs_assistant/batch/declaration_export.py`
- `src/customs_assistant/batch/declaration_export_roadmap.py`
- `src/customs_assistant/batch/filing_handoff.py`
- `app/locales/en.json`

Expected behavior:

The existing XML export stub is replaced or extended with a real guarded BG415A
draft export path behind the existing feature flag or an equivalent explicit
config flag.

Suggested operator labels:

```text
Bulgarian Import Declaration XML Draft - BG415A / MISV 5.07
Unsigned draft. Not submitted to MISV.
```

Blocked behavior:

- Return 409 or equivalent UI error state.
- Include readiness JSON or rendered readiness issues.
- Do not return XML bytes.

Needs-review behavior:

- Require explicit acknowledgement.
- Include readiness JSON in audit/export metadata.
- Filename includes `NEEDS_REVIEW`.

Ready behavior:

- Return XML with `application/xml`.
- Filename:

```text
BG415A_DRAFT_<batch_id>_<lrn>_<yyyyMMddHHmmss>.xml
```

Acceptance criteria:

- [ ] Readiness can be checked before download.
- [ ] Blocked exports cannot download XML.
- [ ] Needs-review exports require acknowledgement.
- [ ] Ready exports return XML bytes and audit metadata.
- [ ] Existing CSV/XLSX/audit exports are not regressed.
- [ ] Route/UI copy never implies customs acceptance.

Required tests:

- `test_bg415a_export_service_blocks_missing_metadata`
- `test_bg415a_export_service_requires_ack_for_needs_review`
- `test_bg415a_export_service_returns_xml_for_ready_fixture`
- `test_bg415a_export_route_uses_application_xml`
- `test_bg415a_export_filename_contains_batch_id_and_lrn`
- `test_bg415a_export_records_draft_warning`

Required command:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/misv/test_bg415a_export_service.py tests/test_spr_060_declaration_export.py -q
```

### BGXML-11 - Add documentation and operator guardrails

Priority: P0
Size: M

Goal: Make the draft export understandable and safe for operators and
developers.

Relevant files to inspect first:

- `docs/product_roadmap.md`
- `docs/codex_ticket_template.md`
- `README.md`
- `DESIGN.md` if UI copy is touched

Docs to add or update:

```text
docs/misv_bg415a_draft_export.md
docs/misv_bg415a_field_mapping.md
docs/misv_bg415a_limitations.md
```

Required warning text:

```text
This file is an unsigned draft generated for review. It has not been submitted to MISV and is not a customs acceptance or legal clearance decision.
```

Documentation must explain:

- what the BG415A draft export does
- what it does not do
- required BATCH data
- required MISV metadata
- how to run readiness
- how to run XSD validation
- what `blocked`, `needs_review`, and `ready_for_draft_export` mean
- why current TARIC/business checks are not fully covered in the MVP
- why XML signing and B2B submission are out of scope
- how to update the schema version later
- how to run the golden fixture

Acceptance criteria:

- [ ] Docs are clear that output is unsigned and not submitted.
- [ ] Docs reference the correct `customs_assistant` module commands.
- [ ] Docs explain schema validation versus business acceptance.
- [ ] Docs include data-safety and synthetic-fixture guidance.

Required tests:

- `test_bg415a_docs_reference_validator_command`
- `test_bg415a_docs_include_unsigned_no_submission_warning`
- `test_bg415a_docs_explain_schema_vs_business_validation`

Required command:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/misv/test_bg415a_docs.py -q
```

### BGXML-12 - Add end-to-end CI release gate

Priority: P0
Size: L

Goal: Prove the sprint outcome from BATCH fixture to validated XML.

Relevant files to inspect first:

- all `tests/misv/` files from earlier tickets
- `tests/test_vertical_packet_review_workflow.py`
- `tests/test_spr_060_declaration_export.py`
- CI/test configuration

Positive E2E flow:

1. Load synthetic BATCH fixture.
2. Load BG415A metadata profile.
3. Build existing declaration export package or normalized line input.
4. Map to BG415A model.
5. Run readiness.
6. Generate XML.
7. Validate against `BG415A.xsd`.
8. Canonicalize XML.
9. Compare with snapshot.
10. Call export service/route boundary.
11. Assert filename, content type, draft warning, and audit metadata.

Negative E2E flow:

1. Load synthetic BATCH fixture without metadata.
2. Run readiness.
3. Assert `blocked`.
4. Assert missing fields include importer/declarant/customs office/procedure
   paths as applicable.
5. Attempt export.
6. Assert no XML bytes are returned.

Acceptance criteria:

- [ ] CI compiles the schema.
- [ ] CI runs catalogue/model/mapper/readiness/writer/validator tests.
- [ ] CI runs positive and negative E2E tests.
- [ ] CI fails if golden XML becomes XSD-invalid.
- [ ] Tests do not call live MISV, live TARIC, live OCR, or live LLM providers.

Required tests:

- `test_batch_to_bg415a_draft_xml_end_to_end`
- `test_bg415a_export_blocked_when_declaration_metadata_missing`
- `test_bg415a_export_needs_review_acknowledgement_end_to_end`

Required command:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/misv tests/test_spr_060_declaration_export.py tests/test_vertical_packet_review_workflow.py -q
```

## Updated 10-Day Timeline

Day 1:

- BGXML-00
- BGXML-01
- Confirm `BG415A.xsd` compiles from package resources.

Day 2:

- BGXML-02
- Lock the field catalogue and source rows.

Day 3:

- BGXML-03
- Start BGXML-04 model tests from the fixture.

Day 4:

- Finish BGXML-04.
- Start BGXML-05 metadata profile boundary.

Day 5:

- Finish BGXML-05.
- Start BGXML-06 mapper.

Day 6:

- Finish BGXML-06.
- Start BGXML-07 readiness.

Day 7:

- Finish BGXML-07.
- Start BGXML-08 XML writer.

Day 8:

- Finish BGXML-08.
- BGXML-09 validator CLI/service.

Day 9:

- BGXML-10 export boundary.
- Start BGXML-12 E2E tests.

Day 10:

- BGXML-11 docs.
- Finish BGXML-12.
- Run targeted and broader test commands.
- Sprint demo.

## Sprint Definition Of Done

The sprint is done only when:

- MISV 5.07 schema provenance is documented.
- `BG415A.xsd` compiles from repo/package resources.
- The BG415A field catalogue reflects both XSD and workbook requirements.
- A synthetic BATCH plus metadata fixture exists.
- Typed BG415A draft models exist.
- Existing BATCH declaration/export data maps into those models.
- Readiness returns `blocked`, `needs_review`, or `ready_for_draft_export`.
- Blocked exports cannot download XML.
- Needs-review exports require explicit acknowledgement.
- Generated XML is deterministic and locally XSD-valid for the fixture.
- Export output is explicitly unsigned and draft-only.
- No live MISV submission exists.
- No `ds:Signature` generation exists.
- No unit test calls live LLM, OCR, TARIC, MISV, SOAP, or external APIs.
- Docs explain scope, limitations, commands, and schema versus business
  validation.

## Out Of Scope For This Sprint

- Live MISV B2B submission.
- XML digital signing.
- SOAP/WSDL client implementation.
- Polling `getMessage`, `getMessageIDs`, or `BG906A`.
- Full current TARIC measure validation.
- Full workbook conditional-rule automation.
- Legal guarantee of customs acceptance.
- Duty/VAT/excise calculation completeness.
- H7/reduced postal datasets.
- Temporary storage declarations.
- Special procedures beyond the narrow synthetic profile unless explicitly
  required by the fixture.
- A polished full metadata wizard if a simple JSON/profile boundary is enough
  for the MVP.

## Follow-Up Backlog

Next sprint A - workbook rules and code lists:

- Parse more of `EO_Messages_5.07.xlsx`.
- Expand `Rules&Conditions` automation.
- Add document-code condition rules.
- Add supplementary-units decision support.
- Add preference/additional-procedure checks.
- Add current TARIC consultation strategy without freezing daily TARIC data.

Next sprint B - operator metadata workflow:

- Trader/importer/exporter/declarant reusable profiles.
- Customs office presets.
- Declaration template presets.
- UI form for BG415A metadata.
- Export history and reviewer approval trail.

Next sprint C - XML signing:

- XML canonicalization.
- Qualified certificate handling.
- `ds:Signature` generation.
- Signature validation with non-production fixtures.
- Secure key/certificate storage design.

Next sprint D - MISV B2B integration:

- SOAP client.
- `sendMessage`.
- message polling.
- `BG906A`/response parsing.
- MRN/status lifecycle.
- retry and idempotency.
- production secret/certificate handling.

## Bottom Line

With these revisions, the tickets are sound for the desired near-term state:

```text
Reviewed BATCH data + MISV metadata -> unsigned BG415A draft XML -> local XSD validation
```

They are intentionally not sufficient for:

```text
customs-accepted declaration -> signed MISV B2B submission -> MRN lifecycle
```

That separation is correct for this product. It preserves human review,
provenance, explicit uncertainty, and the existing batch/declaration
architecture while moving the XML work from "planned contract" to a real,
testable draft export path.
