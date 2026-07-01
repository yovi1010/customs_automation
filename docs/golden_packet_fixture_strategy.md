# Golden Packet Fixture Strategy

## Purpose

Golden packet fixtures make the document-packet workflow repeatable without
committing customer documents or calling live OCR, LLM, TARIC, NTM, or customs
services. They should let a developer build and maintain 10 to 30 safe
evaluation packets that cover extraction, validation, line normalization,
tariff grouping, review blockers, and export expectations.

The fixtures are evidence for test behavior, not legal conclusions. Expected
classification, valuation, origin, TARIC, and NTM outputs must remain
reviewable, provenance-backed, and explicitly uncertain when evidence or
enrichment is missing.

## Scope And Non-Goals

Use this strategy for synthetic or approved anonymized packet fixtures under
`tests/fixtures/`. Prefer compact JSON, Python fixture builders, and small text
snippets that model OCR/layout output. Do not commit raw customer documents,
large binary PDFs, screenshots of real documents, provider payloads containing
business data, or fixture data copied from a customer packet without approval.

This strategy does not add OCR logic, product behavior, model prompts, external
API clients, or UI behavior. Those belong in implementation tickets that point
to a fixture and an expected test boundary.

## Fixture Organization

Use one directory per packet when a fixture needs more than one file:

```text
tests/fixtures/batch/<fixture_id>/
  README.md
  packet_manifest.json
  extracted_documents.json
  declaration_facts.json
  expected_packet_review.json
  expected_line_groups.json
  expected_export.json
```

Keep fixture IDs stable and descriptive:

```text
set_<number>_<short_goods_or_scenario>
packet_<risk>_<scenario>
```

Examples:

- `set_1_hostalen_hdpe`
- `packet_ready_invoice_packing_cmr`
- `packet_blocked_missing_primary_invoice`
- `packet_review_origin_conflict`
- `packet_review_low_ocr_quality`

Use lower-case ASCII, digits, and underscores. Do not put supplier names,
customer names, invoice numbers, addresses, or real trade references in paths,
IDs, or filenames.

## Packet Coverage Targets

A useful golden set should include these packet scenarios before broadening to
edge cases:

- Happy path: complete packet with one primary invoice, matching packing and
  transport data, clean OCR, and at least one expected tariff grouping.
- Review-required path: packet can proceed only after reviewer confirmation,
  such as missing optional support, low-confidence OCR, ambiguous origin
  evidence, or incomplete technical attributes.
- Blocked path: packet cannot proceed because a primary invoice is absent,
  line-item evidence is unusable, mandatory value/currency evidence is missing,
  or source documents conflict on material facts.
- Deterministic ordering path: upload/document order is shuffled but document
  labels, line IDs, issue IDs, and group IDs stay stable.
- Empty optional sections path: optional certificate, technical sheet, prior
  declaration, TARIC/NTM enrichment, or reviewer notes are absent and remain
  explicit `not_checked` or empty, not successful.
- Export path: expected packet review, line groups, validation issues, and audit
  references can be serialized without live services.

## Document Classes

Every packet manifest must label each logical document with one of these common
classes when present:

- `commercial_invoice`: seller/buyer, invoice number/date, currency, values,
  Incoterms, goods descriptions, quantities, weights, origin statements, and
  line items. Exactly one commercial invoice should be marked as primary when a
  packet has multiple invoice-like documents.
- `packing_list`: package counts, gross/net weights, pallets, marks, and line
  references that corroborate invoice goods but do not replace invoice value.
- `transport_document`: CMR, bill of lading, airway bill, delivery note, or
  other movement evidence. It may support route, consignor/consignee, shipment
  linkage, freight terms, and direct-transport evidence.
- `certificate_of_origin`: EUR.1, A.TR, statement on origin, non-preferential
  certificate, supplier declaration, or similar origin support. The fixture must
  state what the document proves and what it does not prove; for example A.TR is
  movement/free-circulation evidence, not product-origin proof by itself.
- `technical_sheet`: product specification, material composition, density,
  grade, model, function, use, dimensions, or other classification attributes.
- `prior_declaration`: previous customs declaration, broker worksheet, import
  record, export declaration, or historical filing support. Treat it as
  supporting evidence that still requires reviewer confirmation.

Use `other_support` only when a document is intentionally outside these classes.
If `other_support` affects expected behavior, document why in the fixture
README.

## Required Labels

Each packet manifest should carry enough labels for extraction, validation, and
review tests to run without guessing.

Packet-level labels:

