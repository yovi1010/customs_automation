"""Reproduce audit edge cases for OCR provenance, PSR parsing, and origin pre-checks.

Run:
    python -m pytest tests/reproductions/repro_audit_remediation_edges.py
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    GoodsLineCandidate,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.origin.deterministic_evaluator import (
    PsrCriterionType,
    parse_psr_rule,
)
from customs_assistant.origin.non_preferential_lite import (
    determine_non_preferential_origin,
)


def test_goods_extraction_payload_keeps_provenance_and_unknown_currency() -> None:
    """Goods descriptors without line value must not inherit unrelated currency."""

    bundle = DocumentBundle(
        goods_candidates=[
            GoodsLineCandidate(
                description="Orange goods",
                value=None,
                currency="EUR",
                confidence=0.88,
                provenance=[
                    EvidenceProvenance(
                        source_document="freight.pdf",
                        source_type="ocr_table",
                        field_path="goods[1]",
                        excerpt="Product 33 cartons Orange goods",
                        page_number=1,
                        table_id="T1",
                        line_number=4,
                        confidence=0.88,
                    )
                ],
                missing_information=["Commercial invoice value missing."],
                requires_confirmation=True,
            )
        ]
    )

    item = bundle.extraction_items()[0]

    assert item["currency"] == ""
    assert item["extraction_confidence"] == 0.88
    assert item["source_provenance"][0].source_document == "freight.pdf"


def test_exclusion_bearing_psr_is_not_relaxed_to_cth() -> None:
    """Unsupported ``except`` tariff-shift text must remain manual-review."""

    parsed = parse_psr_rule(
        "Manufacture from materials of any heading except that of the product.",
        hs_code="850110",
    )

    assert parsed[0].conditions[0].criterion_type == PsrCriterionType.UNSUPPORTED
    assert parsed[0].conditions[0].excluded_headings == ["product_heading"]


@pytest.mark.asyncio
async def test_non_preferential_simple_repacking_short_circuits_llm() -> None:
    """Simple repacking/labelling facts should fail conservatively before LLM."""

    llm = AsyncMock()
    llm.generate = AsyncMock(side_effect=AssertionError("LLM should not be called"))

    with patch(
        "customs_assistant.origin.non_preferential_lite.get_llm_provider",
        return_value=llm,
    ):
        result = await determine_non_preferential_origin(
            product_description="Retail packed screws",
            hs_code="7318150000",
            manufacturing_description="Goods are repacked and labelled in Germany.",
            source_country="CN",
        )

    assert result.origin_country == "undetermined"
    assert result.confidence == "low"
    assert result.manual_review_required is True
    llm.generate.assert_not_called()
