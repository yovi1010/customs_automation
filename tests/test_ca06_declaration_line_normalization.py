"""CA-06 regression tests for invoice-table declaration line normalization."""

from __future__ import annotations

from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationMissingSourceWarning,
    DeclarationSourceAnchor,
    DocumentType,
    GoodsDeclarationFacts,
    IncotermDeclarationFacts,
    InvoiceDeclarationFacts,
    PackageDeclarationFacts,
)


def _fact(
    key: str,
    value: str,
    *,
    source_document: str = "commercial_invoice.pdf",
    row_number: int = 1,
    category: DeclarationFactCategory = DeclarationFactCategory.GOODS,
) -> DeclarationFact:
    """Build a sourced synthetic fact."""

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
                excerpt=f"{key}: {value}",
                page_number=1,
                row_number=row_number,
                line_number=row_number,
                confidence=0.9,
            )
        ],
    )


def _line(
    line_id: str,
    description: str,
    *,
    source_document: str = "commercial_invoice.pdf",
    row_number: int = 1,
    document_type: DocumentType = DocumentType.COMMERCIAL_INVOICE,
    quantity: str | None = "1",
    unit: str | None = "MT",
    value: str | None = "100.00 EUR",
    currency: str | None = "EUR",
    package_count: str | None = None,
) -> DeclarationGoodsLine:
    """Build one synthetic goods row."""

    return DeclarationGoodsLine(
        line_id=line_id,
        description=_fact(
            "goods.description",
            description,
            source_document=source_document,
            row_number=row_number,
        ),
        quantity=(
            _fact(
                "goods.quantity",
                quantity,
                source_document=source_document,
                row_number=row_number,
            )
            if quantity is not None
            else None
        ),
        unit=(
            _fact("goods.unit", unit, source_document=source_document, row_number=row_number)
            if unit is not None
            else None
        ),
        value=(
            _fact("goods.value", value, source_document=source_document, row_number=row_number)
            if value is not None
            else None
        ),
        currency=(
            _fact(
                "goods.currency",
                currency,
                source_document=source_document,
                row_number=row_number,
            )
            if currency is not None
            else None
        ),
        package_count=(
            _fact(
                "goods.package_count",
                package_count,
                source_document=source_document,
                row_number=row_number,
                category=DeclarationFactCategory.PACKAGE,
            )
            if package_count is not None
            else None
        ),
        source_document_type=document_type,
        confidence=0.9,
    )


def test_primary_invoice_scope_matches_same_parent_segment_names() -> None:
    """Invoice lines should not be discarded by base-vs-segment filename drift."""

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "invoice-line-001",
                        "Soap Noodles 80/20",
                        source_document="COMMERCIAL INVOICE.pdf",
                        quantity="22000",
                        unit="KG",
                        value="18581.20 USD",
                        currency="USD",
                    )
                ]
            )
        ),
        source_document_types={
            "COMMERCIAL INVOICE.pdf": DocumentType.COMMERCIAL_INVOICE,
            "COMMERCIAL INVOICE.pdf#pages=1": DocumentType.COMMERCIAL_INVOICE,
        },
        primary_goods_document="COMMERCIAL INVOICE.pdf#pages=1",
        primary_invoice_scope_documents=["COMMERCIAL INVOICE.pdf#pages=1"],
    )

    assert [line.description for line in result.lines] == ["Soap Noodles 80/20"]
    assert result.lines[0].quantity == 22000.0
    assert result.lines[0].unit == "KG"


def test_package_only_ibc_row_is_suppressed_and_attached_as_packaging() -> None:
    """IBC/DRUMS package rows must not become separate Chapter 3923 candidates."""

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "invoice-line-001",
                        "phosphoric acid 85%",
                        quantity="24000",
                        unit="KG",
                        value="41859.00 USD",
                        currency="USD",
                    ),
                    _line(
                        "invoice-line-002",
                        "/24 IBC DRUMS",
                        row_number=2,
                        quantity="24",
                        unit="PCS",
                        value=None,
                        currency=None,
                    ),
                ]
            )
        ),
        source_document_types={"commercial_invoice.pdf": DocumentType.COMMERCIAL_INVOICE},
        primary_goods_document="commercial_invoice.pdf",
    )

    assert [line.description for line in result.lines] == ["phosphoric acid 85%"]
    assert result.source_line_ids_in_scope == ("invoice-line-001",)
    assert result.lines[0].package_count == "24"
    assert result.lines[0].package_type == "/24 IBC DRUMS"


