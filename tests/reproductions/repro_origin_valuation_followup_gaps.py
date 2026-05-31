"""Reproduce follow-up gaps after PR 293 and PR 294.

Run with:
    python tests/reproductions/repro_origin_valuation_followup_gaps.py
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.core.models import (  # noqa: E402
    ConfidenceLevel,
    Item,
    OriginEvidence,
    OriginEvidenceBundle,
    OriginFlowResult,
    OriginRequest,
    ValuationInput,
    ValuationResult,
)
from customs_assistant.core.services import OriginService, ValuationService  # noqa: E402
from customs_assistant.valuation.declaration_worksheet import (  # noqa: E402
    DeclarationValuationLineInput,
    DeclarationValuationShipmentInput,
    DeclarationValuationWorksheetInput,
    build_declaration_valuation_worksheet,
)


class RawPreferentialEngine:
    """Origin engine double returning a raw preferential outcome."""

    async def determine_origin(self, request: OriginRequest) -> OriginFlowResult:
        """Return a preferential result that must pass through service gates."""

        return OriginFlowResult(
            status="preferential",
            trade_direction=request.trade_direction,
            accepted_proofs=["EUR.1"],
            decision_id="origin-repro-decision",
        )


async def _assert_preferential_duty_lookup_blocker_is_ignored() -> None:
    """Fail while a final preference remains blocked by an MFN lookup note."""

    result = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method A - Transaction Value",
        confidence=ConfidenceLevel.HIGH,
        notes=[
            "BLOCKED: TARIC duty lookup returned no result. Cannot produce a compliant landed cost without a confirmed duty rate."
        ],
    )
    final = ValuationService().apply_finality(
        result,
        ValuationInput(base_price=Decimal("1000"), currency="EUR", invoice_date=date(2026, 5, 31)),
        Item(
            description="Preferential goods",
            taric_code="8708990000",
            country_of_origin="JP",
            preference_eligible=True,
        ),
    )
    if final.finality != "final" or final.calculation_blockers:
        raise SystemExit("REPRODUCED: final preference is still blocked by an MFN duty lookup note")


async def _assert_declaration_currency_does_not_default_to_eur() -> None:
    """Fail while declaration valuation silently supplies EUR for missing currency."""

    worksheet = await build_declaration_valuation_worksheet(
        DeclarationValuationWorksheetInput(
            shipment=DeclarationValuationShipmentInput(
                shipment_id="repro-missing-currency",
                invoice_date=date(2026, 5, 31),
            ),
            lines=[
                DeclarationValuationLineInput(
                    line_id="line-1",
                    description="Missing currency goods",
                    invoice_value=Decimal("1000"),
                    taric_code="8708990000",
                    origin_country="JP",
                )
            ],
        )
    )
    line = worksheet.lines[0]
    if line.valuation_input.currency == "EUR" or line.can_approve:
        raise SystemExit("REPRODUCED: declaration valuation defaulted missing currency to EUR")


async def _assert_non_manipulation_evidence_satisfies_transport_gate() -> None:
    """Fail while present non-manipulation evidence is ignored."""

    result = await OriginService(RawPreferentialEngine()).determine_origin(
        OriginRequest(
            trade_direction="import",
            hs_code="870899",
            partner_country="Japan",
            proof_of_origin_available=True,
            proof_of_origin_type="EUR.1",
            direct_transport=False,
            evidence=OriginEvidenceBundle(
                direct_transport=OriginEvidence(
                    evidence_type="non_alteration",
                    status="present",
                    value="Customs certificate confirms non-manipulation during transit.",
                )
            ),
        )
    )
    if result.finality != "final" or result.preference_eligible is not True:
        raise SystemExit("REPRODUCED: non-manipulation evidence still does not satisfy transport gate")


async def main() -> None:
    """Run all follow-up reproductions."""

    await _assert_preferential_duty_lookup_blocker_is_ignored()
    await _assert_declaration_currency_does_not_default_to_eur()
    await _assert_non_manipulation_evidence_satisfies_transport_gate()
    print("PASS: PR 293/294 follow-up gaps are closed")


if __name__ == "__main__":
    asyncio.run(main())
