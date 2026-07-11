"""Helpers for binding synthetic BATCH jobs to a TestClient session."""

import base64
import json

from itsdangerous import TimestampSigner
from starlette.testclient import TestClient

from customs_assistant.batch.models import BatchJob


def bind_job_to_client(client: TestClient, job: BatchJob) -> BatchJob:
    """Initialize the signed session and bind a synthetic job to its owner."""
    client.get("/batch")
    cookie = client.cookies.get("session_")
    assert cookie
    encoded = TimestampSigner("customs-assistant-dev-secret").unsign(cookie)
    session = json.loads(base64.b64decode(encoded))
    job.owner_id = session["session_id"]
    job.tenant_id = "default"
    return job
