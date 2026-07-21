"""SCHEMA-001 tests for document-specific OCR verification panels."""

from __future__ import annotations

import re
from html.parser import HTMLParser

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    DetectedDocumentsPanel,
    DocumentEvidencePanel,
    _segment_eligibility_labels,
)
from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentPageSegment,
    DocumentReconciler,
    DocumentRecord,
    DocumentRole,
    DocumentTriageCandidate,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    GoodsLineCandidate,
)
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceFact,
    EvidenceProvenance,
)


def test_abstained_segment_panel_shows_alternatives_and_override_controls() -> None:
    """Low-margin triage exposes alternatives and independent type/role controls."""

    set_lang("en")
    group = DocumentTriageGroup(
        filename="mixed-support.pdf",
        document_type=DocumentType.DISPATCH_INSTRUCTION,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        confidence=0.82,
        page_range=[1],
        evidence_snippets=["DISPATCH INSTRUCTION"],
        needs_human_review=True,
        abstained=True,
        candidate_margin=0.5,
        candidates=[
            DocumentTriageCandidate(
                document_type=DocumentType.DISPATCH_INSTRUCTION,
                role=DocumentRole.SUPPORTING_TRANSPORT,
                score=7.0,
                confidence=0.82,
            ),
            DocumentTriageCandidate(
                document_type=DocumentType.PACKING_LIST,
                role=DocumentRole.SUPPORTING_PACKING,
                score=6.5,
                confidence=0.76,
            ),
        ],
    )
    panel = DetectedDocumentsPanel(
        ocr_text="DISPATCH INSTRUCTION\nPACKING LIST",
        filename="mixed-support.pdf",
        file_id=91,
        triage_result=DocumentTriageResult(
            filename="mixed-support.pdf",
            groups=[group],
            needs_human_review=True,
        ),
    )

    html = to_xml(panel)
    assert 'data-triage-abstained="true"' in html
    assert "Automatic type selection withheld" in html
    assert "Dispatch Instruction / Supporting transport" in html
    assert "Packing list / Supporting packing evidence" in html
    assert 'name="field_segment_1_document_type"' in html
    assert 'name="field_segment_1_role"' in html
    assert 'name="field_segment_1_primary" value=""' in html


def _provenance(
    source_document: str,
    field_path: str,
    excerpt: str,
) -> EvidenceProvenance:
    """Return synthetic provenance for rendered review facts."""

    return EvidenceProvenance(
        source_document=source_document,
        source_type="synthetic_ocr",
        field_path=field_path,
        excerpt=excerpt,
        page_number=1,
        confidence=0.92,
    )


def _anchor(source_document: str, key: str, excerpt: str) -> DeclarationSourceAnchor:
    """Return a synthetic declaration source anchor."""

    return DeclarationSourceAnchor(
        source_document=source_document,
        source_type="synthetic_ocr",
        field_path=key,
        excerpt=excerpt,
        page_number=1,
        confidence=0.92,
    )


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
    *,
    source_document: str,
    excerpt: str,
    label: str = "",
) -> DeclarationFact:
    """Return a synthetic declaration fact for panel rendering."""

    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        label=label or key,
        confidence=0.92,
        anchors=[_anchor(source_document, key, excerpt)],
        material=True,
    )


def _evidence_fact(
    key: str,
    value: object,
    *,
    source_document: str,
    excerpt: str,
    label: str = "",
) -> EvidenceFact:
    """Return a synthetic evidence fact for panel rendering."""

    return EvidenceFact(
        key=key,
        value=value,
        label=label or key,
        confidence=0.92,
        provenance=[_provenance(source_document, key, excerpt)],
        material=True,
    )


def _document_bundle(document_type: DocumentType, role: DocumentRole, filename: str) -> DocumentBundle:
    """Return a bundle with one synthetic document record."""

    return DocumentBundle(
        documents=[
            DocumentRecord(
                filename=filename,
                document_type=document_type,
                role=role,
                confidence=0.94,
                title=document_type.value,
            )
        ],
        primary_goods_document=(
            filename if role == DocumentRole.PRIMARY_GOODS_INVOICE else None
        ),
    )


