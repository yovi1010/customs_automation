"""Reproduce production-finality gaps from the parity plan.

Run with:
    python tests/reproductions/repro_origin_valuation_parity_plan.py
"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.core.models import ConfidenceLevel, Item, OriginFlowResult, OriginRequest, OriginResult
from customs_assistant.valuation.models import ValuationInput


class _PreferentialTransitEngine:
    async def determine_origin(self, request: OriginRequest) -> OriginFlowResult:
        return OriginFlowResult(
            status="preferential",
            trade_direction=request.trade_direction,
            agreement="EU-Japan EPA",
            accepted_proofs=["EUR.1"],
            origin_result=OriginResult(
                hs_code=request.hs_code,
                agreement="EU-Japan EPA",
                status="likely_qualifies",
                confidence=ConfidenceLevel.HIGH,
                explanation="PSR met.",
            ),
        )


class _FinalValuationOrchestrator:
    async def calculate(
        self,
        input_data: ValuationInput,
        item_info: Item,
        strict_missing_data: bool = False,
    ):
        from customs_assistant.core.models import ValuationResult

        return ValuationResult(
            transaction_value=input_data.base_price,
            currency=input_data.currency,
            customs_value=input_data.base_price,
            valuation_method="Transaction Value (Article 70)",
            confidence=ConfidenceLevel.HIGH,
        )


async def main() -> None:
    try:
        from customs_assistant.core.services.origin_service import OriginService
        from customs_assistant.core.services.valuation_service import ValuationService
    except Exception as exc:
        raise SystemExit(f"REPRODUCED: service layer is missing: {exc}") from exc

    origin = await OriginService(_PreferentialTransitEngine()).determine_origin(
        OriginRequest(
            trade_direction="import",
            hs_code="870899",
            partner_country="Japan",
            proof_of_origin_available=True,
            proof_of_origin_type="EUR.1",
            direct_transport=False,
        )
    )
    if origin.preference_eligible is True or origin.finality == "final":
        raise SystemExit("REPRODUCED: non-direct transport was finalised as preferential")

    valuation = await ValuationService(_FinalValuationOrchestrator()).calculate(
        ValuationInput(
            base_price=Decimal("1000"),
            currency="EUR",
            invoice_date=date(2026, 5, 26),
            buyer_seller_related=True,
            relationship_justified=False,
        ),
        Item(description="related-party goods", country_of_origin="JP", taric_code="870899"),
    )
    if valuation.finality == "final":
        raise SystemExit("REPRODUCED: unjustified related-party valuation was finalised")

    print("PASS: parity service finality gates are present")


if __name__ == "__main__":
    asyncio.run(main())
