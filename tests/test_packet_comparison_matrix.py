"""Tests for the packet comparison matrix powering the diffs screen."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.packet_comparison import (
    ComparisonFieldStatus,
    PacketComparisonMatrix,
    build_packet_comparison_matrix,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyReviewer,
)
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance
from tests.fixtures.golden_packet_fixtures import (
    _document_record,
    build_happy_path_golden_packet,
)


def _happy_bundle() -> DocumentBundle:
    return build_happy_path_golden_packet().document_bundle.model_copy(deep=True)


def test_shipment_weights_do_not_compete_with_goods_row_weights() -> None:
    from customs_assistant.batch.document_intelligence.models import DeclarationGoodsLine
    bundle = DocumentBundle(documents=[DocumentRecord(filename="packing.pdf", document_type=DocumentType.PACKING_LIST)])
    bundle.declaration_facts.packages.gross_weight = _fact("package.gross_weight", DeclarationFactCategory.PACKAGE, "3300 KG", "packing.pdf")
    bundle.declaration_facts.goods.lines = [DeclarationGoodsLine(line_id=f"row-{i}", supporting_facts=[
        _fact("goods.gross_weight", DeclarationFactCategory.GOODS, str(weight) + " KG", "packing.pdf")
    ]) for i, weight in enumerate((1100, 2200))]
    field = _field(build_packet_comparison_matrix(bundle), "package.gross_weight")
    assert field.status is ComparisonFieldStatus.NOT_CHECKED
    assert not field.options
    assert [source.value_text for source in field.sources] == ["3300 KG"]


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
    source_document: str,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                field_path=key,
                excerpt=f"Synthetic evidence for {key}: {value}",
                page_number=1,
                confidence=0.9,
            )
        ],
    )


def test_calculated_weight_is_not_presented_as_a_printed_row_quote() -> None:
    from customs_assistant.batch.document_intelligence.models import FieldValueOrigin
    bundle = DocumentBundle(documents=[DocumentRecord(
        filename="packing.pdf", document_type=DocumentType.PACKING_LIST)])
    fact = _fact("package.gross_weight", DeclarationFactCategory.PACKAGE, "3300 KG", "packing.pdf")
    fact.value_origin = FieldValueOrigin.CALCULATED
    fact.anchors[0].excerpt = "First row 1100 KG"
    bundle.declaration_facts.packages.gross_weight = fact
    source = _field(build_packet_comparison_matrix(bundle), "package.gross_weight").sources[0]
    assert source.calculated is True
    assert not source.excerpt
    # Older saved facts already recorded the derivation in their notes.
    fact.value_origin = FieldValueOrigin.PRINTED
    fact.notes = "Promoted from commercial quantity."
    legacy_source = _field(build_packet_comparison_matrix(bundle), "package.gross_weight").sources[0]
    assert legacy_source.calculated is True
    assert not legacy_source.excerpt


def test_certificate_exporter_does_not_fill_the_seller_role() -> None:
    bundle = DocumentBundle(documents=[DocumentRecord(
        filename="origin.pdf", document_type=DocumentType.CERTIFICATE_OF_ORIGIN)])
    bundle.declaration_facts.parties.exporter = _fact(
        "party.exporter", DeclarationFactCategory.PARTY, "Synthetic Export Ltd", "origin.pdf")
    field = _field(build_packet_comparison_matrix(bundle), "party.seller")
    assert field.status is ComparisonFieldStatus.MISSING
    assert not field.sources
    assert not field.options


def _evidence(key: str, value: str, source_document: str) -> EvidenceFact:
    return EvidenceFact(
        key=key,
        value=value,
        provenance=[
            EvidenceProvenance(
                source_document=source_document,
                field_path=key,
                excerpt=f"Synthetic evidence for {key}: {value}",
                page_number=1,
            )
        ],
    )


def _attach_fact(bundle: DocumentBundle, filename: str, key: str, value: str) -> None:
    for record in bundle.documents:
        if record.filename == filename:
            record.facts.append(_evidence(key, value, filename))
            return
    bundle.documents.append(
        DocumentRecord(
            filename=filename,
            document_type=DocumentType.CMR,
            role=DocumentRole.SUPPORTING_TRANSPORT,
            facts=[_evidence(key, value, filename)],
        )
    )


def _field(matrix: PacketComparisonMatrix, field_key: str):
    return next(field for field in matrix.fields if field.field_key == field_key)


_EXPERT_CHECKLIST_KEYS = (
    "party.seller",
    "party.buyer",
    "transport.vessel_or_vehicle",
    "incoterm.code",
    "invoice.total_amount",
    "package.gross_weight",
    "package.net_weight",
    "country.origin_country",
)


def test_matrix_covers_expert_document_packet_checklist() -> None:
    """The matrix always exposes the broker's nine cross-document fields."""

    matrix = build_packet_comparison_matrix(_happy_bundle())

    keys = [field.field_key for field in matrix.fields]
    for field_key in _EXPERT_CHECKLIST_KEYS:
        assert field_key in keys


