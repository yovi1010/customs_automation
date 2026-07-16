"""Regression tests for freight amount source anchoring."""

from __future__ import annotations

import json

import pytest

from customs_assistant.batch.document_intelligence import DocumentType, get_review_schema
from customs_assistant.batch.document_intelligence.models import (
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaValidationIssue,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)


def test_same_row_freight_label_and_amount_anchors() -> None:
    """A freight amount on the same row as its label should anchor."""

    valid, issues = _validate_freight_amount(
        "Freight: 1,250.00 EUR",
        source_excerpt="Freight: 1,250.00 EUR",
    )

    assert not _freight_issues(issues)
    assert valid.totals[0].key == "valuation.freight_amount"
    assert valid.totals[0].source_provenance


def test_nearby_freight_label_value_window_anchors() -> None:
    """A nearby freight label and total line should anchor as one safe window."""

    valid, issues = _validate_freight_amount(
        """
        Freight forwarding invoice
        Transport service
        Total 1,250.00 EUR
        """,
        source_excerpt="Total 1,250.00 EUR",
    )

    assert not _freight_issues(issues)
    assert "Transport service" in valid.totals[0].source_excerpt
    assert "Total 1,250.00 EUR" in valid.totals[0].source_excerpt
    assert valid.totals[0].source_provenance[0].source_type == (
        "freight_label_amount_window"
    )


def test_bulgarian_freight_label_window_anchors() -> None:
    """Bulgarian transport and delivery labels should anchor freight values."""

    valid, issues = _validate_freight_amount(
        """
        Фактура за транспорт
        Доставка
        Общо 1250.00 EUR
        """,
        source_excerpt="Общо 1250.00 EUR",
    )

    assert not _freight_issues(issues)
    assert "Доставка" in valid.totals[0].source_excerpt


def test_turkish_freight_label_window_anchors() -> None:
    """Turkish nakliye/navlun labels should anchor freight values."""

    valid, issues = _validate_freight_amount(
        """
        Nakliye hizmeti
        Navlun bedeli
        Toplam 1250.00 EUR
        """,
        source_excerpt="Toplam 1250.00 EUR",
    )

    assert not _freight_issues(issues)
    assert "Nakliye" in valid.totals[0].source_excerpt


def test_visible_amount_without_freight_context_does_not_anchor() -> None:
    """A visible goods amount must not become freight without freight context."""

    valid, issues = _validate_freight_amount(
        """
        Commercial goods invoice
        Invoice total 20.700,00 EUR
        """,
        value="20700.00 EUR",
        source_excerpt="Invoice total 20.700,00 EUR",
    )

    assert valid.totals == []
    assert any(issue.field_key == "valuation.freight_amount" for issue in issues)


def test_sanitized_runtime_freight_forward_fixture_anchors() -> None:
    """Runtime-like freight forwarder text anchors 1250.00 to freight context."""

    valid, issues = _validate_freight_amount(
        """
        Freight forwarder invoice
        Ref FF-SYNTH-001
        Service description
        International transport and handling
        Amount due
        1,250.00 EUR
        """,
        source_excerpt="Amount due 1,250.00 EUR",
    )

    assert not _freight_issues(issues)
    assert valid.totals[0].value == "1250.00 EUR"
    assert "International transport" in valid.totals[0].source_excerpt
    assert "1,250.00 EUR" in valid.totals[0].source_excerpt


@pytest.mark.asyncio
async def test_text_only_unanchored_freight_skips_pre_identity_repair() -> None:
    """Unanchored freight stays reviewable until stable repair evidence exists."""

    provider = RepeatedUnanchoredFreightProvider()

    extraction = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=True,
        repair_max_attempts=1,
    ).extract(
        ocr_text="Service invoice\nAmount 1,250.00 EUR",
        filename="freight_forward.pdf",
        schema=get_review_schema(DocumentType.FREIGHT_INVOICE),
    )

    assert extraction is not None
    assert provider.calls == 1
    assert provider.repair_calls == 0
    freight_issues = _freight_issues(extraction.validation_issues)
    assert len(freight_issues) == 1
    assert "Source excerpt" in freight_issues[0].message


class RepeatedUnanchoredFreightProvider:
    """Provider that keeps returning the same unanchored freight amount."""

    def __init__(self) -> None:
        self.calls = 0
        self.repair_calls = 0

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        """Return the same invalid source excerpt for initial and repair calls."""

        self.calls += 1
        if "Repair the schema extraction JSON" in prompt:
            self.repair_calls += 1
        return json.dumps(
            {
                "document_type": "freight_invoice",
                "role": "supporting_transport",
                "totals": [
                    {
                        "key": "valuation.freight_amount",
                        "value": "1250.00 EUR",
                        "source_excerpt": "Freight total 1250.00 EUR",
                        "confidence": 0.82,
                    }
                ],
                "confidence": 0.82,
            }
        )


def _validate_freight_amount(
    ocr_text: str,
    *,
    value: str = "1250.00 EUR",
    source_excerpt: str,
) -> tuple[SchemaExtractionResult, list[SchemaValidationIssue]]:
    extraction = SchemaExtractionResult(
        document_type=DocumentType.FREIGHT_INVOICE,
        totals=[
            SchemaFieldValue(
                key="valuation.freight_amount",
                value=value,
                source_excerpt=source_excerpt,
                confidence=0.82,
            )
        ],
        confidence=0.82,
    )
    return DocumentObjectExtractionAgent(
        enabled=False,
        repair_enabled=False,
    )._validated_extraction(
        extraction,
        schema=get_review_schema(DocumentType.FREIGHT_INVOICE),
        ocr_text=ocr_text,
        filename="freight_forward.pdf",
    )


def _freight_issues(
    issues: list[SchemaValidationIssue],
) -> list[SchemaValidationIssue]:
    return [issue for issue in issues if issue.field_key == "valuation.freight_amount"]
