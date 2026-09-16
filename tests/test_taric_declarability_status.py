"""AUDIT-V3-001 tests for structured TARIC declarability status."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from customs_assistant.core.duty_service import TaricDutyService


class _FakeHttpResponse:
    """Minimal HTTP response fixture for TARIC declarability tests."""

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
        """Raise an HTTPStatusError for failing fake responses."""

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
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:ns2="http://goodsNomenclatureForWS.ws.taric.dds.s/">
  <soapenv:Body>
    <ns2:goodsDescrForWsResponse>
      <ns2:declarable>true</ns2:declarable>
    </ns2:goodsDescrForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

DECLARABLE_FALSE_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:ns2="http://goodsNomenclatureForWS.ws.taric.dds.s/">
  <soapenv:Body>
    <ns2:goodsDescrForWsResponse>
      <ns2:declarable>false</ns2:declarable>
    </ns2:goodsDescrForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

MALFORMED_XML = "<soapenv:Envelope><soapenv:Body><declarable>true"


async def _check_declarable_status(service: TaricDutyService, code: str) -> object:
    method = getattr(service, "check_declarable_status", None)
    if method is None:
        pytest.xfail("AUDIT-V3-001 structured declarability status API is not implemented yet.")
    typed_method = method
    result = await typed_method(code)

    assert not isinstance(result, bool)
    assert hasattr(result, "is_declarable")
    assert hasattr(result, "status")
    return result


def _value(value: object) -> object:
    return getattr(value, "value", value)


def _status(result: object) -> str:
    return str(_value(getattr(result, "status"))).lower()


def _warning_signals(result: object) -> set[str]:
    raw_values: list[object] = [
        getattr(result, "status", None),
        getattr(result, "warning_code", None),
        getattr(result, "warning", None),
        getattr(result, "warning_message", None),
    ]
    warnings = getattr(result, "warnings", [])
    for warning in warnings or []:
        raw_values.extend(
            [
                getattr(warning, "code", None),
                getattr(warning, "message", None),
                getattr(warning, "detail", None),
            ]
        )
    if getattr(result, "degraded", False):
        raw_values.append("degraded")
    return {
        str(_value(value)).lower()
        for value in raw_values
        if value not in (None, "", False)
    }


def _has_degraded_warning(result: object) -> bool:
    signals = _warning_signals(result)
    return "degraded" in signals or "taric_degraded" in signals


@pytest.mark.asyncio
async def test_check_declarable_status_success_declarable() -> None:
    service = TaricDutyService()

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeHttpResponse(200, DECLARABLE_TRUE_XML),
    ):
        result = await _check_declarable_status(service, "8703809000")

    assert _status(result) in {"available", "success"}
    assert getattr(result, "is_declarable") is True
    assert not _has_degraded_warning(result)


@pytest.mark.asyncio
async def test_check_declarable_status_success_non_declarable() -> None:
    service = TaricDutyService()

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeHttpResponse(200, DECLARABLE_FALSE_XML),
    ):
        result = await _check_declarable_status(service, "8703800000")

    assert _status(result) in {"available", "success"}
    assert getattr(result, "is_declarable") is False
    assert not _has_degraded_warning(result)


@pytest.mark.asyncio
async def test_check_declarable_status_non_200_is_degraded_not_invalid() -> None:
    service = TaricDutyService()

    with (
        patch(
            "httpx.AsyncClient.post",
            new_callable=AsyncMock,
            return_value=_FakeHttpResponse(503, "service unavailable"),
        ),
        patch(
            "customs_assistant.core.duty_service.asyncio.sleep",
            new_callable=AsyncMock,
        ),
    ):
        result = await _check_declarable_status(service, "8703809000")

    assert getattr(result, "is_declarable") is None
    assert _has_degraded_warning(result)
    if hasattr(result, "status_code"):
        assert getattr(result, "status_code") == 503


@pytest.mark.asyncio
async def test_check_declarable_status_network_error_is_degraded_not_invalid() -> None:
    service = TaricDutyService()

    with (
        patch(
            "httpx.AsyncClient.post",
            new_callable=AsyncMock,
            side_effect=httpx.ConnectError("TARIC SOAP unavailable"),
        ),
        patch(
            "customs_assistant.core.duty_service.asyncio.sleep",
            new_callable=AsyncMock,
        ),
    ):
        result = await _check_declarable_status(service, "8703809000")

    assert getattr(result, "is_declarable") is None
    assert _has_degraded_warning(result)


@pytest.mark.asyncio
async def test_check_declarable_status_retries_read_timeout_then_succeeds() -> None:
    service = TaricDutyService()
    request = httpx.Request("POST", "https://example.test/taric")
    posts = AsyncMock(
        side_effect=[
            httpx.ReadTimeout("timed out", request=request),
            httpx.ReadTimeout("timed out", request=request),
            _FakeHttpResponse(200, DECLARABLE_TRUE_XML),
        ]
    )

    with (
        patch("httpx.AsyncClient.post", posts),
        patch(
            "customs_assistant.core.duty_service.asyncio.sleep",
            new_callable=AsyncMock,
        ),
    ):
        result = await _check_declarable_status(service, "3901209000")

    assert getattr(result, "is_declarable") is True
    assert posts.await_count == 3
    assert not _has_degraded_warning(result)


@pytest.mark.asyncio
async def test_check_declarable_status_follows_in_host_302_with_post() -> None:
    service = TaricDutyService()
    posts = AsyncMock(
        side_effect=[
            _FakeHttpResponse(
                302,
                headers={
                    "location": (
                        "https://ec.europa.eu/taxation_customs/dds2/taric/services/goods"
                    )
                },
            ),
            _FakeHttpResponse(200, DECLARABLE_TRUE_XML),
        ]
    )

    with patch("httpx.AsyncClient.post", posts):
        result = await _check_declarable_status(service, "3901209000")

    assert getattr(result, "is_declarable") is True
    assert posts.await_count == 2
    assert not _has_degraded_warning(result)


@pytest.mark.asyncio
async def test_check_declarable_status_follows_port_443_redirect() -> None:
    service = TaricDutyService()
    posts = AsyncMock(
        side_effect=[
            _FakeHttpResponse(
                302,
                headers={
                    "location": (
                        "https://ec.europa.eu:443/taxation_customs/dds2/taric/services/goods"
                    )
                },
            ),
            _FakeHttpResponse(200, DECLARABLE_TRUE_XML),
        ]
    )

    with patch("httpx.AsyncClient.post", posts):
        result = await _check_declarable_status(service, "8703809000")

    assert getattr(result, "is_declarable") is True
    assert posts.await_count == 2
    assert not _has_degraded_warning(result)


@pytest.mark.asyncio
async def test_check_declarable_status_does_not_follow_login_gateway() -> None:
    service = TaricDutyService()
    posts = AsyncMock(
        return_value=_FakeHttpResponse(
            302,
            "<html><title>Login</title></html>",
            headers={"location": "https://ecas.ec.europa.eu/cas/login"},
        )
    )

    with (
        patch("httpx.AsyncClient.post", posts),
        patch(
            "customs_assistant.core.duty_service.asyncio.sleep",
            new_callable=AsyncMock,
        ),
    ):
        result = await _check_declarable_status(service, "8703809000")

    assert getattr(result, "is_declarable") is None
    assert _has_degraded_warning(result)
    assert posts.await_count == 2


@pytest.mark.asyncio
async def test_check_declarable_status_html_200_is_degraded() -> None:
    service = TaricDutyService()
    posts = AsyncMock(
        return_value=_FakeHttpResponse(200, "<html><title>TARIC maintenance</title></html>")
    )

    with patch("httpx.AsyncClient.post", posts):
        result = await _check_declarable_status(service, "8703809000")

    assert getattr(result, "is_declarable") is None
    assert _has_degraded_warning(result)



@pytest.mark.asyncio
async def test_check_declarable_status_malformed_xml_is_parse_error_or_degraded() -> None:
    service = TaricDutyService()

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeHttpResponse(200, MALFORMED_XML),
    ):
        result = await _check_declarable_status(service, "8703809000")

    assert getattr(result, "is_declarable") is None
    assert _status(result) in {"parse_error", "taric_degraded"}
    assert _warning_signals(result) & {"taric_parse_error", "taric_degraded", "degraded"}


@pytest.mark.asyncio
async def test_legacy_check_declarable_fails_closed_on_non_200() -> None:
    service = TaricDutyService()

    with (
        patch(
            "httpx.AsyncClient.post",
            new_callable=AsyncMock,
            return_value=_FakeHttpResponse(503, "service unavailable"),
        ),
        patch(
            "customs_assistant.core.duty_service.asyncio.sleep",
            new_callable=AsyncMock,
        ),
    ):
        result = await service.check_declarable("8703809000")

    assert result is False


@pytest.mark.asyncio
async def test_legacy_check_declarable_fails_closed_on_network_error() -> None:
    service = TaricDutyService()

    with (
        patch(
            "httpx.AsyncClient.post",
            new_callable=AsyncMock,
            side_effect=httpx.ConnectError("TARIC SOAP unavailable"),
        ),
        patch(
            "customs_assistant.core.duty_service.asyncio.sleep",
            new_callable=AsyncMock,
        ),
    ):
        result = await service.check_declarable("8703809000")

    assert result is False


@pytest.mark.asyncio
async def test_legacy_check_declarable_fails_closed_on_malformed_xml() -> None:
    service = TaricDutyService()

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeHttpResponse(200, MALFORMED_XML),
    ):
        result = await service.check_declarable("8703809000")

    assert result is False
