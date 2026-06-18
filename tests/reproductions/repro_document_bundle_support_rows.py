"""Reproduce supporting document goods rows leaking into batch UI rows."""

from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsDeclarationFacts,
)
from tests.batch_set1_helpers import hostalen_document_bundle


def _supporting_fact(key: str, value: object) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.GOODS,
        value=value,
        confidence=0.91,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document="some_helper_custom_doc.pdf",
                source_type="customs_declaration",
                field_path=key,
                excerpt=str(value),
                page_number=1,
                confidence=0.91,
            )
        ],
    )


def main() -> None:
    bundle = hostalen_document_bundle()
    support_line = DeclarationGoodsLine(
        line_id="supporting-customs-001",
        description=_supporting_fact("goods.description", "Ticari tanimi: HOSTALEN CRP 100 BLACK"),
        hs_code=_supporting_fact("goods.hs_code", "39012090"),
        source_document_type=DocumentType.CUSTOMS_DECLARATION,
    )
    bundle = bundle.model_copy(
        update={
            "documents": [
                *bundle.documents,
                DocumentRecord(
                    filename="some_helper_custom_doc.pdf",
                    document_type=DocumentType.CUSTOMS_DECLARATION,
                    role=DocumentRole.SUPPORTING_VALUATION,
                ),
            ],
            "declaration_facts": bundle.declaration_facts.model_copy(
                update={
                    "goods": GoodsDeclarationFacts(
                        lines=[*bundle.declaration_facts.goods.lines, support_line]
                    )
                },
                deep=True,
            ),
        },
        deep=True,
    )
    source_types = {document.filename: document.document_type for document in bundle.documents}
    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types=source_types,
        primary_goods_document=bundle.primary_goods_document,
    )
    assert [line.description for line in result.lines] == [
        "PE - HDPE PIPE - HOSTALEN CRP100 BLACK"
    ]


if __name__ == "__main__":
    main()