def test_matrix_line_scoped_goods_descriptions_count_as_the_checklist_field() -> None:
    """Goods-line description facts feed the expert checklist description row."""

    bundle = _happy_bundle()

    matrix = build_packet_comparison_matrix(bundle)

    field = _field(matrix, f"goods-line:{bundle.declaration_facts.goods.lines[0].line_id}:description")
    assert field.status == ComparisonFieldStatus.NOT_CHECKED
    assert field.agreed_value


def test_matrix_happy_packet_has_no_mismatches() -> None:
    """A consistent packet produces matches and missing-optional rows only."""

    bundle = _happy_bundle()

    matrix = build_packet_comparison_matrix(bundle)

    assert matrix.mismatch_count == 0
    assert matrix.mismatched_fields == []
    seller = _field(matrix, "party.seller")
    assert seller.status == ComparisonFieldStatus.MATCH
    assert seller.agreed_value
    incoterm = _field(matrix, "incoterm.code")
    assert incoterm.status == ComparisonFieldStatus.MATCH
    assert incoterm.agreed_value == "DAP"


def test_matrix_optional_invoice_number_from_extracted_fact() -> None:
    """Extracted invoice.invoice_number is available without joining the 9-field checklist."""

    bundle = _happy_bundle()

    matrix = build_packet_comparison_matrix(bundle)
    field = _field(matrix, "invoice.invoice_number")

    assert field.required is False
    assert field.status == ComparisonFieldStatus.MATCH
    assert field.agreed_value == "SYN-INV-001"
    keys = [item.field_key for item in matrix.fields]
    for field_key in _EXPERT_CHECKLIST_KEYS:
        assert field_key in keys
    assert keys.index("invoice.invoice_number") < keys.index("invoice.total_amount")


def test_matrix_invoice_number_accepts_reference_alias() -> None:
    """reference.invoice_number facts feed the optional invoice identifier row."""

    bundle = _happy_bundle()
    bundle.declaration_facts.invoice.invoice_number = None
    bundle.declaration_facts.reference_numbers.invoice_number = None
    for record in bundle.documents:
        record.facts = [
            fact
            for fact in record.facts
            if fact.key not in {"invoice.invoice_number", "reference.invoice_number"}
        ]
    _attach_fact(
        bundle,
        "synthetic_invoice.pdf",
        "reference.invoice_number",
        "PAT2024000000118",
    )

    field = _field(build_packet_comparison_matrix(bundle), "invoice.invoice_number")

    assert field.status == ComparisonFieldStatus.MATCH
    assert field.agreed_value == "PAT2024000000118"


def test_matrix_orders_fields_deterministically() -> None:
    """Field order is stable across repeated builds."""

    bundle = _happy_bundle()

    first = build_packet_comparison_matrix(bundle)
    second = build_packet_comparison_matrix(bundle)

    assert [field.field_key for field in first.fields] == [
        field.field_key for field in second.fields
    ]
    assert first.model_dump() == second.model_dump()


