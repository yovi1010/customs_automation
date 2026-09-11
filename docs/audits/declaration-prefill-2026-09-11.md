# Declaration prefill verification — 11 September 2026

The declaration now preserves available packet values when operator setup is incomplete. Workflow steps and the existing section/table presentation are unchanged.

## Changes

- Populate the shipment package total when every current item has a valid, integral package count. A partial total remains absent.
- Preserve explicit exporter/importer details independently of missing declarant or other party setup. Keep commercial buyer and seller roles separate; do not infer customs roles from them.
- Preserve profile identifier overrides. Fix the previous free-text identifier regex, which could turn ordinary company words into TINs. Only explicit labelled identifiers or standalone country-prefixed identifiers are recognized in free text.
- Include the known commercial invoice number as a shipment supporting-document reference. Stop converting arbitrary evidence filenames into N380 invoice numbers. Underlying line provenance remains intact.
- Normalize known country, mode and package text at the XML boundary. Unrecognized text remains unresolved. Pallet mapping follows [UN/CEFACT Recommendation 21](https://service.unece.org/trade/uncefact/vocabulary/rec21/).
- Expose 19 previously omitted XML leaf fields, including origin, dispatch, package count, delivery terms, party names and document references. Repeated document references are retained in display order.
- Show invoice date, source vehicle and available EUR valuation estimate as explicitly labelled review context. Invoice issue date is not written into document validity date. A source vehicle is not silently assigned an arrival/border transport role. Estimates are not exported as filing/statistical values.

## Files

- `src/customs_assistant/misv/bg415a/codes.py`
- `src/customs_assistant/misv/bg415a/job_adapter.py`
- `src/customs_assistant/misv/bg415a/mapper.py`
- `src/customs_assistant/misv/bg415a/wip_export.py`
- `src/customs_assistant/misv/bg415a/field_catalog.py`
- `app/pages/batch_flow/declaration.py`
- `app/pages/batch_flow/routes.py` — declaration renderer integration only for this change.
- `app/locales/en.json`, `app/locales/bg.json` — five context labels each.
- `tests/test_declaration_prefill.py`
- `tests/misv/test_bg415a_field_catalog.py` — intentional catalog snapshot update.

Existing unrelated working-tree changes were preserved. No branch, commit or push was made.

## Saved-session check

Read the requested session from SQLite using `mode=ro`, reconstructed its current reviewed packet, and called the same XML and declaration rendering functions used by the route.

- Earlier audit: 21 populated fields.
- Updated rendering: 59 displayed fields, 39 populated (36 XML-backed fields plus three context/estimate fields), nine required fields missing, 11 optional fields empty.
- Missing required setup: message sender/recipient identifiers, interchange/message references, LRN, declarant identifier and lodging office.
- No invented party TINs remain in this session's XML.
- Serialized job state before and after rendering is identical.

The remaining fields cannot be completed from currently reliable packet data. Classification, duty enrichment and filing readiness retain their existing review requirements. This change does not allocate an LRN, invent operator IDs, confirm a customs office, or retry external duty services.

## Tests and commands

All pytest commands below used `$env:CUSTOMS_USE_MOCK_LLM='true'`. Prefill tests additionally deny socket connections. Test fixtures are synthetic.

1. Reproduced missing package total with `KeyError` before the fix. Separately reproduced false company-name identifiers and missing structured invoice date before fixing them.
2. `.venv/Scripts/python.exe -m pytest tests/misv/ tests/test_declaration_prefill.py tests/test_batch_flow_draft_xml_export.py -q` — 203 passed before the final identifier/date refinements.
3. `.venv/Scripts/python.exe -m pytest tests/test_declaration_prefill.py tests/misv/test_bg415a_job_adapter.py tests/misv/test_bg415a_field_catalog.py tests/test_batch_flow_draft_xml_export.py -q` — 53 passed after identifier/date fixes.
4. `.venv/Scripts/python.exe -m pytest tests/test_declaration_prefill.py -q` — final 28 passed, including explicit profile EORI precedence and complete export validation against the bundled MISV XSD.
5. `.venv/Scripts/python.exe scripts/verify_document_triage.py` — 672 passed, two skipped. Includes differences, draft valuation, review persistence and workflow acceptance coverage with isolated storage.
6. `.venv/Scripts/python.exe -m ruff check src/customs_assistant/misv/bg415a/codes.py src/customs_assistant/misv/bg415a/job_adapter.py src/customs_assistant/misv/bg415a/mapper.py src/customs_assistant/misv/bg415a/wip_export.py src/customs_assistant/misv/bg415a/field_catalog.py app/pages/batch_flow/declaration.py tests/test_declaration_prefill.py` — passed.
7. `git diff --check` — passed; Git printed existing Windows line-ending notices.

Browser navigation was blocked by the browser tool in the preceding audit. Verification here used backend rendering and schema checks; it is not a visual browser inspection.

The local server was stopped during verification. Started `.venv/Scripts/python.exe -m app.main` in a hidden process with the normal runtime configuration and confirmed a listener on port 5001. Saved session data was not changed by the prefill verification.
