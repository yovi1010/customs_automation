"""Bounded document extraction followed by the existing packet reconciler."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from typing import TYPE_CHECKING
from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence.models import DocumentBundle, DocumentInput, ExtractionRunStatus, ExtractionRunTrace
from customs_assistant.batch.document_intelligence.reconciler import DocumentReconciler
from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent
from customs_assistant.core.config import get_config
from customs_assistant.core.extraction_profiles import ExtractionDeploymentProfile

if TYPE_CHECKING:
    from customs_assistant.batch.orchestration import DurableStageOrchestrator


class VisualRecoveryInput(BaseModel):
    """One selected weak OCR page, retained only for the current extraction."""
    file_id: int
    page_number: int
    image_base64: str = Field(repr=False)


def _usable_extraction(bundle: DocumentBundle) -> bool:
    """Keep business review results, but never reuse a provider failure."""
    return bool(bundle.extraction_run_traces) and all(
        trace.terminal_status not in {ExtractionRunStatus.FAILED, ExtractionRunStatus.NOT_CHECKED}
        and not set(trace.issue_codes) & {"candidate_provider_failed", "provider_failed", "repair_provider_failed"}
        for trace in bundle.extraction_run_traces
    )


async def extract_packet_documents(
    documents: list[DocumentInput], *, profile: ExtractionDeploymentProfile,
    job_id: str, owner_id: str, tenant_id: str, language: str,
    orchestrator: DurableStageOrchestrator | None = None,
    on_document: Callable[[DocumentInput, DocumentBundle, int, int], None] | None = None,
    visual_recovery: VisualRecoveryInput | None = None,
) -> DocumentBundle:
    """Extract isolated documents concurrently, persist successes, then reconcile.

    Cache entries belong to one job and bind the entire input, layout and profile.
    No task mutates another document or the shared packet. Failed outputs remain
    reviewable but are not cached as successful extraction.
    """
    config = get_config()
    recovery_document = next((doc for doc in documents if visual_recovery is not None
        and visual_recovery.image_base64.strip()
        and doc.file_id == visual_recovery.file_id
        and (not doc.page_range or visual_recovery.page_number in doc.page_range)), None)
    inputs = [document for document in documents if document.text.strip() or document is recovery_document]
    semaphore = asyncio.Semaphore(config.document_extraction_max_concurrency)
    completed = 0

    async def extract_one(document: DocumentInput) -> DocumentBundle:
        nonlocal completed
        async with semaphore:
            agent = DocumentObjectExtractionAgent(deployment_profile=profile)
            input_digest = hashlib.sha256(document.model_dump_json().encode()).hexdigest()
            recovery = visual_recovery if document is recovery_document else None
            settings = {
                "interpretation_contract": "source-scope.v2",
                "input": input_digest, "profile": profile.canonical_sha256(),
                "model": profile.llm_model or config.document_extraction.model,
                "max_chars": agent.max_chars, "verify": agent.verify_material_fields,
                "repair": agent.repair_enabled, "language": language,
                "verification_threshold": getattr(agent, "verification_confidence_threshold", None),
                "verify_high_impact": getattr(agent, "always_verify_high_impact_fields", None),
                "repair_attempts": getattr(agent, "repair_max_attempts", None),
                "visual_recovery": hashlib.sha256(recovery.image_base64.encode()).hexdigest() if recovery else None,
            }
            if document.confirmed_document_type == "commercial_invoice" or document.is_primary:
                settings["candidate_wire_contract"] = "inventory-bound.v2"
            attempt = None
            output = None
            if orchestrator is not None:
                attempt = await asyncio.to_thread(
                    orchestrator.enqueue, job_id, "document_extraction", settings,
                    stage_version="document-extraction.v2", max_attempts=3,
                )
                if attempt.state == "completed" and attempt.artifact_digest:
                    payload = await asyncio.to_thread(
                        orchestrator.artifact, attempt.artifact_digest, job_id=job_id,
                        owner_id=owner_id, tenant_id=tenant_id,
                    )
                    output = DocumentBundle.model_validate(json.loads(payload))
                    if not _usable_extraction(output):
                        # Preserve the immutable historical result; recover only
                        # this failed document under the corrected wire contract.
                        output = None
                        attempt = await asyncio.to_thread(
                            orchestrator.enqueue, job_id, "document_extraction", settings,
                            stage_version="document-extraction.responses-strict.v3", max_attempts=3,
                        )
                        if attempt.state == "completed" and attempt.artifact_digest:
                            payload = await asyncio.to_thread(
                                orchestrator.artifact, attempt.artifact_digest, job_id=job_id,
                                owner_id=owner_id, tenant_id=tenant_id,
                            )
                            output = DocumentBundle.model_validate(json.loads(payload))
                if output is None:
                    attempt = await asyncio.to_thread(
                        orchestrator.claim, job_id, attempt.stage, attempt.input_key,
                        f"document:{input_digest}", lease_seconds=config.document_extraction_timeout_seconds + 30,
                    )
                    if attempt is None:
                        raise RuntimeError("Document extraction is already running or its retry budget is exhausted.")
            if output is None:
                base = await asyncio.to_thread(
                    DocumentReconciler().reconcile_documents, [document],
                    include_empty_documents=recovery is not None,
                )
                async def enrich_and_recover() -> DocumentBundle:
                    extracted = await agent.enrich_bundle(
                            ocr_text=document.text, base_bundle=base, filename=document.filename,
                            source_type="authoritative_llm_schema_extraction",
                            document_type_override=document.confirmed_document_type,
                            document_type_locked=document.reviewer_confirmed,
                            layout_artifact=document.layout_artifacts[0] if document.layout_artifacts else None,
                            language=language,
                            user_primary_filename=document.filename if document.is_primary or document.primary_selection_intent else "",
                            source_image_base64=recovery.image_base64 if recovery else None,
                            source_image_page_number=recovery.page_number if recovery else None,
                    )
                    return await agent.recover_technical_facts(
                        bundle=extracted, filename=document.filename, cached_text=document.text, language=language,
                    )
                try:
                    output = await asyncio.wait_for(enrich_and_recover(), timeout=config.document_extraction_timeout_seconds)
                    if recovery:
                        output.missing_information.append(f"visual_page_recovery_requires_review:file:{recovery.file_id}:page:{recovery.page_number}")
                    if attempt is not None:
                        if not _usable_extraction(output):
                            await asyncio.to_thread(orchestrator.fail, attempt, "unusable extraction")
                        else:
                            await asyncio.to_thread(orchestrator.commit, attempt, output.model_dump(mode="json"))
                except TimeoutError:
                    if attempt is not None:
                        await asyncio.to_thread(orchestrator.fail, attempt, "document extraction timed out")
                    output = base
                    record = base.documents[0]
                    output.extraction_run_traces.append(ExtractionRunTrace(
                        run_id=f"timeout:{input_digest}", document_id=record.document_id,
                        schema_document_type=record.document_type, schema_role=record.role,
                        prompt_version=profile.prompt_version, extractor_version=profile.parser_version,
                        extraction_profile_version=profile.version, terminal_status=ExtractionRunStatus.FAILED,
                        failure_error_class="TimeoutError",
                    ))
                    output.missing_information.append(f"document_extraction_timeout:{record.document_id}")
                except BaseException:
                    if attempt is not None:
                        await asyncio.to_thread(orchestrator.fail, attempt, "interrupted extraction")
                    raise
            completed += 1
            if on_document is not None:
                on_document(document, output, completed, len(inputs))
            return output

    tasks = [asyncio.create_task(extract_one(document)) for document in inputs]
    try:
        children = await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    merged = await asyncio.to_thread(
        DocumentReconciler().reconcile_documents, inputs, packet_id=job_id,
        tenant_id=tenant_id, extracted_bundles=children,
        include_empty_documents=recovery_document is not None,
    )
    # Packet reconciliation recomputes missing fields. Keep the distinct visual
    # review requirement alongside the still-unverified recovered candidates.
    if recovery_document is not None and visual_recovery is not None:
        marker = f"visual_page_recovery_requires_review:file:{visual_recovery.file_id}:page:{visual_recovery.page_number}"
        if any(marker in child.missing_information for child in children) and marker not in merged.missing_information:
            merged.missing_information.append(marker)
    return merged