def test_matrix_weight_mismatch_produces_options_with_suggestion() -> None:
    """Conflicting gross weights become a mismatch with a suggested option."""

    bundle = _happy_bundle()
    bundle.declaration_facts.packages.gross_weight = _fact(
        "package.gross_weight",
        DeclarationFactCategory.PACKAGE,
        "25680 kg",
        "synthetic_invoice.pdf",
    )
    _attach_fact(bundle, "synthetic_packing_list.pdf", "package.gross_weight", "25680 kg")
    _attach_fact(bundle, "synthetic_cmr.pdf", "package.gross_weight", "24000 kg")
    consistency = PacketConsistencyReviewer().review(bundle)

    matrix = build_packet_comparison_matrix(bundle, consistency_report=consistency)

    field = _field(matrix, "package.gross_weight")
    assert field.status == ComparisonFieldStatus.MISMATCH
    assert "weight_mismatch:gross_weight" in field.issue_ids
    assert len(field.options) == 2
    suggested = next(option for option in field.options if option.suggested)
    # Two documents support 25680, only one supports 24000.
    assert suggested.value_text == "25680 kg"
    assert suggested.source_documents == [
        "synthetic_invoice.pdf",
        "synthetic_packing_list.pdf",
    ]
    assert field.suggested_option_id == suggested.option_id
    assert field.options[0].suggested is True


def test_matrix_party_name_variants_do_not_mismatch() -> None:
    """Short and full legal party names group into one identity."""

    bundle = _happy_bundle()
    bundle.declaration_facts.parties.seller.value = "Anatolia Chemicals A.S."
    _attach_fact(bundle, "synthetic_atr.pdf", "party.exporter", "ANATOLIA CHEMICALS")

    matrix = build_packet_comparison_matrix(bundle)

    field = _field(matrix, "party.seller")
    assert field.status == ComparisonFieldStatus.MATCH


def test_incoterm_named_place_is_compared_separately_from_code() -> None:
    """A contractual named place gets its own sourced comparison field."""

    bundle = _happy_bundle()
    bundle.declaration_facts.incoterms.named_place = _fact(
        "incoterm.named_place", DeclarationFactCategory.INCOTERM, "Burgas", "synthetic_invoice.pdf"
    )
    bundle.declaration_facts.alternatives.append(_fact(
        "incoterm.named_place", DeclarationFactCategory.INCOTERM, "Sofia", "synthetic_packing_list.pdf"
    ))

    consistency = PacketConsistencyReviewer().review(bundle)
    matrix = build_packet_comparison_matrix(bundle, consistency_report=consistency)
    code = _field(matrix, "incoterm.code")
    place = _field(matrix, "incoterm.named_place")

    assert code.status is ComparisonFieldStatus.MATCH
    assert place.status is ComparisonFieldStatus.MISMATCH
    assert place.issue_ids == ["incoterm_mismatch:contractual_place"]
    assert {source.value_text for source in place.sources} == {"Burgas", "Sofia"}


def test_matrix_missing_insurance_is_reported_not_blocking() -> None:
    """Missing optional insurance appears as a missing, not required, row."""

    bundle = _happy_bundle()

    matrix = build_packet_comparison_matrix(bundle)

    field = _field(matrix, "valuation.insurance_amount")
    assert field.status == ComparisonFieldStatus.MISSING
    assert field.required is False
    assert field in matrix.missing_fields


def test_matrix_missing_origin_keeps_reviewer_selected_value() -> None:
    """A typed origin must survive projection so Diffs can enable To-draft."""

    bundle = _happy_bundle()
    bundle.declaration_facts.countries.origin_country = None
    for line in bundle.declaration_facts.goods.lines:
        line.origin_country = None
    for record in bundle.documents:
        record.facts = [
            fact
            for fact in record.facts
            if "origin" not in str(getattr(fact, "key", "") or "").casefold()
        ]

    matrix = build_packet_comparison_matrix(
        bundle,
        selected_values={"country.origin_country": "DE"},
    )

    field = _field(matrix, "country.origin_country")
    assert field.status == ComparisonFieldStatus.MISSING
    assert field.required is True
    assert field.selected_value == "DE"


def test_matrix_selected_value_round_trips() -> None:
    """Reviewer selections are carried on the matrix projection."""

    bundle = _happy_bundle()
    bundle.declaration_facts.packages.gross_weight = _fact(
        "package.gross_weight",
        DeclarationFactCategory.PACKAGE,
        "25680 kg",
        "synthetic_invoice.pdf",
    )
    _attach_fact(bundle, "synthetic_packing_list.pdf", "package.gross_weight", "25680 kg")
    _attach_fact(bundle, "synthetic_cmr.pdf", "package.gross_weight", "24000 kg")

    matrix = build_packet_comparison_matrix(
        bundle,
        selected_values={"package.gross_weight": "25680 kg"},
    )

    field = _field(matrix, "package.gross_weight")
    assert field.status == ComparisonFieldStatus.MISMATCH
    assert field.selected_value == "25680 kg"