- `fixture_id`: stable ID matching the directory name.
- `fixture_version`: monotonic date or semantic version, such as `2026-06-27`
  or `v1`.
- `scenario_class`: `ready`, `needs_review`, `blocked`, or `not_checked`.
- `trade_flow`: `import`, `export`, `transit`, or `unknown`.
- `review_focus`: short list such as `["primary_invoice", "line_grouping"]`.
- `source_safety`: `synthetic` or `approved_anonymized`.
- `expected_blockers`: stable blocker IDs that should prevent filing or export
  finalization.

Document-level labels:

- `document_id`: stable within the packet, such as `doc_invoice_001`.
- `document_type`: one of the document classes above.
- `page_range`: inclusive page range in the source packet, for example
  `[1, 2]`. Use logical page numbers from the synthetic packet or OCR fixture.
- `primary_invoice`: boolean. Exactly one document may be `true`; use `false`
  for all non-invoice documents.
- `language`: ISO-like label such as `en`, `bg`, `tr`, `de`, or `unknown`.
- `ocr_quality`: one of the OCR labels below.
- `extracted_fields`: canonical field labels and expected values where known.
- `line_items`: line labels when the document contains goods rows.
- `origin_evidence`: origin-evidence labels when the document contains an
  origin statement, certificate, exporter authorization, or country claim.
- `expected_issues`: validation issue IDs tied to that document.

Field-level labels:

- `field_key`: stable canonical key, such as `invoice_number`,
  `invoice_date`, `seller_name`, `buyer_name`, `currency`, `incoterm`,
  `country_of_origin`, `net_weight`, `gross_weight`, or `total_invoice_value`.
- `value`: synthetic or anonymized expected value.
- `source_document_id`: document that supports the value.
- `source_pages`: list of pages where the value appears.
- `confidence_label`: `high`, `medium`, `low`, or `not_checked`.
- `review_status`: `accepted`, `needs_review`, `blocked`, or `not_checked`.
- `evidence_snippet`: short safe excerpt when useful. Do not include real
  company names, addresses, bank details, phone numbers, email addresses, or
  commercially sensitive amounts from real packets.

Line-item labels:

- `line_id`: stable ID such as `line_001`.
- `source_document_id` and `source_pages`.
- `description`.
- `quantity`, `quantity_unit`, `net_weight`, `gross_weight`.
- `unit_value`, `line_value`, and `currency` when known.
- `country_of_origin` when supported by the packet.
- `manufacturer_part_number`, `article_number`, or `model` when synthetic and
  useful for matching.
- `candidate_tariff_codes`: expected CN/TARIC candidates where available.
- `group_key_inputs`: normalized fields used to group the line by tariff
  candidate, such as normalized description, material, function, candidate code,
  and origin.
- `expected_group_id`: stable expected group ID.
- `expected_review_status`: `ready`, `needs_review`, `blocked`, or
  `not_checked`.

Origin-evidence labels:

- `origin_claim_type`: `preferential`, `non_preferential`, `customs_union`,
  `statement_on_origin`, `supplier_declaration`, or `unknown`.
- `claimed_country`: ISO country code or `unknown`.
- `evidence_document_id` and `source_pages`.
- `proof_status`: `valid_on_face`, `needs_review`, `blocked`, or
  `not_checked`.
- `limitations`: short list of caveats, such as `atr_not_origin_proof`,
  `missing_statement_text`, `expired_certificate`, or `country_conflict`.

Blocker labels:

- `blocker_id`: stable ID such as `missing_primary_invoice`,
  `invoice_value_missing`, `line_items_unreadable`, `origin_conflict`,
  `classification_attributes_missing`, or `taric_enrichment_not_checked`.
- `severity`: `warning`, `needs_review`, or `blocking`.
- `field_keys`: affected canonical fields.
- `document_refs`: document/page references.
- `suggested_reviewer_action`: explicit action, such as `select_primary_invoice`
  or `confirm_origin_claim`.

## OCR Quality Labels

Use deterministic OCR quality labels even when no live OCR is run:

- `clean`: text and tables are readable enough for automated extraction.
- `minor_noise`: small OCR/layout issues exist, but expected fields and rows are
  recoverable without blocking review.
- `table_fragmented`: table cells, columns, or multi-line rows are split and
  require line-item reconciliation tests.
- `low_confidence`: key fields or rows require reviewer verification before the
  packet can proceed.
- `unreadable`: required text or line items cannot be safely extracted; expected
  packet status should be `blocked`.
