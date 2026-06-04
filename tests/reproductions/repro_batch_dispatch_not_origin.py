"""Reproduce dispatch country contaminating import origin auto-resolution.

Run with:
    python tests/reproductions/repro_batch_dispatch_not_origin.py
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.batch.origin import OcrDocumentFields, OriginBatchProcessor
from customs_assistant.core.models import OriginFlowResult, OriginRequest


class PartnerCountryRecorder:
    """Origin service double that asks once for partner country."""

    def __init__(self) -> None:
        self.requests: list[OriginRequest] = []

    async def determine_origin(self, request: OriginRequest) -> OriginFlowResult:
        """Record requests and request partner country until one is present."""

        self.requests.append(request.model_copy(deep=True))
        if not request.partner_country:
            return OriginFlowResult(
                status="requires_more_info",
                trade_direction="import",
                next_field="partner_country",
                explanation="Need origin country.",
            )
        return OriginFlowResult(
            status="no_agreement",
            trade_direction="import",
            explanation=f"Resolved with {request.partner_country}",
        )


async def main() -> None:
    """Raise if import partner country is filled from dispatch evidence."""

    service = PartnerCountryRecorder()
    processor = OriginBatchProcessor(service)
    result = await processor.process_item(
        ocr_fields=OcrDocumentFields(country_of_dispatch="Turkey"),
        trade_direction="import",
        hs_code="870899",
    )
    if len(service.requests) > 1 or result.flow_result.status != "requires_more_info":
        raise SystemExit(
            "REPRODUCED: import origin was auto-resolved from dispatch country "
            f"with requests={[request.partner_country for request in service.requests]!r}"
        )

    print("PASS: import dispatch country is not reused as origin")


if __name__ == "__main__":
    asyncio.run(main())
