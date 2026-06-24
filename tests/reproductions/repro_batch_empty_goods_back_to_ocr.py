"""Reproduce the empty-goods recovery button losing the OCR preview state."""

from __future__ import annotations

from starlette.testclient import TestClient

from app.i18n import set_lang
from app.main import app, batch_processor
from customs_assistant.batch.document_intelligence import DocumentBundle
from customs_assistant.batch.models import BatchJob, JobStatus


NO_NORMALIZED_LINES_MESSAGE = (
    "Document bundle was present but no normalized declaration lines could be produced; "
    "reviewer action required."
)


def main() -> None:
    """Assert the recovery button navigates to the cached OCR verification route."""

    set_lang("bg")
    batch_processor.clear_jobs()
    job = BatchJob(
        job_id="repro-empty-goods-back",
        status=JobStatus.ERROR,
        total_items=0,
        processed_items=0,
        items=[],
        error=NO_NORMALIZED_LINES_MESSAGE,
        document_bundle=DocumentBundle(bundle_id="repro-empty-goods-back-bundle"),
    )
    batch_processor.jobs[job.job_id] = job

    response = TestClient(app).get(f"/batch/status/{job.job_id}")

    assert response.status_code == 200
    assert "Не са извлечени стокови редове" in response.text
    assert 'hx-get="/batch/ocr/run"' in response.text
    assert 'onclick="history.back()"' not in response.text


if __name__ == "__main__":
    main()
