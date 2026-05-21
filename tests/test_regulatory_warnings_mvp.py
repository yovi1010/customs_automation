"""
MVP-203: ADD/CVD & quota measure surfacing (warnings only, no auto-compute).

Tests that TARIC SOAP responses with measure types 552/554 (ADD/CVD),
122/123 (tariff-rate quotas), and 277/410/430/477 (prohibitions) are
detected and surfaced as RegulatoryWarning instances.
"""

from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.core.duty_service import (
    ADD_MEASURE_TYPES,
    PROHIBITION_MEASURE_TYPES,
    QUOTA_MEASURE_TYPES,
    REGULATORY_MEASURE_TYPES,
    DutyResult,
    TaricDutyService,
)
from customs_assistant.core.models import RegulatoryWarning

# ---------------------------------------------------------------------------
# Fixtures: sample SOAP XML responses
# ---------------------------------------------------------------------------

SOAP_RESPONSE_WITH_ADD = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
   <soapenv:Body>
      <goo:goodsMeasForWsResponse>
         <goo:measure>
            <goo:measureTypeId>552</goo:measureTypeId>
            <goo:goodsCode>7213911000</goo:goodsCode>
            <goo:countryCode>CN</goo:countryCode>
            <goo:additionalCode>A999</goo:additionalCode>
            <goo:validityStartDate>2023-07-01</goo:validityStartDate>
            <goo:validityEndDate>2028-06-30</goo:validityEndDate>
            <goo:dutyRate>17.7 %</goo:dutyRate>
            <goo:regulationOjRef>OJ L 2023/1234</goo:regulationOjRef>
         </goo:measure>
         <goo:measure>
            <goo:measureTypeId>554</goo:measureTypeId>
            <goo:goodsCode>7213911000</goo:goodsCode>
            <goo:countryCode>CN</goo:countryCode>
            <goo:dutyRate>22.1 %</goo:dutyRate>
         </goo:measure>
      </goo:goodsMeasForWsResponse>
   </soapenv:Body>
</soapenv:Envelope>"""

SOAP_RESPONSE_WITH_QUOTA = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
   <soapenv:Body>
      <goo:goodsMeasForWsResponse>
         <goo:measure>
            <goo:measureTypeId>122</goo:measureTypeId>
            <goo:goodsCode>1701991000</goo:goodsCode>
            <goo:countryCode>BR</goo:countryCode>
            <goo:quotaOrderNumber>09.1234</goo:quotaOrderNumber>
            <goo:documentTypeCode>L</goo:documentTypeCode>
            <goo:documentCode>L001</goo:documentCode>
            <goo:dutyRate>0 %</goo:dutyRate>
         </goo:measure>
      </goo:goodsMeasForWsResponse>
   </soapenv:Body>
</soapenv:Envelope>"""

SOAP_RESPONSE_WITH_PROHIBITION = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
   <soapenv:Body>
      <goo:goodsMeasForWsResponse>
         <goo:measure>
            <goo:measureTypeId>277</goo:measureTypeId>
            <goo:goodsCode>8504403000</goo:goodsCode>
            <goo:countryCode>RU</goo:countryCode>
            <goo:regulationOjRef>OJ L 2022/567</goo:regulationOjRef>
         </goo:measure>
      </goo:goodsMeasForWsResponse>
   </soapenv:Body>
</soapenv:Envelope>"""

SOAP_RESPONSE_CLEAN = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
   <soapenv:Body>
      <goo:goodsMeasForWsResponse>
         <goo:measure>
            <goo:measureTypeId>103</goo:measureTypeId>
            <goo:goodsCode>3302109000</goo:goodsCode>
            <goo:countryCode>US</goo:countryCode>
            <goo:dutyRate>6.5 %</goo:dutyRate>
         </goo:measure>
      </goo:goodsMeasForWsResponse>
   </soapenv:Body>
</soapenv:Envelope>"""

SOAP_RESPONSE_WITH_PROOF_ONLY = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
   <soapenv:Body>
      <goo:goodsMeasForWsResponse>
         <goo:measure>
            <goo:measureTypeId>999</goo:measureTypeId>
            <goo:goodsCode>8504403000</goo:goodsCode>
            <goo:countryCode>US</goo:countryCode>
            <goo:description>Surveillance certificate must be presented.</goo:description>
            <goo:documentTypeCode>Y</goo:documentTypeCode>
            <goo:documentCode>Y900</goo:documentCode>
         </goo:measure>
      </goo:goodsMeasForWsResponse>
   </soapenv:Body>
