"""Reproduce SPR-075 logging hygiene for document-derived facts."""

from __future__ import annotations

import logging
import sys
from io import StringIO
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))

from customs_assistant.batch.declaration_lines import normalize_declaration_lines  # noqa: E402
from customs_assistant.batch.document_intelligence.models import (  # noqa: E402
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentType,
    GoodsDeclarationFacts,
)

SENSITIVE_COMPANY = "ACME Import GmbH"
SENSITIVE_AMOUNT = "25712.50"
SENSITIVE_SOURCE_DOCUMENT = f"{SENSITIVE_COMPANY}_certificate.pdf"
RAW_OCR_SNIPPET = f"Country of Origin: Germany\nSeller: {SENSITIVE_COMPANY}\nInvoice total {SENSITIVE_AMOUNT} EUR"


def main() -> None:
    """Run the SPR-075 logging hygiene reproduction."""

    info_logs = _capture_origin_logs(logging.INFO, _bundle_with_sensitive_origin_candidate())
    assert SENSITIVE_COMPANY not in info_logs
    assert SENSITIVE_AMOUNT not in info_logs
    assert SENSITIVE_SOURCE_DOCUMENT not in info_logs
    assert RAW_OCR_SNIPPET not in info_logs

    selected_logs = _capture_origin_logs(logging.INFO, _bundle_with_clean_origin_candidate())
    assert SENSITIVE_SOURCE_DOCUMENT not in selected_logs
    assert "origin.product_origin_selected" in selected_logs
    assert "field_path=origin.claimed_origin" in selected_logs
    assert "reason=accepted_certificate_origin_field" in selected_logs

    debug_logs = _capture_origin_logs(logging.DEBUG, _bundle_with_sensitive_origin_candidate())
    assert RAW_OCR_SNIPPET in debug_logs


def _capture_origin_logs(level: int, bundle: DeclarationFactBundle) -> str:
    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setLevel(level)
    logger = logging.getLogger("customs_assistant.batch.declaration_lines")
    previous_level = logger.level
    logger.setLevel(level)
    logger.addHandler(handler)
    try:
        normalize_declaration_lines(
            bundle,
            source_document_types={
                "certificat_origin.pdf": DocumentType.CERTIFICATE_OF_ORIGIN,
                SENSITIVE_SOURCE_DOCUMENT: DocumentType.CERTIFICATE_OF_ORIGIN,
            },
        )
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
    return stream.getvalue()


def _bundle_with_sensitive_origin_candidate() -> DeclarationFactBundle:
    return DeclarationFactBundle(
        goods=GoodsDeclarationFacts(
            lines=[
                DeclarationGoodsLine(
                    line_id="line-1",
                    description=_fact(
                        "goods.description",
                        "HDPE granules",
                        category=DeclarationFactCategory.GOODS,
                        source_document="invoice.pdf",
                        source_type=DocumentType.COMMERCIAL_INVOICE,
                    ),
                    source_document_type=DocumentType.COMMERCIAL_INVOICE,
                )
            ]
        ),
        countries=CountryDeclarationFacts(
            origin_country=_fact(
                "country.origin_country",
                RAW_OCR_SNIPPET,
                category=DeclarationFactCategory.COUNTRY,
                source_document=SENSITIVE_SOURCE_DOCUMENT,
                source_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                field_path="origin.claimed_origin",
                excerpt=RAW_OCR_SNIPPET,
            )
        ),
    )


def _bundle_with_clean_origin_candidate() -> DeclarationFactBundle:
    return DeclarationFactBundle(
        goods=GoodsDeclarationFacts(
            lines=[
                DeclarationGoodsLine(
                    line_id="line-1",
                    description=_fact(
                        "goods.description",
                        "HDPE granules",
                        category=DeclarationFactCategory.GOODS,
                        source_document="invoice.pdf",
                        source_type=DocumentType.COMMERCIAL_INVOICE,
                    ),
                    source_document_type=DocumentType.COMMERCIAL_INVOICE,
                )
            ]
        ),
        countries=CountryDeclarationFacts(
            origin_country=_fact(
                "country.origin_country",
                "Germany",
                category=DeclarationFactCategory.COUNTRY,
                source_document=SENSITIVE_SOURCE_DOCUMENT,
                source_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                field_path="origin.claimed_origin",
                excerpt="Country of Origin: Germany",
            )
        ),
    )


def _fact(
    key: str,
    value: object,
    *,
    category: DeclarationFactCategory,
    source_document: str,
    source_type: DocumentType,
    field_path: str | None = None,
    excerpt: str = "",
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.93,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                source_type=source_type.value,
                field_path=field_path or key,
                excerpt=excerpt,
                page_number=1,
                confidence=0.93,
            )
        ],
    )


if __name__ == "__main__":
    main()