def _render_panel(bundle: DocumentBundle, ocr_text: str, filename: str) -> str:
    """Render a document evidence panel as HTML."""

    set_lang("en")
    return to_xml(
        DocumentEvidencePanel(
            ocr_text,
            filename=filename,
            evidence_bundle=bundle,
        )
    )


def _render_panel_bg(bundle: DocumentBundle, ocr_text: str, filename: str) -> str:
    """Render a document evidence panel in Bulgarian as HTML."""

    set_lang("bg")
    return to_xml(
        DocumentEvidencePanel(
            ocr_text,
            filename=filename,
            evidence_bundle=bundle,
        )
    )


class _VisibleReviewTextParser(HTMLParser):
    """Collect text that would be visible in the default review surface."""

    _VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
    _SKIP_CLASSES = {
        "vibe-material-field-source-detail",
        "vibe-doc-line-source-detail",
        "vibe-doc-specific-hidden",
    }

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {key: value or "" for key, value in attrs}
        classes = set(attr_map.get("class", "").split())
        style = attr_map.get("style", "").replace(" ", "").casefold()
        starts_skip = (
            tag in {"script", "style"}
            or "hidden" in attr_map
            or "display:none" in style
            or bool(classes & self._SKIP_CLASSES)
        )
        if self._skip_depth or starts_skip:
            if tag not in self._VOID_TAGS:
                self._skip_depth += 1
            return
        if tag in {"div", "p", "label", "span", "li", "tr", "br"}:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth and tag not in self._VOID_TAGS:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


def _visible_review_text(html: str) -> str:
    """Return normalized text visible in the default review surface."""

    parser = _VisibleReviewTextParser()
    parser.feed(html)
    return re.sub(r"\s+", " ", " ".join(parser.parts)).strip()


def _commercial_invoice_bundle() -> DocumentBundle:
    """Return a commercial invoice bundle with financial line evidence."""

    filename = "commercial_invoice.pdf"
    bundle = _document_bundle(
        DocumentType.COMMERCIAL_INVOICE,
        DocumentRole.PRIMARY_GOODS_INVOICE,
        filename,
    )
    facts = bundle.declaration_facts
    facts.invoice.invoice_number = _fact(
        "invoice.invoice_number",
        DeclarationFactCategory.INVOICE,
        "PAT20240000000118",
        source_document=filename,
        excerpt="Invoice No: PAT20240000000118",
    )
    facts.invoice.invoice_date = _fact(
        "invoice.invoice_date",
        DeclarationFactCategory.INVOICE,
        "09.02.2024",
        source_document=filename,
        excerpt="Invoice Date: 09.02.2024",
    )
    facts.parties.seller = _fact(
        "party.seller",
        DeclarationFactCategory.PARTY,
        "PLASMAR",
        source_document=filename,
        excerpt="Seller: PLASMAR",
    )
    facts.parties.buyer = _fact(
        "party.buyer",
        DeclarationFactCategory.PARTY,
        "SAIPOL",
        source_document=filename,
        excerpt="Buyer: SAIPOL",
    )
    facts.currencies.transaction_currency = _fact(
        "currency.transaction_currency",
        DeclarationFactCategory.CURRENCY,
        "EUR",
        source_document=filename,
        excerpt="Currency: EUR",
    )
    facts.incoterms.incoterm = _fact(
        "incoterm.code",
        DeclarationFactCategory.INCOTERM,
        "DAP",
        source_document=filename,
        excerpt="DAP Sofia Incoterms 2020",
    )
    facts.incoterms.named_place = _fact(
        "incoterm.named_place",
        DeclarationFactCategory.INCOTERM,
        "Sofia",
        source_document=filename,
        excerpt="DAP Sofia Incoterms 2020",
    )
    facts.invoice.goods_value = _fact(
        "invoice.goods_value",
        DeclarationFactCategory.INVOICE,
        "25712.50 EUR",
        source_document=filename,
        excerpt="Goods value EUR 25,712.50",
    )
    facts.invoice.total_amount = _fact(
        "invoice.total_amount",
        DeclarationFactCategory.INVOICE,
        "25712.50 EUR",
        source_document=filename,
        excerpt="Total EUR 25,712.50",
    )
    bundle.goods_candidates.append(
        GoodsLineCandidate(
            description="PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
            value=25712.50,
            currency="EUR",
            quantity=23.375,
            unit="MT",
            source_document_type=DocumentType.COMMERCIAL_INVOICE,
            confidence=0.94,
            provenance=[
                _provenance(
                    filename,
                    "goods.line_items[1]",
                    "PE-HDPE PIPE - HOSTALEN CRP100 BLACK 23.375 MT EUR 1,100.00/MT EUR 25,712.50",
                )
            ],
        )
    )
    return bundle


