"""Reproduce supplemental Origin proof uploads needing hash metadata."""

import hashlib
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))

from customs_assistant.batch.models import OriginEvidenceAttachment, ProcessedLineItem


def main() -> None:
    """Assert uploaded Origin proof cannot be represented by filename alone."""

    content = b"origin proof bytes"
    attachment = OriginEvidenceAttachment(
        attachment_id="att-repro",
        filename="origin-proof.pdf",
        sha256=hashlib.sha256(content).hexdigest(),
        mime_type="application/pdf",
        size_bytes=len(content),
        extraction_status="extracted",
        extracted_origin_country="TR",
        proof_type="Statement on origin",
    )
    item = ProcessedLineItem(
        line_number=1,
        description="Cotton shirt",
        origin_evidence_attachments=[attachment],
    )

    assert item.origin_evidence_attachments[0].sha256 == hashlib.sha256(content).hexdigest()
    assert item.origin_evidence_attachments[0].filename == "origin-proof.pdf"


if __name__ == "__main__":
    main()
