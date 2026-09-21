"""Offline regressions for invoice responses seen during the VPS pilot."""

import json

import pytest

from customs_assistant.batch.document_intelligence import DocumentType, get_review_schema
from customs_assistant.batch.document_intelligence.models import (
    ExtractionRunStatus,
    SchemaExtractionResult,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)


class InvoiceResponseProvider:
    """Return synthetic JSON without contacting a provider."""

    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    async def generate(self, **kwargs: object) -> str:
        """Return the configured extraction response."""
        return json.dumps(self.payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("placement", ["across", "fields", "totals"])
@pytest.mark.parametrize("conflict", [False, True])
async def test_repeated_invoice_fields_are_reconciled_before_finalization(placement: str, conflict: bool) -> None:
    """Duplicates must neither crash nor silently select conflicting amounts."""
    first = {
        "key": "invoice.total_amount",
        "value": "120.00 EUR",
        "source_excerpt": "Invoice total 120.00 EUR",
        "confidence": 0.9,
    }
    second = {**first, "value": "150.00 EUR", "source_excerpt": "Revised total 150.00 EUR"} if conflict else dict(first)
    payload = {"document_type": "commercial_invoice", "fields": [], "totals": []}
    if placement == "across":
        payload["fields"] = [first]
        payload["totals"] = [second]
    else:
        payload[placement] = [first, second]
    agent = DocumentObjectExtractionAgent(llm_provider=InvoiceResponseProvider(payload), repair_enabled=False)
    result = await agent.extract(
        ocr_text="Invoice total 120.00 EUR\nRevised total 150.00 EUR",
        filename="synthetic.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
    )
    assert result is not None
    SchemaExtractionResult.model_validate(result.model_dump())
    selected = [*result.fields, *result.totals]
    if conflict:
        assert not selected
        assert {item.value for item in result.alternatives} == {"120.00 EUR", "150.00 EUR"}
        assert all(item.source_provenance for item in result.alternatives)
        assert any(
            issue.field_key == "invoice.total_amount" and issue.severity == "review_required"
            for issue in result.validation_issues
        )
    else:
        assert len(selected) == 1
        assert selected[0].value == "120.00 EUR"
        assert selected[0].source_provenance
    assert result.status is not ExtractionRunStatus.COMPLETE  # No goods evidence supplied.


@pytest.mark.asyncio
@pytest.mark.parametrize("ocr", ["FOBIncoterms", "IncotermsFOB"])
async def test_incoterm_glued_to_its_label_remains_source_backed(ocr: str) -> None:
    """PDF text often joins an Incoterm code and its column heading."""
    agent = DocumentObjectExtractionAgent(
        llm_provider=InvoiceResponseProvider(
            {
                "document_type": "commercial_invoice",
                "fields": [{"key": "incoterm.code", "value": "FOB", "source_excerpt": "FOB/Example Port"}],
            }
        ),
        repair_enabled=False,
    )
    result = await agent.extract(
        ocr_text=ocr,
        filename="synthetic.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
    )
    assert [(field.key, field.value) for field in result.fields] == [("incoterm.code", "FOB")]
    assert result.fields[0].source_excerpt == ocr
    assert result.fields[0].source_provenance


@pytest.mark.asyncio
@pytest.mark.parametrize("duplicate_currency", ["EUR", "USD"])
async def test_duplicate_money_uses_validated_currency_context(duplicate_currency: str) -> None:
    """Numeric and amount/currency representations agree only in the same currency."""
    agent = DocumentObjectExtractionAgent(
        llm_provider=InvoiceResponseProvider(
            {
                "document_type": "commercial_invoice",
                "fields": [
                    {"key": "currency.transaction_currency", "value": "EUR", "source_excerpt": "Currency EUR"},
                    {"key": "invoice.total_amount", "value": "120.00", "source_excerpt": "Total 120.00"},
                ],
                "totals": [
                    {
                        "key": "invoice.total_amount",
                        "value": f"120.00 {duplicate_currency}",
                        "source_excerpt": f"Other total 120.00 {duplicate_currency}",
                    }
                ],
            }
        ),
        repair_enabled=False,
    )
    result = await agent.extract(
        ocr_text=f"Currency EUR\nTotal 120.00\nOther total 120.00 {duplicate_currency}",
        filename="synthetic.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
    )
    selected = [field for field in [*result.fields, *result.totals] if field.key == "invoice.total_amount"]
    assert len(selected) == (1 if duplicate_currency == "EUR" else 0)
    if duplicate_currency == "EUR":
        assert len(selected[0].source_provenance) == 2
    else:
        assert len(result.alternatives) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("ocr", ["FOBReference", "Reference code FOB-001", "CIFIncoterms"])
async def test_unrelated_or_different_incoterm_is_not_promoted(ocr: str) -> None:
    """The glued-label repair must not accept unrelated identifiers or other terms."""
    agent = DocumentObjectExtractionAgent(
        llm_provider=InvoiceResponseProvider(
            {
                "document_type": "commercial_invoice",
                "fields": [{"key": "incoterm.code", "value": "FOB", "source_excerpt": "FOB/Example Port"}],
            }
        ),
        repair_enabled=False,
    )
    result = await agent.extract(
        ocr_text=ocr,
        filename="synthetic.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
    )
    assert not result.fields
    assert result.status is not ExtractionRunStatus.COMPLETE