def _origin_bundle(
    document_type: DocumentType,
    *,
    proof_type: str,
    filename: str,
) -> DocumentBundle:
    """Return an origin evidence bundle for A.TR or COO review panels."""

    bundle = _document_bundle(document_type, DocumentRole.SUPPORTING_ORIGIN, filename)
    facts = bundle.declaration_facts
    facts.parties.exporter = _fact(
        "party.exporter",
        DeclarationFactCategory.PARTY,
        "PLASMAR",
        source_document=filename,
        excerpt="Exporter: PLASMAR",
    )
    facts.parties.consignee = _fact(
        "party.consignee",
        DeclarationFactCategory.PARTY,
        "SAIPOL",
        source_document=filename,
        excerpt="Consignee: SAIPOL",
    )
    facts.countries.dispatch_country = _fact(
        "country.dispatch_country",
        DeclarationFactCategory.COUNTRY,
        "Turkiye",
        source_document=filename,
        excerpt="Country of exportation: Turkiye",
    )
    facts.countries.destination_country = _fact(
        "country.destination_country",
        DeclarationFactCategory.COUNTRY,
        "Bulgaria",
        source_document=filename,
        excerpt="Country of destination: Bulgaria",
    )
    facts.countries.origin_country = _fact(
        "country.origin_country",
        DeclarationFactCategory.COUNTRY,
        "Germany",
        source_document=filename,
        excerpt="Country of origin: Germany",
    )
    bundle.origin_evidence.proof_type = _evidence_fact(
        "origin.proof_type",
        proof_type,
        source_document=filename,
        excerpt=f"{proof_type} certificate no ATR-2026-001",
    )
    bundle.origin_evidence.dispatch_country = _evidence_fact(
        "country.dispatch_country",
        "Turkiye",
        source_document=filename,
        excerpt="Country of exportation: Turkiye",
    )
    bundle.origin_evidence.claimed_origin = _evidence_fact(
        "country.origin_country",
        "Germany",
        source_document=filename,
        excerpt="Country of origin: Germany",
    )
    return bundle


def _transport_bundle() -> DocumentBundle:
    """Return a transport bundle with route, equipment, and package facts."""

    filename = "Bill_of_Landing.pdf"
    bundle = _document_bundle(
        DocumentType.BILL_OF_LADING,
        DocumentRole.SUPPORTING_TRANSPORT,
        filename,
    )
    facts = bundle.declaration_facts
    facts.reference_numbers.transport_reference = _fact(
        "reference.transport_reference",
        DeclarationFactCategory.REFERENCE_NUMBER,
        "BL-TEST-100",
        source_document=filename,
        excerpt="B/L No: BL-TEST-100",
    )
    facts.transport.route_from = _fact(
        "transport.route_from",
        DeclarationFactCategory.TRANSPORT,
        "Ambarli",
        source_document=filename,
        excerpt="Port of Loading: Ambarli",
    )
    facts.transport.route_to = _fact(
        "transport.route_to",
        DeclarationFactCategory.TRANSPORT,
        "Burgas",
        source_document=filename,
        excerpt="Port of Discharge: Burgas",
    )
    facts.transport.carrier = _fact(
        "transport.carrier",
        DeclarationFactCategory.TRANSPORT,
        "Maersk",
        source_document=filename,
        excerpt="Carrier: Maersk",
    )
    facts.transport.vessel_or_vehicle = _fact(
        "transport.vessel_or_vehicle",
        DeclarationFactCategory.TRANSPORT,
        "Example Vessel",
        source_document=filename,
        excerpt="Vessel: Example Vessel",
    )
    facts.transport.container_number = _fact(
        "transport.container_number",
        DeclarationFactCategory.TRANSPORT,
        "MSKU1234567",
        source_document=filename,
        excerpt="Container No: MSKU1234567",
    )
    facts.packages.package_count = _fact(
        "package.package_count",
        DeclarationFactCategory.PACKAGE,
        "20 bundles",
        source_document=filename,
        excerpt="Packages: 20 bundles",
    )
    facts.packages.gross_weight = _fact(
        "package.gross_weight",
        DeclarationFactCategory.PACKAGE,
        "24.100 MT",
        source_document=filename,
        excerpt="Gross weight: 24.100 MT",
    )
    return bundle


