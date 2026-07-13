"""CA-P1 separate TARIC additional-code contract tests."""

from __future__ import annotations

from datetime import date

import pytest
from fasthtml.core import to_xml
from pydantic import ValidationError

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ItemDetailPanel
from customs_assistant.batch.models import ProcessedLineItem
from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricLineContext,
    enrich_declaration_taric_line,
)
from customs_assistant.classification.candidate_workbench import summarize_regulatory_exposure
from customs_assistant.core.duty_service import DutyResult, TaricDutyService
from customs_assistant.core.models import (
    AdditionalCodeRequirement,
    ClassificationResult,
    ConfidenceLevel,
    TaricAdditionalCode,
    TaricMeasureRisk,
)


def test_taric_additional_code_validates_four_character_code() -> None:
    additional_code = TaricAdditionalCode(
        code="a999",
        type="add_cvd",
        measure_id="552",
        description="Exporter-specific code",
        required=True,
    )

    assert additional_code.code == "A999"

    with pytest.raises(ValidationError):
        TaricAdditionalCode(code="999", type="add_cvd")


def test_classification_result_keeps_additional_code_separate() -> None:
    result = ClassificationResult(
        taric_code="7318150000",
        taric_code_formatted="7318.15.00.00",
        description="Threaded fasteners",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="GIR 1 supports heading 7318.",
        additional_codes=[
            TaricAdditionalCode(code="A999", type="add_cvd", measure_id=552, required=True)
        ],
    )

    assert result.taric_code == "7318150000"
    assert result.additional_codes[0].code == "A999"


def test_duty_service_extracts_required_additional_code_from_measure_xml() -> None:
    xml = """
    <root>
      <measure>
        <measureTypeId>552</measureTypeId>
        <additionalCode>A999</additionalCode>
        <additionalCodeTypeId>A</additionalCodeTypeId>
        <additionalCodeDescription>Example exporter</additionalCodeDescription>
        <regulationOjRef>OJ L 123</regulationOjRef>
        <description>Anti-dumping duty with exporter additional code</description>
      </measure>
    </root>
    """

    warnings = TaricDutyService._parse_regulatory_warnings(xml)
    risks = [warning.to_measure_risk() for warning in warnings]

    assert risks[0].additional_codes[0].code == "A999"
    assert risks[0].additional_codes[0].type == "add_cvd"
    assert risks[0].additional_code is not None
    assert risks[0].additional_code.additional_code == "A999"


def test_candidate_regulatory_exposure_lists_additional_codes_separately() -> None:
    exposure = summarize_regulatory_exposure(
        [
            TaricMeasureRisk(
                code="7318150000",
                measure_type_id=552,
                label="Anti-dumping duty",
                risk_category="add_cvd",
                severity="review_required",
                additional_codes=[
                    TaricAdditionalCode(code="A999", type="add_cvd", measure_id=552, required=True)
                ],
                additional_code=AdditionalCodeRequirement(required=True, additional_code="A999"),
                review_fields=["manufacturer", "additional_taric_code"],
            )
        ]
    )

    assert exposure.additional_codes[0].code == "A999"
    assert exposure.risks[0].code == "7318150000"


class _FakeDutyService:
    def __init__(self, result: DutyResult) -> None:
        self.result = result

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        _ = taric_code, origin_country, reference_date
        return self.result


@pytest.mark.asyncio
async def test_missing_required_additional_code_blocks_declaration_enrichment() -> None:
    enrichment = await enrich_declaration_taric_line(
        DeclarationTaricLineContext(
            line_id="line-1",
            taric_code="7318150000",
            origin_country="CN",
            reference_date=date(2024, 1, 15),
            destination_country="BG",
            customs_procedure="4000",
            preference="none",
        ),
        duty_service=_FakeDutyService(
            DutyResult(
                measure_risks=[
                    TaricMeasureRisk(
                        code="7318150000",
                        measure_type_id=552,
                        label="Anti-dumping duty",
                        risk_category="add_cvd",
                        severity="review_required",
                        additional_code=AdditionalCodeRequirement(required=True),
                        review_fields=["manufacturer", "additional_taric_code"],
                    )
                ]
            )
        ),
    )

    assert any(action.field_key == "additional_taric_code" and action.blocking for action in enrichment.review_actions)
    assert enrichment.blocking_action_count >= 1


def test_batch_ui_renders_taric_and_additional_codes_as_separate_fields() -> None:
    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Threaded fasteners",
        taric_code="7318150000",
        taric_description="Threaded articles",
        additional_codes=[
            TaricAdditionalCode(code="A999", type="add_cvd", measure_id=552, required=True)
        ],
    )

    html = to_xml(ItemDetailPanel("job-1", 0, item)).lower()

    assert "taric code" in html
    assert "7318150000" in html
    assert "additional taric code(s)" in html
    assert "a999" in html
