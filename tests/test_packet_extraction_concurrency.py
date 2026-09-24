"""Extraction is bounded, isolated, resumable, and independent of OCR progress."""

import asyncio
import json

import pytest

from customs_assistant.batch.document_intelligence import packet_extraction as service
from customs_assistant.batch.document_intelligence.models import DocumentInput, ExtractionRunStatus, ExtractionRunTrace
from customs_assistant.batch.models import BatchJob
from customs_assistant.batch.orchestration import BatchJobRepository, DurableStageOrchestrator
from customs_assistant.core.config import get_config
from customs_assistant.core.extraction_profiles import MISTRAL_LUNA_V1_EXTRACTION_PROFILE


@pytest.mark.asyncio
@pytest.mark.parametrize("ocr_text", ["", " \n\t"])
async def test_blank_ocr_selected_for_visual_recovery_survives_packet_merge(monkeypatch, ocr_text):
    """Image-only evidence stays in the packet as an unverified sourced candidate."""
    from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent
    from customs_assistant.batch.document_intelligence.models import DocumentType

    class Provider:
        image_calls = 0

        async def generate_with_image(self, prompt, image_base64, **kwargs):
            self.image_calls += 1
            assert image_base64 == "synthetic-image"
            return json.dumps({
                "classification": {"document_type": "unknown", "verdict": "unknown", "confidence": 0.2},
                "fields": [{
                    "key": "goods.material_family", "verdict": "replace",
                    "value": "polypropylene resin", "source_excerpt": "Composition: polypropylene resin",
                    "confidence": 0.6,
                }],
            })

        async def generate(self, *args, **kwargs):
            raise AssertionError("Blank OCR must use the supplied source image")

    provider = Provider()
    monkeypatch.setattr(service, "DocumentObjectExtractionAgent", lambda **kwargs: DocumentObjectExtractionAgent(
        llm_provider=provider, enabled=True, repair_enabled=False, verify_material_fields=False, **kwargs,
    ))
    documents = [
        DocumentInput(filename="selected-photo.pdf", file_id=7, page_range=[3], text=ocr_text,
                      confirmed_document_type=DocumentType.UNKNOWN),
        DocumentInput(filename="other-page.pdf", file_id=7, page_range=[2], text=""),
        DocumentInput(filename="other-file.pdf", file_id=8, page_range=[3], text=""),
    ]
    output = await service.extract_packet_documents(
        documents, profile=MISTRAL_LUNA_V1_EXTRACTION_PROFILE, job_id="photo-recovery", owner_id="owner",
        tenant_id="tenant", language="en",
        visual_recovery=service.VisualRecoveryInput(file_id=7, page_number=3, image_base64="synthetic-image"),
    )

    assert provider.image_calls == 1
    assert [record.filename for record in output.documents] == ["selected-photo.pdf"]
    candidate = next(fact for fact in output.declaration_facts.alternatives
                     if fact.key == "goods.material_family")
    assert candidate.value == "polypropylene resin"
    assert candidate.requires_confirmation is True
    assert candidate.verification_status.value == "not_checked"
    assert candidate.anchors[0].source_document == "selected-photo.pdf"
    assert candidate.anchors[0].page_number == 3
    assert candidate.anchors[0].source_type == "original_source_image_candidate"
    assert "visual_page_recovery_requires_review:file:7:page:3" in output.missing_information
    assert [document.text for document in documents] == [ocr_text, "", ""]


@pytest.mark.asyncio
async def test_bounded_isolated_extraction_reuses_completed_results_and_invalidates_changes(monkeypatch, tmp_path):
    config = get_config().model_copy(update={"document_extraction_max_concurrency": 2})
    monkeypatch.setattr(service, "get_config", lambda: config)
    state = {"active": 0, "peak": 0, "calls": []}
    first_pair = asyncio.Event()

    class Agent:
        max_chars = 12000
        verify_material_fields = True
        repair_enabled = True

        def __init__(self, **kwargs):
            pass

        async def enrich_bundle(self, *, base_bundle, filename, **kwargs):
            assert len(base_bundle.documents) == 1
            state["calls"].append(filename)
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            if state["active"] == 2:
                first_pair.set()
            await asyncio.wait_for(first_pair.wait(), timeout=2)
            await asyncio.sleep(0)
            state["active"] -= 1
            record = base_bundle.documents[0]
            base_bundle.extraction_run_traces.append(ExtractionRunTrace(
                run_id=filename, document_id=record.document_id,
                schema_document_type=record.document_type, schema_role=record.role,
                prompt_version="test", extractor_version="test",
                extraction_profile_version=MISTRAL_LUNA_V1_EXTRACTION_PROFILE.version,
                terminal_status=ExtractionRunStatus.COMPLETE,
            ))
            return base_bundle

        async def recover_technical_facts(self, *, bundle, **kwargs):
            return bundle

    monkeypatch.setattr(service, "DocumentObjectExtractionAgent", Agent)
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository["test"] = BatchJob(job_id="test", owner_id="owner", tenant_id="tenant")
    orchestrator = DurableStageOrchestrator(repository)
    documents = [DocumentInput(filename=f"packing-{n}.pdf", file_id=n,
        text=f"PACKING LIST\nContainer SYN{n}\n10 packages") for n in range(1, 5)]
    kwargs = dict(profile=MISTRAL_LUNA_V1_EXTRACTION_PROFILE, job_id="test", owner_id="owner",
                  tenant_id="tenant", language="en", orchestrator=orchestrator)
    first = await service.extract_packet_documents(documents, **kwargs)
    assert state["peak"] == 2
    assert [record.filename for record in first.documents] == [doc.filename for doc in documents]
    assert len(state["calls"]) == 4
    second = await service.extract_packet_documents(documents, **kwargs)
    assert len(state["calls"]) == 4
    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    documents[2] = documents[2].model_copy(update={"text": "PACKING LIST\n12 packages"})
    await service.extract_packet_documents(documents, **kwargs)
    assert state["calls"][-1] == "packing-3.pdf"
    assert len(state["calls"]) == 5


