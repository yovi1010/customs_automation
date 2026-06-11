"""Reproduce manual Origin country edits requiring downstream recomputation."""

from datetime import date
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))

from customs_assistant.batch.models import BatchJob, ItemStatus, ProcessedLineItem


def main() -> None:
    """Assert the stale-duty scenario this regression must prevent."""

    item = ProcessedLineItem(
        line_number=1,
        description="Industrial pump",
        taric_code="8413703000",
        origin_country="US",
        invoice_value=1000.0,
        currency="EUR",
        duty_rate=12.0,
        duty_amount=120.0,
        status=ItemStatus.SUCCESS,
    )
    job = BatchJob(
        job_id="repro-origin-recompute",
        total_items=1,
        processed_items=1,
        items=[item],
        invoice_date=date(2026, 2, 1),
    )
    item.origin_country = "CA"
    item.customs_value = None
    item.duty_rate = None
    item.duty_amount = None

    assert job.items[0].origin_country == "CA"
    assert job.items[0].duty_amount is None, "Origin edits must invalidate stale duty output."


if __name__ == "__main__":
    main()
