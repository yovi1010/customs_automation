"""Offline coverage and bounded visual-recovery regressions for packet triage."""

from __future__ import annotations

import base64
import asyncio
import io
import json
import hashlib
from types import SimpleNamespace

import pytest

from app import main
from customs_assistant.batch.document_intelligence.extraction_editor import (
    DocumentExtractionEditor,
    _split_text_chunks,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.triage import _coverage_text_chunks
from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent


def test_ordered_coverage_chunks_reconstruct_text_without_gaps() -> None:
    text = "BEGIN FACT\n" + ("middle evidence and units kg MT\n" * 40) + "END FACT"

    triage_chunks = _coverage_text_chunks(text, 90)
    editor_chunks = _split_text_chunks(text, 90)

    assert "".join(triage_chunks) == text
    assert "".join(editor_chunks) == text
    assert all(len(chunk) <= 90 for chunk in triage_chunks)
    assert all(len(chunk) <= 90 for chunk in editor_chunks)
    assert triage_chunks == _coverage_text_chunks(text, 90)
    assert "BEGIN FACT" in triage_chunks[0]
    assert "END FACT" in triage_chunks[-1]


@pytest.mark.asyncio
async def test_editor_sends_all_plain_text_chunks_in_stable_order() -> None:
    class Provider:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        async def generate(self, prompt: str, **kwargs: object) -> str:
            self.prompts.append(prompt)
            return json.dumps({
                "classification": {"document_type": "unknown", "verdict": "confirm", "confidence": 0.2},
                "fields": [],
            })

        async def generate_with_image(self, *args: object, **kwargs: object) -> str:
            raise AssertionError("No image should be used in this text-only test")

    provider = Provider()
    editor = DocumentExtractionEditor(provider, max_chars=100)
    text = "FIRST PAGE FACT\n" + ("middle technical filler kg density\n" * 25) + "LAST PAGE COMPOSITION"

    result = await editor.generate(
        ocr_text=text,
        filename="combined-attachment.pdf",
        schema=get_review_schema(DocumentType.UNKNOWN),
        draft={},
        deterministic_type=DocumentType.UNKNOWN,
    )

    assert result is not None
    assert len(provider.prompts) > 2
    assert "FIRST PAGE FACT" in provider.prompts[0]
    assert any("density" in prompt for prompt in provider.prompts[1:-1])
    assert "LAST PAGE COMPOSITION" in provider.prompts[-1]


@pytest.mark.asyncio
async def test_editor_uses_one_original_image_with_chunked_evidence() -> None:
    class Provider:
        def __init__(self) -> None:
            self.text_calls = 0
            self.image_calls = 0

        async def generate(self, prompt: str, **kwargs: object) -> str:
            self.text_calls += 1
            return json.dumps({
                "classification": {"document_type": "unknown", "verdict": "confirm", "confidence": 0.2},
                "fields": [],
            })

        async def generate_with_image(self, prompt: str, image_base64: str, **kwargs: object) -> str:
            self.image_calls += 1
            return json.dumps({
                "classification": {"document_type": "unknown", "verdict": "confirm", "confidence": 0.2},
                "fields": [],
            })

    provider = Provider()
    editor = DocumentExtractionEditor(provider, max_chars=60)
    await editor.generate(
        ocr_text="[photo-only page]\n" + ("visible supporting text " * 8),
        filename="photo.pdf",
        schema=get_review_schema(DocumentType.UNKNOWN),
        draft={},
        deterministic_type=DocumentType.UNKNOWN,
        source_image_base64="synthetic-image-base64",
    )

    assert provider.image_calls == 1
    assert provider.text_calls > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["invalid_json", "provider_error"])
