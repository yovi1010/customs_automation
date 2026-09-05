"""Tests for official TARIC customs-union duty measure selection."""

from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from customs_assistant.core.duty_service import TaricDutyService


class _FakeResponse:
    """Minimal fake HTTP response for TARIC SOAP tests."""

    def __init__(
        self,
        status_code: int,
        text: str,
        *,
        headers: dict[str, str] | None = None,
        url: str = "https://ec.europa.eu/taxation_customs/dds2/taric/services/goods",
    ) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self.url = url

    def raise_for_status(self) -> None:
        """Raise on HTTP errors like ``httpx.Response``."""

        if self.status_code >= 400:
            request = httpx.Request("POST", "https://example.test/taric")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=request,
                response=response,
            )


DECLARABLE_TRUE_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
  <soapenv:Body>
    <goodsDescrForWsResponse>
      <declarable>true</declarable>
    </goodsDescrForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""


TR_MEASURES_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
  <soapenv:Body>
    <goodsMeasForWsResponse>
      <measure>
        <validity_start_date>2004-01-01</validity_start_date>
        <validity_end_date>3000-01-01</validity_end_date>
        <regulation_id>R1789/03</regulation_id>
        <regulation_role_type>4</regulation_role_type>
        <duty_rate>6.500 %</duty_rate>
        <measure_type>103</measure_type>
        <description>Third country duty</description>
        <trade_movement_code>I</trade_movement_code>
      </measure>
      <measure>
        <validity_start_date>2006-01-01</validity_start_date>
        <validity_end_date>3000-01-01</validity_end_date>
        <regulation_id>D0142/96</regulation_id>
        <regulation_role_type>1</regulation_role_type>
        <duty_rate>0.000 %</duty_rate>
        <measure_type>106</measure_type>
        <description>Customs Union Duty</description>
        <trade_movement_code>I</trade_movement_code>
      </measure>
      <measure>
        <validity_start_date>2018-11-01</validity_start_date>
        <validity_end_date>3000-01-01</validity_end_date>
        <regulation_id>R1517/18</regulation_id>
        <regulation_role_type>1</regulation_role_type>
        <duty_rate>0.000 %</duty_rate>
        <measure_type>119</measure_type>
        <description>Airworthiness tariff suspension</description>
        <trade_movement_code>I</trade_movement_code>
      </measure>
    </goodsMeasForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""


def test_parse_selects_tr_customs_union_duty_before_third_country_duty() -> None:
    service = TaricDutyService()

    measure = service._parse_selected_duty_measure(TR_MEASURES_XML, origin_country="TR")

    assert measure is not None
    assert measure.measure_type_id == 106
    assert measure.description == "Customs Union Duty"
    assert measure.regulation_id == "D0142/96"
    assert measure.duty_rate == 0.0


def test_unresolved_suspensions_block_generic_base_duty_fallback() -> None:
    service = TaricDutyService()
    xml = TR_MEASURES_XML.replace(
        "<measure_type>106</measure_type>",
        "<measure_type>119</measure_type>",
        1,
    ).replace(
        "<description>Customs Union Duty</description>",
        "<description>Autonomous tariff suspension</description>",
        1,
    )

    measures = service._parse_duty_measures(xml)
    unresolved = service.evaluate_duty_measures(measures, origin_country="US")

    assert unresolved.effective_measure is None
    assert unresolved.effective_rate is None
    assert len(unresolved.conditional_measures) == 2
    assert len(unresolved.reviewer_questions) == 2
    assert service._parse_duty_rate(xml, origin_country="US") is None

    confirmed_ineligible = service.evaluate_duty_measures(
        measures,
        origin_country="US",
        condition_evidence={"suspension_eligibility": False},
    )

    assert confirmed_ineligible.effective_measure is not None
    assert confirmed_ineligible.effective_measure.measure_type_id == 103
    assert confirmed_ineligible.effective_rate == 6.5


@pytest.mark.asyncio
async def test_get_duty_rate_uses_reference_date_in_declarability_and_measure_requests() -> None:
    service = TaricDutyService()

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        side_effect=[
            _FakeResponse(200, DECLARABLE_TRUE_XML),
            _FakeResponse(200, TR_MEASURES_XML),
        ],
    ) as post:
        rate = await service.get_duty_rate(
            "3901209000",
            "TR",
            reference_date=date(2026, 6, 22),
        )

    assert rate == 0.0
    assert post.await_count == 2
    declarability_body = post.await_args_list[0].kwargs["content"]
    measures_body = post.await_args_list[1].kwargs["content"]
    assert "<goo:referenceDate>2026-06-22</goo:referenceDate>" in declarability_body
    assert "<goo:referenceDate>2026-06-22</goo:referenceDate>" in measures_body


@pytest.mark.asyncio
async def test_degraded_declarability_still_looks_up_official_duty_measures() -> None:
    """A TARIC declarability outage must not skip the measures SOAP that holds the rate."""

    from customs_assistant.core.duty_service import (
        DeclarabilityCheckResult,
        DeclarabilityStatus,
        TaricDutyLookupOutcome,
    )

    service = TaricDutyService()
    service.check_declarable_status = AsyncMock(
        return_value=DeclarabilityCheckResult(
            taric_code="3901209000",
            is_declarable=None,
            status=DeclarabilityStatus.DEGRADED,
            warning_code="taric_degraded",
        )
    )

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeResponse(200, TR_MEASURES_XML),
    ) as post:
        evaluation = await service.get_duty_measure_evaluation("3901209000", "TR")

    post.assert_awaited()
    assert evaluation.lookup_outcome is TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
    assert evaluation.effective_rate == 0.0
