import logging
import os
import re
import sys
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

# Add project root and src to sys.path to ensure imports work correctly
ROOT_DIR = Path(__file__).parent.parent
SRC_DIR = ROOT_DIR / "src"

paths_to_add = [str(ROOT_DIR), str(SRC_DIR)]
for p in paths_to_add:
    if p not in sys.path:
        sys.path.insert(0, p)

# --- Session secret guard ---
from customs_assistant.core.config import (
    DEVELOPMENT_SESSION_SECRET,
    DeploymentEnvironment,
    resolve_deployment_environment,
    validate_session_secret,
)

try:
    _DEPLOYMENT_ENVIRONMENT = resolve_deployment_environment()
    _SESSION_SECRET = validate_session_secret(_DEPLOYMENT_ENVIRONMENT)
except ValueError as exc:
    sys.stderr.write(f"\n!!! FATAL: {exc}. !!!\n\n")
    sys.exit(1)

_CHAT_TABS = {"classification", "origin", "valuation"}

if (
    _DEPLOYMENT_ENVIRONMENT is DeploymentEnvironment.DEVELOPMENT
    and _SESSION_SECRET == DEVELOPMENT_SESSION_SECRET
):
    logging.warning(
        "Development session secret is active. Configure a protected secret "
        "before production use."
    )

import asyncio
import base64
import datetime
import hashlib
import io
import json
import threading
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from html import escape
from typing import Literal, TypeVar


def _configure_windows_event_loop_policy() -> None:
    """Use selector sockets on Windows to avoid proactor abort crashes.

    Returns:
        None.

    Raises:
        None.
    """

    if sys.platform != "win32":
        return
    selector_policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
    if selector_policy is None:
        return
    current_policy = asyncio.get_event_loop_policy()
    if isinstance(current_policy, selector_policy):
        return
    asyncio.set_event_loop_policy(selector_policy())


_configure_windows_event_loop_policy()


def _uvicorn_loop_name() -> str:
    """Return the supported uvicorn loop setting for this platform.

    Returns:
        Uvicorn loop setting. On Windows, the selector policy above makes
        ``asyncio`` create selector-based loops.

    Raises:
        None.
    """

    return "asyncio" if sys.platform == "win32" else "auto"


from fasthtml.common import *
from fasthtml.core import to_xml
from starlette.datastructures import UploadFile
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse

import app.state as app_state
from app.components.banner import build_footer, demo_banner
from app.components.batch_review_surface import render_packet_review_surface
from app.components.runtime_readiness import RuntimeEnvironmentPill
from app.db.safe_delete import safe_delete
from app.errors import friendly_error
from app.factory import create_app
from app.i18n import get_lang, set_lang, t
from app.routes.batch_review_surface import (
    append_packet_review_command,
    build_packet_review_decision_history,
    build_packet_review_decisions,
    build_packet_review_surface,
)
from app.pages.batch.fasthtml_routes import (
    BATCH_OCR_REVIEW_RUNTIME_VERSION,
    BatchSubmitButton,
    DeclarationWorkflowStage,
    DocumentEvidencePanel,
    FileQueueItemsList,
    FileQueueList,
    FileQueueSummary,
    ItemDetailPanel,
    OcrLoadingContainer,
    OcrTextPanel,
    OcrVerificationPanel,
    PacketConfirmationPanel,
    OriginBulkApplyBanner,
    PacketReviewDocumentPanel,
    PacketReviewSummaryPanel,
    ProgressiveReviewTable,
    ReviewProgressOob,
    UploadProgressContainer,
    WorkflowHeader,
    _build_review_rows,
    _job_has_canonical_no_declarable_goods_issue,
    _origin_proof_missing_for_data,
    _review_grid_money_payload,
    _valuation_review_blocker_labels_from_data,
    batch_files,
    get_session_batch_files,
    normalize_ocr_review_text,
    packet_review_has_unresolved_actions,
    result_review_packet_summary,
    review_grid_row_payload,
    render_batch_page,
)
from app.pages.chat.fasthtml_routes import (
    CarryoverInlinePrompt,
    ChatBusyNotice,
    ChatHistoryContent,
    ChatLoading,
    ChatMessage,
    ClassificationState,
    ErrorState,
    LoadingState,
    OriginState,
    SuggestedActionDock,
    SuggestedActionDockForMessages,
    ValuationState,
    get_session_module_messages,
    get_session_messages,
    messages,
    render_chat_page,
    valuation_prefill_from_source_text,
)
from app.pages.landing.routes import render_landing
from app.pages.operations.routes import (
    render_operations_board,
    render_operations_board_content,
    render_operations_dashboard,
    render_operations_dashboard_content,
)
from app.pages.sprint.routes import (
    SPRINT_SESSION_KEY,
    render_sprint_login,
    render_sprint_page,
    sprint_is_authorized,
    sprint_owner_password,
    verify_sprint_password,
)
from app.pages.taric_diagnostics.routes import (
    load_taric_diagnostics,
    render_taric_diagnostics_page,
)
from app.state import assistant, batch_processor
from app.uploads import UploadValidationError, ValidatedUpload, validate_upload
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentInput,
    DocumentObjectExtractionAgent,
    DocumentPageSegment,  # noqa: F401 - compatibility export for tests/adapters
    DocumentReconciler,
    DocumentRole,
    DocumentTriageClassifier,
    DocumentTriageResult,
    DocumentValidationEngine,
    DocumentValidationReport,
    DocumentType,
    ExtractionRunStatus,
    FieldVerificationVerdict,
    failed_document_triage_result,
)
from customs_assistant.batch.document_intelligence.approval_gate import (
    build_material_approval_gate,
)
from customs_assistant.batch.document_intelligence.primary_pinning import (
    filenames_match_upload,
    record_upload_filename,
)
from customs_assistant.batch.document_intelligence.validation import (
    _record_matches_selected_primary,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewCommandSourceReference,
    ReviewCommandType,
    ReviewRevisionConflict,
    ReviewedGoodsRow,
)
from customs_assistant.batch.document_intelligence.review_corrections import (
    HumanCorrectionEvent,
    ReviewFieldCorrection,
    append_human_correction_event,
    apply_review_corrections,
)
from customs_assistant.batch.document_intelligence.review_draft_projection import (
    build_reviewed_ocr_draft_projection,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    apply_review_queue_action,
    rebuild_review_queue_after_validation,
)
from customs_assistant.batch.document_intelligence.review_questions import ReviewImpactDomain
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.document_intelligence.review_summary import (
    build_packet_review_summary,
)
from customs_assistant.batch.document_intelligence.triage import _ROLE_BY_TYPE
from customs_assistant.batch.document_intelligence.segments import (
    build_document_page_segments,
    document_inputs_from_page_segments,
)
from customs_assistant.batch.customs_decision_table import build_customs_decision_table
from customs_assistant.batch.domain_confirmation_models import (
    DomainConfirmationDomain,
    DomainConfirmationRequest,
)
from customs_assistant.batch.domain_confirmations import (
    build_domain_confirmation_panel_state,
    current_domain_confirmation,
    invalidate_domain_confirmations,
    record_domain_confirmation,
)
from customs_assistant.batch.declaration_classification import DeclarationClassificationWorkbench
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.document_intelligence.snapshots import (
    DerivedArtifact,
    DerivedArtifactKind,
)
from customs_assistant.batch.domain_readiness import (
    DeclarationDownloadMode,
    build_batch_job_readiness,
)
from customs_assistant.batch.models import (
    BatchReviewerOverrideRecord,
    BatchJob,
    OriginEvidenceAttachment,
    OriginProofAcknowledgement,
    REGULATORY_FIELD_LABELS,
    ItemStatus,
    JobStatus,
    PacketFinalizationStage,
    PacketFinalizationStatus,
    ProcessedLineItem,
    SupportingDocContext,
    UploadedInvoice,
)
from customs_assistant.batch.origin_results import DutyTreatmentResult
from customs_assistant.batch.ocr import DocumentExtractor, OcrResult
from customs_assistant.batch.ocr_artifacts import (
    OcrArtifactReference,
    OcrArtifactStore,
    OcrReviewDraft,
    OcrReviewDraftBindingError,
    OcrReviewDraftReference,
    OcrReviewDraftRevisionConflict,
    OcrReviewDraftStore,
    canonicalize_layout_artifact,
    ocr_artifact_document_id,
)
from customs_assistant.batch.ocr_queue import BoundedOcrQueue, OcrQueueRequest
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact, OcrPageResult
from customs_assistant.batch.retention import (
    RetentionArtifactPurgeRequest,
    RetentionWorkCancellationRequest,
)
from customs_assistant.batch.sse_events import (
    BatchCompleteSseEvent,
    BatchErrorSseEvent,
    BatchItemSseEvent,
    BatchProgressSseEvent,
    OcrExecutionStatus,
    OcrFileExecutionState,
    OcrProgressSseEvent,
    encode_batch_sse_event,
    json_safe_mapping_payload,
    json_safe_model_payload,
    resolve_batch_sse_cursor,
)
from customs_assistant.audit_pack import build_batch_audit_pack_export
from customs_assistant.declaration.compliance import (
    DeclarationComplianceProfile,
    build_compliance_profile_from_taric_risks,
)
from customs_assistant.core.declaration_intake import (
    DeclarationEvidenceLineage,
    create_declaration_intake_record,
    declaration_intake_job_id,
    declaration_upload_actor,
)
from customs_assistant.core.countries import normalize_country_code
from customs_assistant.core.config import get_config, get_settings
from customs_assistant.core.logging_config import setup_logging
from customs_assistant.core.log_safety import log_safe_event, safe_artifact_dir
from customs_assistant.core.models import (
    OriginEvidence,
    OriginEvidenceBundle,
    OriginEvidenceDraft,
    PendingOriginEvidence,
    PendingValuationDocuments,
    SharedShipmentDocument,
    SharedShipmentDocumentContext,
    ValuationCascadeReview,
)
from customs_assistant.core.observations import ExactCustomsNumber
from customs_assistant.core.regulatory_context import TaricRegulatoryContext
from customs_assistant.core.startup_diagnostics import (
    ProductionReadinessReport,
    build_production_readiness_sync,
)
from customs_assistant.observability import (
    BrokerWorkflowEvent,
    BrokerWorkflowEventName,
    BrokerWorkflowStep,
    build_batch_review_feedback_event,
    build_broker_packet_summary_ready_event,
    build_broker_workflow_event,
    build_operations_snapshot,
    emit_broker_workflow_event,
    health_registry,
)
from customs_assistant.observability.models import HealthStatus
from customs_assistant.observability.readiness import publish_production_readiness
from customs_assistant.observability.document_ai import (
    document_packet_metadata,
    validation_report_metadata,
)
from customs_assistant.valuation.models import ProvisionalValuation

batch_retention_service = getattr(app_state, "batch_retention_service", None)


# -- Session ID Initialization Hook --
async def ensure_session_id(session):
    """Ensure every session has a unique session_id for data isolation."""
    if not session.get("session_id"):
        session["session_id"] = str(uuid.uuid4())


def _validated_chat_tab(value: object, default: str = "classification") -> str:
    """Return a supported chat tab key.

    Args:
        value: Candidate tab value from request/session state.
        default: Fallback tab when the candidate is unsupported.

    Returns:
        One of ``classification``, ``origin``, or ``valuation``.

    Raises:
        None.
    """

    tab = str(value or default).strip().lower()
    return tab if tab in _CHAT_TABS else default


def _validated_trade_direction(value: object) -> str | None:
    """Return a supported import/export direction from UI context.

    Args:
        value: Candidate trade direction from request or session state.

    Returns:
        ``import`` or ``export`` when supplied, otherwise ``None``.

    Raises:
        None.
    """

    direction = str(value or "").strip().lower()
    return direction if direction in {"import", "export"} else None


def _sync_assistant_trade_direction(
    session_id: str,
    trade_direction: str | None,
    *,
    override: bool = False,
) -> None:
    """Seed the assistant session with landing-page import/export context.

    Args:
        session_id: Current browser session identifier.
        trade_direction: Validated direction, if known.
        override: Whether explicit navigation context should replace prior state.

    Returns:
        None.

    Raises:
        None.
    """

    if not session_id or trade_direction is None:
        return

    assistant_session = assistant.ensure_session(session_id)
    ctx = assistant_session.conversation_context
    if override or ctx.trade_direction is None:
        ctx.trade_direction = trade_direction


_CHAT_PENDING_RESPONSE_TTL_SECONDS = 15 * 60


def _chat_pending_timestamp_is_recent(timestamp: object) -> bool:
    """Return whether a placeholder timestamp is recent enough to block a turn."""

    try:
        parsed_time = datetime.datetime.strptime(str(timestamp), "%H:%M:%S").time()
    except ValueError:
        return False

    now = datetime.datetime.now()
    pending_at = datetime.datetime.combine(now.date(), parsed_time)
    if pending_at - now > datetime.timedelta(hours=1):
        pending_at -= datetime.timedelta(days=1)
    age_seconds = (now - pending_at).total_seconds()
    return 0 <= age_seconds <= _CHAT_PENDING_RESPONSE_TTL_SECONDS


def _chat_has_recent_pending_response(session_id: str, module: str) -> bool:
    """Return whether the session/module already has a recent pending response."""

    rows = messages.rows_where(
        "session_id = ? AND module = ? AND role = ? AND content = ?",
        [session_id or "legacy", module, "assistant", "..."],
        order_by="id",
    )
    return any(_chat_pending_timestamp_is_recent(row.get("timestamp")) for row in rows)


def _chat_upload_extension(filename: str) -> str:
    """Return a lowercase extension without the leading dot."""

    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def _chat_upload_is_image(upload: ValidatedUpload) -> bool:
    """Return whether a validated upload is an image supported by chat."""

    ext = _chat_upload_extension(upload.filename)
    return upload.mime_type.startswith("image/") or ext in {"png", "jpg", "jpeg", "webp", "gif"}


def _chat_origin_proof_evidence_type(proof_type: str | None) -> str:
    """Map a detected proof label to an OriginEvidence evidence type."""

    normalized = (proof_type or "").casefold()
    normalized = normalized.replace(".", "").replace("-", " ").replace("_", " ")
    if "eur med" in normalized:
        return "eur_med"
    if "eur 1" in normalized or "eur1" in normalized:
        return "eur1"
    if "rex" in normalized:
        return "rex"
    if "supplier" in normalized:
        return "supplier_declaration"
    if "statement" in normalized or "declaration" in normalized:
        return "statement_on_origin"
    return "other"


def _chat_extract_docx_text(upload: ValidatedUpload) -> str:
    """Extract paragraph and table text from a DOCX upload."""

    try:
        from docx import Document
    except ImportError:
        logger.warning("python-docx unavailable; using minimal DOCX XML fallback.")
        return _chat_extract_docx_text_fallback(upload)

    try:
        document = Document(io.BytesIO(upload.content))
    except Exception as exc:
        raise UploadValidationError(
            f"Could not read DOCX file '{upload.filename}'."
        ) from exc

    parts: list[str] = []
    parts.extend(paragraph.text for paragraph in document.paragraphs if paragraph.text)
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def _chat_extract_docx_text_fallback(upload: ValidatedUpload) -> str:
    """Extract DOCX text from document.xml when python-docx is unavailable."""

    import zipfile
    from xml.etree import ElementTree

    try:
        with zipfile.ZipFile(io.BytesIO(upload.content)) as archive:
            xml_bytes = archive.read("word/document.xml")
    except Exception as exc:
        raise UploadValidationError(
            f"Could not read DOCX file '{upload.filename}'."
        ) from exc

    try:
        root = ElementTree.fromstring(xml_bytes)
    except ElementTree.ParseError as exc:
        raise UploadValidationError(
            f"Could not parse DOCX text from '{upload.filename}'."
        ) from exc

    text_nodes: list[str] = []
    for node in root.iter():
        if node.tag.endswith("}t") and node.text:
            text_nodes.append(node.text)
    return "\n".join(text_nodes)


async def _chat_extract_origin_upload_text(upload: ValidatedUpload) -> tuple[str, str]:
    """Extract text from a chat Origin evidence upload."""

    return await _chat_extract_document_upload_text(upload, module_label="Origin evidence")


async def _chat_extract_document_upload_text(
    upload: ValidatedUpload,
    *,
    module_label: str,
) -> tuple[str, str]:
    """Extract text from a chat document upload for evidence-based modules."""

    ext = _chat_upload_extension(upload.filename)
    if ext == "docx":
        return _chat_extract_docx_text(upload), "docx"
    if ext == "pdf" or ext in {"png", "jpg", "jpeg"}:
        result = await DocumentExtractor().extract_ocr_preview_result(
            upload.content,
            ext,
            upload.mime_type,
        )
        if result.success and result.text.strip():
            return result.text, result.source or result.provider or "ocr"
        raise UploadValidationError(
            f"Could not extract readable text from '{upload.filename}'."
        )
    if ext == "webp" or ext == "gif":
        raise UploadValidationError(
            f"{module_label} OCR does not currently support {ext.upper()} images."
        )
    raise UploadValidationError(
        f"{module_label} uploads support PDF, image, and DOCX files; got .{ext or 'unknown'}."
    )


def _chat_first_origin_certificate(context: dict[str, object]) -> str | None:
    """Return the first proof type found in reconciled origin context."""

    certificates = context.get("origin_certificates")
    if not isinstance(certificates, list):
        return None
    for certificate in certificates:
        if isinstance(certificate, dict):
            proof_type = certificate.get("cert_type") or certificate.get("proof_type")
            if proof_type:
                return str(proof_type)
        elif certificate:
            return str(certificate)
    return None


def _chat_string_list(value: object) -> list[str]:
    """Return a compact list of non-empty strings from a context value."""

    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def _build_pending_origin_evidence_from_context(
    *,
    filenames: list[str],
    bundle: DocumentBundle,
    source_text: str,
    warnings: list[str],
) -> PendingOriginEvidence:
    """Build pending Origin evidence state from reconciled document context."""

    context = bundle.origin_supporting_context()
    claimed_origin = context.get("claimed_origin_country")
    proof_type = _chat_first_origin_certificate(context)
    supplier_declarations = _chat_string_list(context.get("supplier_declarations"))
    bom_components = _chat_string_list(context.get("bom_components"))
    direct_transport = _chat_string_list(context.get("direct_transport_evidence"))

    summary_lines: list[str] = []
    if claimed_origin:
        summary_lines.append(f"Claimed origin country: {claimed_origin}")
    if proof_type:
        summary_lines.append(f"Proof of origin detected: {proof_type}")
    if supplier_declarations:
        summary_lines.append("Supplier declaration wording detected.")
    if bom_components:
        summary_lines.append(f"BOM/component evidence lines: {len(bom_components)}")
    if direct_transport:
        summary_lines.append(
            f"Transport/non-manipulation evidence lines: {len(direct_transport)}"
        )
    if not summary_lines:
        summary_lines.append("No structured origin facts were confidently extracted.")

    evidence = OriginEvidenceBundle(review_required=True)
    if proof_type:
        evidence.proofs.append(
            OriginEvidence(
                evidence_type=_chat_origin_proof_evidence_type(proof_type),
                status="present",
                value=proof_type,
                document_reference=", ".join(filenames),
                notes="Proof type extracted from uploaded Origin chat evidence.",
            )
        )
    for declaration in supplier_declarations:
        evidence.supplier_declarations.append(
            OriginEvidence(
                evidence_type="supplier_declaration",
                status="needs_review",
                value=declaration[:500],
                document_reference=", ".join(filenames),
                notes="Supplier declaration wording extracted from uploaded evidence.",
            )
        )
    for component in bom_components:
        evidence.bom_components.append(
            OriginEvidence(
                evidence_type="bom_component",
                status="needs_review",
                value=component[:500],
                document_reference=", ".join(filenames),
                notes="BOM component extracted from uploaded evidence.",
            )
        )
    if direct_transport:
        evidence.direct_transport = OriginEvidence(
            evidence_type="non_alteration",
            status="present",
            value="; ".join(direct_transport)[:500],
            document_reference=", ".join(filenames),
            notes="Transport or non-manipulation evidence extracted from uploaded evidence.",
        )

    draft = OriginEvidenceDraft(
        filenames=filenames,
        summary_lines=summary_lines,
        claimed_origin_country=str(claimed_origin) if claimed_origin else None,
        proof_type=proof_type,
        supplier_declaration_present=bool(supplier_declarations),
        bom_components=bom_components,
        direct_transport_evidence=direct_transport,
        warnings=warnings,
        extracted_text_chars=len(source_text),
    )
    return PendingOriginEvidence(
        draft=draft,
        evidence=evidence,
        source_text=source_text[:4000],
    )


def _chat_document_type_label(document_type: object) -> str:
    """Return a human-readable document type label for shared chat context."""

    value = getattr(document_type, "value", str(document_type or "unknown"))
    if value == "commercial_invoice":
        return "Commercial invoice"
    if value == "freight_invoice":
        return "Freight/transport invoice"
    if value == "transport_document":
        return "Transport document"
    if value == "bill_of_lading":
        return "Bill of lading"
    if value == "cmr":
        return "CMR"
    if value == "air_waybill":
        return "Air waybill"
    if value == "packing_list":
        return "Packing list"
    if value == "proof_of_origin":
        return "Proof of origin"
    if value == "supplier_declaration":
        return "Supplier declaration"
    if value in {"unknown", "other"}:
        return "Uploaded document"
    return value.replace("_", " ").title()


def _shared_documents_from_bundle(
    *,
    filenames: list[str],
    bundle: DocumentBundle,
    source_module: str,
    source_type: str,
) -> list[SharedShipmentDocument]:
    """Convert batch document intelligence records into shared chat summaries."""

    shared: list[SharedShipmentDocument] = []
    seen: set[str] = set()
    for record in bundle.documents:
        filename = record.filename or ""
        if not filename:
            continue
        seen.add(filename)
        fact_summaries = [
            f"{fact.label or fact.key}: {fact.value}"
            for fact in record.facts[:3]
            if fact.value is not None
        ]
        shared.append(
            SharedShipmentDocument(
                filename=filename,
                document_type=getattr(record.document_type, "value", str(record.document_type)),
                document_type_label=_chat_document_type_label(record.document_type),
                role=getattr(record.role, "value", str(record.role)),
                title=record.title,
                source_module=source_module,  # type: ignore[arg-type]
                source_type=source_type,
                confidence=record.confidence,
                summary="; ".join(fact_summaries),
                warnings=list(record.warnings),
            )
        )
    for filename in filenames:
        if filename in seen:
            continue
        shared.append(
            SharedShipmentDocument(
                filename=filename,
                document_type="unknown",
                document_type_label="Uploaded document",
                role="unknown",
                source_module=source_module,  # type: ignore[arg-type]
                source_type=source_type,
            )
        )
    return shared


def _goods_descriptions_from_bundle(bundle: DocumentBundle) -> list[str]:
    """Return unique goods descriptions extracted from a document bundle."""

    descriptions: list[str] = []
    for candidate in bundle.merged_goods_candidates or bundle.goods_candidates:
        description = str(candidate.description or "").strip()
        if description and description not in descriptions:
            descriptions.append(description)
    return descriptions


def _filter_source_text_for_filenames(source_text: str, filenames: set[str]) -> str:
    """Keep extracted-text blocks that belong to retained filenames."""

    if not source_text.strip() or not filenames:
        return ""
    retained_blocks: list[str] = []
    for block in source_text.split("\n\n"):
        first_line = block.splitlines()[0] if block.splitlines() else ""
        if first_line.startswith("--- ") and first_line.endswith(" ---"):
            filename = first_line[4:-4].strip()
            if filename in filenames:
                retained_blocks.append(block)
    return "\n\n".join(retained_blocks)[:16000]


def _shared_document_context_without_module(
    current: SharedShipmentDocumentContext,
    source_module: str,
) -> SharedShipmentDocumentContext:
    """Return shared documents with one module's evidence removed."""

    retained_documents = [
        document
        for document in current.documents
        if document.source_module != source_module
    ]
    retained_filenames = {document.filename for document in retained_documents}
    return SharedShipmentDocumentContext(
        documents=retained_documents,
        source_text=_filter_source_text_for_filenames(
            current.source_text,
            retained_filenames,
        ),
    )


def _merge_shared_document_context(
    current: SharedShipmentDocumentContext,
    *,
    documents: list[SharedShipmentDocument],
    source_text: str = "",
) -> SharedShipmentDocumentContext:
    """Merge shared document summaries into the chat session context."""

    merged_by_filename: dict[str, SharedShipmentDocument] = {
        document.filename: document for document in current.documents
    }
    for document in documents:
        merged_by_filename[document.filename] = document

    text_parts = [current.source_text.strip()] if current.source_text.strip() else []
    clean_text = source_text.strip()
    if clean_text and clean_text not in text_parts:
        text_parts.append(clean_text)

    return SharedShipmentDocumentContext(
        documents=list(merged_by_filename.values()),
        source_text="\n\n".join(text_parts)[:16000],
    )


def _remember_chat_documents(
    session_id: str,
    *,
    documents: list[SharedShipmentDocument],
    source_text: str = "",
) -> None:
    """Store shared document context on the assistant session."""

    if not documents and not source_text.strip():
        return
    assistant_session = assistant.ensure_session(session_id)
    assistant_session.shared_document_context = _merge_shared_document_context(
        assistant_session.shared_document_context,
        documents=documents,
        source_text=source_text,
    )


async def _build_chat_document_upload_bundle(
    uploads: list[ValidatedUpload],
    *,
    module_label: str,
) -> tuple[list[str], DocumentBundle, str, list[str], str]:
    """Extract and reconcile uploaded chat documents."""

    document_inputs: list[DocumentInput] = []
    source_parts: list[str] = []
    warnings: list[str] = []
    filenames: list[str] = []
    source_types: list[str] = []

    for upload in uploads:
        filenames.append(upload.filename)
        text, source_type = await _chat_extract_document_upload_text(
            upload,
            module_label=module_label,
        )
        source_types.append(source_type)
        normalized = normalize_ocr_review_text(text)
        if not normalized:
            warnings.append(f"No readable text extracted from {upload.filename}.")
            continue
        source_parts.append(f"--- {upload.filename} ---\n{normalized}")
        document_inputs.append(
            DocumentInput(
                filename=upload.filename,
                text=normalized,
                source_type=source_type,
            )
        )

    bundle = DocumentReconciler().reconcile_documents(document_inputs)
    source_type_label = "/".join(dict.fromkeys(source_types)) if source_types else "upload"
    return filenames, bundle, "\n\n".join(source_parts), warnings, source_type_label


async def _build_chat_origin_evidence_upload_with_context(
    uploads: list[ValidatedUpload],
) -> tuple[PendingOriginEvidence, list[SharedShipmentDocument], str]:
    """Extract Origin evidence and reusable shipment document context."""

    filenames, bundle, source_text, warnings, source_type_label = await _build_chat_document_upload_bundle(
        uploads,
        module_label="Origin evidence",
    )
    pending = _build_pending_origin_evidence_from_context(
        filenames=filenames,
        bundle=bundle,
        source_text=source_text,
        warnings=warnings,
    )
    shared_documents = _shared_documents_from_bundle(
        filenames=filenames,
        bundle=bundle,
        source_module="origin",
        source_type=source_type_label,
    )
    return pending, shared_documents, source_text


async def _build_chat_origin_evidence_upload(
    uploads: list[ValidatedUpload],
) -> PendingOriginEvidence:
    """Extract pending Origin evidence from validated chat uploads."""

    pending, _, _ = await _build_chat_origin_evidence_upload_with_context(uploads)
    return pending


async def _build_chat_valuation_document_upload(
    uploads: list[ValidatedUpload],
) -> PendingValuationDocuments:
    """Extract pending Valuation documents from validated chat uploads."""

    filenames, bundle, source_text, warnings, source_type_label = await _build_chat_document_upload_bundle(
        uploads,
        module_label="Valuation evidence",
    )
    shared_documents = _shared_documents_from_bundle(
        filenames=filenames,
        bundle=bundle,
        source_module="valuation",
        source_type=source_type_label,
    )
    return PendingValuationDocuments(
        filenames=filenames,
        documents=shared_documents,
        source_text=source_text[:16000],
        goods_descriptions=_goods_descriptions_from_bundle(bundle),
        warnings=warnings,
    )


async def _validate_chat_uploads(
    raw_uploads: list[object],
    active_tab: str,
) -> list[ValidatedUpload]:
    """Validate chat uploads and enforce module-specific attachment rules."""

    uploads: list[ValidatedUpload] = []
    current_session_bytes = 0
    for raw_upload in raw_uploads:
        if not isinstance(raw_upload, UploadFile) or not raw_upload.filename:
            continue
        content = await raw_upload.read()
        upload = validate_upload(raw_upload.filename, content, current_session_bytes)
        current_session_bytes += upload.size_bytes

        if active_tab == "classification" and not _chat_upload_is_image(upload):
            raise UploadValidationError(
                "Classification chat accepts image uploads only. "
                "Use the Origin tab for PDF or DOCX evidence."
            )
        if active_tab in {"origin", "valuation"}:
            ext = _chat_upload_extension(upload.filename)
            if ext not in {"pdf", "docx", "png", "jpg", "jpeg"}:
                label = "Origin evidence" if active_tab == "origin" else "Valuation evidence"
                raise UploadValidationError(
                    f"{label} uploads support PDF, DOCX, PNG, JPG, and JPEG files."
                )
        uploads.append(upload)
    return uploads


def _chat_upload_error_response(
    *,
    message: str,
    module: str,
    session_id: str,
) -> object:
    """Render an assistant chat bubble for a rejected upload."""

    error_msg = messages.insert(
        role="assistant",
        content=message,
        timestamp=datetime.datetime.now().strftime("%H:%M:%S"),
        module=module,
        session_id=session_id,
    )
    return ChatMessage(error_msg), SuggestedActionDock(None, oob=True)


def _chat_upload_message_data(
    *,
    module: str,
    filenames: list[str],
) -> str:
    """Return structured data for rendering chat upload attachments."""

    payload = {
        "stage": module,
        "attachments": [{"filename": filename} for filename in filenames if filename],
    }
    return json.dumps(payload, default=str)


def _chat_error_response_data(
    *,
    module: str,
    retry_message: str,
) -> str:
    """Return structured chat data for recoverable error replies."""

    is_bg = get_lang() == "bg"
    retry_label = "Опитай отново" if is_bg else "Retry"
    start_fresh_label = "Започни отначало" if is_bg else "Start fresh"
    retry_payload = str(retry_message or "").strip()
    if not retry_payload or retry_payload == "Retry":
        retry_payload = retry_label
    start_fresh_message = {
        "classification": "Започни нова класификация" if is_bg else "Start fresh classification",
        "origin": "Започни нов произход" if is_bg else "Start fresh origin",
        "valuation": "Започни нова митническа стойност" if is_bg else "Start fresh valuation",
    }.get(module, start_fresh_label)
    payload = {
        "stage": module,
        "error": True,
        "suggested_actions": [
            {
                "id": "retry",
                "label": retry_label,
                "message": retry_payload,
                "target_tab": module,
            },
            {
                "id": "start_fresh",
                "label": start_fresh_label,
                "message": start_fresh_message,
                "target_tab": module,
            },
        ],
    }
    return json.dumps(payload, default=str)


def _session_documents_payload(session_id: str) -> list[dict[str, object]]:
    """Return shared document summaries for right-panel rendering."""

    assistant_session = assistant.get_session(session_id)
    if assistant_session is None:
        return []
    return [
        document.model_dump() if hasattr(document, "model_dump") else document.dict()
        for document in assistant_session.shared_document_context.documents
    ]


def _invoice_analysis_payload(session_id: str) -> dict[str, object] | None:
    """Return current invoice-analysis facts for draft Valuation rendering."""

    assistant_session = assistant.get_session(session_id)
    if assistant_session is None or assistant_session.invoice_analysis is None:
        return None
    analysis = assistant_session.invoice_analysis
    return analysis.model_dump() if hasattr(analysis, "model_dump") else analysis.dict()


def _pending_valuation_prefill_payload(session_id: str) -> dict[str, object] | None:
    """Return non-authoritative light-form prefill facts from pending documents."""

    assistant_session = assistant.get_session(session_id)
    if assistant_session is None or assistant_session.invoice_analysis is not None:
        return None
    source_text = ""
    if assistant_session.pending_valuation_documents is not None:
        source_text = assistant_session.pending_valuation_documents.source_text
    if not source_text.strip():
        source_text = assistant_session.shared_document_context.source_text
    prefill = valuation_prefill_from_source_text(source_text)
    return prefill or None


def _augment_chat_response_data(
    data: dict[str, object],
    session_id: str,
) -> dict[str, object]:
    """Attach UI-only session context to a chat response payload."""

    augmented = dict(data)
    augmented["session_documents"] = _session_documents_payload(session_id)
    invoice_analysis = _invoice_analysis_payload(session_id)
    if invoice_analysis is not None:
        augmented["invoice_analysis"] = invoice_analysis
    else:
        valuation_prefill = _pending_valuation_prefill_payload(session_id)
        if valuation_prefill is not None:
            augmented["valuation_prefill"] = valuation_prefill
    return augmented


# -- Language Detection Hook --
async def set_lang_hook(session):
    """FastHTML before-ware to set language from session and ensure session_id exists."""
    await ensure_session_id(session)
    lang = session.get("lang", "bg")
    set_lang(lang)


# Initialize logging
_logging_settings = get_settings()
log_file = setup_logging(
    log_level=_logging_settings.log_level,
    log_dir=_logging_settings.log_dir or str(ROOT_DIR / "logs"),
    max_bytes=_logging_settings.log_max_bytes,
    backup_count=_logging_settings.log_backup_count,
)
logger = logging.getLogger(__name__)
logger.info(
    "application.starting",
    extra={"event": "application.starting"},
)
sys.stderr.write(f"Customs Assistant log file: {log_file}\n")


_runtime_readiness_lock = threading.RLock()
_runtime_readiness_report: ProductionReadinessReport | None = None
_runtime_readiness_task: asyncio.Task[None] | None = None


def _refresh_runtime_readiness() -> ProductionReadinessReport | None:
    """Refresh and publish the content-safe six-capability readiness report."""

    global _runtime_readiness_report
    try:
        report = build_production_readiness_sync(environment=_DEPLOYMENT_ENVIRONMENT)
    except Exception as exc:
        failed_at = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
        error_class = _safe_runtime_readiness_error_class(exc)
        with _runtime_readiness_lock:
            previous = _runtime_readiness_report
            _runtime_readiness_report = (
                previous.stale_after_failure(
                    failed_at=failed_at,
                    error_class=error_class,
                )
                if previous is not None
                else None
            )
            stale_report = _runtime_readiness_report
        health_registry.record(
            "platform.readiness",
            HealthStatus.FAILING,
            message=(
                "Runtime readiness refresh failed; the last successful report is stale."
                if stale_report is not None
                else "Runtime readiness report is unavailable."
            ),
            metadata={
                "error_class": error_class,
                "stale_report_available": stale_report is not None,
            },
        )
        log_safe_event(logger, logging.WARNING, "app.runtime_readiness_refresh_failed", error=exc)
        return stale_report
    with _runtime_readiness_lock:
        previous = _runtime_readiness_report
        publish_production_readiness(report, previous=previous)
        _runtime_readiness_report = report
    log = logger.info if report.production_ready else logger.warning
    log(
        "Runtime readiness: mode=%s capabilities=%d degraded=%d",
        report.mode.value,
        len(report.components),
        len(report.degraded_components),
    )
    return report


def _safe_runtime_readiness_error_class(exc: BaseException) -> str:
    """Return a bounded exception class label without its sensitive message."""

    error_class = type(exc).__name__
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", error_class):
        return error_class
    return "UnexpectedError"


def _current_runtime_readiness() -> ProductionReadinessReport | None:
    """Return the latest immutable public readiness report."""

    with _runtime_readiness_lock:
        return _runtime_readiness_report


def _runtime_readiness_refresh_interval_seconds() -> float:
    """Refresh before operations health records become stale."""

    stale_seconds = max(2, get_config().observability_health_stale_seconds)
    return max(1.0, min(240.0, stale_seconds / 2))


async def _runtime_readiness_loop() -> None:
    """Refresh dependency readiness throughout the application lifetime."""

    while True:
        await asyncio.sleep(_runtime_readiness_refresh_interval_seconds())
        await asyncio.to_thread(_refresh_runtime_readiness)


_refresh_runtime_readiness()

# -- Header and Styling --
# Include standard Bootstrap 5, Icons, and our custom styles
hdrs = (
    Link(
        rel="stylesheet",
        href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css",
    ),
    Script(
        src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/js/bootstrap.bundle.min.js"
    ),
    Link(
        rel="stylesheet",
        href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.1/font/bootstrap-icons.css",
    ),
    Link(
        rel="stylesheet",
        href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500&display=swap",
    ),
    Link(
        rel="stylesheet",
        href="https://cdn.jsdelivr.net/npm/ag-grid-community@32.2.0/styles/ag-grid.css",
    ),
    Link(
        rel="stylesheet",
        href="https://cdn.jsdelivr.net/npm/ag-grid-community@32.2.0/styles/ag-theme-alpine.css",
    ),
    Script(
        src="https://cdn.jsdelivr.net/npm/ag-grid-community@32.2.0/dist/ag-grid-community.min.js"
    ),
    Link(rel="stylesheet", href="/assets/styles.css?v=1.4"),
    Link(rel="stylesheet", href="/assets/custom.css?v=3.8"),
    Link(rel="stylesheet", href="/assets/progressive-loading.css?v=1.0"),
    Script(src="https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.min.js"),
    Script(src="/assets/pdf-review.js?v=1.1"),
    Script(src="https://cdn.jsdelivr.net/npm/marked/marked.min.js"),
    Script(
        f"window.__batchOcrReviewRuntimeVersion={json.dumps(BATCH_OCR_REVIEW_RUNTIME_VERSION)};"
    ),
    # Global tab-switcher for the OCR verify screen.  Defined here (in <head>) so
    # it is ALWAYS available when an onclick fires, regardless of which HTMX swap
    # path rendered the verification panel.
    Script("""
function batchOcrDocumentOptions() {
    return Array.prototype.slice.call(document.querySelectorAll('[data-batch-ocr-doc-option]'));
}

function batchOcrActiveOption() {
    return document.querySelector('[data-batch-ocr-doc-option].active') || batchOcrDocumentOptions()[0] || null;
}

function batchOcrActiveFileId() {
    var documentInput = document.getElementById('document-file-id');
    if (documentInput && documentInput.value) return String(documentInput.value);
    var pickerInput = document.getElementById('vibe-verify-document-input');
    if (pickerInput && pickerInput.value) return String(pickerInput.value);
    var active = batchOcrActiveOption();
    return active ? String(active.getAttribute('data-file-id') || '') : '';
}

function batchOcrConfirmedMap() {
    window.__batchOcrConfirmedDocumentIds = window.__batchOcrConfirmedDocumentIds || {};
    return window.__batchOcrConfirmedDocumentIds;
}

function batchOcrVisitedMap() {
    var reviewRoot = document.getElementById('verification-container');
    if (window.__batchOcrVisitedReviewRoot !== reviewRoot) {
        window.__batchOcrVisitedReviewRoot = reviewRoot;
        window.__batchOcrVisitedDocumentIds = {};
    }
    window.__batchOcrVisitedDocumentIds = window.__batchOcrVisitedDocumentIds || {};
    return window.__batchOcrVisitedDocumentIds;
}

window.mergeBatchOcrConfirmedIntoReviewCache = function() {
    var cache = window.__batchReviewFieldCache || {};
    var confirmedMap = batchOcrConfirmedMap();
    Object.keys(cache).forEach(function(fileId) {
        if (cache[fileId] && cache[fileId].field_document_review_confirmed === 'true') {
            confirmedMap[fileId] = true;
        }
    });
    Object.keys(confirmedMap).forEach(function(fileId) {
        if (!confirmedMap[fileId]) return;
        cache[fileId] = cache[fileId] || {};
        cache[fileId].field_document_review_confirmed = 'true';
    });
    window.__batchReviewFieldCache = cache;
    return cache;
};

window.captureBatchOcrReviewFieldsFromDom = function(fileId) {
    var id = fileId ? String(fileId) : batchOcrActiveFileId();
    var panel = document.getElementById('document-evidence-panel');
    if (!id || !panel) return false;
    window.syncBatchGoodsSummary && window.syncBatchGoodsSummary();
    var cache = window.__batchReviewFieldCache || {};
    var existing = cache[id] || {};
    var fields = {};
    panel.querySelectorAll('[name^="field_"]').forEach(function(input) {
        if (!input.name || input.name === 'field_review_state_json') return;
        if (input.closest('[data-segment-detail-panel]')) return;
        fields[input.name] = input.value || '';
    });
    Array.prototype.slice.call(panel.querySelectorAll('[data-segment-detail-panel]')).forEach(function(detail) {
        var segmentId = detail.getAttribute('data-segment-id') || '';
        if (!segmentId) return;
        detail.querySelectorAll('[name^="field_"]').forEach(function(input) {
            if (!input.name) return;
            fields['segment_review::' + segmentId + '::' + input.name] = input.value || '';
            if (!detail.hidden && detail.classList.contains('active')) {
                fields[input.name] = input.value || '';
            }
        });
    });
    if (
        existing.field_document_review_confirmed === 'true' ||
        (window.__batchOcrConfirmedDocumentIds && window.__batchOcrConfirmedDocumentIds[id])
    ) {
        fields.field_document_review_confirmed = 'true';
    }
    cache[id] = fields;
    window.__batchReviewFieldCache = cache;
    if (window.flushBatchReviewState) {
        window.flushBatchReviewState();
    } else {
        var reviewState = document.getElementById('field-review-state-json');
        if (reviewState) reviewState.value = JSON.stringify(cache);
    }
    return true;
};

function setBatchOcrOptionStatus(option, confirmed) {
    if (!option) return;
    var status = confirmed ? 'confirmed' : 'pending';
    option.setAttribute('data-review-status', status);
    option.classList.toggle('confirmed', confirmed);
    option.classList.toggle('pending', !confirmed);
    var icon = option.querySelector('.vibe-document-status-icon');
    if (icon) {
        icon.classList.toggle('confirmed', confirmed);
        icon.classList.toggle('pending', !confirmed);
    }
    var label = option.querySelector('[data-status-label]');
    var button = document.getElementById('batch-ocr-confirm-btn');
    if (label && button) {
        label.textContent = confirmed
            ? (button.getAttribute('data-confirmed-label') || 'Confirmed')
            : (button.getAttribute('data-pending-label') || 'Pending');
    }
}

function syncBatchOcrConfirmedState() {
    var confirmedMap = batchOcrConfirmedMap();
    var visitedMap = batchOcrVisitedMap();
    window.mergeBatchOcrConfirmedIntoReviewCache && window.mergeBatchOcrConfirmedIntoReviewCache();
    var options = batchOcrDocumentOptions();
    var confirmedCount = 0;
    var visitedCount = 0;
    options.forEach(function(option) {
        var fileId = String(option.getAttribute('data-file-id') || '');
        var confirmed = !!confirmedMap[fileId] || option.getAttribute('data-review-status') === 'confirmed';
        if (confirmed) {
            confirmedMap[fileId] = true;
            confirmedCount += 1;
        }
        if (visitedMap[fileId]) visitedCount += 1;
        setBatchOcrOptionStatus(option, confirmed);
    });
    var count = document.getElementById('batch-ocr-confirmed-count');
    if (count) count.textContent = confirmedCount + '/' + options.length;
    var active = batchOcrActiveOption();
    var currentStatus = document.getElementById('vibe-verify-document-current-status');
    if (currentStatus && active) {
        var activeConfirmed = active.getAttribute('data-review-status') === 'confirmed';
        currentStatus.classList.toggle('confirmed', activeConfirmed);
        currentStatus.classList.toggle('pending', !activeConfirmed);
    }
    return {
        confirmedCount: confirmedCount,
        visitedCount: visitedCount,
        total: options.length
    };
}

window.updateBatchOcrConfirmButton = function(idx, total) {
    var button = document.getElementById('batch-ocr-confirm-btn');
    var text = document.getElementById('batch-ocr-confirm-text');
    if (!button || !text) return;
    var state = syncBatchOcrConfirmedState();
    var visitedCount = state.visitedCount;
    var totalCount = state.total || total || 0;
    var confirmNextLabel = button.getAttribute('data-confirm-next-label') || 'Confirm & Next';
    var completeLabel = button.getAttribute('data-complete-label') || 'Complete Review';
    var finishTemplate = button.getAttribute('data-finish-count-template') || completeLabel + ' ({count}/{total})';
    var allReviewed = totalCount > 0 && visitedCount >= totalCount;
    var label = allReviewed
        ? finishTemplate.replace('{count}', String(visitedCount)).replace('{total}', String(totalCount))
        : confirmNextLabel;
    text.textContent = label;
    button.setAttribute('aria-label', label);
    button.classList.toggle('finish-confirmed', allReviewed);
};

window.setBatchOcrConfirmBusy = function(isBusy) {
    var button = document.getElementById('batch-ocr-confirm-btn');
    var text = document.getElementById('batch-ocr-confirm-text');
    var icon = button ? button.querySelector('[data-batch-ocr-confirm-icon]') : null;
    if (!button) return;
    if (isBusy) {
        if (text && !button.getAttribute('data-busy-previous-label')) {
            button.setAttribute('data-busy-previous-label', text.textContent || '');
        }
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        button.classList.add('is-busy');
        button.classList.remove('is-approved');
        if (icon) icon.style.display = 'none';
        if (text) {
            text.innerHTML = '<span class="vibe-button-spinner" aria-hidden="true"></span>';
        }
    } else {
        button.disabled = false;
        window.__batchOcrFinalSubmitInFlight = false;
        button.removeAttribute('aria-busy');
        button.classList.remove('is-busy');
        if (icon) icon.style.removeProperty('display');
        if (text && button.getAttribute('data-busy-previous-label')) {
            text.textContent = button.getAttribute('data-busy-previous-label') || text.textContent || '';
            button.removeAttribute('data-busy-previous-label');
        }
        if (!button.classList.contains('is-approved') && window.updateBatchOcrConfirmButton) {
            window.updateBatchOcrConfirmButton();
        }
    }
};

function batchOcrFinalSubmitEventMatches(event) {
    var detailElt = event && event.detail && event.detail.elt ? event.detail.elt : null;
    var target = detailElt || (event ? event.target : null);
    if (!target) return true;
    if (target.id === 'verification-container' || target.id === 'batch-ocr-confirm-btn') return true;
    return !!(target.closest && target.closest('#verification-container'));
}

function batchOcrFinalSubmitPayload(event) {
    var xhr = event && event.detail ? event.detail.xhr : null;
    if (!xhr || !xhr.responseText) return {};
    try {
        var payload = JSON.parse(xhr.responseText);
        return payload && typeof payload === 'object' ? payload : {};
    } catch (_error) {
        return {};
    }
}

function clearBatchOcrRoleConflictMarkers() {
    batchOcrDocumentOptions().forEach(function(option) {
        option.classList.remove('role-conflict');
        option.removeAttribute('aria-invalid');
    });
}

window.openBatchOcrRoleConflictDocument = function() {
    var button = document.getElementById('batch-ocr-submit-error-open-document');
    var fileId = button ? String(button.getAttribute('data-file-id') || '') : '';
    var option = fileId
        ? document.querySelector('[data-batch-ocr-doc-option][data-file-id="' + fileId + '"]')
        : null;
    if (option && window.switchVerifyDocumentOption) {
        window.switchVerifyDocumentOption(option);
    }
};

window.showBatchOcrFinalSubmitError = function(result) {
    var alert = document.getElementById('batch-ocr-submit-error');
    var message = document.getElementById('batch-ocr-submit-error-message');
    var openDocument = document.getElementById('batch-ocr-submit-error-open-document');
    if (!alert || !message) return;
    var payload = typeof result === 'string' ? { code: result } : (result || {});
    var code = String(payload.code || '');
    var draftCodes = {
        invalid_ocr_review_draft_revisions: true,
        missing_ocr_review_draft_revisions: true,
        ocr_review_draft_binding_unavailable: true,
        ocr_review_draft_revision_conflict: true
    };
    clearBatchOcrRoleConflictMarkers();
    if (openDocument) {
        openDocument.hidden = true;
        openDocument.removeAttribute('data-file-id');
    }
    var roleText = alert.getAttribute('data-role-conflict-message');
    if (code === 'review_role_state_conflict') {
        var conflicts = Array.isArray(payload.conflicts) ? payload.conflicts : [];
        var conflictCodes = {};
        var targetFileId = '';
        conflicts.forEach(function(conflict) {
            var conflictCode = String(conflict && conflict.code ? conflict.code : '');
            var fileId = String(conflict && conflict.file_id ? conflict.file_id : '');
            if (conflictCode) conflictCodes[conflictCode] = true;
            if (!fileId || fileId === '0') return;
            if (!targetFileId) targetFileId = fileId;
            var option = document.querySelector(
                '[data-batch-ocr-doc-option][data-file-id="' + fileId + '"]'
            );
            if (option) {
                option.classList.add('role-conflict');
                option.setAttribute('aria-invalid', 'true');
            }
        });
        roleText = conflictCodes.primary_segment_missing
            ? alert.getAttribute('data-role-missing-message')
            : conflictCodes.multiple_primary_segments
                ? alert.getAttribute('data-role-multiple-message')
                : conflicts.length
                    ? alert.getAttribute('data-role-mismatch-message')
                    : roleText;
        if (openDocument && targetFileId) {
            openDocument.setAttribute('data-file-id', targetFileId);
            openDocument.hidden = false;
        }
    }
    var text = code === 'review_role_state_conflict'
        ? roleText
        : draftCodes[code]
            ? alert.getAttribute('data-draft-conflict-message')
            : alert.getAttribute('data-generic-message');
    message.textContent = text || '';
    alert.hidden = false;
    alert.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
};

window.clearBatchOcrFinalSubmitError = function() {
    var alert = document.getElementById('batch-ocr-submit-error');
    if (alert) alert.hidden = true;
    clearBatchOcrRoleConflictMarkers();
};

window.resetBatchOcrFinalSubmitGate = function() {
    window.__batchOcrAllowFinalSubmit = false;
    window.__batchOcrFinalSubmitInFlight = false;
    window.setBatchOcrConfirmBusy && window.setBatchOcrConfirmBusy(false);
};

if (!window.__batchOcrFinalSubmitResetHandlersRegistered) {
    window.__batchOcrFinalSubmitResetHandlersRegistered = true;
    document.addEventListener('htmx:responseError', function(event) {
        if (batchOcrFinalSubmitEventMatches(event)) {
            if (window.__batchOcrFinalSubmitInFlight) {
                window.showBatchOcrFinalSubmitError(batchOcrFinalSubmitPayload(event));
            }
            window.resetBatchOcrFinalSubmitGate();
        }
    });
    document.addEventListener('htmx:sendError', function(event) {
        if (batchOcrFinalSubmitEventMatches(event)) {
            if (window.__batchOcrFinalSubmitInFlight) {
                window.showBatchOcrFinalSubmitError('');
            }
            window.resetBatchOcrFinalSubmitGate();
        }
    });
    document.addEventListener('htmx:afterRequest', function(event) {
        if (
            window.__batchOcrFinalSubmitInFlight &&
            event &&
            event.detail &&
            event.detail.failed &&
            batchOcrFinalSubmitEventMatches(event)
        ) {
            window.resetBatchOcrFinalSubmitGate();
        }
    });
}

window.showBatchOcrConfirmApproved = function(callback) {
    var button = document.getElementById('batch-ocr-confirm-btn');
    var text = document.getElementById('batch-ocr-confirm-text');
    var icon = button ? button.querySelector('[data-batch-ocr-confirm-icon]') : null;
    if (!button || !text) {
        if (typeof callback === 'function') callback();
        return;
    }
    button.disabled = true;
    window.__batchOcrFinalSubmitInFlight = false;
    button.removeAttribute('aria-busy');
    button.removeAttribute('data-busy-previous-label');
    button.classList.remove('is-busy');
    button.classList.add('is-approved');
    if (icon) icon.style.removeProperty('display');
    text.textContent = button.getAttribute('data-approved-label') || 'Approved';
    setTimeout(function() {
        button.classList.remove('is-approved');
        button.disabled = false;
        if (window.updateBatchOcrConfirmButton) window.updateBatchOcrConfirmButton();
        if (typeof callback === 'function') callback();
    }, 420);
};

window.switchVerifyTab = function(fileId, idx, total) {
    document.querySelectorAll('.vibe-verify-tab').forEach(function(t) { t.classList.remove('active'); });
    var activeTab = document.querySelector('[data-fid="' + fileId + '"]');
    if (activeTab) activeTab.classList.add('active');
    var pickerInput = document.getElementById('vibe-verify-document-input');
    if (pickerInput) pickerInput.value = String(fileId);
    batchOcrDocumentOptions().forEach(function(option) {
        var active = String(option.getAttribute('data-file-id') || '') === String(fileId);
        option.classList.toggle('active', active);
        if (active) {
            option.setAttribute('aria-current', 'true');
            var current = document.getElementById('vibe-verify-document-current');
            if (current) current.textContent = option.getAttribute('data-label') || option.textContent || '';
        } else {
            option.removeAttribute('aria-current');
        }
    });
    
    var panes = document.querySelectorAll('.verify-pdf-pane');
    panes.forEach(function(p) { 
        p.hidden = true;
        p.setAttribute('aria-hidden', 'true');
        p.classList.remove('is-active');
        p.style.setProperty('display', 'none', 'important'); 
    });
    
    var pane = document.getElementById('verify-pdf-pane-' + fileId);
    if (pane) {
        pane.hidden = false;
        pane.setAttribute('aria-hidden', 'false');
        pane.classList.add('is-active');
        pane.style.setProperty('display', 'flex', 'important');
        void pane.offsetHeight;
    } else {
        console.error('Pane not found for ID:', fileId);
    }
    
    window.updateBatchOcrConfirmButton(idx, total);
    requestAnimationFrame(function() {
        window.__pendingPdfActivations = window.__pendingPdfActivations || {};
        window.__pendingPdfActivations[String(fileId)] = true;
        document.dispatchEvent(new CustomEvent('batch:pdf-activate', {
            detail: { fileId: String(fileId) }
        }));
    });
};

window.switchVerifyDocumentOption = function(option) {
    if (!option) return;
    if (window.__batchVerifySwitchPending) return;
    if (window.cacheBatchReviewFields) window.cacheBatchReviewFields();
    var fileId = parseInt(option.getAttribute('data-file-id'), 10);
    var idx = parseInt(option.getAttribute('data-index') || '1', 10);
    var total = parseInt(option.getAttribute('data-total') || String(batchOcrDocumentOptions().length), 10);
    if (window.htmx) {
        window.__batchVerifySwitchPending = true;
        window.setBatchOcrConfirmBusy(true);
        var swap = htmx.ajax('GET', '/batch/verify/' + fileId, { target: '#verification-review-panels', swap: 'outerHTML' });
        if (swap && typeof swap.then === 'function') {
            swap.then(function() {
                var submittedId = document.getElementById('document-file-id');
                if (!submittedId || String(submittedId.value) !== String(fileId)) {
                    throw new Error('Verified document identity mismatch after panel swap.');
                }
                window.switchVerifyTab(fileId, idx, total);
                if (window.restoreBatchReviewFields) window.restoreBatchReviewFields(fileId);
                if (window.applyBatchVerifyMode) window.applyBatchVerifyMode(window.__batchVerifyMode || 'side-by-side');
                window.__batchVerifySwitchPending = false;
                window.setBatchOcrConfirmBusy(false);
            }).catch(function() {
                window.__batchVerifySwitchPending = false;
                window.setBatchOcrConfirmBusy(false);
                window.showBatchOcrFinalSubmitError && window.showBatchOcrFinalSubmitError(
                    'ocr_document_switch_failed'
                );
            });
        } else {
            window.__batchVerifySwitchPending = false;
            window.setBatchOcrConfirmBusy(false);
        }
    }
};

window.switchVerifyDocumentSelect = function(select) {
    if (!select || select.selectedIndex < 0) return;
    var legacyOption = select.options[select.selectedIndex];
    var option = document.querySelector('[data-batch-ocr-doc-option][data-file-id="' + legacyOption.value + '"]');
    if (option) window.switchVerifyDocumentOption(option);
};

window.markBatchOcrDocumentConfirmed = function(fileId) {
    var id = fileId ? String(fileId) : batchOcrActiveFileId();
    if (!id) return;
    batchOcrConfirmedMap()[id] = true;
    batchOcrVisitedMap()[id] = true;
    var cache = window.__batchReviewFieldCache || {};
    cache[id] = cache[id] || {};
    cache[id].field_document_review_confirmed = 'true';
    window.__batchReviewFieldCache = cache;
    window.flushBatchReviewState && window.flushBatchReviewState();
    syncBatchOcrConfirmedState();
};

window.markUntouchedBatchReviewFieldsVerified = function() {
    var panel = document.getElementById('document-evidence-panel');
    if (!panel) return;
    panel.querySelectorAll(
        '[data-material-field-state-control="true"], [data-verification-state-control="true"]'
    ).forEach(function(stateControl) {
        if (!String(stateControl.value || '').trim()) stateControl.value = 'verified';
    });
};

window.findNextUnreviewedBatchOcrDocument = function() {
    var options = batchOcrDocumentOptions();
    if (!options.length) return null;
    var visitedMap = batchOcrVisitedMap();
    var activeIndex = options.indexOf(batchOcrActiveOption());
    if (activeIndex < 0) activeIndex = -1;
    for (var offset = 1; offset <= options.length; offset += 1) {
        var option = options[(activeIndex + offset) % options.length];
        var fileId = String(option.getAttribute('data-file-id') || '');
        if (!visitedMap[fileId]) return option;
    }
    return null;
};

window.handleBatchOcrReviewSubmit = function(event) {
    if (window.__batchOcrAllowFinalSubmit) {
        window.__batchOcrAllowFinalSubmit = false;
        return true;
    }
    if (window.__batchOcrFinalSubmitInFlight) {
        if (event && typeof event.preventDefault === 'function') event.preventDefault();
        return false;
    }
    var button = document.getElementById('batch-ocr-confirm-btn');
    if (button && button.disabled) {
        if (event && typeof event.preventDefault === 'function') event.preventDefault();
        return false;
    }
    window.clearBatchOcrFinalSubmitError && window.clearBatchOcrFinalSubmitError();
    window.markUntouchedBatchReviewFieldsVerified && window.markUntouchedBatchReviewFieldsVerified();
    if (window.batchOcrActiveReviewHasBlockers && window.batchOcrActiveReviewHasBlockers()) {
        if (event && typeof event.preventDefault === 'function') event.preventDefault();
        return false;
    }
    if (window.setBatchGoodsReviewed) window.setBatchGoodsReviewed(true);
    if (window.cacheBatchReviewFields) window.cacheBatchReviewFields();
    else if (window.captureBatchOcrReviewFieldsFromDom) {
        window.captureBatchOcrReviewFieldsFromDom(batchOcrActiveFileId());
    }
    window.markBatchOcrDocumentConfirmed(batchOcrActiveFileId());
    var nextOption = window.findNextUnreviewedBatchOcrDocument();
    var state = syncBatchOcrConfirmedState();
    if (!nextOption && state.total > 0 && state.visitedCount >= state.total) {
        if (event && typeof event.preventDefault === 'function') event.preventDefault();
        var form = button ? button.closest('form') : null;
        if (!form && event && event.target && event.target.tagName === 'FORM') form = event.target;
        if (form) {
            window.__batchOcrFinalSubmitInFlight = true;
            window.setBatchOcrConfirmBusy && window.setBatchOcrConfirmBusy(true);
            var submitFinalReview = function() {
                if (window.htmx && typeof window.htmx.ajax === 'function') {
                    var htmxTarget = document.querySelector(form.getAttribute('hx-target')) || form;
                    var request = window.htmx.ajax('POST', form.getAttribute('hx-post'), {
                        source: form,
                        target: htmxTarget,
                        swap: htmxTarget === form ? 'outerHTML' : 'innerHTML'
                    });
                    if (request && typeof request.catch === 'function') {
                        request.catch(function() {
                            window.showBatchOcrFinalSubmitError && window.showBatchOcrFinalSubmitError('');
                            window.resetBatchOcrFinalSubmitGate && window.resetBatchOcrFinalSubmitGate();
                        });
                    }
                    return;
                }
                window.__batchOcrAllowFinalSubmit = true;
                if (typeof form.requestSubmit === 'function') {
                    // Some browsers do not dispatch a useful submit event for a
                    // form whose only visible action has type="button". Supply
                    // an explicit, temporary submitter so HTMX receives the
                    // native form submit exactly once.
                    var submitter = document.createElement('button');
                    submitter.type = 'submit';
                    submitter.hidden = true;
                    form.appendChild(submitter);
                    form.requestSubmit(submitter);
                    submitter.remove();
                } else form.submit();
            };
            // The authoritative confirmation request contains the complete
            // active form plus the cached state for every reviewed document.
            // Submitting it directly avoids a second autosave promise that can
            // leave the final action permanently busy.
            submitFinalReview();
        }
        return false;
    }
    if (event && typeof event.preventDefault === 'function') event.preventDefault();
    if (nextOption) {
        window.setBatchOcrConfirmBusy && window.setBatchOcrConfirmBusy(true);
        setTimeout(function() {
            if (window.showBatchOcrConfirmApproved) {
                window.showBatchOcrConfirmApproved(function() {
                    window.switchVerifyDocumentOption(nextOption);
                });
            } else {
                window.switchVerifyDocumentOption(nextOption);
            }
        }, 140);
    } else {
        window.updateBatchOcrConfirmButton();
        if (button) button.focus();
    }
    return false;
};
"""),
    Title("Customs Assistant"),
)

# OCR text cache: file_id → extracted text, cleared on file delete or session reset
_ocr_cache: dict[int, str] = {}
_ocr_page_text_cache: dict[int, list[str]] = {}
_ocr_page_result_cache: dict[int, list[OcrPageResult]] = {}
_ocr_layout_artifact_cache: dict[int, OcrLayoutArtifact] = {}
_ocr_layout_artifact_store = OcrArtifactStore(safe_artifact_dir("ocr_layout"))
_ocr_review_draft_store = OcrReviewDraftStore(
    safe_artifact_dir("ocr_review_drafts"),
    artifact_store=_ocr_layout_artifact_store,
)
_triage_cache: dict[int, DocumentTriageResult] = {}
_document_bundle_cache: dict[int, DocumentBundle] = {}
_packet_fact_preview: dict[str, DocumentBundle] = {}
_packet_fact_preview_lock = threading.Lock()
_session_file_map: dict[int, str] = {}
_ocr_task_cache: dict[int, asyncio.Future[str]] = {}
_ocr_execution_state: dict[int, OcrFileExecutionState] = {}
_ocr_failure_text_cache: dict[int, str] = {}
_ocr_verified_file_ids: set[int] = set()
_ocr_cancelled_file_ids: set[int] = set()
_document_enrichment_complete_ids: set[int] = set()
_ocr_queues: dict[asyncio.AbstractEventLoop, BoundedOcrQueue] = {}
_ocr_event_sequence: dict[str, int] = {}


@dataclass(frozen=True)
class _OcrPreviewCacheEntry:
    """Owner-scoped content-addressed OCR result safe for file-ID rehydration."""

    text: str
    page_texts: tuple[str, ...] = ()
    page_results: tuple[OcrPageResult, ...] = ()
    layout_artifact: OcrLayoutArtifact | None = None


@dataclass
class _SharedOcrPreviewTask:
    """One content-addressed provider task and its active waiter count."""

    task: asyncio.Task[OcrResult]
    waiters: int = 0


_ocr_content_cache: dict[tuple[str, str, str], _OcrPreviewCacheEntry] = {}
_ocr_content_inflight: dict[tuple[str, str, str], _SharedOcrPreviewTask] = {}
_retention_runtime_loop: asyncio.AbstractEventLoop | None = None
_BATCH_ORIGIN_CONFIG_SESSION_KEY = "batch_origin_config"
_BATCH_REGULATORY_CONTEXT_SESSION_KEY = "batch_regulatory_context"
_BATCH_REGULATORY_FORM_FIELDS = (
    "regulatory_effective_date",
    "regulatory_origin_country",
    "regulatory_destination_country",
    "customs_procedure",
    "preference_claim",
)
_BATCH_FINALIZATION_STAGE_TIMEOUT_SECONDS = 120.0
_BATCH_FINALIZED_PACKET_CACHE_LIMIT = 32


@dataclass(frozen=True)
class _ConfirmedBatchFinalizationRequest:
    """Immutable input passed from the confirmation route to its worker."""

    job_id: str
    session_id: str
    files: tuple[object, ...]
    form: dict[str, object]
    ocr_text: str
    origin_config: dict[str, object]
    regulatory_context: TaricRegulatoryContext
    language: str
    packet_input_hash: str
    retention_epoch: int = 0
    file_type_overrides: tuple[tuple[int, str], ...] = ()
    locked_file_type_ids: tuple[int, ...] = ()


_confirmed_finalization_lock = threading.Lock()
_confirmed_finalization_threads: dict[str, threading.Thread] = {}
_confirmed_finalization_cancellations: dict[str, threading.Event] = {}
_finalized_packet_invoice_cache: dict[str, UploadedInvoice] = {}
_finalized_packet_cache_owners: dict[str, str] = {}
_retention_epoch_by_job: dict[str, int] = {}


def _clear_ocr_file_cache(file_id: int) -> None:
    """Clear all runtime OCR derivatives for one uploaded source file."""

    task = _ocr_task_cache.pop(file_id, None)
    if task is not None and not task.done():
        task.cancel()
    _ocr_cache.pop(file_id, None)
    _ocr_page_text_cache.pop(file_id, None)
    _ocr_page_result_cache.pop(file_id, None)
    _ocr_layout_artifact_cache.pop(file_id, None)
    _triage_cache.pop(file_id, None)
    _document_bundle_cache.pop(file_id, None)
    _ocr_execution_state.pop(file_id, None)
    _ocr_failure_text_cache.pop(file_id, None)
    _ocr_verified_file_ids.discard(file_id)
    _ocr_cancelled_file_ids.add(file_id)
    _document_enrichment_complete_ids.discard(file_id)
    for queue in _ocr_queues.values():
        queue.cancel(file_id)
    _session_file_map.pop(file_id, None)


def _clear_session_ocr_cache(session_id: str):
    """Clear OCR cache entries belonging to a specific session."""
    file_ids_to_clear = [
        fid for fid, sid in _session_file_map.items() if sid == session_id
    ]
    for fid in file_ids_to_clear:
        _clear_ocr_file_cache(fid)
    for key in [key for key in _ocr_content_cache if key[0] == session_id]:
        _ocr_content_cache.pop(key, None)
    for key in [key for key in _ocr_content_inflight if key[0] == session_id]:
        shared = _ocr_content_inflight.pop(key, None)
        if shared is not None and not shared.task.done():
            shared.task.cancel()
    _ocr_event_sequence.pop(session_id, None)
    with _packet_fact_preview_lock:
        for job_id in list(_packet_fact_preview):
            _packet_fact_preview.pop(job_id, None)


def _publish_scan_fact_preview(job_id: str, bundle: DocumentBundle) -> None:
    """Expose in-progress declaration facts to the Scan wait poll.

    Packet finalization keeps the live shipment bundle on the worker until
    validation. The wait UI reads this preview so extracted rows can appear
    as soon as a file has been merged or enriched.
    """

    token = str(job_id or "").strip()
    if not token:
        return
    with _packet_fact_preview_lock:
        _packet_fact_preview[token] = bundle.model_copy(deep=True)


def cached_scan_triage_types(
    file_ids: tuple[int, ...] | list[int],
) -> dict[int, str]:
    """Return majority OCR-triage types for Scan confirm, keyed by file id."""

    chosen: dict[int, str] = {}
    for raw_id in file_ids:
        try:
            file_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        triage = _triage_cache.get(file_id)
        if triage is None:
            continue
        types = [
            str(getattr(getattr(decision, "document_type", None), "value", "") or "")
            for decision in (getattr(triage, "groups", None) or getattr(triage, "page_decisions", None) or ())
        ]
        types = [value for value in types if value]
        if not types:
            continue
        majority = Counter(types).most_common(1)[0][0]
        if majority and majority != "unknown":
            chosen[file_id] = majority
    return chosen


def cached_scan_preview_bundles(
    file_ids: tuple[int, ...] | list[int],
    job_id: str = "",
) -> tuple[DocumentBundle, ...]:
    """Return in-progress and OCR-cached bundles for Scan wait fact projection."""

    bundles: list[DocumentBundle] = []
    token = str(job_id or "").strip()
    with _packet_fact_preview_lock:
        preview = _packet_fact_preview.get(token)
    if preview is not None:
        bundles.append(preview)
    for file_id in file_ids:
        cached = _document_bundle_cache.get(int(file_id))
        if cached is not None:
            bundles.append(cached)
    return tuple(bundles)


def _purge_runtime_retention_artifacts(
    request: RetentionArtifactPurgeRequest,
) -> None:
    """Purge event-loop-owned runtime derivatives."""

    if request.clear_owner_scope:
        _clear_session_ocr_cache(request.owner_id)
    else:
        for file_id in request.file_ids:
            _clear_ocr_file_cache(file_id)
    source_hashes = set(request.source_sha256)
    for key in [
        key
        for key in _ocr_content_cache
        if key[0] == request.owner_id and key[1] in source_hashes
    ]:
        _ocr_content_cache.pop(key, None)
    for key in [
        key
        for key in _ocr_content_inflight
        if key[0] == request.owner_id and key[1] in source_hashes
    ]:
        shared = _ocr_content_inflight.pop(key, None)
        if shared is not None and not shared.task.done():
            shared.task.cancel()
    with _confirmed_finalization_lock:
        for key, owner_id in list(_finalized_packet_cache_owners.items()):
            if owner_id != request.owner_id:
                continue
            _finalized_packet_invoice_cache.pop(key, None)
            _finalized_packet_cache_owners.pop(key, None)


def _purge_retention_artifacts(request: RetentionArtifactPurgeRequest) -> None:
    """Purge runtime and unreferenced filesystem derivatives after deletion."""

    source_hashes = set(request.source_sha256)
    runtime_loop = _retention_runtime_loop
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None
    if runtime_loop is None or runtime_loop is current_loop:
        _purge_runtime_retention_artifacts(request)
    else:
        completed = threading.Event()
        failure: list[BaseException] = []

        def purge_on_runtime_loop() -> None:
            try:
                _purge_runtime_retention_artifacts(request)
            except BaseException as exc:
                failure.append(exc)
            finally:
                completed.set()

        if runtime_loop.is_closed():
            raise RuntimeError("retention runtime loop is closed")
        runtime_loop.call_soon_threadsafe(purge_on_runtime_loop)
        if not completed.wait(timeout=5.0):
            raise TimeoutError("retention runtime cache purge timed out")
        if failure:
            raise failure[0]
    for checksum in source_hashes:
        if not batch_files.is_checksum_referenced(checksum):
            _ocr_review_draft_store.delete_by_source_sha256(checksum)
            _ocr_layout_artifact_store.delete_by_source_sha256(checksum)


def _cancel_retention_work(request: RetentionWorkCancellationRequest) -> None:
    """Stop active worker generations before their retained roots are deleted."""

    finalization_workers: list[threading.Thread] = []
    with _confirmed_finalization_lock:
        for job_id in request.job_ids:
            _retention_epoch_by_job[job_id] = (
                _retention_epoch_by_job.get(job_id, 0) + 1
            )
            cancellation = _confirmed_finalization_cancellations.get(job_id)
            if cancellation is not None:
                cancellation.set()
            worker = _confirmed_finalization_threads.get(job_id)
            if worker is not None:
                finalization_workers.append(worker)
    cancel_owner_work = getattr(batch_processor, "cancel_owner_work", None)
    if callable(cancel_owner_work):
        cancel_owner_work(
            owner_id=request.owner_id,
            tenant_id=request.tenant_id,
            job_ids=request.job_ids,
        )
    deadline = time.monotonic() + 2.0
    for worker in finalization_workers:
        if worker is threading.current_thread():
            continue
        worker.join(timeout=max(0.0, deadline - time.monotonic()))
    processor_work_active = getattr(batch_processor, "owner_work_active", None)
    if any(worker.is_alive() for worker in finalization_workers) or (
        callable(processor_work_active)
        and processor_work_active(
            owner_id=request.owner_id,
            tenant_id=request.tenant_id,
            job_ids=request.job_ids,
        )
    ):
        raise TimeoutError("retention cancellation is still pending")


if batch_retention_service is not None:
    batch_retention_service.set_work_canceller(_cancel_retention_work)
    batch_retention_service.set_artifact_purger(_purge_retention_artifacts)


def _form_text(form, key: str) -> str | None:
    """Read a non-empty string from Starlette form data."""
    value = form.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _batch_origin_config_from_form(
    form,
    fallback: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build batch origin configuration from upload/verification form data."""
    if "check_origin" not in form and fallback is not None:
        return {
            "check_origin": bool(fallback.get("check_origin")),
            "trade_direction": fallback.get("trade_direction")
            if fallback.get("trade_direction") in {"import", "export"}
            else "import",
            "target_market": fallback.get("target_market")
            if isinstance(fallback.get("target_market"), str)
            else None,
            "trade_agreement": fallback.get("trade_agreement")
            if isinstance(fallback.get("trade_agreement"), str)
            else None,
            "manufacturing_location": fallback.get("manufacturing_location")
            if isinstance(fallback.get("manufacturing_location"), str)
            else None,
        }

    check_origin = str(form.get("check_origin", "")).lower() in {"1", "true", "on", "yes"}
    trade_direction = _form_text(form, "trade_direction")
    if trade_direction not in {"import", "export"}:
        trade_direction = "import"
    return {
        "check_origin": check_origin,
        "trade_direction": trade_direction,
        "target_market": _form_text(form, "target_market"),
        "trade_agreement": _form_text(form, "trade_agreement"),
        "manufacturing_location": _form_text(form, "manufacturing_location"),
    }


def _batch_regulatory_context_from_form(
    form: Mapping[str, object],
    fallback: TaricRegulatoryContext | Mapping[str, object] | None = None,
) -> TaricRegulatoryContext:
    """Build the typed declaration context without inferring a legal date.

    Args:
        form: Upload or OCR-confirmation form values.
        fallback: Context captured before the OCR verification step.

    Returns:
        Typed, possibly incomplete context for reviewable TARIC processing.
    """

    base = (
        TaricRegulatoryContext.model_validate(fallback)
        if fallback is not None
        else TaricRegulatoryContext()
    )
    if not any(field in form for field in _BATCH_REGULATORY_FORM_FIELDS):
        return base.model_copy(deep=True)
    return TaricRegulatoryContext(
        effective_date=(
            _form_text(form, "regulatory_effective_date")
            if "regulatory_effective_date" in form
            else base.effective_date
        ),
        origin_country=(
            _form_text(form, "regulatory_origin_country")
            if "regulatory_origin_country" in form
            else base.origin_country
        ),
        destination_country=(
            _form_text(form, "regulatory_destination_country")
            if "regulatory_destination_country" in form
            else base.destination_country
        ),
        customs_procedure=(
            _form_text(form, "customs_procedure")
            if "customs_procedure" in form
            else base.customs_procedure
        ),
        preference=(
            _form_text(form, "preference_claim")
            if "preference_claim" in form
            else base.preference
        ),
    )


def _form_summary_lines(form) -> list[str]:
    """Return reviewer evidence summary lines from field_* form inputs."""

    summary_parts: list[str] = []
    for key in sorted(form.keys()):
        value = form[key]
        if key in {
            "field_origin_context",
            "field_review_state_json",
            "field_goods_candidates_reviewed",
            "field_document_review_confirmed",
        }:
            continue
        if key.startswith("field_") and value:
            label = key[6:].replace("_", " ").upper()
            summary_parts.append(f"{label}: {value}")
    return summary_parts


def _field_summary_lines_from_mapping(fields: dict[str, object]) -> list[str]:
    """Return reviewer evidence summary lines from a cached field mapping."""

    summary_parts: list[str] = []
    for key in sorted(fields.keys()):
        value = fields[key]
        if key in {
            "field_origin_context",
            "field_review_state_json",
            "field_goods_candidates_reviewed",
            "field_document_review_confirmed",
        }:
            continue
        if key.startswith("field_") and value not in (None, ""):
            label = key[6:].replace("_", " ").upper()
            summary_parts.append(f"{label}: {value}")
    return summary_parts


def _ocr_review_draft_reference_from_row(
    row: object,
) -> OcrReviewDraftReference | None:
    """Return the persisted review-draft reference for one owner-scoped row."""

    raw = str(_batch_row_value(row, "ocr_review_draft_ref_json", "") or "")
    if not raw:
        return None
    try:
        return OcrReviewDraftReference.model_validate_json(raw)
    except ValueError:
        logger.warning(
            "Ignoring invalid OCR review draft reference for batch file %s",
            _batch_row_value(row, "id", "unknown"),
        )
        return None


def _bound_review_state_from_row(row: object) -> dict[str, object] | None:
    """Load authoritative review fields only when both durable references agree."""

    raw_reference = str(
        _batch_row_value(row, "ocr_review_draft_ref_json", "") or ""
    )
    if not raw_reference:
        return None
    draft_reference = _ocr_review_draft_reference_from_row(row)
    artifact_reference = _ocr_artifact_reference_from_row(row)
    if draft_reference is None or artifact_reference is None:
        return {}
    if draft_reference.base_artifact_id != artifact_reference.artifact_id:
        logger.warning(
            "OCR review draft binding mismatch for batch file %s",
            _batch_row_value(row, "id", "unknown"),
        )
        return {}
    try:
        draft = _ocr_review_draft_store.load(draft_reference.draft_id)
    except (OSError, ValueError, json.JSONDecodeError):
        logger.warning(
            "Bound OCR review draft could not be loaded for batch file %s",
            _batch_row_value(row, "id", "unknown"),
        )
        return {}
    if (
        draft.document_id != draft_reference.document_id
        or draft.base_artifact_id != draft_reference.base_artifact_id
    ):
        logger.warning(
            "Bound OCR review draft identity mismatch for batch file %s",
            _batch_row_value(row, "id", "unknown"),
        )
        return {}
    return dict(draft.scalar_corrections)


def _bound_review_draft_revision_from_row(row: object) -> int | None:
    """Return the revision of the exact owner-row-bound OCR review draft."""

    draft_reference = _ocr_review_draft_reference_from_row(row)
    artifact_reference = _ocr_artifact_reference_from_row(row)
    if draft_reference is None or artifact_reference is None:
        return None
    if draft_reference.base_artifact_id != artifact_reference.artifact_id:
        return None
    try:
        draft = _ocr_review_draft_store.load(draft_reference.draft_id)
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if (
        draft.document_id != draft_reference.document_id
        or draft.base_artifact_id != draft_reference.base_artifact_id
    ):
        return None
    return draft.revision


def _bound_review_draft_revisions(files: list[object]) -> dict[int, int | None]:
    """Return the exact review-draft revision snapshot for a packet."""

    return {
        file_id: _bound_review_draft_revision_from_row(row)
        for row in files
        if (file_id := _batch_row_id(row)) is not None
        and _ocr_artifact_reference_from_row(row) is not None
    }


def _stored_review_state(files: list[object]) -> dict[int, dict[str, object]]:
    """Return durable document-review corrections for uploaded files."""

    state: dict[int, dict[str, object]] = {}
    for row in files:
        file_id = _batch_row_id(row)
        if file_id is None:
            continue
        bound_state = _bound_review_state_from_row(row)
        if bound_state is not None:
            if bound_state:
                state[file_id] = bound_state
            continue
        raw_state = _batch_row_value(row, "review_state_json", "")
        if not raw_state:
            continue
        try:
            parsed = json.loads(str(raw_state))
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict):
            continue
        state[file_id] = {
            str(key): value
            for key, value in parsed.items()
            if isinstance(key, str) and isinstance(value, (str, int, float, bool))
        }
    return state


_REVIEW_DRAFT_CURRENCY_RE = re.compile(r"\b([A-Z]{3})\b")
_REVIEW_DRAFT_NUMBER_RE = re.compile(r"-?\d[\d\s.,]*")
_USE_CURRENT_DRAFT_REVISION = object()


def _review_draft_exact_number(
    value: object,
    *,
    currency: str | None = None,
) -> ExactCustomsNumber | None:
    """Parse a reviewer-entered number without guessing when its shape is unclear."""

    match = _REVIEW_DRAFT_NUMBER_RE.search(str(value or ""))
    if match is None:
        return None
    token = re.sub(r"\s+", "", match.group(0)).strip(".,")
    if "," in token and "." in token:
        token = (
            token.replace(".", "").replace(",", ".")
            if token.rfind(",") > token.rfind(".")
            else token.replace(",", "")
        )
    elif "," in token:
        fraction = token.rsplit(",", 1)[-1]
        token = token.replace(",", ".") if len(fraction) == 2 else token.replace(",", "")
    try:
        return ExactCustomsNumber.parse(token, locale=None, currency=currency)
    except ValueError:
        return None


def _review_draft_rows(
    fields: dict[str, object],
) -> tuple[tuple[ReviewedGoodsRow, ...], tuple[str, ...]]:
    """Project editable invoice rows into typed review rows and exclusions."""

    reviewed: list[ReviewedGoodsRow] = []
    excluded: list[str] = []
    description_keys = [
        (int(match.group(1)), key)
        for key in fields
        if (match := _REVIEWED_GOODS_DESCRIPTION_RE.fullmatch(key)) is not None
    ]
    for _index, key in sorted(description_keys):
        line_id = key
        description = str(fields.get(key) or "").strip()
        decision = str(fields.get(f"{key}_decision") or "use").strip().casefold()
        if decision in {"exclude", "ignore", "reject", "remove"}:
            excluded.append(line_id)
            continue
        if not description:
            continue
        value_text = str(fields.get(f"{key}_value") or "")
        currency_match = _REVIEW_DRAFT_CURRENCY_RE.search(value_text.upper())
        currency = currency_match.group(1) if currency_match is not None else None
        if currency is None:
            fallback_currency = str(fields.get("field_currency") or "").strip().upper()
            currency = fallback_currency if re.fullmatch(r"[A-Z]{3}", fallback_currency) else None
        reviewed.append(
            ReviewedGoodsRow(
                line_id=line_id,
                description=description,
                quantity=_review_draft_exact_number(fields.get(f"{key}_quantity")),
                unit=str(fields.get(f"{key}_unit") or "").strip() or None,
                unit_price=_review_draft_exact_number(
                    fields.get(f"{key}_unit_price"),
                    currency=currency,
                ),
                line_value=_review_draft_exact_number(value_text, currency=currency),
                currency=currency,
                origin_country=(
                    str(fields.get(f"{key}_origin_country") or "").strip() or None
                ),
            )
        )
    return tuple(reviewed), tuple(excluded)


def _prepare_bound_review_draft(
    *,
    session_id: str,
    row: object,
    fields: dict[str, object],
    expected_revision: int | None | object = _USE_CURRENT_DRAFT_REVISION,
) -> tuple[OcrReviewDraft, OcrReviewDraftReference, int | None] | None:
    """Build one canonical draft when exact immutable OCR evidence is linked."""

    file_id = _batch_row_id(row)
    artifact_reference = _ocr_artifact_reference_from_row(row)
    if file_id is None or artifact_reference is None:
        return None
    try:
        artifact = _ocr_layout_artifact_store.load(artifact_reference.artifact_id)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.warning(
            "Linked OCR artifact unavailable while saving review for batch file %s",
            file_id,
        )
        raise OcrReviewDraftBindingError(
            "linked OCR artifact is unavailable"
        ) from exc
    if (
        artifact.source_sha256 != artifact_reference.source_sha256
        or artifact.schema_version != artifact_reference.schema_version
    ):
        logger.warning("Linked OCR artifact mismatch for batch file %s", file_id)
        raise OcrReviewDraftBindingError("linked OCR artifact reference is inconsistent")
    document_id = ocr_artifact_document_id(artifact)
    if (
        artifact_reference.document_id
        and artifact_reference.document_id != document_id
    ):
        raise OcrReviewDraftBindingError(
            "linked OCR artifact document identity is inconsistent"
        )

    raw_current_reference = str(
        _batch_row_value(row, "ocr_review_draft_ref_json", "") or ""
    )
    current_reference = _ocr_review_draft_reference_from_row(row)
    if raw_current_reference and current_reference is None:
        raise OcrReviewDraftBindingError(
            "linked OCR review draft reference is invalid"
        )
    current: OcrReviewDraft | None = None
    if current_reference is not None:
        if current_reference.base_artifact_id != artifact.artifact_id:
            raise OcrReviewDraftBindingError(
                "linked OCR review draft references another artifact"
            )
        try:
            current = _ocr_review_draft_store.load(current_reference.draft_id)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise OcrReviewDraftBindingError(
                "linked OCR review draft is unavailable"
            ) from exc
        if current.document_id != current_reference.document_id:
            raise OcrReviewDraftBindingError(
                "linked OCR review draft document identity is inconsistent"
            )
    draft_id = (
        current.draft_id
        if current is not None
        else f"batch-file:{session_id}:{file_id}:{artifact.artifact_id}"
    )
    reviewed_rows, excluded_line_ids = _review_draft_rows(fields)
    scalar_corrections = {
        str(key): str(value)
        for key, value in sorted(fields.items())
        if isinstance(key, str) and isinstance(value, (str, int, float, bool))
    }
    confirmed_field_keys = tuple(
        key
        for key, value in scalar_corrections.items()
        if key in {"field_document_review_confirmed", "field_goods_candidates_reviewed"}
        and _review_confirmation_truthy(value)
    )
    if expected_revision is _USE_CURRENT_DRAFT_REVISION:
        cas_revision = current.revision if current is not None else None
    elif expected_revision is None or isinstance(expected_revision, int):
        cas_revision = expected_revision
    else:
        raise TypeError("expected OCR review draft revision must be an integer or None")
    draft = OcrReviewDraft(
        draft_id=draft_id,
        document_id=document_id,
        base_artifact_id=artifact.artifact_id,
        base_artifact_sha256=artifact.artifact_id,
        source_sha256=artifact.source_sha256,
        revision=0 if cas_revision is None else cas_revision + 1,
        scalar_corrections=scalar_corrections,
        reviewed_rows=reviewed_rows,
        excluded_line_ids=excluded_line_ids,
        confirmed_field_keys=confirmed_field_keys,
    )
    reference = OcrReviewDraftReference(
        draft_id=draft.draft_id,
        document_id=draft.document_id,
        base_artifact_id=draft.base_artifact_id,
    )
    return draft, reference, cas_revision


def _persist_bound_review_draft(
    *,
    session_id: str,
    row: object,
    fields: dict[str, object],
    expected_revision: int | None | object = _USE_CURRENT_DRAFT_REVISION,
) -> OcrReviewDraftReference | None:
    """Persist one canonical draft when exact immutable OCR evidence is linked."""

    prepared = _prepare_bound_review_draft(
        session_id=session_id,
        row=row,
        fields=fields,
        expected_revision=expected_revision,
    )
    if prepared is None:
        return None
    draft, reference, cas_revision = prepared
    _ocr_review_draft_store.save(draft, expected_revision=cas_revision)
    return reference


def _persist_review_state(
    session_id: str,
    files: list[object],
    state: dict[int, dict[str, object]],
    *,
    expected_draft_revisions: dict[int, int | None] | None = None,
) -> set[int]:
    """Persist changed reviewer corrections and invalidate derived document caches."""

    stored = _stored_review_state(files)
    changed_ids: set[int] = set()
    session_file_ids = {
        file_id
        for row in files
        if (file_id := _batch_row_id(row)) is not None
        and str(_batch_row_value(row, "session_id", "") or "") == session_id
    }
    rows_by_id = {
        file_id: row
        for row in files
        if (file_id := _batch_row_id(row)) is not None
    }
    expected_draft_revisions = expected_draft_revisions or {}
    pending_updates: dict[int, dict[str, object]] = {}
    pending_drafts: list[tuple[OcrReviewDraft, int | None]] = []
    for file_id, fields in state.items():
        row = rows_by_id.get(file_id)
        has_bound_draft = bool(
            row is not None
            and _batch_row_value(row, "ocr_review_draft_ref_json", "")
        )
        if (
            file_id not in session_file_ids
            or row is None
            or (
                stored.get(file_id) == fields
                and has_bound_draft
                and file_id not in expected_draft_revisions
            )
        ):
            continue
        values = {
            "review_state_json": json.dumps(
                fields,
                sort_keys=True,
                separators=(",", ":"),
            )
        }
        prepared_draft = _prepare_bound_review_draft(
            session_id=session_id,
            row=row,
            fields=fields,
            expected_revision=expected_draft_revisions.get(
                file_id,
                _USE_CURRENT_DRAFT_REVISION,
            ),
        )
        if prepared_draft is not None:
            draft, draft_reference, cas_revision = prepared_draft
            pending_drafts.append((draft, cas_revision))
            values["ocr_review_draft_ref_json"] = draft_reference.model_dump_json()
            artifact_reference = _ocr_artifact_reference_from_row(row)
            if artifact_reference is not None and not artifact_reference.document_id:
                values["ocr_artifact_ref_json"] = artifact_reference.model_copy(
                    update={"document_id": draft.document_id}
                ).model_dump_json()
        pending_updates[file_id] = values
        changed_ids.add(file_id)

    rollback_updates = {
        file_id: {
            key: _batch_row_value(rows_by_id[file_id], key)
            for key in values
        }
        for file_id, values in pending_updates.items()
    }

    def apply_file_updates(updates: Mapping[int, Mapping[str, object]]) -> None:
        """Persist all file-row changes as one owner-scoped operation when possible."""

        bulk_update = getattr(batch_files, "update_many_for_owner", None)
        if callable(bulk_update) and updates:
            if bulk_update(session_id, updates) is False:
                raise RuntimeError("OCR review state could not be linked to batch files")
            return
        for file_id, values in updates.items():
            scoped_update = getattr(batch_files, "update_for_owner", None)
            if callable(scoped_update):
                updated = scoped_update(session_id, file_id, values)
            else:
                updated = batch_files.update(values, file_id)
            if updated is False:
                raise RuntimeError("OCR review state could not be linked to batch file")

    def rollback_file_updates() -> None:
        """Best-effort compensation when the paired OCR-draft write fails."""

        if not rollback_updates:
            return
        try:
            apply_file_updates(rollback_updates)
        except Exception:
            logger.error("Could not roll back OCR review-state persistence")

    try:
        apply_file_updates(pending_updates)
        _ocr_review_draft_store.save_many(tuple(pending_drafts))
    except Exception:
        rollback_file_updates()
        raise

    for file_id in changed_ids:
        _document_bundle_cache.pop(file_id, None)
        _document_enrichment_complete_ids.discard(file_id)
        _ocr_verified_file_ids.discard(file_id)
    return changed_ids


def _review_state_from_form(
    form,
    files: list[object] | None = None,
) -> dict[int, dict[str, object]]:
    """Return durable corrections merged with document-scoped form fields."""

    state = _stored_review_state(files or [])
    file_rows_by_id = {
        file_id: row
        for row in (files or [])
        if (file_id := _batch_row_id(row)) is not None
    }
    _merge_flow_scan_type_overrides_into_review_state(
        state,
        form,
        file_rows_by_id=file_rows_by_id,
    )
    raw_state = _form_text(form, "field_review_state_json")
    if raw_state is None:
        return state
    try:
        parsed = json.loads(raw_state)
    except json.JSONDecodeError:
        logger.warning("Ignoring malformed batch OCR review state JSON")
        return state
    if not isinstance(parsed, dict):
        return state

    for raw_file_id, raw_fields in parsed.items():
        try:
            file_id = int(raw_file_id)
        except (TypeError, ValueError):
            continue
        if not isinstance(raw_fields, dict):
            continue
        submitted_fields = {
            str(key): value
            for key, value in raw_fields.items()
            if isinstance(key, str) and isinstance(value, (str, int, float, bool))
        }
        state[file_id] = {**state.get(file_id, {}), **submitted_fields}
    _merge_flow_scan_type_overrides_into_review_state(
        state,
        form,
        file_rows_by_id=file_rows_by_id,
    )
    return state


def _flow_effective_document_type_for_file(
    file_record: object | None,
    document_type: DocumentType,
) -> DocumentType:
    """Return the effective Scan type that preserves one primary invoice."""

    is_primary = bool(
        _batch_row_value(file_record, "is_primary", False)
        if file_record is not None
        else False
    )
    if file_record is None:
        return document_type
    if document_type is DocumentType.COMMERCIAL_INVOICE and not is_primary:
        return DocumentType.SERVICE_INVOICE
    return document_type


def _flow_review_role_for_type(
    file_record: object | None,
    document_type: DocumentType,
) -> DocumentRole:
    """Return the durable review role for a Scan document type."""

    is_primary = bool(
        _batch_row_value(file_record, "is_primary", False)
        if file_record is not None
        else False
    )
    if document_type is DocumentType.COMMERCIAL_INVOICE and is_primary:
        return DocumentRole.PRIMARY_GOODS_INVOICE
    role = _ROLE_BY_TYPE.get(document_type)
    if role is DocumentRole.PRIMARY_GOODS_INVOICE:
        return DocumentRole.SUPPORTING_VALUATION
    return role or DocumentRole.UNKNOWN


def _flow_scan_review_state_fields(
    file_record: object | None,
    document_type_value: str,
) -> dict[str, str]:
    """Return durable review fields for one confirmed Scan type selection."""

    document_type = _document_type_from_review_value(document_type_value)
    if document_type is None or document_type is DocumentType.UNKNOWN:
        return {}
    document_type = _flow_effective_document_type_for_file(file_record, document_type)
    role = _flow_review_role_for_type(file_record, document_type)
    return {
        "field_document_type": document_type.value,
        "field_document_role": role.value,
    }


def _merge_flow_scan_type_overrides_into_review_state(
    state: dict[int, dict[str, object]],
    form,
    *,
    file_rows_by_id: Mapping[int, object],
) -> None:
    """Merge pre-job Scan type selections into durable review-state fields."""

    raw = _form_text(form, "flow_file_type_overrides")
    if raw is None:
        return
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Ignoring malformed flow file type override JSON")
        return
    if not isinstance(parsed, dict):
        return
    for raw_file_id, raw_type in parsed.items():
        try:
            file_id = int(raw_file_id)
        except (TypeError, ValueError):
            continue
        fields = _flow_scan_review_state_fields(
            file_rows_by_id.get(file_id),
            str(raw_type or ""),
        )
        if not fields:
            continue
        state[file_id] = {**state.get(file_id, {}), **fields}


def _review_draft_revisions_from_form(
    form,
    *,
    active_file_id: int | None,
) -> dict[int, int | None]:
    """Parse the submitted all-document draft revision snapshot."""

    raw_revisions = _form_text(form, "draft_review_revisions_json")
    revisions: dict[int, int | None] = {}
    if raw_revisions is not None:
        try:
            parsed = json.loads(raw_revisions)
        except json.JSONDecodeError as exc:
            raise ValueError("invalid OCR review draft revision map") from exc
        if not isinstance(parsed, dict):
            raise ValueError("OCR review draft revision map must be an object")
        for raw_file_id, raw_revision in parsed.items():
            try:
                file_id = int(raw_file_id)
            except (TypeError, ValueError) as exc:
                raise ValueError("invalid OCR review draft file ID") from exc
            if file_id <= 0 or isinstance(raw_revision, bool) or (
                raw_revision is not None
                and (not isinstance(raw_revision, int) or raw_revision < 0)
            ):
                raise ValueError("invalid OCR review draft revision")
            revisions[file_id] = raw_revision

    legacy_revision_text = (_form_text(form, "expected_revision") or "").strip()
    try:
        legacy_revision = int(legacy_revision_text) if legacy_revision_text else None
    except ValueError as exc:
        raise ValueError("invalid OCR review draft revision") from exc
    if legacy_revision is not None and legacy_revision < 0:
        raise ValueError("invalid OCR review draft revision")
    if active_file_id is not None:
        if raw_revisions is None:
            revisions[active_file_id] = legacy_revision
        elif (
            legacy_revision_text
            and revisions.get(active_file_id, _USE_CURRENT_DRAFT_REVISION)
            != legacy_revision
        ):
            raise ValueError("active OCR review draft revision is inconsistent")
    return revisions


def _review_confirmation_truthy(value: object) -> bool:
    """Return whether a review-state value means the document was confirmed."""

    return str(value or "").strip().casefold() in {"1", "true", "yes", "on", "confirmed"}


_REVIEWED_GOODS_DESCRIPTION_RE = re.compile(r"^field_goods_candidate_(\d+)$")
_REVIEW_SEGMENT_FIELD_RE = re.compile(
    r"^field_segment_(\d+)_(?:segment_id|document_type|role|primary|ignore)$"
)


def _confirm_goods_for_confirmed_documents(
    review_state: dict[int, dict[str, object]],
) -> None:
    """Bind document confirmation to the visible extracted goods rows.

    The global OCR confirmation is the reviewer's explicit approval of the
    current document surface. Persist the separate goods-row audit marker when
    that surface contains extracted rows so invoice construction cannot reject
    the already-confirmed document later in the workflow.
    """

    for fields in review_state.values():
        if not _review_confirmation_truthy(
            fields.get("field_document_review_confirmed")
        ):
            continue
        has_goods_rows = any(
            _REVIEWED_GOODS_DESCRIPTION_RE.fullmatch(str(key)) is not None
            for key in fields
        )
        removed_all = _review_confirmation_truthy(
            fields.get("field_goods_candidates_removed_all")
        )
        if has_goods_rows or removed_all:
            fields["field_goods_candidates_reviewed"] = "true"


class _ReviewRoleStateConflict(ValueError):
    """Raised when persisted document and segment role decisions disagree."""

    def __init__(self, conflicts: tuple[dict[str, object], ...]) -> None:
        super().__init__("OCR review role state is contradictory")
        self.conflicts = conflicts


def _validate_review_role_state(
    files: list[object],
    review_state: Mapping[int, Mapping[str, object]],
    *,
    require_exactly_one_primary: bool,
) -> int | None:
    """Validate one canonical role decision per immutable logical segment.

    Returns:
        File id containing the authoritative primary segment, when exactly one
        has been selected.

    Raises:
        _ReviewRoleStateConflict: If document, segment, or primary controls
            disagree, or final confirmation has no unique primary invoice.
    """

    file_ids = {
        file_id
        for row in files
        if (file_id := _batch_row_id(row)) is not None
    }
    conflicts: list[dict[str, object]] = []
    primary_segments: list[tuple[int, str]] = []
    has_role_decisions = False
    for file_id, raw_fields in sorted(review_state.items()):
        if file_id not in file_ids:
            continue
        fields = dict(raw_fields)
        segment_indexes = sorted(
            {
                int(match.group(1))
                for key in fields
                if (match := _REVIEW_SEGMENT_FIELD_RE.fullmatch(str(key))) is not None
            }
        )
        if not segment_indexes:
            has_role_decisions = has_role_decisions or bool(
                fields.get("field_document_type")
                or fields.get("field_document_role")
            )
            document_type = _document_type_from_review_value(
                str(fields.get("field_document_type") or "")
            )
            document_role = _document_role_from_review_value(
                str(fields.get("field_document_role") or "")
            )
            if (
                document_type == DocumentType.COMMERCIAL_INVOICE
                and document_role == DocumentRole.PRIMARY_GOODS_INVOICE
            ):
                primary_segments.append((file_id, f"file:{file_id}"))
            continue

        has_role_decisions = True
        for index in segment_indexes:
            segment_id = str(
                fields.get(f"field_segment_{index}_segment_id") or ""
            ).strip()
            identity = segment_id or f"file:{file_id}:segment:{index}"
            segment_type = _document_type_from_review_value(
                str(fields.get(f"field_segment_{index}_document_type") or "")
            )
            segment_role = _document_role_from_review_value(
                str(fields.get(f"field_segment_{index}_role") or "")
            )
            ignored = _review_confirmation_truthy(
                fields.get(f"field_segment_{index}_ignore")
            )

            namespace = f"segment_review::{segment_id}::" if segment_id else ""
            comparisons: list[tuple[str, DocumentType | DocumentRole | None, object]] = []
            if namespace:
                comparisons.extend(
                    [
                        (
                            "field_document_type",
                            segment_type,
                            fields.get(f"{namespace}field_document_type"),
                        ),
                        (
                            "field_document_role",
                            segment_role,
                            fields.get(f"{namespace}field_document_role"),
                        ),
                    ]
                )
            if len(segment_indexes) == 1:
                comparisons.extend(
                    [
                        ("field_document_type", segment_type, fields.get("field_document_type")),
                        ("field_document_role", segment_role, fields.get("field_document_role")),
                    ]
                )
            for field_name, canonical, raw_value in comparisons:
                if raw_value in (None, "") or canonical is None:
                    continue
                parsed = (
                    _document_type_from_review_value(str(raw_value))
                    if field_name == "field_document_type"
                    else _document_role_from_review_value(str(raw_value))
                )
                if parsed != canonical:
                    conflicts.append(
                        {
                            "file_id": file_id,
                            "segment_id": identity,
                            "field": field_name,
                            "code": (
                                "document_segment_type_mismatch"
                                if field_name == "field_document_type"
                                else "document_segment_role_mismatch"
                            ),
                        }
                    )

            is_primary = (
                not ignored
                and segment_type == DocumentType.COMMERCIAL_INVOICE
                and segment_role == DocumentRole.PRIMARY_GOODS_INVOICE
            )
            primary_key = f"field_segment_{index}_primary"
            if primary_key in fields and _review_confirmation_truthy(fields[primary_key]) != is_primary:
                conflicts.append(
                    {
                        "file_id": file_id,
                        "segment_id": identity,
                        "field": primary_key,
                        "code": "segment_primary_role_mismatch",
                    }
                )
            if segment_role == DocumentRole.PRIMARY_GOODS_INVOICE and segment_type not in {
                None,
                DocumentType.COMMERCIAL_INVOICE,
            }:
                conflicts.append(
                    {
                        "file_id": file_id,
                        "segment_id": identity,
                        "field": f"field_segment_{index}_role",
                        "code": "primary_role_requires_commercial_invoice",
                    }
                )
            if is_primary:
                primary_segments.append((file_id, identity))

    if (
        require_exactly_one_primary
        and has_role_decisions
        and len(primary_segments) != 1
    ):
        if primary_segments:
            conflicts.extend(
                {
                    "file_id": file_id,
                    "segment_id": segment_id,
                    "field": "field_segment_role",
                    "code": "multiple_primary_segments",
                }
                for file_id, segment_id in primary_segments
            )
        else:
            uploaded_primary_ids = [
                file_id
                for row in files
                if bool(_batch_row_value(row, "is_primary", False))
                and (file_id := _batch_row_id(row)) is not None
            ]
            missing_file_id = (
                uploaded_primary_ids[0]
                if len(uploaded_primary_ids) == 1
                else 0
            )
            conflicts.append(
                {
                    "file_id": missing_file_id,
                    "segment_id": (
                        f"file:{missing_file_id}" if missing_file_id else ""
                    ),
                    "field": "field_segment_role",
                    "code": "primary_segment_missing",
                }
            )
    if conflicts:
        unique_conflicts = tuple(
            dict(conflict)
            for conflict in {
                (
                    int(conflict["file_id"]),
                    str(conflict["segment_id"]),
                    str(conflict["field"]),
                    str(conflict["code"]),
                ): conflict
                for conflict in conflicts
            }.values()
        )
        raise _ReviewRoleStateConflict(unique_conflicts)
    return primary_segments[0][0] if len(primary_segments) == 1 else None


def _synchronize_review_primary_upload(
    session_id: str,
    files: list[object],
    primary_file_id: int | None,
) -> None:
    """Make upload-level primary flags reflect the validated review decision."""

    if primary_file_id is None:
        return
    for row in files:
        file_id = _batch_row_id(row)
        if file_id is None:
            continue
        selected = file_id == primary_file_id
        if bool(_batch_row_value(row, "is_primary", False)) == selected:
            continue
        scoped_update = getattr(batch_files, "update_for_owner", None)
        updated = (
            scoped_update(session_id, file_id, {"is_primary": selected})
            if callable(scoped_update)
            else batch_files.update({"is_primary": selected}, file_id)
        )
        if updated is False:
            raise RuntimeError("reviewed primary selection could not be linked to batch file")


def _review_fields_for_file(
    file_id: int,
    form,
    review_state: dict[int, dict[str, object]],
) -> dict[str, object]:
    """Return all document-scoped review fields for one uploaded file."""

    fields = dict(review_state.get(file_id, {}))
    if _active_document_id_from_form(form) != file_id:
        return fields
    for key in form.keys():
        name = str(key)
        if name.startswith("field_"):
            fields[name] = form[key]
    return fields


def _reviewed_goods_table(fields: Mapping[str, object]) -> str:
    """Return a safe HTML table for reviewer-confirmed goods rows."""

    if not _review_confirmation_truthy(fields.get("field_goods_candidates_reviewed")):
        return ""

    currency = str(fields.get("field_currency") or "").strip().upper()
    rows: list[tuple[int, str]] = []
    for key, raw_description in fields.items():
        match = _REVIEWED_GOODS_DESCRIPTION_RE.fullmatch(str(key))
        if match is None:
            continue
        index = int(match.group(1))
        description = str(raw_description or "").strip()
        decision = str(fields.get(f"{key}_decision") or "use").strip().casefold()
        if not description or decision in {"exclude", "ignore", "reject", "remove"}:
            continue
        quantity = str(fields.get(f"{key}_quantity") or "").strip()
        unit = str(fields.get(f"{key}_unit") or "").strip()
        unit_price = str(fields.get(f"{key}_unit_price") or "").strip()
        package_count = str(fields.get(f"{key}_package_count") or "").strip()
        package_type = str(fields.get(f"{key}_package_type") or "").strip()
        reviewed_quantity = quantity
        if package_count:
            reviewed_quantity = (
                f"{quantity}{unit}/{package_count} {package_type}".strip()
            )
        value = str(fields.get(f"{key}_value") or "").strip()
        if value and currency and currency.casefold() not in value.casefold():
            value = f"{value} {currency}"
        row = (
            "<tr>"
            f"<td>{escape(description)}</td>"
            f"<td>{escape(reviewed_quantity)}</td>"
            f"<td>{escape(unit)}</td>"
            f"<td>{escape(unit_price)}</td>"
            f"<td>{escape(package_count)}</td>"
            f"<td>{escape(package_type)}</td>"
            f"<td>{escape(value)}</td>"
            "</tr>"
        )
        rows.append((index, row))
    if not rows:
        return ""

    rendered_rows = "".join(row for _index, row in sorted(rows))
    return (
        "REVIEWER CONFIRMED GOODS LINES\n"
        '<table data-source="reviewer-confirmed">'
        "<tr><th>Description</th><th>Quantity</th><th>Unit</th>"
        "<th>Unit Price</th><th>Package Count</th><th>Package Type</th>"
        "<th>Amount</th></tr>"
        f"{rendered_rows}</table>"
    )


def _inputs_with_reviewed_goods(
    inputs: list[DocumentInput],
    fields: Mapping[str, object],
) -> list[DocumentInput]:
    """Attach reviewed goods to the matching invoice input before reconciliation."""

    table = _reviewed_goods_table(fields)
    if not table or not inputs:
        return inputs
    eligible_indexes = [
        index
        for index, document_input in enumerate(inputs)
        if document_input.confirmed_document_type == DocumentType.COMMERCIAL_INVOICE
    ]
    if not eligible_indexes:
        raise _ReviewedGoodsPrimaryBindingError(
            "Reviewer-confirmed goods require a commercial invoice segment."
        )
    primary_indexes = [
        index for index in eligible_indexes if inputs[index].is_primary
    ]
    supporting_roles = {
        DocumentRole.SUPPORTING_TRANSPORT,
        DocumentRole.SUPPORTING_ORIGIN,
        DocumentRole.SUPPORTING_PACKING,
        DocumentRole.SUPPORTING_VALUATION,
        DocumentRole.SUPPORTING_GOODS_DETAIL,
        DocumentRole.IGNORE,
    }
    if not primary_indexes and all(
        inputs[index].confirmed_role in supporting_roles
        for index in eligible_indexes
    ):
        # Supporting invoices may expose reviewed rows for verification, but those
        # rows must not compete with the packet's separately reviewed primary.
        return inputs
    if len(primary_indexes) != 1:
        raise _ReviewedGoodsPrimaryBindingError(
            "Reviewer-confirmed goods require exactly one primary commercial "
            "invoice segment."
        )
    target_index = next(iter(primary_indexes))
    target = inputs[target_index]
    updated = list(inputs)
    updated[target_index] = target.model_copy(
        update={
            # A complete explicit reviewer row set replaces the source table;
            # keep its text as context, not a second set of structured goods.
            "text": f"{normalize_ocr_review_text(target.text).rstrip()}\n\n{table}",
            "reviewer_confirmed": True,
        }
    )
    return updated


def _pending_ocr_review_file_ids(
    files: list[dict],
    form,
    review_state: dict[int, dict[str, object]],
) -> list[int]:
    """Return uploaded file IDs that have not been confirmed in OCR review.

    Args:
        files: Uploaded files visible in the OCR verification panel.
        form: Submitted verification form data.
        review_state: Document-scoped review fields posted by the UI.

    Returns:
        File IDs that still need explicit reviewer confirmation.
    """

    active_file_id = _active_document_id_from_form(form)
    pending_ids: list[int] = []
    for file_record in files:
        file_id = int(file_record["id"])
        fields = dict(review_state.get(file_id, {}))
        if file_id == active_file_id:
            active_confirmation = _form_text(form, "field_document_review_confirmed")
            if active_confirmation is not None:
                fields["field_document_review_confirmed"] = active_confirmation
        if not _review_confirmation_truthy(fields.get("field_document_review_confirmed")):
            pending_ids.append(file_id)
    return pending_ids


def _confirmed_ocr_review_file_ids(
    files: list[dict],
    form,
    review_state: dict[int, dict[str, object]],
) -> list[int]:
    """Return uploaded file IDs confirmed in OCR review."""

    pending_ids = set(_pending_ocr_review_file_ids(files, form, review_state))
    return [
        int(file_record["id"])
        for file_record in files
        if int(file_record["id"]) not in pending_ids
    ]


def _safe_supporting_document_for_batch_confirmation(row: object) -> bool:
    """Return whether one non-primary document has no material review exception."""

    if bool(_batch_row_value(row, "is_primary", False)):
        return False
    file_id = _batch_row_id(row)
    if file_id is None:
        return False
    threshold = get_settings().ocr_safe_supporting_confidence_threshold
    triage = _triage_cache.get(file_id)
    bundle = _document_bundle_cache.get(file_id)
    if (
        triage is None
        or bundle is None
        or file_id not in _document_enrichment_complete_ids
        or triage.needs_human_review
        or triage.warnings
    ):
        return False
    decisions = [*triage.page_decisions, *triage.groups]
    if not decisions or any(
        decision.confidence < threshold
        or decision.needs_human_review
        or decision.document_type == DocumentType.UNKNOWN
        or decision.role
        not in {
            DocumentRole.SUPPORTING_TRANSPORT,
            DocumentRole.SUPPORTING_ORIGIN,
            DocumentRole.SUPPORTING_PACKING,
            DocumentRole.SUPPORTING_VALUATION,
            DocumentRole.SUPPORTING_GOODS_DETAIL,
        }
        or decision.missing_signals
        or decision.triage_disagreement_scope
        for decision in decisions
    ):
        return False
    source_records = [
        record
        for record in bundle.documents
        if record.source_file_id == file_id
        or record.filename == str(_batch_row_value(row, "filename", ""))
    ]
    if not source_records or any(
        record.confidence < threshold
        or record.document_type == DocumentType.UNKNOWN
        or record.role == DocumentRole.UNKNOWN
        or record.warnings
        or record.quality_warnings
        or record.triage_disagreement_scope
        for record in source_records
    ):
        return False
    page_results = _ocr_page_result_cache.get(file_id, [])
    artifact = _ocr_layout_artifact_cache.get(file_id)
    quality_threshold = min(
        threshold,
        get_settings().ocr_fallback_confidence_threshold,
    )
    if page_results:
        if any(
            page.issues or page.quality_score < quality_threshold
            for page in page_results
        ):
            return False
    elif (
        artifact is None
        or artifact.confidence < quality_threshold
        or artifact.extraction_warnings
    ):
        return False
    if bundle.conflicts or bundle.confirmation_requests or bundle.missing_information:
        return False
    if not bundle.field_verifications or any(
        not verification.results for verification in bundle.field_verifications
    ):
        return False
    for verification in bundle.field_verifications:
        if verification.review_issues or any(
            result.verdict != FieldVerificationVerdict.CONFIRMED
            or result.needs_human_review
            for result in verification.results
        ):
            return False
    return True


def _batch_confirmable_supporting_file_ids(
    files: list[object],
    review_state: dict[int, dict[str, object]],
) -> set[int]:
    """Return safe support IDs still awaiting explicit reviewer confirmation."""

    return {
        file_id
        for row in files
        if (file_id := _batch_row_id(row)) is not None
        and not _review_confirmation_truthy(
            review_state.get(file_id, {}).get("field_document_review_confirmed")
        )
        and _safe_supporting_document_for_batch_confirmation(row)
    }


@dataclass(frozen=True)
class _PacketConfirmationPlan:
    """Classify the current OCR packet for the one-click confirmation path."""

    request_key: str
    source_key: str
    safe_file_ids: tuple[int, ...]
    manual_review_file_ids: tuple[int, ...]
    failed_or_unusable_file_ids: tuple[int, ...]
    primary_file_id: int | None
    role_counts: tuple[tuple[str, int], ...]
    goods_row_count: int
    warning_domains: tuple[str, ...]
    draft_revisions: tuple[tuple[int, int | None], ...]

    @property
    def can_confirm_packet(self) -> bool:
        """Return whether no document needs individual inspection."""

        return (
            self.primary_file_id is not None
            and bool(self.safe_file_ids)
            and not self.manual_review_file_ids
        )


def _packet_confirmation_source_key(files: list[object]) -> str:
    """Hash the immutable document references required for confirmation."""

    references = []
    for row in sorted(files, key=lambda item: _batch_row_id(item) or -1):
        file_id = _batch_row_id(row)
        if file_id is None:
            continue
        artifact = _ocr_artifact_reference_from_row(row)
        execution = _ocr_execution_state.get(file_id)
        decisions = _packet_confirmation_decisions(row)
        references.append(
            {
                "file_id": file_id,
                "content_sha256": (
                    str(_batch_row_value(row, "checksum_sha256", "") or "")
                    or _content_checksum(_batch_file_content(row))
                ),
                "evidence_id": str(_batch_row_value(row, "evidence_id", "") or ""),
                "artifact_id": artifact.artifact_id if artifact is not None else "",
                "artifact_sha256": artifact.source_sha256 if artifact is not None else "",
                "ocr_status": execution.status.value if execution is not None else "",
                "ocr_failure_recorded": file_id in _ocr_failure_text_cache,
                "triage": [
                    {
                        "document_type": getattr(
                            decision, "document_type", DocumentType.UNKNOWN
                        ).value,
                        "role": getattr(decision, "role", DocumentRole.UNKNOWN).value,
                        "confidence": getattr(decision, "confidence", 0.0),
                        "needs_human_review": getattr(
                            decision, "needs_human_review", True
                        ),
                        "candidate_margin": getattr(
                            decision, "candidate_margin", None
                        ),
                        "disagreement_scope": sorted(
                            getattr(decision, "triage_disagreement_scope", ())
                        ),
                    }
                    for decision in decisions
                ],
            }
        )
    encoded = json.dumps(references, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _packet_confirmation_request_key(files: list[object]) -> str:
    """Bind a confirmation request to exact documents and draft revisions."""

    revisions = [
        (_batch_row_id(row), _bound_review_draft_revision_from_row(row))
        for row in sorted(files, key=lambda item: _batch_row_id(item) or -1)
        if _batch_row_id(row) is not None
    ]
    encoded = json.dumps(
        {
            "source_key": _packet_confirmation_source_key(files),
            "draft_revisions": revisions,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _packet_confirmation_decisions(row: object) -> list[object]:
    """Return cached triage decisions for one uploaded file."""

    file_id = _batch_row_id(row)
    triage = _triage_cache.get(file_id) if file_id is not None else None
    if triage is None:
        return []
    return list(triage.groups or triage.page_decisions)


def _packet_confirmation_has_material_edit(fields: Mapping[str, object]) -> bool:
    """Return whether a packet confirmation would conceal an invoice correction."""

    editable_prefixes = (
        "field_goods_candidate_",
        "field_currency",
        "field_invoice_",
        "field_segment_",
    )
    return any(
        key.startswith(editable_prefixes)
        and key
        not in {
            "field_goods_candidates_reviewed",
            "field_goods_candidates_removed_all",
        }
        and str(value or "").strip()
        for key, value in fields.items()
    )


def _packet_confirmation_plan(
    files: list[object],
    review_state: Mapping[int, Mapping[str, object]],
) -> _PacketConfirmationPlan:
    """Partition the packet without changing OCR, triage, or review state.

    The compact surface is deliberately conservative: the selected primary and
    every non-failed supporting document must already be safe under the
    existing per-document checks. Failed supporting evidence stays visible but
    is left unconfirmed for BWF-001 readiness to assess.
    """

    primary_ids = tuple(
        file_id
        for row in files
        if bool(_batch_row_value(row, "is_primary", False))
        and (file_id := _batch_row_id(row)) is not None
    )
    safe_ids: list[int] = []
    manual_ids: list[int] = []
    failed_ids: list[int] = []
    role_counts: dict[str, int] = {}
    warning_domains: set[str] = set()
    goods_row_count = 0
    confidence_threshold = get_settings().ocr_safe_supporting_confidence_threshold

    for row in sorted(files, key=lambda item: _batch_row_id(item) or -1):
        file_id = _batch_row_id(row)
        if file_id is None:
            continue
        state = _ocr_execution_state.get(file_id)
        decisions = _packet_confirmation_decisions(row)
        bundle = _document_bundle_cache.get(file_id)
        fields = review_state.get(file_id, {})
        if (
            (
                state is not None
                and state.status
                in {OcrExecutionStatus.FAILED, OcrExecutionStatus.TIMED_OUT}
            )
            or file_id in _ocr_failure_text_cache
            or not _batch_file_is_ocr_supported(row)
        ):
            failed_ids.append(file_id)
            if file_id in primary_ids:
                manual_ids.append(file_id)
                warning_domains.add("classification")
            else:
                warning_domains.update({"origin", "valuation", "transport"})
            continue
        if bundle is not None:
            if file_id in primary_ids:
                goods_row_count += len(bundle.goods_candidates)
            if bundle.conflicts or bundle.confirmation_requests:
                manual_ids.append(file_id)
                warning_domains.add("packet")
                continue
        for decision in decisions:
            role = getattr(decision, "role", DocumentRole.UNKNOWN)
            role_counts[role.value] = role_counts.get(role.value, 0) + 1

        is_primary = file_id in primary_ids
        if is_primary:
            primary_unsafe = (
                len(primary_ids) != 1
                or not decisions
                or _packet_confirmation_has_material_edit(fields)
                or any(
                    getattr(decision, "needs_human_review", False)
                    or getattr(decision, "document_type", DocumentType.UNKNOWN)
                    != DocumentType.COMMERCIAL_INVOICE
                    or getattr(decision, "role", DocumentRole.UNKNOWN)
                    != DocumentRole.PRIMARY_GOODS_INVOICE
                    or getattr(decision, "confidence", 0.0) < confidence_threshold
                    or bool(getattr(decision, "missing_signals", ()))
                    or bool(
                        {"family", "role", "legal_use"}
                        & set(getattr(decision, "triage_disagreement_scope", ()))
                    )
                    or getattr(decision, "candidate_margin", 1.0) in (None, 0.0)
                    for decision in decisions
                )
            )
            if primary_unsafe:
                manual_ids.append(file_id)
                warning_domains.add("classification")
            else:
                safe_ids.append(file_id)
            continue

        if _safe_supporting_document_for_batch_confirmation(row):
            safe_ids.append(file_id)
        else:
            # A completed but unsafe support source needs reviewer inspection;
            # an OCR failure is handled above and remains only a warning.
            manual_ids.append(file_id)
            warning_domains.add("origin")

    if len(primary_ids) != 1:
        manual_ids.extend(file_id for file_id in primary_ids if file_id not in manual_ids)
        warning_domains.add("classification")
    revisions = tuple(
        (file_id, _bound_review_draft_revision_from_row(row))
        for row in sorted(files, key=lambda item: _batch_row_id(item) or -1)
        if (file_id := _batch_row_id(row)) is not None
    )
    return _PacketConfirmationPlan(
        request_key=_packet_confirmation_request_key(files),
        source_key=_packet_confirmation_source_key(files),
        safe_file_ids=tuple(sorted(set(safe_ids))),
        manual_review_file_ids=tuple(sorted(set(manual_ids))),
        failed_or_unusable_file_ids=tuple(sorted(set(failed_ids))),
        primary_file_id=primary_ids[0] if len(primary_ids) == 1 else None,
        role_counts=tuple(sorted(role_counts.items())),
        goods_row_count=goods_row_count,
        warning_domains=tuple(sorted(warning_domains)),
        draft_revisions=revisions,
    )


def _apply_packet_confirmation(
    review_state: dict[int, dict[str, object]],
    plan: _PacketConfirmationPlan,
) -> None:
    """Apply the existing per-document confirmation fields in stable order."""

    confirmed_at = datetime.datetime.now(datetime.UTC).isoformat()
    for file_id in plan.failed_or_unusable_file_ids:
        fields = dict(review_state.get(file_id, {}))
        for key in (
            "field_document_review_confirmed",
            "field_document_review_confirmation_mode",
            "field_document_review_confirmation_actor",
            "field_document_review_confirmation_at",
            "field_packet_confirmation_request_key",
            "field_packet_confirmation_source_key",
        ):
            fields.pop(key, None)
        if fields:
            review_state[file_id] = fields
        else:
            # Keep an explicit empty entry so the durable draft and row state
            # are replaced rather than allowing an old confirmation to return
            # on the next owner-scoped refresh.
            review_state[file_id] = {}
    for file_id in plan.safe_file_ids:
        fields = dict(review_state.get(file_id, {}))
        if (
            _review_confirmation_truthy(
                fields.get("field_document_review_confirmed")
            )
            and fields.get("field_packet_confirmation_request_key")
            == plan.request_key
            and fields.get("field_packet_confirmation_source_key") == plan.source_key
        ):
            review_state[file_id] = fields
            continue
        fields.update(
            {
                "field_document_review_confirmed": "true",
                "field_document_review_confirmation_mode": "packet",
                "field_document_review_confirmation_actor": "reviewer",
                "field_document_review_confirmation_at": confirmed_at,
                "field_packet_confirmation_request_key": plan.request_key,
                "field_packet_confirmation_source_key": plan.source_key,
            }
        )
        review_state[file_id] = fields


def _is_current_packet_confirmation_replay(
    review_state: Mapping[int, Mapping[str, object]],
    plan: _PacketConfirmationPlan,
    submitted_request_key: str | None,
) -> bool:
    """Return whether a retry targets the already-confirmed unchanged packet."""

    if not submitted_request_key or not plan.safe_file_ids:
        return False
    fields_by_file = [review_state.get(file_id, {}) for file_id in plan.safe_file_ids]
    return all(
        _review_confirmation_truthy(
            fields.get("field_document_review_confirmed")
        )
        and fields.get("field_packet_confirmation_request_key")
        == submitted_request_key
        and fields.get("field_packet_confirmation_source_key") == plan.source_key
        for fields in fields_by_file
    )


def _segment_review_fields_for_file(
    file_id: int,
    form,
    review_state: dict[int, dict[str, object]],
) -> dict[str, object]:
    """Return segment review fields for one uploaded file.

    Args:
        file_id: Uploaded file id.
        form: Submitted verification form data.
        review_state: Cached per-file review fields from the verification UI.

    Returns:
        Segment-related reviewer fields for the file.
    """

    fields: dict[str, object] = {
        key: value
        for key, value in review_state.get(file_id, {}).items()
        if key.startswith("field_segment_")
    }
    active_file_id = _active_document_id_from_form(form)
    if active_file_id == file_id:
        for key in form.keys():
            if str(key).startswith("field_segment_"):
                fields[str(key)] = form[key]
    if _review_confirmation_truthy(
        review_state.get(file_id, {}).get("field_document_review_confirmed")
    ):
        segment_indexes = {
            match.group(1)
            for key in fields
            if (match := re.match(r"field_segment_(\d+)_", str(key))) is not None
        }
        for segment_index in segment_indexes:
            fields[f"field_segment_{segment_index}_review_confirmed"] = "true"
    return fields


def _review_override_page_result(text: str) -> OcrPageResult:
    """Return a sanitized page result for reviewer-corrected OCR text."""

    return OcrPageResult(
        page_number=1,
        source="review_override",
        text=text,
        quality_score=0.9 if text.strip() else 0.0,
        preprocessing_actions=["reviewer_ocr_text_override"],
        source_decision="review_override",
        debug_metadata={
            "selected_source_decision": "review_override",
            "review_override_text_chars": len(text),
        },
    )


def _cached_page_text_for_compare(
    page_texts: list[str],
    page_results: list[OcrPageResult],
) -> str:
    """Return normalized cached page text for stale-cache checks."""

    if page_texts:
        return normalize_ocr_review_text("\n\n".join(page_texts))
    if page_results:
        return normalize_ocr_review_text("\n\n".join(result.text for result in page_results))
    return ""


def _active_text_overrides_page_cache(
    *,
    file_id: int,
    active_file_id: int | None,
    normalized_text: str,
    page_texts: list[str],
    page_results: list[OcrPageResult],
) -> bool:
    """Return whether reviewer text should replace stale page cache."""

    if file_id != active_file_id or not normalized_text:
        return False
    cached_text = _cached_page_text_for_compare(page_texts, page_results)
    return bool(cached_text and cached_text != normalized_text)


def _persist_review_override_page_cache(file_id: int, text: str) -> None:
    """Persist reviewer-corrected OCR into the page-result cache."""

    _ocr_page_text_cache.pop(file_id, None)
    _ocr_page_result_cache[file_id] = [_review_override_page_result(text)]
    prior = _ocr_layout_artifact_cache.get(file_id)
    provider = prior.provider if prior is not None else "reviewer"
    source = prior.source if prior is not None else "review_override"
    _ocr_layout_artifact_cache[file_id] = canonicalize_layout_artifact(
        OcrLayoutArtifact(
            document_id=(
                prior.document_id
                if prior is not None and prior.document_id.strip()
                else f"batch-file:{file_id}"
            ),
            provider=provider,
            source=source,
            normalized_text=text,
            layout_capability="missing_geometry",
            extraction_warnings=["layout_geometry_unavailable", "reviewer_text_override"],
        ),
        source_content=text.encode("utf-8"),
        run_id=f"review-override-{file_id}",
        provider_config_version="review-override-v1",
    )


def _segment_inputs_from_verified_context(
    files: list[dict],
    active_file_id: int | None,
    active_ocr_text: str,
    ocr_cache: dict[int, str],
    ocr_page_text_cache: dict[int, list[str]],
    ocr_page_result_cache: dict[int, list[OcrPageResult]] | None,
    triage_cache: dict[int, DocumentTriageResult],
    review_state: dict[int, dict[str, object]],
    form,
) -> tuple[list[DocumentInput], dict[str, str]]:
    """Build segment-level document inputs and a filename-to-text map.

    Args:
        files: Uploaded batch file records.
        active_file_id: File currently posted by the verification form.
        active_ocr_text: OCR text posted for the active file.
        ocr_cache: Full OCR text cache by file id.
        ocr_page_text_cache: Page-level OCR text cache by file id.
        ocr_page_result_cache: Page-level OCR routing and quality cache.
        triage_cache: Cached page triage by file id.
        review_state: Cached reviewer fields by file id.
        form: Submitted verification form data.

    Returns:
        Tuple of reconciler inputs and segment text by segment filename.
    """

    inputs: list[DocumentInput] = []
    segment_text_by_filename: dict[str, str] = {}
    primary_file_ids = {
        int(file_record["id"])
        for file_record in files
        if bool(file_record.get("is_primary"))
    }
    for file_record in files:
        file_id = int(file_record["id"])
        file_review_fields = _review_fields_for_file(file_id, form, review_state)
        text = _resolved_ocr_text_for_file(
            file_id,
            active_file_id=active_file_id,
            active_ocr_text=active_ocr_text,
            ocr_cache=ocr_cache,
        )
        if not text:
            continue
        normalized_text = normalize_ocr_review_text(text)
        if not normalized_text:
            continue
        page_texts = ocr_page_text_cache.get(file_id) or []
        page_results = (
            (ocr_page_result_cache or {}).get(file_id)
            or []
        )
        if (
            page_results
            and not page_texts
            and not any(
                getattr(page_result, "source_decision", "") == "review_override"
                or page_result.source == "review_override"
                for page_result in page_results
            )
        ):
            page_texts = [page_result.text for page_result in page_results]
        if _active_text_overrides_page_cache(
            file_id=file_id,
            active_file_id=active_file_id,
            normalized_text=normalized_text,
            page_texts=page_texts,
            page_results=page_results,
        ):
            page_texts = []
            page_results = [_review_override_page_result(normalized_text)]
        triage_result = triage_cache.get(file_id)
        if page_texts or (triage_result and triage_result.groups):
            segments = build_document_page_segments(
                file_id=file_id,
                filename=str(file_record["filename"]),
                full_text=text,
                page_texts=page_texts,
                page_results=page_results,
                triage_result=triage_result,
                review_fields=_segment_review_fields_for_file(file_id, form, review_state),
                file_is_primary=bool(file_record.get("is_primary")),
                primary_file_selected_elsewhere=bool(primary_file_ids - {file_id}),
                layout_artifacts=[_ocr_layout_artifact_cache[file_id]]
                if file_id in _ocr_layout_artifact_cache
                else [],
            )
            for segment in segments:
                segment_text_by_filename[segment.filename] = segment.text
            segment_inputs = document_inputs_from_page_segments(segments)
            source_content_sha256 = (
                str(file_record.get("checksum_sha256") or "")
                or _content_checksum(_batch_file_content(file_record))
            )
            source_revision = _bound_review_draft_revision_from_row(file_record)
            for segment_input in segment_inputs:
                segment_input.source_content_sha256 = source_content_sha256
                segment_input.source_revision = source_revision
            inputs.extend(
                _inputs_with_reviewed_goods(segment_inputs, file_review_fields)
            )
            continue
        document_input = DocumentInput(
            filename=str(file_record["filename"]),
            text=text,
            file_id=file_id,
            is_primary=False,
            tentative_primary=bool(file_record.get("is_primary")),
            primary_selection_intent=bool(file_record.get("is_primary")),
            source_type="ocr_verified" if file_id == active_file_id else "ocr_cache",
            source_content_sha256=(
                str(file_record.get("checksum_sha256") or "")
                or _content_checksum(_batch_file_content(file_record))
            ),
            source_revision=_bound_review_draft_revision_from_row(file_record),
        )
        inputs.extend(
            _inputs_with_reviewed_goods([document_input], file_review_fields)
        )
        segment_text_by_filename[str(file_record["filename"])] = normalized_text
    return inputs, segment_text_by_filename


def _document_summary_from_reconciler(filename: str, text: str) -> list[str]:
    """Build deterministic field-style summary lines for one OCR document."""

    bundle = DocumentReconciler().reconcile_text(
        text,
        filename=filename,
        source_type="ocr_cache",
    )
    document = bundle.documents[0] if bundle.documents else None
    lines: list[str] = []
    if document:
        lines.append(f"DOCUMENT TYPE: {document.document_type.value}")
        lines.append(f"DOCUMENT ROLE: {document.role.value}")
    if bundle.goods_candidates:
        lines.append(
            "GOODS CANDIDATES: "
            + "; ".join(candidate.description for candidate in bundle.goods_candidates)
        )
    for idx, candidate in enumerate(bundle.goods_candidates, 1):
        lines.append(f"GOODS CANDIDATE {idx}: {candidate.description}")
        lines.append(f"GOODS CANDIDATE {idx} DECISION: use")
    if bundle.missing_information:
        lines.append(
            "MISSING DOCUMENT INFORMATION: "
            + "; ".join(bundle.missing_information)
        )
    origin_context = bundle.origin_supporting_context()
    if origin_context.get("claimed_origin_country"):
        lines.append(f"CLAIMED ORIGIN: {origin_context['claimed_origin_country']}")
    if origin_context.get("country_of_dispatch"):
        lines.append(f"COUNTRY OF DISPATCH: {origin_context['country_of_dispatch']}")
    certificates = origin_context.get("origin_certificates")
    if isinstance(certificates, list) and certificates:
        proof_labels = []
        for certificate in certificates:
            if isinstance(certificate, dict) and certificate.get("cert_type"):
                proof_labels.append(str(certificate["cert_type"]))
            elif certificate:
                proof_labels.append(str(certificate))
        if proof_labels:
            lines.append("ORIGIN PROOF: " + "; ".join(proof_labels))
    supplier_declarations = origin_context.get("supplier_declarations")
    if isinstance(supplier_declarations, list) and supplier_declarations:
        lines.append("SUPPLIER DECLARATION: present")
    bom_components = origin_context.get("bom_components")
    if isinstance(bom_components, list) and bom_components:
        lines.append("BOM COMPONENTS: " + "; ".join(str(item) for item in bom_components))
    direct_transport = origin_context.get("direct_transport_evidence")
    if isinstance(direct_transport, list) and direct_transport:
        lines.append(
            "DIRECT TRANSPORT EVIDENCE: "
            + "; ".join(str(item) for item in direct_transport)
        )
    if origin_context.get("shipping_route"):
        lines.append(f"SHIPPING ROUTE: {origin_context['shipping_route']}")
    return lines


def _document_triage_summary_lines(
    triage_result: DocumentTriageResult | None,
) -> list[str]:
    """Build stable summary lines from OCR document triage results.

    Args:
        triage_result: Cached page-level triage result for one uploaded file.

    Returns:
        Reviewer-visible document triage summary lines.
    """

    if triage_result is None or not triage_result.groups:
        return []

    lines: list[str] = []
    first_group = triage_result.groups[0]
    lines.append(f"TRIAGE DOCUMENT TYPE: {first_group.document_type.value}")
    lines.append(f"TRIAGE DOCUMENT ROLE: {first_group.role.value}")
    lines.append(
        "TRIAGE EXTRACTION PROFILE: "
        f"{first_group.recommended_extraction_profile.value}"
    )
    group_summaries = []
    for group in triage_result.groups:
        pages = ", ".join(str(page) for page in group.page_range) or "unknown"
        group_summaries.append(
            f"pages {pages}: {group.document_type.value} "
            f"({group.confidence:.2f})"
        )
    lines.append("TRIAGE PAGE GROUPS: " + "; ".join(group_summaries))
    if triage_result.needs_human_review:
        lines.append("TRIAGE REVIEW: required")
    for warning in triage_result.warnings:
        lines.append(f"TRIAGE WARNING: {warning}")
    return lines


def _origin_context_summary_lines(context: dict[str, object]) -> list[str]:
    """Build stable text summary lines from deterministic origin context."""

    lines: list[str] = []
    if context.get("claimed_origin_country"):
        lines.append(f"SHIPMENT CLAIMED ORIGIN: {context['claimed_origin_country']}")
    if context.get("country_of_dispatch"):
        lines.append(f"SHIPMENT DISPATCH COUNTRY: {context['country_of_dispatch']}")
    certificates = context.get("origin_certificates")
    if isinstance(certificates, list) and certificates:
        proof_labels = []
        for certificate in certificates:
            if isinstance(certificate, dict) and certificate.get("cert_type"):
                proof_labels.append(str(certificate["cert_type"]))
            elif certificate:
                proof_labels.append(str(certificate))
        if proof_labels:
            lines.append("SHIPMENT ORIGIN PROOF: " + "; ".join(proof_labels))
    bom_components = context.get("bom_components")
    if isinstance(bom_components, list) and bom_components:
        lines.append(f"SHIPMENT BOM COMPONENT COUNT: {len(bom_components)}")
    direct_transport = context.get("direct_transport_evidence")
    if isinstance(direct_transport, list) and direct_transport:
        lines.append(
            "SHIPMENT DIRECT TRANSPORT EVIDENCE: "
            + "; ".join(str(item) for item in direct_transport)
        )
    if context.get("shipping_route"):
        lines.append(f"SHIPMENT SHIPPING ROUTE: {context['shipping_route']}")
    return lines


def _document_inputs_from_verified_context(
    files: list[dict],
    active_file_id: int | None,
    active_ocr_text: str,
    ocr_cache: dict[int, str],
    ocr_page_text_cache: dict[int, list[str]] | None = None,
    ocr_page_result_cache: dict[int, list[OcrPageResult]] | None = None,
    triage_cache: dict[int, DocumentTriageResult] | None = None,
    review_state: dict[int, dict[str, object]] | None = None,
    form=None,
) -> list[DocumentInput]:
    """Build document inputs from verified OCR text and cache."""

    if ocr_page_text_cache is not None and triage_cache is not None and form is not None:
        inputs, _segment_texts = _segment_inputs_from_verified_context(
            files,
            active_file_id,
            active_ocr_text,
            ocr_cache,
            ocr_page_text_cache,
            ocr_page_result_cache,
            triage_cache,
            review_state or {},
            form,
        )
        return inputs

    inputs: list[DocumentInput] = []
    for file_record in files:
        file_id = int(file_record["id"])
        text = _resolved_ocr_text_for_file(
            file_id,
            active_file_id=active_file_id,
            active_ocr_text=active_ocr_text,
            ocr_cache=ocr_cache,
        )
        if not text:
            continue
        normalized_text = normalize_ocr_review_text(text)
        if not normalized_text:
            continue
        fields = (
            _review_fields_for_file(file_id, form, review_state or {})
            if form is not None
            else dict((review_state or {}).get(file_id, {}))
        )
        confirmed_document_type = _document_type_from_review_value(
            str(fields.get("field_document_type") or "")
        )
        confirmed_role = _document_role_from_review_value(
            str(fields.get("field_document_role") or "")
        )
        document_input = DocumentInput(
            filename=str(file_record["filename"]),
            text=text,
            file_id=file_id,
            is_primary=(
                confirmed_document_type == DocumentType.COMMERCIAL_INVOICE
                and confirmed_role == DocumentRole.PRIMARY_GOODS_INVOICE
            ),
            tentative_primary=bool(file_record.get("is_primary")),
            primary_selection_intent=bool(file_record.get("is_primary")),
            source_type="ocr_verified" if file_id == active_file_id else "ocr_cache",
            confirmed_document_type=confirmed_document_type,
            confirmed_role=confirmed_role,
            reviewer_confirmed=bool(confirmed_document_type or confirmed_role),
            source_content_sha256=(
                str(file_record.get("checksum_sha256") or "")
                or _content_checksum(_batch_file_content(file_record))
            ),
            source_revision=_bound_review_draft_revision_from_row(file_record),
        )
        inputs.extend(
            _inputs_with_reviewed_goods([document_input], fields)
        )
    return inputs


def _active_document_id_from_form(form) -> int | None:
    """Return active OCR document id posted by the verification panel."""

    value = _form_text(form, "document_file_id")
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _resolved_ocr_text_for_file(
    file_id: int,
    *,
    active_file_id: int | None,
    active_ocr_text: str,
    ocr_cache: dict[int, str],
) -> str:
    """Return posted OCR for the active file, otherwise cached OCR text.

    Empty posted text falls back to the cache so auto-confirmed packets still
    reconcile when the agentic flow does not resubmit the OCR panel.
    """

    if file_id == active_file_id and (active_ocr_text or "").strip():
        return active_ocr_text
    return ocr_cache.get(file_id, "") or ""


def _document_type_from_review_value(value: str | None) -> DocumentType | None:
    """Return a document type from a Verify Data select value.

    Args:
        value: Posted select value, either enum value or localized label.

    Returns:
        Matching document type, or None when not recognized.
    """

    if not value:
        return None
    normalized = " ".join(value.split()).casefold()
    for document_type in DocumentType:
        labels = {
            document_type.value.casefold(),
            document_type.value.replace("_", " ").casefold(),
        }
        match document_type:
            case DocumentType.COMMERCIAL_INVOICE:
                labels.add(t("batch.doc_type_commercial_invoice").casefold())
            case DocumentType.FREIGHT_INVOICE:
                labels.add(t("batch.doc_type_freight_invoice").casefold())
            case DocumentType.SERVICE_INVOICE:
                labels.add(t("batch.doc_type_service_invoice").casefold())
            case DocumentType.TRANSPORT_DOCUMENT:
                labels.add(t("batch.doc_type_transport_document").casefold())
            case DocumentType.BILL_OF_LADING:
                labels.add(t("batch.doc_type_bill_of_lading").casefold())
            case DocumentType.CMR:
                labels.add("cmr")
            case DocumentType.AIR_WAYBILL:
                labels.add(t("batch.doc_type_air_waybill").casefold())
            case DocumentType.PACKING_LIST:
                labels.add(t("batch.doc_type_packing_list").casefold())
            case DocumentType.PROOF_OF_ORIGIN:
                labels.add(t("batch.doc_type_proof_of_origin").casefold())
            case DocumentType.ATR_MOVEMENT_CERTIFICATE:
                labels.add(t("batch.doc_type_atr_movement_certificate").casefold())
            case DocumentType.CERTIFICATE_OF_ORIGIN:
                labels.add(t("batch.doc_type_certificate_of_origin").casefold())
            case DocumentType.NON_MANIPULATION_STATEMENT:
                labels.add(t("batch.doc_type_non_manipulation_statement").casefold())
            case DocumentType.SUPPLIER_DECLARATION:
                labels.add(t("batch.doc_type_supplier_declaration").casefold())
            case DocumentType.CUSTOMS_DECLARATION:
                labels.add(t("batch.doc_type_customs_declaration").casefold())
            case DocumentType.TEMPORARY_STORAGE_DECLARATION:
                labels.add(t("batch.doc_type_temporary_storage_declaration").casefold())
            case DocumentType.TRANSIT_DECLARATION:
                labels.add(t("batch.doc_type_transit_declaration").casefold())
            case DocumentType.TRANSIT_ITEM_LIST:
                labels.add(t("batch.doc_type_transit_item_list").casefold())
            case DocumentType.INSPECTION_CERTIFICATE:
                labels.add(t("batch.doc_type_inspection_certificate").casefold())
            case DocumentType.PAYMENT_ORDER:
                labels.add(t("batch.doc_type_payment_order").casefold())
            case _:
                labels.add(document_type.value.replace("_", " ").title().casefold())
        if normalized in labels:
            return document_type
    return None


def _document_role_from_review_value(value: str | None) -> DocumentRole | None:
    """Return a document role from a Verify Data select value."""

    if not value:
        return None
    normalized = " ".join(value.split()).casefold()
    for role in DocumentRole:
        labels = {
            role.value.casefold(),
            role.value.replace("_", " ").casefold(),
        }
        match role:
            case DocumentRole.PRIMARY_GOODS_INVOICE:
                labels.add(t("batch.doc_role_primary").casefold())
            case DocumentRole.SUPPORTING_TRANSPORT:
                labels.add(t("batch.doc_role_transport").casefold())
            case DocumentRole.SUPPORTING_ORIGIN:
                labels.add(t("batch.doc_role_origin").casefold())
            case DocumentRole.SUPPORTING_PACKING:
                labels.add(t("batch.doc_role_packing").casefold())
            case DocumentRole.SUPPORTING_VALUATION:
                labels.add(t("batch.doc_role_valuation").casefold())
            case DocumentRole.SUPPORTING_GOODS_DETAIL:
                labels.add(t("batch.doc_role_goods_detail").casefold())
            case DocumentRole.IGNORE:
                labels.add(t("batch.doc_role_ignored").casefold())
            case DocumentRole.UNKNOWN:
                labels.add(t("batch.doc_role_unknown").casefold())
        if normalized in labels:
            return role
    return None


def _build_verified_documents_context(
    files: list[dict],
    form,
    active_ocr_text: str,
    ocr_cache: dict[int, str],
    triage_cache: dict[int, DocumentTriageResult] | None = None,
    ocr_page_text_cache: dict[int, list[str]] | None = None,
    ocr_page_result_cache: dict[int, list[OcrPageResult]] | None = None,
    packet_id: str | None = None,
    tenant_id: str = "unscoped",
) -> tuple[str, int | None, DocumentBundle]:
    """Build shipment-level verified context from all available OCR documents.

    Args:
        files: Uploaded batch file records.
        form: Submitted verification form data.
        active_ocr_text: OCR text from the active editable panel.
        ocr_cache: Server-side OCR cache keyed by file id.
        triage_cache: Server-side document triage cache keyed by file id.
        ocr_page_text_cache: Server-side page-level OCR cache keyed by file id.
        ocr_page_result_cache: Server-side page-level OCR routing and quality cache.

    Returns:
        Tuple of full verified context text, active file id, and shipment bundle.
    """

    active_file_id = _active_document_id_from_form(form)
    active_filename = _form_text(form, "document_filename")
    if active_file_id is None:
        raise ValueError("document_file_id is required for immutable document identity")
    active_file = next(
        (
            file_record
            for file_record in files
            if int(file_record["id"]) == active_file_id
        ),
        None,
    )
    if active_file is None:
        raise ValueError("document_file_id is not part of the active upload session")
    if active_filename and str(active_file["filename"]) != active_filename:
        raise ValueError("immutable document identity does not match the display filename")
    submitted_summary = _form_summary_lines(form)
    review_state = _review_state_from_form(form, files)
    _validate_review_role_state(
        files,
        review_state,
        # The reconciler resolves an eligible primary only after all packet
        # OCR/triage evidence is available. Review-state conflicts still fail
        # here, but an absent upload-level selection must not block triage.
        require_exactly_one_primary=False,
    )
    if ocr_page_text_cache is not None and triage_cache is not None:
        document_inputs, _segment_text_by_filename = _segment_inputs_from_verified_context(
            files,
            active_file_id,
            active_ocr_text,
            ocr_cache,
            ocr_page_text_cache,
            ocr_page_result_cache,
            triage_cache,
            review_state,
            form,
        )
    else:
        document_inputs = _document_inputs_from_verified_context(
            files,
            active_file_id,
            active_ocr_text,
            ocr_cache,
            ocr_page_result_cache=ocr_page_result_cache,
            review_state=review_state,
            form=form,
        )
    reconciler = DocumentReconciler()
    shipment_bundle = (
        reconciler.reconcile_layout_documents(document_inputs, packet_id=packet_id, tenant_id=tenant_id)
        if document_inputs and all(document.layout_artifacts for document in document_inputs)
        else reconciler.reconcile_documents(document_inputs, packet_id=packet_id, tenant_id=tenant_id)
    )
    shipment_origin_context = shipment_bundle.origin_supporting_context()
    sections: list[str] = ["=== Verified Shipment Documents ==="]
    shipment_summary = [
        f"SHIPMENT BUNDLE ID: {shipment_bundle.bundle_id}",
        f"PRIMARY GOODS DOCUMENT: {shipment_bundle.primary_goods_document or 'not detected'}",
    ]
    if shipment_bundle.supporting_documents:
        shipment_summary.append(
            "SUPPORTING DOCUMENTS: " + "; ".join(shipment_bundle.supporting_documents)
        )
    if shipment_bundle.conflicts:
        shipment_summary.append(
            "SHIPMENT CONFLICTS: "
            + "; ".join(conflict.explanation for conflict in shipment_bundle.conflicts)
        )
    shipment_summary.extend(_origin_context_summary_lines(shipment_origin_context))
    sections.append(
        "=== Shipment Evidence Bundle ===\n" + "\n".join(shipment_summary)
    )
    if document_inputs:
        segment_lines = []
        for document_input in document_inputs:
            page_label = (
                ", ".join(str(page) for page in document_input.page_range)
                if document_input.page_range
                else "all"
            )
            segment_lines.append(
                f"{document_input.filename}: pages {page_label}; "
                f"type={document_input.confirmed_document_type or 'auto'}; "
                f"role={document_input.confirmed_role or 'auto'}; "
                f"primary={document_input.is_primary}; "
                f"tentative_primary={document_input.tentative_primary}; "
                f"source={document_input.page_source_summary or 'unknown'}; "
                f"quality={document_input.quality_score if document_input.quality_score is not None else 'unknown'}"
            )
            for warning in document_input.quality_warnings:
                segment_lines.append(f"{document_input.filename}: OCR QUALITY WARNING: {warning}")
        sections.append("=== Detected Document Segments ===\n" + "\n".join(segment_lines))
    for file_record in files:
        file_id = int(file_record["id"])
        filename = str(file_record["filename"])
        text = _resolved_ocr_text_for_file(
            file_id,
            active_file_id=active_file_id,
            active_ocr_text=active_ocr_text,
            ocr_cache=ocr_cache,
        )
        if not text:
            sections.append(
                f"--- {filename} ---\n"
                "VERIFIED SUMMARY:\nOCR text not available at confirmation time.\n\n"
                "LINE ITEMS / RAW CONTENT:\n"
            )
            continue

        cached_summary = _field_summary_lines_from_mapping(
            review_state.get(file_id, {})
        )
        if cached_summary:
            summary_lines = cached_summary
        elif file_id == active_file_id and submitted_summary:
            summary_lines = submitted_summary
        else:
            summary_lines = _document_summary_from_reconciler(
                filename,
                normalize_ocr_review_text(text),
            )
        triage_lines = _document_triage_summary_lines(
            (triage_cache or {}).get(file_id)
        )
        if triage_lines:
            summary_lines = [*triage_lines, *summary_lines]
        sections.append(
            f"--- {filename} ---\n"
            f"VERIFIED SUMMARY:\n{chr(10).join(summary_lines)}\n\n"
            f"LINE ITEMS / RAW CONTENT:\n{normalize_ocr_review_text(text)}"
        )

    return "\n\n".join(sections), active_file_id, shipment_bundle


def _raw_ocr_text_for_file(
    file_id: int,
    *,
    active_file_id: int | None,
    active_ocr_text: str,
    ocr_cache: dict[int, str],
) -> str:
    """Return posted OCR for the active file when present, else cached OCR.

    Empty posted text does not override the cache. The verification-panel
    overlay applies only when OCR text was actually submitted.
    """

    if file_id == active_file_id and active_ocr_text:
        return active_ocr_text
    return ocr_cache.get(file_id, "")


def _verified_ocr_text_for_file(
    file_record: dict,
    *,
    active_file_id: int | None,
    active_ocr_text: str,
    ocr_cache: dict[int, str],
) -> str:
    """Return normalized verified OCR text for one uploaded file."""

    file_id = int(file_record["id"])
    text = _resolved_ocr_text_for_file(
        file_id,
        active_file_id=active_file_id,
        active_ocr_text=active_ocr_text,
        ocr_cache=ocr_cache,
    )
    return normalize_ocr_review_text(text or "")


def _primary_verified_invoice_text(
    files: list[dict],
    *,
    active_file_id: int | None,
    active_ocr_text: str,
    ocr_cache: dict[int, str],
    shipment_bundle: DocumentBundle,
    review_state: dict[int, dict[str, object]] | None = None,
    submitted_summary: list[str] | None = None,
    ocr_page_text_cache: dict[int, list[str]] | None = None,
    ocr_page_result_cache: dict[int, list[OcrPageResult]] | None = None,
    triage_cache: dict[int, DocumentTriageResult] | None = None,
    form=None,
) -> str:
    """Return the primary goods document OCR text for batch item extraction.

    Args:
        files: Uploaded batch file records.
        active_file_id: File id currently posted from the verification panel.
        active_ocr_text: Verified OCR text for the active file.
        ocr_cache: Server-side OCR cache keyed by file id.
        shipment_bundle: Reconciled shipment document intelligence bundle.
        review_state: Per-document reviewer fields posted by the OCR UI.
        submitted_summary: Summary fields from the currently active document.
        ocr_page_text_cache: Page-level OCR text cache by file id.
        ocr_page_result_cache: Page-level OCR routing and quality cache.
        triage_cache: Cached page triage by file id.
        form: Submitted verification form data.

    Returns:
        Verified primary OCR context only. Reviewer fields travel through the
        typed review snapshot and are never serialized back into extraction
        text, preventing a second extraction of summary and source content.
    """

    def verified_primary_context(file_record: dict) -> str:
        file_id = int(file_record["id"])
        text = _verified_ocr_text_for_file(
            file_record,
            active_file_id=active_file_id,
            active_ocr_text=active_ocr_text,
            ocr_cache=ocr_cache,
        )
        if not text:
            return ""

        filename = str(file_record["filename"])
        return f"--- {filename} ---\n{text}"

    primary_name = shipment_bundle.primary_goods_document
    primary_scope_names = shipment_bundle.primary_invoice_scope_documents()
    if primary_name:
        if ocr_page_text_cache is not None and triage_cache is not None and form is not None:
            _segment_inputs, segment_text_by_filename = _segment_inputs_from_verified_context(
                files,
                active_file_id,
                active_ocr_text,
                ocr_cache,
                ocr_page_text_cache,
                ocr_page_result_cache,
                triage_cache,
                review_state or {},
                form,
            )
            scoped_sections: list[str] = []
            for scoped_name in primary_scope_names or [primary_name]:
                segment_text = segment_text_by_filename.get(scoped_name)
                if not segment_text:
                    continue
                scoped_sections.append(f"--- {scoped_name} ---\n{segment_text}")
            if scoped_sections:
                return "\n\n".join(scoped_sections)
        scoped_file_sections: list[str] = []
        for file_record in files:
            if str(file_record["filename"]) in (primary_scope_names or [primary_name]):
                context = verified_primary_context(file_record)
                if context:
                    scoped_file_sections.append(context)
        if scoped_file_sections:
            return "\n\n".join(scoped_file_sections)

    reviewed_primary_files = []
    for file_record in files:
        file_id = int(file_record["id"])
        fields = (review_state or {}).get(file_id, {})
        reviewed_type = _document_type_from_review_value(
            str(fields.get("field_document_type") or "")
        )
        reviewed_role = _document_role_from_review_value(
            str(fields.get("field_document_role") or "")
        )
        review_confirmed = _review_confirmation_truthy(
            fields.get("field_document_review_confirmed")
        ) or _review_confirmation_truthy(fields.get("field_goods_candidates_reviewed"))
        if (
            reviewed_type == DocumentType.COMMERCIAL_INVOICE
            and reviewed_role == DocumentRole.PRIMARY_GOODS_INVOICE
            and review_confirmed
        ):
            reviewed_primary_files.append(file_record)
    if len(reviewed_primary_files) == 1:
        return verified_primary_context(reviewed_primary_files[0])
    return ""


def _linked_supporting_verified_text(
    files: list[dict],
    *,
    active_file_id: int | None,
    active_ocr_text: str,
    ocr_cache: dict[int, str],
    shipment_bundle: DocumentBundle,
    ocr_page_text_cache: dict[int, list[str]] | None = None,
    ocr_page_result_cache: dict[int, list[OcrPageResult]] | None = None,
    triage_cache: dict[int, DocumentTriageResult] | None = None,
    review_state: dict[int, dict[str, object]] | None = None,
    form=None,
) -> str:
    """Return verified OCR text for support documents linked to the primary.

    Args:
        files: Uploaded batch file records.
        active_file_id: File id currently posted from the verification panel.
        active_ocr_text: Verified OCR text for the active file.
        ocr_cache: Server-side OCR cache keyed by file id.
        shipment_bundle: Reconciled shipment document intelligence bundle.
        ocr_page_text_cache: Page-level OCR text cache by file id.
        ocr_page_result_cache: Page-level OCR routing and quality cache.
        triage_cache: Cached page triage by file id.
        review_state: Per-document reviewer fields posted by the OCR UI.
        form: Submitted verification form data.

    Returns:
        Normalized OCR text for linked supporting documents only.
    """

    # Candidate same-upload segments are admitted only by the stable,
    # review-context-specific adapter. Origin/valuation adapters continue to
    # require domain-filtered approved links.
    linked_filenames = set(shipment_bundle.review_context_supporting_documents())
    if not linked_filenames:
        return ""

    if ocr_page_text_cache is not None and triage_cache is not None and form is not None:
        _segment_inputs, segment_text_by_filename = _segment_inputs_from_verified_context(
            files,
            active_file_id,
            active_ocr_text,
            ocr_cache,
            ocr_page_text_cache,
            ocr_page_result_cache,
            triage_cache,
            review_state or {},
            form,
        )
        segment_sections = [
            f"--- {filename} ---\n{text}"
            for filename, text in segment_text_by_filename.items()
            if filename in linked_filenames and text
        ]
        if segment_sections:
            return "\n\n".join(segment_sections)

    sections: list[str] = []
    for file_record in files:
        filename = str(file_record["filename"])
        if filename not in linked_filenames:
            continue
        text = _verified_ocr_text_for_file(
            file_record,
            active_file_id=active_file_id,
            active_ocr_text=active_ocr_text,
            ocr_cache=ocr_cache,
        )
        if text:
            sections.append(f"--- {filename} ---\n{text}")
    return "\n\n".join(sections)


def _shipment_has_confirmed_primary_invoice(bundle: DocumentBundle) -> bool:
    """Return whether a shipment bundle has a usable primary commercial invoice."""

    return any(
        document.document_type == DocumentType.COMMERCIAL_INVOICE
        and document.role == DocumentRole.PRIMARY_GOODS_INVOICE
        and _record_matches_selected_primary(document, bundle)
        for document in bundle.documents
    )


def _resolved_primary_batch_file(
    files: list[object],
    bundle: DocumentBundle,
) -> object | None:
    """Resolve the reviewed primary invoice back to its immutable upload row."""

    if not _shipment_has_confirmed_primary_invoice(bundle):
        return None
    primary_record = next(
        (
            document
            for document in bundle.documents
            if document.document_type == DocumentType.COMMERCIAL_INVOICE
            and document.role == DocumentRole.PRIMARY_GOODS_INVOICE
            and _record_matches_selected_primary(document, bundle)
        ),
        None,
    )
    if primary_record is None:
        return None
    if primary_record.source_file_id is not None:
        matched = next(
            (
                row
                for row in files
                if _batch_row_id(row) == primary_record.source_file_id
            ),
            None,
        )
        if matched is not None:
            return matched
    source_name = record_upload_filename(primary_record) or primary_record.filename
    return next(
        (
            row
            for row in files
            if filenames_match_upload(
                str(_batch_row_value(row, "filename", "")),
                source_name,
            )
        ),
        None,
    )


def _shipment_has_commercial_invoice(bundle: DocumentBundle) -> bool:
    """Return whether a shipment bundle has a usable primary commercial invoice."""

    return _shipment_has_confirmed_primary_invoice(bundle)

# Initialize FastHTML app.
# live=False prevents the common Starlette/Uvicorn WebSocket disconnect RuntimeError on Windows.
app, rt = create_app(
    hdrs=hdrs,
    live=False,
    static_path="app",
    before_hook=set_lang_hook,
    secret_key=_SESSION_SECRET,
)

# Agentic 4-screen batch flow (Upload → Scan → Diffs → Draft → BG415A).
from app.pages.batch_flow import (  # noqa: E402
    register_batch_flow_routes,
    render_flow_entry_page,
)

register_batch_flow_routes(rt)

_recover_pending_batch_jobs = getattr(batch_processor, "recover_pending_jobs", None)
_retention_maintenance_task: asyncio.Task[None] | None = None


def _run_retention_maintenance_once() -> int:
    """Expire retained roots, retry derivative purges, and remove stale temp files."""

    if batch_retention_service is None:
        return 0
    cleanup_expired = getattr(batch_retention_service, "cleanup_expired", None)
    ttl = getattr(batch_retention_service, "ttl", None)
    if not callable(cleanup_expired) or not isinstance(ttl, datetime.timedelta):
        return 0
    deleted = cleanup_expired()
    cutoff = datetime.datetime.now(datetime.UTC) - ttl
    _ocr_layout_artifact_store.cleanup_stale_temporary_files(cutoff=cutoff)
    return deleted


def _retention_maintenance_interval_seconds() -> float:
    """Return a bounded cadence derived from the configured retention TTL."""

    if batch_retention_service is None:
        return 300.0
    ttl = getattr(batch_retention_service, "ttl", None)
    if not isinstance(ttl, datetime.timedelta):
        return 300.0
    return max(30.0, min(300.0, ttl.total_seconds() / 4))


async def _retention_maintenance_loop() -> None:
    """Run bounded retention maintenance for the lifetime of the application."""

    while True:
        await asyncio.sleep(_retention_maintenance_interval_seconds())
        try:
            await asyncio.to_thread(_run_retention_maintenance_once)
        except Exception as exc:
            log_safe_event(
                logger,
                logging.ERROR,
                "app.retention_maintenance_failed",
                error=exc,
            )


async def _startup_batch_runtime() -> None:
    """Apply retention before recovery and launch periodic maintenance."""

    global _retention_maintenance_task, _retention_runtime_loop, _runtime_readiness_task
    _retention_runtime_loop = asyncio.get_running_loop()
    try:
        await asyncio.to_thread(_run_retention_maintenance_once)
    except Exception as exc:
        log_safe_event(
            logger,
            logging.ERROR,
            "app.retention_startup_failed",
            error=exc,
        )
    if callable(_recover_pending_batch_jobs):
        try:
            await asyncio.to_thread(_recover_pending_batch_jobs)
        except Exception as exc:
            log_safe_event(
                logger,
                logging.ERROR,
                "app.batch_recovery_startup_failed",
                error=exc,
            )
    cleanup_expired = getattr(batch_retention_service, "cleanup_expired", None)
    if callable(cleanup_expired) and (
        _retention_maintenance_task is None or _retention_maintenance_task.done()
    ):
        _retention_maintenance_task = asyncio.create_task(
            _retention_maintenance_loop(),
            name="batch-retention-maintenance",
        )
    if _runtime_readiness_task is None or _runtime_readiness_task.done():
        _runtime_readiness_task = asyncio.create_task(
            _runtime_readiness_loop(),
            name="runtime-readiness-refresh",
        )


async def _shutdown_batch_runtime() -> None:
    """Stop periodic retention maintenance cleanly."""

    global _retention_maintenance_task, _retention_runtime_loop, _runtime_readiness_task
    task = _retention_maintenance_task
    readiness_task = _runtime_readiness_task
    _retention_maintenance_task = None
    _runtime_readiness_task = None
    if task is None and readiness_task is None:
        _retention_runtime_loop = None
        return
    tasks = tuple(candidate for candidate in (task, readiness_task) if candidate is not None)
    for candidate in tasks:
        candidate.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    _retention_runtime_loop = None


app.add_event_handler("startup", _startup_batch_runtime)
app.add_event_handler("shutdown", _shutdown_batch_runtime)


def create_header(show_back: bool = False, show_new_session: bool = True):
    """Recreate the application header to match the premium design."""
    current_lang = get_lang()
    lang_label = "English" if current_lang == "en" else "Български"

    # PackageSearch Lucide-like icon as SVG for brand identity
    package_search_svg = NotStr(
        """<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="display:block;"><path d="M21 10V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l2-1.14"/><path d="m7.5 4.27 9 5.15"/><polyline points="3.29 7 12 12 20.71 7"/><line x1="12" y1="22" x2="12" y2="12"/><circle cx="18.5" cy="15.5" r="2.5"/><path d="M20.27 17.27 22 19"/></svg>"""
    )

    return Header(
        Nav(
            Div(
                # Back button (chat page only)
                A(
                    I(cls="bi bi-arrow-left me-1"),
                    t("btn.back"),
                    href="/",
                    cls="vibe-header-back-btn me-3",
                )
                if show_back
                else None,
                # Navbar Brand
                A(
                    Div(package_search_svg, cls="brand-icon"),
                    t("header.title"),
                    cls="navbar-brand-custom",
                    href="/",
                ),
                RuntimeEnvironmentPill(_DEPLOYMENT_ENVIRONMENT),
                # App navigation items
                Div(
                    Ul(
                        Li(
                            A(
                                I(cls="bi bi-kanban me-2"),
                                t("header.operations"),
                                href="/operations",
                                cls="nav-link-custom nav-link-operations",
                            ),
                            cls="nav-item d-flex align-items-center",
                        ),
                        # Language Switcher
                        Li(
                            A(
                                I(cls="bi bi-globe me-2"),
                                Span(lang_label),
                                cls="btn-language dropdown-toggle",
                                href="#",
                                role="button",
                                data_bs_toggle="dropdown",
                            ),
                            Ul(
                                Li(
                                    A(
                                        "English",
                                        cls=f"dropdown-item {'active' if current_lang == 'en' else ''}",
                                        hx_post="/i18n/switch/en",
                                        hx_target="body",
                                    )
                                ),
                                Li(
                                    A(
                                        "Български",
                                        cls=f"dropdown-item {'active' if current_lang == 'bg' else ''}",
                                        hx_post="/i18n/switch/bg",
                                        hx_target="body",
                                    )
                                ),
                                cls="dropdown-menu dropdown-menu-end",
                            ),
                            cls="nav-item dropdown d-flex align-items-center",
                        ),
                        Li(
                            Button(
                                I(cls="bi bi-plus-lg me-1"),
                                t("header.new_session"),
                                cls="btn-new-session",
                                hx_post="/session/clear",
                                hx_target="body",
                                hx_confirm=t("header.clear_session_confirm"),
                            ),
                            cls="nav-item d-flex align-items-center",
                        )
                        if show_new_session
                        else None,
                        cls="navbar-nav flex-row align-items-center header-actions",
                    ),
                    cls="ms-auto",
                ),
                cls="container-fluid d-flex align-items-center nav-container-refreshed",
            ),
            cls="navbar navbar-expand navbar-custom",
        ),
        cls="vibe-header",
    )
from app.admin.feedback import (
    ADMIN_PASSWORD,
    _check_auth,
    render_feedback_dashboard,
    render_feedback_login,
)
from app.db.feedback import insert_feedback


def layout(
    *c,
    show_back: bool = False,
    show_new_session: bool = True,
    show_demo_banner: bool = True,
):
    """Base layout function that wraps all page content."""
    banner = demo_banner() if show_demo_banner else None
    footer = build_footer()
    children = []
    if banner:
        children.append(banner)
    children.append(create_header(show_back=show_back, show_new_session=show_new_session))
    children.append(Div(*c, id="main-content"))
    if footer:
        children.append(footer)
    return Main(*children, cls="p-0")


# -- Routes --


@rt("/i18n/switch/{lang}")
async def post(request, lang: str, session):
    session["lang"] = lang
    set_lang(lang)
    # Redirect back to where we came from, or home
    referer = request.headers.get("referer", "/")
    return RedirectResponse(url=referer, status_code=303)


@rt("/session/clear")
async def post(request, session):
    previous_session_id = session.get("session_id") or ""
    queued_files = list(get_session_batch_files(previous_session_id))
    if queued_files:
        _emit_broker_event(
            build_broker_workflow_event(
                event_name=BrokerWorkflowEventName.STEP_ABANDONED,
                session_id=previous_session_id,
                upload_count=len(queued_files),
                document_types=_batch_document_types(queued_files),
                abandoned_step=BrokerWorkflowStep.UPLOAD,
            )
        )
    # A new browser workflow rotates identity; it is not a records-deletion
    # request. Retained audit history therefore cannot block this action.
    new_session_id = str(uuid.uuid4())
    session["session_id"] = new_session_id
    _clear_session_ocr_cache(previous_session_id)
    assistant.clear_session(previous_session_id)
    session.pop("trade_direction", None)
    messages.insert(
        role="assistant",
        content="welcome",
        timestamp=datetime.datetime.now().strftime("%H:%M:%S"),
        session_id=new_session_id,
    )

    if request.headers.get("HX-Request", "").strip().casefold() == "true":
        return Response(status_code=204, headers={"HX-Redirect": "/"})
    return RedirectResponse(url="/", status_code=303)


@rt("/feedback")
async def post(request, session):
    """Handle feedback submission from the per-result widget."""
    form = await request.form()
    decision_id = form.get("decision_id", "")
    decision_type = form.get("decision_type", "")
    sentiment = form.get("sentiment", "")
    comment = form.get("comment", "")

    if not decision_id or sentiment not in ("up", "down"):
        return PlainTextResponse(t("feedback.invalid_data"), status_code=400)

    session_id = session.get("session_id", "") or str(uuid.uuid4())
    insert_feedback(
        session_id=session_id,
        decision_id=decision_id,
        decision_type=decision_type,
        sentiment=sentiment,
        comment=comment or "",
    )
    return PlainTextResponse("OK", status_code=200)


@rt("/admin/feedback")
def get(session=None):
    """Admin feedback review page (password-gated)."""
    if not ADMIN_PASSWORD:
        return PlainTextResponse(
            "CUSTOMS_ADMIN_PASSWORD not set. Set this environment variable to enable the feedback admin.",
            status_code=403,
        )
    if session and _check_auth(session):
        return layout(render_feedback_dashboard(), show_back=False)
    return layout(render_feedback_login(), show_back=False)


@rt("/admin/feedback/login")
async def post(request, session):
    """Process admin login attempt."""
    form = await request.form()
    password = form.get("password", "")
    if password == ADMIN_PASSWORD:
        session["admin_auth"] = True
        return render_feedback_dashboard()
    return Div(
        P("Invalid password. Try again.", cls="text-danger small mt-2"),
        id="admin-content",
    )


@rt("/")
async def get():
    return layout(render_landing(), show_new_session=False)


@rt("/sprint")
async def get_sprint(session=None):
    if not sprint_owner_password():
        return PlainTextResponse(
            "Sprint board is disabled. Set CUSTOMS_SPRINT_PASSWORD or CUSTOMS_ADMIN_PASSWORD to enable it.",
            status_code=403,
        )
    if sprint_is_authorized(session or {}):
        return layout(render_sprint_page(), show_back=True)
    return layout(render_sprint_login(), show_back=False)


@rt("/sprint/login")
async def post_sprint_login(request, session):
    form = await request.form()
    if verify_sprint_password(form.get("password")):
        session[SPRINT_SESSION_KEY] = True
        return render_sprint_page()
    return render_sprint_login(invalid=True)


@rt("/health/readiness")
def get_runtime_readiness():
    """Return the content-safe runtime readiness contract without a session."""

    report = _current_runtime_readiness()
    if report is None:
        return JSONResponse(
            {
                "status": "unavailable",
                "freshness": "unavailable",
                "last_checked_at": None,
                "production_ready": False,
            },
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )
    return Response(
        content=report.model_dump_json(),
        media_type="application/json",
        status_code=200 if report.review_available else 503,
        headers={"Cache-Control": "no-store"},
    )


@rt("/operations")
async def get_operations_board():
    snapshot = build_operations_snapshot(batch_processor.snapshot_jobs())
    return layout(render_operations_board(snapshot), show_back=True)


@rt("/operations/summary")
async def get_operations_board_summary():
    snapshot = build_operations_snapshot(batch_processor.snapshot_jobs())
    return render_operations_board_content(snapshot)


@rt("/admin/taric-diagnostics")
async def get_taric_diagnostics(session=None):
    if not sprint_is_authorized(session or {}):
        return PlainTextResponse("TARIC diagnostics require admin access.", status_code=403)
    return layout(render_taric_diagnostics_page(load_taric_diagnostics()), show_back=True)


@rt("/admin/operations")
async def get_operations(session=None):
    if not sprint_is_authorized(session or {}):
        return PlainTextResponse("Operations dashboard requires admin access.", status_code=403)
    snapshot = build_operations_snapshot(batch_processor.snapshot_jobs())
    return layout(render_operations_dashboard(snapshot), show_back=True)


@rt("/admin/operations/summary")
async def get_operations_summary(session=None):
    if not sprint_is_authorized(session or {}):
        return PlainTextResponse("Operations dashboard requires admin access.", status_code=403)
    snapshot = build_operations_snapshot(batch_processor.snapshot_jobs())
    return render_operations_dashboard_content(snapshot)


@rt("/chat")
async def get_chat(request, session):
    session_id = session.get("session_id") or ""
    trade_direction = _validated_trade_direction(
        request.query_params.get("trade_direction")
    )
    if trade_direction is not None:
        session["trade_direction"] = trade_direction
        _sync_assistant_trade_direction(
            session_id,
            trade_direction,
            override=True,
        )
    return layout(
        render_chat_page(session_id=session_id),
        show_back=True,
        show_demo_banner=False,
    )


@rt("/chat/message")
async def post(request, session):
    session_id = session.get("session_id") or ""
    content_type = request.headers.get("content-type", "")

    if "multipart/form-data" in content_type:
        form = await request.form()
        content = form.get("content", "")
        active_tab = _validated_chat_tab(form.get("active_tab", "classification"))
        raw_uploads = [
            *form.getlist("images"),
            *form.getlist("files"),
        ]
    else:
        # URL-encoded form or query params (used by example buttons & carryover JS)
        form = await request.form()
        content = form.get("content", "") or request.query_params.get("content", "")
        active_tab = _validated_chat_tab(
            form.get("active_tab", "")
            or request.query_params.get("active_tab", "")
            or session.get("active_tab", "classification")
        )
        raw_uploads = []

    if isinstance(content, str):
        content = content.strip()
    if not content and not raw_uploads:
        return ""

    session["active_tab"] = active_tab
    if _chat_has_recent_pending_response(session_id, active_tab):
        return ChatBusyNotice(active_tab)

    try:
        uploads = await _validate_chat_uploads(raw_uploads, active_tab)
    except UploadValidationError as exc:
        return _chat_upload_error_response(
            message=str(exc),
            module=active_tab,
            session_id=session_id,
        )

    image_base64_list: list[str] = []
    upload_filenames = [upload.filename for upload in uploads]
    if active_tab == "origin" and uploads:
        try:
            pending_evidence, shared_documents, source_text = (
                await _build_chat_origin_evidence_upload_with_context(uploads)
            )
        except UploadValidationError as exc:
            return _chat_upload_error_response(
                message=str(exc),
                module=active_tab,
                session_id=session_id,
            )
        assistant.ensure_session(session_id).pending_origin_evidence = pending_evidence
        _remember_chat_documents(
            session_id,
            documents=shared_documents,
            source_text=source_text,
        )
        if not content:
            filenames = ", ".join(upload.filename for upload in uploads)
            content = f"Uploaded origin evidence: {filenames}"
    elif active_tab == "valuation" and uploads:
        try:
            pending_documents = await _build_chat_valuation_document_upload(uploads)
        except UploadValidationError as exc:
            return _chat_upload_error_response(
                message=str(exc),
                module=active_tab,
                session_id=session_id,
            )
        assistant.ensure_session(session_id).pending_valuation_documents = pending_documents
        _remember_chat_documents(
            session_id,
            documents=pending_documents.documents,
            source_text=pending_documents.source_text,
        )
        filenames = ", ".join(upload.filename for upload in uploads)
        upload_marker = f"Uploaded valuation documents: {filenames}"
        if content:
            content = f"{content}\n\n{upload_marker}"
        else:
            content = f"Uploaded valuation documents: {filenames}"
    else:
        for upload in uploads:
            if _chat_upload_is_image(upload):
                b64 = base64.b64encode(upload.content).decode("utf-8")
                image_base64_list.append(b64)
            if not content:
                content = f"Uploaded file: {upload.filename}"
        if active_tab == "classification" and uploads:
            _remember_chat_documents(
                session_id,
                documents=[
                    SharedShipmentDocument(
                        filename=upload.filename,
                        document_type="unknown",
                        document_type_label="Uploaded image",
                        role="unknown",
                        source_module="classification",
                        source_type="image",
                    )
                    for upload in uploads
                ],
            )

    if not content:
        content = " "

    user_msg = messages.insert(
        role="user",
        content=content,
        data=_chat_upload_message_data(module=active_tab, filenames=upload_filenames) if upload_filenames else None,
        image_base64=image_base64_list[0] if image_base64_list else None,
        timestamp=datetime.datetime.now().strftime("%H:%M:%S"),
        module=active_tab,
        session_id=session_id,
    )
    user_bubble = ChatMessage(user_msg)

    assistant_placeholder = messages.insert(
        role="assistant",
        content="...",  # Placeholder text
        timestamp=datetime.datetime.now().strftime("%H:%M:%S"),
        module=active_tab,
        session_id=session_id,
    )

    # Return user bubble and a loading state for the assistant
    return user_bubble, ChatLoading(assistant_placeholder["id"], active_tab), SuggestedActionDock(None, oob=True)


@rt("/chat/process/{msg_id}")
async def get(msg_id: int, session):
    active_tab = _validated_chat_tab(session.get("active_tab", "classification"))
    retry_message = "Retry"
    try:
        http_session_id = session.get("session_id") or ""
        # Find the placeholder message
        placeholder_msg = messages.get(msg_id)
        if not placeholder_msg:
            return t("chat.missing_message")

        # Get the user message that created this placeholder, scoped to this session.
        # The placeholder is inserted immediately after its user message, so use the
        # nearest preceding user row instead of process-global state.
        all_msgs = list(get_session_messages(http_session_id or "legacy"))
        user_msg = None
        for m in reversed(all_msgs):
            if m["role"] == "user" and int(m.get("id", 0)) < int(msg_id):
                user_msg = m
                break

        if not user_msg:
            return (
                ChatMessage(
                    {
                        "role": "assistant",
                        "content": t("chat.missing_user_message"),
                    }
                ),
                SuggestedActionDock(None, oob=True),
            )

        session_id = http_session_id
        retry_message = str(user_msg.get("content") or "Retry")

        # Process message via Assistant LLM
        active_tab = (
            placeholder_msg.get("module")
            or user_msg.get("module")
            or session.get("active_tab", "classification")
        )
        active_tab = _validated_chat_tab(active_tab)
        session["active_tab"] = active_tab
        _sync_assistant_trade_direction(
            session_id,
            _validated_trade_direction(session.get("trade_direction")),
        )
        response = await assistant.process_message(
            session_id=session_id,
            message=user_msg["content"],
            image_base64=user_msg.get("image_base64"),
            language=get_lang(),
            active_tab=active_tab,
        )
        assistant_text = response.message
        if response.input_prompt and not response.message:
            assistant_text = response.input_prompt

        # Update the assistant message in DB
        # Serialize AssistantResponse correctly
        resp_data = (
            response.model_dump()
            if hasattr(response, "model_dump")
            else response.dict()
        )
        resp_data = _augment_chat_response_data(resp_data, session_id)
        # Handle non-serializable objects (like Decimal or datetime) if any
        resp_json = json.dumps(resp_data, default=str)

        messages.update({"content": assistant_text, "data": resp_json}, msg_id)
        final_msg = messages.get(msg_id)

        # Return both the final message bubble AND an OOB update for the right panel
        # whenever we have structured data (classification, origin, or valuation).
        final_bubble = ChatMessage(final_msg, show_suggested_actions=True)

        updates = [final_bubble, SuggestedActionDock(None, oob=True)]

        # Swap the right panel to the module that produced the newest structured
        # result, even if the user was viewing another tab when they asked.
        has_new_result = bool(getattr(response, "has_new_result", False))
        effective_tab = active_tab

        if has_new_result:
            if response.valuation:
                effective_tab = "valuation"
            elif response.origin:
                effective_tab = "origin"
            elif response.classification:
                effective_tab = "classification"

        if has_new_result:
            # Refresh the entire results panel to ensure tabs and content are in sync
            from app.pages.chat.fasthtml_routes import ResultsPanelShell

            # Pick the right panel content for the effective tab
            if effective_tab == "valuation":
                panel_content = ValuationState(resp_data, include_header=False)
            elif effective_tab == "origin":
                panel_content = OriginState(resp_data, include_header=False)
            else:
                panel_content = ClassificationState(resp_data, include_header=False)

            results_panel_oob = Div(
                ResultsPanelShell(panel_content, effective_tab),
                # Signal to JS that a fresh result is live (for carryover prompt gating)
                # and sync the hidden active-tab input so subsequent messages are
                # routed to the correct handler.
                Script(
                    NotStr(
                        f"window._vibeClassificationReady = true; var _at = document.getElementById('active-tab'); if(_at) _at.value = '{effective_tab}'; var _ui = document.getElementById('user-input'); if(_ui && window._vibeTabPlaceholders) _ui.placeholder = window._vibeTabPlaceholders['{effective_tab}'] || _ui.placeholder; if(window.vibeUpdateMobileResultsTrigger) window.vibeUpdateMobileResultsTrigger(); if(window.vibeRevealResultsPanel) window.vibeRevealResultsPanel('{effective_tab}');"
                    )
                ),
                id="results-panel",
                cls="vibe-panel vibe-results-panel",
                data_panel_tab=effective_tab,
                data_force_panel="true",
                hx_swap_oob="true",
            )
            updates.append(results_panel_oob)
        elif active_tab == "classification" and response.classification:
            panel_content = ClassificationState(resp_data, include_header=False)
            updates.append(
                Div(
                    _build_panel_inner(panel_content, "classification"),
                    id="results-panel",
                    cls="vibe-panel vibe-results-panel",
                    data_panel_tab="classification",
                    hx_swap_oob="true",
                )
            )
        elif active_tab in {"origin", "valuation"}:
            panel_content = (
                OriginState(resp_data, include_header=False)
                if active_tab == "origin"
                else ValuationState(resp_data, include_header=False)
            )
            updates.append(
                Div(
                    _build_panel_inner(panel_content, active_tab),
                    id="results-panel",
                    cls="vibe-panel vibe-results-panel",
                    data_panel_tab=active_tab,
                    hx_swap_oob="true",
                )
            )

        return tuple(updates)
    except Exception as e:
        error_msg, cid = friendly_error(
            e, extra_context="/chat/process/{msg_id}"
        )
        messages.update(
            {
                "content": error_msg,
                "data": _chat_error_response_data(
                    module=active_tab,
                    retry_message=retry_message,
                ),
            },
            msg_id,
        )
        return (
            ChatMessage(messages.get(msg_id), show_suggested_actions=True),
            SuggestedActionDock(None, oob=True),
            ErrorState(
                error_msg,
                cid,
                module=active_tab,
                retry_message=retry_message,
            ),
        )


@rt("/chat/details/{msg_id}")
async def get(msg_id: int):
    msg = messages.get(msg_id)
    if not msg or not msg.get("data"):
        return "No details found for this message."

    data = json.loads(msg["data"])
    return ClassificationState(data)


@rt("/chat/upload")
async def post(file: UploadFile, session, active_tab: str = ""):
    session_id = session.get("session_id") or ""
    upload_module = _validated_chat_tab(active_tab or session.get("active_tab", "classification"))
    session["active_tab"] = upload_module
    if not file or not file.filename:
        return ""
    if _chat_has_recent_pending_response(session_id, upload_module):
        return ChatBusyNotice(upload_module)

    image_base64 = None
    try:
        uploads = await _validate_chat_uploads([file], upload_module)
        upload = uploads[0]
        if upload_module == "origin":
            pending_evidence, shared_documents, source_text = (
                await _build_chat_origin_evidence_upload_with_context(uploads)
            )
            assistant.ensure_session(session_id).pending_origin_evidence = pending_evidence
            _remember_chat_documents(
                session_id,
                documents=shared_documents,
                source_text=source_text,
            )
            user_text = f"Uploaded origin evidence: {upload.filename}"
        elif upload_module == "valuation":
            pending_documents = await _build_chat_valuation_document_upload(uploads)
            assistant.ensure_session(session_id).pending_valuation_documents = pending_documents
            _remember_chat_documents(
                session_id,
                documents=pending_documents.documents,
                source_text=pending_documents.source_text,
            )
            user_text = f"Uploaded valuation documents: {upload.filename}"
        else:
            if _chat_upload_is_image(upload):
                image_base64 = base64.b64encode(upload.content).decode("utf-8")
            _remember_chat_documents(
                session_id,
                documents=[
                    SharedShipmentDocument(
                        filename=upload.filename,
                        document_type="unknown",
                        document_type_label="Uploaded image",
                        role="unknown",
                        source_module="classification",
                        source_type="image",
                    )
                ],
            )
            user_text = f"Uploaded file: {upload.filename}"
    except UploadValidationError as exc:
        return _chat_upload_error_response(
            message=str(exc),
            module=upload_module,
            session_id=session_id,
        )

    # Create a user message with the file info
    user_msg = messages.insert(
        role="user",
        content=user_text,
        data=_chat_upload_message_data(module=upload_module, filenames=[upload.filename]),
        image_base64=image_base64,
        timestamp=datetime.datetime.now().strftime("%H:%M:%S"),
        module=upload_module,
        session_id=session_id,
    )
    user_bubble = ChatMessage(user_msg)

    # Store a placeholder for the assistant message
    assistant_placeholder = messages.insert(
        role="assistant",
        content="...",
        timestamp=datetime.datetime.now().strftime("%H:%M:%S"),
        module=upload_module,
        session_id=session_id,
    )

    return user_bubble, ChatLoading(assistant_placeholder["id"], upload_module), SuggestedActionDock(None, oob=True)


@rt("/chat/loading")
def get():
    return LoadingState()


# -- Inline Carryover Prompt --
@rt("/chat/carryover-prompt")
def get(tab: str, taric: str, desc: str = "", session=None):
    session_id = (session or {}).get("session_id", "") if session else ""
    shared_documents: list[dict[str, object]] = []
    if tab == "valuation" and session_id:
        assistant_session = assistant.get_session(session_id)
        if assistant_session is not None:
            shared_documents = [
                document.model_dump()
                for document in assistant_session.shared_document_context.documents
            ]
    return CarryoverInlinePrompt(
        tab=tab,
        taric=taric,
        desc=desc,
        documents=shared_documents,
    )


_VALID_MODULES = {"classification", "origin", "valuation"}


@rt("/chat/history")
def get(module: str = "classification", session=None):
    """Return the chat area content for a given module (used by tab-switch JS)."""
    if module not in _VALID_MODULES:
        module = "classification"
    session_id = (session or {}).get("session_id", "") if session else ""
    module_msgs = list(get_session_module_messages(session_id or "legacy", module))
    return (
        ChatHistoryContent(module, session_id=session_id),
        SuggestedActionDockForMessages(module_msgs, oob=True),
    )


@rt("/chat/start-fresh")
async def post(module: str = "classification", session=None):
    """Clear messages for a module and return a fresh chat area (welcome card only)."""
    session_id = (session or {}).get("session_id", "") if session else ""
    if module not in _VALID_MODULES:
        module = "classification"
    safe_delete(messages, session_id or "legacy", ("module = ?", [module]))
    if module == "valuation" and session_id:
        assistant_session = assistant.ensure_session(session_id)
        assistant_session.valuation = None
        assistant_session.invoice_analysis = None
        assistant_session.pending_valuation_documents = None
        assistant_session.shared_document_context = _shared_document_context_without_module(
            assistant_session.shared_document_context,
            "valuation",
        )
        assistant_session.valuation_substage = None
        assistant_session.conversation_context.invoice_value = None
        assistant_session.conversation_context.incoterm = None
        if get_lang() == "bg":
            prompt = (
                "Започваме митническата стойност на чисто. Качете търговската фактура "
                "и документи за транспорт, застраховка, опаковка, assists/инструменти, "
                "роялти или свързани лица, ако са налични."
            )
        else:
            prompt = (
                "Fresh valuation started. Upload the commercial invoice and any freight, "
                "insurance, packing, assists/tooling, royalties, or related-party documents you have."
            )
        messages.insert(
            role="assistant",
            content=prompt,
            timestamp=datetime.datetime.now().strftime("%H:%M:%S"),
            module=module,
            session_id=session_id or "legacy",
        )
    return ChatHistoryContent(module, session_id=session_id), SuggestedActionDock(None, oob=True)


# -- Vibe Chat Tabs --


def _build_panel_inner(tab_content, active_tab="classification"):
    """Build the .vibe-panel-inner structure for HTMX innerHTML swaps."""
    from app.pages.chat.fasthtml_routes import ResultsPanelShell

    return ResultsPanelShell(tab_content, active_tab)


@rt("/chat/tabs/classification")
def get(session=None):
    from app.pages.chat.fasthtml_routes import (
        ClassificationContent,
        ClassificationState,
        get_session_messages,
    )

    session_id = (session or {}).get("session_id", "") if session else ""
    all_msgs = list(get_session_messages(session_id or "legacy"))
    for m in reversed(all_msgs):
        if m.get("data") and m["role"] == "assistant":
            data = json.loads(m["data"])
            if data.get("classification"):
                return _build_panel_inner(
                    ClassificationState(data, include_header=False),
                    "classification",
                )
    return _build_panel_inner(ClassificationContent(include_header=False), "classification")


@rt("/chat/tabs/origin")
def get(session=None):
    from app.pages.chat.fasthtml_routes import OriginState, get_session_messages

    session_id = (session or {}).get("session_id", "") if session else ""
    all_msgs = list(get_session_messages(session_id or "legacy"))

    # Check if we have origin data
    for m in reversed(all_msgs):
        if m.get("data") and m["role"] == "assistant":
            data = json.loads(m["data"])
            if data.get("origin"):
                return _build_panel_inner(OriginState(data, include_header=False), "origin")

    return _build_panel_inner(OriginState({}, include_header=False), "origin")


@rt("/chat/tabs/valuation")
def get(session=None):
    from app.pages.chat.fasthtml_routes import ValuationState, get_session_messages

    session_id = (session or {}).get("session_id", "") if session else ""
    all_msgs = list(get_session_messages(session_id or "legacy"))

    latest_data: dict[str, object] = {}
    for m in reversed(all_msgs):
        if m.get("data") and m["role"] == "assistant":
            data = json.loads(m["data"])
            if data.get("valuation") or data.get("invoice_analysis") or data.get("session_documents"):
                latest_data = data
                return _build_panel_inner(
                    ValuationState(
                        _augment_chat_response_data(latest_data, session_id)
                        if session_id
                        else latest_data,
                        include_header=False,
                    ),
                    "valuation",
                )

    panel_data = _augment_chat_response_data(latest_data, session_id) if session_id else latest_data
    return _build_panel_inner(ValuationState(panel_data, include_header=False), "valuation")


@rt("/chat/export")
def get(session=None):
    """Export audit trail as JSON download."""
    session_id = (session or {}).get("session_id", "") if session else ""
    all_msgs = list(get_session_messages(session_id or "legacy"))

    # Find the latest response with classification data
    resp_data = None
    for m in reversed(all_msgs):
        if m.get("data") and m["role"] == "assistant":
            data = json.loads(m["data"])
            if data.get("classification"):
                resp_data = data
                break

    if not resp_data:
        return PlainTextResponse(
            content=json.dumps({"error": "No classification data to export"}, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="audit_trail.json"'},
        )

    c = resp_data.get("classification", {})
    ecj = resp_data.get("ecj_rulings", [])
    origin = resp_data.get("origin")
    valuation = resp_data.get("valuation")

    import datetime as _dt

    audit = {
        "metadata": {
            "timestamp": _dt.datetime.now().isoformat(),
            "version": "1.0",
            "system": "Customs Assistant (FastHTML)",
        },
        "classification": {
            "decision_id": c.get("decision_id", ""),
            "taric_code": c.get("taric_code", ""),
            "taric_code_formatted": c.get("taric_code_formatted", ""),
            "description": c.get("description", ""),
            "confidence": c.get("confidence", ""),
            "reasoning": c.get("reasoning", ""),
            "alternatives": c.get("alternatives", []),
            "legal_notes_used": c.get("legal_notes_used", []),
        },
        "legal_references": {
            "bti_decisions": c.get("bti_references", []),
            "ecj_rulings": ecj,
        },
        "lineage": {
            "classification": {
                "decision_id": c.get("decision_id", ""),
                "model_provider": c.get("model_provider", ""),
                "model_id": c.get("model_id", ""),
                "prompt_sha": c.get("prompt_sha", ""),
                "context_sha": c.get("context_sha", ""),
                "taric_version": c.get("taric_version", ""),
                "decided_at": c.get("decided_at", ""),
                "correlation_id": c.get("correlation_id", ""),
            },
            "origin": {
                "decision_id": origin.get("decision_id", "") if origin else "",
                "model_provider": origin.get("model_provider", "") if origin else "",
                "model_id": origin.get("model_id", "") if origin else "",
                "prompt_sha": origin.get("prompt_sha", "") if origin else "",
                "taric_version": origin.get("taric_version", "") if origin else "",
                "agreement_version": origin.get("agreement_version", "") if origin else "",
                "decided_at": origin.get("decided_at", "") if origin else "",
                "correlation_id": origin.get("correlation_id", "") if origin else "",
            } if origin else None,
            "valuation": {
                "decision_id": valuation.get("decision_id", "") if valuation else "",
                "model_provider": valuation.get("model_provider", "") if valuation else "",
                "model_id": valuation.get("model_id", "") if valuation else "",
                "prompt_sha": valuation.get("prompt_sha", "") if valuation else "",
                "taric_version": valuation.get("taric_version", "") if valuation else "",
                "decided_at": valuation.get("decided_at", "") if valuation else "",
                "correlation_id": valuation.get("correlation_id", "") if valuation else "",
            } if valuation else None,
        },
    }
    if origin:
        audit["origin"] = origin
    if valuation:
        audit["valuation"] = valuation

    return PlainTextResponse(
        content=json.dumps(audit, indent=2, default=str, ensure_ascii=False),
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="customs_audit_trail.json"'
        },
    )


@rt("/batch")
async def get_batch(session):
    """Serve the agentic 4-screen packet flow as the batch entry point."""

    return render_flow_entry_page(session)


def _batch_row_value(row: object, key: str, default: object = None) -> object:
    """Read a value from FastLite row-like objects.

    Args:
        row: Batch file row or mapping-like test double.
        key: Column name.
        default: Value returned when the column is absent.

    Returns:
        Column value or the provided default.
    """

    getter = getattr(row, "get", None)
    if callable(getter):
        return getter(key, default)
    return getattr(row, key, default)


def _batch_upload_key(filename: str, checksum_sha256: str) -> tuple[str, str] | None:
    """Return a stable duplicate-detection key for an uploaded file.

    Args:
        filename: Uploaded file name after browser or validation handling.
        checksum_sha256: SHA-256 checksum of the uploaded bytes.

    Returns:
        Normalized filename/checksum tuple, or None when either value is empty.
    """

    normalized_filename = filename.strip().casefold()
    normalized_checksum = checksum_sha256.strip().lower()
    if not normalized_filename or not normalized_checksum:
        return None
    return normalized_filename, normalized_checksum


def _content_checksum(content: object) -> str:
    """Return a SHA-256 checksum for byte-like content when available.

    Args:
        content: Stored file content from FastLite or a test double.

    Returns:
        SHA-256 hex digest, or an empty string when the content is not byte-like.
    """

    if isinstance(content, bytes):
        return hashlib.sha256(content).hexdigest()
    if isinstance(content, bytearray):
        return hashlib.sha256(bytes(content)).hexdigest()
    if isinstance(content, memoryview):
        return hashlib.sha256(content.tobytes()).hexdigest()
    return ""


def _batch_upload_keys(rows: list[object]) -> set[tuple[str, str]]:
    """Build duplicate-detection keys for existing session uploads.

    Args:
        rows: Existing batch-file rows scoped to the current session.

    Returns:
        Set of normalized filename/checksum identities.
    """

    keys: set[tuple[str, str]] = set()
    for row in rows:
        filename = str(_batch_row_value(row, "filename", "") or "")
        checksum = str(_batch_row_value(row, "checksum_sha256", "") or "")
        if not checksum:
            checksum = _content_checksum(_batch_row_value(row, "content", b""))
        key = _batch_upload_key(filename, checksum)
        if key is not None:
            keys.add(key)
    return keys


def _batch_row_id(row: object) -> int | None:
    """Return a batch row ID when it can be parsed.

    Args:
        row: Batch file row.

    Returns:
        Integer row ID, or None for malformed rows.
    """

    try:
        return int(_batch_row_value(row, "id"))
    except (TypeError, ValueError):
        return None


def _get_session_batch_file(session_id: str, file_id: int) -> object | None:
    """Return a batch file only when it belongs to the active session.

    Args:
        session_id: Current session identifier.
        file_id: Requested batch file ID.

    Returns:
        Matching session-scoped row, or None.
    """

    for row in get_session_batch_files(session_id):
        if _batch_row_id(row) == file_id:
            return row
    return None


def _set_primary_batch_file(session_id: str, file_id: int) -> bool:
    """Set a primary file after verifying it belongs to the active session.

    Args:
        session_id: Current session identifier.
        file_id: Batch file ID requested by the UI.

    Returns:
        True when the target file was found and updated.
    """

    scoped_primary = getattr(batch_files, "set_primary_for_owner", None)
    if callable(scoped_primary):
        return bool(scoped_primary(session_id, file_id))
    existing = list(get_session_batch_files(session_id))
    if not any(_batch_row_id(row) == file_id for row in existing):
        return False
    for row in existing:
        row_id = _batch_row_id(row)
        if row_id is not None:
            batch_files.update({"is_primary": False}, row_id)
    batch_files.update({"is_primary": True}, file_id)
    return True


def _batch_file_content(row: object) -> bytes:
    """Return uploaded file bytes from a batch file row.

    Args:
        row: Batch file row.

    Returns:
        Uploaded bytes, or an empty payload if storage is malformed.
    """

    content = _batch_row_value(row, "content", b"")
    if isinstance(content, bytes):
        return content
    if isinstance(content, memoryview):
        return content.tobytes()
    return b""


def _batch_file_mime_type(row: object) -> str:
    """Return the safest available MIME type for a batch file row.

    Args:
        row: Batch file row.

    Returns:
        Stored MIME type or a conservative fallback.
    """

    stored = str(_batch_row_value(row, "mime_type", "") or "")
    if stored:
        return stored
    filename = str(_batch_row_value(row, "filename", "") or "").lower()
    if filename.endswith(".pdf"):
        return "application/pdf"
    if filename.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if filename.endswith(".webp"):
        return "image/webp"
    if filename.endswith(".gif"):
        return "image/gif"
    if filename.endswith(".png"):
        return "image/png"
    return "application/octet-stream"


def _batch_file_extension(row: object) -> str:
    """Return the lower-case uploaded file extension without the dot."""

    filename = str(_batch_row_value(row, "filename", "") or "")
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def _batch_file_is_ocr_supported(row: object) -> bool:
    """Return whether the upload can be sent through the OCR path."""

    return _batch_file_extension(row) in {"pdf", "png", "jpg", "jpeg"}


def _explicit_primary_batch_file(files: list[object]) -> object | None:
    """Return the reviewer-selected primary upload without inference or fallback."""

    return next(
        (
            row
            for row in files
            if bool(_batch_row_value(row, "is_primary", False))
        ),
        None,
    )


def _ordered_ocr_batch_files(files: list[object]) -> list[object]:
    """Return OCR-supported files with the primary document first.

    Args:
        files: Uploaded batch file rows.

    Returns:
        OCR-supported rows ordered for review preloading.
    """

    supported_files = [row for row in files if _batch_file_is_ocr_supported(row)]
    primary_file = next(
        (row for row in supported_files if bool(_batch_row_value(row, "is_primary", False))),
        None,
    )
    if primary_file is None:
        return supported_files
    return [primary_file, *[row for row in supported_files if row is not primary_file]]


def _ocr_completed_file_ids(files: list[object]) -> set[int]:
    """Return OCR-supported file IDs that already have cached OCR text.

    Args:
        files: OCR-supported batch file rows.

    Returns:
        File IDs completed for the current OCR preload queue.
    """

    completed_ids: set[int] = set()
    for row in files:
        file_id = _batch_row_id(row)
        state = _ocr_execution_state.get(file_id or -1)
        if file_id is not None and (
            state is not None and state.status == OcrExecutionStatus.COMPLETED
        ):
            completed_ids.add(file_id)
        elif file_id is not None and file_id in _ocr_verified_file_ids and state is None:
            completed_ids.add(file_id)
    return completed_ids


def _next_ocr_batch_file(files: list[object]) -> object | None:
    """Return the next OCR-supported row that still needs OCR text.

    Args:
        files: OCR-supported batch file rows in processing order.

    Returns:
        The first pending row, or None when all rows are cached.
    """

    completed_ids = _ocr_completed_file_ids(files)
    for row in files:
        file_id = _batch_row_id(row)
        if file_id is not None and file_id not in completed_ids:
            return row
    return None


def _ocr_loading_container_for_files(files: list[object]) -> object:
    """Render the OCR progress card for the current cache state.

    Args:
        files: Uploaded batch file rows.

    Returns:
        FastHTML OCR loading fragment.
    """

    ordered_files = _ordered_ocr_batch_files(files)
    next_file = _next_ocr_batch_file(ordered_files)
    return OcrLoadingContainer(
        files=ordered_files,
        completed_file_ids=_ocr_completed_file_ids(ordered_files),
        current_file_id=_batch_row_id(next_file) if next_file is not None else None,
        execution_states={
            file_id: state
            for row in ordered_files
            if (file_id := _batch_row_id(row)) is not None
            and (state := _ocr_execution_state.get(file_id)) is not None
        },
    )


def _cache_ocr_failure_text(row: object, session_id: str, exc: Exception) -> str:
    """Store a reviewable fallback text when OCR fails for one document.

    Args:
        row: Batch file row being processed.
        session_id: Current session identifier.
        exc: Exception raised by OCR or document triage.

    Returns:
        User-facing fallback text stored separately from successful OCR.
    """

    user_msg, _ = friendly_error(exc, extra_context="/batch/ocr/run")
    fallback_text = f"{user_msg}\n\n{t('ocr.manual_review_fallback')}"
    file_id = _batch_row_id(row)
    if file_id is not None:
        _ocr_failure_text_cache[file_id] = fallback_text
        _session_file_map[file_id] = session_id
    return fallback_text


def _record_ocr_execution_state(state: OcrFileExecutionState) -> None:
    """Persist one PII-safe OCR state transition and advance its session cursor."""

    _ocr_execution_state[state.file_id] = state.model_copy(deep=True)
    session_id = _session_file_map.get(state.file_id)
    if session_id:
        _ocr_event_sequence[session_id] = _ocr_event_sequence.get(session_id, 0) + 1


def _ocr_queue_for_running_loop() -> BoundedOcrQueue:
    """Return the bounded OCR queue owned by the current event loop."""

    loop = asyncio.get_running_loop()
    queue = _ocr_queues.get(loop)
    if queue is not None:
        return queue
    settings = get_settings()
    queue = BoundedOcrQueue(
        max_concurrency=settings.ocr_queue_max_concurrency,
        max_queue_depth=settings.ocr_queue_max_depth,
        timeout_seconds=settings.ocr_file_timeout_seconds,
        max_attempts=settings.ocr_file_retry_attempts,
        retry_backoff_seconds=settings.ocr_file_retry_backoff_seconds,
        state_callback=_record_ocr_execution_state,
    )
    _ocr_queues[loop] = queue
    return queue


def _finalize_ocr_batch_file_task(
    file_id: int,
    row: object,
    session_id: str,
    task: asyncio.Future[str],
) -> None:
    """Finalize an asynchronous OCR preload task.

    Args:
        file_id: Uploaded batch file identifier.
        row: Batch file row associated with the task.
        session_id: Current session identifier.
        task: Completed OCR task.

    Returns:
        None.
    """

    if _ocr_task_cache.get(file_id) is task:
        _ocr_task_cache.pop(file_id, None)
    try:
        text_data = task.result()
    except asyncio.CancelledError:
        logger.info("Document OCR preloading cancelled for file_id=%s", file_id)
        return
    except Exception as exc:
        logger.warning(
            "Document OCR preloading failed; error_type=%s",
            exc.__class__.__name__,
        )
        _cache_ocr_failure_text(row, session_id, exc)
        return
    state = _ocr_execution_state.get(file_id)
    if state is not None and state.status in {
        OcrExecutionStatus.FAILED,
        OcrExecutionStatus.TIMED_OUT,
    }:
        _cache_ocr_failure_text(
            row,
            session_id,
            RuntimeError("OCR verification requires manual review."),
        )
        return
    if text_data and file_id not in _ocr_cache:
        _ocr_cache[file_id] = text_data
        _session_file_map[file_id] = session_id


def _start_ocr_batch_file_task(
    row: object,
    session_id: str,
) -> asyncio.Future[str] | None:
    """Start OCR for one batch file without blocking the polling request.

    Args:
        row: Batch file row to preload.
        session_id: Current session identifier.

    Returns:
        Existing or newly started OCR task, or None when OCR is already cached.

    Raises:
        ValueError: If the row has no valid batch file id.
    """

    file_id = _batch_row_id(row)
    if file_id is None:
        raise ValueError("Batch file row has no valid id.")
    _ocr_cancelled_file_ids.discard(file_id)
    if file_id in _ocr_verified_file_ids:
        _record_ocr_execution_state(
            OcrFileExecutionState(
                file_id=file_id,
                status=OcrExecutionStatus.COMPLETED,
                attempts=0,
                max_attempts=get_settings().ocr_file_retry_attempts,
                cache_hit=True,
            )
        )
        return None
    existing_task = _ocr_task_cache.get(file_id)
    if existing_task is not None and not existing_task.done():
        return existing_task
    _session_file_map[file_id] = session_id
    queue = _ocr_queue_for_running_loop()
    queue.reset(file_id)
    submitted = queue.submit_many(
        [
            OcrQueueRequest(
                file_id=file_id,
                operation=lambda: _ocr_and_triage_batch_file(row, session_id),
            )
        ]
    )
    future = submitted[file_id]
    _ocr_task_cache[file_id] = future
    future.add_done_callback(
        lambda completed_task: _finalize_ocr_batch_file_task(
            file_id,
            row,
            session_id,
            completed_task,
        )
    )
    return future


def _start_ocr_batch_tasks(
    files: list[object],
    session_id: str,
    *,
    retry_failed: bool = False,
) -> dict[int, asyncio.Future[str]]:
    """Submit all supported packet files through one bounded, coalescing queue."""

    queue = _ocr_queue_for_running_loop()
    requests: list[OcrQueueRequest] = []
    rows_by_id: dict[int, object] = {}
    for row in _ordered_ocr_batch_files(files):
        file_id = _batch_row_id(row)
        if file_id is None:
            continue
        _ocr_cancelled_file_ids.discard(file_id)
        _session_file_map[file_id] = session_id
        state = _ocr_execution_state.get(file_id)
        if state is not None and state.status in {
            OcrExecutionStatus.FAILED,
            OcrExecutionStatus.TIMED_OUT,
        }:
            if not retry_failed:
                continue
            queue.reset(file_id)
            _ocr_failure_text_cache.pop(file_id, None)
            _ocr_verified_file_ids.discard(file_id)
        elif state is not None:
            continue
        if file_id in _ocr_verified_file_ids:
            _record_ocr_execution_state(
                OcrFileExecutionState(
                    file_id=file_id,
                    status=OcrExecutionStatus.COMPLETED,
                    attempts=0,
                    max_attempts=get_settings().ocr_file_retry_attempts,
                    cache_hit=True,
                )
            )
            continue
        queue.reset(file_id)
        rows_by_id[file_id] = row
        requests.append(
            OcrQueueRequest(
                file_id=file_id,
                operation=lambda source=row: _ocr_and_triage_batch_file(
                    source,
                    session_id,
                ),
            )
        )
    submitted = queue.submit_many(requests)
    for file_id, future in submitted.items():
        row = rows_by_id[file_id]
        _ocr_task_cache[file_id] = future
        future.add_done_callback(
            lambda completed, fid=file_id, source=row: _finalize_ocr_batch_file_task(
                fid,
                source,
                session_id,
                completed,
            )
        )
    return submitted


def _ocr_packet_is_terminal(files: list[object]) -> bool:
    """Return whether every supported file reached a terminal OCR state."""

    file_ids = [
        file_id
        for row in _ordered_ocr_batch_files(files)
        if (file_id := _batch_row_id(row)) is not None
    ]
    return bool(file_ids) and all(
        (state := _ocr_execution_state.get(file_id)) is not None
        and state.status
        in {
            OcrExecutionStatus.COMPLETED,
            OcrExecutionStatus.FAILED,
            OcrExecutionStatus.TIMED_OUT,
        }
        for file_id in file_ids
    )


def _emit_broker_event(event: BrokerWorkflowEvent) -> None:
    """Emit broker workflow analytics without interrupting the UI path.

    Args:
        event: PII-safe analytics event.

    Returns:
        None.
    """

    try:
        emit_broker_workflow_event(event)
    except Exception as exc:
        log_safe_event(logger, logging.WARNING, "app.broker_analytics_event_failed", error=exc)


def _batch_document_type(row: object) -> str:
    """Return a PII-safe document type label for an uploaded file.

    Args:
        row: Batch file row.

    Returns:
        Normalized document type label.
    """

    source_type = str(_batch_row_value(row, "source_type", "") or "").strip()
    if source_type:
        return source_type
    mime_type = _batch_file_mime_type(row).split("/", 1)[-1]
    extension = _batch_file_extension(row)
    return extension or mime_type or "unknown"


def _batch_document_types(rows: list[object]) -> tuple[str, ...]:
    """Return normalized document type labels for uploaded files.

    Args:
        rows: Batch file rows.

    Returns:
        Deduplicated document type labels.
    """

    values: list[str] = []
    for row in rows:
        value = _batch_document_type(row).strip().lower().replace(" ", "_")
        if value and value not in values:
            values.append(value)
    return tuple(values)


def _emit_upload_analytics(
    *,
    session_id: str,
    files: list[object],
    upload_count: int,
    job_id: str | None = None,
) -> None:
    """Emit upload count and document-type events for broker discovery.

    Args:
        session_id: Current session identifier.
        files: Current uploaded file rows.
        upload_count: Number of files added or processed.
        job_id: Optional batch job identifier.

    Returns:
        None.
    """

    if upload_count <= 0:
        return
    document_types = _batch_document_types(files)
    _emit_broker_event(
        build_broker_workflow_event(
            event_name=BrokerWorkflowEventName.UPLOAD_COMPLETED,
            job_id=job_id,
            session_id=session_id,
            upload_count=upload_count,
            document_types=document_types,
        )
    )
    if document_types:
        _emit_broker_event(
            build_broker_workflow_event(
                event_name=BrokerWorkflowEventName.DOCUMENT_TYPES_DETECTED,
                job_id=job_id,
                session_id=session_id,
                upload_count=len(files),
                document_types=document_types,
            )
        )


def _missing_fields_for_item(item: ProcessedLineItem) -> list[str]:
    """Return PII-safe missing field keys for a processed batch item.

    Args:
        item: Batch line item.

    Returns:
        Missing field keys only, never values.
    """

    missing: list[str] = []
    if not item.description:
        missing.append("goods.description")
    if not item.taric_code:
        missing.append("classification.taric_code")
    if item.missing_classification_confirmation():
        missing.append("classification.confirmation")
    if item.origin_country is None:
        missing.append("origin.country")
    if item.invoice_value is None:
        missing.append("valuation.invoice_value")
    if item.customs_value is None:
        missing.append("valuation.customs_value")
    missing.extend(f"regulatory.{field.value}" for field in item.missing_regulatory_review_fields())
    return missing


def _missing_fields_for_job(job: BatchJob) -> tuple[str, ...]:
    """Return deduplicated missing declaration/review fields for a job.

    Args:
        job: Batch job to inspect.

    Returns:
        Missing field keys for analytics.
    """

    values: list[str] = []
    for item in job.items:
        values.extend(_missing_fields_for_item(item))
    for profile in _compliance_profiles_for_job(job):
        if profile.procedure_code is None or not profile.procedure_code.confirmed:
            values.append("procedure.code")
        values.extend(
            f"screening.{screening.area.value}"
            for screening in profile.screenings
            if screening.blocks_filing
        )
        values.extend(
            f"document_code.{code.code.lower()}"
            for code in profile.document_codes
            if code.required and not code.confirmed
        )
        values.extend(
            f"box44.{entry.code.lower()}"
            for entry in profile.additional_information
            if entry.required and not entry.confirmed
        )
        if profile.vat_excise.blocks_filing:
            values.append("vat_excise.review")
    return tuple(dict.fromkeys(values))


def _emit_first_draft_analytics(job: BatchJob, session_id: str | None) -> None:
    """Emit first-draft timing and missing-field analytics.

    Args:
        job: Batch job reaching the review surface.
        session_id: Current session identifier.

    Returns:
        None.
    """

    uploaded_at = job.upload_timestamp
    now = datetime.datetime.now(uploaded_at.tzinfo) if uploaded_at.tzinfo else datetime.datetime.now()
    elapsed_seconds = max((now - uploaded_at).total_seconds(), 0.0)
    _emit_broker_event(
        build_broker_workflow_event(
            event_name=BrokerWorkflowEventName.FIRST_DRAFT_READY,
            job_id=job.job_id,
            session_id=session_id,
            time_to_first_draft_seconds=elapsed_seconds,
            metadata={"item_count": len(job.items), "job_status": job.status.value},
        )
    )
    _emit_packet_summary_analytics(job, session_id, elapsed_seconds)
    missing_fields = _missing_fields_for_job(job)
    if missing_fields:
        _emit_broker_event(
            build_broker_workflow_event(
                event_name=BrokerWorkflowEventName.MISSING_FIELD_OBSERVED,
                job_id=job.job_id,
                session_id=session_id,
                missing_fields=missing_fields,
            )
        )


def _emit_packet_summary_analytics(
    job: BatchJob,
    session_id: str | None,
    elapsed_seconds: float,
) -> None:
    """Emit scalar packet-review summary analytics for broker workflows."""

    if job.packet_review_queue is None and job.packet_review_summary is None:
        return
    queue = job.packet_review_queue
    summary = job.packet_review_summary
    issue_count = (
        len(queue.items) if queue is not None else getattr(summary, "issue_count", 0)
    )
    blocking_count = (
        queue.blocking_count
        if queue is not None
        else getattr(summary, "blocking_issue_count", 0)
    )
    review_count = (
        queue.review_required_count
        if queue is not None
        else getattr(summary, "review_issue_count", 0)
    )
    document_count = (
        len(job.document_bundle.documents) if job.document_bundle is not None else 0
    )
    _emit_broker_event(
        build_broker_packet_summary_ready_event(
            job_id=job.job_id,
            session_id=session_id,
            packet_status=_broker_packet_status(job),
            document_count=document_count,
            issue_count=issue_count,
            blocking_issue_count=blocking_count,
            review_issue_count=review_count,
            normalized_line_count=(
                len(job.normalized_declaration_lines) or len(job.items)
            ),
            line_group_count=len(job.declaration_line_groups),
            time_to_summary_seconds=elapsed_seconds,
            metadata=_broker_packet_summary_metadata(job),
        )
    )


def _broker_packet_summary_metadata(job: BatchJob) -> dict[str, object]:
    """Return safe scalar packet-summary metadata for broker analytics."""

    metadata: dict[str, object] = {}
    metadata.update(document_packet_metadata(job.document_bundle))
    metadata.update(validation_report_metadata(job.document_validation_report))
    return metadata


def _broker_packet_status(job: BatchJob) -> str:
    """Return the broker analytics packet status vocabulary for a job."""

    if job.packet_readiness is not None:
        status = job.packet_readiness.status.value
    elif job.packet_review_summary is not None:
        status = job.packet_review_summary.status.value
    else:
        return "not_checked"
    if status in {"blocked", "needs_review"}:
        return status
    if status in {"ready", "ready_for_declaration", "approved", "exported"}:
        return "ready"
    return "not_checked"


def _emit_manual_correction_analytics(
    *,
    job_id: str,
    fields: tuple[str, ...],
    session_id: str | None = None,
) -> None:
    """Emit a manual correction event for broker workflow discovery.

    Args:
        job_id: Batch job identifier.
        fields: PII-safe corrected field keys.
        session_id: Optional session identifier.

    Returns:
        None.
    """

    _emit_broker_event(
        build_broker_workflow_event(
            event_name=BrokerWorkflowEventName.MANUAL_CORRECTION,
            job_id=job_id,
            session_id=session_id,
            manual_correction_fields=fields,
        )
    )


def _session_id_from_mapping(session: object | None) -> str | None:
    """Return a session ID from a FastHTML session mapping.

    Args:
        session: Optional session mapping.

    Returns:
        Session identifier when available.
    """

    getter = getattr(session, "get", None)
    if callable(getter):
        value = getter("session_id")
        return str(value) if value else None
    return None


def _authorized_batch_job(job_id: str, session: object | None) -> BatchJob | None:
    """Return a job only inside the current signed session scope."""
    owner_id = _session_id_from_mapping(session)
    if not owner_id:
        return None
    return batch_processor.get_job(job_id, owner_id=owner_id, tenant_id="default")


def _initialize_completed_pre_snapshot_packet_review(job: BatchJob) -> bool:
    """Create an immutable snapshot for a fully reviewed pre-snapshot job.

    Initial validation can stop a packet before its review snapshot is created.
    Queue actions retain the human-correction audit. This recovery occurs only
    after the reviewer explicitly requests final approval and no visible review
    actions remain.
    """

    ledger = job.packet_snapshot_ledger
    if ledger is not None and ledger.snapshots:
        return True
    if job.document_bundle is None or packet_review_has_unresolved_actions(job):
        return False
    ledger, command_log = initialize_packet_review_state(
        packet_id=job.job_id,
        owner_id=job.owner_id,
        bundle=job.document_bundle,
        validation_report=job.document_validation_report,
        actor_id="pre-snapshot-review-recovery",
    )
    job.packet_snapshot_ledger = ledger
    job.packet_review_command_log = command_log
    return True


def _packet_review_fallback_document_file_id(job: BatchJob) -> int | None:
    """Return the primary linked OCR source when no packet snapshot exists."""

    linked_file_ids = batch_files.file_ids_for_job(
        job.job_id,
        owner_id=job.owner_id,
        tenant_id=job.tenant_id,
    )
    if linked_file_ids:
        linked = set(linked_file_ids)
        files = [
            row
            for row in get_session_batch_files(job.owner_id)
            if _batch_row_id(row) in linked
        ]
        ordered_files = _ordered_ocr_batch_files(files)
        if ordered_files:
            return _batch_row_id(ordered_files[0])

    bundle = job.document_bundle
    if bundle is None:
        return None
    source_documents = [
        document
        for document in bundle.documents
        if document.source_file_id is not None
    ]
    if not source_documents:
        return None
    primary = next(
        (
            document
            for document in source_documents
            if getattr(document.role, "value", document.role)
            == "primary_goods_invoice"
        ),
        source_documents[0],
    )
    return int(primary.source_file_id)


def _save_authorized_batch_job(job: BatchJob) -> None:
    """Persist a route mutation through the processor's authoritative store."""

    save = getattr(batch_processor, "save_authorized_job", None)
    if callable(save):
        save(job)
    else:
        batch_processor.jobs[job.job_id] = job


def _save_authorized_batch_item(job: BatchJob, *, item_index: int) -> None:
    """Persist one authorized item without replacing concurrent packet audit state."""

    save = getattr(batch_processor, "save_authorized_item", None)
    if callable(save):
        save(job, item_index=item_index)
    else:
        _save_authorized_batch_job(job)


def _domain_confirmation_state(job: BatchJob, *, item_index: int):
    """Return current confirmation controls for one authorized batch line."""

    if item_index < 0 or item_index >= len(job.items):
        return None
    line_id = str(job.items[item_index].line_id or "")
    return (
        build_domain_confirmation_panel_state(job, line_id=line_id)
        if line_id
        else None
    )


def _is_no_normalized_lines_batch_error(job: BatchJob) -> bool:
    """Return whether a failed batch is the known no-declarable-lines state.

    Args:
        job: Batch job returned by the processor.

    Returns:
        True when the hardened document-bundle path completed without any
        normalizable declaration rows, requiring OCR/document review.
    """

    return _job_has_canonical_no_declarable_goods_issue(job)


async def _triage_ocr_text_for_file(
    row: object,
    text_data: str,
    per_page_texts: list[str] | None,
    session_id: str,
    retention_guard: Callable[[], bool] | None = None,
) -> None:
    """Populate document triage cache for OCR text.

    Args:
        row: Batch file row.
        text_data: Full OCR text.
        per_page_texts: OCR text split per page when available.
        session_id: Current session identifier.
    """

    file_id = _batch_row_id(row)
    if file_id is None or not text_data.strip():
        return
    filename = str(_batch_row_value(row, "filename", "") or "")
    page_texts = per_page_texts or [text_data]
    try:
        triage_result = await DocumentTriageClassifier().classify_pages(
            page_texts,
            filename=filename,
            source_type="mistral_ocr",
            language=get_lang(),
        )
        if retention_guard is not None:
            with _confirmed_finalization_lock:
                if not retention_guard():
                    raise _PacketFinalizationStopped
                _triage_cache[file_id] = triage_result
                _session_file_map[file_id] = session_id
        else:
            _triage_cache[file_id] = triage_result
            _session_file_map[file_id] = session_id
    except _PacketFinalizationStopped:
        raise
    except Exception as exc:
        log_safe_event(logger, logging.WARNING, "app.document_triage_failed", error=exc)
        failed_result = failed_document_triage_result(
            filename=filename,
            page_count=len(page_texts),
        )
        if retention_guard is not None:
            with _confirmed_finalization_lock:
                if not retention_guard():
                    raise _PacketFinalizationStopped
                _triage_cache[file_id] = failed_result
                _session_file_map[file_id] = session_id
        else:
            _triage_cache[file_id] = failed_result
            _session_file_map[file_id] = session_id


_FinalizationResult = TypeVar("_FinalizationResult")


class _PacketFinalizationStopped(RuntimeError):
    """Signal that a finalization stage already recorded a reviewable blocker."""


class _ReviewedGoodsPrimaryBindingError(ValueError):
    """Signal that reviewed goods cannot bind to one explicit primary segment."""


def _confirmed_packet_hash(
    files: list[object],
    form: Mapping[str, object],
    ocr_text: str,
) -> str:
    """Return a stable hash of packet content and reviewer-owned state."""

    digest = hashlib.sha256()
    for row in sorted(files, key=lambda value: _batch_row_id(value) or -1):
        file_id = _batch_row_id(row)
        digest.update(str(file_id or "").encode("utf-8"))
        digest.update(str(_batch_row_value(row, "filename", "")).encode("utf-8"))
        digest.update(b"1" if bool(_batch_row_value(row, "is_primary", False)) else b"0")
        digest.update(hashlib.sha256(_batch_file_content(row)).digest())
        digest.update(
            str(_batch_row_value(row, "review_state_json", "")).encode("utf-8")
        )
    for key in sorted(str(item) for item in form.keys()):
        digest.update(key.encode("utf-8"))
        digest.update(str(form.get(key, "")).encode("utf-8"))
    digest.update(ocr_text.encode("utf-8"))
    return digest.hexdigest()


def _confirmed_intake_idempotency_key(
    *,
    packet_input_hash: str,
    origin_config: Mapping[str, object],
    regulatory_context: TaricRegulatoryContext,
) -> str:
    """Return a stable confirmation key including workflow/legal settings."""

    digest = hashlib.sha256(packet_input_hash.encode("ascii"))
    digest.update(
        json.dumps(
            dict(origin_config), sort_keys=True, separators=(",", ":"), default=str
        ).encode("utf-8")
    )
    digest.update(regulatory_context.model_dump_json().encode("utf-8"))
    return digest.hexdigest()


def _confirmed_packet_cache_key(
    request: _ConfirmedBatchFinalizationRequest,
) -> str:
    """Return an owner-scoped key for in-memory finalized packet artifacts."""

    digest = hashlib.sha256(request.session_id.encode("utf-8"))
    digest.update(request.packet_input_hash.encode("ascii"))
    return digest.hexdigest()


async def _run_packet_finalization_stage(
    request: _ConfirmedBatchFinalizationRequest,
    *,
    stage: PacketFinalizationStage,
    percent: int,
    safe_message: str,
    operation: Callable[[], Awaitable[_FinalizationResult]],
    document_bundle: DocumentBundle | None = None,
    validation_report: DocumentValidationReport | None = None,
) -> _FinalizationResult:
    """Run one timed finalization operation and persist reviewable failure state."""

    cancellation = _confirmed_finalization_cancellations.get(request.job_id)
    if (
        request.retention_epoch != _retention_epoch_by_job.get(request.job_id, 0)
        or (cancellation is not None and cancellation.is_set())
    ):
        raise _PacketFinalizationStopped
    batch_processor.update_packet_finalization(
        request.job_id,
        stage=stage,
        percent=percent,
        safe_message=safe_message,
    )
    try:
        result = await asyncio.wait_for(
            operation(), timeout=_BATCH_FINALIZATION_STAGE_TIMEOUT_SECONDS
        )
        if (
            request.retention_epoch != _retention_epoch_by_job.get(request.job_id, 0)
            or (cancellation is not None and cancellation.is_set())
        ):
            raise _PacketFinalizationStopped
        return result
    except _PacketFinalizationStopped:
        raise
    except TimeoutError:
        batch_processor.mark_packet_finalization_blocked(
            request.job_id,
            stage=stage,
            status=PacketFinalizationStatus.TIMED_OUT,
            safe_message=(
                f"Packet {stage.value.replace('_', ' ')} timed out. "
                "Review the packet and retry."
            ),
            document_bundle=document_bundle,
            validation_report=validation_report,
        )
        raise _PacketFinalizationStopped from None
    except _ReviewedGoodsPrimaryBindingError:
        safe_message = (
            "Reviewer-confirmed goods could not be linked. Mark exactly one "
            "commercial invoice segment as primary, then retry."
        )
        batch_processor.mark_packet_finalization_blocked(
            request.job_id,
            stage=stage,
            status=PacketFinalizationStatus.FAILED,
            safe_message=safe_message,
            document_bundle=document_bundle,
            validation_report=validation_report,
        )
        raise _PacketFinalizationStopped from None
    except Exception as exc:
        log_safe_event(
            logger,
            logging.WARNING,
            f"batch.packet_finalization.failed.{stage.value}",
            error=exc,
        )
        batch_processor.mark_packet_finalization_blocked(
            request.job_id,
            stage=stage,
            status=PacketFinalizationStatus.FAILED,
            safe_message=(
                f"Packet {stage.value.replace('_', ' ')} could not be completed. "
                "Review the packet and retry."
            ),
            document_bundle=document_bundle,
            validation_report=validation_report,
        )
        raise _PacketFinalizationStopped from None


async def _triage_confirmed_packet(
    request: _ConfirmedBatchFinalizationRequest,
) -> None:
    """Populate document triage for all OCR-confirmed packet files."""

    active_file_id = _active_document_id_from_form(request.form)
    for row in request.files:
        file_id = _batch_row_id(row)
        if file_id is None:
            continue
        text_for_file = _resolved_ocr_text_for_file(
            file_id,
            active_file_id=active_file_id,
            active_ocr_text=request.ocr_text,
            ocr_cache=_ocr_cache,
        )
        if text_for_file:
            await _triage_ocr_text_for_file(
                row,
                text_for_file,
                _ocr_page_text_cache.get(file_id),
                request.session_id,
                retention_guard=lambda: request.retention_epoch
                == _retention_epoch_by_job.get(request.job_id, 0)
                and not (
                    (
                        cancellation := _confirmed_finalization_cancellations.get(
                            request.job_id
                        )
                    )
                    and cancellation.is_set()
                ),
            )


async def _start_finalized_packet_pipeline(
    job_id: str, invoice: UploadedInvoice
) -> bool:
    """Start the already-reserved decision pipeline without another request wait."""

    return batch_processor.start_reserved_job(job_id, invoice)


def _flow_file_type_override(
    file_id: int | None,
    *,
    primary_file_id: int | None,
    file_type_overrides: Mapping[int, str],
    file_record: object | None = None,
) -> DocumentType | None:
    """Return the first-pass extraction type for one uploaded file.

    Reviewer-confirmed Scan types win. Otherwise the primary goods file still
    extracts as a commercial invoice.
    """

    if file_id is not None:
        overlay = str(file_type_overrides.get(file_id) or "").strip()
        if overlay:
            parsed = _document_type_from_review_value(overlay)
            if parsed is not None:
                return _flow_effective_document_type_for_file(file_record, parsed)
    if file_id is not None and file_id == primary_file_id:
        return DocumentType.COMMERCIAL_INVOICE
    return None


async def _enrich_finalized_shipment_bundle(
    request: _ConfirmedBatchFinalizationRequest,
    *,
    active_file_id: int | None,
    shipment_bundle: DocumentBundle,
) -> DocumentBundle:
    """Run schema extraction against every uploaded file in the packet."""

    files = list(request.files)
    agent = DocumentObjectExtractionAgent()
    resolved_primary_file = _resolved_primary_batch_file(files, shipment_bundle)
    primary_file_id = (
        _batch_row_id(resolved_primary_file) if resolved_primary_file is not None else None
    )
    user_primary_filename = next(
        (
            str(_batch_row_value(row, "filename", "") or "")
            for row in files
            if bool(_batch_row_value(row, "is_primary", False))
        ),
        "",
    )
    enriched = shipment_bundle.model_copy(deep=True)
    _publish_scan_fact_preview(request.job_id, enriched)
    seen_run_ids = {trace.run_id for trace in enriched.extraction_run_traces}
    locked_file_type_ids = set(request.locked_file_type_ids)
    for file_record in files:
        file_id = _batch_row_id(file_record)
        filename = str(_batch_row_value(file_record, "filename", "") or "")
        if not filename:
            continue
        cached = _document_bundle_cache.get(file_id) if file_id is not None else None
        if cached is not None:
            for trace in cached.extraction_run_traces:
                if trace.run_id in seen_run_ids:
                    continue
                enriched.extraction_run_traces.append(trace)
                seen_run_ids.add(trace.run_id)
            for result in cached.schema_extraction_results:
                if any(
                    existing.run_id == result.run_id
                    for existing in enriched.schema_extraction_results
                ):
                    continue
                enriched.schema_extraction_results.append(result)
        if agent.has_completed_extraction_run(enriched, filename=filename):
            continue
        file_dict = {
            "id": file_id if file_id is not None else 0,
            "filename": filename,
        }
        ocr_text = _verified_ocr_text_for_file(
            file_dict,
            active_file_id=active_file_id,
            active_ocr_text=request.ocr_text,
            ocr_cache=_ocr_cache,
        )
        if not ocr_text.strip():
            continue
        document_type_override = _flow_file_type_override(
            file_id,
            primary_file_id=primary_file_id,
            file_type_overrides=dict(request.file_type_overrides),
            file_record=file_record,
        )
        document_type_locked = (
            file_id is not None
            and file_id in locked_file_type_ids
            and document_type_override is not None
        )
        layout_artifact = (
            _ocr_layout_artifact_cache.get(file_id) if file_id is not None else None
        )
        enriched = await agent.enrich_bundle(
            ocr_text=ocr_text,
            base_bundle=enriched,
            filename=filename,
            source_type="authoritative_llm_schema_extraction",
            document_type_override=document_type_override,
            document_type_locked=document_type_locked,
            language=get_lang(),
            layout_artifact=layout_artifact,
            user_primary_filename=user_primary_filename,
        )
        _publish_scan_fact_preview(request.job_id, enriched)
    return agent.record_unchecked_documents(enriched)


async def apply_flow_scan_type_overrides(
    job: BatchJob,
    *,
    files: list[object],
    session_id: str,
    overlays: Mapping[str, str],
) -> None:
    """Re-extract files whose Scan type overlay differs from the stored type.

    Args:
        job: Batch job with a reconciled document bundle.
        files: Session upload rows used to rebuild packet inputs.
        session_id: Owner session for review-state persistence.
        overlays: Latest ``RECLASSIFY_DOCUMENT`` type choices keyed by
            document_id.

    Raises:
        ValueError: When a reclassified file has no OCR text.
    """

    from app.routes.batch_flow_resolution import (
        changed_scan_type_overrides,
        replace_packet_review_snapshot_preserving_reclassify,
        source_file_id_for_document,
    )

    bundle = job.document_bundle
    changed = changed_scan_type_overrides(bundle, overlays)
    if not changed or bundle is None:
        return

    changed_file_types: dict[int, str] = {}
    for document_id, next_type in changed.items():
        file_id = source_file_id_for_document(bundle, document_id)
        if file_id is None:
            continue
        changed_file_types[file_id] = next_type
    if not changed_file_types:
        return

    for file_id in changed_file_types:
        ocr_text = str(_ocr_cache.get(file_id, "") or "").strip()
        if not ocr_text:
            raise ValueError("ocr_missing")

    review_state = _stored_review_state(files)
    records_by_file: dict[int, list[object]] = {}
    for record in bundle.documents:
        file_id = record.source_file_id
        if not isinstance(file_id, int):
            parsed = source_file_id_for_document(bundle, record.document_id)
            if parsed is None:
                continue
            file_id = parsed
        records_by_file.setdefault(file_id, []).append(record)

    for file_id, records in records_by_file.items():
        fields = dict(review_state.get(file_id, {}))
        next_type = changed_file_types.get(file_id)
        if next_type is None:
            types = [
                str(getattr(getattr(record, "document_type", None), "value", "") or "")
                for record in records
            ]
            majority = Counter(types).most_common(1)[0][0] if types else ""
            if not majority or majority == "unknown":
                continue
            next_type = majority
        try:
            document_type = DocumentType(next_type)
        except ValueError:
            continue
        fields["field_document_type"] = document_type.value
        role = _ROLE_BY_TYPE.get(document_type)
        if role is not None:
            fields["field_document_role"] = role.value
        if file_id in changed_file_types:
            fields["field_document_review_confirmed"] = "true"
        review_state[file_id] = fields

    _persist_review_state(session_id, files, review_state)
    files = list(get_session_batch_files(session_id))
    file_dicts = [dict(row) if isinstance(row, dict) else row for row in files]

    primary = _explicit_primary_batch_file(files)
    primary_id = _batch_row_id(primary) if primary is not None else None
    form_snapshot: dict[str, object] = {
        "field_review_state_json": json.dumps(
            review_state,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    }
    ocr_text = ""
    if primary_id is not None:
        form_snapshot["document_file_id"] = str(primary_id)
        filename = str(_batch_row_value(primary, "filename", "") or "")
        if filename:
            form_snapshot["document_filename"] = filename
        ocr_text = str(_ocr_cache.get(primary_id, "") or "")

    _, _active_file_id, shipment_bundle = _build_verified_documents_context(
        file_dicts,
        form_snapshot,
        ocr_text,
        _ocr_cache,
        _triage_cache,
        _ocr_page_text_cache,
        _ocr_page_result_cache,
        f"batch-review:{session_id}:scan-reextract:{job.job_id}",
        session_id,
    )

    agent = DocumentObjectExtractionAgent()
    user_primary_filename = next(
        (
            str(_batch_row_value(row, "filename", "") or "")
            for row in files
            if bool(_batch_row_value(row, "is_primary", False))
        ),
        "",
    )
    enriched = shipment_bundle.model_copy(deep=True)
    for file_id, next_type in changed_file_types.items():
        filename = next(
            (
                str(_batch_row_value(row, "filename", "") or "")
                for row in files
                if _batch_row_id(row) == file_id
            ),
            "",
        )
        if not filename:
            continue
        _document_enrichment_complete_ids.discard(file_id)
        _document_bundle_cache.pop(file_id, None)
        file_ocr = str(_ocr_cache.get(file_id, "") or "")
        layout_artifact = _ocr_layout_artifact_cache.get(file_id)
        try:
            document_type = DocumentType(next_type)
        except ValueError:
            continue
        enriched = await agent.enrich_bundle(
            ocr_text=file_ocr,
            base_bundle=enriched,
            filename=filename,
            source_type="authoritative_llm_schema_extraction",
            document_type_override=document_type,
            document_type_locked=True,
            language=get_lang(),
            layout_artifact=layout_artifact,
            user_primary_filename=user_primary_filename,
        )
    enriched = agent.record_unchecked_documents(enriched)
    validation_report = DocumentValidationEngine().validate(enriched)
    batch_processor.attach_packet_artifacts(
        job.job_id,
        document_bundle=enriched,
        validation_report=validation_report,
    )
    updated = batch_processor.jobs.get(job.job_id) or job
    replace_packet_review_snapshot_preserving_reclassify(updated)
    batch_processor.save_authorized_job(updated)
    job.document_bundle = updated.document_bundle
    job.document_validation_report = updated.document_validation_report
    job.packet_snapshot_ledger = updated.packet_snapshot_ledger
    job.packet_review_command_log = updated.packet_review_command_log


def _build_finalized_uploaded_invoice(
    request: _ConfirmedBatchFinalizationRequest,
    *,
    active_file_id: int | None,
    shipment_bundle: DocumentBundle,
    validation_report: DocumentValidationReport,
) -> UploadedInvoice:
    """Build the existing decision-pipeline input from finalized packet artifacts."""

    files = list(request.files)
    review_state = _review_state_from_form(request.form, files)
    resolved_primary_file = _resolved_primary_batch_file(files, shipment_bundle)
    if resolved_primary_file is None:
        raise ValueError(
            "The reviewed packet has no resolved primary commercial invoice."
        )
    primary_extraction_text = _primary_verified_invoice_text(
        files,
        active_file_id=active_file_id,
        active_ocr_text=request.ocr_text,
        ocr_cache=_ocr_cache,
        shipment_bundle=shipment_bundle,
        review_state=review_state,
        submitted_summary=_form_summary_lines(request.form),
        ocr_page_text_cache=_ocr_page_text_cache,
        ocr_page_result_cache=_ocr_page_result_cache,
        triage_cache=_triage_cache,
        form=request.form,
    )
    linked_support_context_text = _linked_supporting_verified_text(
        files,
        active_file_id=active_file_id,
        active_ocr_text=request.ocr_text,
        ocr_cache=_ocr_cache,
        shipment_bundle=shipment_bundle,
        ocr_page_text_cache=_ocr_page_text_cache,
        ocr_page_result_cache=_ocr_page_result_cache,
        triage_cache=_triage_cache,
        review_state=review_state,
        form=request.form,
    )
    source_filename = str(_batch_row_value(resolved_primary_file, "filename", ""))
    resolved_filename = str(
        shipment_bundle.primary_goods_document or source_filename or "uploaded_invoice"
    )
    extension = source_filename.rsplit(".", 1)[-1].lower() if "." in source_filename else "pdf"
    reviewed_ocr_draft = None
    reviewed_ocr_rows = None
    draft_reference = _ocr_review_draft_reference_from_row(resolved_primary_file)
    artifact_reference = _ocr_artifact_reference_from_row(resolved_primary_file)
    if draft_reference is not None and artifact_reference is not None:
        if draft_reference.base_artifact_id != artifact_reference.artifact_id:
            raise ValueError("Reviewed OCR draft and artifact bindings do not match.")
        draft = _ocr_review_draft_store.load(draft_reference.draft_id)
        artifact = _ocr_layout_artifact_store.load(artifact_reference.artifact_id)
        reviewed_ocr_draft, reviewed_ocr_rows = build_reviewed_ocr_draft_projection(
            draft=draft,
            artifact=artifact,
            candidates=shipment_bundle.goods_candidates,
            declaration_lines=shipment_bundle.declaration_facts.goods.lines,
        )
    elif draft_reference is not None or artifact_reference is not None:
        logger.warning(
            "Skipping reviewed OCR projection; draft/artifact pair is incomplete",
            extra={"event": "batch.packet_finalization.ocr_projection_skipped"},
        )
    return UploadedInvoice(
        filename=resolved_filename,
        file_type=extension,
        raw_content=_batch_file_content(resolved_primary_file),
        additional_context=primary_extraction_text,
        supporting_docs_context=linked_support_context_text,
        supporting_context=SupportingDocContext.model_validate(
            shipment_bundle.origin_supporting_context_for_primary()
        ),
        ocr_verified=True,
        declaration_evidence_lineage=_declaration_lineage_for_files(files),
        document_bundle=shipment_bundle,
        document_validation_report=validation_report,
        reviewed_ocr_draft=reviewed_ocr_draft,
        reviewed_ocr_rows=reviewed_ocr_rows,
    )


async def _finalize_confirmed_batch_job(
    request: _ConfirmedBatchFinalizationRequest,
) -> None:
    """Finalize one confirmed packet behind its already durable job ID."""

    set_lang(request.language)
    packet_cache_key = _confirmed_packet_cache_key(request)
    with _confirmed_finalization_lock:
        cached_invoice = _finalized_packet_invoice_cache.get(packet_cache_key)
        cached_invoice = cached_invoice.model_copy(deep=True) if cached_invoice else None
    if cached_invoice is not None:
        batch_processor.update_packet_finalization(
            request.job_id,
            stage=PacketFinalizationStage.INVOICE_BUILD,
            percent=95,
            safe_message=t("batch.packet_stage_reuse"),
            cache_reused=True,
        )
        await _run_packet_finalization_stage(
            request,
            stage=PacketFinalizationStage.INVOICE_BUILD,
            percent=98,
            safe_message=t("batch.packet_stage_start_analysis"),
            operation=lambda: _start_finalized_packet_pipeline(
                request.job_id, cached_invoice
            ),
        )
        return

    await _run_packet_finalization_stage(
        request,
        stage=PacketFinalizationStage.TRIAGE,
        percent=10,
        safe_message=t("batch.packet_stage_triage"),
        operation=lambda: _triage_confirmed_packet(request),
    )

    files = list(request.files)
    _, active_file_id, shipment_bundle = await _run_packet_finalization_stage(
        request,
        stage=PacketFinalizationStage.RECONCILIATION,
        percent=45,
        safe_message=t("batch.packet_stage_reconciliation"),
        operation=lambda: asyncio.to_thread(
            _build_verified_documents_context,
            files,
            request.form,
            request.ocr_text,
            _ocr_cache,
            _triage_cache,
            _ocr_page_text_cache,
            _ocr_page_result_cache,
            (
                f"batch-review:{request.session_id}:"
                + "-".join(
                    str(_batch_row_id(item) or "")
                    for item in sorted(files, key=lambda row: _batch_row_id(row) or -1)
                )
            ),
            request.session_id,
        ),
    )
    _publish_scan_fact_preview(request.job_id, shipment_bundle)
    shipment_bundle = await _run_packet_finalization_stage(
        request,
        stage=PacketFinalizationStage.RECONCILIATION,
        percent=62,
        safe_message=t("batch.packet_stage_extraction"),
        operation=lambda: _enrich_finalized_shipment_bundle(
            request,
            active_file_id=active_file_id,
            shipment_bundle=shipment_bundle,
        ),
    )
    validation_report = await _run_packet_finalization_stage(
        request,
        stage=PacketFinalizationStage.VALIDATION,
        percent=75,
        safe_message=t("batch.packet_stage_validation"),
        operation=lambda: asyncio.to_thread(
            DocumentValidationEngine().validate, shipment_bundle
        ),
    )
    if not validation_report.can_process:
        batch_processor.mark_packet_finalization_blocked(
            request.job_id,
            stage=PacketFinalizationStage.VALIDATION,
            status=PacketFinalizationStatus.FAILED,
            safe_message=(
                "Packet validation needs reviewer confirmation before customs "
                "decisions can start."
            ),
            document_bundle=shipment_bundle,
            validation_report=validation_report,
        )
        raise _PacketFinalizationStopped
    batch_processor.attach_packet_artifacts(
        request.job_id,
        document_bundle=shipment_bundle,
        validation_report=validation_report,
    )
    invoice = await _run_packet_finalization_stage(
        request,
        stage=PacketFinalizationStage.INVOICE_BUILD,
        percent=90,
        safe_message=t("batch.packet_stage_invoice_build"),
        document_bundle=shipment_bundle,
        validation_report=validation_report,
        operation=lambda: asyncio.to_thread(
            _build_finalized_uploaded_invoice,
            request,
            active_file_id=active_file_id,
            shipment_bundle=shipment_bundle,
            validation_report=validation_report,
        ),
    )
    with _confirmed_finalization_lock:
        cancellation = _confirmed_finalization_cancellations.get(request.job_id)
        if (
            request.retention_epoch != _retention_epoch_by_job.get(request.job_id, 0)
            or (cancellation is not None and cancellation.is_set())
        ):
            raise _PacketFinalizationStopped
        _finalized_packet_invoice_cache[packet_cache_key] = invoice.model_copy(deep=True)
        _finalized_packet_cache_owners[packet_cache_key] = request.session_id
        while len(_finalized_packet_invoice_cache) > _BATCH_FINALIZED_PACKET_CACHE_LIMIT:
            oldest_key = next(iter(_finalized_packet_invoice_cache))
            _finalized_packet_invoice_cache.pop(oldest_key, None)
            _finalized_packet_cache_owners.pop(oldest_key, None)
    await _run_packet_finalization_stage(
        request,
        stage=PacketFinalizationStage.INVOICE_BUILD,
        percent=98,
        safe_message=t("batch.packet_stage_start_analysis"),
        operation=lambda: _start_finalized_packet_pipeline(request.job_id, invoice),
    )


def _run_confirmed_batch_finalization(
    request: _ConfirmedBatchFinalizationRequest,
) -> None:
    """Run packet finalization in an isolated event loop."""

    try:
        asyncio.run(_finalize_confirmed_batch_job(request))
    except _PacketFinalizationStopped:
        pass
    finally:
        with _confirmed_finalization_lock:
            if _confirmed_finalization_threads.get(
                request.job_id
            ) is threading.current_thread():
                _confirmed_finalization_threads.pop(request.job_id, None)
                _confirmed_finalization_cancellations.pop(request.job_id, None)


def _launch_confirmed_batch_finalization(
    request: _ConfirmedBatchFinalizationRequest,
) -> None:
    """Launch one idempotent finalization worker for a reserved job."""

    with _confirmed_finalization_lock:
        existing = _confirmed_finalization_threads.get(request.job_id)
        if existing is not None and existing.is_alive():
            return
        cancellation = threading.Event()
        thread = threading.Thread(
            target=_run_confirmed_batch_finalization,
            args=(request,),
            daemon=True,
            name=f"batch-finalize-{request.job_id[:8]}",
        )
        _confirmed_finalization_cancellations[request.job_id] = cancellation
        _confirmed_finalization_threads[request.job_id] = thread
        thread.start()


def _ocr_preview_unavailable_text(result: OcrResult) -> str:
    """Return actionable review text when OCR cannot extract usable content."""

    error = result.error or "no_text_extracted"
    if "mistral_unavailable" in error:
        title = t("ocr.preview_mistral_unavailable_title")
        detail = t("ocr.preview_mistral_unavailable_detail")
    elif "no_text_extracted" in error:
        title = t("ocr.preview_no_text_title")
        detail = t("ocr.preview_manual_entry_detail")
    else:
        title = t("ocr.preview_unreadable_title")
        detail = t("ocr.preview_manual_entry_detail")

    return f"{title}\n\n{detail}\n\n{t('ocr.preview_status_label')}: {error}"


async def _build_review_document_bundle(
    *,
    file_id: int,
    filename: str,
    text_data: str,
    source_type: str,
    document_type_override: DocumentType | None = None,
    cache: bool = True,
) -> DocumentBundle:
    """Build and cache the structured verification bundle for OCR review."""

    artifact = _ocr_layout_artifact_cache.get(file_id)
    reconciler = DocumentReconciler()
    normalized_text = normalize_ocr_review_text(text_data)
    reconciliation_text = (
        text_data
        if re.search(r"<\s*table\b", text_data, flags=re.IGNORECASE)
        else normalized_text
    )
    if artifact is not None:
        base_bundle = reconciler.reconcile_layout_documents(
            [
                DocumentInput(
                    filename=filename,
                    text=reconciliation_text,
                    file_id=file_id,
                    source_type=source_type,
                    layout_artifacts=[artifact],
                )
            ]
        )
    else:
        base_bundle = reconciler.reconcile_documents(
            [
                DocumentInput(
                    filename=filename,
                    text=reconciliation_text,
                    file_id=file_id,
                    source_type=source_type,
                )
            ]
        )
    try:
        bundle = await DocumentObjectExtractionAgent().enrich_bundle(
            ocr_text=text_data,
            base_bundle=base_bundle,
            filename=filename,
            document_type_override=document_type_override,
            language=get_lang(),
            layout_artifact=artifact,
        )
    except Exception as exc:
        logger.warning(
            "Document object enrichment skipped for file_id=%s: %s",
            file_id,
            exc.__class__.__name__,
        )
        bundle = base_bundle.model_copy(
            update={
                "missing_information": [
                    *base_bundle.missing_information,
                    "Document object enrichment was not checked; manual review is required.",
                ]
            }
        )
        _document_enrichment_complete_ids.discard(file_id)
    else:
        latest_trace = (
            bundle.extraction_run_traces[-1]
            if bundle.extraction_run_traces
            else None
        )
        if cache and latest_trace is not None and latest_trace.terminal_status == ExtractionRunStatus.COMPLETE:
            _document_enrichment_complete_ids.add(file_id)
        elif cache:
            _document_enrichment_complete_ids.discard(file_id)
    if cache:
        _document_bundle_cache[file_id] = bundle
    return bundle


def _ocr_provider_config_version() -> str:
    """Return the application-controlled OCR routing/provider cache version."""

    return get_settings().ocr_provider_config_version


def _ocr_artifact_reference_from_row(
    row: object,
) -> OcrArtifactReference | None:
    """Return a validated durable OCR artifact reference from one batch file."""

    raw = str(_batch_row_value(row, "ocr_artifact_ref_json", "") or "")
    if not raw:
        return None
    try:
        return OcrArtifactReference.model_validate_json(raw)
    except ValueError:
        logger.warning(
            "Ignoring invalid OCR artifact reference for batch file %s",
            _batch_row_value(row, "id", "unknown"),
        )
        return None


def _load_persisted_ocr_artifact(row: object) -> OcrLayoutArtifact | None:
    """Load linked immutable OCR evidence, with legacy source lookup fallback."""

    source_hash = (
        str(_batch_row_value(row, "checksum_sha256", "") or "")
        or hashlib.sha256(_batch_file_content(row)).hexdigest()
    )
    reference = _ocr_artifact_reference_from_row(row)
    if reference is not None and reference.source_sha256 == source_hash:
        try:
            artifact = _ocr_layout_artifact_store.load(reference.artifact_id)
        except (OSError, ValueError, json.JSONDecodeError):
            logger.warning(
                "Linked OCR artifact could not be loaded for batch file %s",
                _batch_row_value(row, "id", "unknown"),
            )
        else:
            if (
                artifact.source_sha256 == source_hash
                and artifact.schema_version == reference.schema_version
                and artifact.provider_config_version == _ocr_provider_config_version()
            ):
                return artifact
    return _ocr_layout_artifact_store.find_by_source_sha256(
        source_hash,
        provider_config_version=_ocr_provider_config_version(),
    )


def _persist_ocr_artifact_reference(
    *,
    session_id: str,
    file_id: int,
    reference: OcrArtifactReference,
) -> None:
    """Link one owner-scoped batch file to persisted immutable OCR evidence."""

    values = {"ocr_artifact_ref_json": reference.model_dump_json()}
    scoped_update = getattr(batch_files, "update_for_owner", None)
    if callable(scoped_update):
        updated = scoped_update(session_id, file_id, values)
    else:
        updated = batch_files.update(values, file_id)
    if updated is False:
        raise RuntimeError("OCR artifact reference could not be linked to batch file")


def _ocr_content_cache_key(row: object, session_id: str) -> tuple[str, str, str]:
    """Return an owner-scoped content/provider cache key for one upload."""

    return (
        session_id,
        hashlib.sha256(_batch_file_content(row)).hexdigest(),
        _ocr_provider_config_version(),
    )


def _rehydrate_ocr_preview_cache(
    file_id: int,
    entry: _OcrPreviewCacheEntry,
    session_id: str,
) -> None:
    """Populate file-ID caches from an immutable content-addressed OCR entry."""

    _ocr_cache[file_id] = entry.text
    _ocr_page_text_cache[file_id] = list(entry.page_texts)
    _ocr_page_result_cache[file_id] = [
        page.model_copy(deep=True) for page in entry.page_results
    ]
    if entry.layout_artifact is not None:
        _ocr_layout_artifact_cache[file_id] = entry.layout_artifact.model_copy(
            deep=True
        )
    _session_file_map[file_id] = session_id


def _finalize_shared_ocr_preview_task(
    key: tuple[str, str, str],
    shared: _SharedOcrPreviewTask,
) -> None:
    """Remove one content single-flight task and consume terminal exceptions."""

    task = shared.task
    if _ocr_content_inflight.get(key) is shared:
        _ocr_content_inflight.pop(key, None)
    if not task.cancelled():
        task.exception()


async def _shared_ocr_preview_result(
    row: object,
    key: tuple[str, str, str],
) -> OcrResult:
    """Coalesce concurrent OCR calls for identical owner/content/version input."""

    shared = _ocr_content_inflight.get(key)
    if shared is None:
        task = asyncio.create_task(
            DocumentExtractor().extract_ocr_preview_result(
                _batch_file_content(row),
                file_type=_batch_file_extension(row),
                mime_type=_batch_file_mime_type(row),
            )
        )
        shared = _SharedOcrPreviewTask(task=task)
        _ocr_content_inflight[key] = shared
        task.add_done_callback(
            lambda _completed: _finalize_shared_ocr_preview_task(key, shared)
        )
    shared.waiters += 1
    try:
        return await asyncio.shield(shared.task)
    finally:
        shared.waiters -= 1
        if shared.waiters == 0 and not shared.task.done():
            if _ocr_content_inflight.get(key) is shared:
                _ocr_content_inflight.pop(key, None)
            shared.task.cancel()


def _raise_if_ocr_file_cancelled(file_id: int) -> None:
    """Stop a deleted/reset file before it can repopulate runtime caches."""

    if file_id in _ocr_cancelled_file_ids:
        raise asyncio.CancelledError


async def _ocr_and_triage_batch_file(row: object, session_id: str) -> str:
    """Run OCR and document triage for one uploaded batch file.

    Args:
        row: Batch file row.
        session_id: Current session identifier.

    Returns:
        Extracted OCR text, or a no-preview message for unsupported files.
    """

    file_id = _batch_row_id(row)
    filename = str(_batch_row_value(row, "filename", "") or "")
    if file_id is None:
        raise ValueError("Batch file row has no valid id.")
    _raise_if_ocr_file_cancelled(file_id)
    if not _batch_file_is_ocr_supported(row):
        return t("batch.file_type_preview_unavailable")
    if file_id in _ocr_cache:
        text_data = _ocr_cache[file_id]
        if file_id not in _ocr_layout_artifact_cache:
            persisted_artifact = _load_persisted_ocr_artifact(row)
            if persisted_artifact is not None:
                _ocr_layout_artifact_cache[file_id] = persisted_artifact
        if file_id not in _triage_cache:
            await _triage_ocr_text_for_file(
                row,
                text_data,
                _ocr_page_text_cache.get(file_id) or None,
                session_id,
            )
            _raise_if_ocr_file_cancelled(file_id)
        if file_id not in _document_bundle_cache:
            await _build_review_document_bundle(
                file_id=file_id,
                filename=filename,
                text_data=text_data,
                source_type="ocr_cache",
            )
            _raise_if_ocr_file_cancelled(file_id)
        _ocr_verified_file_ids.add(file_id)
        return text_data

    content_cache_key = _ocr_content_cache_key(row, session_id)
    cached_preview = _ocr_content_cache.get(content_cache_key)
    if cached_preview is None:
        persisted_artifact = _load_persisted_ocr_artifact(row)
        if persisted_artifact is not None and persisted_artifact.normalized_text.strip():
            cached_preview = _OcrPreviewCacheEntry(
                text=persisted_artifact.normalized_text,
                layout_artifact=persisted_artifact,
            )
            _ocr_content_cache[content_cache_key] = cached_preview
    if cached_preview is not None:
        _raise_if_ocr_file_cancelled(file_id)
        _rehydrate_ocr_preview_cache(file_id, cached_preview, session_id)
        await _triage_ocr_text_for_file(
            row,
            cached_preview.text,
            list(cached_preview.page_texts) or None,
            session_id,
        )
        _raise_if_ocr_file_cancelled(file_id)
        await _build_review_document_bundle(
            file_id=file_id,
            filename=filename,
            text_data=cached_preview.text,
            source_type="content_cache",
        )
        _raise_if_ocr_file_cancelled(file_id)
        _ocr_verified_file_ids.add(file_id)
        return cached_preview.text

    ocr_result = await _shared_ocr_preview_result(row, content_cache_key)
    _raise_if_ocr_file_cancelled(file_id)
    text_data = ocr_result.text
    if not text_data.strip():
        logger.warning(
            "OCR verification preview could not extract text for file_id=%s",
            file_id,
        )
        raise RuntimeError(ocr_result.error or "no_text_extracted")
    if not ocr_result.success:
        logger.warning(
            "OCR verification preview requires review for file_id=%s",
            file_id,
        )

    _ocr_cache[file_id] = text_data
    page_results = list(ocr_result.page_results or [])
    page_texts = list(ocr_result.page_texts or [])
    if page_results and not page_texts:
        page_texts = [page_result.text for page_result in page_results]
    _ocr_page_text_cache[file_id] = page_texts
    _ocr_page_result_cache[file_id] = page_results
    if ocr_result.layout_artifact is not None:
        source_artifact = ocr_result.layout_artifact
        if not source_artifact.document_id.strip():
            source_artifact = source_artifact.model_copy(
                update={"document_id": f"batch-file:{file_id}"}
            )
        canonical_artifact = canonicalize_layout_artifact(
            source_artifact,
            source_content=_batch_file_content(row),
            run_id=f"batch-file-{file_id}-ocr",
            provider_config_version=_ocr_provider_config_version(),
        )
        artifact_reference = _ocr_layout_artifact_store.save(canonical_artifact)
        _persist_ocr_artifact_reference(
            session_id=session_id,
            file_id=file_id,
            reference=artifact_reference,
        )
        _ocr_layout_artifact_cache[file_id] = canonical_artifact
    _ocr_content_cache[content_cache_key] = _OcrPreviewCacheEntry(
        text=text_data,
        page_texts=tuple(page_texts),
        page_results=tuple(page.model_copy(deep=True) for page in page_results),
        layout_artifact=(
            _ocr_layout_artifact_cache[file_id].model_copy(deep=True)
            if file_id in _ocr_layout_artifact_cache
            else None
        ),
    )
    _session_file_map[file_id] = session_id
    await _triage_ocr_text_for_file(
        row,
        text_data,
        page_texts or None,
        session_id,
    )
    _raise_if_ocr_file_cancelled(file_id)
    await _build_review_document_bundle(
        file_id=file_id,
        filename=filename,
        text_data=text_data,
        source_type=ocr_result.source or "ocr",
    )
    _raise_if_ocr_file_cancelled(file_id)
    _ocr_verified_file_ids.add(file_id)
    return text_data


async def _recover_persisted_ocr_runtime(row: object, session_id: str) -> bool:
    """Rebuild process-local review caches from durable OCR after a restart."""

    file_id = _batch_row_id(row)
    if file_id is None:
        return False
    state = _ocr_execution_state.get(file_id)
    if state is not None and state.status in {
        OcrExecutionStatus.COMPLETED,
        OcrExecutionStatus.FAILED,
        OcrExecutionStatus.TIMED_OUT,
    }:
        return True
    persisted_artifact = _load_persisted_ocr_artifact(row)
    if persisted_artifact is None or not persisted_artifact.normalized_text.strip():
        return False
    try:
        text_data = await _ocr_and_triage_batch_file(row, session_id)
    except Exception as exc:
        log_safe_event(
            logger,
            logging.WARNING,
            "app.ocr_restart_recovery_failed",
            error=exc,
        )
        return False
    if not text_data.strip():
        return False
    _record_ocr_execution_state(
        OcrFileExecutionState(
            file_id=file_id,
            status=OcrExecutionStatus.COMPLETED,
            attempts=0,
            max_attempts=get_settings().ocr_file_retry_attempts,
            cache_hit=True,
        )
    )
    return True


def _declaration_lineage_for_files(files: list[object]) -> list[DeclarationEvidenceLineage]:
    """Parse immutable declaration lineage stored with batch files.

    Args:
        files: Session-scoped batch file rows.

    Returns:
        Validated lineage records available to downstream processing.
    """

    lineages: list[DeclarationEvidenceLineage] = []
    for row in files:
        raw = str(_batch_row_value(row, "immutable_lineage_json", "") or "")
        if not raw:
            continue
        try:
            lineages.append(DeclarationEvidenceLineage.model_validate_json(raw))
        except ValueError:
            logger.warning(
                "Skipping invalid declaration lineage metadata for batch file %s",
                _batch_row_value(row, "id", "unknown"),
            )
    return lineages


@rt("/batch/upload")
async def post(files: list[UploadFile], session):
    try:
        session_id = session.get("session_id") or ""
        intake_job_id = declaration_intake_job_id(session_id)
        upload_actor = declaration_upload_actor(session_id)
        existing = list(get_session_batch_files(session_id))
        current_session_bytes = sum(len(f.get("content", b"")) for f in existing)
        existing_upload_keys = _batch_upload_keys(existing)

        upload_sequence = len(existing)
        uploaded_count = 0
        for f in files:
            if f.filename:
                content = await f.read()
                incoming_key = _batch_upload_key(
                    f.filename,
                    hashlib.sha256(content).hexdigest(),
                )
                if incoming_key is not None and incoming_key in existing_upload_keys:
                    logger.info("Skipped duplicate batch upload for active session.")
                    continue
                try:
                    validated = validate_upload(f.filename, content, current_session_bytes)
                except UploadValidationError as e:
                    log_safe_event(
                        logger,
                        logging.WARNING,
                        "app.upload_rejected",
                        content=f.filename,
                        error=e,
                    )
                    return ErrorState(str(e), "upload-error")
                validated_key = _batch_upload_key(
                    validated.filename,
                    hashlib.sha256(validated.content).hexdigest(),
                )
                if validated_key is not None and validated_key in existing_upload_keys:
                    logger.info("Skipped duplicate batch upload after validation.")
                    continue
                upload_sequence += 1
                intake_record = create_declaration_intake_record(
                    filename=validated.filename,
                    content=validated.content,
                    mime_type=validated.mime_type,
                    session_id=session_id,
                    upload_actor=upload_actor,
                    intake_job_id=intake_job_id,
                    upload_sequence=upload_sequence,
                )
                current_session_bytes += validated.size_bytes
                batch_files.insert(
                    filename=validated.filename,
                    content=validated.content,
                    is_primary=False,
                    session_id=session_id,
                    checksum_sha256=intake_record.checksum_sha256,
                    source_type=intake_record.source_type,
                    upload_actor=intake_record.upload_actor,
                    intake_job_id=intake_record.intake_job_id,
                    evidence_id=intake_record.evidence_id,
                    mime_type=intake_record.mime_type,
                    size_bytes=intake_record.size_bytes,
                    storage_uri=intake_record.storage_uri or "",
                    immutable_lineage_json=intake_record.lineage_json(),
                    ocr_artifact_ref_json="",
                    ocr_review_draft_ref_json="",
                    review_state_json="",
                )
                existing.append({"filename": validated.filename, "content": validated.content})
                if validated_key is not None:
                    existing_upload_keys.add(validated_key)
                uploaded_count += 1
        if uploaded_count:
            _emit_upload_analytics(
                session_id=session_id,
                files=list(get_session_batch_files(session_id)),
                upload_count=uploaded_count,
            )
        return FileQueueList(
            session_id=session_id,
            trade_direction=_validated_trade_direction(session.get("trade_direction")) or "import",
        )
    except Exception as e:
        user_msg, cid = friendly_error(e, extra_context="/batch/upload")
        return ErrorState(user_msg, cid)


@rt("/batch/file/{id}/delete")
def delete(id: int, session):
    session_id = session.get("session_id") or ""
    deleted_row = _get_session_batch_file(session_id, id)
    if deleted_row is None:
        return PlainTextResponse("Not found", status_code=404)
    deleted_was_primary = bool(_batch_row_value(deleted_row, "is_primary", False))
    if (
        batch_retention_service is not None
        and batch_retention_service.raw_repository is batch_files
    ):
        deleted = batch_retention_service.delete_file(
            owner_id=session_id,
            tenant_id="default",
            file_id=id,
        )
    else:
        scoped_delete = getattr(batch_files, "delete_for_owner", None)
        if callable(scoped_delete):
            deleted = bool(scoped_delete(session_id, id))
        else:
            safe_delete(batch_files, session_id, ("id = ?", [id]))
            deleted = _get_session_batch_file(session_id, id) is None
        if deleted:
            _clear_ocr_file_cache(id)
    if not deleted:
        return PlainTextResponse("Retention protected", status_code=409)
    remaining = list(get_session_batch_files(session_id))
    if not remaining:
        _emit_broker_event(
            build_broker_workflow_event(
                event_name=BrokerWorkflowEventName.STEP_ABANDONED,
                session_id=session_id,
                abandoned_step=BrokerWorkflowStep.UPLOAD,
                metadata={"deleted_last_file": True},
            )
        )
        return Div(
            Div(id="file-queue-container", hx_swap_oob="outerHTML:#file-queue-container")
        )

    fragments: list[object] = [
        FileQueueSummary(remaining, oob=True),
        BatchSubmitButton(remaining, oob=True),
    ]
    if deleted_was_primary:
        fragments.append(FileQueueItemsList(session_id=session_id, files=remaining, oob=True))
    return Div(*fragments)


@rt("/batch/file/{id}/primary")
def post(id: int, session):
    session_id = session.get("session_id") or ""
    if not _set_primary_batch_file(session_id, id):
        return PlainTextResponse("Not found", status_code=404)
    files = list(get_session_batch_files(session_id))
    return FileQueueItemsList(
        session_id=session_id,
        files=files,
        include_submit_oob=True,
    )


@rt("/batch/process")
async def post(request, session):
    try:
        form = await request.form()
        session_id = session.get("session_id") or ""
        files = list(get_session_batch_files(session_id))
        if not files:
            return t("batch.empty_queue")

        origin_config = _batch_origin_config_from_form(form)
        regulatory_context = _batch_regulatory_context_from_form(form)
        session[_BATCH_ORIGIN_CONFIG_SESSION_KEY] = origin_config
        session[_BATCH_REGULATORY_CONTEXT_SESSION_KEY] = regulatory_context.model_dump(
            mode="json"
        )
        if _ordered_ocr_batch_files(files):
            _start_ocr_batch_tasks(files, session_id)
            return _ocr_loading_container_for_files(files)

        primary_file = _explicit_primary_batch_file(files)
        if primary_file is None:
            return ErrorState(
                t("batch.main_commercial_invoice_required"),
                "primary-invoice-unresolved",
            )

        ext = primary_file["filename"].split(".")[-1].lower()

        invoice = UploadedInvoice(
            filename=primary_file["filename"],
            file_type=ext,
            raw_content=primary_file["content"],
            additional_context=_form_text(form, "context") or "Processed via FastHTML Batch",
            declaration_evidence_lineage=_declaration_lineage_for_files(files),
        )

        job_id = batch_processor.submit_job(
            invoice,
            origin_config=origin_config,
            regulatory_context=regulatory_context,
            language=get_lang(),
            owner_id=session_id,
            tenant_id="default",
        )
        _emit_upload_analytics(
            session_id=session_id,
            files=files,
            upload_count=len(files),
            job_id=job_id,
        )

        # Replace the batch view content with the progress container
        return UploadProgressContainer(job_id), Template(WorkflowHeader("review"))
    except Exception as e:
        user_msg, cid = friendly_error(e, extra_context="/batch/process")
        return ErrorState(user_msg, cid)


def _ocr_verification_panel_for_file(
    file_id: int,
    files: list[object],
    session_id: str,
    *,
    force_workspace: bool = False,
    review_scope: Literal["packet", "document"] = "packet",
) -> object:
    """Return the complete OCR verification panel for one session-owned file."""

    active_file = next(
        (row for row in files if _batch_row_id(row) == file_id),
        None,
    )
    if active_file is None:
        return PlainTextResponse("File not found", status_code=404)
    text_data = _ocr_cache.get(file_id, "") or _ocr_failure_text_cache.get(
        file_id,
        t("ocr.manual_review_fallback"),
    )
    review_state = _stored_review_state(files)
    plan = _packet_confirmation_plan(files, review_state)
    if plan.can_confirm_packet and not force_workspace:
        primary_file = next(
            (
                row
                for row in files
                if _batch_row_id(row) == plan.primary_file_id
            ),
            active_file,
        )
        return PacketConfirmationPanel(
            request_key=plan.request_key,
            review_state_json=json.dumps(
                review_state,
                sort_keys=True,
                separators=(",", ":"),
            ),
            draft_revisions_json=json.dumps(
                {str(item_id): revision for item_id, revision in plan.draft_revisions},
                sort_keys=True,
                separators=(",", ":"),
            ),
            primary_filename=str(_batch_row_value(primary_file, "filename", "") or ""),
            role_counts=plan.role_counts,
            goods_row_count=plan.goods_row_count,
            warning_domains=plan.warning_domains,
            safe_file_ids=plan.safe_file_ids,
            failed_file_ids=plan.failed_or_unusable_file_ids,
            sources_url=f"/batch/ocr/review/{file_id}?sources=true",
        )
    return OcrVerificationPanel(
        file_id,
        extracted_text=text_data,
        session_id=session_id,
        evidence_bundle=_document_bundle_cache.get(file_id),
        triage_result=_triage_cache.get(file_id),
        page_results=_ocr_page_result_cache.get(file_id),
        review_state=review_state,
        draft_revision=_bound_review_draft_revision_from_row(active_file),
        draft_revisions=_bound_review_draft_revisions(files),
        batch_confirmable_file_ids=_batch_confirmable_supporting_file_ids(
            files,
            review_state,
        ),
        review_scope=review_scope,
    )


@rt("/batch/ocr/run")
async def get(session):
    session_id = session.get("session_id") or ""
    files = list(get_session_batch_files(session_id))
    if not files:
        return t("batch.empty_queue")
    primary_file = _explicit_primary_batch_file(files)
    ordered_ocr_files = _ordered_ocr_batch_files(files)
    if not ordered_ocr_files:
        return t("batch.empty_queue")
    if not _ocr_packet_is_terminal(files):
        _start_ocr_batch_tasks(files, session_id)
    if not _ocr_packet_is_terminal(files):
        return _ocr_loading_container_for_files(files)

    # This is a review-panel starting point only; it does not confer primary
    # invoice authority. The reconciler resolves that after packet triage.
    review_file = primary_file or ordered_ocr_files[0]
    review_file_id = _batch_row_id(review_file)
    if review_file_id is None:
        return PlainTextResponse("File not found", status_code=404)
    return _ocr_verification_panel_for_file(review_file_id, files, session_id)


@rt("/batch/ocr/review/{file_id}")
async def get(file_id: int, session, sources: str = "", scope: str = ""):
    """Open a specific uploaded document from packet-review triage."""

    session_id = session.get("session_id") or ""
    files = list(get_session_batch_files(session_id))
    active_file = _get_session_batch_file(session_id, file_id)
    if active_file is None:
        return PlainTextResponse("File not found", status_code=404)
    state = _ocr_execution_state.get(file_id)
    if state is None and file_id not in _ocr_cache and file_id not in _ocr_failure_text_cache:
        await _recover_persisted_ocr_runtime(active_file, session_id)
        state = _ocr_execution_state.get(file_id)
    has_reviewable_ocr = bool(
        _ocr_cache.get(file_id)
        or _ocr_failure_text_cache.get(file_id)
        or (
            state is not None
            and state.status
            in {
                OcrExecutionStatus.COMPLETED,
                OcrExecutionStatus.FAILED,
                OcrExecutionStatus.TIMED_OUT,
            }
        )
    )
    if not has_reviewable_ocr:
        _start_ocr_batch_tasks(files, session_id)
        return _ocr_loading_container_for_files(files), Template(WorkflowHeader("verify"))
    return (
        _ocr_verification_panel_for_file(
            file_id,
            files,
            session_id,
            force_workspace=sources.strip().casefold() in {"1", "true", "yes"},
            review_scope=(
                "document"
                if scope.strip().casefold() in {"document", "single"}
                else "packet"
            ),
        ),
        Template(WorkflowHeader("verify")),
    )


@rt("/batch/packet-review/document/{file_id}")
async def get(file_id: int, page: int = 1, session=None):
    """Open a session-owned packet document in the batch detail side sheet."""

    session_id = (session or {}).get("session_id") or ""
    active_file = _get_session_batch_file(session_id, file_id)
    if active_file is None:
        return PlainTextResponse("File not found", status_code=404)
    filename = str(_batch_row_value(active_file, "filename", "") or "")
    return PacketReviewDocumentPanel(file_id, filename, page_number=max(1, page))


@rt("/batch/ocr/retry")
async def post(session):
    """Explicitly retry only packet files with failed or timed-out OCR."""

    session_id = session.get("session_id") or ""
    files = list(get_session_batch_files(session_id))
    _start_ocr_batch_tasks(files, session_id, retry_failed=True)
    return _ocr_loading_container_for_files(files)


@rt("/batch/ocr/confirm-safe-supporting")
async def post(request, session):
    """Apply an explicit reviewer confirmation to currently safe support files."""

    session_id = session.get("session_id") or ""
    files = list(get_session_batch_files(session_id))
    primary_file = _explicit_primary_batch_file(files)
    form = await request.form()
    review_state = _review_state_from_form(form, files)
    eligible_ids = _batch_confirmable_supporting_file_ids(files, review_state)
    if not eligible_ids:
        return PlainTextResponse(
            t("ocr.no_safe_supporting_documents"),
            status_code=409,
        )
    confirmed_at = datetime.datetime.now(datetime.UTC).isoformat()
    for file_id in eligible_ids:
        fields = dict(review_state.get(file_id, {}))
        fields.update(
            {
                "field_document_review_confirmed": "true",
                "field_document_review_confirmation_mode": "safe_supporting_batch",
                "field_document_review_confirmation_actor": "reviewer",
                "field_document_review_confirmation_at": confirmed_at,
            }
        )
        review_state[file_id] = fields
    _persist_review_state(session_id, files, review_state)
    files = list(get_session_batch_files(session_id))
    active_file_id = _active_document_id_from_form(form)
    active_file = next(
        (row for row in files if _batch_row_id(row) == active_file_id),
        primary_file or (files[0] if files else None),
    )
    resolved_active_id = _batch_row_id(active_file)
    if resolved_active_id is None:
        return PlainTextResponse("File not found", status_code=404)
    return _ocr_verification_panel_for_file(resolved_active_id, files, session_id)


def _ocr_progress_event(files: list[object]) -> OcrProgressSseEvent:
    """Build one whole-packet, PII-safe OCR progress snapshot."""

    states = [
        state.model_copy(deep=True)
        for row in _ordered_ocr_batch_files(files)
        if (file_id := _batch_row_id(row)) is not None
        and (state := _ocr_execution_state.get(file_id)) is not None
    ]
    terminal_statuses = {
        OcrExecutionStatus.COMPLETED,
        OcrExecutionStatus.FAILED,
        OcrExecutionStatus.TIMED_OUT,
    }
    terminal_count = sum(state.status in terminal_statuses for state in states)
    completed_count = sum(
        state.status == OcrExecutionStatus.COMPLETED for state in states
    )
    total = len(_ordered_ocr_batch_files(files))
    has_failures = any(
        state.status in {OcrExecutionStatus.FAILED, OcrExecutionStatus.TIMED_OUT}
        for state in states
    )
    return OcrProgressSseEvent(
        files=states,
        completed=completed_count,
        total=total,
        percent=round((terminal_count / total) * 100) if total else 0,
        terminal=bool(total) and terminal_count == total,
        has_failures=has_failures,
    )


@rt("/batch/ocr/events")
async def get(request, session):
    """Stream all authorized packet OCR transitions through one connection."""

    session_id = session.get("session_id") or ""
    files = list(get_session_batch_files(session_id))

    async def event_stream():
        last_sequence = -1
        while True:
            if await request.is_disconnected():
                break
            sequence = _ocr_event_sequence.get(session_id, 0)
            event = _ocr_progress_event(files)
            if sequence != last_sequence:
                yield encode_batch_sse_event(event, event_id=sequence)
                last_sequence = sequence
            if event.terminal:
                break
            await asyncio.sleep(0.2)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@rt("/batch/process/confirmed")
async def post(request, session):
    """Reserve a durable job, then finalize the confirmed packet in background."""

    session_id = session.get("session_id") or ""
    form = await request.form()
    files = list(get_session_batch_files(session_id))
    if not files:
        return PlainTextResponse(t("batch.empty_queue"), status_code=400)
    ocr_text = normalize_ocr_review_text(str(form.get("ocr_text", "")))
    stored_origin_config = session.get(_BATCH_ORIGIN_CONFIG_SESSION_KEY)
    stored_regulatory_context = session.get(_BATCH_REGULATORY_CONTEXT_SESSION_KEY)
    origin_config = _batch_origin_config_from_form(
        form,
        fallback=stored_origin_config if isinstance(stored_origin_config, dict) else None,
    )
    regulatory_context = _batch_regulatory_context_from_form(
        form,
        fallback=(
            stored_regulatory_context
            if isinstance(stored_regulatory_context, dict)
            else None
        ),
    )

    active_file_id = _active_document_id_from_form(form)
    review_state = _review_state_from_form(form, files)
    packet_confirmation_requested = _review_confirmation_truthy(
        _form_text(form, "packet_confirmation_requested")
    )
    is_packet_confirmation_replay = False
    try:
        expected_draft_revisions = _review_draft_revisions_from_form(
            form,
            active_file_id=active_file_id,
        )
    except ValueError:
        return JSONResponse(
            {"status": "conflict", "code": "invalid_ocr_review_draft_revisions"},
            status_code=409,
        )
    packet_plan = _packet_confirmation_plan(files, review_state)
    if packet_confirmation_requested:
        submitted_request_key = _form_text(form, "packet_confirmation_request_key")
        is_packet_confirmation_replay = _is_current_packet_confirmation_replay(
            review_state,
            packet_plan,
            submitted_request_key,
        )
        if (
            submitted_request_key != packet_plan.request_key
            and not is_packet_confirmation_replay
        ):
            return JSONResponse(
                {"status": "conflict", "code": "packet_confirmation_snapshot_conflict"},
                status_code=409,
            )
        if not packet_plan.can_confirm_packet:
            return JSONResponse(
                {
                    "status": "conflict",
                    "code": "packet_confirmation_manual_review_required",
                    "file_ids": list(packet_plan.manual_review_file_ids),
                },
                status_code=409,
            )
        if not is_packet_confirmation_replay:
            current_revisions = dict(packet_plan.draft_revisions)
            if any(
                expected_draft_revisions.get(file_id, object()) != revision
                for file_id, revision in current_revisions.items()
            ):
                return JSONResponse(
                    {"status": "conflict", "code": "ocr_review_draft_revision_conflict"},
                    status_code=409,
                )
            _apply_packet_confirmation(review_state, packet_plan)
    _confirm_goods_for_confirmed_documents(review_state)
    pending_review_ids = _pending_ocr_review_file_ids(files, form, review_state)
    if packet_confirmation_requested:
        failed_file_ids = set(packet_plan.failed_or_unusable_file_ids)
        pending_review_ids = [
            file_id for file_id in pending_review_ids if file_id not in failed_file_ids
        ]
    try:
        reviewed_primary_file_id = _validate_review_role_state(
            files,
            review_state,
            require_exactly_one_primary=False,
        )
    except _ReviewRoleStateConflict as exc:
        return JSONResponse(
            {
                "status": "conflict",
                "code": "review_role_state_conflict",
                "conflicts": list(exc.conflicts),
            },
            status_code=409,
        )
    required_revision_ids = {
        file_id
        for row in files
        if (file_id := _batch_row_id(row)) is not None
        and file_id in review_state
        and _ocr_artifact_reference_from_row(row) is not None
    }
    missing_revision_ids = sorted(required_revision_ids - expected_draft_revisions.keys())
    if missing_revision_ids:
        return JSONResponse(
            {
                "status": "conflict",
                "code": "missing_ocr_review_draft_revisions",
                "file_ids": missing_revision_ids,
            },
            status_code=409,
        )
    if not is_packet_confirmation_replay:
        try:
            _persist_review_state(
                session_id,
                files,
                review_state,
                expected_draft_revisions=expected_draft_revisions,
            )
        except OcrReviewDraftRevisionConflict as exc:
            return JSONResponse(
                {
                    "status": "conflict",
                    "code": "ocr_review_draft_revision_conflict",
                    "current_revision": exc.current_revision,
                },
                status_code=409,
            )
        except OcrReviewDraftBindingError:
            return JSONResponse(
                {
                    "status": "conflict",
                    "code": "ocr_review_draft_binding_unavailable",
                },
                status_code=409,
            )
    _synchronize_review_primary_upload(
        session_id,
        files,
        reviewed_primary_file_id,
    )
    if active_file_id is not None:
        previous_text = _ocr_cache.get(active_file_id)
        _ocr_cache[active_file_id] = ocr_text
        if previous_text is not None and previous_text != ocr_text:
            _persist_review_override_page_cache(active_file_id, ocr_text)
        _document_bundle_cache.pop(active_file_id, None)
        _document_enrichment_complete_ids.discard(active_file_id)
        _ocr_verified_file_ids.discard(active_file_id)
        _session_file_map[active_file_id] = session_id
    files = list(get_session_batch_files(session_id))
    pending_review_ids = _pending_ocr_review_file_ids(files, form, review_state)
    if packet_confirmation_requested:
        failed_file_ids = set(packet_plan.failed_or_unusable_file_ids)
        pending_review_ids = [
            file_id for file_id in pending_review_ids if file_id not in failed_file_ids
        ]
    confirmed_review_ids = _confirmed_ocr_review_file_ids(files, form, review_state)
    if pending_review_ids:
        target_file_id = (
            active_file_id
            if active_file_id in pending_review_ids
            else pending_review_ids[0]
        )
        target_text = (
            ocr_text
            if target_file_id == active_file_id
            else _ocr_cache.get(target_file_id, "")
        ) or _ocr_failure_text_cache.get(
            target_file_id,
            t("ocr.manual_review_fallback"),
        )
        warning = t("ocr.pending_review_warning").format(count=len(pending_review_ids))
        target_file = _get_session_batch_file(session_id, int(target_file_id))
        return OcrVerificationPanel(
            int(target_file_id),
            extracted_text=target_text,
            session_id=session_id,
            evidence_bundle=_document_bundle_cache.get(int(target_file_id)),
            triage_result=_triage_cache.get(int(target_file_id)),
            page_results=_ocr_page_result_cache.get(int(target_file_id)),
            warning_message=warning,
            confirmed_file_ids=set(confirmed_review_ids),
            review_state=review_state,
            draft_revision=(
                _bound_review_draft_revision_from_row(target_file)
                if target_file is not None
                else None
            ),
            draft_revisions=_bound_review_draft_revisions(files),
            batch_confirmable_file_ids=_batch_confirmable_supporting_file_ids(
                files,
                review_state,
            ),
        )

    form_snapshot = {str(key): form.get(key) for key in form.keys()}
    form_snapshot["field_review_state_json"] = json.dumps(
        review_state,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    file_snapshot = tuple(
        dict(row) if isinstance(row, Mapping) else row for row in files
    )
    packet_input_hash = _confirmed_packet_hash(files, form_snapshot, ocr_text)
    idempotency_key = _confirmed_intake_idempotency_key(
        packet_input_hash=packet_input_hash,
        origin_config=origin_config,
        regulatory_context=regulatory_context,
    )
    language = get_lang()
    reservation = batch_processor.reserve_job(
        origin_config=origin_config,
        regulatory_context=regulatory_context,
        language=language,
        owner_id=session_id,
        tenant_id="default",
        intake_idempotency_key=idempotency_key,
        packet_input_hash=packet_input_hash,
        source_file_ids=tuple(
            file_id
            for row in files
            if (file_id := _batch_row_id(row)) is not None
        ),
    )
    finalization_request = _ConfirmedBatchFinalizationRequest(
        job_id=reservation.job_id,
        session_id=session_id,
        files=file_snapshot,
        form=form_snapshot,
        ocr_text=ocr_text,
        origin_config=dict(origin_config),
        regulatory_context=regulatory_context,
        language=language,
        packet_input_hash=packet_input_hash,
        retention_epoch=_retention_epoch_by_job.get(reservation.job_id, 0),
    )
    if reservation.created:
        _launch_confirmed_batch_finalization(finalization_request)
        _emit_upload_analytics(
            session_id=session_id,
            files=files,
            upload_count=len(files),
            job_id=reservation.job_id,
        )
    response_html = to_xml(UploadProgressContainer(reservation.job_id)) + to_xml(
        Template(WorkflowHeader("review"))
    )
    return Response(content=response_html, media_type="text/html", status_code=202)


@rt("/batch/document-evidence/preview")
async def post(request, session):
    """Return refreshed document evidence for edited OCR text."""

    session_id = session.get("session_id") or ""
    session_files = list(get_session_batch_files(session_id))
    form = await request.form()
    ocr_text = normalize_ocr_review_text(
        _form_text(form, "ocr_text")
        or _form_text(form, "ocr_text_raw")
        or ""
    )
    filename = _form_text(form, "document_filename") or ""
    file_id = _active_document_id_from_form(form)
    document_type_override = _document_type_from_review_value(
        _form_text(form, "field_document_type")
    )
    try:
        bundle = await _build_review_document_bundle(
            file_id=file_id or 0,
            filename=filename,
            text_data=ocr_text,
            source_type="ocr_verified_preview",
            document_type_override=document_type_override,
            cache=file_id is not None,
        )
    except Exception as exc:
        logger.warning(
            "Schema-aware evidence preview skipped for file_id=%s: %s",
            file_id,
            exc.__class__.__name__,
        )
        bundle = DocumentReconciler().reconcile_text(
            ocr_text,
            filename=filename,
            source_type="ocr_verified_preview",
        )
    if file_id is not None:
        _ocr_cache[file_id] = ocr_text
        _persist_review_override_page_cache(file_id, ocr_text)
        _session_file_map[file_id] = session.get("session_id") or ""
        if file_id in _document_enrichment_complete_ids:
            _ocr_verified_file_ids.add(file_id)
    review_state = _review_state_from_form(form, session_files)
    _persist_review_state(session_id, session_files, review_state)
    active_file_record = (
        next(
            (
                file_record
                for file_record in session_files
                if file_id is not None and _batch_row_id(file_record) == file_id
            ),
            None,
        )
        if file_id is not None
        else None
    )
    return DocumentEvidencePanel(
        ocr_text,
        filename=filename,
        file_id=file_id,
        evidence_bundle=bundle,
        triage_result=_triage_cache.get(file_id or -1),
        page_results=_ocr_page_result_cache.get(file_id or -1),
        file_is_primary=bool(active_file_record and active_file_record.get("is_primary")),
        primary_file_selected_elsewhere=any(
            bool(file_record.get("is_primary"))
            and file_id is not None
            and _batch_row_id(file_record) != file_id
            for file_record in session_files
        ),
    )


@rt("/batch/ocr/draft")
async def post(request, session):
    """Persist the latest OCR draft for the active verification document."""

    session_id = session.get("session_id") or ""
    files = list(get_session_batch_files(session_id))
    form = await request.form()
    file_id = _active_document_id_from_form(form)
    if file_id is None:
        return Response(status_code=204)
    active_file = next(
        (row for row in files if _batch_row_id(row) == file_id),
        None,
    )
    if not active_file:
        return Response(status_code=404)
    expected_revision_text = (_form_text(form, "expected_revision") or "").strip()
    try:
        expected_revision = (
            int(expected_revision_text) if expected_revision_text else None
        )
    except ValueError:
        return JSONResponse(
            {"status": "invalid", "code": "invalid_ocr_review_draft_revision"},
            status_code=400,
        )
    if expected_revision is not None and expected_revision < 0:
        return JSONResponse(
            {"status": "invalid", "code": "invalid_ocr_review_draft_revision"},
            status_code=400,
        )
    review_state = _review_state_from_form(form, files)
    try:
        _validate_review_role_state(
            files,
            review_state,
            require_exactly_one_primary=False,
        )
    except _ReviewRoleStateConflict as exc:
        return JSONResponse(
            {
                "status": "conflict",
                "code": "review_role_state_conflict",
                "conflicts": list(exc.conflicts),
            },
            status_code=409,
        )
    active_review_state = {file_id: review_state.get(file_id, {})}
    try:
        _persist_review_state(
            session_id,
            files,
            active_review_state,
            expected_draft_revisions={file_id: expected_revision},
        )
    except OcrReviewDraftRevisionConflict as exc:
        return JSONResponse(
            {
                "status": "conflict",
                "code": "ocr_review_draft_revision_conflict",
                "current_revision": exc.current_revision,
            },
            status_code=409,
        )
    except OcrReviewDraftBindingError:
        return JSONResponse(
            {
                "status": "conflict",
                "code": "ocr_review_draft_binding_unavailable",
            },
            status_code=409,
        )
    raw_text = (
        _form_text(form, "ocr_text_raw")
        or _form_text(form, "ocr_text")
        or ""
    )
    _ocr_cache[file_id] = raw_text
    _persist_review_override_page_cache(file_id, raw_text)
    _document_bundle_cache.pop(file_id, None)
    _document_enrichment_complete_ids.discard(file_id)
    _ocr_verified_file_ids.discard(file_id)
    _ocr_execution_state.pop(file_id, None)
    _session_file_map[file_id] = session_id
    refreshed_file = _get_session_batch_file(session_id, file_id)
    return JSONResponse(
        {
            "status": "saved",
            "revision": (
                _bound_review_draft_revision_from_row(refreshed_file)
                if refreshed_file is not None
                else None
            ),
        }
    )


@rt("/batch/verify/{file_id}")
async def get(file_id: int, session):
    """Tab-switch: return only the OCR text panel for the requested file."""
    session_id = session.get("session_id") or ""
    files = list(get_session_batch_files(session_id))
    active_file = next((f for f in files if f["id"] == file_id), None)
    if not active_file:
        return PlainTextResponse("File not found", status_code=404)

    state = _ocr_execution_state.get(file_id)
    if state is None:
        await _recover_persisted_ocr_runtime(active_file, session_id)
        state = _ocr_execution_state.get(file_id)
    if state is None or state.status not in {
        OcrExecutionStatus.COMPLETED,
        OcrExecutionStatus.FAILED,
        OcrExecutionStatus.TIMED_OUT,
    }:
        return PlainTextResponse("OCR is still processing", status_code=425)
    text_data = _ocr_cache.get(file_id, "") or _ocr_failure_text_cache.get(
        file_id,
        t("ocr.manual_review_fallback"),
    )

    return OcrTextPanel(
        text_data,
        filename=active_file["filename"],
        file_id=active_file["id"],
        evidence_bundle=_document_bundle_cache.get(file_id),
        triage_result=_triage_cache.get(file_id),
        page_results=_ocr_page_result_cache.get(file_id),
        file_is_primary=bool(active_file.get("is_primary")),
        primary_file_selected_elsewhere=any(
            bool(file_record.get("is_primary"))
            and _batch_row_id(file_record) != file_id
            for file_record in files
        ),
        review_state=_stored_review_state(files),
        draft_revision=_bound_review_draft_revision_from_row(active_file),
    )


@rt("/batch/file/{id}/stream")
def get(id: int, session):
    # stream raw bytes into the PDF iframe
    session_id = session.get("session_id") or ""
    f = _get_session_batch_file(session_id, id)
    if not f:
        return PlainTextResponse("Not found", status_code=404)
    return Response(content=_batch_file_content(f), media_type=_batch_file_mime_type(f))


@rt("/batch/status/{job_id}")
def get(job_id: str, session=None):
    job = _authorized_batch_job(job_id, session)
    if not job:
        return UploadProgressContainer(
            job_id,
            status_text="This batch job could not be found. Start a new upload if the session was reset.",
            completed=True,
            failed=True,
        )

    if job.status == JobStatus.COMPLETE:
        _emit_first_draft_analytics(job, _session_id_from_mapping(session))
        return ProgressiveReviewTable(job_id, job)
    elif job.status in {
        JobStatus.AWAITING_REVIEW,
        JobStatus.BLOCKED_BEFORE_DECISION,
    }:
        if job.packet_finalization.status in {
            PacketFinalizationStatus.TIMED_OUT,
            PacketFinalizationStatus.FAILED,
        }:
            return Div(
                PacketReviewSummaryPanel(
                    job,
                    show_source_surface=True,
                    fallback_document_file_id=(
                        _packet_review_fallback_document_file_id(job)
                    ),
                ),
                Template(WorkflowHeader("review")),
                id="upload-progress-container",
                cls="workflow-content",
            )
        return ProgressiveReviewTable(job_id, job)
    elif job.status == JobStatus.ERROR:
        if _is_no_normalized_lines_batch_error(job):
            return ProgressiveReviewTable(job_id, job)
        return UploadProgressContainer(
            job_id,
            status_text=job.error or "The batch job failed before producing results.",
            completed=True,
            failed=True,
        )

    if job.packet_finalization.status != PacketFinalizationStatus.COMPLETE:
        return UploadProgressContainer(
            job_id,
            progress=job.packet_finalization.percent,
            status_text=job.packet_finalization.safe_message,
        )

    # As soon as items are extracted, switch to the progressive table immediately
    # rather than waiting for the job to complete first.
    if job.total_items > 0:
        return ProgressiveReviewTable(job_id, job)

    return UploadProgressContainer(job_id, progress=0, status_text="Initializing...")


@rt("/batch/evaluation-metadata/{job_id}")
def get(job_id: str, session=None):
    """Return owner-scoped, content-free telemetry for protected evaluation."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Job not found", status_code=404)
    return JSONResponse(
        {
            "schema_version": "batch_evaluation_metadata.v1",
            "status": job.status.value,
            "packet_finalization_status": job.packet_finalization.status.value,
            "provider_report": [
                {
                    "stage": identity.stage,
                    "provider": identity.provider,
                    "model": identity.model,
                    "prompt_versions": identity.prompt_versions,
                    "extractor_versions": identity.extractor_versions,
                    "terminal_status": (
                        identity.terminal_status.value
                        if identity.terminal_status is not None
                        else None
                    ),
                }
                for identity in job.provider_report
            ],
        }
    )


@rt("/batch/review/{job_id}")
def get(job_id: str, session=None):
    """Return the ReviewTable fragment for the job - now with progressive loading."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return ""
    if job.status == JobStatus.COMPLETE:
        _emit_first_draft_analytics(job, _session_id_from_mapping(session))
    # Use progressive loading which works for both processing and complete states
    return ProgressiveReviewTable(job_id, job)


@rt("/batch/workflow/{job_id}/declaration")
def get_declaration_workflow_stage(job_id: str, session=None):
    """Return the owner-scoped business declaration preparation stage."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Batch job not found", status_code=404)
    return DeclarationWorkflowStage(job_id, job)


@rt("/batch/customs-decisions/{job_id}")
def get(job_id: str, session=None):
    """Return the owner-scoped, snapshot-bound Customs Decisions projection."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Batch job not found", status_code=404)
    return JSONResponse(build_customs_decision_table(job).model_dump(mode="json"))


@rt("/batch/packet-review/{job_id}")
def get(job_id: str, session=None):
    """Return the packet review summary partial for a batch job."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Batch job not found", status_code=404)
    return PacketReviewSummaryPanel(
        job,
        fallback_document_file_id=_packet_review_fallback_document_file_id(job),
    )


@rt("/batch/packet-review/{job_id}/surface")
def get(
    job_id: str,
    row_page: int = 1,
    document_page: int = 1,
    candidate_page: int = 1,
    session=None,
):
    """Return the owner-scoped source-grounded packet review surface."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Batch job not found", status_code=404)
    try:
        surface = build_packet_review_surface(
            job, artifact_loader=_ocr_layout_artifact_store.load
        )
    except (ValueError, PermissionError) as exc:
        return PlainTextResponse(str(exc), status_code=404)
    return Div(
        WorkflowHeader("goods", job_id=job_id, job=job),
        render_packet_review_surface(
            surface,
            row_page=row_page,
            document_page=document_page,
            candidate_page=candidate_page,
        ),
    )


@rt("/batch/packet-review/{job_id}/commands")
async def post(request, job_id: str, session=None):
    """Append one typed owner-scoped review command with revision checking."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Batch job not found", status_code=404)
    form = await request.form()
    expected_text = _form_text(form, "expected_revision") or ""
    try:
        expected_revision = int(expected_text)
        command_type = ReviewCommandType(_form_text(form, "command_type") or "")
    except (TypeError, ValueError):
        return PlainTextResponse("Invalid review command.", status_code=400)
    supported_commands = {
        ReviewCommandType.ADD_GOODS_ROW,
        ReviewCommandType.EDIT_GOODS_ROW,
        ReviewCommandType.DELETE_GOODS_ROW,
        ReviewCommandType.REOPEN_GOODS_ROW,
        ReviewCommandType.CORRECT_FACT,
        ReviewCommandType.RESOLVE_ISSUE,
        ReviewCommandType.DISMISS_ISSUE,
        ReviewCommandType.APPROVE_ALLOCATION,
        ReviewCommandType.APPROVE_DOMAIN,
        ReviewCommandType.SET_INVOICE_RELATIONSHIP,
        ReviewCommandType.PROMOTE_CANDIDATE,
        ReviewCommandType.REJECT_CANDIDATE,
        ReviewCommandType.ACCEPT_CANDIDATE_FIELD,
        ReviewCommandType.EDIT_CANDIDATE_FIELD,
        ReviewCommandType.SPLIT_CANDIDATE,
        ReviewCommandType.JOIN_ROW_FRAGMENTS,
        ReviewCommandType.MARK_NOT_FOUND,
    }
    if command_type not in supported_commands:
        return PlainTextResponse("Unsupported review command.", status_code=400)
    target_id = _form_text(form, "target_id") or ""
    reason = _form_text(form, "reason") or ""
    if not target_id or not reason:
        return PlainTextResponse("Review target and reason are required.", status_code=400)
    is_packet_approval = (
        command_type == ReviewCommandType.APPROVE_DOMAIN and target_id == "packet"
    )
    if is_packet_approval and not _initialize_completed_pre_snapshot_packet_review(job):
        return PlainTextResponse(
            "Resolve the remaining packet review actions before approval.",
            status_code=409,
        )
    field_key = _form_text(form, "field_key")
    after_value = _form_text(form, "after_value")
    if command_type is ReviewCommandType.EDIT_CANDIDATE_FIELD:
        after_value = _form_text(form, "override_value") or after_value
    related_target_ids = tuple(
        dict.fromkeys(
            item.strip()
            for item in (_form_text(form, "related_target_ids") or "").split(",")
            if item.strip()
        )
    )
    observation_ids = tuple(
        dict.fromkeys(
            item.strip()
            for item in (_form_text(form, "observation_ids") or "").split(",")
            if item.strip()
        )
    )
    try:
        invalidated_domains = tuple(
            dict.fromkeys(
                ReviewImpactDomain(item.strip())
                for item in (_form_text(form, "invalidated_domains") or "").split(",")
                if item.strip()
            )
        )
    except ValueError:
        return PlainTextResponse("Invalid downstream invalidation domain.", status_code=400)
    goods_rows: tuple[ReviewedGoodsRow, ...] = ()
    if command_type is ReviewCommandType.SPLIT_CANDIDATE:
        descriptions = (
            _form_text(form, "split_description_1") or "",
            _form_text(form, "split_description_2") or "",
        )
        if not all(descriptions):
            return PlainTextResponse("Both split-row descriptions are required.", status_code=400)
        goods_rows = tuple(
            ReviewedGoodsRow(
                line_id=f"{target_id}:split:{expected_revision + 1}:{index}",
                description=description,
            )
            for index, description in enumerate(descriptions, start=1)
        )
    elif command_type is ReviewCommandType.JOIN_ROW_FRAGMENTS:
        joined_row_id = _form_text(form, "joined_row_id") or ""
        description = _form_text(form, "description") or ""
        if not joined_row_id or not description or not related_target_ids:
            return PlainTextResponse(
                "Joined row ID, description, and related fragment IDs are required.",
                status_code=400,
            )
        goods_rows = (ReviewedGoodsRow(line_id=joined_row_id, description=description),)
    current_surface = build_packet_review_surface(
        job, artifact_loader=_ocr_layout_artifact_store.load
    )
    if is_packet_approval and current_surface.is_approved:
        if job.status in {
            JobStatus.AWAITING_REVIEW,
            JobStatus.BLOCKED_BEFORE_DECISION,
            JobStatus.PROCESSING,
        }:
            try:
                batch_processor.schedule_approved_job_resume(
                    job.job_id,
                    owner_id=job.owner_id,
                    tenant_id=job.tenant_id,
                )
            except RuntimeError as exc:
                return Response(
                    content=to_xml(
                        render_packet_review_surface(current_surface, error=str(exc))
                    ),
                    media_type="text/html",
                    status_code=409,
                )
        return Response(
            content="",
            media_type="text/html",
            headers={"HX-Redirect": f"/batch/review/{job_id}"},
        )
    if (
        is_packet_approval
        and not current_surface.can_approve
    ):
        return Response(
            content=to_xml(
                render_packet_review_surface(
                    current_surface,
                    error="Approval is blocked until blockers and stale domains are cleared.",
                )
            ),
            media_type="text/html",
            status_code=409,
        )
    try:
        appended = append_packet_review_command(
            job,
            actor_id=_reviewer_identity(session),
            expected_revision=expected_revision,
            command_type=command_type,
            target_id=target_id,
            reason=reason,
            after_value=after_value,
            description=_form_text(form, "description"),
            quantity=_form_text(form, "quantity"),
            unit=_form_text(form, "unit"),
            unit_price=_form_text(form, "unit_price"),
            line_value=_form_text(form, "line_value"),
            currency=_form_text(form, "currency"),
            origin_country=_form_text(form, "origin_country"),
            idempotency_key=_form_text(form, "idempotency_key"),
            field_key=field_key,
            related_target_ids=related_target_ids,
            goods_rows=goods_rows,
            manual_entry=(_form_text(form, "manual_entry") or "").lower() == "true",
            before_value=_form_text(form, "before_value"),
            observation_ids=observation_ids,
            invalidated_domains=invalidated_domains,
        )
        if appended:
            batch_processor.save_reviewed_job(job, expected_revision=expected_revision)
    except ReviewRevisionConflict as exc:
        latest = _authorized_batch_job(job_id, session) or job
        surface = build_packet_review_surface(
            latest, artifact_loader=_ocr_layout_artifact_store.load
        )
        return Response(
            content=to_xml(
                render_packet_review_surface(
                    surface, stale_expected_revision=exc.expected_revision
                )
            ),
            media_type="text/html",
            status_code=409,
        )
    except (ValueError, PermissionError) as exc:
        return Response(
            content=to_xml(render_packet_review_surface(current_surface, error=str(exc))),
            media_type="text/html",
            status_code=400,
        )
    if command_type is ReviewCommandType.APPROVE_DOMAIN and target_id == "packet":
        try:
            batch_processor.schedule_approved_job_resume(
                job.job_id,
                owner_id=job.owner_id,
                tenant_id=job.tenant_id,
            )
        except RuntimeError as exc:
            latest = _authorized_batch_job(job_id, session) or job
            return Response(
                content=to_xml(
                    render_packet_review_surface(
                        build_packet_review_surface(
                            latest,
                            artifact_loader=_ocr_layout_artifact_store.load,
                        ),
                        error=str(exc),
                    )
                ),
                media_type="text/html",
                status_code=409,
            )
        return Response(
            content="",
            media_type="text/html",
            headers={"HX-Redirect": f"/batch/review/{job_id}"},
        )
    return render_packet_review_surface(
        build_packet_review_surface(
            job, artifact_loader=_ocr_layout_artifact_store.load
        )
    )


@rt("/batch/packet-review/{job_id}/confirm-facts")
async def post(request, job_id: str, session=None):
    """Confirm every currently visible reviewable fact in one persistence step."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Batch job not found", status_code=404)
    form = await request.form()
    try:
        expected_revision = int(_form_text(form, "expected_revision") or "")
    except ValueError:
        return PlainTextResponse(
            t("batch.packet_decision_revision_required"),
            status_code=400,
        )
    current_revision = (
        job.packet_review_command_log.revision
        if job.packet_review_command_log is not None
        else job.packet_snapshot_ledger.current_snapshot.command_log_position
        if job.packet_snapshot_ledger is not None
        and job.packet_snapshot_ledger.snapshots
        else -1
    )
    if expected_revision != current_revision:
        return Response(
            content=to_xml(
                render_packet_review_surface(
                    build_packet_review_surface(
                        job,
                        artifact_loader=_ocr_layout_artifact_store.load,
                    ),
                    stale_expected_revision=expected_revision,
                )
            ),
            media_type="text/html",
            status_code=409,
        )
    surface = build_packet_review_surface(
        job,
        artifact_loader=_ocr_layout_artifact_store.load,
    )
    confirmable = tuple(
        fact
        for fact in surface.header_facts
        if fact.state != "confirmed" and bool(fact.value)
    )
    if not confirmable:
        return render_packet_review_surface(surface)

    reviewed_job = job.model_copy(deep=True)
    reviewer_id = _reviewer_identity(session)
    revision = expected_revision
    try:
        for fact in confirmable:
            append_packet_review_command(
                reviewed_job,
                actor_id=reviewer_id,
                expected_revision=revision,
                command_type=ReviewCommandType.CORRECT_FACT,
                target_id=fact.field_key,
                field_key=fact.field_key,
                reason="Reviewer confirmed the extracted value.",
                after_value=fact.value,
                idempotency_key=(
                    f"confirm-visible-fact:{surface.snapshot_id}:{fact.field_key}"
                ),
            )
            revision += 1
        if reviewed_job.status in {
            JobStatus.COMPLETE,
            JobStatus.PROCESSING,
            JobStatus.BLOCKED_BEFORE_DECISION,
        }:
            reviewed_job.status = JobStatus.AWAITING_REVIEW
        batch_processor.save_reviewed_job(
            reviewed_job,
            expected_revision=expected_revision,
        )
    except ReviewRevisionConflict as exc:
        latest = _authorized_batch_job(job_id, session) or job
        return Response(
            content=to_xml(
                render_packet_review_surface(
                    build_packet_review_surface(
                        latest,
                        artifact_loader=_ocr_layout_artifact_store.load,
                    ),
                    stale_expected_revision=exc.expected_revision,
                )
            ),
            media_type="text/html",
            status_code=409,
        )
    except (RuntimeError, ValueError, PermissionError) as exc:
        return Response(
            content=to_xml(render_packet_review_surface(surface, error=str(exc))),
            media_type="text/html",
            status_code=409,
        )
    return render_packet_review_surface(
        build_packet_review_surface(
            reviewed_job,
            artifact_loader=_ocr_layout_artifact_store.load,
        )
    )


@rt("/batch/packet-review/{job_id}/decision-action")
async def post(request, job_id: str, session=None):
    """Resolve one server-derived source-grounded packet review decision."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Batch job not found", status_code=404)
    ledger = job.packet_snapshot_ledger
    if ledger is None or not ledger.snapshots or job.packet_review_queue is None:
        return PlainTextResponse(t("batch.packet_decision_workspace_unavailable"), status_code=409)
    form = await request.form()
    try:
        expected_revision = int(_form_text(form, "expected_revision") or "")
    except ValueError:
        return PlainTextResponse(t("batch.packet_decision_revision_required"), status_code=400)
    decision_id = _form_text(form, "decision_id") or ""
    action = _form_text(form, "action") or ""
    decisions = build_packet_review_decisions(job)
    decision = next((item for item in decisions if item.decision_id == decision_id), None)
    if decision is None:
        history = build_packet_review_decision_history(job)
        if any(item.decision_id == decision_id for item in history):
            return render_packet_review_surface(
                build_packet_review_surface(job, artifact_loader=_ocr_layout_artifact_store.load)
            )
        return PlainTextResponse(t("batch.packet_decision_not_found"), status_code=404)
    current_revision = (
        job.packet_review_command_log.revision
        if job.packet_review_command_log is not None
        else ledger.current_snapshot.command_log_position
    )
    if expected_revision != current_revision:
        return Response(
            content=to_xml(
                render_packet_review_surface(
                    build_packet_review_surface(
                        job, artifact_loader=_ocr_layout_artifact_store.load
                    ),
                    stale_expected_revision=expected_revision,
                )
            ),
            media_type="text/html",
            status_code=409,
        )
    selected_option = None
    link_source = False
    if action == "select":
        option_id = _form_text(form, "option_id") or ""
        option = next((item for item in decision.evidence if item.option_id == option_id), None)
        if decision.kind != "choose_value" or option is None:
            return PlainTextResponse(t("batch.packet_decision_option_unavailable"), status_code=400)
        corrected_value = option.value
        action_token = option.option_id
        selected_option = option
    elif action == "manual":
        corrected_value = (_form_text(form, "corrected_value") or "").strip()
        if not decision.supports_manual_correction or not corrected_value:
            return PlainTextResponse(t("batch.packet_decision_correction_required"), status_code=400)
        action_token = hashlib.sha256(corrected_value.encode()).hexdigest()[:16]
    elif action == "link_source":
        option_id = _form_text(form, "option_id") or ""
        option = next((item for item in decision.evidence if item.option_id == option_id), None)
        if (
            decision.kind != "repair_provenance"
            or option is None
            or not option.source.observation_ids
            or option.source.page_number is None
            or not any(
                (
                    option.source.row_number is not None,
                    option.source.line_number is not None,
                    option.source.character_span is not None,
                )
            )
        ):
            return PlainTextResponse(t("batch.packet_decision_option_unavailable"), status_code=400)
        corrected_value = option.value
        action_token = option.option_id
        selected_option = option
        link_source = True
    else:
        return PlainTextResponse(t("batch.packet_decision_action_unsupported"), status_code=400)
    if not decision.field_key:
        return PlainTextResponse(
            t("batch.packet_decision_document_control_required"),
            status_code=409,
        )

    reviewer_id = _reviewer_identity(session)
    idempotency_key = (
        f"packet-decision:{decision.decision_id}:{action}:{action_token}:{expected_revision}"
    )
    updated_queue = job.packet_review_queue
    correction_events = []
    try:
        if link_source:
            source = selected_option.source
            source_reference = ReviewCommandSourceReference(
                document_id=source.document_id,
                page_number=source.page_number,
                table_id=source.table_id,
                row_number=source.row_number,
                line_number=source.line_number,
                character_span=source.character_span,
                observation_ids=source.observation_ids,
            )
            append_packet_review_command(
                job,
                actor_id=reviewer_id,
                expected_revision=expected_revision,
                command_type=ReviewCommandType.LINK_GOODS_ROW_SOURCE,
                target_id=decision.target_id,
                field_key=decision.field_key,
                reason=t("batch.packet_decision_audit_reason"),
                observation_ids=source.observation_ids,
                explicit_source_references=(source_reference,),
                idempotency_key=idempotency_key,
            )
            correction_events.append(
                HumanCorrectionEvent(
                    correction_id=idempotency_key,
                    packet_id=job.job_id,
                    document_id=source.document_id,
                    filename=selected_option.document_label,
                    source_page_number=source.page_number,
                    field_key=decision.field_key,
                    old_value="source link missing",
                    new_value="source linked",
                    correction_type="edit",
                    issue_id=decision.issue_ids[0],
                    source_excerpt=source.excerpt,
                    user_id=reviewer_id,
                )
            )
        else:
            for index, issue_id in enumerate(decision.issue_ids, start=1):
                updated_queue, event = apply_review_queue_action(
                    updated_queue,
                    issue_id=issue_id,
                    action="edit",
                    correction_id=f"{idempotency_key}:{index}",
                    packet_id=job.job_id,
                    corrected_value=corrected_value,
                    user_id=reviewer_id,
                )
                correction_events.append(event)
        if selected_option is not None:
            correction_events = [
                event.model_copy(
                    update={
                        "document_id": selected_option.source.document_id,
                        "filename": selected_option.document_label,
                        "source_page_number": selected_option.source.page_number,
                    }
                )
                for event in correction_events
            ]
        job.packet_review_queue = updated_queue
        if not link_source:
            append_packet_review_command(
                job,
                actor_id=reviewer_id,
                expected_revision=expected_revision,
                command_type=ReviewCommandType.CORRECT_FACT,
                target_id=decision.target_id or decision.field_key,
                field_key=decision.field_key,
                reason=t("batch.packet_decision_audit_reason"),
                after_value=corrected_value,
                observation_ids=(
                    selected_option.source.observation_ids
                    if selected_option is not None
                    else ()
                ),
                idempotency_key=idempotency_key,
            )
    except ReviewRevisionConflict as exc:
        latest = _authorized_batch_job(job_id, session) or job
        return Response(
            content=to_xml(
                render_packet_review_surface(
                    build_packet_review_surface(
                        latest, artifact_loader=_ocr_layout_artifact_store.load
                    ),
                    stale_expected_revision=exc.expected_revision,
                )
            ),
            media_type="text/html",
            status_code=409,
        )
    except (ValueError, PermissionError) as exc:
        return Response(
            content=to_xml(
                render_packet_review_surface(
                    build_packet_review_surface(job, artifact_loader=_ocr_layout_artifact_store.load),
                    error=str(exc),
                )
            ),
            media_type="text/html",
            status_code=400,
        )

    for event in correction_events:
        job.human_correction_events = append_human_correction_event(
            job.human_correction_events,
            event,
        )
    if job.status in {
        JobStatus.COMPLETE,
        JobStatus.PROCESSING,
        JobStatus.BLOCKED_BEFORE_DECISION,
    }:
        job.status = JobStatus.AWAITING_REVIEW
    try:
        batch_processor.save_reviewed_job(job, expected_revision=expected_revision)
    except RuntimeError as exc:
        return Response(
            content=to_xml(
                render_packet_review_surface(
                    build_packet_review_surface(job, artifact_loader=_ocr_layout_artifact_store.load),
                    error=str(exc),
                )
            ),
            media_type="text/html",
            status_code=409,
        )
    return render_packet_review_surface(
        build_packet_review_surface(job, artifact_loader=_ocr_layout_artifact_store.load)
    )


@rt("/batch/packet-review/{job_id}/queue-action")
async def post(request, job_id: str, session=None):
    """Apply one reviewer action to a packet review queue item."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Batch job not found", status_code=404)
    if job.packet_review_queue is None:
        return PlainTextResponse("Packet review queue is not available.", status_code=400)

    form = await request.form()
    issue_id = _form_text(form, "issue_id") or ""
    action = _form_text(form, "action") or ""
    if action not in {"accept", "edit", "reject", "ignore_issue", "resolve_issue"}:
        return PlainTextResponse("Unsupported review queue action.", status_code=400)
    correction_id = _batch_action_id("packet-review")
    reviewer_id = _reviewer_identity(session)
    corrected_value = _form_text(form, "corrected_value")
    field_key = _form_text(form, "field_key") or ""
    row_index = _packet_review_queue_row_index(form, job)
    source_label = _form_text(form, "source_label") or ""

    try:
        updated_queue, event = apply_review_queue_action(
            job.packet_review_queue,
            issue_id=issue_id,
            action=action,
            correction_id=correction_id,
            packet_id=job.job_id,
            corrected_value=corrected_value,
            reason=_form_text(form, "reason") or "",
            user_id=reviewer_id,
        )
    except ValueError as exc:
        return Response(
            content=to_xml(PacketReviewSummaryPanel(job, error=str(exc))),
            media_type="text/html",
            status_code=400,
        )

    modern_review = (
        job.packet_snapshot_ledger is not None
        and bool(job.packet_snapshot_ledger.snapshots)
    )
    modern_expected_revision: int | None = None
    if modern_review:
        expected_revision = (
            job.packet_review_command_log.revision
            if job.packet_review_command_log is not None
            else job.packet_snapshot_ledger.current_snapshot.command_log_position
        )
        modern_expected_revision = expected_revision
        typed_command = (
            ReviewCommandType.CORRECT_FACT
            if action == "edit" and field_key and corrected_value is not None
            else ReviewCommandType.DISMISS_ISSUE
        )
        queue_item = next(
            (item for item in updated_queue.items if item.issue_id == issue_id),
            None,
        )
        if (
            typed_command is ReviewCommandType.DISMISS_ISSUE
            and queue_item is not None
            and queue_item.severity == "blocking"
        ):
            return Response(
                content=to_xml(
                    PacketReviewSummaryPanel(
                        job,
                        error="Blocking evidence issues require a correction, not dismissal.",
                    )
                ),
                media_type="text/html",
                status_code=400,
            )
        job.packet_review_queue = updated_queue
        try:
            append_packet_review_command(
                job,
                actor_id=reviewer_id,
                expected_revision=expected_revision,
                command_type=typed_command,
                target_id=field_key if typed_command is ReviewCommandType.CORRECT_FACT else issue_id,
                reason=_form_text(form, "reason") or f"Legacy queue action: {action}",
                after_value=corrected_value if typed_command is ReviewCommandType.CORRECT_FACT else None,
                idempotency_key=correction_id,
            )
        except (ReviewRevisionConflict, ValueError, PermissionError) as exc:
            return Response(
                content=to_xml(PacketReviewSummaryPanel(job, error=str(exc))),
                media_type="text/html",
                status_code=409,
            )
    elif action == "edit" and field_key:
        job.packet_review_queue = updated_queue
        _apply_packet_review_bundle_correction(
            job,
            field_key=field_key,
            corrected_value=corrected_value,
            correction_id=correction_id,
            reviewer_id=reviewer_id,
            source_document=source_label,
        )
        if row_index is not None:
            _mark_packet_conflicts_resolved(job.items[row_index], {field_key})
            _apply_packet_review_row_value(
                job.items[row_index],
                field_key=field_key,
                corrected_value=corrected_value,
            )
    else:
        job.packet_review_queue = updated_queue
    job.human_correction_events = append_human_correction_event(
        job.human_correction_events,
        event,
    )
    if modern_review and modern_expected_revision is not None:
        if job.status in {
            JobStatus.COMPLETE,
            JobStatus.PROCESSING,
            JobStatus.BLOCKED_BEFORE_DECISION,
        }:
            job.status = JobStatus.AWAITING_REVIEW
        batch_processor.save_reviewed_job(
            job,
            expected_revision=modern_expected_revision,
        )
    else:
        _save_authorized_batch_job(job)
    logger.info(
        "Applied packet review queue action for job=%s action=%s",
        job_id,
        action,
    )
    return PacketReviewSummaryPanel(job)


@rt("/batch/review/{job_id}/feedback")
def post(
    job_id: str,
    session,
    correction_note: str = "",
    would_save_time: str = "unsure",
):
    """Capture optional broker workflow feedback after batch review."""

    if _authorized_batch_job(job_id, session) is None:
        return PlainTextResponse("Not found", status_code=404)

    event = build_batch_review_feedback_event(
        job_id=job_id,
        correction_note=correction_note,
        would_save_time=would_save_time if would_save_time in {"yes", "no", "unsure"} else "unsure",
        session_id=session.get("session_id"),
    )
    _emit_broker_event(event)
    return Div(
        "Thanks. Feedback recorded for the broker workflow backlog.",
        cls="alert alert-success py-2 px-3 mt-2 small",
    )


@rt("/batch/progress/{job_id}")
def get(job_id: str, session=None):
    """Poll endpoint — returns OOB fragments to update only header and tbody in-place."""
    job = _authorized_batch_job(job_id, session)
    if not job:
        return ""
    return ReviewProgressOob(job_id, job)


@rt("/batch/stream/{job_id}")
async def get(request, job_id: str, cursor: int = 0, session=None):
    """
    SSE endpoint for real-time progressive loading of processed items.
    
    Streams JSON events as items are processed:
    - item: A newly processed item (with row HTML)
    - progress: Progress update (processed/total count, ETA)
    - complete: Processing complete signal
    - error: Error message
    """
    job = _authorized_batch_job(job_id, session)
    if not job:
        return ""

    resume_cursor = resolve_batch_sse_cursor(
        cursor,
        request.headers.get("last-event-id"),
    )

    async def event_stream():
        """Generate SSE events as items are processed."""
        last_processed_count = job.processed_items
        last_items_count = min(resume_cursor, len(job.items))
        current_job: BatchJob | None = job

        try:
            # Send initial state
            initial_percent = min(
                100,
                int(
                    (current_job.processed_items / max(current_job.total_items, 1)) * 100
                ),
            )
            yield encode_batch_sse_event(
                BatchProgressSseEvent(
                    processed=current_job.processed_items,
                    total=current_job.total_items,
                    percent=initial_percent,
                    status=current_job.status,
                    eta_seconds=None,
                )
            )

            while True:
                current_job = _authorized_batch_job(job_id, session)
                if not current_job:
                    user_msg, _ = friendly_error(
                        RuntimeError("Job not found"), extra_context="/batch/stream/{job_id}"
                    )
                    yield encode_batch_sse_event(BatchErrorSseEvent(message=user_msg))
                    break

                # Check for new items
                current_items = current_job.items
                current_processed = current_job.processed_items

                # Send new items
                if len(current_items) > last_items_count:
                    for i in range(last_items_count, len(current_items)):
                        item = current_items[i]
                        item_dict = json_safe_model_payload(item)
                        item_dict.update(_review_grid_money_payload(item_dict))
                        try:
                            row_payload = json_safe_mapping_payload(
                                review_grid_row_payload(
                                    i,
                                    item,
                                    packet_review_summary=result_review_packet_summary(current_job),
                                    total_rows=len(current_items),
                                )
                            )
                            rows = _build_review_rows(job_id, [item])
                            row_html = str(rows[0]) if rows else ""
                        except Exception as row_exc:
                            row_payload = {}
                            user_msg, _ = friendly_error(
                                row_exc, extra_context="/batch/stream/{job_id} _build_review_rows"
                            )
                            row_html = f"<tr><td colspan='99'>{user_msg}</td></tr>"
                        item_event = BatchItemSseEvent(
                            cursor=i + 1,
                            index=i,
                            item=item_dict,
                            row=row_payload,
                            html=row_html,
                        )
                        yield encode_batch_sse_event(item_event, event_id=item_event.cursor)
                    last_items_count = len(current_items)

                # Send progress update if changed
                if current_processed != last_processed_count:
                    progress_pct = min(
                        100,
                        int((current_processed / max(current_job.total_items, 1)) * 100),
                    )

                    # Calculate ETA
                    eta_seconds = None
                    if current_job.estimated_completion_time:
                        estimate = current_job.estimated_completion_time
                        now = datetime.datetime.now(tz=estimate.tzinfo)
                        eta_seconds = max(0, int((estimate - now).total_seconds()))

                    yield encode_batch_sse_event(
                        BatchProgressSseEvent(
                            processed=current_processed,
                            total=current_job.total_items,
                            percent=progress_pct,
                            status=current_job.status,
                            eta_seconds=eta_seconds,
                        )
                    )
                    last_processed_count = current_processed

                # Check completion
                if current_job.status in [
                    JobStatus.AWAITING_REVIEW,
                    JobStatus.COMPLETE,
                    JobStatus.BLOCKED_BEFORE_DECISION,
                    JobStatus.ERROR,
                ]:
                    yield encode_batch_sse_event(
                        BatchCompleteSseEvent(
                            status=current_job.status,
                            total=current_job.total_items,
                            processed=current_job.processed_items,
                        )
                    )
                    break

                # Wait before checking again
                await asyncio.sleep(0.5)
        except Exception as e:
            user_msg, _ = friendly_error(e, extra_context="/batch/stream/{job_id}")
            yield encode_batch_sse_event(BatchErrorSseEvent(message=user_msg))

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # Disable nginx buffering
        }
    )


@rt("/batch/export/{job_id}/csv")
def get(job_id: str, session=None):
    from customs_assistant.batch.export import generate_csv as gen_csv

    job = _authorized_batch_job(job_id, session)
    if not job:
        return "Job not found"
    csv_data = gen_csv(job.items)
    if not csv_data:
        return "Job has no items"
    return PlainTextResponse(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="results_{job_id}.csv"'},
    )


def _bg415a_xml_export_enabled() -> bool:
    """Return whether the guarded local BG415A draft flow is enabled."""

    from customs_assistant.core.config import get_config

    return bool(getattr(get_config(), "feature_xml_export", False))


def _bg415a_xml_export_unavailable() -> PlainTextResponse:
    """Return the shared feature-flag response for every BG415A route."""

    return PlainTextResponse(
        content="XML export is not available in this build. Planned for Q3 2026.",
        media_type="text/plain",
        status_code=404,
    )


@rt("/batch/export/{job_id}/xml")
def get(request, job_id: str, session=None):
    if not _bg415a_xml_export_enabled():
        return _bg415a_xml_export_unavailable()

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Job not found", status_code=404)

    snapshot_id = request.query_params.get("snapshot_id")
    acknowledgement_id = request.query_params.get("acknowledgement_id")
    if not snapshot_id:
        return PlainTextResponse(
            "An approved declaration snapshot_id is required; mutable job export is disabled.",
            status_code=409,
        )
    if job.packet_snapshot_ledger is None:
        return PlainTextResponse("An approved packet snapshot is required.", status_code=409)
    from customs_assistant.misv.bg415a.snapshot_export import export_approved_bg415a_snapshot
    try:
        release_store = _misv_release_activation_store()
        snapshot_store = _bg415a_snapshot_export_store()
        declaration_snapshot = snapshot_store.get_snapshot(
            snapshot_id,
            owner_id=job.owner_id,
            tenant_id=job.tenant_id,
        )
        if _bg415a_snapshot_is_stale(job, declaration_snapshot):
            return PlainTextResponse(
                "Declaration snapshot is stale. Create and approve a new snapshot.",
                status_code=409,
            )
        result = export_approved_bg415a_snapshot(
            store=snapshot_store, snapshot_id=snapshot_id,
            owner_id=job.owner_id, tenant_id=job.tenant_id,
            actor_id=_session_id_from_mapping(session), acknowledgement_id=acknowledgement_id,
            current_ledger=job.packet_snapshot_ledger,
            release_store=release_store,
            allow_owner_attested_official_draft=True,
        )
    except (KeyError, PermissionError):
        return PlainTextResponse("Approved declaration snapshot not found", status_code=404)
    if result.xml_bytes is None:
        return Response(
            content=result.model_dump_json(indent=2),
            media_type="application/json",
            status_code=409,
        )

    return Response(
        content=result.xml_bytes,
        media_type="application/xml",
        headers={
            "Content-Disposition": f'attachment; filename="BG415A_DRAFT_{snapshot_id}.xml"',
            "X-BG415A-Draft-Only": "true",
            "X-Customs-Product-Mode": declaration_snapshot.product_mode,
            "X-Customs-Incomplete-Domains": ",".join(
                state.dimension
                for state in declaration_snapshot.domain_readiness
                if state.status != "ready"
            ),
        },
    )


@rt("/batch/export/{job_id}/xml/setup")
def get(request, job_id: str, session=None):
    """Render the guided BG415A XML setup and readiness review screen."""

    if not _bg415a_xml_export_enabled():
        return _bg415a_xml_export_unavailable()

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Job not found", status_code=404)

    readiness_check = _bg415a_export_readiness_for_job(job)
    return _bg415a_xml_setup_page(
        job,
        readiness_check,
        actor_id=_session_id_from_mapping(session),
        selected_snapshot_id=request.query_params.get("snapshot_id"),
    )


@rt("/batch/export/{job_id}/xml/acknowledgements")
async def post(request, job_id: str, session=None):
    """Durably acknowledge review warnings for one exact approved snapshot."""
    if not _bg415a_xml_export_enabled():
        return _bg415a_xml_export_unavailable()
    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Job not found", status_code=404)
    form = await request.form()
    return_to_setup = _parse_review_bool(form.get("return_to_setup"))
    if return_to_setup and not _parse_review_bool(form.get("acknowledge_draft")):
        return PlainTextResponse("Draft acknowledgement confirmation is required", status_code=422)
    snapshot_id = str(form.get("snapshot_id", "")).strip()
    snapshot_sha256 = str(form.get("snapshot_sha256", "")).strip()
    if not snapshot_id or not snapshot_sha256:
        return PlainTextResponse(
            "snapshot_id and snapshot_sha256 are required",
            status_code=422,
        )
    store = _bg415a_snapshot_export_store()
    try:
        snapshot = store.get_snapshot(snapshot_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
        if snapshot.packet_id != job_id:
            raise PermissionError
        acknowledgement_id = str(form.get("acknowledgement_id", "")).strip() or (
            f"bg415a-ack:{snapshot_id}:{uuid.uuid4().hex}"
        )
        if snapshot.content_sha256 != snapshot_sha256:
            raise ValueError("snapshot hash changed")
        if _bg415a_snapshot_is_stale(job, snapshot):
            raise ValueError("snapshot is stale")
        acknowledgement = store.record_acknowledgement(
            snapshot=snapshot, actor_id=_session_id_from_mapping(session),
            acknowledgement_id=acknowledgement_id,
        )
    except (KeyError, PermissionError, ValueError):
        return PlainTextResponse("Approved declaration snapshot not found or changed", status_code=409)
    if return_to_setup:
        return RedirectResponse(
            url=(
                f"/batch/export/{job_id}/xml/setup?snapshot_id={snapshot_id}"
                f"&acknowledgement_id={acknowledgement.acknowledgement_id}"
            ),
            status_code=303,
        )
    return Response(
        content=json.dumps(
            {
                "acknowledgement_id": acknowledgement.acknowledgement_id,
                "snapshot_id": snapshot_id,
                "approval_id": acknowledgement.approval_id,
            }
        ),
        media_type="application/json", status_code=201,
    )


@rt("/batch/export/{job_id}/xml/snapshots")
async def post(request, job_id: str, session=None):
    """Create and persist an unapproved declaration draft from authoritative reviewed state."""
    if not _bg415a_xml_export_enabled():
        return _bg415a_xml_export_unavailable()
    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Job not found", status_code=404)
    form = await request.form()
    try:
        requested_snapshot_id = str(form.get("snapshot_id", "")).strip() or None
        store = _bg415a_snapshot_export_store()
        if requested_snapshot_id:
            try:
                draft = store.get_snapshot(
                    requested_snapshot_id,
                    owner_id=job.owner_id,
                    tenant_id=job.tenant_id,
                )
                if draft.packet_id != job_id:
                    raise PermissionError("declaration snapshot belongs to another packet")
            except KeyError:
                draft = _build_bg415a_declaration_draft(job, snapshot_id=requested_snapshot_id)
                store.save_snapshot(draft)
        else:
            draft = _build_bg415a_declaration_draft(job)
            store.save_snapshot(draft)
        persisted = store.get_snapshot(
            draft.snapshot_id, owner_id=draft.owner_id, tenant_id=draft.tenant_id
        )
        if persisted.content_sha256 != draft.content_sha256 or persisted.domain_readiness != draft.domain_readiness:
            raise RuntimeError("declaration snapshot did not round-trip exactly")
        draft = persisted
    except (KeyError, PermissionError, RuntimeError, ValueError, TypeError) as exc:
        return PlainTextResponse(f"Declaration snapshot could not be created: {exc}", status_code=409)
    if _parse_review_bool(form.get("return_to_setup")):
        return RedirectResponse(
            url=f"/batch/export/{job_id}/xml/setup?snapshot_id={draft.snapshot_id}",
            status_code=303,
        )
    return Response(content=draft.model_dump_json(), media_type="application/json", status_code=201)


@rt("/batch/export/{job_id}/xml/snapshots/{snapshot_id}/approve")
async def post(request, job_id: str, snapshot_id: str, session=None):
    """Approve one exact declaration draft hash against the current packet ledger."""
    if not _bg415a_xml_export_enabled():
        return _bg415a_xml_export_unavailable()
    job = _authorized_batch_job(job_id, session)
    if not job or job.packet_snapshot_ledger is None:
        return PlainTextResponse("Approved packet snapshot not found", status_code=404)
    form = await request.form()
    expected_hash = str(form.get("snapshot_sha256", "")).strip()
    reason = str(form.get("reason", "Reviewed declaration draft")).strip()
    store = _bg415a_snapshot_export_store()
    try:
        draft = store.get_snapshot(snapshot_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
        if draft.packet_id != job_id or draft.content_sha256 != expected_hash:
            raise ValueError("declaration snapshot changed or belongs to another packet")
        from customs_assistant.batch.domain_dossiers import build_snapshot_bound_domain_dossiers
        if job.packet_review_command_log is None or job.document_bundle is None:
            raise ValueError("review command log and document bundle are required")
        packet = job.packet_snapshot_ledger.current_snapshot
        dossiers = build_snapshot_bound_domain_dossiers(
            snapshot=packet, bundle=job.document_bundle,
            line_ids=tuple(line.line_id for line in draft.normalized_lines),
            group_ids=tuple(group.group_id for group in job.declaration_line_groups),
        )
        approval = store.approve(
            draft, ledger=job.packet_snapshot_ledger,
            command_log=job.packet_review_command_log, dossiers=dossiers,
            duty_result_binding=_bg415a_duty_result_binding(job),
            setup_commands=tuple(job.bg415a_export_state.setup_audit_commands)
            if job.bg415a_export_state is not None else (),
            actor_id=_session_id_from_mapping(session), reason=reason,
            approved_at=datetime.datetime.now(datetime.UTC),
        )
    except (KeyError, PermissionError, ValueError) as exc:
        return PlainTextResponse(f"Declaration approval rejected: {exc}", status_code=409)
    if _parse_review_bool(form.get("return_to_setup")):
        return RedirectResponse(
            url=f"/batch/export/{job_id}/xml/setup?snapshot_id={snapshot_id}",
            status_code=303,
        )
    return Response(content=approval.model_dump_json(), media_type="application/json", status_code=201)


def _build_bg415a_declaration_draft(
    job: BatchJob,
    *,
    snapshot_id: str | None = None,
):
    """Project one immutable declaration draft from current reviewed job contracts."""
    from customs_assistant.batch.domain_dossiers import build_snapshot_bound_domain_dossiers
    from customs_assistant.batch.domain_readiness import (
        DeclarationDownloadMode,
        ReadinessDimension,
    )
    from customs_assistant.misv.bg415a.export_service import _build_bg415a_draft_export
    from customs_assistant.misv.bg415a.snapshot_export import (
        DraftDeclarationSnapshot,
        EvidenceIndex,
        SnapshotReadinessBinding,
        bind_mapper_system_evidence,
        build_bg415a_field_source_map,
        build_xml_lineage_manifest,
    )

    ledger = job.packet_snapshot_ledger
    command_log = job.packet_review_command_log
    bundle = job.document_bundle
    if ledger is None or ledger.active_approval is None or command_log is None or bundle is None:
        raise ValueError("current packet approval, command log, and document bundle are required")
    packet = ledger.current_snapshot
    lines = tuple(_packet_review_declaration_lines(job))
    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=packet, bundle=bundle, line_ids=tuple(line.line_id for line in lines),
        group_ids=tuple(group.group_id for group in job.declaration_line_groups),
    )
    evidence = EvidenceIndex.from_review_state(
        ledger=ledger, command_log=command_log, dossiers=dossiers,
        duty_result_binding=_bg415a_duty_result_binding(job),
        setup_commands=tuple(job.bg415a_export_state.setup_audit_commands)
        if job.bg415a_export_state is not None else (),
        normalized_lines=lines,
    )
    generated_at = datetime.datetime.now(datetime.UTC)
    metadata_profile_data = _bg415a_metadata_profile_payload_for_job(
        job,
        generated_at=generated_at,
    )
    mapping_context = _bg415a_mapping_context_for_job(job)
    rendered = _build_bg415a_draft_export(
        batch_id=job.job_id, lines=lines,
        metadata_profile_data=metadata_profile_data,
        mapping_context=mapping_context,
        acknowledge_review=True, generated_at=generated_at,
    )
    if rendered.xml_bytes is None:
        raise ValueError("BG415A mapping or XSD validation failed")
    evidence = bind_mapper_system_evidence(evidence, rendered.xml_bytes)
    canonical_readiness = _canonical_bg415a_readiness_for_job(
        job,
        rendered,
        xsd_validation=rendered.xsd_validation,
    )
    if canonical_readiness is None:
        raise ValueError("Canonical declaration readiness is unavailable")
    download_gate = canonical_readiness.download_readiness(
        DeclarationDownloadMode.REVIEW_DRAFT,
        acknowledged=True,
    )
    if not download_gate.can_download:
        blocked = ", ".join(item.value for item in download_gate.blocking_dimensions)
        raise ValueError(f"Review-draft XML is blocked by: {blocked}")
    readiness = tuple(
        SnapshotReadinessBinding(
            dimension=state.dimension.value,
            status=state.status.value,
            check_version=state.check_version,
            input_snapshot_id=state.input_snapshot_id,
            input_snapshot_sha256=state.input_snapshot_sha256,
        )
        for state in canonical_readiness.dimensions
    )
    required = ("bg415a_mapping", "xsd")
    return DraftDeclarationSnapshot.build(
        snapshot_id=snapshot_id or f"declaration:{job.job_id}:{uuid.uuid4().hex}", packet_id=job.job_id,
        owner_id=job.owner_id, tenant_id=job.tenant_id,
        packet_snapshot_id=packet.snapshot_id, packet_snapshot_sha256=packet.content_sha256,
        normalized_lines=lines,
        metadata_profile_data=metadata_profile_data or {},
        mapping_context=mapping_context, domain_readiness=readiness,
        required_domains=required, product_mode="review_draft", evidence_index=evidence,
        lineage=build_xml_lineage_manifest(
            rendered.xml_bytes, evidence_index=evidence,
            field_source_map=build_bg415a_field_source_map(
                rendered.xml_bytes, evidence_index=evidence,
                line_ids=tuple(line.line_id for line in lines),
            ),
        ),
        code_list_versions={
            "taric": canonical_readiness.state_for(ReadinessDimension.TARIC_NTM).status.value,
        },
        rule_versions={"mapping": "BG415A.approved_snapshot_mapping.v2"},
    )


def _bg415a_duty_result_binding(job: BatchJob):
    """Bind the authoritative duty artifacts to an explicit domain approval command."""
    import hashlib
    from customs_assistant.misv.bg415a.snapshot_export import DutyResultBinding

    ledger = job.packet_snapshot_ledger
    command_log = job.packet_review_command_log
    if ledger is None or command_log is None or not job.declaration_taric_enrichments:
        raise ValueError("accepted duty result is required")
    command = next(
        (item for item in reversed(command_log.commands)
         if item.command_type.value == "approve_domain" and item.target_id == "duty"),
        None,
    )
    if command is None:
        raise ValueError("duty result lacks an acceptance command")
    payload = {
        "taric_enrichments": [item.model_dump(mode="json") for item in job.declaration_taric_enrichments]
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    packet = ledger.current_snapshot
    return DutyResultBinding(
        result_id=f"duty:{hashlib.sha256(canonical.encode()).hexdigest()}", payload=payload,
        input_snapshot_id=packet.snapshot_id, input_snapshot_sha256=packet.content_sha256,
        accepted_by=command.actor_id, acceptance_command_id=command.command_id,
    )


@rt("/batch/export/{job_id}/xml/setup")
async def post(request, job_id: str, session=None):
    """Save reviewer-entered BG415A setup values for a batch job."""

    if not _bg415a_xml_export_enabled():
        return _bg415a_xml_export_unavailable()

    from pydantic import ValidationError

    from customs_assistant.misv.bg415a.export_state import (
        Bg415ASetupAuditCommand,
        Bg415AProfileStore,
        merge_bg415a_state_values,
    )
    from customs_assistant.misv.bg415a.job_adapter import bg415a_export_state_for_job

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Job not found", status_code=404)

    form = dict(await request.form())
    state = bg415a_export_state_for_job(job)
    profile_store = Bg415AProfileStore(owner_id=_session_id_from_mapping(session))
    selected_profile_id = _clean_optional_text(str(form.get("selected_profile_id", "")))
    try:
        stored_profile_list = profile_store.load()
    except (OSError, ValueError, ValidationError):
        stored_profile_list = []
    stored_profiles = {profile.profile_id: profile for profile in stored_profile_list}
    if selected_profile_id and selected_profile_id in stored_profiles:
        applying_stored_profile = selected_profile_id != state.selected_profile_id
        state = state.model_copy(
            update={
                "selected_profile_id": selected_profile_id,
                "reviewer_profile": stored_profiles[selected_profile_id],
            }
        )
        if applying_stored_profile:
            for key in tuple(form):
                if key.startswith(
                    (
                        "sender",
                        "recipient",
                        "declarant_",
                        "importer_",
                        "exporter_",
                        "representative_",
                    )
                ):
                    form.pop(key, None)
            form.pop("profile_label", None)
            form.pop("lodging_office_code", None)
            form.pop("lodging_office_country", None)
    updated_state = merge_bg415a_state_values(state, form)
    actor_id = _session_id_from_mapping(session)
    occurred_at = datetime.datetime.now(datetime.UTC)
    setup_commands = list(updated_state.setup_audit_commands)
    ignored_keys = {"save_profile", "selected_profile_id", "acknowledge_review"}
    for field_key, value in sorted(form.items()):
        if field_key in ignored_keys or not str(value).strip():
            continue
        value_digest = hashlib.sha256(str(value).strip().encode()).hexdigest()
        setup_commands.append(
            Bg415ASetupAuditCommand(
                command_id=f"bg415a-setup:{job_id}:{uuid.uuid4().hex}",
                actor_id=actor_id,
                field_key=field_key,
                value_sha256=value_digest,
                occurred_at=occurred_at,
            )
        )
    job.bg415a_export_state = updated_state.model_copy(
        update={"setup_audit_commands": tuple(setup_commands)}
    )
    if _parse_review_bool(form.get("save_profile")) is True:
        profile_store.upsert(job.bg415a_export_state.reviewer_profile)
    batch_processor.save_authorized_job(job)
    return RedirectResponse(url=f"/batch/export/{job_id}/xml/setup", status_code=303)


@rt("/batch/export/{job_id}/xml/readiness")
def get(job_id: str, session=None):
    """Return BG415A draft XML readiness JSON without generating XML bytes."""

    if not _bg415a_xml_export_enabled():
        return _bg415a_xml_export_unavailable()

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Job not found", status_code=404)

    readiness_check = _bg415a_export_readiness_for_job(job)
    canonical = _canonical_bg415a_readiness_for_job(job, readiness_check)
    status_code = 200 if canonical is not None and canonical.download_readiness(
        DeclarationDownloadMode.REVIEW_DRAFT,
        acknowledged=_bg415a_saved_acknowledgement_for_job(job),
    ).can_download else 409
    return Response(
        content=(canonical or readiness_check.audit_metadata).model_dump_json(indent=2),
        media_type="application/json",
        status_code=status_code,
    )


def _bg415a_export_readiness_for_job(job: BatchJob):
    """Build BG415A readiness JSON from the current in-memory batch job."""

    from customs_assistant.misv.bg415a.export_service import (
        check_bg415a_draft_export_readiness,
    )

    return check_bg415a_draft_export_readiness(
        batch_id=job.job_id,
        lines=_packet_review_declaration_lines(job),
        metadata_profile_data=_bg415a_metadata_profile_payload_for_job(job),
        mapping_context=_bg415a_mapping_context_for_job(job),
    )


def _canonical_bg415a_readiness_for_job(job: BatchJob, readiness_check, *, xsd_validation=None):
    """Merge BG415A mapper/XSD checks into the one packet readiness response."""

    from customs_assistant.batch.domain_readiness import (
        adapt_bg415a,
        preserve_current_snapshot_readiness,
        replace_readiness_states,
    )

    prior_aggregate = job.domain_readiness
    aggregate = prior_aggregate
    ledger = job.packet_snapshot_ledger
    if ledger is not None:
        snapshot = ledger.current_snapshot
        # Reviewer approvals can change while the immutable packet snapshot
        # remains the same.  Always rebuild so XML gating consumes the latest
        # exact, snapshot-bound approvals instead of a cached producer state.
        aggregate = build_batch_job_readiness(job, snapshot)
        aggregate = preserve_current_snapshot_readiness(aggregate, prior_aggregate)
        job.domain_readiness = aggregate
    if aggregate is None:
        return None
    if xsd_validation is None:
        xsd_validation = getattr(readiness_check, "xsd_validation", None)
    return replace_readiness_states(
        aggregate,
        adapt_bg415a(
            readiness_check.readiness,
            xsd_validation=xsd_validation,
            snapshot_id=aggregate.input_snapshot_id,
            snapshot_sha256=aggregate.input_snapshot_sha256,
        ),
    )


def _bg415a_snapshot_export_store():
    """Return the durable approved-snapshot/export-attempt store."""

    from customs_assistant.misv.bg415a.snapshot_export import Bg415ASnapshotExportStore

    repository = getattr(batch_processor, "job_repository", None)
    path = getattr(repository, "path", None)
    if not path:
        raise RuntimeError("BG415A snapshots require the authoritative durable job repository")
    return Bg415ASnapshotExportStore(path)


def _misv_release_activation_store():
    """Return the durable active-MISV-release pointer store."""

    from customs_assistant.misv.release_manifest import MisvReleaseActivationStore

    repository = getattr(batch_processor, "job_repository", None)
    path = getattr(repository, "path", None)
    if not path:
        raise RuntimeError("MISV release activation requires the authoritative durable repository")
    return MisvReleaseActivationStore(path)


def _bg415a_metadata_profile_payload_for_job(
    job: BatchJob,
    *,
    generated_at: datetime.datetime | None = None,
) -> Mapping[str, object] | None:
    """Return BG415A metadata derived from reviewed BATCH state."""

    from customs_assistant.misv.bg415a.job_adapter import (
        build_bg415a_metadata_profile_payload_for_job,
    )


    return build_bg415a_metadata_profile_payload_for_job(
        job,
        generated_at=generated_at,
    )


def _bg415a_mapping_context_for_job(job: BatchJob):
    """Return supplemental BG415A mapper context derived from BATCH state."""

    from customs_assistant.misv.bg415a.job_adapter import (
        build_bg415a_mapping_context_for_job,
    )

    return build_bg415a_mapping_context_for_job(job)


def _bg415a_saved_acknowledgement_for_job(job: BatchJob) -> bool:
    """Return whether the reviewer saved the draft acknowledgement on the job."""

    state = getattr(job, "bg415a_export_state", None)
    return bool(getattr(state, "acknowledgement_recorded", False))


def _bg415a_upstream_domains_are_ready(canonical_readiness) -> bool:
    """Return whether every workflow domain owned by steps 1-3 is ready."""

    if canonical_readiness is None:
        return False
    from customs_assistant.batch.domain_readiness import (
        ReadinessDimension,
        ReadinessStatus,
    )

    required = (
        ReadinessDimension.EXTRACTION,
        ReadinessDimension.TRIAGE_SEGMENTATION,
        ReadinessDimension.PACKET_COMPLETENESS,
        ReadinessDimension.REVIEW,
        ReadinessDimension.DECLARATION_LINES,
        ReadinessDimension.CLASSIFICATION,
        ReadinessDimension.ORIGIN,
        ReadinessDimension.VALUATION,
        ReadinessDimension.DUTY,
        ReadinessDimension.TARIC_NTM,
    )
    try:
        return all(
            canonical_readiness.state_for(dimension).status is ReadinessStatus.READY
            for dimension in required
        )
    except (AttributeError, StopIteration):
        return False


def _bg415a_upstream_gate_page(job: BatchJob) -> object:
    """Render a single safe return path when earlier workflow work remains."""

    return Div(
        WorkflowHeader("declaration", job_id=job.job_id, job=job),
        Div(
            Div(
                I(
                    cls="bi bi-exclamation-triangle-fill",
                    style="font-size:28px; color:#B45309;",
                    aria_hidden="true",
                ),
                H2(
                    "Има нерешени проблеми в предходни стъпки.",
                    style="font-size:20px; color:#0F172A; margin:16px 0 8px;",
                ),
                P(
                    "Върнете се към класификацията и стойността, за да ги разрешите преди генериране на XML.",
                    style="font-size:14px; color:#475569; margin:0 0 20px;",
                ),
                A(
                    I(cls="bi bi-arrow-left me-2", aria_hidden="true"),
                    "Върни се към Класификация и Стойност",
                    href=f"/batch/review/{job.job_id}",
                    cls="btn btn-primary",
                ),
                style=(
                    "max-width:640px; margin:64px auto; padding:32px; text-align:center; "
                    "background:#FFFFFF; border:1px solid #E2E8F0; border-radius:8px; "
                    "box-shadow:0 1px 2px rgba(0,0,0,.05);"
                ),
                data_bg415a_upstream_gate="true",
            ),
            cls="workflow-content",
        ),
        cls="batch-container animate-in",
    )


def _bg415a_xml_setup_page(
    job: BatchJob,
    readiness_check,
    *,
    actor_id: str,
    selected_snapshot_id: str | None = None,
) -> object:
    """Render the BG415A setup work surface."""

    from customs_assistant.misv.bg415a.job_adapter import (
        bg415a_export_state_for_job,
        build_bg415a_field_source_records,
    )
    from customs_assistant.misv.bg415a.readiness_view import build_bg415a_readiness_view

    state = bg415a_export_state_for_job(job)
    if job.bg415a_export_state is None:
        job.bg415a_export_state = state
    field_sources = build_bg415a_field_source_records(job)
    readiness_view = build_bg415a_readiness_view(
        readiness_check.readiness,
        field_sources=field_sources,
    )
    invalid_input_names = _bg415a_invalid_input_names(readiness_view)
    canonical_readiness = _canonical_bg415a_readiness_for_job(job, readiness_check)
    can_create_snapshot = readiness_view.can_download and canonical_readiness is not None and (
        canonical_readiness.download_readiness(
            DeclarationDownloadMode.REVIEW_DRAFT,
            acknowledged=True,
        ).can_download
    )
    if not _bg415a_upstream_domains_are_ready(canonical_readiness):
        return _bg415a_upstream_gate_page(job)

    return Div(
        WorkflowHeader("declaration", job_id=job.job_id, job=job),
        Div(
            Div(
                Div(
                    Div(
                        Span(
                            "Всички данни от предходните стъпки са потвърдени",
                            style=_bg415a_status_style("ready_for_draft_export"),
                            cls="me-2",
                        ),
                        Span(
                            "Попълнете липсващите данни за декларацията и запазете настройките.",
                            style="color:#334155; font-size:14px;",
                        ),
                        cls="d-flex align-items-center gap-2 flex-wrap",
                    ),
                    cls="d-flex justify-content-between align-items-start gap-3 mb-3",
                ),
                A(
                    I(cls="bi bi-arrow-left me-2", aria_hidden="true"),
                    "Върни се към Класификация и Стойност",
                    href=f"/batch/review/{job.job_id}",
                    cls="btn btn-outline-secondary btn-sm mb-3",
                ),
                _bg415a_declaration_snapshot_panel(
                    job,
                    actor_id=actor_id,
                    selected_snapshot_id=selected_snapshot_id,
                    can_create_snapshot=can_create_snapshot,
                    blocking_count=readiness_view.blocking_count,
                ),
                Form(
                    Div(
                        _bg415a_profile_panel(
                            state,
                            _bg415a_stored_profiles(job.owner_id),
                            invalid_input_names=invalid_input_names,
                        ),
                        _bg415a_declaration_panel(
                            job,
                            state,
                            invalid_input_names=invalid_input_names,
                        ),
                        _bg415a_procedure_panel(
                            state,
                            invalid_input_names=invalid_input_names,
                        ),
                        _bg415a_line_items_panel(job),
                        cls="d-flex flex-column gap-3",
                    ),
                    Div(
                        Label(
                            Input(
                                type="checkbox",
                                name="acknowledge_review",
                                value="true",
                                checked=state.acknowledgement_recorded,
                                cls="form-check-input me-2",
                            ),
                            "Разбирам, че това е неподписана локална чернова, а не митническо подаване.",
                            cls="form-check-label",
                        ),
                        Button(
                            I(cls="bi bi-save me-2"),
                            "Запази настройките",
                            type="submit",
                            id="bg415a-save-setup",
                            disabled=bool(invalid_input_names),
                            aria_disabled="true" if invalid_input_names else "false",
                            cls=(
                                "btn btn-primary opacity-50"
                                if invalid_input_names
                                else "btn btn-primary"
                            ),
                            style=(
                                "cursor:not-allowed;"
                                if invalid_input_names
                                else ""
                            ),
                        ),
                        cls="d-flex justify-content-between align-items-center mt-3",
                    ),
                    _bg415a_inline_validation_script(),
                    id="bg415a-setup-form",
                    method="post",
                    action=f"/batch/export/{job.job_id}/xml/setup",
                ),
                style=(
                    "background:#FFFFFF; border:1px solid #E2E8F0; "
                    "border-radius:8px; padding:24px; box-shadow:0 1px 2px rgba(0,0,0,.05);"
                ),
            ),
            cls="workflow-content",
        ),
        cls="batch-container animate-in",
    )


def _bg415a_declaration_snapshot_panel(
    job: BatchJob,
    *,
    actor_id: str,
    selected_snapshot_id: str | None,
    can_create_snapshot: bool,
    blocking_count: int,
) -> object:
    """Render the immutable BG415A snapshot, approval, and download sequence."""

    try:
        store = _bg415a_snapshot_export_store()
        snapshots = store.snapshots_for_packet(
            job.job_id,
            owner_id=job.owner_id,
            tenant_id=job.tenant_id,
        )
    except (OSError, RuntimeError, ValueError):
        snapshots = ()
        store = None
    selected = next(
        (snapshot for snapshot in snapshots if snapshot.snapshot_id == selected_snapshot_id),
        snapshots[0] if snapshots else None,
    )
    history = [
        Li(
            A(
                snapshot.snapshot_id,
                href=(
                    f"/batch/export/{job.job_id}/xml/setup?snapshot_id="
                    f"{snapshot.snapshot_id}"
                ),
            ),
            Span(
                " текуща" if not _bg415a_snapshot_is_stale(job, snapshot) else " остаряла",
                cls="text-muted ms-2",
            ),
            cls="small",
        )
        for snapshot in snapshots
    ]
    new_snapshot_id = f"declaration:{job.job_id}:{uuid.uuid4().hex}"
    creation_action = (
        Form(
            Input(type="hidden", name="snapshot_id", value=new_snapshot_id),
            Input(type="hidden", name="return_to_setup", value="true"),
            Button(
                I(cls="bi bi-plus-circle me-2"),
                "Създай XML чернова",
                type="submit",
                cls="btn btn-primary btn-sm",
            ),
            method="post",
            action=f"/batch/export/{job.job_id}/xml/snapshots",
            cls="d-inline",
        )
        if can_create_snapshot
        else Div(
            Strong(
                f"XML черновата е недостъпна — остават {blocking_count} задължителни полета"
            ),
            A("Попълни полетата", href="#bg415a-profile", cls="small ms-2"),
            cls="alert alert-warning py-2 mb-3",
            role="status",
        )
    )
    details: list[object] = [
        H3("XML чернови на декларацията", cls="h6 mb-2"),
        P(
            "Само неподписана локална чернова. Създаването, одобряването или изтеглянето не я подава към МИСВ.",
            cls="small text-muted mb-3",
        ),
        creation_action,
    ]
    if history:
        details.append(Ul(*history, cls="mb-3 ps-3"))
    if selected is not None and store is not None:
        stale = _bg415a_snapshot_is_stale(job, selected)
        header = selected.metadata_profile_data.get("message_header", {})
        created_at = header.get("preparation_date_and_time") if isinstance(header, dict) else None
        details.extend(
            [
                Div(
                    Strong("Избрана чернова"),
                    P(selected.snapshot_id, cls="font-monospace small mb-1"),
                    P(selected.content_sha256, cls="font-monospace small mb-1"),
                    P(
                        f"Създадена: {created_at or 'записана в неизменна чернова'} · "
                        f"Изходен пакет: {selected.packet_snapshot_id} · "
                        f"Редове: {len(selected.normalized_lines)}",
                        cls="small text-muted mb-2",
                    ),
                    cls="border rounded p-3 mb-3",
                )
            ]
        )
        if stale:
            details.append(
                Div(
                    "Тази чернова е остаряла спрямо текущия прегледан пакет. Създайте и одобрете нова.",
                    cls="alert alert-warning py-2",
                    role="status",
                )
            )
        else:
            approval = store.active_approval(selected)
            if approval is None:
                details.append(
                    Form(
                        Input(type="hidden", name="snapshot_sha256", value=selected.content_sha256),
                        Input(type="hidden", name="reason", value="Reviewer approved declaration draft"),
                        Input(type="hidden", name="return_to_setup", value="true"),
                        Button("Одобри тази XML чернова", type="submit", cls="btn btn-outline-primary btn-sm"),
                        method="post",
                        action=(
                            f"/batch/export/{job.job_id}/xml/snapshots/"
                            f"{selected.snapshot_id}/approve"
                        ),
                        cls="mb-3",
                    )
                )
            else:
                details.append(
                    P(
                        f"Одобрена от {approval.actor_id} на {approval.approved_at.isoformat()}",
                        cls="small text-success",
                    )
                )
                acknowledgement = store.latest_acknowledgement(
                    snapshot=selected,
                    actor_id=actor_id,
                )
                if acknowledgement is None:
                    details.append(
                        Form(
                            Input(type="hidden", name="snapshot_id", value=selected.snapshot_id),
                            Input(type="hidden", name="snapshot_sha256", value=selected.content_sha256),
                            Input(
                                type="hidden",
                                name="acknowledgement_id",
                                value=f"bg415a-ack:{selected.snapshot_id}:{uuid.uuid4().hex}",
                            ),
                            Input(type="hidden", name="return_to_setup", value="true"),
                            Label(
                                Input(
                                    type="checkbox",
                                    name="acknowledge_draft",
                                    value="true",
                                    required=True,
                                    cls="form-check-input me-2",
                                ),
                                "Потвърждавам, че това е неподписана локална чернова, а не митническо подаване.",
                                cls="form-check-label small",
                            ),
                            Button("Потвърди статуса на черновата", type="submit", cls="btn btn-outline-primary btn-sm ms-2"),
                            method="post",
                            action=f"/batch/export/{job.job_id}/xml/acknowledgements",
                            cls="mb-3",
                        )
                    )
                else:
                    details.extend(
                        [
                            P(
                                f"Потвърдена от {acknowledgement.actor_id} на {acknowledgement.created_at.isoformat()}",
                                cls="small text-success",
                            ),
                            A(
                                "Изтегли неподписаната BG415A чернова",
                                href=(
                                    f"/batch/export/{job.job_id}/xml?snapshot_id={selected.snapshot_id}"
                                    f"&acknowledgement_id={acknowledgement.acknowledgement_id}"
                                ),
                                cls="btn btn-primary btn-sm",
                            ),
                        ]
                    )
    return Div(*details, id="bg415a-snapshot-workflow", cls="border rounded p-3 mb-4")


def _bg415a_snapshot_is_stale(job: BatchJob, snapshot: object) -> bool:
    """Return whether a snapshot differs from current packet or declaration setup state."""

    ledger = getattr(job, "packet_snapshot_ledger", None)
    if ledger is None or getattr(ledger, "active_approval", None) is None:
        return True
    try:
        current = ledger.current_snapshot
    except (AttributeError, ValueError):
        return True
    if (
        getattr(snapshot, "packet_snapshot_id", None) != current.snapshot_id
        or getattr(snapshot, "packet_snapshot_sha256", None) != current.content_sha256
    ):
        return True
    try:
        snapshot_metadata = snapshot.metadata_profile_data
        message_header = snapshot_metadata.get("message_header", {})
        generated_at = datetime.datetime.fromisoformat(
            str(message_header["preparation_date_and_time"])
        )
        snapshot_mapping = snapshot.mapping_context
        current_metadata = _bg415a_metadata_profile_payload_for_job(
            job,
            generated_at=generated_at,
        )
        current_mapping = _bg415a_mapping_context_for_job(job)
        if current_metadata is None:
            return True
        current_inputs = {
            "metadata": current_metadata,
            "mapping_context": current_mapping.model_dump(mode="json"),
        }
        snapshot_inputs = {
            "metadata": snapshot_metadata,
            "mapping_context": snapshot_mapping.model_dump(mode="json"),
        }
    except (AttributeError, KeyError, TypeError, ValueError):
        return True
    return hashlib.sha256(
        json.dumps(current_inputs, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest() != hashlib.sha256(
        json.dumps(snapshot_inputs, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def _bg415a_stored_profiles(owner_id: str) -> list[object]:
    """Load local BG415A profiles without blocking the setup UI on store errors."""

    from pydantic import ValidationError

    from customs_assistant.misv.bg415a.export_state import Bg415AProfileStore

    try:
        return list(Bg415AProfileStore(owner_id=owner_id).load())
    except (OSError, ValueError, ValidationError):
        return []


def _bg415a_readiness_panel(readiness_view) -> object:
    """Render grouped BG415A readiness blockers and warnings."""

    xsd_notice = P(
        "Local XSD validation checks XML structure only; it does not mean Bulgarian Customs accepted the declaration.",
        style="color:#92400E; font-size:12px; margin:8px 0 0;",
    )
    if not readiness_view.sections:
        return Div(
            H3("Readiness", style="font-size:16px; font-weight:700; color:#0F172A;"),
            P("No blocking readiness issues were found.", style="color:#166534; margin:0;"),
            xsd_notice,
            id="bg415a-readiness",
            style=_bg415a_panel_style(),
        )
    return Div(
        H3("Readiness", style="font-size:16px; font-weight:700; color:#0F172A;"),
        P(
            f"{readiness_view.blocking_count} blockers, {readiness_view.review_count} review items",
            style="color:#64748B; font-size:13px; margin-bottom:16px;",
        ),
        xsd_notice,
        *[
            Div(
                H4(section.title, style="font-size:14px; font-weight:700; color:#334155;"),
                *[_bg415a_issue_row(issue) for issue in section.issues],
                style="border-top:1px solid #E2E8F0; padding-top:12px; margin-top:12px;",
            )
            for section in readiness_view.sections
        ],
        id="bg415a-readiness",
        style=_bg415a_panel_style(),
    )


def _bg415a_domain_readiness_panel(readiness) -> object:
    """Render every canonical declaration domain on the XML work surface."""

    labels = {
        "extraction": "Extraction",
        "triage_segmentation": "Document triage / segmentation",
        "packet_completeness": "Packet completeness",
        "review": "Packet review",
        "declaration_lines": "Declaration lines",
        "classification": "Classification",
        "origin": "Origin",
        "valuation": "Valuation",
        "duty": "Duty",
        "taric_ntm": "TARIC / NTM",
        "bg415a_mapping": "BG415A mapping",
        "xsd": "XSD validation",
        "external_business_rules": "External business rules",
    }
    rows = []
    for state in readiness.dimensions:
        dimension = state.dimension.value
        status = state.status.value
        status_label = status.replace("_", " ").capitalize()
        if state.issues:
            details = [
                Div(
                    P(issue.reason, style="margin:4px 0 0; color:#334155; font-size:12px;"),
                    *(
                        [P(issue.reviewer_action, style="margin:2px 0 0; color:#64748B; font-size:12px;")]
                        if issue.reviewer_action
                        else []
                    ),
                )
                for issue in state.issues
            ]
        elif status == "not_checked":
            details = [
                P(
                    "Check has not run. Acknowledgement does not mark an unchecked domain ready.",
                    style="margin:4px 0 0; color:#64748B; font-size:12px;",
                )
            ]
        else:
            details = []
        rows.append(
            Div(
                Div(
                    Span(labels.get(dimension, dimension.replace("_", " ").title()), style="font-weight:700;"),
                    Span(status_label, style=_bg415a_status_style(status)),
                    cls="d-flex justify-content-between gap-2",
                ),
                *details,
                style="padding:10px 0; border-bottom:1px solid #E2E8F0;",
            )
        )
    return Div(
        H3("Declaration domain readiness", style="font-size:16px; font-weight:700; color:#0F172A;"),
        P(
            "Canonical snapshot-bound status used by BATCH review and XML export.",
            style="color:#64748B; font-size:13px; margin-bottom:12px;",
        ),
        *rows,
        id="bg415a-domain-readiness",
        style=_bg415a_panel_style(),
    )


def _bg415a_issue_row(issue) -> object:
    colors = (
        ("#FEE2E2", "#991B1B")
        if issue.severity == "blocking"
        else ("#FEF9C3", "#854D0E")
    )
    return Div(
        Div(
            Span(issue.label, style="font-weight:700; color:#0F172A;"),
            Span(
                issue.severity.replace("_", " ").title(),
                style=(
                    f"background:{colors[0]}; color:{colors[1]}; border-radius:6px; "
                    "padding:2px 8px; font-size:12px; font-weight:600;"
                ),
            ),
            cls="d-flex justify-content-between gap-2",
        ),
        P(issue.message, style="margin:6px 0 0; color:#334155; font-size:13px;"),
        P(issue.why_it_matters, style="margin:4px 0 0; color:#64748B; font-size:12px;"),
        A(issue.action_label, href=issue.action_target, style="font-size:12px; color:#2563EB;"),
        style="padding:12px 0; border-bottom:1px solid #E2E8F0;",
    )


def _bg415a_invalid_input_names(readiness_view) -> set[str]:
    """Map blocking BG415A paths to the exact editable setup inputs."""

    path_to_input = {
        "BG415A/Sender": "sender",
        "BG415A/SenderCode": "sender_code",
        "BG415A/Recipient": "recipient",
        "BG415A/RecipientCode": "recipient_code",
        "BG415A/IntConRef": "message_id",
        "BG415A/DECHEA/Lrn": "lrn",
        "BG415A/DECHEA/InvoiceCurrency": "invoice_currency",
        "BG415A/DECHEA/DeclarationCode": "declaration_code",
        "BG415A/DECHEA/DeclarationType": "declaration_type",
        "BG415A/CUSDEC/DECLARANT": "declarant_tin",
        "BG415A/CUSDEC/DECLARANT/TIN": "declarant_tin",
        "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER": "importer_tin",
        "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/TIN": "importer_tin",
        "BG415A/CUSDEC/EXPORTER/TIN": "exporter_tin",
        "party_metadata.exporter_tin": "exporter_tin",
        "BG415A/CUSDEC/LODGINGOFFICE": "lodging_office_code",
        "BG415A/CUSDEC/LODGINGOFFICE/CustOfficeCode": "lodging_office_code",
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure": "requested_procedure",
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure/AdditionalProcedure": "additional_procedures",
    }
    return {
        input_name
        for section in readiness_view.sections
        for issue in section.issues
        if issue.severity == "blocking"
        for input_name in [path_to_input.get(issue.field_path)]
        if input_name is not None
    }


def _bg415a_profile_panel(
    state,
    stored_profiles: list[object],
    *,
    invalid_input_names: set[str] | None = None,
) -> object:
    profile = state.reviewer_profile
    invalid = invalid_input_names or set()
    return Div(
        H3("Профил и страни", style="font-size:16px; font-weight:700; color:#0F172A;"),
        Div(
            Label(
                "Запазен профил",
                cls="form-label",
                style="font-size:12px; color:#64748B; font-weight:600;",
            ),
            Select(
                Option("Текущи стойности за пакета", value=""),
                *[
                    Option(
                        getattr(stored_profile, "label", "Запазен профил"),
                        value=getattr(stored_profile, "profile_id", ""),
                        selected=(
                            getattr(stored_profile, "profile_id", "")
                            == state.selected_profile_id
                        ),
                    )
                    for stored_profile in stored_profiles
                ],
                name="selected_profile_id",
                cls="form-select form-select-sm",
                style="border-radius:6px;",
            ),
            P(
                "Изберете запазен профил и запазете настройките, за да го приложите към пакета.",
                style="font-size:12px; color:#64748B; margin:6px 0 12px;",
            ),
        ),
        Input(type="hidden", name="profile_id", value=profile.profile_id),
        Div(
            _bg415a_input("Име на профила", "profile_label", profile.label),
            _bg415a_input("Изпращач", "sender", profile.sender, invalid="sender" in invalid),
            _bg415a_input("Код на изпращача", "sender_code", profile.sender_code, invalid="sender_code" in invalid),
            _bg415a_input("Получател", "recipient", profile.recipient, invalid="recipient" in invalid),
            _bg415a_input("Код на получателя", "recipient_code", profile.recipient_code, invalid="recipient_code" in invalid),
            _bg415a_input("Име на декларатора", "declarant_name", profile.declarant.name),
            _bg415a_input("TIN/EORI на декларатора", "declarant_tin", profile.declarant.tin, invalid="declarant_tin" in invalid),
            _bg415a_input("Име на вносителя", "importer_name", profile.importer.name),
            _bg415a_input("TIN/EORI на вносителя", "importer_tin", profile.importer.tin, invalid="importer_tin" in invalid),
            _bg415a_input("Име на износителя", "exporter_name", profile.exporter.name),
            _bg415a_input("TIN/EORI на износителя", "exporter_tin", profile.exporter.tin, invalid="exporter_tin" in invalid),
            _bg415a_input("TIN/EORI на представителя", "representative_tin", profile.representative.tin),
            style="display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:12px;",
        ),
        Label(
            Input(type="checkbox", name="save_profile", value="true", cls="form-check-input me-2"),
            "Запази като локален профил за повторна употреба",
            cls="form-check-label mt-3",
        ),
        id="bg415a-profile",
        style=_bg415a_panel_style(),
    )


def _bg415a_declaration_panel(
    job: BatchJob,
    state,
    *,
    invalid_input_names: set[str] | None = None,
) -> object:
    currency = state.invoice_currency or _first_line_currency(job)
    invalid = invalid_input_names or set()
    return Div(
        H3("Настройки на декларацията", style="font-size:16px; font-weight:700; color:#0F172A;"),
        Div(
            _bg415a_input("LRN (потвърдена RBG007 референция)", "lrn", state.lrn, invalid="lrn" in invalid),
            _bg415a_input("Идентификатор на съобщението", "message_id", state.message_id, invalid="message_id" in invalid),
            _bg415a_input("Валута на фактурата", "invoice_currency", currency, invalid="invoice_currency" in invalid),
            _bg415a_input("Код на митническото учреждение", "lodging_office_code", state.lodging_office_code or state.reviewer_profile.lodging_office_code, invalid="lodging_office_code" in invalid),
            _bg415a_input("Държава на митническото учреждение", "lodging_office_country", state.lodging_office_country or state.reviewer_profile.lodging_office_country),
            _bg415a_input("Инкотерм", "delivery_incoterm", state.delivery_incoterm),
            _bg415a_input("Място по Инкотерм", "delivery_place", state.delivery_place),
            _bg415a_input("Вид транспорт", "transport_mode", state.transport_mode),
            _bg415a_input("Транспортна референция", "transport_reference", state.transport_reference),
            style="display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:12px;",
        ),
        id="bg415a-declaration",
        style=_bg415a_panel_style(),
    )


def _bg415a_procedure_panel(
    state,
    *,
    invalid_input_names: set[str] | None = None,
) -> object:
    template = state.procedure_template
    invalid = invalid_input_names or set()
    return Div(
        H3("Процедура", style="font-size:16px; font-weight:700; color:#0F172A;"),
        Div(
            _bg415a_input("Код на декларацията", "declaration_code", template.declaration_code, invalid="declaration_code" in invalid),
            _bg415a_input("Тип на декларацията", "declaration_type", template.declaration_type, invalid="declaration_type" in invalid),
            _bg415a_input("Допълнителен тип", "additional_declaration_type", template.additional_declaration_type),
            _bg415a_input("Заявена процедура", "requested_procedure", template.requested_procedure, invalid="requested_procedure" in invalid),
            _bg415a_input("Предходна процедура", "previous_procedure", template.previous_procedure),
            _bg415a_input("Допълнителни процедури", "additional_procedures", ", ".join(template.additional_procedures), invalid="additional_procedures" in invalid),
            style="display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); gap:12px;",
        ),
        id="bg415a-procedure",
        style=_bg415a_panel_style(),
    )


def _bg415a_line_items_panel(job: BatchJob) -> object:
    lines = _packet_review_declaration_lines(job)
    return Div(
        H3("Стокови редове", style="font-size:16px; font-weight:700; color:#0F172A;"),
        Table(
            Thead(
                Tr(
                    *[
                        Th(label, style="font-size:12px; color:#64748B; padding:8px;")
                        for label in ("Ред", "Описание", "ТАРИК", "Бруто", "Опаковки", "Стойност", "Произход")
                    ]
                )
            ),
            Tbody(
                *[
                    Tr(
                        Td(line.line_id, style="padding:8px; font-family:monospace;"),
                        Td(line.description, style="padding:8px;"),
                        Td(line.hs_code or "Липсва", style=_bg415a_cell_style(bool(line.hs_code))),
                        Td(line.gross_mass or "Липсва", style=_bg415a_cell_style(bool(line.gross_mass))),
                        Td(
                            " ".join(part for part in (line.package_count, line.package_type) if part) or "Липсва",
                            style=_bg415a_cell_style(bool(line.package_type)),
                        ),
                        Td(f"{line.value or 'Липсва'} {line.currency or ''}".strip(), style=_bg415a_cell_style(bool(line.value))),
                        Td(line.origin_country or "Липсва", style=_bg415a_cell_style(bool(line.origin_country))),
                    )
                    for line in lines
                ]
            ),
            cls="table table-sm align-middle mb-0",
        ),
        id="bg415a-line-items",
        style=_bg415a_panel_style(),
    )


def _bg415a_input(
    label: str,
    name: str,
    value: object | None,
    *,
    invalid: bool = False,
) -> object:
    return Div(
        Label(label, cls="form-label", style="font-size:12px; color:#64748B; font-weight:600;"),
        Input(
            type="text",
            name=name,
            value="" if value is None else str(value),
            required=invalid,
            aria_invalid="true" if invalid else "false",
            aria_describedby=f"bg415a-error-{name}" if invalid else None,
            data_bg415a_required="true" if invalid else None,
            cls=(
                "form-control form-control-sm border-2 border-danger bg-danger-subtle"
                if invalid
                else "form-control form-control-sm"
            ),
            style=(
                "border-radius:6px; border:2px solid #DC2626; background:#FEF2F2;"
                if invalid
                else "border-radius:6px;"
            ),
        ),
        Div(
            "Задължително поле",
            id=f"bg415a-error-{name}",
            data_bg415a_error_for=name,
            style="color:#DC2626; font-size:12px; margin-top:4px;",
        )
        if invalid
        else None,
    )


def _bg415a_inline_validation_script() -> object:
    """Keep the submit state synchronized with visible required inputs."""

    return Script(
        """
        (() => {
          const form = document.getElementById('bg415a-setup-form');
          const submit = document.getElementById('bg415a-save-setup');
          if (!form || !submit) return;
          const required = Array.from(form.querySelectorAll('[data-bg415a-required="true"]'));
          const refresh = () => {
            let complete = true;
            required.forEach((input) => {
              const filled = input.value.trim().length > 0;
              complete = complete && filled;
              input.setAttribute('aria-invalid', filled ? 'false' : 'true');
              input.style.border = filled ? '' : '2px solid #DC2626';
              input.style.background = filled ? '' : '#FEF2F2';
              const error = form.querySelector(`[data-bg415a-error-for="${input.name}"]`);
              if (error) error.hidden = filled;
            });
            submit.disabled = !complete;
            submit.setAttribute('aria-disabled', complete ? 'false' : 'true');
            submit.classList.toggle('opacity-50', !complete);
            submit.style.cursor = complete ? '' : 'not-allowed';
          };
          required.forEach((input) => {
            input.addEventListener('input', refresh);
            input.addEventListener('change', refresh);
          });
          refresh();
        })();
        """
    )


def _bg415a_panel_style() -> str:
    return "background:#FFFFFF; border:1px solid #E2E8F0; border-radius:8px; padding:16px;"


def _bg415a_status_style(status: str) -> str:
    colors = {
        "blocked": ("#FEE2E2", "#991B1B"),
        "needs_review": ("#FEF9C3", "#854D0E"),
        "ready_for_draft_export": ("#DCFCE7", "#166534"),
    }.get(status, ("#F1F5F9", "#334155"))
    return (
        f"background:{colors[0]}; color:{colors[1]}; border-radius:6px; "
        "padding:6px 10px; font-size:13px; font-weight:700;"
    )


def _bg415a_cell_style(present: bool) -> str:
    if present:
        return "padding:8px; color:#334155;"
    return "padding:8px; color:#991B1B; background:#FEE2E2; font-weight:600;"


def _first_line_currency(job: BatchJob) -> str:
    for line in _packet_review_declaration_lines(job):
        if line.currency:
            return line.currency
    return ""


def _request_query_bool(request, key: str) -> bool:
    """Return a boolean query parameter using the app's reviewer form semantics."""

    return _parse_review_bool(request.query_params.get(key)) is True


@rt("/batch/item/clear-detail")
def get():
    """Returns hidden detail panel container to clear and hide the side panel."""
    return Div(id="detail-panel-container", style="display:none;", hx_swap_oob="true")


def _clean_optional_text(value: str | None) -> str | None:
    """Normalize optional reviewer text from form submissions."""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _parse_review_bool(value: str | None) -> bool | None:
    """Normalize optional yes/no reviewer form values."""
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on", "present", "claimed"}:
        return True
    if normalized in {"0", "false", "no", "off", "absent", "not_present", "not_claimed"}:
        return False
    return None


def _parse_optional_decimal(value: str | None) -> Decimal | None:
    """Normalize optional decimal form values."""

    cleaned = _clean_optional_text(value)
    if cleaned is None:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _parse_optional_float(value: str | None) -> float | None:
    """Normalize optional decimal form values to floats for item models."""

    parsed = _parse_optional_decimal(value)
    return float(parsed) if parsed is not None else None


def _same_optional_float(left: float | None, right: float | None) -> bool:
    """Return whether two optional float values are effectively equal."""

    if left is None or right is None:
        return left is None and right is None
    return abs(float(left) - float(right)) < 0.000001


def _packet_conflict_fields_from_form(form: object) -> set[str]:
    """Return packet conflict field keys resolved by the item-detail UI."""

    raw = _form_text(form, "resolved_packet_conflict_fields") or ""
    return {part.strip() for part in raw.split("|") if part.strip()}


def _mark_packet_conflicts_resolved(
    item: ProcessedLineItem,
    fields: set[str],
) -> None:
    """Persist item-level packet conflict resolutions without changing audit issues."""

    if not fields:
        return
    existing = list(getattr(item, "packet_conflict_resolved_fields", []) or [])
    seen = {field.strip().lower() for field in existing if field}
    for field in sorted(fields):
        key = field.strip()
        if key and key.lower() not in seen:
            existing.append(key)
            seen.add(key.lower())
    item.packet_conflict_resolved_fields = existing


def _packet_review_queue_row_index(form: object, job: BatchJob) -> int | None:
    """Return a bounded row index submitted by the packet queue UI."""

    raw_index = _form_text(form, "row_idx")
    if raw_index is None:
        return None
    try:
        index = int(raw_index)
    except ValueError:
        return None
    if 0 <= index < len(job.items):
        return index
    return None


def _apply_packet_review_row_value(
    item: ProcessedLineItem,
    *,
    field_key: str,
    corrected_value: str | None,
) -> None:
    """Apply supported packet queue values to the existing review row model."""

    field = (field_key or "").strip().casefold()
    value = _clean_optional_text(corrected_value)
    if not field or value is None:
        return

    if field in {
        "invoice.total_amount",
        "invoice.goods_value",
        "valuation.invoice_value",
        "commercial_invoice_value",
        "line.invoice_value",
        "goods.line_value",
        "goods.line.value",
    }:
        parsed_value = _parse_optional_float(value)
        if parsed_value is not None:
            item.invoice_value = parsed_value
            _recalculate_override_dependencies(item)
        return

    if field in {"valuation.duty_rate", "duty_rate", "duty_rate_override"}:
        parsed_rate = _parse_optional_float(value)
        if parsed_rate is not None:
            item.duty_rate_override = parsed_rate
            item.duty_rate = parsed_rate
            _recalculate_override_dependencies(item)
        return

    if field in {"valuation.duty_amount", "duty_amount", "duty_amount_override"}:
        parsed_duty = _parse_optional_float(value)
        if parsed_duty is not None:
            item.duty_amount_override = parsed_duty
            item.duty_amount = parsed_duty
        return

    if field in {
        "country.origin_country",
        "goods.origin_country",
        "origin.origin_country",
    }:
        item.origin_country = _normalize_iso2(value) or value
        return

    if field in {
        "taric_code",
        "classification.taric_code",
        "goods.document_hs_code",
        "document_hs_code",
    }:
        digits = re.sub(r"\D", "", value)
        item.taric_code = digits[:10] if len(digits) >= 8 else value


def _apply_packet_review_bundle_correction(
    job: BatchJob,
    *,
    field_key: str,
    corrected_value: str | None,
    correction_id: str,
    reviewer_id: str,
    source_document: str = "",
) -> None:
    """Apply supported packet-level corrections to the document bundle."""

    if job.document_bundle is None or not field_key or corrected_value is None:
        return
    normalized_value = _packet_review_bundle_correction_value(
        job,
        field_key=field_key,
        corrected_value=corrected_value,
    )
    result = apply_review_corrections(
        job.document_bundle,
        [
            ReviewFieldCorrection(
                field_key=field_key,
                corrected_value=normalized_value,
                reviewer_id=reviewer_id,
                source_document=source_document,
                correction_id=correction_id,
            )
        ],
    )
    if not result.applied_corrections:
        return
    job.document_bundle = result.updated_bundle
    job.document_validation_report = result.validation_report
    job.packet_review_summary = build_packet_review_summary(result.validation_report)
    job.packet_review_queue = rebuild_review_queue_after_validation(
        result.validation_report,
        job.packet_review_queue,
    )


def _packet_review_bundle_correction_value(
    job: BatchJob,
    *,
    field_key: str,
    corrected_value: str,
) -> str:
    """Preserve transaction currency when a reviewer selects a numeric amount."""

    value = corrected_value.strip()
    if field_key not in {"invoice.goods_value", "invoice.total_amount"}:
        return value
    if "=" in value:
        value = value.rsplit("=", 1)[1].strip()
    if re.search(r"\b[A-Z]{3}\b", value.upper()):
        return value
    bundle = job.document_bundle
    currency_fact = (
        bundle.declaration_facts.currencies.transaction_currency
        if bundle is not None
        else None
    )
    currency = str(currency_fact.value or "").strip().upper() if currency_fact else ""
    return f"{value} {currency}" if re.fullmatch(r"[A-Z]{3}", currency) else value


def _normalize_iso2(value: str | None) -> str | None:
    """Normalize optional country text to an ISO alpha-2 country code."""

    cleaned = _clean_optional_text(value)
    if cleaned is None:
        return None
    return normalize_country_code(cleaned)


def _batch_detail_active_tab(value: str | None) -> str:
    """Return a valid batch side-panel tab key."""

    cleaned = _clean_optional_text(value)
    if cleaned in {"classification", "origin", "valuation"}:
        return cleaned
    return "classification"


def _parse_optional_date(value: str | None) -> datetime.date | None:
    """Normalize optional ISO date form values."""

    cleaned = _clean_optional_text(value)
    if cleaned is None:
        return None
    try:
        return datetime.date.fromisoformat(cleaned)
    except ValueError:
        return None


def _mark_classification_confirmed(item: ProcessedLineItem, note: str) -> None:
    """Record explicit reviewer confirmation of the selected candidate."""

    item.classification_candidate_confirmed = True
    item.classification_confirmation_notes = note


def _recalculate_override_dependencies(item: ProcessedLineItem) -> None:
    """Fill simple value dependencies after manual override edits."""

    currency = (item.currency or "").upper()
    if item.customs_value is None and item.invoice_value is not None and currency == "EUR":
        item.customs_value = item.invoice_value
    if item.duty_amount_override is not None:
        item.duty_amount = float(item.duty_amount_override)
        return
    if item.duty_rate_override is not None:
        item.duty_rate = float(item.duty_rate_override)
    if item.duty_amount is not None or item.duty_rate is None:
        return
    duty_base = item.customs_value
    if duty_base is None and currency == "EUR":
        duty_base = item.invoice_value
    if duty_base is not None:
        item.duty_amount = round(float(duty_base) * float(item.duty_rate) / 100, 2)


def _bind_reviewer_domain_artifacts(
    job: BatchJob,
    *,
    kinds: set[DerivedArtifactKind],
) -> None:
    """Bind reviewer-produced domain results to the approved packet snapshot."""

    ledger = job.packet_snapshot_ledger
    handoff = job.approved_extraction_handoff
    if (
        ledger is None
        or not ledger.snapshots
        or handoff is None
        or handoff.line_set_sha256 is None
    ):
        return
    snapshot = ledger.current_snapshot
    if (
        handoff.snapshot_id != snapshot.snapshot_id
        or handoff.snapshot_sha256 != snapshot.content_sha256
    ):
        return
    retained = [artifact for artifact in job.derived_snapshot_artifacts if artifact.kind not in kinds]
    for kind in sorted(kinds, key=lambda value: value.value):
        retained.append(
            DerivedArtifact(
                artifact_id=(
                    f"{snapshot.snapshot_id}:{handoff.line_set_sha256}:"
                    f"reviewer:{kind.value}"
                ),
                kind=kind,
                input_snapshot_id=snapshot.snapshot_id,
                input_snapshot_sha256=snapshot.content_sha256,
                dependency_sha256=handoff.line_set_sha256,
                algorithm_version="reviewer_override.v1",
            )
        )
    job.derived_snapshot_artifacts = sorted(
        retained,
        key=lambda artifact: (artifact.input_snapshot_id, artifact.kind.value, artifact.artifact_id),
    )


def _reviewer_decision_id(job: BatchJob, *, line_id: str, domain: str) -> str:
    """Return a stable decision identity for a manual value on this snapshot."""

    ledger = job.packet_snapshot_ledger
    snapshot_id = ledger.current_snapshot.snapshot_id if ledger and ledger.snapshots else job.job_id
    return f"reviewer:{snapshot_id}:{line_id}:{domain}"


def _finalize_reviewer_duty_treatment(item: ProcessedLineItem) -> None:
    """Make an explicitly entered rate an auditable final treatment decision."""

    if item.duty_rate_override is None:
        return
    _recalculate_override_dependencies(item)
    movement_document = getattr(item.duty_treatment_result, "movement_free_circulation_document", None)
    duty_rate = Decimal(str(item.duty_rate_override))
    duty_amount = (
        Decimal(str(item.duty_amount)) if item.duty_amount is not None else None
    )
    item.duty_treatment_result = DutyTreatmentResult(
        line_id=str(item.line_id or ""),
        route="manual_review",
        status="selected",
        treatment_name="Reviewer-entered duty treatment",
        duty_rate=duty_rate,
        duty_amount=duty_amount,
        treatment_basis="Reviewer-entered duty rate",
        measure_source="reviewer_override",
        evidence_used=["reviewer_entered_rate"],
        review_required=False,
        non_preferential_origin_country=item.origin_country or None,
        movement_free_circulation_document=movement_document,
        preference_needs_review=False,
        duty_due_final=duty_amount,
    )
    item.duty_rate = float(duty_rate)
    item.duty_amount = float(duty_amount) if duty_amount is not None else None


def _grid_row_update_script(idx: int, item: ProcessedLineItem) -> object:
    """Return a script that patches the corresponding AG Grid row."""

    payload = review_grid_row_payload(idx, item)
    payload_json = json.dumps(payload, ensure_ascii=False)
    return Div(
        _grid_rows_payload_oob([payload]),
        Script(
            "(function(row){"
            "if (window.applyBatchReviewRowPayloads) { "
            "window.applyBatchReviewRowPayloads([row]); "
            "} else { "
            "window.__pendingBatchReviewRows = "
            "(window.__pendingBatchReviewRows || []).concat([row]); "
            "document.dispatchEvent(new CustomEvent('batch-review-rows-pending'));"
            "}"
            f"}})({payload_json});"
        ),
    )


def _grid_rows_update_script(items: list[tuple[int, ProcessedLineItem]]) -> object:
    """Return a script that patches multiple AG Grid rows."""

    payloads = [
        review_grid_row_payload(idx, item)
        for idx, item in items
    ]
    payload_json = json.dumps(payloads, ensure_ascii=False)
    return Div(
        _grid_rows_payload_oob(payloads),
        Script(
            "(function(rows){"
            "if (window.applyBatchReviewRowPayloads) { "
            "window.applyBatchReviewRowPayloads(rows); "
            "} else { "
            "window.__pendingBatchReviewRows = "
            "(window.__pendingBatchReviewRows || []).concat(rows); "
            "document.dispatchEvent(new CustomEvent('batch-review-rows-pending'));"
            "}"
            f"}})({payload_json});"
        ),
    )


def _grid_rows_payload_oob(rows: list[dict[str, object]]) -> object:
    """Return an OOB row payload target for AG Grid updates."""

    return Div(
        id="batch-review-row-payloads",
        data_rows=json.dumps(rows, ensure_ascii=False),
        hx_swap_oob="true",
        hidden=True,
    )


def _close_detail_panel_script() -> object:
    """Return a script that closes the active batch detail panel."""

    return Script(
        "if (window.closeBatchItemDetails) { "
        "window.closeBatchItemDetails(); "
        "} else { "
        "const target=document.getElementById('detail-panel-container');"
        "if(target){target.style.display='none';target.innerHTML='';}"
        "}"
    )


def _origin_missing_target_indices(
    items: list[ProcessedLineItem],
    *,
    exclude_idx: int | None = None,
) -> list[int]:
    """Return item indices that can receive a shared origin/proof update."""

    targets: list[int] = []
    for index, item in enumerate(items):
        if exclude_idx is not None and index == exclude_idx:
            continue
        data = item.model_dump()
        if not (item.origin_country or "").strip() or _origin_proof_missing_for_data(data):
            targets.append(index)
    return targets


def _attach_origin_evidence(
    item: ProcessedLineItem,
    *,
    filename: str,
    note: str,
) -> None:
    """Attach supplemental origin evidence metadata to an item."""

    if filename and filename not in item.origin_citations:
        item.origin_citations.append(filename)
    if note and note not in item.origin_evidence:
        item.origin_evidence.append(note)
    item.requires_proof_review = False
    item.origin_review_required = False
    item.status = ItemStatus.SUCCESS


_ORIGIN_PROOF_MISSING_MARKERS = (
    "origin evidence",
    "proof of origin",
    "statement on origin",
    "certificate of origin",
    "supplier declaration",
    "long-term supplier declaration",
    "eur.1",
    "eur-med",
    "доказателство за произход",
)


def _batch_action_id(prefix: str) -> str:
    """Return a stable identifier for reviewer-owned batch actions.

    Args:
        prefix: Short action family prefix.

    Returns:
        Prefix plus UUID4 hex identifier.

    Raises:
        None.
    """

    return f"{prefix}-{uuid.uuid4().hex}"


def _reviewer_identity(session: object | None) -> str:
    """Return the reviewer/session identifier used in audit records.

    Args:
        session: FastHTML session mapping, when available.

    Returns:
        Session identifier or a local fallback label.

    Raises:
        None.
    """

    return _session_id_from_mapping(session) or "local_reviewer"


def _append_origin_override_record(
    item: ProcessedLineItem,
    *,
    field_path: str,
    old_value: str | None,
    new_value: str | None,
    scope: str,
    reviewer_identity: str,
    reason: str,
    source_row_index: int | None = None,
    target_row_index: int | None = None,
) -> BatchReviewerOverrideRecord:
    """Append structured reviewer override metadata to a batch line.

    Args:
        item: Batch line that received the override.
        field_path: Dot-path of the changed field.
        old_value: Previous normalized value.
        new_value: New normalized value.
        scope: Override scope selected by the reviewer.
        reviewer_identity: Reviewer or session identifier.
        reason: Human-readable audit reason.
        source_row_index: Source row for copied values, if any.
        target_row_index: Target row for copied values, if any.

    Returns:
        The appended override record.

    Raises:
        pydantic.ValidationError: If the record contract is invalid.
    """

    normalized_scope = scope if scope in {"item", "all_missing_origin", "bulk"} else "item"
    record = BatchReviewerOverrideRecord(
        override_id=_batch_action_id("origin-override"),
        field_path=field_path,
        old_value=old_value,
        new_value=new_value,
        scope=normalized_scope,  # type: ignore[arg-type]
        reviewer_identity=reviewer_identity,
        reason=reason,
        source_row_index=source_row_index,
        target_row_index=target_row_index,
    )
    item.origin_override_records.append(record)
    return record


def _clear_origin_proof_missing_markers(item: ProcessedLineItem) -> None:
    """Remove missing-origin-proof blockers after evidence is accepted.

    Args:
        item: Batch line to mutate.

    Returns:
        None.

    Raises:
        None.
    """

    filtered: list[str] = []
    for value in item.missing_information:
        key = value.replace("_", " ").replace("-", " ").strip().lower()
        if any(marker in key for marker in _ORIGIN_PROOF_MISSING_MARKERS):
            continue
        filtered.append(value)
    item.missing_information = filtered
    item.requires_proof_review = False
    item.origin_review_required = False


def _origin_acknowledgement_note(acknowledgement: OriginProofAcknowledgement) -> str:
    """Return a visible note for a physical proof acknowledgement.

    Args:
        acknowledgement: Structured acknowledgement record.

    Returns:
        Reviewer-facing evidence note.

    Raises:
        None.
    """

    country = acknowledgement.origin_country or "unspecified origin"
    return (
        "Physical proof acknowledged by reviewer; "
        f"country={country}; acknowledgement_id={acknowledgement.acknowledgement_id}; "
        "no digital validation performed."
    )


def _origin_attachment_note(attachment: OriginEvidenceAttachment) -> str:
    """Return a visible note for extracted supplemental origin evidence.

    Args:
        attachment: Attachment metadata and extraction summary.

    Returns:
        Reviewer-facing evidence note.

    Raises:
        None.
    """

    parts = [
        f"Digital origin evidence attached: {attachment.filename}",
        f"status={attachment.extraction_status}",
        f"sha256={attachment.sha256}",
    ]
    if attachment.extracted_origin_country:
        parts.append(f"extracted_origin={attachment.extracted_origin_country}")
    if attachment.proof_type:
        parts.append(f"proof_type={attachment.proof_type}")
    return "; ".join(parts)


def _restore_origin_manual_evidence(item: ProcessedLineItem) -> None:
    """Re-attach reviewer-owned Origin proof notes after service refresh.

    Args:
        item: Batch line to mutate after origin recomputation.

    Returns:
        None.

    Raises:
        None.
    """

    acknowledgement = item.origin_proof_acknowledgement
    if acknowledgement is not None and acknowledgement.filing_ready_override:
        note = _origin_acknowledgement_note(acknowledgement)
        if note not in item.origin_evidence:
            item.origin_evidence.append(note)
        _clear_origin_proof_missing_markers(item)

    for attachment in item.origin_evidence_attachments:
        note = _origin_attachment_note(attachment)
        if note not in item.origin_evidence:
            item.origin_evidence.append(note)
        if attachment.filename and attachment.filename not in item.origin_citations:
            item.origin_citations.append(attachment.filename)
        if attachment.extraction_status == "extracted":
            _clear_origin_proof_missing_markers(item)


def _invalidate_origin_dependent_outputs(item: ProcessedLineItem) -> None:
    """Clear stale TARIC, regulatory, and valuation outputs for origin recompute.

    Args:
        item: Batch line whose origin-dependent outputs must be recalculated.

    Returns:
        None.

    Raises:
        None.
    """

    item.customs_value = None
    item.duty_rate = None
    item.duty_amount = None
    item.duty_breakdown = None
    item.regulatory_measure_type_ids = []
    item.regulatory_warnings = []
    item.measure_risks = []
    item.additional_codes = []
    item.regulatory_citations = []
    item.valuation_method_used = None
    item.valuation_confidence = None
    item.valuation_decision_id = None
    item.valuation_model_provider = None
    item.valuation_model_id = None
    item.valuation_prompt_sha = None
    item.valuation_taric_version = None
    item.valuation_decided_at = None
    item.valuation_correlation_id = None
    item.valuation_cascade_review = None
    item.declaration_valuation_worksheet = None
    item.error_message = None


async def recompute_batch_item_after_origin_change(
    item: ProcessedLineItem,
    job: BatchJob,
    language: str,
) -> ProcessedLineItem:
    """Re-run Origin and valuation/TARIC enrichment after origin proof changes.

    Args:
        item: Batch line with updated Origin country or proof state.
        job: Owning batch job.
        language: UI language for service messages.

    Returns:
        The recomputed line item. Recoverable failures are surfaced on the item
        as ``requires_input`` instead of raising to the UI.

    Raises:
        None.
    """

    item.status = ItemStatus.PENDING
    _invalidate_origin_dependent_outputs(item)
    refresh_origin = getattr(getattr(batch_processor, "classifier", None), "refresh_origin_for_item", None)
    try:
        if callable(refresh_origin):
            item = await refresh_origin(item, job, language=language)
        _restore_origin_manual_evidence(item)

        valuate_item = getattr(getattr(batch_processor, "valuator", None), "valuate_item", None)
        if callable(valuate_item) and item.invoice_value and item.currency and job.invoice_date:
            item = await valuate_item(item, job=job, language=language)
        else:
            _recalculate_override_dependencies(item)
        _restore_origin_manual_evidence(item)
        if item.status not in {ItemStatus.ERROR, ItemStatus.REQUIRES_INPUT}:
            item.status = ItemStatus.SUCCESS
        return item
    except Exception as exc:
        log_safe_event(
            logger,
            logging.ERROR,
            "app.origin_dependent_recompute_failed",
            content=job.job_id,
            error=exc,
            metrics={"line_number": item.line_number},
        )
        item.status = ItemStatus.REQUIRES_INPUT
        item.error_message = "Origin/TARIC/valuation recomputation failed; reviewer action required."
        return item


def apply_physical_origin_acknowledgement(
    item: ProcessedLineItem,
    scope: str,
    reviewer_identity: str,
) -> ProcessedLineItem:
    """Record reviewer-owned physical proof acknowledgement as filing-ready.

    Args:
        item: Batch line receiving the acknowledgement.
        scope: Scope covered by the acknowledgement.
        reviewer_identity: Reviewer or session identifier.

    Returns:
        The updated batch line.

    Raises:
        pydantic.ValidationError: If acknowledgement data is invalid.
    """

    normalized_scope = scope if scope in {"item", "all_missing_origin", "bulk"} else "item"
    acknowledgement = OriginProofAcknowledgement(
        acknowledgement_id=_batch_action_id("origin-proof-ack"),
        reviewer_identity=reviewer_identity,
        scope=normalized_scope,  # type: ignore[arg-type]
        origin_country=(item.origin_country or None),
    )
    item.origin_proof_acknowledgement = acknowledgement
    item.origin_proof_risk_acknowledged = True
    item.origin_proof_risk_acknowledged_at = acknowledgement.recorded_at
    item.origin_proof_risk_note = acknowledgement.liability_statement
    note = _origin_acknowledgement_note(acknowledgement)
    if note not in item.origin_evidence:
        item.origin_evidence.append(note)
    _clear_origin_proof_missing_markers(item)
    if item.status not in {ItemStatus.ERROR, ItemStatus.REQUIRES_INPUT}:
        item.status = ItemStatus.SUCCESS
    return item


def _origin_evidence_has_structured_facts(pending: PendingOriginEvidence) -> bool:
    """Return whether extraction found facts beyond the generic fallback line.

    Args:
        pending: Pending evidence produced by the shared Origin upload parser.

    Returns:
        True when the upload contains usable Origin facts.

    Raises:
        None.
    """

    draft = pending.draft
    return bool(
        draft.claimed_origin_country
        or draft.proof_type
        or draft.supplier_declaration_present
        or draft.bom_components
        or draft.direct_transport_evidence
    )


def _origin_attachment_from_pending(
    upload: ValidatedUpload,
    pending: PendingOriginEvidence | None,
    *,
    scope: str,
    target_indices: list[int],
    extraction_error: str | None = None,
) -> OriginEvidenceAttachment:
    """Build attachment metadata from an uploaded proof file and extraction state.

    Args:
        upload: Validated uploaded file.
        pending: Structured extraction result, when extraction succeeded.
        scope: Selected application scope.
        target_indices: Row indices that receive the attachment.
        extraction_error: Optional extraction failure message.

    Returns:
        A structured attachment record.

    Raises:
        pydantic.ValidationError: If the attachment contract is invalid.
    """

    sha256 = hashlib.sha256(upload.content).hexdigest()
    if pending is None:
        return OriginEvidenceAttachment(
            attachment_id=_batch_action_id("origin-evidence"),
            filename=upload.filename,
            sha256=sha256,
            mime_type=upload.mime_type,
            size_bytes=upload.size_bytes,
            scope=scope,  # type: ignore[arg-type]
            extraction_status="failed",
            warnings=[extraction_error or "Origin evidence extraction failed."],
            applied_to_row_indices=target_indices,
        )

    draft = pending.draft
    status = "extracted" if _origin_evidence_has_structured_facts(pending) else "no_structured_facts"
    return OriginEvidenceAttachment(
        attachment_id=_batch_action_id("origin-evidence"),
        filename=upload.filename,
        sha256=sha256,
        mime_type=upload.mime_type,
        size_bytes=upload.size_bytes,
        scope=scope,  # type: ignore[arg-type]
        extraction_status=status,  # type: ignore[arg-type]
        extracted_origin_country=_normalize_iso2(draft.claimed_origin_country),
        proof_type=draft.proof_type,
        summary_lines=list(draft.summary_lines),
        warnings=list(draft.warnings),
        source_text_excerpt=pending.source_text[:2000],
        applied_to_row_indices=target_indices,
    )


async def attach_and_extract_origin_evidence(
    upload: ValidatedUpload,
    target_items: list[tuple[int, ProcessedLineItem]],
    scope: str,
    job: BatchJob,
    language: str,
    *,
    reviewer_identity: str,
    source_row_index: int,
) -> list[tuple[int, ProcessedLineItem]]:
    """Attach, extract, apply, and recompute supplemental Origin evidence.

    Args:
        upload: Validated uploaded evidence file.
        target_items: Row-indexed items receiving the document.
        scope: Selected application scope.
        job: Owning batch job.
        language: UI language for recompute services.
        reviewer_identity: Reviewer or session identifier.
        source_row_index: Row index where the upload action originated.

    Returns:
        Updated row-indexed items.

    Raises:
        None. Extraction/recompute failures are represented on affected rows.
    """

    target_indices = [target_idx for target_idx, _ in target_items]
    try:
        pending, _, _ = await _build_chat_origin_evidence_upload_with_context([upload])
        base_attachment = _origin_attachment_from_pending(
            upload,
            pending,
            scope=scope,
            target_indices=target_indices,
        )
    except Exception as exc:
        log_safe_event(
            logger,
            logging.WARNING,
            "app.supplemental_origin_evidence_failed",
            content=job.job_id,
            error=exc,
        )
        pending = None
        base_attachment = _origin_attachment_from_pending(
            upload,
            None,
            scope=scope,
            target_indices=target_indices,
            extraction_error=str(exc),
        )

    changed: list[tuple[int, ProcessedLineItem]] = []
    extracted_origin = base_attachment.extracted_origin_country
    for target_idx, target_item in target_items:
        attachment = base_attachment.model_copy(deep=True)
        current_origin = _normalize_iso2(target_item.origin_country or "")
        conflict = bool(extracted_origin and current_origin and extracted_origin != current_origin)
        if conflict:
            attachment.extraction_status = "conflict"
            attachment.warnings.append(
                f"Extracted origin {extracted_origin} conflicts with row origin {current_origin}."
            )
            if "origin evidence country conflict" not in target_item.missing_information:
                target_item.missing_information.append("origin evidence country conflict")
            target_item.requires_proof_review = True
            target_item.origin_review_required = True
            target_item.status = ItemStatus.REQUIRES_INPUT
        elif extracted_origin and not current_origin:
            old_origin = target_item.origin_country or None
            target_item.origin_country = extracted_origin
            _append_origin_override_record(
                target_item,
                field_path="origin.origin_country",
                old_value=old_origin,
                new_value=extracted_origin,
                scope=scope,
                reviewer_identity=reviewer_identity,
                reason="Origin country extracted from supplemental proof upload.",
                source_row_index=source_row_index,
                target_row_index=target_idx,
            )
            _clear_origin_country_missing_markers(target_item)

        if attachment.filename not in target_item.origin_citations:
            target_item.origin_citations.append(attachment.filename)
        attachment_note = _origin_attachment_note(attachment)
        if attachment_note not in target_item.origin_evidence:
            target_item.origin_evidence.append(attachment_note)
        for summary_line in attachment.summary_lines:
            if summary_line not in target_item.origin_evidence:
                target_item.origin_evidence.append(summary_line)
        target_item.origin_evidence_attachments.append(attachment)
        target_item.user_edited = True

        if not conflict and attachment.extraction_status == "extracted":
            _clear_origin_proof_missing_markers(target_item)

        target_item = await recompute_batch_item_after_origin_change(
            target_item,
            job,
            language,
        )
        if conflict:
            target_item.status = ItemStatus.REQUIRES_INPUT
            target_item.requires_proof_review = True
            target_item.origin_review_required = True
        job.items[target_idx] = target_item
        changed.append((target_idx, target_item))
    return changed


def _clear_origin_country_missing_markers(item: ProcessedLineItem) -> None:
    """Remove missing-origin-country markers after a reviewer supplies origin."""

    if not (item.origin_country or "").strip():
        return
    filtered: list[str] = []
    for value in item.missing_information:
        key = value.replace("_", " ").replace("-", " ").strip().lower()
        if key in {"country of origin", "origin country", "partner country"}:
            continue
        if "country of origin" in key and "duty calculation" in key:
            continue
        filtered.append(value)
    item.missing_information = filtered
    if item.origin_reasoning:
        reasoning_key = item.origin_reasoning.lower()
        if (
            ("partner country" in reasoning_key or "country of origin" in reasoning_key)
            and "required" in reasoning_key
        ):
            item.origin_reasoning = None


def _missing_regulatory_labels(item: ProcessedLineItem) -> str:
    """Render missing regulatory review fields for approval guards."""
    return ", ".join(
        REGULATORY_FIELD_LABELS[field]
        for field in item.missing_regulatory_review_fields()
    )


def _approval_blocker_labels(item: ProcessedLineItem) -> str:
    """Render all item approval blocker labels."""

    labels = [_missing_regulatory_labels(item)] if item.missing_regulatory_review_fields() else []
    if item.missing_classification_confirmation():
        labels.append("Classification candidate confirmation")
    labels.extend(_valuation_review_blocker_labels_from_data(item.model_dump()))
    return "; ".join(label for label in labels if label)


def _valuation_adjustment_form_key(category: object, key: object) -> str:
    """Return the form key used by editable valuation adjustment rows."""

    category_text = str(category or "addition").strip().lower()
    prefix = "valuation_deduction" if category_text == "deduction" else "valuation_addition"
    key_text = str(key or "adjustment").strip().lower()
    key_text = re.sub(r"[^a-z0-9]+", "_", key_text).strip("_") or "adjustment"
    return f"{prefix}_{key_text}"


def _valuation_override_form_keys(form: object) -> set[str]:
    """Return valuation adjustment keys submitted by the detail form."""

    keys = getattr(form, "keys", lambda: [])()
    return {
        str(key)
        for key in keys
        if str(key).startswith(("valuation_addition_", "valuation_deduction_"))
    }


def _valuation_review_payload(item: ProcessedLineItem) -> dict[str, object]:
    """Return mutable valuation cascade review data for an item."""

    review = item.valuation_cascade_review
    if review is None:
        return {}
    if isinstance(review, ValuationCascadeReview):
        return review.model_dump(mode="python")
    if hasattr(review, "model_dump"):
        return review.model_dump(mode="python")
    if isinstance(review, dict):
        return dict(review)
    return {}


def _parse_valuation_adjustment_decimal(value: str | None) -> Decimal | None:
    """Parse a valuation adjustment amount from reviewer form data."""

    cleaned = _clean_optional_text(value)
    if cleaned is None:
        return None
    normalized = cleaned.replace(" ", "").replace(",", ".")
    try:
        return Decimal(normalized)
    except InvalidOperation:
        return None


def _same_optional_decimal(left: Decimal | None, right: Decimal | None) -> bool:
    """Return whether optional decimal amounts are equal at cent precision."""

    if left is None or right is None:
        return left is None and right is None
    return abs(left - right) <= Decimal("0.005")


def _decimal_from_optional_float(value: float | None) -> Decimal | None:
    """Return a Decimal from a model float without binary artifacts."""

    if value is None:
        return None
    return Decimal(str(value))


def _format_valuation_audit_amount(
    amount: Decimal | None,
    currency: object,
    source_state: object,
) -> str | None:
    """Render a valuation audit amount with source context."""

    if amount is None:
        return None
    currency_text = str(currency or "").strip().upper()
    source_text = str(source_state or "").strip() or "unknown"
    suffix = f" {currency_text}" if currency_text else ""
    return f"{amount.quantize(Decimal('0.01'))}{suffix} ({source_text})"


def _recalculate_customs_value_from_review(item: ProcessedLineItem) -> None:
    """Recalculate customs value from invoice value and active review adjustments."""

    base_value = _decimal_from_optional_float(item.invoice_value)
    if base_value is None:
        _recalculate_override_dependencies(item)
        return
    review = _valuation_review_payload(item)
    additions = Decimal("0")
    deductions = Decimal("0")
    for collection_name, accumulator_name in (
        ("additions", "additions"),
        ("deductions", "deductions"),
    ):
        for adjustment in review.get(collection_name, []) or []:
            if not isinstance(adjustment, dict):
                continue
            status = str(adjustment.get("status") or "").strip().lower()
            if status in {"not_applicable", "skipped"}:
                continue
            amount = _parse_valuation_adjustment_decimal(str(adjustment.get("amount") or "0"))
            if amount is None:
                continue
            if accumulator_name == "additions":
                additions += amount
            else:
                deductions += amount
    customs_value = base_value + additions - deductions
    item.customs_value = float(customs_value)
    if item.duty_amount_override is not None:
        item.duty_amount = float(item.duty_amount_override)
    else:
        if item.duty_rate_override is not None:
            item.duty_rate = float(item.duty_rate_override)
        if item.duty_rate is not None:
            item.duty_amount = round(float(customs_value) * float(item.duty_rate) / 100, 2)


def _apply_valuation_adjustment_overrides(
    item: ProcessedLineItem,
    form: object,
    *,
    reviewer_identity: str,
    target_row_index: int,
) -> bool:
    """Apply reviewer edits to valuation adjustment rows and append audit records."""

    submitted_keys = _valuation_override_form_keys(form)
    if not submitted_keys:
        return False
    review = _valuation_review_payload(item)
    if not review:
        return False

    changed = False
    resolved_blocker_markers: set[str] = set()
    for collection_name in ("additions", "deductions"):
        for adjustment in review.get(collection_name, []) or []:
            if not isinstance(adjustment, dict):
                continue
            status = str(adjustment.get("status") or "").strip().lower()
            source_state = str(adjustment.get("source_state") or "").strip().lower()
            if status != "not_applicable" and source_state != "not_applicable":
                continue
            adjustment_key = str(adjustment.get("key") or "").strip().lower()
            if adjustment_key:
                resolved_blocker_markers.add(adjustment_key)
    for collection_name in ("additions", "deductions"):
        adjustments = review.get(collection_name)
        if not isinstance(adjustments, list):
            continue
        for adjustment in adjustments:
            if not isinstance(adjustment, dict):
                continue
            field_name = _valuation_adjustment_form_key(
                adjustment.get("category"),
                adjustment.get("key"),
            )
            if field_name not in submitted_keys:
                continue
            new_amount = _parse_valuation_adjustment_decimal(_form_text(form, field_name))
            if new_amount is None:
                continue
            old_amount = _parse_valuation_adjustment_decimal(
                str(adjustment.get("amount") or "0")
            ) or Decimal("0")
            status = str(adjustment.get("status") or "").strip().lower()
            source_state = str(adjustment.get("source_state") or "").strip().lower()
            confirms_prefilled_review = (
                status == "needs_review"
                and source_state == "document_extracted"
                and _same_optional_decimal(new_amount, old_amount)
            )
            if _same_optional_decimal(new_amount, old_amount) and not confirms_prefilled_review:
                continue
            old_source_state = str(adjustment.get("source_state") or adjustment.get("source") or "")
            currency = adjustment.get("currency") or item.currency or "EUR"
            record = BatchReviewerOverrideRecord(
                override_id=_batch_action_id("valuation-override"),
                field_path=f"valuation.{collection_name}.{adjustment.get('key')}",
                old_value=_format_valuation_audit_amount(
                    old_amount,
                    currency,
                    old_source_state,
                ),
                new_value=_format_valuation_audit_amount(
                    new_amount,
                    currency,
                    "reviewer_override",
                ),
                scope="item",
                reviewer_identity=reviewer_identity,
                reason=(
                    "Reviewer changed valuation adjustment; original source state preserved "
                    "and customs value recalculated."
                ),
                target_row_index=target_row_index,
                recalculation_status="pending",
            )
            adjustment["amount"] = new_amount
            adjustment["source"] = "reviewer_override"
            adjustment["source_state"] = "reviewer_override"
            adjustment["status"] = "present" if new_amount > 0 else "not_applicable"
            adjustment_key = str(adjustment.get("key") or "").strip().lower()
            if adjustment_key:
                resolved_blocker_markers.add(adjustment_key)
            if adjustment_key == "transport_to_border":
                resolved_blocker_markers.add("freight_to_eu_border")
            elif adjustment_key == "insurance":
                resolved_blocker_markers.add("insurance_to_eu_border")
            item.valuation_override_records.append(record)
            changed = True

    if resolved_blocker_markers:
        def still_unresolved(value: object) -> bool:
            """Return whether text does not name a resolved adjustment."""

            normalized = re.sub(
                r"[^a-z0-9]+",
                "_",
                str(value or "").strip().lower(),
            ).strip("_")
            return not any(
                marker in normalized for marker in resolved_blocker_markers
            )

        prior_blocking_reasons = list(review.get("blocking_reasons", []) or [])
        prior_missing_information = list(item.missing_information)
        prior_assumptions = list(item.valuation_review_required_assumptions)
        review["blocking_reasons"] = [
            reason
            for reason in prior_blocking_reasons
            if still_unresolved(reason)
        ]
        item.missing_information = [
            value for value in item.missing_information if still_unresolved(value)
        ]
        item.valuation_review_required_assumptions = [
            value
            for value in item.valuation_review_required_assumptions
            if still_unresolved(value)
        ]
        changed = changed or any(
            (
                prior_blocking_reasons != review["blocking_reasons"],
                prior_missing_information != item.missing_information,
                prior_assumptions != item.valuation_review_required_assumptions,
            )
        )

    current_method = str(item.valuation_method_used or "").strip().casefold()
    placeholder_methods = {
        "",
        "not checked",
        "not_checked",
        "requires input",
        "requires_input",
        "requires more information",
        "requires_more_information",
    }
    normalize_method = (
        current_method in placeholder_methods
        and (item.customs_value is not None or item.invoice_value is not None)
    )
    if not changed and not normalize_method:
        return False

    try:
        item.valuation_cascade_review = ValuationCascadeReview.model_validate(review)
        _recalculate_customs_value_from_review(item)
        if normalize_method:
            item.valuation_method_used = str(review.get("selected_method_code") or "A")
            changed = True
        for record in item.valuation_override_records:
            if record.recalculation_status == "pending":
                record.recalculation_status = "completed"
    except Exception as exc:
        for record in item.valuation_override_records:
            if record.recalculation_status == "pending":
                record.recalculation_status = "failed"
                record.recalculation_message = str(exc)
        raise
    item.user_edited = True
    return True


@rt("/batch/item/{job_id}/approve-selected")
async def post(request, job_id: str, session=None):
    """Bulk-approve checked rows and patch the visible AG Grid rows."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return ""

    form = await request.form()
    indices: list[int] = []
    for value in form.getlist("approve_idx"):
        try:
            indices.append(int(value))
        except (ValueError, TypeError):
            pass

    updated_items: list[tuple[int, ProcessedLineItem]] = []
    for i in indices:
        if 0 <= i < len(job.items):
            item = job.items[i]
            if (
                item.missing_regulatory_review_fields()
                or item.missing_classification_confirmation()
                or _valuation_review_blocker_labels_from_data(item.model_dump())
            ):
                logger.info(
                    "Blocked batch bulk approval for job=%s idx=%s blockers=%s",
                    job_id,
                    i,
                    _approval_blocker_labels(item),
                )
                continue
            item.approved = True
            updated_items.append((i, item))

    if updated_items:
        _save_authorized_batch_job(job)

    return _grid_rows_update_script(updated_items)


@rt("/batch/item/{job_id}/{idx}/approve")
def post(
    job_id: str,
    idx: int,
    origin_risk_accept: str = "",
    active_tab: str = "",
    session=None,
):
    """Approve a single item from its detail panel."""
    from fasthtml.common import Div, Tbody

    job = _authorized_batch_job(job_id, session)
    if not job or idx < 0 or idx >= len(job.items):
        return ""

    detail_tab = _batch_detail_active_tab(active_tab) if active_tab else "classification"
    item = job.items[idx]
    missing_regulatory_fields = item.missing_regulatory_review_fields()
    valuation_blockers = _valuation_review_blocker_labels_from_data(item.model_dump())
    if (
        missing_regulatory_fields
        or item.missing_classification_confirmation()
        or valuation_blockers
    ):
        logger.info(
            "Blocked batch item approval for job=%s idx=%s blockers=%s",
            job_id,
            idx,
            _approval_blocker_labels(item),
        )
        return Div(
            ItemDetailPanel(
                job_id,
                idx,
                item,
                approval_guard_fields=missing_regulatory_fields,
                active_tab=detail_tab,
                packet_review_summary=result_review_packet_summary(job),
            ),
            Tbody(
                *_build_review_rows(job_id, job.items, active_idx=idx),
                id="review-table-body",
                hx_swap_oob="outerHTML:#review-table-body",
            ),
        )

    if _origin_proof_missing_for_data(item.model_dump()) and str(origin_risk_accept).lower() not in {
        "1",
        "true",
        "on",
        "yes",
    }:
        return Div(
            ItemDetailPanel(
                job_id,
                idx,
                item,
                active_tab=detail_tab or "origin",
                packet_review_summary=result_review_packet_summary(job),
            ),
            Script(
                f"const modal=document.getElementById('origin-risk-modal-{job_id}-{idx}');"
                "if(modal){modal.hidden=false;modal.classList.add('is-open');}"
            ),
        )

    if str(origin_risk_accept).lower() in {"1", "true", "on", "yes"}:
        item = apply_physical_origin_acknowledgement(
            item,
            "item",
            _reviewer_identity(session),
        )
        job.items[idx] = item

    item.approved = True
    item.status = ItemStatus.SUCCESS
    _save_authorized_batch_item(job, item_index=idx)

    return Div(
        Div(id="detail-panel-container", style="display:none;", hx_swap_oob="true"),
        _grid_row_update_script(idx, item),
        _close_detail_panel_script(),
        Tbody(
            *_build_review_rows(job_id, job.items),
            id="review-table-body",
            hx_swap_oob="outerHTML:#review-table-body",
        ),
    )


@rt("/batch/item/{job_id}/{idx}/override")
async def post(request, job_id: str, idx: int, session=None):
    """Save reviewer-entered side-sheet overrides for one batch line item."""
    from fasthtml.common import Div, Tbody

    job = _authorized_batch_job(job_id, session)
    if not job or idx < 0 or idx >= len(job.items):
        return ""

    form = await request.form()
    item = job.items[idx]
    active_tab = _batch_detail_active_tab(_form_text(form, "active_tab"))
    original_taric_code = item.taric_code or ""
    original_invoice_value = item.invoice_value
    original_origin_country = (item.origin_country or "").upper()
    original_currency = (item.currency or "").upper()
    original_duty_rate = item.duty_rate
    original_duty_amount = item.duty_amount

    raw_taric_code = _clean_optional_text(_form_text(form, "taric_code"))
    taric_code = re.sub(r"\D+", "", raw_taric_code or "")
    if raw_taric_code is None or len(taric_code) != 10:
        return Div(
            ItemDetailPanel(
                job_id,
                idx,
                item,
                active_tab=active_tab,
                packet_review_summary=result_review_packet_summary(job),
            ),
            Script("alert('TARIC must be exactly 10 digits.');"),
        )

    origin_country = _normalize_iso2(_form_text(form, "origin_country"))
    raw_origin = _clean_optional_text(_form_text(form, "origin_country"))
    if raw_origin and origin_country is None:
        return Div(
            ItemDetailPanel(
                job_id,
                idx,
                item,
                active_tab=active_tab,
                packet_review_summary=result_review_packet_summary(job),
            ),
            Script("alert('Origin must be a valid ISO alpha-2 country code.');"),
        )

    invoice_value = _parse_optional_float(_form_text(form, "invoice_value"))
    duty_rate = _parse_optional_float(_form_text(form, "duty_rate"))
    duty_amount = _parse_optional_float(_form_text(form, "duty_amount"))
    currency = _clean_optional_text(_form_text(form, "currency"))
    currency_changed = bool(currency) and currency.upper() != original_currency
    new_origin_country = origin_country or ""
    origin_changed = new_origin_country != original_origin_country
    duty_rate_changed = not _same_optional_float(duty_rate, original_duty_rate)
    duty_amount_changed = not _same_optional_float(duty_amount, original_duty_amount)
    invoice_value_changed = not _same_optional_float(invoice_value, original_invoice_value)
    resolved_packet_fields = _packet_conflict_fields_from_form(form)
    if (taric_code or "") != original_taric_code:
        resolved_packet_fields.update(
            {"taric_code", "classification.taric_code", "goods.document_hs_code"}
        )
    if invoice_value_changed:
        resolved_packet_fields.update(
            {"invoice.total_amount", "invoice.goods_value", "valuation.invoice_value"}
        )
    if duty_amount_changed:
        resolved_packet_fields.update(
            {"valuation.duty_amount", "duty_amount", "duty_amount_override", "invoice.tax_amount"}
        )
    if duty_rate_changed:
        resolved_packet_fields.update({"valuation.duty_rate", "duty_rate", "duty_rate_override"})
    if origin_changed:
        resolved_packet_fields.update(
            {"country.origin_country", "goods.origin_country", "origin.origin_country"}
        )

    item.taric_code = taric_code
    item.invoice_value = invoice_value
    item.duty_rate = duty_rate
    item.duty_amount = duty_amount
    if duty_rate_changed:
        item.duty_rate_override = duty_rate
        if duty_rate is not None:
            item.missing_information = [
                value
                for value in item.missing_information
                if str(value).strip().casefold().replace(" ", "_") != "duty_rate_override"
            ]
    if duty_amount_changed:
        item.duty_amount_override = duty_amount
    if currency:
        item.currency = currency.upper()
    item.origin_country = new_origin_country
    _clear_origin_country_missing_markers(item)
    item.user_edited = True
    _mark_classification_confirmed(
        item,
        "Reviewer saved manual side-sheet overrides for this declaration line.",
    )
    _mark_packet_conflicts_resolved(item, resolved_packet_fields)

    override_record: BatchReviewerOverrideRecord | None = None
    reviewer_identity = _reviewer_identity(session)
    language = get_lang()
    valuation_adjustment_changed = False
    if origin_changed:
        override_record = _append_origin_override_record(
            item,
            field_path="origin.origin_country",
            old_value=original_origin_country or None,
            new_value=new_origin_country or None,
            scope="item",
            reviewer_identity=reviewer_identity,
            reason="Reviewer manually changed Origin country; downstream origin, TARIC, and valuation data recomputed.",
            target_row_index=idx,
        )
        item = await recompute_batch_item_after_origin_change(item, job, language)
        job.items[idx] = item
        # Recalculation may reproduce the machine decision.  The explicit
        # reviewer override remains authoritative and must survive it.
        item.origin_country = new_origin_country
        item.origin_decision_id = _reviewer_decision_id(
            job,
            line_id=str(item.line_id or idx),
            domain="origin",
        )
        _clear_origin_country_missing_markers(item)
        valuation_adjustment_changed = _apply_valuation_adjustment_overrides(
            item,
            form,
            reviewer_identity=reviewer_identity,
            target_row_index=idx,
        )
        if valuation_adjustment_changed:
            resolved_packet_fields.update({"valuation.adjustments", "valuation.customs_value"})
        _mark_packet_conflicts_resolved(item, resolved_packet_fields)
        if item.status in {ItemStatus.ERROR, ItemStatus.REQUIRES_INPUT}:
            override_record.recalculation_status = "failed"
            override_record.recalculation_message = item.error_message or "Recalculation requires reviewer attention."
        else:
            override_record.recalculation_status = "completed"
    else:
        refresh_origin = getattr(getattr(batch_processor, "classifier", None), "refresh_origin_for_item", None)
        if callable(refresh_origin):
            item = await refresh_origin(
                item,
                job,
                language=language,
            )
            job.items[idx] = item
            _mark_packet_conflicts_resolved(item, resolved_packet_fields)
        valuation_adjustment_changed = _apply_valuation_adjustment_overrides(
            item,
            form,
            reviewer_identity=reviewer_identity,
            target_row_index=idx,
        )
        if valuation_adjustment_changed:
            resolved_packet_fields.update({"valuation.adjustments", "valuation.customs_value"})
            job.items[idx] = item
            _mark_packet_conflicts_resolved(item, resolved_packet_fields)
        valuate_item = getattr(getattr(batch_processor, "valuator", None), "valuate_item", None)
        if (
            callable(valuate_item)
            and item.invoice_value
            and item.currency
            and job.invoice_date
            and not valuation_adjustment_changed
        ):
            item = await valuate_item(
                item,
                job=job,
                language=language,
            )
            job.items[idx] = item
            _mark_packet_conflicts_resolved(item, resolved_packet_fields)
        else:
            _recalculate_override_dependencies(item)
            _mark_packet_conflicts_resolved(item, resolved_packet_fields)

    # Domain services may replace submitted scalar fields during their
    # recomputation. Reapply the reviewer values before exposing confirmation.
    item.taric_code = taric_code
    item.classification_decision_id = item.classification_decision_id or _reviewer_decision_id(
        job,
        line_id=str(item.line_id or idx),
        domain="classification",
    )
    if new_origin_country:
        item.origin_country = new_origin_country
        item.origin_decision_id = item.origin_decision_id or _reviewer_decision_id(
            job,
            line_id=str(item.line_id or idx),
            domain="origin",
        )
        _clear_origin_country_missing_markers(item)
    if invoice_value is not None:
        item.invoice_value = invoice_value
    if currency:
        item.currency = currency.upper()
    if duty_rate_changed:
        item.duty_rate_override = duty_rate
    if duty_amount_changed:
        item.duty_amount_override = duty_amount
    _recalculate_override_dependencies(item)
    if item.customs_value is not None:
        item.valuation_method_used = item.valuation_method_used or "A"
        item.valuation_decision_id = item.valuation_decision_id or _reviewer_decision_id(
            job,
            line_id=str(item.line_id or idx),
            domain="valuation",
        )
    _finalize_reviewer_duty_treatment(item)

    if item.status not in {ItemStatus.ERROR, ItemStatus.REQUIRES_INPUT}:
        item.status = ItemStatus.SUCCESS

    if (
        taric_code != original_taric_code
        or origin_changed
        or invoice_value_changed
        or duty_rate_changed
        or duty_amount_changed
        or currency_changed
        or valuation_adjustment_changed
    ):
        line_id = str(item.line_id or "")
        if line_id:
            invalidate_domain_confirmations(
                job,
                affected_line_ids={line_id},
                reason="material_line_edit",
            )
        _mark_classification_confirmed(
            item,
            "Reviewer saved the current 10-digit TARIC selection.",
        )

    current_kinds = {DerivedArtifactKind.CLASSIFICATION}
    if item.origin_country:
        current_kinds.add(DerivedArtifactKind.ORIGIN)
    if item.customs_value is not None and item.valuation_method_used:
        current_kinds.add(DerivedArtifactKind.VALUATION)
    if item.duty_treatment_result is not None and item.duty_rate is not None:
        current_kinds.update({DerivedArtifactKind.DUTY, DerivedArtifactKind.TARIC_NTM})
    _bind_reviewer_domain_artifacts(job, kinds=current_kinds)
    if job.packet_snapshot_ledger is not None and job.packet_snapshot_ledger.snapshots:
        job.domain_readiness = build_batch_job_readiness(
            job,
            job.packet_snapshot_ledger.current_snapshot,
        )

    _save_authorized_batch_job(job)

    logger.info("Saved batch item override for job=%s idx=%s", job_id, idx)
    _emit_manual_correction_analytics(
        job_id=job_id,
        session_id=_session_id_from_mapping(session),
        fields=("classification.taric", "valuation.invoice_value", "valuation.duty", "origin.country"),
    )

    other_origin_targets = (
        _origin_missing_target_indices(job.items, exclude_idx=idx)
        if new_origin_country and origin_changed
        else []
    )

    return Div(
        ItemDetailPanel(
            job_id,
            idx,
            item,
            active_tab=active_tab,
            packet_review_summary=result_review_packet_summary(job),
            domain_confirmation_state=_domain_confirmation_state(job, item_index=idx),
        ),
        _grid_row_update_script(idx, item),
        OriginBulkApplyBanner(job_id, idx, origin_country or "", len(other_origin_targets)),
        Tbody(
            *_build_review_rows(job_id, job.items, active_idx=idx),
            id="review-table-body",
            hx_swap_oob="outerHTML:#review-table-body",
        ),
    )


@rt("/batch/item/{job_id}/{idx}/origin/apply-all")
async def post(job_id: str, idx: int, session=None):
    """Apply one manually selected origin country to rows still missing origin."""
    from fasthtml.common import Div, Tbody

    job = _authorized_batch_job(job_id, session)
    if not job or idx < 0 or idx >= len(job.items):
        return ""

    source_item = job.items[idx]
    origin_country = _normalize_iso2(source_item.origin_country or "")
    if not origin_country:
        return Div(
            ItemDetailPanel(
                job_id,
                idx,
                source_item,
                active_tab="origin",
                packet_review_summary=result_review_packet_summary(job),
            )
        )

    target_indices = _origin_missing_target_indices(job.items, exclude_idx=idx)
    changed: list[tuple[int, ProcessedLineItem]] = []
    reviewer_identity = _reviewer_identity(session)
    language = get_lang()
    for target_idx in target_indices:
        target_item = job.items[target_idx]
        previous_origin = target_item.origin_country or None
        target_item.origin_country = origin_country
        target_item.user_edited = True
        _clear_origin_country_missing_markers(target_item)
        override_record = _append_origin_override_record(
            target_item,
            field_path="origin.origin_country",
            old_value=previous_origin,
            new_value=origin_country,
            scope="all_missing_origin",
            reviewer_identity=reviewer_identity,
            reason="Reviewer copied Origin country from another batch row; downstream origin, TARIC, and valuation data recomputed.",
            source_row_index=idx,
            target_row_index=target_idx,
        )
        target_item = await recompute_batch_item_after_origin_change(
            target_item,
            job,
            language,
        )
        if target_item.status in {ItemStatus.ERROR, ItemStatus.REQUIRES_INPUT}:
            override_record.recalculation_status = "failed"
            override_record.recalculation_message = target_item.error_message or "Recalculation requires reviewer attention."
        else:
            override_record.recalculation_status = "completed"
        job.items[target_idx] = target_item
        changed.append((target_idx, target_item))
    if source_item.status not in {ItemStatus.ERROR, ItemStatus.REQUIRES_INPUT}:
        source_item.status = ItemStatus.SUCCESS

    logger.info(
        "Applied origin country %s to %s batch rows for job=%s",
        origin_country,
        len(changed),
        job_id,
    )

    return Div(
        ItemDetailPanel(
            job_id,
            idx,
            source_item,
            active_tab="origin",
            packet_review_summary=result_review_packet_summary(job),
        ),
        _grid_rows_update_script([(idx, source_item), *changed]),
        OriginBulkApplyBanner(job_id, idx, "", 0),
        Tbody(
            *_build_review_rows(job_id, job.items, active_idx=idx),
            id="review-table-body",
            hx_swap_oob="outerHTML:#review-table-body",
        ),
    )


@rt("/batch/item/{job_id}/{idx}/origin-evidence")
async def post(request, job_id: str, idx: int, session=None):
    """Attach supplemental origin evidence to one row or all rows missing proof."""
    from fasthtml.common import Div, Tbody

    job = _authorized_batch_job(job_id, session)
    if not job or idx < 0 or idx >= len(job.items):
        return ""

    form = await request.form()
    upload = form.get("origin_evidence_file")
    if not isinstance(upload, UploadFile) or not upload.filename:
        return Div(
            ItemDetailPanel(
                job_id,
                idx,
                job.items[idx],
                active_tab="origin",
                packet_review_summary=result_review_packet_summary(job),
            ),
            Script("alert('Select a valid origin evidence file.');"),
        )

    content = await upload.read()
    try:
        validated = validate_upload(upload.filename, content, 0)
    except UploadValidationError as exc:
        return Div(
            ItemDetailPanel(
                job_id,
                idx,
                job.items[idx],
                active_tab="origin",
                packet_review_summary=result_review_packet_summary(job),
            ),
            Script(f"alert({json.dumps(str(exc), ensure_ascii=False)});"),
        )

    scope = str(form.get("scope") or "item")
    target_indices = (
        _origin_missing_target_indices(job.items)
        if scope == "all_missing_origin"
        else [idx]
    )
    target_items = [
        (target_idx, job.items[target_idx])
        for target_idx in target_indices
        if 0 <= target_idx < len(job.items)
    ]
    changed = await attach_and_extract_origin_evidence(
        validated,
        target_items,
        "all_missing_origin" if scope == "all_missing_origin" else "item",
        job,
        get_lang(),
        reviewer_identity=_reviewer_identity(session),
        source_row_index=idx,
    )

    logger.info(
        "Processed supplemental origin evidence for %s batch rows for job=%s",
        len(changed),
        job_id,
    )

    return Div(
        ItemDetailPanel(
            job_id,
            idx,
            job.items[idx],
            active_tab="origin",
            packet_review_summary=result_review_packet_summary(job),
        ),
        _grid_rows_update_script(changed),
        Tbody(
            *_build_review_rows(job_id, job.items, active_idx=idx),
            id="review-table-body",
            hx_swap_oob="outerHTML:#review-table-body",
        ),
    )


@rt("/batch/item/{job_id}/{idx}/regulatory-review")
async def post(request, job_id: str, idx: int, session=None):
    """Save TARIC regulatory reviewer fields for a batch item."""
    from fasthtml.common import Div, Tbody

    job = _authorized_batch_job(job_id, session)
    if not job or idx < 0 or idx >= len(job.items):
        return ""

    form = await request.form()
    item = job.items[idx]
    item.regulatory_manufacturer = _clean_optional_text(
        _form_text(form, "regulatory_manufacturer")
    ) or _clean_optional_text(_form_text(form, "manufacturer_name"))
    item.regulatory_additional_taric_code = _clean_optional_text(
        _form_text(form, "regulatory_additional_taric_code")
    ) or _clean_optional_text(_form_text(form, "additional_taric_code"))
    item.regulatory_proof_or_licence_present = _parse_review_bool(
        _form_text(form, "regulatory_proof_or_licence_present")
    )
    if item.regulatory_proof_or_licence_present is None:
        item.regulatory_proof_or_licence_present = _parse_review_bool(
            _form_text(form, "proof_or_licence_present")
        )
    item.regulatory_quota_claimed = _parse_review_bool(
        _form_text(form, "regulatory_quota_claimed")
    )
    if item.regulatory_quota_claimed is None:
        item.regulatory_quota_claimed = _parse_review_bool(_form_text(form, "quota_claim"))
    manual_signoff = _parse_review_bool(_form_text(form, "regulatory_manual_signoff"))
    if manual_signoff is None:
        manual_signoff = _parse_review_bool(_form_text(form, "manual_signoff_completed"))
    item.regulatory_manual_signoff = manual_signoff is True
    item.regulatory_review_comment = _clean_optional_text(
        _form_text(form, "regulatory_review_comment")
    ) or _clean_optional_text(_form_text(form, "manual_signoff_comment"))

    item.manufacturer_name = item.regulatory_manufacturer
    item.additional_taric_code = item.regulatory_additional_taric_code
    item.proof_or_licence_present = item.regulatory_proof_or_licence_present
    item.quota_claim = item.regulatory_quota_claimed
    item.manual_signoff_completed = item.regulatory_manual_signoff
    item.manual_signoff_comment = item.regulatory_review_comment
    item.manual_signoff_required = (
        item.manual_signoff_required or item.regulatory_review_required()
    )
    item.regulatory_reviewed_at = (
        None
        if item.missing_regulatory_review_fields()
        else datetime.datetime.now()
    )

    logger.info(
        "Saved batch regulatory review for job=%s idx=%s complete=%s",
        job_id,
        idx,
        item.regulatory_review_complete(),
    )
    _emit_manual_correction_analytics(
        job_id=job_id,
        session_id=_session_id_from_mapping(session),
        fields=(
            "regulatory.manufacturer",
            "regulatory.additional_taric_code",
            "regulatory.proof_or_licence",
            "regulatory.quota",
            "regulatory.manual_signoff",
        ),
    )

    return Div(
        ItemDetailPanel(
            job_id,
            idx,
            item,
            packet_review_summary=result_review_packet_summary(job),
        ),
        Tbody(
            *_build_review_rows(job_id, job.items, active_idx=idx),
            id="review-table-body",
            hx_swap_oob="outerHTML:#review-table-body",
        ),
    )


@rt("/batch/item/{job_id}/{idx}/provisional-valuation")
async def post(request, job_id: str, idx: int, session=None):
    """Save provisional customs valuation review fields for a batch item."""
    from fasthtml.common import Div, Tbody

    job = _authorized_batch_job(job_id, session)
    if not job or idx < 0 or idx >= len(job.items):
        return ""

    form = await request.form()
    item = job.items[idx]
    reason = _clean_optional_text(_form_text(form, "provisional_reason"))
    if reason:
        item.provisional_valuation = ProvisionalValuation(
            reason=reason,
            expected_adjustment_type=(
                _clean_optional_text(_form_text(form, "expected_adjustment_type"))
                or "unknown"
            ),
            estimated_value_min=_parse_optional_decimal(_form_text(form, "estimated_value_min")),
            estimated_value_max=_parse_optional_decimal(_form_text(form, "estimated_value_max")),
            currency=(_clean_optional_text(_form_text(form, "provisional_currency")) or item.currency or "EUR").upper(),
            follow_up_date=_parse_optional_date(_form_text(form, "follow_up_date")),
            guarantee_required=_parse_review_bool(_form_text(form, "guarantee_required")) is True,
            guarantee_amount=_parse_optional_decimal(_form_text(form, "guarantee_amount")),
            supporting_evidence=[
                value
                for value in (
                    _clean_optional_text(_form_text(form, "supporting_evidence")),
                )
                if value
            ],
            reviewer_confirmed=True,
        )
        logger.info("Marked valuation provisional for job=%s idx=%s", job_id, idx)
        _emit_manual_correction_analytics(
            job_id=job_id,
            session_id=_session_id_from_mapping(session),
            fields=("valuation.provisional",),
        )

    return Div(
        ItemDetailPanel(
            job_id,
            idx,
            item,
            packet_review_summary=result_review_packet_summary(job),
        ),
        Tbody(
            *_build_review_rows(job_id, job.items, active_idx=idx),
            id="review-table-body",
            hx_swap_oob="outerHTML:#review-table-body",
        ),
    )


@rt("/batch/item/{job_id}/{idx}/detail")
def get(job_id: str, idx: int, active_tab: str = "", session=None):
    """Return inline side panel for item details, with OOB table row highlighting."""
    from fasthtml.common import Div, Tbody

    job = _authorized_batch_job(job_id, session)
    if not job or idx >= len(job.items):
        return ""

    detail_tab = _batch_detail_active_tab(active_tab) if active_tab else "classification"

    # Return detail panel with OOB swap of table body to highlight active row
    return Div(
        ItemDetailPanel(
            job_id,
            idx,
            job.items[idx],
            active_tab=detail_tab,
            packet_review_summary=result_review_packet_summary(job),
            domain_confirmation_state=_domain_confirmation_state(job, item_index=idx),
        ),
        Tbody(
            *_build_review_rows(job_id, job.items, active_idx=idx),
            id="review-table-body",
            hx_swap_oob="outerHTML:#review-table-body",
        ),
    )


@rt("/batch/item/{job_id}/{idx}/confirm-domain/{domain}")
async def post(request, job_id: str, idx: int, domain: str, session=None):
    """Record one reviewer confirmation against its displayed snapshot lineage."""
    from fasthtml.common import Div

    job = _authorized_batch_job(job_id, session)
    if not job or idx < 0 or idx >= len(job.items):
        return ""
    try:
        confirmation_domain = DomainConfirmationDomain(domain)
    except ValueError:
        return ""

    form = await request.form()
    line_id = str(job.items[idx].line_id or "")
    try:
        confirmation_request = DomainConfirmationRequest(
            domain=confirmation_domain,
            line_id=line_id,
            source_snapshot_id=_form_text(form, "source_snapshot_id") or "",
            source_snapshot_sha256=_form_text(form, "source_snapshot_sha256") or "",
            decision_id=_form_text(form, "decision_id") or "",
            reviewer_comment=_clean_optional_text(_form_text(form, "reviewer_comment")),
        )
    except ValueError:
        return Div(
            ItemDetailPanel(
                job_id,
                idx,
                job.items[idx],
                active_tab=confirmation_domain.value,
                packet_review_summary=result_review_packet_summary(job),
                domain_confirmation_state=_domain_confirmation_state(job, item_index=idx),
            )
        )

    result = record_domain_confirmation(
        job,
        request=confirmation_request,
        actor_id=_reviewer_identity(session),
    )
    if (
        result.accepted
        and not result.idempotent
        and confirmation_domain
        in {DomainConfirmationDomain.CLASSIFICATION, DomainConfirmationDomain.ORIGIN}
    ):
        try:
            await batch_processor.decision_pipeline.refresh_approved_taric_for_line(
                job=job,
                line_id=line_id,
            )
        except Exception as exc:
            log_safe_event(
                logger,
                logging.WARNING,
                "batch.taric_refresh_after_classification_failed",
                error=exc,
            )
    if result.accepted and not result.idempotent:
        if confirmation_domain is DomainConfirmationDomain.VALUATION:
            _recalculate_override_dependencies(job.items[idx])
        if job.packet_snapshot_ledger is not None and job.packet_snapshot_ledger.snapshots:
            job.domain_readiness = build_batch_job_readiness(
                job,
                job.packet_snapshot_ledger.current_snapshot,
            )
    if result.accepted and not result.idempotent:
        _save_authorized_batch_job(job)

    panel = ItemDetailPanel(
        job_id,
        idx,
        job.items[idx],
        active_tab=confirmation_domain.value,
        packet_review_summary=result_review_packet_summary(job),
        domain_confirmation_state=_domain_confirmation_state(job, item_index=idx),
    )
    if result.accepted:
        return panel
    messages = " ".join(blocker.message for blocker in result.blockers)
    return Div(panel, Script(f"alert({json.dumps(messages, ensure_ascii=False)});"))


@rt("/batch/item/{job_id}/{idx}/review")
def post(job_id: str, idx: int, session=None):
    """Mark item as reviewed."""

    job = _authorized_batch_job(job_id, session)
    if not job or idx >= len(job.items):
        return ""

    item = job.items[idx]
    item.status = ItemStatus.REVIEWED
    item.reviewed_at = datetime.datetime.now()
    _mark_classification_confirmed(item, "Reviewer marked the classification candidate reviewed.")
    _emit_manual_correction_analytics(
        job_id=job_id,
        fields=("classification.confirmation",),
    )
    _save_authorized_batch_item(job, item_index=idx)
    next_tab = "classification"
    if (
        not item.missing_regulatory_review_fields()
        and _valuation_review_blocker_labels_from_data(item.model_dump())
    ):
        next_tab = "valuation"

    return Div(
        ItemDetailPanel(
            job_id,
            idx,
            item,
            active_tab=next_tab,
            packet_review_summary=result_review_packet_summary(job),
        ),
        _grid_row_update_script(idx, item),
    )


@rt("/batch/item/{job_id}/{idx}/accept")
def post(job_id: str, idx: int, session=None):
    """Accept item as-is (mark as resolved)."""
    from fasthtml.common import Div, Tbody

    job = _authorized_batch_job(job_id, session)
    if not job or idx >= len(job.items):
        return ""

    item = job.items[idx]
    item.status = ItemStatus.REVIEWED
    item.reviewed_at = datetime.datetime.now()
    item.resolution_status = "resolved"
    _mark_classification_confirmed(item, "Reviewer accepted the selected classification candidate as-is.")
    _emit_manual_correction_analytics(
        job_id=job_id,
        fields=("classification.confirmation",),
    )

    # Return detail panel + OOB table body update to sync resolved state
    return Div(
        ItemDetailPanel(
            job_id,
            idx,
            item,
            packet_review_summary=result_review_packet_summary(job),
        ),
        Tbody(
            *_build_review_rows(job_id, job.items, active_idx=idx),
            id="review-table-body",
            hx_swap_oob="outerHTML:#review-table-body",
        ),
    )


@rt("/batch/item/{job_id}/{idx}/add-details")
def post(job_id: str, idx: int, session=None):
    """Show the add details chat interface."""

    job = _authorized_batch_job(job_id, session)
    if not job or idx >= len(job.items):
        return ""

    item = job.items[idx]
    return ItemDetailPanel(
        job_id,
        idx,
        item,
        show_add_details=True,
        packet_review_summary=result_review_packet_summary(job),
    )


@rt("/batch/item/{job_id}/{idx}/submit-details")
def post(
    job_id: str,
    idx: int,
    session=None,
    additional_details: str = "",
    reviewer_candidate_code: str = "",
    reviewer_candidate_description: str = "",
    reviewer_candidate_reasoning: str = "",
):
    """Submit additional details and mark as resolved."""
    from fasthtml.common import Div, Tbody

    job = _authorized_batch_job(job_id, session)
    if not job or idx >= len(job.items):
        return ""

    item = job.items[idx]
    item.status = ItemStatus.REVIEWED
    item.reviewed_at = datetime.datetime.now()
    item.resolution_status = "resolved"
    _mark_classification_confirmed(item, "Reviewer supplied details and confirmed the selected classification candidate.")
    if additional_details:
        item.additional_details = additional_details
    item.reviewer_candidate_code = _clean_optional_text(reviewer_candidate_code)
    item.reviewer_candidate_description = _clean_optional_text(reviewer_candidate_description)
    item.reviewer_candidate_reasoning = _clean_optional_text(reviewer_candidate_reasoning)
    fields = ["classification.confirmation", "classification.additional_details"]
    if item.reviewer_candidate_code:
        fields.append("classification.reviewer_candidate")
    _emit_manual_correction_analytics(
        job_id=job_id,
        fields=tuple(fields),
    )
    _save_authorized_batch_item(job, item_index=idx)

    # Return detail panel + OOB table body update to sync resolved state
    return Div(
        ItemDetailPanel(
            job_id,
            idx,
            item,
            packet_review_summary=result_review_packet_summary(job),
        ),
        Tbody(
            *_build_review_rows(job_id, job.items, active_idx=idx),
            id="review-table-body",
            hx_swap_oob="outerHTML:#review-table-body",
        ),
    )


def _packet_review_shipment_id(job: BatchJob) -> str:
    """Return the shipment identifier to use for packet-review workbook exports."""

    bundle_id = getattr(job.document_bundle, "bundle_id", None)
    if bundle_id:
        return str(bundle_id)
    return job.job_id


def _packet_review_classification_workbenches(
    job: BatchJob,
) -> list[DeclarationClassificationWorkbench]:
    """Return classification workbenches using canonical job fields first."""

    if job.declaration_classification_workbenches:
        return list(job.declaration_classification_workbenches)
    return list(job.classification_workbenches)


def _packet_review_declaration_lines(job: BatchJob) -> list[NormalizedDeclarationLine]:
    """Return declaration lines for workbook export, falling back to group members."""

    if job.normalized_declaration_lines:
        lines = [line.model_copy(deep=True) for line in job.normalized_declaration_lines]
    else:
        lines = []
        seen: set[str] = set()
        for group in job.declaration_line_groups:
            for line in group.lines:
                if line.line_id in seen:
                    continue
                seen.add(line.line_id)
                lines.append(line.model_copy(deep=True))

    items_by_line = {
        str(item.line_id): item for item in job.items if str(item.line_id or "")
    }
    for index, line in enumerate(lines):
        item = items_by_line.get(line.line_id)
        if item is None:
            continue
        update: dict[str, object] = {}
        if current_domain_confirmation(
            job,
            domain=DomainConfirmationDomain.CLASSIFICATION,
            line_id=line.line_id,
        ) is not None:
            update["hs_code"] = item.taric_code
        if current_domain_confirmation(
            job,
            domain=DomainConfirmationDomain.ORIGIN,
            line_id=line.line_id,
        ) is not None:
            update["origin_country"] = item.origin_country
        if current_domain_confirmation(
            job,
            domain=DomainConfirmationDomain.VALUATION,
            line_id=line.line_id,
        ) is not None:
            update["currency"] = item.currency or line.currency
            if item.invoice_value is not None:
                update["value"] = str(item.invoice_value)
        if update:
            lines[index] = line.model_copy(update=update)
    return lines


def _overlay_draft_item_edits(
    job: BatchJob,
    lines: list[NormalizedDeclarationLine],
) -> list[NormalizedDeclarationLine]:
    """Copy persisted Draft table edits onto packet-review workbook lines."""

    items_by_line = {
        str(item.line_id): item for item in job.items if str(item.line_id or "")
    }
    overlaid: list[NormalizedDeclarationLine] = []
    for line in lines:
        item = items_by_line.get(line.line_id)
        if item is None:
            overlaid.append(line)
            continue
        update: dict[str, object] = {}
        if item.taric_code:
            update["hs_code"] = item.taric_code
        if item.origin_country:
            update["origin_country"] = item.origin_country
        if item.currency:
            update["currency"] = item.currency
        value = item.customs_value if item.customs_value is not None else item.invoice_value
        if value is not None:
            update["value"] = str(value)
        if item.description:
            update["description"] = item.description
        if item.net_mass:
            update["net_mass"] = item.net_mass
        if item.gross_mass:
            update["gross_mass"] = item.gross_mass
        overlaid.append(line.model_copy(update=update) if update else line)
    return overlaid


def _packet_review_export_warnings(job: BatchJob) -> list[str]:
    """Return non-sensitive warnings for incomplete packet-review export sections."""

    warnings: list[str] = []
    if not job.declaration_line_groups:
        warnings.append(
            "Line grouping data is not available; workbook includes packet summary "
            "and validation issues only."
        )
    if job.declaration_line_groups and not _packet_review_classification_workbenches(job):
        warnings.append(
            "Classification workbench data is not available; group classification "
            "review is not checked."
        )
    if job.declaration_line_groups and not job.declaration_group_taric_statuses:
        warnings.append(
            "TARIC/NTM group status is not checked for this packet-review export."
        )
    return warnings


def _packet_review_workbook_bytes(job: BatchJob) -> bytes | None:
    """Build packet-review workbook bytes when packet-review state is available."""

    if job.packet_review_summary is None:
        return None

    from customs_assistant.batch.declaration_export import build_declaration_export_package
    from customs_assistant.batch.declaration_group_classification_summary import (
        build_group_classification_summaries,
    )
    from customs_assistant.batch.declaration_packet_review_export import (
        DeclarationPacketReviewAuditMetadata,
        build_declaration_packet_review_export,
    )

    workbenches = _packet_review_classification_workbenches(job)
    line_groups = list(job.declaration_line_groups)
    group_summaries = (
        build_group_classification_summaries(line_groups, workbenches)
        if line_groups
        else []
    )
    generated_at = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
    packet_review_export = build_declaration_packet_review_export(
        job_id=job.job_id,
        shipment_id=_packet_review_shipment_id(job),
        generated_at=generated_at,
        packet_summary=job.packet_review_summary,
        line_groups=line_groups,
        group_classification_summaries=group_summaries,
        taric_ntm_statuses=list(job.declaration_group_taric_statuses),
        review_queue=job.packet_review_queue,
        packet_readiness=job.packet_readiness,
        human_correction_events=job.human_correction_events,
        domain_confirmations=job.domain_confirmations,
        export_warnings=_packet_review_export_warnings(job),
        audit_metadata=DeclarationPacketReviewAuditMetadata(
            source="batch_job_state",
            source_id=job.job_id,
            workflow="packet_review_export",
            notes=["Generated from synthetic or reviewed batch job state for human review."],
        ),
    )
    package = build_declaration_export_package(
        declaration_id=packet_review_export.shipment_id,
        lines=_overlay_draft_item_edits(job, _packet_review_declaration_lines(job)),
        completeness_resolution=job.declaration_completeness_resolution,
        classifications=workbenches,
        taric_enrichments=list(job.declaration_taric_enrichments),
        origin_preferences=list(job.declaration_origin_preferences),
        valuation_worksheet=job.declaration_valuation_worksheet,
        packet_review_export=packet_review_export,
    )
    return package.excel_bytes


@rt("/batch/export/{job_id}/excel")
def get(job_id: str, session=None):
    """Excel export with packet-review workbook sheets when review data exists."""
    from customs_assistant.batch.export import generate_excel as gen_xlsx

    job = _authorized_batch_job(job_id, session)
    if not job:
        return "Job not found"

    packet_review_bytes = _packet_review_workbook_bytes(job)
    if packet_review_bytes:
        return Response(
            content=packet_review_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="packet_review_{job_id}.xlsx"'
            },
        )

    excel_bytes = gen_xlsx(job.items)
    if not excel_bytes:
        return "Job has no items"

    return Response(
        content=excel_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="results_{job_id}.xlsx"'
        },
    )


def _compliance_profiles_for_job(job: BatchJob) -> list[DeclarationComplianceProfile]:
    """Build declaration compliance profiles for a batch job."""

    return [
        build_compliance_profile_from_taric_risks(
            line_id=f"decl-line-{item.line_number:03d}",
            taric_code=item.taric_code or "",
            risks=item.measure_risks,
        )
        for item in job.items
    ]


@rt("/batch/export/{job_id}/audit-pack")
def get(job_id: str, session=None):
    """PDF audit-pack export for one batch."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Job not found", status_code=404)

    export = build_batch_audit_pack_export(
        batch=job,
        compliance_profiles=_compliance_profiles_for_job(job),
    )
    return Response(
        content=export.pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="audit_pack_{job_id}.pdf"'
        },
    )


@rt("/batch/export/{job_id}/audit-pack.json")
def get(job_id: str, session=None):
    """Structured JSON audit-pack export for one batch."""

    job = _authorized_batch_job(job_id, session)
    if not job:
        return PlainTextResponse("Job not found", status_code=404)

    export = build_batch_audit_pack_export(
        batch=job,
        compliance_profiles=_compliance_profiles_for_job(job),
    )
    return Response(
        content=export.json_text,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="audit_pack_{job_id}.json"'
        },
    )


# -- Server Entry Point --


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", 5001))
    print(f"Starting FastHTML server on port {port}...")
    loop = _uvicorn_loop_name()
    uvicorn.run(app, host="0.0.0.0", port=port, loop=loop)