async def test_skipped_editor_chunks_are_explicitly_unchecked(failure: str) -> None:
    class Provider:
        calls = 0

        async def generate(self, prompt: str, **kwargs: object) -> str:
            self.calls += 1
            if self.calls == 1:
                return json.dumps({
                    "classification": {"document_type": "unknown", "verdict": "confirm", "confidence": 0.2},
                    "fields": [],
                })
            if failure == "provider_error":
                raise TimeoutError("Synthetic provider timeout")
            return "not-json"

        async def generate_with_image(self, *args: object, **kwargs: object) -> str:
            raise AssertionError("No source image was supplied")

    provider = Provider()
    agent = DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    )
    agent.max_chars = 60
    filename = "chunked-unknown.pdf"
    result = await agent.enrich_bundle(
        ocr_text="Beginning evidence\n" + ("middle material evidence " * 8) + "END FACT",
        base_bundle=DocumentBundle(documents=[DocumentRecord(
            filename=filename,
            document_type=DocumentType.UNKNOWN,
            role=DocumentRole.UNKNOWN,
        )]),
        filename=filename,
        document_type_override=DocumentType.UNKNOWN,
    )

    trace = result.extraction_run_traces[-1]
    assert trace.terminal_status.value == "needs_review"
    assert "evidence_chunk_unchecked" in trace.issue_codes
    assert trace.unchecked_evidence_chunk_indexes
    field_event = next(event for event in trace.events if event.stage.value == "field_edit")
    assert "evidence_chunk_unchecked" in field_event.reason_codes
    assert provider.calls > 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["text", "image", "structured"])
async def test_editor_preserves_successful_chunks_after_provider_failure(mode: str) -> None:
    """A failed middle chunk cannot discard fields from successful chunks."""
    class Provider:
        model = "gpt-6-luna" if mode == "structured" else "synthetic"
        calls = 0

        async def generate(self, **kwargs: object) -> str:
            self.calls += 1
            if self.calls == 2:
                raise TimeoutError("Synthetic provider timeout")
            key = "goods.description" if self.calls == 1 else "goods.material_family"
            return json.dumps({
                "classification": {"document_type": "unknown", "verdict": "confirm", "confidence": 0.2},
                "restart_required": False,
                "fields": [{"key": key, "verdict": "replace", "value": "synthetic resin",
                            "source_excerpt": "synthetic resin", "confidence": 0.6}],
            })

        async def generate_with_image(self, **kwargs: object) -> str:
            return await self.generate(**kwargs)

        async def generate_structured(self, **kwargs: object) -> object:
            from customs_assistant.batch.document_intelligence.extraction_editor import ExtractionEditorWireResponse
            raw = await self.generate(**kwargs)
            return SimpleNamespace(parsed=ExtractionEditorWireResponse.model_validate_json(raw))

    provider = Provider()
    result = await DocumentExtractionEditor(provider).generate(
        ocr_text="synthetic resin", filename="synthetic.pdf",
        schema=get_review_schema(DocumentType.UNKNOWN), draft={},
        deterministic_type=DocumentType.UNKNOWN,
        evidence_chunks=["synthetic resin"] * 3,
        source_image_base64="synthetic-image" if mode == "image" else None,
    )
    assert result is not None
    assert result.unprocessed_chunk_indexes == [2]
    assert {edit.key for edit in result.fields} == {"goods.description", "goods.material_family"}
    assert provider.calls == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["first_provider_error", "cancel_after_success"])
async def test_editor_preserves_initial_failure_and_cancellation_semantics(failure: str) -> None:
    class Provider:
        calls = 0

        async def generate(self, **kwargs: object) -> str:
            self.calls += 1
            if failure == "first_provider_error":
                raise TimeoutError("Synthetic provider unavailable")
            if self.calls == 2:
                raise asyncio.CancelledError()
            return json.dumps({
                "classification": {"document_type": "unknown", "verdict": "confirm", "confidence": 0.2},
                "fields": [],
            })

    provider = Provider()
    with pytest.raises(TimeoutError if failure == "first_provider_error" else asyncio.CancelledError):
        await DocumentExtractionEditor(provider).generate(
            ocr_text="synthetic", filename="synthetic.pdf",
            schema=get_review_schema(DocumentType.UNKNOWN), draft={},
            deterministic_type=DocumentType.UNKNOWN,
            evidence_chunks=["synthetic"] * 3,
        )
    assert provider.calls == (1 if failure == "first_provider_error" else 2)


