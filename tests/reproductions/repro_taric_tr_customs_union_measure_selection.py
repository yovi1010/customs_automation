"""Reproduce TR customs-union duty selection from official TARIC measures.

Before the fix, ``TaricDutyService`` parsed the first ad-valorem measure in
the SOAP response. For TARIC 3901209000 and country TR, TARIC returns the
third-country duty before the customs-union duty, so the parser selected 6.5%
instead of the official TR customs-union 0% measure.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import httpx

from customs_assistant.core.duty_service import (
    DeclarabilityCheckResult,
    DeclarabilityStatus,
    TaricDutyService,
)


class _FakeResponse:
    """Minimal async HTTP response for the TARIC SOAP fixture."""

    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text

    def raise_for_status(self) -> None:
        """Raise on HTTP errors to match ``httpx.Response`` behavior."""

        if self.status_code >= 400:
            request = httpx.Request("POST", "https://example.test/taric")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=request,
                response=response,
            )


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
    </goodsMeasForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>
"""


async def main() -> None:
    """Run the reproduction assertion."""

    service = TaricDutyService()
    service.check_declarable_status = AsyncMock(
        return_value=DeclarabilityCheckResult(
            taric_code="3901209000",
            is_declarable=True,
            status=DeclarabilityStatus.AVAILABLE,
        )
    )

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeResponse(200, TR_MEASURES_XML),
    ):
        rate = await service.get_duty_rate("3901209000", "TR")

    assert rate == 0.0, f"expected TR customs-union 0%, got {rate!r}"


if __name__ == "__main__":
    asyncio.run(main())