def test_credit_note_damage_row_does_not_create_goods_line() -> None:
    """Credit-note adjustment rows stay out of declaration goods lines."""

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "invoice-line-001",
                        "Soap Noodles 80/20",
                        source_document="COMMERCIAL INVOICE.pdf#pages=1",
                        quantity="22000",
                        unit="KG",
                        value="18700.00 USD",
                        currency="USD",
                    ),
                    _line(
                        "credit-line-001",
                        "Damage",
                        source_document="COMMERCIAL INVOICE.pdf#pages=2",
                        row_number=2,
                        document_type=DocumentType.CREDIT_NOTE,
                        quantity=None,
                        unit=None,
                        value="-118.80 USD",
                        currency="USD",
                    ),
                ]
            )
        ),
        source_document_types={
            "COMMERCIAL INVOICE.pdf#pages=1": DocumentType.COMMERCIAL_INVOICE,
            "COMMERCIAL INVOICE.pdf#pages=2": DocumentType.CREDIT_NOTE,
        },
        primary_goods_document="COMMERCIAL INVOICE.pdf#pages=1",
        primary_invoice_scope_documents=[
            "COMMERCIAL INVOICE.pdf#pages=1",
            "COMMERCIAL INVOICE.pdf#pages=2",
        ],
    )

    assert [line.description for line in result.lines] == ["Soap Noodles 80/20"]


def test_border_incoterm_total_rows_do_not_create_goods_lines() -> None:
    """CFR/CIP/CPT invoice total footers stay out of declaration goods lines."""

    for label in ("Total CFR", "Total CIP", "Total CPT"):
        result = normalize_declaration_lines(
            DeclarationFactBundle(
                goods=GoodsDeclarationFacts(
                    lines=[
                        _line(
                            "invoice-line-001",
                            "Synthetic resin",
                            value="1000.00 USD",
                            currency="USD",
                        ),
                        _line(
                            "invoice-total-001",
                            label,
                            row_number=2,
                            quantity=None,
                            unit=None,
                            value="1050.00 USD",
                            currency="USD",
                        ),
                    ]
                )
            ),
            source_document_types={"commercial_invoice.pdf": DocumentType.COMMERCIAL_INVOICE},
            primary_goods_document="commercial_invoice.pdf",
        )

        assert [line.description for line in result.lines] == ["Synthetic resin"]


def test_bare_terminal_product_line_is_not_suppressed_as_service_charge() -> None:
    """A terse Terminal goods row stays, while terminal handling remains service."""

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "goods-001",
                        "Terminal",
                        quantity="10",
                        unit="PCS",
                        value="1000.00 USD",
                        currency="USD",
                    ),
                    _line(
                        "goods-002",
                        "Terminal handling service",
                        row_number=2,
                        quantity="1",
                        unit="EA",
                        value="50.00 USD",
                        currency="USD",
                    ),
                ]
            )
        ),
        source_document_types={"commercial_invoice.pdf": DocumentType.COMMERCIAL_INVOICE},
        primary_goods_document="commercial_invoice.pdf",
    )

    assert [line.description for line in result.lines] == ["Terminal"]
    assert result.lines[0].quantity == 10.0
    assert result.lines[0].value == "1000.00 USD"