@pytest.mark.asyncio
async def test_conflicting_chunk_facts_remain_unresolved_with_chunk_indexes() -> None:
    class Provider:
        async def generate(self, prompt: str, **kwargs: object) -> str:
            if "Composition: polypropylene resin" in prompt:
                value = "polypropylene resin"
            elif "Composition: polyethylene resin" in prompt:
                value = "polyethylene resin"
            else:
                value = ""
            fields = ([{
                "key": "goods.material_family", "verdict": "replace", "value": value,
                "source_excerpt": f"Composition: {value}", "confidence": 0.6,
            }] if value else [])
            return json.dumps({
                "classification": {"document_type": "unknown", "verdict": "unknown", "confidence": 0.2},
                "fields": fields,
            })

        async def generate_with_image(self, *args: object, **kwargs: object) -> str:
            raise AssertionError("No source image was supplied")

    filename = "conflicting-unknown.pdf"
    text = (
        "Composition: polypropylene resin\n"
        + ("middle supporting evidence and detail " * 8)
        + "\nComposition: polyethylene resin"
    )
    agent = DocumentObjectExtractionAgent(
        llm_provider=Provider(), enabled=True, repair_enabled=False, verify_material_fields=False,
    )
    agent.max_chars = 100
    result = await agent.enrich_bundle(
        ocr_text=text,
        base_bundle=DocumentBundle(documents=[DocumentRecord(
            filename=filename, document_type=DocumentType.UNKNOWN, role=DocumentRole.UNKNOWN,
        )]),
        filename=filename,
        document_type_override=DocumentType.UNKNOWN,
    )

    trace = result.extraction_run_traces[-1]
    assert trace.terminal_status.value == "needs_review"
    assert "evidence_chunk_conflict" in trace.issue_codes
    chunks = trace.unresolved_evidence_field_conflicts["goods.material_family"]
    assert len(chunks) == 2
    assert chunks[0] < chunks[1]
    assert not any(fact.key == "goods.material_family" for fact in result.declaration_facts.alternatives)


def test_upload_finalization_renders_one_photo_only_source_page(monkeypatch) -> None:
    from PIL import Image

    image_buffer = io.BytesIO()
    Image.new("RGB", (16, 12), "white").save(image_buffer, format="PNG")
    monkeypatch.setitem(main._ocr_page_text_cache, 93421, ["![photo](img-1.jpg)"])
    monkeypatch.setattr(main, "render_pdf_page_to_png", lambda content, page_number, dpi=180: image_buffer.getvalue())
    row = SimpleNamespace(id=93421, content=b"%PDF synthetic fixture")

    recovered = main._first_visual_recovery_source([row])

    assert recovered is not None
    file_id, page_number, encoded = recovered
    assert (file_id, page_number) == (93421, 1)
    decoded = base64.b64decode(encoded)
    assert decoded.startswith(b"\xff\xd8")


def test_upload_finalization_targets_ocr_degraded_page(monkeypatch) -> None:
    from customs_assistant.batch.ocr_quality import OcrPageResult, OcrPageQualityIssue

    monkeypatch.setitem(main._ocr_page_text_cache, 93423, ["Readable but incomplete text"])
    monkeypatch.setitem(main._ocr_page_result_cache, 93423, [OcrPageResult(
        page_number=1,
        quality_score=0.91,
        issues=[OcrPageQualityIssue.LOW_TEXT_DENSITY],
    )])
    monkeypatch.setattr(main, "render_pdf_page_to_png", lambda content, page_number, dpi=180: b"bad image")
    row = SimpleNamespace(id=93423, content=b"%PDF synthetic fixture")

    recovered = main._first_visual_recovery_source([row])

    assert recovered == (93423, 1, "")


