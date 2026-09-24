"""Provisional valuation and duty stay useful while inputs remain unresolved."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal

import pytest
from fasthtml.common import to_xml

from app.i18n import set_lang
from app.pages.batch_flow import routes
from customs_assistant.batch.draft_duty import refresh_line_duty_from_taric
from customs_assistant.batch.draft_valuation import build_draft_valuation
from customs_assistant.batch.models import BatchJob, ProcessedLineItem
from customs_assistant.core.duty_service import DutyResult, TaricDutyLookupOutcome


class _NoMeasureDutyService:
    """Offline service response with no selected import measure."""

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
        reference_date: date | str | None = None,
        condition_evidence: object | None = None,
    ) -> DutyResult:
        _ = taric_code, origin_country, language, reference_date, condition_evidence
        return DutyResult(
            rate=None,
            source="synthetic_taric",
            lookup_outcome=TaricDutyLookupOutcome.NO_MEASURE,
        )


def test_missing_origin_keeps_invoice_line_and_duty_unresolved() -> None:
    item = ProcessedLineItem(
        line_number=1,
        line_id="line-1",
        description="Synthetic polymer granules",
        invoice_value=Decimal("125.50"),
        currency="EUR",
        quantity=Decimal("10"),
        unit="kg",
        taric_code="3901209000",
        origin_country=None,
        duty_rate=6.5,
        duty_amount=8.16,
    )

    result = asyncio.run(refresh_line_duty_from_taric(item))

    assert result is None
    assert (item.description, item.invoice_value, item.currency, item.quantity, item.unit) == (
        "Synthetic polymer granules", Decimal("125.50"), "EUR", Decimal("10"), "kg",
    )
    assert item.duty_rate is None
    assert item.duty_amount is None
    assert item.duty_treatment_review_required


def test_missing_measure_does_not_become_zero_duty() -> None:
    item = ProcessedLineItem(
        line_number=1,
        description="Synthetic metal fastener",
        taric_code="7318159500",
        origin_country="CN",
        invoice_value=100,
        currency="EUR",
        customs_value=100,
    )

    asyncio.run(
        refresh_line_duty_from_taric(item, duty_service=_NoMeasureDutyService())
    )

    assert item.duty_rate is None
    assert item.duty_amount is None
    assert item.duty_treatment_basis != "eu_origin_no_import_duty"
    assert "taric_duty" in item.missing_information


def test_provisional_value_lists_missing_inputs_and_does_not_approve_packet() -> None:
    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Synthetic goods",
        invoice_value=100,
        currency="USD",
        quantity=12,
        unit=None,
    )
    view = build_draft_valuation(item, customs_date=None)
    job = BatchJob(
        job_id="provisional-calculation",
        owner_id="owner",
        document_bundle=None,
        items=[item],
    )

    rendered = to_xml(routes._draft_body({}, job))

    assert view.total_eur is None
    assert view.missing_inputs == ("customs_date", "quantity_unit", "exchange_rate")
    assert "Calculation inputs missing" in rendered
    assert "customs date" in rendered
    assert "quantity unit" in rendered
    assert "EUR exchange rate" in rendered
    assert job.packet_review_command_log is None
    assert job.packet_snapshot_ledger is None