def test_suppressed_charge_with_reused_segment_line_id_blocks_total_override() -> None:
    """Suppressed rows from another segment must not be skipped by line ID only."""

    invoice_total = _fact(
        "invoice.total_amount",
        "1,050.00 USD",
        source_document="commercial_invoice.pdf#pages=2",
        row_number=3,
        category=DeclarationFactCategory.INVOICE,
    )
    invoice_total.anchors[0].excerpt = "Total 1,050.00 USD"

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(total_amount=invoice_total),
            incoterms=IncotermDeclarationFacts(
                incoterm=_fact(
                    "incoterms.incoterm",
                    "CIF",
                    source_document="commercial_invoice.pdf#pages=1",
                    row_number=1,
                    category=DeclarationFactCategory.INCOTERM,
                )
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "goods-001",
                        "Synthetic resin",
                        source_document="commercial_invoice.pdf#pages=1",
                        value="1000.00 USD",
                        currency="USD",
                    ),
                    _line(
                        "goods-001",
                        "Local import handling service",
                        source_document="commercial_invoice.pdf#pages=2",
                        row_number=2,
                        quantity="1",
                        unit="EA",
                        value="50.00 USD",
                        currency="USD",
                    ),
                ]
            ),
        ),
        source_document_types={
            "commercial_invoice.pdf#pages=1": DocumentType.COMMERCIAL_INVOICE,
            "commercial_invoice.pdf#pages=2": DocumentType.COMMERCIAL_INVOICE,
        },
        primary_goods_document="commercial_invoice.pdf#pages=1",
        primary_invoice_scope_documents=[
            "commercial_invoice.pdf#pages=1",
            "commercial_invoice.pdf#pages=2",
        ],
    )

    assert [line.description for line in result.lines] == ["Synthetic resin"]
    assert result.lines[0].value == "1000.00 USD"


def test_suppressed_charge_with_reused_same_page_line_id_blocks_total_override() -> None:
    """Same-page duplicate line IDs must not hide suppressed service rows."""

    invoice_total = _fact(
        "invoice.total_amount",
        "1,050.00 USD",
        source_document="commercial_invoice.pdf#pages=1",
        row_number=3,
        category=DeclarationFactCategory.INVOICE,
    )
    invoice_total.anchors[0].excerpt = "Total 1,050.00 USD"

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(total_amount=invoice_total),
            incoterms=IncotermDeclarationFacts(
                incoterm=_fact(
                    "incoterms.incoterm",
                    "CIF",
                    source_document="commercial_invoice.pdf#pages=1",
                    row_number=1,
                    category=DeclarationFactCategory.INCOTERM,
                )
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "goods-001",
                        "Synthetic resin",
                        source_document="commercial_invoice.pdf#pages=1",
                        value="1000.00 USD",
                        currency="USD",
                    ),
                    _line(
                        "goods-001",
                        "Local import handling service",
                        source_document="commercial_invoice.pdf#pages=1",
                        row_number=2,
                        quantity="1",
                        unit="EA",
                        value="50.00 USD",
                        currency="USD",
                    ),
                ]
            ),
        ),
        source_document_types={
            "commercial_invoice.pdf#pages=1": DocumentType.COMMERCIAL_INVOICE,
        },
        primary_goods_document="commercial_invoice.pdf#pages=1",
        primary_invoice_scope_documents=["commercial_invoice.pdf#pages=1"],
    )

    assert [line.description for line in result.lines] == ["Synthetic resin"]
    assert result.lines[0].value == "1000.00 USD"