def _packing_bundle() -> DocumentBundle:
    """Return a packing list bundle with package and goods row evidence."""

    filename = "packing_list.pdf"
    bundle = _document_bundle(
        DocumentType.PACKING_LIST,
        DocumentRole.SUPPORTING_PACKING,
        filename,
    )
    facts = bundle.declaration_facts
    facts.packages.package_count = _fact(
        "package.package_count",
        DeclarationFactCategory.PACKAGE,
        "20 bundles",
        source_document=filename,
        excerpt="Packages: 20 bundles",
    )
    facts.packages.net_weight = _fact(
        "package.net_weight",
        DeclarationFactCategory.PACKAGE,
        "23.375 MT",
        source_document=filename,
        excerpt="Net weight: 23.375 MT",
    )
    facts.packages.gross_weight = _fact(
        "package.gross_weight",
        DeclarationFactCategory.PACKAGE,
        "24.100 MT",
        source_document=filename,
        excerpt="Gross weight: 24.100 MT",
    )
    facts.alternatives.append(
        _fact(
            "reference.invoice_number",
            DeclarationFactCategory.REFERENCE_NUMBER,
            "PAT20240000000118",
            source_document=filename,
            excerpt="Invoice reference: PAT20240000000118",
            label="Invoice reference",
        )
    )
    bundle.goods_candidates.append(
        GoodsLineCandidate(
            description="PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
            quantity=23.375,
            unit="MT",
            source_document_type=DocumentType.PACKING_LIST,
            confidence=0.9,
            provenance=[
                _provenance(
                    filename,
                    "packing.goods_rows[1]",
                    "PE-HDPE PIPE - HOSTALEN CRP100 BLACK packages 20 net 23.375 MT gross 24.100 MT",
                )
            ],
        )
    )
    return bundle


def test_commercial_invoice_panel_shows_financial_line_items_totals_and_primary_state() -> None:
    """Commercial invoice review should use structured fields instead of body text."""

    html = _render_panel(
        _commercial_invoice_bundle(),
        "COMMERCIAL INVOICE\nPAT20240000000118\nPE-HDPE PIPE - HOSTALEN CRP100 BLACK",
        "commercial_invoice.pdf",
    )
    visible = _visible_review_text(html)

    assert "PAT20240000000118" in html
    assert "09.02.2024" in html
    assert "PLASMAR" in html
    assert "SAIPOL" in html
    assert "DAP" in html
    assert "PE-HDPE PIPE - HOSTALEN CRP100 BLACK" in html
    assert "23.375" in html
    assert "25,712.50" in html or "25712.5" in html
    assert "Commercial invoice verification" not in visible
    assert "Invoice numberPAT20240000000118" not in visible
    assert "DescriptionQuantityUnit priceAmount" not in visible
    assert 'name="field_primary_goods_invoice"' in html
    assert "Totals Reconciliation" in html


def test_commercial_invoice_panel_uses_compact_review_metadata_not_raw_debug_text() -> None:
    """Commercial invoice review should not expose provenance as body-copy noise."""

    html = _render_panel(
        _commercial_invoice_bundle(),
        "COMMERCIAL INVOICE\nPAT20240000000118\nPE-HDPE PIPE - HOSTALEN CRP100 BLACK",
        "commercial_invoice.pdf",
    )
    visible = _visible_review_text(html)

    assert "vibe-material-field-chip confidence" in html
    assert "vibe-material-field-source-detail" in html
    assert 'data-source-page="1"' in html
    assert "Source confidence" in html
    assert "commercial_invoice.pdf#pages=1" not in html
    assert "Field confidence92%commercial_invoice.pdf" not in html
    assert "Field confidence" not in visible
    assert "86%flattened-invoice-lines" not in visible
    assert "Изходен ред" not in visible
    assert "flattened-invoice-lines" not in visible
    assert "PE-HDPE PIPE - HOSTALEN CRP100 BLACK 23.375 MT EUR 1,100.00/MT" not in visible


