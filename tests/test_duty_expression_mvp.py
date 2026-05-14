"""Tests for MVP-204: Specific & compound duty expression parser.

Validates that:
- EUR per 100 kg specific duties are parsed correctly.
- Combined ad valorem + specific (compound) duties are displayed properly.
- Specific duty computation works when a matching quantity is provided.
"""

import pytest
from decimal import Decimal

from customs_assistant.core.duty_expression import (
    DutyExpression,
    DutyType,
    compute_specific_duty,
    display_duty_expression,
    format_duty_expression_with_guidance,
    parse_duty_expression_from_measure,
    parse_all_duty_expressions,
)


# ---------------------------------------------------------------------------
# XML fixtures for parsing tests
# ---------------------------------------------------------------------------

SPECIFIC_DUTY_XML = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
  <soapenv:Body>
    <goo:goodsMeasForWsResponse>
      <goo:measure>
        <goo:measureTypeId>103</goo:measureTypeId>
        <goo:duty_rate>0</goo:duty_rate>
        <goo:measure_components>
          <goo:duty_amount>203.3</goo:duty_amount>
          <goo:monetary_unit_code>EUR</goo:monetary_unit_code>
          <goo:measurement_unit_code>DTN</goo:measurement_unit_code>
        </goo:measure_components>
      </goo:measure>
    </goo:goodsMeasForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

ADVALOREM_ONLY_XML = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
  <soapenv:Body>
    <goo:goodsMeasForWsResponse>
      <goo:measure>
        <goo:measureTypeId>103</goo:measureTypeId>
        <goo:measure_components>
          <goo:duty_amount>12.5</goo:duty_amount>
        </goo:measure_components>
      </goo:measure>
    </goo:goodsMeasForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

COMPOUND_DUTY_XML = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
  <soapenv:Body>
    <goo:goodsMeasForWsResponse>
      <goo:measure>
        <goo:measureTypeId>103</goo:measureTypeId>
        <goo:duty_rate>0</goo:duty_rate>
        <goo:measure_components>
          <goo:duty_amount>12.5</goo:duty_amount>
        </goo:measure_components>
        <goo:measure_components>
          <goo:duty_amount>53.4</goo:duty_amount>
          <goo:monetary_unit_code>EUR</goo:monetary_unit_code>
          <goo:measurement_unit_code>DTN</goo:measurement_unit_code>
        </goo:measure_components>
      </goo:measure>
    </goo:goodsMeasForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

SPECIFIC_WITH_QUALIFIER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
  <soapenv:Body>
    <goo:goodsMeasForWsResponse>
      <goo:measure>
        <goo:measureTypeId>103</goo:measureTypeId>
        <goo:measure_components>
          <goo:duty_amount>15.50</goo:duty_amount>
          <goo:monetary_unit_code>EUR</goo:monetary_unit_code>
          <goo:measurement_unit_code>KGM</goo:measurement_unit_code>
          <goo:measurement_unit_qualifier_code>A</goo:measurement_unit_qualifier_code>
        </goo:measure_components>
      </goo:measure>
    </goo:goodsMeasForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

NO_DUTY_XML = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
  <soapenv:Body>
    <goo:goodsMeasForWsResponse>
      <goo:measure>
        <goo:measureTypeId>103</goo:measureTypeId>
      </goo:measure>
    </goo:goodsMeasForWsResponse>
  </soapenv:Body>