@pytest.mark.asyncio
async def test_ocr_preview_does_not_invoke_entity_extraction(monkeypatch):
    import app.main as app_main

    def forbidden():
        raise AssertionError("entity extraction occupied an OCR queue slot")

    monkeypatch.setattr(app_main, "DocumentObjectExtractionAgent", forbidden)
    bundle = await app_main._build_review_document_bundle(
        file_id=-999, filename="packing.pdf", text_data="PACKING LIST\n10 packages",
        source_type="ocr", cache=False, extract=False,
    )
    assert bundle.documents
    assert not bundle.extraction_run_traces


@pytest.mark.asyncio
async def test_recovery_is_bounded_and_timeout_preserves_reviewable_document(monkeypatch):
    config = get_config().model_copy(update={"document_extraction_timeout_seconds": 0.01})
    monkeypatch.setattr(service, "get_config", lambda: config)

    class Agent:
        max_chars = 12000
        verify_material_fields = True
        repair_enabled = True

        def __init__(self, **kwargs):
            pass

        async def enrich_bundle(self, *, base_bundle, **kwargs):
            return base_bundle

        async def recover_technical_facts(self, **kwargs):
            await asyncio.sleep(10)

    monkeypatch.setattr(service, "DocumentObjectExtractionAgent", Agent)
    output = await asyncio.wait_for(service.extract_packet_documents(
        [DocumentInput(filename="packing.pdf", text="PACKING LIST\n10 packages")],
        profile=MISTRAL_LUNA_V1_EXTRACTION_PROFILE, job_id="timeout", owner_id="owner",
        tenant_id="tenant", language="en"), timeout=1)
    assert len(output.documents) == 1
    assert output.extraction_run_traces[0].terminal_status == ExtractionRunStatus.FAILED
    assert output.extraction_run_traces[0].failure_error_class == "TimeoutError"


@pytest.mark.asyncio
async def test_legacy_cached_provider_failure_recovers_only_failed_document(monkeypatch, tmp_path):
    calls = []
    class Agent:
        max_chars = 12000
        verify_material_fields = True
        repair_enabled = True
        def __init__(self, **kwargs):
            pass
        async def enrich_bundle(self, *, base_bundle, filename, **kwargs):
            calls.append(filename)
            record = base_bundle.documents[0]
            failed = filename == "invoice.pdf" and calls.count(filename) == 1
            base_bundle.extraction_run_traces.append(ExtractionRunTrace(
                run_id=filename, document_id=record.document_id,
                schema_document_type=record.document_type, schema_role=record.role,
                prompt_version="test", extractor_version="test",
                terminal_status=ExtractionRunStatus.BLOCKED if failed else ExtractionRunStatus.COMPLETE,
                issue_codes=["candidate_provider_failed"] if failed else [],
            ))
            return base_bundle
        async def recover_technical_facts(self, *, bundle, **kwargs):
            return bundle
    monkeypatch.setattr(service, "DocumentObjectExtractionAgent", Agent)
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository["test"] = BatchJob(job_id="test", owner_id="owner", tenant_id="tenant")
    kwargs = dict(profile=MISTRAL_LUNA_V1_EXTRACTION_PROFILE, job_id="test", owner_id="owner",
        tenant_id="tenant", language="en", orchestrator=DurableStageOrchestrator(repository))
    documents = [DocumentInput(filename=name, file_id=index, text=f"PACKING LIST\n{index} packages")
                 for index, name in enumerate(["invoice.pdf", "packing.pdf"], start=1)]
    # Seed the exact legacy mistake: a provider rejection stored as completed.
    usable = service._usable_extraction
    monkeypatch.setattr(service, "_usable_extraction", lambda bundle: True)
    await service.extract_packet_documents(documents, **kwargs)
    monkeypatch.setattr(service, "_usable_extraction", usable)
    await service.extract_packet_documents(documents, **kwargs)
    await service.extract_packet_documents(documents, **kwargs)
    assert calls.count("invoice.pdf") == 2
    assert calls.count("packing.pdf") == 1