def test_bulgarian_review_controls_hide_source_keys_and_translate_states() -> None:
    """Bulgarian review controls should not leak backend source ids or English states."""

    html = _render_panel_bg(
        _commercial_invoice_bundle(),
        "COMMERCIAL INVOICE\nPAT20240000000118\nPE-HDPE PIPE - HOSTALEN CRP100 BLACK",
        "commercial_invoice.pdf",
    )
    visible = _visible_review_text(html)

    assert "78%flattened-invoice-lines" not in visible
    assert "78%Изходен ред" not in visible
    assert "flattened-invoice-lines" not in visible
    assert "Изходен ред" not in visible
    assert ">Review<" not in html
    assert ">Verified<" not in html
    assert ">Corrected<" not in html
    assert ">Unusable<" not in html
    assert 'data-material-field-state-control="true"' in html
    assert 'type="hidden" name="field_material_' in html
    assert "За преглед" not in html
    assert "Потвърдено" not in html
    assert "Коригирано" not in html
    assert "Неизползваемо" not in html
    assert "INCOTERM NAMED PLACE" not in html
    assert "Място по Инкотермс" in html


def test_empty_prompt_noise_field_does_not_render_floating_review_metadata() -> None:
    """Prompt-noise values should not leave orphaned review controls in the grid."""

    bundle = _origin_bundle(
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        proof_type="A.TR",
        filename="A_TR.pdf",
    )
    bundle.declaration_facts.parties.exporter = _fact(
        "party.exporter",
        DeclarationFactCategory.PARTY,
        "Exporter (Name, full address, country)",
        source_document="A_TR.pdf",
        excerpt="Exporter (Name, full address, country)",
    )

    html = _render_panel_bg(
        bundle,
        "A.TR\nExporter (Name, full address, country)",
        "A_TR.pdf",
    )
    visible = _visible_review_text(html)

    assert "Exporter (Name, full address, country)" not in visible
    assert "field_material_party_exporter_state" not in html


def test_commercial_invoice_panel_blocks_balance_acceptance_for_malformed_lines() -> None:
    """Malformed header-only rows should not invite accepting a balance mismatch."""

    bundle = _commercial_invoice_bundle()
    bundle.goods_candidates.clear()
    bundle.goods_candidates.append(
        GoodsLineCandidate(
            description="of Goods",
            value=None,
            currency="EUR",
            quantity=None,
            unit="",
            source_document_type=DocumentType.COMMERCIAL_INVOICE,
            confidence=0.82,
            requires_confirmation=True,
            missing_information=["review commercial invoice, quantity, and goods value before valuation"],
            provenance=[
                _provenance(
                    "commercial_invoice.pdf",
                    "goods.line_items[1]",
                    "13) Description of Goods",
                )
            ],
        )
    )

    html = _render_panel(
        bundle,
        "COMMERCIAL INVOICE\n13) Description of Goods\nTOTAL EUR 25,712.50",
        "commercial_invoice.pdf",
    )

    assert "Line items need review" in html
    assert "data-line-items-blocked=\"true\"" in html
    assert "Accept difference" not in html


def test_atr_panel_differs_from_certificate_of_origin_and_warns_about_limitations() -> None:
    """A.TR review should not look like generic country-origin proof review."""

    atr_html = _render_panel(
        _origin_bundle(
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
            proof_type="A.TR",
            filename="A_TR.pdf",
        ),
        "A.TR MOVEMENT CERTIFICATE\nATR-2026-001\nExporter PLASMAR\nConsignee SAIPOL",
        "A_TR.pdf",
    )
    coo_html = _render_panel(
        _origin_bundle(
            DocumentType.CERTIFICATE_OF_ORIGIN,
            proof_type="Certificate of Origin",
            filename="certificat_origin.pdf",
        ),
        "CERTIFICATE OF ORIGIN\nCountry of origin Germany\nChamber of Commerce",
        "certificat_origin.pdf",
    )

    assert atr_html != coo_html
    assert "A.TR" in atr_html
    assert "Turkiye" in atr_html
    assert "Bulgaria" in atr_html
    assert "PLASMAR" in atr_html
    assert "SAIPOL" in atr_html
    assert "movement/free-circulation evidence" in atr_html
    assert "movement/free-circulation evidence" not in coo_html
    assert "origin-country evidence" in coo_html


