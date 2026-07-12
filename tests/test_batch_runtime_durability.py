"""Regression coverage for the durable default batch runtime."""

from unittest.mock import Mock

from app.state import build_batch_processor, recover_batch_jobs
from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.core.config import CustomsConfig


def test_runtime_processor_uses_configured_durable_repository(tmp_path):
    path = tmp_path / "isolated" / "jobs.sqlite"
    processor = build_batch_processor(CustomsConfig(batch_job_repository_path=str(path)))

    assert isinstance(processor.job_repository, BatchJobRepository)
    assert processor.job_repository.path == str(path)
    assert processor.stage_orchestrator is not None
    assert path.exists()


def test_recovery_is_explicitly_invoked_at_startup_boundary():
    processor = Mock()
    processor.recover_pending_jobs.return_value = 2

    assert recover_batch_jobs(processor) == 2
    processor.recover_pending_jobs.assert_called_once_with()


def test_repository_path_environment_override_is_isolated(monkeypatch, tmp_path):
    first = tmp_path / "first.sqlite"
    second = tmp_path / "second.sqlite"
    monkeypatch.setenv("CUSTOMS_BATCH_JOB_REPOSITORY_PATH", str(first))
    first_config = CustomsConfig()
    monkeypatch.setenv("CUSTOMS_BATCH_JOB_REPOSITORY_PATH", str(second))
    second_config = CustomsConfig()

    assert first_config.batch_job_repository_path == str(first)
    assert second_config.batch_job_repository_path == str(second)