def test_matrix_description_variants_stay_matched_without_semantic_issue() -> None:
    """Free-text description wording differences alone do not force a choice."""

    bundle = _happy_bundle()
    line = bundle.declaration_facts.goods.lines[0]
    assert line.description is not None
    _attach_fact(
        bundle,
        "synthetic_packing_list.pdf",
        "goods.description",
        f"{line.description.value} (restated)",
    )

    matrix = build_packet_comparison_matrix(bundle)

    field = _field(matrix, f"goods-line:{line.line_id}:description")
    assert field.status == ComparisonFieldStatus.NOT_CHECKED


def test_matrix_json_round_trip() -> None:
    """The matrix is a stable serializable contract."""

    bundle = _happy_bundle()
    matrix = build_packet_comparison_matrix(bundle)

    rehydrated = PacketComparisonMatrix.model_validate_json(matrix.model_dump_json())

    assert rehydrated == matrix


def test_matrix_service_invoice_total_does_not_win_goods_value() -> None:
    """Service 70 BGN must not compete with the user-primary invoice total."""

    bundle = _happy_bundle()
    bundle.documents.append(
        DocumentRecord(
            filename="synthetic_service_invoice.pdf",
            document_type=DocumentType.SERVICE_INVOICE,
            role=DocumentRole.SUPPORTING_VALUATION,
            facts=[
                _evidence(
                    "invoice.total_amount",
                    "70.00 BGN",
                    "synthetic_service_invoice.pdf",
                )
            ],
        )
    )

    field = _field(build_packet_comparison_matrix(bundle), "invoice.total_amount")

    assert field.status == ComparisonFieldStatus.MATCH
    assert "70" not in (field.agreed_value or "")
    assert all("70" not in source.value_text for source in field.sources)


def test_matrix_service_total_is_missing_when_primary_amount_absent() -> None:
    """A service total is not a false MATCH when the primary amount is missing."""

    bundle = _happy_bundle()
    bundle.declaration_facts.invoice.total_amount = None
    bundle.declaration_facts.invoice.goods_value = None
    bundle.documents.append(
        DocumentRecord(
            filename="synthetic_service_invoice.pdf",
            document_type=DocumentType.SERVICE_INVOICE,
            role=DocumentRole.SUPPORTING_VALUATION,
            facts=[
                _evidence(
                    "invoice.total_amount",
                    "70.00 BGN",
                    "synthetic_service_invoice.pdf",
                )
            ],
        )
    )

    field = _field(build_packet_comparison_matrix(bundle), "invoice.total_amount")

    assert field.status == ComparisonFieldStatus.MISSING
    assert all("70" not in source.value_text for source in field.sources)


def test_matrix_money_string_is_not_an_agreed_goods_description() -> None:
    """An amount-plus-currency string is not a goods description."""

    bundle = _happy_bundle()
    _attach_fact(bundle, "synthetic_invoice.pdf", "goods.description", "25.712,50 EUR")

    field = _field(build_packet_comparison_matrix(bundle), f"goods-line:{bundle.declaration_facts.goods.lines[0].line_id}:description")

    assert "25.712" not in (field.agreed_value or "")
    assert all("25.712" not in source.value_text for source in field.sources)
    assert all("25.712" not in (option.value_text or "") for option in field.options)


def test_matrix_cmr_placeholder_buyer_is_not_a_choice() -> None:
    """CMR form captions cannot create a Diffs radio for the buyer."""

    bundle = _happy_bundle()
    bundle.documents.append(
        DocumentRecord(
            filename="synthetic_cmr.pdf",
            document_type=DocumentType.CMR,
            role=DocumentRole.SUPPORTING_TRANSPORT,
            facts=[
                _evidence(
                    "party.buyer",
                    "(name, adress, country)",
                    "synthetic_cmr.pdf",
                )
            ],
        )
    )

    field = _field(build_packet_comparison_matrix(bundle), "party.buyer")

    assert field.status == ComparisonFieldStatus.MATCH
    assert all("adress" not in source.value_text.casefold() for source in field.sources)
    assert all("adress" not in (option.value_text or "").casefold() for option in field.options)