def test_atr_panel_does_not_render_invoice_goods_line_controls() -> None:
    """A.TR review should stay movement-certificate specific, even with goods-like text."""

    bundle = _origin_bundle(
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        proof_type="A.TR",
        filename="A_TR.pdf",
    )
    bundle.goods_candidates.append(
        GoodsLineCandidate(
            description="of goods",
            value=None,
            currency="",
            quantity=None,
            unit="",
            source_document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
            confidence=0.72,
            provenance=[
                _provenance(
                    "A_TR.pdf",
                    "atr.box_10",
                    "Marks and numbers; number and kind of packages; description of goods",
                )
            ],
        )
    )

    html = _render_panel(
        bundle,
        "A.TR MOVEMENT CERTIFICATE\nMarks and numbers; description of goods",
        "A_TR.pdf",
    )

    assert "vibe-doc-line-grid" not in html
    assert "Financial line-item table" not in html
    assert "Line items" not in html


def test_atr_panel_filters_invoice_and_transport_confirmation_warnings() -> None:
    """A.TR review should not show invoice-value or transport-goods blockers."""

    bundle = _origin_bundle(
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        proof_type="A.TR",
        filename="A_TR.pdf",
    )
    bundle.missing_information.append("commercial_invoice_value")
    bundle.confirmation_requests.append(
        ConfirmationRequest(
            confirmation_id="confirm_goods_from_supporting_document",
            field_key="goods.description",
            proposed_value="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
            question=(
                "Confirm that the product description found in the "
                "supporting transport document is classifiable goods."
            ),
        )
    )

    html = _render_panel(
        bundle,
        "A.TR MOVEMENT CERTIFICATE\nPE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        "A_TR.pdf",
    )
    visible = _visible_review_text(html)

    assert "commercial invoice value" not in visible.casefold()
    assert "supporting transport document" not in visible


def test_ignored_service_invoice_panel_filters_goods_invoice_warnings() -> None:
    """Ignored service invoices should not show goods invoice blockers."""

    filename = "custom_import_inv.pdf"
    bundle = _document_bundle(
        DocumentType.SERVICE_INVOICE,
        DocumentRole.IGNORE,
        filename,
    )
    bundle.missing_information.append("commercial_invoice_value")
    bundle.confirmation_requests.append(
        ConfirmationRequest(
            confirmation_id="confirm_goods_from_supporting_document",
            field_key="goods.description",
            proposed_value="Customs representation",
            question=(
                "Confirm that the product description found in the "
                "supporting transport document is classifiable goods."
            ),
        )
    )

    html = _render_panel(
        bundle,
        "ФАКТУРА\nМитническо представителство",
        filename,
    )
    visible = _visible_review_text(html)

    assert "commercial invoice value" not in visible.casefold()
    assert "supporting transport document" not in visible


def test_invoice_panel_does_not_inherit_origin_proof_from_other_document() -> None:
    """Document preview should not show proof labels from another source document."""

    invoice_filename = "commercial_invoice.pdf"
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename=invoice_filename,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentRecord(
                filename="origin_certificate.pdf",
                document_type=DocumentType.PROOF_OF_ORIGIN,
                role=DocumentRole.SUPPORTING_ORIGIN,
            ),
        ],
        primary_goods_document=invoice_filename,
    )
    bundle.origin_evidence.proof_type = _evidence_fact(
        "origin.proof_type",
        "EUR.1",
        source_document="origin_certificate.pdf",
        excerpt="Movement certificate EUR.1",
    )

    html = _render_panel(
        bundle,
        "COMMERCIAL INVOICE\nGoods value EUR 1000",
        invoice_filename,
    )

    assert "EUR.1" not in html


