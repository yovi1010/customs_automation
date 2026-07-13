"""Tests for SPR-055 declaration TARIC measure enrichment."""

from __future__ import annotations

from datetime import date

import pytest

from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricLineContext,
    enrich_declaration_taric_line,
)
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import (
    AdditionalCodeRequirement,
    LicenceOrRestrictionRequirement,
    QuotaExposure,
    TaricMeasureRisk,
)

pytestmark = pytest.mark.asyncio


class FakeDutyService:
    """Async fake for TARIC duty/risk lookups."""

    def __init__(self, result: DutyResult) -> None:
        self.result = result
        self.calls: list[tuple[str, str]] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        """Return the configured duty result and record the call."""

        _ = reference_date
        self.calls.append((taric_code, origin_country))
        return self.result


async def test_enrichment_surfaces_add_cvd_and_additional_code_actions() -> None:
    """ADD/CVD risks create blocking manufacturer and additional-code actions."""

    service = FakeDutyService(
        DutyResult(
            rate=6.5,
            measure_risks=[
                TaricMeasureRisk(
                    code="7318150000",
                    measure_type_id=552,
                    label="Anti-dumping duty",
                    risk_category="add_cvd",
                    severity="review_required",
                    origin_country="CN",
                    additional_code=AdditionalCodeRequirement(
                        required=True,
                        additional_code="A999",
                    ),
                    review_fields=["manufacturer", "additional_taric_code"],
                    regulation_oj_ref="OJ L 123",
                )
            ],
        )
    )

    enrichment = await enrich_declaration_taric_line(
        DeclarationTaricLineContext(
            line_id="decl-line-001",
            taric_code="7318150000",
            origin_country="CN",
            reference_date=date(2024, 1, 15),
            destination_country="BG",
            customs_procedure="4000",
            preference="none",
        ),
        duty_service=service,
    )

    assert service.calls == [("7318150000", "CN")]
    assert enrichment.mfn_duty_rate == 6.5
    assert enrichment.blocking_action_count == 2
    assert {action.field_key for action in enrichment.review_actions} >= {
        "manufacturer",
        "additional_taric_code",
    }
    assert all(action.blocking for action in enrichment.review_actions[:2])
    assert "MFN duty 6.5%" in enrichment.regulatory_summary


async def test_enrichment_surfaces_quota_and_licence_certificate_actions() -> None:
    """Quota and licence/certificate risks become review actions."""

    service = FakeDutyService(
        DutyResult(
            rate=12.0,
            measure_risks=[
                TaricMeasureRisk(
                    code="0202300000",
                    measure_type_id=122,
                    label="Tariff quota",
                    risk_category="quota",
                    quota=QuotaExposure(
                        exposed=True,
                        order_number="09.4450",
                        licence_required=True,
                    ),
                ),
                TaricMeasureRisk(
                    code="0202300000",
                    measure_type_id=410,
                    label="Veterinary certificate",
                    risk_category="licence",
                    licence_or_restriction=LicenceOrRestrictionRequirement(
                        required=True,
                        requirement_type="licence",
                        document_code="N853",
                    ),
                ),
            ],
        )
    )

    enrichment = await enrich_declaration_taric_line(
        DeclarationTaricLineContext(
            line_id="decl-line-002",
            taric_code="0202300000",
            origin_country="BR",
            reference_date=date(2024, 1, 15),
            destination_country="BG",
            customs_procedure="4000",
            preference="none",
        ),
        duty_service=service,
    )

    assert {action.field_key for action in enrichment.review_actions} >= {
        "quota_claimed",
        "proof_or_licence_present",
    }
    assert any(action.category == "quota" and action.blocking for action in enrichment.review_actions)
    assert enrichment.blocking_action_count == 1


async def test_enrichment_blocks_prohibitions_and_surfaces_preferences() -> None:
    """Blocked restrictions and preference/suspension opportunities are explicit."""

    service = FakeDutyService(
        DutyResult(
            rate=4.2,
            measure_risks=[
                TaricMeasureRisk(
                    code="8507600000",
                    measure_type_id=277,
                    label="Import restriction",
                    risk_category="restriction",
                    severity="blocked",
                ),
                TaricMeasureRisk(
                    code="8507600000",
                    measure_type_id=112,
                    label="Autonomous tariff suspension",
                    risk_category="suspension",
                    severity="info",
                ),
            ],
        )
    )

    enrichment = await enrich_declaration_taric_line(
        DeclarationTaricLineContext(
            line_id="decl-line-003",
            taric_code="8507600000",
            origin_country="KR",
            reference_date=date(2024, 1, 15),
            destination_country="BG",
            customs_procedure="4000",
            preference="EU-Korea FTA",
            preferential_agreements=["EU-Korea FTA"],
        ),
        duty_service=service,
    )

    assert enrichment.blocking_action_count >= 1
    assert any(
        action.category == "prohibition_restriction" and action.blocking
        for action in enrichment.review_actions
    )
    assert {opportunity.source for opportunity in enrichment.preferential_opportunities} == {
        "agreement_context",
        "taric_suspension",
    }