def test_unknown_schema_keeps_provisional_material_facts() -> None:
    schema = get_review_schema(DocumentType.UNKNOWN)
    keys = {field.key for field in schema.fields}

    assert {"goods.description", "goods.material_family", "goods.grade_or_application"} <= keys


@pytest.mark.asyncio
async def test_unknown_type_retains_composition_as_a_provisional_fact() -> None:
    class Provider:
        async def generate(self, prompt: str, **kwargs: object) -> str:
            return json.dumps({
                "classification": {"document_type": "unknown", "verdict": "confirm", "confidence": 0.2},
                "fields": [{
                    "key": "goods.material_family",
                    "verdict": "replace",
                    "value": "polypropylene resin",
                    "source_excerpt": "Composition: polypropylene resin",
                    "confidence": 0.55,
                }],
            })

        async def generate_with_image(self, *args: object, **kwargs: object) -> str:
            raise AssertionError("Text evidence should be sufficient")

    filename = "uncertain-supporting.pdf"
    bundle = DocumentBundle(documents=[DocumentRecord(
        filename=filename,
        document_type=DocumentType.UNKNOWN,
        role=DocumentRole.UNKNOWN,
    )])
    result = await DocumentObjectExtractionAgent(
        llm_provider=Provider(),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text="Unclassified supporting note\nComposition: polypropylene resin",
        base_bundle=bundle,
        filename=filename,
        document_type_override=DocumentType.UNKNOWN,
    )

    assert result.documents[0].document_type is DocumentType.UNKNOWN
    fact = next(
        fact for fact in result.declaration_facts.alternatives
        if fact.key == "goods.material_family" and fact.value == "polypropylene resin"
    )
    assert fact.requires_confirmation is True
    assert "Provisional supporting-document observation" in fact.notes
    assert fact.anchors


@pytest.mark.asyncio
async def test_image_only_fact_stays_an_unverified_page_anchored_candidate() -> None:
    class Provider:
        async def generate(self, prompt: str, **kwargs: object) -> str:
            return json.dumps({
                "classification": {"document_type": "unknown", "verdict": "unknown", "confidence": 0.2},
                "fields": [],
            })

        async def generate_with_image(self, prompt: str, image_base64: str, **kwargs: object) -> str:
            return json.dumps({
                "classification": {"document_type": "unknown", "verdict": "unknown", "confidence": 0.2},
                "fields": [{
                    "key": "goods.material_family",
                    "verdict": "replace",
                    "value": "polypropylene resin",
                    "source_excerpt": "Composition: polypropylene resin",
                    "confidence": 0.6,
                }],
            })

    filename = "photo-only-supporting.pdf"
    result = await DocumentObjectExtractionAgent(
        llm_provider=Provider(),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text="",
        base_bundle=DocumentBundle(documents=[DocumentRecord(
            filename=filename,
            document_type=DocumentType.UNKNOWN,
            role=DocumentRole.UNKNOWN,
        )]),
        filename=filename,
        document_type_override=DocumentType.UNKNOWN,
        source_image_base64="synthetic-image-base64",
        source_image_page_number=3,
    )

    candidate = next((
        fact for fact in result.declaration_facts.alternatives
        if fact.key == "goods.material_family" and fact.value == "polypropylene resin"
    ), None)
    assert candidate is not None, [(trace.terminal_status, trace.issue_codes) for trace in result.extraction_run_traces]
    assert candidate.requires_confirmation is True
    assert candidate.verification_status.value == "not_checked"
    assert candidate.anchors[0].source_type == "original_source_image_candidate"
    assert candidate.anchors[0].page_number == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("image_failure", [False, True])