def test_missing_line_value_with_suppressed_charge_does_not_use_total() -> None:
    """Missing product line values must not inherit service-inclusive totals."""

    invoice_total = _fact(
        "invoice.total_amount",
        "1,050.00 USD",
        source_document="commercial_invoice.pdf#pages=1",
        row_number=3,
        category=DeclarationFactCategory.INVOICE,
    )
    invoice_total.anchors[0].excerpt = "Total CIF 1,050.00 USD"

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(total_amount=invoice_total),
            incoterms=IncotermDeclarationFacts(
                incoterm=_fact(
                    "incoterms.incoterm",
                    "CIF",
                    source_document="commercial_invoice.pdf#pages=1",
                    row_number=1,
                    category=DeclarationFactCategory.INCOTERM,
                )
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "goods-001",
                        "Synthetic resin",
                        source_document="commercial_invoice.pdf#pages=1",
                        value=None,
                        currency="USD",
                    ),
                    _line(
                        "goods-002",
                        "Local import handling service",
                        source_document="commercial_invoice.pdf#pages=1",
                        row_number=2,
                        quantity="1",
                        unit="EA",
                        value="50.00 USD",
                        currency="USD",
                    ),
                ]
            ),
        ),
        source_document_types={
            "commercial_invoice.pdf#pages=1": DocumentType.COMMERCIAL_INVOICE,
        },
        primary_goods_document="commercial_invoice.pdf#pages=1",
        primary_invoice_scope_documents=["commercial_invoice.pdf#pages=1"],
    )

    assert [line.description for line in result.lines] == ["Synthetic resin"]
    assert result.lines[0].value is None


def test_unrelated_suppressed_charge_does_not_block_selected_invoice_total() -> None:
    """Suppressed financial rows outside the selected invoice scope are ignored."""

    invoice_total = _fact(
        "invoice.total_amount",
        "1,050.00 USD",
        source_document="primary_invoice.pdf#pages=1",
        row_number=3,
        category=DeclarationFactCategory.INVOICE,
    )
    invoice_total.anchors[0].excerpt = "Total 1,050.00 USD"

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(total_amount=invoice_total),
            incoterms=IncotermDeclarationFacts(
                incoterm=_fact(
                    "incoterms.incoterm",
                    "CIF",
                    source_document="primary_invoice.pdf#pages=1",
                    row_number=1,
                    category=DeclarationFactCategory.INCOTERM,
                )
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "goods-001",
                        "Synthetic resin",
                        source_document="primary_invoice.pdf#pages=1",
                        value="1000.00 USD",
                        currency="USD",
                    ),
                    _line(
                        "goods-001",
                        "Local import handling service",
                        source_document="unrelated_invoice.pdf#pages=1",
                        row_number=2,
                        quantity="1",
                        unit="EA",
                        value="50.00 USD",
                        currency="USD",
                    ),
                ]
            ),
        ),
        source_document_types={
            "primary_invoice.pdf#pages=1": DocumentType.COMMERCIAL_INVOICE,
            "unrelated_invoice.pdf#pages=1": DocumentType.COMMERCIAL_INVOICE,
        },
        primary_goods_document="primary_invoice.pdf#pages=1",
        primary_invoice_scope_documents=["primary_invoice.pdf#pages=1"],
    )

    assert [line.description for line in result.lines] == ["Synthetic resin"]
    assert result.lines[0].value == "1,050.00 USD"


def test_excluded_same_pdf_segment_charge_does_not_block_selected_total() -> None:
    """Page-scoped invoice scopes must ignore excluded same-PDF service pages."""

    invoice_total = _fact(
        "invoice.total_amount",
        "1,050.00 USD",
        source_document="commercial_invoice.pdf#pages=1",
        row_number=3,
        category=DeclarationFactCategory.INVOICE,
    )
    invoice_total.anchors[0].excerpt = "Total 1,050.00 USD"

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(total_amount=invoice_total),
            incoterms=IncotermDeclarationFacts(
                incoterm=_fact(
                    "incoterms.incoterm",
                    "CIF",
                    source_document="commercial_invoice.pdf#pages=1",
                    row_number=1,
                    category=DeclarationFactCategory.INCOTERM,
                )
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "goods-001",
                        "Synthetic resin",
                        source_document="commercial_invoice.pdf#pages=1",
                        value="1000.00 USD",
                        currency="USD",
                    ),
                    _line(
                        "goods-001",
                        "Local import handling service",
                        source_document="commercial_invoice.pdf#pages=2",
                        row_number=2,
                        quantity="1",
                        unit="EA",
                        value="50.00 USD",
                        currency="USD",
                    ),
                ]
            ),
        ),
        source_document_types={
            "commercial_invoice.pdf#pages=1": DocumentType.COMMERCIAL_INVOICE,
            "commercial_invoice.pdf#pages=2": DocumentType.COMMERCIAL_INVOICE,
        },
        primary_goods_document="commercial_invoice.pdf#pages=1",
        primary_invoice_scope_documents=["commercial_invoice.pdf#pages=1"],
    )

    assert [line.description for line in result.lines] == ["Synthetic resin"]
    assert result.lines[0].value == "1,050.00 USD"


