"""Tests for MVP-104: robust XML parsing of declarable status.

Validates that _parse_declarable handles namespaced, unprefixed, and
malformed SOAP responses correctly, failing closed on error.
"""

import pytest

from customs_assistant.core.duty_service import TaricDutyService

NAMESPACED_TRUE = """\
<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:ns2="http://goodsNomenclatureForWS.ws.taric.dds.s/">
  <soapenv:Body>
    <ns2:goodsDescrForWsResponse>
      <ns2:declarable>true</ns2:declarable>
    </ns2:goodsDescrForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

NAMESPACED_FALSE = """\
<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:ns2="http://goodsNomenclatureForWS.ws.taric.dds.s/">
  <soapenv:Body>
    <ns2:goodsDescrForWsResponse>
      <ns2:declarable>false</ns2:declarable>
    </ns2:goodsDescrForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

UNPREFIXED_TRUE = """\
<?xml version="1.0" encoding="UTF-8"?>
<Envelope>
  <Body>
    <goodsDescrForWsResponse>
      <declarable>true</declarable>
    </goodsDescrForWsResponse>
  </Body>
</Envelope>"""

UNPREFIXED_FALSE = """\
<?xml version="1.0" encoding="UTF-8"?>
<Envelope>
  <Body>
    <goodsDescrForWsResponse>
      <declarable>false</declarable>
    </goodsDescrForWsResponse>
  </Body>
</Envelope>"""

DIFFERENT_PREFIX_TRUE = """\
<?xml version="1.0" encoding="UTF-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"
               xmlns:taric="http://goodsNomenclatureForWS.ws.taric.dds.s/">
  <soap:Body>
    <taric:goodsDescrForWsResponse>
      <taric:declarable>true</taric:declarable>
    </taric:goodsDescrForWsResponse>
  </soap:Body>
</soap:Envelope>"""

MALFORMED_XML = "<this is not valid xml<<<<>"

EMPTY_BODY_RESPONSE = """\
<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
  <soapenv:Body/>
</soapenv:Envelope>"""


@pytest.mark.parametrize(
    "label,xml,expected",
    [
        ("namespaced_true", NAMESPACED_TRUE, True),
        ("namespaced_false", NAMESPACED_FALSE, False),
        ("unprefixed_true", UNPREFIXED_TRUE, True),
        ("unprefixed_false", UNPREFIXED_FALSE, False),
        ("different_prefix_true", DIFFERENT_PREFIX_TRUE, True),
        ("empty_body", EMPTY_BODY_RESPONSE, False),
    ],
)
def test_parse_declarable_variants(label: str, xml: str, expected: bool) -> None:
    result = TaricDutyService._parse_declarable(xml)
    assert result is expected, f"{label}: expected {expected}, got {result}"


def test_namespaced_response() -> None:
    assert TaricDutyService._parse_declarable(NAMESPACED_TRUE) is True


def test_unprefixed_response() -> None:
    assert TaricDutyService._parse_declarable(UNPREFIXED_TRUE) is True


def test_malformed_xml_returns_false() -> None:
    assert TaricDutyService._parse_declarable(MALFORMED_XML) is False