def test_matrix_packing_weight_outranks_inspection_sample() -> None:
    """Packing-list shipment weight outranks an inspection sample weight."""

    bundle = _happy_bundle()
    _attach_fact(bundle, "synthetic_packing_list.pdf", "package.gross_weight", "24750 kg")
    bundle.documents.append(
        DocumentRecord(
            filename="synthetic_inspection.pdf",
            document_type=DocumentType.INSPECTION_CERTIFICATE,
            role=DocumentRole.SUPPORTING_GOODS_DETAIL,
            facts=[_evidence("package.gross_weight", "11 kg", "synthetic_inspection.pdf")],
        )
    )

    field = _field(build_packet_comparison_matrix(bundle), "package.gross_weight")

    assert all("11 kg" not in source.value_text for source in field.sources)
    if field.status == ComparisonFieldStatus.MISMATCH:
        suggested = next(option for option in field.options if option.suggested)
        assert "24750" in suggested.value_text
        assert all("11" not in (option.value_text or "") for option in field.options)
    else:
        shown = field.agreed_value or " ".join(source.value_text for source in field.sources)
        assert "24750" in shown
        assert field.status in {
            ComparisonFieldStatus.MATCH,
            ComparisonFieldStatus.NOT_CHECKED,
        }

def test_matrix_ignores_amount_only_goods_description() -> None:
    """A money total must not become the matched goods description."""

    bundle = _happy_bundle()
    bundle.declaration_facts.alternatives.append(
        _fact(
            "goods.description",
            DeclarationFactCategory.GOODS,
            "25.712,50 EUR",
            "synthetic_invoice.pdf",
        )
    )

    field = _field(build_packet_comparison_matrix(bundle), f"goods-line:{bundle.declaration_facts.goods.lines[0].line_id}:description")

    assert field.status == ComparisonFieldStatus.NOT_CHECKED
    assert "25.712,50" not in (field.agreed_value or "")
    assert "hdpe" in (field.agreed_value or "").casefold() or "resin" in (
        field.agreed_value or ""
    ).casefold()


def test_matrix_packing_list_kgs_is_not_a_currency_conflict() -> None:
    """Kilogram tokens from a packing list must not conflict with invoice EUR."""

    bundle = _happy_bundle()
    bundle.declaration_facts.alternatives.append(
        _fact(
            "currency.transaction_currency",
            DeclarationFactCategory.CURRENCY,
            "KGS",
            "synthetic_packing_list.pdf",
        )
    )

    field = _field(
        build_packet_comparison_matrix(bundle), "currency.transaction_currency"
    )

    assert field.status == ComparisonFieldStatus.MATCH
    assert field.agreed_value.upper() == "EUR"
    assert all(option.value_text.upper() != "KGS" for option in field.options)


def test_matrix_uses_goods_value_when_invoice_total_is_missing() -> None:
    """Invoice goods value fills the checklist invoice-value row."""

    bundle = _happy_bundle()
    bundle.declaration_facts.invoice.total_amount = None

    field = _field(build_packet_comparison_matrix(bundle), "invoice.total_amount")

    assert field.status == ComparisonFieldStatus.MATCH
    assert "1940" in (field.agreed_value or "")


def test_matrix_service_invoice_currency_is_not_a_goods_option() -> None:
    """Service-invoice BGN must not compete with the commercial-invoice EUR."""

    bundle = _happy_bundle()
    bundle.documents.append(
        _document_record(
            filename="custom_import_inv.pdf",
            document_type=DocumentType.SERVICE_INVOICE,
            role=DocumentRole.SUPPORTING_VALUATION,
            title="Service invoice",
            page_range=[1],
        )
    )
    bundle.declaration_facts.alternatives.append(
        _fact(
            "currency.transaction_currency",
            DeclarationFactCategory.CURRENCY,
            "BGN",
            "custom_import_inv.pdf",
        )
    )

    field = _field(
        build_packet_comparison_matrix(bundle), "currency.transaction_currency"
    )

    assert field.status == ComparisonFieldStatus.MATCH
    assert field.agreed_value.upper() == "EUR"
    assert all(option.value_text.upper() != "BGN" for option in field.options)


