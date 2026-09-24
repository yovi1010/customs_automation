"""Build BG415A export inputs from BATCH job state."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from pydantic import ValidationError

from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.document_intelligence import DocumentType
from customs_assistant.batch.document_intelligence.models import DocumentBundle
from customs_assistant.batch.document_intelligence.review_state import project_reviewed_packet
from customs_assistant.misv.bg415a.codes import bg415a_country_code, bg415a_transport_mode
from customs_assistant.misv.bg415a.export_state import (
    Bg415AExportJobState,
    Bg415AFieldSourceRecord,
    Bg415AProcedureTemplate,
    Bg415AProfileParty,
    Bg415AWorkspaceProfile,
    default_bg415a_export_job_state,
)
from customs_assistant.misv.bg415a.field_catalog import (
    BG415A_FIELD_CATALOG_ID,
    MISV_SCHEMA_VERSION,
)
from customs_assistant.misv.bg415a.mapper import (
    Bg415ADocumentMapping,
    Bg415AMappingContext,
    Bg415AProcedureMapping,
)
from customs_assistant.misv.bg415a.models import (
    Bg415ADeliveryTerms,
    Bg415ADocumentGroupType,
    Bg415AParties,
    Bg415AParty,
    Bg415APartyRole,
    Bg415ATransport,
)

_IDENTIFIER_RE = re.compile(
    r"\b(?:EORI|TIN|VAT|UIC|ЕИК|ДДС)\b\s*[:#-]?\s*([A-Z0-9]{6,17})\b",
    re.IGNORECASE,
)


def bg415a_export_state_for_job(job: object) -> Bg415AExportJobState:
    """Return existing BG415A setup state or a generated default state."""

    existing = getattr(job, "bg415a_export_state", None)
    if isinstance(existing, Bg415AExportJobState):
        return existing
    if isinstance(existing, Mapping):
        return Bg415AExportJobState.model_validate(existing)
    return default_bg415a_export_job_state(str(getattr(job, "job_id", "job")))


def effective_document_bundle_for_job(job: object) -> DocumentBundle | None:
    """Return the reviewed packet projection without changing source artifacts.

    BG415A header/context fields must use the same reviewed packet facts that
    the decision pipeline receives.  The returned bundle is always a copy when
    a current review snapshot exists; the source bundle on ``job`` is retained
    for provenance and later review.
    """

    bundle = getattr(job, "document_bundle", None)
    if not isinstance(bundle, DocumentBundle):
        return None
    ledger = getattr(job, "packet_snapshot_ledger", None)
    snapshots = getattr(ledger, "snapshots", ()) if ledger is not None else ()
    if not snapshots:
        return bundle
    snapshot = getattr(ledger, "current_snapshot", None)
    if snapshot is None:
        return bundle
    return project_reviewed_packet(bundle, snapshot)


def build_bg415a_metadata_profile_payload_for_job(
    job: object,
    *,
    generated_at: datetime | None = None,
    lines: Sequence[NormalizedDeclarationLine] | None = None,
) -> Mapping[str, object] | None:
    """Build a complete BG415A metadata profile payload when setup is sufficient."""

    state = bg415a_export_state_for_job(job)
    profile = state.reviewer_profile
    bundle = effective_document_bundle_for_job(job)
    generated = generated_at or datetime.now(UTC)
    declarant_tin = _party_identifier(profile.declarant, _document_party_fact(bundle, "declarant"))
    lrn = state.lrn
    message_id = state.message_id
    if not lrn or not message_id:
        return None
    invoice_currency = _invoice_currency(job, state, bundle=bundle, lines=lines)
    lodging_office_code = state.lodging_office_code or profile.lodging_office_code
    importer_tin = _party_identifier(profile.importer, _document_party_fact(bundle, "importer"))
    exporter_tin = _party_identifier(profile.exporter, _document_party_fact(bundle, "exporter"))

    payload: dict[str, object] = {
        "message": {
            "message_type": "BG415A",
            "schema_version": "MISV_5_07",
            "profile": "BG415A_STANDARD_IMPORT_DRAFT",
            "declaration_profile": "standard_import_h1_draft",
            "mode": "local_draft_only",
            "submission_status": "not_submittable",
        },
        "catalog": {
            "catalog_id": BG415A_FIELD_CATALOG_ID,
            "schema_profile": f"MISV {MISV_SCHEMA_VERSION}",
            "root_element": "BG415A",
        },
        "message_header": {
            "sender": profile.sender,
            "sender_code": profile.sender_code,
            "recipient": profile.recipient,
            "recipient_code": profile.recipient_code,
            "preparation_date_and_time": generated.isoformat(),
            "interchange_control_reference": message_id,
            "message_id": message_id,
            "message_type": "BG415A",
            "test_indicator": profile.test_indicator,
            "source_references": [
                "bg415a_export_state:message_header",
                *profile.source_references,
            ],
        },
        "declaration_metadata": {
            "declaration_code": state.procedure_template.declaration_code,
            "lrn": lrn,
            "declaration_type": state.procedure_template.declaration_type,
            "additional_declaration_type": (
                state.procedure_template.additional_declaration_type
            ),
            "lodging_office_code": lodging_office_code,
            "invoice_currency": invoice_currency,
            "standard_import_note": "Local BG415A draft generated from BATCH review state.",
            "source_references": [
                "bg415a_export_state:declaration_metadata",
                *_document_fact_sources(bundle, "currencies.transaction_currency"),
            ],
        },
        "party_metadata": {
            "declarant_tin": declarant_tin,
            "importer_tin": importer_tin,
            "exporter_tin": exporter_tin,
            "source_references": ["bg415a_export_state:party_metadata"],
        },
        "draft_scope": {
            "xml_signature": "out_of_scope",
            "authorization_request_8f": "deferred",
            "guarantee": "not_checked",
            "taric_enrichment": "not_checked",
            "ntm_enrichment": "not_checked",
            "live_submission": "not_allowed",
        },
        "source_references": [
            "bg415a_export_state:batch_job",
            *state.source_references,
        ],
    }
    if _metadata_payload_has_required_fields(payload):
        return payload
    return None


def build_bg415a_mapping_context_for_job(
    job: object,
    *,
    lines: Sequence[NormalizedDeclarationLine] | None = None,
) -> Bg415AMappingContext:
    """Build supplemental BG415A mapper context from BATCH job state."""

    state = bg415a_export_state_for_job(job)
    profile = state.reviewer_profile
    effective_bundle = effective_document_bundle_for_job(job)
    current_lines = list(lines) if lines is not None else _job_lines(job)
    return Bg415AMappingContext(
        shipment_id=_shipment_id(job),
        lodging_office_country=(
            state.lodging_office_country
            or profile.lodging_office_country
            or _fact_text(_document_fact(effective_bundle, "countries.destination_country"))
        ),
        parties=_parties(effective_bundle, profile),
        default_procedure=_procedure_mapping(state.procedure_template),
        procedure_by_line=_line_procedure_mappings(current_lines, state.line_procedure_overrides),
        document_groups=tuple(_document_groups(effective_bundle, current_lines)),
        delivery_terms=_delivery_terms(effective_bundle, state),
        transport=_transport(effective_bundle, state),
        country_of_dispatch=_country_of_dispatch(effective_bundle),
        warnings=(),
        source_references=tuple(
            filter(
                None,
                (
                    "bg415a_mapping_context:batch_job",
                    *_review_only_customs_document_sources(effective_bundle),
                ),
            )
        ),
    )


def build_bg415a_field_source_records(job: object) -> dict[str, Bg415AFieldSourceRecord]:
    """Return source records for key BG415A setup fields."""

    state = bg415a_export_state_for_job(job)
    profile = state.reviewer_profile
    bundle = effective_document_bundle_for_job(job)
    records: dict[str, Bg415AFieldSourceRecord] = {}

    _add_record(records, "BG415A/Sender", "profile", profile.sender, profile.source_references)
    _add_record(records, "BG415A/SenderCode", "profile", profile.sender_code, profile.source_references)
    _add_record(records, "BG415A/Recipient", "profile", profile.recipient, profile.source_references)
    _add_record(
        records,
        "BG415A/RecipientCode",
        "profile",
        profile.recipient_code,
        profile.source_references,
    )
    _add_record(
        records,
        "BG415A/DECHEA/Lrn",
        "reviewer_input" if state.lrn else "not_checked",
        state.lrn,
        ("bg415a_export_state:lrn",),
    )
    for path in ("BG415A/IntConRef", "BG415A/MessageId"):
        _add_record(
            records,
            path,
            "reviewer_input" if state.message_id else "not_checked",
            state.message_id,
            ("bg415a_export_state:message_id",),
        )
    _add_record(
        records,
        "BG415A/DECHEA/InvoiceCurrency",
        "reviewer_input" if state.invoice_currency else "document",
        _invoice_currency(job, state, bundle=bundle, lines=_job_lines(job)),
        _document_fact_sources(bundle, "currencies.transaction_currency"),
    )
    _add_record(
        records,
        "BG415A/CUSDEC/LODGINGOFFICE/CustOfficeCode",
        "reviewer_input" if state.lodging_office_code else "profile",
        state.lodging_office_code or profile.lodging_office_code,
        profile.source_references,
    )
    _add_record(
        records,
        "BG415A/CUSDEC/DECLARANT/TIN",
        "profile",
        _party_identifier(profile.declarant, _document_party_fact(bundle, "declarant")),
        profile.declarant.source_references,
    )
    _add_record(
        records,
        "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/TIN",
        "profile",
        _party_identifier(profile.importer, _document_party_fact(bundle, "importer")),
        profile.importer.source_references,
    )
    _add_record(
        records,
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure",
        "procedure_template",
        state.procedure_template.requested_procedure,
        state.procedure_template.source_references,
    )
    partial = build_bg415a_party_profiles_for_job(job)
    for role, prefix in (
        ("exporter", "EXPORTER"), ("importer", "GOODSSHIPMENT/IMPORTER"),
        ("buyer", "GOODSSHIPMENT/BUYER"), ("seller", "GOODSSHIPMENT/SELLER"),
    ):
        party = partial[role]
        configured = getattr(profile, role, Bg415AProfileParty())
        for leaf, value, configured_value in (
            ("Name", party.name, configured.name),
            ("TIN", party.tin or party.eori, configured.tin or configured.eori),
        ):
            _add_record(records, f"BG415A/CUSDEC/{prefix}/{leaf}",
                        "profile" if configured_value else "document", value, party.source_references)
    # The form and downloaded draft share these evidence records, including
    # packets that have not entered the approved calculation stage.
    for path, fact_path in (
        ("BG415A/DECHEA/TotalAmountInvoiced", "invoice.total_amount"),
        ("BG415A/DECHEA/TotalGrossMassKg", "packages.gross_weight"),
        ("BG415A/DECHEA/TotalPackages", "packages.package_count"),
        ("BG415A/CUSDEC/GOODSSHIPMENT/DeliveryTerms/incotermCode", "incoterms.incoterm"),
        ("BG415A/CUSDEC/GOODSSHIPMENT/DeliveryTerms/location", "incoterms.named_place"),
        ("BG415A/CUSDEC/GOODSSHIPMENT/DeliveryTerms/country", "countries.destination_country"),
        ("BG415A/CUSDEC/GOODSSHIPMENT/CONSIGNMENT/InlandModeOfTransport", "transport.mode"),
        ("BG415A/CUSDEC/GOODSSHIPMENT/CONSIGNMENT/TransportDocument/referenceNumber", "reference_numbers.transport_reference"),
        ("BG415A/CUSDEC/GOODSSHIPMENT/SupportingDocument/referenceNumber", "reference_numbers.invoice_number"),
    ):
        _add_record(records, path, "document", None, _document_fact_sources(bundle, fact_path))
    from customs_assistant.misv.bg415a.wip_export import current_draft_xml_lines

    for number, line in enumerate(current_draft_xml_lines(job), 1):
        prefix = f"BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM[{number}]"
        for suffix, fields, total in (
            ("Commodity/descriptionOfGoods", {"description", "goods.description", "line.description"}, None),
            ("Commodity/GOODSMEASURE/NetMassKg", {"net_mass", "goods.net_mass", "goods.net_weight", "package.net_weight"}, None),
            ("Commodity/GOODSMEASURE/GrossMassKg", {"gross_mass", "goods.gross_mass", "goods.gross_weight", "package.gross_weight"}, "TotalGrossMassKg"),
            ("PACKAGING/NumberOfPackages", {"package_count", "goods.package_count", "package.package_count"}, "TotalPackages"),
            ("", {"goods.value", "goods.line_value", "invoice_value", "value", "line_value"}, "TotalAmountInvoiced"),
            ("ORIGIN/CountryOfOrigin", {"origin_country", "country.origin_country", "origin.claimed_origin", "goods.origin_country"}, None),
        ):
            refs = tuple(dict.fromkeys(
                f"{ref.source_document}" + (f"#pages={ref.page_number}" if ref.page_number and "#pages=" not in ref.source_document else "") + f"#{ref.field_path}"
                for ref in line.document_references if ref.source_document and ref.field_path in fields))
            if suffix:
                _add_record(records, f"{prefix}/{suffix}", "document", None, refs)
            if total and refs:
                path = f"BG415A/DECHEA/{total}"
                records[path] = records[path].model_copy(update={"source_references": tuple(dict.fromkeys((*records[path].source_references, *refs)))})
    return records


def _metadata_payload_has_required_fields(payload: Mapping[str, object]) -> bool:
    header = _mapping(payload.get("message_header"))
    declaration = _mapping(payload.get("declaration_metadata"))
    party = _mapping(payload.get("party_metadata"))
    required = (
        header.get("sender"),
        header.get("sender_code"),
        header.get("recipient"),
        header.get("recipient_code"),
        declaration.get("declaration_code"),
        declaration.get("lrn"),
        declaration.get("declaration_type"),
        declaration.get("additional_declaration_type"),
        declaration.get("lodging_office_code"),
        declaration.get("invoice_currency"),
        party.get("declarant_tin"),
        party.get("importer_tin"),
    )
    return all(_clean_text(value) for value in required)


def _procedure_mapping(template: Bg415AProcedureTemplate) -> Bg415AProcedureMapping:
    return Bg415AProcedureMapping(
        requested_procedure=template.requested_procedure,
        previous_procedure=template.previous_procedure,
        additional_procedures=template.additional_procedures,
        source_references=template.source_references,
    )


def _line_procedure_mappings(
    lines: Sequence[NormalizedDeclarationLine],
    overrides: Mapping[str, Bg415AProcedureTemplate],
) -> dict[str, Bg415AProcedureMapping]:
    mappings: dict[str, Bg415AProcedureMapping] = {}
    for line in lines:
        override = overrides.get(line.line_id)
        if override is not None:
            mappings[line.line_id] = _procedure_mapping(override)
    return mappings


def build_bg415a_party_profiles_for_job(job: object) -> dict[str, Bg415AProfileParty]:
    """Preserve each explicit party role independently in incomplete drafts.

    Commercial buyer/seller roles do not imply customs importer/exporter roles.
    Reviewer profile values take precedence over document evidence.
    """
    bundle = effective_document_bundle_for_job(job)
    profile = bg415a_export_state_for_job(job).reviewer_profile
    result: dict[str, Bg415AProfileParty] = {}
    for role in ("declarant", "importer", "exporter", "representative", "buyer", "seller"):
        fact_party = _party_profile_from_fact(_document_party_fact(bundle, role))
        configured = getattr(profile, role, Bg415AProfileParty())
        result[role] = Bg415AProfileParty(
            name=configured.name or fact_party.name,
            tin=configured.tin or (None if configured.eori else fact_party.tin),
            eori=configured.eori or fact_party.eori,
            country=configured.country or fact_party.country,
            address=configured.address or fact_party.address,
            source_references=(*configured.source_references, *fact_party.source_references),
        )
    return result


def _parties(bundle: DocumentBundle | None, profile: Bg415AWorkspaceProfile) -> Bg415AParties | None:
    parties = {
        "declarant": _party(Bg415APartyRole.DECLARANT, profile.declarant, _document_party_fact(bundle, "declarant")),
        "importer": _party(Bg415APartyRole.IMPORTER, profile.importer, _document_party_fact(bundle, "importer")),
        "exporter": _party(
            Bg415APartyRole.EXPORTER,
            profile.exporter,
            _document_party_fact(bundle, "exporter"),
        ),
        "representative": _party(
            Bg415APartyRole.REPRESENTATIVE,
            profile.representative,
            _document_party_fact(bundle, "representative"),
        ),
    }
    if parties["declarant"] is None or parties["importer"] is None or parties["exporter"] is None:
        return None
    try:
        return Bg415AParties(
            declarant=parties["declarant"],
            importer=parties["importer"],
            exporter=parties["exporter"],
            representative=parties["representative"],
            source_references=("bg415a_mapping_context:parties",),
        )
    except ValidationError:
        return None


def _party(
    role: Bg415APartyRole,
    profile_party: Bg415AProfileParty,
    fact: object | None,
) -> Bg415AParty | None:
    profile_from_fact = _party_profile_from_fact(fact)
    name = profile_party.name or profile_from_fact.name
    tin = profile_party.tin or (None if profile_party.eori else profile_from_fact.tin)
    eori = profile_party.eori or profile_from_fact.eori
    country = profile_party.country or profile_from_fact.country
    address = profile_party.address or profile_from_fact.address
    if not any((name, tin, eori)):
        return None
    return Bg415AParty(
        role=role,
        name=name,
        tin=tin,
        eori=eori,
        country=country,
        address=address,
        source_references=(
            *profile_party.source_references,
            *_fact_sources(fact),
        ),
    )


def _party_identifier(profile_party: Bg415AProfileParty, fact: object | None) -> str | None:
    profile_from_fact = _party_profile_from_fact(fact)
    return profile_party.tin or profile_party.eori or profile_from_fact.tin or profile_from_fact.eori


def _party_profile_from_fact(fact: object | None) -> Bg415AProfileParty:
    value = getattr(fact, "value", None)
    if isinstance(value, Mapping):
        identifier = _clean_text(
            value.get("identifier")
            or value.get("tin")
            or value.get("eori")
            or value.get("vat")
            or value.get("vat_number")
        )
        return Bg415AProfileParty(
            name=_clean_text(value.get("name") or value.get("party_name")),
            tin=identifier,
            country=_clean_text(value.get("country") or value.get("country_code")),
            address=_clean_text(value.get("address")),
            source_references=_fact_sources(fact),
        )
    text = _fact_text(fact)
    identifier = _identifier_from_text(text)
    return Bg415AProfileParty(
        name=text if text and text.upper() != identifier else None,
        tin=identifier,
        source_references=_fact_sources(fact),
    )


def _delivery_terms(bundle: DocumentBundle | None, state: Bg415AExportJobState) -> Bg415ADeliveryTerms | None:
    incoterm = state.delivery_incoterm or _fact_text(_document_fact(bundle, "incoterms.incoterm"))
    if not incoterm:
        return None
    return Bg415ADeliveryTerms(
        incoterm=incoterm,
        place=state.delivery_place or _fact_text(_document_fact(bundle, "incoterms.named_place")),
        country=bg415a_country_code(state.delivery_country or _fact_text(_document_fact(bundle, "countries.destination_country"))),
        source_references=(
            "bg415a_mapping_context:delivery_terms",
            *_document_fact_sources(bundle, "incoterms.incoterm"),
        ),
    )


def _transport(bundle: DocumentBundle | None, state: Bg415AExportJobState) -> Bg415ATransport | None:
    reference = state.transport_reference or _fact_text(
        _document_fact(bundle, "reference_numbers.transport_reference")
    )
    mode = bg415a_transport_mode(state.transport_mode or _fact_text(_document_fact(bundle, "transport.mode")))
    if not reference and not mode:
        return None
    return Bg415ATransport(
        mode=mode,
        reference=reference,
        document_refs=tuple(_transport_document_refs(bundle)),
        source_references=("bg415a_mapping_context:transport",),
    )


def _document_groups(
    bundle: DocumentBundle | None,
    lines: Sequence[NormalizedDeclarationLine],
) -> list[Bg415ADocumentMapping]:
    groups: list[Bg415ADocumentMapping] = []
    invoice_reference = _fact_text(_document_fact(bundle, "reference_numbers.invoice_number"))
    transport_reference = _fact_text(_document_fact(bundle, "reference_numbers.transport_reference"))
    if invoice_reference:
        groups.append(
            Bg415ADocumentMapping(
                group_type=Bg415ADocumentGroupType.SUPPORTING_DOCUMENT,
                type_code="N380",
                reference=invoice_reference,
                document_id=_document_id_for_type(bundle, DocumentType.COMMERCIAL_INVOICE),
                source_references=_document_fact_sources(bundle, "reference_numbers.invoice_number"),
            )
        )
    if transport_reference:
        groups.append(
            Bg415ADocumentMapping(
                group_type=Bg415ADocumentGroupType.TRANSPORT_DOCUMENT,
                type_code="N730",
                reference=transport_reference,
                document_id=_document_id_for_transport(bundle),
                source_references=_document_fact_sources(bundle, "reference_numbers.transport_reference"),
            )
        )
    # Line document_references identify evidence files, not legal document
    # numbers. Keep that provenance on the lines; never invent N380 invoices
    # from arbitrary source filenames (packing lists, certificates, etc.).
    return _dedupe_document_groups(groups)


def _dedupe_document_groups(
    groups: Sequence[Bg415ADocumentMapping],
) -> list[Bg415ADocumentMapping]:
    deduped: list[Bg415ADocumentMapping] = []
    seen: set[tuple[str, str, str, str | None]] = set()
    for group in groups:
        key = (group.group_type.value, group.type_code, group.reference, group.line_id)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(group)
    return deduped


def _invoice_currency(
    job: object,
    state: Bg415AExportJobState,
    *,
    bundle: DocumentBundle | None,
    lines: Sequence[NormalizedDeclarationLine] | None = None,
) -> str | None:
    if state.invoice_currency:
        return state.invoice_currency
    fact_value = _fact_text(_document_fact(bundle, "currencies.transaction_currency"))
    if fact_value:
        return fact_value.upper()
    for line in lines if lines is not None else _job_lines(job):
        if line.currency:
            return line.currency.upper()
    return None


def _country_of_dispatch(bundle: DocumentBundle | None) -> str | None:
    """Return extracted ISO-2 dispatch when the packet recorded one."""

    if bundle is None:
        return None
    from customs_assistant.batch.decision_pipeline import duty_lookup_context

    dispatch_country, _proofs = duty_lookup_context(bundle=bundle)
    return dispatch_country


def _document_fact(bundle: DocumentBundle | None, path: str) -> object | None:
    facts = getattr(bundle, "declaration_facts", None)
    current: object | None = facts
    for part in path.split("."):
        current = getattr(current, part, None)
        if current is None:
            return None
    return current


def _document_party_fact(bundle: DocumentBundle | None, role: str) -> object | None:
    return _document_fact(bundle, f"parties.{role}")


def _document_fact_sources(bundle: DocumentBundle | None, path: str) -> tuple[str, ...]:
    return _fact_sources(_document_fact(bundle, path))


def _fact_sources(fact: object | None) -> tuple[str, ...]:
    anchors = getattr(fact, "anchors", None) or []
    sources: list[str] = []
    for anchor in anchors:
        source_document = _clean_text(getattr(anchor, "source_document", None))
        field_path = _clean_text(getattr(anchor, "field_path", None))
        if source_document and field_path:
            sources.append(f"{source_document}#{field_path}")
        elif source_document:
            sources.append(source_document)
    return tuple(dict.fromkeys(sources))


def _fact_text(fact: object | None) -> str | None:
    value = getattr(fact, "value", None)
    if value is None:
        return None
    if isinstance(value, Mapping):
        for key in ("value", "identifier", "name", "code", "reference"):
            text = _clean_text(value.get(key))
            if text:
                return text
        return None
    return _clean_text(value)


def _job_lines(job: object) -> list[NormalizedDeclarationLine]:
    lines = getattr(job, "normalized_declaration_lines", None) or []
    return [line for line in lines if isinstance(line, NormalizedDeclarationLine)]


def _shipment_id(job: object) -> str:
    bundle_id = getattr(getattr(job, "document_bundle", None), "bundle_id", None)
    return str(bundle_id or getattr(job, "job_id", "job"))


def _identifier_from_text(text: str | None) -> str | None:
    """Accept labelled IDs or a standalone country-prefixed ID, never names."""
    if not text:
        return None
    text = text.strip().upper()
    labelled = {match.group(1) for match in _IDENTIFIER_RE.finditer(text)
                if any(char.isdigit() for char in match.group(1))}
    if labelled:
        return next(iter(labelled)) if len(labelled) == 1 else None
    if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{6,15}", text) and any(char.isdigit() for char in text):
        return text
    return None


def _document_id_for_type(bundle: DocumentBundle | None, document_type: DocumentType) -> str | None:
    for document in getattr(bundle, "documents", []) or []:
        if getattr(document, "document_type", None) == document_type:
            return str(getattr(document, "document_id", None) or getattr(document, "filename", ""))
    return None


def _document_id_for_transport(bundle: DocumentBundle | None) -> str | None:
    for document_type in (
        DocumentType.TRANSPORT_DOCUMENT,
        DocumentType.BILL_OF_LADING,
        DocumentType.CMR,
        DocumentType.AIR_WAYBILL,
    ):
        document_id = _document_id_for_type(bundle, document_type)
        if document_id:
            return document_id
    return None


def _transport_document_refs(bundle: DocumentBundle | None) -> list[str]:
    refs: list[str] = []
    for document_type in (
        DocumentType.TRANSPORT_DOCUMENT,
        DocumentType.BILL_OF_LADING,
        DocumentType.CMR,
        DocumentType.AIR_WAYBILL,
    ):
        document_id = _document_id_for_type(bundle, document_type)
        if document_id:
            refs.append(document_id)
    return refs


def _review_only_customs_document_sources(bundle: DocumentBundle | None) -> tuple[str, ...]:
    sources: list[str] = []
    for document in getattr(bundle, "documents", []) or []:
        if getattr(document, "document_type", None) in {
            DocumentType.CUSTOMS_DECLARATION,
            DocumentType.TEMPORARY_STORAGE_DECLARATION,
        }:
            identifier = getattr(document, "document_id", None) or getattr(document, "filename", None)
            if identifier:
                sources.append(f"review_only_customs_context:{identifier}")
    return tuple(sources)


def _add_record(
    records: dict[str, Bg415AFieldSourceRecord],
    field_path: str,
    source_category: str,
    value: object,
    source_references: Sequence[str],
) -> None:
    records[field_path] = Bg415AFieldSourceRecord(
        field_path=field_path,
        source_category=source_category,  # type: ignore[arg-type]
        value=_clean_text(value),
        source_references=tuple(source_references),
    )


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _clean_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
