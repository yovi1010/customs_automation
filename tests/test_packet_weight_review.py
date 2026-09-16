"""Weight extraction, comparison, and reviewer-prompt regressions.

Covers form-caption false masses, packing-list layout variants, bill-of-lading
consignment scope, and physically impossible net > gross.
"""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.models import DocumentShipmentLinkage
from customs_assistant.batch.document_intelligence.packet_comparison import (
    ComparisonFieldStatus,
    build_packet_comparison_matrix,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyIssueType,
    PacketConsistencyReviewer,
    _weight_kg_from_value,
)
from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet


def _input(
    filename: str,
    text: str,
    document_type: DocumentType,
    role: DocumentRole,
) -> DocumentInput:
    return DocumentInput(
        filename=filename,
        text=text,
        confirmed_document_type=document_type,
        confirmed_role=role,
        reviewer_confirmed=True,
    )


def _fact(
    key: str,
    value: object,
    source_document: str,
    *,
    document_type: DocumentType | None = None,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.PACKAGE,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                field_path=key,
                excerpt=f"{value}",
                page_number=1,
                confidence=0.9,
                source_document_type=document_type,
            )
        ],
    )


def _field(matrix, field_key: str):
    return next(field for field in matrix.fields if field.field_key == field_key)


def _kg_int(value: object) -> int:
    amount = _weight_kg_from_value(value)
    assert amount is not None
    return int(amount)


def _kg(value: object) -> str:
    return str(value).upper()


CMR_TURKISH_BOX11_CAPTION = """
INTERNATIONAL CONSIGNMENT NOTE NO: CMR
1 Gönderen
PLASMAR PLASTIK VE KIMYA SAN VE DIS TIC.A.S.
2 Alacak
SAIPOL LTD
İstatistik numarası 11 Gross weight in Kg
13 Sender's instructions
"""

CMR_CAPTION_THEN_FILLED_MASS = """
INTERNATIONAL CONSIGNMENT NOTE
11 Gross weight in Kg
İstatistik numarası
22.840,00 KGS
18 BIGBAGS PVC INOVYN 267 22.840,00 GROSS
"""

CMR_GERMAN_BOX_CAPTION = """
CMR
11. Rohgewicht in kg
12. Volumen in m3
"""

PACKING_LIST_COLUMN_HEADER = """
PACKING LIST
COMMODITY DESCRIPTION NET WEIGHT TOTAL GROSS WEIGHT
PE HDPE PIPE 22.500,00 KGS 22.840,00 KGS
"""

PACKING_LIST_SPLIT_LABELS = """
PACKING LIST
Description: PE - HDPE PIPE
NET WEIGHT
22500.00
KGS
GROSS WEIGHT
22840.00
KGS
"""

PACKING_LIST_ABBREVIATED_HEADER = """
PACKING LIST
ITEM N.W. G.W.
HDPE PIPE 22500 KGS 22840 KGS
"""

PACKING_LIST_TOTAL_FOOTER = """
PACKING LIST
Item 1 50.000 KGS 51.000 KGS
Item 2 50.000 KGS 51.000 KGS
TOTAL NET WEIGHT 22.500,00 KGS TOTAL GROSS WEIGHT 22.840,00 KGS
"""

PACKING_LIST_HEADER_UNITS_ONLY = """
PACKING LIST
DESCRIPTION NET WEIGHT (KG) GROSS WEIGHT (KG)
HDPE PIPE 22500 22840
"""

PACKING_LIST_NW_GW_SLASH = """
PACKING LIST
Goods NW/GW: 22500/22840 KGS
"""

TINY_SAMPLE_PACKING_LIST = """
PACKING LIST
GROSS WEIGHT: 11 KG
NET WEIGHT: 9 KG
"""

BILL_OF_LADING_LARGER_CONSIGNMENT = """
BILL OF LADING
SHIPPER PLASMAR PLASTIK
CONSIGNEE SAIPOL LTD
NET WEIGHT 24750.0000 KGS
GROSS WEIGHT 25200.0000 KGS
SHIPMENT TOTAL | 990 BAGS
"""


def test_cmr_box_caption_is_not_eleven_kg_gross() -> None:
    """CMR box 11 printed captions must not become a 11 KG shipment mass."""

    bundle = DocumentReconciler().reconcile_text(
        CMR_TURKISH_BOX11_CAPTION,
        filename="CMR.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.CMR,
    )

    gross = bundle.declaration_facts.packages.gross_weight
    assert gross is None or "11" not in str(gross.value).split()[0]


def test_german_cmr_rohgewicht_caption_is_not_a_mass() -> None:
    """German CMR '11. Rohgewicht in kg' is a form label, not 11 kg."""

    bundle = DocumentReconciler().reconcile_text(
        CMR_GERMAN_BOX_CAPTION,
        filename="CMR.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.CMR,
    )

    packages = bundle.declaration_facts.packages
    assert packages.gross_weight is None
    assert packages.net_weight is None