</soapenv:Envelope>"""


class TestParseRegulatoryWarnings:
    """Test _parse_regulatory_warnings static method."""

    def test_china_steel_flags_add(self):
        """China steel should flag anti-dumping (552) and countervailing (554)."""
        service = TaricDutyService()
        warnings = service._parse_regulatory_warnings(SOAP_RESPONSE_WITH_ADD)

        assert len(warnings) == 2

        add_warning = next(w for w in warnings if w.measure_type_id == 552)
        assert add_warning.label == "Anti-dumping duty"
        assert add_warning.regulation_oj_ref == "OJ L 2023/1234"
        assert add_warning.manufacturer_required is True
        assert add_warning.risk_category == "add_cvd"
        assert add_warning.additional_code_required is True
        assert add_warning.manual_signoff_required is True
        assert "manufacturer" in add_warning.review_fields
        assert "additional_taric_code" in add_warning.review_fields
        assert add_warning.origin_country == "CN"
        assert add_warning.additional_code == "A999"
        assert add_warning.valid_from == date(2023, 7, 1)
        assert add_warning.valid_to == date(2028, 6, 30)
        assert add_warning.duty_expression == "17.7 %"

        cvd_warning = next(w for w in warnings if w.measure_type_id == 554)
        assert cvd_warning.label == "Countervailing duty"
        assert cvd_warning.manufacturer_required is True
        assert cvd_warning.risk_category == "add_cvd"

    def test_quota_measure_detected(self):
        """Tariff-rate quota (122) should be detected."""
        service = TaricDutyService()
        warnings = service._parse_regulatory_warnings(SOAP_RESPONSE_WITH_QUOTA)

        assert len(warnings) == 1
        assert warnings[0].measure_type_id == 122
        assert warnings[0].label == "Tariff-rate quota"
        assert warnings[0].manufacturer_required is False
        assert warnings[0].risk_category == "quota"
        assert "quota_claim" in warnings[0].review_fields
        assert warnings[0].quota_order_number == "09.1234"
        assert warnings[0].document_type_code == "L"
        assert warnings[0].document_code == "L001"
        assert warnings[0].licence_required is True

    def test_prohibition_measure_detected(self):
        """Prohibition/restriction (277) should be detected."""
        service = TaricDutyService()
        warnings = service._parse_regulatory_warnings(SOAP_RESPONSE_WITH_PROHIBITION)

        assert len(warnings) == 1
        assert warnings[0].measure_type_id == 277
        assert warnings[0].label == "Prohibition/restriction"
        assert warnings[0].regulation_oj_ref == "OJ L 2022/567"
        assert warnings[0].risk_category == "restriction"
        assert warnings[0].severity == "review_required"
        assert warnings[0].licence_required is True
        assert "proof_or_licence" in warnings[0].review_fields

    def test_no_warning_for_clean_code(self):
        """A code with only normal duty (type 103) should have no regulatory warnings."""
        service = TaricDutyService()
        warnings = service._parse_regulatory_warnings(SOAP_RESPONSE_CLEAN)

        assert len(warnings) == 0

    def test_proof_only_measure_is_not_filtered_before_matrix(self):
        """Document/proof measures outside legacy IDs still surface via the matrix."""
        service = TaricDutyService()
        warnings = service._parse_regulatory_warnings(SOAP_RESPONSE_WITH_PROOF_ONLY)

        assert len(warnings) == 1
        assert warnings[0].measure_type_id == 999
        assert warnings[0].risk_category == "surveillance"
        assert warnings[0].document_code == "Y900"
        assert "proof_or_licence" in warnings[0].review_fields

    def test_malformed_xml_returns_empty(self):
        """Malformed XML should not crash, just return empty list."""
        service = TaricDutyService()
        warnings = service._parse_regulatory_warnings("<invalid>xml<broken")

        assert len(warnings) == 0

    def test_duplicate_measure_types_deduplicated(self):
        """If the same measure type appears multiple times, only one warning is created."""
        soap = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
   <soapenv:Body>
      <goo:goodsMeasForWsResponse>
         <goo:measure>
            <goo:measureTypeId>552</goo:measureTypeId>
            <goo:goodsCode>7213911000</goo:goodsCode>
         </goo:measure>
         <goo:measure>
            <goo:measureTypeId>552</goo:measureTypeId>
            <goo:goodsCode>7213911000</goo:goodsCode>
         </goo:measure>
      </goo:goodsMeasForWsResponse>
   </soapenv:Body>
</soapenv:Envelope>"""
        service = TaricDutyService()
        warnings = service._parse_regulatory_warnings(soap)

        assert len(warnings) == 1
        assert warnings[0].measure_type_id == 552


