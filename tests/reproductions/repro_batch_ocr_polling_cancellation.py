"""Reproduce blocking OCR work inside the HTMX polling endpoint.

Run with:
    python tests/reproductions/repro_batch_ocr_polling_cancellation.py
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path

from starlette.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import app.main as app_main


def main() -> None:
    """Assert that /batch/ocr/run returns progress without waiting for OCR."""

    file_id = 991001
    files: list[dict[str, object]] = [
        {
            "id": file_id,
            "filename": "slow_invoice.pdf",
            "content": b"%PDF-1.4 slow fixture",
            "is_primary": True,
            "mime_type": "application/pdf",
        }
    ]

    async def slow_ocr(_row: object, _session_id: str) -> str:
        await asyncio.sleep(0.4)
        app_main._ocr_cache[file_id] = "COMMERCIAL INVOICE"
        return "COMMERCIAL INVOICE"

    original_get_files = app_main.get_session_batch_files
    original_ocr = app_main._ocr_and_triage_batch_file
    app_main.get_session_batch_files = lambda _session_id: files
    app_main._ocr_and_triage_batch_file = slow_ocr
    app_main._ocr_cache.pop(file_id, None)
    app_main._ocr_task_cache.pop(file_id, None)
    app_main._session_file_map.pop(file_id, None)

    response_holder: dict[str, object] = {}

    def request_poll() -> None:
        with TestClient(app_main.app) as client:
            response_holder["response"] = client.get("/batch/ocr/run")

    try:
        thread = threading.Thread(target=request_poll)
        start = time.perf_counter()
        thread.start()
        thread.join(timeout=0.15)
        elapsed = time.perf_counter() - start
        if thread.is_alive():
            thread.join(timeout=2.0)
            raise AssertionError(
                "/batch/ocr/run waited for OCR instead of returning progress "
                f"(still running after {elapsed:.3f}s)."
            )
        response = response_holder["response"]
        assert getattr(response, "status_code") < 400
    finally:
        app_main.get_session_batch_files = original_get_files
        app_main._ocr_and_triage_batch_file = original_ocr
        app_main._ocr_cache.pop(file_id, None)
        app_main._ocr_task_cache.pop(file_id, None)
        app_main._session_file_map.pop(file_id, None)


if __name__ == "__main__":
    main()
