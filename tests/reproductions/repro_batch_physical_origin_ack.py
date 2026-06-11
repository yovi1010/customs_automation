"""Reproduce paper-proof acknowledgement needing filing-ready representation."""

from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))

from customs_assistant.batch.models import OriginProofAcknowledgement, ProcessedLineItem
from customs_assistant.batch.review_queue import ReviewQueueIssue, build_review_queue_rows


def main() -> None:
    """Assert physical proof acknowledgement clears missing-proof queue blocker."""

    item = ProcessedLineItem(
        line_number=1,
        description="Cotton shirt",
        required_documents=["Statement on origin"],
        requires_proof_review=True,
        origin_proof_acknowledgement=OriginProofAcknowledgement(
            acknowledgement_id="ack-repro",
            origin_country="TR",
        ),
    )
    row = build_review_queue_rows([item])[0]

    assert ReviewQueueIssue.MISSING_ORIGIN_PROOF not in row.issue_keys


if __name__ == "__main__":
    main()