async def test_finalization_rereads_cached_photo_page_once_and_keeps_both_runs(
    monkeypatch, image_failure: bool,
) -> None:
    from PIL import Image
    from customs_assistant.batch.ocr_quality import OcrPageResult, OcrPageQualityIssue
    from customs_assistant.batch.document_intelligence.models import ExtractionRunStatus

    image_buffer = io.BytesIO()
    Image.new("RGB", (16, 12), "white").save(image_buffer, format="PNG")
    file_id = 93429 + int(image_failure)
    filename = f"photo-{file_id}.pdf"
    text = "[photo-only page]"
    content = b"%PDF synthetic finalization fixture"

    class Provider:
        image_calls = 0

        async def generate(self, prompt: str, **kwargs: object) -> str:
            return json.dumps({
                "classification": {"document_type": "unknown", "verdict": "unknown", "confidence": 0.2},
                "fields": [],
            })

        async def generate_with_image(self, prompt: str, image_base64: str, **kwargs: object) -> str:
            self.image_calls += 1
            if image_failure:
                raise RuntimeError("synthetic image provider failure")
            return json.dumps({
                "classification": {"document_type": "unknown", "verdict": "unknown", "confidence": 0.2},
                "fields": [{
                    "key": "goods.material_family", "verdict": "replace",
                    "value": "polypropylene resin",
                    "source_excerpt": "Composition: polypropylene resin", "confidence": 0.6,
                }],
            })

    provider = Provider()
    monkeypatch.setattr(
        main,
        "DocumentObjectExtractionAgent",
        lambda: DocumentObjectExtractionAgent(
            llm_provider=provider, enabled=True, repair_enabled=False, verify_material_fields=False,
        ),
    )
    monkeypatch.setattr(main, "_publish_scan_fact_preview", lambda *_: None)
    monkeypatch.setattr(main, "render_pdf_page_to_png", lambda *_args, **_kwargs: image_buffer.getvalue())
    monkeypatch.setitem(main._ocr_cache, file_id, text)
    monkeypatch.setitem(main._ocr_page_text_cache, file_id, [text])
    monkeypatch.setitem(main._ocr_page_result_cache, file_id, [OcrPageResult(
        page_number=1, quality_score=0.2, issues=[OcrPageQualityIssue.LOW_TEXT_DENSITY],
    )])
    row = {"id": file_id, "filename": filename, "content": content, "is_primary": True}

    original = await main._build_review_document_bundle(
        file_id=file_id, filename=filename, text_data=text, source_type="ocr",
    )
    original_traces = list(original.extraction_run_traces)
    assert original_traces and original_traces[-1].terminal_status is ExtractionRunStatus.COMPLETE

    request = main._ConfirmedBatchFinalizationRequest(
        job_id=f"visual-{file_id}", session_id="synthetic",
        files=(row,), form={}, ocr_text=text, origin_config={},
        regulatory_context=main.TaricRegulatoryContext(), language="en",
        packet_input_hash=hashlib.sha256(content).hexdigest(),
    )
    finalized = await main._enrich_finalized_shipment_bundle(
        request, active_file_id=file_id, shipment_bundle=original,
    )
    finalized_again = await main._enrich_finalized_shipment_bundle(
        request, active_file_id=file_id, shipment_bundle=finalized,
    )

    assert provider.image_calls == 1
    assert len(finalized_again.extraction_run_traces) == 2
    assert finalized_again.extraction_run_traces[0].run_id == original_traces[0].run_id
    assert finalized_again.extraction_run_traces[0].terminal_status is ExtractionRunStatus.COMPLETE
    reread = finalized_again.extraction_run_traces[-1]
    assert reread.terminal_status is (
        ExtractionRunStatus.FAILED if image_failure else ExtractionRunStatus.COMPLETE
    )
    assert not any(value.startswith(f"visual_page_not_checked:file:{file_id}:page:1")
                   for value in finalized_again.missing_information)
    marker = next(
        value for value in finalized_again.missing_information
        if value.startswith(f"visual_page_recovery_attempted:file:{file_id}:page:1:")
    )
    assert hashlib.sha256(content).hexdigest() in marker
    if not image_failure:
        candidate = next(
            fact for fact in finalized_again.declaration_facts.alternatives
            if fact.key == "goods.material_family" and fact.value == "polypropylene resin"
        )
        assert candidate.requires_confirmation is True
        assert candidate.anchors[0].page_number == 1