def test_matrix_bl_load_stow_clause_is_not_a_seller_option() -> None:
    """B/L boilerplate must not appear as a consignor choice."""

    bundle = _happy_bundle()
    bundle.declaration_facts.alternatives.append(
        _fact(
            "party.shipper",
            DeclarationFactCategory.PARTY,
            "'S LOAD, STOW, WEIGHT AND COUNT",
            "synthetic_bill_of_lading.pdf",
        )
    )

    field = _field(build_packet_comparison_matrix(bundle), "party.seller")

    assert "STOW" not in (field.agreed_value or "").upper()
    assert all("STOW" not in option.value_text.upper() for option in field.options)


def test_matrix_service_invoice_vat_is_not_a_seller_option() -> None:
    """A VAT-only service-invoice fact must not appear as the seller."""

    bundle = _happy_bundle()
    bundle.documents.append(
        _document_record(
            filename="custom_import_inv.pdf",
            document_type=DocumentType.SERVICE_INVOICE,
            role=DocumentRole.SUPPORTING_VALUATION,
            title="Service invoice",
            page_range=[1],
        )
    )
    bundle.declaration_facts.alternatives.append(
        _fact(
            "party.seller",
            DeclarationFactCategory.PARTY,
            "ДДС.No BG203056860",
            "custom_import_inv.pdf",
        )
    )

    field = _field(build_packet_comparison_matrix(bundle), "party.seller")

    assert "203056860" not in (field.agreed_value or "")
    assert all("203056860" not in option.value_text for option in field.options)


def test_matrix_abbreviated_cmr_seller_matches_invoice_legal_name() -> None:
    """CMR short legal name plus form-title tail is the same seller as the invoice."""

    bundle = _happy_bundle()
    bundle.declaration_facts.parties.seller = _fact(
        "party.seller",
        DeclarationFactCategory.PARTY,
        "PLASMAR PLASTIK VE KIMYA SANAYI VE DIS TICARET A.S. "
        "FULYA MAH BUYUKDERE CAD TORUN CENTER D BLOK NO:74D SISLI ISTANBUL TURKIYE",
        "synthetic_invoice.pdf",
    )
    bundle.declaration_facts.alternatives.append(
        _fact(
            "party.shipper",
            DeclarationFactCategory.PARTY,
            "PLASMAR PLASTIK VE KIMYA SAN VE DIS FULYA MAH BUYUKDERE CAD "
            "TORUN CENTER D BLOK NO:74 ISTANBUL / TURKIYE ULUSLARARASI HAMULE "
            "SENEDI INTERNATIONAL CONSIGNMENT NOTE",
            "synthetic_cmr.pdf",
        )
    )

    field = _field(build_packet_comparison_matrix(bundle), "party.seller")

    assert field.status == ComparisonFieldStatus.MATCH
    assert not field.options


def test_matrix_layout_field_path_still_exposes_invoice_goods_value() -> None:
    """Layout cell paths must not hide a commercial-invoice goods value."""

    bundle = _happy_bundle()
    bundle.declaration_facts.invoice.total_amount = None
    bundle.declaration_facts.invoice.goods_value = DeclarationFact(
        key="invoice.goods_value",
        category=DeclarationFactCategory.INVOICE,
        value="25.712,50 EUR",
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document="synthetic_invoice.pdf",
                field_path="16) Amount",
                excerpt="EUR 25.712,50",
                page_number=1,
                confidence=0.9,
            )
        ],
    )

    field = _field(build_packet_comparison_matrix(bundle), "invoice.total_amount")

    assert field.status == ComparisonFieldStatus.MATCH
    assert "25712" in (field.agreed_value or "").replace(".", "").replace(",", "")