def test_excluded_invoice_incoterm_does_not_promote_plain_selected_total() -> None:
    """Header incoterm evidence must come from the selected invoice scope."""

    invoice_total = _fact(
        "invoice.total_amount",
        "1,050.00 USD",
        source_document="selected_invoice.pdf#pages=1",
        row_number=3,
        category=DeclarationFactCategory.INVOICE,
    )
    invoice_total.anchors[0].excerpt = "Total 1,050.00 USD"

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(total_amount=invoice_total),
            incoterms=IncotermDeclarationFacts(
                incoterm=_fact(
                    "incoterms.incoterm",
                    "CIF",
                    source_document="excluded_invoice.pdf#pages=1",
                    row_number=1,
                    category=DeclarationFactCategory.INCOTERM,
                )
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "goods-001",
                        "Synthetic resin",
                        source_document="selected_invoice.pdf#pages=1",
                        value="1000.00 USD",
                        currency="USD",
                    ),
                ]
            ),
        ),
        source_document_types={
            "selected_invoice.pdf#pages=1": DocumentType.COMMERCIAL_INVOICE,
            "excluded_invoice.pdf#pages=1": DocumentType.COMMERCIAL_INVOICE,
        },
        primary_goods_document="selected_invoice.pdf#pages=1",
        primary_invoice_scope_documents=["selected_invoice.pdf#pages=1"],
    )

    assert [line.description for line in result.lines] == ["Synthetic resin"]
    assert result.lines[0].value == "1000.00 USD"


def test_unanchored_incoterm_does_not_promote_scoped_plain_total() -> None:
    """Scoped invoice totals require anchored incoterm evidence."""

    invoice_total = _fact(
        "invoice.total_amount",
        "1,050.00 USD",
        source_document="selected_invoice.pdf#pages=1",
        row_number=3,
        category=DeclarationFactCategory.INVOICE,
    )
    invoice_total.anchors[0].excerpt = "Total 1,050.00 USD"

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(total_amount=invoice_total),
            incoterms=IncotermDeclarationFacts(
                incoterm=DeclarationFact(
                    key="incoterms.incoterm",
                    category=DeclarationFactCategory.INCOTERM,
                    value="CIF",
                    confidence=0.9,
                    material=True,
                )
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "goods-001",
                        "Synthetic resin",
                        source_document="selected_invoice.pdf#pages=1",
                        value="1000.00 USD",
                        currency="USD",
                    ),
                ]
            ),
        ),
        source_document_types={
            "selected_invoice.pdf#pages=1": DocumentType.COMMERCIAL_INVOICE,
        },
        primary_goods_document="selected_invoice.pdf#pages=1",
        primary_invoice_scope_documents=["selected_invoice.pdf#pages=1"],
    )

    assert [line.description for line in result.lines] == ["Synthetic resin"]
    assert result.lines[0].value == "1000.00 USD"


def test_five_invoice_grade_rows_remain_distinct_declaration_lines() -> None:
    """Multi-row invoice tables keep each product-grade row."""

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(f"invoice-line-{index:03d}", f"EPS Grade {index}", row_number=index)
                    for index in range(1, 6)
                ]
            )
        ),
        source_document_types={"commercial_invoice.pdf": DocumentType.COMMERCIAL_INVOICE},
        primary_goods_document="commercial_invoice.pdf",
    )

    assert [line.description for line in result.lines] == [
        "EPS Grade 1",
        "EPS Grade 2",
        "EPS Grade 3",
        "EPS Grade 4",
        "EPS Grade 5",
    ]