- `not_checked`: OCR quality was not evaluated and must not be treated as
  successful.

Fixtures should include per-document OCR quality and, when relevant, page-level
quality notes so validation can surface the right review issue.

## Primary Invoice Rules

Every packet with invoice-like documents must define primary invoice
expectations:

- Exactly one final/commercial invoice should have `primary_invoice: true`.
- Pro forma invoices, credit notes, duplicate invoices, and prior declarations
  must have `primary_invoice: false` unless the scenario is explicitly testing a
  blocker for missing or ambiguous primary invoice selection.
- If no primary invoice is available, expected packet status should be
  `blocked` with `missing_primary_invoice` or `ambiguous_primary_invoice`.
- If invoice and support documents conflict, preserve both facts and add a
  conflict issue instead of silently selecting one.

## Expected Validation Issues

Expected validation issues should be listed as stable IDs, not only prose. Each
issue should include:

- `issue_id`.
- `severity`: `info`, `warning`, `needs_review`, or `blocking`.
- `status`: `ready`, `needs_review`, `blocked`, or `not_checked`.
- `field_keys`.
- `document_refs` with page numbers.
- Safe `evidence_snippet` when useful.
- `suggested_reviewer_action`.
- `expected_export_visibility`: whether the issue should appear in review
  summary, audit export, Excel export, or all of them.

Common expected issues include missing required documents, missing invoice value
or currency, inconsistent weights, conflicting origin evidence, low OCR quality,
unreadable line items, missing technical classification attributes, no primary
invoice, ambiguous invoice selection, and not-checked TARIC/NTM enrichment.

## Expected Tariff Outputs

When a fixture has enough evidence for tariff grouping or classification tests,
record expected tariff outputs separately from raw extracted facts:

- `candidate_tariff_codes`: one or more CN/TARIC candidates with source
  evidence and confidence label.
- `expected_group_id`: deterministic group ID for each normalized declaration
  line.
- `member_line_ids`: ordered list of line IDs in the group.
- `selected_code`: only when the fixture intentionally asserts a reviewed or
  expected classification outcome.
- `rejected_codes`: alternatives that must not win, with evidence-backed
  reasons.
- `taric_status`: `ready`, `needs_review`, `blocked`, or `not_checked`.
- `ntm_status`: `ready`, `needs_review`, `blocked`, or `not_checked`.
- `reviewer_questions`: missing attributes or checks the reviewer must answer.

If tariff or NTM enrichment is unavailable, set the expected status to
`not_checked`, `needs_review`, or `blocked`; never encode missing enrichment as
success.

## Privacy And Data Handling

Sensitive business data must not be committed. This includes raw customer
documents, supplier or customer names, addresses, personal names, email
addresses, phone numbers, bank details, invoice numbers, transport references,
commercial prices from real transactions, account identifiers, API keys, access
tokens, and raw provider payloads containing any of those values.

Preferred fixture sources:

- Fully synthetic packets written for the test scenario.
- Sanitized OCR snippets with synthetic parties, references, and values.
- Approved anonymized derivatives where all sensitive fields have been replaced
  and the transformation has been reviewed.

Do not rely on "publicly available" or "already redacted by OCR" as approval.
If a value came from a real packet, it must be changed or explicitly approved
through the anonymized fixture process.

## Anonymized Fixture Approval

An approved anonymized fixture must include a short approval note in its
README.md or manifest:

- `source_category`: high-level source type, not a customer name.
- `anonymization_summary`: fields replaced, generalized, rounded, removed, or
  synthesized.
- `residual_risk`: why the remaining content is safe to commit.
- `approved_by`: role or team, not necessarily a personal name.
- `approval_date`.
- `allowed_scope`: tests or docs where the fixture may be used.

Anonymization requirements:

- Replace parties with neutral names such as `Synthetic Seller Ltd` and
  `Synthetic Importer Ltd`.
- Replace addresses with fictional addresses or country-only labels.
- Replace invoice, transport, container, registration, and declaration numbers
  with synthetic IDs.
- Round or synthesize commercial values unless the values are already
  artificial.
- Keep only the minimum safe evidence snippets needed for the expected behavior.
- Remove raw document images, page screenshots, signatures, stamps, QR codes,
  barcodes, and bank/payment details.

## Fixture Redaction Guard