def test_cmr_filled_mass_after_caption_is_extracted() -> None:
    """A real CMR cargo mass after the box caption must still be extracted."""

    bundle = DocumentReconciler().reconcile_text(
        CMR_CAPTION_THEN_FILLED_MASS,
        filename="CMR.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.CMR,
    )

    gross = bundle.declaration_facts.packages.gross_weight
    assert gross is not None
    assert "22840" in str(gross.value).replace(".", "").replace(",", "")
    assert "11 KG" not in _kg(gross.value)


def test_packing_list_split_label_layout_extracts_net_and_gross() -> None:
    """OCR that splits NET WEIGHT / amount / KGS across lines still extracts."""

    bundle = DocumentReconciler().reconcile_text(
        PACKING_LIST_SPLIT_LABELS,
        filename="packing_list.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    packages = bundle.declaration_facts.packages
    assert packages.net_weight is not None
    assert "22500" in str(packages.net_weight.value).replace(",", "")
    assert packages.gross_weight is not None
    assert "22840" in str(packages.gross_weight.value).replace(",", "")


def test_packing_list_abbreviated_nw_gw_header_extracts() -> None:
    """N.W. / G.W. column headers are treated as net and gross."""

    bundle = DocumentReconciler().reconcile_text(
        PACKING_LIST_ABBREVIATED_HEADER,
        filename="packing_list.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    packages = bundle.declaration_facts.packages
    assert packages.net_weight is not None
    assert "22500" in str(packages.net_weight.value)
    assert packages.gross_weight is not None
    assert "22840" in str(packages.gross_weight.value)


def test_packing_list_prefers_total_row_over_line_item_weights() -> None:
    """Shipment totals win over per-line bag masses on the same packing list."""

    bundle = DocumentReconciler().reconcile_text(
        PACKING_LIST_TOTAL_FOOTER,
        filename="packing_list.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    packages = bundle.declaration_facts.packages
    assert packages.net_weight is not None
    assert packages.gross_weight is not None
    assert _kg_int(packages.net_weight.value) == 22500
    assert _kg_int(packages.gross_weight.value) == 22840


def test_packing_list_header_unit_applies_to_bare_amounts() -> None:
    """When the header says (KG), data cells without a unit still extract."""

    bundle = DocumentReconciler().reconcile_text(
        PACKING_LIST_HEADER_UNITS_ONLY,
        filename="packing_list.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    packages = bundle.declaration_facts.packages
    assert packages.net_weight is not None
    assert "22500" in str(packages.net_weight.value)
    assert packages.gross_weight is not None
    assert "22840" in str(packages.gross_weight.value)


def test_packing_list_slash_nw_gw_pair_extracts() -> None:
    """Compact NW/GW: 22500/22840 KGS packing-list totals extract."""

    bundle = DocumentReconciler().reconcile_text(
        PACKING_LIST_NW_GW_SLASH,
        filename="packing_list.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    packages = bundle.declaration_facts.packages
    assert packages.net_weight is not None
    assert "22500" in str(packages.net_weight.value)
    assert packages.gross_weight is not None
    assert "22840" in str(packages.gross_weight.value)


def test_tiny_real_packing_list_weights_are_kept() -> None:
    """A genuine 11 kg sample shipment is not treated as a CMR box caption."""

    bundle = DocumentReconciler().reconcile_text(
        TINY_SAMPLE_PACKING_LIST,
        filename="packing_list.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    packages = bundle.declaration_facts.packages
    assert packages.gross_weight is not None
    assert "11" in str(packages.gross_weight.value)
    assert packages.net_weight is not None
    assert "9" in str(packages.net_weight.value)


def test_packing_list_phone_number_is_not_gross_weight() -> None:
    """Istanbul area-code telephone numbers must not become cargo mass."""

    bundle = DocumentReconciler().reconcile_text(
        """
        PACKING LIST
        13) Net-weight 14) Gross-weight
        23.375,00KGS
        23.923,00KGS
        TOTAL
        23.375,00KGS
        23.923,00KGS
        Tel: 0212 669 89 90
        """,
        filename="packing_list.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    packages = bundle.declaration_facts.packages
    assert packages.gross_weight is not None
    assert "23923" in str(packages.gross_weight.value).replace(".", "").replace(",", "")
    assert "0212" not in str(packages.gross_weight.value)
    assert packages.net_weight is not None
    assert "23375" in str(packages.net_weight.value).replace(".", "").replace(",", "")


def test_cmr_box_eleven_gross_is_not_copied_as_net() -> None:
    """CMR box 11 gross mass must not also fill net weight."""

    bundle = DocumentReconciler().reconcile_text(
        """
        CMR
        Marka ve No. Koli/paket adedi Ambalaj şekli/metodu Malın mahiyeti / cinsi
        10 Statistical number İstatistik numarası
        11 Gross weight in Kg Kg. olarak brüt ağırlık
        12 Volume in m3
        935 PACKAGES PE - HDPE PIPE
        23.923,00KGS
        """,
        filename="CMR.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.CMR,
    )

    packages = bundle.declaration_facts.packages
    assert packages.gross_weight is not None
    assert "23923" in str(packages.gross_weight.value).replace(".", "").replace(",", "")
    if packages.net_weight is not None:
        assert "23923" not in str(packages.net_weight.value).replace(".", "").replace(",", "")


def test_european_thousands_gross_is_not_treated_as_eleven() -> None:
    """11,250 KG is eleven thousand, not CMR box 11."""

    bundle = DocumentReconciler().reconcile_text(
        "CMR\nGROSS WEIGHT 11,250 KG\n",
        filename="CMR.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.CMR,
    )

    gross = bundle.declaration_facts.packages.gross_weight
    assert gross is not None
    assert "11,250" in str(gross.value) or "11250" in str(gross.value).replace(",", "")


def test_packet_asks_reviewer_when_bl_weight_exceeds_packing_and_cmr() -> None:
    """Packing list + CMR gross agreement vs larger B/L mass must be a mismatch."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _input(
                "packing_list.pdf",
                PACKING_LIST_COLUMN_HEADER,
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
            ),
            _input(
                "CMR.pdf",
                CMR_CAPTION_THEN_FILLED_MASS,
                DocumentType.CMR,
                DocumentRole.SUPPORTING_TRANSPORT,
            ),
            _input(
                "Bill_of_Landing.pdf",
                BILL_OF_LADING_LARGER_CONSIGNMENT,
                DocumentType.BILL_OF_LADING,
                DocumentRole.SUPPORTING_TRANSPORT,
            ),
        ]
    )

    consistency = PacketConsistencyReviewer().review(bundle)
    matrix = build_packet_comparison_matrix(bundle, consistency_report=consistency)
    gross = _field(matrix, "package.gross_weight")
    net = _field(matrix, "package.net_weight")

    assert gross.status == ComparisonFieldStatus.MISMATCH
    assert net.status == ComparisonFieldStatus.MISMATCH
    suggested_gross = next(option for option in gross.options if option.suggested)
    assert "22840" in suggested_gross.value_text.replace(".", "").replace(",", "")
    assert any("packing_list" in doc.lower() for doc in suggested_gross.source_documents)
    bl_option = next(
        option
        for option in gross.options
        if any("landing" in doc.lower() or "lading" in doc.lower() for doc in option.source_documents)
    )
    assert "consignment" in (bl_option.note or "").casefold() or "larger" in (bl_option.note or "").casefold()
    issue_ids = {issue.issue_id for issue in consistency.issues}
    assert any(issue_id.startswith("weight_mismatch:") or issue_id.startswith("weight_scope_mismatch:") for issue_id in issue_ids)


def test_weight_scope_mismatch_does_not_readmit_unlinked_bill_of_lading(monkeypatch) -> None:
    """An unlinked B/L must not re-enter diffs sources after shipment gating."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _input(
                "packing_list.pdf",
                PACKING_LIST_COLUMN_HEADER,
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
            ),
            _input(
                "Bill_of_Landing.pdf",
                BILL_OF_LADING_LARGER_CONSIGNMENT,
                DocumentType.BILL_OF_LADING,
                DocumentRole.SUPPORTING_TRANSPORT,
            ),
        ]
    )
    monkeypatch.setattr(
        "customs_assistant.batch.document_intelligence.packet_comparison.source_shipment_linkages",
        lambda _bundle: {
            "packing_list.pdf": DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT,
            "Bill_of_Landing.pdf": DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY,
        },
    )
    consistency = PacketConsistencyReviewer().review(bundle)
    matrix = build_packet_comparison_matrix(bundle, consistency_report=consistency)
    net = _field(matrix, "package.net_weight")
    source_docs = {source.source_document for source in net.sources}
    option_docs = {
        document
        for option in net.options
        for document in option.source_documents
    }
    assert "Bill_of_Landing.pdf" not in source_docs
    assert "Bill_of_Landing.pdf" not in option_docs


def test_net_exceeding_gross_forces_reviewer_choice() -> None:
    """Impossible net > gross must not be a silent Match, even with one source each."""

    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    bundle.declaration_facts.packages.gross_weight = _fact(
        "package.gross_weight",
        "11 KG",
        "CMR.pdf",
        document_type=DocumentType.CMR,
    )
    bundle.declaration_facts.packages.net_weight = _fact(
        "package.net_weight",
        "24750.0000 KGS",
        "Bill_of_Landing.pdf",
        document_type=DocumentType.BILL_OF_LADING,
    )
    bundle.declaration_facts.alternatives = []

    consistency = PacketConsistencyReviewer().review(bundle)
    matrix = build_packet_comparison_matrix(bundle, consistency_report=consistency)

    assert any(
        issue.issue_id == "weight_mismatch:net_exceeds_gross"
        or issue.issue_type is PacketConsistencyIssueType.WEIGHT_MISMATCH
        and "net_exceeds_gross" in issue.issue_id
        for issue in consistency.issues
    )
    assert _field(matrix, "package.gross_weight").status == ComparisonFieldStatus.MISMATCH
    assert _field(matrix, "package.net_weight").status == ComparisonFieldStatus.MISMATCH


def test_packing_list_present_without_weight_asks_about_bl_singleton() -> None:
    """If a packing list exists but yielded no mass, do not Match a B/L-only value."""

    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    bundle.declaration_facts.packages.net_weight = _fact(
        "package.net_weight",
        "24750.0000 KGS",
        "synthetic_bill_of_lading.pdf",
        document_type=DocumentType.BILL_OF_LADING,
    )
    bundle.declaration_facts.packages.gross_weight = _fact(
        "package.gross_weight",
        "25200 KGS",
        "synthetic_bill_of_lading.pdf",
        document_type=DocumentType.BILL_OF_LADING,
    )
    bundle.declaration_facts.alternatives = [
        fact
        for fact in bundle.declaration_facts.alternatives
        if not str(fact.key).startswith("package.")
    ]

    consistency = PacketConsistencyReviewer().review(bundle)
    matrix = build_packet_comparison_matrix(bundle, consistency_report=consistency)
    net = _field(matrix, "package.net_weight")
    assert net.status == ComparisonFieldStatus.MISMATCH
    assert any(issue.issue_id.startswith("weight_source_gap:") for issue in consistency.issues)


def test_mt_and_kg_cluster_as_the_same_weight() -> None:
    """23.375 MT and 23375 KG are one comparison group."""

    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    bundle.declaration_facts.packages.net_weight = _fact(
        "package.net_weight",
        "23.375 MT",
        "commercial_invoice.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
    )
    bundle.declaration_facts.alternatives = [
        _fact(
            "package.net_weight",
            "23375 KG",
            "packing_list.pdf",
            document_type=DocumentType.PACKING_LIST,
        )
    ]

    matrix = build_packet_comparison_matrix(bundle)
    field = _field(matrix, "package.net_weight")
    assert field.status == ComparisonFieldStatus.MATCH
    assert field.sources
    assert len(field.sources) >= 2


def test_goods_line_gross_weight_feeds_the_checklist() -> None:
    """A goods-row mass remains visible without becoming a shipment-total conflict."""

    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    line = bundle.declaration_facts.goods.lines[0]
    line.supporting_facts.append(
        _fact(
            "goods.gross_weight",
            "22840 KGS",
            "packing_list.pdf",
            document_type=DocumentType.PACKING_LIST,
        )
    )
    bundle.declaration_facts.packages.gross_weight = _fact(
        "package.gross_weight",
        "25200 KGS",
        "Bill_of_Landing.pdf",
        document_type=DocumentType.BILL_OF_LADING,
    )

    matrix = build_packet_comparison_matrix(bundle)
    field = _field(matrix, "package.gross_weight")
    assert field.status == ComparisonFieldStatus.NOT_CHECKED
    assert any("25200" in source.value_text for source in field.sources)
    assert not any("22840" in source.value_text for source in field.sources)
    row = _field(matrix, f"goods-line:{line.line_id}:gross_mass")
    assert any("22840" in source.value_text for source in row.sources)
    assert field.rejected_sources


def test_three_disagreeing_weights_produce_three_options() -> None:
    """Three documents with three masses become three reviewer options."""

    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    bundle.declaration_facts.packages.gross_weight = _fact(
        "package.gross_weight",
        "22840 KGS",
        "synthetic_packing_list.pdf",
        document_type=DocumentType.PACKING_LIST,
    )
    bundle.declaration_facts.alternatives = [
        _fact(
            "package.gross_weight",
            "20000 KGS",
            "CMR.pdf",
            document_type=DocumentType.CMR,
        ),
        _fact(
            "package.gross_weight",
            "24750 KGS",
            "synthetic_bill_of_lading.pdf",
            document_type=DocumentType.BILL_OF_LADING,
        ),
    ]

    consistency = PacketConsistencyReviewer().review(bundle)
    matrix = build_packet_comparison_matrix(bundle, consistency_report=consistency)
    field = _field(matrix, "package.gross_weight")
    assert field.status == ComparisonFieldStatus.MISMATCH
    assert len(field.options) == 3
    suggested = next(option for option in field.options if option.suggested)
    assert any("packing" in doc.lower() for doc in suggested.source_documents)
