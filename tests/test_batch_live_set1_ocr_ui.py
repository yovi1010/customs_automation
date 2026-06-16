"""Opt-in local OCR UI reproduction for the SET_1 customs PDFs.

This test intentionally references PDFs outside the repository and is skipped
unless RUN_SET1_OCR_UI_REPRO=1. It is for local verification only because it
drives the running app through live OCR/provider calls.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest


pytestmark = pytest.mark.integration


SET1_FILENAMES = (
    "commercial_invoice.pdf",
    "A_TR.pdf",
    "CMR.pdf",
    "packing_list.pdf",
)


def test_set1_live_ocr_review_screen_contract() -> None:
    """Upload SET_1 PDFs to the running app and inspect OCR review HTML."""

    if os.environ.get("RUN_SET1_OCR_UI_REPRO") != "1":
        pytest.skip("Set RUN_SET1_OCR_UI_REPRO=1 to run the local live OCR UI repro.")
    requests = pytest.importorskip("requests")

    pdf_dir_value = os.environ.get("SET1_PDF_DIR")
    if not pdf_dir_value:
        pytest.skip("Set SET1_PDF_DIR to the local folder containing the SET_1 PDFs.")
    pdf_dir = Path(pdf_dir_value)
    pdf_paths = [pdf_dir / filename for filename in SET1_FILENAMES]
    missing = [str(path) for path in pdf_paths if not path.exists()]
    if missing:
        pytest.skip(f"SET_1 PDFs are not available locally: {missing}")

    base_url = os.environ.get("CUSTOMS_ASSISTANT_BASE_URL", "http://127.0.0.1:5001")
    session = requests.Session()
    response = session.get(f"{base_url}/batch?trade_direction=import", timeout=20)
    assert response.status_code < 400

    opened_files = []
    try:
        upload_files = []
        for path in pdf_paths:
            handle = path.open("rb")
            opened_files.append(handle)
            upload_files.append(("files", (path.name, handle, "application/pdf")))
        response = session.post(f"{base_url}/batch/upload", files=upload_files, timeout=60)
        assert response.status_code < 400
    finally:
        for handle in opened_files:
            handle.close()

    response = session.post(f"{base_url}/batch/process", timeout=60)
    assert response.status_code < 400
    response = session.get(f"{base_url}/batch/ocr/run", timeout=240)
    assert response.status_code < 400

    document_ids = sorted(set(re.findall(r'<option[^>]+value="(\d+)"', response.text)))
    assert len(document_ids) >= len(SET1_FILENAMES)
    review_html = response.text + "\n" + "\n".join(
        session.get(f"{base_url}/batch/verify/{document_id}", timeout=60).text
        for document_id in document_ids
    )
    visible_html = re.sub(r"<input\b[^>]*>", "", review_html, flags=re.IGNORECASE)
    visible_html = re.sub(
        r"<script\b.*?</script>",
        "",
        visible_html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    visible_html = re.sub(
        r"<details\b[^>]*vibe-material-field-source-detail[^>]*>.*?</details>",
        "",
        visible_html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    visible_html = re.sub(
        r"<div\b[^>]*vibe-doc-specific-hidden[^>]*>.*?</div>",
        "",
        visible_html,
        flags=re.IGNORECASE | re.DOTALL,
    )

    assert "Field confidence" not in visible_html
    assert "commercial_invoice.pdf#pages=1" not in visible_html
    assert "flattened-invoice-lines" not in visible_html
    assert "78%Изходен ред" not in visible_html
    assert "low text densityPage" not in visible_html
    assert "Ниска плътност на текстаPage" not in visible_html
    assert "Proof of origin: A.TR" not in review_html
    assert "PE - HDPE PIPE - HOSTALEN CRP100 BLACK" in review_html
    assert "A.TR movement certificate" in review_html
    assert "movement/free-circulation evidence" in review_html
    assert "CMR" in review_html or "Transport route and equipment" in review_html
    assert "Packing list verification" in review_html
