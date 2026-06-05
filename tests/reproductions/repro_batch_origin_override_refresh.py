"""Reproduce stale origin verdicts after a reviewer origin refresh.

Run with:
    python tests/reproductions/repro_batch_origin_override_refresh.py
"""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.batch.classification import BatchClassifier
from customs_assistant.batch.models import BatchJob, ProcessedLineItem


async def main() -> None:
    """Raise while override dependency recalculation leaves origin stale."""

    item = ProcessedLineItem(
        line_number=1,
        description="Vehicle parts",
        invoice_value=1000.0,
        currency="EUR",
        taric_code="8708990000",
        origin_country="CN",
        preference_eligible=True,
        preference_agreement="CETA",
        origin_flow_status="preferential",
        origin_reasoning="Old Canadian origin verdict.",
    )
    job = BatchJob(
        job_id="override-stale",
        trade_direction="import",
        invoice_date=date(2026, 6, 1),
        items=[item],
    )

    await BatchClassifier().refresh_origin_for_item(item, job)
    if item.preference_eligible is True or item.origin_flow_status == "preferential":
        raise SystemExit(
            "REPRODUCED: origin override did not invalidate or refresh stale preference fields"
        )

    print("PASS: origin override refresh prevents stale preference fields")


if __name__ == "__main__":
    asyncio.run(main())