Committed fixture paths under `tests/fixtures/` are scanned by
`tests/test_fixture_data_safety.py`. The guard is intentionally conservative:
it blocks raw document-like file types (`.pdf`, `.png`, `.jpg`, `.jpeg`,
`.tif`, `.tiff`, `.xlsx`), files with a PDF signature, overly large fixture
files, and high-confidence sensitive text patterns such as email addresses,
phone-like values, IBANs, SWIFT/IBAN/bank-account labels, and routing or sort
code labels.

Keep private or not-yet-redacted packets outside git. The repository ignores
these local workspaces:

```text
tests/fixtures/private_packets/
tests/fixtures/**/private_packets/
tests/fixtures/**/local_private/
tests/fixtures/**/raw_documents/
```

Use those paths only for local raw or approved-anonymization work. Do not
force-add files from those directories. If a test needs a binary-looking asset
or a fixture above the size threshold, add a narrow path allowlist in the guard
test and document why the file is synthetic and safe.

Before committing any packet fixture:

1. Replace parties with neutral synthetic names such as `Synthetic Seller Ltd`
   and `Synthetic Importer Ltd`.
2. Replace addresses with fictional addresses or country-only labels.
3. Replace invoice, transport, container, registration, declaration, and
   payment references with synthetic IDs.
4. Remove email addresses, phone numbers, bank details, signatures, stamps, QR
   codes, barcodes, screenshots, and raw document images.
5. Round, generalize, or synthesize commercial values unless they were created
   solely for the fixture.
6. Keep short safe snippets only when a test needs provenance; avoid pasting
   full OCR text from real documents.
7. Run
   `CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/test_fixture_data_safety.py -q`
   before handing off fixture changes.

## Golden Update Process

Use this process when adding or changing a golden packet fixture:

1. Create or update the packet directory and README with the scenario, safety
   source, expected behavior, and known non-goals.
2. Add or update the manifest labels before adding test assertions.
3. Add expected validation issues, line groups, tariff outputs, and export
   fields only for behavior the ticket is intended to cover.
4. Run the narrow targeted test that consumes the fixture. Docs-only changes
   should run markdown tooling only when the repository already configures it.
5. Review the diff for sensitive data, raw provider payloads, large binaries,
   unstable IDs, and unrelated behavior changes.
6. If expected outputs changed because product behavior changed, explain the
   reason in the ticket or PR body. Do not silently bless a regression by
   updating golden expectations.
7. Keep old fixture IDs stable. If a scenario meaningfully changes, create a new
   fixture version or new fixture ID instead of rewriting history.

Golden expectation updates should be reviewed with the same care as product code
because they define the behavior future tickets will protect.

## Document AI Regression Command

Use this CI-safe local command before merging document-packet fixture,
diff-harness, or quality-metric changes:

```bash
python tools/run_document_ai_regression.py
```

The command defaults the pytest subprocess to `CUSTOMS_USE_MOCK_LLM=true`,
runs the synthetic packet contract, private packet regression, quality metrics,
and packet diff tests, and prints a concise quality report from saved packet
outputs. It exits non-zero for synthetic fixture regressions. Private packet
tests are skipped unless a local anonymized fixture root is explicitly supplied.

To run the four local real/anonymized packet contracts, keep the raw documents
out of git and point the command at a private root containing one
`packet_contract.json` plus a saved pipeline-output JSON per packet:

```bash
python tools/run_document_ai_regression.py --private-fixture-root tests/fixtures/private_packets
```

Each private packet directory should include one saved output named
`pipeline_output.json`, `actual_pipeline_output.json`,
`saved_pipeline_output.json`, or `actual_packet_output.json`. When the private
root is configured, private fixture regressions are part of the gate and
failures identify the packet plus the document, field, line, or issue that
changed. The command uses saved JSON snapshots only; it must not call live OCR,
LLM, TARIC, NTM, or other external services.

## Manual QA Checklist For Fixture Authors

Before a fixture is accepted, a developer should be able to answer yes to each
question:

- Can I identify every logical document type and page range without opening a
  real customer PDF?
- Is the primary invoice explicit, or is the expected blocker explicit?
- Are expected extracted fields, line items, origin evidence, blockers, and OCR
  quality labels present?
- Are issue IDs, field keys, document/page references, reviewer actions, group
  IDs, and member line IDs stable?
- Are expected tariff outputs present where evidence supports them, and
  `not_checked` where enrichment has not run?
- Does the fixture cover one of the target packet scenarios: ready,
  needs-review, blocked, deterministic ordering, empty optional sections, or
  export?
- Has all sensitive business data been synthesized or approved as anonymized?
- Can a future developer create another packet by copying this shape without
  guessing about labels or update rules?