def test_matrix_atr_broker_invoice_currency_is_not_a_goods_option() -> None:
    """A mis-typed broker invoice in BGN must not compete with invoice EUR."""

    bundle = _happy_bundle()
    bundle.documents.append(
        DocumentRecord(
            filename="custom_import_inv.pdf",
            document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
            role=DocumentRole.SUPPORTING_ORIGIN,
            facts=[
                _evidence(
                    "currency.transaction_currency",
                    "BGN",
                    "custom_import_inv.pdf",
                )
            ],
        )
    )
    bundle.declaration_facts.alternatives.append(
        _fact(
            "currency.transaction_currency",
            DeclarationFactCategory.CURRENCY,
            "BGN",
            "custom_import_inv.pdf",
        )
    )

    field = _field(
        build_packet_comparison_matrix(bundle), "currency.transaction_currency"
    )

    assert field.status == ComparisonFieldStatus.MATCH
    assert field.agreed_value.upper() == "EUR"
    assert all(option.value_text.upper() != "BGN" for option in field.options)


def test_matrix_atr_marks_range_is_not_a_package_count_option() -> None:
    """ATR box 10 text '1- 935' is marks numbering, not a quantity of 1."""

    bundle = _happy_bundle()
    bundle.declaration_facts.packages.package_count = _fact(
        "package.package_count",
        DeclarationFactCategory.PACKAGE,
        "935",
        "synthetic_packing_list.pdf",
    )
    bundle.declaration_facts.alternatives = [
        fact
        for fact in bundle.declaration_facts.alternatives
        if fact.key != "package.package_count"
    ]
    bundle.declaration_facts.alternatives.append(
        DeclarationFact(
            key="package.package_count",
            category=DeclarationFactCategory.PACKAGE,
            value="1",
            confidence=0.8,
            material=True,
            anchors=[
                DeclarationSourceAnchor(
                    source_document="A_TR.pdf",
                    field_path="package.package_count",
                    excerpt="1- 935",
                    page_number=1,
                    confidence=0.8,
                )
            ],
        )
    )
    bundle.documents.append(
        DocumentRecord(
            filename="A_TR.pdf",
            document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
            role=DocumentRole.SUPPORTING_ORIGIN,
        )
    )

    field = _field(build_packet_comparison_matrix(bundle), "package.package_count")

    assert field.status == ComparisonFieldStatus.MATCH
    assert "935" in (field.agreed_value or "")
    assert all(option.value_text.strip() != "1" for option in field.options)


def test_matrix_short_and_addressed_party_names_group() -> None:
    """SAIPOL and SAIPOL plus the printed address are one buyer identity."""

    bundle = _happy_bundle()
    bundle.declaration_facts.parties.buyer.value = "SAIPOL LTD"
    bundle.declaration_facts.alternatives.append(
        _fact(
            "party.consignee",
            DeclarationFactCategory.PARTY,
            "Alacak (isim, adress, memleket) SAIPOL LTD 98 GOSTE DELCHEV BLVD SOFIA",
            "synthetic_cmr.pdf",
        )
    )

    field = _field(build_packet_comparison_matrix(bundle), "party.buyer")

    assert field.status == ComparisonFieldStatus.MATCH
    assert "isim" not in (field.agreed_value or "").casefold()
    assert "SAIPOL" in (field.agreed_value or "").upper()


def test_matrix_shipper_seal_is_not_a_seller_option() -> None:
    """A B/L shipper seal number must not appear as a seller choice."""

    bundle = _happy_bundle()
    bundle.declaration_facts.alternatives.append(
        _fact(
            "party.shipper",
            DeclarationFactCategory.PARTY,
            "Seal: 9816009",
            "synthetic_bill_of_lading.pdf",
        )
    )

    field = _field(build_packet_comparison_matrix(bundle), "party.seller")

    assert "9816009" not in (field.agreed_value or "")
    assert all("9816009" not in option.value_text for option in field.options)


_LOGISTICS_KEYS = {
    "package.gross_weight",
    "package.net_weight",
    "package.package_count",
}


def _clear_package_slots(bundle: DocumentBundle) -> None:
    packages = bundle.declaration_facts.packages
    packages.net_weight = None
    packages.gross_weight = None
    packages.package_count = None
    for record in bundle.documents:
        record.facts = [
            fact
            for fact in record.facts
            if getattr(fact, "key", "") not in _LOGISTICS_KEYS
        ]
    bundle.declaration_facts.alternatives = [
        fact
        for fact in bundle.declaration_facts.alternatives
        if fact.key not in _LOGISTICS_KEYS
    ]


