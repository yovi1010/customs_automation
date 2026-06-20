"""Origin evidence extraction regressions for OCR table layouts."""

from __future__ import annotations

from customs_assistant.batch.declaration_lines import (
    NormalizedDeclarationLine,
    _normalize_origin_country_text,
    normalize_declaration_lines,
)
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentInput,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.reconciler.coordinator import (
    DocumentReconciler,
)

PRIMARY_INVOICE = (
    "Commercial Invoice\n"
    "Description | Quantity | Value\n"
    "PE - HDPE PIPE - HOSTALEN CRP100 BLACK | 1000 KG | 100 EUR\n"
)


def _bundle_with_supporting_origin(
    certificate_text: str,
    *,
    invoice_text: str = PRIMARY_INVOICE,
    certificate_type: DocumentType = DocumentType.CERTIFICATE_OF_ORIGIN,
) -> DocumentBundle:
    """Build a reconciled bundle with one primary invoice and one origin document."""

    return DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [
            DocumentInput(
                filename="invoice.pdf",
                text=invoice_text,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentInput(
                filename="certificat_origin.pdf",
                text=certificate_text,
                confirmed_document_type=certificate_type,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                page_range=[1],
            ),
        ]
    )


def _normalized_line(bundle: DocumentBundle) -> NormalizedDeclarationLine:
    """Return the first normalized declaration line for a bundle."""

    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={record.filename: record.document_type for record in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )
    assert result.lines
    return result.lines[0]


def test_certificate_origin_html_right_cell_normalizes_parenthetical_country() -> None:
    """HTML table right-cell origin values are extracted and normalized."""

    bundle = _bundle_with_supporting_origin(
        "<table><tr><td>Country of Origin - Pays d'origine - Ursprungsland</td>"
        "<td>European Union (Germany)</td></tr></table>"
    )

    assert bundle.origin_evidence.claimed_origin is not None
    assert bundle.origin_evidence.claimed_origin.value == "European Union (Germany)"
    assert bundle.origin_evidence.claimed_origin.provenance[0].source_document == "certificat_origin.pdf"
    assert bundle.origin_evidence.claimed_origin.provenance[0].page_number == 1
    assert "EU parent; country in parentheses Germany." in bundle.origin_evidence.claimed_origin.notes
    assert _normalized_line(bundle).origin_country == "DE"


def test_certificate_origin_below_cell_variant_normalizes_parenthetical_country() -> None:
    """Label rows followed by value rows are treated as the same origin field."""

    bundle = _bundle_with_supporting_origin(
        "Country of Origin - Pays d'origine - Ursprungsland\n"
        "European Union (Germany)"
    )

    assert bundle.origin_evidence.claimed_origin is not None
    assert bundle.origin_evidence.claimed_origin.value == "European Union (Germany)"
    assert _normalized_line(bundle).origin_country == "DE"


def test_certificate_origin_accepts_multilingual_germany_aliases() -> None:
    """Country aliases from common EU trade document languages normalize safely."""

    for origin_value in ("ALMANYA", "Deutschland", "Duitsland", "Allemagne", "Германия"):
        bundle = _bundle_with_supporting_origin(f"Country of Origin: {origin_value}")

        assert bundle.origin_evidence.claimed_origin is not None
        assert bundle.origin_evidence.claimed_origin.value == origin_value
        assert _normalized_line(bundle).origin_country == "DE"


def test_certificate_origin_accepts_slash_separated_alias_and_country_name() -> None:
    """Alias lists such as Almanya / Germany normalize via whole-value tokens."""

    bundle = _bundle_with_supporting_origin("Country of Origin: Almanya / Germany")

    assert bundle.origin_evidence.claimed_origin is not None
    assert bundle.origin_evidence.claimed_origin.value == "Almanya / Germany"
    assert _normalize_origin_country_text("Almanya / Germany") == "DE"
    assert _normalized_line(bundle).origin_country == "DE"


def test_country_aliases_do_not_match_unsafe_substrings() -> None:
    """Alias matching must not accept company or material text by substring."""

    bundle = _bundle_with_supporting_origin("Country of Origin: ALMANYA TEXTILE")

    assert bundle.origin_evidence.claimed_origin is None
    assert [fact.value for fact in bundle.origin_evidence.invalid_country_codes] == ["ALMANYA TEXTILE"]
    assert _normalize_origin_country_text("ALMANYA TEXTILE") is None
    assert _normalized_line(bundle).origin_country is None


def test_invalid_ce_origin_is_retained_only_as_invalid_evidence() -> None:
    """CE must not populate product origin when a valid certificate value exists."""

    bundle = _bundle_with_supporting_origin(
        "Country of Origin: CE\n"
        "<table><tr><td>Country of Origin - Pays d'origine - Ursprungsland</td>"
        "<td>European Union (Germany)</td></tr></table>"
    )

    assert bundle.origin_evidence.claimed_origin is not None
    assert bundle.origin_evidence.claimed_origin.value == "European Union (Germany)"
    assert [fact.value for fact in bundle.origin_evidence.invalid_country_codes] == ["CE"]
    assert any(
        fact.key == "origin.invalid_country_code" and fact.value == "CE"
        for fact in bundle.declaration_facts.alternatives
    )
    assert _normalized_line(bundle).origin_country == "DE"