def test_live_ocr_atr_panel_uses_form_values_instead_of_label_text() -> None:
    """A.TR form OCR should surface certificate, party, and country values."""

    bundle = _document_bundle(
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentRole.SUPPORTING_ORIGIN,
        "A_TR.pdf",
    )
    html = _render_panel(
        bundle,
        """
        DOLASIM BELGESI MOVEMENT CERTIFICATE
        Exporter (Name, full address, country)
        PLASMAR PLASTIK VE KIMYA SANAYI VE DIS TICARET A.S.
        Country of exportation
        TURKIYE
        A.TR NO: G 1156424
        Consignee (Name, full address, country)
        SAIPOL LTD
        Country of destination (1)
        BULGARIA
        Customs endorsement
        """,
        "A_TR.pdf",
    )

    visible = _visible_review_text(html)

    assert "(Name, full address, country)" not in html
    assert "(Name, full address, country)" not in visible


def test_certificate_of_origin_panel_shows_origin_authority_and_limitations() -> None:
    """Certificate of Origin review should expose non-preferential origin proof fields."""

    html = _render_panel(
        _origin_bundle(
            DocumentType.CERTIFICATE_OF_ORIGIN,
            proof_type="Certificate of Origin",
            filename="certificat_origin.pdf",
        ),
        "CERTIFICATE OF ORIGIN\nCountry of origin Germany\nIssued by Chamber of Commerce",
        "certificat_origin.pdf",
    )

    assert "Certificate of Origin" in html
    assert "Germany" in html
    assert "PLASMAR" in html
    assert "SAIPOL" in html
    assert "origin-country evidence" in html
    assert "movement/free-circulation evidence" not in html


def test_transport_panel_shows_route_reference_carrier_equipment_and_weights() -> None:
    """Transport document review should be route/equipment oriented."""

    html = _render_panel(
        _transport_bundle(),
        "BILL OF LADING\nB/L No BL-TEST-100\nPort of Loading Ambarli\nPort of Discharge Burgas",
        "Bill_of_Landing.pdf",
    )

    assert "BL-TEST-100" in html
    assert "Ambarli" in html
    assert "Burgas" in html
    assert "Maersk" in html
    assert "Example Vessel" in html
    assert "MSKU1234567" in html
    assert "20 bundles" in html
    assert "24.100 MT" in html
    assert "Route from" in html
    assert "Transport reference" in html
    assert "Vessel / vehicle" in html


def test_transit_panel_shows_supporting_goods_and_customs_prior_code() -> None:
    """Transit documents should expose support facts without becoming invoices."""

    set_lang("bg")
    filename = "transit_item_list.pdf"
    bundle = _document_bundle(
        DocumentType.TRANSIT_ITEM_LIST,
        DocumentRole.SUPPORTING_TRANSPORT,
        filename,
    )
    html = _render_panel_bg(
        bundle,
        """
        TRANSIT KALEM LISTESI
        MRN 24TR34310000063606
        PE - HDPE PIPE - HOSTALEN CRP100 BLACK
        Esya Kodu 39012090
        Gross weight 23923 KGS
        """,
        filename,
    )

    assert "PE - HDPE PIPE - HOSTALEN CRP100 BLACK" in html
    assert "39012090" in html
    assert "HS/CN КОД НА ДОКУМЕНТА" in html
    assert "23" in html or "23923" in html
    set_lang("en")


def test_transit_segment_label_explains_supporting_use() -> None:
    """Transit segment badge should explain downstream supporting use."""

    labels = _segment_eligibility_labels(
        DocumentPageSegment(
            segment_id="bundle-p2",
            source_file_id=12,
            parent_filename="bundle.pdf",
            filename="bundle.pdf#pages=2",
            text="TRANSIT KALEM LISTESI\nEsya Kodu 39012090",
            document_type=DocumentType.TRANSIT_ITEM_LIST,
            role=DocumentRole.SUPPORTING_TRANSPORT,
            confidence=0.8,
            page_range=[2],
        )
    )

    assert "Not eligible as primary goods invoice" in labels
    assert "Supports transport and customs-prior classification evidence" in labels


