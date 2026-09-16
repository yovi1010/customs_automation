"""Synthetic TARIC duty matrix: 10-digit code + origin → official ad valorem %."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from customs_assistant.core.duty_service import (
    DeclarabilityCheckResult,
    DeclarabilityStatus,
    TaricDutyLookupOutcome,
    TaricDutyService,
)

LEAF_CODE = "8703809000"
NON_LEAF_CODE = "8703800000"


class _FakeResponse:
    """Minimal fake HTTP response for TARIC SOAP tests."""

    def __init__(
        self,
        status_code: int,
        text: str = "",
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


DECLARABLE_FALSE_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
  <soapenv:Body>
    <goodsDescrForWsResponse>
      <declarable>false</declarable>
    </goodsDescrForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

MFN_MEASURES_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
  <soapenv:Body>
    <goodsMeasForWsResponse>
      <measure>
        <validity_start_date>2010-01-01</validity_start_date>
        <validity_end_date>3000-01-01</validity_end_date>
        <regulation_id>R0123/10</regulation_id>
        <duty_rate>6.500 %</duty_rate>
        <measure_type>103</measure_type>
        <description>Third country duty</description>
        <trade_movement_code>I</trade_movement_code>
      </measure>
    </goodsMeasForWsResponse>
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
        <duty_rate>6.500 %</duty_rate>
        <measure_type>103</measure_type>
        <description>Third country duty</description>
        <trade_movement_code>I</trade_movement_code>
      </measure>
      <measure>
        <validity_start_date>2006-01-01</validity_start_date>
        <validity_end_date>3000-01-01</validity_end_date>
        <regulation_id>D0142/96</regulation_id>
        <duty_rate>0.000 %</duty_rate>
        <measure_type>106</measure_type>
        <description>Customs Union Duty</description>
        <trade_movement_code>I</trade_movement_code>
      </measure>
    </goodsMeasForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

DE_MEASURES_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
  <soapenv:Body>
    <goodsMeasForWsResponse>
      <measure>
        <validity_start_date>2010-01-01</validity_start_date>
        <validity_end_date>3000-01-01</validity_end_date>
        <regulation_id>R0456/10</regulation_id>
        <duty_rate>6.500 %</duty_rate>
        <measure_type>103</measure_type>
        <description>Third country duty</description>
        <trade_movement_code>I</trade_movement_code>
      </measure>
    </goodsMeasForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

_LOGIN_302 = _FakeResponse(
    302,
    "<html><title>Login</title></html>",
    headers={"location": "https://ecas.ec.europa.eu/cas/login"},
)
_PORT_443_302 = _FakeResponse(
    302,
    "",
    headers={
        "location": "https://ec.europa.eu:443/taxation_customs/dds2/taric/services/goods"
    },
)


def _declarable(code: str) -> DeclarabilityCheckResult:
    return DeclarabilityCheckResult(
        taric_code=code,
        is_declarable=True,
        status=DeclarabilityStatus.AVAILABLE,
    )


def _degraded(code: str) -> DeclarabilityCheckResult:
    return DeclarabilityCheckResult(
        taric_code=code,
        is_declarable=None,
        status=DeclarabilityStatus.DEGRADED,
        warning_code="taric_degraded",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("origin", "measures_xml", "expected_rate"),
    [
        ("CN", MFN_MEASURES_XML, 6.5),
        ("US", MFN_MEASURES_XML, 6.5),
        ("DE", DE_MEASURES_XML, 6.5),
        ("TR", TR_MEASURES_XML, 0.0),
    ],
)
async def test_leaf_origin_matrix_stores_official_rate(
    origin: str,
    measures_xml: str,
    expected_rate: float,
) -> None:
    service = TaricDutyService()
    service.check_declarable_status = AsyncMock(return_value=_declarable(LEAF_CODE))

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeResponse(200, measures_xml),
    ):
        evaluation = await service.get_duty_measure_evaluation(LEAF_CODE, origin)

    assert evaluation.lookup_outcome is TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
    assert evaluation.effective_rate == expected_rate


@pytest.mark.asyncio
async def test_confirmed_non_leaf_does_not_store_rate() -> None:
    service = TaricDutyService()

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeResponse(200, DECLARABLE_FALSE_XML),
    ) as post:
        evaluation = await service.get_duty_measure_evaluation(NON_LEAF_CODE, "CN")

    assert post.await_count == 1
    assert evaluation.lookup_outcome is TaricDutyLookupOutcome.PRECONDITION_FAILURE
    assert evaluation.effective_rate is None


@pytest.mark.asyncio
async def test_degraded_declarability_uses_measures_rate() -> None:
    service = TaricDutyService()
    service.check_declarable_status = AsyncMock(return_value=_degraded(LEAF_CODE))

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeResponse(200, MFN_MEASURES_XML),
    ):
        evaluation = await service.get_duty_measure_evaluation(LEAF_CODE, "CN")

    assert evaluation.lookup_outcome is TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
    assert evaluation.effective_rate == 6.5


@pytest.mark.asyncio
async def test_soap_302_then_200_stores_rate() -> None:
    service = TaricDutyService()
    service.check_declarable_status = AsyncMock(return_value=_declarable(LEAF_CODE))

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        side_effect=[_PORT_443_302, _FakeResponse(200, MFN_MEASURES_XML)],
    ) as post:
        evaluation = await service.get_duty_measure_evaluation(LEAF_CODE, "US")

    assert post.await_count == 2
    assert evaluation.lookup_outcome is TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
    assert evaluation.effective_rate == 6.5


@pytest.mark.asyncio
async def test_soap_302_login_forever_stays_empty() -> None:
    service = TaricDutyService()
    service.check_declarable_status = AsyncMock(return_value=_declarable(LEAF_CODE))

    with (
        patch(
            "httpx.AsyncClient.post",
            new_callable=AsyncMock,
            return_value=_LOGIN_302,
        ) as post,
        patch("customs_assistant.core.duty_service.asyncio.sleep", new_callable=AsyncMock),
    ):
        evaluation = await service.get_duty_measure_evaluation(LEAF_CODE, "CN")

    assert post.await_count == 2
    assert evaluation.lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE
    assert evaluation.effective_rate is None


@pytest.mark.asyncio
async def test_soap_302_maintenance_html_stays_empty() -> None:
    service = TaricDutyService()
    service.check_declarable_status = AsyncMock(return_value=_declarable(LEAF_CODE))
    maintenance = _FakeResponse(
        302,
        "<html>maintenance</html>",
        headers={
            "location": (
                "https://ec.europa.eu/taxation_customs/dds2/maintenance_DDS2-TARIC.html"
            )
        },
    )

    with (
        patch(
            "httpx.AsyncClient.post",
            new_callable=AsyncMock,
            return_value=maintenance,
        ) as post,
        patch("customs_assistant.core.duty_service.asyncio.sleep", new_callable=AsyncMock),
    ):
        evaluation = await service.get_duty_measure_evaluation(LEAF_CODE, "CN")

    assert post.await_count == 2
    assert evaluation.lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE
    assert evaluation.effective_rate is None


@pytest.mark.asyncio
async def test_soap_200_html_is_upstream_failure_not_no_measure() -> None:
    service = TaricDutyService()
    service.check_declarable_status = AsyncMock(return_value=_declarable(LEAF_CODE))

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeResponse(200, "<html><title>TARIC maintenance</title></html>"),
    ):
        evaluation = await service.get_duty_measure_evaluation(LEAF_CODE, "DE")

    assert evaluation.lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE
    assert evaluation.effective_rate is None