</soapenv:Envelope>"""


class TestDutyExpressionParsing:
    def test_parses_eur_per_100kg(self) -> None:
        expressions = parse_all_duty_expressions(SPECIFIC_DUTY_XML)
        assert len(expressions) == 1
        expr = expressions[0]
        assert expr.duty_type == DutyType.SPECIFIC
        assert expr.specific_amount == Decimal("203.3")
        assert expr.specific_currency == "EUR"
        assert expr.specific_unit == "100 kg"
        assert expr.advalorem_pct is None

    def test_advalorem_only(self) -> None:
        expressions = parse_all_duty_expressions(ADVALOREM_ONLY_XML)
        assert len(expressions) == 1
        expr = expressions[0]
        assert expr.duty_type == DutyType.AD_VALOREM
        assert expr.advalorem_pct == Decimal("12.5")
        assert expr.specific_amount is None

    def test_combined_advalorem_plus_specific_displayed(self) -> None:
        expressions = parse_all_duty_expressions(COMPOUND_DUTY_XML)
        assert len(expressions) == 1
        expr = expressions[0]
        assert expr.duty_type == DutyType.COMPOUND
        assert expr.advalorem_pct == Decimal("12.5")
        assert expr.specific_amount == Decimal("53.4")
        assert expr.specific_currency == "EUR"
        assert expr.specific_unit == "100 kg"
        display = display_duty_expression(expr)
        assert "12.5%" in display
        assert "53.4 EUR" in display

    def test_specific_with_qualifier(self) -> None:
        expressions = parse_all_duty_expressions(SPECIFIC_WITH_QUALIFIER_XML)
        assert len(expressions) == 1
        expr = expressions[0]
        assert expr.duty_type == DutyType.SPECIFIC
        assert expr.specific_amount == Decimal("15.50")
        assert expr.specific_currency == "EUR"
        assert expr.specific_unit is not None
        assert "100 kg" in expr.specific_unit

    def test_no_duty_components_returns_empty(self) -> None:
        expressions = parse_all_duty_expressions(NO_DUTY_XML)
        assert len(expressions) == 0

    def test_malformed_xml_returns_empty(self) -> None:
        expressions = parse_all_duty_expressions("<not valid xml>>>")
        assert len(expressions) == 0

    def test_duplicate_measures_deduplicated(self) -> None:
        xml = SPECIFIC_DUTY_XML.replace(
            "</goo:goodsMeasForWsResponse>",
            """</goo:goodsMeasForWsResponse>
            <goo:goodsMeasForWsResponse2>
              <goo:measure>
                <goo:measureTypeId>104</goo:measureTypeId>
                <goo:measure_components>
                  <goo:duty_amount>203.3</goo:duty_amount>
                  <goo:monetary_unit_code>EUR</goo:monetary_unit_code>
                  <goo:measurement_unit_code>DTN</goo:measurement_unit_code>
                </goo:measure_components>
              </goo:measure>
            </goo:goodsMeasForWsResponse2>""",
        )
        expressions = parse_all_duty_expressions(xml)
        raw_texts = [e.raw_text for e in expressions]
        assert len(raw_texts) == len(set(raw_texts)), "Duplicate duty expressions should be deduplicated"


class TestComputeSpecificDuty:
    def test_compute_when_quantity_provided(self) -> None:
        expr = DutyExpression(
            duty_type=DutyType.SPECIFIC,
            specific_amount=Decimal("203.3"),
            specific_currency="EUR",
            specific_unit="100 kg",
            raw_text="203.3 EUR/100 kg",
        )
        result = compute_specific_duty(expr, Decimal("500"), "kg")
        assert result is not None
        assert result == Decimal("1016.5")

    def test_compute_compound_specific_portion(self) -> None:
        expr = DutyExpression(
            duty_type=DutyType.COMPOUND,
            advalorem_pct=Decimal("12.5"),
            specific_amount=Decimal("53.4"),
            specific_currency="EUR",
            specific_unit="100 kg",
            raw_text="12.5 % + 53.4 EUR/100 kg",
        )
        result = compute_specific_duty(expr, Decimal("200"), "kg")
        assert result is not None
        assert result == Decimal("106.8")

    def test_compute_returns_none_for_advalorem(self) -> None:
        expr = DutyExpression(
            duty_type=DutyType.AD_VALOREM,
            advalorem_pct=Decimal("12.5"),
            raw_text="12.5 %",
        )
        assert compute_specific_duty(expr, Decimal("100"), "kg") is None

    def test_compute_returns_none_for_mismatched_units(self) -> None:
        expr = DutyExpression(
            duty_type=DutyType.SPECIFIC,
            specific_amount=Decimal("203.3"),
            specific_currency="EUR",
            specific_unit="100 kg",
            raw_text="203.3 EUR/100 kg",
        )
        result = compute_specific_duty(expr, Decimal("100"), "litre")
        assert result is None

    def test_compute_tonnes_to_100kg(self) -> None:
        expr = DutyExpression(
            duty_type=DutyType.SPECIFIC,
            specific_amount=Decimal("50.0"),
            specific_currency="EUR",
            specific_unit="100 kg",
            raw_text="50.0 EUR/100 kg",
        )
        result = compute_specific_duty(expr, Decimal("2"), "tonne")
        assert result is not None
        assert result == Decimal("1000.0")


class TestDisplayDutyExpression:
    def test_advalorem_display(self) -> None:
        expr = DutyExpression(
            duty_type=DutyType.AD_VALOREM,
            advalorem_pct=Decimal("12.5"),
            raw_text="12.5 %",
        )
        assert display_duty_expression(expr) == "12.5%"

    def test_specific_display(self) -> None:
        expr = DutyExpression(
            duty_type=DutyType.SPECIFIC,
            specific_amount=Decimal("203.3"),
            specific_currency="EUR",
            specific_unit="100 kg",
            raw_text="203.3 EUR/100 kg",
        )
        assert display_duty_expression(expr) == "203.3 EUR/100 kg"

    def test_compound_display(self) -> None:
        expr = DutyExpression(
            duty_type=DutyType.COMPOUND,
            advalorem_pct=Decimal("12.5"),
            specific_amount=Decimal("53.4"),
            specific_currency="EUR",
            specific_unit="100 kg",
            raw_text="12.5 % + 53.4 EUR/100 kg",
        )
        display = display_duty_expression(expr)
        assert "12.5%" in display
        assert "53.4 EUR/100 kg" in display

    def test_guidance_message_for_specific(self) -> None:
        expr = DutyExpression(
            duty_type=DutyType.SPECIFIC,
            specific_amount=Decimal("203.3"),
            specific_currency="EUR",
            specific_unit="100 kg",
            raw_text="203.3 EUR/100 kg",
        )
        guidance = format_duty_expression_with_guidance(expr)
        assert "100 kg" in guidance
        assert "provide quantity" in guidance.lower()

    def test_no_guidance_for_advalorem(self) -> None:
        expr = DutyExpression(
            duty_type=DutyType.AD_VALOREM,
            advalorem_pct=Decimal("12.5"),
            raw_text="12.5 %",
        )
        guidance = format_duty_expression_with_guidance(expr)
        assert "provide quantity" not in guidance.lower()