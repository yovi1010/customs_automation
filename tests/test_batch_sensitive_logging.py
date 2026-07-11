import logging

from customs_assistant.batch.models import BatchJob
from customs_assistant.batch.orchestration import BatchJobRepository


def test_repository_operations_do_not_log_sensitive_payload(caplog, tmp_path):
    secret = "ACME-INV-999 123 Main Street EUR 99000"
    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    with caplog.at_level(logging.INFO):
        repo["job"] = BatchJob(job_id="job", owner_id="alice", error=secret)
        repo.get_scoped("job", owner_id="alice", tenant_id="default")
        repo.clear_owner(owner_id="alice", tenant_id="default")
    assert secret not in caplog.text
