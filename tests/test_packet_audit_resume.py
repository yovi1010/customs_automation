"""Successful decision resumption repairs stale finalization progress."""

import pytest

from customs_assistant.batch.models import PacketFinalizationStage, PacketFinalizationStatus
from customs_assistant.batch.orchestration import BatchJobRepository
from tests.test_batch_approved_stage_resume import _approved_job, _processor


@pytest.mark.asyncio
async def test_successful_resume_updates_current_progress_and_preserves_failure(tmp_path):
    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job()
    job.packet_finalization.stage = PacketFinalizationStage.VALIDATION
    job.packet_finalization.status = PacketFinalizationStatus.FAILED
    job.packet_finalization.percent = 75
    repository[job.job_id] = job
    await _processor(repository, result).resume_approved_job(job.job_id, owner_id="owner-1", tenant_id="tenant-1")
    saved = repository.get_scoped(job.job_id, owner_id="owner-1", tenant_id="tenant-1")
    assert saved.packet_finalization.status == PacketFinalizationStatus.COMPLETE
    assert saved.packet_finalization.percent == 100
    assert saved.packet_finalization_history[-1].status == PacketFinalizationStatus.FAILED
    assert saved.packet_finalization_history[-1].percent == 75