def test_matrix_promoted_mt_quantity_is_net_weight_match() -> None:
    """Invoice MT quantity fills net weight so the checklist is not missing mass."""

    from customs_assistant.batch.document_intelligence.measurement_promotion import (
        promote_measurement_families,
    )

    bundle = _happy_bundle()
    _clear_package_slots(bundle)
    line = bundle.declaration_facts.goods.lines[0]
    line.quantity.value = "23.375"
    line.unit.value = "MT"
    bundle.declaration_facts.goods.lines = [line]
    promote_measurement_families(bundle.declaration_facts)

    field = _field(build_packet_comparison_matrix(bundle), "package.net_weight")

    assert field.status != ComparisonFieldStatus.MISSING
    assert field.status in {
        ComparisonFieldStatus.MATCH,
        ComparisonFieldStatus.NOT_CHECKED,
    }
    assert field.required is False
    shown = (field.agreed_value or " ".join(source.value_text for source in field.sources))
    assert "23375" in shown.replace(" ", "").replace(",", "")


def test_matrix_pcs_quantity_makes_missing_logistics_optional() -> None:
    """A piece quantity is a commercial measurement; missing kg/colli are not blockers."""

    bundle = _happy_bundle()
    _clear_package_slots(bundle)
    for line in bundle.declaration_facts.goods.lines:
        if line.quantity is not None:
            line.quantity.value = "100"
        if line.unit is not None:
            line.unit.value = "PCS"

    matrix = build_packet_comparison_matrix(bundle)

    for key in _LOGISTICS_KEYS:
        field = _field(matrix, key)
        assert field.status == ComparisonFieldStatus.MISSING
        assert field.required is False


def test_matrix_empty_measurements_keep_logistics_required() -> None:
    """With no quantity or package mass, kg/colli remain required missing fields."""

    bundle = _happy_bundle()
    _clear_package_slots(bundle)
    for line in bundle.declaration_facts.goods.lines:
        line.quantity = None
        line.unit = None

    matrix = build_packet_comparison_matrix(bundle)

    for key in _LOGISTICS_KEYS:
        field = _field(matrix, key)
        assert field.status == ComparisonFieldStatus.MISSING
        assert field.required is True


def test_matrix_single_source_weight_is_not_checked() -> None:
    """A net weight on one document is Not checked, not a silent Match."""

    bundle = _happy_bundle()
    bundle.declaration_facts.packages.net_weight = _fact(
        "package.net_weight",
        DeclarationFactCategory.PACKAGE,
        "1000 kg",
        "synthetic_invoice.pdf",
    )

    field = _field(build_packet_comparison_matrix(bundle), "package.net_weight")

    assert field.status == ComparisonFieldStatus.NOT_CHECKED
    assert field.agreed_value == ""
    assert field.sources


def test_matrix_two_source_weight_match() -> None:
    """Matching masses on two documents are a Match."""

    bundle = _happy_bundle()
    bundle.declaration_facts.packages.net_weight = _fact(
        "package.net_weight",
        DeclarationFactCategory.PACKAGE,
        "1000 kg",
        "synthetic_invoice.pdf",
    )
    bundle.declaration_facts.alternatives.append(
        _fact(
            "package.net_weight",
            DeclarationFactCategory.PACKAGE,
            "1000 kg",
            "synthetic_packing_list.pdf",
        )
    )

    field = _field(build_packet_comparison_matrix(bundle), "package.net_weight")

    assert field.status == ComparisonFieldStatus.MATCH
    assert field.agreed_value


def test_matrix_two_source_weight_mismatch() -> None:
    """Disagreeing masses on two documents stay a Mismatch."""

    bundle = _happy_bundle()
    bundle.declaration_facts.packages.net_weight = _fact(
        "package.net_weight",
        DeclarationFactCategory.PACKAGE,
        "1000 kg",
        "synthetic_invoice.pdf",
    )
    bundle.declaration_facts.alternatives.append(
        _fact(
            "package.net_weight",
            DeclarationFactCategory.PACKAGE,
            "1100 kg",
            "synthetic_packing_list.pdf",
        )
    )
    report = PacketConsistencyReviewer().review(bundle)
    field = _field(
        build_packet_comparison_matrix(bundle, consistency_report=report),
        "package.net_weight",
    )

    assert field.status == ComparisonFieldStatus.MISMATCH
    assert len(field.options) >= 2

