"""Packing-list net/gross extraction for numbered European forms."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.packet_comparison import (
    build_packet_comparison_matrix,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyReviewer,
)


def _input(
    filename: str,
    text: str,
    document_type: DocumentType,
    role: DocumentRole,
    *,
    primary: bool = False,
) -> DocumentInput:
    return DocumentInput(
        filename=filename,
        text=text,
        is_primary=primary,
        confirmed_document_type=document_type,
        confirmed_role=role,
        reviewer_confirmed=True,
    )


def _weight_text(value: object) -> str:
    return str(value or "").replace(" ", "").casefold()


def test_numbered_form_box_headers_do_not_crash_reconciliation() -> None:
    """Numbered 13)/14) headers must resolve column roles without NameError."""

    bundle = DocumentReconciler().reconcile_text(
        "PACKING LIST\n13) Net-weight\n14) Gross-weight\n23.375,00KGS\n23.923,00KGS\n",
        filename="packing_list.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    packages = bundle.declaration_facts.packages
    assert packages.net_weight is not None
    assert packages.gross_weight is not None


def test_numbered_packing_list_uses_european_kgs_not_form_box_or_invoice_qty() -> None:
    """13) Net-weight / 14) Gross-weight with 23.375,00KGS must beat box 11 and 24750."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            _input(
                "commercial_invoice.pdf",
                """
                COMMERCIAL INVOICE
                Invoice No: PAT20240000000118
                PE - HDPE PIPE - HOSTALEN CRP100 BLACK
                Quantity 24750.0000
                Amount EUR 25.712,50
                """,
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                primary=True,
            ),
            _input(
                "packing_list.pdf",
                """
                PACKING LIST
                6) Conveyance 34 HLB 912
                10) Marks and number of PKGS
                11) Description of goods
                12) Quantity
                13) Net-weight
                14) Gross-weight
                935 BAGS ON 17 PALLETS
                PE - HDPE PIPE - HOSTALEN CRP100 BLACK
                23.375,00KGS
                23.923,00KGS
                TOTAL
                23.375,00KGS
                23.923,00KGS
                """,
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
            ),
            _input(
                "inspection_certificate.pdf",
                """
                CERTIFICATE OF ANALYSIS
                Sample weight 11 KG
                Product PE - HDPE PIPE - HOSTALEN CRP100 BLACK
                """,
                DocumentType.INSPECTION_CERTIFICATE,
                DocumentRole.SUPPORTING_GOODS_DETAIL,
            ),
        ]
    )

    packages = bundle.declaration_facts.packages
    assert packages.net_weight is not None
    assert packages.gross_weight is not None
    net_text = _weight_text(packages.net_weight.value)
    gross_text = _weight_text(packages.gross_weight.value)
    assert "23375" in net_text or "23.375,00" in net_text
    assert "23923" in gross_text or "23.923,00" in gross_text
    assert "11kg" not in gross_text
    assert "24750" not in net_text

    matrix = build_packet_comparison_matrix(
        bundle,
        consistency_report=PacketConsistencyReviewer().review(bundle),
    )
    net_field = next(field for field in matrix.fields if field.field_key == "package.net_weight")
    gross_field = next(
        field for field in matrix.fields if field.field_key == "package.gross_weight"
    )
    suggested_net = (net_field.agreed_value or net_field.suggested_option_id or "")
    if net_field.options:
        suggested = next(
            (option for option in net_field.options if option.suggested),
            net_field.options[0],
        )
        suggested_net = suggested.value_text
    suggested_gross = gross_field.agreed_value or ""
    if gross_field.options:
        suggested = next(
            (option for option in gross_field.options if option.suggested),
            gross_field.options[0],
        )
        suggested_gross = suggested.value_text
    assert "11" not in suggested_gross.split()[0]
    assert "24750" not in suggested_net.replace(" ", "")
    assert "23375" in suggested_net.replace(" ", "") or "23.375,00" in suggested_net.replace(
        " ", ""
    )
    assert "23923" in suggested_gross.replace(" ", "") or "23.923,00" in suggested_gross.replace(
        " ", ""
    )