class TestDutyResultAndIntegration:
    """Test DutyResult dataclass and integration with get_duty_rate_with_warnings."""

    @pytest.mark.asyncio
    async def test_get_duty_rate_with_warnings_returns_result(self):
        """get_duty_rate_with_warnings returns a DutyResult with rate and warnings."""
        service = TaricDutyService()

        with patch.object(service, "get_duty_rate", new_callable=AsyncMock, return_value=5.0), \
             patch.object(service, "_fetch_regulatory_warnings", new_callable=AsyncMock, return_value=[
                 RegulatoryWarning(measure_type_id=552, label="Anti-dumping duty", manufacturer_required=True),
             ]):
            result = await service.get_duty_rate_with_warnings("7213911000", "CN")

            assert isinstance(result, DutyResult)
            assert result.rate == 5.0
            assert len(result.warnings) == 1
            assert result.warnings[0].measure_type_id == 552
            assert len(result.measure_risks) == 1
            assert result.measure_risks[0].risk_category == "add_cvd"
            assert result.measure_risks[0].additional_code is not None
            assert result.measure_risks[0].additional_code.required is True

    @pytest.mark.asyncio
    async def test_get_duty_rate_with_warnings_no_warnings(self):
        """When no regulatory measures apply, warnings list is empty."""
        service = TaricDutyService()

        with patch.object(service, "get_duty_rate", new_callable=AsyncMock, return_value=6.5), \
             patch.object(service, "_fetch_regulatory_warnings", new_callable=AsyncMock, return_value=[]):
            result = await service.get_duty_rate_with_warnings("3302109000", "US")

            assert result.rate == 6.5
            assert len(result.warnings) == 0
            assert result.measure_risks == []

    @pytest.mark.asyncio
    async def test_get_duty_rate_with_warnings_null_rate(self):
        """When duty rate is None (no duty), warnings can still be present."""
        service = TaricDutyService()

        with patch.object(service, "get_duty_rate", new_callable=AsyncMock, return_value=None), \
             patch.object(service, "_fetch_regulatory_warnings", new_callable=AsyncMock, return_value=[
                 RegulatoryWarning(measure_type_id=122, label="Tariff-rate quota"),
             ]):
            result = await service.get_duty_rate_with_warnings("1701991000", "BR")

            assert result.rate is None
            assert len(result.warnings) == 1
            assert result.measure_risks[0].risk_category == "quota"

    @pytest.mark.asyncio
    async def test_get_taric_measure_risks_maps_legacy_review_fields(self):
        """Risk contracts normalize legacy warning field keys to stable contracts."""
        service = TaricDutyService()

        with patch.object(
            service,
            "get_regulatory_warnings",
            new_callable=AsyncMock,
            return_value=[
                RegulatoryWarning(
                    measure_type_id=122,
                    label="Tariff-rate quota",
                    risk_category="quota",
                    quota_order_number="09.1234",
                    licence_required=True,
                    document_code="L001",
                    review_fields=["quota_claim", "proof_or_licence", "manual_signoff"],
                ),
            ],
        ):
            risks = await service.get_taric_measure_risks("1701991000", "BR")

        assert len(risks) == 1
        assert risks[0].quota is not None
        assert risks[0].quota.order_number == "09.1234"
        assert risks[0].licence_or_restriction is not None
        assert risks[0].licence_or_restriction.document_code == "L001"
        assert risks[0].review_fields == [
            "quota_claimed",
            "proof_or_licence_present",
            "manual_signoff",
        ]

    @pytest.mark.asyncio
    async def test_get_taric_measure_risks_keeps_distinct_quota_orders(self):
        """Separate quota/document exposures must not collapse during dedupe."""
        service = TaricDutyService()

        with patch.object(
            service,
            "get_regulatory_warnings",
            new_callable=AsyncMock,
            return_value=[
                RegulatoryWarning(
                    measure_type_id=122,
                    label="Tariff-rate quota",
                    risk_category="quota",
                    regulation_oj_ref="OJ L 2026/456",
                    quota_order_number="09.1234",
                    document_code="L001",
                ),
                RegulatoryWarning(
                    measure_type_id=122,
                    label="Tariff-rate quota",
                    risk_category="quota",
                    regulation_oj_ref="OJ L 2026/456",
                    quota_order_number="09.5678",
                    document_code="L002",
                ),
            ],
        ):
            risks = await service.get_taric_measure_risks("1701991000", "BR")

        assert [risk.quota.order_number for risk in risks if risk.quota] == [
            "09.1234",
            "09.5678",
        ]
        assert [
            risk.licence_or_restriction.document_code
            for risk in risks
            if risk.licence_or_restriction
        ] == ["L001", "L002"]


class TestMeasureTypeConstants:
    """Verify the measure type ID constants."""

    def test_add_types(self):
        assert 552 in ADD_MEASURE_TYPES
        assert 554 in ADD_MEASURE_TYPES

    def test_quota_types(self):
        assert 122 in QUOTA_MEASURE_TYPES
        assert 123 in QUOTA_MEASURE_TYPES

    def test_prohibition_types(self):
        assert 277 in PROHIBITION_MEASURE_TYPES
        assert 410 in PROHIBITION_MEASURE_TYPES
        assert 430 in PROHIBITION_MEASURE_TYPES
        assert 477 in PROHIBITION_MEASURE_TYPES

    def test_regulatory_union(self):
        assert REGULATORY_MEASURE_TYPES == ADD_MEASURE_TYPES | QUOTA_MEASURE_TYPES | PROHIBITION_MEASURE_TYPES