def test_live_ocr_cmr_panel_extracts_route_carrier_vehicle_and_weight() -> None:
    """CMR OCR should not show label-noise as transport reference."""

    bundle = _document_bundle(
        DocumentType.CMR,
        DocumentRole.SUPPORTING_TRANSPORT,
        "CMR.pdf",
    )
    html = _render_panel(
        bundle,
        """
        CMR
        3 Place of delivery of the goods
        SOFIA / BULGARIA
        4 Place and Date of taking over the goods
        ISTANBUL
        TURKIYE 12.02.2024
        16 Carrier (name, address, country)
        RUYA TRANS
        18 Carrier's reservations and observations
        34 HLB 912
        935 PACKAGES
        PE - HDPE PIPE - HOSTALEN CRP100 BLACK
        23.923,00KGS
        """,
        "CMR.pdf",
    )

    assert "harika" not in html
    assert "(name, address, country)" not in html


def test_packing_list_panel_shows_package_weights_goods_rows_and_invoice_reference() -> None:
    """Packing list review should focus on package and weight evidence."""

    html = _render_panel(
        _packing_bundle(),
        "PACKING LIST\nInvoice reference PAT20240000000118\n20 bundles\nNet 23.375 MT",
        "packing_list.pdf",
    )

    assert "20 bundles" in html
    assert "23.375 MT" in html
    assert "24.100 MT" in html
    assert "PE-HDPE PIPE - HOSTALEN CRP100 BLACK" in html
    assert "PAT20240000000118" in html
    assert "Package count" in html
    assert "Net weight" in html
    assert "Gross weight" in html
    assert "Invoice reference" in html


def test_live_ocr_packing_panel_extracts_weights_reference_and_product_row() -> None:
    """Packing-list OCR fallbacks should keep package evidence compact and useful."""

    bundle = _document_bundle(
        DocumentType.PACKING_LIST,
        DocumentRole.SUPPORTING_PACKING,
        "packing_list.pdf",
    )
    html = _render_panel(
        bundle,
        """
        PACKING LIST
        INVOICE NO: PAT20240000000118 DATE: 09.02.2024
        PE - HDPE PIPE - HOSTALEN CRP100 BLACK
        935 BAGS ON 17 PALLETS
        NET WEIGHT
        23.375,00KGS
        GROSS WEIGHT
        23.923,00KGS
        """,
        "packing_list.pdf",
    )

    assert 'data-document-panel="packing_list"' in html
    assert "PAT20240000000118" in html
    assert "17 PALLETS" in html
    assert "23.375,00 KGS" in html
    assert "23.923,00 KGS" in html
    assert "PE - HDPE PIPE - HOSTALEN CRP100 BLACK" in html
    assert "of Goods" not in html


def test_segment_invoice_panel_extracts_split_form_line_goods_row() -> None:
    """Triaged invoice segment panels should recover split-line invoice rows."""

    ocr_text = """
    13) Description of Goods
    14) Quantity/unit
    15) Unit-price
    16) Amount
    DELIVERY TERMS: DAP SOFIA,BULGARIA,INCOTERMS 2020
    PE - HDPE PIPE - HOSTALEN CRP100 BLACK
    23,375 MT
    EUR 1.100,00 /MT
    EUR 25.712,50
    """
    triage_result = DocumentTriageResult(
        filename="commercial_invoice.pdf",
        groups=[
            DocumentTriageGroup(
                filename="commercial_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.92,
                page_range=[1],
                evidence_snippets=["Description of Goods"],
            )
        ],
    )

    set_lang("bg")
    authoritative_bundle = DocumentReconciler().reconcile_text(
        ocr_text,
        filename="commercial_invoice.pdf#pages=1",
        source_type="ocr_segment",
    )
    html = to_xml(
        DocumentEvidencePanel(
            ocr_text,
            filename="commercial_invoice.pdf",
            file_id=222,
            evidence_bundle=authoritative_bundle,
            triage_result=triage_result,
        )
    )

    assert "PE - HDPE PIPE - HOSTALEN CRP100 BLACK" in html
    assert "25,712.50 EUR" in html
    assert "В суровия текст има данни" not in html
