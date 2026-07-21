"""Reproduce the no-normalized-lines batch status rendering bug."""

from __future__ import annotations

from starlette.testclient import TestClient

from app.i18n import set_lang
from app.main import app, batch_processor
from customs_assistant.batch.document_intelligence import DocumentBundle
from customs_assistant.batch.models import BatchJob, JobStatus
from tests.batch_session_scope import bind_job_to_client


NO_NORMALIZED_LINES_MESSAGE = (
    "Document bundle was present but no normalized declaration lines could be produced; "
    "reviewer action required."
)


def main() -> None:
    """Assert the known no-lines job state renders the recovery UI."""

    set_lang("bg")
    batch_processor.clear_jobs()
    job = BatchJob(
        job_id="repro-no-normalized-lines",
        status=JobStatus.ERROR,
        total_items=0,
        processed_items=0,
        items=[],
        error=NO_NORMALIZED_LINES_MESSAGE,
        document_bundle=DocumentBundle(bundle_id="repro-bundle"),
    )
    client = TestClient(app)
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)

    response = client.get(f"/batch/status/{job.job_id}")

    assert response.status_code == 200
    assert "vibe-empty-state-card" in response.text
    assert "Не са извлечени стокови редове" in response.text
    assert NO_NORMALIZED_LINES_MESSAGE not in response.text


if __name__ == "__main__":
    main()
