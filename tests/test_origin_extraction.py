"""Origin evidence extraction regressions for OCR table layouts."""

from __future__ import annotations

from customs_assistant.batch.decision_pipeline import _origin_context_from_line
from customs_assistant.batch.declaration_lines import (
    NormalizedDeclarationLine,
    _normalize_origin_country_text,
    normalize_declaration_lines,
)
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginLineContext,
    _proof_evidence_state,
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
from customs_assistant.batch.models import BatchJob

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


def _origin_context(bundle: DocumentBundle) -> DeclarationOriginLineContext:
    """Return declaration-origin context for the first normalized line."""

    return _origin_context_from_line(
        _normalized_line(bundle).model_copy(update={"hs_code": "3901209000"}),
        job=BatchJob(job_id="spr-068", trade_direction="import"),
        bundle=bundle,
    )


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


def test_certificate_document_populates_country_but_not_preferential_proof_context() -> None:
    """Generic certificate documents do not satisfy preferential proof context."""

    bundle = _bundle_with_supporting_origin("Certificate of Origin\nCountry of Origin: Germany")

    context = _origin_context(bundle)
    proof_failure, proof_missing = _proof_evidence_state(context, ["certificate_of_origin"])

    assert context.proof_available is None
    assert context.proof_type is None
    assert context.proof_citation is None
    assert context.proof_evidence == []
    assert proof_failure is None
    assert proof_missing == ["proof_or_licence_present"]


def test_atr_only_populates_movement_evidence_not_product_origin_proof() -> None:
    """A.TR alone remains movement evidence and leaves origin proof missing."""

    bundle = _bundle_with_supporting_origin(
        "A.TR Movement Certificate\n"
        "Country of exportation: Germany\n"
        "Country of destination: Turkey",
        certificate_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    context = _origin_context(bundle)
    proof_failure, proof_missing = _proof_evidence_state(context, [])

    assert context.proof_available is None
    assert context.proof_type is None
    assert context.proof_evidence == []
    assert context.movement_evidence
    assert context.movement_evidence[0].evidence_type == "atr"
    assert context.movement_evidence[0].value == "A.TR"
    assert "not product-origin proof" in context.movement_evidence[0].notes
    assert proof_failure is None
    assert proof_missing == ["proof_or_licence_present"]


def test_certificate_and_atr_keep_distinct_context_evidence_labels() -> None:
    """Certificate proof and A.TR movement evidence remain separate context items."""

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
                page_range=[1],
            ),
            DocumentInput(
                filename="A_TR.pdf",
                text="A.TR Movement Certificate\nCountry of exportation: Germany\nDestination: Turkey",
                confirmed_document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                page_range=[1],
            ),
        ]
    )

    context = _origin_context(bundle)

    assert context.proof_available is None
    assert context.proof_type is None
    assert context.proof_evidence == []
    assert context.movement_evidence
    assert context.movement_evidence[0].value == "A.TR"
    assert context.movement_evidence[0].citation is not None
    assert context.movement_evidence[0].citation.title == "A.TR movement certificate"


def test_certificate_present_with_unreadable_country_keeps_only_review_evidence() -> None:
    """Unreadable generic certificate country cannot satisfy preferential proof."""

    bundle = _bundle_with_supporting_origin("Certificate of Origin\nCountry of Origin: XX")

    context = _origin_context(bundle)
    proof_failure, proof_missing = _proof_evidence_state(context, ["certificate_of_origin"])

    assert bundle.origin_evidence.claimed_origin is None
    assert [fact.value for fact in bundle.origin_evidence.invalid_country_codes] == ["XX"]
    assert context.source_country is None
    assert context.proof_available is None
    assert context.proof_type is None
    assert context.proof_evidence == []
    assert proof_failure is None
    assert proof_missing == ["proof_or_licence_present"]


def test_invoice_statement_and_rex_are_separate_typed_origin_evidence() -> None:
    """Invoice declaration wording remains the proof candidate; REX is authorization only."""

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=(
                    PRIMARY_INVOICE
                    + "Country of Origin: Bangladesh\n"
                    + "The exporter of the products covered by this document declares that, "
                    + "except where otherwise clearly indicated, these products are of "
                    + "Bangladesh preferential origin. REX No BDREX12345.\n"
                    + "Statement on origin.\n"
                ),
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[1],
            )
        ]
    )

    assert bundle.documents[0].document_type == DocumentType.COMMERCIAL_INVOICE
    assert {proof.evidence_type for proof in bundle.origin_evidence.proofs} == {
        "statement_on_origin",
        "rex",
    }
    context = _origin_context(bundle)
    assert context.proof_type == "Statement on origin"
    assert context.proof_available is None
    assert [proof.evidence_type for proof in context.proof_evidence] == [
        "statement_on_origin",
        "rex",
    ]


def test_generic_certificate_confirms_country_but_not_preferential_proof() -> None:
    """A generic certificate of origin is non-preferential country evidence only."""

    bundle = _bundle_with_supporting_origin(
        "Certificate of Origin\nCountry of Origin: Germany"
    )

    assert _normalized_line(bundle).origin_country == "DE"
    assert len(bundle.origin_evidence.proofs) == 1
    assert bundle.origin_evidence.proofs[0].value == "certificate_of_origin"
    assert bundle.origin_evidence.proofs[0].evidence_type == "other"
    context = _origin_context(bundle)
    assert context.proof_available is None
    assert context.proof_type is None
    assert context.proof_evidence == []