def test_mixed_case_origin_fragment_is_rejected_before_country_normalization() -> None:
    """Mixed-case OCR fragments like Al must not beat a real origin field."""

    bundle = _bundle_with_supporting_origin(
        "Certificate of Origin\n"
        "Consignee / Al\u0131c\u0131\n"
        "Al\n"
        "Country of Origin: Al\n"
        "Country of Origin - Pays d'origine - Ursprungsland\n"
        "European Union (Germany)"
    )

    assert bundle.origin_evidence.claimed_origin is not None
    assert bundle.origin_evidence.claimed_origin.value == "European Union (Germany)"
    assert "Al" in [fact.value for fact in bundle.origin_evidence.invalid_country_codes]
    assert _normalized_line(bundle).origin_country == "DE"


def test_rejected_origin_fragment_never_becomes_final_country() -> None:
    """Audit-only invalid origin candidates must not feed declaration lines."""

    bundle = _bundle_with_supporting_origin(
        "Certificate of Origin\n"
        "Consignee / Al\u0131c\u0131\n"
        "Country of Origin: Al"
    )

    assert bundle.origin_evidence.claimed_origin is None
    assert [fact.value for fact in bundle.origin_evidence.invalid_country_codes] == ["Al"]
    assert any(
        fact.key == "origin.invalid_country_code" and fact.value == "Al"
        for fact in bundle.declaration_facts.alternatives
    )
    assert _normalized_line(bundle).origin_country is None


def test_uppercase_iso_origin_code_is_accepted_from_labelled_country_code_field() -> None:
    """Explicit uppercase ISO origin code fields remain trusted."""

    bundle = _bundle_with_supporting_origin(
        "<table><tr><td>Origin country code</td><td>AL</td></tr></table>"
    )

    assert bundle.origin_evidence.claimed_origin is not None
    assert bundle.origin_evidence.claimed_origin.value == "AL"
    assert _normalized_line(bundle).origin_country == "AL"


def test_unlabelled_iso_like_fragments_do_not_become_origin_country() -> None:
    """Unlabelled OCR fragments such as IN or CE are ignored as country values."""

    bundle = _bundle_with_supporting_origin(
        "Certificate of Origin\n"
        "Consignee / Al\u0131c\u0131\n"
        "IN\n"
        "CE\n"
        "Country of Origin: Germany"
    )

    assert [fact.value for fact in bundle.origin_evidence.invalid_country_codes] == []
    assert _normalized_line(bundle).origin_country == "DE"


def test_certificate_transport_origin_conflict_keeps_certificate_selection() -> None:
    """Conflicting certificate and transport countries surface a diagnostic."""

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [
            DocumentInput(
                filename="invoice.pdf",
                text=PRIMARY_INVOICE,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentInput(
                filename="certificat_origin.pdf",
                text="Certificate of Origin\nCountry of Origin: Germany",
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
            ),
            DocumentInput(
                filename="cmr.pdf",
                text="CMR\nCountry of Origin: AL\nFrom: Tirana\nTo: Sofia",
                confirmed_document_type=DocumentType.CMR,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
            ),
        ]
    )

    assert _normalized_line(bundle).origin_country == "DE"
    conflict = next(
        conflict for conflict in bundle.declaration_facts.conflicts if conflict.field_key == "country.origin_country"
    )
    assert conflict.values == ["Germany", "AL"]
    assert "Selected certificate_of_origin evidence" in conflict.explanation


def test_eu_only_origin_is_review_evidence_not_country() -> None:
    """EU-only origin wording is retained for review but not normalized as origin."""

    bundle = _bundle_with_supporting_origin("Country of Origin: European Union")

    assert bundle.origin_evidence.claimed_origin is None
    assert [fact.value for fact in bundle.origin_evidence.origin_needs_review] == ["European Union"]
    assert _normalized_line(bundle).origin_country is None


def test_atr_origin_country_is_movement_context_not_product_origin() -> None:
    """A.TR country wording must not set product origin for the goods line."""

    bundle = _bundle_with_supporting_origin(
        "A.TR Movement Certificate\nCountry of Origin: Germany\nDestination: Turkey",
        certificate_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    assert bundle.declaration_facts.countries.origin_country is not None
    assert _normalized_line(bundle).origin_country is None


def test_certificate_origin_outranks_invoice_route_country() -> None:
    """Certificate of origin beats commercial invoice/route country evidence."""

    bundle = _bundle_with_supporting_origin(
        "Certificate of Origin\nCountry of Origin: European Union (Germany)",
        invoice_text=PRIMARY_INVOICE + "Country of Origin: Turkey\n",
    )

    assert _normalized_line(bundle).origin_country == "DE"