def test_supporting_document_line_requires_primary_invoice_or_reviewer_promotion() -> None:
    """Supporting rows may be rescue candidates but must not create declaration rows."""

    result = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "supporting-line-001",
                        "Soap Noodles 80/20",
                        source_document="packing_list.pdf",
                        document_type=DocumentType.PACKING_LIST,
                        quantity="22000",
                        unit="KG",
                        value=None,
                        currency=None,
                    )
                ]
            )
        ),
        source_document_types={"packing_list.pdf": DocumentType.PACKING_LIST},
    )

    assert result.lines == []
    assert any(
        isinstance(warning, DeclarationMissingSourceWarning)
        and warning.field_key == "goods.line_items"
        for warning in result.missing_source_warnings
    )


def test_single_document_level_hs_code_propagates_to_all_invoice_rows() -> None:
    """A single document-level HS code applies to all invoice table rows."""

    hs_fact = DeclarationFact(
        key="goods.document_hs_code",
        category=DeclarationFactCategory.GOODS,
        value="3903110000",
        confidence=0.88,
        material=True,
        anchors=[],
    )
    result = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(
                lines=[
                    _line("invoice-line-001", "EPS Grade A", row_number=1),
                    _line("invoice-line-002", "EPS Grade B", row_number=2),
                ]
            ),
            alternatives=[hs_fact],
        ),
        source_document_types={"commercial_invoice.pdf": DocumentType.COMMERCIAL_INVOICE},
        primary_goods_document="commercial_invoice.pdf",
    )

    assert [line.description for line in result.lines] == ["EPS Grade A", "EPS Grade B"]
    for line in result.lines:
        assert line.classification_evidence is not None
        assert {
            code.normalized_code for code in line.classification_evidence.document_hs_codes
        } == {"3903110000"}


def test_multi_line_invoice_does_not_copy_packing_list_shipment_totals() -> None:
    """Packing-list consignment totals stay off distinct invoice goods rows."""

    packing = "packing_list.pdf"
    result = normalize_declaration_lines(
        DeclarationFactBundle(
            goods=GoodsDeclarationFacts(
                lines=[
                    _line(
                        "invoice-line-001",
                        "PHOSPHORIC ACID 85% FOOD GRADE 13.3MT/380DRUMS",
                        quantity="13.3",
                        unit="MT",
                        value="10773.00 USD",
                        currency="USD",
                        package_count="380",
                    ),
                    _line(
                        "invoice-line-002",
                        "PHOSPHORIC ACID 85% FOOD GRADE 39.6MT/24 IBC DRUMS",
                        row_number=2,
                        quantity="39.6",
                        unit="MT",
                        value="31086.00 USD",
                        currency="USD",
                        package_count="24",
                    ),
                ]
            ),
            packages=PackageDeclarationFacts(
                package_count=_fact(
                    "package.package_count",
                    "404",
                    source_document=packing,
                    category=DeclarationFactCategory.PACKAGE,
                ),
                net_weight=_fact(
                    "package.net_weight",
                    "52900.00 KGS",
                    source_document=packing,
                    category=DeclarationFactCategory.PACKAGE,
                ),
                gross_weight=_fact(
                    "package.gross_weight",
                    "54838.00 KGS",
                    source_document=packing,
                    category=DeclarationFactCategory.PACKAGE,
                ),
            ),
        ),
        source_document_types={
            "commercial_invoice.pdf": DocumentType.COMMERCIAL_INVOICE,
            packing: DocumentType.PACKING_LIST,
        },
        primary_goods_document="commercial_invoice.pdf",
    )

    assert [line.package_count for line in result.lines] == ["380", "24"]
    assert [line.net_mass for line in result.lines] == ["13300 kg", "39600 kg"]
    assert [line.gross_mass for line in result.lines] == [None, None]
    assert all(line.package_count != "404" for line in result.lines)
    assert all("52900" not in (line.net_mass or "") for line in result.lines)
    assert all("54838" not in (line.gross_mass or "") for line in result.lines)
