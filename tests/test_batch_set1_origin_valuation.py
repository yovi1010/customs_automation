"""SET_1 origin and valuation regression tests."""

from __future__ import annotations

from decimal import Decimal

import pytest

from customs_assistant.batch.document_intelligence import DocumentType
from customs_assistant.batch.document_intelligence.source_priority import source_priority_for_field
from customs_assistant.batch.models import ItemStatus
from customs_assistant.batch.valuation import BatchValuator

from .batch_set1_helpers import load_decision, load_facts, segment_for
from .test_batch_valuation_readiness import _hostalen_item, _job, _orchestrator, _set1_bundle


def test_set1_origin_selects_germany_and_does_not_infer_turkey_from_atr() -> None:
    """Certificate-of-origin evidence controls product origin; A.TR remains movement evidence."""

    facts = load_facts()
    decision = load_decision()

    assert facts.normalized_origin_country == "DE"
    assert decision.origin.normalized_origin_country == "DE"
    assert "certificate" in decision.origin.basis.lower()
    assert "Turkey" in decision.origin.not_origin_country

    atr_evidence = [evidence for evidence in facts.origin_evidence if evidence.evidence_kind == "movement"]
    assert atr_evidence
    assert all(not evidence.used_for_origin_country for evidence in atr_evidence)
    assert all("movement" in evidence.legal_function.lower() for evidence in atr_evidence)


def test_set1_origin_source_priority_keeps_certificate_of_origin_above_atr() -> None:
    """Product-origin fields prefer certificates of origin over A.TR movement documents."""

    priority = source_priority_for_field("country.origin_country")
    assert priority.index(DocumentType.CERTIFICATE_OF_ORIGIN) == 0
    assert DocumentType.ATR_MOVEMENT_CERTIFICATE not in priority


def test_set1_atr_document_is_visible_but_not_origin_proof() -> None:
    """A.TR source documents remain audit-visible with the correct legal function."""

    atr = segment_for("A_TR.pdf")

    assert atr.legal_function is not None
    assert "movement" in atr.legal_function.lower()
    assert "free-circulation" in atr.legal_function.lower()
    assert "not product-origin proof" in atr.legal_function.lower()


@pytest.mark.asyncio
async def test_set1_valuation_computes_customs_value_without_sale_for_export_blocker() -> None:
    """Aligned invoice and shipment evidence allow Method A and a populated customs value."""

    result = await BatchValuator(_orchestrator()).valuate_item(
        _hostalen_item(),
        job=_job(document_bundle=_set1_bundle()),
    )

    assert result.status is not ItemStatus.REQUIRES_INPUT
    assert result.customs_value == 25712.50
    assert result.valuation_method_used == "Method A - Transaction Value"
    assert not any("sale_for_export" in value for value in result.missing_information)
    assert result.declaration_valuation_worksheet is not None
    notes = result.declaration_valuation_worksheet.valuation_result.notes
    assert any("no separable post-border deduction" in note for note in notes)
    assert any("custom_import_inv.pdf" in note for note in notes)


@pytest.mark.asyncio
async def test_set1_valuation_still_blocks_when_buyer_and_destination_alignment_is_missing() -> None:
    """The regression does not suppress genuine Method A filing blockers."""

    result = await BatchValuator(_orchestrator()).valuate_item(
        _hostalen_item(),
        job=_job(document_bundle=_set1_bundle(include_buyer=False, include_destination=False)),
    )

    assert result.status is ItemStatus.REQUIRES_INPUT
    assert result.customs_value == 25712.50
    assert result.duty_rate == 0.0
    assert any("sale_for_export" in value for value in result.missing_information)


def test_set1_expected_valuation_excludes_service_invoice_and_keeps_dap_warning_non_blocking() -> None:
    """Expected decision records the broker/service invoice exclusion and DAP warning."""

    decision = load_decision()

    assert decision.valuation.customs_value == Decimal("25712.50")
    assert decision.valuation.currency == "EUR"
    assert decision.valuation.valuation_method == "Method A - Transaction Value"
    assert "custom_import_inv.pdf" in decision.valuation.excluded_documents
    assert decision.readiness.valuation_blockers == []
    assert any("DAP" in warning for warning in decision.valuation.warnings)
